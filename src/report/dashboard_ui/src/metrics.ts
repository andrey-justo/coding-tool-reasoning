import type { Case, Dimension, Direction, Group, Metric, NativePair } from "./types.ts";

export const directions: Direction[] = ["increased", "unchanged", "decreased", "missing"];
export const metrics: Metric[] = ["cyclomatic_complexity", "cognitive_complexity", "readability_proxy", "buse_weimer"];
export const dimensions: Dimension[] = [
  "language", "task_family", "growth_group", "verification",
  "candidate_change_scope", "snapshot_status", "protocol", "issue",
];
export const metricNames: Record<Metric, string> = {
  cyclomatic_complexity: "Cyclomatic proxy",
  cognitive_complexity: "Cognitive proxy",
  readability_proxy: "Readability proxy",
  buse_weimer: "Buse-Weimer (trained model)",
};

export function measurementScope(row: Case, scope: string): Case {
  if (scope === "reported") {
    const sameM1 = !row.m1_scope || row.m1_scope === "reported" || row.m1_scope === row.reported_scope;
    return {
      ...row, active_scope: row.reported_scope ?? "unspecified",
      m1_before: sameM1 ? row.m1_before : null,
      m1_after: sameM1 ? row.m1_after : null,
    };
  }
  const changes = row.scope_changes?.[scope];
  return {
    ...row, active_scope: scope,
    deltas: row.scope_deltas?.[scope] ?? {},
    growth_group: changes?.growth_group ?? "unknown",
    m1_before: row.m1_scope === scope ? row.m1_before : null,
    m1_after: row.m1_scope === scope ? row.m1_after : null,
  };
}

export function direction(value: number | null | undefined): Direction {
  if (value === null || value === undefined) return "missing";
  if (Math.abs(value) <= 1e-12) return "unchanged";
  return value > 0 ? "increased" : "decreased";
}

export function tally(cases: Case[], metric: Metric): Record<Direction, number> {
  const result = { increased: 0, unchanged: 0, decreased: 0, missing: 0 };
  for (const row of cases) result[direction(row.deltas[metric])]++;
  return result;
}

export function groupCases(cases: Case[], dimension: Dimension, metric: Metric): Group[] {
  const buckets = new Map<string, Case[]>();
  for (const row of cases) {
    const bucket = buckets.get(row[dimension]) ?? [];
    bucket.push(row);
    buckets.set(row[dimension], bucket);
  }
  return [...buckets.entries()].sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0).map(([group, rows]) => {
    const byIssue = new Map<string, Case[]>();
    for (const row of rows) {
      const cluster = byIssue.get(row.issue) ?? [];
      cluster.push(row);
      byIssue.set(row.issue, cluster);
    }
    const balanced = { increased: 0, unchanged: 0, decreased: 0, missing: 0 };
    for (const cluster of byIssue.values()) {
      const counts = tally(cluster, metric);
      for (const name of directions) balanced[name] += counts[name] / cluster.length / byIssue.size;
    }
    return { group, reports: rows.length, issues: byIssue.size, counts: tally(rows, metric), balanced };
  });
}

export function completePair(pair: NativePair): boolean {
  const before = pair.stages.before, after = pair.stages.after;
  if (!before || !after || Object.keys(pair.stages).length !== 2) return false;
  if (![before, after].every(stage =>
    ["collected", "collected_not_construct_qualified"].includes(stage.status) && stage.rule_counts !== null
  )) return false;
  return JSON.stringify(Object.keys(before.rule_counts!).sort()) === JSON.stringify(Object.keys(after.rule_counts!).sort());
}

export function nativeDirection(pair: NativePair): string {
  if (!completePair(pair)) return "unavailable";
  const before = pair.stages.before!.rule_counts!, after = pair.stages.after!.rule_counts!;
  const changes = Object.keys(before).map(rule => after[rule] - before[rule]);
  if (changes.every(value => value === 0)) return "unchanged";
  if (changes.every(value => value >= 0)) return pair.measurement_kind === "operational_burden_counts" ? "more burden" : "more findings";
  if (changes.every(value => value <= 0)) return pair.measurement_kind === "operational_burden_counts" ? "less burden" : "fewer findings";
  return "mixed";
}

export function selectedPairs(cases: Case[], pairs: NativePair[]): NativePair[] {
  return pairs.filter(pair => cases.some(row =>
    row.execution_id === pair.execution_id && row.issue === pair.issue &&
    (!pair.source_role || pair.source_role === "unspecified" || pair.source_role === (row.active_scope ?? row.reported_scope)) &&
    (!pair.measurement_extent || pair.measurement_extent === "unspecified" || pair.measurement_extent === row.measurement_extent)
  ));
}

export function label(value: string): string {
  return value === "csharp" ? "C#" : value.replaceAll("_", " ");
}

export function issueLabel(issue: string): string {
  const parts = issue.split("/");
  return `${parts.at(-4)}/${parts.at(-3)}#${parts.at(-1)}`;
}

export function sourcePair(row: Case): boolean {
  return ["verified", "captured_hash_validated", "archived_final_overlay_hash_validated"].includes(row.snapshot_status);
}

export function strictPass(row: Case): boolean {
  return (!row.report_origin || row.report_origin === "latest_attempt") &&
    row.report_is_latest_attempt !== false && row.verification === "pass/pass";
}

export function csv(rows: (string | number | null)[][]): string {
  return rows.map(row => row.map(value => {
    if (value === null) return "";
    let text = String(value);
    if (typeof value === "string" && /^[=+\-@\t\r]/.test(text)) text = "'" + text;
    return `"${text.replaceAll('"', '""')}"`;
  }).join(",")).join("\r\n");
}
