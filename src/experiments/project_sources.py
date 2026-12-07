"""Reconstruct tracked source trees without checking out or modifying a repository."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from src.service.source_text import decode_source


def read_project_sources(
    repo: Path, commit: str, extensions: set[str]
) -> tuple[dict[str, str], dict[str, str]]:
    if not extensions or not extensions <= {".java", ".cs", ".py"}:
        raise ValueError(f"Unsupported whole-project source extensions: {sorted(extensions)}")
    tree = subprocess.check_output(
        ["git", "-C", str(repo), "ls-tree", "-rz", "--full-tree", commit]
    )
    blobs = {}
    for record in tree.split(b"\0"):
        if not record:
            continue
        header, name = record.split(b"\t", 1)
        path = name.decode("utf-8", errors="strict")
        if Path(path).suffix.lower() not in extensions:
            continue
        mode, kind, object_id = header.decode("ascii").split()
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError(f"Source is not a regular Git blob: {path} ({mode}, {kind})")
        blobs[path] = object_id
    content = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input="".join(f"{value}\n" for value in blobs.values()).encode("ascii"),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    ).stdout
    sources = {}
    offset = 0
    for path, expected in blobs.items():
        end = content.index(b"\n", offset)
        object_id, kind, size = content[offset:end].decode("ascii").split()
        length = int(size)
        data = content[end + 1:end + 1 + length]
        if (
            object_id != expected or kind != "blob" or len(data) != length
            or content[end + 1 + length:end + 2 + length] != b"\n"
            or hashlib.sha1(f"blob {length}\0".encode() + data).hexdigest() != expected
        ):
            raise ValueError(f"Git blob verification failed: {path}")
        sources[path] = decode_source(data, label=f"{commit}:{path}").text
        offset = end + length + 2
    if offset != len(content):
        raise ValueError("Unexpected trailing Git batch output.")
    return sources, blobs
