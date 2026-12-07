"""Self-contained React presentation and static SVG exports of saved evidence."""

from __future__ import annotations

import hashlib
import html
import json
import textwrap
from collections import Counter
from pathlib import Path
from typing import Any

UI_ROOT = Path(__file__).parent / "dashboard_ui"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frontend_provenance() -> dict[str, str]:
    try:
        manifest = json.loads((UI_ROOT / "assets" / "build.json").read_bytes())
        for name, fingerprint in manifest["sha256"].items():
            if _sha(UI_ROOT / name) != fingerprint:
                raise ValueError(f"Stale frontend asset/source: {name}")
    except (OSError, ValueError, KeyError) as error:
        raise ValueError(
            "React dashboard assets are missing or stale. Run "
            "'npm run build --prefix src\\report\\dashboard_ui' "
            "(restore dependencies with npm ci there if missing). "
            f"Details: {error}"
        ) from error
    return manifest["sha256"] | {
        "assets/build.json": _sha(UI_ROOT / "assets" / "build.json")
    }


def _text(x: float, y: float, value: Any, color: str = "#182c3b") -> str:
    return f'<text x="{x}" y="{y}" fill="{color}" font-size="14">{html.escape(str(value))}</text>'


def _rect(x: float, y: float, width: float, color: str) -> str:
    return f'<rect x="{x}" y="{y}" width="{width}" height="20" rx="4" fill="{color}"/>'


def _svg(title: str, height: int, content: list[str]) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 {height}" '
        f'role="img" aria-label="{html.escape(title, quote=True)}" style="font-family:Segoe UI,Arial,sans-serif">'
        f"<title>{html.escape(title)}</title>"
        f'<rect width="960" height="{height}" fill="white"/>'
        + _text(22, 30, title)
        + "".join(content)
        + "</svg>"
    )


def _paired(title: str, rows: list[tuple[str, int, int]]) -> str:
    maximum = max(1, max(max(before, after) for _, before, after in rows))
    content = [_text(300, 58, "Before: teal / After: purple", "#566879")]
    for index, (name, before, after) in enumerate(rows):
        y = 90 + index * 75
        content.append(_text(22, y + 20, textwrap.shorten(name, width=31)))
        for offset, value, color in ((0, before, "#007f79"), (25, after, "#6553bb")):
            content += [
                _rect(300, y + offset, value / maximum * 450, color),
                _text(765, y + offset + 15, value, color),
            ]
        content.append(_text(825, y + 25, f"Delta {after - before:+d}"))
    height = 120 + len(rows) * 75
    content.append(
        _text(
            22, height - 12, "Raw measurements, not qualified M-1 effects.", "#566879"
        )
    )
    return _svg(title, height, content)


def _complete(pair: dict[str, Any]) -> bool:
    stages = pair["stages"]
    return (
        set(stages) == {"before", "after"}
        and all(
            stage["status"] in {"collected", "collected_not_construct_qualified"}
            and stage["rule_counts"] is not None
            for stage in stages.values()
        )
        and stages["before"]["rule_counts"].keys()
        == stages["after"]["rule_counts"].keys()
    )


def _static_charts(evidence: dict[str, Any], summary: dict[str, Any]) -> dict[str, str]:
    languages = Counter(row["language"] for row in evidence["cases"])
    maximum = max(languages.values())
    composition = []
    for index, (language, count) in enumerate(sorted(languages.items())):
        y = 65 + index * 50
        composition += [
            _text(22, y + 16, "C#" if language == "csharp" else language),
            _rect(300, y, count / maximum * 450, "#007f79"),
            _text(770, y + 16, f"{count} reports"),
        ]
    charts = {
        "coverage.svg": _svg(
            "Corpus by language", 100 + len(languages) * 50, composition
        )
    }
    counts = summary["counts"]
    availability = [
        ("Saved reports", counts["reports"]),
        ("Retained source pairs", counts["source_pairs"]),
        ("Complete native pairs", summary["native_complete_pairs"]),
        ("Recorded M-1 pairs", counts["recorded_m1_pairs"]),
    ]
    content = []
    for index, (name, value) in enumerate(availability):
        y = 65 + index * 50
        content += [
            _text(22, y + 16, name),
            _rect(300, y, value / counts["reports"] * 450, "#007f79"),
            _text(770, y + 16, value),
        ]
    charts["availability.svg"] = _svg(
        "Measurement availability (not scores)", 300, content
    )
    complete = [pair for pair in evidence["native_pairs"] if _complete(pair)]
    rules = sorted(
        {rule for pair in complete for rule in pair["stages"]["before"]["rule_counts"]}
    )
    for index, rule in enumerate(rules):
        rows = []
        for pair in complete:
            if rule in pair["stages"]["before"]["rule_counts"]:
                parts = pair["issue"].split("/")
                rows.append(
                    (
                        f"{parts[-3]} #{parts[-1]}",
                        pair["stages"]["before"]["rule_counts"][rule],
                        pair["stages"]["after"]["rule_counts"][rule],
                    )
                )
        if any(before or after for _, before, after in rows):
            charts[f"native-rule-{index + 1:02d}.svg"] = _paired(rule, rows)
    sloc = [
        (
            pair["execution_id"].rsplit("-", 1)[-1],
            pair["stages"]["before"]["sloc"],
            pair["stages"]["after"]["sloc"],
        )
        for pair in complete
        if all(
            pair["stages"][stage]["sloc"] is not None for stage in ("before", "after")
        )
    ]
    if sloc:
        charts["native-sloc.svg"] = _paired("Native scope source lines", sloc)
    return charts


def render_dashboard(
    evidence: dict[str, Any], summary: dict[str, Any]
) -> tuple[str, dict[str, str]]:
    frontend_provenance()
    charts = _static_charts(evidence, summary)
    charts["THIRD_PARTY_LICENSES.txt"] = (
        UI_ROOT / "assets" / "THIRD_PARTY_LICENSES.txt"
    ).read_text(encoding="utf-8")
    payload = json.dumps(
        {
            "evidence": evidence,
            "summary": summary,
            "charts": [name for name in charts if name.endswith(".svg")],
        },
        ensure_ascii=True,
        allow_nan=False,
    ).replace("<", "\\u003c")
    css = (UI_ROOT / "assets" / "dashboard.css").read_text(encoding="utf-8")
    bundle = (UI_ROOT / "assets" / "dashboard.js").read_text(encoding="utf-8")
    bundle = bundle.replace("</script", "<\\/script")
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark"><title>Experiment evidence explorer</title><style>{css}</style></head>
<body data-ui="react"><div id="root"></div>
<noscript><main><h1>Experiment evidence explorer</h1><p>Enable JavaScript for the React dashboard and interactive Findings tab.</p>
<p>Missing is not zero. <a href="findings.json">Findings data</a> / <a href="groups.csv">Grouped comparisons</a></p></main></noscript>
<script id="dashboard-data" type="application/json">{payload}</script><script>{bundle}</script></body></html>"""
    return page, charts
