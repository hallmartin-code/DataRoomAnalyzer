"""PDF text, table and image extraction using PyMuPDF. Works fully in memory."""
from __future__ import annotations

import base64

import pymupdf as fitz  # PyMuPDF

from src.models import ExtractedDocument, PageContent, PageImage
from src.utils import clean_text, find_financial_lines, get_logger, number_ranges
from src.validators import CorruptedDocumentError, PasswordProtectedError

log = get_logger(__name__)

RENDER_ZOOM = 1.25  # ~90 DPI: legible for vision analysis while keeping payloads small
MAX_TABLES_PER_PAGE = 4


def _page_title(page: fitz.Page) -> str | None:
    """Use the largest-font text span near the top of the page as its title."""
    try:
        blocks = page.get_text("dict").get("blocks", [])
    except Exception:  # noqa: BLE001 - malformed pages should not abort extraction
        return None
    best: tuple[float, str] | None = None
    for block in blocks:
        for line in block.get("lines", []):
            text = "".join(span.get("text", "") for span in line.get("spans", [])).strip()
            if len(text) < 3 or len(text) > 120:
                continue
            size = max((span.get("size", 0) for span in line.get("spans", [])), default=0)
            if best is None or size > best[0] + 0.5:
                best = (size, text)
    return best[1] if best else None


def _page_tables(page: fitz.Page) -> list[list[list[str]]]:
    tables: list[list[list[str]]] = []
    try:
        found = page.find_tables()
    except Exception:  # noqa: BLE001 - table detection is best-effort
        return tables
    for table in list(found)[:MAX_TABLES_PER_PAGE]:
        try:
            rows = table.extract()
        except Exception:  # noqa: BLE001
            continue
        cleaned = [[clean_text(cell or "") for cell in row] for row in rows if row]
        if len(cleaned) >= 2:
            tables.append(cleaned)
    return tables


def _render_page(page: fitz.Page) -> str:
    pixmap = page.get_pixmap(matrix=fitz.Matrix(RENDER_ZOOM, RENDER_ZOOM), alpha=False)
    return base64.standard_b64encode(pixmap.tobytes("jpeg", jpg_quality=78)).decode("ascii")


def extract_pdf(
    data: bytes,
    filename: str,
    role: str,
    *,
    low_text_threshold: int = 80,
    image_budget: int = 20,
) -> ExtractedDocument:
    """Extract per-page text, titles, tables, and renders of image-heavy pages."""
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        raise CorruptedDocumentError(f"'{filename}' could not be opened as a PDF; it may be corrupted.") from exc

    try:
        if doc.needs_pass or doc.is_encrypted and not doc.authenticate(""):
            raise PasswordProtectedError(
                f"'{filename}' is password-protected. Remove the password and upload it again."
            )
        if doc.page_count == 0:
            raise CorruptedDocumentError(f"'{filename}' contains no pages.")

        pages: list[PageContent] = []
        images: list[PageImage] = []
        warnings: list[str] = []
        omissions: list[str] = []
        all_text: list[str] = []
        visual_candidates: list[int] = []

        for index, page in enumerate(doc, start=1):
            try:
                text = clean_text(page.get_text("text"))
            except Exception:  # noqa: BLE001
                text = ""
                warnings.append(f"Text on page {index} of '{filename}' could not be read.")
            image_count = len(page.get_images(full=True))
            drawings_heavy = False
            if len(text) < low_text_threshold:
                try:
                    drawings_heavy = len(page.get_drawings()) > 20
                except Exception:  # noqa: BLE001
                    drawings_heavy = False
            is_low_text = len(text) < low_text_threshold
            pages.append(
                PageContent(
                    page_number=index,
                    title=_page_title(page) if text else None,
                    text=text,
                    tables=_page_tables(page) if text else [],
                    image_count=image_count,
                    is_low_text=is_low_text,
                )
            )
            all_text.append(text)
            if is_low_text and (image_count or drawings_heavy):
                visual_candidates.append(index)
                if len(images) < image_budget:
                    try:
                        images.append(
                            PageImage(page_number=index, media_type="image/jpeg", data_base64=_render_page(page))
                        )
                    except Exception:  # noqa: BLE001
                        warnings.append(f"Page {index} of '{filename}' could not be rendered for visual analysis.")

        if visual_candidates:
            rendered = {img.page_number for img in images}
            skipped = [n for n in visual_candidates if n not in rendered]
            msg = (
                f"'{filename}': {len(visual_candidates)} image-based page(s) with little extractable text; "
                f"{len(rendered)} sent for visual analysis"
            )
            if skipped:
                msg += f"; {len(skipped)} not analyzed (image limit reached: pages {number_ranges(skipped)})"
                omissions.append(
                    f"'{filename}': scanned/image-only page(s) {number_ranges(skipped)} were not analyzed "
                    "(image limit reached)."
                )
            warnings.append(msg + ".")
        if not any(all_text) and not images:
            warnings.append(f"'{filename}' contains no readable text or images.")

        return ExtractedDocument(
            filename=filename,
            role=role,  # type: ignore[arg-type]
            file_type="pdf",
            page_label="page",
            page_count=doc.page_count,
            pages=pages,
            images=images,
            financial_figures=find_financial_lines("\n".join(all_text)),
            warnings=warnings,
            omissions=omissions,
        )
    finally:
        doc.close()
