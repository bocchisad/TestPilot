"""Evidence-first replay for the pinned Week 10 Pluggy PR pair.

The external suite is never run unless ``--run-tests`` is supplied. The
``--prepare-only`` option builds both wheels and tox environments without pytest.
Replays require Linux, the pinned PyPy release, and an OS network namespace.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

EXPECTED_REPO = "pytest-dev/pluggy"
EXPECTED_BASE = "3fc9e561ea7e72a95549673d79ebdaf4a9fae829"
EXPECTED_HEAD = "73d51663b7d560079492f4e0cf0cd86a141ad061"
EXPECTED_PYPY = (3, 10, 16)
EXPECTED_TOX = "4.65.0"
EXPECTED_COVERAGE = "7.16.2"
PAIR_TIMEOUT_S = 300
RUN_LABELS = ("base-1", "base-2", "head-1", "head-2")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SCRIPT_DIR = Path(__file__).resolve().parent


def normalize_junit_id(classname: str, name: str) -> str:
    """Use the existing Week 7 file-style JUnit identity convention."""
    if "::" in classname or "/" in classname or classname.endswith(".py"):
        return f"{classname}::{name}" if classname else name
    parts = classname.split(".") if classname else []
    if not parts:
        return name
    last = parts[-1]
    is_class = (
        bool(last)
        and last[0].isupper()
        and all(char.isascii() and (char.isalnum() or char == "_") for char in last)
    )
    if is_class and len(parts) > 1:
        return f"{'/'.join(parts[:-1])}.py::{last}::{name}"
    return f"{'/'.join(parts)}.py::{name}"


def parse_junit(path: str | Path) -> dict[str, str]:
    root = ET.parse(path).getroot()
    outcomes: dict[str, str] = {}
    for case in root.iter("testcase"):
        test_id = normalize_junit_id(case.get("classname", ""), case.get("name", ""))
        if test_id in outcomes:
            raise ValueError(f"duplicate normalized test ID: {test_id}")
        if case.find("error") is not None:
            outcome = "error"
        elif case.find("failure") is not None:
            outcome = "fail"
        elif case.find("skipped") is not None:
            outcome = "skip"
        else:
            outcome = "pass"
        outcomes[test_id] = outcome
    return outcomes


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


def _atomic_text(path: Path, value: str) -> None:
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
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _git_blob_sha1(path: Path) -> str:
    contents = path.read_bytes()
    header = f"blob {len(contents)}\0".encode()
    return hashlib.sha1(header + contents).hexdigest()


def _script_provenance() -> dict[str, dict[str, str]]:
    scripts = {
        "week10_pair_replay.py": Path(__file__).resolve(),
        "week9_pytest_observer.py": SCRIPT_DIR / "week9_pytest_observer.py",
    }
    provenance = {}
    for name, path in scripts.items():
        if not path.is_file():
            raise ValueError(f"required test instrumentation script is missing: {name}")
        provenance[name] = {
            "git_blob_sha1": _git_blob_sha1(path),
            "sha256": _sha256(path),
        }
    return provenance


def seal_manifest(pair_dir: str | Path) -> dict[str, Any]:
    directory = Path(pair_dir)
    entries = []
    for path in sorted(item for item in directory.rglob("*") if item.is_file()):
        if path.is_symlink() or path.name == "manifest.json":
            continue
        entries.append(
            {
                "path": path.relative_to(directory).as_posix(),
                "sha256": _sha256(path),
                "size_bytes": path.stat().st_size,
            }
        )
    manifest = {"schema_version": 1, "files": entries}
    _atomic_json(directory / "manifest.json", manifest)
    return manifest


def _manifest_integrity(pair_dir: Path) -> bool:
    try:
        manifest = json.loads((pair_dir / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    files = manifest.get("files")
    if not isinstance(files, list):
        return False
    listed: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            return False
        relative = Path(entry["path"])
        if relative.is_absolute() or ".." in relative.parts or entry["path"] in listed:
            return False
        listed.add(entry["path"])
        path = pair_dir / relative
        if (
            path.is_symlink()
            or not path.resolve().is_relative_to(pair_dir.resolve())
            or not path.is_file()
            or _sha256(path) != entry.get("sha256")
        ):
            return False
    return "pair.json" in listed


def _validate_run_record(
    pair_dir: Path, label: str
) -> tuple[dict[str, str], list[str]]:
    reasons: list[str] = []
    xml_path = pair_dir / f"{label}.xml"
    record_path = pair_dir / f"{label}.json"
    if not xml_path.is_file() or not record_path.is_file():
        return {}, [f"missing_run_files:{label}"]
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}, [f"invalid_run_json:{label}"]
    observer = record.get("observer")
    if not isinstance(observer, dict):
        return {}, [f"missing_observer:{label}"]
    tox_exit = record.get("exit_code")
    pytest_exit = observer.get("exit_status")
    if (
        record.get("complete") is not True
        or type(tox_exit) is not int
        or tox_exit not in (0, 1)
    ):
        reasons.append(f"incomplete_pytest:{label}")
    if type(pytest_exit) is not int or pytest_exit not in (0, 1):
        reasons.append(f"invalid_pytest_exit:{label}")
    elif pytest_exit != tox_exit:
        reasons.append(f"tox_pytest_exit_mismatch:{label}")
    if not observer.get("collection_finished"):
        reasons.append(f"collection_not_finished:{label}")
    if observer.get("collection_errors"):
        reasons.append(f"collection_errors:{label}")
    if observer.get("deselected_count", 0) != 0:
        reasons.append(f"tests_deselected:{label}")
    if observer.get("selected_options"):
        reasons.append(f"selection_options:{label}")
    collected = observer.get("collected_ids")
    observer_outcomes = observer.get("outcomes")
    if not isinstance(collected, list) or not isinstance(observer_outcomes, dict):
        return {}, [*reasons, f"invalid_observer_ids:{label}"]
    if len(collected) != len(set(collected)):
        reasons.append(f"duplicate_collected_ids:{label}")
    try:
        junit = parse_junit(xml_path)
    except (OSError, ET.ParseError, ValueError) as exc:
        return {}, [*reasons, f"invalid_junit:{label}:{type(exc).__name__}"]
    if pytest_exit != int(any(value in ("fail", "error") for value in junit.values())):
        reasons.append(f"pytest_junit_exit_mismatch:{label}")
    if set(junit) != set(collected):
        reasons.append(f"collection_junit_mismatch:{label}")
    if set(observer_outcomes) != set(junit):
        reasons.append(f"outcome_junit_mismatch:{label}")
    else:
        for test_id, outcome in junit.items():
            if observer_outcomes[test_id] != outcome:
                reasons.append(f"outcome_mismatch:{label}:{test_id}")
                break
    return junit, reasons


def audit_evidence(pair_dir: str | Path) -> dict[str, Any]:
    directory = Path(pair_dir)
    reasons: list[str] = []
    try:
        pair = json.loads((directory / "pair.json").read_text(encoding="utf-8"))
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "status": "evidence_invalid",
            "positive": None,
            "reasons": [type(exc).__name__],
        }
    if pair.get("status") not in {"completed", "no_stable_tests"}:
        reasons.append("pair_not_completed")
    files = manifest.get("files")
    if not isinstance(files, list):
        files = []
        reasons.append("invalid_manifest_files")
    listed: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            reasons.append("invalid_manifest_entry")
            continue
        relative = Path(entry["path"])
        if relative.is_absolute() or ".." in relative.parts or entry["path"] in listed:
            reasons.append("unsafe_or_duplicate_manifest_path")
            continue
        listed.add(entry["path"])
        path = directory / relative
        if path.is_symlink() or not path.resolve().is_relative_to(directory.resolve()):
            reasons.append(f"unsafe_file:{entry['path']}")
        elif not path.is_file() or _sha256(path) != entry.get("sha256"):
            reasons.append(f"checksum_mismatch:{entry['path']}")
    for label in RUN_LABELS:
        for suffix in ("xml", "log", "json"):
            if f"{label}.{suffix}" not in listed:
                reasons.append(f"not_manifested:{label}.{suffix}")
    if "pair.json" not in listed:
        reasons.append("not_manifested:pair.json")

    outcomes: dict[str, dict[str, str]] = {}
    for label in RUN_LABELS:
        outcomes[label], run_reasons = _validate_run_record(directory, label)
        reasons.extend(run_reasons)
    if reasons:
        return {
            "status": "evidence_invalid",
            "positive": None,
            "reasons": sorted(set(reasons)),
        }

    shared = set.intersection(*(set(outcomes[label]) for label in RUN_LABELS))
    stable = sorted(
        test_id
        for test_id in shared
        if all(outcomes[label][test_id] in {"pass", "fail"} for label in RUN_LABELS)
        and outcomes["base-1"][test_id] == outcomes["base-2"][test_id]
        and outcomes["head-1"][test_id] == outcomes["head-2"][test_id]
    )
    positives = sorted(
        test_id
        for test_id in stable
        if outcomes["base-1"][test_id] == "pass"
        and outcomes["head-1"][test_id] == "fail"
    )
    try:
        head_record = json.loads(
            (directory / "head-1.json").read_text(encoding="utf-8")
        )
        id_to_file = head_record.get("observer", {}).get("id_to_file", {})
    except (OSError, json.JSONDecodeError):
        id_to_file = {}
    changed_paths = set(pair.get("head_changed_paths", []))
    modified_by_id = {
        test_id: (
            id_to_file[test_id].replace("\\", "/") in changed_paths
            if isinstance(id_to_file.get(test_id), str)
            else None
        )
        for test_id in positives
    }
    values = [value for value in modified_by_id.values() if value is not None]
    return {
        "status": "completed" if stable else "no_stable_tests",
        "positive": bool(positives),
        "raw_positive_ids": positives,
        "shared_test_count": len(shared),
        "stable_test_count": len(stable),
        "test_modified_in_head": (
            any(values) if values and len(values) == len(positives) else None
        ),
        "test_modified_by_id": modified_by_id,
        "reasons": [],
    }


def validate_revision(revision: str) -> str:
    """Return a full Git SHA or reject a tag, abbreviation, or malformed value."""
    if not isinstance(revision, str) or not _SHA_RE.fullmatch(revision):
        raise ValueError("revision must be a full lowercase 40-character Git SHA")
    return revision


def classify_outcomes(outcomes: dict[str, dict[str, str]]) -> dict[str, Any]:
    """Classify only complete, shared, stable pass/pass -> fail/fail test IDs."""
    if any(label not in outcomes for label in RUN_LABELS):
        return {
            "status": "evidence_invalid",
            "reason": "four_complete_runs_required",
            "shared_test_count": 0,
            "positive_ids": [],
        }
    shared = set.intersection(*(set(outcomes[label]) for label in RUN_LABELS))
    positives = sorted(
        test_id
        for test_id in shared
        if outcomes["base-1"][test_id] == outcomes["base-2"][test_id] == "pass"
        and outcomes["head-1"][test_id] == outcomes["head-2"][test_id] == "fail"
    )
    return {
        "status": "completed",
        "shared_test_count": len(shared),
        "positive_ids": positives,
    }


def _run(
    args: list[str],
    *,
    cwd: Path,
    deadline: float,
    env: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(args, 0)
    return subprocess.run(
        args,
        cwd=cwd,
        input=input_bytes,
        capture_output=True,
        check=False,
        timeout=remaining,
        env=env,
    )


def _git(repo: Path, *args: str, deadline: float) -> str:
    result = _run(["git", *args], cwd=repo, deadline=deadline)
    if result.returncode:
        raise RuntimeError(
            (result.stderr or result.stdout).decode(errors="replace")[-3000:]
        )
    return result.stdout.decode(errors="replace").strip()


def _validate_source(repo: Path, base: str, head: str, deadline: float) -> None:
    validate_revision(base)
    validate_revision(head)
    remote = _git(repo, "remote", "get-url", "origin", deadline=deadline)
    if remote.rstrip("/").removesuffix(".git") not in {
        "https://github.com/pytest-dev/pluggy",
        "git@github.com:pytest-dev/pluggy",
    }:
        raise ValueError("origin is not the pinned pytest-dev/pluggy repository")
    if (base, head) != (EXPECTED_BASE, EXPECTED_HEAD):
        raise ValueError("only the preregistered PR #818 base/head pair is allowed")
    for revision in (base, head):
        _git(repo, "cat-file", "-e", f"{revision}^{{commit}}", deadline=deadline)
    bases = set(
        _git(repo, "merge-base", "--all", base, head, deadline=deadline).split()
    )
    if bases != {base}:
        raise ValueError("pinned base must be the unique merge base of the head")
    diff = _run(["git", "diff", "--quiet", base, head], cwd=repo, deadline=deadline)
    if diff.returncode == 0:
        raise ValueError("base/head diff is empty")
    if diff.returncode != 1:
        raise RuntimeError("git diff failed while validating the pinned pair")


def _pypy_details(python: Path, deadline: float) -> dict[str, Any]:
    result = _run(
        [
            str(python),
            "-c",
            "import json,platform,sys; print(json.dumps({'implementation': platform.python_implementation(), 'version': list(sys.version_info[:3]), 'version_string': sys.version}))",
        ],
        cwd=Path.cwd(),
        deadline=deadline,
        env={**os.environ, "PYTHONNOUSERSITE": "1"},
    )
    if result.returncode:
        raise ValueError("the selected Python cannot run")
    details = json.loads(result.stdout.decode())
    if (
        details["implementation"] != "PyPy"
        or tuple(details["version"]) != EXPECTED_PYPY
    ):
        raise ValueError(
            f"expected PyPy {'.'.join(map(str, EXPECTED_PYPY))}; got {details['version_string']}"
        )
    return details


def _network_isolator(deadline: float) -> list[str]:
    if platform.system() != "Linux":
        raise ValueError("Linux is required for the registered Ubuntu PyPy stratum")
    unshare = shutil.which("unshare")
    if unshare is None:
        raise ValueError(
            "unshare is unavailable; pytest network isolation cannot be enforced"
        )
    probe = _run([unshare, "--net", "--", "true"], cwd=Path.cwd(), deadline=deadline)
    if probe.returncode:
        raise ValueError(
            "unshare --net is unavailable; pytest network isolation cannot be enforced"
        )
    return [unshare, "--net", "--"]


def _call_and_save(
    *,
    command: list[str],
    tree: Path,
    pair_dir: Path,
    label: str,
    deadline: float,
    network_prefix: list[str],
) -> dict[str, Any]:
    junit = pair_dir / f"{label}.xml"
    log = pair_dir / f"{label}.log"
    record_path = pair_dir / f"{label}.json"
    sidecar = pair_dir / f".{label}.observer.json"
    home = pair_dir / f".home-{label}"
    temp = pair_dir / f".tmp-{label}"
    home.mkdir()
    temp.mkdir()
    env = {
        **os.environ,
        "HOME": str(home),
        "TMPDIR": str(temp),
        "TEMP": str(temp),
        "TMP": str(temp),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PIP_NO_INDEX": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PYTHONPATH": str(SCRIPT_DIR),
        "PYTEST_PLUGINS": "week9_pytest_observer",
        "PYTEST_ADDOPTS": f"--junitxml={junit} --week9-sidecar={sidecar}",
        "TOX_OVERRIDE": (
            "testenv.pass_env+=PYTHONPATH,PYTEST_PLUGINS,PYTEST_ADDOPTS,"
            "HOME,TMPDIR,TEMP,TMP,PIP_NO_INDEX,PIP_DISABLE_PIP_VERSION_CHECK"
        ),
    }
    started = time.monotonic()
    actual_command = [*network_prefix, *command]
    try:
        result = _run(actual_command, cwd=tree, deadline=deadline, env=env)
        log_data = result.stdout + b"\n--- stderr ---\n" + result.stderr
        log_text = log_data.decode(errors="replace")
        for raw, replacement in (
            (str(pair_dir), "$PAIR_DIR"),
            (str(tree), "$TREE"),
            (str(home), "$HOME"),
            (str(temp), "$TMP"),
        ):
            log_text = log_text.replace(raw, replacement)
        _atomic_text(log, log_text)
        try:
            observer = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            observer = None
        if observer is not None:
            observer["invocation_args"] = [
                item.replace(str(pair_dir), "$PAIR_DIR")
                for item in observer.get("invocation_args", [])
            ]
        record = {
            "schema_version": 1,
            "attempt": label,
            "argv": actual_command,
            "exit_code": result.returncode,
            "wall_seconds": round(time.monotonic() - started, 3),
            "complete": result.returncode in {0, 1}
            and observer is not None
            and junit.is_file(),
            "observer": observer,
            "instrumentation": {
                "plugin": "week9_pytest_observer",
                "junit": f"{label}.xml",
                "sidecar": f".{label}.observer.json",
                "selected_test_flags": [],
                "network_isolation": "unshare --net",
            },
        }
        _atomic_json(record_path, record)
        if record["complete"]:
            _outcomes, reasons = _validate_run_record(pair_dir, label)
            record["invalid_reasons"] = reasons
            record["complete"] = not reasons
        else:
            record["invalid_reasons"] = ["test_command_or_evidence_incomplete"]
        _atomic_json(record_path, record)
        return record
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or b""
        stderr = exc.stderr or b""
        if isinstance(stdout, str):
            stdout = stdout.encode()
        if isinstance(stderr, str):
            stderr = stderr.encode()
        log_text = (stdout + b"\n--- stderr ---\n" + stderr).decode(errors="replace")
        for raw, replacement in (
            (str(pair_dir), "$PAIR_DIR"),
            (str(tree), "$TREE"),
            (str(home), "$HOME"),
            (str(temp), "$TMP"),
        ):
            log_text = log_text.replace(raw, replacement)
        _atomic_text(log, log_text)
        record = {
            "schema_version": 1,
            "attempt": label,
            "argv": actual_command,
            "exit_code": None,
            "wall_seconds": round(time.monotonic() - started, 3),
            "complete": False,
            "observer": None,
            "invalid_reasons": ["timeout"],
        }
        _atomic_json(record_path, record)
        return record
    finally:
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(temp, ignore_errors=True)


def _finalize_pair(
    out_dir: Path, result: dict[str, Any], started: float, deadline: float
) -> None:
    def check_time() -> float:
        now = time.monotonic()
        if now >= deadline:
            raise subprocess.TimeoutExpired("evidence audit", deadline - started)
        return now

    check_time()
    _atomic_json(out_dir / "pair.json", result)
    seal_manifest(out_dir)
    check_time()
    audit = audit_evidence(out_dir)
    result["wall_seconds"] = round(check_time() - started, 3)
    result["evidence_audit"] = audit
    result["test_modified_in_head"] = audit.get("test_modified_in_head")
    result["test_modified_by_id"] = audit.get("test_modified_by_id", {})
    if audit["status"] in {"evidence_invalid", "no_stable_tests"}:
        result["status"] = audit["status"]
        result["positive"] = None if audit["status"] == "evidence_invalid" else False
        result["raw_positive_ids"] = audit.get("raw_positive_ids", [])
    _atomic_json(out_dir / "pair.json", result)
    seal_manifest(out_dir)
    check_time()


def replay_pair(
    repo: str | Path,
    python: str | Path,
    out_dir: str | Path,
    *,
    base: str = EXPECTED_BASE,
    head: str = EXPECTED_HEAD,
    timeout_s: int = PAIR_TIMEOUT_S,
    run_tests: bool = False,
    prepare_only: bool = False,
) -> dict[str, Any]:
    """Run the four pinned suite repetitions, or return preflight only.

    Test execution is opt-in through ``run_tests=True`` / CLI ``--run-tests``.
    Dependency setup can be measured without tests with ``prepare_only=True``.
    """
    if run_tests and prepare_only:
        raise ValueError("choose either --run-tests or --prepare-only")
    repo = Path(repo).resolve()
    python = Path(os.path.abspath(python))
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if any(out_dir.iterdir()):
        raise FileExistsError(f"Use a new or empty output directory: {out_dir}")
    # Reserve an empty bind mount exclusively, even for simultaneous starts.
    (out_dir / "pair.json").touch(exist_ok=False)
    started = time.monotonic()
    deadline = started + min(max(timeout_s, 1), PAIR_TIMEOUT_S)
    result: dict[str, Any] = {
        "schema_version": 1,
        "source": EXPECTED_REPO,
        "pr_number": 818,
        "base": base,
        "head": head,
        "status": "preflight_only",
        "pytest_started": False,
        "pair_timeout_s": min(max(timeout_s, 1), PAIR_TIMEOUT_S),
        "host_platform": platform.platform(),
        "runner_sha256": _sha256(Path(__file__)),
    }
    setup_steps: list[dict[str, Any]] = []
    result["setup_steps"] = setup_steps
    work_root = Path(tempfile.mkdtemp(prefix="week10-work-"))
    worktrees: list[Path] = []
    try:
        result["script_provenance"] = _script_provenance()
        if platform.system() != "Linux":
            raise ValueError("Linux is required for the registered Ubuntu PyPy stratum")
        _validate_source(repo, base, head, deadline)
        result["python"] = _pypy_details(python, deadline)
        network_prefix = _network_isolator(deadline)
        result["network_isolation"] = "unshare --net"
        if not run_tests and not prepare_only:
            result.update(
                status="preflight_ready", reason="explicit_run_tests_flag_required"
            )
            result["wall_seconds"] = round(time.monotonic() - started, 3)
            _atomic_json(out_dir / "pair.json", result)
            seal_manifest(out_dir)
            return result
        tox = python.parent / "tox"
        coverage = python.parent / "coverage"

        trees: dict[str, Path] = {}
        for name, revision in (("base", base), ("head", head)):
            tree = work_root / name
            step_started = time.monotonic()
            _git(
                repo,
                "worktree",
                "add",
                "--detach",
                str(tree),
                revision,
                deadline=deadline,
            )
            worktrees.append(tree)
            trees[name] = tree
            setup_steps.append(
                {
                    "name": f"{name}-worktree",
                    "wall_seconds": round(time.monotonic() - step_started, 3),
                    "exit_code": 0,
                }
            )
        result["worktree_shas"] = {
            name: _git(tree, "rev-parse", "HEAD", deadline=deadline)
            for name, tree in trees.items()
        }
        result["base_head_changed_paths"] = _git(
            repo, "diff", "--name-only", base, head, deadline=deadline
        ).splitlines()
        result["head_changed_paths"] = _git(
            repo,
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-r",
            head,
            deadline=deadline,
        ).splitlines()

        # Install/build commands happen before pytest but remain inside the 300s pair cap.
        step_started = time.monotonic()
        install = _run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--upgrade",
                "pip==26.2.2",
                "setuptools==84.2.1",
                f"tox=={EXPECTED_TOX}",
                f"coverage=={EXPECTED_COVERAGE}",
            ],
            cwd=repo,
            deadline=deadline,
            env={**os.environ, "PIP_DISABLE_PIP_VERSION_CHECK": "1"},
        )
        _atomic_text(
            out_dir / "runtime-install.log",
            (install.stdout + b"\n--- stderr ---\n" + install.stderr).decode(
                errors="replace"
            ),
        )
        if install.returncode:
            raise ValueError("isolated PyPy CI tools could not be installed")
        setup_steps.append(
            {
                "name": "runtime-tools",
                "wall_seconds": round(time.monotonic() - step_started, 3),
                "exit_code": install.returncode,
            }
        )

        for command in ([str(tox), "--version"], [str(coverage), "--version"]):
            version = _run(command, cwd=repo, deadline=deadline)
            if version.returncode:
                raise ValueError(f"missing CI tool: {command[0]}")
            result.setdefault("ci_tools", []).append(
                version.stdout.decode(errors="replace").strip()
            )
        if not any(EXPECTED_TOX in value for value in result["ci_tools"]):
            raise ValueError(f"expected tox {EXPECTED_TOX}")
        if not any(EXPECTED_COVERAGE in value for value in result["ci_tools"]):
            raise ValueError(f"expected coverage {EXPECTED_COVERAGE}")

        build_python = Path(sys.executable)
        wheels: dict[str, Path] = {}
        for name, tree in trees.items():
            wheel_dir = out_dir / "wheels" / name
            wheel_dir.mkdir(parents=True, exist_ok=True)
            step_started = time.monotonic()
            build = _run(
                [
                    str(build_python),
                    "-m",
                    "pip",
                    "wheel",
                    "--no-deps",
                    "--wheel-dir",
                    str(wheel_dir),
                    ".",
                ],
                cwd=tree,
                deadline=deadline,
            )
            _atomic_text(
                out_dir / f"{name}-wheel-build.log",
                (build.stdout + b"\n--- stderr ---\n" + build.stderr).decode(
                    errors="replace"
                ),
            )
            built = sorted(wheel_dir.glob("*.whl"))
            if build.returncode or len(built) != 1:
                raise ValueError(f"could not build the {name} wheel")
            wheels[name] = built[0]
            setup_steps.append(
                {
                    "name": f"{name}-wheel",
                    "wall_seconds": round(time.monotonic() - step_started, 3),
                    "exit_code": build.returncode,
                }
            )
        result["wheel_sha256"] = {name: _sha256(path) for name, path in wheels.items()}

        tox_env = {
            **os.environ,
            "PATH": f"{python.parent}{os.pathsep}{os.environ.get('PATH', '')}",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        }
        for name, tree in trees.items():
            step_started = time.monotonic()
            setup = _run(
                [
                    str(tox),
                    "run",
                    "-e",
                    "pypy3-coverage",
                    "--notest",
                    "--installpkg",
                    str(wheels[name]),
                ],
                cwd=tree,
                deadline=deadline,
                env=tox_env,
            )
            _atomic_text(
                out_dir / f"{name}-tox-setup.log",
                (setup.stdout + b"\n--- stderr ---\n" + setup.stderr).decode(
                    errors="replace"
                ),
            )
            if setup.returncode:
                raise ValueError(f"{name} tox environment setup failed")
            setup_steps.append(
                {
                    "name": f"{name}-tox-setup",
                    "wall_seconds": round(time.monotonic() - step_started, 3),
                    "exit_code": setup.returncode,
                }
            )

        result["setup_wall_seconds"] = round(time.monotonic() - started, 3)
        if prepare_only:
            result.update(status="prepared_no_tests", pytest_started=False)
            result["wall_seconds"] = result["setup_wall_seconds"]
            _atomic_json(out_dir / "pair.json", result)
            seal_manifest(out_dir)
            return result

        outcomes: dict[str, dict[str, str]] = {}
        runs: dict[str, dict[str, Any]] = {}
        for label in RUN_LABELS:
            tree_name = "base" if label.startswith("base-") else "head"
            command = [str(tox), "run", "-e", "pypy3-coverage", "--skip-env-install"]
            run = _call_and_save(
                command=command,
                tree=trees[tree_name],
                pair_dir=out_dir,
                label=label,
                deadline=deadline,
                network_prefix=network_prefix,
            )
            result["pytest_started"] = True
            runs[label] = run
            if not run["complete"]:
                result.update(
                    status="timeout"
                    if "timeout" in run["invalid_reasons"]
                    else "pytest_incomplete",
                    reason=run["invalid_reasons"],
                )
                break
            outcomes[label] = parse_junit(out_dir / f"{label}.xml")
        if result["status"] == "preflight_only":
            classification = classify_outcomes(outcomes)
            result.update(
                status=classification["status"],
                positive=bool(classification["positive_ids"]),
                raw_positive_ids=classification["positive_ids"],
                shared_test_count=classification["shared_test_count"],
                runs=runs,
                evidence={"run_labels": list(RUN_LABELS)},
            )
            _finalize_pair(out_dir, result, started, deadline)
        else:
            result["runs"] = runs
            result["wall_seconds"] = round(time.monotonic() - started, 3)
            _atomic_json(out_dir / "pair.json", result)
            seal_manifest(out_dir)
    except subprocess.TimeoutExpired:
        # An overrun invalidates any provisional verdict, even after sealing.
        for key in ("evidence_audit", "test_modified_in_head", "test_modified_by_id"):
            result.pop(key, None)
        result.update(
            status="timeout", reason="pair_timeout", positive=None, raw_positive_ids=[]
        )
        result["wall_seconds"] = round(time.monotonic() - started, 3)
        _atomic_json(out_dir / "pair.json", result)
        seal_manifest(out_dir)
    except (
        OSError,
        RuntimeError,
        ValueError,
        json.JSONDecodeError,
        ET.ParseError,
    ) as exc:
        result.update(status="env_incompatible", reason=f"{type(exc).__name__}: {exc}")
        result["wall_seconds"] = round(time.monotonic() - started, 3)
        _atomic_json(out_dir / "pair.json", result)
        seal_manifest(out_dir)
    finally:
        for tree in reversed(worktrees):
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "remove", "--force", str(tree)],
                capture_output=True,
                check=False,
            )
        shutil.rmtree(work_root, ignore_errors=True)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument(
        "--python", required=True, type=Path, help="isolated PyPy 3.10.16 executable"
    )
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--base", default=EXPECTED_BASE)
    parser.add_argument("--head", default=EXPECTED_HEAD)
    parser.add_argument("--timeout", type=int, default=PAIR_TIMEOUT_S)
    parser.add_argument(
        "--run-tests",
        action="store_true",
        help="execute the four external pytest suites",
    )
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="build both wheels and tox environments without running pytest",
    )
    args = parser.parse_args(argv)
    if args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir())):
        parser.error("--out must be a new or empty directory")
    result = replay_pair(
        args.repo,
        args.python,
        args.out,
        base=args.base,
        head=args.head,
        timeout_s=args.timeout,
        run_tests=args.run_tests,
        prepare_only=args.prepare_only,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return (
        0
        if result["status"]
        in {"preflight_only", "preflight_ready", "prepared_no_tests", "completed"}
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
