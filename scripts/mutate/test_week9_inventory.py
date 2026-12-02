import copy
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from week9_inventory import inventory
from week9_ci import main


ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / "docs/measurements/week9/jinja-ci-planning-snapshot.json"
PRIOR_HEADS = ROOT / "docs/measurements/week9/jinja-w7-inventory-shas.txt"


def _inputs():
    snapshot = json.loads(SNAPSHOT.read_text())
    prior_bytes = PRIOR_HEADS.read_bytes()
    prior_heads = set(prior_bytes.decode().splitlines())
    return snapshot, prior_heads


def test_frozen_snapshot_inventory_matches_preregistered_counts():
    snapshot, prior_heads = _inputs()

    result = inventory(snapshot, prior_heads)

    assert result["repo"] == "pallets/jinja"
    assert result["counts"] == {
        "input_runs": 49,
        "observed_attempts": 49,
        "heads": 48,
        "already_in_w7_inventory": 30,
        "new_heads": 18,
        "eligible_test_step": 2,
        "ci_evidence_unknown": 3,
        "other_job_or_step": 13,
        "replay_ready": 0,
    }
    assert sum(row["ci_reason"] == "eligible_test_step" for row in result["heads"]) == 2
    candidates = {
        row["head"]: row["provenance_reason"]
        for row in result["heads"]
        if row["ci_reason"] == "eligible_test_step"
    }
    assert candidates["5932ab0222b701614c0efe095a5e564a4f2d900c"] == "excluded_spam"
    assert candidates["c1552d03eec2a3e1b08019854cde75e92deb890e"] == "unverified_pr"


def test_duplicate_page_entries_are_idempotent_and_attempts_keep_latest_observed():
    snapshot = {
        "repo": "pallets/jinja",
        "workflow_id": 1367522,
        "prior_heads_file": "prior.txt",
        "prior_heads_sha256": hashlib.sha256(b"").hexdigest(),
        "runs": [
            {
                "id": 1,
                "run_attempt": 1,
                "head_sha": "a" * 40,
                "created_at": "2026-12-01T10:00:00Z",
                "event": "pull_request",
                "conclusion": "failure",
                "html_url": "https://example.test/runs/1",
                "jobs": [
                    {
                        "name": "3.13",
                        "labels": ["ubuntu-latest"],
                        "conclusion": "failure",
                        "failed_steps": ["Run uv run --locked tox run -e py3.13"],
                    }
                ],
            },
            {
                "id": 1,
                "run_attempt": 1,
                "head_sha": "a" * 40,
                "created_at": "2026-12-01T10:00:00Z",
                "event": "pull_request",
                "conclusion": "failure",
                "html_url": "https://example.test/runs/1",
                "jobs": [
                    {
                        "name": "3.13",
                        "labels": ["ubuntu-latest"],
                        "conclusion": "failure",
                        "failed_steps": ["Run uv run --locked tox run -e py3.13"],
                    }
                ],
            },
            {
                "id": 1,
                "run_attempt": 2,
                "head_sha": "a" * 40,
                "created_at": "2026-12-01T10:00:00Z",
                "event": "pull_request",
                "conclusion": "success",
                "html_url": "https://example.test/runs/1",
                "jobs": [],
            },
        ],
    }

    result = inventory(snapshot, set())

    assert result["counts"]["input_runs"] == 3
    assert result["counts"]["observed_attempts"] == 2
    assert result["counts"]["heads"] == 1
    assert result["heads"][0]["ci_reason"] == "ci_evidence_unknown"
    assert result["heads"][0]["run_refs"] == [
        {"id": 1, "run_attempt": 2, "url": "https://example.test/runs/1"}
    ]


def test_any_confirmed_target_test_step_is_candidate_even_if_another_job_fails():
    snapshot, prior_heads = _inputs()
    row = next(row for row in snapshot["runs"] if row["head_sha"] not in prior_heads)
    row["jobs"] = [
        {
            "name": "typing",
            "labels": ["ubuntu-latest"],
            "conclusion": "failure",
            "failed_steps": ["Run uv run --locked tox run -e typing"],
        },
        {
            "name": "3.13",
            "labels": ["ubuntu-latest"],
            "conclusion": "failure",
            "failed_steps": ["Run uv run --locked tox run -e py3.13"],
        },
    ]

    result = inventory(snapshot, prior_heads)
    target = next(item for item in result["heads"] if item["head"] == row["head_sha"])

    assert target["ci_reason"] == "eligible_test_step"


