# CLAUDE.md — maintainer notes for TEN Capital Data Room Assessment

## Commands
- Run app: `streamlit run app.py`
- Tests: `pytest` (all AI calls mocked; ~25 s)
- Headless run: `python -m src.pipeline deck.pdf --supporting a.pdf --stage seed`
- Rebuild synthetic decks: `python sample_data/generate_samples.py`
- Windows venv python: `.venv\Scripts\python.exe`
- Deploy: push to `main` on GitHub (`hallmartin-code/DataRoomAnalyzer`). Railway project `cozy-benevolence`,
  service `DataRoomAnalyzer`, builds from the `Dockerfile` with Root Directory `ten_data_room_assessment`.
  Manual deploy: `railway up --ci --service DataRoomAnalyzer`. Secrets (`ANTHROPIC_API_KEY`, `RESEND_API_KEY`) are set only in Railway
  Variables. Keep dependency majors capped in `requirements.txt`: an unpinned build pulled PyMuPDF 2.x.

## Architecture invariants (do not break)
- **All arithmetic is in `src/scoring_engine.py`.** The AI returns evidence statuses and narrative only, never
  scores. Do not add numeric fields to `AIAssessmentResponse`.
- **Evidence rules are enforced in Python** (`validators.enforce_evidence_rules`, `reconcile_inventory`):
  - Verified Coverage needs an uploaded supporting document.
  - Out-of-scope requirements become Not Applicable.
  - Omitted requirements become Not Evidenced.

  Keep these rules even if the prompt also states them.
- **`app.py` is presentation only.** Workflow logic lives in `src/pipeline.py`, which the UI, CLI and tests
  all share.
- **The framework is configuration.** Requirements, weights, multipliers, bands and benchmarks live in
  `config/*.json`. `Framework.validate()` runs at load. Each requirement has `categories`, `stages`,
  `critical_stages` and optional `critical_categories`. Each investment category × stage must have at least
  one requirement in all seven assessment categories.
- **Never drop content silently.** An extractor that skips anything (rows past a cap, images past the budget,
  unreadable entries) records it in `ExtractedDocument.omissions`. `build_corpus` records text and image
  budget cuts in `DocumentCorpus.omissions`. `pipeline.reading_gaps()` merges both with unreadable files into
  `FundraisingAssessment.reading_gaps`, which the report, UI and email all show. New readers must follow this.
- **Readiness gate:** `scoring_engine.apply_blocker_gate` handles open critical items (critical gaps plus
  confirmed adverse findings). It caps the score (`blocker_gate.score_cap`) and replaces the band label. Never
  show a band label next to an open blocker.
- **The report is exactly one page.** `report_generator.generate_report` renders at increasing `COMPACTION`
  levels (shorter narrative, never smaller fonts) and verifies the page count with PyMuPDF. Soft levels drop
  only whole sentences (`whole_sentences`). Only the last two `"hard"` levels cut words with "…". Red-flag
  details and snapshot values are shortened last. The AI is asked for complete sentences within character
  limits (`WRITING_RULES`, `SNAPSHOT_RULES` in `assessment_prompt.py`). If you add
  content, re-run `tests/test_report_generation.py::test_long_content_still_fits_one_page` and visually
  inspect a render.
- **Untrusted input:**
  - Document text is wrapped in `<documents>` and labeled untrusted.
  - AI strings pass through `sanitize_model`.
  - Every string placed in a ReportLab `Paragraph` must go through `escape()` (`_p` helper).
  - Never log document content or keys.
  - ZIP uploads (`document_extractor.expand_archive`) are read in memory and never written to disk.
    Entry names are flattened to base names, and each entry is read with a hard byte cap (per-file limit,
    plus a shared `MAX_ARCHIVE_TOTAL_MB` budget). Nested and encrypted entries are skipped. Keep these
    guards.

## AI integration (`src/ai_analyzer.py`)
- The model comes from `ANTHROPIC_MODEL` (default `claude-opus-5-5`). Effort is set with
  `output_config.effort`; there are no `temperature` or `budget_tokens` parameters.
- Requests stream (`.stream(...).get_final_message()`).
- Structured outputs use `output_config.format` with `strict_json_schema()`. If the API returns 400, the
  analyzer switches to prompt-enforced JSON. Server-side refusal fallback (`fallbacks="default"`, beta
  `server-side-fallback-2026-07-01`) is disabled the same way.
- Malformed output (bad JSON, a schema error, or `stop_reason == "max_tokens"`) gets a bounded retry
  (`AI_VALIDATION_MAX_ATTEMPTS`) with the validator errors fed back. Network-level retries are left to the
  SDK (`max_retries`).
- The document corpus is the shared, cached prefix (`cache_control` on its last block) for both calls.
- `DemoAnalyzer` must keep the same interface as `ClaudeAnalyzer`. Demo output is always labeled (banner and
  `metadata.demo_mode`).
- `strict_json_schema` must not delete *properties* named `title`. Only schema annotations are stripped.

## Email (`src/notifier.py`)
- `pipeline.complete()` emails each result through Resend (`notify=True` by default) and stores the
  `EmailResult` on `CompletedAssessment.email`.
- `send_assessment_email` must never raise or leak `RESEND_API_KEY`. It skips sending when there is no key
  or recipient, and for demo runs unless `EMAIL_DEMO_RUNS=true`.
- Every AI string in the HTML goes through `_e()`, and every `<td>` sets `font-family` explicitly.
- The idempotency key is derived from `generated_at`, company and score. Keep it stable, or retries will
  send duplicates.

## UI (`app.py`, `assets/ui.css`, `.streamlit/config.toml`)
- **Look:** dark navy theme with TEN accents, Sora for headings and Inter for body text, both loaded from
  Google Fonts through `config.toml`.
- **Cards:** each step lives in `st.container(key="card-…")`; CSS styles every `[class*="st-key-card"]`.
- **Selectors:** the CSS targets Streamlit `data-testid`s (`stFileUploaderDropzone`, `stBaseButton-primary`,
  …). Re-check them after a Streamlit upgrade.
- **CSS caching:** `_ui_assets()` is `st.cache_resource`. After editing `ui.css`, restart the server.
- **Public assets:** these live in `static/`, served at `/app/static/…` because
  `server.enableStaticServing = true`. The favicon is `static/favicon.png`, passed to
  `st.set_page_config(page_icon=...)`. `favicon.ico` (16/32/48 px) is generated from it.
- **Logo:** the brand lockup uses the real logo on a white plate. Never replace it with a drawn SVG mark.
- **Raw HTML:** dynamic text that goes into raw HTML (`_html`, `_section`) must pass through `html.escape`.

## Conventions
- Pydantic v2 models live in `src/models.py`. The JSON export is `FundraisingAssessment.model_dump(mode="json")`.
- Output files are named `TEN_DataRoom_Assessment_<sanitized name>_<YYYY-MM-DD>.pdf|json`
  (`utils.output_paths`).
- Import PyMuPDF as `import pymupdf as fitz`; the bare `fitz` name is deprecated.
- Brand palette constants are at the top of `report_generator.py`. Accents (Coral/Teal/Amber) stay sparing,
  and text on CTA Yellow is black.
