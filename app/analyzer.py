"""Turn an alert + evidence into an incident brief, and a closed incident into a postmortem.

With ANTHROPIC_API_KEY set, Claude writes both. Without it, rule-based
fallbacks build them from the runbook, Kubernetes state and past incidents,
so the service always works (and tests never need a key).
"""

import json
import os
import re
import time

MODEL = os.getenv("LLM_MODEL", "claude-sonnet-5-5")

BRIEF_SYSTEM = """You are an on-call SRE assistant. You get a firing alert, live metrics,
Kubernetes pod state, recent logs, similar past incidents and the team's runbooks.
Write a short brief for the engineer who was just paged.

Rules:
- Base every claim on the evidence given. If evidence is missing, say what to check.
- If a past incident looks like the same problem, say so and what its cause was.
- Prefer the runbook's steps; do not invent commands that change production.
- Be brief: the reader was woken up at 3am.

Reply with JSON only:
{"summary": "...", "likely_cause": "...", "confidence": "low|medium|high",
 "next_steps": ["...", "..."], "escalate_if": "..."}"""

POSTMORTEM_SYSTEM = """You write blameless incident postmortems in Markdown.
Use only the facts given (timeline, brief, evidence, Kubernetes state). Where a fact
is unknown, write "TBD" so the team fills it in; never invent one.
Sections: Summary, Impact, Timeline (UTC), Root cause, What went well,
What went wrong, Action items (as a checklist with owner TBD)."""


# ---------- shared helpers ----------

def _llm(system: str, prompt: str, max_tokens: int) -> str:
    import anthropic

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    msg = client.messages.create(
        model=MODEL, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": prompt}]
    )
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


def _parse_json(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError("no JSON object in model reply")
    data = json.loads(match.group(0))
    data.setdefault("next_steps", [])
    return data


def _section(text: str, heading: str) -> list[str]:
    """Bullet points / plain lines under a '## heading' in a runbook."""
    m = re.search(rf"^##\s*{heading}\s*$(.*?)(?=^##\s|\Z)", text, re.MULTILINE | re.DOTALL | re.IGNORECASE)
    if not m:
        return []
    lines = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if line.startswith(("- ", "* ")):
            lines.append(line[2:])
        elif line and not line.startswith(("```", "#")):
            lines.append(line)
    return lines


def _utc(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts)) if ts else "TBD"


# ---------- brief ----------

def build_prompt(alert, evidence, logs, runbooks, k8s=None, similar=None) -> str:
    parts = [
        "## Alert",
        json.dumps({k: alert.get(k) for k in ("status", "labels", "annotations", "startsAt")}, indent=2),
        "## Metrics",
        json.dumps(evidence, indent=2) if evidence else "(no metrics available)",
        "## Kubernetes",
        json.dumps(k8s, indent=2) if k8s else "(no cluster context)",
        "## Recent error logs",
        "\n".join(logs[-40:]) if logs else "(no logs available)",
        "## Similar past incidents",
        json.dumps(similar, indent=2) if similar else "(none)",
        "## Runbooks",
    ]
    parts += [f"### {r.name}\n{r.text[:4000]}" for r in runbooks] or ["(no matching runbook)"]
    return "\n\n".join(parts)


def k8s_findings(k8s: dict | None) -> tuple[str | None, list[str]]:
    """Plain rules over pod state: the obvious causes an engineer would spot first."""
    if not k8s or not k8s.get("pods"):
        return None, []
    pods = k8s["pods"]
    reasons = " ".join(" ".join(p["reasons"]) for p in pods)
    not_ready = [p["name"] for p in pods if not p["ready"]]
    restarting = [p for p in pods if p["restarts"] >= 3]
    images = {p["image"] for p in pods if p.get("image")}
    steps = []
    cause = None
    if "OOMKilled" in reasons:
        cause = "Containers are being OOMKilled (out of memory)."
        steps.append("Raise the memory limit or find the leak; check memory usage in the graph before the kill.")
    elif "ImagePullBackOff" in reasons or "ErrImagePull" in reasons:
        cause = "Pods can't pull their image: wrong tag or registry access."
        steps.append("Check the image tag in the last deploy exists in the registry; roll back if not.")
    elif "CrashLoopBackOff" in reasons or restarting:
        cause = "Pods are crash-looping."
        steps.append("Read `kubectl logs <pod> --previous` for the crash reason.")
    if len(images) > 1:
        steps.append(f"Two image versions are running ({', '.join(sorted(images))}): a rollout is in progress or stuck.")
    if not_ready:
        steps.append(f"Not ready: {', '.join(not_ready[:5])}.")
    for e in k8s.get("warning_events", [])[:3]:
        steps.append(f"K8s event {e['reason']}: {e['message']}")
    return cause, steps


