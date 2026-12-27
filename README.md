# TestPilot

Offline **predictive test selection** toolkit: git/JUnit/pytest collection, change features, LightGBM ranking, safe-mode select, and a pytest plugin + GitHub Action for CI.

## Quickstart

```bash
# Build CLI
cargo build -p testpilot-cli
export PATH="$PWD/target/debug:$PATH"

# Install pytest plugin
pip install -e python/pytest-testpilot

# In a git checkout of your project
testpilot init
pytest --testpilot
# Prefer equals form so pytest does not treat PATH as a rootdir arg:
#   pytest --testpilot --testpilot-db=/abs/path/to/db.sqlite
testpilot collect git
testpilot stats
```

Optional JUnit ingest:

```bash
pytest --junitxml=junit.xml
testpilot collect junit junit.xml --sha "$(git rev-parse HEAD)"
```

Database path defaults to `<git-toplevel>/.testpilot/db.sqlite`. `testpilot init` creates the DB and appends `.testpilot/` to `.git/info/exclude` (not the tracked `.gitignore`).

`collect git` walks commits reachable from **HEAD** only (not `--all`), in parent-before-child order.

## Features (week 2)

```bash
testpilot features dump --out pairs.parquet
testpilot features show --base HEAD~1 --head HEAD --format json
testpilot features schema --check features_schema.json
```

`features show` needs history snapshots written by `features dump`. Opening a schema **v4** DB upgrades in place to **v5** and **drops** `feature_history_snapshot` rows — run `features dump` again (otherwise show errors with that hint).

## Training (week 3)

```bash
pip install -e 'python/testpilot-train[dev]'
testpilot-train train --data pairs.parquet --out /tmp/tp-model --features-schema features_schema.json
```

Primary label is `new_fail` (see [`docs/specs/2026-11-09-testpilot-training-design.md`](docs/specs/2026-11-09-testpilot-training-design.md)). Package details: [`python/testpilot-train/README.md`](python/testpilot-train/README.md).

### Cold-start bootstrap (week 6)

One command: real backfill + mutation labels + train + quality gate. Prefer this over the low-level mutate script below. Design: [`docs/specs/2026-11-14-testpilot-bootstrap-design.md`](docs/specs/2026-11-14-testpilot-bootstrap-design.md).

```bash
cargo build -p testpilot-cli --release
./target/release/testpilot bootstrap --repo "$REPO" --out "$MODEL_DIR" \
  --max-commits 200 --mutants-per-commit 4 --jobs 2 --seed 42
# Defaults are N=200 × K=4. Use --resume after interrupt; --force to restart;
# --dry-run prints plan + time estimate (no writes).
```

`model.json` carries `ranker` (`model` or `cov_lines`) and `bootstrap.verdict` / `reason`. Sidecar `bootstrap_report.json` has step timings and mutate/backfill counters. `.testpilot/` is added to `.git/info/exclude` (not `.gitignore`) so the tree stays clean.

Gate `use_baseline` reasons (select uses `cov_lines` from the same artifact — no `model.txt` required):

- `insufficient_commit_idx` — unique `commit_idx` < 10; chrono_split never starts (cold path before the quality gate).
- `insufficient_test_C` — split ran, but synth TEST has `n_C` < 10 (not a different “data insufficient” label for the cold path).

After more history or a larger N, re-run with `--force`.

**n_C widths** (why 200×4): see [`docs/measurements/mut2-80x5-click-jinja.json`](docs/measurements/mut2-80x5-click-jinja.json). **Measured step times / timeout rates / LORO:** [`docs/measurements/`](docs/measurements/) (do not invent numbers — open the JSON files). Dry-run estimates use [`docs/measurements/bootstrap_time_priors.json`](docs/measurements/bootstrap_time_priors.json).

**Week 6 result (Click/Jinja/attrs):** on leave-one-repository-out evaluation, model macro recall@10% was **0.710** versus **0.716** for `cov_lines` (Δ **−0.006**). Per-repository deltas were attrs **+0.005**, Click **−0.021**, and Jinja **−0.002**. The pooled TEST estimate was Δ **+0.027** (95% CI **[0.005, 0.054]**, n=48, n_C=21), but it does not establish an advantage across held-out repositories.

| Held-out repository | Model recall@10% | `cov_lines` | Δ | Bootstrap gate |
|---|---:|---:|---:|---|
| attrs | 0.854 | 0.850 | +0.005 | `use_baseline` (`insufficient_test_C`, n_C=5) |
| Click | 0.407 | 0.428 | −0.021 | `use_baseline` (`insufficient_test_C`, n_C=5) |
| Jinja | 0.868 | 0.870 | −0.002 | `use_model` (n_C=11) |

