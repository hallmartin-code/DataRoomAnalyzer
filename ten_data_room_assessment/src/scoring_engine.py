"""Deterministic Fundraising Readiness scoring. All arithmetic happens here, never in the AI."""
from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from src.models import (
    AIAssessmentResponse,
    AssessmentMetadata,
    AssessmentScope,
    CategoryScore,
    CompanyProfileResponse,
    CoverageSummary,
    CriticalGap,
    EvidenceStatus,
    ExtractedDocument,
    FindingType,
    FundraisingAssessment,
    FundraisingStage,
    InvestmentCategory,
    InvestorRedFlag,
    Priority,
    PriorityRecommendation,
    RequirementAssessment,
)
from src.utils import APP_VERSION
from src.validators import enforce_evidence_rules, normalize_findings, reconcile_inventory

SCORE_DISCLAIMER = (
    "This score assesses the submitted evidence and fundraising readiness. It is not a prediction "
    "of investment success, a measure of company quality, independent verification, or investment advice."
)


class ConfigurationError(ValueError):
    pass


@dataclass
class Framework:
    """Scoring weights, evidence multipliers and requirements loaded from JSON configuration."""

    scoring: dict
    requirements_config: dict

    @classmethod
    def load(cls, scoring_path: Path, requirements_path: Path) -> "Framework":
        framework = cls(
            scoring=json.loads(Path(scoring_path).read_text(encoding="utf-8")),
            requirements_config=json.loads(Path(requirements_path).read_text(encoding="utf-8")),
        )
        framework.validate()
        return framework

    # -- configuration accessors -------------------------------------------
    @property
    def assessment_categories(self) -> dict[str, str]:
        return self.scoring["assessment_categories"]

    @property
    def investment_categories(self) -> dict[str, str]:
        return self.scoring["investment_categories"]

    @property
    def stages(self) -> dict[str, str]:
        return self.scoring["fundraising_stages"]

    @property
    def multipliers(self) -> dict[str, float]:
        return self.scoring["evidence_multipliers"]

    def weights(self, category: InvestmentCategory | str) -> dict[str, float]:
        return self.scoring["category_weights"][_value(category)]

    def benchmark(self, category: InvestmentCategory | str, stage: FundraisingStage | str) -> list[int]:
        return list(self.scoring["document_benchmarks"][_value(category)][_value(stage)])

    def stage_priorities(self, stage: FundraisingStage | str) -> list[str]:
        return self.requirements_config["stage_priorities"][_value(stage)]

    def category_guidance(self, category: InvestmentCategory | str) -> str:
        return self.requirements_config["category_guidance"][_value(category)]

    def requirements_for_category(self, category: InvestmentCategory | str) -> list[dict]:
        """All requirements relevant to the investment category (stage-excluded ones become N/A)."""
        cat = _value(category)
        return [
            r for r in self.requirements_config["requirements"]
            if r["categories"] == "all" or cat in r["categories"]
        ]

    def applicable_requirements(
        self, category: InvestmentCategory | str, stage: FundraisingStage | str
    ) -> list[dict]:
        stg = _value(stage)
        return [r for r in self.requirements_for_category(category) if stg in r["stages"]]

    def is_critical(self, requirement: dict, category: InvestmentCategory | str, stage: FundraisingStage | str) -> bool:
        if _value(stage) in requirement.get("critical_stages", []):
            return True
        critical_categories = requirement.get("critical_categories", [])
        return bool(critical_categories) and _value(category) in critical_categories

    def blocker_gate(self) -> dict:
        return self.scoring.get("blocker_gate") or {"score_cap": 54, "label": "Blocked: fix {count} critical item{plural}"}

    def classify(self, score: float) -> str:
        display = display_score(score)
        for band in sorted(self.scoring["readiness_bands"], key=lambda b: -b["min"]):
            if display >= band["min"]:
                return band["label"]
        return self.scoring["readiness_bands"][-1]["label"]

    def performance_level(self, percentage: float) -> str:
        for band in sorted(self.scoring["category_performance_bands"], key=lambda b: -b["min_pct"]):
            if percentage >= band["min_pct"]:
                return band["level"]
        return "weak"

    def validate(self) -> None:
        keys = set(self.assessment_categories)
        for category, weights in self.scoring["category_weights"].items():
            if set(weights) != keys:
                raise ConfigurationError(f"Weights for '{category}' must cover all assessment categories.")
            if not math.isclose(sum(weights.values()), 100.0):
                raise ConfigurationError(f"Weights for '{category}' sum to {sum(weights.values())}, not 100.")
        for status in EvidenceStatus:
            if status != EvidenceStatus.NOT_APPLICABLE and status.value not in self.multipliers:
                raise ConfigurationError(f"Missing evidence multiplier for '{status.value}'.")
        ids = [r["id"] for r in self.requirements_config["requirements"]]
        if len(ids) != len(set(ids)):
            raise ConfigurationError("Requirement ids must be unique.")
        for req in self.requirements_config["requirements"]:
            if req["assessment_category"] not in keys:
                raise ConfigurationError(f"Requirement '{req['id']}' has an unknown assessment category.")
        for category in self.investment_categories:
            for stage in self.stages:
                present = {r["assessment_category"] for r in self.applicable_requirements(category, stage)}
                if present != keys:
                    raise ConfigurationError(
                        f"Every assessment category needs at least one requirement for {category}/{stage}."
                    )


