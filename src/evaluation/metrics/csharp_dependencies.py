from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CSharpDependencyParser:
    assembly: Path
    assembly_sha256: str
    roslyn_sha256: str
    dotnet: str = "dotnet"
    timeout_seconds: int = 180

    def collect(self, request: dict) -> dict:
        for path, digest in (
            (self.assembly, self.assembly_sha256),
            (
                self.assembly.parent / "Microsoft.CodeAnalysis.CSharp.dll",
                self.roslyn_sha256,
            ),
        ):
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError(
                    f"Dependency compiler differs from registered hash: {path}"
                )
        response = subprocess.run(
            [self.dotnet, str(self.assembly)],
            input=json.dumps(request),
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=self.timeout_seconds,
        )
        if response.returncode:
            raise RuntimeError(
                f"C# dependency compiler exited {response.returncode}: {response.stderr}"
            )
        payload = json.loads(response.stdout)
        if payload["instrument"]["sha256"] != self.roslyn_sha256:
            raise ValueError(
                "Dependency compiler returned a different Roslyn instrument."
            )
        retained = set(request["retained_files"])
        if not set(payload["analyzed_files"]) <= retained:
            raise ValueError(
                "Dependency compiler returned files outside the retained scope."
            )
        return payload
