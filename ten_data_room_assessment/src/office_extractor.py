"""Extraction for data room formats beyond decks: spreadsheets, Word, plain text and images.

Every extractor returns an ``ExtractedDocument`` and records in ``omissions`` anything that exists in the
file but was not read (rows past a cap, images past the vision budget...). Nothing is written to disk
except the temporary file LibreOffice needs to convert a legacy .doc, which is deleted immediately.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile

from PIL import Image, ImageOps, ImageSequence

from src.image_utils import encode_bytes_for_vision, encode_for_vision
from src.models import ExtractedDocument, PageContent, PageImage
from src.utils import clean_text, find_financial_lines, get_logger, number_ranges
from src.validators import CorruptedDocumentError, PasswordProtectedError

log = get_logger(__name__)

SHEET_MAX_ROWS = 2000      # rows read per sheet; the rest are reported as not analyzed
SHEET_MAX_COLS = 40        # columns read per row
WORKBOOK_MAX_SHEETS = 40
CELL_MAX_CHARS = 200
SECTION_MAX_CHARS = 6000   # long Word/text sections are split so citations stay specific
DOC_EMBEDDED_IMAGES = 6    # pictures sent from a Word file that has little or no text (e.g. pasted scans)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def decode_text(data: bytes) -> str:
    """Decode uploaded text: BOM-aware UTF-8/UTF-16, falling back to Windows-1252."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, dt.datetime):
        return value.date().isoformat() if value.time() == dt.time() else value.isoformat(sep=" ", timespec="minutes")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        if abs(value) >= 1e15:
            return f"{value:.4e}"
        # Keep full magnitude (financial models), at most 4 decimals: 3400000.5 -> "3400000.5", 1/3 -> "0.3333"
        return f"{value:.4f}".rstrip("0").rstrip(".")
    text = clean_text(str(value))
    return text[:CELL_MAX_CHARS] + ("…" if len(text) > CELL_MAX_CHARS else "")


def _sheet_page(number: int, title: str, rows: list[tuple[int, list[str]]], note: str | None = None) -> PageContent:
    """Render rows as 'R<row>: a | b | c' so the AI can cite exact rows."""
    lines = [f"R{index}: " + " | ".join(cells) for index, cells in rows]
    if note:
        lines.append(f"[{note}]")
    return PageContent(page_number=number, title=title, text="\n".join(lines), is_low_text=not rows)


def _collect_rows(row_iter, max_cols_seen: list[int]) -> tuple[list[tuple[int, list[str]]], int]:
    """Read up to SHEET_MAX_ROWS non-empty rows; return them and the count of further non-empty rows."""
    kept: list[tuple[int, list[str]]] = []
    extra = 0
    for index, raw in enumerate(row_iter, start=1):
        values = list(raw)
        max_cols_seen[0] = max(max_cols_seen[0], len(values))
        cells = [_cell(v) for v in values[:SHEET_MAX_COLS]]
        while cells and not cells[-1]:
            cells.pop()
        if not cells:
            continue
        if len(kept) < SHEET_MAX_ROWS:
            kept.append((index, cells))
        else:
            extra += 1
    return kept, extra


def _finish(filename, role, file_type, label, pages, images=None, warnings=None, omissions=None) -> ExtractedDocument:
    all_text = "\n".join(p.text for p in pages)
    return ExtractedDocument(
        filename=filename,
        role=role,
        file_type=file_type,
        page_label=label,
        page_count=len(pages),
        pages=pages,
        images=images or [],
        financial_figures=find_financial_lines(all_text),
        warnings=warnings or [],
        omissions=omissions or [],
    )


