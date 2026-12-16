"""Data room formats beyond decks (Excel, CSV, Word, text, images), reading-gap reporting and the blocker gate."""
from __future__ import annotations

import io
from dataclasses import replace

import pytest
from PIL import Image

from src.assessment_prompt import _allocate, build_corpus
from src.document_extractor import UploadedFile, extract_document, extract_documents
from src.models import (
    CriticalGap,
    EvidenceStatus,
    ExtractedDocument,
    FindingType,
    InvestorRedFlag,
    PageContent,
)
from src.office_extractor import SHEET_MAX_ROWS
from src.pipeline import reading_gaps
from src.scoring_engine import apply_blocker_gate, blocking_items
from src.validators import PasswordProtectedError, UnsupportedFileError


def _xlsx(rows: list[list], extra_sheet: bool = False) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "P&L"
    for row in rows:
        ws.append(row)
    if extra_sheet:
        wb.create_sheet("Cap Table").append(["Holder", "Shares"])
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _docx() -> bytes:
    import docx

    document = docx.Document()
    document.add_heading("Intellectual Property Assignment", level=1)
    document.add_paragraph("The founder assigns all rights in the CardioSense patent family to the Company.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Patent", "Status"
    table.cell(1, 0).text, table.cell(1, 1).text = "US 11,111,111", "Granted"
    document.add_heading("Signatures", level=1)
    document.add_paragraph("Signed by the CEO on 3 March 2026.")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _png(size=(2400, 1200)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, format="PNG")
    return buffer.getvalue()


def test_xlsx_sheets_rows_and_values(settings):
    data = _xlsx([["Year", "Revenue", "Margin"], [2025, 1_200_000, 0.42], [2026, 3_400_000.5, 0.5]], extra_sheet=True)
    doc = extract_document(UploadedFile("Financial Model.xlsx", data), "supporting", settings)
    assert doc.file_type == "xlsx" and doc.page_label == "sheet" and doc.page_count == 2
    assert doc.pages[0].title == "P&L"
    assert "R2: 2025 | 1200000 | 0.42" in doc.pages[0].text
    assert "R3: 2026 | 3400000.5 | 0.5" in doc.pages[0].text
    assert doc.pages[1].title == "Cap Table"
    assert not doc.omissions


def test_xlsx_row_cap_is_reported(settings):
    rows = [[i, i * 2] for i in range(SHEET_MAX_ROWS + 25)]
    doc = extract_document(UploadedFile("big.xlsx", _xlsx(rows)), "supporting", settings)
    assert any("25 rows after row" in o and "were not analyzed" in o for o in doc.omissions)


def test_csv_with_semicolons(settings):
    data = "Holder;Shares;Pct\nFounder A;6000000;60%\nSeed SAFE;1000000;10%\n".encode()
    doc = extract_document(UploadedFile("cap_table.csv", data), "supporting", settings)
    assert doc.file_type == "csv"
    assert "R2: Founder A | 6000000 | 60%" in doc.pages[0].text


def test_docx_sections_and_tables(settings):
    doc = extract_document(UploadedFile("IP Assignment.docx", _docx()), "supporting", settings)
    assert doc.file_type == "docx" and doc.page_label == "section"
    assert [p.title for p in doc.pages] == ["Intellectual Property Assignment", "Signatures"]
    assert "US 11,111,111 | Granted" in doc.pages[0].text


def test_markdown_and_text(settings):
    md = b"# Bylaws\nArticle 1 text.\n\n## Board\nThree directors.\n"
    doc = extract_document(UploadedFile("bylaws.md", md), "supporting", settings)
    assert [p.title for p in doc.pages] == ["Bylaws", "Board"]
    txt = "Customer contract summary.\r\n\r\nTerm: 24 months.".encode("utf-16")
    doc = extract_document(UploadedFile("contract.txt", txt), "supporting", settings)
    assert "Term: 24 months." in doc.pages[0].text


def test_image_upload_is_resized_for_vision(settings):
    doc = extract_document(UploadedFile("signed_page.png", _png()), "supporting", settings)
    assert doc.file_type == "image" and len(doc.images) == 1
    img = Image.open(io.BytesIO(__import__("base64").b64decode(doc.images[0].data_base64)))
    assert img.format == "JPEG" and max(img.size) <= 1568


def test_image_over_budget_is_reported(settings):
    doc = extract_document(UploadedFile("scan.png", _png((400, 400))), "supporting", settings, image_budget=0)
    assert not doc.images and any("could not be analyzed" in o for o in doc.omissions)


def test_spreadsheet_cannot_be_the_pitch_deck(settings):
    with pytest.raises(UnsupportedFileError, match="cannot be the pitch deck"):
        extract_document(UploadedFile("model.xlsx", _xlsx([[1]])), "pitch_deck", settings)


def test_encrypted_office_file_is_reported_as_password_protected(settings):
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600
    with pytest.raises(PasswordProtectedError):
        extract_document(UploadedFile("model.xlsx", ole), "supporting", settings)


def test_binary_file_named_txt_is_rejected(settings):
    with pytest.raises(Exception, match="does not look like a text file"):
        extract_document(UploadedFile("notes.txt", b"\x00\x01\x02binary"), "supporting", settings)


def test_mixed_data_room_and_reading_gaps(samples, settings):
    deck, _ = samples["scenarios"]["series_a_meddevice"]
    uploads = [
        UploadedFile("model.xlsx", _xlsx([["Year", "Revenue"], [2026, 10]])),
        UploadedFile("ip.docx", _docx()),
        UploadedFile("broken.docx", b"PK\x03\x04 not really a docx"),
    ]
    result = extract_documents(UploadedFile(deck.name, deck.read_bytes()), uploads, settings)
    assert {d.file_type for d in result.supporting} == {"xlsx", "docx"}
    gaps = reading_gaps(result, settings)
    assert any(g.startswith("Not analyzed: 'broken.docx'") for g in gaps)


def test_reading_gaps_include_text_budget_cuts(samples, settings):
    deck, _ = samples["scenarios"]["series_a_meddevice"]
    rows = [[f"line {i}", "x" * 60] for i in range(1500)]
    result = extract_documents(UploadedFile(deck.name, deck.read_bytes()),
                               [UploadedFile("huge.xlsx", _xlsx(rows))], settings)
    gaps = reading_gaps(result, replace(settings, max_prompt_characters=30_000))
    assert any("'huge.xlsx': sheet 1 was only partly analyzed" in g for g in gaps)


def test_fair_allocation_never_starves_a_file():
    alloc = _allocate([5_000, 1_000_000, 2_000, 900_000], 100_000, deck_index=0)
    assert alloc[0] == 5_000 and alloc[2] == 2_000  # small files read in full
    assert alloc[1] == alloc[3] and sum(alloc) <= 100_000  # large files share the rest equally


def test_corpus_image_payload_is_capped():
    big = "A" * (3 * 1024 * 1024)
    doc = ExtractedDocument(
        filename="scans.pdf", role="supporting", file_type="pdf", page_label="page", page_count=10,
        pages=[PageContent(page_number=i, is_low_text=True) for i in range(1, 11)],
        images=[{"page_number": i, "media_type": "image/jpeg", "data_base64": big} for i in range(1, 11)],
    )
    corpus = build_corpus([doc], 100_000, 50)
    assert corpus.image_count == 6  # 6 x 3 MB fits under the 20 MB payload cap; the 7th does not
    assert any("were not analyzed visually" in o for o in corpus.omissions)


# ---------------------------------------------------------------------------
# Blocker gate
# ---------------------------------------------------------------------------
def test_open_critical_items_cap_score_and_override_label(framework):
    gaps = [CriticalGap(requirement_id="x", requirement_name="Cap table", assessment_category="fundraise_mechanics",
                        evidence_status=EvidenceStatus.NOT_EVIDENCED)]
    flags = [
        InvestorRedFlag(title="Conflicting round terms", detail="d", finding_type=FindingType.CONFIRMED_ADVERSE_FINDING),
        InvestorRedFlag(title="No audited accounts", detail="d", finding_type=FindingType.INFORMATION_GAP),
    ]
    blockers = blocking_items(gaps, flags)
    assert blockers == ["Cap table (not evidenced)", "Conflicting round terms (confirmed finding)"]
    score, label, uncapped = apply_blocker_gate(70.0, blockers, framework)
    assert score == 54 and uncapped == 70.0 and label == "Blocked: fix 2 critical items"
    score, label, uncapped = apply_blocker_gate(40.0, blockers[:1], framework)
    assert score == 40.0 and uncapped is None and label == "Blocked: fix 1 critical item"


def test_no_blockers_keeps_band_label(framework):
    score, label, uncapped = apply_blocker_gate(72.0, [], framework)
    assert (score, label, uncapped) == (72.0, "Near Investor Ready", None)
