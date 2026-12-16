# TEN Capital — Fundraising-First Data Room Assessment

Upload an investor pitch deck (and optionally supporting data room documents). The app then:

- assesses fundraising readiness against category- and stage-specific investor requirements,
- calculates a reproducible 0–100 **Fundraising Readiness Score**,
- produces a **one-page, TEN Capital-branded PDF** and a **validated JSON** assessment.

It supports Seed and Series A companies in four categories: Life Sciences, Deep Tech, SaaS, and General Technology.

> The score assesses the *submitted evidence* and fundraising readiness. It is not a prediction of investment
> success, a measure of company quality, independent verification, or investment advice.

---

## Quick start

Requires **Python 3.11+**. The commands work on Windows, macOS and Linux.

```bash
cd ten_data_room_assessment
python -m venv .venv

# Activate the environment
#   Windows (PowerShell):  .venv\Scripts\Activate.ps1
#   macOS / Linux:         source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env          # Windows: copy .env.example .env
# Edit .env and set ANTHROPIC_API_KEY=...  (leave blank to use demo mode)

streamlit run app.py
```

The app opens at http://localhost:8501.

**No API key?** The app runs in a clearly labeled **demonstration mode**. It uses keyword heuristics instead of AI,
so you can try the full workflow. Demo reports carry a "DEMONSTRATION MODE — not for client use" banner.

### Try it with synthetic data

```bash
python sample_data/generate_samples.py      # writes fictional decks to sample_data/decks/
```

This creates five fictional companies:

| Scenario | Deck | Supporting documents |
|---|---|---|
| Seed biotech | NeuroVanta (PDF) | none (preliminary assessment) |
| Series A medical device | CardioSense (PPTX) | cap table, regulatory memo, financial model |
| Seed deep tech | Lumetric (PDF, includes an image-only slide) | technical white paper |
| Series A SaaS | LedgerLoop (PPTX, with table, chart and speaker notes) | SaaS metrics, cap table |
| Seed general tech | Pantry Pal (PDF) | none |

Example reports generated in demo mode are in `sample_data/sample_reports/`.

---

## Using the app

