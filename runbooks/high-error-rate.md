# HighErrorRate

A service returns too many 5xx responses.

## Check
- Which endpoints fail: `sum by (path, status) (rate(http_requests_total{status=~"5.."}[5m]))`
- Did a deploy happen right before? `kubectl rollout history deploy/<name>` / `helm history <release>`
- Error logs from the failing pods: `kubectl logs deploy/<name> --since=15m | grep -i error`
- Is a dependency (database, external API) down or slow?

## Fix
- Started with a release: roll back first (`helm rollback <release>`), investigate after
- A dependency is down: confirm with its owner, enable a fallback if one exists
- Fault injection or a feature flag left on: turn it off

## Escalate
If no deploy and no dependency explains it within 15 minutes.
