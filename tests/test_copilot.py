import time

import pytest
from fastapi.testclient import TestClient

from app import analyzer, main
from app.runbooks import RunbookIndex

ALERT = {
    "status": "firing",
    "labels": {"alertname": "HighErrorRate", "job": "checkout", "namespace": "shop", "severity": "warning"},
    "annotations": {"summary": "More than 5% of requests fail"},
    "startsAt": "2026-12-14T10:00:00Z",
    "fingerprint": "abc123",
}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    main.store.clear()


@pytest.fixture
def client():
    return TestClient(main.app)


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


def test_webhook_lifecycle_with_timeline(client):
    r = client.post("/alerts", json={"alerts": [ALERT]})
    assert r.status_code == 202
    iid = r.json()["accepted"][0]

    client.post("/alerts", json={"alerts": [ALERT]})  # duplicate -> repeat, not a new incident
    client.post("/alerts", json={"alerts": [{**ALERT, "status": "resolved"}]})

    incidents = client.get("/incidents").json()
    assert len(incidents) == 1
    inc = client.get(f"/incidents/{iid}").json()
    assert inc["status"] == "resolved" and inc["repeats"] == 1
    assert inc["runbooks"][0]["name"] == "high-error-rate"
    kinds = [e["kind"] for e in inc["timeline"]]
    assert kinds == ["opened", "analyzed", "repeat", "resolved"]


def test_refiring_after_resolve_opens_new_incident(client):
    client.post("/alerts", json={"alerts": [ALERT]})
    client.post("/alerts", json={"alerts": [{**ALERT, "status": "resolved"}]})
    client.post("/alerts", json={"alerts": [ALERT]})
    assert len(client.get("/incidents").json()) == 2


def test_similar_past_incident_is_surfaced(client):
    first = client.post("/alerts", json={"alerts": [ALERT]}).json()["accepted"][0]
    main.store.update(first, brief={"summary": "errors", "likely_cause": "bad deploy of checkout v2.3"})
    client.post("/alerts", json={"alerts": [{**ALERT, "status": "resolved"}]})

    second = client.post("/alerts", json={"alerts": [ALERT]}).json()["accepted"][0]
    inc = client.get(f"/incidents/{second}").json()
    assert inc["similar"][0]["id"] == first
    assert "bad deploy" in inc["brief"]["next_steps"][0]


def test_unrelated_alert_in_same_namespace_is_not_similar(client):
    client.post("/alerts", json={"alerts": [ALERT]})
    client.post("/alerts", json={"alerts": [{**ALERT, "status": "resolved"}]})
    other = {**ALERT, "fingerprint": "zzz", "labels": {**ALERT["labels"], "alertname": "ServiceDown", "job": "payments"},
             "annotations": {"summary": "payments target is down"}}
    iid = client.post("/alerts", json={"alerts": [other]}).json()["accepted"][0]
    assert client.get(f"/incidents/{iid}").json()["similar"] == []


def test_feedback_and_postmortem(client):
    iid = client.post("/alerts", json={"alerts": [ALERT]}).json()["accepted"][0]
    client.post("/alerts", json={"alerts": [{**ALERT, "status": "resolved"}]})
    assert client.post(f"/incidents/{iid}/feedback", json={"helpful": True}).status_code == 200
    assert client.get(f"/incidents/{iid}").json()["helpful"] is True

    r = client.post(f"/incidents/{iid}/postmortem")
    assert r.status_code == 200 and r.json()["engine"] == "offline"
    md = client.get(f"/incidents/{iid}/postmortem.md").text
    assert md.startswith("# Postmortem: HighErrorRate")
    assert "| opened |" in md and "| resolved |" in md
    assert "Action items" in md


def test_token_required_when_configured(client, monkeypatch):
    monkeypatch.setattr(main, "WEBHOOK_TOKEN", "s3cret")
    assert client.post("/alerts", json={"alerts": [ALERT]}).status_code == 401
    ok = client.post("/alerts", json={"alerts": [ALERT]}, headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 202


def test_llm_reply_parsing():
    reply = 'Here you go:\n{"summary": "s", "likely_cause": "c", "confidence": "high", "next_steps": ["a"]}'
    assert analyzer._parse_json(reply)["confidence"] == "high"


def test_llm_failure_falls_back(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "invalid")

    def boom(*a, **k):
        raise RuntimeError("network down")

    monkeypatch.setattr(analyzer, "_llm", boom)
    brief = analyzer.analyze(ALERT, [], [], [])
    assert brief["engine"] == "offline" and "network down" in brief["llm_error"]


def test_board_renders(client):
    client.post("/alerts", json={"alerts": [ALERT]})
    time.sleep(0.05)
    assert "HighErrorRate" in client.get("/").text
