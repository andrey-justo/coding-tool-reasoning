"""Select verification strategies independently of their shared interfaces."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Sequence

from src.service.code_sanitization.dotnet_strategy import DotnetVerificationStrategy
from src.service.code_sanitization.java_strategy import JavaVerificationStrategy
from src.service.code_sanitization.python_strategy import PythonVerificationStrategy
from src.service.code_sanitization.verification_strategy import (
    AUTO_PROJECT_TYPE,
    NONE_PROJECT_TYPE,
    VerificationCommandOverride,
    VerificationCommands,
    VerificationCommandStrategy,
    VerificationContext,
    VerificationStrategyConfig,
    _expand_tokens,
)


class VerificationStrategyResolver:
    """Pick the verification strategy for a repository and apply overrides."""

    def __init__(
        self,
        strategies: Sequence[VerificationCommandStrategy] | None = None,
        config: Any = None,
    ) -> None:
        self._strategies = (
            list(strategies)
            if strategies
            else [
                PythonVerificationStrategy(),
                DotnetVerificationStrategy(),
                JavaVerificationStrategy(),
            ]
        )
        self._config = VerificationStrategyConfig.from_config(config)

    def resolve(self, context: VerificationContext) -> VerificationCommands:
        configured_type = self._config.project_type
        if configured_type == NONE_PROJECT_TYPE:
            return VerificationCommands()
        workspace = context.repo_path.resolve()
        root = (workspace / self._config.discovery.root.replace("\\", "/")).resolve()
        if not root.is_relative_to(workspace) or not root.is_dir():
            raise ValueError("Verification discovery root must be a directory inside the repository.")
        changed = []
        for path in context.changed_files:
            source = (workspace / path.replace("\\", "/")).resolve()
            if not source.is_relative_to(root):
                raise ValueError(f"Changed/selected source lies outside the discovery root: {path}")
            changed.append(str(source.relative_to(root)))
        context = replace(
            context, repo_path=root, changed_files=tuple(changed),
            discovery=self._config.discovery,
        )

        strategy: VerificationCommandStrategy | None
        if configured_type and configured_type != AUTO_PROJECT_TYPE:
            strategy = next(
                (
                    item
                    for item in self._strategies
                    if item.project_type == configured_type
                ),
                None,
            )
        else:
            strategy = self._select_by_language(context)

        if strategy is None:
            if configured_type != AUTO_PROJECT_TYPE:
                raise ValueError(f"Unknown verification strategy: {configured_type}")
            return VerificationCommands()
        hints = context.discovery
        if strategy.project_type != "dotnet" and (
            hints.projects or hints.test_projects or hints.framework or hints.configuration
        ):
            raise ValueError("Project/framework/configuration discovery hints require the dotnet strategy.")

        commands = strategy.build(context)
        commands = self._apply_overrides(commands, strategy, context)
        return replace(
            commands, working_directory=str(root),
            evidence={
                **commands.evidence,
                "configured_root": self._config.discovery.root,
                "selection_files": list(context.changed_files),
                "command_override": self._lookup_override(strategy, context) is not None,
            },
        )

    def _select_by_language(
        self, context: VerificationContext
    ) -> VerificationCommandStrategy | None:
        candidates = [item for item in self._strategies if item.matches(context)]
        if not candidates:
            return None

        language = (context.language or "").lower()
        if language:
            for candidate in candidates:
                if language in candidate.languages:
                    return candidate

        if len(candidates) > 1:
            raise ValueError(
                "Multiple verification ecosystems detected; configure project_type, "
                "a discovery root, or source selection instead of choosing arbitrarily."
            )
        return candidates[0]

    def _apply_overrides(
        self,
        commands: VerificationCommands,
        strategy: VerificationCommandStrategy,
        context: VerificationContext,
    ) -> VerificationCommands:
        override = self._lookup_override(strategy, context)
        if override is None:
            return commands

        build_command = (
            _expand_tokens(override.build_command, context)
            if override.build_command
            else commands.build_command
        )
        test_commands = (
            [_expand_tokens(override.test_command, context)]
            if override.test_command
            else commands.test_commands or ([commands.test_command] if commands.test_command else [])
        )

        if build_command and override.extra_build_args:
            build_command = build_command + _expand_tokens(
                override.extra_build_args, context
            )
        if override.extra_test_args:
            test_commands = [
                command + _expand_tokens(override.extra_test_args, context)
                for command in test_commands
            ]

        prerequisites = (
            override.pre_build_commands
            if override.pre_build_commands is not None
            else ([] if override.build_command else commands.pre_build_commands)
        )
        return VerificationCommands(
            project_type=commands.project_type,
            build_command=build_command,
            test_command=test_commands[0] if test_commands else None,
            test_commands=test_commands,
            evidence=commands.evidence,
            pre_build_commands=[
                _expand_tokens(command, context)
                + _expand_tokens(override.extra_build_args or [], context)
                for command in prerequisites
            ],
        )

    def _lookup_override(
        self,
        strategy: VerificationCommandStrategy,
        context: VerificationContext,
    ) -> VerificationCommandOverride | None:
        overrides = self._config.language_overrides
        if not overrides:
            return None

        keys: list[str] = []
        if context.language:
            keys.append(context.language.lower())
        keys.extend(sorted(strategy.languages))
        keys.append(strategy.project_type)

        for key in keys:
            override = overrides.get(key)
            if override is not None:
                return override
        return None
