"""ZIP upload handling: expansion, deck selection, skips and zip-bomb limits."""
from __future__ import annotations

import io
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from src.document_extractor import UploadedFile, extract_documents
from src.validators import CorruptedDocumentError, UnsupportedFileError


def _zip(name: str, entries: dict[str, bytes], encrypted: set[str] = frozenset()) -> UploadedFile:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry, data in entries.items():
            archive.writestr(entry, data)
    raw = bytearray(buffer.getvalue())
    if encrypted:  # flip the "encrypted" flag bit on the chosen entries (local and central headers)
        for marker, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            start = 0
            while (pos := raw.find(marker, start)) != -1:
                name_len_at = 26 if marker == b"PK\x03\x04" else 28
                name_len = int.from_bytes(raw[pos + name_len_at:pos + name_len_at + 2], "little")
                name_at = pos + (30 if marker == b"PK\x03\x04" else 46)
                if raw[name_at:name_at + name_len].decode() in encrypted:
                    raw[pos + offset] |= 0x1
                start = pos + 4
    return UploadedFile(name, bytes(raw))


def _bytes(path: Path) -> bytes:
    return path.read_bytes()


def test_supporting_zip_is_expanded(samples, settings):
    deck, supporting = samples["scenarios"]["series_a_meddevice"]
    archive = _zip("dataroom.zip", {f"Legal/{p.name}": _bytes(p) for p in supporting})
    result = extract_documents(UploadedFile(deck.name, _bytes(deck)), [archive], settings)
    assert sorted(d.filename for d in result.supporting) == sorted(p.name for p in supporting)
    assert not result.errors


def test_deck_zip_picks_deck_and_rest_become_supporting(samples, settings):
    deck, supporting = samples["scenarios"]["series_a_meddevice"]
    entries = {f"docs/{p.name}": _bytes(p) for p in supporting}
    entries["Company_Pitch_Deck.pdf" if deck.suffix == ".pdf" else f"Company_Pitch_Deck{deck.suffix}"] = _bytes(deck)
    result = extract_documents(_zip("all.zip", entries), [], settings)
    assert result.pitch_deck.filename.startswith("Company_Pitch_Deck")
    assert len(result.supporting) == len(supporting)
    assert any("as the pitch deck" in w for w in result.warnings)


def test_noise_unsupported_nested_and_encrypted_entries_are_skipped(samples, settings):
    deck, supporting = samples["scenarios"]["series_a_meddevice"]
    good = supporting[0]
    archive = _zip("mixed.zip", {
        good.name: _bytes(good),
        "__MACOSX/._x.pdf": b"junk",
        ".DS_Store": b"junk",
        "model.numbers": b"hello",
        "inner.zip": b"PK\x05\x06" + b"\0" * 18,
        "secret.pdf": _bytes(good),
    }, encrypted={"secret.pdf"})
    result = extract_documents(UploadedFile(deck.name, _bytes(deck)), [archive], settings)
    assert [d.filename for d in result.supporting] == [good.name]
    joined = " ".join(result.omissions)
    assert "unsupported format" in joined and "nested archive" in joined and "password-protected" in joined
    assert "__MACOSX" not in joined


def test_path_traversal_names_are_flattened(samples, settings):
    deck, supporting = samples["scenarios"]["series_a_meddevice"]
    archive = _zip("evil.zip", {"../../etc/" + supporting[0].name: _bytes(supporting[0])})
    result = extract_documents(UploadedFile(deck.name, _bytes(deck)), [archive], settings)
    assert result.supporting[0].filename == supporting[0].name


def test_archive_total_budget_limits_extraction(samples, settings):
    deck, supporting = samples["scenarios"]["series_a_meddevice"]
    entries = {f"{i}_{supporting[0].name}": _bytes(supporting[0]) for i in range(3)}
    size = len(_bytes(supporting[0]))
    tight = replace(settings, max_archive_total_mb=1)
    tight_bytes = tight.max_archive_total_bytes
    result = extract_documents(UploadedFile(deck.name, _bytes(deck)), [_zip("big.zip", entries)], tight)
    assert len(result.supporting) == min(3, tight_bytes // size)
    if size * 3 > tight_bytes:
        assert any("size limit was reached" in w for w in result.omissions)


def test_zip_bomb_entry_is_rejected(samples, settings):
    deck, _ = samples["scenarios"]["series_a_meddevice"]
    bomb = _zip("bomb.zip", {"huge.pdf": b"%PDF-1.4\n" + b"\0" * (3 * 1024 * 1024)})
    small = replace(settings, max_file_size_mb=1)
    result = extract_documents(UploadedFile(deck.name, _bytes(deck)), [bomb], small)
    assert not result.supporting
    assert any("contains no supported documents" in e for e in result.errors)


def test_bad_supporting_zip_does_not_abort(samples, settings):
    deck, _ = samples["scenarios"]["series_a_meddevice"]
    result = extract_documents(UploadedFile(deck.name, _bytes(deck)), [UploadedFile("x.zip", b"not a zip")], settings)
    assert result.pitch_deck is not None
    assert any("not a valid ZIP" in e for e in result.errors)


def test_deck_zip_without_documents_raises(settings):
    with pytest.raises(UnsupportedFileError):
        extract_documents(_zip("empty.zip", {"readme.exe": b"hi"}), [], settings)
    with pytest.raises(UnsupportedFileError, match="no PDF, PPTX or PPT"):
        extract_documents(_zip("no_deck.zip", {"model.csv": b"a,b\n1,2\n"}), [], settings)
    with pytest.raises(CorruptedDocumentError):
        extract_documents(UploadedFile("broken.zip", b"PK nonsense"), [], settings)


def test_supporting_cap_applies_to_archive_members(samples, settings):
    deck, supporting = samples["scenarios"]["series_a_meddevice"]
    entries = {f"{i}_{supporting[0].name}": _bytes(supporting[0]) for i in range(4)}
    capped = replace(settings, max_supporting_documents=2)
    result = extract_documents(UploadedFile(deck.name, _bytes(deck)), [_zip("many.zip", entries)], capped)
    assert len(result.supporting) == 2
