import hashlib
import json
from pathlib import Path

import pytest

from week9_replay import seal_manifest
from week9_report import build_report


REPO = "pallets/jinja"
BASE = "a" * 40
HEAD1 = "b" * 40
HEAD2 = "c" * 40


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def _pair(
    evidence: Path,
    head: str,
    pr_numbers: list[int],
    commit_shas: list[str],
    outcomes: dict[str, tuple[str, str]],
    test_status: dict[str, str] | None = None,
    head_changed_paths: list[str] | None = None,
) -> Path:
    pair_dir = evidence / REPO.replace("/", "__") / head
    pair_dir.mkdir(parents=True)
    ids = sorted(outcomes)
    _write_json(
        pair_dir / "pair.json",
        {
            "schema_version": 1,
            "repo": REPO,
            "cohort": "fresh",
            "inventory_source_sha256": "d" * 64,
            "base": BASE,
            "head": head,
            "pr_numbers": pr_numbers,
            "provenance_probe": {
                "pull_matches": [
                    {
                        "number": number,
                        "commit_shas": commit_shas,
                        "commits_complete": True,
                    }
                    for number in pr_numbers
                ]
            },
            "head_changed_paths": head_changed_paths or [],
            "status": "completed",
            "wall_seconds": 12.0,
        },
    )
    for label, side in (
        ("base-1", 0),
        ("base-2", 0),
        ("head-1", 1),
        ("head-2", 1),
    ):
        tests = "".join(
            f'<testcase classname="tests.test_app" name="{test_id}"'
            + (
                "><failure message='failed'/></testcase>"
                if outcomes[test_id][side] == "fail"
                else "/>"
            )
            for test_id in ids
        )
        (pair_dir / f"{label}.xml").write_text(
            f"<testsuite>{tests}</testsuite>\n", encoding="utf-8"
        )
        _write_json(pair_dir / f"{label}.log", {"label": label})
        _write_json(
            pair_dir / f"{label}.json",
            {
                "complete": True,
                "exit_code": 1 if side else 0,
                "observer": {
                    "collection_finished": True,
                    "collection_errors": [],
                    "deselected_count": 0,
                    "selected_options": [],
                    "collected_ids": [
                        f"tests/test_app.py::{test_id}" for test_id in ids
                    ],
                    "outcomes": {
                        f"tests/test_app.py::{test_id}": outcomes[test_id][side]
                        for test_id in ids
                    },
                    "id_to_file": {
                        f"tests/test_app.py::{test_id}": "tests/test_app.py"
                        for test_id in ids
                    },
                },
            },
        )
    normalized_status = test_status or {
        f"tests/test_app.py::{test_id}": "unchanged" for test_id in ids
    }
    diff = b"diff --git a/app.py b/app.py\n@@ -1 +1 @@\n-old\n+new\n"
    (pair_dir / "change.diff").write_bytes(diff)
    _write_json(
        pair_dir / "change-evidence.json",
        {
            "schema_version": 1,
            "base": BASE,
            "head": head,
            "changed_paths": ["app.py"],
            "diff_path": "change.diff",
            "diff_sha256": hashlib.sha256(diff).hexdigest(),
            "tests": {
                f"tests/test_app.py::{test_id}": {
                    "nodeid": f"tests/test_app.py::{test_id}",
                    "file": "tests/test_app.py",
                    "qualified_function": test_id.split("::")[-1],
                    "status": normalized_status[f"tests/test_app.py::{test_id}"],
                    "reason": f"{normalized_status[f'tests/test_app.py::{test_id}']}_fixture_reason",
                    "hunk_ids": [],
                    "test_modified_in_head": False,
                }
                for test_id in ids
            },
        },
    )
    seal_manifest(pair_dir)
    return pair_dir


