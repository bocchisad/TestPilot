"""Deterministic report builder for the Week 9 Jinja CI pilot."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from week9_replay import audit_evidence


_TERMINAL = {
    "completed",
    "no_stable_tests",
    "env_incompatible",
    "env_mismatch",
    "worktree_setup_error",
    "pytest_incomplete",
    "git_objects_missing",
    "already_in_main",
    "ambiguous_base",
}
_REVIEW_DECISIONS = {"confirmed", "excluded", "uncertain"}
_TEST_DECISIONS = {
    "product_regression",
    "fixture_or_harness",
    "uncertain",
    "changed_function",
}
_DEFAULT_REPO = "pallets/jinja"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_json(path: Path, *, label: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid {label}: {path}: {exc}") from exc


def _review_index(value: Any) -> dict[tuple[str, str, str, str], dict[str, Any]]:
    if isinstance(value, dict):
        value = value.get("reviews")
    if not isinstance(value, list):
        raise ValueError(
            "reviews must be a JSON array or an object with a reviews array"
        )
    indexed = {}
    for row in value:
        if not isinstance(row, dict):
            raise ValueError("each review must be an object")
        key_fields = (
            row.get("repo"),
            row.get("base"),
            row.get("head"),
            row.get("evidence_digest"),
        )
        if not all(isinstance(item, str) and item for item in key_fields):
            raise ValueError("review requires repo, base, head, and evidence_digest")
        key = key_fields
        if key in indexed:
            raise ValueError(f"duplicate review key: {key[0]} {key[2]}")
        if row.get("decision") not in _REVIEW_DECISIONS:
            raise ValueError(f"invalid review decision for {key[2]}")
        decisions = row.get("test_decisions", [])
        if not isinstance(decisions, list):
            raise ValueError(f"test_decisions must be an array for {key[2]}")
        per_test = {}
        for item in decisions:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                raise ValueError(f"invalid test decision for {key[2]}")
            if item.get("decision") not in _TEST_DECISIONS:
                raise ValueError(f"invalid test decision label for {key[2]}")
            if item["id"] in per_test:
                raise ValueError(f"duplicate test decision {item['id']} for {key[2]}")
            per_test[item["id"]] = item
        normalized = dict(row)
        normalized["_test_decisions"] = per_test
        indexed[key] = normalized
    return indexed


def _safe_pair_dirs(evidence_dir: Path, repo: str, head: str) -> list[Path]:
    root = evidence_dir / repo.replace("/", "__") / head
    if not root.is_dir() or root.is_symlink():
        return []
    result = [root] if (root / "pair.json").is_file() else []
    result.extend(
        path
        for path in sorted(root.glob("attempt-*"))
        if path.is_dir() and not path.is_symlink() and (path / "pair.json").is_file()
    )
    return result


def _validate_change(
    pair_dir: Path, pair: dict[str, Any]
) -> tuple[dict[str, Any] | None, list[str]]:
    reasons = []
    change_path = pair_dir / "change-evidence.json"
    diff_path = pair_dir / "change.diff"
    try:
        manifest = _read_json(pair_dir / "manifest.json", label="manifest")
        change = _read_json(change_path, label="change evidence")
    except ValueError as exc:
        return None, [f"change_evidence_missing:{exc}"]
    manifest_files = manifest.get("files") if isinstance(manifest, dict) else None
    manifested = {
        item.get("path")
        for item in manifest_files or []
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }
    if "change-evidence.json" not in manifested or "change.diff" not in manifested:
        reasons.append("change_files_not_manifested")
    if not diff_path.is_file() or diff_path.is_symlink():
        reasons.append("change_diff_missing_or_unsafe")
    else:
        diff = diff_path.read_bytes()
        if _sha256(diff) != change.get("diff_sha256"):
            reasons.append("change_diff_digest_mismatch")
    if change.get("base") != pair.get("base") or change.get("head") != pair.get("head"):
        reasons.append("change_pair_revision_mismatch")
    if not isinstance(change.get("tests"), dict):
        reasons.append("change_test_map_missing")
    else:
        for test_id, entry in change["tests"].items():
            if (
                not isinstance(test_id, str)
                or not isinstance(entry, dict)
                or entry.get("nodeid") != test_id
                or entry.get("status") not in {"unchanged", "changed", "unknown"}
            ):
                reasons.append("invalid_change_test_entry")
                break
    return change, reasons


def _connected_pr_groups(
    rows: list[dict[str, Any]], upstream_main: str | None
) -> dict[int, list[int]]:
    parent: dict[int, int] = {}

    def find(value: int) -> int:
        parent.setdefault(value, value)
        if parent[value] != value:
            parent[value] = find(parent[value])
        return parent[value]

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[max(left_root, right_root)] = min(left_root, right_root)

    commits_to_prs: dict[str, set[int]] = {}
    all_prs: set[int] = set()
    for row in rows:
        probe = row.get("provenance_probe")
        matches = probe.get("pull_matches", []) if isinstance(probe, dict) else []
        if (
            not matches
            and isinstance(probe, dict)
            and isinstance(probe.get("pull"), dict)
        ):
            matches = [probe["pull"]]
        for match in matches:
            if not isinstance(match, dict) or not isinstance(match.get("number"), int):
                continue
            number = match["number"]
            all_prs.add(number)
            find(number)
            commits = match.get("commit_shas", [])
            if not isinstance(commits, list):
                continue
            for commit in commits:
                if not isinstance(commit, str) or commit in {
                    row.get("base"),
                    upstream_main,
                }:
                    continue
                commits_to_prs.setdefault(commit, set()).add(number)
    for numbers in commits_to_prs.values():
        ordered = sorted(numbers)
        for other in ordered[1:]:
            union(ordered[0], other)
    groups: dict[int, list[int]] = {}
    for number in all_prs:
        groups.setdefault(find(number), []).append(number)
    return {number: sorted(values) for number, values in groups.items()}


def _pr_group(row: dict[str, Any], groups: dict[int, list[int]]) -> list[int]:
    result = set()
    for number in row.get("pr_numbers", []):
        if isinstance(number, int):
            result.update(groups.get(number, [number]))
    return sorted(result)


def _load_replay(evidence_dir: Path) -> dict[str, Any]:
    path = evidence_dir / "replay-summary.json"
    if not path.is_file():
        return {}
    value = _read_json(path, label="replay summary")
    return value if isinstance(value, dict) else {}


def _selected_heads(replay: dict[str, Any], rows: list[dict[str, Any]]) -> list[str]:
    attempts = replay.get("attempts", [])
    selected = []
    if isinstance(attempts, list):
        for attempt in attempts:
            if isinstance(attempt, dict) and isinstance(attempt.get("head"), str):
                if attempt["head"] not in selected:
                    selected.append(attempt["head"])
    count = replay.get("selected")
    if isinstance(count, int) and count > len(selected):
        eligible = [row for row in rows if row.get("replay_eligible") is True]
        eligible.sort(key=lambda row: row.get("head", ""))
        eligible.sort(
            key=lambda row: (
                row.get("representative_created_at", ""),
                row.get("representative_run_id", 0),
                row.get("representative_run_attempt", 0),
                row.get("head", ""),
            ),
            reverse=True,
        )
        for row in eligible:
            if row["head"] not in selected:
                selected.append(row["head"])
            if len(selected) >= count:
                break
    return selected


def _process_pair(
    row: dict[str, Any],
    pair_dir: Path,
    review: dict[str, Any] | None,
    *,
    expected_repo: str | None,
    expected_inventory_source_sha256: str | None,
) -> dict[str, Any]:
    try:
        pair = _read_json(pair_dir / "pair.json", label="pair result")
    except ValueError as exc:
        return {
            "head": row["head"],
            "base": row.get("base"),
            "pr_numbers": row.get("pr_numbers", []),
            "status": "evidence_invalid",
            "review_status": "not_reviewed",
            "review_reason": str(exc),
            "raw_positive_ids": None,
            "unchanged_positive_ids": None,
            "eligible_positive_ids": None,
            "evidence_refs": [pair_dir.name],
        }
    identity = {
        "repo": expected_repo,
        "base": row.get("base"),
        "head": row.get("head"),
        "inventory_source_sha256": expected_inventory_source_sha256,
    }
    identity_errors = [
        f"pair_{field}_mismatch"
        for field, expected in identity.items()
        if not isinstance(expected, str) or pair.get(field) != expected
    ]
    if identity_errors:
        return {
            "head": row["head"],
            "base": row.get("base"),
            "pr_numbers": row.get("pr_numbers", []),
            "status": "evidence_invalid",
            "review_status": "not_reviewed",
            "review_reason": ";".join(identity_errors),
            "raw_positive_ids": None,
            "unchanged_positive_ids": None,
            "eligible_positive_ids": None,
            "evidence_refs": [pair_dir.name],
        }
    if pair.get("status") not in {"completed", "no_stable_tests"}:
        return {
            "head": pair.get("head", row["head"]),
            "base": pair.get("base", row.get("base")),
            "pr_numbers": sorted(
                set(pair.get("pr_numbers", row.get("pr_numbers", [])))
            ),
            "status": pair.get("status", "incomplete"),
            "review_status": "not_required",
            "review_reason": pair.get("reason"),
            "raw_positive_ids": None,
            "unchanged_positive_ids": None,
            "eligible_positive_ids": None,
            "evidence_refs": [pair_dir.name],
            "wall_seconds": pair.get("wall_seconds"),
            "run_refs": pair.get("run_refs", row.get("run_refs", [])),
        }
    audit = audit_evidence(pair_dir)
    base_case = {
        "head": pair.get("head", row["head"]),
        "base": pair.get("base", row.get("base")),
        "pr_numbers": sorted(set(pair.get("pr_numbers", row.get("pr_numbers", [])))),
        "status": audit.get("status", "evidence_invalid"),
        "evidence_refs": [pair_dir.relative_to(pair_dir.parents[1]).as_posix()],
        "test_modified_in_head": audit.get("test_modified_in_head"),
        "test_modified_by_id": audit.get("test_modified_by_id", {}),
        "raw_positive_ids": audit.get("raw_positive_ids")
        if audit.get("status") in {"completed", "no_stable_tests"}
        else None,
        "unchanged_positive_ids": None,
        "eligible_positive_ids": None,
        "review_status": "not_required",
        "review_reason": None,
        "wall_seconds": pair.get("wall_seconds"),
        "run_refs": pair.get("run_refs", row.get("run_refs", [])),
        "diff_paths": [],
        "evidence_digest": None,
        "pr_refs": [
            {
                "number": number,
                "url": f"https://github.com/{pair.get('repo', _DEFAULT_REPO)}/pull/{number}",
            }
            for number in sorted(set(pair.get("pr_numbers", row.get("pr_numbers", []))))
            if isinstance(number, int)
        ],
    }
    if audit.get("status") not in {"completed", "no_stable_tests"}:
        base_case["review_status"] = "not_reviewed"
        base_case["review_reason"] = ";".join(audit.get("reasons", []))
        return base_case
    change, change_errors = _validate_change(pair_dir, pair)
    if change_errors or change is None:
        base_case.update(
            status="evidence_invalid",
            raw_positive_ids=None,
            unchanged_positive_ids=None,
            eligible_positive_ids=None,
            review_status="not_reviewed",
            review_reason=";".join(change_errors),
        )
        return base_case
    base_case["diff_paths"] = change.get("changed_paths", [])
    raw_ids = audit.get("raw_positive_ids", [])
    tests = change.get("tests", {})
    unchanged = sorted(
        test_id
        for test_id in raw_ids
        if isinstance(tests.get(test_id), dict)
        and tests[test_id].get("status") == "unchanged"
    )
    base_case["unchanged_positive_ids"] = unchanged
    base_case["test_results"] = {
        test_id: {
            "status": tests[test_id].get("status", "unknown")
            if isinstance(tests.get(test_id), dict)
            else "unknown",
            "reason": tests[test_id].get("reason", "semantic_evidence_missing")
            if isinstance(tests.get(test_id), dict)
            else "semantic_evidence_missing",
            "hunk_ids": tests[test_id].get("hunk_ids", [])
            if isinstance(tests.get(test_id), dict)
            else [],
            "file": tests[test_id].get("file")
            if isinstance(tests.get(test_id), dict)
            else None,
            "qualified_function": tests[test_id].get("qualified_function")
            if isinstance(tests.get(test_id), dict)
            else None,
            "test_modified_in_head": base_case["test_modified_by_id"].get(test_id),
        }
        for test_id in raw_ids
    }
    base_case["evidence_digest"] = _sha256((pair_dir / "manifest.json").read_bytes())
    base_case["eligible_positive_ids"] = []
    if not raw_ids:
        return base_case

    evidence_digest = base_case["evidence_digest"]
    if review is None:
        base_case.update(review_status="pending_review", review_reason="missing_review")
        return base_case
    if review.get("evidence_digest") != evidence_digest:
        base_case.update(
            review_status="pending_review", review_reason="stale_evidence_digest"
        )
        return base_case
    per_test = review.get("_test_decisions", {})
    if set(per_test) - set(raw_ids):
        base_case.update(
            review_status="pending_review",
            review_reason="review_contains_unknown_test_id",
        )
        return base_case
    missing = sorted(set(raw_ids) - set(per_test))
    if missing:
        base_case.update(
            review_status="pending_review",
            review_reason="missing_test_decisions:" + ",".join(missing),
        )
        return base_case
    if review.get("decision") == "excluded":
        base_case.update(
            review_status="excluded",
            review_reason=review.get("reason"),
            eligible_positive_ids=None,
        )
        return base_case
    if review.get("decision") == "uncertain":
        base_case.update(
            review_status="uncertain",
            review_reason=review.get("reason"),
            eligible_positive_ids=[],
        )
        return base_case
    if review.get("decision") != "confirmed":
        base_case.update(
            review_status="pending_review", review_reason="invalid_review_decision"
        )
        return base_case
    eligible = sorted(
        test_id
        for test_id in unchanged
        if per_test[test_id].get("decision") == "product_regression"
    )
    base_case.update(
        review_status="confirmed",
        review_reason=review.get("reason"),
        eligible_positive_ids=eligible,
        review_evidence_refs=review.get("evidence_refs", []),
    )
    return base_case


def _nearest_rank_p90(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[math.ceil(0.9 * len(ordered)) - 1]


def _confirmed_groups(
    cases: list[dict[str, Any]], rows: list[dict[str, Any]], upstream_main: str | None
) -> list[dict[str, Any]]:
    by_head = {row.get("head"): row for row in rows}
    groups = _connected_pr_groups(rows, upstream_main)
    unique = {}
    for case in cases:
        ids = case.get("eligible_positive_ids")
        if case.get("review_status") != "confirmed" or not ids:
            continue
        source_row = by_head.get(case["head"], {})
        group = _pr_group(source_row, groups)
        key = (case.get("repo", _DEFAULT_REPO), tuple(group), tuple(sorted(ids)))
        entry = unique.setdefault(
            key,
            {
                "repo": case.get("repo", _DEFAULT_REPO),
                "pr_group": group,
                "eligible_positive_ids": sorted(ids),
                "heads": [],
                "evidence_refs": [],
            },
        )
        entry["heads"].append(case["head"])
        entry["evidence_refs"].extend(case.get("evidence_refs", []))
    result = []
    for _, value in sorted(unique.items()):
        value["heads"] = sorted(set(value["heads"]))
        value["evidence_refs"] = sorted(set(value["evidence_refs"]))
        result.append(value)
    for index, current in enumerate(result):
        current_ids = set(current["eligible_positive_ids"])
        current_group = tuple(current["pr_group"])
        current["correlated_with"] = [
            other_index
            for other_index, other in enumerate(result)
            if other_index != index
            and tuple(other["pr_group"]) != current_group
            and current_ids.intersection(other["eligible_positive_ids"])
        ]
    return result


def build_report(
    inventory: dict[str, Any],
    evidence_dir: str | Path,
    reviews_file: str | Path | list[dict[str, Any]],
) -> dict[str, Any]:
    """Re-audit evidence and build the machine and human report object."""
    evidence_dir = Path(evidence_dir)
    rows = inventory.get("heads", [])
    if not isinstance(rows, list):
        raise ValueError("inventory heads must be a list")
    if isinstance(reviews_file, list):
        raw_reviews = reviews_file
    else:
        raw_reviews = _read_json(Path(reviews_file), label="reviews")
    reviews = _review_index(raw_reviews)
    reviews_by_head: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for key, review in reviews.items():
        reviews_by_head.setdefault(key[:3], []).append(review)
    replay = _load_replay(evidence_dir)
    selected = _selected_heads(replay, rows)
    chosen_count = replay.get("selected", len(selected))
    if not isinstance(chosen_count, int) or isinstance(chosen_count, bool):
        chosen_count = len(selected)
    chosen_count = max(0, chosen_count)
    selected = selected[:chosen_count]
    attempts = {}
    for item in (
        replay.get("attempts", [])
        if isinstance(replay.get("attempts", []), list)
        else []
    ):
        if (
            isinstance(item, dict)
            and isinstance(item.get("head"), str)
            and item["head"] in selected
        ):
            attempts.setdefault(item["head"], []).append(item)

    cases = []
    case_head_sets = set()
    pr_groups = _connected_pr_groups(rows, inventory.get("upstream_main"))
    for row in rows:
        head = row.get("head")
        if not isinstance(head, str):
            continue
        if row.get("replay_eligible") is not True or head not in selected:
            continue
        pair_dirs = _safe_pair_dirs(evidence_dir, inventory.get("repo", ""), head)
        pair_case = None
        for pair_dir in pair_dirs:
            try:
                pair_data = _read_json(pair_dir / "pair.json", label="pair result")
            except ValueError:
                pair_data = {}
            key = (
                pair_data.get("repo", inventory.get("repo")),
                pair_data.get("base", row.get("base")),
                pair_data.get("head", head),
                "",
            )
            manifest_path = pair_dir / "manifest.json"
            if manifest_path.is_file():
                key = (*key[:3], _sha256(manifest_path.read_bytes()))
            review = reviews.get(key)
            if review is None:
                stale_candidates = reviews_by_head.get(key[:3], [])
                if len(stale_candidates) == 1:
                    review = stale_candidates[0]
            processed = _process_pair(
                row,
                pair_dir,
                review,
                expected_repo=inventory.get("repo"),
                expected_inventory_source_sha256=inventory.get("source_sha256"),
            )
            processed["repo"] = inventory.get("repo")
            if processed.get("status") in {"completed", "no_stable_tests"}:
                pair_case = processed
                break
            if pair_case is None:
                pair_case = processed
        if pair_case is not None:
            pair_case["pr_group"] = _pr_group(row, pr_groups)
            pair_case["evidence_refs"] = [
                path.relative_to(evidence_dir).as_posix() for path in pair_dirs
            ]
            pair_case["repeat_evidence_refs"] = [
                path.relative_to(evidence_dir).as_posix() for path in pair_dirs
            ]
            if head not in case_head_sets:
                cases.append(pair_case)
                case_head_sets.add(head)

    raw_positive_cases = [
        case
        for case in cases
        if case.get("status") == "completed" and case.get("raw_positive_ids")
    ]
    outside_n = sum(
        bool(case.get("unchanged_positive_ids")) for case in raw_positive_cases
    )
    outside_d = len(raw_positive_cases)
    confirmed = _confirmed_groups(cases, rows, inventory.get("upstream_main"))
    confirmed_ids = sorted(
        {test_id for group in confirmed for test_id in group["eligible_positive_ids"]}
    )
    excluded_reasons = Counter()
    replay_status_counts = Counter(case.get("status", "unknown") for case in cases)
    environment_incompatible = sum(
        case.get("status") == "env_incompatible"
        for case in cases
        if case.get("head") in selected
    )
    for row in rows:
        if not row.get("replay_eligible"):
            reason = (
                row.get("provenance_reason") or row.get("ci_reason") or "not_eligible"
            )
            excluded_reasons[reason] += 1
    needs_git = sum(row.get("provenance_reason") == "needs_git" for row in rows)
    started_attempts = [attempt for values in attempts.values() for attempt in values]
    terminal_attempts = {
        head: next(
            (
                attempt
                for attempt in reversed(values)
                if attempt.get("status") in _TERMINAL
                or attempt.get("status") in {"timeout", "batch_deadline"}
            ),
            None,
        )
        for head, values in attempts.items()
    }
    selected_cases = {case["head"]: case for case in cases if case["head"] in selected}
    pending_selected = []
    for head in selected:
        attempt = terminal_attempts.get(head)
        case = selected_cases.get(head)
        if attempt is None:
            pending_selected.append(head)
        elif attempt.get("status") in {"timeout", "batch_deadline", "interrupted"}:
            pending_selected.append(head)
        elif attempt.get("status") in {"completed", "no_stable_tests"}:
            if case is None or case.get("status") not in {
                "completed",
                "no_stable_tests",
            }:
                pending_selected.append(head)
            elif (
                case.get("raw_positive_ids")
                and case.get("review_status") == "pending_review"
            ):
                pending_selected.append(head)
        elif attempt.get("status") == "evidence_invalid":
            pending_selected.append(head)

    open_run_ids = inventory.get("open_run_ids", [])
    capture_status = inventory.get("capture_status", "complete")
    candidates_waiting_git = needs_git > 0
    if capture_status != "complete":
        status = "source_incomplete"
    elif (
        candidates_waiting_git
        or pending_selected
        or (
            selected
            and any(
                attempts.get(head, [])
                and attempts[head][-1].get("status") == "worker_unavailable"
                for head in selected
            )
        )
    ):
        status = "pilot_incomplete"
    elif chosen_count == 0 and open_run_ids:
        status = "awaiting_ci"
    elif chosen_count == 0 and not open_run_ids:
        if int(inventory.get("counts", {}).get("replay_ready", 0)) > 0:
            status = "pilot_incomplete"
        else:
            status = "no_eligible_candidates"
    else:
        status = "pilot_complete"

    durations = [
        float(attempt.get("wall_seconds"))
        for attempt in started_attempts
        if isinstance(attempt.get("wall_seconds"), (int, float))
        and not isinstance(attempt.get("wall_seconds"), bool)
        and attempt.get("status") in _TERMINAL
    ]
    p50 = statistics.median(durations) if durations else None
    p90 = _nearest_rank_p90(durations)
    deferred_heads = sorted(
        row["head"]
        for row in rows
        if row.get("replay_eligible") is True and row.get("head") not in selected
    )
    pending_count = len(deferred_heads) + len(pending_selected)
    if pending_count and len(durations) >= 3:
        forecast = {
            "status": "estimated",
            "n_pending": pending_count,
            "p50_seconds_each": p50,
            "p90_seconds_each": p90,
            "p50_total_seconds": round(pending_count * p50, 3),
            "p90_total_seconds": round(pending_count * p90, 3),
        }
    elif pending_count:
        forecast = {
            "status": "insufficient_timing",
            "n_pending": pending_count,
            "administrative_cap_seconds": pending_count * 300,
        }
    else:
        forecast = {"status": "none", "n_pending": 0}

    cohort = inventory.get("cohort", "unknown")
    summary = {
        "schema_version": 1,
        "repo": inventory.get("repo"),
        "cohort": cohort,
        "status": status,
        "capture_status": capture_status,
        "window": inventory.get("window", {}),
        "snapshot_counts": inventory.get("snapshot_counts", {}),
        "request_errors": inventory.get("request_errors", []),
        "source_sha256": inventory.get("source_sha256"),
        "open_run_ids": sorted(open_run_ids) if isinstance(open_run_ids, list) else [],
        "counts": inventory.get("counts", {}),
        "selected_pairs": chosen_count,
        "started_pairs": len(
            {attempt.get("head") for attempt in started_attempts if attempt.get("head")}
        ),
        "attempt_count": len(started_attempts),
        "completed_pairs": sum(
            case.get("status") in {"completed", "no_stable_tests"} for case in cases
        ),
        "excluded_reasons": dict(sorted(excluded_reasons.items())),
        "replay_status_counts": dict(sorted(replay_status_counts.items())),
        "environment_incompatible": {
            "numerator": environment_incompatible,
            "denominator": chosen_count,
            "fraction": environment_incompatible / chosen_count
            if chosen_count
            else None,
        },
        "needs_git": needs_git,
        "raw_positive_pairs": len(raw_positive_cases),
        "raw_positive_ids": sum(
            len(case.get("raw_positive_ids") or []) for case in raw_positive_cases
        ),
        "confirmed_unique_changes": len(confirmed),
        "confirmed_unique_positive_ids": len(confirmed_ids),
        "confirmed_positive_ids": confirmed_ids,
        "outside_changed_tests": {
            "numerator": outside_n,
            "denominator": outside_d,
            "fraction": outside_n / outside_d if outside_d else None,
        },
        "pending_review": sum(
            case.get("review_status") == "pending_review" for case in cases
        ),
        "deferred_by_design": max(
            0, int(inventory.get("counts", {}).get("replay_ready", 0)) - chosen_count
        ),
        "queue": {
            "needs_git_heads": sorted(
                row["head"]
                for row in rows
                if row.get("provenance_reason") == "needs_git"
            ),
            "pending_selected_heads": sorted(pending_selected),
            "deferred_heads": deferred_heads,
        },
        "timing": {
            "n": len(durations),
            "p50_seconds": p50,
            "p90_nearest_rank_seconds": p90,
        },
        "actual_wall_seconds": replay.get(
            "cumulative_wall_seconds", replay.get("wall_seconds", 0.0)
        ),
        "remaining_forecast": forecast,
        "confirmed_groups": confirmed,
        "cases": cases,
        "replay_summary_sha256": _sha256(
            (evidence_dir / "replay-summary.json").read_bytes()
        )
        if (evidence_dir / "replay-summary.json").is_file()
        else None,
    }
    summary["cohorts"] = {
        cohort: {
            "window_utc": summary["window"],
            "source_sha256": summary["source_sha256"],
            "runs": summary["counts"].get("input_runs", 0),
            "unique_heads": summary["counts"].get("heads", len(rows)),
            "old_heads": summary["counts"].get("already_in_w7_inventory", 0),
            "leads": summary["counts"].get("eligible_test_step", 0),
            "ready_pairs": summary["counts"].get("replay_ready", 0),
            "started_pairs": summary["started_pairs"],
            "attempt_count": summary["attempt_count"],
            "completed_pairs": summary["completed_pairs"],
            "excluded_reasons": summary["excluded_reasons"],
            "replay_status_counts": summary["replay_status_counts"],
            "environment_incompatible": summary["environment_incompatible"],
            "raw_positive_pairs": summary["raw_positive_pairs"],
            "confirmed_unique_changes": summary["confirmed_unique_changes"],
            "outside_changed_tests": summary["outside_changed_tests"],
            "open_run_ids": summary["open_run_ids"],
            "actual_wall_seconds": summary["actual_wall_seconds"],
        }
    }
    return {"summary": summary, "report_markdown": render_markdown(summary)}


def render_markdown(summary: dict[str, Any]) -> str:
    outside = summary["outside_changed_tests"]
    outside_text = (
        "нет наблюдений (0/0)"
        if outside["fraction"] is None
        else f"{outside['numerator']}/{outside['denominator']} ({outside['fraction']:.1%})"
    )
    segments = summary.get("window", {}).get("segments", [])
    if segments:
        window_text = ", ".join(
            f"{segment.get('since')} – {segment.get('until')}" for segment in segments
        )
    else:
        window_text = summary.get("window", {}).get("captured_at_utc") or "not recorded"
    lines = [
        f"# Week 9 Jinja CI pilot · {summary['cohort']}",
        "",
        f"- Status: `{summary['status']}`",
        f"- Window UTC: {window_text}",
        f"- Inventory SHA256: `{summary.get('source_sha256')}`",
        f"- Unique CI heads: {summary['counts'].get('heads', 0)}; replay ready: {summary['counts'].get('replay_ready', 0)}; selected: {summary['selected_pairs']}; completed: {summary['completed_pairs']}",
        f"- Raw positive pairs: {summary['raw_positive_pairs']}; confirmed unique changes: {summary['confirmed_unique_changes']}; confirmed positive IDs: {summary['confirmed_unique_positive_ids']}",
        f"- Full raw-positive pairs with an unchanged test function: {outside_text}",
        f"- Open CI runs: {summary['open_run_ids']}",
        f"- Deferred by design: {summary['deferred_by_design']}",
        f"- Actual replay wall time: {summary.get('actual_wall_seconds', 0.0)} seconds.",
        f"- Replay outcomes: {summary['replay_status_counts']}",
        f"- Environment-incompatible selected pairs: {summary['environment_incompatible']}",
        f"- Queue: {summary['queue']}",
        f"- Timing: n={summary['timing']['n']}, P50={summary['timing']['p50_seconds']}, P90 nearest-rank={summary['timing']['p90_nearest_rank_seconds']} seconds; forecast `{summary['remaining_forecast']['status']}`.",
        "",
        "## Cases",
        "",
        "| Head | PRs | Status | Raw IDs | Unchanged IDs | Confirmed IDs | Review | Evidence |",
        "|---|---:|---|---:|---:|---:|---|---|",
    ]
    for case in summary["cases"]:
        pr_links = ", ".join(
            "[#{}]({})".format(ref["number"], ref["url"])
            for ref in case.get("pr_refs", [])
        )
        run_links = ", ".join(
            "[run]({})".format(ref["url"])
            for ref in case.get("run_refs", [])
            if isinstance(ref, dict) and ref.get("url")
        )
        evidence_links = ", ".join(case.get("evidence_refs", []))
        refs = "; ".join(
            part
            for part in (
                evidence_links,
                f"PR: {pr_links}" if pr_links else "",
                f"CI: {run_links}" if run_links else "",
            )
            if part
        )
        lines.append(
            f"| `{case['head']}` | {case.get('pr_numbers', [])} | `{case['status']}` | "
            f"{len(case.get('raw_positive_ids') or []) if case.get('raw_positive_ids') is not None else 'null'} | "
            f"{len(case.get('unchanged_positive_ids') or []) if case.get('unchanged_positive_ids') is not None else 'null'} | "
            f"{len(case.get('eligible_positive_ids') or []) if case.get('eligible_positive_ids') is not None else 'null'} | "
            f"`{case.get('review_status')}` | {refs} |"
        )
    lines.extend(["", "## Exclusions", ""])
    if summary["excluded_reasons"]:
        lines.extend(
            f"- `{reason}`: {count}"
            for reason, count in summary["excluded_reasons"].items()
        )
    else:
        lines.append("- Нет.")
    lines.append("")
    lines.extend(["## Source errors", ""])
    if summary.get("request_errors"):
        lines.extend(
            f"- `{error.get('endpoint', 'unknown')}` ({error.get('status')}): {error.get('error', 'unspecified')}"
            for error in summary["request_errors"]
        )
    else:
        lines.append("- Нет.")
    lines.append("")
    return "\n".join(lines)


def write_report(result: dict[str, Any], out_dir: str | Path) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for filename, content in (
        (
            "summary.json",
            json.dumps(result["summary"], indent=2, sort_keys=True) + "\n",
        ),
        ("report.md", result["report_markdown"]),
    ):
        temporary = out_dir / f".{filename}.tmp"
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(out_dir / filename)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--reviews", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        inventory = _read_json(args.inventory, label="inventory")
        result = build_report(inventory, args.evidence, args.reviews)
        write_report(result, args.out_dir)
    except (OSError, ValueError) as exc:
        print(f"week9 report: {exc}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                key: value
                for key, value in result["summary"].items()
                if key not in {"cases", "confirmed_groups", "cohorts"}
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