# ---------------------------------------------------------------------------
# Spreadsheets
# ---------------------------------------------------------------------------
def extract_xlsx(data: bytes, filename: str, role: str, **_) -> ExtractedDocument:
    from openpyxl import load_workbook

    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        raise CorruptedDocumentError(f"'{filename}' could not be opened as an Excel workbook.") from exc
    pages: list[PageContent] = []
    omissions: list[str] = []
    warnings: list[str] = []
    try:
        sheets = workbook.worksheets
        if len(sheets) > WORKBOOK_MAX_SHEETS:
            omissions.append(
                f"'{filename}': only the first {WORKBOOK_MAX_SHEETS} of {len(sheets)} sheets were analyzed."
            )
        for number, sheet in enumerate(sheets[:WORKBOOK_MAX_SHEETS], start=1):
            widest = [0]
            try:
                rows, extra = _collect_rows(sheet.iter_rows(values_only=True), widest)
            except Exception as exc:  # noqa: BLE001 - one bad sheet should not lose the workbook
                warnings.append(f"Sheet '{sheet.title}' in '{filename}' could not be read.")
                log.warning("Sheet read failed: %s", type(exc).__name__)
                continue
            hidden = getattr(sheet, "sheet_state", "visible") != "visible"
            title = f"{sheet.title} (hidden sheet)" if hidden else sheet.title
            note = None
            if extra:
                note = f"{extra} more non-empty rows not shown"
                omissions.append(f"'{filename}' sheet '{sheet.title}': {extra:,} rows after row "
                                 f"{rows[-1][0]:,} were not analyzed (row limit {SHEET_MAX_ROWS:,}).")
            if widest[0] > SHEET_MAX_COLS:
                omissions.append(f"'{filename}' sheet '{sheet.title}': columns after {SHEET_MAX_COLS} were not analyzed.")
            pages.append(_sheet_page(number, title, rows, note))
    finally:
        workbook.close()
    if pages and not any(p.text for p in pages):
        warnings.append(
            f"'{filename}' has no stored cell values. If it was generated by software and never opened in "
            "Excel, its formulas have no cached results; open and save it in Excel, then upload it again."
        )
    if not pages:
        raise CorruptedDocumentError(f"'{filename}' contains no readable sheets.")
    return _finish(filename, role, "xlsx", "sheet", pages, warnings=warnings, omissions=omissions)


def extract_xls(data: bytes, filename: str, role: str, **_) -> ExtractedDocument:
    import xlrd

    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
    except xlrd.biffh.XLRDError as exc:
        if "encrypted" in str(exc).lower():
            raise PasswordProtectedError(f"'{filename}' is password-protected. Remove the password and upload it again.") from exc
        raise CorruptedDocumentError(f"'{filename}' could not be opened as an Excel workbook.") from exc
    except Exception as exc:  # noqa: BLE001
        raise CorruptedDocumentError(f"'{filename}' could not be opened as an Excel workbook.") from exc
    pages: list[PageContent] = []
    omissions: list[str] = []
    try:
        names = book.sheet_names()
        if len(names) > WORKBOOK_MAX_SHEETS:
            omissions.append(f"'{filename}': only the first {WORKBOOK_MAX_SHEETS} of {len(names)} sheets were analyzed.")
        for number, name in enumerate(names[:WORKBOOK_MAX_SHEETS], start=1):
            sheet = book.sheet_by_name(name)

            def rows(sheet=sheet):
                for r in range(sheet.nrows):
                    out = []
                    for c in range(min(sheet.ncols, SHEET_MAX_COLS + 1)):
                        cell = sheet.cell(r, c)
                        if cell.ctype == xlrd.XL_CELL_DATE:
                            try:
                                out.append(xlrd.xldate_as_datetime(cell.value, book.datemode))
                                continue
                            except Exception:  # noqa: BLE001
                                pass
                        out.append(cell.value if cell.ctype not in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK) else None)
                    yield out

            widest = [0]
            kept, extra = _collect_rows(rows(), widest)
            note = None
            if extra:
                note = f"{extra} more non-empty rows not shown"
                omissions.append(f"'{filename}' sheet '{name}': {extra:,} rows after row {kept[-1][0]:,} were not "
                                 f"analyzed (row limit {SHEET_MAX_ROWS:,}).")
            if sheet.ncols > SHEET_MAX_COLS:
                omissions.append(f"'{filename}' sheet '{name}': columns after {SHEET_MAX_COLS} were not analyzed.")
            pages.append(_sheet_page(number, name, kept, note))
            book.unload_sheet(name)
    finally:
        book.release_resources()
    if not pages:
        raise CorruptedDocumentError(f"'{filename}' contains no readable sheets.")
    return _finish(filename, role, "xls", "sheet", pages, omissions=omissions)


