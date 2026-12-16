"""Scoring engine, stage adjustment and category classification tests."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from src.category_classifier import classify_category, detect_stage, normalize_stage, resolve, stage_needs_confirmation
from src.document_extractor import UploadedFile, extract_documents
from src.models import (
    AIAssessmentResponse,
    CompanyProfileResponse,
    Confidence,
    EvidenceStatus,
    FundraisingStage,
    InvestmentCategory,
    RequirementAssessment,
)
from src.scoring_engine import (
    ConfigurationError,
    Framework,
    assemble_assessment,
    critical_gaps,
    display_score,
    score_categories,
)
from tests.conftest import make_assessment_json, make_profile_json


def _req(rid, category, status):
    return RequirementAssessment(
        requirement_id=rid, requirement_name=rid, assessment_category=category,
        evidence_status=status, evidence_summary="x",
    )


def test_config_weights_sum_to_100(framework):
    for category in framework.investment_categories:
        assert sum(framework.weights(category).values()) == 100


def test_invalid_weights_rejected(framework):
    broken = copy.deepcopy(framework.scoring)
    broken["category_weights"]["saas"]["legal_ip"] = 50
    with pytest.raises(ConfigurationError):
        Framework(broken, framework.requirements_config).validate()


def test_weighted_scoring_matches_hand_calculation(framework):
    # SaaS weights: overview 10, mechanics 15, product 15, market 25, financials 15, team 15, legal 5
    E = EvidenceStatus
    items = [
        _req("a", "investor_overview", E.VERIFIED_COVERAGE),   # 1.00
        _req("b", "investor_overview", E.PARTIAL),             # 0.40 -> avg 0.70 * 10 = 7.0
        _req("c", "fundraise_mechanics", E.DISCLOSED),         # 0.75 * 15 = 11.25
        _req("d", "product_technology", E.REFERENCED),         # 0.15 * 15 = 2.25
        _req("e", "market_traction", E.NOT_EVIDENCED),         # 0
        _req("f", "market_traction", E.NOT_APPLICABLE),        # excluded -> 0 * 25 = 0
        _req("g", "financials", E.DISCLOSED),                  # 11.25
        _req("h", "team_execution", E.VERIFIED_COVERAGE),      # 15
        _req("i", "legal_ip", E.PARTIAL),                      # 2.0
    ]
    scores, total = score_categories(items, InvestmentCategory.SAAS, framework)
    by_key = {s.key: s for s in scores}
    assert by_key["investor_overview"].score == pytest.approx(7.0)
    assert by_key["fundraise_mechanics"].score == pytest.approx(11.25)
    assert by_key["product_technology"].score == pytest.approx(2.25)
    assert by_key["market_traction"].score == 0
    assert by_key["market_traction"].applicable_requirements == 1
    assert by_key["market_traction"].not_applicable_requirements == 1
    assert total == pytest.approx(round(7.0 + 11.25 + 2.25 + 0 + 11.25 + 15 + 2.0, 1))


def test_not_applicable_excluded_from_denominator(framework):
    E = EvidenceStatus
    items = [_req("a", "legal_ip", E.VERIFIED_COVERAGE), _req("b", "legal_ip", E.NOT_APPLICABLE)]
    scores, _ = score_categories(items, InvestmentCategory.SAAS, framework)
    legal = next(s for s in scores if s.key == "legal_ip")
    assert legal.percentage == 100 and legal.score == 5


def test_fully_not_applicable_category_rescales_total(framework):
    E = EvidenceStatus
    items = [_req(k, k, E.VERIFIED_COVERAGE) for k in framework.assessment_categories if k != "legal_ip"]
    items.append(_req("legal", "legal_ip", E.NOT_APPLICABLE))
    scores, total = score_categories(items, InvestmentCategory.SAAS, framework)
    assert total == 100.0
    assert next(s for s in scores if s.key == "legal_ip").performance_level == "not_assessed"


@pytest.mark.parametrize("score,label", [
    (100, "Investor Ready"), (84.5, "Investor Ready"), (84.4, "Near Investor Ready"),
    (70, "Near Investor Ready"), (69.4, "Material Gaps"), (55, "Material Gaps"),
    (54.4, "Significant Preparation Required"), (40, "Significant Preparation Required"),
    (39.4, "Insufficient Evidence"), (0, "Insufficient Evidence"),
])
def test_readiness_bands(framework, score, label):
    assert framework.classify(score) == label


def test_display_score_rounds_half_up():
    assert display_score(84.5) == 85 and display_score(84.49) == 84


def test_stage_specific_requirements(framework):
    seed = {r["id"] for r in framework.applicable_requirements("saas", "seed")}
    series_a = {r["id"] for r in framework.applicable_requirements("saas", "series_a")}
    assert "sw_retention" not in seed and "sw_retention" in series_a
    assert "sw_unit_economics" not in seed and "fin_historical" in series_a
    assert "lg_material_contracts" in series_a and "lg_material_contracts" not in seed


def test_pre_revenue_life_sciences_not_penalized_for_revenue(framework):
    ls_seed = {r["id"] for r in framework.applicable_requirements("life_sciences", "seed")}
    assert not {"sw_revenue", "sw_revenue_growth", "fin_revenue_assumptions", "fin_revenue_assumptions_ls"} & ls_seed
    assert "ls_preclinical_clinical" in ls_seed


def test_category_specific_product_requirements(framework):
    deep = {r["id"] for r in framework.requirements_for_category("deep_tech")}
    assert "dt_trl" in deep and "ls_mechanism_of_action" not in deep and "sw_revenue" not in deep


def test_critical_gaps_flagged_independently(framework):
    E = EvidenceStatus
    items = [
        _req("fm_target_raise", "fundraise_mechanics", E.NOT_EVIDENCED),
        _req("fm_valuation", "fundraise_mechanics", E.PARTIAL),
        _req("lg_ip_ownership", "legal_ip", E.REFERENCED),
        _req("ov_company_overview", "investor_overview", E.NOT_EVIDENCED),
    ]
    gaps = {g.requirement_id for g in critical_gaps(items, "deep_tech", "seed", framework)}
    assert gaps == {"fm_target_raise", "lg_ip_ownership"}  # partial isn't a gap; overview isn't critical


def test_scoring_is_reproducible(framework):
    profile = CompanyProfileResponse.model_validate_json(make_profile_json())
    ai = AIAssessmentResponse.model_validate_json(make_assessment_json(framework, status="partial"))
    first = assemble_assessment(profile, ai, [], framework, model="m", demo_mode=False)
    second = assemble_assessment(profile, ai, [], framework, model="m", demo_mode=False)
    assert first.overall_score == second.overall_score == pytest.approx(40.0)


def test_unknown_stage_rejected_before_scoring(framework):
    profile = CompanyProfileResponse.model_validate_json(make_profile_json(stage="unknown"))
    ai = AIAssessmentResponse.model_validate_json(make_assessment_json(framework))
    with pytest.raises(ValueError):
        assemble_assessment(profile, ai, [], framework, model="m", demo_mode=False)


EXPECTED = {
    "seed_biotech": ("life_sciences", "seed"),
    "series_a_meddevice": ("life_sciences", "series_a"),
    "seed_deeptech": ("deep_tech", "seed"),
    "series_a_saas": ("saas", "series_a"),
    "seed_generaltech": ("general_tech", "seed"),
}


@pytest.mark.parametrize("scenario", list(EXPECTED))
def test_category_and_stage_classification(samples, settings, scenario):
    deck, supporting = samples["scenarios"][scenario]
    result = extract_documents(
        UploadedFile(deck.name, deck.read_bytes()), [UploadedFile(p.name, p.read_bytes()) for p in supporting], settings
    )
    category = classify_category(result.documents)
    stage, _, _ = detect_stage(result.documents)
    assert (category.category.value, stage.value) == EXPECTED[scenario]


def test_stage_normalization_and_confirmation():
    assert normalize_stage("Pre-Seed") == FundraisingStage.SEED
    assert normalize_stage("Series B") == FundraisingStage.SERIES_A
    assert normalize_stage("bridge") == FundraisingStage.UNKNOWN
    assert stage_needs_confirmation(FundraisingStage.UNKNOWN, Confidence.HIGH)
    assert stage_needs_confirmation(FundraisingStage.SEED, Confidence.LOW)
    assert not stage_needs_confirmation(FundraisingStage.SEED, Confidence.MEDIUM)


def test_manual_overrides():
    category, stage, cat_over, stage_over = resolve(
        InvestmentCategory.SAAS, FundraisingStage.SEED, InvestmentCategory.DEEP_TECH, None
    )
    assert (category, stage, cat_over, stage_over) == (InvestmentCategory.DEEP_TECH, FundraisingStage.SEED, True, False)
