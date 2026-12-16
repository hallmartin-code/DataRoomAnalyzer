"""Render a blank Word skeleton of the TEN Website Analysis report.

The JSON file ``report_template.json`` is the source of truth. This script
reads it and writes ``report_template.docx``. That file has the same page
setup, styles, footer and section order as a generated report. Every
company-specific value appears as a ``{{placeholder}}``. Repeat and optional
groups are marked with small grey bracketed notes, which a generator should
not output.

Usage:
    python templates/build_report_template.py [--out PATH]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from docx import Document
from docx.enum.text import WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TEMPLATE_JSON = HERE / "report_template.json"
DEFAULT_OUT = HERE / "report_template.docx"


def rgb(hex_str: str) -> RGBColor:
    return RGBColor.from_string(hex_str.upper())


class Builder:
    def __init__(self, spec: dict):
        self.spec = spec
        self.styles = spec["styles"]
        self.colors = self.styles["colors"]
        self.font = self.styles["font_family"]
        self.doc = Document()
        self._setup_page()
        self._setup_styles()

    # ----- helpers -------------------------------------------------------
    def color(self, name: str) -> RGBColor:
        return rgb(self.colors.get(name, name))

    def _set_font(self, font, size=None, bold=None, italic=None, color=None):
        font.name = self.font
        rpr = font.element if hasattr(font, "element") else None
        if size is not None:
            font.size = Pt(size)
        if bold is not None:
            font.bold = bold
        if italic is not None:
            font.italic = italic
        if color is not None:
            font.color.rgb = self.color(color)
        return rpr

    @staticmethod
    def _east_asia(style_or_run, name):
        rpr = style_or_run.element.get_or_add_rPr()
        fonts = rpr.find(qn("w:rFonts"))
        if fonts is None:
            fonts = OxmlElement("w:rFonts")
            rpr.append(fonts)
        for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            fonts.set(qn(attr), name)

    def _setup_page(self):
        page = self.spec["page"]
        m = page["margins_in"]
        for section in self.doc.sections:
            section.page_width = Inches(page["width_in"])
            section.page_height = Inches(page["height_in"])
            section.left_margin = Inches(m["left"])
            section.right_margin = Inches(m["right"])
            section.top_margin = Inches(m["top"])
            section.bottom_margin = Inches(m["bottom"])

    def _setup_styles(self):
        s = self.doc.styles
        normal = s["Normal"]
        self._set_font(normal.font, size=self.styles["normal"]["size_pt"])
        self._east_asia(normal, self.font)
        for word_name, key in (("Heading 1", "heading_1"), ("Heading 2", "heading_2"), ("Heading 3", "heading_3")):
            st = s[word_name]
            cfg = self.styles[key]
            self._set_font(st.font, size=cfg["size_pt"], bold=cfg["bold"], italic=False, color=cfg["color"])
            self._east_asia(st, self.font)
        for name in ("List Bullet", "Footer", "Table Grid"):
            try:
                self._east_asia(s[name], self.font)
            except KeyError:
                pass

    def run(self, par, text, size=None, bold=None, italic=None, color=None):
        r = par.add_run(text)
        self._set_font(r.font, size=size, bold=bold, italic=italic, color=color)
        return r

    def note(self, text: str):
        """Template-only guidance: grey, bracketed, not part of the output."""
        p = self.doc.add_paragraph()
        self.run(p, f"[{text}]", size=8, italic=True, color="999999")
        return p

    # ----- block renderers ----------------------------------------------
    def render_blocks(self, blocks: list):
        for block in blocks:
            getattr(self, "b_" + block["type"])(block)

    def _text(self, block) -> str:
        if "text" in block:
            return block["text"]
        return "{{" + block["field"] + "}}"

    def b_title(self, block):
        cfg = self.styles["title"]
        p = self.doc.add_paragraph()
        self.run(p, block["text"], size=cfg["size_pt"], bold=True, color=cfg["color"])

    def b_meta_line(self, block):
        cfg = self.styles["meta_line"]
        p = self.doc.add_paragraph()
        self.run(p, block["text"], size=cfg["size_pt"], color=cfg["color"])

    def b_heading_2(self, block):
        self.doc.add_heading(block["text"], level=2)

    def b_heading_3(self, block):
        self.doc.add_heading(block["text"], level=3)

    def b_paragraph(self, block):
        p = self.doc.add_paragraph()
        prefix = block.get("bold_prefix_on_first_item")
        if prefix and getattr(self, "_first_item", False):
            self.run(p, prefix + " ", bold=True)
        self.run(p, self._text(block))

    def b_label(self, block):
        p = self.doc.add_paragraph()
        self.run(p, self._text(block), bold=True)

    def b_example_label(self, block):
        p = self.doc.add_paragraph()
        self.run(p, block["text"], italic=True)

    def b_quote(self, block):
        p = self.doc.add_paragraph()
        self.run(p, self._text(block), italic=True)

    def b_note_small(self, block):
        cfg = self.styles["note_small"]
        p = self.doc.add_paragraph()
        self.run(p, block["text"], size=cfg["size_pt"], color=cfg["color"])

    def b_note_small_italic(self, block):
        cfg = self.styles["note_small_italic"]
        p = self.doc.add_paragraph()
        self.run(p, block["text"], size=cfg["size_pt"], italic=True, color=cfg["color"])

    def _count_note(self, block):
        count = block.get("count")
        if isinstance(count, list):
            self.note(f"{count[0]}–{count[1]} bullets")
        elif isinstance(count, int):
            self.note(f"{count} bullets")

    def b_bullets(self, block):
        if "fixed_items" in block:
            for item in block["fixed_items"]:
                self.doc.add_paragraph(item, style="List Bullet")
            return
        self._count_note(block)
        field = block["field"]
        for i in (1, 2):
            self.doc.add_paragraph("{{" + f"{field}[{i}]" + "}}", style="List Bullet")

    def b_url_list(self, block):
        cfg = self.styles["url_list"]
        self._count_note(block)
        for i in (1, 2):
            p = self.doc.add_paragraph(style="List Bullet")
            self.run(p, "{{" + f"{block['field']}[{i}]" + "}}", size=cfg["size_pt"], color=cfg["color"])

    def b_table(self, block):
        cfg = self.styles["table"]
        cols = block["columns"]
        if "fixed_rows" in block:
            rows = block["fixed_rows"]
        elif isinstance(block.get("rows"), str):
            ref = block["rows"].split(".", 1)[1]
            labels = self.spec["fixed_lists"][ref]
            enum_ref = block["cell_field"][cols[1]].split(".", 1)[1]
            values = " | ".join(self.spec["enumerations"][enum_ref]["values"])
            rows = [[label, "{{" + values + "}}"] for label in labels]
        else:
            rc = block.get("row_count")
            if rc:
                self.note(f"{rc[0]}–{rc[1]} rows")
            rows = [["{{" + block["cell_field"][c] + "}}" for c in cols] for _ in range(2)]

        table = self.doc.add_table(rows=1 + len(rows), cols=len(cols))
        table.style = cfg["word_style"]
        for ci, head in enumerate(cols):
            par = table.rows[0].cells[ci].paragraphs[0]
            self.run(par, head, size=cfg["size_pt"], bold=True)
        for ri, row in enumerate(rows, start=1):
            for ci, val in enumerate(row):
                par = table.rows[ri].cells[ci].paragraphs[0]
                self.run(par, val, size=cfg["size_pt"])
        self.doc.add_paragraph()

    def b_optional_group(self, block):
        self.note(f"Optional: {block['id']}. {block.get('_note', '')}".strip())
        self.render_blocks(block["blocks"])
        self.note(f"End optional: {block['id']}")

    # ----- sections ------------------------------------------------------
    def render_section(self, section: dict):
        if "heading_1" in section:
            self.doc.add_heading(section["heading_1"], level=1)
        self.render_blocks(section.get("blocks", []))
        if "repeat" in section:
            rep = section["repeat"]
            lo, hi = rep["count"]
            self.note(f"Repeat this block {lo}–{hi} times, numbered from 1 (reference sample: {rep['sample_count']})")
            self._first_item = True
            self.render_blocks(rep["item"])
            self._first_item = False
            self.note("End repeat")
        self.render_blocks(section.get("after_repeat", []))

    def footer(self):
        cfg = self.spec["footer"]
        size = cfg["font_size_pt"]
        footer = self.doc.sections[0].footer
        p = footer.paragraphs[0]
        p.style = self.doc.styles["Footer"]
        logo = ROOT / cfg["logo"]
        if logo.exists():
            p.add_run().add_picture(str(logo), height=Inches(0.28))
            self.run(p, "   ", size=size)
        else:
            # Never fabricate the logo: leave a visible placeholder instead.
            self.run(p, "[TEN logo]   ", size=size, color="999999")
        self.run(p, "{{company_name}} - Website Analysis    ", size=size)
        r = self.run(p, "", size=size)
        for tag, text in (("begin", None), (None, " PAGE "), ("end", None)):
            if tag:
                el = OxmlElement("w:fldChar")
                el.set(qn("w:fldCharType"), tag)
            else:
                el = OxmlElement("w:instrText")
                el.set(qn("xml:space"), "preserve")
                el.text = text
            r._r.append(el)
        self.run(p, "    Compiled on {{compiled_date}} by TEN Capital Network", size=size)

    def build(self, out: Path):
        for section in self.spec["sections"]:
            self.render_section(section)
        self.footer()
        out.parent.mkdir(parents=True, exist_ok=True)
        self.doc.save(out)
        return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()
    spec = json.loads(TEMPLATE_JSON.read_text(encoding="utf-8"))
    out = Builder(spec).build(args.out)
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
