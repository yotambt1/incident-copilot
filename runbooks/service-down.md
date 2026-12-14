# ServiceDown

Prometheus can't scrape the target (`up == 0`).

## Check
- Pod status: `kubectl get pods -l app=<name>` (CrashLoopBackOff, Pending, ImagePullBackOff)
- Events and the previous container's logs: `kubectl describe pod <pod>`, `kubectl logs <pod> --previous`
- Restarts: `changes(process_start_time_seconds[15m])`

## Fix
- CrashLoop after a deploy: roll back
- OOMKilled: raise memory limits
- Pending: not enough node capacity; check the cluster autoscaler and node group size
- ImagePullBackOff: the tag doesn't exist or nodes can't reach the registry

## Escalate
If pods run but `up` stays 0, it's networking: check the Service, the selectors and NetworkPolicies.
