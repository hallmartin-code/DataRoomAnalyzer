"""Orchestration shared by the Streamlit UI, the CLI and the tests.

Workflow: extract documents -> AI profile (company, category, stage) -> user corrections ->
AI assessment -> validation -> deterministic scoring -> one-page PDF + JSON.
"""
from __future__ import annotations

import argparse
from datetime import date
import sys
from dataclasses import dataclass, field
from pathlib import Path

from config.settings import Settings, get_settings
from src.ai_analyzer import Analyzer, create_analyzer
from src.assessment_prompt import build_corpus
from src.category_classifier import resolve, stage_needs_confirmation
from src.document_extractor import ExtractionResult, UploadedFile, extract_documents
from src.models import (
    COMPANY_FIELDS,
    CompanyProfileResponse,
    Confidence,
    ExtractedField,
    FundraisingAssessment,
    FundraisingStage,
    InvestmentCategory,
)
from src.notifier import EmailResult, send_assessment_email
from src.report_generator import ReportResult, assessment_json, generate_report, save_outputs
from src.scoring_engine import Framework, assemble_assessment
from src.utils import clean_text, output_basename


def load_framework(settings: Settings | None = None) -> Framework:
    settings = settings or get_settings()
    return Framework.load(settings.scoring_config_path, settings.requirements_config_path)


@dataclass
class PreparedAnalysis:
    extraction: ExtractionResult
    profile: CompanyProfileResponse
    analyzer: Analyzer
    notices: list[str] = field(default_factory=list)
    # Everything uploaded but not analyzed: unreadable files, skipped archive entries, rows/pages/images past a
    # limit. Shown on the report so a low score is never silently caused by something the app did not read.
    reading_gaps: list[str] = field(default_factory=list)

    @property
    def stage_needs_confirmation(self) -> bool:
        return stage_needs_confirmation(self.profile.fundraising_stage, self.profile.stage_confidence)

    @property
    def category_needs_confirmation(self) -> bool:
        return self.profile.category_confidence == Confidence.LOW


@dataclass
class CompletedAssessment:
    assessment: FundraisingAssessment
    report: ReportResult
    pdf_path: Path | None = None
    json_path: Path | None = None
    email: EmailResult | None = None


def prepare(
    pitch_deck: UploadedFile,
    supporting: list[UploadedFile],
    settings: Settings,
    framework: Framework,
    analyzer: Analyzer | None = None,
) -> PreparedAnalysis:
    """Extract documents and the company profile. Raises AssessmentError subclasses on failure."""
    extraction = extract_documents(pitch_deck, supporting, settings)
    analyzer = analyzer or create_analyzer(settings, framework)
    profile = analyzer.extract_profile(extraction.documents)
    return PreparedAnalysis(
        extraction, profile, analyzer, notices=list(analyzer.notices),
        reading_gaps=reading_gaps(extraction, settings),
    )


def reading_gaps(extraction: ExtractionResult, settings: Settings) -> list[str]:
    """List every file, page, row or image that was uploaded but not analyzed, in plain words."""
    corpus = build_corpus(extraction.documents, settings.max_prompt_characters, settings.max_images)
    unreadable = [f"Not analyzed: {error}" for error in extraction.errors]
    return list(dict.fromkeys(unreadable + extraction.omissions + corpus.omissions))


def apply_corrections(
    profile: CompanyProfileResponse,
    field_values: dict[str, str | None],
    category_override: InvestmentCategory | None,
    stage_override: FundraisingStage | None,
) -> tuple[CompanyProfileResponse, bool, bool]:
    """Apply analyst corrections to extracted fields, category and stage."""
    info = profile.company_information.model_copy(deep=True)
    for key, value in field_values.items():
        if key not in COMPANY_FIELDS:
            continue
        current: ExtractedField = getattr(info, key)
        new_value = clean_text(value, max_length=600) or None
        if new_value != current.value:
            setattr(info, key, ExtractedField(value=new_value, source_document="Analyst correction", confidence=Confidence.HIGH))
    category, stage, cat_over, stage_over = resolve(
        profile.investment_category, profile.fundraising_stage, category_override, stage_override
    )
    updated = profile.model_copy(update={
        "company_information": info,
        "investment_category": category,
        "fundraising_stage": stage,
        "category_confidence": Confidence.HIGH if cat_over else profile.category_confidence,
        "stage_confidence": Confidence.HIGH if (stage_override is not None) else profile.stage_confidence,
        "category_rationale": "Category selected by analyst." if cat_over else profile.category_rationale,
    })
    return updated, cat_over, stage_over


