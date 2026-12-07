import codecs

import pytest

from src.service.source_text import decode_source, validate_source_text, write_source


@pytest.mark.parametrize("encoding,bom", [
    ("utf-8", b""), ("utf-8", codecs.BOM_UTF8),
    ("utf-16-le", codecs.BOM_UTF16_LE), ("utf-32-be", codecs.BOM_UTF32_BE),
])
def test_source_round_trip_preserves_encoding_newlines_and_final_newline(tmp_path, encoding, bom):
    path = tmp_path / "Source.cs"
    text = "// Caf\u00e9\r\nclass Original {}\r\n"
    original = bom + text.encode(encoding)
    path.write_bytes(original)
    assert decode_source(original, label=str(path)).text == text
    write_source(path, text)
    assert path.read_bytes() == original
    write_source(path, "// Caf\u00e9\nclass Modified {}")
    assert path.read_bytes() == bom + "// Caf\u00e9\r\nclass Modified {}\r\n".encode(encoding)


@pytest.mark.parametrize("data", [b"\xffbroken", b"x\x00y", "\u00ef\u00bb\u00bfclass X {}".encode()])
def test_corrupt_source_is_rejected_before_use(data):
    with pytest.raises(ValueError, match="source|encoding"):
        decode_source(data, label="Source.cs")


def test_invalid_generated_unicode_cannot_overwrite_source(tmp_path):
    path = tmp_path / "Source.cs"
    path.write_bytes(b"class Original {}\n")
    with pytest.raises(ValueError, match="Unicode"):
        write_source(path, "class Modified {}\ud800")
    assert path.read_bytes() == b"class Original {}\n"
    with pytest.raises(ValueError, match="double-decoded"):
        validate_source_text("\u00ef\u00bb\u00bfclass X {}", label="input")
