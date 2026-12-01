# Week 8 release readiness

**Status: partial; no public release.** Checked 2026-11-30 on `feat/week8`, based on `9816d677f646f209cf272b407948e31a60e761df`. The package wheel and native CLI matrix were built and smoke-tested in GitHub Actions. Main CI and the candidate workflow both passed on head `587ff0ca383dcf6696ee1083fcff509fe6428d1f`; the candidate workflow covers Linux x86_64, macOS arm64, and Windows x86_64 and retains checksummed artifacts for 14 days. PyPI ownership/trusted-publisher configuration remains unverified, so no public release was made.

## Artifact checks completed

The commands below use a clean Cargo target directory and isolated Python virtual environments. Output artifacts are in `/tmp/testpilot-week8-artifacts/` on the machine that ran the checks; they are not committed or published. The candidate workflow bundles each native CLI and its manifests in a tar archive because GitHub Actions artifacts do not preserve Unix executable permissions on raw files. It generates wheel checksums from inside `dist/`, so the manifest verifies after artifact download.

| Artifact | Build/validation | Smoke result | SHA-256 |
|---|---|---|---|
| `testpilot` (macOS arm64) | `CARGO_TARGET_DIR=/tmp/testpilot-week8-release-target cargo +1.85.0 build --release -p testpilot-cli --locked` | `testpilot --version` → `testpilot 0.1.0 (9816d677f646)`; `init` and `stats --json` succeeded in a fresh temporary Git repository | `6055d3d08f67fcc68366358dc14a285f0532440f1e38a0be82e035df11a6457a` |
| `pytest_testpilot-0.1.0-py3-none-any.whl` | Python 3.13 venv; `python -m build python/pytest-testpilot --outdir /tmp/testpilot-week8-artifacts/wheel-py313`; `python -m twine check ...` | Installed in a separate fresh Python 3.13 venv; fixture run: **2 passed, 1 skipped**, SQLite recorded 1 run and 3 results | `78ce278ae1a31e0c6f16f5df8a8fa6c90bc889fde5baaa92b2caaff4a7f30ccf` |
| `pytest_testpilot-0.1.0.tar.gz` | Built alongside the wheel; `twine check` passed | sdist was not separately installed | `4a03747f224bda9b9614b0d7aaab82300a05ba6f36a8ec314755f3dac92b60a8` |

Exact smoke commands:

```bash
CARGO_TARGET_DIR=/tmp/testpilot-week8-release-target \
  cargo +1.85.0 build --release -p testpilot-cli --locked
python3.13 -m venv /tmp/testpilot-week8-build-py313
/tmp/testpilot-week8-build-py313/bin/python -m pip install build twine
/tmp/testpilot-week8-build-py313/bin/python -m build \
  python/pytest-testpilot --outdir /tmp/testpilot-week8-artifacts/wheel-py313
/tmp/testpilot-week8-build-py313/bin/python -m twine check \
  /tmp/testpilot-week8-artifacts/wheel-py313/*
python3.13 -m venv /tmp/testpilot-week8-wheel-smoke
/tmp/testpilot-week8-wheel-smoke/bin/python -m pip install \
  /tmp/testpilot-week8-artifacts/wheel-py313/pytest_testpilot-0.1.0-py3-none-any.whl \
  pytest coverage
```

The smoke then copied `tests/fixtures/sample_project/.` to a temporary directory, ran `git init -b main`, configured a temporary Git identity, committed the fixture, and ran `COVERAGE_CORE=ctrace /tmp/testpilot-week8-wheel-smoke/bin/python -m pytest --testpilot -q`. Result: **2 passed, 1 skipped**; the database check returned `{'runs': 1, 'results': 3}`. The CLI smoke used a separate temporary repository and database path and did not touch project data.

The existing CI workflow completed successfully on PR #11 at head `587ff0ca383dcf6696ee1083fcff509fe6428d1f` (run `46464464486`): build, Rust, Python 3.10/3.13, no-xdist Python 3.10/3.13, wheel, e2e, safe-e2e, bootstrap-e2e, features-oracle, and train-oracle all passed. The site build also passed (run `46464464466`); deployment was skipped because this was a PR. The [release candidate workflow](../../../.github/workflows/release-candidate.yml) passed on the same head (run `46464465192`): Python wheel/smoke and native CLI builds for Linux x86_64, macOS arm64, and Windows x86_64 all passed.

