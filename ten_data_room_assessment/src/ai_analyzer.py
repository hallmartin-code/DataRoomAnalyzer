"""AI analysis (Anthropic Claude) with structured-output validation, plus a demo-mode analyzer.

The live analyzer makes two calls that share a cached document prefix:
1. ``extract_profile``: company information, category and stage.
2. ``assess``: requirement-level evidence classification and findings.

Responses are validated with Pydantic; malformed responses are retried a bounded number of
times with the validation errors fed back. Document content and credentials are never logged.
"""
from __future__ import annotations

import json
import re
from typing import Callable, Protocol, TypeVar

from pydantic import BaseModel

from config.settings import Settings
from src.assessment_prompt import (
    SYSTEM_PROMPT,
    assessment_task_prompt,
    build_corpus,
    profile_task_prompt,
    strict_json_schema,
)
from src.category_classifier import classify_category, detect_stage
from src.models import (
    AIAssessmentResponse,
    CategoryNarrative,
    CompanyInformation,
    CompanyProfileResponse,
    Confidence,
    DocumentInventoryItem,
    EvidenceReference,
    EvidenceStatus,
    ExtractedDocument,
    ExtractedField,
    FindingType,
    InvestorRedFlag,
    InvestorStrength,
    RequirementAssessment,
)
from src.scoring_engine import Framework
from src.utils import get_logger, word_count
from src.validators import (
    AnalysisError,
    MalformedResponseError,
    parse_json_payload,
    validate_assessment_response,
    validate_profile_response,
)

log = get_logger(__name__)

M = TypeVar("M", bound=BaseModel)
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class Analyzer(Protocol):
    demo_mode: bool
    model_name: str
    notices: list[str]

    def extract_profile(self, documents: list[ExtractedDocument]) -> CompanyProfileResponse: ...

    def assess(self, documents: list[ExtractedDocument], profile: CompanyProfileResponse) -> AIAssessmentResponse: ...


def create_analyzer(settings: Settings, framework: Framework, client=None) -> Analyzer:
    """Return the live analyzer when credentials exist, otherwise the demo analyzer."""
    if client is None and settings.demo_mode:
        return DemoAnalyzer(framework)
    return ClaudeAnalyzer(settings, framework, client=client)


def _assessment_prompt_args(framework: Framework, profile: CompanyProfileResponse) -> dict:
    category, stage = profile.investment_category, profile.fundraising_stage
    requirements = framework.applicable_requirements(category, stage)
    confirmed = {
        key: field["value"]
        for key, field in profile.company_information.model_dump(mode="json").items()
        if isinstance(field, dict) and field.get("value")
    }
    return {
        "company_name": profile.company_information.company_name.value or "the company",
        "category": category,
        "stage": stage,
        "category_label": framework.investment_categories[category.value],
        "stage_label": framework.stages[stage.value],
        "category_guidance": framework.category_guidance(category),
        "stage_priorities": framework.stage_priorities(stage),
        "requirements": requirements,
        "critical_ids": {r["id"] for r in requirements if framework.is_critical(r, category, stage)},
        "assessment_categories": framework.assessment_categories,
        "confirmed_profile_json": json.dumps(confirmed, indent=1),
    }


