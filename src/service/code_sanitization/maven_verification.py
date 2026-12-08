"""Run a local Maven installation without shell scripts or global configuration."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path


def collect_reports(paths: list[Path], destination: Path, archive: Path) -> None:
    if not paths:
        raise ValueError("Maven produced no Surefire XML reports.")
    root = ET.Element("testsuites")
    evidence = []
    total = 0
    for path in paths:
        raw = path.read_bytes()
        suite = ET.fromstring(raw)
        if suite.tag != "testsuite":
            raise ValueError(f"Unsupported Surefire root in {path}")
        cases = suite.findall("testcase")
        if any(
            sum(case.find(tag) is not None for tag in ("failure", "error", "skipped")) > 1
            for case in cases
        ):
            raise ValueError(f"Conflicting Surefire case outcomes in {path}")
        observed = {
            "tests": len(cases),
            "failures": sum(case.find("failure") is not None for case in cases),
            "errors": sum(case.find("error") is not None for case in cases),
            "skipped": sum(case.find("skipped") is not None for case in cases),
        }
        for key, count in observed.items():
            if int(suite.get(key, "0")) != count:
                raise ValueError(f"Surefire {key} count mismatch in {path}")
        total += len(cases)
        root.append(suite)
        evidence.append((path, raw))
    if total == 0:
        raise ValueError("Surefire reports contain no test cases.")
    archive.mkdir(parents=True, exist_ok=False)
    manifest = []
    for index, (path, raw) in enumerate(evidence):
        target = archive / f"{index:04d}-{path.name}"
        target.write_bytes(raw)
        manifest.append({
            "source": str(path), "archived": str(target),
            "sha256": hashlib.sha256(raw).hexdigest(),
        })
    (archive / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(destination, encoding="utf-8", xml_declaration=True)


def _home(explicit: str | None, variable: str, executable: str) -> Path:
    value = explicit or os.environ.get(variable)
    if value:
        return Path(value).resolve(strict=True)
    found = shutil.which(executable)
    if found:
        return Path(found).resolve().parent.parent
    raise FileNotFoundError(f"Configure --{variable.lower().replace('_', '-')} or {variable}.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--phase", choices=("test-compile", "test"), required=True)
    parser.add_argument("--junit", type=Path)
    parser.add_argument("--archive-dir", type=Path)
    parser.add_argument("--java-home")
    parser.add_argument("--test-java-home")
    parser.add_argument("--maven-home")
    parser.add_argument("maven_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    repo = args.repo.resolve(strict=True)
    if args.phase == "test" and args.junit is None:
        parser.error("--junit is required for the test phase")
    java = _home(args.java_home, "JAVA_HOME", "java")
    maven = _home(args.maven_home, "MAVEN_HOME", "mvn")
    launchers = sorted((maven / "boot").glob("plexus-classworlds-*.jar"))
    if len(launchers) != 1:
        raise ValueError(f"Expected one Maven launcher in {maven}")
    java_exe = java / "bin" / ("java.exe" if os.name == "nt" else "java")
    if not java_exe.is_file():
        raise FileNotFoundError(java_exe)
    if args.phase == "test":
        args.junit.unlink(missing_ok=True)
        for path in repo.glob("**/target/surefire-reports/TEST-*.xml"):
            path.unlink()
    extra = args.maven_args
    if extra[:1] == ["--"]:
        extra = extra[1:]
    if args.phase == "test" and args.test_java_home:
        test_java = Path(args.test_java_home).resolve(strict=True) / "bin" / java_exe.name
        if not test_java.is_file():
            raise FileNotFoundError(test_java)
        extra = [*extra, f"-Djvm={test_java}"]
    command = [
        str(java_exe), f"-Dmaven.home={maven}",
        f"-Dclassworlds.conf={maven / 'bin' / 'm2.conf'}",
        f"-Dmaven.multiModuleProjectDirectory={repo}",
        "-classpath", str(launchers[0]),
        "org.codehaus.plexus.classworlds.launcher.Launcher",
        "--batch-mode", "--no-transfer-progress",
        *(["-DskipTests"] if args.phase == "test-compile" else []),
        *extra, args.phase,
    ]
    environment = dict(os.environ, JAVA_HOME=str(java))
    environment["PATH"] = str(java / "bin") + os.pathsep + environment.get("PATH", "")
    result = subprocess.run(command, cwd=repo, env=environment, check=False)
    if args.phase == "test":
        archive_root = args.archive_dir or args.junit.parent / "maven-raw"
        collect_reports(
            sorted(repo.glob("**/target/surefire-reports/TEST-*.xml")),
            args.junit, archive_root / uuid.uuid4().hex,
        )
    return result.returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, ET.ParseError) as error:
        print(f"Maven verification failed: {error}", file=sys.stderr)
        sys.exit(2)
