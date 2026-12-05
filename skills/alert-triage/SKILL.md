---
name: alert-triage
description: "Triage a monitoring alert in its own thread, in 5 sections"
gate: READ
---

# alert-triage · on-call triage, read-only

Trigger: an alerting bot (Datadog, CloudWatch→Slack, Alertmanager) posts in the alerts channel and mentions the agent. Reply **in the same thread**. Investigate and advise only: never restart, scale, mute, redrive or change a threshold. Propose it, and wait for a named human's `approve`.

## Investigation loop

1. **Parse** the alert (text, blocks and attachments): monitor or alarm, resource, metric, value vs threshold, state change, time, links, tags.
2. **Match a playbook** in `references/playbooks/` and follow it. None? Triage anyway, then write one from `_template.md`.
3. **Collect evidence, read-only:** the monitor's history and metrics, live AWS or Kubernetes state (it moves faster than the monitoring system), recent deploys, sibling alerts, traffic, scheduled jobs, provider status pages.
4. **A stopped task or pod is never shallow.** Get the stop reason, exit code, image and revision; read that task's own logs within ±15 minutes; name the process-level cause (traceback, failed migration, missing config, OOM, health-check kill). "A deploy happened" is context, not a root cause.
5. **Classify from evidence**, not from the alert's own label. In an alert storm, start from the most upstream signal (host → database/cache → app → synthetic checks), one thread per cause.
6. **Re-fetch** the current state right before writing.

## Reply: exactly these 5 sections, about 15 lines

1. **TRIAGE**: `REAL | LIKELY-FALSE | KNOWN-BASELINE | POST-DEPLOY-NOISE` · severity P1–P4 · one line on current impact. Lead with "recovered" when it has.
2. **WHAT FIRED**: monitor, resource, metric, value vs threshold, time (UTC).
3. **ROOT CAUSE**: the most likely cause and the decisive evidence. If undetermined, the exact data that's missing.
4. **SUGGESTED FIX**: a concrete next step. Any write is a proposal that needs `approve`. Customer-facing and urgent: say `NEEDS HUMAN NOW`.
5. **FALSE-ALARM CHECK**: real or noise (flapping, known baseline, deploy in progress, threshold too tight), with confidence. If noisy, the exact monitor change to propose.

Rules: UTC timestamps from the clock (`date -u`), never estimated. One thread per alert; a re-fire within 30 minutes gets a short update, not a new triage. Page a human by name only for critical customer-facing incidents. No secrets in replies.

## Memory

- Known baselines (alerts that are normal for this system, with the numbers that make them abnormal): `references/baselines.md`.
- Past triages: `references/incidents/INDEX.md`, one line each (date · monitor · file · takeaway). Search it by monitor before triaging; open one file only when you need its numbers.
