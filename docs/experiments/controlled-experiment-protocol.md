# Controlled Experiment Protocol (Wohlin-Aligned)

This protocol operationalizes the methodology from *Experimentation in Software Engineering* (Wohlin et al.) for this repository's MCP-assisted code-change experiments.

It is designed to be executable with the current artifact structure in `out/experiments` and the current runner in `src/experiments/issue_mcp_experiment.py`.

## Main-run file-lifecycle measurements

The main issue-experiment runner now records descriptive P1 measurements in
`metrics.pipeline`, the normal metrics CSV, a sibling `*.files.csv`, and the
Markdown report. Existing scoring calls are timed without rerunning retrieval
conditions. The file trace preserves localization selection, structured planning
steps, initial generation, repair events, authoritative final source changes,
and the complete post-execution historical file inventory, including missed
and non-code files.

Generated-change capture and historical-file overlap are diagnostics, not
independent relevance or per-file correctness labels. Verification remains
block-level; byte counts are not model tokens; nested timings must not be
summed. Missing baseline/plan/reference evidence stays unknown.

See the [P1 measurement guide](../../experiments/p1/README.md) for field meanings,
limitations, and qualification steps. This instrumentation does not qualify task
bindings, implement missing study workers, authorize model calls, or unblock
campaign jobs. The integrated end-to-end path has been tested with mocked
external services; the live local-only Akka pilot is still blocked.

For development plumbing checks, `issue-experiment --skip-semantic-similarity`
omits CodeBERT initialization/download and returns an unavailable similarity
value, not a zero or an inferred score. Reports record
`semantic_similarity_status: disabled-by-request` and no similarity-model ID.
The default remains enabled; other measurements and verification are unchanged.

### Five-task Sonnet E2E smoke: 2026-11-30

The author separately approved five development smoke tasks using the existing
grounded workflow, public repository downloads/restores, and CopilotSDK Sonnet
inference. The [local results](../../out/studies/sonnet-e2e-smoke-20261130/summary.json)
retain each standalone experiment/runtime YAML, pinned base, baseline outcome,
execution logs, and explicit failure disposition. This bypasses neither the
ablation worker guard nor scientific task qualification: it uses the existing
`run-config` / `issue-experiment` CLI, not an ablation condition or a scientific
campaign ledger.

- Serilog, Autofac, NUnit, and StackExchange.Redis passed their configured
  baseline builds/tests, then failed grounded-plan validation before generation.
  Sonnet inference worked; neither the initial plans nor their one permitted
  correction passed semantic review. No completed E2E change is claimed.
- Polly's unchanged baseline passed all 762 tests in its selected net10 test
  project but achieved 99.96% line coverage against the repository's 100%
  threshold. It remained blocked before inference; the gate was not relaxed.
- Review feedback exposed insufficient implementation detail in the bounded
  planning context and missing supporting/test declarations in the constrained
  candidate scopes. Declared symbol/signature evidence alone did not support
  implementation-ready plans. This is diagnostic evidence, not a model ranking.
- NuGet v3 TLS negotiation failed locally. A per-smoke configuration used the
  official v2 HTTPS feed and source mapping with certificate validation intact.
  Build/test target frameworks remained repository-defined; no coverage
  threshold or warning policy was suppressed.
- Current issue bodies were used with their recorded update cutoffs and comments
  excluded after an initial historical-cutoff launch correctly failed before
  inference. These are not pre-solution snapshots; one body contains a suggested
  patch. Candidate files were bounded using issue-named symbols, not an
  independently reviewed relevance set.

Outcome: **five tasks assessed, four live runs failed planning, one baseline
blocked, zero complete E2E runs**. Structural scoring was not configured and
CodeBERT similarity was explicitly skipped. These development outcomes do not
raise publication evidence scores, validate patch correctness, or unblock the
separate planning-ablation campaigns.

### Grounded planning context correction

NFR focus is always inferred from request evidence and the KB taxonomy, for
both issue-grounded and plain-text planning. Configured defaults and nonempty
manual overrides are rejected rather than ignored. The planning YAML section
rejects unsupported fields; omit preset NFR lists and `nfr_focus` /
`--nfr-focus` overrides. Failed discovery blocks planning. Obsolete presets were
also removed from old local smoke runtime YAMLs at the author's request. Their
summaries identify this post-run cleanup and retain execution-time hashes and
outcomes; the normalized YAMLs no longer reproduce the original run inputs.
The cleanup manifest records normalized file hashes and any previously recorded
execution-time hashes. Stale generated campaign
exports are regenerated from current source configuration rather than reused.

The grounded workflow now includes issue-ranked, line-numbered implementation
excerpts even when an AST outline is available. It ranks the complete outline
before applying the serialized **24,000-character** context limit, rather than
discarding declarations after the first 200. Complete callable bodies are
preferred when they fit; partial excerpts carry exact source ranges and omitted
line/declaration/symbol counts. Omitted source is not evidence that code is absent.
Initial localization hints receive four times the per-file allocation weight of
supporting files, within the same total limit.

Before planning, `issue-experiment` retrieves at most six additional baseline
source files using the existing filename, regex, and corpus-aware TF-IDF
strategies. Up to three slots are reserved for tests, with tests of the selected
supporting implementations preferred. Discovery uses a disposable pinned-base
worktree, and selected content is read from Git at that same base, never a later
checkout or reference solution. Failure to materialize the baseline blocks
planning rather than substituting the current working tree.

`--candidate-files` still scopes initial localization; it is not an edit
allowlist. Supporting files are visible as planning evidence but are generated
only when the validated plan assigns them a modifying/creating step. Reuse-only
support is not generated. The report retains the original localization set,
records the expanded planning input, and traces any additional generated files.
This initial correction retained the blocking semantic-review policy,
one-correction limit, and build/test gates.
This correction does not change campaign/model YAMLs, qualify the blocked
ablation workers, resolve Polly's baseline coverage failure, or retroactively
turn the original failed smoke runs into successes.

