"""Deterministic offline inventory for the Week 9 Jinja CI pilot."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from typing import Any


EXPECTED_REPO = "pallets/jinja"
EXPECTED_WORKFLOW_ID = 1367522
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_TOX_STEP_RE = re.compile(r"tox\s+run\s+-e\s+py3\.13(?:\s|$)")


def _valid_sha(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not _SHA_RE.fullmatch(value):
        raise ValueError(f"{label} must be a 40-character lowercase SHA")
    return value


def _prior_heads_digest(prior_heads: set[str]) -> str:
    encoded = ("\n".join(sorted(prior_heads)) + ("\n" if prior_heads else "")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _attempt_key(run: dict[str, Any]) -> tuple[int, int]:
    run_id = run.get("id")
    attempt = run.get("run_attempt")
    if not isinstance(run_id, int) or isinstance(run_id, bool) or run_id <= 0:
        raise ValueError("run id must be a positive integer")
    if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt <= 0:
        raise ValueError("run_attempt must be a positive integer")
    return run_id, attempt


def _target_ci_reason(runs: list[dict[str, Any]]) -> str:
    jobs = [job for run in runs for job in run.get("jobs", [])]
    if not jobs:
        return "ci_evidence_unknown"

    target_jobs = [
        job
        for job in jobs
        if job.get("name") == "3.13"
        and any("ubuntu" in str(label).casefold() for label in job.get("labels", []))
    ]
    for job in target_jobs:
        if job.get("conclusion") != "failure":
            continue
        failed_steps = job.get("failed_steps")
        if not isinstance(failed_steps, list) or not failed_steps:
            return "ci_evidence_unknown"
        if any(_TOX_STEP_RE.search(str(step)) for step in failed_steps):
            return "eligible_test_step"

    return "other_job_or_step"


def inventory(
    snapshot: dict[str, Any],
    prior_heads: set[str],
    *,
    source_sha256: str | None = None,
) -> dict[str, Any]:
    """Classify frozen or fresh failure-run metadata without network access.

    ``prior_heads`` must be the exact set loaded from ``prior_heads_file`` in
    the snapshot. Its sorted newline representation is checked against the
    recorded digest before any counts are produced.
    """
    if snapshot.get("repo") != EXPECTED_REPO:
        raise ValueError(f"snapshot repo must be {EXPECTED_REPO}")
    if snapshot.get("workflow_id") != EXPECTED_WORKFLOW_ID:
        raise ValueError(f"snapshot workflow_id must be {EXPECTED_WORKFLOW_ID}")
    if not isinstance(prior_heads, set):
        raise ValueError("prior_heads must be a set")

    for sha in prior_heads:
        _valid_sha(sha, label="prior head SHA")
    recorded_digest = snapshot.get("prior_heads_sha256")
    if not isinstance(recorded_digest, str) or not re.fullmatch(
        r"[0-9a-f]{64}", recorded_digest
    ):
        raise ValueError("prior heads SHA256 must be 64 lowercase hex characters")
    if _prior_heads_digest(prior_heads) != recorded_digest:
        raise ValueError("prior heads SHA256 does not match prior heads content")

    raw_runs = snapshot.get("runs")
    if not isinstance(raw_runs, list):
        raise ValueError("snapshot runs must be a list")

    by_attempt: dict[tuple[int, int], dict[str, Any]] = {}
    for run in raw_runs:
        if not isinstance(run, dict):
            raise ValueError("each run must be an object")
        run_id, attempt = _attempt_key(run)
        sha = _valid_sha(run.get("head_sha"), label="head SHA")
        if not isinstance(run.get("created_at"), str) or not run["created_at"]:
            raise ValueError("run created_at must be a non-empty string")
        if run.get("event") != "pull_request":
            raise ValueError("runs must belong to the pull_request event")
        if not isinstance(run.get("conclusion"), str):
            raise ValueError("run conclusion must be a string")
        key = (run_id, attempt)
        previous = by_attempt.get(key)
        if previous is not None and previous != run:
            raise ValueError(f"conflicting duplicate run attempt {run_id}/{attempt}")
        by_attempt[key] = run

    latest_by_id: dict[int, tuple[int, dict[str, Any]]] = {}
    for (run_id, attempt), run in by_attempt.items():
        current = latest_by_id.get(run_id)
        if current is None or attempt > current[0]:
            latest_by_id[run_id] = (attempt, run)
        elif run["head_sha"] != current[1]["head_sha"]:
            raise ValueError(f"run {run_id} has different head SHAs across attempts")

    latest_runs = [value[1] for value in latest_by_id.values()]
    by_head: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for run in latest_runs:
        by_head[run["head_sha"]].append(run)

    rows: list[dict[str, Any]] = []
    reason_counts = {
        "already_in_w7_inventory": 0,
        "eligible_test_step": 0,
        "ci_evidence_unknown": 0,
        "other_job_or_step": 0,
    }
    for sha, runs in sorted(by_head.items()):
        runs.sort(
            key=lambda item: (item["created_at"], item["id"], item["run_attempt"])
        )
        if sha in prior_heads:
            ci_reason = "already_in_w7_inventory"
        else:
            ci_reason = _target_ci_reason(runs)
        reason_counts[ci_reason] += 1
        representative = runs[-1]
        rows.append(
            {
                "head": sha,
                "run_refs": [
                    {
                        "id": run["id"],
                        "run_attempt": run["run_attempt"],
                        "url": run.get("html_url"),
                    }
                    for run in runs
                ],
                "representative_run_id": representative["id"],
                "representative_run_attempt": representative["run_attempt"],
                "representative_created_at": representative["created_at"],
                "ci_reason": ci_reason,
                "provenance_reason": None,
                "pr_numbers": [],
                "base": None,
                "head_kind": None,
                "replay_eligible": False,
            }
        )

    counts = {
        "input_runs": len(raw_runs),
        "observed_attempts": len(by_attempt),
        "heads": len(rows),
        "already_in_w7_inventory": reason_counts["already_in_w7_inventory"],
        "new_heads": len(rows) - reason_counts["already_in_w7_inventory"],
        "eligible_test_step": reason_counts["eligible_test_step"],
        "ci_evidence_unknown": reason_counts["ci_evidence_unknown"],
        "other_job_or_step": reason_counts["other_job_or_step"],
        "replay_ready": 0,
    }
    source_bytes = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()
    if source_sha256 is None:
        source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    elif not re.fullmatch(r"[0-9a-f]{64}", source_sha256):
        raise ValueError("source_sha256 must be 64 lowercase hex characters")
    return {
        "schema_version": 1,
        "repo": EXPECTED_REPO,
        "cohort": snapshot.get("cohort", "planning_backfill"),
        "source_sha256": source_sha256,
        "counts": counts,
        "heads": rows,
    }