def _value(item) -> str:
    return item.value if hasattr(item, "value") else str(item)


def display_score(score: float) -> int:
    """Round half up for display and band classification (avoids banker's rounding)."""
    return int(math.floor(score + 0.5))


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def score_categories(
    assessments: list[RequirementAssessment],
    category: InvestmentCategory | str,
    framework: Framework,
    narratives: dict[str, str] | None = None,
) -> tuple[list[CategoryScore], float]:
    """Score each assessment category and return (category scores, total score out of 100).

    Category score = mean evidence multiplier of applicable requirements x category weight.
    Not Applicable requirements are excluded from the denominator. If an entire category is
    Not Applicable, the remaining weights are rescaled so the total stays on a 100-point scale.
    """
    weights = framework.weights(category)
    multipliers = framework.multipliers
    narratives = narratives or {}
    results: list[CategoryScore] = []
    assessed_weight = 0.0
    raw_total = 0.0

    for key, name in framework.assessment_categories.items():
        items = [a for a in assessments if a.assessment_category == key]
        applicable = [a for a in items if a.evidence_status != EvidenceStatus.NOT_APPLICABLE]
        counts = Counter(a.evidence_status.value for a in items)
        weight = float(weights[key])
        if applicable:
            average = sum(multipliers[a.evidence_status.value] for a in applicable) / len(applicable)
            score = average * weight
            percentage = average * 100
            level = framework.performance_level(percentage)
            assessed_weight += weight
            raw_total += score
        else:
            score, percentage, level = 0.0, 0.0, "not_assessed"
        results.append(
            CategoryScore(
                key=key,
                name=name,
                weight=weight,
                score=round(score, 2),
                percentage=round(percentage, 1),
                applicable_requirements=len(applicable),
                not_applicable_requirements=len(items) - len(applicable),
                status_counts=dict(counts),
                performance_level=level,  # type: ignore[arg-type]
                summary=narratives.get(key),
            )
        )

    total = raw_total * 100.0 / assessed_weight if assessed_weight else 0.0
    return results, round(total, 1)


def critical_gaps(
    assessments: list[RequirementAssessment],
    category: InvestmentCategory | str,
    stage: FundraisingStage | str,
    framework: Framework,
) -> list[CriticalGap]:
    """Critical requirements with no substantive evidence, flagged independently of the score."""
    gap_statuses = set(framework.scoring.get("critical_gap_statuses", ["not_evidenced", "referenced"]))
    reqs = {r["id"]: r for r in framework.requirements_for_category(category)}
    gaps = []
    for a in assessments:
        req = reqs.get(a.requirement_id)
        if req and a.evidence_status.value in gap_statuses and framework.is_critical(req, category, stage):
            gaps.append(
                CriticalGap(
                    requirement_id=a.requirement_id,
                    requirement_name=a.requirement_name,
                    assessment_category=a.assessment_category,
                    evidence_status=a.evidence_status,
                )
            )
    return gaps


def coverage_summary(
    assessments: list[RequirementAssessment],
    documents: list[ExtractedDocument],
    category: InvestmentCategory | str,
    stage: FundraisingStage | str,
    framework: Framework,
    category_scores: list[CategoryScore],
) -> CoverageSummary:
    counts = Counter(a.evidence_status for a in assessments)
    applicable = [a for a in assessments if a.evidence_status != EvidenceStatus.NOT_APPLICABLE]
    supporting = sum(1 for d in documents if d.role == "supporting")
    low, high = framework.benchmark(category, stage)

    reqs = {r["id"]: r for r in framework.requirements_for_category(category)}
    needed_docs = {
        reqs[a.requirement_id].get("typical_document", a.requirement_name)
        for a in applicable
        if a.evidence_status != EvidenceStatus.VERIFIED_COVERAGE and a.requirement_id in reqs
    }
    needed_docs.discard("Pitch deck")
    additional = min(len(needed_docs), max(0, high - len(documents)))

    covered = counts[EvidenceStatus.VERIFIED_COVERAGE] + counts[EvidenceStatus.DISCLOSED]
    mismatch = _largest_mismatch(len(documents), supporting, covered, len(applicable), low, category_scores)

    return CoverageSummary(
        documents_uploaded=len(documents),
        supporting_documents_uploaded=supporting,
        requirements_evaluated=len(applicable),
        requirements_covered=covered,
        requirements_verified=counts[EvidenceStatus.VERIFIED_COVERAGE],
        requirements_disclosed=counts[EvidenceStatus.DISCLOSED],
        requirements_partial=counts[EvidenceStatus.PARTIAL],
        requirements_referenced=counts[EvidenceStatus.REFERENCED],
        requirements_not_evidenced=counts[EvidenceStatus.NOT_EVIDENCED],
        requirements_not_applicable=counts[EvidenceStatus.NOT_APPLICABLE],
        recommended_document_range=[low, high],
        additional_documents_recommended=additional,
        largest_mismatch=mismatch,
    )