Local no-inference checks against all five pinned smoke repositories confirmed
nonempty implementation excerpts and supporting tests within the unchanged
24,000-character limit, including the complete Autofac metrics-chain and Redis
GeoRadius parser bodies. Focused planning, MCP, AST, and lifecycle regressions
passed (90 tests). No revised live semantic-review or E2E result is claimed;
that requires a separately recorded live rerun.

### Autonomous execution policy

Subsequent inference-only smoke reruns still rejected all four live plans;
Polly remained baseline-coverage blocked. Those outcomes remain unchanged in
their archived summaries. The author then selected advisory semantic review and
an attempt despite an existing baseline coverage-only failure.

`planning.semantic_review_policy` now defaults to `advisory` (also explicit in
the root runtime YAML). The planner first requests one correction, using review
feedback to re-query the supplied pinned baseline source pool within the
unchanged 24,000-character context budget. This can recover omitted bodies;
it is not unrestricted repository browsing or access to a reference fix.
If the corrected, structurally valid plan still receives a negative semantic
review, generation and configured repair proceed without waiting for approval.
Reports retain `semantic_review_policy` and the ordered
`implementation_plan_reviews`, including concerns and rationales; the last
review describes the current plan. Generation receives these diagnostics.
`strict` retains blocking semantic review for explicitly strict configurations.
Record the policy when comparing experimental conditions.

Malformed output, unknown targets, invalid ranges/requirement references and
dependency errors remain blocking after the one correction. NFR discovery and
baseline source-hash validation are unchanged. Final build/test failures still
force rejection, even if an LLM judge approves the change. An advisory review
is neither a passed verification gate nor proof of patch correctness.

The five-task smoke preflight now records and permits an attempt when all
reported tests pass and every reported error is a recognized coverage-threshold
failure. The original nonzero command exit and logs are retained with
`baseline_coverage_failure: true` and
`baseline_disposition: attempt-with-baseline-coverage-failure`. Failed builds,
failing/incomplete tests, absent counters and other command errors remain
blocking. Thresholds are not lowered and final verification is not bypassed:
unchanged below-threshold coverage can still produce a rejected final result.
This preflight behavior does not qualify or unblock separate ablation workers.

#### Autonomous five-task rerun: 2026-11-30

The author approved another run of the same subset. The
[autonomous rerun summary](../../out/studies/sonnet-e2e-smoke-20261130-autonomous-rerun04/summary.json)
records five completed workflows, all reaching generation and verification,
with **147 completed CopilotSDK calls**. All five final planning reviews remained
negative but advisory; no semantic-review approval was required to proceed.

| Task | Selected build | Selected tests | Final model judgement |
| --- | --- | --- | --- |
| Serilog | Pass | Pass | Acceptable |
| Autofac | Pass | Pass | Risky |
| Polly | Pass | Fail | Rejected |
| NUnit | Fail | Not run | Rejected |
| StackExchange.Redis | Fail | Not run | Rejected |

Polly's baseline coverage-only failure was recorded and did not prevent its
attempt; final verification still rejected its generated change. Source hashes
remained unchanged during execution and all five source worktrees remained
pinned and tracked-clean. Verification used the existing selected projects and
test filters, not every repository test suite. Model judgements are not
independent patch-correctness assessments. Repair traces include read, verify
and finish actions and must not be interpreted as counts of build-repair edits.
These are development smoke outcomes, not ablation or effectiveness evidence.

### Full-set grounded diagnostic and progress

The ten-task Sonnet grounded diagnostic is separate from the planning-ablation
campaigns. It targets one existing grounded workflow per task, not the 60
model/arm combinations. Its artifacts live under
`out\studies\sonnet-grounded-full10-20261130`. All ten tasks remain represented
in the aggregate summary, including preparation or baseline blockers.

The standalone diagnostic and campaign scheduler share the progress estimator.
The diagnostic atomically refreshes `progress.json` and its aggregate summary
at task/stage transitions and approximately every ten seconds during commands.
It reports processed/total, completed workflows, blockers, failures, the current
task/stage, elapsed time, and approximate remaining time. Initial timing samples
come from the previous five-task Sonnet diagnostic and are labelled historical;
completed current-run timings replace them. Setup blockers are not timing
samples or completed model executions. ETA assumes comparable tasks and excludes
unpredicted dependency provisioning and retries; an overrun makes it unavailable
rather than presenting a false zero.

Preparation found no native x86 CoreCLR test host for the runtime IL regression
and no MSMQ service for the issue-stated MassTransit 2.10 scenario. These are
explicit preparation blockers, not successful tests or model refusals. The
MassTransit default-branch candidate had the wrong API generation; the diagnostic
instead pins the issue-stated `v2.10.0` release. It does not enable shared-machine
services, substitute unrelated tests, or imply live Cosmos reproduction from
provider unit tests.

The diagnostic finished at `2026-12-01T00:01:58Z` after approximately 49 minutes:
**ten tasks assessed, five model workflows completed, four blocked, and one
orchestration failure**. Six tasks reached live inference. Final log
reconciliation counted **156 SDK requests started and 155 completed**; the
interrupted NUnit workflow's four started/three completed calls had initially
been omitted by the failed orchestrator. The original counts, log fingerprints,
configuration checks, and pinned/clean worktree checks are retained in
`execution-audit.json`. No model executions were retried during reconciliation.

| Task | Generated build | Generated tests | Disposition |
|---|---|---|---|
| Serilog | pass | pass | model: acceptable |
| Autofac | pass | pass | model: acceptable |
| Polly | pass | fail | model: rejected |
| NUnit | unavailable | unavailable | interrupted by progress-file publication failure |
| Redis | fail | not-run | model: rejected |
| Akka | pass | pass | model: risky |
| ASP.NET Core | not-run | not-run | baseline blocked: MSB4019, missing generated build props |
| EF Core | not-run | not-run | baseline blocked: NU1510 package-pruning warning treated as error |
| Runtime | not-run | not-run | preparation blocked: native x86 test host absent |
| MassTransit | not-run | not-run | preparation blocked: legacy MSMQ infrastructure absent |

