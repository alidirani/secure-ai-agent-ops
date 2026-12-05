---
name: review-pr
description: "One consolidated review of a pull request, including bot reviewers and CI"
gate: READ (analysis) + GATED (posting to GitHub)
---

# review-pr · read-only analysis, gated posting

All GitHub reads go through the `github` skill (`agent_github.py gh --repo acme/R -- ...`).

## Before any verdict (mandatory)

1. **The PR**: `pr view N --json title,body,files,additions,deletions,commits,headRefOid,baseRefOid,mergeStateStatus,isDraft,reviews,latestReviews`.
2. **The diff**: `pr diff N`. For anything non-trivial, `fetch --repo acme/R --pr N` and read the code at `origin/pr/N`.
3. **Every reviewer's comments**, bots included: review summaries, inline comments (`api repos/{owner}/{repo}/pulls/N/comments --paginate`), and the conversation (`api repos/{owner}/{repo}/issues/N/comments --paginate`). If one read is blocked, use another and say so. A failed read is not proof that there were no comments.
4. **New commits since the last review**: SHA, title, and whether they fix earlier blockers.
5. **CI**: `pr checks N`, or the head commit's status. If CI isn't visible to the agent, say so. Never claim it passed.

## Verdict

Correctness and risk first, then tests, then style. Agree or disagree with each bot finding, with the reason. End with approve / request changes / comment, the head SHA you reviewed, and anything you couldn't see.

For a re-review, re-test each earlier finding as an acceptance criterion: search the new head for the exact token or shape, and report the result even when it's zero matches.

## Posting is a write

Deliver the review in chat. Post it on the PR only when the requester asks; if the helper can't post that kind of review, say so. Never use another route.

## Local checks

Clone into a fresh temporary folder, run only targeted tests, report the exact commands and real outcomes, and delete the folder afterwards (and say you did). If the environment can't run the tests, say why; never invent results.