# ---------------------------------------------------------------------------
# Live analyzer
# ---------------------------------------------------------------------------
class ClaudeAnalyzer:
    demo_mode = False

    def __init__(self, settings: Settings, framework: Framework, client=None):
        self.settings = settings
        self.framework = framework
        self.model_name = settings.model
        self.notices: list[str] = []
        self._structured = settings.use_structured_outputs
        self._fallback = settings.use_server_fallback
        self._corpus_cache: tuple[int, object] | None = None
        if client is not None:
            self.client = client
        else:
            try:
                import anthropic
            except ImportError as exc:  # pragma: no cover - dependency is in requirements.txt
                raise AnalysisError("The 'anthropic' package is not installed. Run: pip install -r requirements.txt") from exc
            self.client = anthropic.Anthropic(
                timeout=settings.request_timeout_seconds, max_retries=settings.sdk_max_retries
            )

    # -- public API ----------------------------------------------------------
    def extract_profile(self, documents: list[ExtractedDocument]) -> CompanyProfileResponse:
        corpus = self._corpus(documents)
        return self._call_validated(
            corpus.content_blocks, profile_task_prompt(), CompanyProfileResponse, validate_profile_response,
            max_tokens=min(self.settings.max_output_tokens, 16000),
        )

    def assess(self, documents: list[ExtractedDocument], profile: CompanyProfileResponse) -> AIAssessmentResponse:
        corpus = self._corpus(documents)
        task = assessment_task_prompt(**_assessment_prompt_args(self.framework, profile))
        return self._call_validated(
            corpus.content_blocks, task, AIAssessmentResponse, validate_assessment_response,
            max_tokens=self.settings.max_output_tokens,
        )

    # -- internals -----------------------------------------------------------
    def _corpus(self, documents: list[ExtractedDocument]):
        key = hash(tuple((d.filename, d.page_count, d.total_characters) for d in documents))
        if self._corpus_cache and self._corpus_cache[0] == key:
            return self._corpus_cache[1]
        corpus = build_corpus(documents, self.settings.max_prompt_characters, self.settings.max_images)
        for notice in corpus.notices:
            if notice not in self.notices:
                self.notices.append(notice)
        self._corpus_cache = (key, corpus)
        return corpus

    def _call_validated(
        self,
        document_blocks: list[dict],
        task: str,
        model_cls: type[M],
        validator: Callable[[dict], M],
        max_tokens: int,
    ) -> M:
        schema = strict_json_schema(model_cls)
        feedback: str | None = None
        last_error: Exception | None = None
        for attempt in range(1, self.settings.validation_max_attempts + 1):
            content = [*document_blocks, {"type": "text", "text": task}]
            if feedback:
                content.append({"type": "text", "text": feedback})
            try:
                text = self._request(content, schema, max_tokens)
                return validator(parse_json_payload(text))
            except MalformedResponseError as exc:
                last_error = exc
                log.warning("AI response failed validation (attempt %d of %d).", attempt, self.settings.validation_max_attempts)
                feedback = (
                    "Your previous response was rejected by the validator:\n"
                    f"{exc}\nReturn the complete, corrected JSON object only, matching the schema exactly."
                )
        raise MalformedResponseError(
            f"The AI response could not be validated after {self.settings.validation_max_attempts} attempts. {last_error}"
        )

    def _request(self, content: list[dict], schema: dict, max_tokens: int) -> str:
        import anthropic

        output_config: dict = {"effort": self.settings.effort}
        if self._structured:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        params = {
            "model": self.settings.model,
            "max_tokens": max_tokens,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": content}],
            "output_config": output_config,
        }
        try:
            message = self._stream(params)
        except anthropic.BadRequestError as exc:
            # Degrade gracefully if an optional feature is unsupported for this model/account.
            if self._structured:
                log.warning("Structured outputs rejected (%s); retrying with prompt-enforced JSON.", exc.status_code)
                self._structured = False
                return self._request(content, schema, max_tokens)
            if self._fallback:
                log.warning("Server-side fallback rejected; retrying without it.")
                self._fallback = False
                return self._request(content, schema, max_tokens)
            raise AnalysisError(f"The AI provider rejected the request: {_safe_message(exc)}") from None
        except anthropic.AuthenticationError:
            raise AnalysisError("The Anthropic API key is invalid. Check ANTHROPIC_API_KEY in your .env file.") from None
        except anthropic.PermissionDeniedError:
            raise AnalysisError("The Anthropic API key does not have permission to use this model.") from None
        except anthropic.NotFoundError:
            raise AnalysisError(f"Model '{self.settings.model}' was not found. Check ANTHROPIC_MODEL in .env.") from None
        except anthropic.RateLimitError:
            raise AnalysisError("The AI provider is rate limiting requests. Wait a minute and try again.") from None
        except anthropic.APITimeoutError:
            raise AnalysisError("The AI request timed out. Try again, or increase ANTHROPIC_TIMEOUT_SECONDS.") from None
        except anthropic.APIConnectionError:
            raise AnalysisError("Could not connect to the AI provider. Check your network connection.") from None
        except anthropic.APIStatusError as exc:
            raise AnalysisError(f"The AI provider returned an error (HTTP {exc.status_code}). Try again shortly.") from None

        if message.stop_reason == "refusal":
            raise AnalysisError("The AI model declined to analyze these materials.")
        text = "".join(getattr(b, "text", "") for b in message.content if getattr(b, "type", "") == "text")
        if message.stop_reason == "max_tokens":
            raise MalformedResponseError(
                "The response was cut off at the output limit. Keep every text field within its word limit."
            )
        return text

    def _stream(self, params: dict):
        if self._fallback:
            with self.client.beta.messages.stream(**params, betas=[FALLBACK_BETA], fallbacks="default") as stream:
                return stream.get_final_message()
        with self.client.messages.stream(**params) as stream:
            return stream.get_final_message()


