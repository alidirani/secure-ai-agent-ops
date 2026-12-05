"""Check cron/jobs.json before the agent's scheduler loads it.

- every job has a unique kebab-case name, a 5-field cron schedule and an explicit timezone
  (a schedule without one silently follows the host's timezone);
- it runs a skill that exists;
- a GATED skill needs "approved_by": scheduled jobs run unattended, so a write must have
  been approved by a named person when the job was added;
- no value looks like a secret.

    python3 cron/validate_jobs.py            # exit 0 when valid
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEYS = {"name", "schedule", "timezone", "skill", "prompt", "deliver_to"}
OPTIONAL = {"enabled", "approved_by"}
FIELD_RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]
SECRET = re.compile(
    r"(AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|xox[abpr]-[\w-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|sk-[A-Za-z0-9_-]{20,})"
)


def valid_field(field: str, low: int, high: int) -> bool:
    for part in field.split(","):
        base, _, step = part.partition("/")
        if step and not (step.isdigit() and int(step) > 0):
            return False
        if base == "*":
            continue
        start, _, end = base.partition("-")
        bounds = [start] + ([end] if end else [])
        if not all(b.isdigit() and low <= int(b) <= high for b in bounds):
            return False
        if end and int(start) > int(end):
            return False
    return True


def valid_cron(expr: str) -> bool:
    fields = expr.split()
    return len(fields) == 5 and all(valid_field(f, lo, hi) for f, (lo, hi) in zip(fields, FIELD_RANGES, strict=True))


def skill_gate(skills_dir: Path, name: str) -> str | None:
    path = skills_dir / name / "SKILL.md"
    if not path.is_file():
        return None
    match = re.search(r"^gate:\s*(.+)$", path.read_text(), re.MULTILINE)
    return match.group(1).strip() if match else ""


def validate(data: object, skills_dir: Path) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict) or set(data) != {"jobs"} or not isinstance(data["jobs"], list):
        return ['the file must be {"jobs": [...]}']
    names: set[str] = set()
    for i, job in enumerate(data["jobs"]):
        where = f"job {i + 1}"
        if not isinstance(job, dict):
            errors.append(f"{where}: must be an object")
            continue
        where = f"job {job.get('name', i + 1)!r}"
        missing, unknown = KEYS - set(job), set(job) - KEYS - OPTIONAL
        if missing:
            errors.append(f"{where}: missing {sorted(missing)}")
        if unknown:
            errors.append(f"{where}: unknown keys {sorted(unknown)}")
        name = job.get("name", "")
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", str(name)):
            errors.append(f"{where}: name must be kebab-case")
        elif name in names:
            errors.append(f"{where}: duplicate name")
        names.add(str(name))
        if not valid_cron(str(job.get("schedule", ""))):
            errors.append(f"{where}: schedule must be a valid 5-field cron expression")
        if not str(job.get("timezone", "")).strip():
            errors.append(f"{where}: timezone must be explicit (for example UTC)")
        if not str(job.get("prompt", "")).strip():
            errors.append(f"{where}: prompt must say what to do")
        if not re.fullmatch(r"slack:#[a-z0-9_-]+|email:[^@\s]+@[^@\s]+", str(job.get("deliver_to", ""))):
            errors.append(f"{where}: deliver_to must be slack:#channel or email:address")
        gate = skill_gate(skills_dir, str(job.get("skill", "")))
        if gate is None:
            errors.append(f"{where}: skill {job.get('skill')!r} does not exist")
        elif "GATED" in gate and not job.get("approved_by") and "READ" not in gate.split("(")[0]:
            errors.append(f"{where}: skill is GATED; add approved_by")
        if SECRET.search(json.dumps(job)):
            errors.append(f"{where}: contains something that looks like a secret")
    return errors


def main(path: Path = ROOT / "cron" / "jobs.json", skills_dir: Path = ROOT / "skills") -> int:
    errors = validate(json.loads(path.read_text()), skills_dir)
    for error in errors:
        print(error, file=sys.stderr)
    if not errors:
        print(f"{path.name}: valid")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
