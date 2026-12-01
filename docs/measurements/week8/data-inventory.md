# Week 8: full-history real-data replay and decision

- **Prepared:** 2026-11-30
- **Baseline:** `origin/main` `9816d677f646f209cf272b407948e31a60e761df`
- **Branch:** `feat/week8`
**Method:** used the saved CI check-run snapshot and local cached clones. No new network fetch or live credentialed CI query was made. After approval, the remaining attrs history was replayed. A prefilter bug was then corrected and the omitted known-failure heads in attrs and Jinja were checked. Relative to the repository root, raw rows and logs are in the ignored sibling-worktree cache at `../../testpilot-week7/TestPilot/.cache/measurements/week7/pr-intermediate/full-history-run/`; they are not included in a clean clone. Counts and provenance are in [`data-inventory.json`](data-inventory.json).

## CI prefilter correction

The prior selection code treated a PR as wholly unavailable if any commit lacked a CI conclusion. It selected the PR's first commit and skipped known CI-failure commits elsewhere in that PR. The corrected rule keeps the first-commit fallback for unknown status, adds every commit with an explicit CI failure, and samples 10% of successes only from PRs with complete status coverage. Unknown statuses remain unknown labels.

This correction uncovered 69 attrs and 7 Jinja failure heads omitted by the original selection. There were also 21 omitted click failure heads; they remain pending because click already has enough confirmed examples and this follow-up targeted the attrs/Jinja gaps. No changes were made to the CI snapshot or repository data.

## Replay totals

After applying the corrected policy, the saved full-history selection contains **1,069 unique candidate heads**. **1,048 are terminal** and 21 click heads remain unrun by scope. The 973 original JSONL rows included one retry for an attrs head; the successful retry supersedes its initial `install_backend_error` row.

| Repo | Selected by corrected policy | Terminal | Completed | Other terminal outcomes | Raw positive heads | Raw unique PR/test sets | Confirmed unique positives |
|---|---:|---:|---:|---|---:|---:|---:|
| click | 306 | 285 | 254 | 26 collection errors, 4 invalid source, 1 timeout; 21 pending | 24 | 21 | 18 |
| Jinja | 186 | 186 | 99 | 54 collection errors, 29 env incompatible, 2 invalid source, 2 interrupted | 3 | 2 | 1 |
| attrs | 577 | 577 | 274 | 7 collection errors, 11 env incompatible, 71 interrupted, 212 pytest exit errors, 2 invalid source | 18 | 11 | 10 |

Raw positive heads and grouped PR/test-set identities are screening counts. The Week 7 audit and the manual review below determine the confirmed counts. Of the 18 attrs positive heads, many are repeated intermediate heads within the same PR/test set.

## Follow-up batches and manual review

The first corrected batch ran 7 Jinja and 30 attrs heads, newest-first, in **920.54 seconds (15m 21s)**. Jinja results: 4 completed, 2 interrupted, 1 invalid source, no positives. Attrs: 28 completed, 1 interrupted, 1 invalid source, no positives.

The next attrs batch covered the remaining 39 known-failure heads. Its pre-run estimate, using the first batch's observed pair times, was 17.9 minutes at the median and 18.3 minutes at p90. It finished in **1,000.41 seconds (16m 40s)**: 34 completed, 4 environment-incompatible, 1 invalid source. Eight heads were positive; after grouping by PR/test set, manual review found **three new unique confirmed changes**:

- PR #1517 contributed two distinct stable failure sets. The positive test functions were unchanged; the test-file change in the head added a separate Sphinx documentation test. These sets have `test_modified_in_head=true` and remain valid under the registered sensitivity reporting.
- PR #1512 (stack group #1511/#1512) contributed one new stable failure set. The PR changed two other functions in `tests/test_slots.py`; neither overlaps the positive test functions.
- PR #1516's two-test set duplicates a set already present in the Week 7 audited data; it does not increase the unique-change count.

The earlier attrs candidates were also audited: PR #1390 and #1119 add two confirmed changes; PR #1253 is excluded because its PR changed `tests/test_cmp.py` earlier, replacing the Python-version-aware docstring expectation. The resulting failures are a test/environment incompatibility, not a confirmed product regression.

The Week 7 audited primary set was click 18, attrs 5, Jinja 1. The expanded attrs results bring the confirmed totals to **click 18, attrs 10, Jinja 1**. Attrs now meets its per-repo minimum; Jinja remains `data_insufficient` by 9 examples.

## Exclusions and CI coverage

The remaining attrs run contains 71 `pytest_interrupted` and 212 `pytest_exit_error` heads; logs primarily attribute these to missing `zope` or `hypothesis`. They are exclusions, never negative labels. Other attrs outcomes include 11 environment-incompatible, 7 collection-error, and 2 invalid-source heads. The new Jinja candidates add 2 interrupted and 1 invalid-source outcome. Existing click/Jinja completeness exclusions are described in the Week 7 audit. Exact raw counts and diagnostic breakdowns are recorded in the JSON companion.

