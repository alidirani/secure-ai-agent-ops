"""The allowlist comes from config; missing or bad config must allow nothing."""

import importlib
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import agent_github as a

GOOD = {
    'org': 'acme',
    'repos': ['backend', 'agent-skills'],
    'branch_prefix': 'agent/',
    'env_file': '/etc/agent-github/agent.env',
    'private_key_file': '/etc/agent-github/app.pem',
    'checkouts_dir': '/var/lib/agent/repos',
}


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.saved = (a.ORG, a.REPOS, a.BRANCH_PREFIX, a.ENV_PATH, a.KEY_PATH, a.CHECKOUTS)
        self.addCleanup(self.restore)

    def restore(self):
        a.ORG, a.REPOS, a.BRANCH_PREFIX, a.ENV_PATH, a.KEY_PATH, a.CHECKOUTS = self.saved

    def test_good_config_sets_the_allowlist(self):
        a.configure(dict(GOOD))
        self.assertEqual(a.REPOS, frozenset({'acme/backend', 'acme/agent-skills'}))
        a.repo_branch('acme/backend', 'agent/fix-typo')
        with self.assertRaises(a.SafeError):
            a.repo_branch('acme/other', 'agent/fix-typo')

    def test_branch_prefix_is_configurable(self):
        a.configure(dict(GOOD, branch_prefix='ops-bot/'))
        a.repo_branch('acme/backend', 'ops-bot/x')
        with self.assertRaises(a.SafeError):
            a.repo_branch('acme/backend', 'agent/x')

    def test_bad_configs_are_refused(self):
        bad = [
            dict(GOOD, extra=True),
            {k: v for k, v in GOOD.items() if k != 'repos'},
            dict(GOOD, org='acme/evil'),
            dict(GOOD, repos=[]),
            dict(GOOD, repos=['..']),
            dict(GOOD, repos=['a/b']),
            dict(GOOD, branch_prefix='main/'),
            dict(GOOD, branch_prefix='agent'),
            dict(GOOD, branch_prefix='Agent/'),
            dict(GOOD, env_file='relative/agent.env'),
            dict(GOOD, checkouts_dir='/var/lib/../root'),
        ]
        for cfg in bad:
            with self.subTest(cfg=cfg), self.assertRaises(a.SafeError):
                a.configure(cfg)

    def test_without_config_nothing_is_allowed(self):
        with patch.dict(os.environ, {'AGENT_GITHUB_CONFIG': '/nonexistent/config.json'}):
            fresh = importlib.reload(a)
            try:
                self.assertFalse(fresh.load_config())
                self.assertEqual(fresh.REPOS, frozenset())
                with self.assertRaises(fresh.SafeError):
                    fresh.repo_branch('acme/backend', 'agent/x')
            finally:
                importlib.reload(a)

    def test_load_config_reads_the_file(self):
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump(GOOD, f)
        self.addCleanup(os.unlink, f.name)
        self.assertTrue(a.load_config(f.name))
        self.assertIn('acme/agent-skills', a.REPOS)


if __name__ == '__main__':
    unittest.main()
