"""Content identities used to transport and apply model-selected source edits."""

import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath

from src.service.localizer.constants import _CODE_EXTENSIONS


def canonical_source_path(path: str, root: Path | None = None) -> str:
    parts = PurePosixPath(path.replace("\\", "/"))
    if parts.is_absolute() or PureWindowsPath(path).drive or ".." in parts.parts:
        raise ValueError(f"Source path must remain inside the repository: {path}")
    if not parts.parts or parts.suffix.lower() not in _CODE_EXTENSIONS:
        raise ValueError(f"Not a supported source path: {path}")
    if root and not (root / parts).resolve().is_relative_to(root):
        raise ValueError(f"Source path escapes the repository: {path}")
    return str(parts)


def source_hash(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def sources_fingerprint(sources: dict[str, str]) -> str:
    return source_hash(json.dumps(sources, sort_keys=True))
