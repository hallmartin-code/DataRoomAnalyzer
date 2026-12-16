"""Single-page, TEN Capital-branded PDF report (US Letter portrait) built with ReportLab.

Typography is fixed. If content would overflow one page, narrative text is progressively
shortened (never the font size) and the page count is verified after every render.
"""
from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

import pymupdf as fitz  # PyMuPDF
from reportlab.graphics.shapes import Drawing, Rect
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from config.settings import Settings
from src.models import FindingType, FundraisingAssessment, InvestmentCategory, Priority
from src.scoring_engine import Framework, display_score
from src.utils import output_paths, truncate_words, whole_sentences
from src.validators import LayoutOverflowError

# --- TEN Capital brand palette ---------------------------------------------
INK = colors.HexColor("#000000")
BODY = colors.HexColor("#4B4F58")
MUTED = colors.HexColor("#7A7A7A")
CORAL = colors.HexColor("#ED5644")
TEAL = colors.HexColor("#4FC4D6")
AMBER = colors.HexColor("#F1A31F")
CTA = colors.HexColor("#FFC730")
CREAM = colors.HexColor("#FFFDF6")
GRAY_BG = colors.HexColor("#F7F7F7")
RULE = colors.HexColor("#CBD6E2")
WHITE = colors.white

LEVEL_COLORS = {"strong": TEAL, "moderate": AMBER, "weak": CORAL, "not_assessed": RULE}

PAGE_WIDTH, PAGE_HEIGHT = letter
MARGIN_X = 0.5 * inch
MARGIN_TOP = 0.42 * inch
MARGIN_BOTTOM = 0.72 * inch  # room for the footer
CONTENT_WIDTH = PAGE_WIDTH - 2 * MARGIN_X

FOOTER_LEFT = "TEN Capital | tencapital.group"
FOOTER_CENTER = "Confidential — Fundraising Readiness Assessment"
FOOTER_DISCLAIMER = "Assessment based on submitted materials; not independent verification or investment advice."

# Narrative limits (words) per compaction level; typography never changes.
# Soft levels only drop WHOLE sentences (the AI is asked for complete, short sentences), so a finding is never
# cut mid-fact. Hard levels cut words with an ellipsis and are a last resort before failing the one-page rule.
# Red-flag details and snapshot values are the last things shortened: they carry the facts a reader acts on.
_BASE = {"mismatch": 0, "gaps": 1, "open_list": False, "sources": True, "legend": True, "gap": 9}
COMPACTION = [
    {**_BASE, "exec": 40, "strength": 30, "flag": 30, "rationale": 22, "material": 12, "mismatch": 32,
     "snapshot": 16, "gaps": 2, "open_list": True},
    {**_BASE, "exec": 40, "strength": 20, "flag": 30, "rationale": 18, "material": 12, "snapshot": 16,
     "open_list": True},
    {**_BASE, "exec": 36, "strength": 12, "flag": 30, "rationale": 14, "material": 10, "snapshot": 14},
    {**_BASE, "exec": 32, "strength": 0, "flag": 30, "rationale": 10, "material": 8, "snapshot": 12, "legend": False},
    {**_BASE, "exec": 30, "strength": 0, "flag": 30, "rationale": 8, "material": 8, "snapshot": 12, "sources": False,
     "legend": False, "gap": 6},
    {**_BASE, "exec": 28, "strength": 0, "flag": 30, "rationale": 0, "material": 8, "snapshot": 12, "sources": False,
     "legend": False, "gap": 5},
    {**_BASE, "exec": 30, "strength": 0, "flag": 24, "rationale": 0, "material": 7, "snapshot": 12, "sources": False,
     "legend": False, "gap": 5, "hard": True},
    {**_BASE, "exec": 26, "strength": 0, "flag": 16, "rationale": 0, "material": 5, "snapshot": 10, "sources": False,
     "legend": False, "gap": 4, "hard": True},
]


def _fit(text: str | None, words: int, limits: dict) -> str:
    """Shorten to the level's word limit: whole sentences on soft levels, word-cut on hard levels."""
    return truncate_words(text, words) if limits.get("hard") else whole_sentences(text, words)


@dataclass
class ReportResult:
    pdf_bytes: bytes
    page_count: int
    compaction_level: int
    word_count: int


@dataclass
class Fonts:
    regular: str = "Helvetica"
    bold: str = "Helvetica-Bold"
    heavy: str = "Helvetica-Bold"


