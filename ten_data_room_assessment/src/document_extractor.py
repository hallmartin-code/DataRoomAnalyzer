"""Entry point for document extraction: validates uploads and dispatches by file type."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from config.settings import Settings
from src.models import ExtractedDocument
from src.pdf_extractor import extract_pdf
from src.powerpoint_extractor import convert_ppt_to_pptx, extract_pptx
from src.utils import get_logger, sanitize_filename_component
from src.validators import AssessmentError, DocumentError, validate_upload

log = get_logger(__name__)


@dataclass
class UploadedFile:
    filename: str
    data: bytes


@dataclass
class ExtractionResult:
    documents: list[ExtractedDocument] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def pitch_deck(self) -> ExtractedDocument | None:
        return next((d for d in self.documents if d.role == "pitch_deck"), None)

    @property
    def supporting(self) -> list[ExtractedDocument]:
        return [d for d in self.documents if d.role == "supporting"]


def extract_document(
    upload: UploadedFile, role: str, settings: Settings, image_budget: int | None = None
) -> ExtractedDocument:
    """Validate and extract a single document. Raises ``DocumentError`` on failure."""
    name = Path(upload.filename).name
    file_type = validate_upload(name, upload.data, settings.max_file_size_bytes)
    budget = settings.max_images if image_budget is None else image_budget
    common = {"low_text_threshold": settings.low_text_threshold_chars, "image_budget": budget}
    if file_type == "pdf":
        return extract_pdf(upload.data, name, role, **common)
    if file_type == "pptx":
        return extract_pptx(upload.data, name, role, **common)
    converted = convert_ppt_to_pptx(upload.data, name, settings.libreoffice_path)
    document = extract_pptx(converted, name, role, file_type="ppt", **common)
    document.warnings.append(f"'{name}' was converted from legacy PPT format with LibreOffice.")
    return document


def _unique_name(name: str, used: set[str]) -> str:
    candidate, stem, suffix, counter = name, Path(name).stem, Path(name).suffix, 2
    while candidate.lower() in used:
        candidate = f"{stem} ({counter}){suffix}"
        counter += 1
    used.add(candidate.lower())
    return candidate


def extract_documents(
    pitch_deck: UploadedFile,
    supporting: list[UploadedFile],
    settings: Settings,
) -> ExtractionResult:
    """Extract the pitch deck (required) and supporting documents (best effort)."""
    result = ExtractionResult()
    used: set[str] = set()

    if len(supporting) > settings.max_supporting_documents:
        result.warnings.append(
            f"Only the first {settings.max_supporting_documents} supporting documents were processed."
        )
        supporting = supporting[: settings.max_supporting_documents]

    pitch_deck = UploadedFile(_unique_name(Path(pitch_deck.filename).name, used), pitch_deck.data)
    deck = extract_document(pitch_deck, "pitch_deck", settings)  # errors propagate: deck is required
    result.documents.append(deck)
    result.warnings.extend(deck.warnings)
    remaining_images = max(0, settings.max_images - len(deck.images))

    for upload in supporting:
        upload = UploadedFile(_unique_name(Path(upload.filename).name, used), upload.data)
        try:
            doc = extract_document(upload, "supporting", settings, image_budget=remaining_images)
        except DocumentError as exc:
            result.errors.append(str(exc))
            continue
        except AssessmentError as exc:  # pragma: no cover - defensive
            result.errors.append(str(exc))
            continue
        remaining_images = max(0, remaining_images - len(doc.images))
        result.documents.append(doc)
        result.warnings.extend(doc.warnings)

    if settings.store_uploads:
        _store_uploads([pitch_deck, *supporting], settings)
    return result


def _store_uploads(uploads: list[UploadedFile], settings: Settings) -> None:
    """Persist uploads only when the user has explicitly enabled STORE_UPLOADS."""
    folder = settings.output_dir / "uploads" / datetime.now().strftime("%Y%m%d_%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    for upload in uploads:
        stem = sanitize_filename_component(Path(upload.filename).stem, fallback="document")
        (folder / f"{stem}{Path(upload.filename).suffix.lower()}").write_bytes(upload.data)
    log.info("Stored %d uploaded file(s) because STORE_UPLOADS is enabled.", len(uploads))
