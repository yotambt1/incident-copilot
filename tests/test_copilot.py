import time

import pytest
from fastapi.testclient import TestClient

from app import analyzer, main
from app.runbooks import RunbookIndex

ALERT = {
    "status": "firing",
    "labels": {"alertname": "HighErrorRate", "job": "checkout", "severity": "warning"},
    "annotations": {"summary": "More than 5% of requests fail"},
    "startsAt": "2026-12-14T10:00:00Z",
    "fingerprint": "abc123",
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    main.INCIDENTS.clear()


def test_runbook_search_finds_right_book():
    idx = RunbookIndex.from_dir("runbooks")
    assert idx.search("HighErrorRate requests fail")[0][0].name == "high-error-rate"
    assert idx.search("KubePodCrashLooping")[0][0].name == "pod-crashloop"
    assert idx.search("NodeDiskSpaceLow")[0][0].name == "disk-space-low"


def test_offline_brief_uses_runbook_steps():
    idx = RunbookIndex.from_dir("runbooks")
    books = [b for b, _ in idx.search("HighErrorRate")]
    brief = analyzer.analyze(ALERT, [], [], books)
    assert brief["engine"] == "offline"
    assert brief["summary"] == "More than 5% of requests fail"
    assert any("roll back" in s.lower() for s in brief["next_steps"])


def test_webhook_creates_and_resolves_incident():
    c = TestClient(main.app)
    r = c.post("/alerts", json={"alerts": [ALERT]})
    assert r.status_code == 202 and len(r.json()["accepted"]) == 1
    inc = c.get("/incidents").json()[0]
    assert inc["alertname"] == "HighErrorRate"
    assert inc["brief"]["next_steps"]
    assert inc["runbooks"][0]["name"] == "high-error-rate"

    # same alert again is deduplicated, not re-paged
    c.post("/alerts", json={"alerts": [ALERT]})
    assert len(c.get("/incidents").json()) == 1
    assert c.get("/incidents").json()[0]["repeats"] == 1

    c.post("/alerts", json={"alerts": [{**ALERT, "status": "resolved"}]})
    assert c.get("/incidents").json()[0]["status"] == "resolved"


def test_token_required_when_configured(monkeypatch):
    monkeypatch.setattr(main, "WEBHOOK_TOKEN", "s3cret")
    c = TestClient(main.app)
    assert c.post("/alerts", json={"alerts": [ALERT]}).status_code == 401
    ok = c.post("/alerts", json={"alerts": [ALERT]}, headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 202


def test_llm_reply_parsing():
    reply = 'Here you go:\n{"summary": "s", "likely_cause": "c", "confidence": "high", "next_steps": ["a"]}'
    assert analyzer._parse_json(reply)["confidence"] == "high"


def test_llm_failure_falls_back(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "invalid")
    monkeypatch.setattr(analyzer, "MODEL", "x")

    class Boom:
        def __init__(self, **_):
            raise RuntimeError("network down")

    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", Boom)
    brief = analyzer.analyze(ALERT, [], [], [])
    assert brief["engine"] == "offline" and "network down" in brief["llm_error"]


def test_board_renders():
    c = TestClient(main.app)
    c.post("/alerts", json={"alerts": [ALERT]})
    time.sleep(0.05)
    assert "HighErrorRate" in c.get("/").text