def register_fonts(settings: Settings) -> Fonts:
    """Use Inter when its TTF files are configured; otherwise fall back to Helvetica."""
    fonts = Fonts()
    pairs = [
        ("regular", "TEN-Regular", settings.font_regular_path),
        ("bold", "TEN-Bold", settings.font_bold_path),
        ("heavy", "TEN-ExtraBold", settings.font_extrabold_path or settings.font_bold_path),
    ]
    for attr, name, path in pairs:
        if path and Path(path).exists():
            try:
                if name not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont(name, str(path)))
                setattr(fonts, attr, name)
            except Exception:  # noqa: BLE001 - a bad font file falls back to Helvetica
                pass
    return fonts


def _styles(f: Fonts) -> dict[str, ParagraphStyle]:
    s = {
        "eyebrow": ParagraphStyle("eyebrow", fontName=f.bold, fontSize=7.5, leading=9, textColor=CORAL),
        "title": ParagraphStyle("title", fontName=f.heavy, fontSize=16, leading=18.5, textColor=INK, alignment=TA_RIGHT),
        "meta": ParagraphStyle("meta", fontName=f.regular, fontSize=8, leading=10, textColor=MUTED, alignment=TA_RIGHT),
        "section": ParagraphStyle("section", fontName=f.bold, fontSize=8.6, leading=10.6, textColor=CORAL),
        "label": ParagraphStyle("label", fontName=f.regular, fontSize=7.4, leading=9, textColor=MUTED),
        "value": ParagraphStyle("value", fontName=f.bold, fontSize=9.4, leading=11.2, textColor=INK),
        "body": ParagraphStyle("body", fontName=f.regular, fontSize=8.5, leading=10.6, textColor=BODY),
        "body_bold": ParagraphStyle("body_bold", fontName=f.bold, fontSize=8.5, leading=10.6, textColor=INK),
        "small": ParagraphStyle("small", fontName=f.regular, fontSize=7.5, leading=9.2, textColor=MUTED),
        "score": ParagraphStyle("score", fontName=f.heavy, fontSize=30, leading=31, textColor=CORAL),
        "chip": ParagraphStyle("chip", fontName=f.bold, fontSize=7, leading=8.4, textColor=INK, alignment=1),
        "exec": ParagraphStyle("exec", fontName=f.regular, fontSize=9.5, leading=12.6, textColor=INK),
        "banner": ParagraphStyle("banner", fontName=f.regular, fontSize=7.6, leading=9.4, textColor=INK),
    }
    return s


def _p(text: str | None, style: ParagraphStyle) -> Paragraph:
    """Paragraph from untrusted text: always escaped so it cannot inject markup."""
    return Paragraph(escape(text or ""), style)


def _section_header(number: int, title: str, styles, width: float = CONTENT_WIDTH) -> Table:
    table = Table([[Paragraph(f"{number}&nbsp;&nbsp;{escape(title.upper())}", styles["section"])]], colWidths=[width])
    table.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -1), 0.6, RULE),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
    ]))
    return table


def _bar(percentage: float, level: str, width: float = 118, height: float = 6.5) -> Drawing:
    drawing = Drawing(width, height)
    drawing.add(Rect(0, 0, width, height, fillColor=GRAY_BG, strokeColor=RULE, strokeWidth=0.4))
    filled = max(0.0, min(1.0, percentage / 100.0)) * width
    if filled > 0:
        drawing.add(Rect(0, 0, filled, height, fillColor=LEVEL_COLORS.get(level, RULE), strokeColor=None))
    return drawing


def _not_disclosed(value: str | None, max_words: int, limits: dict | None = None) -> str:
    cleaned = (value or "").strip("•▪◦‣-–—* \t")
    if not cleaned:
        return "Not disclosed"
    return _fit(cleaned, max_words, limits) if limits is not None else truncate_words(cleaned, max_words)


# ---------------------------------------------------------------------------
# Section builders
# ---------------------------------------------------------------------------


