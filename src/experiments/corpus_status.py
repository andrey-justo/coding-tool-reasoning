"""Consolidate an ordered execution lineage without promoting stale metrics."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from src.experiments.evidence_dashboard import _raw_case
from src.models.structural_metrics import MeasurementSnapshot


def consolidate_corpus(
    frozen_matrix: Path,
    summaries: list[Path],
    output: Path,
    *,
    metric_replays: list[Path] | None = None,
) -> dict[str, Any]:
    if output.exists():
        raise FileExistsError("Choose a new corpus output directory.")
    if not summaries:
        raise ValueError("Supply attempt summaries in oldest-to-newest order.")
    inputs: dict[str, str] = {}

    def read(path: Path) -> dict[str, Any]:
        content = path.read_bytes()
        inputs[str(path.resolve())] = hashlib.sha256(content).hexdigest()
        return json.loads(content)

    frozen = read(frozen_matrix)
    if len(frozen["cases"]) != frozen["counts"]["reports"]:
        raise ValueError("Frozen corpus count differs from its rows.")
    slots: dict[int, dict[str, Any]] = {}
    for index, case in enumerate(frozen["cases"], 1):
        path = Path(case["report"]).resolve()
        report = read(path)
        if inputs[str(path)] != case["report_sha256"]:
            raise ValueError(f"Frozen report changed: {path}")
        slots[index] = {
            "frozen": case, "selected": (path, report), "historical": True,
            "attempts": [],
        }
    for summary_path in summaries:
        summary = read(summary_path)
        seen: set[int] = set()
        for attempt in summary["records"]:
            index = int(attempt["task"].split("-", 1)[0])
            if index not in slots or index in seen:
                raise ValueError(f"Unknown or duplicate corpus slot: {attempt['task']}")
            seen.add(index)
            slot = slots[index]
            historical_hash = attempt.get("historical_report_sha256")
            if historical_hash and historical_hash != slot["frozen"]["report_sha256"]:
                raise ValueError(f"Attempt belongs to another frozen slot: {attempt['task']}")
            entry = {
                "task": attempt["task"], "status": attempt["status"],
                "summary": str(summary_path.resolve()),
                "attempt_id": f"{summary['batch']}-{attempt['task']}",
                "report": attempt.get("report"),
            }
            slot["attempts"].append(entry)
            if attempt.get("report"):
                path = Path(attempt["report"]).resolve()
                report = read(path)
                if attempt.get("report_sha256") not in (None, inputs[str(path)]):
                    raise ValueError(f"Completed report changed: {path}")
                if report["issue"]["url"] != slot["frozen"]["issue"]:
                    raise ValueError(f"Report issue differs from its corpus slot: {path}")
                if attempt.get("base_commit") not in (None, report["subject"]["base_ref"]):
                    raise ValueError(f"Report baseline differs from its attempt: {path}")
                slot.update(selected=(path, report), historical=False)

    replays = {}
    for path in metric_replays or []:
        replay = read(path)
        identity = replay["input_report_sha256"]
        if identity in replays:
            raise ValueError("Multiple metric replays selected for the same report.")
        replays[identity] = (path.resolve(), replay)
    used_replays: set[str] = set()
    cases, ledger = [], []
    for index, slot in slots.items():
        if not slot["attempts"]:
            raise ValueError(f"No latest status recorded for slot {index}.")
        latest = slot["attempts"][-1]
        path, report = slot["selected"]
        fingerprint = inputs[str(path)]
        measured = deepcopy(report)
        replay_path = None
        if fingerprint in replays:
            replay_path, replay = replays[fingerprint]
            original = MeasurementSnapshot.model_validate(report["measurement_snapshot"])
            recovered = MeasurementSnapshot.model_validate(replay["measurement_snapshot"])
            if (
                original != recovered or replay["issue"]["url"] != report["issue"]["url"]
                or replay["source_metrics"]["status"] != "ok"
            ):
                raise ValueError("Metric replay does not match the selected source pair.")
            for stage in ("original", "modified"):
                for group in ("complexity", "readability"):
                    measured["metrics"][stage][group] = replay["source_metrics"][stage][group]
            used_replays.add(fingerprint)
        case = _raw_case(measured, fingerprint).model_dump(mode="json")
        case.pop("case_id")
        completed = latest["status"] == "completed" or latest["status"].startswith("report-completed")
        current = completed and bool(latest["report"]) and Path(latest["report"]).resolve() == path
        origin = "historical_fallback" if slot["historical"] else (
            "latest_attempt" if current else "previous_completed"
        )
        case.update(
            corpus_slot=f"{index:02d}", latest_attempt_status=latest["status"],
            latest_attempt_id=latest["attempt_id"], report_origin=origin,
            report_is_latest_attempt=current, report_path=str(path),
            metric_replay=str(replay_path) if replay_path else None,
            report=str(path),
        )
        if slot["historical"]:
            for field in ("task_family", "growth_group", "candidate_change_scope"):
                if field in slot["frozen"]:
                    case[field] = slot["frozen"][field]
        case["proxy_directions_not_m1_components"] = case.pop("deltas")
        cases.append(case)
        ledger.append({
            "slot": f"{index:02d}", "selected_report": str(path),
            "selected_report_sha256": fingerprint, "origin": origin,
            "selected_report_is_latest_attempt": current,
            "latest_attempt": latest, "attempt_history": slot["attempts"],
        })
    if used_replays != replays.keys():
        raise ValueError("A supplied metric replay does not match any selected report.")
    matrix = {
        "mode": "latest-completed-report-with-separate-latest-attempt-status",
        "consolidator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "counts": {"reports": len(cases)}, "cases": cases, "inputs": inputs,
        "recent_attempts_without_report": [
            row["latest_attempt"] for row in ledger if not row["selected_report_is_latest_attempt"]
        ],
        "limitations": [
            "One retained completed report per frozen slot, not one fresh successful run per slot.",
            "Historical and prior-completed metrics do not describe the latest incomplete attempt.",
            "Legacy proxy values are not trained Buse-Weimer scores.",
        ],
    }
    output.mkdir(parents=True)
    for name, value in (("matrix.json", matrix), ("lineage.json", ledger)):
        with (output / name).open("x", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, allow_nan=False)
            stream.write("\n")
    fields = [
        "corpus_slot", "issue", "latest_attempt_status", "report_origin",
        "verification", "report_path", "metric_replay",
    ]
    with (output / "slots.csv").open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows({key: row.get(key) for key in fields} for row in cases)
    return matrix


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen-matrix", required=True, type=Path)
    parser.add_argument("--attempt-summaries", required=True, type=Path, nargs="+")
    parser.add_argument("--metric-replays", type=Path, nargs="*", default=[])
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        matrix = consolidate_corpus(
            args.frozen_matrix, args.attempt_summaries, args.output_dir,
            metric_replays=args.metric_replays,
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Corpus consolidation failed: {error}\n")
    print(json.dumps(matrix["counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
