"""TEN Capital — Dataroom Analyzer (Streamlit UI for the fundraising-first data room assessment).

Run with:  streamlit run app.py
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html

import pandas as pd
import streamlit as st

from config.settings import PROJECT_ROOT, get_settings
from src.document_extractor import UploadedFile
from src.models import COMPANY_FIELDS, EVIDENCE_STATUS_LABELS, FundraisingStage, InvestmentCategory
from src.pipeline import apply_corrections, complete, load_framework, notify_result, prepare
from src.report_generator import assessment_json, render_preview_png
from src.scoring_engine import display_score
from src.utils import output_basename
from src.validators import AssessmentError

settings = get_settings()
# Public assets live in static/ (served at /app/static/... via server.enableStaticServing).
FAVICON = PROJECT_ROOT / "static" / "favicon.png"
APP_TITLE = "Dataroom Analyzer"

st.set_page_config(
    page_title=f"{APP_TITLE} | TEN Capital",
    page_icon=str(FAVICON) if FAVICON.exists() else None,
    layout="centered",
    initial_sidebar_state="collapsed",
)


@st.cache_resource
def _ui_assets() -> tuple[str, str | None]:
    css = (PROJECT_ROOT / "assets" / "ui.css").read_text(encoding="utf-8")
    logo = base64.b64encode(settings.logo_path.read_bytes()).decode() if settings.logo_path.exists() else None
    return css, logo


CSS, LOGO_B64 = _ui_assets()
st.markdown(f"<style>{CSS}</style>", unsafe_allow_html=True)


def _html(markup: str) -> None:
    st.markdown(markup, unsafe_allow_html=True)


def _brand() -> None:
    # The official logo only. If the file is missing, show the name in text; never draw a substitute mark.
    plate = (f'<span class="ten-brand-plate"><img src="data:image/png;base64,{LOGO_B64}" alt="TEN Capital Network"></span>'
             if LOGO_B64 else '<span class="ten-h2">TEN Capital Network</span>')
    _html(f'<div class="ten-brand">{plate}<span class="ten-brand-text">{APP_TITLE}</span></div>')


def _title_html() -> str:
    return '<div class="ten-h1" style="margin-top:14px;">Dataroom <span class="to">Analyzer</span></div>'


def _section(eyebrow: str, title: str, subtitle: str | None = None) -> None:
    _html(f'<div class="ten-eyebrow">{html.escape(eyebrow)}</div><div class="ten-h2">{html.escape(title)}</div>'
          + (f'<p class="ten-lede">{html.escape(subtitle)}</p>' if subtitle else ""))


def _footer() -> None:
    _html('<div class="ten-footer">Powered by TEN Capital Network</div>')


def _require_access() -> None:
    """Shared-password gate for hosted deployments.

    When hosted with a live API key and no APP_PASSWORD, the app refuses to run.
    Otherwise anyone who has the public URL could spend the API credit.
    """
    if not settings.app_password:
        if settings.hosted and not settings.demo_mode:
            _brand()
            with st.container(key="card-setup"):
                _html('<div class="ten-eyebrow">Setup required</div>' + _title_html()
                      + '<p class="ten-lede">The analyzer is locked because this deployment has an Anthropic API '
                        "key but no access password. Without one, anyone with the link could run analyses on "
                        "your API credit.</p>")
                st.markdown(
                    "**To unlock it:** in Railway, open this service → **Variables** → **New Variable**, "
                    "add `APP_PASSWORD` with a password of your choice, and save. The app restarts in about a "
                    "minute and shows a sign-in box; after signing in you get the upload page."
                )
            _footer()
            st.stop()
        return
    if st.session_state.get("_authenticated"):
        return
    _brand()
    with st.container(key="card-login"):
        _html('<div class="ten-eyebrow">Restricted access</div>' + _title_html()
              + '<p class="ten-lede">Enter the shared password to use the analyzer.</p>')
        with st.form("login", border=False):
            supplied = st.text_input("Password", type="password")
            if st.form_submit_button("Sign in", type="primary", width="stretch"):
                if hmac.compare_digest(supplied.encode(), settings.app_password.encode()):
                    st.session_state["_authenticated"] = True
                    st.rerun()
                st.error("Incorrect password.")
    _footer()
    st.stop()


_require_access()


@st.cache_resource
def get_framework():
    return load_framework(settings)


framework = get_framework()
CATEGORY_OPTIONS = {c.value: framework.investment_categories[c.value] for c in InvestmentCategory}
STAGE_OPTIONS = {"seed": framework.stages["seed"], "series_a": framework.stages["series_a"]}
LEVEL_ICON = {"strong": "🟦", "moderate": "🟧", "weak": "🟥", "not_assessed": "⬜"}


def _reset(*keys: str) -> None:
    for key in keys:
        st.session_state.pop(key, None)


def _signature(deck, supporting) -> str:
    digest = hashlib.sha256()
    for f in [deck, *supporting]:
        if f is not None:
            digest.update(f.name.encode())
            digest.update(str(f.size).encode())
    return digest.hexdigest()


def _steps(current: int) -> None:
    names = ["Upload", "Review", "Results", "Export"]
    pills = "".join(
        f'<span class="ten-step {"active" if i == current else "done" if i < current else ""}">{i} · {n}</span>'
        for i, n in enumerate(names, start=1)
    )
    _html(f'<div class="ten-steps">{pills}</div>')


# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------
current_step = 3 if st.session_state.get("result") else 2 if st.session_state.get("prepared") else 1
top_left, top_right = st.columns([3, 1], vertical_alignment="center")
with top_left:
    _brand()
with top_right:
    if current_step > 1 and st.button("New assessment", width="stretch"):
        _reset("prepared", "signature", "result")
        st.rerun()

# ---------------------------------------------------------------------------
# 1. Upload card
# ---------------------------------------------------------------------------
with st.container(key="card-upload"):
    _steps(current_step)
    badge = ('<span class="ten-badge demo">Demo mode · heuristics, not AI</span>' if settings.demo_mode
             else f'<span class="ten-badge">Claude · {html.escape(settings.model)}</span>')
    _html(
        f'<div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;">'
        f'<div class="ten-eyebrow" style="margin:0;">TEN Capital · Fundraising readiness</div>{badge}</div>'
        + _title_html()
        + '<p class="ten-lede">Upload a pitch deck and your data room documents. Claude reviews the evidence, '
        "TEN's framework scores it, and you get a one-page investor readiness report.</p>"
    )
    if settings.demo_mode:
        st.warning(
            "**Demonstration mode.** No `ANTHROPIC_API_KEY` is configured (or `DEMO_MODE=true`), so results "
            "come from keyword heuristics, not AI analysis. Do not share demo reports with clients.",
            icon="⚠️",
        )

    deck_file = st.file_uploader("Pitch deck · required", type=["pdf", "pptx", "ppt"], key="deck")
    supporting_files = st.file_uploader(
        "Data room documents · optional, multiple files", type=["pdf", "pptx", "ppt"],
        accept_multiple_files=True, key="supporting",
        help=f"Up to {settings.max_supporting_documents} files: financial model, cap table, term sheet, "
             "IP filings, customer contracts and similar diligence materials.",
    ) or []

    with st.expander("Options: company name, category and stage"):
        name_override = st.text_input("Company name override")
        col_b, col_c = st.columns(2)
        with col_b:
            category_choice = st.selectbox(
                "Investment category", ["auto"] + list(CATEGORY_OPTIONS),
                format_func=lambda v: "Auto-detect" if v == "auto" else CATEGORY_OPTIONS[v],
            )
        with col_c:
            stage_choice = st.selectbox(
                "Fundraising stage", ["auto"] + list(STAGE_OPTIONS),
                format_func=lambda v: "Auto-detect" if v == "auto" else STAGE_OPTIONS[v],
            )

    signature = _signature(deck_file, supporting_files)
    if st.session_state.get("signature") not in (None, signature):
        _reset("prepared", "result")  # uploads changed: previous analysis no longer applies

    extracted = False
    if st.button("Analyze materials", type="primary", disabled=deck_file is None, width="stretch"):
        _reset("prepared", "result")
        with st.status("Extracting documents and company information…", expanded=True) as status:
            try:
                st.write(f"Reading {1 + len(supporting_files)} document(s)…")
                prepared = prepare(
                    UploadedFile(deck_file.name, deck_file.getvalue()),
                    [UploadedFile(f.name, f.getvalue()) for f in supporting_files],
                    settings,
                    framework,
                )
                st.session_state["prepared"] = prepared
                st.session_state["signature"] = signature
                status.update(label="Extraction complete", state="complete", expanded=False)
                extracted = True
            except AssessmentError as exc:
                status.update(label="Extraction failed", state="error")
                st.error(str(exc))
            except Exception:  # noqa: BLE001 - never surface stack traces or document content
                status.update(label="Extraction failed", state="error")
                st.error("An unexpected error occurred while reading the documents. Check the files and try again.")

    email_note = (
        f" A copy of every completed assessment is emailed to <code>{html.escape(', '.join(settings.email_to))}</code>."
        if settings.email_configured else ""
    )
    storage_note = ("Uploads are stored on the server because <code>STORE_UPLOADS</code> is enabled."
                    if settings.store_uploads else "Uploads are processed in memory and are not stored.")
    _html(
        '<div class="ten-disclosure">Document content is sent to Anthropic\'s Claude for analysis. '
        f"{storage_note} Maximum file size: {settings.max_file_size_mb}&nbsp;MB.{email_note} "
        "The readiness score assesses submitted evidence. It is not a prediction of investment success, "
        "independent verification, or investment advice.</div>"
    )
    if extracted:
        st.rerun()  # outside the try block: refresh the step indicator

prepared = st.session_state.get("prepared")


# ---------------------------------------------------------------------------
# 2. Analysis panel
# ---------------------------------------------------------------------------
if prepared:
    with st.container(key="card-review"):
        _section("Step 2", "Review extracted information",
                 "Check what Claude found and correct anything before the assessment runs.")
        extraction = prepared.extraction
        issues = extraction.errors + extraction.warnings + [n for n in prepared.notices if n not in extraction.warnings]
        if extraction.errors:
            st.error("Some supporting documents could not be processed:\n\n" + "\n".join(f"- {e}" for e in extraction.errors))
        if issues:
            with st.expander(f"Document extraction notes ({len(issues)})", expanded=bool(extraction.errors)):
                for item in issues:
                    st.write(f"- {item}")

        profile = prepared.profile
        st.caption(
            f"Documents processed: {len(extraction.documents)} "
            f"({len(extraction.supporting)} supporting). Review and correct the fields below before generating the report."
        )

        with st.form("profile_form", border=False):
            c1, c2 = st.columns(2)
            detected_cat = profile.investment_category.value
            default_cat = category_choice if category_choice != "auto" else detected_cat
            with c1:
                category_value = st.selectbox(
                    "Investment category", list(CATEGORY_OPTIONS), index=list(CATEGORY_OPTIONS).index(default_cat),
                    format_func=lambda v: CATEGORY_OPTIONS[v],
                    help=f"Detected: {CATEGORY_OPTIONS[detected_cat]} ({profile.category_confidence.value} confidence). "
                         f"{profile.category_rationale}",
                )
                st.caption(f"Detected **{CATEGORY_OPTIONS[detected_cat]}** · {profile.category_confidence.value} confidence")
            with c2:
                detected_stage = profile.fundraising_stage.value
                if stage_choice != "auto":
                    stage_index = list(STAGE_OPTIONS).index(stage_choice)
                elif not prepared.stage_needs_confirmation:
                    stage_index = list(STAGE_OPTIONS).index(detected_stage)
                else:
                    stage_index = None
                stage_value = st.selectbox(
                    "Fundraising stage", list(STAGE_OPTIONS), index=stage_index,
                    format_func=lambda v: STAGE_OPTIONS[v], placeholder="Select the stage",
                    help=profile.stage_rationale,
                )
                if prepared.stage_needs_confirmation and stage_choice == "auto":
                    st.warning("The stage could not be determined confidently. Please select it.", icon="❓")
                else:
                    st.caption(f"Detected **{STAGE_OPTIONS.get(detected_stage, 'Unknown')}** · {profile.stage_confidence.value} confidence")

            st.markdown("**Company information** — blank fields are reported as *Not disclosed*.")
            values: dict[str, str] = {}
            long_fields = {"company_description", "key_traction_milestones", "founders_and_management", "use_of_proceeds",
                           "primary_product_or_technology", "target_market", "intellectual_property_status", "regulatory_status"}
            field_cols = st.columns(2)
            editable = [k for k in COMPANY_FIELDS if k not in ("investment_category", "fundraising_stage")]
            for index, key in enumerate(editable):
                extracted = getattr(profile.company_information, key)
                default = name_override if key == "company_name" and name_override else (extracted.value or "")
                source = (
                    f"Source: {extracted.source_document}, p./slide {extracted.source_page_or_slide} · "
                    f"{extracted.confidence.value} confidence" if extracted.source_document else "Not found in the materials"
                )
                with field_cols[index % 2]:
                    widget = st.text_area if key in long_fields else st.text_input
                    values[key] = widget(COMPANY_FIELDS[key], value=default, help=source, key=f"field_{key}")

            submitted = st.form_submit_button("Generate assessment", type="primary", width="stretch")

        generated = False
        if submitted:
            if stage_value is None:
                st.error("Select a fundraising stage before generating the assessment.")
            else:
                corrected, cat_over, stage_over = apply_corrections(
                    profile, values, InvestmentCategory(category_value), FundraisingStage(stage_value)
                )
                with st.status("Generating assessment…", expanded=True) as status:
                    try:
                        st.write("Evaluating fundraising requirements" + (" (demo heuristics)…" if settings.demo_mode else " with AI…"))
                        result = complete(
                            prepared, corrected, settings, framework,
                            category_overridden=cat_over, stage_overridden=stage_over,
                        )
                        st.write("Validated response, calculated score and rendered the one-page report.")
                        if result.email is not None and result.email.status != "skipped":
                            st.write(result.email.message)
                        st.session_state["result"] = result
                        status.update(label="Assessment complete", state="complete", expanded=False)
                        generated = True
                    except AssessmentError as exc:
                        status.update(label="Assessment failed", state="error")
                        st.error(str(exc))
                    except Exception:  # noqa: BLE001
                        status.update(label="Assessment failed", state="error")
                        st.error("An unexpected error occurred while generating the assessment. Please try again.")

    if generated:
        st.rerun()  # refresh the step indicator

# ---------------------------------------------------------------------------
# 3. Results dashboard
# ---------------------------------------------------------------------------
result = st.session_state.get("result")
if prepared and result:
    a = result.assessment
    with st.container(key="card-results"):
        _section("Step 3 · Results", a.company_information.company_name.value or "Company")
        if a.metadata.demo_mode:
            st.warning("Demonstration-mode results (keyword heuristics). Not for client use.", icon="⚠️")
        if a.assessment_scope.scope_type == "preliminary_pitch_deck":
            st.info("Preliminary pitch-deck-based assessment: no supporting data room documents were provided.")

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Readiness score", f"{display_score(a.overall_score)} / 100")
        m2.markdown(f'<div class="ten-muted">Classification</div><span class="ten-chip">{html.escape(a.readiness_classification)}</span>', unsafe_allow_html=True)
        m3.metric("Requirements covered", f"{a.coverage_summary.requirements_covered} / {a.coverage_summary.requirements_evaluated}")
        m4.metric("Critical gaps", len(a.critical_gaps))
        st.caption(a.score_disclaimer)

        if a.critical_gaps:
            st.error("**Critical gaps (flagged independently of the score):** " + ", ".join(
                f"{g.requirement_name} ({EVIDENCE_STATUS_LABELS[g.evidence_status]})" for g in a.critical_gaps
            ))

        left, right = st.columns([3, 2])
        with left:
            st.subheader("Category scores")
            for cat in a.assessment_categories:
                label = f"{LEVEL_ICON[cat.performance_level]} **{cat.name}** — {cat.score:.1f} / {cat.weight:.0f}"
                st.markdown(label)
                st.progress(min(1.0, cat.percentage / 100))
                if cat.summary:
                    st.caption(cat.summary)
        with right:
            st.subheader("Data room coverage")
            c = a.coverage_summary
            coverage_rows = [
                ("Documents submitted", f"{c.documents_uploaded} ({c.supporting_documents_uploaded} supporting)"),
                ("Recommended range", f"{c.recommended_document_range[0]}–{c.recommended_document_range[1]}"),
                ("Requirements evaluated", c.requirements_evaluated),
                ("Verified coverage", c.requirements_verified),
                ("Disclosed", c.requirements_disclosed),
                ("Partial", c.requirements_partial),
                ("Referenced only", c.requirements_referenced),
                ("Not evidenced", c.requirements_not_evidenced),
                ("Not applicable", c.requirements_not_applicable),
                ("Additional documents recommended", f"~{c.additional_documents_recommended}"),
            ]
            # Key-value list rather than a grid: long values wrap instead of being cut off in the narrow column.
            _html('<table class="ten-kv">' + "".join(
                f"<tr><td>{html.escape(k)}</td><td>{html.escape(str(v))}</td></tr>" for k, v in coverage_rows
            ) + "</table>")
            st.caption(c.largest_mismatch)

        s_col, r_col = st.columns(2)
        with s_col:
            st.subheader("Investor strengths")
            for item in a.investor_strengths or []:
                st.markdown(f"**{item.title}** — {item.detail}")
            if not a.investor_strengths:
                st.caption("None identified from the submitted materials.")
        with r_col:
            st.subheader("Investor red flags")
            for item in a.investor_red_flags or []:
                kind = "Confirmed finding" if item.finding_type.value == "confirmed_adverse_finding" else "Information gap"
                st.markdown(f"**{item.title}** _({kind})_ — {item.detail}")
            if not a.investor_red_flags:
                st.caption("None identified from the submitted materials.")

        st.subheader("Priority completion checklist")
        st.dataframe(pd.DataFrame([
            {"#": i + 1, "Priority": r.priority.value.title(), "Material to prepare": r.material,
             "Why investors need it": r.investor_rationale, "Expected impact": r.expected_impact}
            for i, r in enumerate(a.priority_recommendations)
        ]), hide_index=True, width="stretch")

        st.subheader("Executive assessment")
        st.write(a.executive_assessment)

        with st.expander("Requirement-level evidence"):
            status_filter = st.multiselect(
                "Filter by evidence status", list(EVIDENCE_STATUS_LABELS.values()),
                default=[v for v in EVIDENCE_STATUS_LABELS.values() if v != "Not Applicable"],
            )
            rows = [
                {"Category": framework.assessment_categories.get(r.assessment_category, r.assessment_category),
                 "Requirement": r.requirement_name, "Status": EVIDENCE_STATUS_LABELS[r.evidence_status],
                 "Evidence": r.evidence_summary, "Source": r.source_document or "",
                 "Page/slide": r.source_page_or_slide or "", "Confidence": r.confidence.value,
                 "Recommended action": r.recommended_action or ""}
                for r in a.requirement_assessments
            ]
            st.dataframe(pd.DataFrame([r for r in rows if r["Status"] in status_filter]), hide_index=True, width="stretch")

        with st.expander("Evidence references and document inventory"):
            if a.evidence_references:
                st.dataframe(pd.DataFrame([r.model_dump() for r in a.evidence_references]), hide_index=True, width="stretch")
            st.dataframe(pd.DataFrame([d.model_dump() for d in a.document_inventory]), hide_index=True, width="stretch")
            if a.analysis_limitations:
                st.markdown("**Analysis limitations**")
                for item in a.analysis_limitations:
                    st.write(f"- {item}")

    with st.container(key="card-export"):
        _section("Step 4", "Export", "Download the one-page report and the structured data.")
        # -----------------------------------------------------------------------
        # 4. Export panel
        # -----------------------------------------------------------------------
        base = output_basename(a.company_information.company_name.value)
        e1, e2 = st.columns(2)
        e1.download_button("Download one-page PDF", result.report.pdf_bytes, file_name=f"{base}.pdf",
                           mime="application/pdf", type="primary", width="stretch")
        e2.download_button("Download structured JSON", assessment_json(a), file_name=f"{base}.json",
                           mime="application/json", width="stretch")
        if result.pdf_path:
            st.caption(f"Also saved to `{result.pdf_path.parent}`.")
        email = result.email
        if email is not None:
            if email.status == "sent":
                st.success(email.message, icon="✉️")
            elif email.status == "failed":
                st.warning(email.message, icon="✉️")
                # Same idempotency key as the first attempt, so a retry can never send twice.
                if st.button("Retry email"):
                    result.email = notify_result(result, settings, framework)
                    st.rerun()
            else:
                st.caption(email.message)
        st.image(render_preview_png(result.report.pdf_bytes), caption="Report preview", width="stretch")

_footer()