def _header(a: FundraisingAssessment, framework: Framework, settings: Settings, styles) -> list:
    logo_cell: object
    if settings.logo_path and Path(settings.logo_path).exists():
        logo_width = 1.3 * inch
        logo = Image(str(settings.logo_path))
        ratio = logo.imageHeight / float(logo.imageWidth)
        logo.drawWidth, logo.drawHeight = logo_width, logo_width * ratio
        logo_cell = logo
    else:
        # The logo asset is unavailable: show the firm name as plain text, never a fabricated mark.
        logo_cell = Paragraph("TEN Capital", ParagraphStyle("lt", fontName=styles["title"].fontName, fontSize=13, textColor=INK))

    name = a.company_information.company_name.value or "Company name not disclosed"
    meta = " · ".join([
        f"Assessed {date.fromisoformat(a.metadata.assessment_date).strftime('%B %d, %Y')}",
        framework.investment_categories[a.investment_category.value],
        framework.stages[a.fundraising_stage.value],
    ])
    right = [
        Paragraph("FUNDRAISING-FIRST DATA ROOM ASSESSMENT", ParagraphStyle("eb_r", parent=styles["eyebrow"], alignment=TA_RIGHT)),
        _p(truncate_words(name, 9), styles["title"]),
        _p(meta, styles["meta"]),
    ]
    table = Table([[logo_cell, right]], colWidths=[1.6 * inch, CONTENT_WIDTH - 1.6 * inch])
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("LINEBELOW", (0, 0), (-1, -1), 1.2, INK),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return [table, Spacer(1, 5)]


def _source_note(entry) -> str:
    """Short citation such as 'Pitch_Deck p. 12' or 'Deck p. 12 vs Term Sheet §2'."""
    document = re.sub(r"\.(pdf|pptx?|xlsx?|xlsm|docx?|csv|txt|md|png|jpe?g|webp|tiff?)\b", "",
                      (entry.source_document or "").strip(), flags=re.IGNORECASE)
    if not document:
        return ""

    def place(loc: str) -> str:
        loc = loc.strip()
        return f"p. {loc}" if loc.isdigit() else loc

    location = (entry.source_page_or_slide or "").strip()
    documents = [d.strip() for d in re.split(r"\s+vs\.?\s+|;", document) if d.strip()]
    locations = [loc for loc in re.split(r"\s+vs\.?\s+|;", location) if loc.strip()]
    if len(documents) > 1 and len(locations) == len(documents):  # pair each conflicting source with its location
        text = " vs ".join(f"{d} {place(loc)}" for d, loc in zip(documents, locations))
    else:
        text = f"{document} {place(location)}".strip()
    return truncate_words(text, 14)


def _reading_gap_banner(a: FundraisingAssessment, limits: dict) -> str | None:
    gaps = a.reading_gaps
    if not gaps:
        return None
    shown = [truncate_words(g.rstrip("."), 18) for g in gaps[: limits.get("gaps", 1)]]
    more = f" (+{len(gaps) - len(shown)} more in the JSON export)" if len(gaps) > len(shown) else ""
    noun = "item was" if len(gaps) == 1 else "items were"
    return (f"<b>Not everything was read.</b> {len(gaps)} uploaded {noun} not fully analyzed, so related scores "
            f"may understate the evidence: " + escape("; ".join(shown)) + more + ".")


def _banners(a: FundraisingAssessment, styles, limits: dict | None = None) -> list:
    messages = []
    if a.metadata.demo_mode:
        messages.append((AMBER, "<b>DEMONSTRATION MODE.</b> Generated with keyword heuristics, not AI analysis. Not for client use."))
    if a.assessment_scope.scope_type == "preliminary_pitch_deck":
        messages.append((CORAL, "<b>Preliminary pitch-deck-based assessment.</b> No supporting data room documents were provided."))
    gap_text = _reading_gap_banner(a, limits or COMPACTION[0])
    if gap_text:
        messages.append((AMBER, gap_text))
    flow = []
    for accent, text in messages:
        t = Table([[Paragraph(text, styles["banner"])]], colWidths=[CONTENT_WIDTH])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), CREAM),
            ("LINEBEFORE", (0, 0), (0, -1), 3, accent),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ]))
        flow += [t, Spacer(1, 3)]
    if flow:
        flow.append(Spacer(1, 2))
    return flow


