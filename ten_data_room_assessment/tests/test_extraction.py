"""Document extraction tests: PDF, PPTX, legacy PPT, error handling, and missing information."""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from src.ai_analyzer import DemoAnalyzer
from src.document_extractor import UploadedFile, extract_document, extract_documents
from src.utils import find_financial_lines, find_libreoffice
from src.validators import (
    CorruptedDocumentError,
    FileTooLargeError,
    PasswordProtectedError,
    UnsupportedFileError,
)


def _upload(path: Path) -> UploadedFile:
    return UploadedFile(path.name, path.read_bytes())


def test_pdf_extraction_preserves_page_numbers_and_titles(samples, settings):
    deck, _ = samples["scenarios"]["seed_biotech"]
    doc = extract_document(_upload(deck), "pitch_deck", settings)
    assert doc.file_type == "pdf" and doc.page_label == "page"
    assert doc.page_count == 9
    assert [p.page_number for p in doc.pages] == list(range(1, 10))
    assert doc.pages[0].title == "NeuroVanta Therapeutics"
    assert "Preclinical Data" in doc.pages[3].text
    assert any("$3.0M" in f for f in doc.financial_figures)


def test_image_only_pdf_page_is_rendered_for_vision(samples, settings):
    deck, _ = samples["scenarios"]["seed_deeptech"]
    doc = extract_document(_upload(deck), "pitch_deck", settings)
    image_pages = [img.page_number for img in doc.images]
    assert image_pages == [4]  # the chart image inserted after slide 3
    assert doc.pages[3].is_low_text
    assert doc.images[0].media_type == "image/jpeg" and len(doc.images[0].data_base64) > 1000
    assert any("visual analysis" in w for w in doc.warnings)


def test_image_budget_is_respected(samples, settings):
    deck, _ = samples["scenarios"]["seed_deeptech"]
    doc = extract_document(_upload(deck), "pitch_deck", replace(settings, max_images=0))
    assert doc.images == []
    assert any("image limit" in w for w in doc.warnings)


def test_pptx_extraction_titles_notes_tables_and_charts(samples, settings):
    deck, _ = samples["scenarios"]["series_a_saas"]
    doc = extract_document(_upload(deck), "pitch_deck", settings)
    assert doc.file_type == "pptx" and doc.page_label == "slide"
    assert doc.pages[0].title == "LedgerLoop"
    assert doc.pages[0].speaker_notes and "talk track" in doc.pages[0].speaker_notes
    table_slide = next(p for p in doc.pages if p.title == "Key Metrics")
    assert table_slide.tables and table_slide.tables[0][1] == ["ARR", "$850K", "$2.4M"]
    chart_slide = next(p for p in doc.pages if p.title == "ARR Growth")
    assert "Q4: 2400" in chart_slide.text
    assert any("ARR" in f for f in doc.financial_figures)


def test_unsupported_format_rejected(settings):
    with pytest.raises(UnsupportedFileError):
        extract_document(UploadedFile("notes.docx", b"PK\x03\x04data"), "pitch_deck", settings)


def test_corrupted_pdf_rejected(samples, settings):
    with pytest.raises(CorruptedDocumentError):
        extract_document(_upload(samples["dir"] / "Corrupted_Deck.pdf"), "pitch_deck", settings)


def test_mislabeled_file_rejected(settings):
    with pytest.raises(CorruptedDocumentError):
        extract_document(UploadedFile("deck.pptx", b"%PDF-1.7 not a pptx"), "pitch_deck", settings)


def test_password_protected_pdf_rejected(samples, settings):
    with pytest.raises(PasswordProtectedError):
        extract_document(_upload(samples["dir"] / "Password_Protected_Deck.pdf"), "pitch_deck", settings)


def test_file_size_limit(samples, settings):
    deck, _ = samples["scenarios"]["seed_biotech"]
    tiny = replace(settings, max_file_size_mb=0)
    with pytest.raises(FileTooLargeError):
        extract_document(_upload(deck), "pitch_deck", tiny)


def test_bad_supporting_document_does_not_abort(samples, settings):
    deck, supporting = samples["scenarios"]["series_a_meddevice"]
    uploads = [_upload(p) for p in supporting] + [_upload(samples["dir"] / "Password_Protected_Deck.pdf")]
    result = extract_documents(_upload(deck), uploads, settings)
    assert len(result.supporting) == 3
    assert any("password-protected" in e for e in result.errors)


def test_duplicate_filenames_are_disambiguated(samples, settings):
    deck, supporting = samples["scenarios"]["series_a_saas"]
    dup = _upload(supporting[0])
    result = extract_documents(_upload(deck), [dup, dup], settings)
    names = [d.filename for d in result.documents]
    assert len(set(names)) == len(names) == 3


def test_uploads_not_persisted_by_default(samples, settings):
    deck, _ = samples["scenarios"]["seed_biotech"]
    extract_documents(_upload(deck), [], settings)
    assert not (settings.output_dir / "uploads").exists()


def test_missing_information_returns_null(samples, settings, framework):
    deck, _ = samples["scenarios"]["seed_generaltech"]
    result = extract_documents(_upload(deck), [], settings)
    profile = DemoAnalyzer(framework).extract_profile(result.documents)
    info = profile.company_information
    assert info.company_name.value == "Pantry Pal"
    assert info.target_raise.value == "$1.5M"
    assert info.valuation_or_cap.value is None  # not in the deck: must not be invented
    assert info.cash_runway.value is None
    assert info.monthly_burn_rate.value is None


def test_projection_not_reported_as_current_revenue(samples, settings, framework):
    deck, supporting = samples["scenarios"]["series_a_meddevice"]
    result = extract_documents(_upload(deck), [_upload(p) for p in supporting], settings)
    info = DemoAnalyzer(framework).extract_profile(result.documents).company_information
    assert info.current_revenue.value and "$450K" in info.current_revenue.value
    assert "$40M" in (info.valuation_or_cap.value or "")


def test_financial_line_detection():
    lines = find_financial_lines("Raising $3M SAFE\nOur team is great\nARR grew 180% YoY\n12 months of runway")
    assert "Raising $3M SAFE" in lines and "ARR grew 180% YoY" in lines
    assert "Our team is great" not in lines


@pytest.mark.skipif(find_libreoffice() is None, reason="LibreOffice not installed")
def test_legacy_ppt_conversion(samples, settings, tmp_path):
    deck, _ = samples["scenarios"]["series_a_saas"]
    soffice = find_libreoffice()
    workdir = tmp_path / "ppt"
    workdir.mkdir()
    shutil.copy(deck, workdir / "legacy.pptx")
    subprocess.run(
        [soffice, f"-env:UserInstallation={(tmp_path / 'profile').as_uri()}", "--headless",
         "--convert-to", "ppt", "--outdir", str(workdir), str(workdir / "legacy.pptx")],
        check=True, capture_output=True, timeout=180,
    )
    ppt = workdir / "legacy.ppt"
    doc = extract_document(UploadedFile("legacy.ppt", ppt.read_bytes()), "pitch_deck", settings)
    assert doc.file_type == "ppt"
    assert doc.page_count >= 10
    assert any("LibreOffice" in w for w in doc.warnings)
    assert any("ARR" in p.text for p in doc.pages)