def extract_csv(data: bytes, filename: str, role: str, **_) -> ExtractedDocument:
    text = decode_text(data)
    sample = text[:16384]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    widest = [0]
    try:
        rows, extra = _collect_rows(reader, widest)
    except csv.Error as exc:
        raise CorruptedDocumentError(f"'{filename}' could not be parsed as CSV.") from exc
    omissions = []
    note = None
    if extra:
        note = f"{extra} more non-empty rows not shown"
        omissions.append(f"'{filename}': {extra:,} rows after row {rows[-1][0]:,} were not analyzed "
                         f"(row limit {SHEET_MAX_ROWS:,}).")
    if widest[0] > SHEET_MAX_COLS:
        omissions.append(f"'{filename}': columns after {SHEET_MAX_COLS} were not analyzed.")
    page = _sheet_page(1, filename, rows, note)
    return _finish(filename, role, "csv", "sheet", [page], omissions=omissions)


# ---------------------------------------------------------------------------
# Word and plain text
# ---------------------------------------------------------------------------
def _sections(blocks: list[tuple[str | None, str]]) -> list[PageContent]:
    """Group (heading, text) blocks into sections, splitting long ones at SECTION_MAX_CHARS."""
    pages: list[PageContent] = []
    title: str | None = None
    buffer: list[str] = []

    def flush():
        body = "\n".join(buffer).strip()
        if body or title:
            pages.append(PageContent(page_number=len(pages) + 1, title=title, text=body))
        buffer.clear()

    size = 0
    for heading, text in blocks:
        if heading is not None:
            flush()
            title, size = heading, 0
            continue
        if size + len(text) > SECTION_MAX_CHARS and buffer:
            flush()
            size = 0
            title = f"{title} (continued)" if title and not title.endswith("(continued)") else title
        buffer.append(text)
        size += len(text) + 1
    flush()
    return pages


def extract_docx(data: bytes, filename: str, role: str, *, image_budget: int = 20,
                 low_text_threshold: int = 80, file_type: str = "docx", **_) -> ExtractedDocument:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001
        raise CorruptedDocumentError(f"'{filename}' could not be opened as a Word document.") from exc

    blocks: list[tuple[str | None, str]] = []
    for element in document.element.body.iterchildren():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(element, document)
            text = clean_text(paragraph.text)
            if not text:
                continue
            style = (paragraph.style.name if paragraph.style is not None else "") or ""
            if style.startswith("Heading") or style == "Title":
                blocks.append((text[:150], ""))
            else:
                blocks.append((None, text))
        elif tag == "tbl":
            rows = []
            for row in Table(element, document).rows:
                cells: list[str] = []
                for cell in row.cells:
                    value = clean_text(cell.text)
                    if not cells or cells[-1] != value:  # merged cells repeat their text
                        cells.append(value)
                if any(cells):
                    rows.append(" | ".join(cells))
            if rows:
                blocks.append((None, "[Table]\n" + "\n".join(rows)))
    pages = _sections(blocks) or [PageContent(page_number=1, text="", is_low_text=True)]

    images: list[PageImage] = []
    omissions: list[str] = []
    warnings: list[str] = []
    total_text = sum(len(p.text) for p in pages)
    if total_text < low_text_threshold * 2:
        pictures = [
            part.blob for part in document.part.related_parts.values()
            if getattr(part, "content_type", "").startswith("image/")
        ]
        pictures.sort(key=len, reverse=True)
        allowed = min(image_budget, DOC_EMBEDDED_IMAGES)
        for blob in pictures[:allowed]:
            encoded = encode_bytes_for_vision(blob)
            if encoded:
                images.append(PageImage(page_number=len(images) + 1, media_type="image/jpeg", data_base64=encoded,
                                        reason="embedded_image"))
        if pictures:
            pages[0].is_low_text = True
            warnings.append(f"'{filename}' has little text; {len(images)} embedded picture(s) sent for visual analysis.")
        if len(pictures) > len(images):
            omissions.append(f"'{filename}': {len(pictures) - len(images)} embedded picture(s) were not analyzed "
                             "(image limit reached or unreadable format).")
        if not pictures:
            warnings.append(f"'{filename}' contains little or no readable text.")
    return _finish(filename, role, file_type, "section", pages, images, warnings, omissions)


