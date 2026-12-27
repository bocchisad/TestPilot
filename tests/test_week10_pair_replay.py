from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from week10_pair_replay import (
    _call_and_save,
    _finalize_pair,
    _manifest_integrity,
    _script_provenance,
    _validate_run_record,
    audit_evidence,
    classify_outcomes,
    parse_junit,
    replay_pair,
    seal_manifest,
    validate_revision,
)


def _four_runs() -> dict[str, dict[str, str]]:
    return {
        "base-1": {"tests/test_old.py::test_regression": "pass"},
        "base-2": {"tests/test_old.py::test_regression": "pass"},
        "head-1": {"tests/test_old.py::test_regression": "fail"},
        "head-2": {"tests/test_old.py::test_regression": "fail"},
    }


def test_script_provenance_hashes_runner_and_observer() -> None:
    provenance = _script_provenance()

    assert set(provenance) == {
        "week10_pair_replay.py",
        "week9_pytest_observer.py",
    }
    assert all(len(item["git_blob_sha1"]) == 40 for item in provenance.values())
    assert all(len(item["sha256"]) == 64 for item in provenance.values())


def test_timeout_preserves_partial_stdout_and_stderr(tmp_path, monkeypatch) -> None:
    pair_dir = tmp_path / "evidence"
    pair_dir.mkdir()

    def raise_timeout(args, **_kwargs):
        raise subprocess.TimeoutExpired(
            args, 1, output=b"partial stdout", stderr=b"partial stderr"
        )

    monkeypatch.setattr("week10_pair_replay._run", raise_timeout)
    record = _call_and_save(
        command=["tox", "run"],
        tree=tmp_path,
        pair_dir=pair_dir,
        label="base-1",
        deadline=1,
        network_prefix=["unshare", "--net", "--"],
    )

    assert record["argv"] == ["unshare", "--net", "--", "tox", "run"]
    assert record["invalid_reasons"] == ["timeout"]
    assert "partial stdout" in (pair_dir / "base-1.log").read_text()
    assert "partial stderr" in (pair_dir / "base-1.log").read_text()


def test_classify_outcomes_accepts_stable_shared_failure() -> None:
    result = classify_outcomes(_four_runs())

    assert result["status"] == "completed"
    assert result["positive_ids"] == ["tests/test_old.py::test_regression"]
    assert result["shared_test_count"] == 1


def test_classify_outcomes_excludes_new_head_test() -> None:
    runs = _four_runs()
    runs["head-1"]["tests/test_new.py::test_added"] = "fail"
    runs["head-2"]["tests/test_new.py::test_added"] = "fail"

    result = classify_outcomes(runs)

    assert "tests/test_new.py::test_added" not in result["positive_ids"]
    assert result["shared_test_count"] == 1


def test_classify_outcomes_excludes_flaky_and_missing_ids() -> None:
    runs = _four_runs()
    runs["base-2"]["tests/test_old.py::test_regression"] = "fail"
    runs["head-1"]["tests/test_only_once.py::test_missing"] = "fail"

    result = classify_outcomes(runs)

    assert result["positive_ids"] == []
    assert result["shared_test_count"] == 1


def test_classify_outcomes_rejects_incomplete_run_set() -> None:
    runs = _four_runs()
    del runs["head-2"]

    result = classify_outcomes(runs)

    assert result["status"] == "evidence_invalid"
    assert result["positive_ids"] == []