Conclusion: the model is approximately tied with `cov_lines`; `cov_lines` dominates the feature gain. Keep `cov_lines` as the default. The dry-run estimate underpredicted measured wall time by **32–42%**. Click and attrs each had TEST n_C=5, below the gate's minimum of 10; Week 7 later widened the synthetic TEST folds to click n_C=15 and attrs n_C=13 (see [`docs/measurements/week7/test-width/test-width-report.md`](docs/measurements/week7/test-width/test-width-report.md)). `env.date_utc` records when the environment fingerprint was captured before the runs, not the run start time. Full metrics and script provenance are in [`docs/measurements/loro-w6-click-jinja-attrs/report.md`](docs/measurements/loro-w6-click-jinja-attrs/report.md) and [`docs/measurements/bootstrap-w6-click-jinja-attrs.json`](docs/measurements/bootstrap-w6-click-jinja-attrs.json).

**Week 7 provenance closeout:** `scripts/measure_bootstrap_w6.sh` captures script commit/blob SHAs and binary provenance through `scripts/measurement_provenance.py`; `scripts/aggregate_bootstrap_w6.py` consumes that snapshot. The one-off `rerun12` normalization was removed from the aggregator. See the Week 7 provenance and audit records under `docs/measurements/week7/`.

**Click on Linux:** install **`less`**. Without it, pager tests fail on every commit (persistent, not `new_fail`).

Bootstrap resolves relative output paths from the invocation directory and passes its own executable to collection subprocesses, including when invoked by an absolute binary path outside the target repo.

Historical test requirements can downgrade the runner to unsupported pytest versions. After project installs, backfill and mutate validate pytest; incompatible or unimportable runners are restored to pytest 8.3.4, pluggy >=1.5,<2 and py >=1.11,<2. Compatible historical pins remain in place. Backfill counts a result only when a finished clean real run with test results exists in SQLite; raw per-commit logs and runner versions stay under `.testpilot/bootstrap/backfill_logs/`.

Bootstrap mutation workers use separate virtual environments (one per worker); installations are serialized while pytest executions may overlap. Dry-run wall/attempted calibration already includes concurrency and is not divided by jobs again. The supplied N=20 calibration is extrapolated to worker-local environments; their extra setup cost has not been measured. `scripts/measure_bootstrap_w6.sh` defaults to `--dry-run-only`; `--full` requires a separate decision after reviewing estimates. Existing `.cache/repos/` data is preserved: measurements use fresh temporary clones.

### Mutation bootstrap (low-level; when real `new_fail` is absent)

Historical green `main` histories yield no ranking positives. The CLI above wraps this path. Manual AST mutants: [`docs/specs/2026-11-11-testpilot-mutation-bootstrap-design.md`](docs/specs/2026-11-11-testpilot-mutation-bootstrap-design.md).

```bash
python scripts/mutate_bootstrap.py --repo "$REPO" --db "$DB" --commits 5 --mutants-per-commit 3 --seed 42
testpilot features dump --out pairs.parquet --include-mutants
```

## Select (week 4)

Rank tests for a change with a trained artifact (pure Rust — no Python at runtime). Schema is **embedded** in the binary (must match `model.json` `schema_sha256`).

```bash
cargo build -p testpilot-cli --release
# Requires feature_history_snapshot rows from `features dump`:
testpilot select \
  --model /path/to/tp-model \
  --repo "$REPO" --db "$DB" \
  --base HEAD~1 --head HEAD \
  --budget-frac 0.1 \
  --format lines | xargs -r pytest
```

Exactly one budget: `--budget-frac F` (0<F≤1), `--max-tests N` (N≥1), or `--time-budget SECONDS`. Formats: `lines` (default), `table`, `json`. Use `--worktree` or `--head WORKTREE` for dirty trees (time features use **HEAD** author time, not wall clock).

Pass `--explain` to include up to three LightGBM TreeSHAP feature contributions per selected test. JSON output declares `schema_version: 2`; the previous fields remain and consumers can ignore the added `schema_version` and optional `explanation`. The explanation includes the raw score, baseline value, top contributions, and a residual so their sum reconstructs the raw score. A raw score is a ranking margin, not a probability. For `ranker=cov_lines`, the explanation is `covers N changed lines`. `table` adds explanations to each row; `lines` keeps stdout as nodeids and writes explanations to stderr.

```bash
testpilot select --model "$MODEL" --base HEAD~1 --head HEAD \
  --budget-frac 0.1 --format json --explain
```

