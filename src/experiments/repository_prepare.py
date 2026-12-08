from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit

from src.models.study_campaign import StudyModel

logger = logging.getLogger(__name__)


class PreparedRepository(StudyModel):
    source_repo: str
    worktree_path: str
    repository_url: str
    branch: str
    base_commit: str
    default_branch: str
    default_commit: str
    cloned: bool
    created_worktree: bool


def _git(
    repo: Path | None,
    args: list[str],
    timeout: int,
    expected_codes: tuple[int, ...] = (0,),
) -> subprocess.CompletedProcess[str]:
    executable = shutil.which("git")
    if executable is None:
        raise RuntimeError("Git is required for repository preparation.")
    command = [
        executable,
        "-c",
        "credential.interactive=false",
        "-c",
        f"core.hooksPath={os.devnull}",
    ]
    if repo is not None:
        command.extend(["-C", str(repo)])
    environment = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never")
    try:
        result = subprocess.run(
            [*command, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=environment,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"Git {args[0]} timed out after {timeout} seconds."
        ) from error
    if result.returncode not in expected_codes:
        raise RuntimeError(
            f"Git {args[0]} failed: {result.stderr.strip() or result.stdout.strip()}"
        )
    return result


def _remote_identity(value: str) -> tuple[str, str]:
    if value.startswith("git@github.com:"):
        value = "ssh://git@github.com/" + value.split(":", 1)[1]
    parsed = urlsplit(value)
    if parsed.password or (
        parsed.scheme in {"http", "https"} and parsed.username
    ):
        raise ValueError(
            "Inline Git credentials are unsupported; authenticate separately."
        )
    if parsed.hostname == "github.com" and parsed.scheme in {"https", "ssh"}:
        if parsed.query or parsed.fragment:
            raise ValueError("Repository remote URLs must not contain query parameters.")
        return "github.com", parsed.path.strip("/").removesuffix(".git").lower()
    if parsed.scheme == "file":
        return "file", os.path.normcase(unquote(parsed.path)).rstrip("/\\")
    if not parsed.scheme or re.match(r"^[A-Za-z]:[\\/]", value):
        return _remote_identity(Path(value).resolve().as_uri())
    raise ValueError("Unsupported repository remote URL.")


def validate_worktree(path: Path, base: str, branch: str, timeout: int) -> None:
    root = _git(path, ["rev-parse", "--show-toplevel"], timeout).stdout.strip()
    if Path(root).resolve() != path.resolve():
        raise ValueError("The experiment worktree path is not a repository root.")
    head = _git(path, ["rev-parse", "HEAD"], timeout).stdout.strip()
    selected = _git(path, ["symbolic-ref", "--short", "HEAD"], timeout).stdout.strip()
    if head != base.lower() or selected != branch:
        raise ValueError(
            "Existing experiment worktree has a different branch or pinned commit."
        )
    if _git(path, ["status", "--porcelain"], timeout).stdout.strip():
        raise ValueError(
            "Existing experiment worktree has local changes; refusing to reset it."
        )


def prepare_repository(
    source: Path,
    worktree: Path,
    repository_url: str,
    base: str,
    branch: str,
    timeout: int,
) -> PreparedRepository:
    if not re.fullmatch(r"[a-fA-F0-9]{40}", base):
        raise ValueError("Repository preparation requires a pinned 40-character commit.")
    expected_remote = _remote_identity(repository_url)
    source, worktree = source.resolve(), worktree.resolve()
    if source == worktree or worktree.is_relative_to(source):
        raise ValueError("The experiment worktree must be outside the source repository.")
    created_worktree = not worktree.exists()
    if not created_worktree:
        validate_worktree(worktree, base, branch, timeout)
    cloned = not source.exists() or (
        source.is_dir() and not any(source.iterdir())
    )
    if cloned:
        source.parent.mkdir(parents=True, exist_ok=True)
        _git(None, ["clone", "--no-checkout", repository_url, str(source)], timeout)
    root = _git(source, ["rev-parse", "--show-toplevel"], timeout).stdout.strip()
    if Path(root).resolve() != source:
        raise ValueError("The source repository path is not a repository root.")
    remote = _git(source, ["remote", "get-url", "origin"], timeout).stdout.strip()
    if _remote_identity(remote) != expected_remote:
        raise ValueError("The source origin remote does not match the registered repository.")
    if not created_worktree:
        source_common = _git(
            source, ["rev-parse", "--git-common-dir"], timeout
        ).stdout.strip()
        worktree_common = _git(
            worktree, ["rev-parse", "--git-common-dir"], timeout
        ).stdout.strip()
        if (source / source_common).resolve() != (worktree / worktree_common).resolve():
            raise ValueError("Existing experiment worktree belongs to another repository.")
    advertised = _git(source, ["ls-remote", "--symref", "origin", "HEAD"], timeout)
    refs = re.findall(r"^ref: (refs/heads/\S+)\tHEAD$", advertised.stdout, re.MULTILINE)
    if len(refs) != 1:
        raise ValueError("The origin remote must advertise one default branch.")
    default_branch = refs[0].removeprefix("refs/heads/")
    tracking = f"refs/remotes/origin/{default_branch}"
    _git(source, ["fetch", "--no-tags", "origin", f"+{refs[0]}:{tracking}"], timeout)
    available = _git(
        source,
        ["rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"],
        timeout,
        expected_codes=(0, 1),
    )
    if available.returncode:
        logger.info("Fetching pinned commit %s for repository preparation.", base)
        _git(source, ["fetch", "--no-tags", "origin", base], timeout)
    _git(source, ["cat-file", "-e", f"{base}^{{commit}}"], timeout)
    if created_worktree:
        worktree.parent.mkdir(parents=True, exist_ok=True)
        _git(source, ["worktree", "add", "-b", branch, str(worktree), base], timeout)
    validate_worktree(worktree, base, branch, timeout)
    return PreparedRepository(
        source_repo=str(source),
        worktree_path=str(worktree),
        repository_url=repository_url,
        branch=branch,
        base_commit=base.lower(),
        default_branch=default_branch,
        default_commit=_git(source, ["rev-parse", tracking], timeout).stdout.strip(),
        cloned=cloned,
        created_worktree=created_worktree,
    )
