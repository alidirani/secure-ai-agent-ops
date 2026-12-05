# Container or task exited

**Fires when:** an ECS task stops unexpectedly, a pod restarts, or a service's running count drops below desired.

## Usually means
- A crash at startup: missing configuration, failed migration, unreachable dependency.
- A health-check kill: the app took longer to become healthy than the grace period.
- Out of memory: exit 137 **with** memory evidence near the limit. Exit 137 alone only means SIGKILL.
- A Spot interruption or node replacement: expected, if the replacement became healthy.

## Check, in order (read-only)
1. Stop reason, exit code, image digest, revision, start/stop times (`aws ecs describe-tasks` or `kubectl describe pod`).
2. The service's events and deployment state: is a rollout in progress or rolling back?
3. That task's own logs, 15 minutes either side of the stop. Quote the decisive lines, with secrets removed.
4. Memory and CPU of the task against its limits, over the hour before the stop.
5. Sibling and replacement tasks: one-off race or every task failing?

## Known false alarms
- Spot interruption with a healthy replacement within minutes: KNOWN-BASELINE; propose nothing.
- Old tasks stopping during a deploy: POST-DEPLOY-NOISE, if the new revision is healthy.

## Fixes to propose (each needs approve)
- Raise the health-check grace period, if startup is slow but succeeds.
- Raise the memory limit, only with OOM evidence.
- Roll back to the previous revision, if every new task fails.
