# Archived P1 retrieval and planning measurements

## Scope and history

**Paper scope update (2026-12-01):** P1 now directly evaluates the bounded
knowledge artifact for thesis RQ1. This guide preserves the former localizer
pilot, including its design, results, approvals and accuracy-blocked status.
Neither it nor the integration diagnostics establishes KB acceptance.
The [current paper plan](../../docs/papers/publication-plan.md) specifies
coverage, consistency, source-to-use review, expert assessment and extension.
The localizer follow-up below is historical guidance for a possible separate
strategy study, not current P1 completion requirements.

The first run is **development instrumentation only**, not a qualified scientific experiment. It uses the already cached Akka.NET issue #8349 base, `b3a28318f460d40bd02c8c7b27d96f4566a4e822`, and the archived issue **title only**. No archived solution, generated patch, historical target-file list, or issue comments enter retrieval.

The title's pre-solution provenance is unverified. The task was already used in earlier pilots; it must not be counted as an untouched held-out task. Legacy eligibility and independent references remain unqualified. The existing task binding is not modified or unblocked.

The 2026-11-21 readiness audit found:

- 20 configured task files; none populated a base commit, repository path, discussion cutoff, or AI-use approval.
- One repository already cached at the path recorded in the earlier Akka pilot.
- The Akka base is present locally; its 2,420 C# files occupy 21,466,933 source bytes before applying the localizer's existing candidate-scope exclusions.
- The configured LocalAI endpoint, `http://localhost:9090/v1/models`, did not respond within three seconds. No Ollama or Docker executable was found.
- No confirmed served model/version/tokenizer or independently reviewed file/constraint reference is available.

The author approved this unscored local run after reviewing these blockers. **Model-generated planning remains disabled; no downloads or paid/cloud model calls are permitted.**

## Main end-to-end execution

P1 file-lifecycle and effort measurements are now collected automatically by the main `issue-experiment` execution. The standalone title-only run below remains a development diagnostic, not a substitute for end-to-end execution.

The main runner records the existing scoring calls inside its configured localization bundle; it does not rerun every retrieval condition or make additional model calls for measurement. Each completed main run produces:

- `metrics.pipeline` in its normal JSON report: snapshot identity/status, actual per-strategy scoring times, stage times, context/prompt byte counts, per-file memberships, source fingerprints, and descriptive overlap/capture counts.
- Aggregate lifecycle, timing, and byte measurements in its normal metrics CSV.
- A sibling `*.files.csv`: one row per localized, planned, generated, repair-touched, or historical-reference file.
- A main Markdown lifecycle table and stage-timing section, with a link to the per-file CSV.

For each file, the trace separates localization selection/rank, actual structured plan step and requirement IDs, generation attempt/error/time, initial source changes, repair events, final source changes, and historical-reference membership. Repair-added files are not relabeled as localized. Planned-only files remain visible even if generation never applied them; instrumentation does not silently expand the generation scope.

**Changed is not corrected.** Source changes are compared against the runner's baseline strings and known base absence, not silently presented as byte-exact Git diffs or independent correctness. Empty final source strings are preserved; a repair-restored original is not a final change. Missing baseline/plan/reference evidence remains unknown, not zero or false.

Historical file inventories are collected after execution from the complete provided comparison head or resolved linked PR, including files the localizer missed and non-code artifacts. Rename pairs are counted as old/new paths using `--no-renames`. An unqualified `HEAD` fallback or failed inventory does not produce an overlap score. Historical modifications are not a complete relevance oracle, and overlap does not establish correctness.

Build/test outcomes remain block-level; every per-file correctness status is `not_independently_assessed` until an independent assessment is added. Generated-change capture ratios are conditional descriptive diagnostics, not relevance recall. Empty or incompletely observed denominators are undefined.

Timing scopes overlap: strategy scoring is part of localization, and verification calls are inside the verification/repair interval and may be inside the repair controller. Do not sum nested durations. Canonical context JSON bytes and reported prompt bytes are not model token counts or total KB storage size; current MCP contracts do not expose complete token usage.

The integration is tested through the main CLI, MCP planning/context/generation/repair/judgment boundaries, and JSON/CSV/Markdown export with mocked external services. **No live end-to-end generation was run as part of this instrumentation change.** The local-only Akka run remains blocked after its original approval; that approval does not authorize hosted calls. Existing scientific task bindings and blocked jobs are unchanged.

