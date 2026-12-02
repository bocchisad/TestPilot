"""Command line tools for the Week 9 Jinja CI pilot."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from week9_inventory import inventory
from week9_github import GitHubClient, collect_snapshot
from week9_replay import replay_inventory
from week9_report import build_report, write_report


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PRIOR_HEADS = ROOT / "docs/measurements/week9/jinja-w7-inventory-shas.txt"


def _read_json(path: Path) -> tuple[dict[str, Any], str]:
    raw = path.read_bytes()
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"JSON root in {path} must be an object")
    return value, hashlib.sha256(raw).hexdigest()


def _load_prior_heads(path: Path, expected_sha256: str) -> set[str]:
    raw = path.read_bytes()
    actual_sha256 = hashlib.sha256(raw).hexdigest()
    if actual_sha256 != expected_sha256:
        raise ValueError(
            f"prior heads file SHA256 mismatch: expected {expected_sha256}, got {actual_sha256}"
        )
    try:
        lines = raw.decode("ascii").splitlines()
    except UnicodeDecodeError as exc:
        raise ValueError("prior heads file must contain ASCII SHA values") from exc
    if lines != sorted(set(lines)):
        raise ValueError(
            "prior heads file must be sorted and contain no duplicate lines"
        )
    return set(lines)


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _inventory_command(args: argparse.Namespace) -> int:
    snapshot, source_sha256 = _read_json(args.snapshot)
    prior_path = args.prior_heads or DEFAULT_PRIOR_HEADS
    prior_heads = _load_prior_heads(prior_path, snapshot.get("prior_heads_sha256", ""))
    result = inventory(
        snapshot,
        prior_heads,
        source_sha256=source_sha256,
        repo=args.repo,
    )
    _atomic_json(args.out, result)
    print(json.dumps(result["counts"], sort_keys=True))
    return 0


def _snapshot_command(args: argparse.Namespace) -> int:
    frozen, _ = _read_json(
        ROOT / "docs/measurements/week9/jinja-ci-planning-snapshot.json"
    )
    prior_heads = _load_prior_heads(DEFAULT_PRIOR_HEADS, frozen["prior_heads_sha256"])
    previous = None
    if args.previous_snapshot:
        previous, _ = _read_json(args.previous_snapshot)
    snapshot = collect_snapshot(
        since=args.since,
        until=args.until,
        prior_heads=prior_heads,
        client=GitHubClient(),
        previous_snapshot=previous,
    )
    _atomic_json(args.out, snapshot)
    print(
        json.dumps(
            {
                "capture_status": snapshot["capture_status"],
                "counts": snapshot["counts"],
                "request_errors": len(snapshot["request_errors"]),
                "open_run_ids": snapshot["open_run_ids"],
            },
            sort_keys=True,
        )
    )
    return 0 if snapshot["capture_status"] == "complete" else 2


def _replay_command(args: argparse.Namespace) -> int:
    inventory_data, _ = _read_json(args.inventory)
    python = shutil.which(args.python) or args.python
    report = replay_inventory(
        inventory_data,
        args.repo,
        args.out_dir,
        python,
        max_pairs=args.max_pairs,
        pair_timeout_s=args.pair_timeout_s,
        batch_timeout_s=args.batch_timeout_s,
    )
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] in {"no_ready_pairs", "pilot_complete"} else 2


def _report_command(args: argparse.Namespace) -> int:
    inventory_data, _ = _read_json(args.inventory)
    result = build_report(inventory_data, args.evidence, args.reviews)
    write_report(result, args.out_dir)
    summary = result["summary"]
    print(
        json.dumps(
            {
                key: value
                for key, value in summary.items()
                if key not in {"cases", "confirmed_groups", "cohorts"}
            },
            sort_keys=True,
        )
    )
    return (
        0
        if summary["status"]
        in {"pilot_complete", "no_eligible_candidates", "awaiting_ci"}
        else 2
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    inventory_parser = commands.add_parser(
        "inventory", help="classify a saved CI snapshot"
    )
    inventory_parser.add_argument("--snapshot", type=Path, required=True)
    inventory_parser.add_argument("--prior-heads", type=Path)
    inventory_parser.add_argument("--repo", type=Path)
    inventory_parser.add_argument("--out", type=Path, required=True)
    inventory_parser.set_defaults(handler=_inventory_command)

    snapshot_parser = commands.add_parser(
        "snapshot", help="capture bounded GitHub Actions metadata"
    )
    snapshot_parser.add_argument("--since", required=True)
    snapshot_parser.add_argument("--until", required=True)
    snapshot_parser.add_argument("--previous-snapshot", type=Path)
    snapshot_parser.add_argument("--out", type=Path, required=True)
    snapshot_parser.set_defaults(handler=_snapshot_command)

    replay_parser = commands.add_parser(
        "replay", help="run up to three verified full-suite pairs"
    )
    replay_parser.add_argument("--inventory", type=Path, required=True)
    replay_parser.add_argument("--repo", type=Path, required=True)
    replay_parser.add_argument("--out-dir", type=Path, required=True)
    replay_parser.add_argument("--python", required=True)
    replay_parser.add_argument("--max-pairs", type=int, default=3)
    replay_parser.add_argument("--pair-timeout-s", type=int, default=300)
    replay_parser.add_argument("--batch-timeout-s", type=int, default=1200)
    replay_parser.set_defaults(handler=_replay_command)

    report_parser = commands.add_parser(
        "report", help="audit saved replay evidence and reviews"
    )
    report_parser.add_argument("--inventory", type=Path, required=True)
    report_parser.add_argument("--evidence", type=Path, required=True)
    report_parser.add_argument("--reviews", type=Path, required=True)
    report_parser.add_argument("--out-dir", type=Path, required=True)
    report_parser.set_defaults(handler=_report_command)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (OSError, ValueError) as exc:
        print(f"week9: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
