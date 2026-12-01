# TestPilot Week 8 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Establish whether enough defensible real CI data exists to support confidence-based fallback and controlled candidate training, while preparing (but not publishing) a reproducible release.

**Architecture:** Proceed through evidence gates. Inventory and estimate real data first; run only separately approved measurements. Calibrate confidence and evaluate on real-only held-out folds before adding runtime behavior. CI can produce immutable candidates but cannot promote them automatically. Keep `cov_lines` as the default unless the existing Week 7 adoption criterion passes.

**Tech Stack:** Rust CLI/core, Python `testpilot-train`, pytest plugin, SQLite/Parquet/JSON, GitHub Actions, wheel and Rust CLI artifacts.

**Spec:** `docs/specs/2026-11-28-testpilot-week8-spec.md`

**Task 0 outcome:** The initial inventory found 403 remaining attrs heads. After the user explicitly approved the long replay, all 403 were processed. A follow-up corrected a CI-prefilter gap and ran the omitted attrs/Jinja failure candidates in two sub-30-minute batches. Exploratory Jinja audits checked all 26 untested explicit-success heads and, after separate approval, all 493 unavailable-status non-first heads; neither added confirmed positives. The latter surfaced one unverified PR/test-set candidate, which remains excluded from primary counts. Confirmed positives remain click 18, attrs 10, Jinja 1. The cross-repository decision remains `data_insufficient` because Jinja is below 10. See `docs/measurements/week8/data-inventory.md` and its JSON companion. Phases 1–3 remain gated; no confidence calibration, model/TEST evaluation, runtime fallback, or candidate-training workflow has started. Phase 4 release readiness is an independent track and is partially complete; no publication work has started.

**CI prefilter correction:** A PR with one unavailable commit status previously caused the selector to suppress all other commits in that PR, including commits with explicit failures. Keep the first-commit fallback for unavailable status, but retain all known failures in that PR. Sample successes only from PRs with complete commit statuses. The follow-up processed all 69 omitted attrs failures and all 7 omitted Jinja failures. Three new unique attrs changes were confirmed; Jinja yielded none. Twenty-one known-failure click heads remain pending by scope. The additional unavailable-status replay is exploratory and does not alter the registered selection policy. Jinja still requires another auditable source or a reviewed policy change to produce confirmed positives.

## Global Constraints

- `origin/main` baseline is `9816d677f646f209cf272b407948e31a60e761df`.
- No product code, long run, push, merge, or publication before the user approves the SPEC/PLAN and applicable action.
- Do not start any measurement expected to exceed 30 minutes without a separate explicit OK; report command, inputs, and runtime estimate first.
- Exclude `partial=1`, shadow-only, selected-only, interrupted, collection/internal-error, empty-shared-test, and synthetic data from real labels and real evaluation.
- Keep real and synthetic metrics separate. Require at least 10 unique confirmed real positive changes for a repository-level numerical comparison; otherwise report `data_insufficient`.
- The cross-repository gate covers click, attrs, and Jinja; all three must meet the minimum or the overall real-data gate is unevaluable.
- Use validation folds to choose calibration/thresholds and reserve final real TEST folds for one frozen evaluation.
- Keep `cov_lines` as default unless the existing Week 7 real-data adoption criterion passes.
- Candidate training never silently replaces or promotes an accepted model. Publication requires separate explicit approval.
- Record source paths/commands for every reported measurement; label planning estimates as estimates.

## Review Focus

- Selected-only CI data can falsely imply unselected tests passed — Task 1 verifies eligibility metadata and explicit exclusion counts.
- Interrupted pytest can leave JUnit XML behind — Task 1 reuses the audited completion check and tests each incomplete outcome.
- Confidence thresholds can leak from TEST — Task 2 records the frozen threshold and its validation source before evaluating TEST.
- Missing or mismatched calibration metadata could bypass safety — Task 3 tests fail-safe `fallback_all` behavior and schema compatibility.
- Automated training can replace a better model with a weaker candidate — Task 4 verifies immutable candidates, explicit promotion, and rollback.

---

## Phase 0 — current-state closeout

### Task 0: Reconcile Week 7 docs and data inventory

