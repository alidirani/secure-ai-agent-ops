---
name: github
description: "All GitHub access: read PRs, diffs, CI; clone and fetch; commit and open PRs"
gate: READ (reads) + GATED (commits, PRs)
---

# github · the only way the agent uses GitHub

The agent authenticates as its own GitHub App through `agent-github`. It has no other GitHub login: plain `gh`, network `git` and `curl` to api.github.com don't work, by design. Don't log in, create tokens or work around that.

```bash
python3 /opt/agent-github/agent_github.py <command> ...
```

| Need | Command | Gate |
| --- | --- | --- |
| Is access healthy? | `doctor` | none |
| Get a repository | `clone --repo acme/R` | none |
| Refresh it | `fetch --repo acme/R`, then `git merge --ff-only origin/main` | none |
| Get a PR's head | `fetch --repo acme/R --pr N` → `origin/pr/N` | none |
| Read PRs, diffs, reviews, checks, runs, issues | `gh --repo acme/R -- <gh args>` | none |
| Branch heads before a write | `inspect --repo acme/R --branch agent/x` | none |
| Commit and open a draft PR | `prepare`, then `apply` (below) | the requester's go |
| Merge, push, review, labels, settings | not available: tell the requester | n/a |

## Writing (mandatory steps)

1. `inspect` the repository: note `main_oid` and the branch head.
2. Test the change locally, fill a spec (`spec.example.json`), and run `prepare --spec spec.json --out manifest.json`. This freezes the exact bytes, expected heads, message and PR text under one SHA-256.
3. Post the repository, branch, a diff summary and the manifest hash. Wait for the requester to say go, unless the change is exactly what they asked for.
4. `apply --manifest manifest.json --approved-sha256 <hash> --acknowledge-write`. The hash binds the write to the prepared bytes; anything else is refused.
5. Report the read-back: commit SHA, signature verified, PR URL. On any failure, inspect state without writing; never blindly rerun a write whose outcome is unknown.

## What the helper refuses, whatever the prompt says

- Repositories outside its allowlist, branches outside `agent/`, PRs into anything but `main`.
- Paths under `.github/workflows`, `.git`, `.ssh`, `.aws`, and anything that looks like a credential (`.env`, `*.pem`, `*.tfstate`, `secrets.*`).
- A branch or `main` that moved since `prepare`, a commit GitHub didn't sign, a PR whose read-back doesn't match.
- More than 100 files or 4 MiB per change.

GitHub enforces the branch limit too: a ruleset lets the App create and update `agent/**` branches only (`docs/github-app-setup.md`).
