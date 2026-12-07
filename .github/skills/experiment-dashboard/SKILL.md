---
name: experiment-dashboard
description: Generate, open and interact with this repository's experiment evidence dashboard. Use for reviewing findings, comparing metric directions and groups, filtering experiment executions, checking M-1 availability, or refreshing the dashboard from saved reports or an evidence matrix.
---

# Experiment evidence dashboard

Use the existing repository tooling, not a new visualization script or a Markdown-only substitute. This skill is repository-scoped.

## Select the evidence

1. Reuse an explicitly selected input folder or a previous dashboard's `manifest.json` input paths. If the intended cohort is ambiguous, ask which experiments to include.
2. Accept either:
   - One frozen evidence-matrix folder containing `matrix.json`.
   - One or more folders of saved full experiment reports, such as `reports` and `out\studies`.
3. Use a new output directory outside every input folder. Never overwrite historical experiment data or an existing dashboard. Do not select the entire repository when the report folders are known.
4. Preserve explicit `--grouping`, `--native-pilot` and `--collector-diagnostics` inputs where available. Do not invent classifications, scale values, source snapshots or native findings.

See the [CLI guide](../../../README.md#offline-evidence-dashboard-and-grouped-findings).

## Generate

Run from the repository root, using its Python environment:

```powershell
.\.venv\Scripts\python.exe -m src.experiments.evidence_dashboard --experiments-dir INPUT_FOLDER --output-dir NEW_OUTPUT_FOLDER
```

Replace the placeholder paths. Multiple report folders follow `--experiments-dir`; matrix mode takes one folder. For detailed grouping, pass the saved grouping JSON with `--grouping`. A sibling `java-pmd-pilot\pilot.json` is discovered automatically for an evidence matrix; other native pilots require `--native-pilot`.

The renderer embeds prebuilt React assets. It does not need a running server, CDN, Node process or network access. If the CLI reports missing/stale frontend assets:

1. Follow the [frontend build instructions](../../../README.md#dashboard-frontend-development).
2. Restore npm dependencies only if missing or their manifest/lockfile changed.
3. Run the frontend build and then rerun the dashboard command with a new output folder.
4. Surface build/input failures; never fall back to fabricated values or an older dashboard without saying so.

Generating a dashboard must not trigger new experiments, GitHub retrieval, model inference, analyzer execution, global installation or shared-host services.

## Open and interact

1. Discover the available browser tools if they are not loaded.
2. Reuse a known shared browser page when possible; navigate it to the generated `dashboard.html` file URI. No HTTP server is needed.
3. Select the **Findings** tab for review. The URL fragment `#findings` opens it directly.
4. Use **Cohort language** and **Cohort verification** to define the visible cohort.
5. In Findings, adjust **Grouping**, **Indicator** and **Weighting**. Review report counts alongside issue counts and equal-issue fractions.
6. Click a chart segment or group name to inspect its underlying reports. Clear the drill-down before drawing conclusions about the whole cohort.
7. Review native measurements separately. A zero finding count is not an unavailable measurement or an M-1 score.
8. Use **Experiments** for issue-cluster versus individual-execution review. Export the current chart or selected-report CSV when requested.

Do not claim the page is visible/focused just because navigation succeeded. If an inactive browser page prevents a stability-waiting scroll, use a browser-supported DOM scroll or provide the direct dashboard link rather than starting duplicate servers.

## Validate and report

- Check the generated manifest, cohort sizes and source hashes. A changed input folder can legitimately change the cohort; do not silently reuse the previous counts.
- For UI changes, run the focused Python tests and frontend type-check/build/tests; exercise tab switching, cohort filters, drill-downs, empty states and downloads in the browser.
- Distinguish all-outcome from strict-pass views. Report excluded exact copies and known attempts without full reports.
- Do not equate reports with independent candidates. Keep issue/repository clustering and incompatible measurement scopes/protocols visible.
- Complexity and readability proxies are not qualified M-1 components. Recorded M-1 availability is not independent scientific endorsement.
- File-order diagnostics demonstrate a collector artifact only in the checked, hash-matched subset.
- Growth and verification are post-generation descriptors, not proof of causation. Unknown repository size, issue clarity, maintainer activity or independent quality judgments remain unknown.
- Return the interactive dashboard link and a concise evidence-backed summary. Markdown/JSON/CSV outputs are supplementary, not the primary review experience.
