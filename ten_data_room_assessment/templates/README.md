# Report structure template — TEN Website Analysis

This folder describes the structure of the TEN Capital "Website Analysis" Word report. The reference is the
report produced by `analyzewebsite-production-a5ec.up.railway.app`. All company data has been removed; only
the layout, fixed wording and fields that a generated report must fill remain.

| File | Purpose |
|---|---|
| `report_template.json` | Source of truth. Page setup, styles, footer, enumerations, fixed lists, and the ordered sections and blocks. |
| `build_report_template.py` | Renders the JSON to a blank Word skeleton: `.venv\Scripts\python.exe templates\build_report_template.py` |
| `report_template.docx` | The generated skeleton. Placeholders look like `{{field}}`. Grey `[bracketed]` notes are template guidance and are not output. |

## How to read the JSON
- **`text`**: fixed wording. Reproduce it verbatim in every report. Any `{{placeholders}}` inside it are filled.
- **`field`**: variable content that is written per company from the analysis.
- **`fixed_items` / `fixed_rows` / `fixed_lists`**: boilerplate bullets and table rows. They are identical in
  every report.
- **`count` / `row_count`**: an integer is exact; `[min, max]` is a range. `sample_count` is how many items
  the reference report had.
- **`repeat`**: a numbered group, e.g. strengths, gaps or priorities. **`optional_group`** may be omitted.
- **`enumerations`**: the allowed values for table ratings.

## Document outline
1. Title `{{company_name}} - Website Analysis` + meta line `{{website_url}} • {{industry_descriptor}}`
2. **Executive Summary**: strengths and weaknesses paragraphs, then the readiness score `x/10`.
   - **Category Scorecard**: 8 fixed categories, each rated Strong / Good / Weak.
3. **What's Working**: 3–6 numbered strengths, each with a paragraph, evidence bullets and an optional
   *Investor Signal*.
4. **Gaps and Weaknesses**: 3–8 numbered gaps.
   - Each gap has a paragraph, "The website does not clearly communicate:" with bullets, and an
     *Investor Question* (a quoted question plus a finding).
   - **Investor-Facing Narrative**: 5 fixed "Why…?" questions, each rated Addressed / Partially addressed /
     Missing / Not quantified.
5. **Actionable Improvements**: 3–8 items titled `Priority #n: title`.
   - Each has a rationale, an optional proposed section outline, and *Example:* copy.
   - **Commercial Proof Points**: a Metric | Example Format table. Formats use placeholders, never invented
     figures.
6. **Financial Storytelling (Without Violating Securities Rules)**: variable milestones and market points,
   plus fixed *Avoid* bullets.
7. **SEC Regulation D Considerations**: a posture line, then fixed 506(b) and 506(c) guidance, the
   public-site vs. investor-portal table, footer disclaimer wording and a not-legal-advice note.
8. **Presentation & UX Enhancements**: five fixed subsections, each with a "Current:" finding and
   recommended additions: Homepage — Above the Fold, Stronger Visual Hierarchy, Improve Leadership Section,
   Add Milestone Timeline (a Year | Milestone table), and Improve Calls-to-Action.
9. **Overall Assessment**: strengths and gaps, an "If {{company_name}} adds:" list, then the projected score
   change from `x/10` to `y/10`.
   - **Pages Reviewed**: a fixed scope note and the URLs reviewed.

Footer on every page: TEN logo, `{{company_name}} - Website Analysis`, the page number, and
`Compiled on {{compiled_date}} by TEN Capital Network`.

## Rules for generators
- Fill only from the analyzed source. If information is missing, say it is missing; do not invent figures.
  Example formats use `$X.XM` / `XX%`.
- Milestone dates must come from the reviewed pages.
- If `assets/logo.png` is unavailable, leave the logo out. Never redraw it.
- Open Sans must be installed for the document to match the reference. Without it, Word and LibreOffice
  substitute another font.

## Relationship to the data room app
This template describes a **different report** from the app's one-page PDF (`src/report_generator.py`). It
is a multi-page .docx for *website* analysis, with 8 categories and a score out of 10. The app's PDF is a
*data room* assessment with 7 categories and a 0–100 score. Nothing in the app uses this template yet.
