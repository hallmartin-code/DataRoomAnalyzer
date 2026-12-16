"""PowerPoint extraction (PPTX via python-pptx; legacy PPT via optional LibreOffice conversion)."""
from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
from pathlib import Path

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.exc import PackageNotFoundError

from src.image_utils import encode_bytes_for_vision
from src.models import ExtractedDocument, PageContent, PageImage
from src.utils import clean_text, find_financial_lines, find_libreoffice, get_logger, number_ranges as _ranges
from src.validators import CorruptedDocumentError, MissingDependencyError, PasswordProtectedError

log = get_logger(__name__)

CONVERSION_TIMEOUT_SECONDS = 120


def _iter_shapes(shapes):
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _iter_shapes(shape.shapes)
        else:
            yield shape


def extract_pptx(
    data: bytes,
    filename: str,
    role: str,
    *,
    low_text_threshold: int = 80,
    image_budget: int = 20,
    file_type: str = "pptx",
) -> ExtractedDocument:
    """Extract slide titles, body text, tables, speaker notes and pictures from image-heavy slides."""
    try:
        presentation = Presentation(io.BytesIO(data))
    except PackageNotFoundError as exc:
        raise CorruptedDocumentError(f"'{filename}' could not be opened as a PowerPoint file.") from exc
    except Exception as exc:  # noqa: BLE001
        message = str(exc).lower()
        if "encrypt" in message or "password" in message:
            raise PasswordProtectedError(f"'{filename}' is password-protected.") from exc
        raise CorruptedDocumentError(f"'{filename}' could not be opened; it may be corrupted.") from exc

    pages: list[PageContent] = []
    images: list[PageImage] = []
    warnings: list[str] = []
    all_text: list[str] = []
    skipped_vector_images = 0

    for index, slide in enumerate(presentation.slides, start=1):
        title: str | None = None
        texts: list[str] = []
        tables: list[list[list[str]]] = []
        pictures: list[tuple[int, bytes]] = []

        for shape in _iter_shapes(slide.shapes):
            try:
                if shape.is_placeholder and shape.placeholder_format.type in (
                    PP_PLACEHOLDER.TITLE,
                    PP_PLACEHOLDER.CENTER_TITLE,
                ):
                    if shape.has_text_frame and shape.text_frame.text.strip():
                        title = clean_text(shape.text_frame.text)
                        continue
            except Exception:  # noqa: BLE001 - placeholder metadata is optional
                pass
            if getattr(shape, "has_table", False) and shape.has_table:
                rows = [[clean_text(cell.text) for cell in row.cells] for row in shape.table.rows]
                if rows:
                    tables.append(rows)
                    texts.append("\n".join(" | ".join(r) for r in rows))
            elif getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                value = shape.text_frame.text.strip()
                if value:
                    texts.append(value)
            elif getattr(shape, "has_chart", False) and shape.has_chart:
                texts.append(_chart_summary(shape.chart))
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    blob = shape.image.blob
                    pictures.append((shape.width * shape.height, blob))
                except Exception:  # noqa: BLE001
                    pass

        notes = None
        if slide.has_notes_slide:
            notes = clean_text(slide.notes_slide.notes_text_frame.text) or None

        body = clean_text("\n".join(texts))
        full = clean_text("\n".join(filter(None, [title, body])))
        is_low_text = len(full) < low_text_threshold
        pages.append(
            PageContent(
                page_number=index,
                title=title,
                text=full,
                tables=tables,
                speaker_notes=notes,
                image_count=len(pictures),
                is_low_text=is_low_text,
            )
        )
        all_text.append(full + "\n" + (notes or ""))

        if is_low_text and pictures and len(images) < image_budget:
            # Send the largest picture on a text-poor slide for visual analysis.
            _, blob = max(pictures, key=lambda p: p[0])
            encoded = encode_bytes_for_vision(blob)
            if encoded:
                images.append(PageImage(page_number=index, media_type="image/jpeg", data_base64=encoded))
            else:
                skipped_vector_images += 1

    if not pages:
        raise CorruptedDocumentError(f"'{filename}' contains no slides.")
    visual = [p.page_number for p in pages if p.is_low_text and p.image_count]
    omissions: list[str] = []
    if visual:
        warnings.append(
            f"'{filename}': {len(visual)} image-based slide(s) with little extractable text; "
            f"{len(images)} sent for visual analysis."
        )
        sent = {img.page_number for img in images}
        unseen = [n for n in visual if n not in sent]
        if unseen:
            omissions.append(
                f"'{filename}': image-based slide(s) {_ranges(unseen)} were not analyzed (image limit reached "
                "or unreadable image format)."
            )
    blank = [p.page_number for p in pages if not p.text and not p.image_count]
    if blank:
        warnings.append(f"'{filename}': slide(s) {', '.join(map(str, blank))} contain no readable content.")
    if skipped_vector_images:
        warnings.append(
            f"'{filename}': {skipped_vector_images} slide image(s) use a vector format that could not be analyzed."
        )

    return ExtractedDocument(
        filename=filename,
        role=role,  # type: ignore[arg-type]
        file_type=file_type,  # type: ignore[arg-type]
        page_label="slide",
        page_count=len(pages),
        pages=pages,
        images=images,
        financial_figures=find_financial_lines("\n".join(all_text)),
        warnings=warnings,
        omissions=omissions,
    )