NUnit's workflow was terminated when a Windows access-denied error prevented
atomic replacement of the progress summary. This is a harness failure, not a
semantic-review rejection or an unsuccessful generated patch. Frozen execution
files and configuration hashes passed the final audit before the post-run fix:
atomic report publication now retries transient Windows access/sharing failures
with bounded backoff and logging; persistent or unrelated errors still surface.
The failed execution remains failed and was not silently rerun. Three generated
candidates passed their configured build/test gates, but Akka was judged risky;
these results remain development diagnostics, not independent correctness or
planning-ablation efficacy evidence.

## Post-diagnostic reliability improvements

These changes apply to future runs. They do not change the completed ten-task
diagnostic, its frozen inputs, or any recorded failure into a pass. No additional
inference campaign is implied by implementing or testing them.

### Source transport and verification evidence

- Git source blobs are decoded from bytes, not the Windows console code page.
  UTF-8 and BOM-marked UTF-8/16/32 are decoded strictly. No Latin-1 guess or
  lossy `errors="ignore"` fallback is used.
- Supplied baseline source is validated before planning/generation. Candidate
  writes retain the original encoding/BOM, CRLF versus LF convention and an
  existing terminal newline; invalid Unicode, NUL or a double-decoded baseline
  BOM raises an explicit error. Generated transport BOM cleanup is centralized,
  with mangled BOM cleanup logged; candidate encoding round-trip is checked
  before writing.
- Verification collects custom-named TRX files from its configured result
  directory and preserves test/coverage artifacts before removing the disposable
  worktree. Invalid/incomplete TRX counters remain unavailable rather than becoming
  synthetic passing totals.
- A nonzero test command becomes `warning` only with complete passing test
  evidence and recognized coverage-only errors. Preserve the exit code,
  percentage, threshold failure and warning. Unknown errors or failed tests
  remain failures; test failures are not reclassified as successful repairs.
- Final independent metrics run regardless of a risky/rejected quality verdict
  or failed verification. Structural analyzer failures are explicitly logged as
  `status: unavailable`, with a reason, without preventing the remaining final
  metrics/report. Protocol/configuration preflight remains mandatory; unavailable
  measurements are not zero violations or evidence of improvement.

### Bounded infrastructure build recovery

`verification.build_recovery_policy` accepts `disabled`, `known` or
`bounded_llm` (default). Recovery activates only for recognized infrastructure
diagnostics such as MSB4019/MSB4236, NETSDK1045, NU1510 or an unavailable compatible
SDK, not ordinary C# source errors. NU1510 is a trigger to investigate the
environment, not authorization to suppress warnings.

Known recovery candidates use existing contained repository scripts. The
ASP.NET-style managed bootstrap requires verified parameters on
`eng/build.ps1`, retains the project target, and explicitly excludes native,
NodeJS, Java and installer builds. It is not selected when doing so would
discard original framework, restore or warning options. An existing repository
SDK wrapper preserves the original `dotnet build` arguments.

One known candidate is attempted first. The `known` policy can then try the
remaining candidates. `bounded_llm` permits at most two investigation decisions
instead: read an unread allowlisted build document (12,000 bytes maximum), run
an untried known command ID, or stop. Each decision allows at most one
schema-correction request. Commands share the remaining original build budget;
model calls and schema corrections receive the remaining budget as a request
timeout (HTTP connect/read timeouts, not a strict wall-clock kill for HTTP
providers). Investigation errors are recorded, not converted into successful
builds. All attempted commands, statuses and command durations are retained.
No arbitrary model shell commands, project edits, gate weakening, credential
access or host prerequisite installation are allowed.

### Isolated Windows prerequisites: prepared, not installed

No usable VM/container provider was found on the development host. Consequently,
Runtime/MassTransit prerequisites have **not** been installed and neither task is
execution-qualified. Do not enable MSMQ, Hyper-V, Windows Sandbox or install a
virtualization provider on the shared host.

The [guest provisioning script](../../experiments/environments/provision-windows.ps1)
requires an elevated, dedicated Windows VM, working `winget`, an explicit
`-ConfirmIsolatedGuest` acknowledgement and a recognized virtual-machine model.
It refuses unpinned/dirty existing worktrees rather than resetting them.
Run these **inside the isolated guest only**, using separate disposable
snapshots/agents for the two profiles:

```powershell
.\experiments\environments\provision-windows.ps1 -Profile runtime -ConfirmIsolatedGuest -BuildBaseline
.\experiments\environments\provision-windows.ps1 -Profile masstransit -ConfirmIsolatedGuest -BuildBaseline
```

Runtime uses the pinned repository's documented Git/long-path, Python, CMake,
Ninja, VS 2022 native/managed and C++/CLI prerequisites. `-BuildBaseline` builds
`clr+libs` for x86 Release, generates the genuine Core_Root layout, and builds
the selected IL regression fixture. It checks for `corerun.exe`; this is not
equivalent to `dotnet test` or proof that the regression passed. Requirements
come from the pinned `docs/workflow/requirements/windows-requirements.md` and
`docs/workflow/testing/coreclr/windows-test-instructions.md`.

MassTransit uses the issue-stated v2.10.0 commit, MSMQ Server, desktop MSBuild,
legacy package restoration, the .NET Framework 4.0 reference-assemblies package
and an x86 NUnit 2.6 runner. Modern `dotnet test` does not replace that stack.
The guest script builds the MSMQ test project but does **not** execute integration
tests or claim they passed. Historical package availability, MSMQ permissions
and queue isolation must still be verified inside the guest.

Provisioning emits a success/failure manifest, source pin, actual MSBuild/NuGet
versions and NuGet executable hash. Installer feeds remain mutable: capture
the installed package inventory and freeze the VM image before experimental
admission. Reboot requirements surface as errors; the script never reboots
automatically. Only PowerShell syntax has been validated on the development
host; real guest provisioning/build/test qualification remains outstanding.

### Additional repository shortlist

Public metadata was collected in the generated local report
`out/studies/repository-candidates-20261130.json`. It is a **purposive feasibility
shortlist**, not an execution-qualified or success-selected sample. No campaign
bindings, task approvals or model executions were added.

