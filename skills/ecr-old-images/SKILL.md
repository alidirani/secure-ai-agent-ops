---
name: ecr-old-images
description: "Inventory of private ECR images pushed more than 90 days ago"
gate: READ
---

# ecr-old-images · read-only inventory

Lists images older than 90 days. **Older does not mean unused or safe to delete.** Never delete images, change lifecycle policies or log in to the registry.

## Run

```bash
python3 skills/ecr-old-images/scripts/inventory.py --account 111122223333 --region eu-west-1 --confirm-agent-credentials
```

- Uses only the agent's own `AWS_*` environment credentials: shared config, profiles, endpoint overrides and instance metadata are switched off.
- Calls only `sts get-caller-identity`, `ecr describe-repositories` and `ecr describe-images`; anything else is refused. STS must match the given account before ECR is read.
- Exit 0: complete. Exit 2: partial (some pages failed; failures are listed). Exit 1: prerequisite or identity failure. Never report a failed run as an empty inventory.

## How it counts

- Cutoff = now (UTC) minus exactly 90 days; strictly older only.
- Every page of every repository, tagged and untagged; digests merged per repository with their tags.
- Missing, invalid or conflicting push times are "unknown", not "old".
- Throttling or access denied never means zero images: it's reported as partial.

## Reading the result

Push age is not build date, last pull or deployment. Untagged images can still be in use by digest. Multi-arch manifests and their children both appear, so don't add up sizes for a savings estimate; `aws-cost-audit` does that properly. Deleting anything is a separate, approved change.
