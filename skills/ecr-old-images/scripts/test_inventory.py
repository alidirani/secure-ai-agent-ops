"""Synthetic local tests only: all AWS operations replaced by fixtures."""
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch
import inventory as m

ACCOUNT = '000000000000'
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
CUT = NOW - timedelta(days=90)


def image(digest, pushed, tags=None):
    return dict(imageDigest=digest, imagePushedAt=pushed, imageTags=tags or [])


class Fake:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail
    def __call__(self, service, operation, args):
        self.calls.append((service, operation, args))
        if service == 'sts':
            return {'Account': ACCOUNT, 'Arn': 'arn:aws:iam::000000000000:user/SYNTHETIC'}
        if operation == 'describe-repositories':
            if '--next-token' not in args:
                return {'repositories': [{'repositoryName': 'a'}], 'nextToken': 'repo2'}
            if self.fail == 'repos':
                raise RuntimeError('AccessDeniedException')
            return {'repositories': [{'repositoryName': 'b'}]}
        assert 'tagStatus=ANY' in args
        repo = args[args.index('--repository-name') + 1]
        old = (CUT - timedelta(seconds=1)).isoformat()
        if repo == 'b':
            return {'imageDetails': [image('old', old)]}
        if '--next-token' not in args:
            return {'imageDetails': [image('old', old, ['tag1']), image('equal', CUT.isoformat()),
                    image('new', NOW.isoformat())], 'nextToken': 'image2'}
        if self.fail == 'images':
            raise RuntimeError('ThrottlingException')
        return {'imageDetails': [image('old', old, ['tag2']), image('untagged', old)]}


class Tests(unittest.TestCase):
    def test_pagination_boundary_dedup_and_untagged(self):
        fake = Fake()
        r = m.inventory(fake, ACCOUNT, 'us-east-1', NOW)
        self.assertEqual(r['status'], 'complete')
        self.assertEqual(r['old_digest_count'], 3)
        self.assertEqual(r['repositories_completed'], 2)
        self.assertEqual(r['images'][0]['tags'], ['tag1', 'tag2'])
        self.assertEqual(r['images'][1]['tags'], [])
        self.assertEqual(len(fake.calls), 6)
        for service, _, args in fake.calls[1:]:
            self.assertEqual(service, 'ecr')
            self.assertIn('--max-results', args)
    def test_partial_pages_preserved(self):
        for fail, expected in [('repos', 2), ('images', 2)]:
            r = m.inventory(Fake(fail), ACCOUNT, 'us-east-1', NOW)
            self.assertEqual(r['status'], 'partial')
            self.assertEqual(r['old_digest_count'], expected)
            self.assertTrue(r['issues'])
    def test_identity_mismatch_stops_before_ecr(self):
        fake = Fake()
        with self.assertRaises(ValueError):
            m.inventory(fake, '111111111111', 'us-east-1', NOW)
        self.assertEqual(len(fake.calls), 1)
    def test_missing_invalid_conflicting_timestamps(self):
        fake = Fake()
        def call(service, operation, args):
            if operation == 'describe-images':
                return {'imageDetails': [image('missing', None), image('naive', '2020-01-01'),
                    image('conflict', 1), image('conflict', 2), {'imagePushedAt': 1}]}
            return fake(service, operation, args)
        r = m.inventory(call, ACCOUNT, 'us-east-1', NOW)
        self.assertEqual(r['old_digest_count'], 0)
        self.assertEqual(r['status'], 'partial')
        self.assertEqual(len(r['issues']), 8)
    def test_timestamp_utc_and_epoch(self):
        self.assertEqual(m.timestamp('2020-01-01T02:00:00+02:00'), m.timestamp(1577836800))
        for value in [None, True, '2020-01-01', 'bad']:
            with self.assertRaises((ValueError, TypeError)):
                m.timestamp(value)
    def test_repeated_token_is_partial(self):
        def call(service, operation, args):
            if service == 'sts':
                return {'Account': ACCOUNT, 'Arn': 'synthetic'}
            return {'repositories': [], 'nextToken': 'repeat'}
        r = m.inventory(call, ACCOUNT, 'us-east-1', NOW)
        self.assertEqual(r['status'], 'partial')
        self.assertIn('repeated', r['issues'][0]['error'])
    def test_credential_isolation_no_real_credentials(self):
        env = {'AWS_ACCESS_KEY_ID': 'SYNTHETIC',
               'AWS_SECRET_ACCESS_KEY': 'SYNTHETIC', 'AWS_PROFILE': 'other',
               'AWS_ENDPOINT_URL': 'https://invalid.example'}
        clean = m.isolated_env(env)
        self.assertNotIn('AWS_PROFILE', clean)
        self.assertNotIn('AWS_ENDPOINT_URL', clean)
        self.assertEqual(clean['AWS_CONFIG_FILE'], '/dev/null')
        self.assertEqual(clean['AWS_EC2_METADATA_DISABLED'], 'true')
        del env['AWS_SECRET_ACCESS_KEY']
        with self.assertRaises(ValueError):
            m.isolated_env(env)
    def test_runner_allowlist_and_flags_without_execution(self):
        runner = m.aws_runner('us-east-1', {})
        with self.assertRaises(ValueError):
            runner('ecr', 'batch-delete-image', [])
        with patch.object(m.subprocess, 'run') as run:
            run.return_value.returncode = 0
            run.return_value.stdout = '{}'
            runner('sts', 'get-caller-identity', [])
            cmd = run.call_args.args[0]
            self.assertIn('--no-paginate', cmd)
            self.assertIn('us-east-1', cmd)


if __name__ == '__main__':
    unittest.main(verbosity=2)
