"""Bounded, evidence-first full-suite replay for verified Jinja CI heads."""

from __future__ import annotations

import fcntl
import ast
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
import tomllib
import xml.etree.ElementTree as ET
import atexit
from pathlib import Path
from typing import Any

from week9_inventory import EXPECTED_REPO, _resolve_pr


POLICY_VERSION = 1
HARD_MAX_PAIRS = 3
HARD_PAIR_TIMEOUT_S = 300
HARD_BATCH_TIMEOUT_S = 1200
RUN_LABELS = ("base-1", "base-2", "head-1", "head-2")
_REQUIREMENT_FILES = (
    "requirements-test.txt",
    "requirements-tests.txt",
    "requirements/test.txt",
    "requirements/tests.txt",
    "tests/requirements.txt",
    "test-requirements.txt",
)
_LOCK_PATHS = {
    "pyproject.toml",
    "pytest.ini",
    "tox.ini",
    "setup.cfg",
    "setup.py",
    "uv.lock",
    "poetry.lock",
    "Pipfile.lock",
    *_REQUIREMENT_FILES,
}
_TERMINAL_PAIR_STATUSES = {
    "completed",
    "no_stable_tests",
    "env_incompatible",
    "env_mismatch",
    "worktree_setup_error",
    "pytest_incomplete",
    "evidence_invalid",
    "git_objects_missing",
    "already_in_main",
    "ambiguous_base",
    "timeout",
    "batch_deadline",
}
_CONTROL_HOME: Path | None = None


def _control_environment() -> dict[str, str]:
    global _CONTROL_HOME
    if _CONTROL_HOME is None:
        _CONTROL_HOME = Path(tempfile.mkdtemp(prefix="week9-control-home-"))
        atexit.register(shutil.rmtree, _CONTROL_HOME, ignore_errors=True)
    scratch = tempfile.gettempdir()
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(_CONTROL_HOME),
        "TMPDIR": scratch,
        "TEMP": scratch,
        "TMP": scratch,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "GIT_TERMINAL_PROMPT": "0",
        "PIP_CONFIG_FILE": os.devnull,
        "PIP_NO_INPUT": "1",
    }


def normalize_junit_id(classname: str, name: str) -> str:
    """Use the existing W7 file-style JUnit IDs without importing pyarrow."""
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


def stable_positive_test_ids(outcomes: dict[str, dict[str, str]]) -> list[str]:
    """Keep only IDs present in all runs and stable pass/pass to fail/fail."""
    if any(label not in outcomes for label in RUN_LABELS):
        return []
    shared = set.intersection(*(set(outcomes[label]) for label in RUN_LABELS))
    return sorted(
        test_id
        for test_id in shared
        if outcomes["base-1"][test_id] == outcomes["base-2"][test_id] == "pass"
        and outcomes["head-1"][test_id] == outcomes["head-2"][test_id] == "fail"
    )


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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def seal_manifest(pair_dir: str | Path) -> dict[str, Any]:
    directory = Path(pair_dir)
    entries = []
    for path in sorted(item for item in directory.rglob("*") if item.is_file()):
        if path.is_symlink():
            raise ValueError(f"evidence symlink is not permitted: {path.name}")
        if path.name == "manifest.json":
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