def _snapshot(a: FundraisingAssessment, styles, limits) -> list:
    info = a.company_information
    words = limits["snapshot"]
    if info.current_revenue.value:
        traction_label, traction = "Revenue", info.current_revenue.value
        if info.revenue_growth.value:
            traction = f"{traction} ({info.revenue_growth.value})"
    else:
        pre_revenue = a.investment_category in (InvestmentCategory.LIFE_SCIENCES, InvestmentCategory.DEEP_TECH)
        traction_label = "Stage traction" if pre_revenue else "Revenue / traction"
        traction = info.key_traction_milestones.value or info.regulatory_status.value
    cells = [
        ("Target raise", info.target_raise.value),
        ("Instrument", info.investment_instrument.value),
        ("Valuation / cap", info.valuation_or_cap.value),
        (traction_label, traction),
        ("Cash runway", info.cash_runway.value),
    ]
    row = [[_p(label, styles["label"]), _p(_not_disclosed(value, words, limits), styles["value"])] for label, value in cells]
    gap = 4
    width = (CONTENT_WIDTH - gap * 4) / 5
    data = [[]]
    widths = []
    for index, cell in enumerate(row):
        data[0].append(cell)
        widths.append(width)
        if index < 4:
            data[0].append("")
            widths.append(gap)
    table = Table(data, colWidths=widths)
    style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    for col in range(0, 9, 2):
        style.append(("BACKGROUND", (col, 0), (col, 0), GRAY_BG))
        style.append(("LINEABOVE", (col, 0), (col, 0), 1.6, INK))
    for col in range(1, 9, 2):
        style.append(("LEFTPADDING", (col, 0), (col, 0), 0))
        style.append(("RIGHTPADDING", (col, 0), (col, 0), 0))
    table.setStyle(TableStyle(style))
    return [_section_header(1, "Investment snapshot", styles), Spacer(1, 4), table, Spacer(1, limits["gap"])]


def _score_and_coverage(a: FundraisingAssessment, framework: Framework, styles, limits) -> list:
    left_width = 3.95 * inch
    right_width = CONTENT_WIDTH - left_width - 0.22 * inch

    # Left: score + scorecard ---------------------------------------------
    blocked = bool(a.blocking_items)
    chip_style = ParagraphStyle("chip_b", parent=styles["chip"], textColor=WHITE) if blocked else styles["chip"]
    chip = Table([[_p(a.readiness_classification.upper(), chip_style)]])
    chip.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), CORAL if blocked else CTA),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    score_text = Paragraph(
        f"{display_score(a.overall_score)}<font size=11 color='#7A7A7A'>&nbsp;/ 100</font>", styles["score"]
    )
    scope_lines = [chip, Spacer(1, 3)]
    if a.assessment_scope.scope_type != "preliminary_pitch_deck":  # the preliminary banner already says so
        scope_lines.append(_p(a.assessment_scope.label, styles["small"]))
    if blocked:
        capped = (f"Capped from {display_score(a.uncapped_score)} until resolved. "
                  if a.uncapped_score is not None else "")
        if limits["open_list"]:
            shown = a.blocking_items[:3]
            more = f" +{len(a.blocking_items) - 3} more" if len(a.blocking_items) > 3 else ""
            detail = escape("; ".join(shown)) + more
        else:
            detail = "see red flags and checklist."
        scope_lines.append(Paragraph(f"<font color='#ED5644'><b>{capped}Open:</b></font> {detail}", styles["small"]))
    head = Table([[score_text, scope_lines]], colWidths=[1.12 * inch, left_width - 1.12 * inch])
    head.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))

    rows = []
    for cat in a.assessment_categories:
        score_label = f"{cat.score:.1f} / {cat.weight:.0f}" if cat.performance_level != "not_assessed" else "N/A"
        rows.append([
            _p(cat.name, styles["body"]),
            _bar(cat.percentage, cat.performance_level),
            Paragraph(escape(score_label), ParagraphStyle("sr", parent=styles["body_bold"], alignment=TA_RIGHT)),
        ])
    scorecard = Table(rows, colWidths=[1.68 * inch, 1.7 * inch, left_width - 3.38 * inch])
    scorecard.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 2.3), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.3),
        ("LINEBELOW", (0, 0), (-1, -2), 0.3, GRAY_BG),
    ]))
    legend = Paragraph(
        "<font color='#4FC4D6'>&#9632;</font> 70%+ &nbsp; <font color='#F1A31F'>&#9632;</font> 40–69% &nbsp; "
        "<font color='#ED5644'>&#9632;</font> under 40% of category points. Scores reflect submitted evidence, "
        "not a prediction of investment success.",
        styles["small"],
    )
    left = [head, Spacer(1, 3), scorecard] + ([Spacer(1, 3), legend] if limits["legend"] else [])

    # Right: data room coverage --------------------------------------------
    c = a.coverage_summary
    low, high = c.recommended_document_range
    not_ev = f"{c.requirements_not_evidenced}"
    if c.requirements_referenced:
        not_ev += f" (+{c.requirements_referenced} referenced only)"
    pairs = [
        ("Documents submitted", f"{c.documents_uploaded} ({c.supporting_documents_uploaded} supporting)"),
        ("Recommended range", f"{low}–{high} documents"),
        ("Requirements evaluated", str(c.requirements_evaluated)),
        ("Covered", f"{c.requirements_covered} ({c.requirements_verified} verified, {c.requirements_disclosed} disclosed)"),
        ("Partially covered", str(c.requirements_partial)),
        ("Not evidenced", not_ev),
        ("Additional docs recommended", f"~{c.additional_documents_recommended}"),
    ]
    if a.reading_gaps:
        pairs.append(("Not fully analyzed", f"{len(a.reading_gaps)} item{'s' if len(a.reading_gaps) != 1 else ''} (see note)"))
    cov_rows = [[_p(k, styles["body"]), Paragraph(escape(v), ParagraphStyle("cv", parent=styles["body_bold"], alignment=TA_RIGHT))] for k, v in pairs]
    coverage = Table(cov_rows, colWidths=[right_width * 0.5, right_width * 0.5])
    coverage.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 2.6), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.6),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
    ]))
    right = [coverage]
    if limits["mismatch"] and c.largest_mismatch:
        right += [Spacer(1, 4), _p(_fit(c.largest_mismatch, limits["mismatch"], limits), styles["small"])]

    header_row = [
        _section_header(2, "Fundraising readiness score", styles, left_width),
        _section_header(3, "Data room coverage", styles, right_width),
    ]
    grid = Table(
        [header_row, [left, right]],
        colWidths=[left_width, 0.22 * inch + right_width],
    )
    grid.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("LEFTPADDING", (1, 0), (1, -1), 0.22 * inch),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
    ]))
    return [grid, Spacer(1, limits["gap"])]


