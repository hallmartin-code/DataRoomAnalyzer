"""Entry point for document extraction: validates uploads, expands ZIP archives, dispatches by file type."""
from __future__ import annotations

import io
import re
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

from config.settings import Settings
from src.models import ExtractedDocument
from src.pdf_extractor import extract_pdf
from src.powerpoint_extractor import convert_ppt_to_pptx, extract_pptx
from src.utils import get_logger, sanitize_filename_component
from src.validators import (
    SUPPORTED_EXTENSIONS,
    AssessmentError,
    CorruptedDocumentError,
    DocumentError,
    FileTooLargeError,
    UnsupportedFileError,
    validate_upload,
)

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


# ---------------------------------------------------------------------------
# ZIP archives
# ---------------------------------------------------------------------------
ARCHIVE_EXTENSIONS = (".zip",)
_MAX_ARCHIVE_ENTRIES = 5000  # entries inspected per archive; guards against huge central directories
_DECK_HINT = re.compile(r"deck|pitch|investor|presentation", re.IGNORECASE)


def is_archive(filename: str) -> bool:
    return Path(filename or "").suffix.lower() in ARCHIVE_EXTENSIONS


@dataclass
class _ArchiveBudget:
    """Uncompressed bytes still allowed out of archives in this run (shared by all of them)."""
    remaining: int


def _skip_reason(info: zipfile.ZipInfo) -> str | None:
    """Return why an archive entry is ignored silently ('noise') or with a count, or None to read it."""
    parts = PurePosixPath(info.filename.replace("\\", "/")).parts
    base = parts[-1] if parts else ""
    if info.is_dir() or not base:
        return "noise"
    if "__MACOSX" in parts or base.startswith((".", "~$")) or base.lower() in {"thumbs.db", "desktop.ini"}:
        return "noise"
    if is_archive(base):
        return "nested"
    if Path(base).suffix.lower() not in SUPPORTED_EXTENSIONS:
        return "unsupported"
    if info.flag_bits & 0x1:
        return "encrypted"
    return None


def expand_archive(
    upload: UploadedFile, settings: Settings, budget: _ArchiveBudget, max_files: int
) -> tuple[list[UploadedFile], list[str]]:
    """Read the supported documents out of a ZIP upload, in memory.

    Nothing is written to disk. Entry names are reduced to their base name, so paths inside the archive
    cannot escape anywhere. Each entry is read with a hard byte limit, so a forged size header cannot
    inflate past the per-file or per-run limits. Raises ``DocumentError`` if the archive cannot be used.
    """
    name = Path(upload.filename).name
    if not upload.data:
        raise CorruptedDocumentError(f"'{name}' is empty.")
    if len(upload.data) > settings.max_file_size_bytes:
        raise FileTooLargeError(
            f"'{name}' is {len(upload.data) / 1_048_576:.1f} MB, above the "
            f"{settings.max_file_size_mb} MB limit."
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(upload.data))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError) as exc:
        raise CorruptedDocumentError(f"'{name}' is not a valid ZIP archive.") from exc

    files: list[UploadedFile] = []
    warnings: list[str] = []
    counts = {"unsupported": 0, "nested": 0, "encrypted": 0, "too_large": 0, "unreadable": 0, "over_limit": 0}
    with archive:
        entries = archive.infolist()
        if len(entries) > _MAX_ARCHIVE_ENTRIES:
            warnings.append(f"'{name}' has {len(entries)} entries; only the first {_MAX_ARCHIVE_ENTRIES} were inspected.")
            entries = entries[:_MAX_ARCHIVE_ENTRIES]
        # Shallow paths first, then by name, so results do not depend on how the archive was built.
        entries.sort(key=lambda i: (i.filename.replace("\\", "/").count("/"), i.filename.lower()))
        for info in entries:
            reason = _skip_reason(info)
            if reason == "noise":
                continue
            if reason:
                counts[reason] += 1
                continue
            if len(files) >= max_files:
                counts["over_limit"] += 1
                continue
            limit = min(settings.max_file_size_bytes, budget.remaining)
            if info.file_size > limit:
                counts["too_large" if info.file_size > settings.max_file_size_bytes else "over_limit"] += 1
                continue
            try:
                with archive.open(info) as handle:
                    data = handle.read(limit + 1)
            except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError, EOFError, zlib.error):
                counts["unreadable"] += 1
                continue
            if len(data) > limit:  # the size header lied
                counts["too_large"] += 1
                continue
            budget.remaining -= len(data)
            files.append(UploadedFile(PurePosixPath(info.filename.replace("\\", "/")).name, data))

    messages = {
        "unsupported": "file(s) in a format other than PDF, PPTX or PPT were skipped",
        "nested": "nested archive(s) were skipped",
        "encrypted": "password-protected file(s) were skipped",
        "too_large": f"file(s) above the {settings.max_file_size_mb} MB per-file limit were skipped",
        "unreadable": "file(s) could not be read and were skipped",
        "over_limit": "file(s) were skipped because the document or archive size limit was reached",
    }
    for key, text in messages.items():
        if counts[key]:
            warnings.append(f"'{name}': {counts[key]} {text}.")
    if not files:
        raise UnsupportedFileError(f"'{name}' contains no PDF, PPTX or PPT files that could be read.")
    log.info("Expanded archive into %d document(s).", len(files))
    return files, warnings


def _pick_deck_index(files: list[UploadedFile]) -> int:
    """Choose the pitch deck from an archive: the first file whose name looks like a deck, else the first file."""
    return next((i for i, f in enumerate(files) if _DECK_HINT.search(Path(f.filename).stem)), 0)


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
    """Extract the pitch deck (required) and supporting documents (best effort).

    Either input may be a ZIP archive. A ZIP given as the pitch deck supplies the deck (the first file whose
    name looks like a deck, else the first file) and its other files join the supporting documents.
    """
    result = ExtractionResult()
    used: set[str] = set()
    budget = _ArchiveBudget(settings.max_archive_total_bytes)
    per_archive = settings.max_supporting_documents + 1

    from_deck_archive: list[UploadedFile] = []
    if is_archive(pitch_deck.filename):
        members, notes = expand_archive(pitch_deck, settings, budget, per_archive)  # errors propagate
        result.warnings.extend(notes)
        archive_name = Path(pitch_deck.filename).name
        pitch_deck = members.pop(_pick_deck_index(members))
        if members:
            result.warnings.append(
                f"Used '{pitch_deck.filename}' from '{archive_name}' as the pitch deck; its other "
                f"{len(members)} file(s) were treated as data room documents."
            )
        from_deck_archive = members

    expanded: list[UploadedFile] = list(from_deck_archive)
    for upload in supporting:
        if not is_archive(upload.filename):
            expanded.append(upload)
            continue
        try:
            members, notes = expand_archive(upload, settings, budget, per_archive)
        except DocumentError as exc:
            result.errors.append(str(exc))
            continue
        result.warnings.extend(notes)
        expanded.extend(members)
    supporting = expanded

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
