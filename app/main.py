"""Incident Copilot: receives Alertmanager webhooks, writes incident briefs and postmortems."""

import html
import os
import time
import uuid

import httpx
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Response
from fastapi.responses import HTMLResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel

from . import analyzer, context, k8s
from .runbooks import RunbookIndex
from .similar import find_similar
from .store import Store

RUNBOOK_DIR = os.getenv("RUNBOOK_DIR", "runbooks")
DB_PATH = os.getenv("DB_PATH", "data/copilot.db")
WEBHOOK_TOKEN = os.getenv("WEBHOOK_TOKEN", "")
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")
PUBLIC_URL = os.getenv("PUBLIC_URL", "http://localhost:8080")

app = FastAPI(title="Incident Copilot")
index = RunbookIndex.from_dir(RUNBOOK_DIR)
store = Store(DB_PATH)

ALERTS_IN = Counter("copilot_alerts_received_total", "Alerts received", ["status"])
BRIEFS = Counter("copilot_briefs_total", "Briefs written", ["engine"])
FEEDBACK = Counter("copilot_feedback_total", "Engineer feedback on briefs", ["helpful"])
ANALYSIS_TIME = Histogram("copilot_analysis_seconds", "Time to build a brief")


def _fingerprint(alert: dict) -> str:
    if alert.get("fingerprint"):
        return alert["fingerprint"]
    labels = alert.get("labels", {})
    return "|".join(f"{k}={labels[k]}" for k in sorted(labels))


def notify_slack(inc: dict) -> None:
    if not SLACK_WEBHOOK_URL:
        return
    b = inc["brief"]
    steps = "\n".join(f"• {s}" for s in b.get("next_steps", [])[:5])
    seen = ""
    if inc.get("similar"):
        s = inc["similar"][0]
        seen = f"\n*Seen before:* {s['alertname']} ({s.get('likely_cause') or 'cause unknown'})"
    text = (
        f":rotating_light: *{inc['alertname']}*: {b.get('summary', '')}\n"
        f"*Likely cause* ({b.get('confidence', '?')}): {b.get('likely_cause', '')}{seen}\n"
        f"*Next steps:*\n{steps}\n<{PUBLIC_URL}/#inc-{inc['id']}|Open in Incident Copilot>"
    )
    try:
        httpx.post(SLACK_WEBHOOK_URL, json={"text": text}, timeout=5)
    except httpx.HTTPError:
        pass


def process_alert(incident_id: str, alert: dict) -> None:
    start = time.perf_counter()
    labels = alert.get("labels", {})
    ann = alert.get("annotations", {})
    name = labels.get("alertname", "")
    summary = ann.get("summary", "")

    matches = index.search(" ".join([name, summary, ann.get("description", ""), ann.get("runbook", "")]))
    books = [b for b, _ in matches]
    evidence = context.prometheus_evidence(name, labels)
    logs = context.recent_logs(labels)
    cluster = k8s.context_for(labels)
    similar = find_similar(name, labels, summary, store.past_analyzed(incident_id))

    brief = analyzer.analyze(alert, evidence, logs, books, k8s=cluster, similar=similar)
    store.update(
        incident_id,
        brief=brief,
        runbooks=[{"name": b.name, "score": s} for b, s in matches],
        evidence=evidence,
        k8s=cluster,
        similar=similar,
    )
    store.event(incident_id, "analyzed", f"engine={brief.get('engine')}")
    BRIEFS.labels(brief.get("engine", "offline")).inc()
    ANALYSIS_TIME.observe(time.perf_counter() - start)
    notify_slack(store.get(incident_id))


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
            store.resolve(fp)
            continue
        existing = store.open_firing(fp)
        if existing:
            store.bump_repeat(existing["id"])  # same alert again: don't re-page
            continue
        inc = {
            "id": uuid.uuid4().hex[:8],
            "fingerprint": fp,
            "alertname": alert.get("labels", {}).get("alertname", "unknown"),
            "labels": alert.get("labels", {}),
            "opened_at": time.time(),
        }
        store.create(inc)
        background.add_task(process_alert, inc["id"], alert)
        accepted.append(inc["id"])
    return {"accepted": accepted}


@app.get("/incidents")
def list_incidents(limit: int = 100):
    return store.recent(limit)


def _get(incident_id: str) -> dict:
    inc = store.get(incident_id)
    if not inc:
        raise HTTPException(404, "incident not found")
    return inc


@app.get("/incidents/{incident_id}")
def get_incident(incident_id: str):
    return _get(incident_id)


class Feedback(BaseModel):
    helpful: bool
    note: str = ""


