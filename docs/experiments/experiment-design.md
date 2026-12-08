# Experiment Design

---

## Summary Table

| RQ | Method | Baseline | Primary Metric | Statistical Test | Min N | Pass Criterion |
|---|---|---|---|---|---|---|
| RQ2 | Within-subjects (paired supervised vs. prompt-only per issue) | Zero-shot, same LLM and run protocol | Structural improvement delta | Wilcoxon signed-rank (paired) | 3-5 sets × 10 issues (paired supervised vs. baseline) = 30-50 pairs | median improvement ≥ 10 pp; target p < 0.05 |
| RQ3 | Within-subjects (10 paraphrases per task set) | Zero-shot, same 10 paraphrases over the same repository/issue-anchored task | Verdict consistency ratio | McNemar (paraphrase-level) + descriptive consistency gap | 3-5 sets × 10 anchored tasks = 30-50 observations | Consistency ≥ 0.80 and supervised > baseline |
| RQ4 | Within-subjects (paired supervised vs. prompt-only) on legacy corpus | Prompt-only on same legacy hotspot issues | Structural improvement delta on legacy-only subset | Wilcoxon signed-rank (paired) | 3-5 legacy sets × 10 issues (paired supervised vs. baseline) = 30-50 pairs | median improvement > 0 on legacy corpus; target p < 0.05 |

RQ1 remains in the project as an artifact qualification question (knowledge base design and traceability), but it is not part of the controlled experiment matrix.

### Practical v1 Run Budget (Simplified)

To keep execution feasible, v1 uses a low-cost repeated-set protocol:

- A **set** is a fixed bundle of 10 paired comparisons over the same repository/issue-anchored software engineering tasks across supervised and baseline.
- Run **3 sets minimum**; run **up to 5 sets** if time/compute allows.
- Within each set, keep prompt order, model configuration, and evaluation pipeline identical across conditions.
- Report both per-set results and pooled results (30-50 paired observations total).

---

## Core Metrics (Lean Protocol)

Primary and supporting metrics for v1 claims:

- Structural improvement delta (primary)
- Cognitive complexity delta
- Requirements coverage ratio
- Readability proxy delta
- Duplication delta
- Code smell delta by smell family

Pillar alignment:

- Design quality / maintainability: structural improvement delta.
- Structural load: cognitive complexity.
- Intent adherence: requirements coverage.
- Readability: readability proxy.
- Structural debt hygiene: duplication + smells.

Additional metrics for future implementation are tracked separately in `docs/requirements/metrics-future.md`.

---

## RQ2 — Structural Improvement Effectiveness

**Null hypothesis H₀²**: structural improvement under supervised generation is not greater than under zero-shot generation.

**Procedure**:
1. Select 3-5 sets x 10 issues with fixed repository/issue anchoring.
2. For each issue, run supervised vs. zero-shot conditions under matched seeds.
3. Compute structural-violation counts before and after each generated change using the same pre-registered local strategy bundle and mapping profile.
4. Compute per-condition reduction rate `delta` using the pre-registered M-1 definition.
5. Apply Wilcoxon signed-rank test on paired `delta` values (supervised vs. baseline) over 30-50 pairs; report median improvement in percentage points.
6. Report secondary DVs with Holm correction for multiple comparisons.

**Why structural static analysis over BERTScore as primary**: BERTScore measures semantic similarity to a reference; it cannot distinguish between code that *looks* similar and code that actually improves structural quality. Static analysis counts are objective, tool-verifiable, and independent of LLM self-reporting.

---

## RQ3 — Verdict Robustness Across Prompt Variations

**Null hypothesis H₀³**: Verdict consistency ratio under supervised generation ≤ verdict consistency ratio under zero-shot generation.

**Procedure**:
1. Select **3-5 task sets**, each composed of 10 software engineering tasks anchored to a specific repository/issue pair.
2. For each anchored task, produce **10 human-authored paraphrases** that preserve the same repository/issue context and requested change:
   - Formal specification style ("The system shall…")
   - Casual bug report ("This thing breaks when…")
   - Imperative command ("Refactor X to do Y")
   - Passive description ("X is not working because…")
   - Non-native speaker phrasing (simplified vocabulary, direct translation patterns)