def _safe_message(exc) -> str:
    message = getattr(exc, "message", "") or str(exc)
    return re.sub(r"\s+", " ", message)[:200]


# ---------------------------------------------------------------------------
# Demo analyzer (no API credentials required)
# ---------------------------------------------------------------------------
_REGEX_FIELDS: dict[str, str] = {
    "target_raise": r"(?:raising|raise of|seeking|round size:?|the ask:?)\s+(?:an?\s+)?(\$\s?[\d.,]+\s?(?:[MKmk]|million|thousand)?)",
    "investment_instrument": r"\b(SAFE|convertible notes?|priced equity round|priced round|Series A Preferred|preferred stock)\b",
    "valuation_or_cap": r"(\$\s?[\d.,]+\s?[MBmb]\s+(?:pre-money|post-money)\s+valuation|(?:pre-money|post-money)\s+valuation(?:\s+of)?:?\s+\$\s?[\d.,]+\s?[MBmb]?|\$\s?[\d.,]+\s?[MB]\s+valuation\s+cap|valuation cap(?:\s+of)?:?\s+\$\s?[\d.,]+\s?[MBmb]?)",
    "current_revenue": r"((?:revenue|ARR|MRR|GMV)\s+of\s+\$\s?[\d.,]+\s?[MKmk]?[^.;\n]{0,40}|\$\s?[\d.,]+\s?[MKmk]?\s+(?:ARR|MRR|annual recurring revenue|in revenue|revenue|monthly GMV|GMV))",
    "revenue_growth": r"(\d+(?:\.\d+)?%\s+(?:MoM|YoY|month-over-month|year-over-year)[^.\n]{0,40})",
    "monthly_burn_rate": r"burn(?:\s+rate)?(?:\s+of)?:?\s+(\$\s?[\d.,]+\s?[Kk]?(?:\s?/\s?mo(?:nth)?|\s+per month|\s+monthly)?)",
    "cash_runway": r"(\d+\s+months?\s+of\s+runway|runway\s+of\s+\d+\s+months?|\d+[- ]month\s+runway)",
    "amount_raised_to_date": r"(\$\s?[\d.,]+\s?[MKmk]?\s+(?:raised to date|previously raised|raised from|committed))",
    "headquarters": r"(?:headquartered in|based in|HQ:)\s+([A-Z][A-Za-z .]+,\s?[A-Z][A-Za-z]+)",
    "company_website": r"\b((?:https?://)?(?:www\.)?[a-z0-9-]+\.(?:com|io|ai|co|bio|health|tech|net))\b",
}
_TITLE_FIELDS: dict[str, tuple[str, ...]] = {
    "use_of_proceeds": ("use of funds", "use of proceeds"),
    "founders_and_management": ("team", "leadership", "founders"),
    "primary_product_or_technology": ("product", "solution", "technology", "platform"),
    "target_market": ("market",),
    "key_traction_milestones": ("traction", "milestone", "progress"),
}
_LINE_FIELDS: dict[str, tuple[str, ...]] = {
    "regulatory_status": ("fda", "510(k)", "ce mark", "de novo", "ind ", "regulatory"),
    "intellectual_property_status": ("patent", "exclusive license", "trade secret"),
}
_REFERENCED = re.compile(r"available (?:up)?on request|in the data room|available in (?:the )?data room|to be provided", re.I)


