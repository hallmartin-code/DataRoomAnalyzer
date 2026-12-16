"""Email notifications through Resend. HTTP is always mocked; no network access or key is needed."""
from __future__ import annotations

import base64
import json
from dataclasses import replace

import pytest
import requests

from src import notifier
from src.document_extractor import UploadedFile
from src.models import AIAssessmentResponse, CompanyProfileResponse
from src.pipeline import complete, prepare
from src.scoring_engine import assemble_assessment
from tests.conftest import make_assessment_json, make_profile_json

FAKE_KEY = "re_test_not_a_real_key"


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {"id": "email_123"}
        self.headers = headers or {}

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


@pytest.fixture
def email_settings(settings):
    return replace(settings, resend_api_key=FAKE_KEY, email_to=("Info@tencapital.group",),
                   email_from="TEN <assessments@tencapital.group>")


def _assessment(framework, name="Acme Bio", demo=False):
    profile = CompanyProfileResponse.model_validate_json(make_profile_json(name=name))
    ai = AIAssessmentResponse.model_validate_json(make_assessment_json(framework))
    return assemble_assessment(profile, ai, [], framework, model="claude-opus-5-5", demo_mode=demo)


def _send(a, s, session, **kw):
    return notifier.send_assessment_email(a, b"%PDF-1.7 fake", '{"k": 1}', "TEN_DataRoom_Assessment_Acme_Bio_2026-12-16",
                                          s, session=session, sleep=lambda _s: None, **kw)


def test_sends_to_info_with_pdf_and_json(framework, email_settings):
    a = _assessment(framework)
    session = FakeSession([FakeResponse(200, {"id": "abc"})])
    result = _send(a, email_settings, session)

    assert result.ok and result.email_id == "abc"
    assert "Info@tencapital.group" in result.message
    call = session.calls[0]
    assert call["url"] == "https://api.resend.com/emails"
    assert call["headers"]["Authorization"] == f"Bearer {FAKE_KEY}"
    assert call["headers"]["Idempotency-Key"].startswith("ten-assessment-")
    body = call["json"]
    assert body["to"] == ["Info@tencapital.group"]
    assert body["from"] == "TEN <assessments@tencapital.group>"
    assert "Acme Bio" in body["subject"] and "/100" in body["subject"]
    names = [att["filename"] for att in body["attachments"]]
    assert names == ["TEN_DataRoom_Assessment_Acme_Bio_2026-12-16.pdf", "TEN_DataRoom_Assessment_Acme_Bio_2026-12-16.json"]
    assert base64.b64decode(body["attachments"][0]["content"]) == b"%PDF-1.7 fake"
    assert "PDF report and the structured JSON" in body["html"]
    json.dumps(body)  # payload must be JSON-serialisable


def test_json_attachment_can_be_disabled(framework, email_settings):
    session = FakeSession([FakeResponse()])
    _send(_assessment(framework), replace(email_settings, email_attach_json=False), session)
    assert [a["filename"][-4:] for a in session.calls[0]["json"]["attachments"]] == [".pdf"]


@pytest.mark.parametrize("changes, demo, reason", [
    ({"resend_api_key": ""}, False, "RESEND_API_KEY"),
    ({"email_enabled": False}, False, "turned off"),
    ({"email_to": ()}, False, "no recipients"),
    ({}, True, "demonstration"),
])
def test_skips_without_calling_api(framework, email_settings, changes, demo, reason):
    session = FakeSession([])
    result = _send(_assessment(framework, demo=demo), replace(email_settings, **changes), session)
    assert result.status == "skipped" and reason in result.message
    assert session.calls == []


def test_demo_runs_sent_when_enabled_and_labeled(framework, email_settings):
    session = FakeSession([FakeResponse()])
    result = _send(_assessment(framework, demo=True), replace(email_settings, email_demo_runs=True), session)
    assert result.ok
    body = session.calls[0]["json"]
    assert body["subject"].startswith("[DEMO] ")
    assert "DEMONSTRATION MODE" in body["html"]


def test_retries_rate_limit_and_server_errors(framework, email_settings):
    session = FakeSession([FakeResponse(429, {"message": "slow down"}, {"retry-after": "1"}),
                           FakeResponse(503, ValueError("not json")),
                           FakeResponse(200)])
    result = _send(_assessment(framework), email_settings, session)
    assert result.ok and len(session.calls) == 3
    keys = {c["headers"]["Idempotency-Key"] for c in session.calls}
    assert len(keys) == 1  # every retry reuses the key, so Resend cannot send twice


def test_client_error_not_retried_and_key_never_leaked(framework, email_settings):
    session = FakeSession([FakeResponse(403, {"name": "validation_error",
                                              "message": "The tencapital.group domain is not verified."})])
    result = _send(_assessment(framework), email_settings, session)
    assert result.status == "failed" and len(session.calls) == 1
    assert "403" in result.message and "not verified" in result.message
    assert FAKE_KEY not in result.message


def test_network_errors_give_up_after_max_attempts(framework, email_settings):
    session = FakeSession([requests.ConnectionError("boom")] * notifier.MAX_ATTEMPTS)
    result = _send(_assessment(framework), email_settings, session)
    assert result.status == "failed" and "ConnectionError" in result.message
    assert len(session.calls) == notifier.MAX_ATTEMPTS


def test_untrusted_text_is_escaped(framework, email_settings):
    a = _assessment(framework, name='<script>alert(1)</script> & Co')
    session = FakeSession([FakeResponse()])
    _send(a, email_settings, session)
    html = session.calls[0]["json"]["html"]
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_idempotency_key_is_stable_per_assessment(framework):
    a = _assessment(framework)
    assert notifier.idempotency_key(a) == notifier.idempotency_key(a)
    b = a.model_copy(update={"overall_score": a.overall_score + 1})
    assert notifier.idempotency_key(a) != notifier.idempotency_key(b)


def test_pipeline_emails_after_generation(samples, email_settings, framework, monkeypatch):
    sent = {}

    def fake_send(a, pdf, js, base, s, **kw):
        sent.update(company=a.company_information.company_name.value, pdf=pdf[:5], base=base, labels=kw["category_labels"])
        return notifier.EmailResult("sent", "Results emailed to Info@tencapital.group.", "id1")

    monkeypatch.setattr("src.pipeline.send_assessment_email", fake_send)
    deck, _supporting = samples["scenarios"]["seed_biotech"]
    prepared = prepare(UploadedFile(deck.name, deck.read_bytes()), [], email_settings, framework)
    result = complete(prepared, prepared.profile, email_settings, framework)
    assert result.email is not None and result.email.ok
    assert sent["pdf"] == b"%PDF-" and sent["base"].startswith("TEN_DataRoom_Assessment_")
    assert sent["labels"]["life_sciences"] == "Life Sciences"

    # notify=False skips the email entirely
    sent.clear()
    result = complete(prepared, prepared.profile, email_settings, framework, notify=False)
    assert result.email is None and sent == {}