def _atomic_bytes(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "wb", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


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
        reasons.append(f"missing_observer:{label}")
        return {}, reasons
    if record.get("complete") is not True or record.get("exit_code") not in {0, 1}:
        reasons.append(f"incomplete_pytest:{label}")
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
        reasons.append(f"invalid_observer_ids:{label}")
        return {}, reasons
    if len(collected) != len(set(collected)):
        reasons.append(f"duplicate_collected_ids:{label}")
    try:
        junit = parse_junit(xml_path)
    except (OSError, ET.ParseError, ValueError) as exc:
        reasons.append(f"invalid_junit:{label}:{type(exc).__name__}")
        return {}, reasons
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
    """Recalculate run completeness and positives from checksummed raw evidence."""
    directory = Path(pair_dir)
    reasons: list[str] = []
    try:
        pair = json.loads((directory / "pair.json").read_text(encoding="utf-8"))
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "status": "evidence_invalid",
            "positive": None,
            "raw_positive_ids": [],
            "reasons": [f"missing_pair_or_manifest:{type(exc).__name__}"],
        }
    if pair.get("status") not in {"completed", "no_stable_tests"}:
        reasons.append("pair_not_completed")
    manifest_files = manifest.get("files")
    if not isinstance(manifest_files, list):
        reasons.append("invalid_manifest_files")
        manifest_files = []
    listed: set[str] = set()
    for entry in manifest_files:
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
        elif not path.is_file():
            reasons.append(f"missing_file:{entry['path']}")
        elif _sha256(path) != entry.get("sha256"):
            reasons.append(f"checksum_mismatch:{entry['path']}")
    for required in (
        "pair.json",
        *(
            f"{label}.{suffix}"
            for label in RUN_LABELS
            for suffix in ("xml", "log", "json")
        ),
    ):
        if required not in listed:
            reasons.append(f"not_manifested:{required}")

    outcomes: dict[str, dict[str, str]] = {}
    for label in RUN_LABELS:
        outcomes[label], run_reasons = _validate_run_record(directory, label)
        reasons.extend(run_reasons)
    if reasons:
        return {
            "status": "evidence_invalid",
            "positive": None,
            "raw_positive_ids": [],
            "test_modified_in_head": None,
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
    positives = stable_positive_test_ids(outcomes)
    changed_paths = set(pair.get("head_changed_paths", []))
    try:
        head_record = json.loads(
            (directory / "head-1.json").read_text(encoding="utf-8")
        )
        test_files = head_record.get("observer", {}).get("id_to_file", {})
    except (OSError, json.JSONDecodeError):
        test_files = {}
    modified_by_id = {
        test_id: (
            test_files[test_id].replace("\\", "/") in changed_paths
            if isinstance(test_files.get(test_id), str)
            else None
        )
        for test_id in positives
    }

    modified_values = [value for value in modified_by_id.values() if value is not None]
    return {
        "status": "completed" if stable else "no_stable_tests",
        "positive": bool(positives),
        "raw_positive_ids": positives,
        "shared_test_count": len(shared),
        "stable_test_count": len(stable),
        "test_modified_in_head": (
            any(modified_values)
            if modified_values and len(modified_values) == len(positives)
            else None
        ),
        "test_modified_by_id": modified_by_id,
        "reasons": [],
    }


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


def _run_command(
    args: list[str],
    *,
    cwd: Path,
    deadline: float,
    env: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(args, 0)
    return subprocess.run(
        args,
        cwd=cwd,
        input=input_bytes,
        capture_output=True,
        timeout=remaining,
        check=False,
        env=_control_environment() if env is None else env,
    )


def _safe_environment(python: Path, home: Path, temp: Path) -> dict[str, str]:
    python = Path(os.path.abspath(python))
    venv = python.parent.parent if python.parent.name == "bin" else None
    path_entries = [
        str(python.parent),
        os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
    ]
    result = {
        "PATH": os.pathsep.join(path_entries),
        "HOME": str(home),
        "TMPDIR": str(temp),
        "TEMP": str(temp),
        "TMP": str(temp),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PIP_CONFIG_FILE": os.devnull,
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
    }
    if venv and (venv / "pyvenv.cfg").is_file():
        result["VIRTUAL_ENV"] = str(venv)
    return result


def run_full_suite(
    tree: str | Path,
    python: str | Path,
    evidence_dir: str | Path,
    attempt: str,
    deadline: float,
) -> dict[str, Any]:
    """Run one unrestricted pytest suite and record XML, log, and observer sidecar."""
    tree = Path(tree).resolve()
    python = Path(os.path.abspath(python))
    evidence_dir = Path(evidence_dir).resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    if not re.fullmatch(r"(?:base|head)-[12]", attempt):
        raise ValueError("attempt must be one of base-1, base-2, head-1, head-2")
    junit = evidence_dir / f"{attempt}.xml"
    log = evidence_dir / f"{attempt}.log"
    record_path = evidence_dir / f"{attempt}.json"
    observer_temp = evidence_dir / f".{attempt}.observer.json"
    home = Path(tempfile.mkdtemp(prefix="week9-home-"))
    temp = Path(tempfile.mkdtemp(prefix="week9-tmp-"))
    env = _safe_environment(python, home, temp)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent)
    command = [
        str(python),
        "-m",
        "pytest",
        "-q",
        f"--junitxml={junit}",
        "-p",
        "week9_pytest_observer",
        f"--week9-sidecar={observer_temp}",
    ]
    display_command = [
        python.name,
        "-m",
        "pytest",
        "-q",
        f"--junitxml=$PAIR_DIR/{attempt}.xml",
        "-p",
        "week9_pytest_observer",
        f"--week9-sidecar=$PAIR_DIR/.{attempt}.observer.json",
    ]
    started = time.monotonic()
    try:
        completed = _run_command(command, cwd=tree, deadline=deadline, env=env)
        output = completed.stdout + b"\n--- stderr ---\n" + completed.stderr
        log_text = output.decode(errors="replace")
        for raw_path, placeholder in (
            (str(evidence_dir), "$PAIR_DIR"),
            (str(tree), "$TREE"),
            (str(home), "$HOME"),
            (str(temp), "$TMP"),
        ):
            log_text = log_text.replace(raw_path, placeholder)
        _atomic_text(log, log_text)
        try:
            observer = json.loads(observer_temp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            observer = None
        if observer is not None:
            observer["invocation_args"] = [
                item.replace(str(evidence_dir), "$PAIR_DIR")
                for item in observer.get("invocation_args", [])
            ]
        invalid = []
        if completed.returncode not in {0, 1}:
            invalid.append(f"pytest_exit:{completed.returncode}")
        if observer is None:
            invalid.append("observer_sidecar_missing")
        if not junit.is_file():
            invalid.append("junit_missing")
        if observer is not None and junit.is_file():
            preliminary = {
                "schema_version": 1,
                "attempt": attempt,
                "argv": display_command,
                "exit_code": completed.returncode,
                "wall_seconds": round(time.monotonic() - started, 3),
                "complete": completed.returncode in {0, 1},
                "observer": observer,
            }
            _atomic_json(record_path, preliminary)
            _outcomes, run_reasons = _validate_run_record(evidence_dir, attempt)
            invalid.extend(run_reasons)
        else:
            preliminary = {
                "schema_version": 1,
                "attempt": attempt,
                "argv": display_command,
                "exit_code": completed.returncode,
                "wall_seconds": round(time.monotonic() - started, 3),
                "complete": False,
                "observer": observer,
            }
            _atomic_json(record_path, preliminary)
        record = {
            "schema_version": 1,
            "attempt": attempt,
            "argv": display_command,
            "exit_code": completed.returncode,
            "wall_seconds": round(time.monotonic() - started, 3),
            "complete": not invalid,
            "observer": observer,
            "invalid_reasons": sorted(set(invalid)),
        }
        _atomic_json(record_path, record)
        return record
    except subprocess.TimeoutExpired as exc:
        partial_output = b"\n--- timeout ---\n"
        if exc.stdout:
            partial_output += (
                exc.stdout if isinstance(exc.stdout, bytes) else exc.stdout.encode()
            )
        if exc.stderr:
            partial_output += b"\n--- stderr ---\n"
            partial_output += (
                exc.stderr if isinstance(exc.stderr, bytes) else exc.stderr.encode()
            )
        log_text = partial_output.decode(errors="replace")
        for raw_path, placeholder in (
            (str(evidence_dir), "$PAIR_DIR"),
            (str(tree), "$TREE"),
            (str(home), "$HOME"),
            (str(temp), "$TMP"),
        ):
            log_text = log_text.replace(raw_path, placeholder)
        _atomic_text(log, log_text)
        record = {
            "schema_version": 1,
            "attempt": attempt,
            "argv": display_command,
            "exit_code": None,
            "wall_seconds": round(time.monotonic() - started, 3),
            "complete": False,
            "observer": None,
            "invalid_reasons": ["pair_deadline"],
            "status": "timeout",
        }
        _atomic_json(record_path, record)
        return record
    finally:
        observer_temp.unlink(missing_ok=True)
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(temp, ignore_errors=True)


def _git(repo: Path, *args: str, deadline: float) -> str:
    result = _run_command(["git", *args], cwd=repo, deadline=deadline)
    if result.returncode:
        raise RuntimeError(
            (result.stderr or result.stdout).decode(errors="replace")[-3000:]
        )
    return result.stdout.decode(errors="replace").strip()


def _source_lock_manifest(repo: Path, revision: str, deadline: float) -> dict[str, str]:
    paths = _git(
        repo, "ls-tree", "-r", "--name-only", revision, deadline=deadline
    ).splitlines()
    selected = sorted(
        path
        for path in paths
        if path in _LOCK_PATHS
        or path.startswith("requirements/")
        or (
            path.startswith("tests/")
            and Path(path).name in {"requirements.txt", "requirements-test.txt"}
        )
    )
    result: dict[str, str] = {}
    for path in selected:
        content = _run_command(
            ["git", "show", f"{revision}:{path}"], cwd=repo, deadline=deadline
        )
        if content.returncode:
            raise RuntimeError(f"cannot read lock input {revision}:{path}")
        result[path] = hashlib.sha256(content.stdout).hexdigest()
    return result


def _runner_digest() -> str:
    digest = hashlib.sha256()
    for path in (Path(__file__), Path(__file__).with_name("week9_pytest_observer.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _fingerprint(
    inventory: dict[str, Any],
    row: dict[str, Any],
    repo: Path,
    python: Path,
    deadline: float,
) -> str:
    python_version = _run_command(
        [str(python), "-c", "import sys; print(sys.version)"],
        cwd=repo,
        deadline=deadline,
    )
    if python_version.returncode:
        raise RuntimeError("cannot read Python version")
    payload = {
        "schema_version": 1,
        "repo": inventory.get("repo"),
        "inventory_source_sha256": inventory.get("source_sha256"),
        "base": row.get("base"),
        "head": row.get("head"),
        "policy_version": POLICY_VERSION,
        "python": python_version.stdout.decode(errors="replace").strip(),
        "os": platform.platform(),
        "runner_sha256": _runner_digest(),
        "lock_inputs": {
            "base": _source_lock_manifest(repo, row["base"], deadline),
            "head": _source_lock_manifest(repo, row["head"], deadline),
        },
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _verify_inventory_row(
    inventory: dict[str, Any], row: dict[str, Any], repo: Path, deadline: float
) -> tuple[bool, str | None]:
    if inventory.get("repo") != EXPECTED_REPO:
        return False, "wrong_repository"
    if inventory.get("capture_status", "complete") != "complete":
        return False, "source_incomplete"
    if (
        row.get("replay_eligible") is not True
        or row.get("ci_reason") != "eligible_test_step"
    ):
        return False, "not_replay_eligible"
    provenance, numbers, kind = _resolve_pr(row["head"], row.get("provenance_probe"))
    if (
        provenance != "confirmed_pr"
        or numbers != row.get("pr_numbers")
        or kind != row.get("head_kind")
    ):
        return False, "provenance_mismatch"
    upstream = inventory.get("upstream_main")
    if not isinstance(upstream, str) or not re.fullmatch(r"[0-9a-f]{40}", upstream):
        return False, "upstream_main_missing"
    for revision in (upstream, row.get("base"), row.get("head")):
        check = subprocess.run(
            ["git", "-C", str(repo), "cat-file", "-e", f"{revision}^{{commit}}"],
            capture_output=True,
            check=False,
            timeout=max(0.01, deadline - time.monotonic()),
            env=_control_environment(),
        )
        if check.returncode:
            return False, "git_objects_missing"
    merge = subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--all", upstream, row["head"]],
        capture_output=True,
        text=True,
        check=False,
        timeout=max(0.01, deadline - time.monotonic()),
        env=_control_environment(),
    )
    bases = sorted(set(merge.stdout.split())) if merge.returncode == 0 else []
    if len(bases) != 1:
        return False, "ambiguous_base"
    if bases[0] != row.get("base") or bases[0] == row.get("head"):
        return False, "base_mismatch"
    diff = subprocess.run(
        ["git", "-C", str(repo), "diff", "--quiet", row["base"], row["head"]],
        capture_output=True,
        check=False,
        timeout=max(0.01, deadline - time.monotonic()),
        env=_control_environment(),
    )
    if diff.returncode not in {0, 1}:
        return False, "git_diff_error"
    if diff.returncode == 0:
        return False, "empty_change"
    return True, None


def _install_full(
    python: Path, tree: Path, env: dict[str, str], deadline: float
) -> tuple[bool, str]:
    logs: list[str] = []

    def pip(*args: str) -> bool:
        completed = _run_command(
            [str(python), "-m", "pip", *args], cwd=tree, deadline=deadline, env=env
        )
        out = completed.stdout.decode(errors="replace")[-1500:]
        err = completed.stderr.decode(errors="replace")[-1500:]
        logs.append(
            f"$ python -m pip {' '.join(args)}\nexit={completed.returncode}\n{out}{err}"
        )
        return completed.returncode == 0

    metadata = tree / "pyproject.toml"
    project = (
        tomllib.loads(metadata.read_text(encoding="utf-8"))
        if metadata.is_file()
        else {}
    )
    has_package = metadata.is_file() or (tree / "setup.py").is_file()
    if has_package and not pip("install", "-e", ".") and not pip("install", "."):
        return False, "\n".join(logs)
    extras = set(((project.get("project") or {}).get("optional-dependencies") or {}))
    for extra in ("test", "tests", "testing"):
        if extra in extras and not pip("install", "-e", f".[{extra}]"):
            return False, "\n".join(logs)
    for group in project.get("dependency-groups") or {}:
        if group in {"test", "tests"} and not pip("install", "--group", group):
            return False, "\n".join(logs)
    for relative in _REQUIREMENT_FILES:
        req = tree / relative
        if req.is_file() and not pip("install", "-r", str(req)):
            return False, "\n".join(logs)
    if not pip("install", "pytest"):
        return False, "\n".join(logs)
    return True, "\n".join(logs)


def _freeze(
    python: Path, tree: Path, env: dict[str, str], deadline: float
) -> list[str]:
    result = _run_command(
        [str(python), "-m", "pip", "freeze"], cwd=tree, env=env, deadline=deadline
    )
    if result.returncode:
        raise RuntimeError("pip freeze failed")
    lines = result.stdout.decode(errors="replace").splitlines()
    return sorted(
        line for line in lines if not line.casefold().startswith(("-e ", "jinja2 @ "))
    )


def _python_supported(python: Path) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            [
                str(python),
                "-c",
                "import platform,sys; print(platform.python_implementation(), sys.version_info.major, sys.version_info.minor)",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
            env=_control_environment(),
        )
    except (OSError, subprocess.SubprocessError):
        return False, "python_unavailable"
    if result.returncode:
        return False, "python_unavailable"
    parts = result.stdout.strip().split()
    if parts != ["CPython", "3", "13"]:
        return False, f"unsupported_python:{result.stdout.strip()}"
    return True, result.stdout.strip()


def _changed_paths(repo: Path, left: str, right: str, deadline: float) -> list[str]:
    return sorted(
        set(
            _git(
                repo, "diff", "--name-only", left, right, deadline=deadline
            ).splitlines()
        )
    )


def _test_function_node(
    source: str, class_chain: list[str], function_name: str
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    try:
        module = ast.parse(source)
    except SyntaxError:
        return None
    body: list[ast.stmt] = module.body
    for class_name in class_chain:
        class_node = next(
            (
                node
                for node in body
                if isinstance(node, ast.ClassDef) and node.name == class_name
            ),
            None,
        )
        if class_node is None:
            return None
        body = class_node.body
    return next(
        (
            node
            for node in body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == function_name
        ),
        None,
    )


def _diff_hunks(diff_text: str) -> dict[str, list[dict[str, int | str]]]:
    files: dict[str, list[dict[str, int | str]]] = {}
    current = None
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
            files.setdefault(current, [])
        elif current and line.startswith("@@"):
            match = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
            if match:
                files[current].append(
                    {
                        "hunk_id": f"{current}#{len(files[current]) + 1}",
                        "old_start": int(match.group(1)),
                        "old_count": int(match.group(2) or "1"),
                        "new_start": int(match.group(3)),
                        "new_count": int(match.group(4) or "1"),
                    }
                )
    return files


def _node_line_span(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[int, int]:
    starts = [node.lineno, *(decorator.lineno for decorator in node.decorator_list)]
    return min(starts), getattr(node, "end_lineno", node.lineno)


def _hunks_for_node_pair(
    hunks: list[dict[str, int | str]],
    old_node: ast.FunctionDef | ast.AsyncFunctionDef,
    new_node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[str]:
    old_start, old_end = _node_line_span(old_node)
    new_start, new_end = _node_line_span(new_node)
    result = []
    for hunk in hunks:
        old_first = int(hunk["old_start"])
        old_count = int(hunk["old_count"])
        new_first = int(hunk["new_start"])
        new_count = int(hunk["new_count"])
        old_overlap = (
            old_count > 0
            and old_first <= old_end
            and old_first + old_count - 1 >= old_start
        )
        new_overlap = (
            new_count > 0
            and new_first <= new_end
            and new_first + new_count - 1 >= new_start
        )
        insertion_in_function = old_count == 0 and old_start <= old_first <= old_end
        deletion_in_function = new_count == 0 and new_start <= new_first <= new_end
        if old_overlap or new_overlap or insertion_in_function or deletion_in_function:
            result.append(str(hunk["hunk_id"]))
    return result


def _create_change_evidence(
    repo: Path,
    base: str,
    head: str,
    head_changed_paths: list[str],
    output_dir: Path,
    deadline: float,
) -> dict[str, Any]:
    diff = _run_command(
        ["git", "diff", "--binary", "--unified=0", base, head],
        cwd=repo,
        deadline=deadline,
    )
    if diff.returncode:
        raise RuntimeError("cannot save base-to-head diff")
    _atomic_bytes(output_dir / "change.diff", diff.stdout)
    paths = sorted(
        set(
            _git(
                repo, "diff", "--name-only", base, head, deadline=deadline
            ).splitlines()
        )
    )
    files = []
    for path in paths:
        blobs = {}
        for label, revision in (("base", base), ("head", head)):
            blob = _run_command(
                ["git", "show", f"{revision}:{path}"], cwd=repo, deadline=deadline
            )
            blobs[label] = (
                hashlib.sha256(blob.stdout).hexdigest()
                if blob.returncode == 0
                else None
            )
        files.append(
            {
                "path": path,
                "base_blob_sha256": blobs["base"],
                "head_blob_sha256": blobs["head"],
                "modified_in_head_commit": path in head_changed_paths,
            }
        )
    text = diff.stdout.decode(errors="replace")
    change = {
        "schema_version": 1,
        "base": base,
        "head": head,
        "changed_paths": paths,
        "files": files,
        "diff_path": "change.diff",
        "diff_sha256": hashlib.sha256(diff.stdout).hexdigest(),
        "hunks": _diff_hunks(text),
        "tests": {},
    }
    _atomic_json(output_dir / "change-evidence.json", change)
    return change


def _classify_positive_tests(
    repo: Path,
    base: str,
    head: str,
    positive_ids: list[str],
    head_changed_paths: list[str],
    change: dict[str, Any],
    evidence_dir: Path,
    deadline: float,
) -> dict[str, Any]:
    try:
        base_record = json.loads(
            (evidence_dir / "base-1.json").read_text(encoding="utf-8")
        )
        head_record = json.loads(
            (evidence_dir / "head-1.json").read_text(encoding="utf-8")
        )
        base_files = base_record.get("observer", {}).get("id_to_file", {})
        head_files = head_record.get("observer", {}).get("id_to_file", {})
    except (OSError, json.JSONDecodeError):
        base_files, head_files = {}, {}
    tests = {}
    for test_id in positive_ids:
        parts = test_id.split("::")
        file_path = head_files.get(test_id)
        base_path = base_files.get(test_id)
        function = parts[-1].split("[", 1)[0] if len(parts) >= 2 else None
        class_chain = parts[1:-1] if len(parts) > 2 else []
        status = "unknown"
        reason = "test_file_mapping_missing"
        hunk_ids: list[str] = []
        if (
            isinstance(file_path, str)
            and file_path == base_path
            and not Path(file_path).is_absolute()
            and ".." not in Path(file_path).parts
            and function
        ):
            old = _run_command(
                ["git", "show", f"{base}:{file_path}"], cwd=repo, deadline=deadline
            )
            new = _run_command(
                ["git", "show", f"{head}:{file_path}"], cwd=repo, deadline=deadline
            )
            if old.returncode == 0 and new.returncode == 0:
                old_node = _test_function_node(
                    old.stdout.decode(errors="replace"), class_chain, function
                )
                new_node = _test_function_node(
                    new.stdout.decode(errors="replace"), class_chain, function
                )
                if old_node is not None and new_node is not None:
                    if ast.dump(old_node, include_attributes=False) == ast.dump(
                        new_node, include_attributes=False
                    ):
                        status, reason = "unchanged", "test_function_ast_identical"
                    else:
                        hunk_ids = _hunks_for_node_pair(
                            change.get("hunks", {}).get(file_path, []),
                            old_node,
                            new_node,
                        )
                        if hunk_ids:
                            status, reason = "changed", "test_function_ast_changed"
                        else:
                            reason = "ast_changed_without_matching_diff_hunk"
                else:
                    reason = "test_function_not_resolved_in_both_revisions"
            else:
                reason = "test_file_blob_missing"
        tests[test_id] = {
            "nodeid": test_id,
            "file": file_path if isinstance(file_path, str) else None,
            "qualified_function": ".".join([*class_chain, function])
            if function
            else None,
            "status": status,
            "reason": reason,
            "hunk_ids": hunk_ids,
            "test_modified_in_head": file_path in head_changed_paths
            if isinstance(file_path, str)
            else None,
        }
    change["tests"] = tests
    _atomic_json(evidence_dir / "change-evidence.json", change)
    return change


def _commit_paths(repo: Path, head: str, deadline: float) -> list[str]:
    return sorted(
        set(
            _git(
                repo,
                "diff-tree",
                "--no-commit-id",
                "--name-only",
                "-r",
                head,
                deadline=deadline,
            ).splitlines()
        )
    )


def _worktree_add(repo: Path, path: Path, revision: str, deadline: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    result = _run_command(
        ["git", "worktree", "add", "--detach", str(path), revision],
        cwd=repo,
        deadline=deadline,
    )
    if result.returncode:
        raise RuntimeError(
            "worktree_add:" + result.stderr.decode(errors="replace")[-1000:]
        )


def _write_pair_result(pair_dir: Path, value: dict[str, Any]) -> None:
    _atomic_json(pair_dir / "pair.json", value)
    seal_manifest(pair_dir)


def _run_pair(
    inventory: dict[str, Any],
    row: dict[str, Any],
    repo: Path,
    final_dir: Path,
    python: Path,
    pair_timeout_s: int,
) -> dict[str, Any]:
    started = time.monotonic()
    deadline = started + pair_timeout_s
    final_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(prefix=f".{row['head'][:10]}.", dir=final_dir.parent)
    )
    work_root = Path(tempfile.mkdtemp(prefix="week9-work-"))
    base_tree = work_root / "base"
    head_tree = work_root / "head"
    base_venv = work_root / "venv-base"
    head_venv = work_root / "venv-head"
    result: dict[str, Any] = {
        "schema_version": 1,
        "source": "jinja",
        "repo": inventory["repo"],
        "cohort": inventory.get("cohort"),
        "inventory_source_sha256": inventory.get("source_sha256"),
        "upstream_main": inventory.get("upstream_main"),
        "base": row["base"],
        "head": row["head"],
        "pr_numbers": row["pr_numbers"],
        "run_refs": row.get("run_refs", []),
        "representative_run_id": row.get("representative_run_id"),
        "representative_run_attempt": row.get("representative_run_attempt"),
        "provenance_probe": row.get("provenance_probe"),
        "head_kind": row["head_kind"],
        "status": "started",
        "positive": None,
        "raw_positive_ids": [],
        "tests_started": False,
        "pair_timeout_s": pair_timeout_s,
        "policy_version": POLICY_VERSION,
        "runner_sha256": _runner_digest(),
        "platform": platform.platform(),
        "python_driver": sys.version.splitlines()[0],
    }
    worktrees: list[Path] = []
    try:
        valid, reason = _verify_inventory_row(inventory, row, repo, deadline)
        if not valid:
            result.update(status=reason or "provenance_mismatch", reason=reason)
            _write_pair_result(staging, result)
            os.replace(staging, final_dir)
            return result
        fingerprint = _fingerprint(inventory, row, repo, python, deadline)
        result["fingerprint"] = fingerprint
        _worktree_add(repo, base_tree, row["base"], deadline)
        worktrees.append(base_tree)
        _worktree_add(repo, head_tree, row["head"], deadline)
        worktrees.append(head_tree)
        for name, tree in (("base", base_tree), ("head", head_tree)):
            env_path = work_root / f"home-{name}"
            temp_path = work_root / f"tmp-{name}"
            env_path.mkdir()
            temp_path.mkdir()
            env = _safe_environment(python, env_path, temp_path)
            create = _run_command(
                [
                    str(python),
                    "-m",
                    "venv",
                    str(base_venv if name == "base" else head_venv),
                ],
                cwd=repo,
                deadline=deadline,
                env=env,
            )
            if create.returncode:
                result.update(
                    status="env_incompatible", reason=f"{name}_venv_setup_failed"
                )
                break
            venv_path = base_venv if name == "base" else head_venv
            vp = venv_path / "bin" / "python"
            install_env = _safe_environment(vp, env_path, temp_path)
            ok, install_log = _install_full(vp, tree, install_env, deadline)
            _atomic_text(staging / f"{name}-install.log", install_log)
            if not ok:
                result.update(
                    status="env_incompatible", reason=f"{name}_install_failed"
                )
                break
            result[f"{name}_python"] = (
                _run_command(
                    [str(vp), "--version"], cwd=tree, deadline=deadline, env=install_env
                )
                .stdout.decode(errors="replace")
                .strip()
            )
            result[f"{name}_packages"] = _freeze(vp, tree, install_env, deadline)
        if result["status"] != "started":
            result["wall_seconds"] = round(time.monotonic() - started, 3)
            _write_pair_result(staging, result)
            os.replace(staging, final_dir)
            return result
        if result["base_packages"] != result["head_packages"]:
            result.update(
                status="env_mismatch", reason="installed_package_versions_differ"
            )
            result["wall_seconds"] = round(time.monotonic() - started, 3)
            _write_pair_result(staging, result)
            os.replace(staging, final_dir)
            return result
        runs = {}
        for label, tree, venv_path in (
            ("base-1", base_tree, base_venv),
            ("base-2", base_tree, base_venv),
            ("head-1", head_tree, head_venv),
            ("head-2", head_tree, head_venv),
        ):
            run = run_full_suite(
                tree, venv_path / "bin" / "python", staging, label, deadline
            )
            runs[label] = run
            result["tests_started"] = True
            if not run["complete"]:
                result.update(
                    status=run.get("status", "pytest_incomplete"),
                    reason=run["invalid_reasons"],
                )
                break
        if result["status"] == "started":
            result["status"] = "completed"
            result["head_changed_paths"] = _commit_paths(repo, row["head"], deadline)
            result["base_head_changed_paths"] = _changed_paths(
                repo, row["base"], row["head"], deadline
            )
            outcomes = {
                label: parse_junit(staging / f"{label}.xml") for label in RUN_LABELS
            }
            positives = stable_positive_test_ids(outcomes)
            result.update(positive=bool(positives), raw_positive_ids=positives)
            change = _create_change_evidence(
                repo,
                row["base"],
                row["head"],
                result["head_changed_paths"],
                staging,
                deadline,
            )
            _classify_positive_tests(
                repo,
                row["base"],
                row["head"],
                positives,
                result["head_changed_paths"],
                change,
                staging,
                deadline,
            )
            result["pytest_exit_codes"] = {
                label: runs[label]["exit_code"] for label in runs
            }
            result["evidence"] = {"run_labels": list(RUN_LABELS)}
        result["wall_seconds"] = round(time.monotonic() - started, 3)
        _write_pair_result(staging, result)
        if result["status"] == "completed":
            audit = audit_evidence(staging)
            result["evidence_audit"] = audit
            result["test_modified_in_head"] = audit.get("test_modified_in_head")
            result["test_modified_by_id"] = audit.get("test_modified_by_id", {})
            if audit["status"] in {"evidence_invalid", "no_stable_tests"}:
                result["status"] = audit["status"]
                result["positive"] = (
                    None if audit["status"] == "evidence_invalid" else False
                )
                result["raw_positive_ids"] = audit.get("raw_positive_ids", [])
                _write_pair_result(staging, result)
        os.replace(staging, final_dir)
        return result
    except subprocess.TimeoutExpired:
        result.update(status="timeout", reason="pair_timeout")
        result["wall_seconds"] = round(time.monotonic() - started, 3)
        _write_pair_result(staging, result)
        os.replace(staging, final_dir)
        return result
    except (OSError, RuntimeError, ValueError, ET.ParseError) as exc:
        error = str(exc)
        status = (
            "worktree_setup_error"
            if error.startswith("worktree_add:")
            else "env_incompatible"
        )
        result.update(
            status=status, reason=f"setup_or_result_error:{type(exc).__name__}"
        )
        result["wall_seconds"] = round(time.monotonic() - started, 3)
        if staging.exists():
            _write_pair_result(staging, result)
            os.replace(staging, final_dir)
        return result
    finally:
        for path in reversed(worktrees):
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "remove", "--force", str(path)],
                capture_output=True,
                check=False,
                env=_control_environment(),
            )
        shutil.rmtree(work_root, ignore_errors=True)
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def _read_state(path: Path, inventory_sha256: str) -> dict[str, Any]:
    if not path.exists():
        return {
            "schema_version": 1,
            "inventory_sha256": inventory_sha256,
            "elapsed_s": 0.0,
            "selected_heads": [],
            "attempts": [],
        }
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("invalid replay state; use a new output directory") from exc
    if state.get("inventory_sha256") != inventory_sha256:
        raise ValueError(
            "replay state belongs to another inventory; use a new output directory"
        )
    return state


def _next_attempt_dir(head_root: Path) -> Path:
    if not head_root.exists():
        return head_root
    if not (head_root / "pair.json").exists():
        return head_root
    index = 2
    while (head_root / f"attempt-{index:02d}").exists():
        index += 1
    return head_root / f"attempt-{index:02d}"


def _pair_dirs(head_root: Path) -> list[Path]:
    if not head_root.is_dir():
        return []
    directories = [head_root] if (head_root / "pair.json").is_file() else []
    directories.extend(
        path
        for path in sorted(head_root.glob("attempt-*"))
        if path.is_dir() and (path / "pair.json").is_file()
    )
    return directories


def _find_resumable_pair(
    inventory_data: dict[str, Any],
    row: dict[str, Any],
    repo: Path,
    python: Path,
    head_root: Path,
    deadline: float,
) -> tuple[dict[str, Any], Path] | None:
    try:
        fingerprint = _fingerprint(inventory_data, row, repo, python, deadline)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return None
    for directory in _pair_dirs(head_root):
        if not _manifest_integrity(directory):
            continue
        try:
            pair = json.loads((directory / "pair.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (
            pair.get("fingerprint") != fingerprint
            or pair.get("status") not in _TERMINAL_PAIR_STATUSES
        ):
            continue
        if pair.get("status") in {"completed", "no_stable_tests"}:
            audit = audit_evidence(directory)
            if audit.get("status") not in {"completed", "no_stable_tests"}:
                continue
            pair["evidence_audit"] = audit
        return pair, directory
    return None


def replay_inventory(
    inventory_data: dict[str, Any],
    repo: str | Path,
    out_dir: str | Path,
    python: str | Path,
    *,
    max_pairs: int = HARD_MAX_PAIRS,
    pair_timeout_s: int = HARD_PAIR_TIMEOUT_S,
    batch_timeout_s: int = HARD_BATCH_TIMEOUT_S,
) -> dict[str, Any]:
    """Replay at most three verified candidates under the registered time caps."""
    repo = Path(repo).resolve()
    out_dir = Path(out_dir).resolve()
    python = Path(os.path.abspath(python))
    max_pairs = max(0, min(max_pairs, HARD_MAX_PAIRS))
    pair_timeout_s = max(1, min(pair_timeout_s, HARD_PAIR_TIMEOUT_S))
    batch_timeout_s = max(1, min(batch_timeout_s, HARD_BATCH_TIMEOUT_S))
    ready = [
        row
        for row in inventory_data.get("heads", [])
        if row.get("replay_eligible") is True
    ]
    ready.sort(key=lambda row: row.get("head", ""))
    ready.sort(
        key=lambda row: (
            row.get("representative_created_at", ""),
            row.get("representative_run_id", 0),
            row.get("representative_run_attempt", 0),
            row.get("head", ""),
        ),
        reverse=True,
    )
    if not ready:
        report = {
            "schema_version": 1,
            "status": "no_ready_pairs",
            "selected": 0,
            "started": 0,
            "completed": 0,
            "deferred_by_design": 0,
            "open_run_ids": inventory_data.get("open_run_ids", []),
            "wall_seconds": 0.0,
        }
        out_dir.mkdir(parents=True, exist_ok=True)
        _atomic_json(out_dir / "replay-summary.json", report)
        return report
    if sys.platform != "linux":
        report = {
            "schema_version": 1,
            "status": "worker_unavailable",
            "reason": "linux_required",
            "selected": 0,
        }
        out_dir.mkdir(parents=True, exist_ok=True)
        _atomic_json(out_dir / "replay-summary.json", report)
        return report
    supported, python_version = _python_supported(python)
    if not supported:
        report = {
            "schema_version": 1,
            "status": "worker_unavailable",
            "reason": python_version,
            "selected": 0,
        }
        out_dir.mkdir(parents=True, exist_ok=True)
        _atomic_json(out_dir / "replay-summary.json", report)
        return report
    out_dir.mkdir(parents=True, exist_ok=True)
    lock_path = out_dir / ".week9-replay.lock"
    with lock_path.open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        state_path = out_dir / "replay-state.json"
        state = _read_state(state_path, inventory_data["source_sha256"])
        selected_heads = list(state.get("selected_heads", []))
        for row in ready:
            if row["head"] not in selected_heads and len(selected_heads) < max_pairs:
                selected_heads.append(row["head"])
        selected = [row for row in ready if row["head"] in selected_heads]
        started = time.monotonic()
        results = list(state.get("attempts", []))
        prior_elapsed = float(state.get("elapsed_s", 0.0))
        active = state.get("active")
        active_head = None
        if isinstance(active, dict) and isinstance(
            active.get("started_at_epoch"), (int, float)
        ):
            active_head = active.get("head")
            interrupted_s = max(0.0, time.time() - float(active["started_at_epoch"]))
            prior_elapsed = round(prior_elapsed + interrupted_s, 3)
            results.append(
                {
                    "head": active_head,
                    "status": "interrupted",
                    "wall_seconds": round(interrupted_s, 3),
                }
            )
            state["active"] = None
            state["elapsed_s"] = prior_elapsed
            state["attempts"] = results
            _atomic_json(state_path, state)
        selected_by_head = {row["head"]: row for row in selected}
        known_heads = {
            attempt.get("head")
            for attempt in results
            if attempt.get("status") in _TERMINAL_PAIR_STATUSES
            and (
                attempt.get("fingerprint")
                or attempt.get("status") in {"timeout", "batch_deadline"}
            )
        }
        for head in selected_by_head:
            if (
                head in known_heads
                or prior_elapsed + time.monotonic() - started >= batch_timeout_s
            ):
                continue
            row = selected_by_head[head]
            head_root = out_dir / inventory_data["repo"].replace("/", "__") / head
            found = _find_resumable_pair(
                inventory_data,
                row,
                repo,
                python,
                head_root,
                started + max(0.01, batch_timeout_s - prior_elapsed),
            )
            if found:
                resumed, resumed_dir = found
                resumed["head"] = head
                resumed["evidence_relative_path"] = resumed_dir.relative_to(
                    out_dir
                ).as_posix()
                results.append(resumed)
                if head != active_head:
                    prior_elapsed = round(
                        prior_elapsed + float(resumed.get("wall_seconds", 0.0)), 3
                    )
        attempted_heads: set[str] = set()
        while prior_elapsed + time.monotonic() - started < batch_timeout_s:
            pending = [
                row
                for row in selected
                if row["head"] not in attempted_heads
                if not any(
                    attempt.get("head") == row["head"]
                    and attempt.get("status") in _TERMINAL_PAIR_STATUSES
                    and (
                        attempt.get("fingerprint")
                        or attempt.get("status") in {"timeout", "batch_deadline"}
                    )
                    for attempt in results
                )
            ]
            if not pending:
                break
            row = pending[0]
            remaining = int(
                batch_timeout_s - prior_elapsed - (time.monotonic() - started)
            )
            if remaining <= 0:
                break
            pair_spent = sum(
                float(attempt.get("wall_seconds", 0.0))
                for attempt in results
                if attempt.get("head") == row["head"]
            )
            pair_remaining = int(pair_timeout_s - pair_spent)
            if pair_remaining <= 0:
                results.append(
                    {
                        "head": row["head"],
                        "status": "timeout",
                        "reason": "cumulative_pair_timeout_exhausted",
                        "wall_seconds": 0.0,
                    }
                )
                attempted_heads.add(row["head"])
                continue
            pair_cap = min(pair_remaining, remaining)
            head_root = (
                out_dir / inventory_data["repo"].replace("/", "__") / row["head"]
            )
            final_dir = _next_attempt_dir(head_root)
            state = {
                "schema_version": 1,
                "inventory_sha256": inventory_data["source_sha256"],
                "selected_heads": selected_heads,
                "elapsed_s": round(prior_elapsed + time.monotonic() - started, 3),
                "attempts": results,
                "active": {"head": row["head"], "started_at_epoch": time.time()},
            }
            _atomic_json(state_path, state)
            result = _run_pair(inventory_data, row, repo, final_dir, python, pair_cap)
            attempted_heads.add(row["head"])
            result["evidence_relative_path"] = final_dir.relative_to(out_dir).as_posix()
            if result.get("status") == "timeout" and pair_cap < pair_remaining:
                result["status"] = "batch_deadline"
            result["head"] = row["head"]
            results.append(result)
            elapsed = round(time.monotonic() - started, 3)
            state = {
                "schema_version": 1,
                "inventory_sha256": inventory_data["source_sha256"],
                "selected_heads": selected_heads,
                "elapsed_s": round(prior_elapsed + elapsed, 3),
                "attempts": results,
                "active": None,
            }
            _atomic_json(state_path, state)
        elapsed_now = round(time.monotonic() - started, 3)
        state["elapsed_s"] = round(prior_elapsed + elapsed_now, 3)
        state["attempts"] = results
        state["selected_heads"] = selected_heads
        state["active"] = None
        _atomic_json(state_path, state)
        pending_count = sum(
            not any(
                attempt.get("head") == row["head"]
                and attempt.get("status") in _TERMINAL_PAIR_STATUSES
                and (
                    attempt.get("fingerprint")
                    or attempt.get("status") in {"timeout", "batch_deadline"}
                )
                for attempt in results
            )
            for row in selected
        )
        report = {
            "schema_version": 1,
            "status": "pilot_incomplete"
            if pending_count
            or any(
                attempt.get("status") in {"timeout", "batch_deadline"}
                for attempt in results
            )
            else "pilot_complete",
            "python": python_version,
            "max_pairs": max_pairs,
            "pair_timeout_s": pair_timeout_s,
            "batch_timeout_s": batch_timeout_s,
            "selected": len(selected),
            "started": len(results),
            "completed": sum(
                attempt.get("status") in {"completed", "no_stable_tests"}
                for attempt in results
            ),
            "deferred_by_design": max(0, len(ready) - len(selected)),
            "pending": pending_count,
            "interrupted_by_limit": sum(
                attempt.get("status") in {"timeout", "batch_deadline"}
                for attempt in results
            ),
            "open_run_ids": inventory_data.get("open_run_ids", []),
            "wall_seconds": elapsed_now,
            "cumulative_wall_seconds": state["elapsed_s"],
            "attempts": results,
        }
        _atomic_json(out_dir / "replay-summary.json", report)
        return report