class DemoAnalyzer:
    """Deterministic keyword heuristics that exercise the full pipeline without an API key."""

    demo_mode = True
    model_name = "demo-heuristics"

    def __init__(self, framework: Framework):
        self.framework = framework
        self.notices: list[str] = ["Demonstration mode: results use keyword heuristics, not AI analysis."]

    def extract_profile(self, documents: list[ExtractedDocument]) -> CompanyProfileResponse:
        deck = next(d for d in documents if d.role == "pitch_deck")
        info = CompanyInformation()
        first = deck.pages[0] if deck.pages else None
        if first and (first.title or first.text):
            name = (first.title or first.text.splitlines()[0]).strip()
            info.company_name = ExtractedField(value=name[:80], source_document=deck.filename, source_page_or_slide="1", confidence=Confidence.MEDIUM)
            body = first.text.replace(first.title or "", "", 1).strip()
            body_lines = [ln.strip(_BULLETS) for ln in body.splitlines() if ln.strip(_BULLETS)]
            if body_lines:
                info.company_description = ExtractedField(value=body_lines[0][:220], source_document=deck.filename, source_page_or_slide="1", confidence=Confidence.LOW)

        for field_name, pattern in _REGEX_FIELDS.items():
            info = _set_field(info, field_name, _search_pages(documents, pattern))
        for field_name, titles in _TITLE_FIELDS.items():
            info = _set_field(info, field_name, _page_by_title(deck, titles))
        for field_name, terms in _LINE_FIELDS.items():
            info = _set_field(info, field_name, _line_with(documents, terms))

        classification = classify_category(documents)
        stage, stage_conf, stage_reason = detect_stage(documents)
        category_label = self.framework.investment_categories[classification.category.value]
        info.industry = ExtractedField(value=category_label, confidence=Confidence.LOW)
        info.investment_category = ExtractedField(value=category_label, confidence=classification.confidence)
        if stage.value != "unknown":
            info.fundraising_stage = ExtractedField(value=self.framework.stages[stage.value], confidence=stage_conf)
        return CompanyProfileResponse(
            company_information=info,
            investment_category=classification.category,
            category_confidence=classification.confidence,
            category_rationale=classification.rationale,
            fundraising_stage=stage,
            stage_confidence=stage_conf,
            stage_rationale=stage_reason,
        )

    def assess(self, documents: list[ExtractedDocument], profile: CompanyProfileResponse) -> AIAssessmentResponse:
        category, stage = profile.investment_category, profile.fundraising_stage
        requirements = self.framework.applicable_requirements(category, stage)
        assessments: list[RequirementAssessment] = []
        for req in requirements:
            assessments.append(_heuristic_requirement(req, documents))

        narratives = []
        for key, name in self.framework.assessment_categories.items():
            items = [a for a in assessments if a.assessment_category == key]
            covered = sum(a.evidence_status in (EvidenceStatus.VERIFIED_COVERAGE, EvidenceStatus.DISCLOSED) for a in items)
            narratives.append(CategoryNarrative(assessment_category=key, summary=f"{covered} of {len(items)} requirements adequately evidenced (heuristic)."))

        strengths = _demo_strengths(assessments, self.framework)
        red_flags = _demo_red_flags(assessments, self.framework, category, stage)
        name = profile.company_information.company_name.value or "The company"
        covered = sum(a.evidence_status in (EvidenceStatus.VERIFIED_COVERAGE, EvidenceStatus.DISCLOSED) for a in assessments)
        weights = self.framework.weights(category)
        gaps = [a for a in assessments if a.evidence_status in (EvidenceStatus.NOT_EVIDENCED, EvidenceStatus.REFERENCED)]
        flagged = {f.title.replace(" not evidenced", "") for f in red_flags}
        gap = next((a for a in gaps if a.requirement_name in flagged), None) or (
            max(gaps, key=lambda a: weights[a.assessment_category]) if gaps else None
        )
        executive = (
            f"{name} adequately evidences {covered} of {len(assessments)} stage-relevant fundraising requirements "
            f"in the submitted materials. "
            + (f"The most material gap is {gap.requirement_name.lower()}. " if gap else "")
            + "Next step: close the critical checklist items before broad investor outreach."
        )
        if word_count(executive) > 40:
            executive = (
                f"{name} evidences {covered} of {len(assessments)} stage-relevant requirements. "
                "Next step: close the critical checklist items before broad investor outreach."
            )

        return AIAssessmentResponse(
            requirement_assessments=assessments,
            assessment_categories=narratives,
            evidence_references=_demo_references(documents),
            document_inventory=[
                DocumentInventoryItem(
                    document_name=d.filename,
                    document_type="Pitch deck" if d.role == "pitch_deck" else "Supporting document",
                    status="provided",
                    role=d.role,
                )
                for d in documents
            ],
            investor_strengths=strengths,
            investor_red_flags=red_flags,
            priority_recommendations=[],  # completed deterministically by the scoring engine
            executive_assessment=executive,
            analysis_limitations=["Keyword heuristics cannot judge the quality or sufficiency of evidence."],
        )


