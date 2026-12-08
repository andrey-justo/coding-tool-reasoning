from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from src.evaluation.metrics.source_scopes import scope_deltas


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _format_value(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.6f}"
    return str(value)


def _extract_verdict(judgement: Any) -> str:
    if isinstance(judgement, dict):
        return str(judgement.get("overall_verdict", "n/a"))
    return "n/a"


def _semantic_similarity_score(value: Any) -> Any:
    if isinstance(value, dict):
        return value.get("f1")
    return value


def _is_bounded_structural(protocol: dict[str, Any]) -> bool:
    version = protocol.get("metric_version", "legacy-density-v1")
    if version not in {"legacy-density-v1", "m1-bounded-v2"}:
        raise ValueError(f"Unsupported M-1 report metric version: {version}")
    return version == "m1-bounded-v2"


def metrics_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    original = report["metrics"]["original"]
    modified = report["metrics"]["modified"]
    delta = report["metrics"]["delta"]
    solid = ((report.get("metrics") or {}).get("design_quality") or {}).get(
        "solid_violation_delta"
    )

    req_original = _to_float(
        original["intent_adherence"]["requirements_coverage"].get("coverage")
    )
    req_modified = _to_float(
        modified["intent_adherence"]["requirements_coverage"].get("coverage")
    )

    rows: list[dict[str, Any]] = []

    structural = ((report.get("metrics") or {}).get("design_quality") or {}).get("structural") or {}
    if structural.get("status") == "ok":
        comparison = structural["comparison"]
        protocol = comparison["evidence"]["protocol"]
        bounded = _is_bounded_structural(protocol)
        score_unit = "bounded defect score [0,1]" if bounded else "severity-weighted findings / max(1, KLOC)"
        provenance = json.dumps({
            "source_role": structural.get("source_role", "reported"),
            "measurement_extent": structural.get("measurement_extent", "selected_files"),
            "source_scope_policy_sha256": structural.get("source_scope_policy_sha256"),
            "protocol_sha256": comparison["protocol_sha256"],
            "protocol_id": protocol["protocol_id"],
            "mapping_version": protocol["mapping_version"],
            "weights": protocol["weights"],
            "metric_version": protocol.get("metric_version", "legacy-density-v1"),
            "normalization": protocol.get("normalization"),
            "before": [
                {key: value for key, value in item.items() if key != "counts"}
                for item in comparison["evidence"]["before"]
            ],
            "after": [
                {key: value for key, value in item.items() if key != "counts"}
                for item in comparison["evidence"]["after"]
            ],
        }, sort_keys=True)
        rows.append({
            "dimension": "Structural quality",
            "metric": "M-1 V_struct (relative improvement delta)",
            "original": comparison["before"]["v_struct"],
            "modified": comparison["after"]["v_struct"],
            "delta": comparison["delta_struct"],
            "unit": f"score: {score_unit}; delta: ratio",
            "provenance": provenance,
        })
        rows.append({
            "dimension": "Structural quality",
            "metric": "M-1 absolute delta (after-before)",
            "original": comparison["before"]["v_struct"],
            "modified": comparison["after"]["v_struct"],
            "delta": comparison["delta_abs"],
            "unit": score_unit,
            "provenance": provenance,
        })
        for component in ("solid", "arch", "smell"):
            before = comparison["before"]["densities"][component]
            after = comparison["after"]["densities"][component]
            rows.append({
                "dimension": "Structural diagnostics (not primary)" if bounded else "Structural quality",
                "metric": f"M-1 raw {component} density (after-before delta)" if bounded else f"M-1 V_{component} density (after-before delta)",
                "original": before, "modified": after, "delta": after - before,
                "unit": "severity-weighted findings / max(1, KLOC)",
                "provenance": provenance,
            })
            if bounded:
                before_normalized = comparison["before"]["normalized_components"][component]
                after_normalized = comparison["after"]["normalized_components"][component]
                rows.append({
                    "dimension": "Structural quality",
                    "metric": f"M-1 normalized V_{component} (after-before delta)",
                    "original": before_normalized, "modified": after_normalized,
                    "delta": after_normalized - before_normalized,
                    "unit": "bounded component [0,1]",
                    "provenance": provenance,
                })
        if bounded:
            before_raw = comparison["before"]["raw_v_struct"]
            after_raw = comparison["after"]["raw_v_struct"]
            rows.append({
                "dimension": "Structural diagnostics (not primary)",
                "metric": "M-1 raw density composite (after-before delta)",
                "original": before_raw, "modified": after_raw, "delta": after_raw - before_raw,
                "unit": "severity-weighted findings / max(1, KLOC)",
                "provenance": provenance,
            })
        for name, sensitivity in comparison["sensitivity"].items():
            score_unit = (
                "bounded defect score [0,1]" if bounded else
                "findings / max(1, KLOC)" if name == "unweighted_severity" else
                "severity-weighted findings / file" if name == "per_file" else
                "severity-weighted findings / max(1, KLOC)"
            )
            rows.append({
                "dimension": "Structural sensitivity (not primary)",
                "metric": f"M-1 {name} (relative improvement delta)",
                "original": sensitivity["before"], "modified": sensitivity["after"],
                "delta": sensitivity["delta_struct"], "unit": f"score: {score_unit}; delta: ratio",
                "provenance": provenance,
            })

    if isinstance(solid, dict):
        rows.append(
            {
                "dimension": "Qualidade de design",
                "metric": "Delta de violacoes SOLID",
                "original": solid.get("violations_before"),
                "modified": solid.get("violations_after"),
                "delta": solid.get("delta"),
                "unit": "ratio",
            }
        )

    rows.extend(
        [
            {
                "dimension": "Complexidade",
                "metric": "Cognitive Complexity",
                "original": original["complexity"]["cognitive_complexity"],
                "modified": modified["complexity"]["cognitive_complexity"],
                "delta": delta["cognitive_complexity"],
                "unit": "score",
            },
            {
                "dimension": "Complexidade",
                "metric": "Complexidade Ciclomatica",
                "original": original["complexity"]["cyclomatic_complexity"],
                "modified": modified["complexity"]["cyclomatic_complexity"],
                "delta": delta["cyclomatic_complexity"],
                "unit": "score",
            },
            {
                "dimension": "Aderencia a intencao",
                "metric": "Similaridade semantica (CodeBERT)",
                "original": _semantic_similarity_score(
                    original["intent_adherence"].get("semantic_similarity_codebert")
                ),
                "modified": _semantic_similarity_score(
                    modified["intent_adherence"].get("semantic_similarity_codebert")
                ),
                "delta": None,
                "unit": "n/a",
            },
            {
                "dimension": "Aderencia a intencao",
                "metric": "Cobertura dos requisitos",
                "original": req_original,
                "modified": req_modified,
                "delta": req_modified - req_original,
                "unit": "ratio",
            },
            {
                "dimension": "Aderencia a intencao",
                "metric": "Taxa de testes aprovados",
                "original": _to_float(
                    original["intent_adherence"]["test_pass_rate"].get("rate")
                ),
                "modified": _to_float(
                    modified["intent_adherence"]["test_pass_rate"].get("rate")
                ),
                "delta": _to_float(
                    modified["intent_adherence"]["test_pass_rate"].get("rate")
                )
                - _to_float(original["intent_adherence"]["test_pass_rate"].get("rate")),
                "unit": "ratio",
            },
            {
                "dimension": "Legibilidade",
                "metric": "Buse-Weimer (model)" if "buse_weimer" in original["readability"] else "Legacy formatting heuristic (not Buse-Weimer)",
                "original": original["readability"].get("buse_weimer", original["readability"].get("buse_weimer_proxy")),
                "modified": modified["readability"].get("buse_weimer", modified["readability"].get("buse_weimer_proxy")),
                "delta": delta.get("buse_weimer", delta.get("buse_weimer_proxy")),
                "unit": "ratio",
            },
            {
                "dimension": "Legibilidade",
                "metric": "Avaliacao por LLM",
                "original": (original["readability"].get("llm_evaluation") or {}).get(
                    "score"
                ),
                "modified": (modified["readability"].get("llm_evaluation") or {}).get(
                    "score"
                ),
                "delta": None,
                "unit": "ratio",
            },
            *([{
                "dimension": "Legibilidade",
                "metric": "Buse-Weimer without comments (debug ablation; not M-1)",
                "original": original["readability"].get("without_comments_debug"),
                "modified": modified["readability"].get("without_comments_debug"),
                "delta": delta.get("without_comments_debug"),
                "unit": "ratio",
            }] if "buse_weimer" in original["readability"] else []),
        ]
    )

    scoped_before, scoped_after = original.get("source_scopes"), modified.get("source_scopes")
    if scoped_before or scoped_after:
        if not scoped_before or not scoped_after:
            raise ValueError("Source scopes must cover before and after.")
        scoped_delta = scope_deltas(scoped_before, scoped_after)
        for row in rows:
            if row["dimension"] in {"Complexidade", "Legibilidade"}:
                row["dimension"] += " (all sources; compatibility)"
        for scope in ("production", "test", "auxiliary", "unclassified"):
            for group, metric in (
                ("complexity", "cyclomatic_complexity"),
                ("complexity", "cognitive_complexity"),
                ("readability", "buse_weimer"),
            ):
                rows.append({
                    "dimension": f"Source scope: {scope}" + (" (primary)" if scope == "production" else ""),
                    "metric": metric,
                    "original": scoped_before["scopes"][scope][group].get(metric),
                    "modified": scoped_after["scopes"][scope][group].get(metric),
                    "delta": scoped_delta[scope][metric],
                    "unit": "ratio" if group == "readability" else "score",
                    "provenance": json.dumps({
                        "source_role": scope,
                        "measurement_extent": scoped_before["measurement_extent"],
                        "policy_sha256": scoped_before["policy_sha256"],
                        "unclassified": scoped_before["unclassified"],
                        "m1_component": False,
                    }, sort_keys=True),
                })

    pipeline = report["metrics"].get("pipeline")
    if pipeline:
        provenance = json.dumps({
            "metric_version": pipeline["metric_version"],
            "correctness_status": pipeline["correctness_status"],
            "historical_reference_status": pipeline["historical_reference_status"],
            "note": "Generated-change capture and historical overlap are not independent relevance/correctness metrics.",
        }, sort_keys=True)
        for name, value in pipeline["summary"].items():
            rows.append({
                "dimension": "Pipeline file lifecycle", "metric": name,
                "original": None, "modified": value, "delta": None,
                "unit": "ratio" if "capture" in name or "overlap" in name else "files",
                "provenance": provenance,
            })
        for name, value in pipeline["stage_seconds"].items():
            rows.append({
                "dimension": "Pipeline effort", "metric": f"{name} elapsed",
                "original": None, "modified": value, "delta": None,
                "unit": "seconds (nested stages must not be summed)",
                "provenance": provenance,
            })
        for item in pipeline["localization"]["strategies"]:
            rows.append({
                "dimension": "Pipeline effort",
                "metric": f"localizer strategy {item['name']} elapsed",
                "original": None, "modified": item["elapsed_seconds"], "delta": None,
                "unit": "seconds (scoring contribution within configured bundle)",
                "provenance": provenance,
            })
        rows.append({
            "dimension": "Pipeline effort", "metric": "runner processing elapsed",
            "original": None, "modified": pipeline.get("runner_processing_seconds"),
            "delta": None, "unit": "seconds (excludes report writing)",
            "provenance": provenance,
        })
        for name in ("baseline_source_text_bytes", "issue_text_bytes",
                     "reported_plan_prompt_bytes", "canonical_context_payload_bytes"):
            rows.append({
                "dimension": "Pipeline context", "metric": name,
                "original": None, "modified": pipeline["planning"][name],
                "delta": None, "unit": "UTF-8 bytes (not model tokens)",
                "provenance": provenance,
            })
    return rows


