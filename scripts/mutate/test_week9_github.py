from urllib.parse import parse_qs, urlsplit

import pytest

from week9_github import ApiError, GitHubClient, collect_snapshot
import week9_ci


HEAD = "a" * 40
BASE = "b" * 40
MAIN = "c" * 40


class FakeGitHub:
    def __init__(
        self, *, runs=None, failures=None, extra=None, pr_head=None, commits=None
    ):
        self.runs = runs or []
        self.failures = failures or {}
        self.extra = extra or {}
        self.pr_head = pr_head or "d" * 40
        self.commits = commits or [HEAD]
        self.requests = []

    def fetch(self, endpoint):
        self.requests.append(endpoint)
        parsed = urlsplit(endpoint)
        query = parse_qs(parsed.query)
        page = int(query.get("page", ["1"])[0])
        for marker, failure in self.failures.items():
            if marker in endpoint:
                raise failure

        if "/actions/workflows/1367522/runs" in parsed.path:
            matching = self.runs
            start = (page - 1) * 100
            return {"workflow_runs": matching[start : start + 100]}
        if parsed.path.endswith("/actions/runs"):
            return {"workflow_runs": []}
        if parsed.path.endswith("/commits/main"):
            return {"sha": MAIN}
        if "/attempts/" in parsed.path and parsed.path.endswith("/jobs"):
            return {
                "jobs": [
                    {
                        "id": 7,
                        "name": "3.13",
                        "labels": ["ubuntu-latest"],
                        "conclusion": "failure",
                        "steps": [
                            {
                                "name": "Run uv run --locked tox run -e py3.13",
                                "conclusion": "failure",
                            }
                        ],
                    }
                ]
            }
        if parsed.path.endswith(f"/commits/{HEAD}/pulls"):
            return [{"number": 7}]
        if parsed.path.endswith("/pulls/7"):
            return {
                "number": 7,
                "title": "Fix regression",
                "state": "closed",
                "html_url": "https://github.com/pallets/jinja/pull/7",
                "base": {
                    "ref": "main",
                    "sha": BASE,
                    "repo": {"full_name": "pallets/jinja"},
                },
                "head": {"sha": self.pr_head},
                "labels": [],
            }
        if parsed.path.endswith("/pulls/7/commits"):
            return [{"sha": sha} for sha in self.commits]
        if "/actions/runs/" in parsed.path:
            return self.extra.get(endpoint, self.extra.get(parsed.path.lstrip("/"), {}))
        return self.extra.get(endpoint, [])


def _run(
    run_id=1,
    *,
    attempt=1,
    sha=HEAD,
    status="completed",
    conclusion="failure",
    created_at="2026-12-02T01:00:00Z",
    pull_requests=None,
):
    return {
        "id": run_id,
        "run_attempt": attempt,
        "head_sha": sha,
        "created_at": created_at,
        "event": "pull_request",
        "status": status,
        "conclusion": conclusion,
        "html_url": f"https://github.com/pallets/jinja/actions/runs/{run_id}",
        "pull_requests": pull_requests or [],
    }


def test_pages_include_every_page_and_allow_duplicate_for_downstream_deduplication():
    pages = []
    for page in range(1, 3):
        rows = (
            [{"n": index} for index in range(100)]
            if page == 1
            else [{"n": 99}, {"n": 100}]
        )
        pages.append({"items": rows})
    client = GitHubClient(
        fetch=lambda endpoint: pages[
            int(parse_qs(urlsplit(endpoint).query)["page"][0]) - 1
        ]
    )

    result = client.pages("repos/pallets/jinja/example", "items")

    assert len(result) == 102
    assert len(client.request_log) == 2


def test_request_budget_stops_before_starting_a_second_page():
    ticks = [0.0]

    def fetch(endpoint):
        ticks[0] = 301.0
        return {"items": [{"n": index} for index in range(100)]}

    client = GitHubClient(fetch=fetch, max_requests=1, monotonic=lambda: ticks[0])

    with pytest.raises(ApiError, match="time budget exhausted") as error:
        client.pages("repos/pallets/jinja/example", "items")

    assert len(error.value.partial) == 100
    assert len(client.request_log) == 1


def test_fresh_snapshot_collects_jobs_provenance_and_main_pin():
    fake = FakeGitHub(runs=[_run()])
    client = GitHubClient(fetch=fake.fetch)

    result = collect_snapshot(
        since="2026-12-01T20:45:34Z",
        until="2026-12-02T02:00:00Z",
        prior_heads=set(),
        client=client,
        captured_at="2026-12-02T02:00:00Z",
    )

    assert result["capture_status"] == "complete"
    assert "status=" not in fake.requests[0]
    assert result["upstream_main"] == MAIN
    assert result["counts"]["observed_runs"] == 1
    assert len(result["runs"]) == 1
    assert result["runs"][0]["jobs"][0]["failed_steps"] == [
        "Run uv run --locked tox run -e py3.13"
    ]
    assert (
        result["provenance_probes"][HEAD]["pull_matches"][0]["association"]
        == "commit_member"
    )


