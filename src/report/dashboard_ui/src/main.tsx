import { Component, useEffect, useId, useMemo, useRef, useState } from "react";
import type { KeyboardEvent, ReactNode, RefObject } from "react";
import { createRoot } from "react-dom/client";
import {
  completePair, csv, dimensions, direction, directions, groupCases, issueLabel,
  label, measurementScope, metricNames, metrics, nativeDirection, selectedPairs, sourcePair, strictPass, tally,
} from "./metrics.ts";
import type { Case, DashboardData, Dimension, Direction, Group, Metric, NativePair } from "./types.ts";
import "./styles.css";

const colors = { increased: "#efb66c", unchanged: "#71849d", decreased: "#ad9dff", missing: "#344258" };
const tabs = ["overview", "findings", "experiments"] as const;
type Tab = typeof tabs[number];
const tabName = (tab: Tab) => tab[0].toUpperCase() + tab.slice(1);
const format = (value: number | null | undefined) => value == null ? "Not measured" : Number.isInteger(value) ? String(value) : value.toPrecision(5);

function Panel({ title, note, children, className = "" }: { title: string; note?: string; children: ReactNode; className?: string }) {
  return <section className={`panel ${className}`}><header className="panel-heading"><h2>{title}</h2>{note && <p>{note}</p>}</header>{children}</section>;
}

function Stat({ title, value, note, accent = false }: { title: string; value: ReactNode; note: string; accent?: boolean }) {
  return <article className={`stat ${accent ? "accent" : ""}`}><span>{title}</span><strong>{value}</strong><small>{note}</small></article>;
}

function Table({ headers, children, name }: { headers: string[]; children: ReactNode; name: string }) {
  return <div className="table-scroll"><table aria-label={name}><thead><tr>{headers.map(header => <th key={header}>{header}</th>)}</tr></thead><tbody>{children}</tbody></table></div>;
}