@app.post("/incidents/{incident_id}/feedback")
def feedback(incident_id: str, f: Feedback):
    _get(incident_id)
    store.update(incident_id, helpful=int(f.helpful))
    store.event(incident_id, "feedback", ("helpful" if f.helpful else "not helpful") + (f": {f.note}" if f.note else ""))
    FEEDBACK.labels(str(f.helpful).lower()).inc()
    return {"ok": True}


@app.post("/incidents/{incident_id}/postmortem")
def make_postmortem(incident_id: str):
    inc = _get(incident_id)
    if not inc.get("brief"):
        raise HTTPException(409, "incident not analyzed yet")
    md, engine = analyzer.postmortem(inc)
    store.update(incident_id, postmortem=md)
    store.event(incident_id, "postmortem", f"engine={engine}")
    return {"engine": engine, "markdown": md}


@app.get("/incidents/{incident_id}/postmortem.md", response_class=PlainTextResponse)
def get_postmortem(incident_id: str):
    inc = _get(incident_id)
    if not inc.get("postmortem"):
        raise HTTPException(404, "no postmortem yet: POST to /incidents/{id}/postmortem first")
    return inc["postmortem"]


@app.get("/healthz")
def healthz():
    return {"status": "ok", "runbooks": len(index.runbooks), "llm": bool(os.getenv("ANTHROPIC_API_KEY"))}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def _card(inc: dict) -> str:
    e = html.escape
    b = inc.get("brief") or {}
    steps = "".join(f"<li>{e(s)}</li>" for s in b.get("next_steps", []))
    books = ", ".join(e(r["name"]) for r in inc.get("runbooks") or []) or "none"
    seen = ""
    if inc.get("similar"):
        s = inc["similar"][0]
        seen = f"<p class=seen>Seen before: <b>{e(s['alertname'])}</b>: {e(s.get('likely_cause') or '')}</p>"
    pods = ""
    if inc.get("k8s") and inc["k8s"].get("pods"):
        rows = "".join(
            f"<li>{e(p['name'])}: {'ready' if p['ready'] else 'NOT ready'}, {p['restarts']} restarts {e(' '.join(p['reasons']))}</li>"
            for p in inc["k8s"]["pods"][:6]
        )
        pods = f"<details><summary>Pods</summary><ul>{rows}</ul></details>"
    fb = {True: "👍 marked helpful", False: "👎 marked not helpful"}.get(inc.get("helpful"), "")
    iid = e(inc["id"])
    return f"""
    <article id="inc-{iid}" class="{e(inc['status'])}">
      <header><b>{e(inc['alertname'])}</b> <span>{e(inc['status'])}</span>
        <small>{time.strftime('%H:%M:%S', time.localtime(inc['opened_at']))} · {e(b.get('engine', 'analyzing…'))}
        {' · repeated ' + str(inc['repeats']) + '×' if inc['repeats'] else ''}</small></header>
      <p>{e(b.get('summary', 'Analyzing…'))}</p>
      <p><b>Likely cause</b> ({e(b.get('confidence', '?'))}): {e(b.get('likely_cause', ''))}</p>
      {seen}<ol>{steps}</ol>{pods}
      <footer><small>Runbooks: {books}</small>
        <button onclick="fb('{iid}',true)">👍</button><button onclick="fb('{iid}',false)">👎</button>
        <button onclick="pm('{iid}')">Postmortem</button> <small>{fb}</small></footer>
    </article>"""


@app.get("/", response_class=HTMLResponse)
def board():
    body = "".join(_card(i) for i in store.recent(50)) or "<p>No incidents. Quiet shift.</p>"
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Incident Copilot</title><style>
body{{font:15px system-ui;max-width:900px;margin:2rem auto;padding:0 1rem;background:#0f1115;color:#e6e6e6}}
article{{border:1px solid #333;border-left:4px solid #e5484d;border-radius:8px;padding:1rem;margin:1rem 0;background:#171a21}}
article.resolved{{border-left-color:#30a46c;opacity:.75}} header span{{float:right;text-transform:uppercase;font-size:12px}}
small{{color:#999}} .seen{{background:#2a2410;padding:.4rem .6rem;border-radius:6px}}
button{{background:#262a33;color:#ddd;border:1px solid #444;border-radius:6px;padding:2px 8px;margin-left:4px;cursor:pointer}}
</style></head><body><h1>Incident Copilot</h1>{body}
<script>
async function fb(id,h){{await fetch(`/incidents/${{id}}/feedback`,{{method:'POST',headers:{{'content-type':'application/json'}},body:JSON.stringify({{helpful:h}})}});location.reload()}}
async function pm(id){{const r=await fetch(`/incidents/${{id}}/postmortem`,{{method:'POST'}});if(r.ok)location.href=`/incidents/${{id}}/postmortem.md`;else alert('Not analyzed yet')}}
setTimeout(()=>location.reload(),10000)
</script></body></html>"""
