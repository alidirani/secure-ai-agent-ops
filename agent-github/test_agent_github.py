"""Offline tests: all GitHub transport and credential reads mocked; no real secrets."""
# The allowlist and paths a deployment would load from its config file.
TEST_CONFIG = {'org': 'acme', 'repos': ['backend', 'mobile', 'agent-skills'], 'branch_prefix': 'agent/',
               'env_file': '/etc/agent-github/agent.env', 'private_key_file': '/etc/agent-github/app.pem',
               'checkouts_dir': '/var/lib/agent/repos'}
import base64
import contextlib
from datetime import datetime, timezone
from email.utils import formatdate
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import agent_github as a

a.configure(TEST_CONFIG)
ORIGINAL_REQUEST = a.Transport.request
ORIGINAL_CREDENTIALS = a.credentials
MAIN = 'a' * 40
HEAD = 'b' * 40
REPO = 'acme/backend'
HERE = Path(__file__).resolve().parent
INSTALL = {'id': 456, 'account': {'login': 'acme'}, 'suspended_at': None, 'repository_selection': 'selected',
           'permissions': {'contents': 'write', 'pull_requests': 'write', 'issues': 'read', 'metadata': 'read', 'administration': 'write'}}


def spec():
    return {'repo': REPO, 'branch': 'agent/test', 'main_oid': MAIN,
            'expected_head_oid': MAIN, 'create_branch': True,
            'message': {'headline': 'test: change files', 'body': ''},
            'additions': [{'path': 'docs/a.txt', 'contents': base64.b64encode(b'hello').decode()},
                          {'path': 'assets/picture.bin', 'contents': base64.b64encode(bytes(range(256))).decode()}],
            'deletions': [{'path': 'docs/old.txt'}, {'path': 'docs/other.txt'}],
            'pr': {'title': 'Test', 'body': 'Test plan', 'draft': True, 'base': 'main'}}


class FakeTransport:
    def __init__(self):
        self.calls = []
        self.head = MAIN
        self.sig_valid = True
        self.rest_valid = True
        self.conflict = False
        self.pr_bad = False
        self.pr_payload = None

    def request(self, method, path, token=None, payload=None):
        self.calls.append((method, path, payload))
        if path.endswith('/git/ref/heads/main'):
            return {'object': {'sha': MAIN}}, {}
        if '/git/ref/heads/agent%2Ftest' in path:
            return {'object': {'sha': self.head}}, {}
        if path.endswith('/git/refs'):
            return {'ref': payload['ref'], 'object': {'sha': MAIN}}, {}
        if '/compare/main...' in path:
            return {'base_commit': {'sha': MAIN}, 'merge_base_commit': {'sha': MAIN},
                    'behind_by': 0, 'ahead_by': int(self.head != MAIN),
                    'status': 'identical' if self.head == MAIN else 'ahead',
                    'commits': [] if self.head == MAIN else [{'sha': HEAD}],
                    'files': [] if self.head == MAIN else [{'filename': 'docs/a.txt'}]}, {}
        if path == '/graphql':
            if payload['query'] == a.COMMIT:
                if self.conflict:
                    return {'errors': [{'message': 'sensitive server error'}]}, {}
                self.head = HEAD
                return {'data': {'createCommitOnBranch': {'commit': {'oid': HEAD}}}}, {}
            return {'data': {'repository': {'object': {'oid': HEAD, 'signature': {
                'isValid': self.sig_valid, 'state': 'VALID', 'wasSignedByGitHub': True}}}}}, {}
        if path.endswith('/commits/' + HEAD):
            return {'sha': HEAD, 'commit': {'verification': {'verified': self.rest_valid, 'reason': 'valid'}}}, {}
        if path.endswith('/pulls'):
            self.pr_payload = payload
            return {'number': 12}, {}
        if path.endswith('/pulls/12'):
            p = self.pr_payload
            return {'number': 12, 'title': p['title'], 'body': p['body'], 'draft': p['draft'], 'state': 'open',
                    'head': {'ref': 'agent/test', 'sha': HEAD, 'repo': {'full_name': REPO}},
                    'base': {'ref': 'develop' if self.pr_bad else 'main', 'sha': MAIN, 'repo': {'full_name': REPO}}}, {}
        raise AssertionError('Unexpected mocked endpoint')