def _inputs(
    tmp_path: Path, rows: list[dict], *, capture_status="complete", open_run_ids=None
):
    inventory = {
        "schema_version": 1,
        "repo": REPO,
        "cohort": "fresh",
        "capture_status": capture_status,
        "source_sha256": "d" * 64,
        "upstream_main": "e" * 40,
        "open_run_ids": open_run_ids or [],
        "counts": {
            "input_runs": len(rows),
            "heads": len(rows),
            "already_in_w7_inventory": 0,
            "new_heads": len(rows),
            "eligible_test_step": sum(row["replay_eligible"] for row in rows),
            "replay_ready": sum(row["replay_eligible"] for row in rows),
        },
        "heads": rows,
    }
    inventory_path = tmp_path / "inventory.json"
    _write_json(inventory_path, inventory)
    return inventory


def _row(head: str, *, replay_eligible=True, reason="ready"):
    return {
        "head": head,
        "base": BASE,
        "pr_numbers": [11],
        "run_refs": [
            {
                "id": int(head[0], 16),
                "run_attempt": 1,
                "url": "https://example.test/run",
            }
        ],
        "representative_created_at": "2026-12-02T10:00:00Z",
        "ci_reason": "eligible_test_step",
        "provenance_reason": reason,
        "replay_eligible": replay_eligible,
        "provenance_probe": {
            "pull_matches": [
                {"number": 11, "commit_shas": [head], "commits_complete": True}
            ]
        },
    }


def _review(
    pair_dir: Path, head: str, test_decisions: list[dict], decision="confirmed"
) -> dict:
    manifest_bytes = (pair_dir / "manifest.json").read_bytes()
    pair = json.loads((pair_dir / "pair.json").read_text())
    return {
        "repo": REPO,
        "base": pair["base"],
        "head": head,
        "evidence_digest": hashlib.sha256(manifest_bytes).hexdigest(),
        "decision": decision,
        "reason": "reviewed fixture evidence",
        "diff_paths": ["app.py"],
        "evidence_refs": ["change.diff"],
        "test_decisions": test_decisions,
    }


def _run(tmp_path: Path, inventory: dict, evidence: Path, reviews: list[dict]):
    reviews_path = tmp_path / "reviews.json"
    _write_json(reviews_path, reviews)
    replay_path = evidence / "replay-summary.json"
    if not replay_path.is_file():
        selected_rows = [
            row for row in inventory.get("heads", []) if row.get("replay_eligible")
        ][:3]
        attempts = []
        for row in selected_rows:
            pair_path = (
                evidence
                / inventory["repo"].replace("/", "__")
                / row["head"]
                / "pair.json"
            )
            if pair_path.is_file():
                pair = json.loads(pair_path.read_text())
                attempts.append(
                    {
                        "head": row["head"],
                        "status": pair.get("status", "completed"),
                        "wall_seconds": pair.get("wall_seconds", 12.0),
                    }
                )
        _write_json(
            replay_path,
            {"selected": len(selected_rows), "attempts": attempts},
        )
    return build_report(inventory, evidence, reviews_path)


def test_deduplicates_same_positive_set_across_heads_in_connected_pr_group(tmp_path):
    evidence = tmp_path / "evidence"
    rows = [_row(HEAD1), _row(HEAD2)]
    _inputs(tmp_path, rows)
    first = _pair(
        evidence, HEAD1, [11], ["1" * 40, "2" * 40], {"test_price": ("pass", "fail")}
    )
    second = _pair(
        evidence, HEAD2, [12], ["2" * 40, "3" * 40], {"test_price": ("pass", "fail")}
    )
    reviews = [
        _review(
            first,
            HEAD1,
            [
                {
                    "id": "tests/test_app.py::test_price",
                    "decision": "product_regression",
                    "reason": "reproduces",
                }
            ],
        ),
        _review(
            second,
            HEAD2,
            [
                {
                    "id": "tests/test_app.py::test_price",
                    "decision": "product_regression",
                    "reason": "reproduces",
                }
            ],
        ),
    ]

    result = _run(
        tmp_path, {**_inputs(tmp_path, rows), "heads": rows}, evidence, reviews
    )

    assert result["summary"]["cohorts"]["fresh"]["confirmed_unique_changes"] == 1
    assert result["summary"]["cohorts"]["fresh"]["raw_positive_pairs"] == 2
    assert result["summary"]["cohorts"]["fresh"]["outside_changed_tests"] == {
        "numerator": 2,
        "denominator": 2,
        "fraction": 1.0,
    }


