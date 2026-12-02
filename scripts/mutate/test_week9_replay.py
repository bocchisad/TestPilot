import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from week9_replay import (
    audit_evidence,
    _classify_positive_tests,
    _diff_hunks,
    normalize_junit_id,
    parse_junit,
    run_full_suite,
    seal_manifest,
    stable_positive_test_ids,
    replay_inventory,
)
import week9_replay


def test_stable_positive_requires_all_four_shared_runs():
    outcomes = {
        "base-1": {"test_price": "pass", "test_health": "pass", "test_flaky": "pass"},
        "base-2": {"test_price": "pass", "test_health": "pass", "test_flaky": "pass"},
        "head-1": {"test_price": "fail", "test_health": "pass", "test_flaky": "fail"},
        "head-2": {"test_price": "fail", "test_health": "pass", "test_flaky": "pass"},
    }

    result = stable_positive_test_ids(outcomes)

    assert result == ["test_price"]


def test_error_and_missing_ids_are_not_positive():
    outcomes = {
        "base-1": {"test_price": "pass", "test_setup": "pass"},
        "base-2": {"test_price": "pass", "test_setup": "pass"},
        "head-1": {"test_price": "fail", "test_setup": "error", "test_new": "fail"},
        "head-2": {"test_price": "fail", "test_setup": "error", "test_new": "fail"},
    }

    assert stable_positive_test_ids(outcomes) == ["test_price"]


def test_junit_normalization_matches_file_style_test_ids():
    assert normalize_junit_id("tests.test_math.Calc", "test_price[x]") == (
        "tests/test_math.py::Calc::test_price[x]"
    )
    assert normalize_junit_id("tests/test_math.py::Calc", "test_price[x]") == (
        "tests/test_math.py::Calc::test_price[x]"
    )


def test_junit_parser_rejects_duplicate_normalized_ids(tmp_path):
    xml = tmp_path / "duplicate.xml"
    xml.write_text(
        """<testsuite tests='2'>
        <testcase classname='tests.test_math' name='test_price'/>
        <testcase classname='tests/test_math.py' name='test_price'/>
        </testsuite>"""
    )

    with pytest.raises(ValueError, match="duplicate normalized test ID"):
        parse_junit(xml)


def test_junit_setup_error_is_not_a_test_failure(tmp_path):
    xml = tmp_path / "setup-error.xml"
    xml.write_text(
        "<testsuite tests='1'><testcase classname='tests.test_math' name='test_price'>"
        "<error message='fixture setup failed'/></testcase></testsuite>"
    )

    assert parse_junit(xml) == {"tests/test_math.py::test_price": "error"}


def test_audit_evidence_rejects_tampered_file_checksum(tmp_path):
    pair_dir = tmp_path / "pair"
    pair_dir.mkdir()
    (pair_dir / "pair.json").write_text('{"status":"completed"}\n')
    (pair_dir / "base-1.xml").write_text("<testsuite tests='0'/>\n")
    (pair_dir / "base-1.log").write_text("test log\n")
    (pair_dir / "base-1.json").write_text("{}\n")
    seal_manifest(pair_dir)
    (pair_dir / "base-1.log").write_text("changed\n")
    (pair_dir / "base-1.xml").unlink()

    result = audit_evidence(pair_dir)

    assert result["status"] == "evidence_invalid"
    assert any(reason.startswith("checksum_mismatch:") for reason in result["reasons"])
    assert "missing_file:base-1.xml" in result["reasons"]


