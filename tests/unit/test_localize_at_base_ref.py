from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.experiments.issue_mcp_experiment import (
    _localize_at_base_ref,
    _planning_support_at_base_ref,
)
from src.service.localizer import RepositoryIssueLocalizer


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout.strip()


@pytest.fixture()
def repo_with_history(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    _git(repo.parent, "init", "repo")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")

    base_file = repo / "src" / "WidgetRegistry.py"
    base_file.write_text("class WidgetRegistry:\n    pass\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    base_ref = _git(repo, "rev-parse", "HEAD")

    # The working tree moves on: the file relevant to the issue is gone.
    base_file.unlink()
    (repo / "src" / "Unrelated.py").write_text("class Unrelated:\n    pass\n", "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "later")

    return repo, base_ref


def test_localization_uses_base_ref_not_working_tree(
    repo_with_history: tuple[Path, str],
) -> None:
    repo, base_ref = repo_with_history
    log_lines: list[str] = []

    result = _localize_at_base_ref(
        repo_path=repo,
        base_ref=base_ref,
        localizer=RepositoryIssueLocalizer(enable_graph_memory=False),
        issue_text="`WidgetRegistry` lookup is broken",
        candidate_paths=None,
        log_lines=log_lines,
    )

    assert result.selected_files == ["src/WidgetRegistry.py"]
    assert result.scope_status == "pinned_base"
    assert result.scope_base_ref == base_ref
    assert any(base_ref in line for line in log_lines)


def test_localization_falls_back_to_working_tree_on_bad_base_ref(
    repo_with_history: tuple[Path, str],
) -> None:
    repo, _ = repo_with_history
    log_lines: list[str] = []

    result = _localize_at_base_ref(
        repo_path=repo,
        base_ref="does-not-exist",
        localizer=RepositoryIssueLocalizer(enable_graph_memory=False),
        issue_text="`Unrelated` lookup is broken",
        candidate_paths=None,
        log_lines=log_lines,
    )

    assert result.selected_files == ["src/Unrelated.py"]
    assert result.scope_status == "working_tree_fallback"
    assert result.scope_base_ref is None
    assert any("falling back to the working tree" in line for line in log_lines)


def test_localization_leaves_no_worktree_behind(
    repo_with_history: tuple[Path, str],
) -> None:
    repo, base_ref = repo_with_history

    _localize_at_base_ref(
        repo_path=repo,
        base_ref=base_ref,
        localizer=RepositoryIssueLocalizer(enable_graph_memory=False),
        issue_text="`WidgetRegistry` lookup is broken",
        candidate_paths=None,
        log_lines=[],
    )

    assert "issue-mcp-localize-" not in _git(repo, "worktree", "list")


def test_planning_support_includes_baseline_tests_and_callers_without_later_files(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    for path, source in {
        "src/Counter.cs": "class Counter { public int Increment() => 2; }",
        "src/Caller.cs": "class Caller { int Read() => new Counter().Increment(); }",
        **{
            f"tests/Counter{index}Tests.cs": f"class Counter{index}Tests {{ Counter value; }}"
            for index in range(8)
        },
        "src/Unrelated.cs": "class Unrelated { }",
    }.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "src" / "Caller.cs").write_text("class FutureCaller { }", encoding="utf-8")
    (repo / "tests" / "FutureCounterTests.cs").write_text("class Counter { }", encoding="utf-8")
    logs: list[str] = []
    sources = _planning_support_at_base_ref(
        repo, base, "`Counter.Increment` increments twice", ["src/Counter.cs"], logs,
    )
    assert 0 < len(sources) <= 6
    assert any(path.startswith("tests/") for path in sources)
    assert "src/Caller.cs" in sources
    assert "new Counter().Increment()" in sources["src/Caller.cs"]
    assert "src/Counter.cs" not in sources
    assert "src/Unrelated.cs" not in sources
    assert "tests/FutureCounterTests.cs" not in sources
    assert (repo / "src" / "Caller.cs").read_text(encoding="utf-8") == "class FutureCaller { }"
    assert "issue-mcp-baseref-" not in _git(repo, "worktree", "list")
    with pytest.raises(ValueError, match="pinned baseline"):
        _planning_support_at_base_ref(repo, "missing", "Counter", ["src/Counter.cs"], [])


def test_planning_support_prefers_tests_of_related_implementations(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    for path, source in {
        "src/Has.cs": "class Has { AttributeExistsConstraint Attribute() => new(); }",
        "src/AttributeExistsConstraint.cs": "class AttributeExistsConstraint { }",
        "tests/AttributeExistsConstraintTests.cs": "class AttributeExistsConstraintTests { }",
        "tests/HasTests.cs": "class HasTests { Has value; }",
        **{
            f"tests/OtherAttribute{number}Tests.cs": (
                f"class OtherAttribute{number}Tests {{ Has value; Has other; }}"
            )
            for number in range(8)
        },
    }.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")
    sources = _planning_support_at_base_ref(
        repo, "HEAD", "`Has.Attribute`", ["src/Has.cs"], [],
    )
    assert "src/AttributeExistsConstraint.cs" in sources
    assert "tests/AttributeExistsConstraintTests.cs" in sources