def test_counts_two_independent_positive_sets_in_one_pr_group(tmp_path):
    evidence = tmp_path / "evidence"
    rows = [_row(HEAD1), _row(HEAD2)]
    inventory = _inputs(tmp_path, rows)
    first = _pair(
        evidence, HEAD1, [11], ["1" * 40, "2" * 40], {"test_price": ("pass", "fail")}
    )
    second = _pair(
        evidence, HEAD2, [11], ["1" * 40, "2" * 40], {"test_display": ("pass", "fail")}
    )
    reviews = [
        _review(
            first,
            HEAD1,
            [
                {
                    "id": "tests/test_app.py::test_price",
                    "decision": "product_regression",
                    "reason": "reproduces",
                }
            ],
        ),
        _review(
            second,
            HEAD2,
            [
                {
                    "id": "tests/test_app.py::test_display",
                    "decision": "product_regression",
                    "reason": "reproduces",
                }
            ],
        ),
    ]

    result = _run(tmp_path, inventory, evidence, reviews)

    assert result["summary"]["cohorts"]["fresh"]["confirmed_unique_changes"] == 2


def test_repeated_positive_set_across_disconnected_pr_groups_is_flagged(tmp_path):
    evidence = tmp_path / "evidence"
    rows = [_row(HEAD1), _row(HEAD2)]
    rows[1]["pr_numbers"] = [12]
    rows[1]["provenance_probe"] = {
        "pull_matches": [
            {"number": 12, "commit_shas": ["9" * 40], "commits_complete": True}
        ]
    }
    inventory = _inputs(tmp_path, rows)
    first = _pair(evidence, HEAD1, [11], ["1" * 40], {"test_price": ("pass", "fail")})
    second = _pair(evidence, HEAD2, [12], ["9" * 40], {"test_price": ("pass", "fail")})
    reviews = [
        _review(
            first,
            HEAD1,
            [
                {
                    "id": "tests/test_app.py::test_price",
                    "decision": "product_regression",
                    "reason": "reproduces",
                }
            ],
        ),
        _review(
            second,
            HEAD2,
            [
                {
                    "id": "tests/test_app.py::test_price",
                    "decision": "product_regression",
                    "reason": "reproduces",
                }
            ],
        ),
    ]

    result = _run(tmp_path, inventory, evidence, reviews)

    groups = result["summary"]["confirmed_groups"]
    assert len(groups) == 2
    assert groups[0]["correlated_with"] == [1]
    assert groups[1]["correlated_with"] == [0]


def test_mixed_per_test_decisions_only_count_product_regression_ids(tmp_path):
    evidence = tmp_path / "evidence"
    rows = [_row(HEAD1)]
    inventory = _inputs(tmp_path, rows)
    pair_dir = _pair(
        evidence,
        HEAD1,
        [11],
        ["1" * 40, "2" * 40],
        {"test_price": ("pass", "fail"), "test_fixture": ("pass", "fail")},
    )
    review = _review(
        pair_dir,
        HEAD1,
        [
            {
                "id": "tests/test_app.py::test_price",
                "decision": "product_regression",
                "reason": "reproduces",
            },
            {
                "id": "tests/test_app.py::test_fixture",
                "decision": "fixture_or_harness",
                "reason": "test setup drift",
            },
        ],
    )

    result = _run(tmp_path, inventory, evidence, [review])

    item = result["summary"]["cases"][0]
    assert item["unchanged_positive_ids"] == [
        "tests/test_app.py::test_fixture",
        "tests/test_app.py::test_price",
    ]
    assert item["eligible_positive_ids"] == ["tests/test_app.py::test_price"]
    assert result["summary"]["confirmed_unique_positive_ids"] == 1