def _largest_mismatch(
    total_docs: int, supporting: int, covered: int, evaluated: int, benchmark_low: int,
    category_scores: list[CategoryScore],
) -> str:
    coverage_pct = (covered / evaluated * 100) if evaluated else 0
    assessed = [c for c in category_scores if c.performance_level != "not_assessed"]
    weakest = max(assessed, key=lambda c: c.weight - c.score) if assessed else None
    if supporting >= 3 and coverage_pct < 60 and weakest:
        return (
            f"{total_docs} documents were submitted, yet only {covered} of {evaluated} requirements are "
            f"covered; volume is not translating into decision-useful evidence, most notably in "
            f"{weakest.name} ({weakest.score:.1f}/{weakest.weight:.0f})."
        )
    if weakest:
        gap = weakest.weight - weakest.score
        prefix = (
            "With only the pitch deck submitted, "
            if supporting == 0
            else f"With {total_docs} of a recommended {benchmark_low}+ documents, "
        )
        return (
            f"{prefix}{weakest.name} shows the largest gap: {weakest.score:.1f} of "
            f"{weakest.weight:.0f} points ({gap:.1f} points unrealized)."
        )
    return "Insufficient information to identify a coverage mismatch."


def fallback_recommendations(
    assessments: list[RequirementAssessment],
    category: InvestmentCategory | str,
    stage: FundraisingStage | str,
    framework: Framework,
) -> list[PriorityRecommendation]:
    """Deterministic recommendations used to complete a five-item checklist when needed."""
    reqs = {r["id"]: r for r in framework.requirements_for_category(category)}
    weights = framework.weights(category)
    multipliers = framework.multipliers
    candidates = []
    for a in assessments:
        if a.evidence_status in (EvidenceStatus.NOT_APPLICABLE, EvidenceStatus.VERIFIED_COVERAGE):
            continue
        req = reqs.get(a.requirement_id)
        if not req:
            continue
        critical = framework.is_critical(req, category, stage)
        unrealized = weights[a.assessment_category] * (1 - multipliers[a.evidence_status.value])
        candidates.append((critical, unrealized, a, req))
    candidates.sort(key=lambda c: (not c[0], -c[1]))

    recs: list[PriorityRecommendation] = []
    seen_docs: set[str] = set()
    for critical, unrealized, a, req in candidates:
        doc = req.get("typical_document", a.requirement_name)
        if doc in seen_docs or doc == "Pitch deck":
            continue
        seen_docs.add(doc)
        if critical and a.evidence_status in (EvidenceStatus.NOT_EVIDENCED, EvidenceStatus.REFERENCED):
            priority = Priority.CRITICAL
        elif unrealized >= 4 or critical:
            priority = Priority.HIGH
        else:
            priority = Priority.MEDIUM
        recs.append(
            PriorityRecommendation(
                priority=priority,
                material=doc,
                investor_rationale=f"Substantiates {a.requirement_name.lower()}, currently {a.evidence_status.label.lower()}.",
                expected_impact=(
                    "Removes a potential investment blocker." if priority == Priority.CRITICAL
                    else "Strengthens investor conviction in this area."
                ),
                assessment_category=a.assessment_category,
            )
        )
        if len(recs) >= 5:
            break
    return recs


# ---------------------------------------------------------------------------
# Final assembly
# ---------------------------------------------------------------------------


def blocking_items(gaps: list[CriticalGap], red_flags: list[InvestorRedFlag]) -> list[str]:
    """Open critical items: critical requirements without adequate evidence, plus adverse findings that the
    materials themselves confirm (e.g. conflicting round terms)."""
    items = [f"{g.requirement_name} ({g.evidence_status.label.lower()})" for g in gaps]
    items += [f"{f.title} (confirmed finding)" for f in red_flags if f.finding_type == FindingType.CONFIRMED_ADVERSE_FINDING]
    return items


