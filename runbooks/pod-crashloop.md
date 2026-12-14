# KubePodCrashLooping

A container keeps restarting.

## Check
- `kubectl logs <pod> --previous`: the reason is usually in the last lines
- `kubectl describe pod <pod>`: exit code, OOMKilled, liveness probe failures
- A config or secret that changed recently

## Fix
- Bad config: fix the ConfigMap/Secret and restart the deployment
- Liveness probe too aggressive: raise initialDelaySeconds
- Bad image: roll back
