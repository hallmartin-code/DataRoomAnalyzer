"""Generate synthetic pitch decks and data room documents for testing and demos.

All companies, people, figures and institutions below are fictional.

Usage:  python sample_data/generate_samples.py [output_dir]
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches, Pt
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

HERE = Path(__file__).resolve().parent

Slide = tuple[str, list[str]]

# ---------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------
BIOTECH_SEED: list[Slide] = [
    ("NeuroVanta Therapeutics", ["Small-molecule therapeutics restoring synaptic function in ALS", "Boston, MA  |  www.neurovanta.bio", "Seed round, 2026"]),
    ("The Problem", ["ALS affects roughly 30,000 patients in the US with no disease-modifying therapy", "Current standard of care extends survival by only months", "Unmet need: therapies that protect motor neurons early"]),
    ("Our Solution: NV-101", ["Oral small molecule targeting the TDP-43 aggregation pathway", "Mechanism of action: stabilizes TDP-43 and restores nuclear localization", "Scientific rationale based on 12 years of academic research"]),
    ("Preclinical Data", ["In vitro: 64% reduction in TDP-43 aggregates in patient-derived motor neurons", "In vivo: 31% improvement in motor function in SOD1 mouse model (n=24)", "Full preclinical data package available upon request"]),
    ("Regulatory Pathway", ["Orphan drug designation application planned for Q3 2027", "IND-enabling studies to begin after seed close", "Pre-IND meeting with FDA targeted for Q2 2027"]),
    ("Development Roadmap", ["2027: IND-enabling toxicology and CMC", "2028: IND filing and Phase 1 first-in-human study", "Phase 1 readout targeted for 2029"]),
    ("Intellectual Property", ["Exclusive license agreement with Northgate University", "Two provisional patent applications filed covering composition of matter", "PCT filing planned for 2027"]),
    ("Team", ["Dr. Elena Ward, CEO — PhD neuroscience, former director at a mid-size biotech", "Dr. Marcus Lee, CSO — 15 years in neurodegeneration research", "Scientific advisory board of three ALS clinicians"]),
    ("The Ask", ["We are raising $3.0M on a SAFE with a $15M valuation cap", "$750K committed from angel investors", "Use of funds: 60% IND-enabling studies, 25% CMC, 15% operations", "Funds 18 months of runway to pre-IND milestone"]),
]

MEDDEV_SERIES_A: list[Slide] = [
    ("CardioSense Medical", ["AI-enabled wearable patch for early detection of atrial fibrillation", "Minneapolis, MN  |  www.cardiosense.health", "Series A financing"]),
    ("Problem", ["Atrial fibrillation drives 1 in 7 strokes; up to 30% of cases go undiagnosed", "Holter monitors are bulky and miss intermittent episodes"]),
    ("Solution & Technology", ["14-day adhesive ECG patch with on-device arrhythmia detection", "Proprietary algorithm: 97% sensitivity in a 410-patient validation study", "Cloud dashboard for cardiologists"]),
    ("Regulatory Status", ["FDA 510(k) pathway with a cleared predicate device", "Pre-submission (Q-Sub) meeting completed with FDA in 2026", "510(k) submission planned for Q2 2027; ISO 13485 QMS in place"]),
    ("Clinical & Commercial Traction", ["Pilot deployments at 3 hospital systems with 1,200 patients enrolled", "Revenue of $450K in research-use contracts over the last 12 months", "Two health systems signed letters of intent for commercial rollout"]),
    ("Reimbursement", ["Existing CPT codes 93241-93248 cover extended ECG monitoring", "Average Medicare reimbursement of $340 per study"]),
    ("Market", ["US ambulatory cardiac monitoring market of $2.1B (TAM)", "SAM of $780M across 1,100 target hospital systems"]),
    ("Financials", ["Monthly burn of $410K; cash on hand $2.6M", "Financial model projects $6.8M revenue in 2028 (company projection)", "See financial model in data room"]),
    ("Team", ["Priya Natarajan, CEO — former VP Product at a cardiac device company (acquired)", "James Ortiz, CTO — PhD electrical engineering, 8 patents", "Dana Kim, VP Regulatory — led three 510(k) clearances"]),
    ("Series A Terms", ["Raising $12M Series A Preferred at a $40M pre-money valuation", "$4M committed from existing investors", "Use of proceeds: 510(k) clearance, commercial launch, 12 key hires", "Runway of 24 months to $5M ARR milestone"]),
]

DEEPTECH_SEED: list[Slide] = [
    ("Lumetric Materials", ["Solid-state photonic cooling films for data centers", "Austin, TX  |  www.lumetric.tech", "Seed round"]),
    ("Problem", ["Data center cooling consumes up to 40% of facility energy", "Liquid cooling retrofits are expensive and slow"]),
    ("Technology", ["Proprietary nanostructured metamaterial film radiates heat passively", "Novel architecture outperforms commercial films by 3.2x in emissivity tests", "Technology readiness level: TRL 4 (validated in laboratory environment)"]),
    ("Prototype Validation", ["Prototype panels tested at a university lab: 9°C surface temperature reduction", "Independent benchmark testing scheduled for Q1 2027"]),
    ("Traction", ["Two letters of intent from colocation operators", "Design partner agreement with a regional cloud provider (joint development)", "Paid pilot proposal under review"]),
    ("Manufacturing", ["Roll-to-roll production compatible with existing contract manufacturer lines", "Target cost per square meter of $18 at volume production"]),
    ("Team", ["Dr. Sofia Reyes, CEO — PhD materials science, former research scientist", "Ken Adler, COO — 12 years scaling manufacturing at a solar company"]),
    ("The Ask", ["Raising $4M on a SAFE", "Use of funds: pilot line, field trials, and first commercial hires"]),
]

SAAS_SERIES_A: list[Slide] = [
    ("LedgerLoop", ["Automated revenue reconciliation for mid-market finance teams", "New York, NY  |  www.ledgerloop.io", "Series A"]),
    ("Problem", ["Finance teams spend 40% of close time reconciling payments by hand"]),
    ("Product", ["SaaS platform connecting billing, payment processors and the general ledger", "Multi-tenant cloud architecture; SOC 2 Type II certified", "Product roadmap: AI anomaly detection in 2027"]),
    ("Traction", ["$2.4M ARR, growing 180% YoY", "142 customers including three public companies", "Net revenue retention of 118%; gross churn under 6%"]),
    ("Unit Economics", ["CAC payback of 14 months", "Gross margin of 81%", "LTV to CAC ratio of 4.1x"]),
    ("Go-to-Market", ["Inside sales motion targeting controllers at $50M-$500M revenue companies", "Channel partnership with two accounting firms", "Qualified pipeline of $3.1M"]),
    ("Competition", ["Competitive landscape: legacy reconciliation tools and spreadsheets", "Differentiation: 30-minute setup and native processor integrations"]),
    ("Financials", ["Monthly burn of $520K; cash position $3.9M", "Projection: $7.5M ARR by end of 2027"]),
    ("Team", ["Alex Chen, CEO — former controller, previously founded a fintech startup (acquired)", "Maya Brooks, CTO — ex-staff engineer at a payments company", "VP Sales and Head of Customer Success hired in 2026"]),
    ("The Round", ["Raising $15M Series A, priced round", "Use of proceeds: 50% go-to-market, 35% product, 15% G&A", "Extends runway to 30 months"]),
]

GENTECH_SEED: list[Slide] = [
    ("Pantry Pal", ["The neighborhood marketplace for surplus home-cooked meals", "Portland, OR  |  www.pantrypal.co"]),
    ("Problem", ["Busy families waste money on takeout; home cooks lack a trusted way to sell surplus food"]),
    ("Solution", ["Mobile app marketplace connecting home cooks with local buyers", "Take rate of 15% on each order"]),
    ("Traction", ["4,800 registered users and 310 active cooks in Portland", "$38K monthly GMV, growing 22% month-over-month"]),
    ("Market", ["US meal delivery market of $45B"]),
    ("Team", ["Jordan Blake, CEO — previously ran operations at a food delivery startup", "Sam Patel, CTO — full-stack engineer"]),
    ("The Ask", ["Raising $1.5M seed on a SAFE", "Funds expansion to two new cities"]),
]

SUPPORTING: dict[str, list[tuple[str, list[str]]]] = {
    "CardioSense_Cap_Table.pdf": [("Capitalization Table — CardioSense Medical, Inc. (Delaware C-Corp)", [
        "Fully diluted shares outstanding: 10,000,000",
        "Founders: 52% | Seed investors (Series Seed Preferred): 31% | Option pool (ESOP): 12% | Advisors: 5%",
        "Equity incentive plan adopted 2024; standard 4-year vesting with 1-year cliff",
        "All founder IP assigned to the company under invention assignment agreements",
    ])],
    "CardioSense_Regulatory_Strategy.pdf": [("Regulatory Strategy Memo", [
        "Device classification: Class II, 510(k) pathway, product code DQK",
        "Predicate device identified; substantial equivalence rationale documented",
        "FDA pre-submission (Q-Sub) feedback received in 2026 and summarized here",
        "Clinical validation study: 410 patients, 97% sensitivity, 95% specificity",
        "ISO 13485 quality management system certified",
    ])],
    "CardioSense_Financial_Model_Summary.pdf": [("Financial Model Summary (company projections)", [
        "Historical: 2025 revenue $210K; 2026 revenue $450K (income statement attached)",
        "Projection: 2027 $1.9M; 2028 $6.8M; 2029 $14.2M",
        "Key assumptions: 40 hospital systems by 2028 at $340 per study, 8% monthly conversion rate drivers",
        "Monthly burn $410K; cash on hand $2.6M; runway of 24 months post-close",
        "Total capital required to profitability: $28M; next round planned in 2029",
    ])],
    "Lumetric_Technical_Whitepaper.pdf": [("Technical White Paper: Passive Photonic Cooling", [
        "System architecture: multilayer metamaterial stack with tuned emissivity",
        "Benchmark test results: 3.2x emissivity versus commercial films in lab tests",
        "Technology readiness assessment: TRL 4, path to TRL 6 via field trial",
        "Prototype test data from 40 panels across 90 days",
    ])],
    "LedgerLoop_SaaS_Metrics.pdf": [("SaaS Metrics Report — LedgerLoop", [
        "ARR by month and revenue growth: $850K to $2.4M ARR over 12 months (180% YoY)",
        "Cohort retention analysis: net revenue retention 118%, gross churn 5.8%",
        "Unit economics: CAC $21K, LTV $86K, payback 14 months, gross margin 81%",
        "Customer count by segment: 142 customers",
        "Sales pipeline report: $3.1M qualified opportunities",
    ])],
    "LedgerLoop_Cap_Table.pdf": [("Capitalization Table — LedgerLoop, Inc.", [
        "Delaware C-Corp; fully diluted shares outstanding: 12,400,000",
        "Founders 48%, seed investors 30%, option pool 15%, SAFE conversions 7%",
        "Stock option plan with 4-year vesting",
    ])],
}


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _chart_image() -> bytes:
    """A text-free bar chart image, to exercise vision handling of image-only slides."""
    img = Image.new("RGB", (900, 500), "white")
    draw = ImageDraw.Draw(img)
    for i, height in enumerate([120, 200, 290, 370]):
        x = 120 + i * 180
        draw.rectangle([x, 450 - height, x + 110, 450], fill=(237, 86, 68))
    draw.line([80, 450, 840, 450], fill="black", width=3)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_pdf_deck(path: Path, slides: list[Slide], image_after: int | None = None) -> Path:
    """Landscape slide-style PDF; optionally insert an image-only slide after slide N."""
    width, height = landscape(letter)
    c = canvas.Canvas(str(path), pagesize=(width, height))
    for index, (title, bullets) in enumerate(slides, start=1):
        c.setFont("Helvetica-Bold", 28 if index > 1 else 36)
        c.drawString(60, height - 90, title)
        c.setFont("Helvetica", 15)
        y = height - 150
        for bullet in bullets:
            c.drawString(80, y, f"• {bullet}")
            y -= 30
        c.showPage()
        if image_after == index:
            c.drawImage(ImageReader(io.BytesIO(_chart_image())), 80, 80, width=width - 160, height=height - 160)
            c.showPage()
    c.save()
    return path


def build_pptx_deck(path: Path, slides: list[Slide], with_table: bool = False, with_chart: bool = False) -> Path:
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    for title, bullets in slides:
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title
        body = slide.placeholders[1]
        body.width = Inches(11.5)
        body.text_frame.text = bullets[0] if bullets else ""
        for bullet in bullets[1:]:
            body.text_frame.add_paragraph().text = bullet
        slide.notes_slide.notes_text_frame.text = f"Speaker notes: talk track for '{title}'."
    if with_table:
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = "Key Metrics"
        rows = [("Metric", "2025", "2026"), ("ARR", "$850K", "$2.4M"), ("Customers", "61", "142"), ("NRR", "109%", "118%")]
        table = slide.shapes.add_table(len(rows), 3, Inches(1), Inches(1.8), Inches(8), Inches(2.4)).table
        for r, row in enumerate(rows):
            for col, value in enumerate(row):
                table.cell(r, col).text = value
    if with_chart:
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = "ARR Growth"
        data = CategoryChartData()
        data.categories = ["Q1", "Q2", "Q3", "Q4"]
        data.add_series("ARR ($K)", (1100, 1500, 1950, 2400))
        slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1.6), Inches(9), Inches(5), data)
    prs.save(str(path))
    return path


def build_text_pdf(path: Path, pages: list[tuple[str, list[str]]]) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter)
    width, height = letter
    for title, lines in pages:
        c.setFont("Helvetica-Bold", 16)
        c.drawString(60, height - 80, title)
        c.setFont("Helvetica", 11)
        y = height - 120
        for line in lines:
            c.drawString(60, y, line)
            y -= 22
        c.showPage()
    c.save()
    return path


def build_password_pdf(path: Path, password: str = "secret") -> Path:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Confidential deck")
    doc.save(str(path), encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password)
    doc.close()
    return path


SCENARIOS = {
    "seed_biotech": {"deck": ("NeuroVanta_Seed_Deck.pdf", BIOTECH_SEED, "pdf"), "supporting": []},
    "series_a_meddevice": {
        "deck": ("CardioSense_SeriesA_Deck.pptx", MEDDEV_SERIES_A, "pptx"),
        "supporting": ["CardioSense_Cap_Table.pdf", "CardioSense_Regulatory_Strategy.pdf", "CardioSense_Financial_Model_Summary.pdf"],
    },
    "seed_deeptech": {"deck": ("Lumetric_Seed_Deck.pdf", DEEPTECH_SEED, "pdf"), "supporting": ["Lumetric_Technical_Whitepaper.pdf"]},
    "series_a_saas": {
        "deck": ("LedgerLoop_SeriesA_Deck.pptx", SAAS_SERIES_A, "pptx"),
        "supporting": ["LedgerLoop_SaaS_Metrics.pdf", "LedgerLoop_Cap_Table.pdf"],
    },
    "seed_generaltech": {"deck": ("PantryPal_Seed_Deck.pdf", GENTECH_SEED, "pdf"), "supporting": []},
}


def build_scenario(name: str, out_dir: Path) -> tuple[Path, list[Path]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    scenario = SCENARIOS[name]
    filename, slides, kind = scenario["deck"]
    deck_path = out_dir / filename
    if kind == "pdf":
        build_pdf_deck(deck_path, slides, image_after=3 if name == "seed_deeptech" else None)
    else:
        build_pptx_deck(deck_path, slides, with_table=name == "series_a_saas", with_chart=name == "series_a_saas")
    supporting = [build_text_pdf(out_dir / doc, SUPPORTING[doc]) for doc in scenario["supporting"]]
    return deck_path, supporting


def build_all(out_dir: Path) -> dict[str, tuple[Path, list[Path]]]:
    results = {name: build_scenario(name, out_dir) for name in SCENARIOS}
    build_password_pdf(out_dir / "Password_Protected_Deck.pdf")
    (out_dir / "Corrupted_Deck.pdf").write_bytes(b"%PDF-1.4\n%garbage that is not a valid pdf body")
    return results


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "decks"
    for scenario, (deck, docs) in build_all(target).items():
        print(f"{scenario}: {deck.name} + {len(docs)} supporting document(s)")
    print(f"Samples written to {target}")
