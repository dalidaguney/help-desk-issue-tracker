import httpx
import pytest

import app as app_module
import triage
from database import get_db
from models import User
from tests.test_api import login_user, register_user
from triage import TriageResult, classify_ticket

GOOD_ANSWER = {
    "category": "account_access",
    "suggested_priority": "medium",
    "summary": "User cannot log in after a password reset.",
}


class FakeResponse:
    """Stands in for httpx.Response so tests never call a real LLM."""

    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://example.com")
            raise httpx.HTTPStatusError(
                "error",
                request=request,
                response=httpx.Response(self.status_code, request=request),
            )

    def json(self):
        return self._payload


def openai_payload(answer):
    import json

    return {"choices": [{"message": {"content": json.dumps(answer)}}]}


@pytest.fixture()
def openai_env(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setattr(triage.time, "sleep", lambda seconds: None)


def test_triage_is_off_without_configuration(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert classify_ticket("Printer", "The printer is offline.") is None


def test_openai_answer_is_parsed(openai_env, monkeypatch):
    monkeypatch.setattr(
        triage.httpx,
        "post",
        lambda *args, **kwargs: FakeResponse(openai_payload(GOOD_ANSWER)),
    )
    result = classify_ticket("Cannot log in", "Password reset did not work.")
    assert result == TriageResult(**GOOD_ANSWER)


def test_anthropic_tool_answer_is_parsed(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    payload = {"content": [{"type": "tool_use", "input": GOOD_ANSWER}]}
    monkeypatch.setattr(
        triage.httpx,
        "post",
        lambda *args, **kwargs: FakeResponse(payload),
    )
    result = classify_ticket("Cannot log in", "Password reset did not work.")
    assert result.category == "account_access"


def test_invalid_answer_is_retried_then_rejected(openai_env, monkeypatch):
    calls = []
    bad_answer = {**GOOD_ANSWER, "category": "urgent_magic"}

    def fake_post(*args, **kwargs):
        calls.append(1)
        return FakeResponse(openai_payload(bad_answer))

    monkeypatch.setattr(triage.httpx, "post", fake_post)
    assert classify_ticket("Cannot log in", "Password reset failed.") is None
    assert len(calls) == triage.MAX_ATTEMPTS


def test_http_error_recovers_on_retry(openai_env, monkeypatch):
    responses = [
        FakeResponse({}, status_code=500),
        FakeResponse(openai_payload(GOOD_ANSWER)),
    ]
    monkeypatch.setattr(
        triage.httpx,
        "post",
        lambda *args, **kwargs: responses.pop(0),
    )
    result = classify_ticket("Cannot log in", "Password reset failed.")
    assert result.suggested_priority == "medium"


def test_new_ticket_gets_ai_fields(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "classify_ticket",
        lambda title, description: TriageResult(**GOOD_ANSWER),
    )
    register_user(client, "triage_user")
    headers = login_user(client, "triage_user")

    response = client.post(
        "/tickets",
        headers=headers,
        json={
            "title": "Cannot log in",
            "description": "My password reset link does not work.",
            "priority": "low",
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["ai_category"] == "account_access"
    assert body["ai_priority"] == "medium"
    # The user's own priority is kept; AI only suggests.
    assert body["priority"] == "low"


def test_ticket_is_saved_when_triage_fails(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "classify_ticket",
        lambda title, description: None,
    )
    register_user(client, "no_ai_user")
    headers = login_user(client, "no_ai_user")

    response = client.post(
        "/tickets",
        headers=headers,
        json={"title": "Printer", "description": "The printer is offline."},
    )

    assert response.status_code == 201
    assert response.json()["ai_category"] is None


def test_only_admins_can_retriage(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "classify_ticket",
        lambda title, description: TriageResult(**GOOD_ANSWER),
    )
    register_user(client, "employee")
    employee_headers = login_user(client, "employee")
    register_user(client, "boss")

    # Promote "boss" to admin directly in the test database.
    database = next(app_module.app.dependency_overrides[get_db]())
    database.query(User).filter(User.username == "boss").update({"role": "admin"})
    database.commit()
    admin_headers = login_user(client, "boss")

    ticket = client.post(
        "/tickets",
        headers=employee_headers,
        json={"title": "Invoice", "description": "I was charged twice."},
    ).json()

    denied = client.post(f"/tickets/{ticket['id']}/triage", headers=employee_headers)
    assert denied.status_code == 403

    allowed = client.post(f"/tickets/{ticket['id']}/triage", headers=admin_headers)
    assert allowed.status_code == 200
    assert allowed.json()["ai_summary"] == GOOD_ANSWER["summary"]
