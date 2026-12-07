from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def replace_atomic(source: Path, destination: Path) -> None:
    for attempt in range(8):
        try:
            source.replace(destination)
            return
        except PermissionError as error:
            if getattr(error, "winerror", None) not in {5, 32, 33} or attempt == 7:
                raise
            logger.warning(
                "Atomic update of %s is temporarily locked; retrying (%s/7).",
                destination, attempt + 1,
            )
            time.sleep(min(0.025 * 2**attempt, 1.0))


def write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    serialized = False
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False,
            prefix=f".{path.name}.", suffix=".pending.json",
        ) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        serialized = True
        replace_atomic(temporary, path)
    except PermissionError as error:
        if serialized and getattr(error, "winerror", None) in {5, 32, 33}:
            logger.error(
                "Cannot publish %s; complete pending JSON retained at %s. "
                "The published checkpoint is stale; execution must stop.",
                path, temporary,
            )
            temporary = None
        raise
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