1. **Upload materials.** Add the pitch deck (PDF, PPTX or PPT) and any supporting documents: Excel (XLSX,
   XLSM, XLS), CSV, Word (DOCX, DOC), text or Markdown, and images of scanned pages (PNG, JPG, WEBP, TIFF). Either box
   also takes ZIP archives (see [ZIP uploads](#zip-uploads)). Optionally set a
   company name, category or stage override.
2. **Extract company information.** The app reads the documents and identifies the company, investment
   category and fundraising stage.
3. **Review extracted information.** Correct any field. Blank fields appear as *Not disclosed*. If the
   stage is uncertain, you must select it.
4. **Generate Assessment.** The app produces:
   - the score and its seven-category scorecard
   - data room coverage and critical gaps
   - investor strengths and red flags
   - five prioritized recommendations
   - the requirement-level evidence behind each judgement
5. **Export.** Download the one-page PDF and the full JSON. Both are also saved to `output/`:
   ```
   TEN_DataRoom_Assessment_CompanyName_YYYY-MM-DD.pdf
   TEN_DataRoom_Assessment_CompanyName_YYYY-MM-DD.json
   ```

### What is (and is not) read

Large uploads are accepted, but Claude only sees a bounded amount per run. The app never drops content
silently. Every file, sheet row range, page or image that was uploaded but not analyzed is listed:
- on the review step;
- in a **"Not everything was read"** notice on the PDF report;
- in a **Not fully analyzed** row in the coverage table;
- in `reading_gaps` in the JSON export.

What can be cut:
- **Text:** at most `MAX_PROMPT_CHARACTERS` per run. When the documents exceed it, the budget is shared fairly:
  - The pitch deck is reserved up to 40%.
  - Small files are read in full.
  - Large files share the rest equally, so no file is starved.
  - A file that does not fit is cut at a line boundary, not dropped whole.
- **Images:** at most `MAX_VISION_IMAGES`, and at most 20 MB of image data per request, well under the API
  request limit. Scans and photos are resized to at most 1568 px and sent as JPEG.
- **Spreadsheets:** up to 2,000 non-empty rows and 40 columns per sheet, and 40 sheets per workbook. Rows are
  labelled `R<n>` so findings can cite the sheet and row.

### Readiness gate

Any open critical item replaces the band label with **"Blocked: fix N critical items"** and caps the score at
`blocker_gate.score_cap` (54) in `config/scoring_weights.json`. Open critical items are critical requirements
without adequate evidence, plus adverse findings the documents themselves confirm. The uncapped evidence score
is kept in the JSON (`uncapped_score`) and shown on the report.

### ZIP uploads

Either upload box accepts `.zip` archives. Archives are unpacked in memory, and nothing is written to disk.

- **What is used:** every supported format (see above) at any folder depth. A ZIP in the deck box must
  contain at least one PDF, PPTX or PPT file to serve as the deck. Each archive file is checked like a normal
  upload.
- **What is skipped:** other formats, nested archives, password-protected entries, system files
  (`__MACOSX`, `.DS_Store`, `~$` lock files) and anything above `MAX_FILE_SIZE_MB`. Each skipped group is
  reported as a warning.
- **A ZIP in the pitch-deck box:** the first file whose name contains *deck*, *pitch*, *investor* or
  *presentation* (else the first file) becomes the pitch deck. The other files become data room documents.
- **Limits:** archive files count toward `MAX_SUPPORTING_DOCUMENTS`. The total uncompressed size read from
  all archives in one run is capped by `MAX_ARCHIVE_TOTAL_MB`, which protects against zip bombs.

### Headless / batch use

```bash
python -m src.pipeline path/to/deck.pdf --supporting cap_table.pdf model.pdf --stage seed
```

---

## How the assessment works

```
Upload → Extract (PyMuPDF / python-pptx / LibreOffice)
       → AI call 1: company profile, category, stage   → analyst review & corrections
       → AI call 2: requirement-level evidence classification, strengths, red flags, recommendations
       → Pydantic validation + evidence-rule enforcement (Python)
       → Deterministic scoring (Python) → one-page PDF + JSON
```

### Evidence statuses and multipliers

| Status | Meaning | Multiplier |
|---|---|---:|
| Verified Coverage | A **supporting document was provided** and contains sufficient information (not independent verification) | 1.00 |
| Disclosed | Sufficient information in the pitch deck; no separate document | 0.75 |
| Partial | Present but insufficient for an investment decision | 0.40 |
| Referenced | Mentioned (e.g. "available on request") but not provided | 0.15 |
| Not Evidenced | Nothing relevant in the submitted materials | 0.00 |
| Not Applicable | Not relevant to the category or stage; excluded from scoring | — |

Python enforces these rules regardless of what the AI returns:

- **Verified Coverage** requires a supporting document that was actually uploaded. Evidence found only in the
  pitch deck becomes **Disclosed**. A cited document that wasn't uploaded becomes **Referenced**.
- Requirements outside the company's category or stage become **Not Applicable**.
- Requirements the AI omitted become **Not Evidenced**.
- A document listed as "provided" in the inventory must be one of the uploaded files.

### Scoring

For each of the seven categories:

```
category score = (average multiplier of applicable requirements) × category weight
total          = sum of category scores
```

The weights come from `config/scoring_weights.json`. If an entire category is Not Applicable, the remaining
weights are rescaled so the total stays on a 100-point scale. The total is rounded half-up for display and for
the readiness band:

| Score | Classification |
|---|---|
| 85–100 | Investor Ready |
| 70–84 | Near Investor Ready |
| 55–69 | Material Gaps |
| 40–54 | Significant Preparation Required |
| 0–39 | Insufficient Evidence |

**Critical gaps** are flagged separately from the score. A critical gap is a requirement marked critical for
the stage (or category) whose status is Not Evidenced or Referenced.

**Stage adjustment.** Requirements carry a `stages` list. For example:

- Retention, unit economics, historical financials and material contracts apply only at Series A.
- Revenue requirements don't exist for Life Sciences, so pre-revenue biotech companies aren't penalized for
  missing commercial revenue. Scientific and clinical milestones are their traction measures.

---

## Configuration

### Environment (`.env`)

See `.env.example` for every option. The key ones:

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | Enables live AI analysis; without it the app uses demo mode |
| `ANTHROPIC_MODEL` | `claude-opus-5-5` | AI model |
| `ANTHROPIC_EFFORT` | `high` | Reasoning effort (`low`…`max`) |
| `AI_VALIDATION_MAX_ATTEMPTS` | `3` | Bounded retries for malformed AI responses |
| `ANTHROPIC_STRUCTURED_OUTPUTS` | `true` | Constrains output to the JSON schema; turns itself off if the API rejects it |
| `ANTHROPIC_SERVER_FALLBACK` | `true` | If the model declines, re-runs the request on a fallback model; turns itself off if rejected |
| `MAX_FILE_SIZE_MB` | `300` | Per-file upload limit (keep `server.maxUploadSize` in `.streamlit/config.toml` equal) |
| `MAX_ARCHIVE_TOTAL_MB` | `1000` | Total uncompressed size read from ZIP uploads in one run |
| `MAX_PROMPT_CHARACTERS` | `600000` | Text budget sent to the AI; anything over it is reported as truncated, never silently dropped |
| `MAX_VISION_IMAGES` | `40` | Images sent for visual analysis per run (image-only pages and slides, scans, photos) |
| `STORE_UPLOADS` | `false` | Persist uploads to `output/uploads/` |
| `LIBREOFFICE_PATH` | auto-detect | `soffice` location, for legacy `.ppt` and `.doc` |

### Assessment framework (JSON, no code changes needed)

- `config/scoring_weights.json` holds:
  - the category weights (each column must total 100)
  - the evidence multipliers
  - the readiness bands
  - the document-count benchmarks
- `config/assessment_requirements.json` holds each requirement. A requirement has:
  - its category and applicable stages
  - critical flags
  - the typical substantiating document
  - demo-mode keywords

  The same file also holds the stage priorities and category guidance sent to the AI.

The configuration is validated at startup: weights must total 100, ids must be unique, and every category
needs requirements for every stage.

### Branding

- **Logo:** `assets/logo.png` is the official TEN Capital Network logo. If it's missing, the report shows
  the text "TEN Capital"; no logo is ever fabricated.
- **Fonts:** add Inter TTFs as `assets/fonts/Inter-Regular.ttf`, `Inter-Bold.ttf` and `Inter-ExtraBold.ttf`
  (or set the `BRAND_FONT_*` paths). Without them the report uses Helvetica.
- **Colors:** the palette follows the TEN brand system (Coral, Teal, Amber accents; CTA Yellow chips; Cream
  callouts).

### Legacy PowerPoint and Word (.ppt, .doc)

Install [LibreOffice](https://www.libreoffice.org/). The app looks for it on the `PATH` and in the standard
install locations, or you can set `LIBREOFFICE_PATH`. Without LibreOffice, `.ppt` and `.doc` uploads fail with
a clear message asking for PPTX, DOCX or PDF instead. Legacy Excel `.xls` is read directly, without LibreOffice.

---

## Deploying to Railway

The repository includes a `Dockerfile` (Python 3.13, LibreOffice for `.ppt` and `.doc`), which Railway detects
automatically. `.railwayignore` and `.dockerignore` keep `.env`, `.venv` and `output/` out of the upload.
Optionally, set **Settings → Healthcheck Path** to `/_stcore/health`.

**Deploying from GitHub:** the app lives in the `ten_data_room_assessment/` subfolder of the repository. In
the Railway service, open **Settings → Source → Root Directory** and set it to `ten_data_room_assessment`.
Otherwise Railway builds the repo root, finds no app, and fails with "Railpack could not determine how to
build the app".

1. **Get an API key.** In the Claude Console (console.anthropic.com), open **Settings → API keys** and
   create a key. Make sure the organization has credits.
2. **Create and deploy the service** from this folder:
   ```bash
   railway init           # creates a project
   railway up             # uploads this folder and builds the Dockerfile
   railway domain         # generates a public https URL
   ```
3. **Set variables.** In the Railway dashboard, open **Service → Variables** and add the following. The
   service redeploys automatically.

   | Variable | Value |
   |---|---|
   | `ANTHROPIC_API_KEY` | your Console key (`sk-ant-...`) |

   Any other `.env.example` setting can be added the same way, e.g. `ANTHROPIC_EFFORT`.

**Access.** The app has no sign-in: anyone with the URL can upload documents and run analyses on your API
key, and each completed run is emailed to `NOTIFY_EMAIL_TO`. A monthly spend limit in the Claude Console caps
the cost.

**Notes**
- The Railway filesystem is ephemeral. Reports are downloaded from the browser and are not kept on the
  server.
- Live analysis of a large data room can take several minutes per request. The Streamlit session stays
  connected during that time.
- To shrink the image by ~400 MB, drop `.ppt` and `.doc` support: in **Variables**, set the build argument
  `INSTALL_LIBREOFFICE=false`.

---

## Email notifications (Resend)

After each completed assessment, the app emails a summary to **Info@tencapital.group** through
[Resend](https://resend.com). The summary covers the score, band, category scores, critical gaps and top
recommendations. The one-page PDF and the JSON are attached. The UI shows whether the email was sent; if
it failed, there is a **Retry email** button.

1. **Verify the sending domain.** In Resend, open **Domains → Add domain**, enter `tencapital.group`, and
   add the DNS records Resend shows (SPF/DKIM). Wait until the domain status is *Verified*. Until then,
   Resend rejects mail from `@tencapital.group`. Its test sender `onboarding@resend.dev` can only send to
   the address that owns the Resend account.
2. **Create a key.** Open **API Keys → Create API key** with *Sending access*. You can restrict it to the
   `tencapital.group` domain.
3. **Set the variables**, in Railway **Variables** or in your local `.env`:

   | Variable | Default | Purpose |
   |---|---|---|
   | `RESEND_API_KEY` | (none) | Required; without it no email is sent |
   | `NOTIFY_EMAIL_TO` | `Info@tencapital.group` | Comma-separated recipients |
   | `NOTIFY_EMAIL_FROM` | `TEN Data Room Assessment <assessments@tencapital.group>` | Sender on the verified domain |
   | `NOTIFY_EMAIL_REPLY_TO` | (none) | Optional reply-to address |
   | `EMAIL_DEMO_RUNS` | `false` | Also email demo-mode runs (subject prefixed `[DEMO]`) |
   | `EMAIL_ATTACH_JSON` | `true` | Attach the JSON alongside the PDF |
   | `EMAIL_NOTIFICATIONS` | `true` | Master switch |

How sending works:
- A failed email never fails the assessment. Rate limits (429) and server errors are retried up to three
  times.
- Every request carries an idempotency key derived from the assessment, so retries and Streamlit reruns
  cannot send duplicates.
- The CLI (`python -m src.pipeline ...`) sends the same email and prints its status.

---

## Security and privacy

- Document content is sent to the configured AI provider (Anthropic) for analysis. The app tells users this.
- Uploads are processed in memory and are not stored unless `STORE_UPLOADS=true`.
- Legacy `.ppt`/`.doc` conversion uses a temporary folder that is always deleted afterwards.
- The app never logs document content or API keys. Error messages never include document text.
- Document text is wrapped and labeled as untrusted, and the AI is told to ignore embedded instructions.
- AI output is validated against Pydantic schemas, stripped of control characters, and escaped before it
  goes into the PDF.
- Company names are sanitized before they are used in filenames (path traversal, reserved Windows names,
  non-ASCII).
- `output/` and `.env` are git-ignored. Generated assessments are confidential.
- When Resend is configured, completed results (not the uploaded documents) are emailed to
  `NOTIFY_EMAIL_TO`. The sidebar tells users this. AI text in the email is HTML-escaped, and the Resend key
  never appears in messages or logs.

---

## Testing

```bash
pytest
```

89 automated tests cover:

- PDF, PPTX and legacy PPT extraction (the PPT test runs when LibreOffice is installed)
- password-protected, corrupted and oversized files
- missing-information handling
- evidence-rule enforcement
- category and stage classification
- stage-specific requirements
- weighted-scoring accuracy
- AI response validation and bounded retries
- API error mapping
- prompt-injection containment
- report generation and one-page enforcement
- filename sanitization

All AI calls are mocked; the tests need no network access and no API key.

---

## Project structure

```
app.py                       Streamlit UI (presentation only)
config/settings.py           Environment-driven settings
config/*.json                Scoring weights, benchmarks, requirements
src/document_extractor.py    Upload validation and dispatch
src/pdf_extractor.py         PyMuPDF text, tables and page renders
src/powerpoint_extractor.py  python-pptx text, tables, charts, notes; LibreOffice .ppt/.doc conversion
src/office_extractor.py      Excel/CSV (sheet + row), Word/text (sections), images (scans) readers
src/image_utils.py           image resizing and JPEG encoding for vision analysis
src/assessment_prompt.py     System prompt, document corpus, task prompts, JSON schemas
src/ai_analyzer.py           Claude client, validation retries, error mapping; demo analyzer
src/category_classifier.py   Heuristic category/stage detection, override resolution
src/validators.py            Upload checks, JSON parsing, evidence-rule enforcement
src/scoring_engine.py        Deterministic scoring, coverage, critical gaps, final assembly
src/report_generator.py      One-page ReportLab PDF, page-count verification, JSON export
src/pipeline.py              Orchestration shared by the UI, CLI and tests
src/models.py                Pydantic models
src/utils.py                 Filenames, text helpers, LibreOffice discovery
sample_data/                 Synthetic deck generator and example reports
tests/                       pytest suite
```

---

## Assumptions and limitations

- **Two AI calls per assessment.** The first extracts the profile; the second runs the assessment after the
  analyst's corrections. The document content is cached between the two calls to cut cost and latency.
- **Analyst corrections are context, not evidence.** They update the report snapshot but don't count as
  documents provided.
- **Stage mapping.** Pre-seed is assessed as Seed; Series B and later as Series A. The stage rationale
  records this.
- **Document benchmarks** are TEN's internal planning guidelines, not universal investor requirements. The
  "additional documents recommended" figure counts distinct document types needed to substantiate
  unverified requirements, capped by the benchmark range.
- **Vision analysis** applies to slides with little extractable text that contain images or drawings.
  Charts built natively in PowerPoint are read from their underlying data.
- **Demo mode** uses keyword matching, which can't judge the quality of evidence. Use it only for training
  and testing.
- **Python 3.15 was used to develop and test** this build. Any Python 3.11+ should work.
- **Live API not yet tested.** The live AI path is covered by mocked tests but was not run against the real
  API during development, because no API key was available. Run one known deck in live mode before client
  use.