def write_file_trace_csv(csv_path: Path, files: list[dict[str, Any]]) -> None:
    columns = [
        "path", "localized", "localizer_rank", "localizer_score", "planned",
        "plan_step_ids", "requirement_ids", "plan_actions", "generation_attempted",
        "generation_elapsed_seconds", "reported_generation_prompt_bytes",
        "generation_error", "apply_outcome", "initial_changed", "repair_event_count",
        "repair_changed", "final_changed", "historical_changed", "baseline_status",
        "baseline_sha256", "initial_sha256", "final_sha256", "correctness_status",
        "final_source_available",
    ]
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for file in files:
            row = {key: file.get(key) for key in columns}
            row["repair_event_count"] = len(file["repair_events"])
            for key in ("plan_step_ids", "requirement_ids", "plan_actions"):
                row[key] = json.dumps(file[key], ensure_ascii=False)
            writer.writerow(row)


def write_csv_report(csv_path: Path, rows: list[dict[str, Any]]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["dimension", "metric", "original", "modified", "delta", "unit", "provenance"],
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def write_log_report(log_path: Path, log_lines: list[str]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("\n".join(log_lines) + "\n", encoding="utf-8")


def write_markdown_report(
    markdown_path: Path,
    report: dict[str, Any],
    rows: list[dict[str, Any]],
    json_path: Path,
    csv_path: Path,
    log_path: Path,
    file_trace_csv_path: Path | None = None,
) -> None:
    verdict = _extract_verdict(report["mcp"].get("judgement"))
    run_config = report.get("run_config", {})
    llm_cfg = run_config.get("llm", {})
    mcp_cfg = run_config.get("mcp_server", {})
    metrics_cfg = run_config.get("metrics", {})
    github_cfg = run_config.get("github", {})
    repair_cfg = run_config.get("auto_repair", {})

    lines: list[str] = []
    lines.append("# Relatorio de Execucao do Experimento")
    lines.append("")
    lines.append("## Resumo")
    lines.append("")
    lines.append(f"- Issue: {report['issue']['url']}")
    lines.append(f"- Titulo: {report['issue']['title']}")
    lines.append(f"- Repositorio alvo: {report['subject']['repo_path']}")
    structural = ((report.get("metrics") or {}).get("design_quality") or {}).get("structural") or {}
    if structural.get("status") == "ok":
        comparison = structural["comparison"]
        lines.append(f"- M-1 effectiveness: {comparison['effectiveness_verdict']}")
        lines.append(f"- M-1: {comparison['rationale']}")
        lines.append(f"- Registered protocol SHA-256: {comparison['protocol_sha256']}")
        protocol = comparison["evidence"]["protocol"]
        lines.append(f"- M-1 component weights: {json.dumps(protocol['weights'], sort_keys=True)}")
        if _is_bounded_structural(protocol):
            lines.append(f"- M-1 fixed normalization references: {json.dumps(protocol['normalization'], sort_keys=True)}")
            lines.append("- Raw counts/densities are diagnostic; M-1 components and scores are bounded to [0,1]. Relative improvement deltas are not bounded to [0,1].")
        else:
            lines.append("- M-1 legacy-density-v1: historical unbounded density score; not comparable with m1-bounded-v2.")
        lines.append("- M-1 mapping, instrument/version, ruleset, timestamps, scope and source hashes: retained in the JSON report.")
    elif structural:
        lines.append(f"- M-1: not-run ({structural['reason']})")
    execution_files = report["subject"].get("target_files") or []
    target_files = report["subject"].get("localizer", {}).get("selected_files", execution_files)
    if target_files:
        lines.append(
            f"- Arquivos-alvo selecionados pelo localizador: {len(target_files)}"
        )
        for file_path in target_files:
            lines.append(f"  - {file_path}")
    else:
        lines.append("- Arquivos-alvo selecionados pelo localizador: 0")
    if execution_files != target_files:
        lines.append(f"- Execution files including repair additions: {len(execution_files)}")
    candidate_source = report["subject"].get("candidate_source", "n/a")
    lines.append(f"- Universo de candidatos: {candidate_source}")
    candidate_paths = report["subject"].get("candidate_paths") or []
    if candidate_paths:
        lines.append(f"- Candidatos fornecidos ao localizador: {len(candidate_paths)}")
        for file_path in candidate_paths:
            lines.append(f"  - {file_path}")
    selected_details = {
        item.get("path"): item
        for item in (report["subject"].get("localizer", {}).get("details") or [])
        if isinstance(item, dict) and item.get("path")
    }
    if target_files:
        lines.append("- Evidência dos arquivos-alvo:")
        for file_path in target_files:
            details = selected_details.get(file_path) or {}
            reasons = details.get("reasons") or []
            lines.append(
                f"  - {file_path} "
                f"(score={details.get('score', 'n/a')}, "
                f"motivos={'; '.join(str(reason) for reason in reasons) or 'n/a'})"
            )
    lines.append(f"- Base ref: {report['subject']['base_ref']}")
    lines.append(f"- Head ref: {report['subject']['head_ref']}")
    lines.append(f"- Verdict MCP: {verdict}")
    lines.append("")
    localizer = report["subject"].get("localizer") or {}
    if localizer:
        lines.append("## Localizer")
        lines.append("")
        lines.append(f"- Strategies loaded: {localizer.get('strategy_count', 'n/a')}")
        lines.append(
            f"- Candidate source: {report['subject'].get('candidate_source', 'n/a')}"
        )
        details = localizer.get("details") or []
        if details:
            lines.append("- Top localized candidates:")
            for item in details[:5]:
                if not isinstance(item, dict):
                    continue
                lines.append(
                    f"  - {item.get('path', 'n/a')} (score={item.get('score', 'n/a')})"
                )
        lines.append("")

    pipeline = (report.get("metrics") or {}).get("pipeline")
    if pipeline:
        lines.append("## Pipeline file lifecycle")
        lines.append("")
        lines.append("- Changed is not corrected: no independent per-file correctness labels are inferred.")
        lines.append("- Verification is block-level. Historical changes are an incomplete relevance proxy.")
        lines.append(f"- Historical reference: {pipeline['historical_reference_status']}")
        lines.append(f"- Localizer snapshot: {pipeline['localization']['scope_status']}")
        lines.append("- UTF-8 byte counts are not model tokens; token usage remains unavailable.")
        lines.append("")
        lines.append("| File | Localized | Planned | Generation attempted | Repair events | Final changed | Historical changed |")
        lines.append("|---|---|---|---|---:|---|---|")
        for file in pipeline["files"]:
            path = file["path"].replace("|", "\\|")
            values = [
                file["localized"], file["planned"], file["generation_attempted"],
                len(file["repair_events"]), file["final_changed"], file["historical_changed"],
            ]
            lines.append(f"| {path} | " + " | ".join(_format_value(value) for value in values) + " |")
        lines.append("")
        lines.append("### Stage timings")
        lines.append("")
        lines.append("- Scoring contributions, total localization, verification calls and repair durations overlap; do not sum nested timings.")
        for name, seconds in pipeline["stage_seconds"].items():
            lines.append(f"- {name}: {_format_value(seconds)} seconds")
        lines.append("")
    lines.append("## Configuracoes da Execucao")
    lines.append("")
    lines.append(f"- GitHub API base: {github_cfg.get('api_base', 'n/a')}")
    lines.append(f"- GitHub autenticado: {github_cfg.get('authenticated', 'n/a')}")
    lines.append(
        f"- PR detectado automaticamente: {github_cfg.get('detected_pr', 'n/a')}"
    )
    lines.append(f"- LLM model: {llm_cfg.get('model', 'n/a')}")
    lines.append(f"- LLM endpoint: {llm_cfg.get('endpoint', 'n/a')}")
    lines.append(f"- LLM temperature: {llm_cfg.get('temperature', 'n/a')}")
    lines.append(f"- LLM seed: {llm_cfg.get('seed', 'n/a')}")
    lines.append(f"- LLM notes: {llm_cfg.get('notes', 'n/a')}")
    lines.append(f"- MCP command: {mcp_cfg.get('command', 'n/a')}")
    lines.append(f"- MCP args: {mcp_cfg.get('args', 'n/a')}")
    lines.append(
        f"- Metrics semantic scorer: {metrics_cfg.get('semantic_similarity_model', 'n/a')}"
    )
    lines.append("")
    lines.append("## Artefatos")
    lines.append("")
    lines.append(f"- JSON detalhado: {json_path}")
    lines.append(f"- CSV de metricas: {csv_path}")
    if file_trace_csv_path is not None:
        lines.append(f"- [Per-file lifecycle CSV]({file_trace_csv_path.as_posix()})")
    lines.append(f"- Log de execucao: {log_path}")
    lines.append("")
    lines.append("## Logs e Ferramentas MCP")
    lines.append("")
    tool_names = report["mcp"].get("tool_names", [])
    lines.append(
        f"- Ferramentas registradas: {', '.join(tool_names) if tool_names else 'n/a'}"
    )
    discussion = report["issue"].get("discussion") or {}
    plan = report["mcp"].get("plan") or {}
    if discussion:
        lines.append("")
        lines.append("### Evidencias da issue e descoberta de NFRs")
        lines.append("")
        lines.append(f"- Fingerprint: `{discussion.get('fingerprint')}`")
        lines.append(
            f"- Corte historico: {discussion.get('cutoff') or 'nao configurado'}"
        )
        lines.append(
            f"- Comentarios coletados: {discussion.get('fetched_comments', 0)}; "
            f"omitidos: {discussion.get('omitted_comments', 0)}; "
            f"blocos omitidos: {discussion.get('omitted_blocks', 0)}"
        )
        for note in discussion.get("notes") or []:
            lines.append(f"  - {note}")
        for evidence in discussion.get("evidence") or []:
            lines.append(
                f"- Fonte `{evidence.get('source_id')}`: "
                f"{evidence.get('url') or 'URL indisponivel'}; "
                f"autor={evidence.get('author') or 'desconhecido'}; "
                f"atualizado={evidence.get('updated_at') or 'desconhecido'}"
            )
    if plan.get("issue_summary"):
        lines.append("")
        lines.append("### Resumo e plano fundamentado")
        lines.append("")
        lines.append(f"- Origem dos NFRs: {plan.get('nfr_discovery_source')}")
        for discovery in plan.get("nfr_discovery") or []:
            lines.append(
                f"- NFR descoberto `{discovery.get('nfr_id')}`: "
                f"{discovery.get('rationale')} "
                f"(fontes: {', '.join(discovery.get('evidence_ids') or [])})"
            )
        lines.append(
            f"- Foco apos expansao pela KB: {', '.join(plan.get('nfr_focus') or [])}"
        )
        for category, claims in plan["issue_summary"].items():
            lines.append(f"- {category}:")
            for claim in claims:
                requirement = claim.get("requirement_id")
                lines.append(
                    f"  - {requirement + ': ' if requirement else ''}{claim.get('text')} "
                    f"(fontes: {', '.join(claim.get('evidence_ids') or [])})"
                )
                if claim.get("acceptance_check"):
                    lines.append(f"    - Aceite: {claim['acceptance_check']}")
        for step in plan.get("implementation_plan") or []:
            lines.append(
                f"- `{step.get('step_id')}`: {step.get('action')} "
                f"`{step.get('target_file')}::{step.get('symbol')}` "
                f"(linhas base {step.get('start_line')}-{step.get('end_line')}); "
                f"requisitos={', '.join(step.get('requirement_ids') or [])}; "
                f"dependencias={', '.join(step.get('depends_on') or []) or 'nenhuma'}"
            )
            for check in step.get("validation") or []:
                lines.append(f"  - Validacao: {check}")
        lines.append("")
    reviews = plan.get("implementation_plan_reviews") or []
    if reviews:
        policy = plan.get("semantic_review_policy")
        lines.append(f"- Politica de revisao semantica: {policy}")
        for index, review in enumerate(reviews, start=1):
            scope = "atual" if index == len(reviews) else "historico"
            lines.append(
                f"  - Revisao {index} ({scope}): aprovada={review.get('approved')}; "
                f"{review.get('rationale')}"
            )
            for concern in review.get("concerns") or []:
                lines.append(f"    - Ressalva: {concern}")
        if policy == "advisory" and not reviews[-1].get("approved"):
            lines.append(
                "- Execucao autonoma com ressalvas; o parecer nao aprova o resultado final."
            )
    lines.append(f"- Build status: {report['testability_gate']['build_status']}")
    lines.append(f"- Test status: {report['testability_gate']['test_status']}")
    lines.append(f"- Justificativa gate: {report['testability_gate']['reason']}")
    build = (report.get("verification") or {}).get("build") or {}
    for stage in build.get("stages") or []:
        lines.append(
            f"  - Etapa de build {stage.get('stage')}: "
            f"status={stage.get('status')}, "
            f"duracao={stage.get('duration_seconds')}s, "
            f"comando=`{' '.join(stage.get('command') or [])}`"
        )
    build_repair_rounds = report["mcp"].get("build_repair") or []
    lines.append(f"- Rodadas de auto-reparo de build: {len(build_repair_rounds)}")
    if repair_cfg:
        lines.append(
            f"- Estrategia de auto-reparo: {repair_cfg.get('strategy')}; "
            f"largura={repair_cfg.get('search_width')}; "
            f"concorrencia={repair_cfg.get('concurrency', 1)}; "
            f"profundidade={repair_cfg.get('max_depth')}; "
            f"orcamento por branch={repair_cfg.get('max_branch_seconds')}s"
        )
    for round_payload in build_repair_rounds:
        repaired = round_payload.get("repaired_files") or []
        lines.append(
            f"  - Tentativa {round_payload.get('attempt')}: "
            f"parser={round_payload.get('diagnostics_parser')}, "
            f"arquivos reparados={len(repaired)}, "
            f"build antes={round_payload.get('build_status_before')}, "
            f"build depois={round_payload.get('build_status_after')}"
        )
        if round_payload.get("candidate_accepted") is not None:
            lines.append(
                f"    - Candidato aceito: {round_payload['candidate_accepted']}; "
                f"decisao: {round_payload.get('decision_reason')}; "
                f"diagnosticos novos={len(round_payload.get('introduced_diagnostics') or [])}; "
                f"diagnosticos resolvidos={len(round_payload.get('resolved_diagnostics') or [])}"
            )
        if round_payload.get("branch_id"):
            lines.append(
                f"    - Branch: `{round_payload['branch_id']}`; "
                f"profundidade={round_payload.get('branch_depth')}; "
                f"estado={round_payload.get('branch_state')}; "
                f"transacao aceita={round_payload.get('transaction_accepted', False)}; "
                f"motivo={round_payload.get('branch_reason')}"
            )
        if round_payload.get("handoff_to"):
            lines.append(
                f"    - Transferencia de owner: `{round_payload.get('handoff_from')}` "
                f"-> `{round_payload['handoff_to']}`"
            )
        if "local_resolved_diagnostics" in round_payload:
            lines.append(
                f"    - Progresso local: "
                f"novos={len(round_payload.get('local_introduced_diagnostics') or [])}; "
                f"resolvidos={len(round_payload.get('local_resolved_diagnostics') or [])}; "
                f"decisao={round_payload.get('local_decision_reason')}"
            )
        if round_payload.get("repair_mode") == "scoped_patch":
            lines.append(
                f"    - Grupo atomico: `{round_payload.get('group_id')}`; "
                f"hash base: `{round_payload.get('source_sha256')}`; "
                f"edicoes: {(round_payload.get('patch_summary') or {}).get('edit_count', 0)}"
            )
            focused = round_payload.get("focused_verification")
            if focused:
                lines.append(
                    f"    - Compilacao focada: {focused.get('status')}; "
                    f"arquivos: {', '.join(focused.get('focus_files') or [])}"
                )
        if round_payload.get("stopped_reason"):
            lines.append(f"    - Motivo da parada: {round_payload['stopped_reason']}")
    test_repair_rounds = report["mcp"].get("test_repair") or []
    lines.append(f"- Rodadas de auto-reparo de testes: {len(test_repair_rounds)}")
    for round_payload in test_repair_rounds:
        repaired = round_payload.get("repaired_files") or []
        lines.append(
            f"  - Tentativa {round_payload.get('attempt')}: "
            f"parser={round_payload.get('failures_parser')}, "
            f"arquivos reparados={len(repaired)}, "
            f"testes antes={round_payload.get('test_status_before')}, "
            f"testes depois={round_payload.get('test_status_after')}, "
            f"build depois={round_payload.get('build_status_after')}"
        )
    lines.append("")
    lines.append("## Tabela Final de Metricas")
    lines.append("")
    lines.append("| Dimensao | Metrica | Original | Modificado | Delta | Unidade |")
    lines.append("|---|---|---:|---:|---:|---|")
    for row in rows:
        lines.append(
            "| "
            f"{row['dimension']} | {row['metric']} | {_format_value(row['original'])} | "
            f"{_format_value(row['modified'])} | {_format_value(row['delta'])} | {row['unit']} |"
        )
    lines.append("")

    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
