"""Incident Copilot: receives Alertmanager webhooks and writes an incident brief."""

import html
import os
import time
import uuid

import httpx
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Response
from fastapi.responses import HTMLResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

from . import context
from .analyzer import analyze
from .runbooks import RunbookIndex

RUNBOOK_DIR = os.getenv("RUNBOOK_DIR", "runbooks")
WEBHOOK_TOKEN = os.getenv("WEBHOOK_TOKEN", "")
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")

app = FastAPI(title="Incident Copilot")
index = RunbookIndex.from_dir(RUNBOOK_DIR)
INCIDENTS: dict[str, dict] = {}  # fingerprint -> incident

ALERTS_IN = Counter("copilot_alerts_received_total", "Alerts received", ["status"])
BRIEFS = Counter("copilot_briefs_total", "Briefs written", ["engine"])
ANALYSIS_TIME = Histogram("copilot_analysis_seconds", "Time to build a brief")


def _fingerprint(alert: dict) -> str:
    if alert.get("fingerprint"):
        return alert["fingerprint"]
    labels = alert.get("labels", {})
    return "|".join(f"{k}={labels[k]}" for k in sorted(labels))


def notify_slack(incident: dict) -> None:
    if not SLACK_WEBHOOK_URL:
        return
    b = incident["brief"]
    steps = "\n".join(f"• {s}" for s in b.get("next_steps", [])[:5])
    text = (
        f":rotating_light: *{incident['alertname']}*: {b.get('summary', '')}\n"
        f"*Likely cause* ({b.get('confidence', '?')}): {b.get('likely_cause', '')}\n"
        f"*Next steps:*\n{steps}"
    )
    try:
        httpx.post(SLACK_WEBHOOK_URL, json={"text": text}, timeout=5)
    except httpx.HTTPError:
        pass


def process_alert(fp: str, alert: dict) -> None:
    start = time.perf_counter()
    labels = alert.get("labels", {})
    ann = alert.get("annotations", {})
    name = labels.get("alertname", "")
    query = " ".join([name, ann.get("summary", ""), ann.get("description", ""), ann.get("runbook", "")])
    matches = index.search(query)
    books = [b for b, _ in matches]
    evidence = context.prometheus_evidence(name, labels)
    logs = context.recent_logs(labels)
    brief = analyze(alert, evidence, logs, books)

    inc = INCIDENTS[fp]
    inc.update(
        brief=brief,
        runbooks=[{"name": b.name, "score": s} for b, s in matches],
        evidence=evidence,
        log_lines=len(logs),
        analyzed_at=time.time(),
    )
    BRIEFS.labels(brief.get("engine", "offline")).inc()
    ANALYSIS_TIME.observe(time.perf_counter() - start)
    notify_slack(inc)


@app.post("/alerts", status_code=202)
def receive_alerts(payload: dict, background: BackgroundTasks, authorization: str | None = Header(None)):
    if WEBHOOK_TOKEN and authorization != f"Bearer {WEBHOOK_TOKEN}":
        raise HTTPException(401, "bad token")
    accepted = []
    for alert in payload.get("alerts", []):
        status = alert.get("status", "firing")
        ALERTS_IN.labels(status).inc()
        fp = _fingerprint(alert)
        if status == "resolved":
            if fp in INCIDENTS:
                INCIDENTS[fp]["status"] = "resolved"
                INCIDENTS[fp]["resolved_at"] = time.time()
            continue
        if fp in INCIDENTS and INCIDENTS[fp]["status"] == "firing":
            INCIDENTS[fp]["repeats"] += 1  # same alert again: don't re-page
            continue
        INCIDENTS[fp] = {
            "id": uuid.uuid4().hex[:8],
            "fingerprint": fp,
            "alertname": alert.get("labels", {}).get("alertname", "unknown"),
            "labels": alert.get("labels", {}),
            "status": "firing",
            "opened_at": time.time(),
            "repeats": 0,
            "brief": None,
        }
        background.add_task(process_alert, fp, alert)
        accepted.append(INCIDENTS[fp]["id"])
    return {"accepted": accepted}


@app.get("/incidents")
def list_incidents():
    return sorted(INCIDENTS.values(), key=lambda i: i["opened_at"], reverse=True)


@app.get("/incidents/{incident_id}")
def get_incident(incident_id: str):
    for inc in INCIDENTS.values():
        if inc["id"] == incident_id:
            return inc
    raise HTTPException(404, "incident not found")


@app.get("/healthz")
def healthz():
    return {"status": "ok", "runbooks": len(index.runbooks), "llm": bool(os.getenv("ANTHROPIC_API_KEY"))}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/", response_class=HTMLResponse)
def board():
    e = html.escape
    cards = []
    for inc in list_incidents():
        b = inc["brief"] or {}
        steps = "".join(f"<li>{e(s)}</li>" for s in b.get("next_steps", []))
        books = ", ".join(e(r["name"]) for r in inc.get("runbooks", [])) or "none"
        cards.append(f"""
        <article class="{e(inc['status'])}">
          <header><b>{e(inc['alertname'])}</b> <span>{e(inc['status'])}</span>
            <small>{time.strftime('%H:%M:%S', time.localtime(inc['opened_at']))} · {e(b.get('engine', 'analyzing…'))}</small></header>
          <p>{e(b.get('summary', 'Analyzing…'))}</p>
          <p><b>Likely cause</b> ({e(b.get('confidence', '?'))}): {e(b.get('likely_cause', ''))}</p>
          <ol>{steps}</ol>
          <p><small>Runbooks: {books}</small></p>
        </article>""")
    body = "".join(cards) or "<p>No incidents. Quiet shift.</p>"
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="5">
<title>Incident Copilot</title><style>
body{{font:15px system-ui;max-width:860px;margin:2rem auto;padding:0 1rem;background:#0f1115;color:#e6e6e6}}
article{{border:1px solid #333;border-left:4px solid #e5484d;border-radius:8px;padding:1rem;margin:1rem 0;background:#171a21}}
article.resolved{{border-left-color:#30a46c;opacity:.7}} header span{{float:right;text-transform:uppercase;font-size:12px}}
small{{color:#999}}</style></head><body><h1>Incident Copilot</h1>{body}</body></html>"""
