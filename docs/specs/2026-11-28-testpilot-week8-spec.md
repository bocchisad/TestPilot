# TestPilot Week 8 — real-data safety and controlled model updates

**Status:** Draft for user review. This document does not authorize implementation, long measurements, publication, merge, or push.

**Repository baseline:** `origin/main` at `9816d677f646f209cf272b407948e31a60e761df` (PR #10 merged).

## Intent

Week 7 showed that the current learned ranker does not beat `cov_lines` on the available real changes. Week 8 should improve the evidence and put guardrails around any future model use. The default remains `cov_lines` unless a later, pre-registered real-data evaluation meets the existing adoption criterion.

## Current evidence and implementation

- Week 7 primary set contains 24 real positive changes: click 18, attrs 5, Jinja 1. The current per-repository minimum for a numerical gate is 10; attrs and Jinja therefore remain `data_insufficient`. Source: `docs/measurements/week7/summary.md`.
- The real-only arm has recall@10 0.068 versus 0.195 for `cov_lines`; paired Δ is −0.087 with 95% CI [−0.213, +0.042]. None of the model arms passed the registered adoption criterion. The budget curve and caveats are also in `docs/measurements/week7/summary.md`.
- `testpilot select` already supports safe-mode `fallback_all` for existing structural reasons. `--explain` is implemented in PR #10; its raw score is a ranking margin, not a probability. Sources: `crates/testpilot-core/src/select.rs`, `README.md`.
- The pytest plugin records outcomes and coverage. The composite GitHub Action runs full pytest on the default branch, then collects Git history and feature rows. It does not automatically train, validate, promote, or roll back a model. Sources: `python/pytest-testpilot/src/pytest_testpilot/plugin.py`, `.github/actions/testpilot/action.yml`.
- GitHub Pages and a real/synthetic demo are present. The repository has a wheel build check and package version `0.1.0`; no GitHub Release or publication workflow was found at the time this draft was prepared. Sources: `.github/workflows/site.yml`, `.github/workflows/ci.yml`, `python/pytest-testpilot/pyproject.toml`.

These are observed repository facts, not success claims for the proposed work.

## Goals

1. Determine whether additional, independently confirmed real changes can fill the per-repository evidence gaps; report feasibility and runtime before any long replay.
2. Define and evaluate a confidence signal using validation data only. Implement a confidence-triggered fallback only if the real-data adoption gate passes and held-out results support it.
3. Specify a controlled CI-to-candidate-model path that keeps incomplete, partial, selected-only, and synthetic observations out of real labels, and never silently promotes a model.
4. Make a release candidate reproducible and reviewable, with publication as a separate, explicitly approved action.

## Non-goals

- Do not change the default ranker from `cov_lines` in this work.
- Do not call raw LightGBM margins probabilities or infer confidence from score spread alone.
- Do not use synthetic metrics to approve the model for real changes.
- Do not enable automatic model promotion, online learning, or an automatic PyPI/GitHub publication.
- Do not build `testpilot report` or PR comments in this scope; these remain optional product proposals.
- Do not run a measurement expected to take more than 30 minutes without a separate user OK. An estimate or plan is not permission to run it.
- Do not merge or push to `main` without the user's explicit request.

## Approaches considered

1. **Ship confidence fallback immediately.** Rejected: the measured model currently trails `cov_lines`, and the raw score is not calibrated. A fallback driven by an unvalidated heuristic could increase full-suite runs without improving the decision.
2. **Automate retraining and promotion from every CI run.** Rejected: selected/partial runs are not complete labels, and the current evidence is too small to validate automatic replacement.
3. **Evidence-first, gated rollout (selected).** Inventory and estimate more real data first; calibrate and evaluate candidate confidence signals on validation folds; add runtime fallback only if a frozen real-only gate passes. CI may create versioned candidate artifacts, but promotion remains explicit and reversible. This matches the Week 7 evidence and minimizes the chance of making an unsupported model the default.

## Data and evaluation policy

- Reuse the Week 7 definition of a real pair and the audited shared-test / complete-pytest rules. A positive change is a unique PR-intermediate head with at least one shared, non-flaky, pre-existing test that fails on the intermediate head and passes on base.
- Deduplicate related heads and group related rows by the existing change/cluster identity before splitting and bootstrapping. Keep test-modified cases and sensitivity cases separately identified.
- Use only completed, clean, full test runs for real labels. Exclude `partial=1`, shadow-only observations, selected-only runs, interrupted runs, collection/internal errors, empty shared-test comparisons, and synthetic rows from real evaluation.
- Apply the CI prefilter per commit SHA: select every commit with an explicit CI failure; take a deterministic 10% sample of explicit CI successes only from PRs whose commit statuses are complete; where a PR has unavailable statuses, include its first commit as the fallback and still retain any other commits in that PR with an explicit CI failure. Do not treat unknown statuses as success or failure labels. This avoids suppressing known failures because a different commit has a missing status.
- Keep temporal and repository holdouts. Calibration, confidence-threshold selection, and all tuning occur on validation data; the final test folds are opened once after choices are frozen.
- The target repositories for the existing cross-repository gate are click, attrs, and Jinja. Each requires at least 10 unique confirmed real positive changes for a repository-level numerical comparison. Below that threshold, report `data_insufficient` and no Δ for that repository; the cross-repository gate is unevaluable until all three meet the minimum.
- The existing Week 7 model-adoption criterion stays in force: real LORO macro recall@10 exceeds `cov_lines`, the paired 95% CI for combined real TEST excludes zero, and no target repository has Δ below −0.02. If it cannot be evaluated for any target repo, or fails, `cov_lines` stays the default and no confidence-based model fallback is enabled.
- For any prospective confidence fallback, report both recall and actual runtime saved at budgets 10/20/30%, plus the fraction of changes that fall back to all tests. Compare against both the current model selector and `cov_lines`; do not count full fallback as saved runtime.

## Confidence fallback behavior, if admitted

- `fallback_all` remains a safety mechanism; a new reason may be added only after the offline gate above passes.
- A confidence estimate must be calibrated or otherwise validated against held-out real outcomes. Score dispersion or a small top-to-cutoff margin may be diagnostic inputs, but cannot alone be described as calibrated confidence.
- Freeze the confidence method and threshold using validation folds. At runtime, unsupported schema, missing calibration metadata, invalid calibration values, or stale/incompatible artifacts fail safe through the existing all-tests behavior; they do not silently skip tests.
- Expose a stable reason identifier and the threshold/configuration used in JSON and plugin summaries. Preserve existing JSON fields and increment schema version only if the serialized shape changes.
- Choose the threshold on validation to maximize measured time saved subject to validation recall at budgets 10/20/30% being no lower than `cov_lines` at each budget. Freeze it before opening TEST.
- Adopt the runtime behavior only if the complete model-plus-fallback selector passes the same Week 7 real-only model-adoption criterion on held-out TEST and retains positive measured time savings at each of the 10/20/30% budgets. Report the proportion of changes that trigger full fallback and the paired runtime savings. The threshold is `not_adopted` if any target repo is below the data minimum, the model gate fails, or held-out utility criteria fail.

## CI training and freshness policy

- CI may export eligible completed full-run observations and build an immutable candidate dataset/model. Each candidate records source run IDs/range, repo/head identities, label policy version, feature/schema version, code revision, and artifact checksums.
- Training is a clean rebuild from the eligible dataset, not an online weight update. Existing stable artifacts remain available for rollback.
- A real label for a default-branch commit compares its first parent (`base`) with that commit (`head`) under the same test environment/configuration. Require two complete full-suite repetitions on each side. A test is positive only when it is present in all four runs, passes in both base runs, and fails/errors in both head runs; exclude flaky or inconsistent outcomes. A test missing from any run is unknown, never a pass. A head without eligible base/head runs is not a negative example.
- Candidate replay is opt-in or manually dispatched at first, not a required per-push CI gate. Measure its wall time and storage cost before considering wider automation.
- Candidate validation uses the same real-only adoption criterion. Synthetic-only performance is diagnostic and cannot promote a candidate.
- Until a candidate passes, CI stores/reports it as `candidate`; no job replaces the checked-in, configured, or deployed model automatically.
- Model compatibility is checked by feature/schema fingerprint. A maximum-age policy is a separate reviewed setting: choose its duration from observed CI cadence before implementation; do not invent one from the present sparse data.

## Release boundary

Release work in this week is readiness only: reproducible wheel and CLI artifacts, a version/changelog checklist, external-repository Action instructions, and a publication dry run where supported. A real PyPI upload or GitHub Release requires separate explicit approval. Verify the package name and publisher configuration at release time; the roadmap's November 20 availability note is not current evidence.

## Acceptance criteria

1. A data inventory reports, by repository, eligible confirmed real changes, exclusions by reason, existing and missing artifacts, and a runtime forecast with its source. It stops before any >30-minute run until the user approves.
2. If the data gate cannot be met, the report says `data_insufficient`; no confidence runtime behavior or real-data superiority claim is added.
3. If confidence work proceeds, the method and threshold are frozen before final evaluation; the report includes calibration/validation diagnostics, real-only LORO and paired CI, per-repository eligibility, budget/runtime curve, fallback rate, and comparison with `cov_lines`.
4. Any runtime fallback has deterministic tests for calibrated high/low confidence, malformed or absent calibration metadata, schema mismatch, safe-mode disabled, and backward-compatible JSON behavior.
5. CI candidate generation is reproducible from recorded inputs, rejects incomplete/partial/selected-only data as real labels, preserves the last accepted artifact, and never promotes without a passed real-data gate and explicit policy.
6. Release-readiness artifacts install and smoke-test in a clean environment and document the Action use from a separate repository. No external publication occurs without separate approval.
7. Reports cite artifact paths or command outputs for every measured number. Estimates are labeled estimates, not measurements.

## Estimates and risks

The following are planning estimates, not measured runtimes; update them after inspecting available artifacts and measuring a small pilot. The estimates exclude any historical pytest replay.

| Work | Estimate | Main risk |
|---|---:|---|
| Data inventory, provenance audit, feasibility estimate | 3–6 engineering hours, plus measured batch runtime | Additional PRs may not yield enough confirmed positives; CI history may be unavailable |
| Confidence calibration experiment and report | 1–2 engineering days after eligible data is available | Sparse positives and no real positives in prior chronological validation folds |
| Runtime fallback, only if the gate passes | 1–2 engineering days | A threshold may over-trigger full suites or fail under distribution shift |
| CI candidate dataset/model workflow | 2–4 engineering days | CI observations may not supply complete, unbiased labels; artifact security/retention |
| Release readiness | 1–2 engineering days | Cross-platform CLI packaging and external Action setup are not yet exercised |

The full proposal is likely larger than one week if all conditional tasks are attempted. The data inventory and decision gate are the first deliverable; later implementation stages can be deferred without changing the default.

## Risks and mitigations

- **Insufficient real positives:** stop at inventory/feasibility, preserve `data_insufficient`, and keep `cov_lines`.
- **Validation leakage:** freeze threshold choices on validation only; keep grouped chronological/repository holdouts and audit source IDs.
- **Biased CI labels:** only completed full runs qualify; selected-only results cannot label unselected tests as passing.
- **CI cost:** paired repeated base/head suites can be expensive; begin with opt-in runs and forecast before broadening.
- **Model drift or stale code:** fail safe on schema/fingerprint incompatibility; age threshold remains unset until cadence is measured.
- **Over-triggered fallback:** publish fallback rate and saved runtime beside recall; do not adopt without the registered objective.
- **Release scope creep:** readiness and dry run only; publication is a separate user-approved action.
