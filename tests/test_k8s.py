from datetime import UTC, datetime

import httpx

from app import analyzer, k8s

NOW = datetime.now(UTC).isoformat().replace("+00:00", "Z")

PODS = {"items": [
    {"metadata": {"name": "checkout-abc"}, "status": {"phase": "Running", "containerStatuses": [{
        "ready": False, "restartCount": 7, "image": "checkout:2.3",
        "state": {"waiting": {"reason": "CrashLoopBackOff"}},
        "lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 137}},
    }]}},
    {"metadata": {"name": "checkout-def"}, "status": {"phase": "Running", "containerStatuses": [{
        "ready": True, "restartCount": 0, "image": "checkout:2.2", "state": {"running": {}},
    }]}},
]}
EVENTS = {"items": [
    {"reason": "BackOff", "message": "Back-off restarting failed container", "count": 9,
     "lastTimestamp": NOW, "involvedObject": {"name": "checkout-abc"}},
    {"reason": "FailedMount", "message": "other pod", "lastTimestamp": NOW, "involvedObject": {"name": "unrelated"}},
]}


def fake_api(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/pods"):
        assert request.url.params["labelSelector"] == "app.kubernetes.io/name=checkout"
        return httpx.Response(200, json=PODS)
    return httpx.Response(200, json=EVENTS)


def test_context_and_findings():
    client = httpx.Client(base_url="https://k8s", transport=httpx.MockTransport(fake_api))
    ctx = k8s.context_for({"namespace": "shop", "job": "checkout"}, client=client)
    assert ctx["pods"][0]["restarts"] == 7
    assert [e["reason"] for e in ctx["warning_events"]] == ["BackOff"]

    cause, steps = analyzer.k8s_findings(ctx)
    assert "OOMKilled" in cause
    assert any("Two image versions" in s for s in steps)


def test_no_cluster_returns_none():
    assert k8s.context_for({"namespace": "shop", "job": "x"}) is None
    assert k8s.context_for({"job": "x"}) is None