def _findings(a: FundraisingAssessment, styles, limits) -> list:
    col_width = (CONTENT_WIDTH - 0.22 * inch) / 2

    def items(entries, marker_color, detail_words, tag_fn=None):
        if not entries:
            return [_p("None identified from the submitted materials.", styles["small"])]
        flow = []
        for entry in entries:
            tag = tag_fn(entry) if tag_fn else ""
            title = truncate_words(entry.title, 9) if limits.get("hard") else entry.title
            text = f"<font color='{marker_color}'>&#9632;</font>&nbsp; <b>{escape(title)}</b>{tag}"
            if detail_words:
                text += f"<br/>{escape(_fit(entry.detail, detail_words, limits))}"
                source = _source_note(entry) if limits["sources"] else ""
                if source:
                    text += f" <font color='#7A7A7A' size=6.6>[{escape(source)}]</font>"
            flow += [Paragraph(text, styles["body"]), Spacer(1, 2.5)]
        return flow

    def tag(flag):
        label = "confirmed finding" if flag.finding_type == FindingType.CONFIRMED_ADVERSE_FINDING else "information gap"
        return f" <font color='#7A7A7A' size=6.8>({label})</font>"

    strengths = items(a.investor_strengths, "#4FC4D6", limits["strength"])
    flags = items(a.investor_red_flags, "#ED5644", limits["flag"], tag)
    sub = ParagraphStyle("sub", parent=styles["body_bold"], fontSize=8.8)
    table = Table(
        [[_p("Investor strengths", sub), _p("Investor red flags", sub)], [strengths, flags]],
        colWidths=[col_width + 0.22 * inch, col_width],
    )
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, -1), 0.22 * inch),
        ("RIGHTPADDING", (1, 0), (1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, 0), 2.5),
    ]))
    return [_section_header(4, "Investor strengths and red flags", styles), Spacer(1, 4), table, Spacer(1, 4)]


_CHIP = {
    Priority.CRITICAL: (CORAL, WHITE, "CRITICAL"),
    Priority.HIGH: (CTA, INK, "HIGH"),
    Priority.MEDIUM: (GRAY_BG, INK, "MEDIUM"),
}


def _checklist(a: FundraisingAssessment, styles, limits) -> list:
    rows = []
    chip_styles = []
    for index, rec in enumerate(a.priority_recommendations[:5]):
        fill, text_color, label = _CHIP[rec.priority]
        chip_style = ParagraphStyle(f"chip{index}", parent=styles["chip"], textColor=text_color)
        rows.append([
            Paragraph(str(index + 1), ParagraphStyle("n", parent=styles["body_bold"], alignment=1)),
            Paragraph(label, chip_style),
            _p(_fit(rec.material, limits["material"], limits), styles["body_bold"]),
            _p(_fit(rec.investor_rationale, limits["rationale"], limits) if limits["rationale"] else "", styles["body"]),
        ])
        chip_styles.append(("BACKGROUND", (1, index), (1, index), fill))
    table = Table(rows, colWidths=[0.24 * inch, 0.78 * inch, 2.95 * inch, CONTENT_WIDTH - 3.97 * inch])
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (0, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 3.4), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.6),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
        *chip_styles,
    ]))
    return [_section_header(5, "Priority completion checklist", styles), Spacer(1, 3), table, Spacer(1, limits["gap"])]