def _chart_summary(chart) -> str:
    """Summarize native PowerPoint chart data as text (categories and series values)."""
    try:
        parts = []
        if chart.has_title and chart.chart_title.has_text_frame:
            parts.append(f"Chart: {chart.chart_title.text_frame.text}")
        plot = chart.plots[0]
        categories = [str(c) for c in plot.categories]
        for series in plot.series:
            values = ", ".join(
                f"{cat}: {val}" for cat, val in zip(categories, series.values) if val is not None
            )
            parts.append(f"{series.name}: {values}")
        return "\n".join(parts)
    except Exception:  # noqa: BLE001
        return "[Chart present; data not extractable]"


def convert_ppt_to_pptx(data: bytes, filename: str, libreoffice_path: str = "") -> bytes:
    """Convert a legacy .ppt file to .pptx with LibreOffice."""
    return convert_with_libreoffice(data, filename, "ppt", "pptx", libreoffice_path)


def convert_with_libreoffice(
    data: bytes, filename: str, source_ext: str, target_ext: str, libreoffice_path: str = ""
) -> bytes:
    """Convert a legacy Office file (e.g. .ppt, .doc) with LibreOffice. Temporary files are always deleted."""
    soffice = find_libreoffice(libreoffice_path)
    if not soffice:
        raise MissingDependencyError(
            f"Legacy .{source_ext} files require LibreOffice, which was not found. Install LibreOffice, "
            f"set LIBREOFFICE_PATH in .env, or re-save the file as .{target_ext} or .pdf."
        )
    workdir = Path(tempfile.mkdtemp(prefix="ten_convert_"))
    try:
        source = workdir / f"input.{source_ext}"
        source.write_bytes(data)
        profile_dir = (workdir / "lo_profile").as_uri()
        try:
            subprocess.run(
                [
                    soffice,
                    f"-env:UserInstallation={profile_dir}",
                    "--headless",
                    "--norestore",
                    "--convert-to",
                    target_ext,
                    "--outdir",
                    str(workdir),
                    str(source),
                ],
                check=True,
                capture_output=True,
                timeout=CONVERSION_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            raise CorruptedDocumentError(f"Converting '{filename}' timed out.") from exc
        except subprocess.CalledProcessError as exc:
            raise CorruptedDocumentError(f"LibreOffice could not convert '{filename}'.") from exc
        converted = workdir / f"input.{target_ext}"
        if not converted.exists():
            raise CorruptedDocumentError(f"LibreOffice could not convert '{filename}'.")
        return converted.read_bytes()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