The selection is based on a saved historical CI conclusion snapshot, not complete production test-run records. No separate export of default-branch GitHub Actions test outcomes was found in the inspected local files. The composite Action writes those outcomes to a repository database that is not available in this worktree. No live API was queried.

## Decision

Keep the real-only model and confidence gate **closed**: Jinja has 1 confirmed unique positive change against the required 10. Do not produce Jinja Δ, calibrate confidence, open held-out TEST, or add runtime fallback behavior. Attrs meets its local minimum at 10, click remains at 18. The model comparison still cannot pass its cross-repository gate, and `cov_lines` remains the default.

The 26 explicit-success heads outside the registered 10% audit sample have all been checked; see the supplemental audit below. After explicit approval, the 493 unavailable-status non-first Jinja heads were also replayed as a separately labeled exploratory extension. The extension does not change the registered CI selection policy or confirmed count: one repeated PR/test-set candidate could not be independently verified as a real PR, and the PR #2256 finding remains excluded from confirmed positives. No additional production-run export was found in the local cache.

### Supplemental Jinja CI-success audit

After the inventory above, an exploratory audit ran all 26 untested Jinja heads with an explicit CI-success conclusion, outside the registered deterministic 10% success sample. This included 23 heads from PRs with complete status coverage and 3 from mixed-status PRs; the latter are exploration only and remain outside the registered selection policy. All 26 completed; none produced a new positive test, so **zero new unique positive changes** were added. Per-head results are in [`jinja-supplemental-ci-success.jsonl`](jinja-supplemental-ci-success.jsonl), with summary metadata in this file's JSON companion. The registered Jinja count remains **1 confirmed positive** and `data_insufficient`.

The audit used 333.465 summed pair-wall seconds (median 12.3095 s; nearest-rank p90 14.476 s). A first isolated invocation mistakenly used an empty result ledger and reran 23 heads already present in the primary artifact; it was stopped after 39 rows, before the 30-minute batch limit. The corrected run seeded a separate output directory from the primary ledger and retained the 16 unique supplemental heads already completed, then ran the remaining 10 in 134.07 s. The primary cached artifact was not modified. An already-recorded positive for Jinja PR #2256 (`a8db1e620a8ca227283219b2385ce8d314b135a4`) appeared during the exploratory invocation; it is not a new finding and remains uncertain/excluded under the semantic audit.

The exploratory selection does not replace the registered sample or change the primary counts. No new fetch or live CI API query was performed.

The README's Week 7 provenance TODO was also stale: `scripts/measure_bootstrap_w6.sh` captures script/blob and binary provenance through `scripts/measurement_provenance.py`, and `scripts/aggregate_bootstrap_w6.py` no longer has a `rerun12` branch. README now records that closeout.

### Exploratory Jinja unavailable-status non-first audit

After the user's explicit approval, all 493 unique Jinja non-first heads whose saved CI conclusion was unavailable were replayed, newest-first under the cached candidate order, with a 300-second pair timeout. This is an exploratory extension outside the registered CI prefilter policy; no pytest work was performed for other repositories. All 493 heads have terminal records. Outcomes: 99 completed (63 with no positive, 36 raw positive heads), 148 environment-incompatible, 114 interrupted, 64 test-collection errors, 60 pytest exit errors, 6 invalid base sources, and 2 invalid head sources. These 394 non-completed outcomes are exclusions, never negative labels. All 493 had CI status `unavailable`.

Raw positives collapse to two PR/test-set identities: (a) one PR #2256 set, already known and still excluded as an uncertain/rejected-AI case; (b) one PR #2251 set, `tests.test_loader::test_package_zip_list`, repeated across 35 heads with `test_modified_in_head=false`. The PR #2251 source could not be independently verified: GitHub REST lookup for PR #2251 returned 404, and the commit-to-PR lookup returned no associated PR. Therefore it is recorded as one **unverified candidate set**, not as a confirmed real positive. This run adds **0 confirmed unique positives**; the confirmed Jinja count remains 1 of the required 10 (`data_insufficient`). No Jinja Δ or confidence evaluation is eligible.

The clean run used Python 3.13, a 300-second pair timeout, and sequential batches of up to 85 new heads with a 30-minute batch limit. The output ledger was seeded with prior terminal rows. This example reconstructs the invocation from the saved supplemental inventory and cache. The runner needs paths for every repository in the inventory to plan the batch. `--only-repos jinja` limits test execution to Jinja.