def test_single_commit_pr_head_is_confirmed_as_pr_tip():
    fake = FakeGitHub(runs=[_run()], pr_head=HEAD, commits=[HEAD])
    result = collect_snapshot(
        since="2026-12-01T20:45:34Z",
        until="2026-12-02T02:00:00Z",
        prior_heads=set(),
        client=GitHubClient(fetch=fake.fetch),
        captured_at="2026-12-02T02:00:00Z",
    )
    from week9_inventory import inventory

    inventory_result = inventory(result, set())

    assert result["provenance_probes"][HEAD]["pull_matches"][0]["association"] == "head"
    assert inventory_result["heads"][0]["provenance_reason"] == "needs_git"
    assert inventory_result["heads"][0]["head_kind"] == "pr_tip"


def test_open_run_created_before_window_is_carried_until_completed_after_rerun():
    earlier = _run(
        status="in_progress", conclusion=None, created_at="2026-12-01T18:00:00Z"
    )
    fake = FakeGitHub(extra={"repos/pallets/jinja/actions/runs/1": _run(attempt=2)})
    client = GitHubClient(fetch=fake.fetch)

    result = collect_snapshot(
        since="2026-12-01T20:45:34Z",
        until="2026-12-02T02:00:00Z",
        prior_heads=set(),
        previous_snapshot={
            "capture_status": "complete",
            "open_run_ids": [1],
            "observed_runs": [earlier],
        },
        client=client,
        captured_at="2026-12-02T02:00:00Z",
    )

    assert result["capture_status"] == "complete"
    assert result["observed_runs"][0]["created_at"] == "2026-12-01T18:00:00Z"
    assert result["observed_runs"][0]["window_created_at"] == "2026-12-01T18:00:00Z"
    assert result["open_run_ids"] == []
    assert len([run for run in result["runs"] if run["id"] == 1]) == 1
    assert result["runs"][0]["run_attempt"] == 2
    assert result["counts"]["observed_runs"] == 2
    assert any("actions/runs/1" in endpoint for endpoint in fake.requests)


def test_run_pr_reference_avoids_commit_discovery_but_checks_pr_metadata():
    fake = FakeGitHub(runs=[_run(pull_requests=[{"number": 7}])])
    result = collect_snapshot(
        since="2026-12-01T20:45:34Z",
        until="2026-12-02T02:00:00Z",
        prior_heads=set(),
        client=GitHubClient(fetch=fake.fetch),
        captured_at="2026-12-02T02:00:00Z",
    )

    assert result["provenance_probes"][HEAD]["commit_pull_numbers"] == [7]
    assert not any(f"/commits/{HEAD}/pulls" in endpoint for endpoint in fake.requests)


def test_empty_window_is_complete_and_distinct_from_source_failure():
    fake = FakeGitHub()
    result = collect_snapshot(
        since="2026-12-01T20:45:34Z",
        until="2026-12-02T02:00:00Z",
        prior_heads=set(),
        client=GitHubClient(fetch=fake.fetch),
        captured_at="2026-12-02T02:00:00Z",
    )

    assert result["capture_status"] == "complete"
    assert result["observed_runs"] == []
    assert result["request_errors"] == []


def test_window_is_since_exclusive_and_until_inclusive():
    fake = FakeGitHub(
        runs=[
            _run(
                run_id=1,
                status="completed",
                conclusion="success",
                created_at="2026-12-01T20:45:34Z",
            ),
            _run(
                run_id=2,
                status="completed",
                conclusion="success",
                created_at="2026-12-02T02:00:00Z",
            ),
            _run(
                run_id=3,
                status="completed",
                conclusion="success",
                created_at="2026-12-02T02:00:01Z",
            ),
        ]
    )

    result = collect_snapshot(
        since="2026-12-01T20:45:34Z",
        until="2026-12-02T02:00:00Z",
        prior_heads=set(),
        client=GitHubClient(fetch=fake.fetch),
        captured_at="2026-12-02T02:00:00Z",
    )

    assert [run["id"] for run in result["observed_runs"]] == [2]


def test_api_failure_keeps_partial_snapshot_marked_source_incomplete():
    error = ApiError("HTTP 403", status=403)
    fake = FakeGitHub(failures={"event=pull_request": error})
    result = collect_snapshot(
        since="2026-12-01T20:45:34Z",
        until="2026-12-02T02:00:00Z",
        prior_heads=set(),
        client=GitHubClient(fetch=fake.fetch),
        captured_at="2026-12-02T02:00:00Z",
    )

    assert result["capture_status"] == "source_incomplete"
    assert result["request_errors"][0]["status"] == 403
    assert result["runs"] == []