def _set_field(info: CompanyInformation, name: str, found: ExtractedField | None) -> CompanyInformation:
    if found and found.value and not getattr(info, name).value:
        setattr(info, name, found)
    return info


_PROJECTION = re.compile(r"project|forecast|target|plan|by end of|will ", re.IGNORECASE)
_BULLETS = "•▪◦‣-–—* \t"


def _search_pages(documents: list[ExtractedDocument], pattern: str) -> ExtractedField | None:
    """Search line by line (pitch deck first), skipping forward-looking statements."""
    regex = re.compile(pattern, re.IGNORECASE)
    ordered = sorted(documents, key=lambda d: 0 if d.role == "pitch_deck" else 1)
    for doc in ordered:
        for page in doc.pages:
            for line in (page.text + "\n" + (page.speaker_notes or "")).splitlines():
                match = regex.search(line)
                if match and not _PROJECTION.search(line):
                    value = next((g for g in match.groups() if g), match.group(0))
                    return ExtractedField(value=" ".join(value.split()).strip(_BULLETS), source_document=doc.filename, source_page_or_slide=str(page.page_number), confidence=Confidence.MEDIUM)
    return None


def _page_by_title(doc: ExtractedDocument, titles: tuple[str, ...]) -> ExtractedField | None:
    for page in doc.pages:
        title = (page.title or "").lower()
        if any(t in title for t in titles):
            body = page.text.replace(page.title or "", "", 1)
            lines = [ln.strip(_BULLETS) for ln in body.splitlines() if ln.strip(_BULLETS)]
            value = "; ".join(lines)[:240]
            if value:
                return ExtractedField(value=value, source_document=doc.filename, source_page_or_slide=str(page.page_number), confidence=Confidence.LOW)
    return None


def _line_with(documents: list[ExtractedDocument], terms: tuple[str, ...]) -> ExtractedField | None:
    for doc in documents:
        for page in doc.pages:
            for line in page.text.splitlines():
                if line.strip() == (page.title or "").strip():
                    continue  # a slide title is a heading, not a fact
                if any(t in line.lower() for t in terms) and 10 < len(line) < 220:
                    return ExtractedField(value=line.strip(_BULLETS), source_document=doc.filename, source_page_or_slide=str(page.page_number), confidence=Confidence.LOW)
    return None


def _keyword_hits(doc: ExtractedDocument, keywords: list[str]) -> tuple[int, int | None]:
    hits, first_page = 0, None
    for page in doc.pages:
        text = (page.text + " " + (page.speaker_notes or "")).lower()
        count = sum(1 for k in keywords if k.lower() in text)
        if count:
            hits += count
            first_page = first_page or page.page_number
    return hits, first_page