| Candidate | Initial reason to consider | Qualification caveat |
|---|---|---|
| [CsvHelper](https://github.com/JoshClose/CsvHelper) | Managed parser tests; behavior-focused candidate JoshClose/CsvHelper#2368 | License file identifies MS-PL/Apache-2.0 dual licensing; pin and baseline required |
| [YamlDotNet](https://github.com/aaubry/YamlDotNet) | MIT; parser/serialization cases such as aaubry/YamlDotNet#776 | Confirm reproducible acceptance test and framework requirements |
| [MoreLINQ](https://github.com/morelinq/MoreLINQ) | Apache-2.0; focused sequence operations | SDK 10.0.100 with `latestPatch` does not select installed 10.0.404 |
| [NodaTime](https://github.com/nodatime/nodatime) | Apache-2.0; deterministic date/time tests | nodatime/nodatime#1724 is Linux/.NET 6 specific, not a Windows-qualified task |
| [Humanizer](https://github.com/Humanizr/Humanizer) | Managed formatting tests; license file identifies MIT | Prerelease SDK pin and an appropriate issue still need qualification |
| [FluentValidation](https://github.com/FluentValidation/FluentValidation) | Apache-2.0; managed validation tests | Observed SDK value `10.0.0` must be resolved/validated before execution |

GitHub's `NOASSERTION` license detection for Humanizer/CsvHelper was checked
against their actual license-file blob IDs, retained in the report. Issue
searches initially used the exact `bug` label: zero results do not mean there
are no bugs. Before admission, choose executable acceptance criteria, preserve
issue cutoffs, pin a justified baseline without reference-solution leakage,
check license/AI-use authorization, and run natural-target baseline builds and
tests without required external services. Report exclusions and failures rather
than selecting tasks based on generated-patch success.

## Thirty-run planning-ablation development pilot

The [Codex pilot campaign](../../experiments/planning-ablation-pilot/campaign.yaml)
groups studies and explicitly lists **30 independent source experiment YAMLs**
under `studies[].experiments`. The [planning-ablation study directory](../../experiments/planning-ablation-pilot/studies/planning-ablation)
contains ten proposed task blocks, each with no-plan, generic-plan, and
grounded-plan configurations. The campaign list is authoritative: the planner
loads exactly the referenced files, not a Cartesian expansion or CSV-generated
set of executions. Missing files, duplicate references/conditions, mixed
expansion definitions, and incomplete comparison blocks are rejected.

The [Sonnet companion campaign](../../experiments/planning-ablation-pilot/campaign-sonnet.yaml)
references the same 30 authored experiments with the same comparison arms and
resource limits. Each campaign fixes one model: `copilot-gpt-5.3-codex`
(`gpt-5.3-codex`) or `copilot-claude-sonnet-5.5` (`claude-sonnet-5.5`),
both through `CopilotSDK`. Both IDs were returned by authenticated model
discovery on 2026-11-30 using the installed runtime; this does not guarantee
remaining quota or future model availability.

This defines **60 planned executions**, not 60 independent tasks: ten shared
tasks by three planning arms by two models, with one repetition. Models are
not substituted for planning conditions or encoded as prompt variants.
The two campaigns have distinct IDs, artifact roots, and ledger paths under
`out\studies\planning-ablation-pilot-codex-v1` and
`out\studies\planning-ablation-pilot-sonnet-v1`. Freeze each independently;
the model-specific plans are not an automatic pooled analysis or a powered
model-comparison study. The SDK supplies text responses while TRACE retains
tool, planning, verification, and repair orchestration.

Each experiment YAML is editable input, containing its task slot, `task_config`,
repetition, variant, and condition parameters (`worker`, `planning_mode`, and
strictness). Study references resolve relative to the campaign file;
`task_config` resolves relative to its experiment file. Repository/analyzer
paths inside existing shared task files retain campaign-`config_root` resolution.
Common model and execution limits remain campaign defaults, with the existing
planning-time CLI model override. Authored YAMLs contain no computed runtime
hash, status, or blocker list: the planner derives those from the inputs.

Both campaigns configure repository preparation:

```yaml
repositories:
  root: out\repositories
  worktree_root: out\study-worktrees
  git_timeout_seconds: 900
```

Paths resolve from campaign `config_root`. With this configuration, a task's
`repo_path` is an optional **existing source repository root**, not the
experiment worktree. If absent, preparation uses
`repositories.root\<registered-owner>\<registered-repository>` and clones
the registered GitHub repository if missing. Without `repositories`, legacy
campaigns retain their existing local-`repo_path` behavior.

### Explicit repository preparation

First supply independently qualified `base_commit` values in the shared
task YAMLs. Preparation preflights every task and refuses missing/invalid
pinned commits before cloning or fetching; it never guesses a base from
latest `main`. The current pilot task files still lack these pins.

Then explicitly prepare each model-specific campaign:

```powershell
.\.venv\Scripts\python.exe -m src.main study prepare-repositories `
  --config experiments\planning-ablation-pilot\campaign.yaml

.\.venv\Scripts\python.exe -m src.main study prepare-repositories `
  --config experiments\planning-ablation-pilot\campaign-sonnet.yaml
```

Preparation requires Git and uses existing non-interactive credentials;
authentication failures are errors, not automatic login/device-code flows.
It validates the source repository root and `origin` identity, discovers
the remote default branch (including repositories using `master`), fetches
its remote-tracking ref, and fetches the pinned commit if unavailable locally.
It does **not** pull, reset, stash, clean, or switch the source checkout.
Existing source files, staged/untracked work, local branch, and HEAD remain
untouched. New cache clones use `--no-checkout`; they are source stores, not
the experiment's editable checkout. Git hooks are disabled for preparation.

Each unique repository/base pair gets a deterministic
`study/<campaign-id>/<identity>` branch and a worktree below
`repositories.worktree_root\<campaign-id>`. Planning conditions/repetitions
share that baseline; Codex and Sonnet share source clones but have separate
experiment worktrees. Repeated preparation reuses matching clean worktrees;
different branches, commits, repositories, or local changes fail explicitly
without being overwritten. Build dependencies/submodules are not restored.

Successful preparation writes `repository-preparation.json` under the
campaign artifact root, recording paths, branch, pinned commit, remote
default branch/head, and clone/worktree creation status. The planner pins
this record and validates prepared worktrees without network access.
Execution rechecks the prepared branch/commit and cleanliness before dispatch.
Repreparation changes the record and invalidates an existing frozen plan;
prepare before freezing, or use a new ledger after refreshing.

Preparation does not initialize a ledger, run model calls, or clear the
other experiment blockers. Planning/materialization/execution never
implicitly clone or fetch repositories. Failed preparation may leave
successfully created sources/worktrees for a safe retry; it never recursively
deletes or resets an existing repository.

### Task and worker qualification

The selected tasks correspond to EXP0021-EXP0040 in the
[original listing](../../data/subjects/experiment_runs.csv) and retain the
original shared task references. Their listed closed/linked-fix status,
historical cutoffs, and eligibility still require independent verification.
Historical acceptance does not establish structural improvement or legacy
status. The original campaign, listing, and task bindings are unchanged.

Each block has three dependent comparison records; the 30 comparisons are
not 30 independent tasks. All planning modes currently target the MCP worker
but are **explicitly unimplemented and blocked**, rather than silently invoking
its existing grounded workflow under different names.

Copilot SDK sampling temperature/seed are unsupported by the current adapter;
neither campaign supplies them, and `order_seed` controls assignment order
only. The current confirmatory schema rejects this provider. Hosted-model
use requires recorded task/provider approval; existing local-only pilot
permission does not authorize Copilot inference. Switching the model backend
does not amend the confirmatory protocol or clear worker/qualification blockers.
Actual model-call/token accounting, including adapter retries, still needs
qualification.

The initial resource ceilings serialize
trials, generation, and repair, allow one execution attempt per condition,
and cap build-repair attempts at three. Budgets, workers, knowledge provenance,
task references, token accounting, protected checks, and actual served model
must be qualified before running. This broad development task subset is not a
qualified legacy cohort or an untouched held-out sample; Akka issue 8349 has
already been explored.

From the repository root, `--model` on `study materialize` and `study plan`
overrides the alias using the
existing model registry and validates its provider and sampling controls.
Controls are not silently reset. Freeze the source configurations into a
ledger separately when appropriate; planning does not launch trials:

```powershell
.\.venv\Scripts\python.exe -m src.main study plan `
  --config experiments\planning-ablation-pilot\campaign.yaml

.\.venv\Scripts\python.exe -m src.main study plan `
  --config experiments\planning-ablation-pilot\campaign-sonnet.yaml
```

The selected model is part of frozen-plan identity.
`study run` does not allow changing it mid-ledger; a changed model requires a
new plan/ledger and recorded permissions. Edit an individual source YAML to
change its condition parameters, and edit the campaign list to select experiments.
All referenced source/task files are hashed; changed inputs invalidate an
existing ledger rather than silently alter an assigned trial.

After qualification, a single referenced experiment can be selected directly:

```powershell
.\.venv\Scripts\python.exe -m src.main study run `
  --ledger out\studies\planning-ablation-pilot-codex-v1\ledger.sqlite `
  --execution-config experiments\planning-ablation-pilot\studies\planning-ablation\set01-task01-S001-issue130982-no-plan.yaml
```

This is future execution guidance, not authorization or a claim that the
current blocked definitions can run. Optional `study materialize` exports
derived execution snapshots/indexes to a separate output directory for inspection;
it cannot overwrite authored experiment YAMLs. Snapshots are not the source
of the design. Existing inline/expanded campaigns and legacy snapshot selection
remain supported.

After qualification, the intended development stages are three complete task
blocks (nine runs), instrumentation review, then seven further blocks (21 runs).
No staged executions have occurred. This pilot can supply planning/lifecycle
and acceptance-audit material, but does not replace P1's retrieval comparison,
P2's independent metric validation, or P4's paraphrase/repetition design.

## Configured campaign execution

The shared [campaign](../../experiments/campaign.yaml) defines cohorts, study
conditions, comparisons, model/provider, scheduling limits and
verification/repair settings. The `experiment_config` column in the
[planned-run CSV](../../data/subjects/experiment_runs.csv) references one
[issue configuration](../../experiments/configured) shared by both paired rows.
Paths in task bindings and the CSV resolve from the campaign's `config_root`;
normalized analyzer report paths resolve from their structural configuration.
The original CSV rows and proposal run IDs are retained.

The planner combines campaign conditions with the 30 task slots per cohort
directly in the SQLite ledger.
There is no generated per-execution YAML layer or checked-in execution index.
The 20 shared task definitions provide issue-specific inputs; ten unassigned
slots remain blocked. The ledger freezes resolved runtime settings, input
hashes, job/block identities and blockers, then records attempts and results.
`study run` schedules eligible jobs and resumes without rerunning completed
jobs. Changed frozen inputs require a new plan rather than an execution-file
override. `study export` writes read-only reports such as `executions.csv`;
those reports are derived from ledger state and are never configuration inputs.
The existing baseline/supervised proposal CSV is not replaced or repurposed.

The supplied configuration expands to 120 executions and 60 comparison records:
60/30 for effectiveness and 60/30 for legacy effectiveness.
RQ4a remains a research question, but its supervisory intervention is not
yet operationalized or enabled in this campaign. It will reuse existing
conditions and runtime settings, not add a configuration layer. The
intervention is limited to issue-description clarification/enrichment,
grounded clues and halt/continue guidance, not direct patch rewriting.
See the [design](experiment-design.md#rq4a---supervisory-configuration-sensitivity)
and [implementation roadmap](../requirements/roadmap.md#rq4a-intervention-design).
Robustness is not configured in this
campaign; non-original prompt variants remain unsupported and blocked rather
than silently repeating the original prompt. Multiple issues
from one repository must also be treated as clustered observations.

The 20 imported main tasks and six legacy tasks are proposals, not verified
experimental eligibility or final open/positive/negative-control assignments.
Ten main and 24 legacy slots remain unassigned. The planner audits all 72 subject
rows, flags the 53 malformed rows and does not rewrite or repair them. Unassigned
and blocked trials remain visible in the plan, exports and denominators.

Task YAMLs explicitly leave the baseline commit, local repository, structural
analyzer configuration and historical evidence cutoff unset.
Qualify these inputs before execution. Task bindings have no AI-use approval
flag or paraphrase-file setting.
The reference head is explicitly the baseline commit, so semantic similarity to
that reference must not be interpreted as similarity to a human solution.

Planning does not call models, fetch issues, clone repositories or run analyzers.
It checks available local commits and freezes input hashes, runtime/knowledge
directory membership and trial runtime snapshots. Within-block execution order
is deterministically randomized using the declared order seed; this is **not**
a model-generation seed. The worker currently uses the application-root
`available_models.yaml`, so alternate model registry paths are rejected.
Credentials belong in environment variables, not campaign files or snapshots.

### Shared ablation plan template

Use the [pilot campaign](../../experiments/planning-ablation-pilot/campaign.yaml)
as a complete template. An ablation is an ordinary study: select task YAMLs
once in its cohort, then declare its arms and comparisons once. Every selected
task receives every arm for each repetition and variant; expansion goes directly
into the ledger, not into task-by-arm YAML files. Inline task bindings and the
existing CSV import remain supported.

For example, replace the template's `cohorts` and `studies` sections with:

```yaml
cohorts:
  development:
    sets: 1
    tasks_per_set: 1
    bindings:
      set01-task01: experiments\configured\S001-130982.yaml
studies:
  - id: planning-ablation
    rq: RQ2
    cohort: development
    repetitions: 1
    variants: [original]
    conditions:
      - {id: no-plan, worker: mcp_supervised, planning_mode: none, strictness: 0.5}
      - {id: generic-plan, worker: mcp_supervised, planning_mode: generic, strictness: 0.5}
      - {id: grounded-plan, worker: mcp_supervised, planning_mode: grounded, strictness: 0.5}
    comparisons:
      - {id: grounded-vs-no-plan, control: no-plan, treatment: grounded-plan}
      - {id: grounded-vs-generic, control: generic-plan, treatment: grounded-plan}
      - {id: generic-vs-no-plan, control: no-plan, treatment: generic-plan}
```

Task references resolve from `config_root` and are frozen with the campaign.
Changing a task or the shared plan requires a new plan and ledger.
Keep the pilot's existing root-relative settings when copying this example.
The supplied Codex and [Sonnet campaign](../../experiments/planning-ablation-pilot/campaign-sonnet.yaml)
preserve the same ten-task pilot selection, three arms and three comparisons:
30 executions and 30 comparison records per model, with isolated outputs.
To change the sample, edit cohort bindings; to change the ablation, edit the
shared conditions/comparisons. There is no separate ablation configuration type.
Planning modes remain unimplemented/unqualified and all pilot jobs remain
blocked; generating the plan does not execute or qualify these interventions.

### Planning and execution commands

```powershell
python -m src.main study plan --config experiments\campaign.yaml --export out\studies\exploratory-v1\exports
python -m src.main study status --ledger out\studies\exploratory-v1\ledger.sqlite
python -m src.main study export --ledger out\studies\exploratory-v1\ledger.sqlite --output out\studies\exploratory-v1\exports
```

`plan` initializes a SQLite ledger and refuses reuse by a different plan.
Exports contain the frozen plan, summary, all executions (including blockers),
explicit comparison rows and all attempt records. Each export file is replaced
atomically from one ledger snapshot. Changed inputs invalidate execution;
requalification requires a new ledger and artifact root, preserving old evidence.

Execution must be requested separately with `study run --ledger ... --max-trials N`.
Only the supervised issue worker is implemented: the existing reproducibility
scaffold is **not** accepted as a prompt-only baseline. Complete matched blocks
are required by default, so baseline-dependent blocks cannot execute yet.
The supplied configuration consequently has zero runnable trials. Copilot runs
are exploratory; seed/temperature are null/unsupported, not controlled.

The scheduler bounds process duration and campaign concurrency, serializes jobs
sharing a Git common directory, and preserves per-attempt artifacts, logs and
process IDs. Completed executions are never automatically repeated, even when
builds/tests fail, M-1 is unavailable, or the outcome is unfavorable. Only execution
failures/interruption can be retried explicitly with `--retry-failed`, subject to
the registered attempt limit. A `run` returns nonzero for failed/interrupted
executions or when every planned trial is blocked.

Execution completion, complete pairs and gate/M-1-eligible pairs are distinct.
Eligibility requires both build/test gates, available M-1, matching protocol,
baseline score, analyzed source/scope/instrument provenance and issue-discussion
snapshot. Unmatched or failed observations are retained, not silently removed.
These counts do not implement inferential statistics or establish confirmatory
eligibility by themselves.

After an abrupt scheduler failure, inspect the recorded PIDs and artifacts and
stop any remaining owned workers before acknowledging recovery:

```powershell
python -m src.main study recover --ledger out\studies\exploratory-v1\ledger.sqlite --acknowledge-workers-stopped
```

Recovery marks outstanding executions interrupted; it does not kill processes,
clear history or automatically rerun trials. Unconfirmed worker cleanup stops
scheduling and requires this same explicit operator recovery.

## 1. Goal and Object of Study

Goal template (GQM style):

- Analyze: MCP-assisted code-change pipeline
- For the purpose of: evaluating effectiveness, robustness, and quality impact
- With respect to: correctness proxies, maintainability proxies, and run reproducibility
- From the viewpoint of: engineering researcher / tool maintainer
- In the context of: repository+issue anchored software maintenance tasks

Primary object of study:

- Experimental unit: one complete run for one issue/repo target (one execution_id)
- Example run artifact family:
  - `out/experiments/openssl-issue-31332-mcp-report-llm-20260703T023927Z-iofmt.json`
  - `out/experiments/openssl-issue-31332-mcp-report-llm-20260703T023927Z-iofmt.csv`
  - `out/experiments/openssl-issue-31332-llm-debug-20260703T023927Z-iofmt/`

## 2. Hypotheses

Use one hypothesis set per research question in the experimental track.

Core set for current pipeline:

- Scope note: RQ1 is an artifact qualification/design question and is not part of this controlled experiment track.

- H0-RQ2: MCP-assisted generation does not improve structural quality relative to baseline prompt-only generation.
- H1-RQ2: MCP-assisted generation improves structural quality relative to baseline prompt-only generation.

- H0-RQ3: Verdict consistency ratio under supervision is less than or equal to baseline prompt-only consistency.
- H1-RQ3: Verdict consistency ratio under supervision is higher than baseline prompt-only consistency.

- H0-RQ4: On legacy-focused tasks, MCP-assisted generation does not reduce harmful complexity/maintainability regressions relative to baseline prompt-only generation.
- H1-RQ4: On legacy-focused tasks, MCP-assisted generation reduces harmful complexity/maintainability regressions relative to baseline prompt-only generation.

Prototype/implementation checks are tracked separately and are not treated as research hypotheses.

## 3. Variables

### 3.1 Independent Variables (Factors)

Core factors to record and vary intentionally:

- Treatment strategy:
  - `baseline_prompt_only`
  - `mcp_supervised`
- Prompt wording variant (RQ3 robustness only):
  - `v1`, `v2`, ..., `v10`

Engineering ablation factor (non-RQ, optional):

- Formatting normalization in apply stage:
  - `off`
  - `on`

### 3.2 Dependent Variables (Responses)

Core response set (lean protocol):

- Structural improvement delta (primary objective quality metric)
- Cognitive Complexity delta
- Requirements coverage ratio
- Readability proxy delta (Buse-Weimer)
- Code duplication delta
- Code smell count delta (Long Method, Large Class, Duplicate Code, Long Parameter List, Divergent Change, Shotgun Surgery, Data Clumps, Switch Statements, Speculative Generality, Temporary Fields, Message Chains, Middle Man)
- Final verdict (`acceptable`, `revise`, `reject`)
- Build/test status (`pass/fail/not-run`) when available

Extended metrics (Halstead, C&K, hotspot concentration, semantic similarity, and others) are tracked in a future-implementation catalog and are not required for core claims in this protocol.

### 3.3 SWE Pillar Mapping (Why These Metrics)

- Design quality and maintainability (primary): structural improvement delta.
- Structural complexity load: cognitive complexity delta.
- Intent adherence: requirements coverage ratio.
- Human readability/maintainability perception: readability proxy delta.
- Structural debt hygiene: duplication and code smell deltas.
- Execution reliability gate: build/test status.

Interpretation rule:

- Structural improvement delta is the primary quality outcome and is expected to co-vary with maintainability signals.
- Structural improvement delta does not, by itself, prove intent adherence or readability; these are evidenced by their own supporting metrics.

Strategy rule for primary metric collection:

- Compute `violations_before`/`violations_after` from a language-specific local tool bundle (configured and pinned).
- Aggregate violations using the pre-registered mapping profile for each language.
- Normalize each component density using its fixed pre-registered reference
  scale, `D / (D + scale)`, before weighted aggregation. M-1 component/composite
  scores are in [0,1]; raw densities remain diagnostic. References are identical
  before/after, never fitted to confirmatory outcomes, and included in the
  versioned protocol hash. Old density-only scores are not comparable with
  `m1-bounded-v2`.
- Apply the same normalized delta formula across all languages.

### 3.4 Control Variables (Constants)

Keep fixed within each comparison block:

- Repository and target file
- Issue URL / PR context
- Base/head refs
- Model id (`gpt-5.3-codex`)
- Endpoint version
- Temperature (`0.0`)
- Seed (`42` for deterministic runs)
- MCP tool sequence and prompt templates
- Metric extraction implementation version

## 4. Experimental Design

Recommended default design:

- Type: paired within-subjects controlled experiment
- Pair definition: same issue/task under different treatment strategies
- Blocking: block by issue (or by repository) to reduce task heterogeneity noise
- Replication: at least 10 paired issues per set, 3 sets minimum (30 pairs)

Minimum viable design (quick cycle):

- 1 issue block x 5 repeated runs per condition (same seed schedule)
- Use only for pilot calibration, not final claims

## 4.1 Research Control Experiments (Mapped to RQs)

Control experiments are mandatory because each RQ needs a counterfactual.

### Control Definitions

- Primary control (C1, baseline): `baseline_prompt_only`
  - No MCP planning/context/judging tools.
  - Same model, same seed schedule, same issue/repo, same output metrics.
- Treatment (T1): `mcp_supervised`
  - Full MCP flow (`plan -> context -> apply -> judge`).
- Robustness control (C3): paraphrase set under C1
  - 10 paraphrases per anchored task with baseline strategy.
- Robustness treatment (T3): paraphrase set under T1
  - Same 10 paraphrases and same anchored task with supervised strategy.

### RQ-to-Control Matrix

- RQ2 (effectiveness vs baseline): compare C1 vs T1.
  - Answers: does supervision outperform prompt-only for target metrics?
- RQ3 (robustness under wording variation): compare C3 vs T3.
  - Answers: does supervision improve verdict consistency across paraphrases?
- RQ4 (legacy-focused effectiveness): compare C1 vs T1 on legacy-only issue blocks.
  - Answers: is supervision still effective in legacy task subsets?

### Positive and Negative Controls

- Negative control task set:
  - Issues expected to require minimal/no structural change.
  - Expected outcome: both C1 and T1 show near-zero metric deltas.
  - Purpose: verify pipeline does not invent artificial gains.
- Positive control task set:
  - Issues with known accepted fixes (linked PR already merged/validated).
  - Expected outcome: treatments should recover improvement directionally.
  - Purpose: verify sensitivity (experiment can detect a true effect).

### Randomization and Blocking Rules

- Block by issue: run all compared conditions on the same issue before moving on.
- Randomize condition order inside each block to reduce order effects.
- Keep seed list fixed per block (for example, seeds 41..50 for all conditions).

### Minimal Executable Control Plan (Per 10 Issues)

- For RQ2: run C1 and T1 for each issue (20 runs total).
- For RQ3 pilot: choose 3 issues and run 10 paraphrases with C3 and T3 (60 runs total).
- For RQ4 pilot: choose 10 legacy-labeled issues and run C1 and T1 (20 runs total).

This yields direct counterfactual evidence, not just single-arm performance numbers.

## 4.2 Prototype Validation Track (Non-RQ)

These checks are implementation-quality controls, not research questions.

### Prototype Controls

- P1 control: `mcp_supervised_no_format_norm`
- P1 treatment: `mcp_supervised_with_format_norm`

### Purpose

- Validate that formatting normalization reduces artificial metric drift.
- Validate that artifact formatting/debug outputs remain auditable.

### Reporting Rule

- Report prototype checks in an engineering memo section labeled Non-RQ Validation.
- Do not use prototype-only outcomes to claim RQ support/rejection.

## 5. Environment Specification

Record these for every run in a run sheet:

- Date/time (UTC)
- OS and version
- Python version
- Virtual environment identifier (`.venv` path)
- Git commit SHA of this repository
- Git commit SHA of target repository under experiment
- Hardware summary (CPU/RAM)
- Network mode (online/offline; API region)

Current known example configuration:

- OS: Windows
- Model: `gpt-5.3-codex`
- Endpoint: Azure Responses API (`2025-04-01-preview`)
- Run outputs rooted at: `out/experiments`

## 6. Execution Procedure

1. Pre-register run plan:
   - define hypotheses, factors, sample size, and statistical tests before running.
2. Prepare clean run namespace:
   - use unique `execution_id` and `--clean-output`.
3. Execute both conditions for each issue block:
   - baseline and supervised (order randomized per block when possible).
4. Persist all artifacts:
   - JSON, CSV, execution log, and LLM debug folder with input/output markdowns.
5. Validate artifact completeness:
   - confirm expected files exist and are non-empty.
6. Register run metadata into study table (see Section 10).
7. Label each run with `control_group` and `rq_target` for analysis traceability.

## 7. Statistical Analysis Plan

Choose tests by data type and pairing:

- Paired numeric outcomes (delta metrics): Wilcoxon signed-rank (non-parametric default)
- Binary/nominal verdict outcomes: McNemar (paired) or chi-square (independent)
- Multiple factor levels (`off/on`, multiple prompts): Friedman (paired repeated measures) with post-hoc Wilcoxon + Holm correction

Recommended metric handling for the lean core set:

- Treat structural improvement delta as the primary DV for effectiveness claims.
- Treat cognitive complexity, requirements coverage, readability, duplication, and smells as secondary DVs in the lean protocol.
- Apply Holm correction when testing multiple secondary DVs in the same RQ block.

Report always:

- effect size (median paired difference or rank-biserial; for binary outcomes use odds ratio when suitable)
- 95% confidence interval where applicable
- adjusted p-values for multiple comparisons

## 8. Validity and Threat Mitigation (Wohlin Structure)

- Conclusion validity:
  - Mitigation: pre-registered tests, adequate sample size, paired design.
- Internal validity:
  - Mitigation: fixed seeds/config, blocked comparisons, randomized condition order.
- Construct validity:
  - Mitigation: triangulate metrics (complexity, coverage, readability, verdict) and include objective tool-based metrics where possible.
- External validity:
  - Mitigation: include multiple repos/issues/languages over time.

## 9. Artifact Protocol

Mandatory run outputs per `execution_id`:

- `*-mcp-report-llm-<execution_id>.json`
- `*-mcp-report-llm-<execution_id>.csv`
- `*-mcp-report-llm-<execution_id>-execution.log`
- `*-llm-debug-<execution_id>/`
  - `01-...-input.md`
  - `01-...-output.md`
  - `02-...-input.md`
  - `02-...-output.md`
  - `03-...-input.md`
  - `03-...-output.md`
  - `04-...-input.md`
  - `04-...-output.md`
  - code comparison artifacts (`05-*`, `06-*`)

Completeness rule:

- A run is analyzable only if all mandatory artifacts are present and parseable.

## 10. Study Run Sheet (Template)

Use one row per run in a CSV or markdown table.

| run_id | issue_url | repo_path | rq_target | control_group | treatment | formatting_norm | prompt_variant | strictness | model | temp | seed | verdict | structural_delta | strategy_id | ruleset_id | cc_delta | req_cov | readability_delta | dup_delta | smell_delta | build_status | test_status | artifacts_ok |
|---|---|---|---|---|---|---|---|---|---|---:|---:|---|---:|---|---|---:|---:|---:|---:|---:|---|---|---|

`rq_target` examples: `RQ2`, `RQ3`, `RQ4`, `NON_RQ_PROTOTYPE`.

Suggested location:

- `data/subjects/experiment_runs.csv`

## 11. Decision Criteria

Predefine decision thresholds before execution.

- RQ2: reject H0-RQ2 if supervised treatment improves primary target metrics with statistical and practical significance.
- RQ3: reject H0-RQ3 if supervised treatment shows higher paraphrase consistency with statistical and practical significance.
- RQ4: reject H0-RQ4 if supervised treatment outperforms baseline on legacy-only blocks with statistical and practical significance.
- Practical significance rule: do not claim RQ improvement based only on statistical significance without meaningful effect size.
- Prototype validation rule: report P1 outcomes separately as engineering evidence only.
- Multi-metric rule: primary claims must be based on structural improvement delta; secondary metrics are supportive and must be reported with multiple-comparison control.

## 12. Immediate Next Step for This Repository

Run a paired pilot with existing issue-based flow:

1. Select 5-10 issues.
2. Execute `baseline_prompt_only` and `mcp_supervised` with matched seeds.
3. Toggle formatting normalization (`off`/`on`) for ablation.
4. Populate the run sheet.
5. Compute paired tests and publish a short experiment memo under `docs/experiments`.

## Reference

- Wohlin, C. et al. *Experimentation in Software Engineering*. Springer.