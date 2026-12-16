"""Pydantic data models for extraction, AI responses, scoring, and the final assessment.

AI-facing models (``CompanyProfileResponse`` and ``AIAssessmentResponse``) describe only
qualitative judgements. All numerical scoring is computed in Python and stored in the
final ``FundraisingAssessment`` model.
"""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------
class Confidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class EvidenceStatus(str, Enum):
    VERIFIED_COVERAGE = "verified_coverage"
    DISCLOSED = "disclosed"
    PARTIAL = "partial"
    REFERENCED = "referenced"
    NOT_EVIDENCED = "not_evidenced"
    NOT_APPLICABLE = "not_applicable"

    @property
    def label(self) -> str:
        return EVIDENCE_STATUS_LABELS[self]


EVIDENCE_STATUS_LABELS = {
    EvidenceStatus.VERIFIED_COVERAGE: "Verified Coverage",
    EvidenceStatus.DISCLOSED: "Disclosed",
    EvidenceStatus.PARTIAL: "Partial",
    EvidenceStatus.REFERENCED: "Referenced",
    EvidenceStatus.NOT_EVIDENCED: "Not Evidenced",
    EvidenceStatus.NOT_APPLICABLE: "Not Applicable",
}


class InvestmentCategory(str, Enum):
    LIFE_SCIENCES = "life_sciences"
    DEEP_TECH = "deep_tech"
    SAAS = "saas"
    GENERAL_TECH = "general_tech"


class FundraisingStage(str, Enum):
    SEED = "seed"
    SERIES_A = "series_a"
    UNKNOWN = "unknown"


class FindingType(str, Enum):
    CONFIRMED_ADVERSE_FINDING = "confirmed_adverse_finding"
    INFORMATION_GAP = "information_gap"