def test_changed_function_decision_does_not_enter_confirmed_set(tmp_path):
    evidence = tmp_path / "evidence"
    rows = [_row(HEAD1)]
    inventory = _inputs(tmp_path, rows)
    pair_dir = _pair(
        evidence,
        HEAD1,
        [11],
        ["1" * 40],
        {"test_price": ("pass", "fail")},
        {"tests/test_app.py::test_price": "changed"},
    )
    review = _review(
        pair_dir,
        HEAD1,
        [
            {
                "id": "tests/test_app.py::test_price",
                "decision": "changed_function",
                "reason": "test assertion changed",
            }
        ],
    )

    result = _run(tmp_path, inventory, evidence, [review])

    case = result["summary"]["cases"][0]
    assert case["unchanged_positive_ids"] == []
    assert case["eligible_positive_ids"] == []
    assert result["summary"]["confirmed_unique_changes"] == 0


def test_unchanged_function_is_reviewable_when_test_file_changed_in_head(tmp_path):
    evidence = tmp_path / "evidence"
    rows = [_row(HEAD1)]
    inventory = _inputs(tmp_path, rows)
    pair_dir = _pair(
        evidence,
        HEAD1,
        [11],
        ["1" * 40],
        {"test_price": ("pass", "fail")},
        head_changed_paths=["tests/test_app.py"],
    )
    review = _review(
        pair_dir,
        HEAD1,
        [
            {
                "id": "tests/test_app.py::test_price",
                "decision": "product_regression",
                "reason": "assertion is unchanged",
            }
        ],
    )

    result = _run(tmp_path, inventory, evidence, [review])

    case = result["summary"]["cases"][0]
    assert case["test_modified_in_head"] is True
    assert case["unchanged_positive_ids"] == ["tests/test_app.py::test_price"]
    assert case["eligible_positive_ids"] == ["tests/test_app.py::test_price"]


def test_small_timing_sample_uses_administrative_cap_and_keeps_deferred_count(tmp_path):
    evidence = tmp_path / "evidence"
    rows = [_row(HEAD1), _row(HEAD2), _row("f" * 40)]
    inventory = _inputs(tmp_path, rows)
    _pair(evidence, HEAD1, [11], ["1" * 40], {"test_health": ("pass", "pass")})
    (evidence / "replay-summary.json").write_text(
        json.dumps(
            {
                "selected": 1,
                "attempts": [
                    {"head": HEAD1, "status": "completed", "wall_seconds": 12.0}
                ],
            }
        )
        + "\n"
    )

    result = _run(tmp_path, inventory, evidence, [])

    summary = result["summary"]
    assert summary["status"] == "pilot_complete"
    assert summary["deferred_by_design"] == 2
    assert summary["timing"] == {
        "n": 1,
        "p50_seconds": 12.0,
        "p90_nearest_rank_seconds": 12.0,
    }
    assert summary["remaining_forecast"] == {
        "status": "insufficient_timing",
        "n_pending": 2,
        "administrative_cap_seconds": 600,
    }


@pytest.mark.parametrize("mutation", ["change_diff", "manifest"])
def test_changed_or_unmanifested_diff_is_invalid(tmp_path, mutation):
    evidence = tmp_path / "evidence"
    rows = [_row(HEAD1)]
    inventory = _inputs(tmp_path, rows)
    pair_dir = _pair(
        evidence, HEAD1, [11], ["1" * 40], {"test_price": ("pass", "fail")}
    )
    if mutation == "change_diff":
        (pair_dir / "change.diff").write_text("tampered\n")
    else:
        manifest = json.loads((pair_dir / "manifest.json").read_text())
        manifest["files"] = [
            entry for entry in manifest["files"] if entry["path"] != "change.diff"
        ]
        _write_json(pair_dir / "manifest.json", manifest)

    result = _run(tmp_path, inventory, evidence, [])

    assert result["summary"]["cases"][0]["status"] == "evidence_invalid"
    assert result["summary"]["cases"][0]["eligible_positive_ids"] is None


