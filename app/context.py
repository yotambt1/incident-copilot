"""Collect live evidence for an alert from Prometheus (and optionally Loki).

Both are optional: without PROMETHEUS_URL / LOKI_URL the copilot still works
from the alert and the runbooks alone.
"""

import os
import time

import httpx

PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "")
LOKI_URL = os.getenv("LOKI_URL", "")

# Extra queries per alert. {job} / {instance} are filled from alert labels.
EVIDENCE_QUERIES: dict[str, list[str]] = {
    "_default": [
        'up{{job="{job}"}}',
    ],
    "HighErrorRate": [
        'sum by (path, status) (rate(http_requests_total{{job="{job}",status=~"5.."}}[5m]))',
        'sum(rate(http_requests_total{{job="{job}"}}[5m]))',
    ],
    "HighLatencyP95": [
        'histogram_quantile(0.95, sum by (le, path) (rate(http_request_duration_seconds_bucket{{job="{job}"}}[5m])))',
    ],
    "ServiceDown": [
        'changes(process_start_time_seconds{{job="{job}"}}[15m])',
    ],
}


def _fmt(query: str, labels: dict) -> str:
    return query.format(job=labels.get("job", ""), instance=labels.get("instance", ""))


def prometheus_evidence(alertname: str, labels: dict, client: httpx.Client | None = None) -> list[dict]:
    if not PROMETHEUS_URL:
        return []
    queries = EVIDENCE_QUERIES["_default"] + EVIDENCE_QUERIES.get(alertname, [])
    out = []
    own = client is None
    client = client or httpx.Client(timeout=5)
    try:
        for q in queries:
            query = _fmt(q, labels)
            try:
                r = client.get(f"{PROMETHEUS_URL}/api/v1/query", params={"query": query})
                r.raise_for_status()
                result = r.json()["data"]["result"][:10]
                out.append({
                    "query": query,
                    "result": [{"labels": s["metric"], "value": s["value"][1]} for s in result],
                })
            except (httpx.HTTPError, KeyError, ValueError) as exc:
                out.append({"query": query, "error": str(exc)})
    finally:
        if own:
            client.close()
    return out


def recent_logs(labels: dict, minutes: int = 10, limit: int = 40) -> list[str]:
    """Last error-ish log lines for the alerting job, from Loki."""
    if not LOKI_URL or not labels.get("job"):
        return []
    end = time.time_ns()
    start = end - minutes * 60 * 1_000_000_000
    query = f'{{job="{labels["job"]}"}} |~ "(?i)(error|exception|fail|timeout)"'
    try:
        r = httpx.get(
            f"{LOKI_URL}/loki/api/v1/query_range",
            params={"query": query, "start": start, "end": end, "limit": limit, "direction": "backward"},
            timeout=5,
        )
        r.raise_for_status()
        lines = [v[1] for stream in r.json()["data"]["result"] for v in stream["values"]]
        return lines[:limit]
    except (httpx.HTTPError, KeyError, ValueError):
        return []
