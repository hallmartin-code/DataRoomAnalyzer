"""Investment category and fundraising stage classification helpers.

The AI performs the primary classification. These keyword heuristics are used in demo mode,
as a sanity signal, and to decide when the user must confirm the stage.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from src.models import Confidence, ExtractedDocument, FundraisingStage, InvestmentCategory

CATEGORY_KEYWORDS: dict[InvestmentCategory, list[str]] = {
    InvestmentCategory.LIFE_SCIENCES: [
        "therapeutic", "biotech", "clinical", "preclinical", "fda", "patients", "drug", "molecule",
        "diagnostic", "medical device", "510(k)", "ind", "pharma", "biomarker", "indication",
        "reimbursement", "medtech", "assay", "antibody", "trial", "cms",
    ],
    InvestmentCategory.DEEP_TECH: [
        "semiconductor", "robotics", "robot", "materials", "battery", "quantum", "photonic", "hardware",
        "manufacturing", "trl", "technology readiness", "prototype", "fusion", "energy storage",
        "lidar", "sensor", "chip", "fabrication", "electrolyzer", "physics",
    ],
    InvestmentCategory.SAAS: [
        "saas", "arr", "mrr", "subscription", "net revenue retention", "nrr", "churn", "seats",
        "enterprise software", "platform", "api", "cac", "ltv", "b2b software", "annual contract",
        "dashboard", "workflow", "cloud",
    ],
    InvestmentCategory.GENERAL_TECH: [
        "marketplace", "consumer", "app", "e-commerce", "ecommerce", "gmv", "take rate", "users",
        "community", "creator", "fintech", "mobile", "downloads", "d2c", "direct-to-consumer",
    ],
}

STAGE_PATTERNS: dict[FundraisingStage, list[str]] = {
    FundraisingStage.SERIES_A: [r"\bseries\s*a\b", r"\bseries\s*b\b"],
    FundraisingStage.SEED: [r"\bpre-?seed\b", r"\bseed\b", r"\bsafe\b", r"\bangel\b"],
}


@dataclass
class ClassificationResult:
    category: InvestmentCategory
    confidence: Confidence
    rationale: str
    scores: dict[str, int]


def _corpus(documents: list[ExtractedDocument]) -> str:
    parts = []
    for doc in documents:
        for page in doc.pages:
            parts.append(page.text)
            if page.speaker_notes:
                parts.append(page.speaker_notes)
    return "\n".join(parts).lower()


def _count(term: str, text: str) -> int:
    return len(re.findall(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text))


def classify_category(documents: list[ExtractedDocument]) -> ClassificationResult:
    text = _corpus(documents)
    scores = {
        cat.value: sum(min(_count(term, text), 5) for term in terms)
        for cat, terms in CATEGORY_KEYWORDS.items()
    }
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top, top_score = ranked[0]
    runner_up = ranked[1][1]
    if top_score == 0:
        return ClassificationResult(
            InvestmentCategory.GENERAL_TECH, Confidence.LOW,
            "No category-specific terminology found; defaulted to General Technology.", scores,
        )
    margin = (top_score - runner_up) / top_score
    confidence = Confidence.HIGH if margin >= 0.4 and top_score >= 8 else (
        Confidence.MEDIUM if margin >= 0.2 else Confidence.LOW
    )
    label = top.replace("_", " ").title()
    return ClassificationResult(
        InvestmentCategory(top), confidence,
        f"Keyword analysis favors {label} ({top_score} signals vs {runner_up} for the next category).",
        scores,
    )


def detect_stage(documents: list[ExtractedDocument]) -> tuple[FundraisingStage, Confidence, str]:
    """Detect the stage from the pitch deck. Supporting documents (e.g. cap tables listing prior
    seed investors) describe history rather than the current round, so they are ignored."""
    deck = [d for d in documents if d.role == "pitch_deck"] or documents
    text = _corpus(deck)
    hits = {
        stage: sum(len(re.findall(p, text)) for p in patterns) for stage, patterns in STAGE_PATTERNS.items()
    }
    series_a, seed = hits[FundraisingStage.SERIES_A], hits[FundraisingStage.SEED]
    if series_a == 0 and seed == 0:
        return FundraisingStage.UNKNOWN, Confidence.LOW, "No explicit round or stage language found."
    if series_a > 0:
        # A Series A deck commonly mentions its earlier seed round; the reverse is rarer.
        # Mixed signals (e.g. a seed deck naming a future Series A) => low confidence, user confirms.
        conf = Confidence.HIGH if seed == 0 else Confidence.LOW
        return FundraisingStage.SERIES_A, conf, "The pitch deck refers to a Series A round."
    conf = Confidence.HIGH if series_a == 0 else Confidence.MEDIUM
    return FundraisingStage.SEED, conf, "The materials refer to a seed / SAFE round."


def normalize_stage(value: str | None) -> FundraisingStage:
    """Map free-text stage labels to the two supported stages (or unknown)."""
    text = (value or "").strip().lower()
    if not text:
        return FundraisingStage.UNKNOWN
    if re.search(r"series\s*[a-z]|growth|late", text):
        return FundraisingStage.SERIES_A
    if re.search(r"seed|pre-?seed|angel|safe", text):
        return FundraisingStage.SEED
    try:
        return FundraisingStage(text)
    except ValueError:
        return FundraisingStage.UNKNOWN


def stage_needs_confirmation(stage: FundraisingStage, confidence: Confidence) -> bool:
    """The user must select the stage when it is unknown or low confidence."""
    return stage == FundraisingStage.UNKNOWN or confidence == Confidence.LOW


def resolve(
    detected_category: InvestmentCategory,
    detected_stage: FundraisingStage,
    category_override: InvestmentCategory | None,
    stage_override: FundraisingStage | None,
) -> tuple[InvestmentCategory, FundraisingStage, bool, bool]:
    """Apply manual overrides. Returns (category, stage, category_overridden, stage_overridden)."""
    category = category_override or detected_category
    stage = stage_override or detected_stage
    return (
        category,
        stage,
        category_override is not None and category_override != detected_category,
        stage_override is not None and stage_override != detected_stage,
    )