_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")


def extract_text(data: bytes, filename: str, role: str, *, file_type: str = "txt", **_) -> ExtractedDocument:
    text = decode_text(data).replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[tuple[str | None, str]] = []
    for chunk in re.split(r"\n\s*\n", text):
        lines = chunk.strip("\n").split("\n")
        if file_type == "md":
            body: list[str] = []
            for line in lines:
                match = _MD_HEADING.match(line)
                if match:
                    if body:
                        blocks.append((None, clean_text("\n".join(body))))
                        body = []
                    blocks.append((clean_text(match.group(1))[:150], ""))
                else:
                    body.append(line)
            if body and clean_text("\n".join(body)):
                blocks.append((None, clean_text("\n".join(body))))
        else:
            cleaned = clean_text(chunk)
            if cleaned:
                blocks.append((None, cleaned))
    pages = _sections(blocks)
    if not pages:
        raise CorruptedDocumentError(f"'{filename}' is empty.")
    return _finish(filename, role, file_type, "section", pages)


# ---------------------------------------------------------------------------
# Images (scanned documents, photos of signed pages, screenshots)
# ---------------------------------------------------------------------------
MAX_IMAGE_FRAMES = 30  # multi-page TIFF scans


def extract_image(data: bytes, filename: str, role: str, *, image_budget: int = 20, **_) -> ExtractedDocument:
    try:
        source = Image.open(io.BytesIO(data))
        frame_total = getattr(source, "n_frames", 1)
    except Image.DecompressionBombError as exc:
        raise CorruptedDocumentError(f"'{filename}' has too many pixels to process safely.") from exc
    except Exception as exc:  # noqa: BLE001
        raise CorruptedDocumentError(f"'{filename}' could not be opened as an image.") from exc

    pages: list[PageContent] = []
    images: list[PageImage] = []
    unseen: list[int] = []
    with source:
        for number, frame in enumerate(ImageSequence.Iterator(source), start=1):
            if number > MAX_IMAGE_FRAMES:
                break
            pages.append(PageContent(page_number=number, text="", image_count=1, is_low_text=True))
            if len(images) >= image_budget:
                unseen.append(number)
                continue
            try:
                frame.load()
                upright = ImageOps.exif_transpose(frame) if frame_total == 1 else frame  # phone photos
                images.append(PageImage(page_number=number, media_type="image/jpeg",
                                        data_base64=encode_for_vision(upright), reason="uploaded_image"))
            except Exception:  # noqa: BLE001
                unseen.append(number)
    omissions: list[str] = []
    if frame_total > MAX_IMAGE_FRAMES:
        omissions.append(f"'{filename}': pages after {MAX_IMAGE_FRAMES} of {frame_total} were not analyzed.")
    if unseen:
        what = f"page(s) {number_ranges(unseen)}" if frame_total > 1 else "the image"
        omissions.append(f"'{filename}': {what} could not be analyzed (image limit reached or unreadable).")
    return _finish(filename, role, "image", "page" if frame_total > 1 else "image", pages, images, omissions=omissions)
