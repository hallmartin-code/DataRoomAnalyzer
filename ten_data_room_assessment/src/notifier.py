"""Email each completed assessment to TEN Capital through the Resend API.

Rules:
- The Resend key comes from RESEND_API_KEY only. It never appears in logs, messages or exceptions.
- A failed email never fails the assessment. The caller gets an EmailResult to display.
- Every AI-derived string is HTML-escaped before it goes into the message body.
- An idempotency key derived from the assessment stops Streamlit reruns and retries from sending
  duplicates. Resend honours the key for 24 hours.
"""
from __future__ import annotations

import base64
import hashlib
import html
import logging
import time
from dataclasses import dataclass
from typing import Literal

import requests

from config.settings import Settings
from src.models import EVIDENCE_STATUS_LABELS, FundraisingAssessment
from src.scoring_engine import display_score

log = logging.getLogger(__name__)

RESEND_ENDPOINT = "https://api.resend.com/emails"
MAX_ATTEMPTS = 3
# Resend rejects messages over 40 MB after base64 encoding; stay well below.
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024

# TEN palette (see report_generator.py)
_FONT = "Inter,Arial,Helvetica,sans-serif"
_INK, _BODY, _MUTED, _CORAL, _RULE, _GRAY, _CTA = "#000000", "#4B4F58", "#7A7A7A", "#ED5644", "#CBD6E2", "#F7F7F7", "#FFC730"


@dataclass(frozen=True)
class EmailResult:
    status: Literal["sent", "skipped", "failed"]
    message: str
    email_id: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "sent"


