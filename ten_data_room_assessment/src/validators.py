"""Validation of uploads and AI output, plus enforcement of evidence-classification rules.

Everything coming from documents or from the AI model is treated as untrusted input.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterable, TypeVar

from pydantic import BaseModel, ValidationError

from src.models import (
    AIAssessmentResponse,
    CompanyProfileResponse,
    Confidence,
    DocumentInventoryItem,
    EvidenceStatus,
    ExtractedDocument,
    InvestorRedFlag,
    InvestorStrength,
    Priority,
    PriorityRecommendation,
    RequirementAssessment,
)
from src.utils import clean_text

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class AssessmentError(Exception):
    """Base class for user-facing errors. Messages never include document content."""


class DocumentError(AssessmentError):
    pass


class UnsupportedFileError(DocumentError):
    pass


class FileTooLargeError(DocumentError):
    pass


class CorruptedDocumentError(DocumentError):
    pass


class PasswordProtectedError(DocumentError):
    pass


class MissingDependencyError(DocumentError):
    pass


class AnalysisError(AssessmentError):
    pass


class MalformedResponseError(AnalysisError):
    pass


class LayoutOverflowError(AssessmentError):
    pass


# ---------------------------------------------------------------------------
# Upload validation
# ---------------------------------------------------------------------------
DECK_EXTENSIONS = {".pdf": "pdf", ".pptx": "pptx", ".ppt": "ppt"}
SUPPORTED_EXTENSIONS = {
    **DECK_EXTENSIONS,
    ".xlsx": "xlsx", ".xlsm": "xlsx", ".xls": "xls", ".csv": "csv",
    ".docx": "docx", ".doc": "doc",
    ".txt": "txt", ".md": "md", ".markdown": "md",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image", ".tif": "image", ".tiff": "image",
}
SUPPORTED_FORMATS_TEXT = "PDF, PowerPoint, Excel, CSV, Word, text/Markdown or image (PNG, JPG, WEBP, TIFF)"
_OLE = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",)
_ZIP = (b"PK\x03\x04",)
_MAGIC = {
    "pptx": _ZIP, "xlsx": _ZIP, "docx": _ZIP,
    "ppt": _OLE, "xls": _OLE, "doc": _OLE,
}
_IMAGE_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"II*\x00", b"MM\x00*")
_TEXT_TYPES = {"csv", "txt", "md"}


def _looks_like_text(head: bytes) -> bool:
    """Plain-text files contain no NUL bytes (UTF-16 files are the exception and carry a BOM)."""
    return head.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" not in head


def validate_upload(filename: str, data: bytes, max_bytes: int) -> str:
    """Validate an uploaded file and return its type (a value of ``SUPPORTED_EXTENSIONS``)."""
    extension = Path(filename or "").suffix.lower()
    file_type = SUPPORTED_EXTENSIONS.get(extension)
    if file_type is None:
        raise UnsupportedFileError(
            f"'{Path(filename).name}' is not a supported format. Upload {SUPPORTED_FORMATS_TEXT} files."
        )
    if not data:
        raise CorruptedDocumentError(f"'{Path(filename).name}' is empty.")
    if len(data) > max_bytes:
        raise FileTooLargeError(
            f"'{Path(filename).name}' is {len(data) / 1_048_576:.1f} MB, above the "
            f"{max_bytes / 1_048_576:.0f} MB limit."
        )
    head = data[:1024]
    if file_type == "pdf":
        if b"%PDF" not in head:
            raise CorruptedDocumentError(f"'{Path(filename).name}' does not look like a valid PDF.")
    elif file_type in _TEXT_TYPES:
        if not _looks_like_text(data[:4096]):
            raise CorruptedDocumentError(f"'{Path(filename).name}' does not look like a text file.")
    elif file_type == "image":
        is_webp = data[:4] == b"RIFF" and data[8:12] == b"WEBP"
        if not (is_webp or data.startswith(_IMAGE_MAGIC)):
            raise CorruptedDocumentError(f"'{Path(filename).name}' does not look like a valid image.")
    elif file_type in ("pptx", "xlsx", "docx") and data.startswith(_OLE):
        # Password-protected Office files are stored as an encrypted OLE container, not a ZIP package.
        raise PasswordProtectedError(
            f"'{Path(filename).name}' is password-protected. Remove the password and upload it again."
        )
    elif not any(data.startswith(m) for m in _MAGIC[file_type]):
        raise CorruptedDocumentError(
            f"'{Path(filename).name}' does not look like a valid {file_type.upper()} file."
        )
    return file_type


# ---------------------------------------------------------------------------
# AI response parsing
# ---------------------------------------------------------------------------
M = TypeVar("M", bound=BaseModel)

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_json_payload(text: str) -> dict:
    """Extract a JSON object from model text, tolerating code fences or stray prose."""
    if not text or not text.strip():
        raise MalformedResponseError("The AI response was empty.")
    candidate = _FENCE.sub("", text.strip())
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        start, end = candidate.find("{"), candidate.rfind("}")
        if start == -1 or end <= start:
            raise MalformedResponseError("The AI response did not contain a JSON object.") from None
        try:
            data = json.loads(candidate[start : end + 1])
        except json.JSONDecodeError as exc:
            raise MalformedResponseError(f"The AI response was not valid JSON ({exc.msg}).") from None
    if not isinstance(data, dict):
        raise MalformedResponseError("The AI response JSON was not an object.")
    return data


def summarize_validation_error(exc: ValidationError, limit: int = 12) -> str:
    """Summarize schema errors by location and message (no input values)."""
    lines = []
    for err in exc.errors()[:limit]:
        location = ".".join(str(part) for part in err.get("loc", ()))
        lines.append(f"- {location}: {err.get('msg')}")
    if len(exc.errors()) > limit:
        lines.append(f"- … and {len(exc.errors()) - limit} more errors")
    return "\n".join(lines)


def validate_model(model_cls: type[M], data: dict) -> M:
    try:
        return model_cls.model_validate(data)
    except ValidationError as exc:
        raise MalformedResponseError(
            "The AI response did not match the required schema:\n" + summarize_validation_error(exc)
        ) from None


def validate_profile_response(data: dict) -> CompanyProfileResponse:
    profile = validate_model(CompanyProfileResponse, data)
    return sanitize_model(profile)


def validate_assessment_response(data: dict) -> AIAssessmentResponse:
    response = validate_model(AIAssessmentResponse, data)
    return sanitize_model(response)


def sanitize_model(model: M, max_length: int = 1500) -> M:
    """Return a copy of a model with every string field cleaned of control characters."""

    def _clean(value):
        if isinstance(value, str):
            return clean_text(value, max_length=max_length)
        if isinstance(value, list):
            return [_clean(v) for v in value]
        if isinstance(value, dict):
            return {k: _clean(v) for k, v in value.items()}
        return value

    data = _clean(model.model_dump(mode="json"))
    return type(model).model_validate(data)


# ---------------------------------------------------------------------------
# Evidence rule enforcement
# ---------------------------------------------------------------------------


def _norm_name(name: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", Path(name or "").stem.lower())


def match_document(name: str | None, documents: Iterable[ExtractedDocument]) -> ExtractedDocument | None:
    """Match a document name cited by the AI to an uploaded document."""
    target = _norm_name(name)
    if not target:
        return None
    for doc in documents:
        candidate = _norm_name(doc.filename)
        if candidate and (candidate == target or candidate in target or target in candidate):
            return doc
    return None


def enforce_evidence_rules(
    ai_assessments: list[RequirementAssessment],
    all_requirements: list[dict],
    applicable_ids: set[str],
    documents: list[ExtractedDocument],
) -> tuple[list[RequirementAssessment], list[str]]:
    """Reconcile AI requirement assessments with the configured framework.

    Rules enforced in Python, independent of the AI:
    * Requirements outside the category/stage scope are Not Applicable.
    * Requirements the AI omitted are Not Evidenced.
    * Verified Coverage requires a supporting document that was actually uploaded;
      evidence found only in the pitch deck is Disclosed; a cited document that was
      not uploaded is Referenced.
    """
    notes: list[str] = []
    by_id = {a.requirement_id: a for a in ai_assessments}
    by_name = {a.requirement_name.strip().lower(): a for a in ai_assessments}
    supporting = [d for d in documents if d.role == "supporting"]
    results: list[RequirementAssessment] = []

    for req in all_requirements:
        ai = by_id.get(req["id"]) or by_name.get(req["name"].strip().lower())
        base = {
            "requirement_id": req["id"],
            "requirement_name": req["name"],
            "assessment_category": req["assessment_category"],
        }
        if req["id"] not in applicable_ids:
            results.append(
                RequirementAssessment(
                    **base,
                    evidence_status=EvidenceStatus.NOT_APPLICABLE,
                    evidence_summary="Not applicable for this investment category or fundraising stage.",
                    confidence=Confidence.HIGH,
                )
            )
            continue
        if ai is None:
            notes.append(f"'{req['name']}' was not addressed by the analysis and is treated as Not Evidenced.")
            results.append(
                RequirementAssessment(
                    **base,
                    evidence_status=EvidenceStatus.NOT_EVIDENCED,
                    evidence_summary="No relevant information was identified in the submitted materials.",
                    confidence=Confidence.LOW,
                    recommended_action=f"Prepare: {req.get('typical_document', req['name'])}.",
                )
            )
            continue

        item = ai.model_copy(update=base)
        if item.evidence_status == EvidenceStatus.VERIFIED_COVERAGE:
            cited = match_document(item.source_document, documents)
            if cited is None:
                item = item.model_copy(
                    update={
                        "evidence_status": EvidenceStatus.REFERENCED,
                        "evidence_summary": item.evidence_summary
                        + " [Adjusted: the cited supporting document was not among the uploaded files.]",
                    }
                )
                notes.append(f"'{req['name']}' cited a document that was not uploaded; classified as Referenced.")
            elif cited.role != "supporting" or not supporting:
                item = item.model_copy(
                    update={
                        "evidence_status": EvidenceStatus.DISCLOSED,
                        "evidence_summary": item.evidence_summary
                        + " [Adjusted: evidence appears in the pitch deck only.]",
                    }
                )
            else:
                item = item.model_copy(update={"source_document": cited.filename})
        elif item.source_document:
            cited = match_document(item.source_document, documents)
            if cited is not None:
                item = item.model_copy(update={"source_document": cited.filename})
        results.append(item)
    return results, notes


def reconcile_inventory(
    ai_inventory: list[DocumentInventoryItem], documents: list[ExtractedDocument]
) -> list[DocumentInventoryItem]:
    """Ensure uploaded files are listed as provided and nothing else is claimed as provided."""
    inventory: list[DocumentInventoryItem] = []
    seen: set[str] = set()
    for doc in documents:
        ai_item = next((i for i in ai_inventory if match_document(i.document_name, [doc])), None)
        inventory.append(
            DocumentInventoryItem(
                document_name=doc.filename,
                document_type=(ai_item.document_type if ai_item else ("Pitch deck" if doc.role == "pitch_deck" else "Supporting document")),
                status="provided",
                role=doc.role,
                notes=ai_item.notes if ai_item else None,
            )
        )
        seen.add(_norm_name(doc.filename))
    for item in ai_inventory:
        if match_document(item.document_name, documents) is not None:
            continue
        key = _norm_name(item.document_name)
        if key in seen:
            continue
        seen.add(key)
        inventory.append(item.model_copy(update={"status": "referenced_not_provided", "role": "referenced"}))
    return inventory


_PRIORITY_ORDER = {Priority.CRITICAL: 0, Priority.HIGH: 1, Priority.MEDIUM: 2}


def normalize_findings(
    strengths: list[InvestorStrength],
    red_flags: list[InvestorRedFlag],
    recommendations: list[PriorityRecommendation],
    fallback_recommendations: list[PriorityRecommendation],
) -> tuple[list[InvestorStrength], list[InvestorRedFlag], list[PriorityRecommendation]]:
    """Cap strengths and red flags at three; return exactly five ranked recommendations."""
    recs: list[PriorityRecommendation] = []
    seen: set[str] = set()
    for rec in sorted(recommendations, key=lambda r: _PRIORITY_ORDER[r.priority]) + fallback_recommendations:
        key = re.sub(r"[^a-z0-9]", "", rec.material.lower())[:40]
        if key in seen:
            continue
        seen.add(key)
        recs.append(rec)
        if len(recs) == 5:
            break
    recs.sort(key=lambda r: _PRIORITY_ORDER[r.priority])
    return strengths[:3], red_flags[:3], recs
