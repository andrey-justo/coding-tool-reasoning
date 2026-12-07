from __future__ import annotations

import codecs
import logging
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)
_MOJIBAKE_BOM = "\u00ef\u00bb\u00bf"


@dataclass(frozen=True)
class SourceDocument:
    text: str
    encoding: str
    bom: bytes


def validate_source_text(text: str, *, label: str) -> None:
    if "\x00" in text or text.startswith(_MOJIBAKE_BOM):
        raise ValueError(f"{label}: invalid source encoding (NUL or double-decoded BOM).")
    try:
        text.encode("utf-8", errors="strict")
    except UnicodeError as error:
        raise ValueError(f"{label}: invalid Unicode source: {error}") from error


def decode_source(data: bytes, *, label: str) -> SourceDocument:
    encoding, bom = "utf-8", b""
    for marker, candidate in (
        (codecs.BOM_UTF32_LE, "utf-32-le"),
        (codecs.BOM_UTF32_BE, "utf-32-be"),
        (codecs.BOM_UTF8, "utf-8"),
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
    ):
        if data.startswith(marker):
            encoding, bom = candidate, marker
            break
    try:
        text = data[len(bom):].decode(encoding, errors="strict")
    except UnicodeError as error:
        raise ValueError(f"{label}: cannot decode source as {encoding}: {error}") from error
    validate_source_text(text, label=label)
    return SourceDocument(text, encoding, bom)


def normalize_transport_bom(text: str) -> str:
    if text.startswith(_MOJIBAKE_BOM):
        logger.warning("Removed a double-decoded BOM from generated transport text.")
        return text[len(_MOJIBAKE_BOM):]
    return text.removeprefix("\ufeff")


def write_source(path: Path, text: str) -> None:
    original = decode_source(path.read_bytes(), label=str(path)) if path.exists() else None
    text = normalize_transport_bom(text)
    validate_source_text(text, label=str(path))
    if original:
        if text == original.text:
            return
        newline = "\r\n" if "\r\n" in original.text else "\n"
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", newline)
        if original.text.endswith(("\n", "\r")) and not text.endswith(("\n", "\r")):
            text += newline
    encoding = original.encoding if original else "utf-8"
    bom = original.bom if original else b""
    data = bom + text.encode(encoding, errors="strict")
    if decode_source(data, label=str(path)).text != text:
        raise ValueError(f"{path}: source encoding round-trip failed.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