def test_typing_failure_with_green_target_job_is_not_a_candidate():
    snapshot = {
        "repo": "pallets/jinja",
        "workflow_id": 1367522,
        "prior_heads_file": "prior.txt",
        "prior_heads_sha256": hashlib.sha256(b"").hexdigest(),
        "runs": [
            {
                "id": 4,
                "run_attempt": 1,
                "head_sha": "b" * 40,
                "created_at": "2026-12-01T10:00:00Z",
                "event": "pull_request",
                "conclusion": "failure",
                "jobs": [
                    {
                        "name": "typing",
                        "labels": ["ubuntu-latest"],
                        "conclusion": "failure",
                        "failed_steps": ["Run uv run --locked tox run -e typing"],
                    },
                    {
                        "name": "3.13",
                        "labels": ["ubuntu-latest"],
                        "conclusion": "success",
                        "failed_steps": [],
                    },
                ],
            }
        ],
    }

    result = inventory(snapshot, set())

    assert result["heads"][0]["ci_reason"] == "other_job_or_step"


def test_target_failure_without_step_evidence_is_unknown():
    snapshot = {
        "repo": "pallets/jinja",
        "workflow_id": 1367522,
        "prior_heads_file": "prior.txt",
        "prior_heads_sha256": hashlib.sha256(b"").hexdigest(),
        "runs": [
            {
                "id": 5,
                "run_attempt": 1,
                "head_sha": "c" * 40,
                "created_at": "2026-12-01T10:00:00Z",
                "event": "pull_request",
                "conclusion": "failure",
                "jobs": [
                    {
                        "name": "3.13",
                        "labels": ["ubuntu-latest"],
                        "conclusion": "failure",
                        "failed_steps": [],
                    }
                ],
            }
        ],
    }

    result = inventory(snapshot, set())

    assert result["heads"][0]["ci_reason"] == "ci_evidence_unknown"


@pytest.mark.parametrize("bad_sha", ["abc", "g" * 40, "A" * 40])
def test_invalid_prior_head_sha_is_rejected(bad_sha):
    snapshot, prior_heads = _inputs()
    prior_heads.add(bad_sha)

    with pytest.raises(ValueError, match="40-character lowercase SHA"):
        inventory(snapshot, prior_heads)


def test_prior_inventory_digest_must_match_content():
    snapshot, prior_heads = _inputs()
    snapshot["prior_heads_sha256"] = "0" * 64

    with pytest.raises(ValueError, match="prior heads SHA256"):
        inventory(snapshot, prior_heads)


def test_run_attempts_cannot_change_head_sha():
    snapshot = {
        "repo": "pallets/jinja",
        "workflow_id": 1367522,
        "prior_heads_file": "prior.txt",
        "prior_heads_sha256": hashlib.sha256(b"").hexdigest(),
        "runs": [
            {
                "id": 2,
                "run_attempt": attempt,
                "head_sha": sha,
                "created_at": "2026-12-01T10:00:00Z",
                "event": "pull_request",
                "conclusion": "failure",
            }
            for attempt, sha in ((1, "a" * 40), (2, "b" * 40))
        ],
    }

    with pytest.raises(ValueError, match="different head SHAs across attempts"):
        inventory(snapshot, set())


def test_head_rows_have_stable_order_and_all_run_refs():
    snapshot, prior_heads = _inputs()
    snapshot = copy.deepcopy(snapshot)
    first_sha = next(
        sha
        for sha in {row["head_sha"] for row in snapshot["runs"]}
        if sha not in prior_heads
    )
    extra = copy.deepcopy(
        next(row for row in snapshot["runs"] if row["head_sha"] == first_sha)
    )
    extra["id"] += 1000
    extra["created_at"] = "2026-12-02T00:00:00Z"
    snapshot["runs"].append(extra)

    first = inventory(snapshot, prior_heads)
    second = inventory(snapshot, prior_heads)
    row = next(item for item in first["heads"] if item["head"] == first_sha)

    assert first == second
    assert len(row["run_refs"]) == 2
    assert row["representative_run_id"] == extra["id"]
    assert first["heads"] == sorted(first["heads"], key=lambda item: item["head"])