**Files:**
- Modify: `README.md` (remove or update the stale Week 7 TODO after verifying implementation history)
- Modify: `scripts/run_pr_intermediate_feasibility.py`, `scripts/inventory_full_pr_ci.py`, and `scripts/run_full_history_ci_pairs.py` (preserve explicit CI failures when another commit status in the PR is unavailable; support bounded newest-first follow-up batches)
- Test: `scripts/mutate/test_pr_intermediate_feasibility.py` and `scripts/mutate/test_full_history_resume_status.py`
- Create: `docs/measurements/week8/data-inventory.md`
- Create: `docs/measurements/week8/data-inventory.json`
- Read: `docs/measurements/week7/summary.md`, `docs/measurements/week7/real-pair-pytest-completeness.json`, `docs/measurements/week7/real-feature-build-audited.json`

**Estimate:** 3–6 engineering hours, excluding any replay.

- [x] Check whether the Week 7 README TODO about automatic script provenance and `rerun12` still describes current code; cite the implementation/commit or leave the item open with a specific reason.
- [x] Inventory existing full-history PR-intermediate artifacts and local CI-run artifacts before replay; use the saved CI snapshot and local clones, with no new fetch or live credentialed CI query.
- [x] Report confirmed positive counts by repo, eligible heads, exclusions by reason, and artifact paths. Reuse the Week 7 audited completion rules.
- [x] Identify feasible sources for additional real examples, including expected labels, access requirements, and whether unselected tests have full-run outcomes.
- [x] Forecast runtime per repo from measured Week 7 pair timings or a measured pilot; if no comparable timing exists, say the estimate is unavailable and specify the pilot needed.
- [x] Stop before any batch expected to exceed 30 minutes; report the estimate and wait for explicit OK. The user later approved the remaining 403 attrs heads, and the replay completed.
- [x] Record raw statuses separately from labels, diagnose environment/import failures from logs, and review the three additional attrs positives before counting them.
- [x] Correct the mixed-CI-status prefilter with a failing test first; preserve first-commit fallback while retaining explicit failure commits.
- [x] Run all 69 omitted attrs failures and 7 omitted Jinja failures in bounded batches; manually review and deduplicate new positives by PR group and test set.
- [x] If any repo remains below 10 unique positive changes, mark its per-repo status `data_insufficient`; do not emit a Δ.

**Acceptance:** Inventory is reproducible, distinguishes observed counts from estimates and terminal errors from negatives, cites the replay artifacts, and makes a clear proceed/stop recommendation. The >30-minute replay only ran after explicit approval.

---

## Phase 1 — confidence feasibility and decision

### Task 1: Compare candidate confidence signals offline

**Status:** Not run. Attrs has 10 confirmed unique real positives, but Jinja has 1, below the 10-per-repository gate. Record `data_insufficient`; do not fit confidence signals or open held-out TEST until the data gate is met. After separate approval, all 493 Jinja non-first commits with unavailable CI status were replayed as an exploratory extension. They yielded 0 confirmed positives; one PR/test-set candidate remains unverified because source PR metadata could not be recovered. Jinja remains `data_insufficient` at 1/10. See `docs/measurements/week8/jinja-unavailable-status-audit.jsonl`.

**Files:**
- Create: `python/testpilot-train/src/testpilot_train/confidence.py`
- Modify: `python/testpilot-train/src/testpilot_train/week7.py` only if shared split/group helpers need reuse
- Test: `python/testpilot-train/tests/test_confidence.py`
- Create: `docs/measurements/week8/confidence-feasibility.json`
- Create: `docs/measurements/week8/confidence-feasibility.md`

**Interfaces:**
- Consumes: audited feature rows and the repository/time/group splits already used by Week 7 LORO.
- Produces: deterministic validation-only confidence diagnostics and a serialized threshold record; no CLI/runtime behavior in this task.

**Estimate:** 1–2 engineering days, contingent on Task 0 meeting the data gate. Otherwise record `not_run_data_insufficient`.