# ---------------------------------------------------------------------------
# Message construction
# ---------------------------------------------------------------------------
def _e(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _one_line(value: str | None, limit: int = 120) -> str:
    text = " ".join((value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def idempotency_key(a: FundraisingAssessment) -> str:
    seed = "|".join([
        a.metadata.generated_at,
        a.company_information.company_name.value or "",
        f"{a.overall_score:.4f}",
    ])
    return "ten-assessment-" + hashlib.sha256(seed.encode()).hexdigest()[:40]


def build_subject(a: FundraisingAssessment) -> str:
    company = _one_line(a.company_information.company_name.value or "Unnamed company", 80)
    prefix = "[DEMO] " if a.metadata.demo_mode else ""
    return f"{prefix}Data Room Assessment: {company} — {display_score(a.overall_score)}/100 ({a.readiness_classification})"


def _label(labels: dict[str, str] | None, value: str) -> str:
    return (labels or {}).get(value) or value.replace("_", " ").title()


def build_html(a: FundraisingAssessment, category_labels=None, stage_labels=None, json_attached: bool = True) -> str:
    info = a.company_information
    cov = a.coverage_summary
    score = display_score(a.overall_score)
    rows = [
        ("Investment category", _label(category_labels, a.investment_category.value)),
        ("Fundraising stage", _label(stage_labels, a.fundraising_stage.value)),
        ("Scope", a.assessment_scope.label),
        ("Requirements covered", f"{cov.requirements_covered} / {cov.requirements_evaluated}"),
        ("Documents analyzed", str(cov.documents_uploaded)),
        ("Critical gaps", str(len(a.critical_gaps))),
        ("Open critical items", str(len(a.blocking_items)) + (
            f" (score capped from {display_score(a.uncapped_score)})" if a.uncapped_score is not None else "")),
        ("Not fully analyzed", f"{len(a.reading_gaps)} item(s)" if a.reading_gaps else "Everything uploaded was analyzed"),
        ("Model", a.metadata.model),
        ("Generated", a.metadata.generated_at),
    ]
    facts = "".join(
        f'<tr><td style="font-family:{_FONT};padding:4px 12px 4px 0;color:{_MUTED};">{_e(k)}</td>'
        f'<td style="font-family:{_FONT};padding:4px 0;color:{_INK};">{_e(v)}</td></tr>'
        for k, v in rows
    )
    cats = "".join(
        f'<tr><td style="font-family:{_FONT};padding:4px 8px;border-bottom:1px solid {_RULE};">{_e(c.name)}</td>'
        f'<td style="font-family:{_FONT};padding:4px 8px;border-bottom:1px solid {_RULE};text-align:right;">'
        f'{"n/a" if c.performance_level == "not_assessed" else f"{c.percentage:.0f}%"}</td>'
        f'<td style="font-family:{_FONT};padding:4px 8px;border-bottom:1px solid {_RULE};">{_e(c.performance_level.replace("_", " ").title())}</td></tr>'
        for c in a.assessment_categories
    )
    gaps = "".join(
        f"<li>{_e(g.requirement_name)} <span style=\"color:{_MUTED};\">"
        f"({_e(g.assessment_category)} · {_e(EVIDENCE_STATUS_LABELS.get(g.evidence_status, g.evidence_status))})</span></li>"
        for g in a.critical_gaps
    ) or "<li>None flagged.</li>"
    recs = "".join(
        f"<li><b>{_e(r.material)}</b> <span style=\"color:{_MUTED};\">[{_e(r.priority.value.title())}]</span><br>"
        f"{_e(r.investor_rationale)}</li>"
        for r in a.priority_recommendations[:5]
    ) or "<li>None.</li>"
    strengths = "".join(f"<li><b>{_e(s.title)}</b>: {_e(s.detail)}</li>" for s in a.investor_strengths[:3])
    flags = "".join(f"<li><b>{_e(f.title)}</b>: {_e(f.detail)}</li>" for f in a.investor_red_flags[:3])

    demo_banner = (
        f'<p style="background:{_CTA};color:{_INK};padding:8px 12px;font-weight:700;">'
        "DEMONSTRATION MODE: keyword heuristics, not AI analysis. Not for client use.</p>"
        if a.metadata.demo_mode else ""
    )
    section = lambda title: f'<h3 style="color:{_INK};font-size:15px;margin:22px 0 6px;">{_e(title)}</h3>'  # noqa: E731

    return f"""<!DOCTYPE html>
<html><body style="margin:0;background:{_GRAY};">
<div style="max-width:640px;margin:0 auto;background:#FFFFFF;padding:24px 28px;font-family:{_FONT};font-size:14px;line-height:1.45;color:{_BODY};">
  <div style="color:{_CORAL};font-weight:600;font-size:12px;letter-spacing:.06em;text-transform:uppercase;">TEN Capital · Data Room Assessment</div>
  <h2 style="color:{_INK};margin:6px 0 2px;font-size:22px;">{_e(info.company_name.value or "Unnamed company")}</h2>
  {demo_banner}
  <p style="margin:12px 0;"><span style="font-size:34px;font-weight:800;color:{_CORAL};">{score}</span>
     <span style="color:{_MUTED};">/ 100</span>
     &nbsp;<span style="background:{_CTA};color:{_INK};font-weight:700;padding:2px 10px;border-radius:5px;font-size:12px;">{_e(a.readiness_classification)}</span></p>
  <table style="border-collapse:collapse;font-size:13px;font-family:{_FONT};">{facts}</table>
  {section("Executive assessment")}<p style="margin:0;">{_e(a.executive_assessment)}</p>
  {section("Category scores")}
  <table style="border-collapse:collapse;font-size:13px;width:100%;font-family:{_FONT};">{cats}</table>
  {section("Critical gaps")}<ul style="margin:0;padding-left:20px;">{gaps}</ul>
  {section("Priority recommendations")}<ul style="margin:0;padding-left:20px;">{recs}</ul>
  {(section("Investor strengths") + f'<ul style="margin:0;padding-left:20px;">{strengths}</ul>') if strengths else ""}
  {(section("Investor red flags") + f'<ul style="margin:0;padding-left:20px;">{flags}</ul>') if flags else ""}
  <p style="margin-top:22px;color:{_MUTED};font-size:12px;">Attached: {"the one-page PDF report and the structured JSON" if json_attached else "the one-page PDF report"}.
  {_e(a.score_disclaimer)}</p>
</div></body></html>"""


def build_text(a: FundraisingAssessment) -> str:
    lines = [
        build_subject(a),
        "",
        f"Category: {a.investment_category.value} · Stage: {a.fundraising_stage.value} · {a.assessment_scope.label}",
        f"Requirements covered: {a.coverage_summary.requirements_covered}/{a.coverage_summary.requirements_evaluated}",
        f"Critical gaps: {len(a.critical_gaps)}",
        f"Open critical items: {len(a.blocking_items)}",
        *([f"Not fully analyzed: {g}" for g in a.reading_gaps]),
        "",
        a.executive_assessment,
        "",
        "Critical gaps:",
        *([f"- {g.requirement_name} ({g.assessment_category})" for g in a.critical_gaps] or ["- None flagged."]),
        "",
        "Priority recommendations:",
        *([f"- [{r.priority.value}] {r.material}" for r in a.priority_recommendations[:5]] or ["- None."]),
        "",
        a.score_disclaimer,
    ]
    return "\n".join(lines)


def build_payload(
    a: FundraisingAssessment,
    pdf_bytes: bytes,
    json_text: str | None,
    filename_base: str,
    settings: Settings,
    category_labels: dict[str, str] | None = None,
    stage_labels: dict[str, str] | None = None,
) -> dict:
    attachments = [{"filename": f"{filename_base}.pdf", "content": base64.b64encode(pdf_bytes).decode()}]
    total = len(pdf_bytes)
    if json_text is not None and settings.email_attach_json:
        raw = json_text.encode("utf-8")
        if total + len(raw) <= MAX_ATTACHMENT_BYTES:
            attachments.append({"filename": f"{filename_base}.json", "content": base64.b64encode(raw).decode()})
    json_attached = len(attachments) > 1
    payload = {
        "from": settings.email_from,
        "to": list(settings.email_to),
        "subject": build_subject(a),
        "html": build_html(a, category_labels, stage_labels, json_attached),
        "text": build_text(a),
        "attachments": attachments,
        "tags": [
            {"name": "app", "value": "dataroom_assessment"},
            {"name": "mode", "value": "demo" if a.metadata.demo_mode else "live"},
        ],
    }
    if settings.email_reply_to:
        payload["reply_to"] = settings.email_reply_to
    return payload


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------
def _error_detail(resp: requests.Response) -> str:
    try:
        body = resp.json()
        detail = body.get("message") or body.get("name") or ""
    except ValueError:
        detail = ""
    return _one_line(str(detail), 200)


def send_assessment_email(
    a: FundraisingAssessment,
    pdf_bytes: bytes,
    json_text: str | None,
    filename_base: str,
    settings: Settings,
    *,
    category_labels: dict[str, str] | None = None,
    stage_labels: dict[str, str] | None = None,
    session: requests.Session | None = None,
    sleep=time.sleep,
) -> EmailResult:
    """Send the assessment email. Never raises; returns an EmailResult."""
    if not settings.email_enabled:
        return EmailResult("skipped", "Email notifications are turned off (EMAIL_NOTIFICATIONS=false).")
    if not settings.resend_api_key:
        return EmailResult("skipped", "Email not sent: RESEND_API_KEY is not configured.")
    if not settings.email_to:
        return EmailResult("skipped", "Email not sent: no recipients configured (NOTIFY_EMAIL_TO).")
    if a.metadata.demo_mode and not settings.email_demo_runs:
        return EmailResult("skipped", "Email not sent for a demonstration-mode run (set EMAIL_DEMO_RUNS=true to send).")

    try:
        payload = build_payload(a, pdf_bytes, json_text, filename_base, settings, category_labels, stage_labels)
    except Exception:  # noqa: BLE001 - never fail the assessment over the email
        log.exception("Could not build the assessment email")
        return EmailResult("failed", "Email not sent: the message could not be built.")

    headers = {
        "Authorization": f"Bearer {settings.resend_api_key}",
        "Content-Type": "application/json",
        "Idempotency-Key": idempotency_key(a),
        "User-Agent": "ten-dataroom-assessment",
    }
    http = session or requests.Session()
    recipients = ", ".join(settings.email_to)
    last = "unknown error"
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            resp = http.post(RESEND_ENDPOINT, json=payload, headers=headers, timeout=settings.email_timeout_seconds)
        except requests.RequestException as exc:
            last = f"network error ({type(exc).__name__})"
            log.warning("Resend request failed: %s (attempt %d)", type(exc).__name__, attempt)
        else:
            if 200 <= resp.status_code < 300:
                email_id = None
                try:
                    email_id = resp.json().get("id")
                except ValueError:
                    pass
                log.info("Assessment email sent (id=%s)", email_id)
                return EmailResult("sent", f"Results emailed to {recipients}.", email_id)
            detail = _error_detail(resp)
            last = f"HTTP {resp.status_code}" + (f": {detail}" if detail else "")
            log.warning("Resend returned HTTP %d (attempt %d)", resp.status_code, attempt)
            if resp.status_code != 429 and resp.status_code < 500:
                break  # client error: retrying will not help
            if attempt < MAX_ATTEMPTS:
                retry_after = resp.headers.get("retry-after", "")
                delay = float(retry_after) if retry_after.replace(".", "", 1).isdigit() else 2.0 ** attempt
                sleep(min(delay, 30.0))
                continue
        if attempt < MAX_ATTEMPTS:
            sleep(2.0 ** attempt)
    return EmailResult("failed", f"Email to {recipients} failed: {last}.")