Downloaded GitHub Actions artifacts were inspected under `/tmp/testpilot-week8-gh-artifacts/`. Native archive SHA-256 values: Linux x86_64 `8ab87526d8589da0cb78a7cec27fc68fac5b3ff07dbb0db60515c8ae85c81258`, macOS arm64 `a05b42397b6c5a5f5bfd27ec685d3c707711862fea0649b7d33907dee0e549bf`, Windows x86_64 `e2dad4f00ad15bc282fada3bc461b98105869959cf29f779e5efde9d67f398bf`. The wheel artifact's `sha256sum -c SHA256SUMS.txt` passed for both wheel and sdist. The native archives contain the expected platform binary and build manifests; Unix binaries have mode `0755`.

**Site validation:** `npm ci` completed. `npm run build` failed once with the host's Node `v24.22.3` and missing `rolldown` native binding. The repository's Pages workflow pins Node 22; rerunning with installed Node `v22.23.5` completed and built both English and Russian routes. No site source fix was needed.

## External Action use

[`docs/examples/testpilot-external-action.yml`](../../examples/testpilot-external-action.yml) shows a separate checkout of this repository and a remote composite Action reference; it does not vendor the action. Replace `TESTPILOT_SHA` in both places with the same reviewed, full 40-character commit SHA after the changes are merged. The caller installs `pytest-testpilot`, builds or downloads `testpilot-cli`, and provides a compatible model directory. Set `contents: read`; no repository secret is needed by the Action itself. The action's database cache uses the GitHub Actions cache service. The action is not listed on Marketplace.

GitHub documents the `{owner}/{repo}/{path}@{ref}` form for a public action in a repository subdirectory: [Workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax) and [metadata syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/metadata-syntax). The external example checks out TestPilot under `$RUNNER_TEMP`, outside the consumer's Git worktree. A fixture smoke using this layout completed with **2 passed, 1 skipped** and recorded `dirty=0` for the full run.

The native-artifact packaging smoke placed the macOS CLI in the proposed tar archive, extracted it, confirmed mode `0755`, and ran `testpilot --version` successfully. The wheel manifest was generated from inside the artifact directory; `sha256sum -c SHA256SUMS.txt` passed for both the wheel and sdist after extraction.

## Package and publication checks

- Python distribution name/version from `python/pytest-testpilot/pyproject.toml`: `pytest-testpilot` `0.1.0`; declared author: `bocchisad`; repository: `https://github.com/bocchisad/TestPilot`.
- The live PyPI project URL for [`pytest-testpilot`](https://pypi.org/project/pytest-testpilot/) returned **404** on 2026-11-30. Therefore there is no public PyPI project page from which to verify registered owners or a configured trusted publisher. The author field is package metadata, not proof of account ownership.
- PyPI's trusted-publisher setup is project-specific and configured in the authenticated project's Publishing settings; see [PyPI's instructions](https://docs.pypi.org/trusted-publishers/adding-a-publisher/). This setting cannot be confirmed from the repository or a public project page. It must be checked by the intended PyPI account owner if/when the project is created.
- GitHub currently shows no releases for `bocchisad/TestPilot`: [Releases](https://github.com/bocchisad/TestPilot/releases). No release/tag/upload/Pages publication was performed.
- `twine check` validates package metadata and rendered descriptions. A PyPI upload dry run is not available without contacting an upload endpoint, and no upload was attempted. The workflow retains CI artifacts only; it does not publish packages or create a GitHub Release.

## Remaining before calling it release-ready

1. The candidate workflow passed and its checksums are recorded above. For release use, verify downloaded artifacts against these manifests and retain the workflow's artifact provenance.
2. An account owner must confirm the intended PyPI project name is available and configure/verify the trusted publisher in PyPI. The current 404 means no publisher configuration was verifiable.
3. Decide whether to create a GitHub Release and PyPI project. That is a separate publication decision and is outside this task.
