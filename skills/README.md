# Skills

A skill is a folder the agent reads before a task: what it's for, what it may do, the method, and the exact output format. Runtimes that load Markdown skills (Claude Code, OpenClaw, Hermes and others) use them as they are.

```
<skill>/
  SKILL.md        front matter (name, description, gate) + the method
  references/     playbooks, past incidents, baselines: read only when needed
  scripts/        helpers the method calls, each with its own tests
```

## Rules every skill follows

- **Gate in the name of the file.** Each SKILL.md states `READ` (free) or `GATED` (needs a named human's approval). A `READ` skill never writes, restarts, scales, deletes or posts outside its reply.
- **Evidence before verdicts.** Fetch live state right before answering; say exactly which data is missing rather than guess.
- **No secrets in output.** Never print tokens, keys or credential files; link dashboards instead of pasting sensitive values.
- **Keep SKILL.md short.** Method and format only. Dated evidence goes to `references/incidents/`, one line per incident in its `INDEX.md`; reusable knowledge goes to a playbook.
- **Helpers are allowlisted.** Scripts call only the API operations they list, and refuse anything else.

| Skill | Gate | Does |
| --- | --- | --- |
| [`github`](github/SKILL.md) | READ + GATED writes | every GitHub action, through `agent-github` |
| [`alert-triage`](alert-triage/SKILL.md) | READ | answers an alert in its thread with a 5-section triage |
| [`aws-cost-daily`](aws-cost-daily/SKILL.md) | READ | daily spend, top services, biggest movers |
| [`review-pr`](review-pr/SKILL.md) | READ + GATED posting | one consolidated review of a pull request |
| [`ecr-old-images`](ecr-old-images/SKILL.md) | READ | inventory of images pushed more than 90 days ago |