```sh
CACHE="../../testpilot-week7/TestPilot/.cache/measurements/week7/pr-intermediate"
python3 scripts/run_full_history_ci_pairs.py \
  --inventory "$CACHE/full-history-inventory.json" \
  --ci-inventory /tmp/testpilot-jinja-unavailable-ci-inventory.json \
  --out-dir "$CACHE/jinja-unavailable-status-audit-clean" \
  --only-repos jinja --max-new-per-repo 85 \
  --pair-timeout-s 300 --batch-timeout-s 1800 --python python3.13 \
  --repo-paths "click=$CACHE/feature-worktrees/click" \
  --repo-paths "jinja=$CACHE/feature-worktrees/jinja" \
  --repo-paths "attrs=$CACHE/feature-worktrees/attrs"
```

Source-provenance checks were `gh api repos/pallets/jinja/pulls/2251` (404 `Not Found`) and `gh api repos/pallets/jinja/commits/81a23847cdea186896131992d0096a249391da16/pulls` (empty array). These were metadata lookups only; no CI status or test results were fetched live.

Summed pair-wall time was 3,513.013 seconds (58m 33s), median 7.186 s, nearest-rank p90 11.270 s; orchestration wall time was not retained, so these are pair-time totals, not a measured end-to-end duration. A first attempt had overlapping batches/worktree collisions; those rows were excluded. The corrected clean run excluded all collision rows and produced the 493 terminal records. The full row-level artifact is [`jinja-unavailable-status-audit.jsonl`](jinja-unavailable-status-audit.jsonl); aggregate counts are in [`jinja-unavailable-status-audit-summary.json`](jinja-unavailable-status-audit-summary.json). Neither the primary cache nor registered selection was changed.

## Commands and verification

The corrected runner used the cached inventory and clones, no fetch, `--attrs-newest-prs 510`, `--pair-timeout-s 300`, `--batch-timeout-s 1800`, and Python 3.13. The two incremental invocations selected only new candidates, so prior terminal heads were skipped. Example invocations:

```sh
python3 scripts/run_full_history_ci_pairs.py \
  --inventory "$CACHE/full-history-inventory.json" \
  --ci-inventory "$CACHE/full-history-ci-inventory.json" \
  --out-dir "$CACHE/full-history-run" \
  --attrs-newest-prs 510 --only-repos jinja attrs --max-new-per-repo 30 \
  --pair-timeout-s 300 --batch-timeout-s 1800 --python python3.13 \
  --repo-paths "click=$W6_REPOS/click" \
  --repo-paths "jinja=$W6_REPOS/jinja" \
  --repo-paths "attrs=$W6_REPOS/attrs"

python3 scripts/run_full_history_ci_pairs.py \
  --inventory "$CACHE/full-history-inventory.json" \
  --ci-inventory "$CACHE/full-history-ci-inventory.json" \
  --out-dir "$CACHE/full-history-run" \
  --attrs-newest-prs 510 --only-repos attrs --max-new-per-repo 39 \
  --pair-timeout-s 300 --batch-timeout-s 1800 --python python3.13 \
  --repo-paths "click=$W6_REPOS/click" \
  --repo-paths "jinja=$W6_REPOS/jinja" \
  --repo-paths "attrs=$W6_REPOS/attrs"
```

The exact shell history was not persisted; these commands reproduce the runner settings and selection against the local ignored cache. `$CACHE` and `$W6_REPOS` refer to local paths on the original machine.

Final checks in the Week 8 worktree:

```text
/Library/Frameworks/Python.framework/Versions/3.14/bin/pytest -q scripts/mutate/test_pr_intermediate_feasibility.py scripts/mutate/test_full_history_resume_status.py
21 passed
/Library/Frameworks/Python.framework/Versions/3.14/bin/ruff check --select E4,E7,E9,F scripts/run_pr_intermediate_feasibility.py scripts/inventory_full_pr_ci.py scripts/run_full_history_ci_pairs.py scripts/mutate/test_pr_intermediate_feasibility.py scripts/mutate/test_full_history_resume_status.py
All checks passed!
/Library/Frameworks/Python.framework/Versions/3.14/bin/ruff format --check scripts/run_pr_intermediate_feasibility.py scripts/inventory_full_pr_ci.py scripts/run_full_history_ci_pairs.py scripts/mutate/test_pr_intermediate_feasibility.py scripts/mutate/test_full_history_resume_status.py
5 files already formatted
python3 -m json.tool docs/measurements/week8/data-inventory.json >/dev/null
passed
git diff --check
passed
```

The full Ruff command on those same five files reports eight findings in unchanged sections of `scripts/run_pr_intermediate_feasibility.py`: one `EXE001`, five `B023`, and two `PLW1510`. The focused checks pass. System Python 3.15 lacks pytest, so tests used the available Python 3.14 executable.
