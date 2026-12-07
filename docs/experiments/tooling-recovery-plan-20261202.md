# Configurable tooling and workflow recovery plan

Date: 2026-12-02. Status: implementation authorized and shared recovery tooling
implemented. See the [usage/configuration guide](../../README.md#compiler-compatible-c-measurement).
The sections below preserve the reviewed design; a new full inference cohort
has not been launched.

## Implementation validation

- Shared strict JSON-envelope handling, configurable bounded corrections,
  grounded-plan validation and required repair-action arguments are covered by
  focused regressions. Raw response/error evidence is retained on exhaustion.
- Baseline selection, dependency-failure caching/classification, separate build
  and test budgets, and strict/warning coverage policy are configurable.
  Baseline preflight never invokes AI recovery.
- A real legacy Akka baseline now builds and passes **69 tests** with the
  declared serialization/generator scope and the previously used trusted NuGet
  v2 profile. This is a new scoped protocol, not a full-solution TLS repair.
- All three saved Redis AI source pairs now produce complexity and authentic
  BW scores with the registered compiler profile. Do not pool these with old
  parser outputs before a uniform eligible-source replay.
- Final-source verification-only replays retain the Akka compilation failure
  and Polly assertion failures. No assertions, production contracts, baselines
  or original candidate sources were altered to make results pass.
- The full Akka reference fix is explicitly ineligible on the pinned baseline,
  including its benchmark project conflict; it is not silently transplanted.
- Workflow/repair checkpoints preserve accepted inputs and provisional snapshots
  separately; replay can explicitly select hashed final rather than apply output.

**Additional count correction:** the old Polly report recorded 1,530 tests and
four failures, but its preserved native TRX and test console both report
**765 tests, 763 passed, two failed**. Windows short/long path aliases caused
the same TRX to be aggregated twice. Canonicalizing worktrees, result directories
and files fixes this, with a regression test. The negative verdict is unchanged;
this is not a candidate improvement. Frozen reports remain untouched.

Validation evidence is saved under
[the recovery directory](../../out/studies/p2-tooling-recovery-20261202/).
The [validation record](../../out/studies/p2-tooling-recovery-20261202/validation.json)
includes retained native TRX artifacts, three Redis metric deltas and unchanged
hash checks for 41 audited paths and 31 historical reports. Final focused checks
passed 67 preflight/metric/gate tests and 10 campaign-compatibility tests; Ruff
passed. The 90 blocked planned execution YAMLs had only their derived runtime
hashes refreshed after checking all other typed settings remained unchanged.
Real-model smokes and any repaired/new generation remain separate attempts.

Evidence: [final clean31 audit](../../out/studies/p2-clean31-r1-20261202/audit.json).
All 31 slots settled: 14 baseline blocks, two fatal workflow failures, and 15
reports. Three reports have unavailable metrics; two other reports contain
candidate verification failures. These categories overlap and must not be added
as independent failed experiments. No whole-workflow timeout caused the blocks
or the two fatal failures.

## Deterministic discovery qualification (2026-12-03)

The affected-execution continuation is paused as `stopped-for-tooling-review`.
Completed reports and interrupted checkpoints are retained. The interrupted
slot is not classified as a negative candidate, and old attempts are not
relabelled as having used the new discovery implementation.

Verification now discovers related .NET test projects through literal,
transitive project references and executes all selected suites, preserving
each native artifact. Explicit `verification.discovery` root, project,
test-project, framework and configuration hints declare repository-specific
envelopes; explicit command overrides remain authoritative. Generated candidate
paths supplement rather than disappear behind configured selection seeds.
Ambiguous ecosystems require a language, root or strategy instead of silently
choosing a toolchain. A bare `tests` directory no longer identifies Python.

The model-free [verification-plan CLI](../../src/experiments/verification_plan.py)
inspects an isolated pinned worktree and persists portable commands, selection
evidence and generated traversal content. A resolved plan is not a native
verification pass. MSBuild inspection is static: conditional/imported or
property-expanded references may require explicit project or command hints.
No automatic CI-script execution, SDK upgrade, TLS bypass, or test weakening
is introduced.

Real baseline qualification used the declared envelopes and existing trusted
toolchain/feed settings, with **zero model calls**:

| Pinned baseline/profile | Native result |
|---|---|
| Legacy Akka serialization | 69 passed |
| Polly Core.Tests, net10.0 | 762 passed; coverage warning |
| JFreeChart, Java 17/Maven | 2,284 passed, 15 skipped |
| Polly Core.Tests + Testing.Tests, net10.0 | 769 passed across two suites; coverage warning |

These are overlapping tooling checks, not four independent research samples
or full-solution qualification. Polly retains the existing configured coverage
warning policy; a real failing suite cannot be hidden by that warning or a
later passing suite. Multiple coverage files do not imply a combined coverage
percentage. See the [native qualification summary](../../out/studies/p2-discovery-validation-20261203/summary.json)
and retained TRX/JUnit files. The focused discovery/gate/preflight/replay/reference,
MCP/helper and campaign-compatibility checks passed **158 tests**; Ruff passed.
Only derived runtime hashes changed in the 90 blocked planned definitions,
after typed comparison of every other setting.

This does not fix the observed generated-source contract errors in Akka,
the generated invalid JFreeChart import, or Polly's repair-budget exhaustion.
Those remain distinct from discovery/environment failures. Resuming inference
requires a new attempt manifest recording the updated harness and envelopes,
not restarting the old source-frozen supervisor.

## 1. Findings and fix ownership

| Priority | Observed evidence | Root cause or remaining question | Correct fix boundary |
|---|---|---|---|
| P0 | All 14 legacy Akka baselines: NU1301, SSL/TLS handshake failure; no baseline build timeouts | NuGet restore connectivity/trust is broken. Empty baseline candidate scope also makes discovery select the entire solution, including unrelated examples/projects. The exact TLS/proxy/certificate cause is not yet isolated. | Shared dependency preflight and failure classification; repository verification profile for intended build/test scope and trusted package configuration. Not an LLM source repair. |
| P0 | Polly slot 12: nine utility-contract corrections across successive actions, then missing `search_sources.query` | Model repeatedly returns XML-style invocation text; the last corrected response violates the action schema. One correction already exists per utility decision. | Shared structured-output contract plus repair-specific action examples and bounded correction policy. Never invent the missing query. |
| P0 | JFreeChart slot 16: a JSON-fenced grounded plan fails after one correction | Grounded planning validates raw response text directly; transport formatting and semantic plan correction are mixed. | One strict JSON-envelope/schema path shared with utilities, while keeping grounded and semantic validation separate. |
| P1 | Three Redis reports pass build/tests but both source metric groups are unavailable | Parser incompatibility, not established invalid code: null-conditional assignment in `ResultProcessor.cs:3147`; conditional `internal` / `unsafe` modifiers in `RedisValue.cs:337-341`. | Compiler-compatible C# parsing/preprocessing with recorded language version, target framework and symbols. No source rewriting to satisfy the parser. |
| P1 | Slot 06 Akka reference patch cannot apply | The scoped fix expects two benchmark files absent at the pinned baseline. A single-commit fix does not include required intervening history. | Reference eligibility and explicit fix-range/baseline selection, not automatic conflict repair or substitution of the PR head. |
| P1 | Slot 06 candidate fails compilation: CS8795 and CS0534 | Required generated/abstract implementations are absent. Whether this is generated fixture misuse, a candidate regression or a missing prerequisite needs source/provenance triage. | Repository generator build profile where warranted; otherwise candidate repair with protected contracts/assertions. Error codes alone must not select the fix. |
| P1 | Slot 08 Polly native evidence: 763 tests pass, two fail; the old JSON doubled both counts; no test-process timeout | Observed functional candidate failures under a passing baseline, including cancellation/exception behavior. | Preserve as a negative outcome. Investigate implementation/generated-test provenance; do not lower verification requirements. |
| P1 | Existing repair replay loads `mcp.apply_results[*].generated_code` | That is not guaranteed to be the report's final post-repair candidate. | Explicit, hash-verified final-source replay mode before using replay for candidate recovery. |

Supporting code:

- [Verification selection](../../src/mcp/tools/verify_testability_gate_tool.py#L428)
  passes candidate paths to discovery; a baseline call with `{}` supplies none.
  [Dotnet target resolution](../../src/service/code_sanitization/dotnet_strategy.py#L125)
  falls back to the solution when no owning projects are inferred.
- [Existing configuration](../../src/models/swe_config.py#L237) already supports
  per-language build/test overrides, extra arguments and prerequisite commands.
  Reuse it instead of hard-coding Akka commands in the runner.
- [Build recovery](../../src/service/build_recovery.py#L62) recognizes several
  SDK/MSBuild failures, not NU1301/TLS. Turning on `bounded_llm` is not a TLS fix.
- [Utility decisions](../../src/service/utility_llm_service.py#L44) already
  permit one correction; [grounded planning](../../src/service/intent_planner.py#L185)
  also has one correction, with its own raw JSON validation.
- [Repair decision tool](../../src/mcp/tools/decide_repair_action_tool.py) uses the
  utility service. Its [prompt](../../templates/utils/repair_agent.md) already
  requires JSON; a missing instruction alone does not explain the failures.
- [Metric parsing](../../src/evaluation/metrics/source_metrics.py#L41) rejects
  the whole source view on a tree-sitter error. Reproduced with tree-sitter
  0.25.2 and tree-sitter-c-sharp 0.23.5.
- [Replay input selection](../../src/experiments/repair_replay.py#L25) currently
  uses apply output, whereas new reports retain hashed final source snapshots.

## 2. Implementation sequence

### A. Dependency preflight, verification profiles and failure classification

1. Separate restore/network failures, SDK/toolchain failures, source compilation,
   test assertions, coverage warnings, parser limitations and model-contract
   failures in machine-readable outcomes. Retain the original command, exit
   status, diagnostics, stage, scope and timeout flags.
2. Before inference, diagnose the actual NuGet service index and required package
   restore using the same .NET environment as the build. Investigate approved
   trust/proxy configuration. An index-only connectivity check is insufficient.
3. Accept an explicit trusted NuGet configuration or approved source profile.
   Record a sanitized configuration fingerprint and resolved package provenance;
   never copy credentials into reports. Do not disable TLS validation, ignore
   failed sources to manufacture success, or silently change package versions.
4. Define the intended Akka owning/test projects and source-generator prerequisites
   using existing verification overrides. Alternatively add an explicit
   verification-selection input independent of generated replacement contents.
   Baseline, candidate and reference must use equivalent declared verification
   scope. A targeted pass is not a whole-solution pass.
5. Add a campaign-level dependency gate/circuit breaker so one persistent feed
   failure is not rediscovered 14 times. Reuse baseline results only when commit,
   SDK/toolchain, dependency inputs, environment profile, commands, test scope and
   effective configuration match. Include environment changes in invalidation;
   a previous TLS failure must not block later successful preflight indefinitely.

### B. Strict structured responses with bounded recovery

1. Centralize envelope handling, strict Pydantic validation and correction
   accounting. Grounded planning must use the shared mechanism without losing
   symbol grounding or semantic review.
2. Optionally unwrap exactly one complete JSON fence enclosing the entire
   response. Log the normalization and retain the original. Reject extra prose,
   multiple blocks, XML tool invocations and arbitrary embedded JSON extraction.
   The existing explanation parser is broader and must not be copied as-is.
3. For repair actions, include validated action-specific examples, including
   `search_sources` with a required nonempty query. Emphasize that the response is
   data for the orchestrator, not a native tool call. Do not translate malformed
   action text into executable commands.
4. Keep schema failures distinct from grounding and semantic rejection. Bound
   corrections per decision and across the run; do not increase retries without
   measuring whether the failure mode improves.
5. On exhaustion, save a typed contract failure and the last genuine candidate
   checkpoint. Never invent fields, return an empty success plan, or erase the
   run because a later repair decision was invalid.

### C. Parser compatibility and metrics-only recovery

1. First test compatible pinned grammar updates against the exact saved Redis
   fixtures. If insufficient, evaluate a reusable compiler/Roslyn-backed C#
   source-view adapter rather than another ad hoc syntax transformation.
2. Resolve and register the applicable C# language version, framework and
   conditional symbols. Do not parse mutually exclusive modifier branches as if
   both were active; do not double-count the same file across frameworks.
3. Preserve original bytes, comment masking, callable boundaries and source
   hashes. Distinguish parser rejection from compiler-established invalid source.
   Retain bounded node diagnostics and parser/configuration provenance.
4. Keep incomplete coverage unavailable. Per-file diagnostics may be retained,
   but an aggregate over only successfully parsed files must not masquerade as
   the original full-scope metric.
5. Replay retained before/AI/reference sources under a common registered
   instrument fingerprint. Do not silently mix old/new parser outputs.
   Redis recovery should need no new generative model calls.

### D. Candidate and reference workflow recovery

1. Make repair replay explicitly select the final
   `measurement_snapshot.after`, validating hashes, baseline and file scope.
   Preserve the old initial-apply replay behavior only through an explicit
   compatibility mode; never label it final-source replay.
2. Diagnose Akka source-generator prerequisites against baseline, initial apply
   and final candidate evidence. Reuse the resolver's generator-project staging.
   Only add profile prerequisites if the same unmodified candidate requires
   them; otherwise keep the compilation failure as a candidate defect.
3. Diagnose Polly's two native test failures with a small deterministic regression
   case. Preserve baseline assertions and independent acceptance tests. Fix
   generated fixture setup only where provenance and contract evidence support
   it. Keep the original failed candidate and verification result.
4. Preflight reference linkage, full patch applicability and verification
   eligibility before expensive inference, in a channel not exposed to the AI.
   If prerequisites are missing, require a reviewed fix range or a new paired
   baseline for both candidates; otherwise keep the case AI-only.
5. Preserve the existing full-fix verification snapshot approach: the gate
   checks out the supplied commit, so checking an unchanged base with an empty
   replacement map would verify the baseline, not a dirty human worktree.

### E. Budgets, checkpoints and observability

- Keep whole-workflow, restore/build/test and repair budgets distinct. Existing
  build prerequisites share a remaining build budget; preserve that behavior.
  Do not treat larger limits as a cure for TLS, invalid JSON or failed tests.
- Propagate remaining repair time to RPC waits, utility correction calls and
  verification. SDK/utility request-deadline support exists, but
  [repair orchestration](../../src/experiments/repair_agent_loop.py#L229) currently
  puts remaining seconds in state without passing a deadline to the
  [decision tool](../../src/mcp/tools/decide_repair_action_tool.py).
- Persist hashed candidate checkpoints after generation and committed repair
  transactions, plus terminal evidence on errors/cancellation. Incomplete
  checkpoints are not independently verified final candidates.
- Keep model request/attempt identifiers, SDK usage events, latency and
  correction counts. Separate nullable/missing usage from zero and SDK cost
  units from currency. A monitoring-cache/parser failure must not kill workers;
  failure to persist actual evidence must still stop explicitly.
- As a preventive follow-up, record rendered prompt/context estimates and output
  reserve for each model, including templates, schemas, evidence and source.
  File count or chunk lines alone do not establish context fit. No context-window
  overflow has been established as the cause of these observed failures.

## 3. Configuration contract

The following is a design inventory, not currently supported drop-in YAML.
Prefer extending existing typed configuration rather than adding parallel
configuration files or repository-name conditionals.

| Concern | Existing support to retain | Proposed extension |
|---|---|---|
| Build/test selection | `verification.project_type`, `language_overrides`, `build_command`, `test_command`, `pre_build_commands`, extra arguments | Explicit selection/scope provenance for baseline verification where overrides alone are insufficient |
| Dependency setup | Explicit command arguments and prerequisite commands | Trusted package-config/profile input, environment preflight result and campaign dependency-failure policy |
| Response contract | Strict schemas and one correction in utility/planning paths | One typed policy: strict JSON or whole-response fence unwrapping, per-decision correction limit and total contract-recovery budget |
| Verification recovery | `disabled`, `known`, `bounded_llm` | Keep baseline/reference policy separate from generated-candidate policy; no implicit LLM environment repair |
| Time budgets | Runner workflow limit, verification timeout, repair seconds and request timeout | Explicit stage budgets and end-to-end remaining-budget propagation |
| Metrics | Hashed sources and registered BW configuration | Recorded parser/language/framework/define profile; explicit coverage and unavailable reasons |
| Reference comparison | Explicit fix and patch base; strict replay | Eligibility required/optional policy and reviewed fix-range provenance; missing reference can remain AI-only |
| Replay/checkpoint | Existing replay orchestration and retained snapshots | Explicit `final_snapshot` versus `initial_apply` source selection and crash-safe checkpoint metadata |

Compatibility defaults must preserve existing public behavior unless a new
versioned protocol opts in. Existing archived configs must never silently
inherit a different repair, parser, test or dependency policy.

## 4. Focused acceptance checks

- **Dependencies:** simulate NU1301/TLS, SDK failure and genuine source errors.
  None may invoke source-edit repair as an environment workaround. One failed
  campaign feed check must prevent repeated identical model-free restores;
  changed environment/profile must allow a new check.
- **Scope:** an empty baseline candidate map plus a declared workflow profile
  selects the registered project/tests, not unrelated examples. Test prerequisite
  ordering and record any deliberate targeted-versus-solution scope change.
- **Responses:** raw valid JSON, one enclosing JSON fence, XML invocations,
  fenced text with extra prose, multiple objects, missing `query`, correction
  exhaustion and expired budgets. Invalid actions never execute.
- **Parsing:** frozen Redis null-conditional assignment and conditional-modifier
  fixtures, truly invalid source, unchanged comment/string behavior and separate
  target-framework configurations. Repeat sources yield identical numbers and
  coverage; parser failures never become zero.
- **Persistence/replay:** a final snapshot different from initial apply must be
  replayed exactly. Inject a contract failure after an edit and verify candidate
  checkpoint plus failure metadata survive. Test SDK timedelta usage and
  traceback-versus-JSON-event distinction already covered by recent fixes.
- **References:** missing prerequisite files stay ineligible; no PR-head
  substitution. Full-fix verification must include the actual patch, including
  non-code build inputs, not merely the original baseline.
- **Quality:** original Akka/Polly failures remain negative records. A successful
  recovery creates a new attempt; it never replaces failed evidence or weakens
  required tests/coverage.

Extend the existing tests for [verification](../../tests/unit/test_verify_testability_gate_tool.py),
[strategy resolution](../../tests/unit/test_code_sanitization_verification_strategy.py),
[build recovery](../../tests/unit/test_build_recovery.py),
[utility responses](../../tests/unit/test_utility_llm_service.py),
[planning](../../tests/unit/test_issue_planning.py),
[repair orchestration](../../tests/unit/test_repair_agent_loop.py),
[replay](../../tests/unit/test_repair_replay.py),
[metrics](../../tests/unit/test_source_metrics.py) and
[reference comparison](../../tests/unit/test_human_reference.py).
Add only regression cases for the fixes, not a replacement test framework.

## 5. Controlled recovery order

1. Approve the typed policy/defaults and freeze the original clean31 artifacts.
2. Implement/test shared failure classification, dependency preflight and the
   Akka verification profile; prove one legacy baseline with zero AI calls.
3. Fix response contracts and candidate persistence; run offline invalid-response
   fixtures before a bounded real planning/repair smoke.
4. Recover Redis measurements and reference eligibility from saved sources.
5. Diagnose/replay the two saved candidate verification failures from genuine
   final snapshots. A repair replay is a new treatment, not a metric replay.
6. Require one complete Sonnet and one complete Codex workflow smoke before
   releasing the remaining affected queue. Retry only the 14 baseline-blocked
   slots and two fatal workflow slots once their gates pass, retaining attempt
   lineage and accounting. Stop on repeated shared preflight/contract failures.
   Reuse the other 15 reports as historical evidence, not as fresh independent
   executions.
7. Publish separate strict-pass, warning, failed-candidate, AI-only and unavailable
   groups. If metric instrumentation changes, remeasure retained sources under
   the same new instrument before pooling; do not overwrite old numbers.

Task types and independent quality labels remain uncoded. All completed clean31
reports are Sonnet, and all current paired references are C#. Fixing tooling
does not validate BW transfer to C#, establish human-quality ground truth,
create a cross-model comparison, or demonstrate longitudinal improvement.
