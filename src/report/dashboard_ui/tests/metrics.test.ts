import assert from "node:assert/strict";
import test from "node:test";
import { completePair, csv, direction, groupCases, measurementScope, nativeDirection, selectedPairs, sourcePair, strictPass } from "../src/metrics.ts";
import type { Case, NativePair } from "../src/types.ts";

function row(id: string, issue: string, delta: number | null): Case {
  return {
    case_id: id, execution_id: id, report_sha256: id,
    issue, repository: "example/repo", language: "java", task_family: "repair",
    growth_group: "growth", verification: "pass/pass", candidate_change_scope: "unknown",
    snapshot_status: "verified", protocol: "unknown", deltas: { cyclomatic_complexity: delta },
    m1_before: null, m1_after: null,
  };
}
const pair: NativePair = {
  issue: "https://github.com/example/repo/issues/1", execution_id: "1",
  stages: {
    before: { status: "collected_not_construct_qualified", rule_counts: { Rule: 0 }, sloc: 10 },
    after: { status: "collected_not_construct_qualified", rule_counts: { Rule: 0 }, sloc: 10 },
  },
};

test("scope switching never substitutes mixed metrics or mismatched M-1 and growth", () => {
  const measured: Case = {
    ...row("1", "one", 20), reported_scope: "all_sources",
    scope_deltas: { production: { cyclomatic_complexity: 0 }, test: { cyclomatic_complexity: 20 } },
    scope_changes: {
      production: { growth_group: "net_zero", unchanged: true },
      test: { growth_group: "growth", unchanged: false },
    },
    m1_scope: "production", m1_before: .4, m1_after: .3,
  };
  assert.equal(measurementScope(measured, "production").deltas.cyclomatic_complexity, 0);
  assert.equal(measurementScope(measured, "production").growth_group, "net_zero");
  assert.equal(measurementScope(measured, "production").m1_after, .3);
  assert.equal(measurementScope(measured, "test").m1_after, null);
  assert.equal(measurementScope(measured, "reported").m1_after, null);
  assert.equal(measurementScope(measured, "reported").deltas.cyclomatic_complexity, 20);
  const legacy = measurementScope(row("2", "two", 7), "production");
  assert.equal(direction(legacy.deltas.cyclomatic_complexity), "missing");
  assert.equal(legacy.growth_group, "unknown");
});
test("issue weighting matches Python policy and includes missing observations", () => {
  const rows = [row("1", "one", 1), row("2", "one", null), row("3", "two", -1)];
  const group = groupCases(rows, "language", "cyclomatic_complexity")[0];
  assert.deepEqual(group.counts, { increased: 1, unchanged: 0, decreased: 1, missing: 1 });
  assert.equal(group.balanced.increased, .25);
  assert.equal(group.balanced.missing, .25);
  assert.equal(group.balanced.decreased, .5);
});
test("missing and observed zero remain different directions", () => {
  assert.equal(direction(null), "missing");
  assert.equal(direction(undefined), "missing");
  assert.equal(direction(0), "unchanged");
  assert.equal(direction(1e-12), "unchanged");
  assert.equal(direction(2e-12), "increased");
});
test("trained readability is grouped separately from the legacy proxy", () => {
  const measured = row("1", "one", 0);
  measured.deltas = { buse_weimer: -.2, readability_proxy: .3 };
  const missing = row("2", "two", 0);
  assert.deepEqual(groupCases([measured, missing], "language", "buse_weimer")[0].counts,
    { increased: 0, unchanged: 0, decreased: 1, missing: 1 });
  assert.deepEqual(groupCases([measured, missing], "language", "readability_proxy")[0].counts,
    { increased: 1, unchanged: 0, decreased: 0, missing: 1 });
});
test("a retained older pass is not a pass of the latest attempt", () => {
  const current = row("1", "one", 0);
  const historical = { ...row("2", "two", 0), report_is_latest_attempt: false };
  assert.equal(strictPass(current), true);
  assert.equal(strictPass(historical), false);
  assert.equal(historical.verification, "pass/pass");
});
test("validated archival source recovery does not promote historical verification", () => {
  const recovered: Case = {
    ...row("1", "one", 0), snapshot_status: "archived_final_overlay_hash_validated",
    report_origin: "historical_fallback", report_is_latest_attempt: false,
  };
  assert.equal(sourcePair(recovered), true);
  assert.equal(strictPass(recovered), false);
  assert.equal(sourcePair({ ...recovered, snapshot_status: "archive_unverified" }), false);
});
test("native zeros are observed but inventory mismatch is unavailable", () => {
  assert.equal(nativeDirection(pair), "unchanged");
  const mismatch: NativePair = { ...pair, stages: { ...pair.stages, after: { status: "collected", rule_counts: { Other: 0 }, sloc: 10 } } };
  assert.equal(completePair(mismatch), false);
  assert.equal(nativeDirection(mismatch), "unavailable");
});
test("failed native stages cannot become clean measurements", () => {
  const failure: NativePair = { ...pair, stages: { ...pair.stages, after: { status: "failed", rule_counts: null, sloc: null } } };
  assert.equal(nativeDirection(failure), "unavailable");
  assert.equal(completePair({ ...pair, stages: { before: pair.stages.before } }), false);
});
test("native cohort requires both execution identity and issue", () => {
  assert.equal(selectedPairs([row("1", pair.issue, 0)], [pair]).length, 1);
  assert.equal(selectedPairs([row("1", "another issue", 0)], [pair]).length, 0);
});
test("declared native scope and extent cannot leak into a different source view", () => {
  const native: NativePair = { ...pair, source_role: "production", measurement_extent: "whole_project" };
  const source: Case = { ...row("1", pair.issue, 0), measurement_extent: "whole_project" };
  assert.equal(selectedPairs([measurementScope(source, "production")], [native]).length, 1);
  assert.equal(selectedPairs([measurementScope(source, "test")], [native]).length, 0);
  assert.equal(selectedPairs([measurementScope({ ...source, measurement_extent: "selected_files" }, "production")], [native]).length, 0);
});
test("native-derived burden is not labeled as a number of rule findings", () => {
  const burden: NativePair = { ...pair, measurement_kind: "operational_burden_counts",
    stages: { ...pair.stages, after: { status: "collected", rule_counts: { Rule: 3 }, sloc: 10 } } };
  assert.equal(nativeDirection(burden), "more burden");
  assert.equal(nativeDirection({ ...burden, measurement_kind: "native_rule_counts" }), "more findings");
});
test("review CSV preserves missing cells and escapes formulas and quotes", () => {
  assert.equal(csv([["=formula", '"quoted"', null, -2]]), '"\'=formula","""quoted""",,"-2"');
});