def test_inventory_cli_writes_atomic_json_with_raw_snapshot_digest(tmp_path):
    output = tmp_path / "inventory.json"

    result = main(
        [
            "inventory",
            "--snapshot",
            str(SNAPSHOT),
            "--prior-heads",
            str(PRIOR_HEADS),
            "--out",
            str(output),
        ]
    )

    written = json.loads(output.read_text())
    assert result == 0
    assert written["source_sha256"] == hashlib.sha256(SNAPSHOT.read_bytes()).hexdigest()
    assert written["counts"]["heads"] == 48


def test_inventory_cli_rejects_corrupt_prior_file_without_writing_output(
    tmp_path, capsys
):
    prior_heads = tmp_path / "prior.txt"
    prior_heads.write_text(PRIOR_HEADS.read_text() + "\n")
    output = tmp_path / "inventory.json"

    result = main(
        [
            "inventory",
            "--snapshot",
            str(SNAPSHOT),
            "--prior-heads",
            str(prior_heads),
            "--out",
            str(output),
        ]
    )

    assert result == 2
    assert "SHA256 mismatch" in capsys.readouterr().err
    assert not output.exists()


def test_proven_pr_without_clone_is_marked_needs_git():
    snapshot = {
        "repo": "pallets/jinja",
        "workflow_id": 1367522,
        "prior_heads_file": "prior.txt",
        "prior_heads_sha256": hashlib.sha256(b"").hexdigest(),
        "upstream_main": "c" * 40,
        "provenance_probes": {
            "a" * 40: {
                "pull_matches": [
                    {
                        "number": 22,
                        "title": "fix behavior",
                        "labels": [],
                        "association": "commit_member",
                        "commits_complete": True,
                        "base_repo": "pallets/jinja",
                        "base_ref": "main",
                        "head_sha": "d" * 40,
                    }
                ]
            }
        },
        "runs": [
            {
                "id": 22,
                "run_attempt": 1,
                "head_sha": "a" * 40,
                "created_at": "2026-12-01T10:00:00Z",
                "event": "pull_request",
                "conclusion": "failure",
                "jobs": [
                    {
                        "name": "3.13",
                        "labels": ["ubuntu-latest"],
                        "conclusion": "failure",
                        "failed_steps": ["uv run --locked tox run -e py3.13"],
                    }
                ],
            }
        ],
    }

    result = inventory(snapshot, set())

    assert result["heads"][0]["provenance_reason"] == "needs_git"
    assert result["heads"][0]["head_kind"] == "pr_intermediate"
    assert result["heads"][0]["pr_numbers"] == [22]
    assert result["heads"][0]["replay_eligible"] is False


def test_pr_on_stable_branch_is_not_an_eligible_source():
    snapshot = {
        "repo": "pallets/jinja",
        "workflow_id": 1367522,
        "prior_heads_file": "prior.txt",
        "prior_heads_sha256": hashlib.sha256(b"").hexdigest(),
        "provenance_probes": {
            "a" * 40: {
                "pull_matches": [
                    {
                        "number": 23,
                        "title": "Fix issue",
                        "labels": [],
                        "association": "head",
                        "base_repo": "pallets/jinja",
                        "base_ref": "stable/3.1.x",
                        "head_sha": "a" * 40,
                    }
                ]
            }
        },
        "runs": [
            {
                "id": 23,
                "run_attempt": 1,
                "head_sha": "a" * 40,
                "created_at": "2026-12-01T10:00:00Z",
                "event": "pull_request",
                "conclusion": "failure",
                "jobs": [
                    {
                        "name": "3.13",
                        "labels": ["ubuntu-latest"],
                        "conclusion": "failure",
                        "failed_steps": ["tox run -e py3.13"],
                    }
                ],
            }
        ],
    }

    result = inventory(snapshot, set())

    assert result["heads"][0]["provenance_reason"] == "excluded_wrong_base"
    assert result["heads"][0]["pr_numbers"] == [23]


