# HighLatencyP95

p95 request latency is above the target.

## Check
- CPU throttling or memory pressure: `kubectl top pods`
- Is the HPA already at max replicas? `kubectl get hpa`
- A traffic spike in the requests-per-second graph
- Slow queries or a slow downstream service

## Fix
- Scale out temporarily: `kubectl scale deploy/<name> --replicas=<n>`
- Raise HPA maxReplicas or the resource limits
- Roll back if latency started with a release