class Tests(unittest.TestCase):
    def setUp(self):
        # A missed mock must fail, not reach the network or actual profile credentials.
        self.net = patch.object(a.Transport, 'request', side_effect=AssertionError('Real network forbidden'))
        self.creds = patch.object(a, 'credentials', side_effect=AssertionError('Real credentials forbidden'))
        self.net.start(); self.creds.start()
        self.addCleanup(self.net.stop); self.addCleanup(self.creds.stop)

    def flow(self, t=None, s=None):
        t = t or FakeTransport()
        return a.apply(a.Client(REPO, 'synthetic-token', t, time.time() + 600), s or spec())

    def test_successful_multifile_flow_and_verification(self):
        t = FakeTransport()
        out = self.flow(t)
        self.assertEqual(out['commit'], HEAD)
        self.assertEqual(out['pr'], 12)
        commit = next(x[2]['variables']['input'] for x in t.calls if x[1] == '/graphql' and x[2]['query'] == a.COMMIT)
        self.assertEqual(commit['expectedHeadOid'], MAIN)
        self.assertEqual(commit['fileChanges'], {'additions': spec()['additions'], 'deletions': spec()['deletions']})
        self.assertEqual(base64.b64decode(commit['fileChanges']['additions'][1]['contents']), bytes(range(256)))
        self.assertEqual(t.pr_payload['base'], 'main')
        self.assertIs(t.pr_payload['draft'], True)
        self.assertTrue(any(x[1].endswith('/pulls/12') for x in t.calls))

    def test_allowlist(self):
        for r in a.REPOS:
            a.repo_branch(r, 'agent/test')
        for r in ('attacker/backend', 'acme/other', REPO + '/..'):
            with self.assertRaises(a.SafeError): a.repo_branch(r, 'agent/test')

    def test_branch_restrictions(self):
        for b in ('main', 'ad/test', 'refs/heads/agent/x', 'agent/', 'agent/../x', 'agent/a.lock', 'agent/a//b', 'agent/.hidden', 'agent/a/', 'bot/x'):
            with self.subTest(b=b), self.assertRaises(a.SafeError): a.repo_branch(REPO, b)

    def test_path_rejection(self):
        for p in ('../x', '/x', 'a//b', 'a/./b', 'x\\y', '.git/config', '.env', '.env.example', 'dir/.ENV.prod', '.github/workflows/a.yml', 'key.pem', '.aws/config', '.npmrc', 'foo/credentials.json', 'x/secrets.yaml', 'terraform.tfstate', 'a\nfile', 'foo/ bar'):
            with self.subTest(p=p), self.assertRaises(a.SafeError): a.file_path(p)

    def test_duplicate_and_parent_conflicts(self):
        for path in ('docs/a.txt', 'DOCS/A.TXT', 'docs'):
            s = spec(); s['deletions'].append({'path': path})
            with self.assertRaises(a.SafeError): a.validate(s)

    def test_base64_reject(self):
        s = spec(); s['additions'][0]['contents'] = 'not base64!'
        with self.assertRaises(a.SafeError): a.validate(s)

    def test_main_only_pr(self):
        s = spec(); s['pr']['base'] = 'develop'
        with self.assertRaises(a.SafeError): self.flow(s=s)

    def test_new_branch_main_only(self):
        s = spec(); s['expected_head_oid'] = HEAD
        with self.assertRaises(a.SafeError): a.validate(s)

    def test_manifest_and_ack_binding(self):
        m = a.prepare(spec())
        self.assertEqual(a.approved(m, m['sha256'], True), spec())
        with self.assertRaises(a.SafeError): a.approved(m, m['sha256'], False)
        with self.assertRaises(a.SafeError): a.approved(m, '0' * 64, True)
        m['spec']['pr']['title'] = 'unapproved change'
        with self.assertRaises(a.SafeError): a.approved(m, m['sha256'], True)

    def test_prepare_explicit_draft_defaults(self):
        s = spec(); del s['pr']['draft']; del s['pr']['base']
        m = a.prepare(s)
        self.assertIs(m['spec']['pr']['draft'], True)
        self.assertEqual(m['spec']['pr']['base'], 'main')

    def test_expected_head_concurrency_failure_no_retry(self):
        t = FakeTransport(); t.conflict = True
        with self.assertRaises(a.SafeError): self.flow(t)
        self.assertFalse(any(x[1].endswith('/pulls') for x in t.calls))
        self.assertEqual(sum(x[1] == '/graphql' for x in t.calls), 1)

    def test_precommit_head_conflict(self):
        t = FakeTransport(); t.head = HEAD
        with self.assertRaises(a.SafeError): self.flow(t)
        self.assertFalse(any(x[1] == '/graphql' for x in t.calls))

    def test_signature_failure_halts_pr(self):
        for attr in ('sig_valid', 'rest_valid'):
            t = FakeTransport(); setattr(t, attr, False)
            with self.assertRaises(a.SafeError): self.flow(t)
            self.assertFalse(any(x[1].endswith('/pulls') for x in t.calls))

    def test_pr_readback_mismatch(self):
        t = FakeTransport(); t.pr_bad = True
        with self.assertRaises(a.SafeError): self.flow(t)
        self.assertEqual(sum(x[0] == 'POST' and x[1].endswith('/pulls') for x in t.calls), 1)

    def check_pr_body_readback(self, expected, fields, accepted):
        class BodyReadback(FakeTransport):
            def request(self, method, path, token=None, payload=None):
                out, headers = super().request(method, path, token, payload)
                if method == 'GET' and path.endswith('/pulls/12'):
                    del out['body']
                    out.update(fields)
                return out, headers
        s = spec(); s['pr']['body'] = expected
        t = BodyReadback()
        if accepted:
            self.assertEqual(self.flow(t, s)['pr'], 12)
        else:
            with self.assertRaisesRegex(a.SafeError, 'PR readback mismatch'):
                self.flow(t, s)
            # Verification failure must stop immediately, never replay writes.
            self.assertEqual(t.calls[-1][:2], ('GET', '/repos/' + REPO + '/pulls/12'))
        self.assertEqual(t.pr_payload['body'], expected)
        # The signature verification query also uses POST but is read-only.
        writes = [x for x in t.calls if x[0] == 'POST' and not (
            x[1] == '/graphql' and x[2]['query'] == a.VERIFY)]
        self.assertEqual([x[1] for x in writes], [
            '/repos/' + REPO + '/git/refs', '/graphql', '/repos/' + REPO + '/pulls'])
        self.assertEqual(writes[1][2]['query'], a.COMMIT)

    def test_empty_pr_body_accepts_only_null_or_empty(self):
        for body in (None, ''):
            with self.subTest(body=body):
                self.check_pr_body_readback('', {'body': body}, True)
        for fields in ({}, {'body': False}, {'body': 0}, {'body': []},
                       {'body': {}}, {'body': ' '}, {'body': 'unexpected'}):
            with self.subTest(fields=fields):
                self.check_pr_body_readback('', fields, False)

    def test_nonempty_pr_body_mismatches_fail_without_repeated_writes(self):
        for expected in ('Test plan', ' '):
            for fields in ({}, {'body': None}, {'body': ''}, {'body': 'different'},
                           {'body': expected + '\n'}):
                with self.subTest(expected=expected, fields=fields):
                    self.check_pr_body_readback(expected, fields, False)
        self.check_pr_body_readback('Test plan', {'body': 'Test plan'}, True)

    def test_null_pr_body_does_not_relax_other_readback_fields(self):
        for field, value in (('title', None), ('draft', False), ('state', 'closed'),
                             ('number', 13), ('base', {}), ('head', {})):
            with self.subTest(field=field):
                self.check_pr_body_readback('', {'body': None, field: value}, False)

    def test_update_without_duplicate_pr(self):
        s = spec(); s['create_branch'] = False; s['pr'] = None
        t = FakeTransport(); self.flow(t, s)
        self.assertFalse(any(x[1].endswith(('/git/refs', '/pulls')) for x in t.calls))

    def test_clock_skew_and_missing_date(self):
        now = time.time()
        a.check_clock({'Date': formatdate(now, usegmt=True)}, now, now + .1)
        for headers in ({'Date': formatdate(now - 360, usegmt=True)}, {}, {'Date': formatdate(now, usegmt=True), 'Age': '2'}):
            with self.assertRaises(a.SafeError): a.check_clock(headers, now, now + .1)
        with self.assertRaises(a.SafeError): a.check_clock({'Date': formatdate(now, usegmt=True)}, now, now + 11)

    def test_clock_fail_before_credentials(self):
        class Clock:
            def request(self, *args):
                return {}, {'Date': formatdate(time.time() - 360, usegmt=True)}
        with self.assertRaises(a.SafeError): a.authenticate(REPO, transport=Clock())
        a.credentials.assert_not_called()

    def test_permission_scoping(self):
        self.assertEqual(a.token_permissions(), {'contents': 'read'})
        self.assertEqual(a.token_permissions(True), {'contents': 'write'})
        self.assertEqual(a.token_permissions(True, True), {'contents': 'write', 'pull_requests': 'write'})

    def test_auth_scoped_request_and_memory_window(self):
        class Auth:
            def __init__(self): self.calls = []
            def request(self, method, path, token=None, payload=None):
                self.calls.append((method, path, payload))
                if method == 'HEAD': return {}, {'Date': formatdate(time.time(), usegmt=True)}
                if path == '/orgs/acme/installation': return INSTALL, {}
                return {'token': 'fake-installation-token', 'permissions': {'contents': 'write', 'metadata': 'read'},
                        'repository_selection': 'selected', 'repositories': [{'full_name': REPO}],
                        'expires_at': datetime.fromtimestamp(time.time() + 3600, timezone.utc).isoformat()}, {}
        t = Auth()
        with patch.object(a, 'credentials', return_value=('123', '456', b'fake-key')), patch('jwt.encode', return_value='fake-jwt'):
            c = a.authenticate(REPO, True, transport=t)
        self.assertEqual(t.calls[1][:2], ('GET', '/orgs/acme/installation'))
        self.assertEqual(t.calls[2][1:], ('/app/installations/456/access_tokens', {'repositories': ['backend'], 'permissions': {'contents': 'write'}}))
        self.assertLessEqual(c.deadline, time.time() + 600)
        c.close(); self.assertIsNone(c._token)

    def test_secret_redaction(self):
        sink = io.StringIO()
        with patch.object(a, 'run', side_effect=RuntimeError('ghs_FAKE_TOKEN PRIVATE KEY sensitive body')), contextlib.redirect_stderr(sink):
            self.assertEqual(a.main([]), 1)
        self.assertNotIn('FAKE_TOKEN', sink.getvalue())
        self.assertNotIn('PRIVATE KEY', sink.getvalue())
        self.assertNotIn('sensitive body', sink.getvalue())

    def test_graphql_errors_are_redacted(self):
        t = FakeTransport(); t.conflict = True
        with self.assertRaises(a.SafeError) as err: self.flow(t)
        self.assertNotIn('sensitive server error', str(err.exception))

    def test_secure_files_modes_symlinks_and_ownership(self):
        with tempfile.TemporaryDirectory(dir=HERE) as d:
            p = Path(d) / 'synthetic'; p.write_bytes(b'not a credential'); p.chmod(0o600)
            self.assertEqual(a.secure_read(str(p)), b'not a credential')
            p.chmod(0o644)
            with self.assertRaises(a.SafeError): a.secure_read(str(p))
            p.chmod(0o600)
            link = Path(d) / 'link'; link.symlink_to(p)
            with self.assertRaises(OSError): a.secure_read(str(link))
            alias = Path(d) / 'alias'; os.link(p, alias)
            with self.assertRaises(a.SafeError): a.secure_read(str(p))

    def test_offline_cli_prepare_and_hash(self):
        with tempfile.TemporaryDirectory(dir=HERE) as d:
            inp = Path(d) / 'spec.json'; out = Path(d) / 'manifest.json'
            inp.write_text(json.dumps(spec()))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(a.main(['prepare', '--spec', str(inp), '--out', str(out)]), 0)
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            m = json.loads(out.read_text())
            self.assertEqual(m['sha256'], a.digest(spec()))
            a.credentials.assert_not_called()

    def test_cli_ack_before_auth(self):
        with tempfile.TemporaryDirectory(dir=HERE) as d:
            p = Path(d) / 'manifest.json'; p.write_text(json.dumps(a.prepare(spec())))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(a.main(['apply', '--manifest', str(p), '--approved-sha256', a.digest(spec())]), 1)
            a.credentials.assert_not_called()

    def test_scope_response_overprivilege_rejected(self):
        for change in ({'permissions': {'contents': 'write', 'administration': 'write'}},
                       {'repositories': [{'full_name': REPO}, {'full_name': 'acme/mobile'}]},
                       {'repositories': []}, {'repository_selection': 'all'}):
            class Auth:
                def request(self, method, path, token=None, payload=None):
                    if method == 'HEAD': return {}, {'Date': formatdate(time.time(), usegmt=True)}
                    if path == '/orgs/acme/installation': return INSTALL, {}
                    result = {'token': 'fake-token', 'permissions': {'contents': 'write'},
                              'repositories': [{'full_name': REPO}],
                              'expires_at': datetime.fromtimestamp(time.time() + 3600, timezone.utc).isoformat()}
                    result.update(change)
                    return result, {}
            with patch.object(a, 'credentials', return_value=('123', '456', b'fake-key')), patch('jwt.encode', return_value='fake-jwt'):
                with self.assertRaises(a.SafeError): a.authenticate(REPO, True, transport=Auth())

    def test_exact_signature_properties(self):
        for change in ({'oid': MAIN}, {'signature': {'isValid': True, 'state': 'INVALID', 'wasSignedByGitHub': True}},
                       {'signature': {'isValid': True, 'state': 'VALID', 'wasSignedByGitHub': False}}):
            class Bad(FakeTransport):
                def request(self, method, path, token=None, payload=None):
                    out, headers = super().request(method, path, token, payload)
                    if path == '/graphql' and payload['query'] == a.VERIFY:
                        out['data']['repository']['object'].update(change)
                    return out, headers
            t = Bad()
            with self.assertRaises(a.SafeError): self.flow(t)
            self.assertFalse(any(x[1].endswith('/pulls') for x in t.calls))

    def test_exact_rest_commit_and_reason(self):
        for change in ({'sha': MAIN}, {'commit': {'verification': {'verified': True, 'reason': 'unsigned'}}}):
            class Bad(FakeTransport):
                def request(self, method, path, token=None, payload=None):
                    out, headers = super().request(method, path, token, payload)
                    if '/commits/' in path: out.update(change)
                    return out, headers
            t = Bad()
            with self.assertRaises(a.SafeError): self.flow(t)
            self.assertFalse(any(x[1].endswith('/pulls') for x in t.calls))

    def test_main_movement_prevents_writes(self):
        class Bad(FakeTransport):
            def request(self, method, path, token=None, payload=None):
                out, headers = super().request(method, path, token, payload)
                if path.endswith('/heads/main'): out['object']['sha'] = HEAD
                return out, headers
        t = Bad()
        with self.assertRaises(a.SafeError): self.flow(t)
        self.assertFalse(any(x[0] == 'POST' for x in t.calls))

    def test_branch_readback_failure_halts_pr(self):
        class Bad(FakeTransport):
            def request(self, method, path, token=None, payload=None):
                out, headers = super().request(method, path, token, payload)
                if '/commits/' in path: self.head = MAIN
                return out, headers
        t = Bad()
        with self.assertRaises(a.SafeError): self.flow(t)
        self.assertFalse(any(x[1].endswith('/pulls') for x in t.calls))

    def test_http_failure_no_retry_or_secret_echo(self):
        from urllib.error import HTTPError
        t = a.Transport()
        failure = HTTPError('https://api.github.com/private', 422, 'fake-secret-body', {}, None)
        with patch.object(t.opener, 'open', side_effect=failure) as op:
            # Invoke the original implementation despite the global network guard;
            # opener is itself mocked, so no socket can be opened.
            with self.assertRaises(a.SafeError) as err:
                ORIGINAL_REQUEST(t, 'POST', '/graphql', 'synthetic-token', {'query': 'mutation'})
            self.assertEqual(op.call_count, 1)
            self.assertNotIn('fake-secret-body', str(err.exception))
            self.assertNotIn('synthetic-token', str(err.exception))

    def test_redirect_refused(self):
        with self.assertRaises(a.SafeError):
            a.NoRedirect().redirect_request(None, None, 302, 'redirect', {}, 'https://evil.invalid')

    def test_unknown_fields_rejected(self):
        s = spec(); s['force'] = True
        with self.assertRaises(a.SafeError): a.validate(s)

    def test_clone_fetch_inputs_rejected_before_credentials(self):
        with tempfile.TemporaryDirectory(dir=HERE) as d:
            root = os.path.realpath(d); os.mkdir(os.path.join(root, 'plain'))
            with patch.object(a, 'CHECKOUTS', root), patch.object(a.subprocess, 'run', side_effect=AssertionError('git must not run')):
                for argv in (['clone', '--repo', 'acme/other'], ['clone', '--repo', REPO, '--dest', '../x'],
                             ['clone', '--repo', REPO, '--dest', 'a/b'], ['clone', '--repo', REPO, '--dest', 'plain'],
                             ['fetch', '--repo', REPO, '--dest', 'plain'], ['fetch', '--repo', REPO, '--dest', 'missing']):
                    with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                        self.assertEqual(a.main(argv), 1)
            a.credentials.assert_not_called()

    def test_git_env_header_only_no_ambient_credentials(self):
        with patch.dict(os.environ, {'GITHUB_TOKEN': 'ambient-token', 'GIT_ASKPASS': '/bin/echo', 'HTTPS_PROXY': 'http://proxy.invalid'}):
            env = a.git_env('synthetic-token')
        cfg = {env['GIT_CONFIG_KEY_%d' % i]: env['GIT_CONFIG_VALUE_%d' % i] for i in range(int(env['GIT_CONFIG_COUNT']))}
        self.assertEqual(cfg['http.https://github.com/.extraheader'], 'Authorization: Basic ' + base64.b64encode(b'x-access-token:synthetic-token').decode())
        self.assertEqual((cfg['credential.helper'], cfg['core.hooksPath'], cfg['http.followRedirects']), ('', os.devnull, 'false'))
        self.assertEqual((env['GIT_CONFIG_GLOBAL'], env['GIT_CONFIG_NOSYSTEM'], env['GIT_TERMINAL_PROMPT'], env['GIT_ALLOW_PROTOCOL']), (os.devnull, '1', '0', 'https'))
        self.assertFalse({'GITHUB_TOKEN', 'GIT_ASKPASS', 'HTTPS_PROXY', 'HOME'} & set(env))
        self.assertNotIn('http.https://github.com/.extraheader', a.git_env().values())

    def test_clone_then_fetch_keep_token_out_of_argv_and_config(self):
        calls = []
        def fake_git(argv, cwd=None, env=None, **kw):
            calls.append((argv, env))
            if argv[1] == 'clone':
                os.makedirs(os.path.join(argv[-1], '.git')); Path(argv[-1], '.git', 'config').write_text('[remote "origin"]\n')
            out = {'config': 'https://github.com/' + REPO + '.git', 'rev-parse': MAIN}.get(argv[1], '')
            return a.subprocess.CompletedProcess(argv, 0, out.encode(), b'')
        c = a.Client(REPO, 'synthetic-token', FakeTransport(), time.time() + 600)
        with tempfile.TemporaryDirectory(dir=HERE) as d:
            root = os.path.realpath(d)
            with patch.object(a, 'CHECKOUTS', root), patch.object(a.subprocess, 'run', side_effect=fake_git):
                out = a.clone_or_fetch(c, a.checkout_path(REPO, None, True), 'clone')
                self.assertEqual(out, {'repo': REPO, 'path': os.path.join(root, 'backend'), 'head': MAIN, 'origin_main': MAIN})
                a.clone_or_fetch(c, a.checkout_path(REPO, None, False), 'fetch')
                self.assertTrue(all('synthetic-token' not in ' '.join(argv) for argv, _ in calls))
                self.assertEqual([argv[1] for argv, env in calls if 'http.https://github.com/.extraheader' in env.values()], ['clone', 'fetch'])
                out_pr = a.clone_or_fetch(c, a.checkout_path(REPO, None, False), 'fetch', 7)
                self.assertEqual((out_pr['pr_ref'], out_pr['pr_head']), ('origin/pr/7', MAIN))
                self.assertIn(['git', 'fetch', '--no-recurse-submodules', 'origin', '+refs/pull/7/head:refs/remotes/origin/pr/7'], [argv for argv, _ in calls])
                self.assertTrue(all('synthetic-token' not in ' '.join(argv) for argv, _ in calls))
                sink = io.StringIO()
                with contextlib.redirect_stderr(sink):
                    self.assertEqual(a.main(['fetch', '--repo', REPO, '--pr', '0']), 1)
                a.credentials.assert_not_called()
                Path(out['path'], '.git', 'config').write_text('extraheader = synthetic-token')
                with self.assertRaises(a.SafeError): a.clone_or_fetch(c, out['path'], 'fetch')

    def test_fetch_origin_mismatch_and_git_failure_are_safe(self):
        c = a.Client(REPO, 'synthetic-token', FakeTransport(), time.time() + 600)
        with tempfile.TemporaryDirectory(dir=HERE) as d:
            path = os.path.join(os.path.realpath(d), 'backend'); os.makedirs(os.path.join(path, '.git'))
            other = lambda argv, **kw: a.subprocess.CompletedProcess(argv, 0, b'https://github.com/acme/other.git', b'')
            with patch.object(a.subprocess, 'run', side_effect=other) as run, self.assertRaises(a.SafeError):
                a.clone_or_fetch(c, path, 'fetch')
            self.assertEqual(run.call_count, 1)  # origin read only; no authenticated fetch
            fail = lambda argv, **kw: a.subprocess.CompletedProcess(argv, 128, b'', b'fatal: synthetic-detail The requested URL returned error: 403')
            with patch.object(a.subprocess, 'run', side_effect=fail), self.assertRaises(a.SafeError) as err:
                a.clone_or_fetch(c, os.path.join(os.path.realpath(d), 'fresh'), 'clone')
            self.assertIn('HTTP 403', str(err.exception)); self.assertNotIn('synthetic-detail', str(err.exception))


    def test_credentials_client_id_or_app_id_and_optional_installation(self):
        def creds(env):
            files = {a.ENV_PATH: env.encode(), a.KEY_PATH: b'fake-key', '/k/other.pem': b'other-key'}
            with patch.object(a, 'secure_read', side_effect=lambda p: files[p]):
                return ORIGINAL_CREDENTIALS()
        self.assertEqual(creds('AGENT_GITHUB_CLIENT_ID=Iv23liFAKE\nAGENT_GITHUB_APP_ID=123\n'), ('Iv23liFAKE', None, b'fake-key'))
        self.assertEqual(creds('AGENT_GITHUB_APP_ID=123\nAGENT_GITHUB_INSTALLATION_ID=456\nAGENT_GITHUB_PRIVATE_KEY_PATH=/k/other.pem\n'), ('123', '456', b'other-key'))
        self.assertEqual(creds('AGENT_GITHUB_APP_ID=Iv1.abc123\n')[0], 'Iv1.abc123')
        for env in ('', 'AGENT_GITHUB_APP_ID=abc\n', 'AGENT_GITHUB_CLIENT_ID=Iv1 x\n', 'AGENT_GITHUB_APP_ID=1\nAGENT_GITHUB_INSTALLATION_ID=x1\n'):
            with self.assertRaises(a.SafeError): creds(env)

    def test_jwt_claims_installation_lookup_and_hints(self):
        claims = {}
        def encode(payload, key, algorithm):
            claims.update(payload, alg=algorithm); return 'fake-jwt'
        def auth(inst=INSTALL, configured=None, status=None):
            class T:
                def request(self, method, path, token=None, payload=None):
                    if method == 'HEAD': return {}, {'Date': formatdate(time.time(), usegmt=True)}
                    if status:
                        e = a.SafeError('GitHub HTTP %d' % status); e.status = status; raise e
                    if path == '/orgs/acme/installation': return inst, {}
                    raise AssertionError('token request reached')
            with patch.object(a, 'credentials', return_value=('Iv23liFAKE', configured, b'fake-key')), patch('jwt.encode', side_effect=encode):
                a.authenticate(REPO, transport=T())
        with self.assertRaises(AssertionError): auth()
        self.assertEqual((claims['iss'], claims['alg'], claims['exp'] - claims['iat']), ('Iv23liFAKE', 'RS256', 600))
        self.assertLessEqual(claims['exp'] - time.time(), 540)
        for kw, msg in (({'configured': '999'}, 'does not match'), ({'inst': dict(INSTALL, account={'login': 'other'})}, 'missing or suspended'),
                        ({'inst': dict(INSTALL, suspended_at='2026-01-01')}, 'missing or suspended'),
                        ({'status': 401}, 'rejected the App JWT'), ({'status': 404}, 'installation not found')):
            with self.assertRaises(a.SafeError) as err: auth(**kw)
            self.assertIn(msg, str(err.exception))

    def test_read_all_permissions_follow_installation(self):
        self.assertEqual(a.read_permissions(INSTALL), {'contents': 'read', 'pull_requests': 'read', 'issues': 'read'})
        with self.assertRaises(a.SafeError): a.read_permissions({'permissions': {'issues': 'write'}})

    def test_gh_args_read_only_and_pinned(self):
        for ok in (['pr', 'view', '12', '--json', 'title'], ['pr', 'diff', '12'], ['run', 'list'], ['api', 'repos/%s/pulls/12/files' % REPO],
                   ['api', '/repos/{owner}/{repo}/commits', '--paginate'], ['pr', 'view', 'https://github.com/%s/pull/3' % REPO]):
            self.assertEqual(a.gh_args(REPO, ok), ok)
        for bad in ([], ['auth', 'token'], ['pr', 'merge', '12'], ['pr', 'review', '12', '--approve'], ['repo', 'clone', REPO],
                    ['pr', 'view', '1', '-R', 'other/x'], ['pr', 'list', '--repo=other/x'], ['api', 'graphql'], ['api', 'user'],
                    ['api', '-X', 'GET', 'repos/%s' % REPO], ['api', 'repos/acme/other/pulls'], ['api', 'repos/%s-evil/x' % REPO],
                    ['pr', 'view', 'https://github.com/acme/other/pull/1'], ['search', 'code', 'x'], ['extension', 'list']):
            with self.assertRaises(a.SafeError): a.gh_args(REPO, bad)
        with self.assertRaises(a.SafeError): a.gh_args('acme/other', ['pr', 'list'])
        sink = io.StringIO()
        with contextlib.redirect_stderr(sink):
            self.assertEqual(a.main(['gh', '--repo', REPO, '--', 'pr', 'merge', '1']), 1)
            self.assertEqual(a.main(['gh', '--repo', 'acme/other', '--', 'pr', 'list']), 1)
        a.credentials.assert_not_called()

    def test_run_gh_isolated_env_and_redaction(self):
        seen = {}
        def fake_run(argv, env=None, **kw):
            seen.update(argv=argv, env=env)
            return subprocess.CompletedProcess(argv, 3, b'out synthetic-token\n', b'err synthetic-token\n')
        c = a.Client(REPO, 'synthetic-token', FakeTransport(), time.time() + 600)
        out, err = io.StringIO(), io.StringIO()
        with patch('subprocess.run', side_effect=fake_run), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(a.run_gh(c, ['pr', 'view', '1']), 3)
        self.assertEqual(seen['argv'], ['gh', 'pr', 'view', '1'])
        env = seen['env']
        self.assertEqual((env['GH_TOKEN'], env['GH_REPO'], env['GH_HOST'], env['GH_PROMPT_DISABLED']), ('synthetic-token', REPO, 'github.com', '1'))
        self.assertEqual(env['HOME'], env['GH_CONFIG_DIR']); self.assertFalse(os.path.exists(env['HOME']))
        self.assertFalse({'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN'} & set(env))
        self.assertNotIn('synthetic-token', out.getvalue() + err.getvalue()); self.assertIn('[REDACTED]', out.getvalue())

    def test_doctor_reports_access_and_revokes_token(self):
        class T:
            def __init__(self): self.calls = []
            def request(self, method, path, token=None, payload=None):
                self.calls.append((method, path, token, payload))
                if method == 'HEAD': return {}, {'Date': formatdate(time.time(), usegmt=True)}
                if path == '/app': return {'slug': 'ops-agent', 'id': 123}, {}
                if path == '/orgs/acme/installation': return INSTALL, {}
                if path.endswith('/access_tokens'): return {'token': 'synthetic-token'}, {}
                if path.startswith('/installation/repositories'):
                    return {'repositories': [{'full_name': r} for r in sorted(a.REPOS) if r != 'acme/agent-skills']}, {}
                if path == '/installation/token': return {}, {}
                raise AssertionError(path)
        t = T()
        with patch.object(a, 'credentials', return_value=('Iv23liFAKE', None, b'fake-key')), patch('jwt.encode', return_value='fake-jwt'):
            r = a.doctor(t)
        self.assertEqual(t.calls[3][3], {'permissions': {'metadata': 'read'}})
        self.assertEqual(t.calls[-1][:3], ('DELETE', '/installation/token', 'synthetic-token'))
        self.assertEqual((r['app'], r['installation_id'], r['installation_id_source']), ('ops-agent', 456, 'auto-discovered'))
        self.assertFalse(r['allowlisted_repos_visible']['acme/agent-skills']); self.assertFalse(r['read_ready'])
        self.assertNotIn('synthetic-token', json.dumps(r)); self.assertNotIn('administration', r['app_permissions'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