def test_parse_junit_rejects_duplicate_normalized_ids(tmp_path) -> None:
    junit = tmp_path / "duplicate.xml"
    junit.write_text(
        "<testsuite><testcase classname='tests.test_x' name='test_same'/>"
        "<testcase classname='tests.test_x' name='test_same'/></testsuite>",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate normalized test ID"):
        parse_junit(junit)


def test_run_record_rejects_collection_error(tmp_path) -> None:
    test_id = "tests/test_x.py::test_one"
    (tmp_path / "base-1.xml").write_text(
        "<testsuite><testcase classname='tests.test_x' name='test_one'/></testsuite>",
        encoding="utf-8",
    )
    (tmp_path / "base-1.json").write_text(
        json.dumps(
            {
                "complete": True,
                "exit_code": 1,
                "observer": {
                    "collection_finished": True,
                    "exit_status": 1,
                    "collection_errors": ["tests/test_broken.py"],
                    "deselected_count": 0,
                    "selected_options": {},
                    "collected_ids": [test_id],
                    "outcomes": {test_id: "pass"},
                },
            }
        ),
        encoding="utf-8",
    )

    _outcomes, reasons = _validate_run_record(tmp_path, "base-1")

    assert "collection_errors:base-1" in reasons


def test_manifest_integrity_detects_changed_evidence(tmp_path) -> None:
    (tmp_path / "pair.json").write_text("{}\n", encoding="utf-8")
    evidence = tmp_path / "base-1.log"
    evidence.write_text("initial\n", encoding="utf-8")
    seal_manifest(tmp_path)

    assert _manifest_integrity(tmp_path)
    evidence.write_text("changed\n", encoding="utf-8")
    assert not _manifest_integrity(tmp_path)


def test_evidence_audit_excludes_new_head_test(tmp_path) -> None:
    old_id = "tests/test_old.py::test_regression"
    new_id = "tests/test_new.py::test_added"
    for label in ("base-1", "base-2", "head-1", "head-2"):
        is_head = label.startswith("head-")
        outcomes = {old_id: "fail" if is_head else "pass"}
        if is_head:
            outcomes[new_id] = "fail"
        cases = []
        for test_id, outcome in outcomes.items():
            file_name, test_name = test_id.split("::")
            classname = file_name.removesuffix(".py").replace("/", ".")
            failure = "<failure/>" if outcome == "fail" else ""
            cases.append(
                f"<testcase classname='{classname}' name='{test_name}'>{failure}</testcase>"
            )
        (tmp_path / f"{label}.xml").write_text(
            f"<testsuite>{''.join(cases)}</testsuite>", encoding="utf-8"
        )
        (tmp_path / f"{label}.log").write_text("complete\n", encoding="utf-8")
        (tmp_path / f"{label}.json").write_text(
            json.dumps(
                {
                    "complete": True,
                    "exit_code": 1 if is_head else 0,
                    "observer": {
                        "exit_status": int(is_head),
                        "collection_finished": True,
                        "collection_errors": [],
                        "deselected_count": 0,
                        "selected_options": {},
                        "collected_ids": sorted(outcomes),
                        "outcomes": outcomes,
                        "id_to_file": {
                            test_id: test_id.split("::", 1)[0] for test_id in outcomes
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
    (tmp_path / "pair.json").write_text(
        json.dumps({"status": "completed", "head_changed_paths": ["src/pluggy.py"]}),
        encoding="utf-8",
    )
    seal_manifest(tmp_path)

    result = audit_evidence(tmp_path)

    assert result["status"] == "completed"
    assert result["raw_positive_ids"] == [old_id]
    assert result["shared_test_count"] == 1
    assert result["test_modified_in_head"] is False


@pytest.mark.parametrize(
    "revision",
    [
        "3fc9e561ea7e72a95549673d79ebdaf4a9fae829",
        "0" * 40,
        "a" * 40,
    ],
)
def test_validate_revision_accepts_full_lowercase_git_sha(revision: str) -> None:
    assert validate_revision(revision) == revision


@pytest.mark.parametrize("revision", ["", "a" * 39, "A" * 40, "g" * 40, "sha"])
def test_validate_revision_rejects_invalid_git_sha(revision: str) -> None:
    with pytest.raises(ValueError):
        validate_revision(revision)


@pytest.mark.parametrize(
    "old_name", ["base-1.xml", ".head-2.observer.json", "pair.json"]
)
def test_replay_preserves_existing_output(tmp_path, old_name):
    out = tmp_path / "evidence"
    out.mkdir()
    old = out / old_name
    old.write_text("previous")
    with pytest.raises(FileExistsError, match="empty output"):
        replay_pair(tmp_path, sys.executable, out, run_tests=True)
    assert list(out.iterdir()) == [old]
    assert old.read_text() == "previous"


@pytest.mark.parametrize(
    ("pytest_exit", "tox_exit", "reason"),
    [
        (0, 0, None),
        (None, 0, "invalid_pytest_exit"),
        (False, 0, "invalid_pytest_exit"),
        (2, 1, "invalid_pytest_exit"),
        (0, 1, "tox_pytest_exit_mismatch"),
        (1, 1, "pytest_junit_exit_mismatch"),
    ],
)
def test_record_checks_observer_exit_and_actual_command(
    tmp_path, monkeypatch, pytest_exit, tox_exit, reason
):
    node = "tests/test_x.py::test_one"

    def fake_run(args, **kwargs):
        (tmp_path / "base-1.xml").write_text(
            "<testsuite><testcase classname='tests.test_x' name='test_one'/></testsuite>"
        )
        observer = {
            "collection_finished": True,
            "collected_ids": [node],
            "outcomes": {node: "pass"},
        }
        if pytest_exit is not None:
            observer["exit_status"] = pytest_exit
        (tmp_path / ".base-1.observer.json").write_text(json.dumps(observer))
        return subprocess.CompletedProcess(args, tox_exit, b"", b"")

    monkeypatch.setattr("week10_pair_replay._run", fake_run)
    record = _call_and_save(
        command=["tox", "run"],
        tree=tmp_path,
        pair_dir=tmp_path,
        label="base-1",
        deadline=1,
        network_prefix=["unshare", "--net", "--"],
    )
    assert record["argv"] == ["unshare", "--net", "--", "tox", "run"]
    assert record["complete"] is (reason is None)
    if reason:
        assert f"{reason}:base-1" in record["invalid_reasons"]


@pytest.mark.parametrize("slow_step", ["audit", "final_manifest"])
def test_deadline_includes_evidence_validation(tmp_path, monkeypatch, slow_step):
    import week10_pair_replay as runner

    now = 1

    def audit(directory):
        nonlocal now
        if slow_step == "audit":
            now = 301
        return {"status": "completed"}

    def seal(directory):
        nonlocal now
        if "evidence_audit" in result:
            now = 301

    result = {"status": "completed", "positive": True}
    monkeypatch.setattr(runner.time, "monotonic", lambda: now)
    monkeypatch.setattr(runner, "audit_evidence", audit)
    monkeypatch.setattr(runner, "seal_manifest", seal)
    with pytest.raises(subprocess.TimeoutExpired):
        _finalize_pair(tmp_path, result, started=1, deadline=301)