**Limitations:** models trained on mutation bootstrap may have near-constant history features (`t_fail_rate`, `t_fail_cnt`, `t_changed`, `t_flaky_rate`, `cov_lag`); if `useful_on_val` is null the CLI warns that the model was validated on synthetic data only. Candidates are pytest nodeids (as in dump/train); parametrized ids from the base run are kept, but newly discovered defs are emitted bare (no param expansion — one bare id may expand to N collected nodeids). **Scanner change (PR #6):** `scan_python` now handles `#` comments, triple-quoted strings in paren continuations, and nested `@` correctly — change/import features that depend on def spans differ from earlier builds. **Retrain** models trained before this fix: re-run `features dump --include-mutants` + `testpilot-train` (no need to regenerate mutants). Design: [`docs/specs/2026-11-13-testpilot-select-design.md`](docs/specs/2026-11-13-testpilot-select-design.md). Latency: `scripts/bench_select.py` (pass **`--no-safe`** for Week-4 parity). Local scan vs collect check: `scripts/check_scan_collect_coverage.py`.

## Safe mode + plugin select + Action (week 5)

Safe guardrails live in Rust `select` (**on by default**). JSON always includes `safe.enabled`. Use `--no-safe` / `--testpilot-no-safe` for research / Week-4 parity. Design: [`docs/specs/2026-11-14-testpilot-safe-mode-ci-design.md`](docs/specs/2026-11-14-testpilot-safe-mode-ci-design.md).

```bash
# CLI (safe on by default)
testpilot select --model "$MODEL" --base HEAD~1 --head HEAD --budget-frac 0.1 --format json
testpilot select ... --no-safe   # Week-4 ranking only

# Pytest: select + record (fail-open if binary/snapshot/model missing)
pytest --testpilot --testpilot-select --testpilot-model "$MODEL" --testpilot-budget-frac 0.1
# Without a local index/snapshot, select always fail-opens unless --testpilot-auto-index
pytest ... --testpilot-auto-index          # default off
pytest ... --testpilot-select-timeout 10   # default 10s
pytest ... --testpilot-shadow              # run all; record would-select
```

With pytest-xdist (`-n`), select and shadow currently warn and fail open to the full suite. The plugin does not silently report a selected subset when workers cannot share one selection plan.

Composite Action: [`.github/actions/testpilot/`](.github/actions/testpilot/) — example workflow [`docs/examples/testpilot-ci.yml`](docs/examples/testpilot-ci.yml). On **push to main**: full pytest → `collect git` → `features dump` → save DB cache under `testpilot-db-<repo>-${{ github.sha }}-${{ github.run_attempt }}`. On **PR**: restore cache + `--testpilot-select` (no save). Model is not part of the DB cache.

For another repository, see the [external Action example](docs/examples/testpilot-external-action.yml). The caller must separately check out TestPilot, install its pytest plugin, build or provide the CLI binary, and supply a compatible model directory; pin both TestPilot references to the same reviewed 40-character commit SHA. The Action is not published to GitHub Marketplace. Package/build publication status and supported artifact platforms are tracked in the [Week 8 release readiness report](docs/measurements/week8/release-readiness.md).

## Database schema

Source of truth: [`crates/testpilot-core/schema.sql`](crates/testpilot-core/schema.sql) (`SCHEMA_VERSION = 7`). A synced copy ships inside the pytest plugin; `python scripts/sync_schema.py --check` enforces equality in CI.

| Table | Role |
|-------|------|
| `commits` | Commit metadata; `oversized=1` means the diff exceeded `--max-files-per-commit` and **no** `file_changes` were stored |
| `commit_parents` | Parent SHAs (`parent_idx=0` is first parent / merge base for diffs) |
| `file_changes` | Per-commit path changes (`A/M/D/R`), line counts, `is_binary` |
| `test_runs` | One row per pytest/JUnit ingest; `dirty` + `diff_hash` for unclean trees; `input_hash` for JUnit dedup; `synthetic=1` for mutant bootstrap; `partial=1` for incomplete pytest runs (excluded from base_run / dump / recent_fail) |
| `tests` | Dictionary of unique `test_id` strings (`id` referenced elsewhere) |
| `test_results` | Outcomes (`pass/fail/error/skip`), duration, `flaky`, `attempts` (via `test_pk`); deselected tests are **not** written |
| `test_coverage` | Per `(run_id, test_pk, path)` coverage blob (`WITHOUT ROWID`) |
| `test_run_selection` | Per-run select/shadow decisions (`selected`, `reason`, score/rank/budget/model/safe) |

Coverage blob format: leading version byte `0x01`, then delta-encoded unsigned varints of sorted unique line numbers. Empty coverage is exactly `[0x01]`.

Dirty runs (`dirty=1`, including untracked files) are recorded now; training should exclude them by default when building datasets.

## Commands

| Command | Purpose |
|---------|---------|
| `testpilot init` | Create DB + `.git/info/exclude` entry |
| `testpilot collect git` | Incremental HEAD history via [gix](https://github.com/GitoxideLabs/gitoxide) |
| `testpilot collect git --sha <sha>` | Index a single commit (mutant leaves off HEAD) |
| `testpilot collect junit <glob> --sha <sha> [--synthetic]` | Stream-parse JUnit XML (`--synthetic` for mutants) |
| `testpilot stats [--json]` | Summary + top slow / failing tests |
| `testpilot debug coverage --run-id/--sha --test-id` | Decode coverage blobs |
| `testpilot features dump\|show\|schema` | Leak-free (change, test) feature vectors / Parquet / schema lockfile |
| `testpilot select` | Budgeted ranking (`--safe` default on; `--no-safe` for Week-4) |
| `testpilot-train train\|evaluate\|baselines` | Offline LightGBM ranking on feature parquet |

## Development

```bash
cargo fmt --check
cargo clippy -- -D warnings
cargo test
pip install -e 'python/pytest-testpilot[dev]'
ruff check python/pytest-testpilot
pytest python/pytest-testpilot
python scripts/sync_schema.py --check
bash tests/e2e/test_sample_project.sh
bash tests/e2e/test_safe_e2e.sh
```

## License

MIT © bocchisad
