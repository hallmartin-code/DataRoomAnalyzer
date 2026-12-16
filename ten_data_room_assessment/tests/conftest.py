"""Shared fixtures. AI calls are always mocked; no network access or API key is needed."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from config.settings import PROJECT_ROOT, Settings
from sample_data.generate_samples import build_all
from src.models import FundraisingStage, InvestmentCategory
from src.pipeline import load_framework


@pytest.fixture(scope="session")
def base_settings(tmp_path_factory) -> Settings:
    return Settings(
        api_key_present=False,
        output_dir=tmp_path_factory.mktemp("output"),
        logo_path=PROJECT_ROOT / "assets" / "logo.png",
    )


@pytest.fixture
def settings(base_settings, tmp_path) -> Settings:
    return replace(base_settings, output_dir=tmp_path / "output")


@pytest.fixture(scope="session")
def framework(base_settings):
    return load_framework(base_settings)


@pytest.fixture(scope="session")
def samples(tmp_path_factory) -> dict:
    out = tmp_path_factory.mktemp("samples")
    scenarios = build_all(out)
    return {"dir": out, "scenarios": scenarios}


# ---------------------------------------------------------------------------
# Fake Anthropic client
# ---------------------------------------------------------------------------
class _Stream:
    def __init__(self, message):
        self._message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self._message


class FakeMessages:
    def __init__(self, owner):
        self.owner = owner

    def stream(self, **params):
        self.owner.calls.append(params)
        item = self.owner.responses.pop(0) if len(self.owner.responses) > 1 else self.owner.responses[0]
        if isinstance(item, Exception):
            raise item
        text, stop_reason = item if isinstance(item, tuple) else (item, "end_turn")
        return _Stream(SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop_reason))


class FakeClient:
    """Mimics ``anthropic.Anthropic`` for ``messages.stream`` and ``beta.messages.stream``."""

    def __init__(self, responses: list):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.messages = FakeMessages(self)
        self.beta = SimpleNamespace(messages=FakeMessages(self))


@pytest.fixture
def fake_client_factory():
    return FakeClient


# ---------------------------------------------------------------------------
# Synthetic AI responses
# ---------------------------------------------------------------------------
LONG = (
    "Investors will expect independently substantiated evidence here because the current materials "
    "describe the claim only at a summary level without underlying data"
)


def make_profile_json(name="Acme Bio", category="life_sciences", stage="seed", stage_conf="high") -> str:
    def field(value, page="1"):
        return {"value": value, "source_document": "deck.pdf" if value else None,
                "source_page_or_slide": page if value else None, "confidence": "high" if value else "low"}

    info = {key: field(None) for key in [
        "company_name", "company_website", "industry", "investment_category", "company_description",
        "headquarters", "fundraising_stage", "target_raise", "amount_raised_to_date", "investment_instrument",
        "valuation_or_cap", "current_revenue", "revenue_growth", "monthly_burn_rate", "cash_runway",
        "primary_product_or_technology", "target_market", "key_traction_milestones", "regulatory_status",
        "intellectual_property_status", "founders_and_management", "use_of_proceeds",
    ]}
    info["company_name"] = field(name)
    info["target_raise"] = field("$3.0M", "9")
    info["investment_instrument"] = field("SAFE", "9")
    return json.dumps({
        "company_information": info,
        "investment_category": category,
        "category_confidence": "high",
        "category_rationale": "Therapeutics company.",
        "fundraising_stage": stage,
        "stage_confidence": stage_conf,
        "stage_rationale": "The deck describes a seed SAFE.",
    })


def make_assessment_json(framework, category="life_sciences", stage="seed", status="disclosed",
                         source="deck.pdf", long_text=False, recs=5) -> str:
    cat, stg = InvestmentCategory(category), FundraisingStage(stage)
    text = LONG if long_text else "Covered on the relevant slide."
    reqs = [
        {
            "requirement_id": r["id"], "requirement_name": r["name"], "assessment_category": r["assessment_category"],
            "evidence_status": status, "evidence_summary": text, "source_document": source,
            "source_page_or_slide": "3", "confidence": "medium", "recommended_action": None,
        }
        for r in framework.applicable_requirements(cat, stg)
    ]
    detail = (LONG + " and more") if long_text else "Supported by data on slide 4."
    return json.dumps({
        "requirement_assessments": reqs,
        "assessment_categories": [{"assessment_category": k, "summary": "Summary."} for k in framework.assessment_categories],
        "evidence_references": [{"claim": "64% reduction in aggregates", "source_document": source, "source_page_or_slide": "4", "excerpt": None}],
        "document_inventory": [
            {"document_name": "deck.pdf", "document_type": "Pitch deck", "status": "provided", "role": "pitch_deck", "notes": None},
            {"document_name": "Preclinical data package", "document_type": "Data package", "status": "provided", "role": "supporting", "notes": "Mentioned as available on request"},
        ],
        "investor_strengths": [{"title": f"Strength number {i} with a long title", "detail": detail, "source_document": source, "source_page_or_slide": "4"} for i in range(4)],
        "investor_red_flags": [{"title": f"Red flag {i}", "detail": detail, "finding_type": "information_gap", "source_document": None, "source_page_or_slide": None} for i in range(4)],
        "priority_recommendations": [
            {"priority": p, "material": f"Material {i} prepared for investors with detail", "investor_rationale": detail, "expected_impact": "Removes a blocker.", "assessment_category": "legal_ip"}
            for i, p in enumerate(["medium", "critical", "high", "high", "medium", "critical"][:recs])
        ],
        "executive_assessment": (
            "The company presents a credible scientific thesis with early preclinical evidence, but fundraising "
            "terms and supporting documentation remain incomplete. The most important next step is assembling "
            "the preclinical data package and IP license for investors."
        ),
        "analysis_limitations": ["Pitch deck only."],
    })