On 2026-11-30 the author separately approved a five-task public-repository Sonnet
smoke test using the existing grounded workflow, not the planning ablation.
Four tasks passed baseline verification and reached live planning, but all four
plans failed semantic review before generation; the fifth task (Polly) remained
blocked by its unchanged baseline coverage gate. There were **zero completed
E2E changes**. The [smoke summary](../../out/studies/sonnet-e2e-smoke-20261130/summary.json)
and [protocol record](../../docs/experiments/controlled-experiment-protocol.md#five-task-sonnet-e2e-smoke-2026-11-30)
preserve the failures and non-historical-input limitations. This is not new
approval for Akka or qualified scientific evidence.

Validation: 73 focused tests passed, including sidecar cleanup and output-path collision checks; `src.evaluation.pipeline_metrics` achieved 100% scoped statement/branch coverage, and Ruff checks passed. These mocked end-to-end tests validate instrumentation and export behavior, not scientific effectiveness or file correctness.

## Frozen standalone instrumentation design

See [the configuration](akka8349-title-smoke.yaml) and [the runner](../../src/experiments/p1_retrieval_pilot.py).

| Dimension | Initial setting |
|---|---|
| Task/input | One existing task; archived title only |
| Strategies | Filename, issue-symbol TF-IDF, AST/symbol matching, local TF-IDF/graph memory, and their four-strategy hybrid |
| Order | Serial strategy order shuffled with seed `20261121` |
| Calls | First call, then same-instance repeat per strategy |
| Code-context budgets | 4,096 / 8,192 / 16,384 UTF-8 bytes, including file headers |
| Packing | Ranked file prefixes, at most 2,048 source bytes per file and 20 files; incomplete final UTF-8 characters excluded |
| Resource limits | 120 seconds per invocation, including worker-start waiting; 600-second overall execution deadline; bounded worker cleanup afterward |
| Snapshot limits | 5,000 eligible files / 64 MiB; 30 seconds per Git command |
| Graph backend | Local TF-IDF, in-memory relationships, no persisted index or external graph/model service |
| Accuracy/planning | Blocked; no precision, recall, plan coverage, or significance claims |

The hybrid retains the repository localizer's existing normalized strategy weights and selection threshold. Full positive rankings at the API's four-decimal score precision are retained separately from threshold selection. Context budgets pack those rankings without zero-score padding; they are not the full planning prompt and **bytes are not model tokens**.

The runner reads exact, hash-verified Git blobs from the pinned revision into its own temporary directory. It never checks out or changes the shared repository, registers a worktree, reads its untracked files, or falls back to its current contents. The temporary snapshot is removed after execution.

First-call time includes internal indexing/parsing/query work; it is not a standalone index-build measurement. Repeated calls reuse the same instance, but only strategies that implement caches benefit from them. These are not cold filesystem-cache experiments: snapshot materialization and earlier conditions can warm OS caches, and no shared caches are flushed. Strategy construction and context packing are recorded separately.

## Execute locally

From the repository root on Windows, with its existing environment:

```powershell
.\.venv\Scripts\python.exe -m src.experiments.p1_retrieval_pilot `
  --config .\experiments\p1\akka8349-title-smoke.yaml
```

The machine-specific repository path and archived report must exist; the runner does not fetch missing data. Each run creates a new timestamped directory under `out\studies\p1-akka8349-title-smoke-v1` containing:

- `config.yaml`: frozen instrumentation settings.
- `snapshot-manifest.json`: eligible paths, sizes, Git blob IDs, and SHA-256 fingerprints.
- `results.json`: input/config/instrument provenance, dependency versions, timings, rankings, context-selection manifests, and explicit qualification/planning blockers.
- `timings.csv`: per-strategy, per-invocation timing/status records.
- `runner-source.py`: captured runner source matching the recorded hash, alongside the repository revision for the existing retrieval implementation.

No target-repository source text is copied into the retained results or sent to a model. The retained Python runner is instrumentation code, not Akka source. Timeouts and worker errors are retained as unsuccessful outcomes, not zero-duration successes. Failed/incomplete execution exits nonzero. The two calls and three budget projections per strategy are repeated measurements of **one task**, not independent tasks or model-generated plans.

## First completed instrumentation run

Run `20261121T170639107011Z` completed all ten calls on 2,553 eligible code/project files (21,649,717 bytes), with 30 code-context budget projections. Snapshot materialization took 4.45 seconds; total execution took 187.68 seconds, below the approved 600-second deadline. No model calls or downloads occurred.

| Strategy | First localization (s) | Same-instance repeat (s) | Positively scored files | Threshold-selected files |
|---|---:|---:|---:|---:|
| Filename | 0.022 | 0.023 | 225 | 110 |
| Issue-symbol TF-IDF | 5.855 | 6.127 | 259 | 19 |
| AST/symbol | 59.697 | 57.319 | 462 | 462 |
| Local TF-IDF/graph memory | 5.915 | 0.334 | 2,548 | 66 |
| Hybrid | 22.514 | 19.248 | 2,548 | 14 |

These are **single-trace development timings, not strategy-effect estimates**. They exclude separately recorded construction/context packing, do not isolate indexing from querying, and are sensitive to OS caches, execution order, and shared-host load. In particular, the hybrid's time cannot be causally compared with the standalone AST call from one such trace.

Positively scored or threshold-selected files are not independently relevant files. Graph/hybrid's broad positive ranking warrants selectivity assessment once references exist; their much smaller threshold-selected sets could still omit essential files. The first/repeat rankings and context manifests were identical; every context obeyed its exact byte/file limits. Neither observation establishes accuracy or planning quality.

Read the [raw results](../../out/studies/p1-akka8349-title-smoke-v1/20261121T170639107011Z/results.json) and [timing CSV](../../out/studies/p1-akka8349-title-smoke-v1/20261121T170639107011Z/timings.csv).

A post-run Windows manifest-formatting issue was corrected transparently: LF serialization had been converted to CRLF when saving, causing a file-byte hash mismatch. The [correction record](../../out/studies/p1-akka8349-title-smoke-v1/20261121T170639107011Z/artifact-corrections.json) preserves original/corrected hashes; the original CRLF manifest and executed runner are retained alongside the corrected LF manifest. JSON data and measurement records were not changed. Future runs write manifest bytes directly and capture runner source automatically.

## Historical follow-up for the former localizer scope

1. **Qualify up to five development tasks.** Pin revision and permitted issue-text/discussion cutoff, check permissions/AI-use approval, document module-level legacy constraints, deduplicate tasks, and verify local snapshots. Audit the candidate universe and exclusions against relevant configuration, documentation, and test data. Do not merely populate missing fields with guesses.
2. **Review retrospective reference roles and information availability.** Use modification, supporting-dependency, verification and uncertain roles; distinguish issue cues from repository-discoverable and unavailable context. Where feasible, review before seeing strategy identities/ranks. Preserve disagreement; historical patches are not exhaustive.
3. **Explain contributions through evidence chains.** Connect issue cue, strategy reason, discovered file/relationship and reviewed role. Unique selected candidates are not automatically useful. The archived trace has 62/1/378/9 uniquely selected candidates for filename/issue-symbol TF-IDF/AST/graph respectively, among those four components; these counts do not measure relevance.
4. **Inspect actual composition.** Declare weights, threshold, strategy order and packing limits. A component union is not the hybrid. Use incremental/leave-one-strategy-out cases to explain supported gains, displaced evidence, noise and redundancy rather than assuming combination helps.
5. **Record costs and limitations.** Separate indexing/query/packing/manual effort, source bytes and actual model tokens if a downstream model is studied. A localizer-only case does not require adding planning calls or obtaining a model.
6. **Bound claims to the evidence.** Include unfavorable and ambiguous cases across repositories; report candidate exclusions and missing information without silently excusing avoidable misses. Broader accuracy/effectiveness claims need a separately qualified design. KB acceptance and repair comparisons are not P1 completion gates.

The scientific goal is to explain the architecture and substantiate strategy contributions and limitations, not to tune until a preferred strategy wins. No new retrieval/model run is authorized merely by this documentation change. See [P1's draft](../../docs/papers/p01-localization-planning/main.tex) and [the publication plan](../../docs/papers/publication-plan.md).

## Tooling verification

On 2026-11-21, 32 focused tests passed, with scoped pilot-module coverage above the repository's 80% gate and Ruff checks passing. Tests cover exact-base isolation from dirty/untracked sources, snapshot caps, UTF-8 byte boundaries, configuration restrictions, explicit timeouts, deterministic strategy repeats, persistence of failure records, and exact saved-artifact fingerprints. No full campaign or model-generation tests were executed.

```powershell
.\.venv\Scripts\python.exe -m pytest --no-cov -q `
  .\tests\unit\test_p1_retrieval_pilot.py `
  .\tests\unit\test_localizer_ranking.py
```
