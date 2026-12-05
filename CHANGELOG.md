# Changelog

## v0.1.0 — 2026-12-05

First release.

- `agent-github`: GitHub App gateway for an AI agent (doctor, read-only gh/clone/fetch, hash-bound prepare/apply with GitHub-signed commits and verified draft PRs), configured by one JSON file; 50 tests.
- GitHub rulesets confining the App to `agent/**` branches and no tags, with a setup and verification guide.
- Skills: github, alert-triage (with playbooks and incident index), review-pr, aws-cost-daily, ecr-old-images (with tests).
- Scheduled jobs as code with a validator (explicit timezone, existing skill, approval for gated skills, no secrets).
- Read-only IAM policy with a deny on everything else; cloud-init host and sandboxed systemd unit; threat model.
