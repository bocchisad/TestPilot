from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS_DIR))

run_full_history_ci_pairs = importlib.import_module("run_full_history_ci_pairs")


@pytest.mark.parametrize(
    "status",
    [
        "completed",
        "git_objects_missing",
        "env_incompatible",
        "install_backend_error",
        "head_source_invalid",
        "base_source_invalid",
        "test_collection_error",
        "pytest_interrupted",
        "pytest_internal_error",
        "pytest_no_tests",
        "pytest_exit_error",
        "no_shared_tests",
        "timeout",
    ],
)
def test_pair_outcomes_are_terminal(status: str) -> None:
    assert run_full_history_ci_pairs._is_terminal_status(status)


def test_batch_deadline_is_retryable_on_resume() -> None:
    assert not run_full_history_ci_pairs._is_terminal_status("batch_deadline")


def test_pending_batch_filters_repositories_and_limits_new_heads_newest_first() -> None:
    rows = [
        {"repo": "attrs", "head": "a2", "newest_pr_rank": 2, "commit_index": 1},
        {"repo": "jinja", "head": "j0", "newest_pr_rank": 0, "commit_index": 1},
        {"repo": "click", "head": "c0", "newest_pr_rank": 0, "commit_index": 1},
        {"repo": "attrs", "head": "a0", "newest_pr_rank": 0, "commit_index": 1},
        {"repo": "attrs", "head": "a1", "newest_pr_rank": 1, "commit_index": 1},
    ]

    selected = run_full_history_ci_pairs._select_pending_rows(
        rows,
        finished={"a1"},
        include_repos={"attrs", "jinja"},
        max_new_per_repo=1,
    )

    assert [(row["repo"], row["head"]) for row in selected] == [
        ("jinja", "j0"),
        ("attrs", "a0"),
    ]