def test_stale_review_digest_is_pending_and_does_not_confirm(tmp_path):
    evidence = tmp_path / "evidence"
    rows = [_row(HEAD1)]
    inventory = _inputs(tmp_path, rows)
    pair_dir = _pair(
        evidence, HEAD1, [11], ["1" * 40], {"test_price": ("pass", "fail")}
    )
    review = _review(
        pair_dir,
        HEAD1,
        [
            {
                "id": "tests/test_app.py::test_price",
                "decision": "product_regression",
                "reason": "reproduces",
            }
        ],
    )
    review["evidence_digest"] = "0" * 64

    result = _run(tmp_path, inventory, evidence, [review])

    case = result["summary"]["cases"][0]
    assert case["review_status"] == "pending_review"
    assert case["review_reason"] == "stale_evidence_digest"
    assert result["summary"]["cohorts"]["fresh"]["confirmed_unique_changes"] == 0


def test_missing_review_is_pending_and_excluded_pair_has_null_eligible_ids(tmp_path):
    evidence = tmp_path / "evidence"
    rows = [_row(HEAD1), _row(HEAD2)]
    inventory = _inputs(tmp_path, rows)
    _pair(evidence, HEAD1, [11], ["1" * 40], {"test_price": ("pass", "fail")})
    second = _pair(evidence, HEAD2, [12], ["2" * 40], {"test_price": ("pass", "fail")})
    excluded = _review(
        second,
        HEAD2,
        [
            {
                "id": "tests/test_app.py::test_price",
                "decision": "fixture_or_harness",
                "reason": "harness",
            }
        ],
        decision="excluded",
    )

    result = _run(tmp_path, inventory, evidence, [excluded])

    cases = {case["head"]: case for case in result["summary"]["cases"]}
    assert cases[HEAD1]["review_status"] == "pending_review"
    assert cases[HEAD1]["eligible_positive_ids"] == []
    assert cases[HEAD2]["review_status"] == "excluded"
    assert cases[HEAD2]["eligible_positive_ids"] is None


def test_needs_git_is_incomplete_and_open_runs_without_candidates_await_ci(tmp_path):
    inventory = _inputs(
        tmp_path, [_row(HEAD1, replay_eligible=False, reason="needs_git")]
    )
    inventory["counts"]["replay_ready"] = 0

    result = _run(tmp_path, inventory, tmp_path / "empty-evidence", [])

    assert result["summary"]["status"] == "pilot_incomplete"
    inventory = _inputs(tmp_path, [], open_run_ids=[123])
    result = _run(tmp_path, inventory, tmp_path / "empty-evidence", [])
    assert result["summary"]["status"] == "awaiting_ci"


def test_empty_sample_and_source_failure_have_distinct_statuses(tmp_path):
    inventory = _inputs(tmp_path, [])
    result = _run(tmp_path, inventory, tmp_path / "empty-evidence", [])
    assert result["summary"]["status"] == "no_eligible_candidates"

    inventory = _inputs(tmp_path, [], capture_status="incomplete")
    result = _run(tmp_path, inventory, tmp_path / "empty-evidence", [])
    assert result["summary"]["status"] == "source_incomplete"


def test_complete_selected_pair_with_review_is_pilot_complete(tmp_path):
    evidence = tmp_path / "evidence"
    rows = [_row(HEAD1)]
    inventory = _inputs(tmp_path, rows)
    pair_dir = _pair(
        evidence, HEAD1, [11], ["1" * 40], {"test_price": ("pass", "fail")}
    )
    (evidence / "replay-summary.json").write_text(
        json.dumps(
            {
                "selected": 1,
                "attempts": [
                    {"head": HEAD1, "status": "completed", "wall_seconds": 12.0}
                ],
            }
        )
        + "\n"
    )
    review = _review(
        pair_dir,
        HEAD1,
        [
            {
                "id": "tests/test_app.py::test_price",
                "decision": "product_regression",
                "reason": "reproduces",
            }
        ],
    )

    result = _run(tmp_path, inventory, evidence, [review])

    assert result["summary"]["status"] == "pilot_complete"
    assert result["summary"]["confirmed_unique_changes"] == 1


