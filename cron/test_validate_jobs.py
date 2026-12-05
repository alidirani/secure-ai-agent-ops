import copy
import tempfile
import unittest
from pathlib import Path

import validate_jobs as v

ROOT = Path(__file__).resolve().parent.parent
JOB = {
    "name": "daily-cost-report",
    "schedule": "0 9 * * *",
    "timezone": "UTC",
    "skill": "aws-cost-daily",
    "prompt": "Report yesterday's spend.",
    "deliver_to": "slack:#ops",
}


class ValidateJobsTest(unittest.TestCase):
    def setUp(self):
        self.skills = Path(tempfile.mkdtemp())
        for name, gate in {"aws-cost-daily": "READ", "deploy": "GATED", "github": "READ (reads) + GATED (writes)"}.items():
            (self.skills / name).mkdir()
            (self.skills / name / "SKILL.md").write_text(f"---\nname: {name}\ngate: {gate}\n---\n")

    def errors(self, *jobs):
        return v.validate({"jobs": list(jobs)}, self.skills)

    def test_committed_jobs_file_is_valid(self):
        self.assertEqual(v.main(ROOT / "cron" / "jobs.json", ROOT / "skills"), 0)

    def test_good_job_passes(self):
        self.assertEqual(self.errors(JOB), [])

    def test_bad_schedules(self):
        for schedule in ("0 9 * *", "60 9 * * *", "0 24 * * *", "*/0 * * * *", "5-1 * * * *", "@daily"):
            with self.subTest(schedule=schedule):
                self.assertTrue(self.errors(dict(JOB, schedule=schedule)))

    def test_good_schedules(self):
        for schedule in ("*/15 * * * *", "0 8-18 * * 1-5", "30 8 * * 0", "0 0 1,15 * *"):
            with self.subTest(schedule=schedule):
                self.assertEqual(self.errors(dict(JOB, schedule=schedule)), [])

    def test_timezone_must_be_explicit(self):
        job = dict(JOB)
        del job["timezone"]
        self.assertTrue(any("timezone" in e for e in self.errors(job)))

    def test_unknown_skill_and_duplicates(self):
        self.assertTrue(any("does not exist" in e for e in self.errors(dict(JOB, skill="nope"))))
        self.assertTrue(any("duplicate" in e for e in self.errors(JOB, copy.deepcopy(JOB))))

    def test_gated_skill_needs_approval(self):
        self.assertTrue(any("approved_by" in e for e in self.errors(dict(JOB, skill="deploy"))))
        self.assertEqual(self.errors(dict(JOB, skill="deploy", approved_by="Jane Doe, 2026-12-01")), [])
        # Read-first skills with gated writes may be scheduled for their read part.
        self.assertEqual(self.errors(dict(JOB, skill="github")), [])

    def test_secrets_are_refused(self):
        token = "ghp_" + "a" * 36
        self.assertTrue(any("secret" in e for e in self.errors(dict(JOB, prompt=f"use {token}"))))

    def test_unknown_keys_and_bad_destination(self):
        self.assertTrue(self.errors(dict(JOB, command="rm -rf /")))
        self.assertTrue(self.errors(dict(JOB, deliver_to="https://example.com/hook")))

    def test_wrong_shape(self):
        self.assertTrue(v.validate([JOB], self.skills))


if __name__ == "__main__":
    unittest.main()
