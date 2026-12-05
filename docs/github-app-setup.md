# GitHub App setup

The agent gets its own GitHub App, not a machine user and never a person's token. A machine user would hold a repository role and slip through the same exemptions people need; an App holds only what you grant, its tokens expire within an hour, and its commits are signed by GitHub.

## 1. Create the App (organization settings → GitHub Apps)

| Permission | Level | Why |
| --- | --- | --- |
| Contents | Read and write | commit to `agent/**` branches |
| Pull requests | Read and write | open draft PRs |
| Metadata | Read | required |
| Actions, Checks, Issues, Statuses | Read (optional) | CI and issue reads for reviews |

**Never grant:** Workflows, Administration, Secrets, Variables, Environments, Actions write, Checks or Statuses write, or any organization permission. No webhook is needed.

Install it on **selected repositories only**. Put the App's Client ID (and optionally the installation ID) in the env file and the private key at the configured path, both `0600` and owned by the agent user. `agent_github.py doctor` checks all of it and reports, per allowlisted repository, whether the App can see it.

## 2. Confine the App with organization rulesets

Import [`github/ruleset-agent-branches-only.json`](../github/ruleset-agent-branches-only.json) (Settings → Rules → Rulesets → Import):

- **Target:** every branch (`~ALL`) except `refs/heads/agent/**/*`. Include `~ALL`, not `~DEFAULT_BRANCH`: with the default branch only, every other branch stays open to the App.
- **Rules:** restrict creation, update and deletion; block force pushes.
- **Exempt:** organization admins, the Admin/Maintain/Write repository roles, and Dependabot. People keep working as before; the App is not on the list, so it can write only to `agent/**`.

Import [`github/ruleset-agent-no-tags.json`](../github/ruleset-agent-no-tags.json) too, so the App can't create tags (which often trigger deploys).

Add any other bot that pushes branches (Renovate, a release bot) to both lists, or it will be blocked as well.

## 3. Prove it, with the App's own token

| Try | Expected |
| --- | --- |
| Create `agent/ruleset-test` | 201 |
| Create `feature/x` | 422 |
| Create a tag | 422 |
| Update or delete a branch a person created | 422 |
| Commit through `agent_github.py apply` | commit shows **Verified** |

The `feature/x` refusal is the important one: it proves the role exemptions don't cover the App, which GitHub's documentation doesn't state outright.

## The gap no ruleset closes

Contents write also lets the App create and delete **Releases**. If a workflow deploys on `release: published`, deleting and re-publishing a release would redeploy that version. Close it in the workflow: require a GitHub environment with reviewers for production deploys, or refuse the agent as publisher:

```yaml
if: github.actor != 'your-agent[bot]'
```
