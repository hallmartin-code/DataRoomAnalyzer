"""Report generation: one-page enforcement, content, branding fallbacks, filenames and JSON export."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import pymupdf
import pytest

from src import report_generator
from src.ai_analyzer import ClaudeAnalyzer
from src.document_extractor import UploadedFile
from src.models import AIAssessmentResponse, CompanyProfileResponse, FundraisingAssessment, FundraisingStage
from src.pipeline import apply_corrections, complete, prepare
from src.report_generator import generate_report, pdf_page_count, save_outputs
from src.scoring_engine import assemble_assessment
from src.utils import output_basename, sanitize_filename_component
from src.validators import LayoutOverflowError
from tests.conftest import make_assessment_json, make_profile_json


def _pdf_text(pdf_bytes: bytes) -> str:
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as pdf:
        return "\n".join(page.get_text() for page in pdf)


def _assessment(framework, long_text=False, name="Acme Bio", **kwargs) -> FundraisingAssessment:
    profile = CompanyProfileResponse.model_validate_json(make_profile_json(name=name))
    ai = AIAssessmentResponse.model_validate_json(make_assessment_json(framework, long_text=long_text))
    return assemble_assessment(profile, ai, [], framework, model="claude-opus-5-5", demo_mode=False, **kwargs)


@pytest.mark.parametrize("scenario", [
    "seed_biotech", "series_a_meddevice", "seed_deeptech", "series_a_saas", "seed_generaltech",
])
def test_demo_pipeline_produces_one_page_report(samples, settings, framework, scenario):
    deck, supporting = samples["scenarios"][scenario]
    prepared = prepare(
        UploadedFile(deck.name, deck.read_bytes()),
        [UploadedFile(p.name, p.read_bytes()) for p in supporting], settings, framework,
    )
    stage = FundraisingStage.SEED if prepared.stage_needs_confirmation else None
    profile, cat_over, stage_over = apply_corrections(prepared.profile, {}, None, stage)
    result = complete(prepared, profile, settings, framework, category_overridden=cat_over, stage_overridden=stage_over)

    assert result.report.page_count == 1
    assert pdf_page_count(result.pdf_path.read_bytes()) == 1
    text = _pdf_text(result.report.pdf_bytes)
    for heading in ["INVESTMENT SNAPSHOT", "FUNDRAISING READINESS SCORE", "DATA ROOM COVERAGE",
                    "INVESTOR STRENGTHS AND RED FLAGS", "PRIORITY COMPLETION CHECKLIST", "EXECUTIVE ASSESSMENT"]:
        assert heading in text
    assert "DEMONSTRATION MODE" in text
    assert "TEN Capital | tencapital.group" in text
    assert "not independent verification or investment advice" in text
    if not supporting:
        assert "Preliminary pitch-deck-based assessment" in text
    assert len(result.assessment.priority_recommendations) == 5
    assert result.report.word_count <= 470
    saved = FundraisingAssessment.model_validate_json(result.json_path.read_text(encoding="utf-8"))
    assert saved.overall_score == result.assessment.overall_score


def test_live_pipeline_with_mocked_ai(samples, settings, framework, fake_client_factory):
    deck, _ = samples["scenarios"]["seed_biotech"]
    client = fake_client_factory([
        make_profile_json(name="NeuroVanta Therapeutics"),
        make_assessment_json(framework, source="NeuroVanta_Seed_Deck.pdf"),
    ])
    analyzer = ClaudeAnalyzer(replace(settings, api_key_present=True), framework, client=client)
    prepared = prepare(UploadedFile(deck.name, deck.read_bytes()), [], settings, framework, analyzer=analyzer)
    result = complete(prepared, prepared.profile, settings, framework)
    a = result.assessment
    assert a.metadata.demo_mode is False and a.metadata.model == settings.model
    assert a.overall_score == pytest.approx(75.0)  # every applicable requirement "disclosed"
    assert a.readiness_classification == "Near Investor Ready"
    assert a.assessment_scope.scope_type == "preliminary_pitch_deck"
    assert "DEMONSTRATION MODE" not in _pdf_text(result.report.pdf_bytes)
    assert len(client.calls) == 2
    # Both calls share the cached document prefix
    first, second = (c["messages"][0]["content"][0]["text"] for c in client.calls)
    assert first == second


def test_long_content_still_fits_one_page(framework, settings):
    a = _assessment(framework, long_text=True, name="An Extremely Long Company Name Holdings International Incorporated")
    a.company_information.target_raise.value = "$3,000,000 via a multi-tranche convertible note with milestone conditions"
    result = generate_report(a, framework, settings)
    assert result.page_count == 1
    text = _pdf_text(result.pdf_bytes)
    assert "Not disclosed" in text  # missing snapshot fields are labeled, not invented


def test_executive_assessment_limited_to_40_words(framework, settings):
    a = _assessment(framework)
    a.executive_assessment = " ".join(["Word."] * 80)
    text = _pdf_text(generate_report(a, framework, settings).pdf_bytes)
    assert text.count("Word.") <= 40


def test_overflow_raises_when_shortening_cannot_fit(framework, settings, monkeypatch):
    two_pages = pymupdf.open()
    two_pages.new_page()
    two_pages.new_page()
    data = two_pages.tobytes()
    monkeypatch.setattr(report_generator, "_render", lambda *args, **kwargs: data)
    with pytest.raises(LayoutOverflowError):
        generate_report(_assessment(framework), framework, settings)


def test_missing_logo_is_not_fabricated(framework, settings):
    no_logo = replace(settings, logo_path=Path("does/not/exist.png"))
    pdf = generate_report(_assessment(framework), framework, no_logo).pdf_bytes
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        assert doc[0].get_images() == []
        assert "TEN Capital" in doc[0].get_text()


def test_logo_embedded_when_available(framework, settings):
    pdf = generate_report(_assessment(framework), framework, settings).pdf_bytes
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        assert len(doc[0].get_images()) == 1


def test_markup_in_untrusted_text_is_escaped(framework, settings):
    a = _assessment(framework, name="<b>Evil</b> & Co <font size=40>")
    text = _pdf_text(generate_report(a, framework, settings).pdf_bytes)
    assert "<b>Evil</b> & Co" in text


@pytest.mark.parametrize("raw,expected", [
    ("Acme Bio, Inc.", "Acme_Bio_Inc"),
    ("../../etc/passwd", "etc_passwd"),
    ("Café & Crème", "Cafe_and_Creme"),
    ("CON", "Company"),
    ("", "Company"),
    (None, "Company"),
    ("   ***   ", "Company"),
    ("a" * 200, "a" * 60),
])
def test_filename_sanitization(raw, expected):
    assert sanitize_filename_component(raw) == expected


def test_output_naming_convention(framework, settings):
    a = _assessment(framework, name="NeuroVanta Therapeutics", assessment_date=date(2026, 12, 16))
    pdf_path, json_path = save_outputs(a, b"%PDF-1.4", settings.output_dir)
    assert pdf_path.name == "TEN_DataRoom_Assessment_NeuroVanta_Therapeutics_2026-12-16.pdf"
    assert json_path.name == "TEN_DataRoom_Assessment_NeuroVanta_Therapeutics_2026-12-16.json"
    data = json.loads(json_path.read_text(encoding="utf-8"))
    for key in ["company_information", "investment_category", "category_confidence", "fundraising_stage",
                "assessment_scope", "assessment_categories", "requirement_assessments", "evidence_references",
                "document_inventory", "coverage_summary", "investor_strengths", "investor_red_flags",
                "priority_recommendations", "executive_assessment", "analysis_limitations"]:
        assert key in data
    assert output_basename("X", date(2026, 1, 2)) == "TEN_DataRoom_Assessment_X_2026-01-02"


def test_report_keeps_whole_findings_blocked_label_and_reading_gaps(framework, settings):
    from src.models import ExtractedField, FindingType, InvestorRedFlag
    from src.scoring_engine import apply_blocker_gate

    a = _assessment(framework)
    a.investor_red_flags = [InvestorRedFlag(
        title="Conflicting round terms and caps",
        detail="Deck p.12: US$1M note at a US$17M cap, 20% discount. Term sheet §2: US$1.5M at a US$15M cap.",
        finding_type=FindingType.CONFIRMED_ADVERSE_FINDING,
        source_document="Pitch_Deck.pdf vs Term_Sheet.docx", source_page_or_slide="12 vs §2",
    )]
    a.company_information.target_raise = ExtractedField(value="US$1M (deck) vs US$1.5M (term sheet)")
    a.blocking_items = ["Cap table (not evidenced)", "Conflicting round terms and caps (confirmed finding)"]
    a.overall_score, a.readiness_classification, a.uncapped_score = apply_blocker_gate(70.4, a.blocking_items, framework)
    a.reading_gaps = ["'Model.xlsx' sheet 'Monthly': 4,210 rows after row 2,000 were not analyzed (row limit 2,000)."]
    text = " ".join(_pdf_text(generate_report(a, framework, settings).pdf_bytes).split())
    assert "Term sheet §2: US$1.5M at a US$15M cap." in text  # both sides of the conflict, uncut
    assert "US$1M (deck) vs US$1.5M (term sheet)" in text
    assert "BLOCKED: FIX 2 CRITICAL ITEMS" in text and "Capped from 70" in text
    assert "Not everything was read." in text and "Not fully analyzed" in text
    assert "Pitch_Deck p. 12 vs Term_Sheet §2" in text