def test_overlapping_prs_with_conflicting_bases_remain_unverified():
    snapshot = {
        "repo": "pallets/jinja",
        "workflow_id": 1367522,
        "prior_heads_file": "prior.txt",
        "prior_heads_sha256": hashlib.sha256(b"").hexdigest(),
        "provenance_probes": {
            "a" * 40: {
                "pull_matches": [
                    {
                        "number": 25,
                        "title": "Change one",
                        "labels": [],
                        "association": "head",
                        "base_repo": "pallets/jinja",
                        "base_ref": "main",
                        "base_sha": "b" * 40,
                        "head_sha": "a" * 40,
                    },
                    {
                        "number": 26,
                        "title": "Change two",
                        "labels": [],
                        "association": "commit_member",
                        "commits_complete": True,
                        "base_repo": "pallets/jinja",
                        "base_ref": "main",
                        "base_sha": "c" * 40,
                        "head_sha": "d" * 40,
                    },
                ]
            }
        },
        "runs": [
            {
                "id": 25,
                "run_attempt": 1,
                "head_sha": "a" * 40,
                "created_at": "2026-12-01T10:00:00Z",
                "event": "pull_request",
                "conclusion": "failure",
                "jobs": [
                    {
                        "name": "3.13",
                        "labels": ["ubuntu-latest"],
                        "conclusion": "failure",
                        "failed_steps": ["tox run -e py3.13"],
                    }
                ],
            }
        ],
    }

    result = inventory(snapshot, set())

    assert result["heads"][0]["provenance_reason"] == "unverified_pr"
    assert result["heads"][0]["pr_numbers"] == []


def test_git_merge_base_is_verified_against_pinned_main(tmp_path):
    repo = tmp_path / "jinja"
    repo.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    git("config", "user.email", "week9@example.test")
    git("config", "user.name", "Week 9 test")
    (repo / "file.txt").write_text("base\n")
    git("add", "file.txt")
    git("commit", "-q", "-m", "base")
    main_sha = git("rev-parse", "HEAD")
    git("checkout", "-q", "-b", "feature")
    (repo / "file.txt").write_text("head\n")
    git("commit", "-qam", "head")
    head_sha = git("rev-parse", "HEAD")
    snapshot = {
        "repo": "pallets/jinja",
        "workflow_id": 1367522,
        "prior_heads_file": "prior.txt",
        "prior_heads_sha256": hashlib.sha256(b"").hexdigest(),
        "upstream_main": main_sha,
        "provenance_probes": {
            head_sha: {
                "pull_matches": [
                    {
                        "number": 8,
                        "title": "fix",
                        "labels": [],
                        "association": "head",
                        "base_repo": "pallets/jinja",
                        "base_ref": "main",
                        "head_sha": head_sha,
                    }
                ]
            }
        },
        "runs": [
            {
                "id": 8,
                "run_attempt": 1,
                "head_sha": head_sha,
                "created_at": "2026-12-01T10:00:00Z",
                "event": "pull_request",
                "conclusion": "failure",
                "jobs": [
                    {
                        "name": "3.13",
                        "labels": ["ubuntu-latest"],
                        "conclusion": "failure",
                        "failed_steps": ["tox run -e py3.13"],
                    }
                ],
            }
        ],
    }

    result = inventory(snapshot, set(), repo=repo)

    assert result["heads"][0]["base"] == main_sha
    assert result["heads"][0]["head_kind"] == "pr_tip"
    assert result["heads"][0]["replay_eligible"] is True


def test_head_already_on_pinned_main_is_excluded(tmp_path):
    repo = tmp_path / "jinja"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "week9@example.test"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Week 9 test"], check=True
    )
    (repo / "file.txt").write_text("main\n")
    subprocess.run(["git", "-C", str(repo), "add", "file.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "main"], check=True)
    head_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    snapshot = {
        "repo": "pallets/jinja",
        "workflow_id": 1367522,
        "prior_heads_file": "prior.txt",
        "prior_heads_sha256": hashlib.sha256(b"").hexdigest(),
        "upstream_main": head_sha,
        "provenance_probes": {
            head_sha: {
                "pull_matches": [
                    {
                        "number": 24,
                        "title": "Fix issue",
                        "labels": [],
                        "association": "head",
                        "base_repo": "pallets/jinja",
                        "base_ref": "main",
                        "head_sha": head_sha,
                    }
                ]
            }
        },
        "runs": [
            {
                "id": 24,
                "run_attempt": 1,
                "head_sha": head_sha,
                "created_at": "2026-12-01T10:00:00Z",
                "event": "pull_request",
                "conclusion": "failure",
                "jobs": [
                    {
                        "name": "3.13",
                        "labels": ["ubuntu-latest"],
                        "conclusion": "failure",
                        "failed_steps": ["tox run -e py3.13"],
                    }
                ],
            }
        ],
    }

    result = inventory(snapshot, set(), repo=repo)

    assert result["heads"][0]["provenance_reason"] == "already_in_main"
    assert result["heads"][0]["replay_eligible"] is False