- [ ] Write tests that reject synthetic, partial, incomplete, and held-out TEST rows from calibration/threshold fitting.
- [ ] Implement at least two diagnostic candidates: calibrated predicted failure rate (only if calibration data supports it) and score-margin/dispersion as an uncalibrated diagnostic. Label semantics precisely; do not call a raw margin a probability.
- [ ] Compare candidate calibration against a constant base-rate baseline on validation folds using proper scoring metrics and report sample support per fold.
- [ ] Select thresholds using validation folds only; persist the method, parameters, and source split identities before opening TEST.
- [ ] If calibration cannot be estimated reliably or the per-repo positive gate is unmet, emit `not_adopted` with reasons and stop runtime implementation.
- [ ] Select the threshold on validation to maximize time saved while recall at 10/20/30% budgets is no lower than `cov_lines` at each budget; freeze its value and validation provenance before using TEST.
- [ ] Evaluate frozen candidates once on real-only TEST; report recall, paired CI, per-repo eligibility, fallback rate, and time saved at 10/20/30% budgets against model, `cov_lines`, and run-all.
- [ ] Apply the Week 7 adoption criterion. If it fails, keep `cov_lines` default and mark confidence fallback `not_adopted`.

**Acceptance:** A reproducible offline report supports either a gated implementation decision or an explicit no-go. No threshold is tuned against TEST.

---

## Phase 2 — conditional runtime fallback

### Task 2: Add confidence-triggered `fallback_all` only after a passing gate

**Files (only if Task 1 passes):**
- Modify: `crates/testpilot-core/src/select.rs`
- Modify: `crates/testpilot-cli/src/main.rs` for CLI/config plumbing, if required by the approved interface
- Test: Rust select tests colocated with `select.rs` and relevant CLI integration tests
- Modify: `python/pytest-testpilot/src/pytest_testpilot/plugin.py` only if plugin JSON/summary needs additional handling
- Modify: `README.md` and `docs/specs/2026-11-28-testpilot-week8-spec.md` with final accepted semantics

**Interfaces:**
- Consumes: the frozen calibration artifact and threshold from Task 1.
- Produces: stable `low_confidence` safe reason, threshold metadata in JSON, and deterministic fallback behavior. Exact JSON field names must be added to the SPEC before implementation review.

**Estimate:** 1–2 engineering days after Task 1 passes.

- [ ] Add failing tests for low confidence, adequate confidence, missing calibration, invalid calibration, schema mismatch, and safe mode disabled.
- [ ] Parse and validate calibration metadata without changing the meaning of existing ranker score fields.
- [ ] Trigger existing `fallback_all` only for eligible model-ranker selection when the frozen signal crosses the registered threshold.
- [ ] Ensure missing/invalid calibration uses existing fail-open/all-tests behavior and never reduces selected tests silently.
- [ ] Extend JSON schema compatibly; increment the schema version only if the serialized schema changes.
- [ ] Run Rust format, clippy, tests, Python plugin tests as needed, and CI. Document actual commands and output.
- [ ] Evaluate the complete model-plus-fallback selector on held-out real TEST. Require the existing Week 7 adoption criterion and positive measured time savings at each 10/20/30% budget; publish the full-fallback rate and paired runtime savings.
- [ ] Recompute the registered real-data safety/utility report; do not describe the change as an improvement if criteria fail.

**Gate:** If Task 1 is `not_adopted`, skip this task without code changes and record the reason in the phase report.

---

## Phase 3 — CI candidate model pipeline

### Task 3: Build and validate immutable model candidates from eligible CI data

**Files (subject to final SPEC review):**
- Modify: `.github/actions/testpilot/action.yml`
- Modify: `.github/workflows/ci.yml` or add a dedicated model-candidate workflow
- Modify: `crates/testpilot-cli/src/main.rs` only if a stable export/train invocation is missing
- Modify: `python/testpilot-train/src/testpilot_train/artifact.py` and `train_lib.py` for manifest/validation output if needed
- Tests: Python training/artifact tests and workflow validation/smoke tests
- Create: `docs/measurements/week8/candidate-training.md`

**Interfaces:**
- Consumes: only completed full-run data and the eligibility rules in the SPEC.
- Produces: immutable candidate directory with dataset fingerprint, input run range, label-policy version, feature/schema hash, source revision, artifact checksums, metrics, and `candidate` status.

