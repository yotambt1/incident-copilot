"""A small 'checkout' service you can break on demand, to see the copilot work."""

import asyncio
import random

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

app = FastAPI()
CHAOS = {"error_rate": 0.0, "latency_ms": 0}
REQS = Counter("http_requests_total", "requests", ["path", "status"])
LAT = Histogram("http_request_duration_seconds", "latency", ["path"])


@app.get("/checkout")
async def checkout():
    with LAT.labels("/checkout").time():
        await asyncio.sleep(random.uniform(0.01, 0.05) + CHAOS["latency_ms"] / 1000)
        if random.random() < CHAOS["error_rate"]:
            print("ERROR payment provider timeout after 3000ms", flush=True)
            REQS.labels("/checkout", "500").inc()
            return Response("payment provider timeout", status_code=500)
        REQS.labels("/checkout", "200").inc()
        return {"ok": True}


@app.post("/chaos")
def chaos(error_rate: float = 0.0, latency_ms: int = 0):
    CHAOS.update(error_rate=error_rate, latency_ms=latency_ms)
    return CHAOS


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
