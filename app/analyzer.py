"""Turn an alert + evidence + runbooks into an incident brief.

With ANTHROPIC_API_KEY set, Claude writes the brief. Without it, a rule-based
fallback builds one from the matching runbook, so the service always works
(and tests never need a key).
"""

import json
import os
import re

from .runbooks import Runbook

MODEL = os.getenv("LLM_MODEL", "claude-sonnet-5-5")

SYSTEM = """You are an on-call SRE assistant. You get a firing alert, live metrics,
recent logs and the team's runbooks. Write a short brief for the engineer who
was just paged.

Rules:
- Base every claim on the evidence given. If evidence is missing, say what to check.
- Prefer the runbook's steps; do not invent commands that touch production.
- Be brief: the reader is woken up at 3am.

Reply with JSON only:
{"summary": "...", "likely_cause": "...", "confidence": "low|medium|high",
 "next_steps": ["...", "..."], "escalate_if": "..."}"""


def build_prompt(alert: dict, evidence: list[dict], logs: list[str], runbooks: list[Runbook]) -> str:
    parts = [
        "## Alert",
        json.dumps({k: alert.get(k) for k in ("status", "labels", "annotations", "startsAt")}, indent=2),
        "## Metrics",
        json.dumps(evidence, indent=2) if evidence else "(no metrics available)",
        "## Recent error logs",
        "\n".join(logs[-40:]) if logs else "(no logs available)",
        "## Runbooks",
    ]
    parts += [f"### {r.name}\n{r.text[:4000]}" for r in runbooks] or ["(no matching runbook)"]
    return "\n\n".join(parts)


def _parse_json(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError("no JSON object in model reply")
    data = json.loads(match.group(0))
    data.setdefault("next_steps", [])
    return data


def _section(text: str, heading: str) -> list[str]:
    """Bullet points / code lines under a '## heading' in a runbook."""
    m = re.search(rf"^##\s*{heading}\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S | re.I)
    if not m:
        return []
    lines = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if line.startswith(("- ", "* ")):
            lines.append(line[2:])
        elif line and not line.startswith("```") and not line.startswith("#"):
            lines.append(line)
    return lines


def offline_brief(alert: dict, evidence: list[dict], runbooks: list[Runbook]) -> dict:
    labels = alert.get("labels", {})
    ann = alert.get("annotations", {})
    name = labels.get("alertname", "unknown alert")
    steps: list[str] = []
    if runbooks:
        rb = runbooks[0].text
        steps = (_section(rb, "Check") + _section(rb, "Fix"))[:8]
    failing = [e["query"] for e in evidence if e.get("error")]
    if failing:
        steps.append("Some metric queries failed; check Prometheus is reachable.")
    if not steps:
        steps = [
            f"Open the dashboard for job '{labels.get('job', '?')}' around {alert.get('startsAt', 'the alert time')}.",
            "Check whether a deploy happened just before the alert.",
            "Read recent error logs from the affected pods.",
        ]
    return {
        "summary": ann.get("summary") or ann.get("description") or f"{name} is firing",
        "likely_cause": "Not determined automatically (offline mode). Follow the runbook checks.",
        "confidence": "low",
        "next_steps": steps,
        "escalate_if": "The checks above don't explain it within 15 minutes, or users are affected.",
    }


def analyze(alert: dict, evidence: list[dict], logs: list[str], runbooks: list[Runbook]) -> dict:
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        return {**offline_brief(alert, evidence, runbooks), "engine": "offline"}
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=key)
        msg = client.messages.create(
            model=MODEL,
            max_tokens=800,
            system=SYSTEM,
            messages=[{"role": "user", "content": build_prompt(alert, evidence, logs, runbooks)}],
        )
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        return {**_parse_json(text), "engine": MODEL}
    except Exception as exc:  # never lose the page because the LLM failed
        brief = offline_brief(alert, evidence, runbooks)
        return {**brief, "engine": "offline", "llm_error": str(exc)[:200]}
