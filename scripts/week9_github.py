"""Bounded GitHub Actions discovery and provenance capture for Week 9."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlencode

from week9_inventory import EXPECTED_REPO, EXPECTED_WORKFLOW_ID, inventory


MAX_REQUESTS = 100
MAX_SECONDS = 300
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_HTTP_RE = re.compile(r"HTTP\s+(\d{3})", re.IGNORECASE)
_SECRET_RE = re.compile(r"(?:gh[opsu]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})")


class ApiError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        partial: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.partial = partial or []


def _now_utc() -> str:
    return (
        datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    )


def _parse_utc(value: str, *, label: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a UTC ISO timestamp")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"{label} must be a UTC ISO timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ValueError(f"{label} must use the UTC timezone")
    return parsed.astimezone(timezone.utc)


def _format_utc(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _append_query(path: str, params: dict[str, Any]) -> str:
    separator = "&" if "?" in path else "?"
    return f"{path}{separator}{urlencode(params)}"


class GitHubClient:
    """Small injectable client with hard request and elapsed-time ceilings."""

    def __init__(
        self,
        fetch: Callable[[str], dict[str, Any] | list[dict[str, Any]]] | None = None,
        *,
        max_requests: int = MAX_REQUESTS,
        deadline_s: float = MAX_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
        clock: Callable[[], str] = _now_utc,
    ) -> None:
        if max_requests < 1 or deadline_s <= 0:
            raise ValueError("request and time budgets must be positive")
        self.fetch = fetch or self._gh_fetch
        self.max_requests = min(max_requests, MAX_REQUESTS)
        self.deadline_s = min(deadline_s, MAX_SECONDS)
        self.monotonic = monotonic
        self.clock = clock
        self.started = monotonic()
        self.request_log: list[dict[str, Any]] = []

    def _gh_fetch(self, endpoint: str) -> dict[str, Any] | list[dict[str, Any]]:
        remaining = self.deadline_s - (self.monotonic() - self.started)
        if remaining <= 0:
            raise ApiError("request time budget exhausted")
        try:
            result = subprocess.run(
                ["gh", "api", endpoint],
                check=True,
                capture_output=True,
                text=True,
                timeout=remaining,
            )
        except subprocess.TimeoutExpired as exc:
            raise ApiError(f"gh api timed out for {endpoint}") from exc
        except subprocess.CalledProcessError as exc:
            details = _SECRET_RE.sub("<redacted>", (exc.stderr or "").strip())
            status_match = _HTTP_RE.search(details)
            status = int(status_match.group(1)) if status_match else None
            raise ApiError(
                details or f"gh api failed for {endpoint}", status=status
            ) from exc
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise ApiError(f"gh api returned invalid JSON for {endpoint}") from exc
        if not isinstance(data, (dict, list)):
            raise ApiError(f"gh api returned an unexpected response for {endpoint}")
        return data

    def get(self, endpoint: str) -> dict[str, Any] | list[dict[str, Any]]:
        elapsed = self.monotonic() - self.started
        if elapsed >= self.deadline_s:
            raise ApiError("request time budget exhausted")
        if len(self.request_log) >= self.max_requests:
            raise ApiError("request count budget exhausted")
        record = {
            "endpoint": endpoint,
            "requested_at_utc": self.clock(),
            "status": "pending",
        }
        self.request_log.append(record)
        try:
            response = self.fetch(endpoint)
        except ApiError as exc:
            record["status"] = "error"
            record["http_status"] = exc.status
            raise
        except (
            Exception
        ) as exc:  # keep unexpected transport failures in the audit trail
            record["status"] = "error"
            raise ApiError(
                f"request failed for {endpoint}: {type(exc).__name__}"
            ) from exc
        record["status"] = "ok"
        return response

    def pages(self, endpoint: str, collection_key: str) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        page = 1
        while True:
            page_endpoint = _append_query(endpoint, {"per_page": 100, "page": page})
            try:
                response = self.get(page_endpoint)
            except ApiError as exc:
                raise ApiError(str(exc), status=exc.status, partial=collected) from exc
            if isinstance(response, list):
                items = response
            else:
                items = response.get(collection_key)
            if not isinstance(items, list):
                raise ApiError(
                    f"response for {page_endpoint} lacks list {collection_key}"
                )
            if not all(isinstance(item, dict) for item in items):
                raise ApiError(f"response for {page_endpoint} has non-object items")
            collected.extend(items)
            if len(items) < 100:
                return collected
            page += 1


def _request_error(endpoint: str, error: ApiError) -> dict[str, Any]:
    message = _SECRET_RE.sub("<redacted>", str(error))
    return {"endpoint": endpoint, "status": error.status, "error": message}


def _run_record(raw: dict[str, Any]) -> dict[str, Any]:
    run_id = raw.get("id")
    attempt = raw.get("run_attempt", 1)
    head_sha = raw.get("head_sha")
    if not isinstance(run_id, int) or run_id <= 0:
        raise ValueError("GitHub Actions run has an invalid id")
    if not isinstance(attempt, int) or attempt <= 0:
        raise ValueError("GitHub Actions run has an invalid run_attempt")
    if not isinstance(head_sha, str) or not _SHA_RE.fullmatch(head_sha):
        raise ValueError("GitHub Actions run has an invalid head SHA")
    created_at = raw.get("created_at")
    _parse_utc(created_at, label="run created_at")
    pull_refs = []
    for pull in raw.get("pull_requests", []):
        if isinstance(pull, dict) and isinstance(pull.get("number"), int):
            pull_refs.append({"number": pull["number"]})
    return {
        "id": run_id,
        "run_attempt": attempt,
        "head_sha": head_sha,
        "created_at": created_at,
        "event": raw.get("event"),
        "status": raw.get("status"),
        "conclusion": raw.get("conclusion"),
        "html_url": raw.get("html_url"),
        "pull_requests": sorted(pull_refs, key=lambda item: item["number"]),
    }


def _latest_attempts(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    latest: dict[int, dict[str, Any]] = {}
    head_by_id: dict[int, str] = {}
    for run in runs:
        previous_sha = head_by_id.setdefault(run["id"], run["head_sha"])
        if previous_sha != run["head_sha"]:
            raise ValueError(f"run {run['id']} has different head SHAs across attempts")
        current = latest.get(run["id"])
        if current is None or run["run_attempt"] > current["run_attempt"]:
            latest[run["id"]] = run
        elif run["run_attempt"] == current["run_attempt"] and run != current:
            raise ValueError(
                f"conflicting duplicate run {run['id']}/{run['run_attempt']}"
            )
    return sorted(
        latest.values(),
        key=lambda item: (item["created_at"], item["id"], item["run_attempt"]),
    )


def _jobs_for_run(
    client: GitHubClient,
    run: dict[str, Any],
    request_errors: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    endpoint = (
        f"repos/{EXPECTED_REPO}/actions/runs/{run['id']}/attempts/"
        f"{run['run_attempt']}/jobs"
    )
    try:
        jobs = client.pages(endpoint, "jobs")
    except ApiError as exc:
        request_errors.append(_request_error(endpoint, exc))
        jobs = exc.partial
    normalized = []
    for job in jobs:
        steps = job.get("steps") or []
        normalized.append(
            {
                "id": job.get("id"),
                "name": job.get("name"),
                "labels": job.get("labels") or [],
                "conclusion": job.get("conclusion"),
                "failed_steps": [
                    step.get("name")
                    for step in steps
                    if isinstance(step, dict) and step.get("conclusion") == "failure"
                ],
            }
        )
    return normalized


def _pr_summary(
    number: int,
    metadata: dict[str, Any],
    commit_shas: list[str],
    commits_complete: bool,
    candidate_sha: str,
) -> dict[str, Any]:
    base = metadata.get("base") or {}
    head = metadata.get("head") or {}
    base_repo = base.get("repo") or {}
    labels = metadata.get("labels") or []
    association = "head" if head.get("sha") == candidate_sha else "not_in_pr"
    if association != "head" and commits_complete and candidate_sha in commit_shas:
        association = "commit_member"
    return {
        "number": number,
        "title": metadata.get("title"),
        "state": metadata.get("state"),
        "html_url": metadata.get("html_url"),
        "labels": sorted(
            label.get("name", "") for label in labels if isinstance(label, dict)
        ),
        "base_repo": base_repo.get("full_name"),
        "base_ref": base.get("ref"),
        "base_sha": base.get("sha"),
        "head_sha": head.get("sha"),
        "commit_shas": commit_shas,
        "commits_complete": commits_complete,
        "association": association,
    }


def _probe_candidate(
    candidate_sha: str,
    candidate_runs: list[dict[str, Any]],
    client: GitHubClient,
    request_errors: list[dict[str, Any]],
) -> dict[str, Any]:
    numbers = sorted(
        {
            ref["number"]
            for run in candidate_runs
            for ref in run.get("pull_requests", [])
            if isinstance(ref.get("number"), int)
        }
    )
    source_endpoint = None
    if not numbers:
        source_endpoint = f"repos/{EXPECTED_REPO}/commits/{candidate_sha}/pulls"
        try:
            associated = client.pages(source_endpoint, "pulls")
        except ApiError as exc:
            request_errors.append(_request_error(source_endpoint, exc))
            associated = exc.partial
        numbers = sorted(
            {
                pull["number"]
                for pull in associated
                if isinstance(pull.get("number"), int)
            }
        )

    pulls = []
    for number in numbers:
        endpoint = f"repos/{EXPECTED_REPO}/pulls/{number}"
        try:
            metadata = client.get(endpoint)
            if not isinstance(metadata, dict):
                raise ApiError(f"unexpected PR response for {endpoint}")
        except ApiError as exc:
            request_errors.append(_request_error(endpoint, exc))
            continue
        commits_endpoint = f"repos/{EXPECTED_REPO}/pulls/{number}/commits"
        try:
            commits = client.pages(commits_endpoint, "commits")
            complete = True
        except ApiError as exc:
            request_errors.append(_request_error(commits_endpoint, exc))
            commits = exc.partial
            complete = False
        commit_shas = [
            commit["sha"] for commit in commits if isinstance(commit.get("sha"), str)
        ]
        pulls.append(
            _pr_summary(number, metadata, commit_shas, complete, candidate_sha)
        )

    return {
        "source_endpoint": source_endpoint,
        "commit_pull_numbers": numbers,
        "pull_matches": pulls,
    }


def collect_snapshot(
    *,
    since: str,
    until: str,
    prior_heads: set[str],
    client: GitHubClient,
    previous_snapshot: dict[str, Any] | None = None,
    captured_at: str | None = None,
) -> dict[str, Any]:
    """Capture one bounded interval, including open-run carry-over and provenance."""
    since_dt = _parse_utc(since, label="since")
    until_dt = _parse_utc(until, label="until")
    if until_dt <= since_dt:
        raise ValueError("until must be after since")
    captured_at = captured_at or _now_utc()
    _parse_utc(captured_at, label="captured_at")
    if not isinstance(prior_heads, set) or any(
        not isinstance(sha, str) or not _SHA_RE.fullmatch(sha) for sha in prior_heads
    ):
        raise ValueError("prior_heads must contain only full lowercase SHA values")

    request_errors: list[dict[str, Any]] = []
    previous_incomplete = bool(
        previous_snapshot and previous_snapshot.get("capture_status") != "complete"
    )
    if (
        previous_snapshot
        and previous_snapshot.get("since")
        and previous_snapshot.get("until")
    ):
        previous_since = _parse_utc(previous_snapshot["since"], label="previous since")
        previous_until = _parse_utc(previous_snapshot["until"], label="previous until")
        expected_since = previous_since if previous_incomplete else previous_until
        if since_dt != expected_since or (
            previous_incomplete and until_dt != previous_until
        ):
            raise ValueError(
                "window must resume the previous interval or start at its until"
            )
    runs_endpoint = (
        f"repos/{EXPECTED_REPO}/actions/workflows/{EXPECTED_WORKFLOW_ID}/runs"
    )
    runs_query = _append_query(
        runs_endpoint,
        {
            "event": "pull_request",
            "created": f"{_format_utc(since_dt)}..{_format_utc(until_dt)}",
        },
    )
    try:
        raw_runs = client.pages(runs_query, "workflow_runs")
    except ApiError as exc:
        request_errors.append(_request_error(runs_query, exc))
        raw_runs = exc.partial

    normalized_runs = []
    for raw in raw_runs:
        try:
            run = _run_record(raw)
        except ValueError as exc:
            request_errors.append(
                {"endpoint": runs_query, "status": None, "error": str(exc)}
            )
            continue
        created = _parse_utc(run["created_at"], label="run created_at")
        if run["event"] == "pull_request" and since_dt < created <= until_dt:
            run["window_created_at"] = run["created_at"]
            normalized_runs.append(run)

    previous_runs = []
    previous_by_id = {}
    if previous_snapshot:
        for raw in previous_snapshot.get("observed_runs", []):
            try:
                run = _run_record(raw)
            except ValueError:
                continue
            run["window_created_at"] = raw.get(
                "window_created_at", raw.get("created_at")
            )
            previous_by_id[run["id"]] = run
            previous_runs.append(run)

    for run in normalized_runs:
        previous = previous_by_id.get(run["id"])
        if previous:
            run["created_at"] = previous["created_at"]
            run["window_created_at"] = previous.get(
                "window_created_at", previous["created_at"]
            )

    for run_id in sorted(set((previous_snapshot or {}).get("open_run_ids", []))):
        endpoint = f"repos/{EXPECTED_REPO}/actions/runs/{run_id}"
        try:
            raw = client.get(endpoint)
            if not isinstance(raw, dict):
                raise ApiError(f"unexpected run response for {endpoint}")
            run = _run_record(raw)
            previous = previous_by_id.get(run_id)
            if previous:
                run["created_at"] = previous["created_at"]
            run["window_created_at"] = previous_by_id.get(run_id, {}).get(
                "window_created_at", run["created_at"]
            )
            normalized_runs.append(run)
        except (ApiError, ValueError) as exc:
            api_error = exc if isinstance(exc, ApiError) else ApiError(str(exc))
            request_errors.append(_request_error(endpoint, api_error))

    deduplicated: dict[tuple[int, int], dict[str, Any]] = {}
    for run in previous_runs + normalized_runs:
        key = (run["id"], run["run_attempt"])
        current = deduplicated.get(key)
        if current and (
            current["head_sha"] != run["head_sha"]
            or current["created_at"] != run["created_at"]
        ):
            request_errors.append(
                {
                    "endpoint": "run deduplication",
                    "status": None,
                    "error": f"conflicting run data for {key}",
                }
            )
            continue
        if current is None or run.get("status") == "completed":
            deduplicated[key] = run
    observed_runs = sorted(
        deduplicated.values(),
        key=lambda item: (item["created_at"], item["id"], item["run_attempt"]),
    )
    try:
        latest_runs = _latest_attempts(observed_runs)
    except ValueError as exc:
        request_errors.append(
            {"endpoint": "run attempts", "status": None, "error": str(exc)}
        )
        sha_sets: dict[int, set[str]] = {}
        for run in observed_runs:
            sha_sets.setdefault(run["id"], set()).add(run["head_sha"])
        conflicting_ids = {run_id for run_id, shas in sha_sets.items() if len(shas) > 1}
        latest_runs = _latest_attempts(
            [run for run in observed_runs if run["id"] not in conflicting_ids]
        )

    push_endpoint = (
        f"repos/{EXPECTED_REPO}/actions/workflows/{EXPECTED_WORKFLOW_ID}/runs"
    )
    push_query = _append_query(
        push_endpoint,
        {
            "event": "push",
            "branch": "main",
            "created": f"{_format_utc(since_dt)}..{_format_utc(until_dt)}",
        },
    )
    try:
        push_runs = client.pages(push_query, "workflow_runs")
        push_count = sum(
            1
            for run in push_runs
            if isinstance(run.get("created_at"), str)
            and since_dt
            < _parse_utc(run["created_at"], label="push created_at")
            <= until_dt
        )
    except ApiError as exc:
        request_errors.append(_request_error(push_query, exc))
        push_count = len(exc.partial)
    except ValueError as exc:
        request_errors.append(
            {"endpoint": push_query, "status": None, "error": str(exc)}
        )
        push_count = 0

    main_endpoint = f"repos/{EXPECTED_REPO}/commits/main"
    try:
        main_response = client.get(main_endpoint)
        upstream_main = (
            main_response.get("sha") if isinstance(main_response, dict) else None
        )
        if not isinstance(upstream_main, str) or not _SHA_RE.fullmatch(upstream_main):
            raise ApiError(f"invalid main SHA returned by {main_endpoint}")
    except ApiError as exc:
        request_errors.append(_request_error(main_endpoint, exc))
        upstream_main = None

    failure_runs = [
        run
        for run in latest_runs
        if run.get("status") == "completed" and run.get("conclusion") == "failure"
    ]
    inventory_runs = []
    for run in failure_runs:
        item = {
            key: run.get(key)
            for key in (
                "id",
                "run_attempt",
                "head_sha",
                "created_at",
                "event",
                "conclusion",
                "html_url",
            )
        }
        if run["head_sha"] not in prior_heads:
            item["jobs"] = _jobs_for_run(client, run, request_errors)
        inventory_runs.append(item)

    prior_bytes = (
        "\n".join(sorted(prior_heads)) + ("\n" if prior_heads else "")
    ).encode()
    snapshot: dict[str, Any] = {
        "schema_version": 1,
        "repo": EXPECTED_REPO,
        "workflow_id": EXPECTED_WORKFLOW_ID,
        "cohort": "fresh_ci",
        "since": _format_utc(since_dt),
        "until": _format_utc(until_dt),
        "captured_at_utc": _format_utc(_parse_utc(captured_at, label="captured_at")),
        "capture_status": "complete",
        "request_errors": request_errors,
        "request_log": list(client.request_log),
        "open_run_ids": sorted(
            run["id"] for run in latest_runs if run.get("status") != "completed"
        ),
        "observed_runs": observed_runs,
        "runs": inventory_runs,
        "visible_main_push_runs": push_count,
        "upstream_main": upstream_main,
        "prior_inventory_main": upstream_main,
        "prior_heads_file": "jinja-w7-inventory-shas.txt",
        "prior_heads_sha256": hashlib.sha256(prior_bytes).hexdigest(),
        "query": runs_query,
        "push_query": push_query,
        "jobs_query": f"repos/{EXPECTED_REPO}/actions/runs/{{id}}/attempts/{{run_attempt}}/jobs?per_page=100",
        "provenance_probes": {},
        "previous_snapshot_incomplete": previous_incomplete,
    }

    try:
        provisional = inventory(snapshot, prior_heads)
    except ValueError as exc:
        request_errors.append(
            {"endpoint": "offline inventory", "status": None, "error": str(exc)}
        )
        provisional = {"heads": []}
    for lead in provisional["heads"]:
        if lead["ci_reason"] != "eligible_test_step":
            continue
        candidate = lead["head"]
        related_runs = [run for run in latest_runs if run["head_sha"] == candidate]
        snapshot["provenance_probes"][candidate] = _probe_candidate(
            candidate, related_runs, client, request_errors
        )

    snapshot["request_log"] = list(client.request_log)
    snapshot["request_errors"] = request_errors
    if request_errors or previous_incomplete:
        snapshot["capture_status"] = "source_incomplete"
    current_segment = {
        "since": _format_utc(since_dt),
        "until": _format_utc(until_dt),
    }
    if previous_snapshot:
        previous_segments = previous_snapshot.get("window_segments")
        if not isinstance(previous_segments, list):
            previous_segments = []
            if previous_snapshot.get("since") and previous_snapshot.get("until"):
                previous_segments.append(
                    {
                        "since": previous_snapshot["since"],
                        "until": previous_snapshot["until"],
                    }
                )
        window_segments = list(previous_segments)
        if previous_incomplete:
            if window_segments:
                window_segments[-1] = current_segment
            else:
                window_segments.append(current_segment)
        else:
            window_segments.append(current_segment)
    else:
        window_segments = [current_segment]
    snapshot["window_segments"] = window_segments
    snapshot["counts"] = {
        "observed_runs": len(observed_runs),
        "completed_runs": sum(run.get("status") == "completed" for run in latest_runs),
        "failure_runs": len(failure_runs),
        "open_runs": len(snapshot["open_run_ids"]),
        "push_main_runs": push_count,
        "requests": len(client.request_log),
    }
    return snapshot