class Priority(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"


# ---------------------------------------------------------------------------
# Document extraction
# ---------------------------------------------------------------------------
class PageImage(BaseModel):
    page_number: int
    media_type: Literal["image/png", "image/jpeg"]
    data_base64: str
    reason: str = "low_text"


class PageContent(BaseModel):
    page_number: int
    title: str | None = None
    text: str = ""
    tables: list[list[list[str]]] = Field(default_factory=list)
    speaker_notes: str | None = None
    image_count: int = 0
    is_low_text: bool = False


FileType = Literal["pdf", "pptx", "ppt", "xlsx", "xls", "csv", "docx", "doc", "txt", "md", "image"]
PageLabel = Literal["page", "slide", "sheet", "section", "image"]


class ExtractedDocument(BaseModel):
    filename: str
    role: Literal["pitch_deck", "supporting"]
    file_type: FileType
    page_label: PageLabel
    page_count: int
    pages: list[PageContent] = Field(default_factory=list)
    images: list[PageImage] = Field(default_factory=list)
    financial_figures: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # Content that exists in the file but was NOT analyzed (rows past a cap, pages past the image limit...).
    # These feed the report's "not fully read" notice, so a low score is never silently caused by them.
    omissions: list[str] = Field(default_factory=list)

    @property
    def total_characters(self) -> int:
        return sum(len(p.text) + len(p.speaker_notes or "") for p in self.pages)

    @property
    def low_text_pages(self) -> list[int]:
        return [p.page_number for p in self.pages if p.is_low_text]


# ---------------------------------------------------------------------------
# AI response: company profile (phase 1)
# ---------------------------------------------------------------------------
class ExtractedField(BaseModel):
    value: str | None = None
    source_document: str | None = None
    source_page_or_slide: str | None = None
    confidence: Confidence = Confidence.LOW


COMPANY_FIELDS: dict[str, str] = {
    "company_name": "Company name",
    "company_website": "Company website",
    "industry": "Industry",
    "investment_category": "Investment category",
    "company_description": "Company description",
    "headquarters": "Headquarters",
    "fundraising_stage": "Fundraising stage",
    "target_raise": "Target raise",
    "amount_raised_to_date": "Amount raised to date",
    "investment_instrument": "Investment instrument",
    "valuation_or_cap": "Valuation or valuation cap",
    "current_revenue": "Current revenue",
    "revenue_growth": "Revenue growth",
    "monthly_burn_rate": "Monthly burn rate",
    "cash_runway": "Cash runway",
    "primary_product_or_technology": "Primary product or technology",
    "target_market": "Target market",
    "key_traction_milestones": "Key traction milestones",
    "regulatory_status": "Regulatory status",
    "intellectual_property_status": "Intellectual property status",
    "founders_and_management": "Founders and management team",
    "use_of_proceeds": "Use of proceeds",
}


class CompanyInformation(BaseModel):
    company_name: ExtractedField = Field(default_factory=ExtractedField)
    company_website: ExtractedField = Field(default_factory=ExtractedField)
    industry: ExtractedField = Field(default_factory=ExtractedField)
    investment_category: ExtractedField = Field(default_factory=ExtractedField)
    company_description: ExtractedField = Field(default_factory=ExtractedField)
    headquarters: ExtractedField = Field(default_factory=ExtractedField)
    fundraising_stage: ExtractedField = Field(default_factory=ExtractedField)
    target_raise: ExtractedField = Field(default_factory=ExtractedField)
    amount_raised_to_date: ExtractedField = Field(default_factory=ExtractedField)
    investment_instrument: ExtractedField = Field(default_factory=ExtractedField)
    valuation_or_cap: ExtractedField = Field(default_factory=ExtractedField)
    current_revenue: ExtractedField = Field(default_factory=ExtractedField)
    revenue_growth: ExtractedField = Field(default_factory=ExtractedField)
    monthly_burn_rate: ExtractedField = Field(default_factory=ExtractedField)
    cash_runway: ExtractedField = Field(default_factory=ExtractedField)
    primary_product_or_technology: ExtractedField = Field(default_factory=ExtractedField)
    target_market: ExtractedField = Field(default_factory=ExtractedField)
    key_traction_milestones: ExtractedField = Field(default_factory=ExtractedField)
    regulatory_status: ExtractedField = Field(default_factory=ExtractedField)
    intellectual_property_status: ExtractedField = Field(default_factory=ExtractedField)
    founders_and_management: ExtractedField = Field(default_factory=ExtractedField)
    use_of_proceeds: ExtractedField = Field(default_factory=ExtractedField)

    def value(self, field_name: str) -> str | None:
        field: ExtractedField = getattr(self, field_name)
        return field.value


class CompanyProfileResponse(BaseModel):
    """Phase-1 AI output: company facts, category and stage classification."""

    company_information: CompanyInformation
    investment_category: InvestmentCategory
    category_confidence: Confidence
    category_rationale: str
    fundraising_stage: FundraisingStage
    stage_confidence: Confidence
    stage_rationale: str


# ---------------------------------------------------------------------------
# AI response: assessment (phase 2)
# ---------------------------------------------------------------------------
class RequirementAssessment(BaseModel):
    requirement_id: str
    requirement_name: str
    assessment_category: str
    evidence_status: EvidenceStatus
    evidence_summary: str
    source_document: str | None = None
    source_page_or_slide: str | None = None
    confidence: Confidence = Confidence.MEDIUM
    recommended_action: str | None = None


class EvidenceReference(BaseModel):
    claim: str
    source_document: str
    source_page_or_slide: str | None = None
    excerpt: str | None = None


class DocumentInventoryItem(BaseModel):
    document_name: str
    document_type: str
    status: Literal["provided", "referenced_not_provided"]
    role: Literal["pitch_deck", "supporting", "referenced"]
    notes: str | None = None


class InvestorStrength(BaseModel):
    title: str
    detail: str
    source_document: str | None = None
    source_page_or_slide: str | None = None


class InvestorRedFlag(BaseModel):
    title: str
    detail: str
    finding_type: FindingType
    source_document: str | None = None
    source_page_or_slide: str | None = None


class PriorityRecommendation(BaseModel):
    priority: Priority
    material: str
    investor_rationale: str
    expected_impact: str
    assessment_category: str | None = None


class CategoryNarrative(BaseModel):
    assessment_category: str
    summary: str


class AIAssessmentResponse(BaseModel):
    """Phase-2 AI output. Contains judgements only; no numerical scores."""

    requirement_assessments: list[RequirementAssessment]
    assessment_categories: list[CategoryNarrative]
    evidence_references: list[EvidenceReference]
    document_inventory: list[DocumentInventoryItem]
    investor_strengths: list[InvestorStrength]
    investor_red_flags: list[InvestorRedFlag]
    priority_recommendations: list[PriorityRecommendation]
    executive_assessment: str
    analysis_limitations: list[str]


# ---------------------------------------------------------------------------
# Computed results and final assessment
# ---------------------------------------------------------------------------
class CategoryScore(BaseModel):
    key: str
    name: str
    weight: float
    score: float
    percentage: float
    applicable_requirements: int
    not_applicable_requirements: int
    status_counts: dict[str, int]
    performance_level: Literal["strong", "moderate", "weak", "not_assessed"]
    summary: str | None = None


class CriticalGap(BaseModel):
    requirement_id: str
    requirement_name: str
    assessment_category: str
    evidence_status: EvidenceStatus


class CoverageSummary(BaseModel):
    documents_uploaded: int
    supporting_documents_uploaded: int
    requirements_evaluated: int
    requirements_covered: int
    requirements_verified: int
    requirements_disclosed: int
    requirements_partial: int
    requirements_referenced: int
    requirements_not_evidenced: int
    requirements_not_applicable: int
    recommended_document_range: list[int]
    additional_documents_recommended: int
    largest_mismatch: str


class AssessmentScope(BaseModel):
    scope_type: Literal["preliminary_pitch_deck", "pitch_deck_and_supporting_documents"]
    label: str
    description: str


class AssessmentMetadata(BaseModel):
    assessment_date: str
    generated_at: str
    app_version: str
    model: str
    demo_mode: bool
    stage_overridden: bool = False
    category_overridden: bool = False
    extraction_warnings: list[str] = Field(default_factory=list)


class FundraisingAssessment(BaseModel):
    model_config = ConfigDict(use_enum_values=False)

    metadata: AssessmentMetadata
    company_information: CompanyInformation
    investment_category: InvestmentCategory
    category_confidence: Confidence
    category_rationale: str
    fundraising_stage: FundraisingStage
    stage_confidence: Confidence
    assessment_scope: AssessmentScope
    overall_score: float
    readiness_classification: str
    score_disclaimer: str
    assessment_categories: list[CategoryScore]
    requirement_assessments: list[RequirementAssessment]
    critical_gaps: list[CriticalGap]
    evidence_references: list[EvidenceReference]
    document_inventory: list[DocumentInventoryItem]
    coverage_summary: CoverageSummary
    investor_strengths: list[InvestorStrength]
    investor_red_flags: list[InvestorRedFlag]
    priority_recommendations: list[PriorityRecommendation]
    executive_assessment: str
    analysis_limitations: list[str]
    # Python-generated: files, pages, rows or images that were uploaded but not analyzed.
    reading_gaps: list[str] = Field(default_factory=list)
    # Python-generated readiness gate: open critical items cap the score and override the label.
    uncapped_score: float | None = None
    blocking_items: list[str] = Field(default_factory=list)