def _executive(a: FundraisingAssessment, styles, limits) -> list:
    text = _fit(a.executive_assessment, limits["exec"], limits)
    box = Table([[_p(text, styles["exec"])]], colWidths=[CONTENT_WIDTH])
    box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), CREAM),
        ("LINEBEFORE", (0, 0), (0, -1), 3, CORAL),
        ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return [_section_header(6, "Executive assessment", styles), Spacer(1, 4), box]


def _draw_footer(canvas, doc, fonts: Fonts) -> None:
    canvas.saveState()
    y = 0.5 * inch
    canvas.setStrokeColor(RULE)
    canvas.setLineWidth(0.6)
    canvas.line(MARGIN_X, y + 12, PAGE_WIDTH - MARGIN_X, y + 12)
    canvas.setFont(fonts.bold, 7.4)
    canvas.setFillColor(INK)
    canvas.drawString(MARGIN_X, y + 2, FOOTER_LEFT)
    canvas.setFont(fonts.regular, 7.4)
    canvas.setFillColor(MUTED)
    canvas.drawRightString(PAGE_WIDTH - MARGIN_X, y + 2, FOOTER_CENTER)
    canvas.setFont(fonts.regular, 6.8)
    canvas.drawString(MARGIN_X, y - 8, FOOTER_DISCLAIMER)
    canvas.restoreState()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _render(a: FundraisingAssessment, framework: Framework, settings: Settings, level: int) -> bytes:
    fonts = register_fonts(settings)
    styles = _styles(fonts)
    limits = COMPACTION[level]
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=MARGIN_X,
        rightMargin=MARGIN_X,
        topMargin=MARGIN_TOP,
        bottomMargin=MARGIN_BOTTOM,
        title=f"Fundraising-First Data Room Assessment — {a.company_information.company_name.value or 'Company'}",
        author="TEN Capital",
        subject="Confidential — Fundraising Readiness Assessment",
    )
    story = (
        _header(a, framework, settings, styles)
        + _banners(a, styles, limits)
        + _snapshot(a, styles, limits)
        + _score_and_coverage(a, framework, styles, limits)
        + _findings(a, styles, limits)
        + _checklist(a, styles, limits)
        + _executive(a, styles, limits)
    )
    footer = lambda canvas, d: _draw_footer(canvas, d, fonts)  # noqa: E731
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()


def pdf_page_count(pdf_bytes: bytes) -> int:
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        return pdf.page_count


def pdf_word_count(pdf_bytes: bytes) -> int:
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        return sum(len(page.get_text("text").split()) for page in pdf)


def generate_report(a: FundraisingAssessment, framework: Framework, settings: Settings) -> ReportResult:
    """Render the report, shortening narrative content until it fits on exactly one page."""
    for level in range(len(COMPACTION)):
        pdf_bytes = _render(a, framework, settings, level)
        pages = pdf_page_count(pdf_bytes)
        if pages == 1:
            return ReportResult(pdf_bytes, pages, level, pdf_word_count(pdf_bytes))
    raise LayoutOverflowError(
        "The report could not be fitted on a single page even after shortening narrative content."
    )


def render_preview_png(pdf_bytes: bytes, zoom: float = 1.6) -> bytes:
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        return pdf[0].get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False).tobytes("png")


def assessment_json(a: FundraisingAssessment) -> str:
    return json.dumps(a.model_dump(mode="json"), indent=2, ensure_ascii=False)


def save_outputs(a: FundraisingAssessment, pdf_bytes: bytes, output_dir: Path) -> tuple[Path, Path]:
    """Write the PDF and validated JSON using the TEN naming convention."""
    output_dir.mkdir(parents=True, exist_ok=True)
    pdf_path, json_path = output_paths(
        output_dir, a.company_information.company_name.value, date.fromisoformat(a.metadata.assessment_date)
    )
    pdf_path.write_bytes(pdf_bytes)
    json_path.write_text(assessment_json(a), encoding="utf-8")
    return pdf_path, json_path
