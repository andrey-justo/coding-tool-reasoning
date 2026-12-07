from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any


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
                "metric": "Buse-Weimer (proxy)",
                "original": original["readability"].get("buse_weimer_proxy"),
                "modified": modified["readability"].get("buse_weimer_proxy"),
                "delta": delta["buse_weimer_proxy"],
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
        ]
    )

    return rows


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
    target_files = report["subject"].get("target_files") or []
    if target_files:
        lines.append(
            f"- Arquivos-alvo selecionados pelo localizador: {len(target_files)}"
        )
        for file_path in target_files:
            lines.append(f"  - {file_path}")
    else:
        lines.append("- Arquivos-alvo selecionados pelo localizador: 0")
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