def offline_brief(alert, evidence, runbooks, k8s=None, similar=None) -> dict:
    labels = alert.get("labels", {})
    ann = alert.get("annotations", {})
    name = labels.get("alertname", "unknown alert")

    cause, steps = k8s_findings(k8s)
    if similar:
        s = similar[0]
        if s.get("likely_cause") and s["alertname"] == name:
            steps.insert(0, f"Seen before (incident {s['id']}): {s['likely_cause']}")
    if runbooks:
        rb = runbooks[0].text
        steps += _section(rb, "Check") + _section(rb, "Fix")
    if any(e.get("error") for e in evidence):
        steps.append("Some metric queries failed; check Prometheus is reachable.")
    if not steps:
        steps = [
            f"Open the dashboard for '{labels.get('job', '?')}' around {alert.get('startsAt', 'the alert time')}.",
            "Check whether a deploy happened just before the alert.",
            "Read recent error logs from the affected pods.",
        ]
    return {
        "summary": ann.get("summary") or ann.get("description") or f"{name} is firing",
        "likely_cause": cause or "Not determined automatically (offline mode). Follow the checks below.",
        "confidence": "medium" if cause else "low",
        "next_steps": steps[:10],
        "escalate_if": "The checks above don't explain it within 15 minutes, or users are affected.",
    }


def analyze(alert, evidence, logs, runbooks, k8s=None, similar=None) -> dict:
    if not os.getenv("ANTHROPIC_API_KEY"):
        return {**offline_brief(alert, evidence, runbooks, k8s, similar), "engine": "offline"}
    try:
        text = _llm(BRIEF_SYSTEM, build_prompt(alert, evidence, logs, runbooks, k8s, similar), 900)
        return {**_parse_json(text), "engine": MODEL}
    except Exception as exc:  # noqa: BLE001  never lose the page because the LLM failed
        brief = offline_brief(alert, evidence, runbooks, k8s, similar)
        return {**brief, "engine": "offline", "llm_error": str(exc)[:200]}


# ---------- postmortem ----------

def offline_postmortem(inc: dict) -> str:
    b = inc.get("brief") or {}
    dur = (
        f"{round((inc['resolved_at'] - inc['opened_at']) / 60, 1)} minutes" if inc.get("resolved_at") else "TBD (still open)"
    )
    timeline = "\n".join(
        f"| {_utc(e['at'])} | {e['kind']} | {e.get('detail') or ''} |" for e in inc.get("timeline", [])
    )
    steps = "\n".join(f"- {s}" for s in b.get("next_steps", [])[:6]) or "- TBD"
    analyzed = next((e["at"] for e in inc.get("timeline", []) if e["kind"] == "analyzed"), None)
    ready = f"in {round(analyzed - inc['opened_at'], 1)}s" if analyzed else ""
    if b.get("confidence") in ("medium", "high"):
        root = f"{b['likely_cause']} *(from the automated brief; confirm before publishing)*"
    else:
        root = "TBD: the automated brief could not determine it."
    return f"""# Postmortem: {inc['alertname']} ({_utc(inc['opened_at'])} UTC)

## Summary
{b.get('summary', 'TBD')}

## Impact
- Duration: {dur}
- Affected: {', '.join(f'{k}={v}' for k, v in (inc.get('labels') or {}).items() if k not in ('alertname', 'severity')) or 'TBD'}
- Customer impact: TBD

## Timeline (UTC)
| Time | Event | Detail |
|---|---|---|
{timeline}

## Root cause
{root}

## What went well
- Alert fired and a brief was ready {ready}
- TBD

## What went wrong
- TBD

## Action items
- [ ] TBD: fix the root cause (owner TBD)
- [ ] TBD: add or adjust an alert so this is caught earlier (owner TBD)
- [ ] Update the runbook with what actually fixed it (owner TBD)

<details><summary>Checks suggested during the incident</summary>

{steps}
</details>
"""


def postmortem(inc: dict) -> tuple[str, str]:
    """Returns (markdown, engine)."""
    if not os.getenv("ANTHROPIC_API_KEY"):
        return offline_postmortem(inc), "offline"
    facts = {k: inc.get(k) for k in ("alertname", "labels", "brief", "evidence", "k8s", "repeats")}
    facts["opened_at_utc"] = _utc(inc["opened_at"])
    facts["resolved_at_utc"] = _utc(inc.get("resolved_at"))
    facts["timeline"] = [{"at_utc": _utc(e["at"]), "kind": e["kind"], "detail": e.get("detail")} for e in inc.get("timeline", [])]
    try:
        return _llm(POSTMORTEM_SYSTEM, json.dumps(facts, indent=2), 1500), MODEL
    except Exception:  # noqa: BLE001
        return offline_postmortem(inc), "offline"