**Estimate:** 2–4 engineering days.

- [ ] Write tests proving partial, shadow-only, selected-only, incomplete, and synthetic-only observations cannot enter the real candidate evaluation set.
- [ ] Define each default-branch candidate as first-parent base vs commit head. Build a positive only from two complete full-suite repetitions on both trees, with the test present and passing on both base runs and failing/erroring on both head runs; inconsistent/flaky or missing tests remain unlabeled.
- [ ] Add candidate generation from a clean snapshot; do not update an existing accepted artifact in place.
- [ ] Record all source and binary/script provenance needed to reproduce the candidate.
- [ ] Start with an opt-in or manually dispatched candidate workflow; do not add repeated full-suite base/head replays to every push until runtime and storage costs are measured and separately approved.
- [ ] Run the Week 7 real-only adoption gate and label candidates `eligible_for_review` or `rejected`; CI does not promote either status automatically.
- [ ] Keep the previous accepted model and document a tested rollback procedure.
- [ ] Verify repeated runs over the same snapshot produce the same dataset fingerprint and equivalent metrics/artifact metadata.
- [ ] Report CI permissions, retention, cache behavior, runtime, and failure handling.

**Gate:** If real labels do not meet the SPEC's minimum eligibility requirements, CI may report `data_insufficient` but must not train/promote a real-data candidate.

---

## Phase 4 — release readiness, publication excluded

### Task 4: Prepare reproducible release artifacts and external Action guide

**Status:** Partial. Local wheel/CLI builds, external Action guidance, and the non-publishing candidate workflow passed CI on PR #11 head `587ff0ca383dcf6696ee1083fcff509fe6428d1f` (runs `46464464486`, `46464465192`, and site run `46464464466`). Linux x86_64, macOS arm64, and Windows x86_64 artifacts were produced and checksummed. PyPI publisher ownership/configuration cannot be verified while the public project URL returns 404. See `docs/measurements/week8/release-readiness.md`.

**Files:**
- Modify: `python/pytest-testpilot/pyproject.toml` only if version/build metadata needs a reviewed correction
- Modify: `.github/workflows/ci.yml` or create a release-candidate workflow
- Create/update: `CHANGELOG.md`
- Modify: `README.md` and `site/` installation/Action documentation
- Create: `docs/measurements/week8/release-readiness.md`

**Estimate:** 1–2 engineering days.

- [x] Build the wheel and CLI artifacts in clean CI environments; record supported operating systems/architectures and checksums. GitHub Actions matrix passed for Linux x86_64, macOS arm64, and Windows x86_64; checksums are in `docs/measurements/week8/release-readiness.md`.
- [x] Smoke-install the wheel in a clean environment and exercise the CLI and pytest plugin.
- [x] Document using the composite Action from another repository without vendoring, including model/binary inputs, permissions, and version pinning.
- [ ] Add release notes and confirm package name, version, ownership, and PyPI trusted-publisher configuration from authoritative live sources at execution time. `CHANGELOG.md` and source metadata are recorded; the project URL returns 404, so publisher account settings remain unverified.
- [x] Run package validation (`twine check`) as the available non-upload dry validation. No upload, GitHub Release, tag, or Pages publication was performed.

**Acceptance:** A reviewer can reproduce the artifacts and follow the install/Action instructions; no public artifact is created.

---

## Phase reports and integration

- Each phase produces a short report with exact commands, outputs, artifact paths, what remains, and why.
- Every phase is independently reviewable; no phase silently changes the default ranker.
- No push or merge is included in this plan. Branch and PR strategy must be selected after SPEC/PLAN approval, preserving the existing untracked `docs/measurements/week7/real-pair-pilot-raw.zip`.
- After implementation and requested checks, request independent review before presenting a merge-ready result.

## Review focus summary

Task 0 validates run completion and provenance; Task 1 guards split leakage; Task 2 tests calibration compatibility and safe mode; Task 3 prevents data leakage and model overwrite; Task 4 validates reproducible distribution and keeps publication outside the automated path.