def complete(
    prepared: PreparedAnalysis,
    profile: CompanyProfileResponse,
    settings: Settings,
    framework: Framework,
    *,
    category_overridden: bool = False,
    stage_overridden: bool = False,
    save: bool = True,
    notify: bool = True,
) -> CompletedAssessment:
    """Run the AI assessment, validate and score it, render the report and email the results."""
    ai_response = prepared.analyzer.assess(prepared.extraction.documents, profile)
    warnings = list(dict.fromkeys(
        prepared.extraction.warnings + prepared.extraction.errors + prepared.analyzer.notices
    ))
    assessment = assemble_assessment(
        profile,
        ai_response,
        prepared.extraction.documents,
        framework,
        model=prepared.analyzer.model_name,
        demo_mode=prepared.analyzer.demo_mode,
        category_overridden=category_overridden,
        stage_overridden=stage_overridden,
        extraction_warnings=warnings,
        reading_gaps=prepared.reading_gaps,
    )
    report = generate_report(assessment, framework, settings)
    result = CompletedAssessment(assessment, report)
    if save:
        result.pdf_path, result.json_path = save_outputs(assessment, report.pdf_bytes, settings.output_dir)
    if notify:
        result.email = notify_result(result, settings, framework)
    return result


def notify_result(result: CompletedAssessment, settings: Settings, framework: Framework) -> EmailResult:
    """Email the finished assessment (PDF + JSON) to the configured recipients. Never raises."""
    a = result.assessment
    return send_assessment_email(
        a,
        result.report.pdf_bytes,
        assessment_json(a),
        output_basename(a.company_information.company_name.value, date.fromisoformat(a.metadata.assessment_date)),
        settings,
        category_labels=dict(framework.investment_categories),
        stage_labels=dict(framework.stages),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TEN Capital fundraising readiness assessment (headless).")
    parser.add_argument("deck", type=Path, help="Pitch deck (.pdf, .pptx, .ppt, or a .zip that contains it)")
    parser.add_argument("--supporting", type=Path, nargs="*", default=[], help="Supporting documents")
    parser.add_argument("--stage", choices=["seed", "series_a"], help="Override the fundraising stage")
    parser.add_argument("--category", choices=[c.value for c in InvestmentCategory], help="Override the category")
    parser.add_argument("--company", help="Override the company name")
    args = parser.parse_args(argv)

    settings = get_settings()
    framework = load_framework(settings)
    prepared = prepare(
        UploadedFile(args.deck.name, args.deck.read_bytes()),
        [UploadedFile(p.name, p.read_bytes()) for p in args.supporting],
        settings,
        framework,
    )
    stage = FundraisingStage(args.stage) if args.stage else None
    if stage is None and prepared.stage_needs_confirmation:
        print("The fundraising stage could not be determined confidently. Re-run with --stage seed|series_a.")
        return 2
    profile, cat_over, stage_over = apply_corrections(
        prepared.profile,
        {"company_name": args.company} if args.company else {},
        InvestmentCategory(args.category) if args.category else None,
        stage,
    )
    result = complete(prepared, profile, settings, framework, category_overridden=cat_over, stage_overridden=stage_over)
    a = result.assessment
    print(f"{a.company_information.company_name.value}: {a.overall_score:.1f}/100 — {a.readiness_classification}")
    print(f"PDF:  {result.pdf_path}\nJSON: {result.json_path}")
    if result.email:
        print(f"Email: {result.email.message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
