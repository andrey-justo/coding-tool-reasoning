from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CSharpSourceParser:
    assembly: Path
    assembly_sha256: str
    roslyn_sha256: str
    language_version: str
    defines: tuple[str, ...]
    dotnet: str = "dotnet"
    timeout_seconds: int = 120
    target_framework: str | None = None

    @classmethod
    def from_config(cls, config: dict[str, Any], directory: Path) -> CSharpSourceParser:
        assembly = Path(config["assembly"])
        if not assembly.is_absolute():
            assembly = directory / assembly
        defines = config["defines"]
        if (
            not isinstance(defines, list)
            or not all(isinstance(item, str) and item.isidentifier() for item in defines)
            or not isinstance(config["language_version"], str)
        ):
            raise ValueError("C# parsing requires an explicit language version and symbol list.")
        parser = cls(
            assembly.resolve(), config["assembly_sha256"], config["roslyn_sha256"],
            config["language_version"], tuple(sorted(set(defines))),
            config.get("dotnet", "dotnet"), config.get("timeout_seconds", 120),
            config.get("target_framework"),
        )
        parser.verify()
        return parser

    def verify(self) -> None:
        for path, digest in (
            (self.assembly, self.assembly_sha256),
            (self.assembly.parent / "Microsoft.CodeAnalysis.CSharp.dll", self.roslyn_sha256),
        ):
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError(f"C# parser differs from registered SHA-256: {path.name}")
        if (
            not isinstance(self.timeout_seconds, int)
            or isinstance(self.timeout_seconds, bool) or self.timeout_seconds <= 0
        ):
            raise ValueError("C# parser timeout must be positive.")

    def parse(self, filename: str, source: str) -> dict[str, Any]:
        self.verify()
        return _parse(self, filename, source)


@lru_cache(maxsize=32)
def _parse(parser: CSharpSourceParser, filename: str, source: str) -> dict[str, Any]:
    result = subprocess.run(
        [parser.dotnet, str(parser.assembly)],
        input=json.dumps({
            "sources": {filename: source},
            "language_version": parser.language_version, "defines": parser.defines,
        }),
        capture_output=True, encoding="utf-8", check=True, timeout=parser.timeout_seconds,
    )
    payload = json.loads(result.stdout)
    if payload["instrument"]["sha256"] != parser.roslyn_sha256:
        raise ValueError("C# parser reported an unregistered compiler assembly.")
    files = payload["files"]
    if len(files) != 1 or files[0]["path"] != filename:
        raise ValueError("C# parser returned a different source scope.")
    file = files[0]
    if file["diagnostics"]:
        raise ValueError(
            f"C# parser rejected {filename}: {json.dumps(file['diagnostics'][:10])}"
        )
    size = len(source.encode("utf-8"))
    for key in ("comments", "callables", "inactive"):
        if any(
            len(span) != 2 or any(
                not isinstance(value, int) or isinstance(value, bool) for value in span
            )
            or not 0 <= span[0] <= span[1] <= size for span in file[key]
        ):
            raise ValueError(f"C# parser returned invalid {key} byte ranges.")
    return {**file, "instrument": {
        **payload["instrument"], "adapter_sha256": parser.assembly_sha256,
        "inactive_code": "compiler-disabled text and directives masked only for complexity",
        "target_framework": parser.target_framework,
    }}


def main(argv: list[str] | None = None) -> int:
    from src.service.evidence_io import write_json_atomic

    cli = argparse.ArgumentParser(description="Register a pinned compiler source-metric profile.")
    cli.add_argument("--assembly", required=True, type=Path)
    cli.add_argument("--project", required=True, type=Path)
    cli.add_argument("--framework", required=True)
    cli.add_argument("--model-config", type=Path)
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args(argv)
    if args.output.exists():
        cli.error("--output must not already exist.")
    assembly, project = args.assembly.resolve(), args.project.resolve()
    query = subprocess.run(
        ["dotnet", "msbuild", str(project), "--nologo",
         f"-p:TargetFramework={args.framework}", "-target:AddImplicitDefineConstants",
         "-getProperty:DefineConstants,LangVersion,TargetFramework"],
        cwd=project.parent, capture_output=True, encoding="utf-8", check=True, timeout=60,
    )
    properties = json.loads(query.stdout)["Properties"]
    profile = {
        "assembly": str(assembly),
        "assembly_sha256": hashlib.sha256(assembly.read_bytes()).hexdigest(),
        "roslyn_sha256": hashlib.sha256(
            (assembly.parent / "Microsoft.CodeAnalysis.CSharp.dll").read_bytes()
        ).hexdigest(),
        "language_version": properties["LangVersion"],
        "defines": sorted(set(filter(None, properties["DefineConstants"].split(";")))),
        "target_framework": properties["TargetFramework"],
    }
    CSharpSourceParser.from_config(profile, args.output.parent)
    payload = profile
    if args.model_config:
        payload = json.loads(args.model_config.read_bytes())
        for key in ("java", "jar"):
            path = Path(payload[key])
            if not path.is_absolute():
                path = args.model_config.parent / path
            payload[key] = str(path.resolve())
        payload["csharp_parser"] = profile
    write_json_atomic(args.output, payload)
    return 0