def _heuristic_requirement(req: dict, documents: list[ExtractedDocument]) -> RequirementAssessment:
    base = {"requirement_id": req["id"], "requirement_name": req["name"], "assessment_category": req["assessment_category"]}
    for doc in (d for d in documents if d.role == "supporting"):
        hits, page = _keyword_hits(doc, req["keywords"])
        if hits >= 2:
            return RequirementAssessment(
                **base, evidence_status=EvidenceStatus.VERIFIED_COVERAGE,
                evidence_summary=f"Relevant content found in supporting document ({hits} keyword matches).",
                source_document=doc.filename, source_page_or_slide=str(page), confidence=Confidence.LOW,
            )
    deck = next(d for d in documents if d.role == "pitch_deck")
    hits, page = _keyword_hits(deck, req["keywords"])
    typical = req.get("typical_document", req["name"])
    referenced = any(
        _REFERENCED.search(p.text) and typical.split()[0].lower() in p.text.lower() for p in deck.pages
    )
    if hits >= 2:
        status, summary = EvidenceStatus.DISCLOSED, f"Addressed in the pitch deck ({hits} keyword matches)."
    elif hits == 1:
        status, summary = EvidenceStatus.PARTIAL, "Briefly mentioned in the pitch deck."
    elif referenced:
        status, summary = EvidenceStatus.REFERENCED, f"{typical} is referenced but was not provided."
    else:
        return RequirementAssessment(
            **base, evidence_status=EvidenceStatus.NOT_EVIDENCED,
            evidence_summary="No relevant information found in the submitted materials.",
            confidence=Confidence.LOW, recommended_action=f"Prepare {typical.lower()}.",
        )
    return RequirementAssessment(
        **base, evidence_status=status, evidence_summary=summary, source_document=deck.filename,
        source_page_or_slide=str(page) if page else None, confidence=Confidence.LOW,
        recommended_action=None if status == EvidenceStatus.DISCLOSED else f"Provide {typical.lower()}.",
    )


def _demo_strengths(assessments: list[RequirementAssessment], framework: Framework) -> list[InvestorStrength]:
    strengths = []
    for key, name in framework.assessment_categories.items():
        items = [a for a in assessments if a.assessment_category == key]
        good = [a for a in items if a.evidence_status in (EvidenceStatus.VERIFIED_COVERAGE, EvidenceStatus.DISCLOSED)]
        if items and len(good) / len(items) >= 0.5:
            strengths.append((len(good) / len(items), InvestorStrength(
                title=f"Well-evidenced {name.split(' /')[0].lower()}",
                detail=f"{len(good)} of {len(items)} requirements addressed, including {good[0].requirement_name.lower()}.",
                source_document=good[0].source_document, source_page_or_slide=good[0].source_page_or_slide,
            )))
    strengths.sort(key=lambda s: -s[0])
    return [s for _, s in strengths[:3]]


def _demo_red_flags(assessments, framework: Framework, category, stage) -> list[InvestorRedFlag]:
    reqs = {r["id"]: r for r in framework.requirements_for_category(category)}
    flags = []
    for a in assessments:
        req = reqs.get(a.requirement_id)
        if req and framework.is_critical(req, category, stage) and a.evidence_status in (EvidenceStatus.NOT_EVIDENCED, EvidenceStatus.REFERENCED):
            flags.append(InvestorRedFlag(
                title=f"{a.requirement_name} not evidenced",
                detail=f"No substantiated {a.requirement_name.lower()} in the submitted materials; investors may pause diligence.",
                finding_type=FindingType.INFORMATION_GAP,
            ))
    return flags[:3]


def _demo_references(documents: list[ExtractedDocument]) -> list[EvidenceReference]:
    refs = []
    for doc in documents:
        for page in doc.pages:
            for line in page.text.splitlines():
                if line.strip() in doc.financial_figures:
                    refs.append(EvidenceReference(claim=line.strip()[:160], source_document=doc.filename, source_page_or_slide=str(page.page_number)))
                    if len(refs) >= 12:
                        return refs
    return refs
