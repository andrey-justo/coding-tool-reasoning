from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from src.evaluation.metrics.dependencies import compare_dependency_metrics
from src.models.dependency_metrics import DependencyMetricInput


def analyze_graph_file(input_path: Path, output_path: Path) -> dict:
    if output_path.exists():
        raise FileExistsError(output_path)
    source = input_path.read_bytes()
    inputs = DependencyMetricInput.model_validate_json(source)
    result = {
        "mode": "language-neutral-dependency-metric-prototype",
        "input": str(input_path.resolve()),
        "input_sha256": hashlib.sha256(source).hexdigest(),
        "comparison": compare_dependency_metrics(inputs).model_dump(mode="json"),
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare frozen language-neutral dependency graphs."
    )
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args(argv)
    result = analyze_graph_file(arguments.input, arguments.output)
    print(json.dumps(result["comparison"]["delta"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
