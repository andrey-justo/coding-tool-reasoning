# Python Code Reasoning Tools

[![CI](https://github.com/andrey-justo/coding-tool-reasoning/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/andrey-justo/coding-tool-reasoning/actions/workflows/ci.yml)
[![CD](https://github.com/andrey-justo/coding-tool-reasoning/actions/workflows/cd.yml/badge.svg?branch=master)](https://github.com/andrey-justo/coding-tool-reasoning/actions/workflows/cd.yml)

## Setting up the Environment

The project includes setup scripts for both PowerShell (Windows) and bash (Unix-like systems) environments.

### Windows (PowerShell)
```pwsh
.\setup\setup.ps1
```

To activate the environment later:
```pwsh
.venv\Scripts\Activate.ps1
```

### Unix-like Systems (bash)
```bash
# Make scripts executable (one-time)
chmod +x ./setup/*.sh

# Run setup
./setup/setup.sh
```

To activate the environment later:
```bash
source .venv/bin/activate
```

To deactivate the environment (both PowerShell and bash):
```shell
deactivate
```

Both setup scripts will:
- Create a virtual environment in `.venv`
- Activate the environment
- Upgrade pip
- Install all dependencies from `requirements.txt`

## Install PyTorch

### CUDA
```shell
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu126
```

### CPU
```shell
pip install torch torchvision
```

## Copilot SDK provider

The `CopilotSDK` provider uses the Copilot runtime's authenticated account,
independently of Git push credentials. It does not need an Azure API key or
reuse the VS Code chat connection. Install dependencies with `poetry install`,
then authenticate Copilot CLI with `copilot login` if necessary. The SDK can
download its pinned runtime automatically; `COPILOT_CLI_PATH` can select an
existing compatible runtime instead.

Discover models authorized for the account:

```powershell
poetry run python -m src.main copilot-models
```

The configured alias `copilot-gpt-5.3-codex` selects the SDK model
`gpt-5.3-codex`; Azure's existing `gpt-5.3-codex` entry remains unchanged.
Additional entries in `available_models.yaml` can use `provider: CopilotSDK`,
`model_name` (the experiment alias), `sdk_model` (a discovered model ID), and
`timeout` in seconds. Model discovery is not a guarantee of remaining quota.

Copilot requests share one runtime and background event loop per process, avoiding
repeated CLI startup. Each request still uses a fresh text-only session with tools, repository instruction
discovery, hooks, and skills disabled. SDK sessions run in a temporary directory
and cannot approve tool permissions. Only completed root final-answer messages
are returned; commentary and subagent messages are not generation results.
An empty completion is retried once in a fresh session, with an explicit warning
and one shared request timeout. A second empty completion remains an error.
The session system message requests direct text output rather than agent actions.
Temperature, seed, and other generation
keyword arguments are not supported by this adapter and produce an explicit
warning; do not interpret these runs as temperature/seed-controlled or directly
equivalent to Azure runs.

`execution.max_generation_concurrency` in `swe_mcp_config.yaml` controls bounded
parallel generation and build-repair chunks (1-8, schema default 1). This checkout
sets it to 3. Only chunks within the same file are parallelized;
results are assembled in their original order, and existing syntax checks,
fallback reporting, and repair budgets are retained. The Copilot provider supports
parallel sessions; other providers remain serial. Set the value to 1 for serial
execution or to avoid concurrent quota pressure.

Runtime logs include request IDs and elapsed times, generated file/chunk progress,
repair round numbers, and verification status. CLI shutdown closes the shared
runtime; applications embedding the client should call `CopilotSDKClient.shutdown()`
when finished (also registered for normal process exit).

Dependencies resolve from public PyPI so local development and CI do not require
access to an environment-specific package mirror. Keep any local mirror
configuration and credentials out of committed dependency files.

`DEFAULT_MODEL` and API credentials can be inherited from the process environment;
a repository `.env` file is optional and does not override inherited values.
CLI diagnostics go to stderr with a timezone-qualified timestamp, severity,
logger name, and source file/line. Generation and syntax-repair failures also
include exception tracebacks, including failures in individual code chunks.

### Evidence-grounded issue planning and NFR discovery

`src.service.intent_planner.IntentPlanner` is the canonical planner for both
legacy non-issue requests and evidence-grounded issue planning. The deprecated
`src.business_logic.intent_planner` module re-exports the same class for import
compatibility; new callers should use the service module.

Issue experiments discover relevant NFRs from the issue's behavioral evidence;
they do not require NFR labels in the issue or a preset list in the run input.
Pilot 2 no longer supplies an NFR focus. The first planning request extracts an
attributed summary, requirements, acceptance checks, conflicts and relevant
canonical NFR IDs from the existing KB taxonomy. Unknown citations or NFR IDs
block generation rather than substituting default NFRs.

The existing NFR relationship expansion and KB endorsement/RAG remain in place.
A second request combines that knowledge with baseline declarations to assign
requirements to existing symbols or explicitly owned new declarations, including
baseline ranges, dependencies and validation checks. Both planning results are
reused across generation files/chunks. Citation checks establish provenance, not
proof that a model's interpretation is correct; compilation and tests still matter.
An implementation plan gets at most one autonomous corrective request. After
validation/review feedback, the planner retrieves additional relevant excerpts
from the supplied pinned source pool within the same 24,000-character budget.
NFR discovery is not rerun. `planning.semantic_review_policy` defaults to
`advisory`: a remaining negative semantic review is recorded and passed to
generation as a warning, not an approval requirement. Set it to `strict` to
retain the earlier blocking review behavior. Invalid structured output, unknown
targets, invalid ranges, missing requirements and invalid dependencies still
block after the correction; build/test failures still reject the final result.

Verification preserves source encoding/BOM and CRLF/LF conventions, validates
baseline source before planning/generation, and checks generated text before
writing it. Confirmed coverage-threshold-only failures are recorded as warnings,
with their nonzero exit code and measured coverage retained; genuine test
failures remain failures. Quality verdicts and failed verification do not suppress
independent final metrics. A failed structural instrument is reported as
unavailable, never as zero violations.

Java Maven projects (`pom.xml`) use a Java verification strategy that runs
`test-compile` followed by `test`, checks Surefire XML counts, rejects empty
test runs, and archives original XML with SHA-256 hashes before combining it
for the verification gate. Configure local `JAVA_HOME`/`MAVEN_HOME`, or use
`verification.language_overrides.java` to pass explicit `--java-home` and
`--maven-home` arguments to `src/service/code_sanitization/maven_verification.py`.
Its test phase accepts `--test-java-home` to run Surefire on a newer JDK without
changing the build JDK; arguments after `--` are passed to Maven. Only standard
`target/surefire-reports/TEST-*.xml` reports are collected. Gradle and Maven
wrapper-only installations require separate qualification. Java verification
support does not qualify Java structural metrics or M-1.

`verification.build_recovery_policy` supports `disabled`, `known`, and
`bounded_llm` (default). Infrastructure failures can try verified repository
build/SDK wrappers, then at most two model investigation decisions with bounded
document reads and allowlisted command IDs. Original compiler errors do not
trigger environment recovery, and neither warning suppression nor arbitrary
model-provided shell commands are permitted. See the
[reliability and isolated-environment protocol](docs/experiments/controlled-experiment-protocol.md#post-diagnostic-reliability-improvements)
for limits, VM-only provisioning, and additional repository candidates.

Runtime configuration uses `SweMcpConfig.load(repo_root, config_path=runtime_file)`
for an explicit file. The keyword takes precedence over `SWE_MCP_CONFIG_PATH`,
which takes precedence over the repository's `swe_mcp_config.yaml`. Never pass a
YAML filename as `repo_root`: that raises an error instead of using defaults.
Missing explicit files and invalid configuration propagate as errors, including
through verification. Only an absent repository-local configuration uses defaults.

Discussion collection paginates up to `--max-issue-comments` (default 200), then
selects bounded relevant evidence, including useful later comments. Attribution,
complete selected fenced code blocks, omissions and a fingerprint are retained.
The selected body budget is `--max-issue-evidence-chars` (default 20000).
`--issue-context-cutoff` optionally excludes later or undated comments; it must
include a timezone. An issue body edited after the cutoff is rejected because
the current API response cannot reconstruct its historical contents. Without a
cutoff, reports explicitly warn that discussion may include post-fix information.
Reference implementation source/diffs are not supplied to this planner.

Grounded plans check symbol ownership and existing-symbol creation in semantic
review. Its concerns are advisory by default. Ungrounded targets, duplicate step
IDs, invalid ranges, missing requirements and cyclic dependencies are hard errors.
Source hashes reject stale baseline inputs. Unassigned files are preserved
without a model request; chunked generation requests only assigned chunks, and
new declarations have one insertion anchor. Dependencies express shared planning
contracts and are validated, but generation does not execute or verify each plan
step separately. JSON and Markdown reports retain the discovery evidence and plan.
NFR focus is always inferred from request evidence and the existing KB taxonomy,
including plain-text planning requests without an issue. There is no configured
or hard-coded default NFR list. Nonempty `--nfr-focus` / MCP `nfr_focus` inputs
are rejected. The planning YAML section rejects unsupported fields, including
preset NFR lists. Remove these inputs rather than replacing them with another preset. Failed inference
blocks planning; it does not silently select Maintainability or Readability.

### Objective structural effectiveness (M-1)

The issue runner can collect and compare pre-registered structural evidence with
`--structural-analysis-config C:\path\to\block.json`. M-1 first maps each
severity-weighted SOLID/design, architecture and smell/duplication density to
`density / (density + reference_scale)`, then combines the bounded components
with reference weights 0.50/0.30/0.20. Components and the primary defect score are
in **[0,1]**; lower scores mean fewer structural defects. Raw counts, densities
and the old density composite remain available as diagnostics.

Component weights are configurable via `protocol.weights` in the structural
analysis JSON. Omit it for **solid=0.50, arch=0.30, smell=0.20**, or supply a
nonnegative set summing to one, such as
`{"solid": 0.60, "arch": 0.25, "smell": 0.15}`.
Effective weights are retained in report provenance and the protocol hash;
changes must be pre-registered before confirmatory runs.

The `m1-bounded-v2` protocol requires explicit positive, finite, pre-registered
component scales in `normalization.kloc`, `normalization.unweighted_severity`
and `normalization.per_file`. There are **no production scale defaults**:
calibrate on pilot data, freeze before confirmatory runs and use identical
scales before/after. Sensitivity scales use their corresponding counting units.
Only component densities are normalized; individual rules are still aggregated
within their mapped component. Relative improvement deltas can remain negative
and below -1; only component/defect scores are bounded.

This intentionally versions the earlier density-only definition. Old protocols
need explicit scales and a new registration before recomputation; historical
reports are retained and labelled as legacy, not silently rescaled.

Analyzer discovery is read-only:

```powershell
python -m src.evaluation.structural_analysis --discover-repo C:\path\to\subject
```

All collectors are explicitly configurable: normalized reports, live Ruff,
Roslyn/SARIF builds, and optional completed SonarQube scans. Discovery does not
invent a rule mapping or authorize execution. Missing/incomparable evidence is
never treated as a clean score. JSON/CSV/Markdown retain objective results and
provenance separately from LLM judgment and build/test gates.

See [the M-1 specification](docs/requirements/metrics.md) for formulas, schemas,
collector requirements and the evidence-only CLI usable as a CI regression gate.
Production rule mappings still need pre-registration; test fixtures are synthetic.

#### Required measurement and metrics-only replay

For an explicitly exploratory batch without a qualified M-1 configuration,
`--measurement-mode capture` pins the baseline and saves hashed before/final
sources for later replay. Existing proxy metrics are still calculated; omitted
M-1 remains explicitly `not-run`. Capture mode does not imply M-1 qualification
or fail solely because M-1 is unavailable.

Use `--measurement-mode required` with the issue experiment runner to require
an explicit `--structural-analysis-config` before GitHub retrieval or inference.
The runner pins the baseline commit, attempts before/after M-1 collection
independently of build/test and model verdicts, and retains successful snapshot
reports even when the other snapshot fails. Unknown baseline provenance or
incomparable evidence makes the comparison unavailable, never zero defects.
JSON retains hashed before/final source text in `measurement_snapshot`, including
the final repair state rather than the initial model output. Reports grow
accordingly and should be handled as source-bearing research artifacts.

```powershell
python -m src.experiments.issue_mcp_experiment --issue-url https://github.com/owner/repo/issues/123 --repo-path C:\study\subject --base-ref BASE_COMMIT --measurement-mode required --structural-analysis-config C:\study\structural.json --skip-semantic-similarity
```

Replace `BASE_COMMIT` and the paths with qualified study inputs. Required mode
exits **2 after saving reports** if M-1 is unavailable, rather than reporting
successful required collection. An M-1 regression by itself does not cause this
exit code. Standard mode remains the default for direct runs; configured
maintenance campaigns now request required mode. No analyzer, rule mapping or
normalization scale is installed or invented automatically. A run that never
produces a candidate cannot supply an after measurement.

Replay collection on saved sources without GitHub retrieval, code generation,
or changing the original experiment report:

```powershell
python -m src.experiments.metric_replay --report C:\study\report.json --structural-analysis-config C:\study\structural.json --repo-path C:\study\subject --output C:\study\remeasured.json
```

The configured analyzers can still execute builds or access a configured
SonarQube server. Replay is not an environment-provisioning command.
It checks source hashes, pinned baseline contents and measurement scope.
For a legacy report without a final snapshot, supply `--snapshot` with an
independently recovered `MeasurementSnapshot` JSON (schema in
`src/models/structural_metrics.py`). Do not substitute stale initial apply output
or a historical PR for the final candidate. Missing snapshots produce an
explicit unavailable result and exit 2. Existing output files are never
overwritten. A retrospective protocol must be labelled retrospective, not
backdated as preregistered or held-out validation.

The existing complexity scores are lightweight static heuristics and the
readability score is a proxy; neither substitutes for qualified M-1 evidence.
`--skip-semantic-similarity` avoids the unrelated CodeBERT model download.

### Language-neutral dependency metric prototype

The dependency prototype compares frozen graphs of **functions/methods, files,
or modules**; it does not require classes or object-oriented code. Its typed
input contract is in `src/models/dependency_metrics.py`.

```powershell
python -m src.experiments.dependency_metrics --input GRAPH_PAIR.json --output NEW_COMPARISON.json
```

`GRAPH_PAIR.json` contains `before`, `after`, and an optional `boundary_policy`.
Each graph records its source inventory/hashes, analyzed files, stable unit
identities, directed dependencies, granularity, source role, measurement extent,
collector configuration and coverage. An edge means **source depends on target**.
The CLI refuses existing output files and surfaces invalid or incomparable inputs.

The output is a before/after vector, **not an overall M-1 score**:

- Absolute transitive change exposure, per-unit exposure and distinct dependencies.
- Cross-module dependencies and module cycles.
- Disconnected groups within modules, using supplied dependency/shared-resource
  evidence. This is structural connectedness, not semantic responsibility cohesion.
- Optional boundary violations and introduced/resolved violations, only against
  independently specified directed allowed-dependency rules.

Report absolute exposure alongside its fraction: adding isolated units can lower
the fraction without reducing existing exposure. Retained, added and removed units
are separate; removed units do not receive fabricated zero after-values. Complete
graphs require complete analyzed inventories and no unresolved gaps. Incomplete
graphs produce unavailable measurements with reasons, not successful partial
scores. Comparable inputs must use the same collector/context, identity/module
definitions and scope. Unchanged source hashes cannot produce changed LOC; an
identical complete source inventory cannot produce different graph evidence.

C functions and shared globals, and OO methods and shared fields, are representable
and covered by explicit graph fixtures. **Compiler-resolved callable/file adapters
are implemented for C# and Java; no automatic C collector is implemented.**
The C# adapter uses Roslyn, with MSBuildWorkspace support for actual project
references, linked sources, generated documents and compiler settings. The Java
adapter uses javac/Trees with supplied native build contexts. Both collect
statically resolved source-symbol references and observed shared-field users,
not runtime may-call targets. Adapters must supply provenanced evidence and
disclose unresolved dynamic/function-pointer targets as gaps; runtime reflective
dispatch is outside this static scope. `shared_resources: null` means missing resource evidence;
`[]` means supplied evidence found none. Module-only graphs cannot measure
within-module connectedness. Without a boundary policy, violations remain
unavailable; an explicit empty allowed list instead forbids cross-module links.

The [corpus prototype findings](out/studies/p2-language-neutral-m1-r3-20261206/findings.md)
cover declared production project/module graphs for 31 AI and 24 available human
comparisons, with seven human slots unavailable. Their unchanged module-level
deltas show this coarse view's lack of responsiveness in these cases, **not
maintainability preservation**.

The [compiler-resolved corpus findings](out/studies/p2-semantic-dependencies-corpus31-20261207/findings.md)
and [matched callable/file indicators](out/studies/p2-semantic-dependencies-corpus31-20261207/matched-comparisons.csv)
retain all 31 AI slots and 31 matched human slots at both granularities, including
explicit unavailable references and compiler gaps. Consult the saved coverage
and validation rather than treating every retained row as a complete measurement.
The validated package contains 124 comparisons, 1,240 indicator rows and 620
matched rows. Each granularity has 22 complete AI comparisons and 21 complete
human comparisons; 15 execution slots have complete measurements on both sides.
Nine AI and three human comparisons retain compiler gaps, and seven human
references are unavailable. Repeated human references are not independent fixes.
C# snapshots are materialized in separate copied workspaces before Compile-item
evaluation, including added/removed files; auxiliary/generated documents are not
replaced with stale source snapshots. The collector pins SDK 11.0.100 and restores
copied package assets with automatic pruning disabled, preserving requested
dependencies. Original repositories and recorded verification statuses are not
changed. Source-generator projects use their own selected target frameworks,
and workspace options retain the SDK's normal compiler-warning defaults.
Changed generator implementations are rebuilt in isolated copies before after
graphs are recollected; producer-build and generated-consumer compiler failures
remain explicit unavailable measurements, not stale-baseline successes.
Compile/reference/generated-source evidence and hashes are retained; the
comparison layer records any obsolete preparation gaps retired using actual
bound compiler references, without deleting the original evidence.
Construct calibration remains separate from instrument implementation; no
official M-1 mapping, weights or RQ changed.

### Offline evidence dashboard and grouped findings

Generate a configurable dashboard from one or more folders of saved experiments:

```powershell
python -m src.experiments.evidence_dashboard --experiments-dir reports out\studies --output-dir out\dashboards\my-study --grouping out\studies\sonnet-legacy-java5-log-recovery-20261201\analysis\grouping.json
```

Or reproduce the existing frozen M-1 representation:

```powershell
python -m src.experiments.evidence_dashboard --experiments-dir out\studies\p2-m1-representation-20261201 --output-dir out\dashboards\my-matrix
```

Open the generated `dashboard.html` in a browser. Its prebuilt React components
work offline with a dark theme and **Overview**, **Findings** and **Experiments**
tabs. Append `#findings` to open the interactive review workspace directly.
Language/verification cohort filters apply across tabs; Findings adds indicator,
grouping and issue-weighting controls, clickable chart/table drill-downs,
sortable report details, filtered CSV exports and native before/after review.
Native details follow the report drill-down. Chart exports preserve their
current selection. `findings.md` is supplementary, not the primary findings UI.
`findings.json` and `groups.csv` provide the corresponding evidence summary.
`evidence.json` and `manifest.json` retain normalized records and SHA-256 provenance.

- `--input-format auto` selects `matrix.json` directly inside a single input
  folder when present; otherwise it recursively recognizes full reports by
  their `metrics.original`/`metrics.modified` schema. Use `reports` or `matrix`
  to override. Multiple input folders are supported in report mode.
- Exact byte-identical report copies are excluded; repeated runs of an issue
  are not independent candidates. Issue-balanced fractions average within-issue
  direction fractions, including missing values; they are descriptive only.
- `--grouping` imports existing task/growth classifications by report hash.
  Without classification evidence, task intent remains unknown. Comparable
  captured snapshots can supply net **text-line** growth, not production SLOC
  or churn. No repository-size or issue-clarity cut points are invented.
- A frozen matrix may mark recovered final target overlays as
  `archived_final_overlay_hash_validated` after checking complete target coverage,
  pinned baseline originals and saved per-file diffs. These count as retained
  source pairs, not new executions, strict passes or independently qualified
  quality evidence. Keep archive hashes and reconstruction limitations with the
  measurement evidence; the dashboard does not perform archival recovery itself.
- `--native-pilot` optionally imports the existing raw-count pilot JSON for
  matching execution IDs/issues. A `java-pmd-pilot\pilot.json` beside a matrix
  is discovered automatically. Incomplete native pairs remain unavailable.
  Pilots may declare `source_role` and `measurement_extent`; declared measurements
  appear only in matching source/extent views. Omitted metadata preserves legacy
  behavior. Set `measurement_kind` to `operational_burden_counts` for native-derived
  excess/clone-token burdens rather than native rule occurrences; vector directions
  are not maintainability verdicts or M-1 scores.
- `--collector-diagnostics` optionally adds the existing unchanged-source,
  file-order diagnostic JSON, matched by report hash.
- Missing values are not zero. Proxy directions are not M-1 scores. Recorded
  bounded M-1 comparisons are read from their original typed report evidence;
  the legacy unscored matrix format is not used to invent scored comparisons.
- **Buse-Weimer (trained model)** reads the authentic `buse_weimer` scores
  separately from **Readability proxy** (`buse_weimer_proxy`); neither substitutes
  for a missing value in the other indicator. C# transfer of the Java-trained
  model remains exploratory. Failed reports can retain descriptive metrics,
  but unfinished checkpoints are not completed reports or strict-pass evidence.
- The output directory must be new and outside all input folders. Malformed
  JSON/recognized reports fail explicitly rather than quietly disappearing.
  No GitHub requests, model calls, analyzer runs or source changes are performed.


For a latest-status view of a frozen corpus, consolidate its numbered slots
before rendering. Supply supervisor summaries explicitly in oldest-to-newest
order:

```powershell
python -m src.experiments.corpus_status --frozen-matrix FROZEN_MATRIX --attempt-summaries OLDEST_SUMMARY NEWEST_SUMMARY --metric-replays REPLAY_JSON --output-dir NEW_EVIDENCE
python -m src.experiments.evidence_dashboard --experiments-dir NEW_EVIDENCE --output-dir NEW_DASHBOARD
```

Each slot retains its latest completed report, or its frozen historical report
when no newer completion exists. Latest attempt status, metric origin, report
path and optional source-pair-validated metric replay remain separate. An
unfinished rerun never inherits an older report's strict pass. Use the dashboard's
**Metric source** cohort filter to distinguish latest-attempt, prior-completed
and historical reports; incompatible metric protocols remain distinct.

#### Dashboard frontend development

The generated HTML embeds the React runtime, styles and evidence: no CDN,
server or Node process is needed to open it. Prebuilt assets and their source
fingerprints live in [dashboard_ui](src/report/dashboard_ui). The CLI fails
explicitly when those assets are missing or stale, rather than silently showing
an older frontend. Third-party license notices accompany each dashboard.

After changing frontend sources, use Node 22.18+ and rebuild:

```powershell
# Restore only when dependencies are missing or package manifests changed.
npm ci --prefix src\report\dashboard_ui --no-audit --no-fund
npm run build --prefix src\report\dashboard_ui
npm test --prefix src\report\dashboard_ui
python -m pytest -o addopts= tests\unit\test_evidence_dashboard.py -q --no-cov
```

Frontend files use LF line endings so the recorded build hashes remain valid
across Windows and Unix Git checkouts.
The build type-checks TypeScript and creates the self-contained production
bundle. Commit its regenerated assets with frontend source changes so dashboard
generation remains Python-only. Existing output folders remain immutable;
generate a new dashboard to use the rebuilt UI.

#### Reusable dashboard skill

The repository-scoped [experiment-dashboard skill](.github/skills/experiment-dashboard/SKILL.md)
guides future Copilot conversations through selecting report/matrix inputs,
generating a new dashboard, opening the Findings tab, filtering and drilling
into evidence, exporting charts and validating results. For example:
“Use experiment-dashboard to review the latest saved experiments.”
It does not authorize rerunning experiments, model inference or analyzers.

### Human-reference metric comparison

#### Corrected source metrics (new measurements only)

Before a fresh comparison run, reconcile **each** report's original controls:

```powershell
python -m src.experiments.reconcile_rerun --matrix out\studies\p2-m1-representation-20261201\matrix.json --output out\studies\NEW-archived-settings --readability-model-config out\tools\readability-bw\model-config.json
```

This preparation-only command verifies frozen report hashes, available archived
invocation/runtime fingerprints, repair settings and recorded supervisor limits.
It writes a JSON/CSV reconciliation and isolated candidate configurations without
model calls, repository changes or execution. Exit **2** means unresolved blockers,
not a completed executable cohort. Candidate configurations with blockers must
not be launched. Outputs cannot overwrite an existing reconciliation.

Missing runtime snapshots, obsolete repair strategies, configuration-schema
drift and unknown whole-run limits remain explicit blockers; current defaults
are not historical evidence. Elapsed duration is not a recorded timeout.
The same model/issue does not imply the same controls. In particular, keep the
archived per-command verification timeout distinct from the repair budget and
the whole-workflow timeout. Preserve archived semantic-similarity and review
settings rather than disabling them implicitly. Reconciled settings alone do
not prove historical source/template/provider equivalence or exact replication.

New experiments use `source-functions-v2`, not the historical heuristics:

- **Complexity:** Lizard 1.26.1 with its cognitive extension. Files are parsed
  separately; comments are syntax-masked, strings preserved, and per-function
  scores summed. Comment directives cannot suppress measurements. Record the
  per-function distribution: adding useful functions can increase the sum.
- **Readability:** the actual Buse-Weimer classifier, with comments inside
  outer callable snippets, plus a separately labeled comment-masked debug
  ablation. Scores are equal-weight snippet means, not a file-level model.
  Higher means the classifier predicts more readable, not proven maintenance
  quality. Its training domain is Java; C#/Python use is exploratory transfer.
  Leading comments outside callable spans are not included.
- Synthetic file banners never enter these measurements. Pass source files
  separately from prompt/report text. Invalid syntax is reported unavailable,
  not repaired or scored as zero.
- Neither readability variant enters M-1. Existing structural M-1 keeps its
  noncomment source-line policy and independent qualification requirements.
  Historical reports and the maintainer comparator's default legacy mode are unchanged.

Configure `--readability-model-config PATH` for the experiment runner or
metrics-only replay. JSON keys are `java`, `jar`, `jar_sha256`, and `source_url`;
paths may be relative to that JSON. Without a configured model, readability is
explicitly unavailable, never replaced with the old formula.

The [research tool archive](https://dibt-research.unimol.it/report/readability/files/readability.zip)
contains the BW scorer in `rsm.jar`. The required entry point is
`raykernel.apps.readability.eval.Main`; **`java -jar rsm.jar` runs a different
Scalabrino model**. Keep downloaded binaries outside source control, register
their SHA-256, and respect their distribution terms. The local verified cache
uses `out\tools\readability-bw\model-config.json`.

```powershell
python -m src.experiments.metric_replay --report REPORT.json --readability-model-config out\tools\readability-bw\model-config.json --output out\studies\NEW-replay.json
```

Replay requires genuine hashed before/final snapshots, checks the pinned
baseline and original scope, and refuses to overwrite output. Do not recover
missing AI final source from an initial proposal or substitute a maintainer fix.
The dashboard's historical readability-proxy field does not ingest authentic
BW scores as if they were the same instrument.

##### Production/test separation and whole-project replay

Pass `--source-scope-config PATH` to the experiment runner or metrics replay.
The JSON policy uses canonical Git-relative file paths or directory prefixes
(ending in `/`). The longest matching rule wins; no match is **unclassified**.
Rules are explicit: a product library called `Polly.Testing` or `Akka.TestKit`
must not be mistaken for a test suite merely because of its name.
A test-harness module can also contain `src/main/java` files that belong to
the test scope; register module-specific rules rather than trusting that suffix.

```json
{
  "policy_id": "library-source-roles-v1",
  "rules": {
    "src/Library/": "production",
    "src/Library.Testing/": "production",
    "src/Library.Tests/": "test",
    "benchmarks/": "auxiliary"
  }
}
```

With a policy, production is the primary view; test, auxiliary, unclassified
and all-source diagnostics remain separate. Existing top-level metrics are
retained as an all-source compatibility view, not silently redefined.
New `source_scopes` blocks retain the policy, fingerprint, per-file inventory,
classification completeness and independent group measurements. Unknown files
block classified production/test scores until the policy is completed. An empty
production scope is unavailable, **not zero maintainability burden**. A rejected
test/auxiliary file does not discard independently measurable production code.
Registered structural M-1 collection uses production files when a policy is
provided; it retains its separate qualification requirements and records that scope.
Without a policy, historical collection behavior remains unchanged.

Normal runs still measure complete **selected files**, not only diff lines.
Use the reusable offline command for the larger tracked-source context:

```powershell
python -m src.experiments.metric_replay --report REPORT.json --source-scope-config SCOPES.json --readability-model-config out\tools\readability-bw\model-config.json --whole-project --output out\studies\NEW-project-replay.json
```

Whole-project replay requires a policy covering the complete inventory. It reads
the pinned Git tree and overlays verified final snapshots without touching the
working tree, running builds/tests, retrieving GitHub data or generating code.
Without a saved final Git tree, that reconstruction is conditional on the
snapshots covering all final source edits; it does not independently establish
that no other candidate files changed. Verification outcomes remain as recorded.
It covers all tracked regular files in the snapshot's declared source languages
(`.java`, `.cs`, `.py`), including tracked generated files; it is **not** an exact
native Compile inventory. Other languages and untracked build outputs are not
silently claimed as measured. Supply `--after-commit COMMIT` for a saved final tree
when deletions or empty files need disambiguation; final source changes outside
the captured snapshot are rejected. C# syntax/framework/define context still
requires a suitable registered compiler profile; one profile is not automatically
native-equivalent for every project in a solution. Parser gaps remain unavailable.
Large projects can take substantially longer than selected-file replay.

Replay also accepts a scope policy without a BW model for complexity-only
diagnostics; readability stays explicitly unavailable. Collection failures are
retained per group, and partial aggregate replay exits 2 rather than claiming success.
For matched maintainer comparisons, pass the **same** `--source-scope-config`
and `--readability-model-config` to `src.experiments.human_reference`; its primary
comparison then uses production and preserves the other scoped measurements.

Generate the existing evidence dashboard from a folder of these replay outputs.
It validates parent report hashes and treats a replay as a measurement view, not
a new experiment. Keep selected-file and whole-project replays in separate input
folders/dashboards: pooled extent summaries are rejected. The interactive scope
selector, scope-specific growth groups, report CSV and production-primary static
summary preserve missingness; older mixed reports cannot fill scoped values.
No historical reports or existing dashboards are rewritten.

##### Compiler-compatible C# measurement

Tree-sitter rejection does not establish compiler-invalid C#. For modern syntax
or conditional modifiers, opt into the local
[Roslyn source adapter](tools/SourceMetricParser/Program.cs). It uses the pinned
.NET 10.0.404 SDK's compiler assemblies, with no NuGet package dependencies:

```powershell
Push-Location tools\SourceMetricParser
dotnet build -c Release --artifacts-path ..\..\out\tools\source-parser-build --output ..\..\out\tools\source-metric-parser
Pop-Location
python -m src.experiments.register_source_parser --assembly out\tools\source-metric-parser\SourceMetricParser.dll --project REPO\src\Library\Library.csproj --framework net10.0 --model-config out\tools\readability-bw\model-config.json --output out\studies\NEW-model-profile.json
```

Registration queries the selected project's language version and compilation
symbols without restoring packages. The new JSON retains the BW registration
and adds `csharp_parser` with adapter/compiler hashes, language, framework and
defines. Use it with `--readability-model-config`. The chosen profile applies
uniformly to that measurement scope; register separate profiles/comparisons
where project symbols or frameworks differ. It is not automatic multi-project
or multi-framework qualification.

Comments retain their byte positions. Compiler-disabled text/directives are
additionally masked for complexity, not rewritten in original BW snippets.
Parser diagnostics remain unavailable scores, never zero or a partial-file sum.
Record the instrument fingerprint and replay all retained eligible source pairs
under the same registered profile before pooling corrected results.

##### Configurable preflight, response contracts and saved repair

Existing command overrides remain authoritative. Configure baseline scope
without pretending unchanged files are generated replacements:

```yaml
structured_responses:
  allow_json_fence: true
  max_corrections: 1
verification:
  project_type: dotnet
  baseline_preflight: true
  build_recovery_policy: disabled
  selection_files:
    - src/Library.Tests/ExistingContractTests.cs
  build_timeout_seconds: 2400
  test_timeout_seconds: 2400
  coverage_failure_policy: fail
  # Optional shared cache of dependency failures only:
  preflight_cache_dir: out/preflight-cache
  preflight_failure_ttl_seconds: 300
  environment_revision: approved-feed-and-trust-profile-v1
```

`selection_files` seeds verification discovery for baseline, candidate and
reference. Candidate source paths are added, never hidden by that seed list;
it does not mean the entire solution was tested.
Include the required production/test/generator scope, and use existing
`language_overrides` for explicit commands or prerequisite stages. Supply an
approved NuGet config through `extra_build_args` with
`-p:RestoreConfigFile=ABSOLUTE_PATH`; never disable certificate validation.
Baseline preflight always disables AI build recovery and runs before planning.
Coverage defaults to the existing warning-only handling when every recorded
test passes; `coverage_failure_policy: fail` preserves a strict coverage gate
without changing thresholds, suppressing tests or hiding the passing test totals.
TRX directories/files are canonicalized before aggregation: Windows short/long
path aliases must not duplicate native test counters. Frozen reports with such
duplicates remain unchanged; reconcile their counts against preserved native
TRX evidence rather than treating doubled totals as additional tests.

```powershell
python -m src.experiments.verification_preflight --repo-path REPO --base-ref PINNED_SHA --runtime-config RUNTIME.yaml --output out\studies\NEW-preflight.json
python -m src.experiments.verification_plan --repo-path REPO --base-ref PINNED_SHA --runtime-config RUNTIME.yaml --output out\studies\NEW-plan.json
python -m src.experiments.repair_replay --report REPORT.json --source final_snapshot --max-attempts 0 --output out\studies\NEW-verification.json
```

For deterministic discovery without hand-written build/test commands:

```yaml
verification:
  project_type: dotnet
  discovery:
    root: .  # Optional nested repository directory; cannot escape the checkout.
    projects: [src/Library/Library.csproj]
    # Optional explicit envelope; otherwise discover related suites.
    test_projects: [tests/Contracts/Contracts.csproj]
    framework: net10.0  # Optional, explicit; never inferred from the newest SDK.
    configuration: Release
```

Project paths are relative to the discovery root; selection/source paths remain
relative to the Git checkout. .NET discovery follows literal transitive
`ProjectReference` edges, recognizes test SDK metadata, and uses nearby naming
only when reference evidence is absent. All selected suites run with distinct
TRX locations/prefixes under one shared test budget. Generator prerequisites
retain their own target framework. Multiple native result files are preserved
in `junit.paths`; the compatibility `path` is only the first artifact.
Each gate records its discovery evidence, commands and working directory.
Without source/project anchors, .NET baseline discovery selects the complete
test-project inventory rather than an arbitrary first suite or the whole
solution's unrelated benchmark/tooling projects. Pin an explicit envelope when
that inventory is too broad. Ambiguous polyglot roots require a strategy/root
or source selection; a directory named `tests` alone is not Python evidence.
Explicit command overrides still replace discovery, including the complete
test-command list. Root selection also supports nested Python/Maven projects.

The plan CLI inspects an isolated pinned worktree and does not execute build or
test commands. It exports portable `{repo_path}` placeholders and any generated
traversal project; `resolved` is not a passing baseline or environment check.
Conditional/imported MSBuild properties are not fully evaluated: pin explicit
projects/commands when static metadata is insufficient. SDK/toolchain changes,
arbitrary CI script execution, Gradle support and test/coverage relaxation are
not automatic fallbacks.

The preflight cache retains only dependency failures, expires by TTL, and keys
the baseline, effective profile, external restore config, SDK and relevant
environment. Change `environment_revision` or disable caching to recheck after
trust/network changes. Cache hits are explicitly shared blocks, not independent
verification runs. Successful baselines and source/test failures are not cached.

Response normalization accepts at most one whole-response JSON fence; it never
extracts JSON from prose/XML or invents required action arguments. Strict JSON
is available with `allow_json_fence: false`. Grounding/semantic review remains
separate from bounded schema corrections. Repair forwards remaining time to
decision/review requests, RPC waits and verification's total budget.

Experiment runs retain atomic workflow/repair checkpoints beside the requested
JSON report, including provisional snapshots on a later failure. Only an
explicitly selected, verified snapshot is accepted. The replay CLI defaults to
hash-verified final sources and verification-only; enabling repair requires
`--max-attempts N`, and produces a new treatment. The Python replay API retains
its legacy `initial_apply` default for compatibility; select `final_snapshot`
explicitly for new research.

Atomic publication retries transient Windows access/sharing locks with bounded
backoff. If a lock persists, execution fails explicitly, the previous checkpoint
stays intact, and the complete fsynced payload is retained in the logged
`.pending.json` file; it is not an accepted or successfully published checkpoint.

Dependency-install note: this environment could not complete normal PyPI TLS
downloads/resolution. The Lizard/Pathspec wheel URLs are pinned to mirror
artifacts whose SHA-256 values were checked against official PyPI metadata;
the narrow lock update used Poetry's locker APIs, and `poetry check --lock`
validated the resulting manifest/lock pair.

Use the [human-reference helper](src/experiments/human_reference.py) to compare a
historical maintainer fix against a saved AI report:

```powershell
python -m src.experiments.human_reference --report reports\pilot2_akka_8349_20261026T204534Z.json --strip-source-whitespace --output out\studies\my-human-reference.json
```

For captured final AI sources, opt into corrected metrics instead:

```powershell
python -m src.experiments.human_reference --report REPORT.json --human-ref FIX_SHA --human-base FIX_PARENT_SHA --require-full-patch --readability-model-config out\tools\readability-bw\model-config.json --output out\studies\NEW-source-reference.json
```

This mode remeasures the baseline, AI candidate and replayed maintainer fix
using identical per-file Lizard and authentic BW instruments. It requires
hash-verified final AI sources, does not read archived proxy scores, and rejects
legacy whitespace stripping. The result retains a hashed maintainer-source
snapshot for independent replay. Build/test validation is still separate:
neither a measured patch nor a merged PR is independent quality ground truth.
BW transfer outside Java and its comment-masked ablation remain exploratory.
`--require-full-patch` first checks the entire fix, including non-code inputs,
against an isolated pinned baseline. Missing prerequisites remain ineligible;
no fuzzy application, PR-head substitution, or baseline verification is passed
off as fix verification. `preflight_reference` exposes the same model-free
eligibility check before generation when no AI report exists yet.

- Experiment SDK logs include machine-readable `Copilot usage` events with
  request/attempt identifiers, reported model, tokens and SDK-reported cost when
  supplied. Missing usage is unavailable, not zero; SDK cost is not labelled
  currency. Request lifecycle logs retain timing and prompt/response character
  counts without logging prompt content.

- The helper uses a recorded linked PR head, or an explicit local
  `--human-ref COMMIT` with an optional `--reference-url URL`. It never treats
  `HEAD` or a baseline-only report as a discovered human fix.
- By default, the human patch is the commit versus its sole parent. Supply
  `--human-base COMMIT` explicitly for a merge or a multi-commit fix range.
  Verify that the chosen range represents the intended issue fix.
- It replays that exact patch, restricted to the AI report's target files,
  onto the **same pinned experiment baseline** in a temporary directory.
  This excludes unrelated intervening commits. Context conflicts, source/hash
  mismatches and nonreproducible baseline metrics fail explicitly; no
  checkout, conflict repair, network request or model generation is run.
- In default legacy mode, both candidates use the original file order and synthetic file markers.
  `--strip-source-whitespace` is an explicit compatibility option for older
  reports whose Git reader used `.strip()`; omit it for preserved-source
  reports. There is no automatic collector-version fallback.
- JSON records source/collector hashes, AI versus human deltas, numerical
  direction agreement, outside-scope human changes, and separate per-file
  diagnostics without file markers or cross-file nesting state. Missing AI
  snapshots stay unavailable; archived AI scores are not called remeasured.
  Missing files remain distinct from observed empty files in the diagnostics.
- A new output file is required. Repository worktrees and historical inputs
  are unchanged. Git's process-local newline settings prevent host
  `core.autocrlf` preferences from rewriting replayed source bytes.

These are **heuristic reference comparisons, not quality ground truth**.
The readability formula is not the trained Buse-Weimer model; lexical
complexity counts can react to strings/comments, and synthetic markers affect
the legacy readability calculation. The helper deliberately retains those
artifacts for historical comparability. Per-file diagnostics are still
heuristics, not validated replacement metrics.

Independently verify the reference's authorship, issue resolution and scope,
then verify functional equivalence and use blinded independent quality review
before assigning ground-truth quality labels. Human verification is recorded
as not run, separately from the AI gate. Repeated scopes of one fix are not
independent human observations; no M-1 qualification follows from this helper.

### Configured study campaigns

[The campaign manifest](experiments/campaign.yaml) defines all four studies.
[The existing execution CSV](data/subjects/experiment_runs.csv) now has an
`experiment_config` column: both baseline/supervised rows for an issue reference
the same YAML in [experiments/configured](experiments/configured). These 20 task
files hold the issue/subject anchors and the prerequisites still awaiting
qualification; shared models, budgets and comparisons stay in the campaign.
References resolve relative to the manifest's `config_root` (the repository root
in the supplied configuration), not the shell's working directory.

The [strictness execution folder](experiments/strictness) contains **90 generated
execution YAMLs**: one low, medium and high configuration for each of the 30 task
slots. Its [90-row CSV index](experiments/strictness/executions.csv) points to a
different YAML in every `experiment_config` row. Unlike the shared task YAMLs,
these select a specific study, block, condition and strictness, and record the
effective runtime hash and current blockers. Campaign/task references in these
execution YAMLs are relative to the YAML file; CSV references are relative to
that CSV. References accept Windows or POSIX separators and are normalized to
forward slashes when loaded or generated, so existing definitions remain portable
without changing execution identity. The original 40-row baseline/supervised
proposal CSV remains unchanged.

Names are task-first and readable, for example
`set01-task01-S001-issue131001-low.yaml` and
`set03-task01-unassigned-low.yaml`. A task's three conditions sort together.
Repetition/wording suffixes appear only when that study needs them; stable job
IDs inside the YAML, not filenames, define execution identity.

Regenerate these execution files after qualifying shared inputs; do not edit
generated condition values or blocker snapshots independently:

```powershell
python -m src.main study materialize --config experiments\campaign.yaml --study strictness --output experiments\strictness
```

This only writes configurations and their index; it does not initialize a ledger
or execute experiments. Unassigned slots have null subject/task references and
remain blocked rather than inventing ten more subjects. After initializing a
new frozen ledger, `study run` also accepts `--execution-config` to select exactly
one of these YAMLs; stale/mismatching and blocked configurations are rejected.

| Study | Task blocks | Executions | Pair records |
|---|---:|---:|---:|
| Effectiveness | 30 | 60 | 30 |
| Strictness: low/medium/high | 30 | 90 | 60 |
| Robustness: 10 wording variants | 30 | 600 | 300 |
| Legacy effectiveness | 30 | 60 | 30 |
| Total | | **810** | **420** |

Strictness reuses each medium execution for both comparisons: 30 pairs per
comparison, not 60 independent tasks. Robustness variants and repeated issues
from the same repository are not independent subjects.

Prepare and inspect a frozen ledger **without executing experiments**:

```powershell
python -m src.main study plan --config experiments\campaign.yaml --export out\studies\exploratory-v1\exports
python -m src.main study status --ledger out\studies\exploratory-v1\ledger.sqlite
```

`study run` prints progress to stderr and atomically refreshes `progress.json`
under the campaign artifact root at task transitions and about every ten seconds.
The final JSON stdout and `study status` include a `progress` object and
`progress_path`. It reports processed/total, completed, failed, blocked, current
task/stage, elapsed seconds, remaining tasks, and an estimated remaining duration.
Blocked tasks count as processed, not completed executions. ETA uses measured
completed-execution durations and configured parallel slots; it excludes future
retries and assumes comparable tasks without repository contention. It is
unavailable before timing samples exist or when an active execution exceeds
the observed mean. A paused queue has no predicted completion timestamp.
For `--max-trials`, progress describes the whole campaign queue, not just that
dispatch's limit. Progress is execution accounting, not patch correctness.

Watch a progress snapshot or an aggregate diagnostic summary every five minutes:

```powershell
python -m src.experiments.execution_watch --source out\studies\sonnet-grounded-full10-20261130\summary.json --interval-minutes 5 --report out\studies\sonnet-grounded-full10-20261130\watch-report.md
```

Set `--interval-minutes` to any finite positive number; `--once` prints a single
report. Reports include counts, changes since the previous report, the current
task/stage, elapsed time, ETA and its basis, and stale-heartbeat warnings.
Aggregate summaries additionally provide per-task generated build/test gates,
model judgements, recorded SDK counts, blockers and errors when available.
The optional Markdown file contains the latest report; stdout retains periodic
reports. The watcher exits after observing completion at a scheduled snapshot.
It never retries, stops, or modifies experiment execution. Windows reads request
delete sharing and close snapshots before parsing to minimize publisher contention.

The supplied campaign is **exploratory and entirely blocked**, not ready to run.
It imports 20 proposed main tasks and six legacy tasks; the remaining slots are
unassigned. Local repositories, pinned commits, approved AI use, pre-registered
M-1 configurations and robustness wording still need qualification. The subject
registry also has 53 malformed rows, reported rather than silently repaired.
The prompt-only baseline worker is not implemented; matched blocks remain
blocked by default. Copilot seed/temperature controls are explicitly unsupported.

Only after qualifying inputs and creating a new frozen plan, execution is an
explicit, bounded action:

```powershell
python -m src.main study run --ledger out\studies\exploratory-v1\ledger.sqlite --max-trials 1
```

The scheduler serializes trials sharing a Git repository, limits concurrency,
and preserves each attempt and report. Completed trials are never rerun,
including trials with failed scientific gates; execution failures require
`--retry-failed` and remain attempt-limited. Changing frozen inputs requires a
new ledger **and artifact root**, not editing an existing campaign in place.
See [the controlled protocol](docs/experiments/controlled-experiment-protocol.md#configured-campaign-execution)
for export, crash recovery and comparability rules.

### LLM-controlled repair

Repair decisions, diagnoses, edit transactions, and checkpoint selection belong
to the LLM. Deterministic services provide literal source, AST headers and
positions, compiler/test output, search results, hashes, and isolated execution.
They do not infer repair owners, prescribe fixes, rank diagnostic codes, or prune
branches based on error counts. Utility prompts live in `templates/utils`.

Two scheduling modes share the same model-controlled action protocol:

- **loop**: the model chooses the next error or hypothesis, source investigation,
  coherent multi-file edit, verification, restoration, and stop/finish action.
- **tree**: the model can request alternative goals with explicit edit budgets.
  Sibling loops run concurrently in isolated source snapshots. All provisional
  checkpoints and observations return to the parent model, which chooses whether
  to resume, fork again, stop, or finish. The scheduler never chooses a winner.
  Child loops cannot recursively fork; the parent can resume a child and fork
  again to build deeper trees.

Configure resource scheduling under `execution`:

```yaml
execution:
  repair_mode: tree
  repair_concurrency: 3
  max_build_repair_attempts: 10
  repair_agent_max_seconds: 1800
```

`max_build_repair_attempts` is the shared edit-transaction budget for both build
and test repair, across all branches. Actions are also bounded (eight per edit,
shared by parent and children). Time is checked between actions; an in-flight
model call or verification may complete after that scheduling deadline.
Concurrency caps resource use, not semantic branch selection.

The model can read/search/inspect sources, edit multiple files atomically,
verify, restore any retained snapshot, finish, or stop. Source paths and hashes
are checked mechanically. Each proposed transaction receives an LLM semantic
review against the requirements and verification contract; there is no
filename-based fix policy. Initial localization does not restrict legitimate
additional production files or helpers.
Generated test fixtures can also be corrected without weakening assertions,
exercised cases, coverage or production contracts. Baseline tests and independent
acceptance remain protected, including baseline checks in files that also contain
generated tests. The model and transaction reviewer receive pinned baseline
source and initial-generated provenance; `read_source` can select `current`,
`baseline` or `initial_generated` versions. If provenance is unavailable, the
model must not assume a test was generated.

Changes remain provisional until the model selects a fully verified snapshot.
Promotion requires a real passing build and full tests, consistent positive test
totals, no new skips, no reduced suite, and no timeout. The largest observed suite
across sibling branches remains the promotion floor. Passing tests alone do not
prove requirement fidelity: the model must also explain its requirements review,
and independent behavioral acceptance tests remain necessary.

The issue runner accepts `--repair-mode loop|tree`, `--repair-concurrency`, and
`--repair-agent-max-seconds` overrides. Obsolete scoped-patch and compiler-routing
strategies are removed rather than retained as alternate semantic policies.
Invalid or obsolete execution settings now fail explicitly instead of silently
reverting to defaults.
Schema-invalid utility responses receive one bounded LLM correction request.
Validation stays strict; repeated invalid responses or provider failures remain
explicit errors, without heuristic coercion or approval fallbacks.

## Frozen repair replay

Saved candidates are optional debugging/reproducibility inputs, not a production
prerequisite. Replay uses the same LLM-controlled loop/tree engine and full
isolated verification:

```powershell
python -m src.main repair-replay --report reports/candidate.json --out-json reports/replay.json --max-attempts 10 --repair-mode tree --repair-concurrency 3 --repair-agent-max-seconds 1800
```

`--max-attempts 0` performs verification only. Compile-only replay is explicit and
uses `--no-run-tests`; it must not be reported as full behavioral acceptance.
Candidate resumption validates
source-report provenance, canonical paths, complete inputs, and selected snapshot
fingerprints. Reports retain model actions, semantic reviews, branch audits,
source snapshots, and actual verification observations. A failed or exhausted
repair retains the original input instead of promoting an unverified candidate.

## LocalAI: run a local LLM server and connect the project

This project supports LocalAI as an LLM provider. The LocalAI server runs locally (default HTTP port 8080) and the project will use the `API_KEY` from the project's `.env` file when present.

Visit http://localhost:9090 to check localai WEB UI

### Quick Start with Docker Compose

Use the provided script to set up models and start the LocalAI server with Docker Compose:

Windows (PowerShell):
```pwsh
.\setup\start_docker_localai.ps1
```

Unix-like systems (bash):
```bash
./setup/start_docker_localai.sh
```

The script will:
1. Create a `models/` directory in the repository root
2. Try to clone the default CodeGen model (`Salesforce/codegen-350M-mono`) from Hugging Face
3. Generate an `API_KEY` in `.env` if one doesn't exist
4. Start the Docker Compose stack

### Manual Setup (without scripts)

1. Generate an API key and create `.env`:
```shell
# Using Python
echo "API_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(16))')" > .env

# Or using openssl
echo "API_KEY=$(openssl rand -hex 16)" > .env
```

2. Start a LocalAI server (basic Docker example):
```bash
# From repo root, build or pull LocalAI image and run
docker run -p 8080:8080 ghcr.io/go-skynet/localai:latest --http-port 8080
```

For full setup and model installation, refer to the LocalAI docs:
- Getting started: https://localai.io/basics/getting_started/
- Models guide: https://localai.io/docs/getting-started/models/

Authentication note: If you want to enable authentication on the LocalAI server, follow LocalAI docs to pass the auth token/flags to the container and use the same token in `.env` (the client will send `Authorization: Bearer <API_KEY>`).

3. available_models.yaml includes a "localai" entry that points to http://localhost:8080. The local client will use that endpoint automatically.

Docker Compose (local development)
----------------------------------

This repository includes a `docker-compose.yml` (project root) and a top-level `Dockerfile` to run the Python app together with a LocalAI container. The LocalAI Dockerfile lives in `docker/localai/Dockerfile` and exposes the default HTTP port 8080.

Notes and recommended workflow:

- The app service uses an environment variable `LOCALAI_ENDPOINT` set to `http://localai:8080` by default so the app can reach the LocalAI service by service name on the Docker network.
- If you want to supply an API key for LocalAI authentication, put it in a `.env` file as `API_KEY=<your-token>` and the Python client will send it as `Authorization: Bearer <API_KEY>`.
- If you plan to provide model binaries to LocalAI, create a `models/` directory in the repo root and it will be mounted into the LocalAI container (`./models:/models`).

Quick commands (from repo root):

```powershell
# Build images and start services
docker-compose up --build

# Run in background
docker-compose up -d --build

# Stop and remove containers
docker-compose down
```

Named volume alternative:

```powershell
# Start LocalAI with a named Docker volume for /models
docker compose -f docker-compose.localai-volume.yml up -d --build

# Stop and remove container (keeps named volume data)
docker compose -f docker-compose.localai-volume.yml down
```

The app container runs `python src/main.py` by default. You can still run the code locally in a virtualenv â€” the docker setup is optional and intended for local integration testing with LocalAI.

If you prefer to run LocalAI manually (no docker-compose), you can still follow the previous LocalAI `docker run` example above and point the app to the endpoint using `LOCALAI_ENDPOINT=http://localhost:8080` or by updating `available_models.yaml`.

## Usage

1. Run `python src/main.py`
2. Enter the path to the target code file
3. Enter the path to the migration prompt file

## MCP server for SWE / NFR context

This repo also provides an MCP server that exposes software-engineering knowledge bases
for clean code and NFR-aware code generation.

- Server entry point: `src/mcp/swe_mcp_server.py`
- knowledge base sources: `knowledge bases/ground_data` and `knowledge bases/linked_data`

### Running the MCP server

From the project root, after installing dependencies via the setup script or Poetry:

```bash
python -m src.main mcp-server
```

This starts a FastMCP server on stdio that can be registered with any MCPâ€‘aware
client (e.g., via `mcp dev` / `mcp install`).

### Available tools

- `plan_swe_code_change(problem_description, target_language=None)`
	- Stage 1 â€“ planning. Returns a structured `CodeGenPlan` and **must be
		called first** to create a highâ€‘level plan for the code change, guided
		by the SWE knowledge base.
- `build_swe_code_context(plan, include_templates=True, security_extra_context=None, prompt_output_folder=None, write_executed_prompts=False)`
	- Stage 2a â€“ context building. Takes a `CodeGenPlan` and returns a
		`SweContext` containing:
		- A text summary (`swe_summary`) built from the SWE knowledge bases
		- Optional concern assets loaded from:
			- `templates/data/<swe_concern>/*.md`
			- `knowledge/data/<swe_concern>/<concern_group>/data.json`
		- Optional persisted prompt artifacts when `prompt_output_folder` is set
		- Optional `executed_prompts.md` with timestamp-ordered rendered prompts when `write_executed_prompts=True`
			(useful for auditing/debugging generated prompt bundles)
- `judge_swe_code_change(swe_context, original_code, modified_code)`
	- Stage 2b â€“ explainable code changes. Uses the SWE knowledge base plus the
		Stage 1 plan/context to return a structured `SweCodeChangeExplanation`
		(overall verdict, rationale, perâ€‘NFR impacts, risks, and recommended
		tests) comparing original vs. modified code.

The intended agentic flow is:

1. Call `plan_swe_code_change` to show the user a knowledge-base-guided plan.
2. Once approved, call `build_swe_code_context` and inject the returned
	`swe_summary` and templates into your LLM prompts for code generation.
3. After applying the changes in your own agent or tool, call
	`judge_swe_code_change` with the original and modified code to obtain an
	explainable assessment of the change.

Architecture diagrams for this execution flow (data flow, component integration,
and sequence view) are documented in:

- [docs/architecture/agent-execution-data-flow.md](docs/architecture/agent-execution-data-flow.md)
## Linting

The project uses [ruff](https://docs.astral.sh/ruff/) (replaces `flake8` + `black`) and a custom import consistency script.
Run from the repo root after activating your virtual environment.

**ruff** â€“ lint (style, errors, import order):
```shell
ruff check src tests
```

**ruff** â€“ format check (equivalent to `black --check`):
```shell
ruff format --check src tests
```

Exit code is non-zero when violations are found, so both commands are suitable for CI gates.

## Testing and Coverage

Run the full test suite locally:

```shell
pytest
```

The project enforces a minimum of 80% coverage via `pytest.ini` (`--cov-fail-under=80`).

## CI

GitHub Actions workflow: `.github/workflows/ci.yml`

- Runs on push to `master` and on pull requests
- Installs dependencies with Poetry
- Runs `pytest` with coverage gate
- Uploads `coverage.xml` as a build artifact

## CD

GitHub Actions workflow: `.github/workflows/cd.yml`

- Runs on push to `master`
- Builds Docker image from the repository Dockerfile
- Pushes image to GitHub Container Registry as `ghcr.io/<owner>/<repo>`

## Structure
- `src/main.py`: Entry point
- src/service/: Business logic and services
- src/mcp/: MCP server implementation
- `src/utils/`: Utility functions
- `src/llm_client/localai_client.py`: LocalAI HTTP client wrapper
- `available_models.yaml`: Model/provider configuration (add LocalAI)

## Features

This tool reads a target code file and migration prompts, then explains:
- **Why** migration is needed
- **How** migration should be performed
- **Unsafe changes** that may occur

Note: For specific LocalAI model selection and model files, consult https://localai.io/basics/getting_started/. The LocalAI container may require additional flags to load model binaries and/or enable authentication.
