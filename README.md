# Incident Copilot

[![CI](https://github.com/yotambt1/incident-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/yotambt1/incident-copilot/actions/workflows/ci.yml) ![License: MIT](https://img.shields.io/badge/license-MIT-blue)

An AI assistant for on-call engineers. When Prometheus fires an alert, Incident Copilot gathers evidence (metrics, logs, Kubernetes pod state), checks whether this happened before, finds the matching runbook and writes a short brief: what's broken, the likely cause, and what to check first. When the incident is over, it drafts the postmortem.

![Incident board in offline mode: a re-fired HighErrorRate linked to its earlier incident, and a ServiceDown with its runbook checks](docs/board.png)

*The board in offline mode (no API key): runbook checks and links to past incidents. With a key, Claude also fills in the likely cause.*

```mermaid
flowchart LR
  PROM[Prometheus] -->|alert rules| AM[Alertmanager]
  AM -->|webhook| CP[Incident Copilot]
  CP -->|PromQL evidence| PROM
  CP -->|error logs| LOKI[Loki, optional]
  CP -->|TF-IDF search| RB[(Runbooks .md)]
  CP -->|pods + events, read-only RBAC| K8S[Kubernetes API]
  CP <-->|incidents, timeline, feedback| DB[(SQLite)]
  CP -->|alert + evidence + history + runbooks| LLM[Claude API]
  CP --> BOARD[Incident board :8080]
  CP --> SLACK[Slack, optional]
```

## Why

The first 10 minutes after a page are usually spent finding the right dashboard, looking for the runbook and checking whether a deploy just happened. The copilot does that groundwork before the engineer opens their laptop.

## How it works

1. **Webhook**: Alertmanager posts firing and resolved alerts to `POST /alerts`. Repeats of the same alert are deduplicated by fingerprint and counted, not paged again. Bearer-token auth is optional.
2. **Evidence**
   - **Metrics**: per-alert PromQL (error rate by path, p95 latency, restarts, `up`)
   - **Logs**: recent error lines from Loki, if configured
   - **Kubernetes**: pods behind the alert (ready, restarts, OOMKilled, CrashLoopBackOff, ImagePullBackOff, mixed image versions during a rollout) and recent warning events. The ServiceAccount can only `get` and `list` pods and events.
3. **History**: past incidents are searched for the same alert or a similar one. If one matches, the brief starts with "Seen before: …" and its cause. Briefs that engineers marked helpful rank higher.
4. **Runbooks**: TF-IDF search over the team's markdown runbooks (`runbooks/`). Adding a runbook is just adding a file.
5. **Brief**: Claude gets all of the above and has to stay grounded in it. It replies in strict JSON: summary, likely cause, confidence, next steps, when to escalate.
6. **Fallback**: with no API key, or if the LLM call fails, rules still produce a useful brief. Pod state gives the likely cause (an OOMKilled container means "out of memory"), and the runbook's *Check* and *Fix* sections give the steps. An LLM outage never drops a page.
7. **After the incident**
   - **Timeline**: every incident keeps one (opened → analyzed → repeats → feedback → resolved)
   - **Feedback**: 👍/👎 on each brief
   - **Postmortem**: one click drafts a blameless postmortem in Markdown (timeline, impact, root cause, action items). Unknown facts are left as `TBD`, never invented.

The service exposes its own Prometheus metrics: alerts received, briefs by engine, feedback, analysis time.

## API

| Endpoint | |
|---|---|
| `POST /alerts` | Alertmanager webhook |
| `GET /incidents`, `GET /incidents/{id}` | Incidents with brief, evidence, pods, similar incidents, timeline |
| `POST /incidents/{id}/feedback` | `{"helpful": true, "note": "..."}` |
| `POST /incidents/{id}/postmortem`, `GET /incidents/{id}/postmortem.md` | Draft and fetch the postmortem |
| `GET /` | Incident board |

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
| `DB_PATH` | SQLite file (default `/data/copilot.db` in the image) |
| `PUBLIC_URL` | Link to the board in Slack messages |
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

## Deploy to Kubernetes

```bash
kubectl create secret generic incident-copilot -n monitoring \
  --from-literal=ANTHROPIC_API_KEY=... --from-literal=WEBHOOK_TOKEN=...
helm install incident-copilot deploy/helm/incident-copilot -n monitoring
```
The chart creates a PersistentVolume for the database, read-only RBAC (cluster-wide or per namespace), a non-root pod with a read-only root filesystem, and takes secrets from an existing Secret.

## Development

```bash
pip install -r requirements-dev.txt
pytest -q        # runs fully offline, no API key needed
```
CI runs lint and tests, then builds the image and pushes it to GHCR on `main`.

## Limits and next steps
- SQLite means a single replica; Postgres would be needed to run more than one.
- Runbook and history search are keyword based; embeddings would help when the alert and the runbook use different words.
- The copilot only reads data. It never runs commands against production.
