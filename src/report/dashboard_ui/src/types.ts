export type Metric = "cognitive_complexity" | "cyclomatic_complexity" | "readability_proxy" | "buse_weimer";
export type Direction = "increased" | "unchanged" | "decreased" | "missing";
export type Dimension = "language" | "task_family" | "growth_group" | "verification" |
  "candidate_change_scope" | "snapshot_status" | "protocol" | "issue";

export interface Case {
  case_id: string;
  execution_id: string | null;
  report_sha256: string;
  issue: string;
  repository: string;
  language: string;
  task_family: string;
  growth_group: string;
  verification: string;
  candidate_change_scope: string;
  snapshot_status: string;
  protocol: string;
  deltas: Partial<Record<Metric, number | null>>;
  m1_before: number | null;
  m1_after: number | null;
  corpus_slot?: string | null;
  latest_attempt_status?: string | null;
  latest_attempt_id?: string | null;
  report_origin?: "latest_attempt" | "previous_completed" | "historical_fallback" | null;
  report_is_latest_attempt?: boolean;
  report_path?: string | null;
  metric_replay?: string | null;
  reported_scope?: string;
  measurement_extent?: string;
  source_scope_policy_sha256?: string | null;
  scope_deltas?: Record<string, Partial<Record<Metric, number | null>>>;
  scope_changes?: Record<string, { growth_group: string; unchanged: boolean | null }>;
  m1_scope?: string;
  active_scope?: string;
}

export interface NativeStage {
  status: string;
  rule_counts: Record<string, number> | null;
  sloc: number | null;
}

export interface NativePair {
  issue: string;
  execution_id: string;
  stages: Partial<Record<"before" | "after", NativeStage>>;
  source_role?: "production" | "test" | "auxiliary" | "unclassified" | "all_sources" | "unspecified";
  measurement_extent?: "selected_files" | "whole_project" | "unspecified";
  measurement_kind?: "native_rule_counts" | "operational_burden_counts";
}

export interface Group {
  group: string;
  reports: number;
  issues: number;
  counts: Record<Direction, number>;
  balanced: Record<Direction, number>;
}

export interface DashboardData {
  evidence: {
    cases: Case[];
    native_pairs: NativePair[];
    input_directory: string;
    input_format: string;
    diagnostics: string[];
    duplicates_excluded: string[];
    attempts_without_report: unknown[];
  };
  summary: {
    dimension_coverage: Record<string, number>;
    collector_diagnostic: { checked: number; order_sensitive: number } | null;
    limitations: string[];
  };
  charts: string[];
}