function Download({ text, filename, children }: { text: string; filename: string; children: ReactNode }) {
  const url = useMemo(() => URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" })), [text]);
  useEffect(() => () => URL.revokeObjectURL(url), [url]);
  return <a className="button subtle" href={url} download={filename}>{children}</a>;
}

function DownloadChart({ svg, filename }: { svg: RefObject<SVGSVGElement | null>; filename: string }) {
  return <button className="button subtle" onClick={() => {
    if (!svg.current) throw new Error("The requested chart is not mounted.");
    const snapshot = svg.current.cloneNode(true);
    if (!(snapshot instanceof SVGSVGElement)) throw new Error("The requested chart is not an SVG.");
    snapshot.setAttribute("font-family", "Segoe UI, Arial, sans-serif");
    const url = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(snapshot)], { type: "image/svg+xml;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url; link.download = filename; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }}>Export SVG</button>;
}

function Legend() {
  return <div className="legend">{directions.map(name => <span key={name}><i style={{ background: colors[name] }} />{label(name)}</span>)}</div>;
}

function DirectionChart({ rows, balanced = false, onSelect, filename = "directions.svg", context = "" }: {
  rows: Group[]; balanced?: boolean; onSelect?: (group: string, value: Direction) => void; filename?: string; context?: string;
}) {
  const svg = useRef<SVGSVGElement>(null), id = useId();
  const max = balanced ? 100 : Math.max(1, ...rows.map(row => row.reports));
  const height = Math.max(130, 65 + rows.length * 52);
  return <><div className="chart-scroll"><svg ref={svg} viewBox={`0 0 1000 ${height}`} role="img" aria-labelledby={id}>
    <title id={id}>Numeric metric directions, {balanced ? "equal issue weighting" : "report counts"}{context && ` / ${context}`}</title>
    <rect width="1000" height={height} fill="#111a28" />
    {context && <text x="22" y="13" fill="#94a7c2" fontSize="10">{context}</text>}
    {!rows.length && <text x="24" y="65" fill="#a5b4ca">No records in this cohort.</text>}
    {rows.map((row, index) => {
      let x = 330;
      const y = 24 + index * 52;
      return <g key={row.group}><text x="22" y={y + 22} fill="#dbe4f3" fontSize="13"><title>{row.group}</title>{label(row.group).slice(0, 38)}{row.group.length > 38 ? "..." : ""}</text>
        {directions.map(name => {
          const value = balanced ? row.balanced[name] * 100 : row.counts[name], width = value / max * 440, left = x;
          x += width;
          if (!value) return null;
          const activate = () => onSelect?.(row.group, name);
          return <rect key={name} x={left} y={y + 3} width={width} height="28" rx="3" fill={colors[name]}
            role={onSelect ? "button" : undefined} tabIndex={onSelect ? 0 : undefined}
            aria-label={`${row.group}: ${row.counts[name]} ${name}`} onClick={activate}
            onKeyDown={event => { if (onSelect && ["Enter", " "].includes(event.key)) { event.preventDefault(); activate(); } }}>
            <title>{name}: {row.counts[name]} reports; {(row.balanced[name] * 100).toFixed(1)}% with equal issue weighting</title>
          </rect>;
        })}
        <text x="795" y={y + 22} fill="#a5b4ca" fontSize="12">{row.reports} reports / {row.issues} issues</text></g>;
    })}
    <text x="330" y={height - 10} fill="#94a7c2" fontSize="11">{balanced ? "Within-issue fractions averaged equally; missing values included" : "Report counts; repeated issues are not independent samples"}</text>
  </svg></div><div className="chart-footer"><Legend /><DownloadChart svg={svg} filename={filename} /></div></>;
}

function CountChart({ rows, title }: { rows: { name: string; value: number; note: string }[]; title: string }) {
  const id = useId(), svg = useRef<SVGSVGElement>(null), max = Math.max(1, ...rows.map(row => row.value));
  const height = 50 + rows.length * 56;
  return <><div className="chart-scroll"><svg ref={svg} viewBox={`0 0 760 ${height}`} role="img" aria-labelledby={id}>
    <title id={id}>{title}</title><rect width="760" height={height} fill="#111a28" />
    {rows.map((row, index) => <g key={row.name}><text x="22" y={40 + index * 56} fill="#dbe4f3" fontSize="13">{row.name}</text>
      <rect x="260" y={22 + index * 56} width={row.value / max * 280} height="24" rx="4" fill="#6bd8c5" />
      <text x="560" y={40 + index * 56} fill="#dbe4f3" fontSize="15">{row.value}</text>
      <text x="260" y={63 + index * 56} fill="#94a7c2" fontSize="11">{row.note}</text></g>)}
  </svg></div><div className="chart-footer"><span className="muted">Availability, not a quality score.</span><DownloadChart svg={svg} filename={`${title.replaceAll(" ", "-")}.svg`} /></div></>;
}

function PairedChart({ rows, title }: { rows: { id: string; name: string; before: number | null; after: number | null }[]; title: string }) {
  const svg = useRef<SVGSVGElement>(null), id = useId();
  const max = Math.max(1, ...rows.flatMap(row => [row.before ?? 0, row.after ?? 0])), height = Math.max(120, rows.length * 76 + 60);
  return <><div className="chart-scroll"><svg ref={svg} viewBox={`0 0 960 ${height}`} role="img" aria-labelledby={id}>
    <title id={id}>{title}</title><rect width="960" height={height} fill="#111a28" />
    {rows.map((row, index) => {
      const y = 36 + index * 76;
      return <g key={row.id}><text x="22" y={y + 20} fill="#dbe4f3" fontSize="13"><title>{row.id}</title>{row.name}</text>
        {(["before", "after"] as const).map((stage, offset) => <g key={stage}>
          <rect x="300" y={y + offset * 24} width={(row[stage] ?? 0) / max * 420} height="17" rx="3" fill={stage === "before" ? "#6bd8c5" : "#ad9dff"} />
          <text x={row[stage] === null ? 300 : 732} y={y + 14 + offset * 24} fill={row[stage] === null ? "#a5b4ca" : "#dbe4f3"} fontSize="12">{row[stage] === null ? "Unavailable" : row[stage]}</text>
        </g>)}
        <text x="820" y={y + 24} fill="#efb66c" fontSize="13">{row.before === null || row.after === null ? "N/A" : `Delta ${row.after - row.before >= 0 ? "+" : ""}${row.after - row.before}`}</text></g>;
    })}
    {!rows.length && <text x="22" y="60" fill="#a5b4ca">No native records in this cohort.</text>}
  </svg></div><div className="chart-footer"><div className="legend"><span><i style={{ background: "#6bd8c5" }} />Before</span><span><i style={{ background: "#ad9dff" }} />After</span></div><DownloadChart svg={svg} filename="native-comparison.svg" /></div></>;
}

function CaseLink({ row }: { row: Case }) {
  return <><a href={row.issue}>{issueLabel(row.issue)}</a><small className="subtext">{row.execution_id ?? row.case_id.slice(0, 12)}</small>{row.corpus_slot && <small className="subtext">Slot {row.corpus_slot}</small>}</>;
}

function ReportTable({ cases, metric }: { cases: Case[]; metric: Metric }) {
  const [sort, setSort] = useState("descending");
  const tracked = cases.some(row => row.corpus_slot);
  const ordered = [...cases].sort((a, b) => {
    const av = a.deltas[metric], bv = b.deltas[metric];
    if (av == null) return bv == null ? 0 : 1;
    if (bv == null) return -1;
    return sort === "descending" ? bv - av : av - bv;
  });
  const exportRows = [
    ["issue", "execution_id", "language", "task", "verification", metric, "m1_before", "m1_after", "corpus_slot", "latest_attempt_status", "report_origin", "report_path", "metric_replay", "source_scope", "measurement_extent", "source_scope_policy_sha256"],
    ...ordered.map(row => [row.issue, row.execution_id, row.language, row.task_family, row.verification, row.deltas[metric] ?? null, row.m1_before, row.m1_after, row.corpus_slot ?? null, row.latest_attempt_status ?? null, row.report_origin ?? null, row.report_path ?? null, row.metric_replay ?? null, row.active_scope ?? "unspecified", row.measurement_extent ?? "unspecified", row.source_scope_policy_sha256 ?? null]),
  ];
  return <><div className="toolbar"><label>Sort metric delta<select value={sort} onChange={event => setSort(event.target.value)}><option value="descending">Largest increase first</option><option value="ascending">Largest decrease first</option></select></label>
    <Download text={csv(exportRows)} filename="reviewed-reports.csv">Export selected reports</Download><span className="muted" role="status">{cases.length} matching reports</span></div>
    <Table name="Finding report details" headers={["Issue / execution", "Language", "Task", "Report build / tests", ...(tracked ? ["Latest attempt", "Metric source"] : []), "Proxy delta", "M-1 before / after"]}>
      {ordered.map(row => <tr key={row.case_id}><td><CaseLink row={row} /></td><td>{label(row.language)}</td><td>{label(row.task_family)}</td><td><span className={`badge ${strictPass(row) ? "teal" : ""}`}>{row.verification}</span></td>
        {tracked && <><td title={row.latest_attempt_id ?? ""}>{row.latest_attempt_status ?? "Not overlaid"}</td><td title={row.report_path ?? ""}>{label(row.report_origin ?? "not_overlaid")}{row.metric_replay && <small className="subtext">Metrics-only replay</small>}</td></>}
        <td className="numeric">{format(row.deltas[metric])}</td><td className={row.m1_before === null ? "missing" : "numeric"}>{row.m1_before === null ? "Not measured" : `${format(row.m1_before)} / ${format(row.m1_after)}`}</td></tr>)}
      {!ordered.length && <tr><td colSpan={tracked ? 8 : 6} className="empty">No reports match this selection.</td></tr>}
    </Table></>;
}

function NativeReview({ pairs }: { pairs: NativePair[] }) {
  const [requested, setRequested] = useState("rule:CyclomaticComplexity");
  const rules = [...new Set(pairs.flatMap(pair => Object.values(pair.stages).flatMap(stage => Object.keys(stage.rule_counts ?? {}))))].sort();
  const choices = [...rules.map(rule => `rule:${rule}`), "sloc"];
  const measure = choices.includes(requested) ? requested : choices[0];
  const rule = measure.slice(5);
  const contexts = [...new Set(pairs.filter(pair => pair.source_role && pair.source_role !== "unspecified")
    .map(pair => `${label(pair.source_role!)} / ${label(pair.measurement_extent ?? "unspecified")}`))];
  const context = contexts.join("; ");
  const values = (pair: NativePair): [number | null, number | null] => {
    if (!completePair(pair)) return [null, null];
    return measure === "sloc" ? [pair.stages.before!.sloc, pair.stages.after!.sloc] :
      [pair.stages.before!.rule_counts![rule] ?? null, pair.stages.after!.rule_counts![rule] ?? null];
  };
  return <Panel title="Native before / after" note="Matches the report drill-down, or the selected cohort when cleared. Declared analyzer scope only; zero findings, unavailable measurements and M-1 scores remain distinct.">
    <div className="toolbar"><label>Native measurement<select aria-label="Native measurement" value={measure} onChange={event => setRequested(event.target.value)}>
      {rules.map(name => <option value={`rule:${name}`} key={name}>{name}</option>)}<option value="sloc">Source lines (SLOC)</option></select></label>
      <span className="badge">Unqualified indicators</span>{context && <span className="badge">{context}</span>}</div>
    <PairedChart title={`${context ? context + ": " : ""}${measure === "sloc" ? "Native source lines" : rule}`} rows={pairs.map(pair => ({ id: pair.execution_id, name: issueLabel(pair.issue), before: values(pair)[0], after: values(pair)[1] }))} />
    <Table name="Native findings" headers={["Case", "Before", "After", "Count / burden vector", "Collection status"]}>
      {pairs.map(pair => <tr key={pair.execution_id}><td><a href={pair.issue}>{issueLabel(pair.issue)}</a><small className="subtext">{pair.execution_id}</small></td><td>{values(pair)[0] === null ? <span className="missing">Unavailable</span> : values(pair)[0]}</td>
        <td>{values(pair)[1] === null ? <span className="missing">Unavailable</span> : values(pair)[1]}</td><td>{nativeDirection(pair)}</td>
        <td className="muted">{pair.stages.before?.status ?? "missing"} / {pair.stages.after?.status ?? "missing"}</td></tr>)}
      {!pairs.length && <tr><td colSpan={5} className="empty">No native pilot records were supplied for this cohort.</td></tr>}
    </Table><p className="panel-note">Stable counts do not imply stable density or quality. Native rule coverage and mapping/severity/scale validity require independent review.</p>
  </Panel>;
}

function Findings({ cases, data }: { cases: Case[]; data: DashboardData }) {
  const [metric, setMetric] = useState<Metric>("cyclomatic_complexity");
  const [dimension, setDimension] = useState<Dimension>("task_family");
  const [balanced, setBalanced] = useState(false);
  const [selection, setSelection] = useState<{ dimension?: Dimension; group?: string; direction?: Direction } | null>(null);
  const groups = groupCases(cases, dimension, metric), strict = cases.filter(strictPass);
  const grew = cases.filter(row => row.growth_group === "growth"), pairs = selectedPairs(cases, data.evidence.native_pairs);
  const native = pairs.filter(completePair), stable = native.filter(pair => nativeDirection(pair) === "unchanged").length;
  const totals = tally(cases, metric), increases = tally(strict, metric).increased;
  const detail = cases.filter(row => (!selection?.dimension || row[selection.dimension] === selection.group) && (!selection?.direction || direction(row.deltas[metric]) === selection.direction));
  const distributions = metrics.map(name => ({
    group: metricNames[name], reports: cases.length, issues: new Set(cases.map(row => row.issue)).size,
    counts: tally(cases, name), balanced: groupCases(cases.map(row => ({ ...row, protocol: "all" })), "protocol", name)[0]?.balanced ?? { increased: 0, decreased: 0, unchanged: 0, missing: 0 },
  }));
  const clusterSizes = [...new Set(cases.map(row => row.issue))].map(issue => cases.filter(row => row.issue === issue).length);
  const diagnostic = data.summary.collector_diagnostic;
  return <><div className="section-intro"><div><span className="eyebrow">Interactive review</span><h1>Findings, not assumptions.</h1><p>Change the cohort, compare groups, then inspect the reports behind each numeric direction.</p></div><span className="badge amber">Exploratory evidence</span></div>
    <div className="stats">
      <Stat title="Selected proxy increases" value={`${totals.increased} / ${cases.length}`} note={`${metricNames[metric]} · raw numeric sign`} accent />
      <Stat title="Among strict passes" value={`${increases} / ${strict.length}`} note="Passing tests are not independent quality judgments" />
      <Stat title="Native count stability" value={`${stable} / ${native.length}`} note="Complete native finding vectors unchanged" />
      <Stat title="Largest issue cluster" value={`${Math.max(0, ...clusterSizes)} / ${cases.length}`} note="Repeated reports are not independent samples" />
    </div>
    <div className="insights"><article><span className="eyebrow">Verification</span><h3>Tests and proxies can disagree</h3><p>{increases} of {strict.length} strict-pass reports have a higher {metricNames[metric].toLowerCase()}. This does not establish unjustified maintenance cost.</p></article>
      <article><span className="eyebrow">Text growth</span><h3>Size is context, not a verdict</h3><p>{grew.length} selected reports grew in text lines; {tally(grew, metric).increased} show an increase in the selected proxy. This includes comments and blanks in the selected source scope, not syntax-aware SLOC.</p></article>
      <article><span className="eyebrow">Full-corpus diagnostic · not filtered</span><h3>Instrument behavior matters</h3><p>{diagnostic ? `${diagnostic.order_sensitive} of ${diagnostic.checked} checked cases changed cognitive scores when independent files were reordered without changing their contents.` : "No matched file-order diagnostic was supplied."} This is not a qualified M-1 effect.</p></article></div>
    <Panel title="Direction profile" note="Click a segment to review the matching reports. Increased/decreased describe numbers, not a unanimous quality verdict.">
      <DirectionChart rows={distributions} context={`${cases[0]?.active_scope ?? "unavailable"} / ${cases[0]?.measurement_extent ?? "unspecified"}`} onSelect={(name, sign) => { setMetric(metrics.find(item => metricNames[item] === name)!); setSelection({ direction: sign }); }} filename="proxy-direction-profile.svg" />
      <Table name="Direction summary" headers={["Indicator", "Increased", "Unchanged", "Decreased", "Missing"]}>{distributions.map(row => <tr key={row.group}><td>{row.group}</td>{directions.map(sign => <td key={sign}><button className="text-button" onClick={() => { setMetric(metrics.find(item => metricNames[item] === row.group)!); setSelection({ direction: sign }); }}>{row.counts[sign]}</button></td>)}</tr>)}</Table>
    </Panel>
    <Panel title="Patterns by group" note="Equal issue weighting averages within-issue direction fractions, including missing values. No pooled raw magnitudes or causal effects.">
      <div className="toolbar"><label>Grouping<select id="finding-dimension" value={dimension} onChange={event => { setDimension(event.target.value as Dimension); setSelection(null); }}>{dimensions.map(name => <option key={name} value={name}>{label(name)}</option>)}</select></label>
        <label>Indicator<select id="finding-metric" value={metric} onChange={event => { setMetric(event.target.value as Metric); setSelection(null); }}>{metrics.map(name => <option key={name} value={name}>{metricNames[name]}</option>)}</select></label>
        <label>Weighting<select id="finding-weighting" value={balanced ? "issues" : "reports"} onChange={event => setBalanced(event.target.value === "issues")}><option value="reports">Report counts</option><option value="issues">Equal issue weighting (%)</option></select></label></div>
      <DirectionChart rows={groups} context={`${metricNames[metric]} / ${cases[0]?.active_scope ?? "unavailable"} / ${cases[0]?.measurement_extent ?? "unspecified"}`} balanced={balanced} onSelect={(group, sign) => setSelection({ dimension, group, direction: sign })} filename={`groups-${dimension}-${metric}.svg`} />
      <Table name="Grouped directions" headers={["Group", "Reports", "Issues", "Increased", "Unchanged", "Decreased", "Missing", "Issue-balanced increase"]}>
        {groups.map(row => <tr key={row.group}><td><button className="text-button" onClick={() => setSelection({ dimension, group: row.group })}>{label(row.group)}</button></td><td>{row.reports}</td><td>{row.issues}</td>{directions.map(sign => <td key={sign}>{row.counts[sign]}</td>)}<td>{(row.balanced.increased * 100).toFixed(1)}%</td></tr>)}
        {!groups.length && <tr><td colSpan={8} className="empty">No groups in the selected cohort.</td></tr>}
      </Table>
    </Panel>
    <Panel title="Review the underlying reports" note={`${selection ? `${selection.group ? label(selection.group) + " / " : ""}${selection.direction ?? "all directions"}` : "All selected-cohort reports"} · ${metricNames[metric]}`}>
      {selection && <div className="toolbar"><span className="badge">Drill-down active</span><button className="button subtle" onClick={() => setSelection(null)}>Clear drill-down</button></div>}
      <ReportTable cases={detail} metric={metric} />
    </Panel>
    <NativeReview pairs={selectedPairs(detail, data.evidence.native_pairs)} />
    <Panel title="Evidence gaps" note="Full-corpus coding coverage; not changed by the cohort filters. Zero coverage is not zero defects.">
      <Table name="Evidence coverage" headers={["Dimension", "Coded / available records", "Status"]}>{Object.entries(data.summary.dimension_coverage).map(([name, count]) => <tr key={name}><td>{label(name)}</td><td>{count} / {data.evidence.cases.length}</td><td><span className={`badge ${count ? "" : "amber"}`}>{count ? "Available classification" : "Not coded"}</span></td></tr>)}</Table>
    </Panel>
  </>;
}

function Overview({ cases, data }: { cases: Case[]; data: DashboardData }) {
  const issues = new Set(cases.map(row => row.issue)), strict = cases.filter(strictPass), pairs = selectedPairs(cases, data.evidence.native_pairs);
  return <><div className="section-intro"><div><span className="eyebrow">Corpus overview</span><h1>Maintenance, measured carefully.</h1><p>A clear view of available evidence, native findings and the limits of each metric.</p></div><span className="badge">Offline / local data</span></div>
    <div className="stats"><Stat title="Saved reports" value={cases.length} note="Repeated runs included" accent /><Stat title="Issue clusters" value={issues.size} note={`${new Set(cases.map(row => row.repository)).size} repositories`} />
      <Stat title="Strict build + test passes" value={strict.length} note={`${new Set(strict.map(row => row.issue)).size} distinct issues`} /><Stat title="Recorded M-1 pairs" value={cases.filter(row => row.m1_before !== null && row.m1_after !== null).length} note="Availability, not the score itself" /></div>
    <div className="notice"><strong>Missing is not zero.</strong> Complexity/readability proxies and native rule counts are not qualified M-1 components. Snapshot metadata is retained; this viewer does not independently recheck Git or provide scientific endorsement.</div>
    {data.evidence.cases.some(row => row.corpus_slot) && <div className="notice"><strong>Latest-status corpus.</strong> {cases.filter(row => row.report_origin === "latest_attempt").length} latest-attempt reports; {cases.filter(row => row.report_origin === "previous_completed").length} prior completed reports; {cases.filter(row => row.report_origin === "historical_fallback").length} historical fallbacks. Older metrics do not describe an unfinished rerun. Strict passes include latest-attempt reports only.</div>}
    <div className="two-column"><Panel title="Corpus composition" note="Report counts are not independent sample sizes."><CountChart title="Corpus by language" rows={[...new Set(cases.map(row => row.language))].sort().map(language => ({ name: label(language), value: cases.filter(row => row.language === language).length, note: `${new Set(cases.filter(row => row.language === language).map(row => row.issue)).size} issue clusters` }))} /></Panel>
      <Panel title="Measurement readiness" note="The evidence chain stays explicit."><CountChart title="Measurement availability" rows={[
        { name: "Saved reports", value: cases.length, note: "Not all attempted executions" },
        { name: "Retained source pairs", value: cases.filter(sourcePair).length, note: "Captured hashes or saved matrix status" },
        { name: "Complete native pairs", value: pairs.filter(completePair).length, note: "Declared rule inventory and stage status" },
        { name: "Recorded M-1 pairs", value: cases.filter(row => row.m1_before !== null && row.m1_after !== null).length, note: "Missing measurements are never zero-filled" },
      ]} /></Panel></div>
    <Panel title="Interpretation guardrails" note="Use Findings for interactive group comparisons and report-level review."><ul className="guardrails">{data.summary.limitations.map(item => <li key={item}>{item}</li>)}</ul></Panel>
    <Panel title="Sources & exports" note="Original experiment sources remain unchanged.">
      <div className="exports"><a className="button" href="groups.csv">All grouped comparisons</a><a className="button subtle" href="evidence.json">Normalized evidence</a><a className="button subtle" href="findings.json">Findings data</a><a className="button subtle" href="manifest.json">Provenance</a><a className="button subtle" href="findings.md">Supplementary Markdown</a><a className="button subtle" href="THIRD_PARTY_LICENSES.txt">React licenses</a></div>
      <details><summary>Input paths, diagnostics & static exports</summary><code>{data.evidence.input_directory}</code><ul>{data.evidence.diagnostics.map(item => <li key={item}>{item}</li>)}</ul><p>{data.evidence.duplicates_excluded.length} exact report copies excluded. {data.evidence.attempts_without_report.length} retained attempt records without a full report.</p>
        <div className="exports">{data.charts.map(name => <a key={name} href={name} download>{name}</a>)}</div></details>
    </Panel></>;
}

function Inventory({ cases }: { cases: Case[] }) {
  const [query, setQuery] = useState(""), [level, setLevel] = useState("issue");
  const tracked = cases.some(row => row.corpus_slot);
  const selected = cases.filter(row => [row.issue, row.repository, row.execution_id ?? "", row.task_family, row.corpus_slot ?? "", row.latest_attempt_status ?? "", row.report_origin ?? ""].join(" ").toLowerCase().includes(query.toLowerCase().trim().replace(/^#/, "")));
  const groups = new Map<string, Case[]>();
  for (const row of selected) { const key = level === "issue" ? row.issue : row.case_id; const rows = groups.get(key) ?? []; rows.push(row); groups.set(key, rows); }
  return <><div className="section-intro"><div><span className="eyebrow">Experiment inventory</span><h1>Every report has context.</h1><p>Review issue clusters first; expand to individual executions without treating repetitions as independent samples.</p></div></div>
    <Panel title="Evidence inventory"><div className="toolbar"><label>Table level<select value={level} onChange={event => setLevel(event.target.value)}><option value="issue">Issue clusters</option><option value="report">Individual reports</option></select></label><label>Search experiments<input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="Repository, issue, task or execution" /></label><span className="muted" role="status">{groups.size} {level === "issue" ? "clusters" : "report rows"} / {selected.length} reports</span></div>
      <Table name="Experiment inventory" headers={["Issue / execution", "Language", "Task", "Reports", "Strict passes", "Source pairs", ...(tracked ? ["Latest attempt", "Metric source"] : []), "M-1"]}>
        {[...groups.values()].map(rows => { const row = rows[0], scored = rows.filter(item => item.m1_before !== null && item.m1_after !== null).length; return <tr key={level === "issue" ? row.issue : row.case_id}><td>{level === "report" ? <CaseLink row={row} /> : <a href={row.issue}>{issueLabel(row.issue)}</a>}</td>
          <td>{label(row.language)}</td><td>{[...new Set(rows.map(item => label(item.task_family)))].join(" / ")}</td><td>{rows.length}</td><td>{rows.filter(strictPass).length} / {rows.length}</td><td>{rows.filter(sourcePair).length} / {rows.length}</td>
          {tracked && <><td>{[...new Set(rows.map(item => item.latest_attempt_status ?? "Not overlaid"))].join(" / ")}</td><td>{[...new Set(rows.map(item => label(item.report_origin ?? "not_overlaid")))].join(" / ")}</td></>}
          <td className={!scored ? "missing" : "numeric"}>{level === "report" && scored ? `${format(row.m1_before)} / ${format(row.m1_after)}` : scored ? `${scored} recorded` : "Not measured"}</td></tr>; })}
        {!groups.size && <tr><td colSpan={tracked ? 9 : 7} className="empty">No matching records.</td></tr>}
      </Table>
    </Panel></>;
}

function App({ data }: { data: DashboardData }) {
  const [tab, setTab] = useState<Tab>(() => tabs.find(name => `#${name}` === location.hash) ?? "overview");
  const [language, setLanguage] = useState(""), [verification, setVerification] = useState("all");
  const [origin, setOrigin] = useState("");
  const scoped = data.evidence.cases.some(row => row.scope_deltas?.production);
  const [scope, setScope] = useState(scoped ? "production" : "reported");
  const extents = [...new Set(data.evidence.cases.map(row => row.measurement_extent ?? "unspecified"))].sort();
  const [extent, setExtent] = useState(extents.includes("whole_project") ? "whole_project" : extents[0]);
  const tracked = data.evidence.cases.some(row => row.corpus_slot);
  const cases = data.evidence.cases.filter(row => (row.measurement_extent ?? "unspecified") === extent && (!language || row.language === language) && (!origin || row.report_origin === origin) && (verification === "all" || strictPass(row) === (verification === "strict_pass"))).map(row => measurementScope(row, scope));
  useEffect(() => { const update = () => setTab(tabs.find(name => `#${name}` === location.hash) ?? "overview"); window.addEventListener("hashchange", update); return () => window.removeEventListener("hashchange", update); }, []);
  function activate(next: Tab) { setTab(next); location.hash = next; }
  function keyboard(event: KeyboardEvent<HTMLButtonElement>, current: Tab) {
    const index = tabs.indexOf(current);
    const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : event.key === "ArrowRight" ? (index + 1) % tabs.length : event.key === "ArrowLeft" ? (index + tabs.length - 1) % tabs.length : null;
    if (next !== null) { event.preventDefault(); activate(tabs[next]); document.getElementById(`tab-${tabs[next]}`)?.focus(); }
  }
  return <main><header className="topbar"><a className="brand" href="#overview" onClick={() => activate("overview")}><span className="brand-mark">e</span><span>EVIDENCE<span className="brand-light"> / LAB</span></span></a><span className="muted">Paper 02 <span className="divider">/</span> Legacy maintenance</span><span className="badge teal status-dot">Local data</span></header>
    <nav className="tabs" role="tablist" aria-label="Dashboard views">{tabs.map(name => <button key={name} id={`tab-${name}`} role="tab" aria-selected={tab === name} aria-controls={`panel-${name}`} tabIndex={tab === name ? 0 : -1} onClick={() => activate(name)} onKeyDown={event => keyboard(event, name)}>{tabName(name)}{name === "findings" && <span className="tab-dot" />}</button>)}</nav>
    <div className="cohort-bar"><span className="muted" role="status">Reviewing <strong>{cases.length}</strong> of {data.evidence.cases.length} saved reports</span><div className="cohort-controls"><label>Language<select aria-label="Cohort language" value={language} onChange={event => setLanguage(event.target.value)}><option value="">All languages</option>{[...new Set(data.evidence.cases.map(row => row.language))].sort().map(name => <option key={name} value={name}>{label(name)}</option>)}</select></label>
      <label>Verification<select aria-label="Cohort verification" value={verification} onChange={event => setVerification(event.target.value)}><option value="all">All outcomes</option><option value="strict_pass">Strict build + test passes</option><option value="other">Other outcomes</option></select></label>
      <label>Measurement scope<select aria-label="Cohort measurement scope" value={scope} onChange={event => setScope(event.target.value)}><option value="reported">Reported (historical scopes may mix sources)</option>{["production", "test", "all_sources", "auxiliary", "unclassified"].map(name => <option key={name} value={name}>{label(name)}{name === "production" ? " (primary)" : ""}</option>)}</select></label>
      <label>Extent<select aria-label="Cohort measurement extent" value={extent} onChange={event => setExtent(event.target.value)}>{extents.map(name => <option key={name} value={name}>{label(name)}</option>)}</select></label>
      {tracked && <label>Metric source<select aria-label="Cohort metric source" value={origin} onChange={event => setOrigin(event.target.value)}><option value="">All available reports</option><option value="latest_attempt">Latest attempt reports</option><option value="previous_completed">Prior completed reports</option><option value="historical_fallback">Historical fallback reports</option></select></label>}</div></div>
    <p className="notice">Source role and measurement extent are separate. Missing scoped evidence stays unavailable; historical mixed metrics are never substituted. Native pilot measurements retain their own declared scope.</p>
    <section id="panel-overview" role="tabpanel" aria-labelledby="tab-overview" hidden={tab !== "overview"}><Overview cases={cases} data={data} /></section>
    <section id="panel-findings" role="tabpanel" aria-labelledby="tab-findings" hidden={tab !== "findings"}><Findings key={`${extent}-${scope}`} cases={cases} data={data} /></section>
    <section id="panel-experiments" role="tabpanel" aria-labelledby="tab-experiments" hidden={tab !== "experiments"}><Inventory cases={cases} /></section>
    <footer><span>Exploratory development evidence. No causal effects or population estimates.</span><span>React components <span className="divider">/</span> Offline by design</span></footer>
  </main>;
}

class DashboardError extends Component<{ children: ReactNode }, { message: string | null }> {
  state: { message: string | null } = { message: null };
  static getDerivedStateFromError(error: Error) { return { message: error.message }; }
  componentDidCatch(error: Error) { console.error("Evidence dashboard failed:", error); }
  render() { return this.state.message ? <main><div className="notice"><h1>Dashboard could not render</h1><p>{this.state.message}</p><a href="evidence.json">Inspect the saved evidence</a></div></main> : this.props.children; }
}

const root = document.getElementById("root"), input = document.getElementById("dashboard-data");
if (!root || !input?.textContent) throw new Error("Dashboard root or embedded evidence is missing.");
const data: DashboardData = JSON.parse(input.textContent);
if (!Array.isArray(data.evidence?.cases) || !data.summary) throw new Error("Embedded dashboard evidence has an invalid shape.");
createRoot(root).render(<DashboardError><App data={data} /></DashboardError>);
