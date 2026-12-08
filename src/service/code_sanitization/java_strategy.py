from __future__ import annotations

import sys
from pathlib import Path
from typing import ClassVar

from src.service.code_sanitization.verification_strategy import (
    VerificationCommands,
    VerificationCommandStrategy,
    VerificationContext,
)


class JavaVerificationStrategy(VerificationCommandStrategy):
    """Verify Maven projects and retain Surefire test evidence."""

    project_type: ClassVar[str] = "java"
    languages: ClassVar[frozenset[str]] = frozenset({"java"})

    def matches(self, context: VerificationContext) -> bool:
        return (context.repo_path / "pom.xml").is_file()

    def build(self, context: VerificationContext) -> VerificationCommands:
        runner = str(Path(__file__).with_name("maven_verification.py"))
        common = [sys.executable, runner, "--repo", str(context.repo_path)]
        return VerificationCommands(
            project_type=self.project_type,
            build_command=[*common, "--phase", "test-compile"],
            test_command=[
                *common, "--phase", "test",
                "--junit", str(context.junit_xml_path),
            ],
        )
