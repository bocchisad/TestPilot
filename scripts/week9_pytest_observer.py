"""Explicit pytest plugin that records full-collection and per-test evidence."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class Week9Observer:
    def __init__(self, config: Any) -> None:
        self.config = config
        self.collected_ids: list[str] = []
        self.outcomes: dict[str, str] = {}
        self.nodeid_to_id: dict[str, str] = {}
        self.id_to_file: dict[str, str] = {}
        self.collection_errors: list[str] = []
        self.deselected_ids: list[str] = []
        self.collection_finished = False

    def pytest_collection_finish(self, session: Any) -> None:
        for item in session.items:
            location = item.location[0].replace("\\", "/")
            module = Path(location).with_suffix("").as_posix().replace("/", ".")
            test_class = getattr(getattr(item, "cls", None), "__name__", None)
            classname = f"{module}.{test_class}" if test_class else module
            canonical = _normalize_junit_id(classname, item.name)
            self.nodeid_to_id[item.nodeid] = canonical
            self.collected_ids.append(canonical)
            self.id_to_file.setdefault(canonical, location)
        self.collection_finished = True

    def pytest_deselected(self, items: list[Any]) -> None:
        self.deselected_ids.extend(item.nodeid for item in items)

    def pytest_collectreport(self, report: Any) -> None:
        if report.failed:
            self.collection_errors.append(str(report.nodeid))

    def pytest_runtest_logreport(self, report: Any) -> None:
        test_id = self.nodeid_to_id.get(report.nodeid, report.nodeid)
        if report.passed:
            self.outcomes.setdefault(test_id, "pass")
        elif report.skipped:
            self.outcomes[test_id] = "skip"
        elif report.failed:
            self.outcomes[test_id] = "fail" if report.when == "call" else "error"

    def pytest_sessionfinish(self, session: Any, exitstatus: int) -> None:
        destination = self.config.getoption("week9_sidecar")
        if not destination:
            return
        options = session.config.option
        selected_options = {}
        for name in (
            "keyword",
            "markexpr",
            "last_failed",
            "failedfirst",
            "stepwise",
            "maxfail",
            "deselect",
            "ignore",
            "ignore_glob",
            "collectonly",
            "pyargs",
            "continue_on_collection_errors",
        ):
            value = getattr(options, name, None)
            if value not in (None, False, 0, "", [], ()):
                selected_options[name] = value
        config_file = None
        if session.config.inifile:
            path = Path(session.config.inifile)
            try:
                config_file = (
                    path.resolve()
                    .relative_to(Path(session.config.rootpath).resolve())
                    .as_posix()
                )
            except ValueError:
                config_file = path.name
        result = {
            "schema_version": 1,
            "collection_finished": self.collection_finished,
            "collected_ids": self.collected_ids,
            "deselected_ids": self.deselected_ids,
            "deselected_count": len(self.deselected_ids),
            "collection_errors": self.collection_errors,
            "outcomes": self.outcomes,
            "id_to_file": self.id_to_file,
            "selected_options": selected_options,
            "exit_status": int(exitstatus),
            "invocation_args": list(session.config.invocation_params.args),
            "config_file": config_file,
        }
        path = Path(destination)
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
                json.dump(result, stream, indent=2, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()


def pytest_addoption(parser: Any) -> None:
    parser.addoption("--week9-sidecar", action="store", default=None)


def pytest_configure(config: Any) -> None:
    config.pluginmanager.register(Week9Observer(config), "week9-observer")


def _normalize_junit_id(classname: str, name: str) -> str:
    if "::" in classname or "/" in classname or classname.endswith(".py"):
        return f"{classname}::{name}" if classname else name
    parts = classname.split(".") if classname else []
    if not parts:
        return name
    last = parts[-1]
    is_class = (
        bool(last)
        and last[0].isupper()
        and all(ch.isascii() and (ch.isalnum() or ch == "_") for ch in last)
    )
    if is_class and len(parts) > 1:
        return f"{'/'.join(parts[:-1])}.py::{last}::{name}"
    return f"{'/'.join(parts)}.py::{name}"