def apply_blocker_gate(total: float, blockers: list[str], framework: Framework) -> tuple[float, str, float | None]:
    """Return (score, label, uncapped score or None). Any open critical item caps the score and overrides the
    band label, so a report can never show "Near Investor Ready" next to an unresolved deal blocker."""
    if not blockers:
        return total, framework.classify(total), None
    gate = framework.blocker_gate()
    count = len(blockers)
    label = gate["label"].format(count=count, plural="" if count == 1 else "s")
    capped = min(total, float(gate["score_cap"]))
    return capped, label, (total if capped < total else None)


def assemble_assessment(
    profile: CompanyProfileResponse,
    ai_response: AIAssessmentResponse,
    documents: list[ExtractedDocument],
    framework: Framework,
    *,
    model: str,
    demo_mode: bool,
    category_overridden: bool = False,
    stage_overridden: bool = False,
    extraction_warnings: list[str] | None = None,
    reading_gaps: list[str] | None = None,
    assessment_date: date | None = None,
) -> FundraisingAssessment:
    """Validate the AI judgements against the framework, score them, and build the final record."""
    category = profile.investment_category
    stage = profile.fundraising_stage
    if stage == FundraisingStage.UNKNOWN:
        raise ValueError("A fundraising stage (Seed or Series A) must be selected before scoring.")

    all_reqs = framework.requirements_for_category(category)
    applicable_ids = {r["id"] for r in framework.applicable_requirements(category, stage)}
    requirements, rule_notes = enforce_evidence_rules(
        ai_response.requirement_assessments, all_reqs, applicable_ids, documents
    )

    narratives = {n.assessment_category: n.summary for n in ai_response.assessment_categories}
    category_scores, total = score_categories(requirements, category, framework, narratives)
    gaps = critical_gaps(requirements, category, stage, framework)
    coverage = coverage_summary(requirements, documents, category, stage, framework, category_scores)

    strengths, red_flags, recs = normalize_findings(
        ai_response.investor_strengths,
        ai_response.investor_red_flags,
        ai_response.priority_recommendations,
        fallback_recommendations(requirements, category, stage, framework),
    )

    supporting = [d for d in documents if d.role == "supporting"]
    if supporting:
        scope = AssessmentScope(
            scope_type="pitch_deck_and_supporting_documents",
            label="Pitch deck + supporting documents",
            description=f"Based on the pitch deck and {len(supporting)} supporting document(s).",
        )
    else:
        scope = AssessmentScope(
            scope_type="preliminary_pitch_deck",
            label="Preliminary pitch-deck-based assessment",
            description="Based on the pitch deck only; no supporting data room documents were provided.",
        )

    limitations = list(ai_response.analysis_limitations)
    if not supporting:
        limitations.insert(0, "Preliminary assessment: only the pitch deck was submitted.")
    if demo_mode:
        limitations.insert(0, "DEMONSTRATION MODE: generated by keyword heuristics, not AI analysis.")
    limitations.extend(rule_notes[:5])

    blockers = blocking_items(gaps, red_flags)
    score, label, uncapped = apply_blocker_gate(total, blockers, framework)

    now = datetime.now()
    return FundraisingAssessment(
        metadata=AssessmentMetadata(
            assessment_date=(assessment_date or now.date()).isoformat(),
            generated_at=now.isoformat(timespec="seconds"),
            app_version=APP_VERSION,
            model="demo-heuristics" if demo_mode else model,
            demo_mode=demo_mode,
            category_overridden=category_overridden,
            stage_overridden=stage_overridden,
            extraction_warnings=extraction_warnings or [],
        ),
        company_information=profile.company_information,
        investment_category=category,
        category_confidence=profile.category_confidence,
        category_rationale=profile.category_rationale,
        fundraising_stage=stage,
        stage_confidence=profile.stage_confidence,
        assessment_scope=scope,
        overall_score=score,
        readiness_classification=label,
        uncapped_score=uncapped,
        blocking_items=blockers,
        reading_gaps=list(reading_gaps or []),
        score_disclaimer=SCORE_DISCLAIMER,
        assessment_categories=category_scores,
        requirement_assessments=requirements,
        critical_gaps=gaps,
        evidence_references=ai_response.evidence_references,
        document_inventory=reconcile_inventory(ai_response.document_inventory, documents),
        coverage_summary=coverage,
        investor_strengths=strengths,
        investor_red_flags=red_flags,
        priority_recommendations=recs,
        executive_assessment=ai_response.executive_assessment,
        analysis_limitations=limitations,
    )