def test_since_until_must_be_ordered_utc_timestamps():
    with pytest.raises(ValueError, match="until must be after since"):
        collect_snapshot(
            since="2026-12-02T02:00:00Z",
            until="2026-12-02T01:00:00Z",
            prior_heads=set(),
            client=GitHubClient(fetch=lambda endpoint: {}),
            captured_at="2026-12-02T02:00:00Z",
        )


def test_previous_incomplete_snapshot_remains_incomplete():
    fake = FakeGitHub()
    result = collect_snapshot(
        since="2026-12-01T20:45:34Z",
        until="2026-12-02T02:00:00Z",
        prior_heads=set(),
        previous_snapshot={
            "capture_status": "source_incomplete",
            "open_run_ids": [],
            "observed_runs": [],
        },
        client=GitHubClient(fetch=fake.fetch),
        captured_at="2026-12-02T02:00:00Z",
    )

    assert result["capture_status"] == "source_incomplete"
    assert result["previous_snapshot_incomplete"] is True


def test_next_complete_snapshot_must_begin_at_previous_until():
    with pytest.raises(ValueError, match="start at its until"):
        collect_snapshot(
            since="2026-12-01T21:00:00Z",
            until="2026-12-02T02:00:00Z",
            prior_heads=set(),
            previous_snapshot={
                "capture_status": "complete",
                "since": "2026-12-01T20:00:00Z",
                "until": "2026-12-01T22:00:00Z",
                "open_run_ids": [],
                "observed_runs": [],
            },
            client=GitHubClient(fetch=lambda endpoint: {}),
            captured_at="2026-12-02T02:00:00Z",
        )


def test_contiguous_complete_snapshots_retain_all_window_segments():
    fake = FakeGitHub()
    result = collect_snapshot(
        since="2026-12-02T12:00:00Z",
        until="2026-12-02T18:00:00Z",
        prior_heads=set(),
        previous_snapshot={
            "capture_status": "complete",
            "since": "2026-12-02T06:00:00Z",
            "until": "2026-12-02T12:00:00Z",
            "window_segments": [
                {"since": "2026-12-02T00:00:00Z", "until": "2026-12-02T06:00:00Z"},
                {"since": "2026-12-02T06:00:00Z", "until": "2026-12-02T12:00:00Z"},
            ],
            "open_run_ids": [],
            "observed_runs": [],
        },
        client=GitHubClient(fetch=fake.fetch),
        captured_at="2026-12-02T18:00:00Z",
    )

    assert result["window_segments"] == [
        {"since": "2026-12-02T00:00:00Z", "until": "2026-12-02T06:00:00Z"},
        {"since": "2026-12-02T06:00:00Z", "until": "2026-12-02T12:00:00Z"},
        {"since": "2026-12-02T12:00:00Z", "until": "2026-12-02T18:00:00Z"},
    ]


def test_retrying_incomplete_window_does_not_duplicate_its_segment():
    fake = FakeGitHub()
    previous_segments = [
        {"since": "2026-12-02T00:00:00Z", "until": "2026-12-02T06:00:00Z"},
        {"since": "2026-12-02T06:00:00Z", "until": "2026-12-02T12:00:00Z"},
    ]
    result = collect_snapshot(
        since="2026-12-02T06:00:00Z",
        until="2026-12-02T12:00:00Z",
        prior_heads=set(),
        previous_snapshot={
            "capture_status": "source_incomplete",
            "since": "2026-12-02T06:00:00Z",
            "until": "2026-12-02T12:00:00Z",
            "window_segments": previous_segments,
            "open_run_ids": [],
            "observed_runs": [],
        },
        client=GitHubClient(fetch=fake.fetch),
        captured_at="2026-12-02T12:30:00Z",
    )

    assert result["capture_status"] == "source_incomplete"
    assert result["window_segments"] == previous_segments


def test_snapshot_cli_saves_partial_artifact_on_source_error(
    tmp_path, monkeypatch, capsys
):
    fake = FakeGitHub(failures={"event=pull_request": ApiError("HTTP 403", status=403)})
    monkeypatch.setattr(
        week9_ci, "GitHubClient", lambda: GitHubClient(fetch=fake.fetch)
    )
    output = tmp_path / "partial.json"

    result = week9_ci.main(
        [
            "snapshot",
            "--since",
            "2026-12-01T20:45:34Z",
            "--until",
            "2026-12-02T02:00:00Z",
            "--out",
            str(output),
        ]
    )

    assert result == 2
    assert output.exists()
    assert '"capture_status": "source_incomplete"' in output.read_text()
    assert "source_incomplete" in capsys.readouterr().out