3. Run each paraphrase through the supervised agent and the zero-shot baseline while keeping repository, issue, code revision, and evaluation pipeline fixed.
4. Compute verdict consistency ratio = (trials agreeing with majority verdict) / 10 per anchored task.
5. Apply McNemar's test on paraphrase-level paired verdict agreement (supervised vs. baseline), and report the consistency-ratio gap descriptively per set.

**Paraphrase methodology**: internal paraphrase protocol (WIP).

---

## RQ4a - Supervisory Configuration Sensitivity

RQ4a remains part of the research. The qualification document
(*Quali_Doutorado_Andrey*, section 4.5.10, printed p. 134, Table 17; printed
p. 138, Table 21) compares supervisory strictness levels using verdict and
structural delta. Removing the current campaign conditions does not withdraw
that question.

**Effectiveness concerns generated code changes, not the judge's approval rate.**
A final judging-prompt setting can change a verdict, but cannot causally improve
the patch already generated. Rejudging a frozen patch is a judge-sensitivity
measurement, not evidence that supervision improves code.

**Intervention boundary (design, not implemented here):** the supervisor may
clarify or enrich the issue description supplied to the coding agent, provide
additional grounded clues, or halt/continue the supervised attempt. It must not
rewrite the generated patch itself or change the requested task. The coding
agent remains responsible for producing and revising code. Supplemental clues
must respect the same historical evidence cutoff and must not expose held-out
solutions or evaluation answers.

Define how low/medium/high differ in these permitted actions before enabling
the comparison. Do not equate the existing 0.2/0.5/0.8 prompt values with a
qualified intervention. Keep task/revision, model, verification requirements,
analyzer rules and resource budgets matched across conditions; differences in
actual resource use and halting are recorded outcomes.

Measure structural delta independently of the supervisor's verdict, alongside
verification outcomes, completion and halt reasons. Retain all assigned
attempts in accounting; do not silently drop halted attempts, assign missing
measurements a zero delta, or claim improvement from selected accepted patches.
The treatment of halted and unmeasurable attempts must be specified before
execution.

**Configuration:** retain the existing shared task YAMLs, campaign conditions,
runtime settings and frozen ledger. No separate strictness/policy file layer,
new study hierarchy or generated per-execution YAMLs is needed.

**Readiness:** RQ4a is retained, but its intervention is not operationalized.
The supplied campaign does not schedule it yet. Define the action criteria,
evidence provenance, outcome handling and analysis before enabling conditions
in the existing campaign. Track implementation in the
[roadmap](../requirements/roadmap.md#rq4a-intervention-design).

---

## RQ4 — Legacy-Corpus Effectiveness

**Null hypothesis H₀⁴**: On the legacy-only corpus, structural improvement under supervised generation is not greater than under prompt-only generation.

**Procedure**:
1. Curate **3-5 legacy sets**, each with 10 issues from repositories with structural debt indicators (age, low test coverage, and elevated code-smell/complexity burden).
2. For each issue, run supervised and prompt-only conditions as paired comparisons.
3. Run the same pre-registered local strategy bundle used in RQ2 and record structural delta per issue using the pre-registered M-1 definition.
4. Apply Wilcoxon signed-rank test on paired `delta` values over the legacy-only subset; report median improvement in percentage points and Cohen's d.
5. Compare the legacy-only effect size against the broader RQ2 corpus descriptively to determine whether legacy tasks appear more or less responsive to knowledge-base-guided supervision.
6. Report whether secondary structural metrics move in the same direction as primary structural-improvement deltas.

**Rationale**: RQ4 treats legacy software as a domain-focused subset of study subjects. This keeps the question distinct from RQ2 by asking whether the supervisor remains effective when evaluation is restricted to legacy codebases with known structural debt.

---

## Scope Exclusions

The following are explicitly **out of scope** for the primary study. They may
appear as future work:

| Exclusion | Reason |
|---|---|
| Full automated test execution (pass@k) | Requires runnable test harness per repository |
| Ontology vs. knowledge base comparison | Parallel OWL/RDF pipeline out of scope |
| Multi-language evaluation (Python, Java, TypeScript) | C# corpus sufficient for v1 claims; external validity threat noted |
| Longitudinal developer productivity study | Requires long-term organizational access and ethics approval |
| Prompt engineering ablation (CoT vs. ReAct vs. RAG) | Supervisor architecture is the artifact under study, not prompt technique |

---

## References


