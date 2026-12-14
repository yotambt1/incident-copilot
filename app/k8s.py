"""Read-only Kubernetes context for an alert: pod health and recent warning events.

Runs in-cluster with a ServiceAccount that can only get/list pods and events
(see deploy/helm). Outside a cluster it quietly returns nothing.
"""

import os
from datetime import UTC, datetime, timedelta

import httpx

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"


def _client() -> httpx.Client | None:
    host = os.getenv("KUBERNETES_SERVICE_HOST")
    if not host or not os.path.exists(f"{SA_DIR}/token"):
        return None
    port = os.getenv("KUBERNETES_SERVICE_PORT", "443")
    token = open(f"{SA_DIR}/token").read().strip()
    return httpx.Client(
        base_url=f"https://{host}:{port}",
        headers={"Authorization": f"Bearer {token}"},
        verify=f"{SA_DIR}/ca.crt",
        timeout=5,
    )


def _selector(labels: dict) -> str | None:
    for key in ("app.kubernetes.io/name", "app", "service", "job", "container"):
        if labels.get(key):
            return f"app.kubernetes.io/name={labels[key]}"
    return None


def summarize_pod(pod: dict) -> dict:
    statuses = pod.get("status", {}).get("containerStatuses", []) or []
    restarts = sum(c.get("restartCount", 0) for c in statuses)
    reasons = []
    for c in statuses:
        waiting = c.get("state", {}).get("waiting")
        if waiting:
            reasons.append(waiting.get("reason"))
        last = c.get("lastState", {}).get("terminated")
        if last:
            reasons.append(f"last exit: {last.get('reason')} ({last.get('exitCode')})")
    return {
        "name": pod["metadata"]["name"],
        "phase": pod.get("status", {}).get("phase"),
        "ready": bool(statuses) and all(c.get("ready") for c in statuses),
        "restarts": restarts,
        "image": statuses[0].get("image") if statuses else None,
        "reasons": [r for r in reasons if r],
    }


def context_for(labels: dict, client: httpx.Client | None = None, minutes: int = 30) -> dict | None:
    ns = labels.get("namespace")
    selector = _selector(labels)
    if not ns or not selector:
        return None
    own = client is None
    client = client or _client()
    if client is None:
        return None
    try:
        pods = client.get(f"/api/v1/namespaces/{ns}/pods", params={"labelSelector": selector})
        pods.raise_for_status()
        pod_items = pods.json().get("items", [])
        names = {p["metadata"]["name"] for p in pod_items}

        ev = client.get(f"/api/v1/namespaces/{ns}/events", params={"fieldSelector": "type=Warning"})
        ev.raise_for_status()
        since = datetime.now(UTC) - timedelta(minutes=minutes)
        events = []
        for e in ev.json().get("items", []):
            ts = e.get("lastTimestamp") or e.get("eventTime")
            if ts and datetime.fromisoformat(ts.replace("Z", "+00:00")) < since:
                continue
            if e.get("involvedObject", {}).get("name") not in names:
                continue
            events.append({"reason": e.get("reason"), "message": e.get("message", "")[:200], "count": e.get("count")})
        return {
            "namespace": ns,
            "selector": selector,
            "pods": [summarize_pod(p) for p in pod_items],
            "warning_events": events[:15],
        }
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        return {"error": str(exc)[:200]}
    finally:
        if own:
            client.close()