def test_stale_inventory_evidence_is_rejected_even_with_a_matching_review(tmp_path):
    evidence = tmp_path / "evidence"
    inventory = _inputs(tmp_path, [_row(HEAD1)])
    pair_dir = _pair(
        evidence, HEAD1, [11], ["1" * 40], {"test_price": ("pass", "fail")}
    )
    pair_path = pair_dir / "pair.json"
    pair = json.loads(pair_path.read_text())
    pair["inventory_source_sha256"] = "a" * 64
    _write_json(pair_path, pair)
    seal_manifest(pair_dir)
    review = _review(
        pair_dir,
        HEAD1,
        [
            {
                "id": "tests/test_app.py::test_price",
                "decision": "product_regression",
                "reason": "reproduces",
            }
        ],
    )
    (evidence / "replay-summary.json").write_text(
        json.dumps(
            {
                "selected": 1,
                "attempts": [{"head": HEAD1, "status": "completed"}],
            }
        )
        + "\n"
    )

    result = _run(tmp_path, inventory, evidence, [review])

    case = result["summary"]["cases"][0]
    assert case["status"] == "evidence_invalid"
    assert case["eligible_positive_ids"] is None
    assert result["summary"]["confirmed_unique_changes"] == 0


def test_unselected_evidence_is_not_counted_for_ineligible_head(tmp_path):
    evidence = tmp_path / "evidence"
    inventory = _inputs(
        tmp_path, [_row(HEAD1, replay_eligible=False, reason="excluded_spam")]
    )
    _pair(evidence, HEAD1, [11], ["1" * 40], {"test_price": ("pass", "fail")})
    (evidence / "replay-summary.json").write_text(
        json.dumps({"selected": 0, "attempts": []}) + "\n"
    )

    result = _run(tmp_path, inventory, evidence, [])

    assert result["summary"]["cases"] == []
    assert result["summary"]["raw_positive_pairs"] == 0
    assert result["summary"]["confirmed_unique_changes"] == 0


def test_pair_from_another_repository_is_rejected(tmp_path):
    evidence = tmp_path / "evidence"
    inventory = _inputs(tmp_path, [_row(HEAD1)])
    pair_dir = _pair(
        evidence, HEAD1, [11], ["1" * 40], {"test_price": ("pass", "fail")}
    )
    pair_path = pair_dir / "pair.json"
    pair = json.loads(pair_path.read_text())
    pair["repo"] = "other/project"
    _write_json(pair_path, pair)
    seal_manifest(pair_dir)
    (evidence / "replay-summary.json").write_text(
        json.dumps(
            {
                "selected": 1,
                "attempts": [{"head": HEAD1, "status": "completed"}],
            }
        )
        + "\n"
    )

    result = _run(tmp_path, inventory, evidence, [])

    case = result["summary"]["cases"][0]
    assert case["status"] == "evidence_invalid"
    assert case["raw_positive_ids"] is None
    assert result["summary"]["raw_positive_pairs"] == 0


def test_pair_beyond_replay_selected_count_is_not_counted(tmp_path):
    evidence = tmp_path / "evidence"
    inventory = _inputs(tmp_path, [_row(HEAD1)])
    _pair(evidence, HEAD1, [11], ["1" * 40], {"test_price": ("pass", "fail")})
    (evidence / "replay-summary.json").write_text(
        json.dumps(
            {
                "selected": 0,
                "attempts": [{"head": HEAD1, "status": "completed"}],
            }
        )
        + "\n"
    )

    result = _run(tmp_path, inventory, evidence, [])

    assert result["summary"]["cases"] == []
    assert result["summary"]["raw_positive_pairs"] == 0
