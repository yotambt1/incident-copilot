# Incident Copilot

An AI assistant for on-call engineers. When Prometheus fires an alert, Incident Copilot gathers the evidence, finds the matching runbook and writes a short brief: what's broken, the likely cause, and what to check first.

```mermaid
flowchart LR
  PROM[Prometheus] -->|alert rules| AM[Alertmanager]
  AM -->|webhook| CP[Incident Copilot]
  CP -->|PromQL evidence| PROM
  CP -->|error logs| LOKI[Loki, optional]
  CP -->|TF-IDF search| RB[(Runbooks .md)]
  CP -->|alert + evidence + runbooks| LLM[Claude API]
  CP --> BOARD[Incident board :8080]
  CP --> SLACK[Slack, optional]
```

## Why

The first 10 minutes after a page are usually spent finding the right dashboard, looking for the runbook and checking whether a deploy just happened. The copilot does that groundwork before the engineer opens their laptop.

## How it works

1. **Webhook**: Alertmanager posts firing and resolved alerts to `POST /alerts`. Repeats of the same alert are deduplicated by fingerprint, so the engineer isn't paged twice. Bearer-token auth is optional.
2. **Evidence**: per-alert PromQL queries (error rate by path, p95 latency, restarts, `up`) and, if Loki is configured, recent error log lines.
3. **Retrieval**: TF-IDF search over the team's markdown runbooks (`runbooks/`). Adding a runbook is just adding a file.
4. **Brief**: Claude gets the alert, the evidence and the matching runbooks. It must stay grounded in that evidence and reply in strict JSON: summary, likely cause, confidence, next steps, when to escalate.
5. **Fallback**: with no API key, or if the LLM call fails, a rule-based brief is built from the runbook's *Check* and *Fix* sections. An LLM outage never drops a page.
6. **Delivery**: an incident board at `/` (auto-refresh), a JSON API at `/incidents`, and an optional Slack message.

The service exposes its own Prometheus metrics: alerts received, briefs by engine, analysis time.

## Try it

```bash
make demo                     # copilot + flaky "checkout" service + traffic + Prometheus + Alertmanager
open http://localhost:8080    # incident board

make break-errors             # 30% of checkouts fail → HighErrorRate in about 30 seconds
make break-latency            # +700 ms per request → HighLatencyP95
make break-down               # stop the service → ServiceDown
make heal
```

To get LLM briefs: `ANTHROPIC_API_KEY=sk-... make demo`. Without a key it runs in offline mode.

## Configuration

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Enables LLM briefs (offline mode when empty) |
| `LLM_MODEL` | Model name (default `claude-sonnet-5-5`) |
| `PROMETHEUS_URL` | Where to query evidence |
| `LOKI_URL` | Optional, for error log lines |
| `RUNBOOK_DIR` | Folder of `.md` runbooks |
| `WEBHOOK_TOKEN` | Require `Authorization: Bearer <token>` on `/alerts` |
| `SLACK_WEBHOOK_URL` | Post briefs to Slack |

Connecting it to a real Alertmanager:
```yaml
receivers:
  - name: copilot
    webhook_configs:
      - url: http://incident-copilot:8080/alerts
        send_resolved: true
        http_config:
          authorization: {credentials: <WEBHOOK_TOKEN>}
```

## Development

```bash
pip install -r requirements-dev.txt
pytest -q        # runs fully offline, no API key needed
```
CI runs lint and tests, then builds the image and pushes it to GHCR on `main`.

## Limits and next steps
- Incidents are kept in memory; Redis or Postgres would be needed for multiple replicas.
- Runbook search is keyword based; embeddings would help when the alert name and the runbook use different words.
- Briefs only read data. The copilot never runs commands against production.