def test_manifest_refuses_symlinked_evidence(tmp_path):
    pair_dir = tmp_path / "pair"
    pair_dir.mkdir()
    secret = tmp_path / "external.txt"
    secret.write_text("not part of evidence")
    (pair_dir / "pair.json").write_text('{"status":"completed"}\n')
    (pair_dir / "linked.log").symlink_to(secret)

    with pytest.raises(ValueError, match="symlink is not permitted"):
        seal_manifest(pair_dir)


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _semantic_pair(tmp_path, base_source, head_source, nodeids):
    repo = tmp_path / "semantic-repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "week9@example.test")
    _git(repo, "config", "user.name", "Week 9 fixture")
    (repo / "tests").mkdir()
    test_file = repo / "tests/test_semantic.py"
    test_file.write_text(base_source, encoding="utf-8")
    _git(repo, "add", "tests/test_semantic.py")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    test_file.write_text(head_source, encoding="utf-8")
    _git(repo, "commit", "-qam", "head")
    head = _git(repo, "rev-parse", "HEAD")
    diff_text = _git(repo, "diff", "--unified=0", base, head)
    evidence = tmp_path / "semantic-evidence"
    evidence.mkdir()
    for label in ("base-1", "head-1"):
        (evidence / f"{label}.json").write_text(
            json.dumps(
                {
                    "observer": {
                        "id_to_file": {
                            nodeid: "tests/test_semantic.py" for nodeid in nodeids
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
    change = {"hunks": _diff_hunks(diff_text), "tests": {}}
    classified = _classify_positive_tests(
        repo,
        base,
        head,
        nodeids,
        ["tests/test_semantic.py"],
        change,
        evidence,
        time.monotonic() + 30,
    )
    return classified["tests"]


def test_semantic_review_detects_deleted_statement_in_test_function(tmp_path):
    base = "def test_price():\n    assert 2 + 2 == 4\n"
    head = "def test_price():\n    pass\n"

    tests = _semantic_pair(
        tmp_path,
        base,
        head,
        ["tests/test_semantic.py::test_price"],
    )

    item = tests["tests/test_semantic.py::test_price"]
    assert item["status"] == "changed"
    assert item["hunk_ids"] == ["tests/test_semantic.py#1"]


def test_semantic_review_detects_parameterization_decorator_change(tmp_path):
    base = (
        "import pytest\n\n"
        "@pytest.mark.parametrize('value', [1, 2])\n"
        "def test_value(value):\n    assert value > 0\n"
    )
    head = (
        "import pytest\n\n"
        "@pytest.mark.parametrize('value', [0, 2])\n"
        "def test_value(value):\n    assert value > 0\n"
    )

    tests = _semantic_pair(
        tmp_path,
        base,
        head,
        ["tests/test_semantic.py::test_value[0]"],
    )

    item = tests["tests/test_semantic.py::test_value[0]"]
    assert item["status"] == "changed"
    assert item["hunk_ids"] == ["tests/test_semantic.py#1"]


def test_semantic_review_resolves_same_function_name_by_class(tmp_path):
    base = (
        "class First:\n"
        "    def test_same(self):\n        assert 1 == 1\n\n"
        "class Second:\n"
        "    def test_same(self):\n        assert 2 == 2\n"
    )
    head = (
        "class First:\n"
        "    def test_same(self):\n        assert 1 == 1\n\n"
        "class Second:\n"
        "    def test_same(self):\n        assert 2 == 3\n"
    )

    tests = _semantic_pair(
        tmp_path,
        base,
        head,
        [
            "tests/test_semantic.py::First::test_same",
            "tests/test_semantic.py::Second::test_same",
        ],
    )

    assert tests["tests/test_semantic.py::First::test_same"]["status"] == "unchanged"
    assert tests["tests/test_semantic.py::Second::test_same"]["status"] == "changed"


def test_fixture_full_replay(tmp_path):
    repo = tmp_path / "fixture-repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "week9@example.test")
    _git(repo, "config", "user.name", "Week 9 fixture")
    (repo / "app.py").write_text("def price():\n    return 10\n")
    (repo / "tests").mkdir()
    (repo / "tests/test_app.py").write_text(
        "from app import price\n\n"
        "def test_price():\n    assert price() == 10\n\n"
        "def test_health():\n    assert 2 + 2 == 4\n"
    )
    _git(repo, "add", "app.py", "tests/test_app.py")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text("def price():\n    return 11\n")
    _git(repo, "commit", "-qam", "regression")
    head = _git(repo, "rev-parse", "HEAD")
    base_tree = tmp_path / "base-tree"
    head_tree = tmp_path / "head-tree"
    _git(repo, "worktree", "add", "-q", "--detach", str(base_tree), base)
    _git(repo, "worktree", "add", "-q", "--detach", str(head_tree), head)

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    python = Path(sys.prefix) / "bin" / "python"
    if not python.is_file():
        python = Path(sys.executable)
    deadline = time.monotonic() + 120
    for label, tree in (
        ("base-1", base_tree),
        ("base-2", base_tree),
        ("head-1", head_tree),
        ("head-2", head_tree),
    ):
        result = run_full_suite(tree, python, evidence, label, deadline)
        assert result["complete"] is True, result.get("invalid_reasons")
        assert result["exit_code"] in {0, 1}

    pair = {
        "schema_version": 1,
        "source": "fixture",
        "repo": "fixture",
        "base": base,
        "head": head,
        "status": "completed",
    }
    (evidence / "pair.json").write_text(json.dumps(pair, sort_keys=True) + "\n")
    seal_manifest(evidence)

    result = audit_evidence(evidence)

    assert result["status"] == "completed"
    assert result["raw_positive_ids"] == ["tests/test_app.py::test_price"]
    assert result["test_modified_in_head"] is False
    assert "tests/test_app.py::test_health" not in result["raw_positive_ids"]
    run_record = json.loads((evidence / "head-1.json").read_text())
    assert str(tmp_path) not in json.dumps(run_record)
    assert str(tmp_path) not in (evidence / "head-1.log").read_text()


def test_full_suite_rejects_pytest_selection_from_project_config(tmp_path):
    tree = tmp_path / "tree"
    (tree / "tests").mkdir(parents=True)
    (tree / "pytest.ini").write_text("[pytest]\naddopts = -k price\n")
    (tree / "tests/test_selection.py").write_text(
        "def test_price():\n    assert True\n\ndef test_health():\n    assert True\n"
    )
    python = Path(sys.prefix) / "bin" / "python"
    if not python.is_file():
        python = Path(sys.executable)

    result = run_full_suite(
        tree, python, tmp_path / "evidence", "base-1", time.monotonic() + 60
    )

    assert result["complete"] is False
    assert any(
        "selection_options" in reason or "tests_deselected" in reason
        for reason in result["invalid_reasons"]
    )


def test_timeout_keeps_existing_xml_and_partial_log(tmp_path, monkeypatch):
    tree = tmp_path / "tree"
    tree.mkdir()

    def timeout(args, **_kwargs):
        junit = next(
            Path(arg.split("=", 1)[1]) for arg in args if arg.startswith("--junitxml=")
        )
        junit.write_text("<testsuite tests='0'/>\n")
        raise subprocess.TimeoutExpired(args, 1, output=b"partial output")

    monkeypatch.setattr(week9_replay, "_run_command", timeout)
    evidence = tmp_path / "evidence"
    python = Path(sys.prefix) / "bin" / "python"
    if not python.is_file():
        python = Path(sys.executable)

    result = run_full_suite(tree, python, evidence, "head-1", time.monotonic() + 30)

    assert result["complete"] is False
    assert result["status"] == "timeout"
    assert (evidence / "head-1.xml").is_file()
    assert "partial output" in (evidence / "head-1.log").read_text()
    assert str(tmp_path) not in json.dumps(result)


def test_no_ready_pairs_is_an_atomic_noop_without_worker_or_venv(tmp_path):
    output = tmp_path / "replay"
    report = replay_inventory(
        {"source_sha256": "a" * 64, "heads": [], "open_run_ids": [123]},
        tmp_path / "no-clone",
        output,
        "/missing/python3.13",
    )

    assert report["status"] == "no_ready_pairs"
    assert report["open_run_ids"] == [123]
    assert json.loads((output / "replay-summary.json").read_text())["selected"] == 0
    assert not (output / "venvs").exists()


def test_non_linux_worker_is_not_used_for_external_pairs(tmp_path, monkeypatch):
    monkeypatch.setattr(week9_replay.sys, "platform", "darwin")
    row = {"head": "b" * 40, "replay_eligible": True}
    output = tmp_path / "replay"

    report = replay_inventory(
        {"source_sha256": "a" * 64, "heads": [row], "open_run_ids": []},
        tmp_path / "repo",
        output,
        "/missing/python3.13",
    )

    assert report["status"] == "worker_unavailable"
    assert report["reason"] == "linux_required"
    assert not (output / "venvs").exists()


def test_replay_hard_caps_selection_at_three_pairs(tmp_path, monkeypatch):
    monkeypatch.setattr(week9_replay.sys, "platform", "linux")
    monkeypatch.setattr(
        week9_replay, "_python_supported", lambda _python: (True, "CPython 3 13")
    )
    heads = [f"{number:040x}" for number in range(1, 6)]
    inventory = {
        "source_sha256": "a" * 64,
        "repo": "pallets/jinja",
        "capture_status": "complete",
        "open_run_ids": [],
        "heads": [
            {
                "head": head,
                "replay_eligible": True,
                "representative_created_at": f"2026-12-0{number}T00:00:00Z",
                "representative_run_id": number,
            }
            for number, head in enumerate(heads, 1)
        ],
    }
    started = []

    def fake_pair(_inventory, row, _repo, final_dir, _python, timeout):
        started.append(row["head"])
        final_dir.mkdir(parents=True)
        (final_dir / "pair.json").write_text('{"status":"completed"}\n')
        return {
            "head": row["head"],
            "status": "completed",
            "fingerprint": "f" * 64,
            "wall_seconds": 0.01,
            "pair_timeout_s": timeout,
        }

    monkeypatch.setattr(week9_replay, "_run_pair", fake_pair)

    report = replay_inventory(
        inventory,
        tmp_path / "repo",
        tmp_path / "out",
        "/some/python3.13",
        max_pairs=99,
        pair_timeout_s=999,
        batch_timeout_s=9999,
    )

    assert len(started) == 3
    assert report["selected"] == 3
    assert report["deferred_by_design"] == 2
    assert report["pair_timeout_s"] == 300
    assert report["batch_timeout_s"] == 1200


def test_replay_resume_uses_new_attempt_dir_and_carries_spent_time(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(week9_replay.sys, "platform", "linux")
    monkeypatch.setattr(
        week9_replay, "_python_supported", lambda _python: (True, "CPython 3 13")
    )
    head = "1" * 40
    inventory = {
        "source_sha256": "b" * 64,
        "repo": "pallets/jinja",
        "capture_status": "complete",
        "open_run_ids": [],
        "heads": [
            {
                "head": head,
                "replay_eligible": True,
                "representative_created_at": "2026-12-01T00:00:00Z",
                "representative_run_id": 1,
            }
        ],
    }
    output = tmp_path / "out"
    dirs = []
    calls = []

    def fake_pair(_inventory, row, _repo, final_dir, _python, _timeout):
        time.sleep(0.03)
        dirs.append(final_dir)
        calls.append(len(calls))
        final_dir.mkdir(parents=True)
        status = "interrupted" if len(calls) == 1 else "completed"
        (final_dir / "pair.json").write_text(json.dumps({"status": status}) + "\n")
        return {
            "head": row["head"],
            "status": status,
            "fingerprint": "e" * 64,
            "wall_seconds": 0.1,
        }

    monkeypatch.setattr(week9_replay, "_run_pair", fake_pair)
    first = replay_inventory(inventory, tmp_path / "repo", output, "/some/python3.13")
    second = replay_inventory(inventory, tmp_path / "repo", output, "/some/python3.13")

    assert first["status"] == "pilot_incomplete"
    assert second["status"] == "pilot_complete"
    assert dirs[1] == dirs[0] / "attempt-02"
    assert second["cumulative_wall_seconds"] >= 0.03


def test_replay_output_lock_rejects_concurrent_writer(tmp_path, monkeypatch):
    monkeypatch.setattr(week9_replay.sys, "platform", "linux")
    monkeypatch.setattr(
        week9_replay, "_python_supported", lambda _python: (True, "CPython 3 13")
    )
    output = tmp_path / "out"
    output.mkdir()
    lock_path = output / ".week9-replay.lock"
    with lock_path.open("a+b") as lock:
        week9_replay.fcntl.flock(lock.fileno(), week9_replay.fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            replay_inventory(
                {
                    "source_sha256": "c" * 64,
                    "repo": "pallets/jinja",
                    "heads": [{"head": "2" * 40, "replay_eligible": True}],
                },
                tmp_path / "repo",
                output,
                "/some/python3.13",
            )
