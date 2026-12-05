#!/usr/bin/env python3
"""GitHub for an AI agent through its own GitHub App: doctor, read-only clone/fetch/gh, signed publishing.

Every repository, the branch prefix and all paths come from a config file
(AGENT_GITHUB_CONFIG, default /etc/agent-github/config.json). With no config,
nothing is allowed. No retries or fallback auth."""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

MAX_BYTES = 4 * 1024 * 1024
CONFIG_ENV = 'AGENT_GITHUB_CONFIG'
DEFAULT_CONFIG = '/etc/agent-github/config.json'

# Set by configure(). The defaults allow nothing: an empty allowlist refuses every repository.
ORG = ''
REPOS = frozenset()
BRANCH_PREFIX = 'agent/'
ENV_PATH = ''
KEY_PATH = ''
CHECKOUTS = ''
ACK = 'Write acknowledgement and approved manifest hash required.'
CONFIG_KEYS = {'org', 'repos', 'branch_prefix', 'env_file', 'private_key_file', 'checkouts_dir'}


class SafeError(Exception):
    """Only developer-authored, non-sensitive messages may reach the terminal."""


def require(ok, message):
    if not ok:
        raise SafeError(message)


def configure(cfg):
    """Load the allowlist and paths. Unknown keys, bad names or relative paths are refused."""
    global ORG, REPOS, BRANCH_PREFIX, ENV_PATH, KEY_PATH, CHECKOUTS
    require(isinstance(cfg, dict) and set(cfg) == CONFIG_KEYS, 'Config needs exactly: ' + ', '.join(sorted(CONFIG_KEYS)) + '.')
    org = cfg['org']
    require(isinstance(org, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', org), 'Invalid org name.')
    repos = cfg['repos']
    require(isinstance(repos, list) and 0 < len(repos) <= 50 and
            all(isinstance(r, str) and re.fullmatch(r'[A-Za-z0-9._-]{1,100}', r) and r not in ('.', '..') for r in repos),
            'repos must be 1 to 50 plain repository names in the org.')
    prefix = cfg['branch_prefix']
    require(isinstance(prefix, str) and re.fullmatch(r'[a-z0-9][a-z0-9-]{0,30}/', prefix) and prefix not in ('main/', 'release/'),
            'branch_prefix must look like "agent/".')
    paths = [cfg[k] for k in ('env_file', 'private_key_file', 'checkouts_dir')]
    require(all(isinstance(x, str) and x.startswith('/') and '..' not in Path(x).parts for x in paths), 'Config paths must be absolute.')
    ORG, REPOS, BRANCH_PREFIX = org, frozenset(org + '/' + r for r in repos), prefix
    ENV_PATH, KEY_PATH, CHECKOUTS = paths


def load_config(path=None):
    path = path or os.environ.get(CONFIG_ENV) or DEFAULT_CONFIG
    if not os.path.exists(path):
        return False
    with open(path, 'rb') as f:
        raw = f.read(65537)
    require(len(raw) <= 65536, 'Config file too large.')
    configure(json.loads(raw))
    return True


def oid(value):
    require(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{40}', value), 'Invalid expected OID.')
    return value


def repo_branch(repo, branch):
    require(repo in REPOS, 'Repository is not allowlisted.')
    require(isinstance(branch, str) and re.fullmatch(re.escape(BRANCH_PREFIX) + r'[A-Za-z0-9][A-Za-z0-9._/-]{0,180}', branch),
            'Only %s branches are allowed.' % BRANCH_PREFIX)
    require(not any(x in branch for x in ('..', '//', '@{')) and
            all(not p.startswith('.') and not p.endswith(('.', '.lock')) for p in branch.split('/')) and
            not branch.endswith('/'), 'Invalid branch name.')


def file_path(path):
    require(isinstance(path, str) and 0 < len(path) <= 500 and
            re.fullmatch(r'[A-Za-z0-9_.@+ /-]+', path), 'Invalid file path.')
    parts = path.split('/')
    require(all(p and p not in ('.', '..') and p == p.strip() for p in parts), 'Unsafe file path.')
    low = [p.lower() for p in parts]
    require(not any(p in ('.git', '.ssh', '.aws', '.gnupg', '.azure', '.kube') for p in low), 'Credential or metadata path blocked.')
    require(not (low[0] == '.github' and len(low) > 1 and low[1] == 'workflows'), 'Workflow edits blocked.')
    require(not any(p.startswith('.env') or p in ('credentials', 'credentials.json', '.npmrc', '.pypirc', '.netrc', 'auth.json', 'id_rsa', 'id_ed25519', 'kubeconfig') or
                    p.endswith(('.pem', '.key', '.p12', '.pfx', '.keystore', '.tfstate', '.tfstate.backup')) or
                    re.search(r'(^|[._-])(secrets?|credentials?)([._-]|$)', p) for p in low), 'Credential path blocked.')
    return path


def fields(obj, keys):
    require(isinstance(obj, dict) and set(obj) == set(keys), 'Unexpected or missing manifest fields.')


def validate(spec):
    fields(spec, ('repo', 'branch', 'main_oid', 'expected_head_oid', 'create_branch', 'message', 'additions', 'deletions', 'pr'))
    repo_branch(spec['repo'], spec['branch'])
    oid(spec['main_oid']); oid(spec['expected_head_oid'])
    require(type(spec['create_branch']) is bool, 'create_branch must be boolean.')
    require(not spec['create_branch'] or spec['main_oid'] == spec['expected_head_oid'], 'New branch must start at main.')
    fields(spec['message'], ('headline', 'body'))
    require(isinstance(spec['message']['headline'], str) and 0 < len(spec['message']['headline']) <= 200 and '\n' not in spec['message']['headline'], 'Invalid commit headline.')
    require(isinstance(spec['message']['body'], str) and len(spec['message']['body']) <= 20000, 'Invalid commit body.')
    require(isinstance(spec['additions'], list) and isinstance(spec['deletions'], list) and
            0 < len(spec['additions']) + len(spec['deletions']) <= 100, 'Require 1 to 100 file changes.')
    paths = []
    size = 0
    for item in spec['additions']:
        fields(item, ('path', 'contents'))
        paths.append(file_path(item['path']))
        require(isinstance(item['contents'], str), 'Contents must be base64.')
        try:
            data = base64.b64decode(item['contents'], validate=True)
        except (ValueError, TypeError):
            raise SafeError('Invalid base64 contents.') from None
        require(base64.b64encode(data).decode() == item['contents'], 'Noncanonical base64.')
        size += len(data)
    for item in spec['deletions']:
        fields(item, ('path',))
        paths.append(file_path(item['path']))
    require(size <= MAX_BYTES, 'Change payload exceeds size limit.')
    folded = [p.casefold() for p in paths]
    require(len(set(folded)) == len(folded), 'Duplicate or conflicting file paths.')
    require(not any(a.startswith(b + '/') for a in folded for b in folded if a != b), 'File/directory change conflict.')
    if spec['pr'] is not None:
        fields(spec['pr'], ('title', 'body', 'draft', 'base'))
        p = spec['pr']
        require(p['base'] == 'main', 'PR base must be main.')
        require(type(p['draft']) is bool, 'Draft must be explicit boolean.')
        require(isinstance(p['title'], str) and 0 < len(p['title']) <= 200 and isinstance(p['body'], str) and len(p['body']) <= 60000, 'Invalid PR text.')
    return spec


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def digest(spec):
    return hashlib.sha256(canonical(spec)).hexdigest()


def load_json(path):
    # Do not echo malformed content, paths or raw exceptions.
    with open(path, 'rb') as f:
        raw = f.read(MAX_BYTES * 2 + 1)
    require(len(raw) <= MAX_BYTES * 2, 'Input exceeds size limit.')
    def unique(pairs):
        out = {}
        for k, v in pairs:
            require(k not in out, 'Duplicate JSON key.')
            out[k] = v
        return out
    return json.loads(raw, object_pairs_hook=unique)


def prepare(spec):
    # The only defaults are made explicit BEFORE hashing/approval.
    if isinstance(spec.get('pr'), dict):
        spec['pr'].setdefault('draft', True)
        spec['pr'].setdefault('base', 'main')
    validate(spec)
    return {'schema': 1, 'sha256': digest(spec), 'spec': spec}


def approved(manifest, supplied_hash, ack):
    require(ack and supplied_hash, ACK)
    fields(manifest, ('schema', 'sha256', 'spec'))
    require(manifest['schema'] == 1, 'Unsupported manifest schema.')
    validate(manifest['spec'])
    require(supplied_hash == manifest['sha256'] == digest(manifest['spec']), 'Approval hash mismatch; prepare and seek fresh approval.')
    return manifest['spec']


def secure_read(path):
    """Open each path component with no-follow; enforce ownership/modes via fstat."""
    require(isinstance(path, str) and path.startswith('/') and '..' not in Path(path).parts, 'Credential path must be absolute.')
    parts = Path(path).parts[1:]
    require(bool(parts), 'Invalid credential path.')
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            nxt = os.open(part, os.O_RDONLY | os.O_NOFOLLOW | (0 if last else os.O_DIRECTORY), dir_fd=fd)
            os.close(fd); fd = nxt
            st = os.fstat(fd)
            require(st.st_uid in (0, os.geteuid()) and not st.st_mode & 0o022, 'Unsafe credential ownership or directory permissions.')
            if last:
                require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o077 and st.st_nlink == 1, 'Credential file must be private, owned, regular and unlinked elsewhere.')
        with os.fdopen(os.dup(fd), 'rb') as f:
            data = f.read(65537)
        require(len(data) <= 65536, 'Credential file too large.')
        return data
    finally:
        os.close(fd)


def credentials():
    """(JWT issuer, installation ID or None, key bytes). GitHub accepts the Client ID (recommended) or numeric App ID as iss."""
    from dotenv import dotenv_values
    env = dotenv_values(stream=io.StringIO(secure_read(ENV_PATH).decode()), interpolate=False)
    issuer = env.get('AGENT_GITHUB_CLIENT_ID') or env.get('AGENT_GITHUB_APP_ID')
    require(isinstance(issuer, str) and (issuer.isdecimal() or re.fullmatch(r'Iv[0-9A-Za-z.]{2,40}', issuer) is not None),
            'Set AGENT_GITHUB_CLIENT_ID (Iv..., recommended) or numeric AGENT_GITHUB_APP_ID in the agent env file.')
    installation = env.get('AGENT_GITHUB_INSTALLATION_ID') or None
    require(installation is None or installation.isdecimal(), 'AGENT_GITHUB_INSTALLATION_ID must be numeric, or removed to auto-discover.')
    return issuer, installation, secure_read(env.get('AGENT_GITHUB_PRIVATE_KEY_PATH') or KEY_PATH)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SafeError('HTTP redirect refused.')


class Transport:
    def __init__(self):
        # Ignore proxy env; never forward credentials to an alternate origin.
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, method, path, token=None, payload=None):
        require(path.startswith('/') and not path.startswith('//'), 'Invalid internal API path.')
        headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'agent-github', 'Cache-Control': 'no-cache'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        data = None if payload is None else canonical(payload)
        if data is not None:
            headers['Content-Type'] = 'application/json'
        try:
            with self.opener.open(Request('https://api.github.com' + path, data=data, headers=headers, method=method), timeout=30) as response:
                raw = response.read(MAX_BYTES * 4 + 1)
                require(len(raw) <= MAX_BYTES * 4, 'API response too large; stop and inspect state.')
                return (json.loads(raw) if raw else {}), dict(response.headers)
        except HTTPError as e:
            # Never expose URL, headers or response body. Never retry mutations.
            err = SafeError('GitHub HTTP %d; stop and inspect state; no automatic retry.' % e.code)
            err.status = e.code
            raise err from None
        except SafeError:
            raise
        except Exception:
            raise SafeError('GitHub transport/response failure; write outcome may be unknown; inspect state, do not retry blindly.') from None


def check_clock(headers, before, after):
    try:
        server = parsedate_to_datetime(next(v for k, v in headers.items() if k.lower() == 'date')).timestamp()
        age = next((v for k, v in headers.items() if k.lower() == 'age'), '0')
        require(float(age) == 0, 'Cached HTTPS Date refused.')
        require(0 <= after - before <= 10, 'HTTPS clock check too slow; stop.')
        require(abs(server - (before + after) / 2) <= 60, 'Clock skew exceeds 60 seconds; ask operator to restore NTP synchronization before retrying. Never use server time for JWT.')
    except SafeError:
        raise
    except Exception:
        raise SafeError('Fresh HTTPS Date unavailable; clock check failed.') from None


def token_permissions(write=False, pr=False):
    perms = {'contents': 'write' if write else 'read'}
    if pr:
        perms['pull_requests'] = 'write'
    return perms


READ_SCOPES = ('contents', 'pull_requests', 'issues', 'checks', 'actions', 'statuses', 'vulnerability_alerts')


def read_permissions(inst):
    """Read access to every READ_SCOPES permission the installation holds; contents is mandatory."""
    granted = inst.get('permissions') or {}
    perms = {k: 'read' for k in READ_SCOPES if granted.get(k) in ('read', 'write')}
    require('contents' in perms, 'App installation lacks Contents permission; run doctor.')
    return perms


def app_jwt(t):
    """Fresh clock check, then a local-clock RS256 App JWT per GitHub docs: iat 60 s back, exp inside the 10-minute cap."""
    before = time.time()
    _, headers = t.request('HEAD', '/?clock_check=' + str(time.time_ns()))
    check_clock(headers, before, time.time())
    issuer, installation, key = credentials()
    import jwt
    now = int(time.time())
    return jwt.encode({'iat': now - 60, 'exp': now + 540, 'iss': issuer}, key, algorithm='RS256'), installation


APP_HINTS = {401: 'GitHub rejected the App JWT (401): Client/App ID does not match the private key, key revoked, or clock wrong. Run doctor.',
             403: 'GitHub refused the App request (403). Run doctor.',
             404: 'App installation not found (404): App not installed on the configured org, or AGENT_GITHUB_INSTALLATION_ID wrong (remove it to auto-discover). Run doctor.',
             422: 'Token request refused (422): repository not selected for the installation, or the App lacks a requested permission. Run doctor.'}


def app_call(t, method, path, signed, payload=None):
    try:
        return t.request(method, path, signed, payload)[0]
    except SafeError as e:
        raise SafeError(APP_HINTS.get(getattr(e, 'status', None), str(e))) from None


def installation(t, signed, configured):
    """The org's installation, looked up with the App JWT; a configured ID must match it."""
    inst = app_call(t, 'GET', '/orgs/' + ORG + '/installation', signed)
    iid = str(inst.get('id', ''))
    require(iid.isdecimal() and str((inst.get('account') or {}).get('login', '')).lower() == ORG and not inst.get('suspended_at'),
            'App installation on the configured org missing or suspended.')
    require(configured in (None, iid), 'AGENT_GITHUB_INSTALLATION_ID does not match the org installation; fix or remove it.')
    return inst


def authenticate(repo, write=False, pr=False, transport=None, read_all=False):
    require(repo in REPOS, 'Repository is not allowlisted.')
    t = transport or Transport()
    signed, configured = app_jwt(t)
    inst = installation(t, signed, configured)
    perms = read_permissions(inst) if read_all else token_permissions(write, pr)
    result = app_call(t, 'POST', '/app/installations/%s/access_tokens' % inst['id'], signed,
                      {'repositories': [repo.split('/')[1]], 'permissions': perms})
    del signed
    require(isinstance(result.get('token'), str) and result['token'], 'No installation token returned.')
    # GitHub may omit repository_selection on token responses; the explicit
    # repositories list is the authoritative narrowed scope and must be present.
    require(result.get('repository_selection', 'selected') == 'selected' and
            [r.get('full_name') for r in result.get('repositories', [])] == [repo], 'Installation token repository scope not verified.')
    actual = result.get('permissions', {})
    require(all(actual.get(k) == v for k, v in perms.items()) and
            not (set(actual) - set(perms) - {'metadata'}) and actual.get('metadata', 'read') == 'read', 'Installation token permissions not verified.')
    expires = datetime.fromisoformat(result['expires_at'].replace('Z', '+00:00')).timestamp()
    require(30 < expires - time.time() <= 3660, 'Unexpected installation token expiry.')
    return Client(repo, result['token'], t, min(expires, time.time() + 600))


class Client:
    def __init__(self, repo, token, transport, deadline):
        self.repo, self._token, self.transport, self.deadline = repo, token, transport, deadline
        self.root = '/repos/' + repo

    def call(self, method, path, payload=None):
        require(time.time() < self.deadline, 'In-memory token use window expired; stop and re-inspect.')
        result, _ = self.transport.request(method, path, self._token, payload)
        return result

    def rest(self, method, path, payload=None):
        return self.call(method, self.root + path, payload)

    def gql(self, query, variables):
        r = self.call('POST', '/graphql', {'query': query, 'variables': variables})
        require(not r.get('errors') and isinstance(r.get('data'), dict), 'GraphQL failed (possibly expectedHeadOid conflict); stop and inspect state, no retry.')
        return r['data']

    def head(self, branch):
        return oid(self.rest('GET', '/git/ref/heads/' + quote(branch, safe=''))['object']['sha'])

    def compare(self, branch):
        return self.rest('GET', '/compare/main...' + quote(branch, safe=''))

    def close(self):
        self._token = None


COMMIT = '''mutation($input: CreateCommitOnBranchInput!) {
 createCommitOnBranch(input:$input) { commit { oid } }
}'''
VERIFY = '''query($owner:String!, $name:String!, $oid:GitObjectID!) {
 repository(owner:$owner,name:$name) { object(oid:$oid) { ... on Commit {
 oid signature { isValid state wasSignedByGitHub }
 } } }
}'''


def verify_commit(c, branch, sha):
    oid(sha)
    owner, name = c.repo.split('/')
    obj = c.gql(VERIFY, {'owner': owner, 'name': name, 'oid': sha})['repository']['object']
    sig = obj.get('signature') or {}
    require(obj.get('oid') == sha and sig.get('isValid') is True and sig.get('state') == 'VALID' and sig.get('wasSignedByGitHub') is True, 'Exact commit GitHub signature verification failed; PR prohibited.')
    commit = c.rest('GET', '/commits/' + sha)
    v = commit.get('commit', {}).get('verification', {})
    require(commit.get('sha') == sha and v.get('verified') is True and v.get('reason') == 'valid', 'Exact commit REST verification failed; PR prohibited.')
    require(c.head(branch) == sha, 'Branch changed after commit; PR prohibited.')


def main_matches(c, spec):
    require(c.head('main') == spec['main_oid'], 'Main changed; prepare again and seek fresh approval.')


def compare_matches(c, spec, head, require_changes=False):
    comparison = c.compare(spec['branch'])
    require(comparison.get('base_commit', {}).get('sha') == spec['main_oid'] and
            comparison.get('merge_base_commit', {}).get('sha') == spec['main_oid'] and
            comparison.get('status') in ('ahead', 'identical') and comparison.get('behind_by') == 0, 'Branch must descend from current main; no automatic rebase.')
    # REST compare exposes commits, not a head_commit field. Last commit must be exact.
    if head != spec['main_oid']:
        require(bool(comparison.get('commits')) and comparison['commits'][-1].get('sha') == head, 'Comparison does not include exact head (or was truncated); stop.')
    if require_changes:
        require(comparison.get('ahead_by', 0) > 0 and bool(comparison.get('files')), 'No PR changes against main.')


def apply(c, spec):
    validate(spec)
    require(c.repo == spec['repo'], 'Client repository mismatch.')
    main_matches(c, spec)
    if spec['create_branch']:
        # GitHub rejects an existing ref; never update/force it.
        c.rest('POST', '/git/refs', {'ref': 'refs/heads/' + spec['branch'], 'sha': spec['main_oid']})
    require(c.head(spec['branch']) == spec['expected_head_oid'], 'Branch head conflict; stop, no automatic retry.')
    compare_matches(c, spec, spec['expected_head_oid'])
    main_matches(c, spec)
    result = c.gql(COMMIT, {'input': {
        'branch': {'repositoryNameWithOwner': spec['repo'], 'branchName': spec['branch']},
        'expectedHeadOid': spec['expected_head_oid'], 'message': spec['message'],
        'fileChanges': {'additions': spec['additions'], 'deletions': spec['deletions']}}})
    sha = oid(result['createCommitOnBranch']['commit']['oid'])
    verify_commit(c, spec['branch'], sha)
    outcome = {'repo': spec['repo'], 'branch': spec['branch'], 'commit': sha, 'signature_verified': True}
    if spec['pr'] is not None:
        main_matches(c, spec)
        compare_matches(c, spec, sha, True)
        require(c.head(spec['branch']) == sha, 'Branch changed before PR creation.')
        p = spec['pr']
        created = c.rest('POST', '/pulls', {'head': spec['branch'], 'base': 'main', 'title': p['title'], 'body': p['body'], 'draft': p['draft']})
        number = created.get('number')
        require(type(number) is int and number > 0, 'PR creation response missing number; inspect state.')
        actual = c.rest('GET', '/pulls/' + str(number))
        # GitHub may represent an explicitly empty PR body as JSON null.
        # Do not normalize other falsey values or a missing body field.
        body_matches = actual.get('body') == p['body'] or (
            'body' in actual and actual['body'] is None and p['body'] == '')
        require(actual.get('number') == number and actual.get('state') == 'open' and actual.get('draft') is p['draft'] and
                actual.get('title') == p['title'] and body_matches and
                actual.get('base', {}).get('ref') == 'main' and actual['base'].get('sha') == spec['main_oid'] and
                actual['base'].get('repo', {}).get('full_name') == spec['repo'] and
                actual.get('head', {}).get('ref') == spec['branch'] and actual['head'].get('sha') == sha and
                actual['head'].get('repo', {}).get('full_name') == spec['repo'], 'PR readback mismatch; stop and inspect; do not mutate further.')
        require(c.head(spec['branch']) == sha, 'Branch changed after PR creation; inspect state.')
        outcome['pr'] = number
        outcome['url'] = 'https://github.com/' + spec['repo'] + '/pull/' + str(number)
    return outcome


def checkout_path(repo, name, new):
    """One plain directory under CHECKOUTS. clone never overwrites; fetch needs a real (non-symlink) checkout."""
    require(repo in REPOS, 'Repository is not allowlisted.')
    name = repo.split('/')[1] if name is None else name
    require(isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}', name) and '..' not in name, 'Checkout name must be one plain directory name.')
    require(os.path.isdir(CHECKOUTS) and os.path.realpath(CHECKOUTS) == CHECKOUTS, 'Workspace repos directory missing or not a real path.')
    path = os.path.join(CHECKOUTS, name)
    if new:
        require(not os.path.lexists(path), 'Checkout already exists; use fetch or choose a new --dest.')
    else:
        git_dir = os.path.join(path, '.git')
        require(os.path.realpath(path) == path and os.path.isdir(git_dir) and not os.path.islink(git_dir), 'Not a plain git checkout in the workspace.')
    return path


def git_env(token=None):
    """Nothing inherited: no global/system config, credential helpers or stores, prompts, hooks, redirects or non-https.
    A token travels only as an Authorization header scoped to https://github.com/, never in argv or .git/config."""
    config = [('credential.helper', ''), ('core.hooksPath', os.devnull), ('http.followRedirects', 'false')]
    if token:
        config.append(('http.https://github.com/.extraheader',
                       'Authorization: Basic ' + base64.b64encode(('x-access-token:' + token).encode()).decode()))
    env = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
           'GIT_TERMINAL_PROMPT': '0', 'GIT_ALLOW_PROTOCOL': 'https', 'GIT_CONFIG_COUNT': str(len(config))}
    for i, (key, value) in enumerate(config):
        env['GIT_CONFIG_KEY_%d' % i], env['GIT_CONFIG_VALUE_%d' % i] = key, value
    return env


GIT_HINTS = (('error: 403', 'GitHub refused access (HTTP 403).'), ('Authentication failed', 'GitHub rejected the App token.'),
             ('not found', 'Repository not found or not visible to the App installation.'), ('Could not resolve host', 'Network/DNS failure.'))


def git(args, env, cwd=None, check=True):
    # Output is captured and discarded; only developer-authored hints reach the terminal.
    try:
        r = subprocess.run(['git'] + args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=600)
    except subprocess.TimeoutExpired:
        raise SafeError('git %s timed out; inspect the checkout before retrying.' % args[0]) from None
    if r.returncode:
        err = r.stderr.decode(errors='replace')
        require(not check, 'git %s failed (exit %d). %s' % (args[0], r.returncode, next(
            (hint for needle, hint in GIT_HINTS if needle in err), 'Details suppressed to protect credentials.')))
        return None
    return r.stdout.decode().strip()


def clone_or_fetch(c, path, command, pr=None):
    url = 'https://github.com/' + c.repo + '.git'
    require(time.time() < c.deadline, 'In-memory token use window expired; stop and re-inspect.')
    if command == 'clone':
        git(['clone', '--no-recurse-submodules', '--', url, path], git_env(c._token))
    else:
        require(git(['config', '--get', 'remote.origin.url'], git_env(), path) in (url, url[:-4]), 'Checkout origin is not this repository.')
        git(['fetch', '--prune', '--no-recurse-submodules', 'origin'], git_env(c._token), path)
    if pr is not None:
        git(['fetch', '--no-recurse-submodules', 'origin', '+refs/pull/%d/head:refs/remotes/origin/pr/%d' % (pr, pr)], git_env(c._token), path)
    with open(os.path.join(path, '.git', 'config'), 'rb') as f:
        require(c._token.encode() not in f.read(), 'Token found in checkout config; stop and remove it.')
    # Local reads only: an empty repository or missing main reports null rather than failing after a good transfer.
    result = {'repo': c.repo, 'path': path, 'head': git(['rev-parse', '--verify', '--quiet', 'HEAD'], git_env(), path, check=False),
              'origin_main': git(['rev-parse', '--verify', '--quiet', 'origin/main'], git_env(), path, check=False)}
    if pr is not None:
        result['pr_ref'] = 'origin/pr/%d' % pr
        result['pr_head'] = git(['rev-parse', '--verify', '--quiet', 'origin/pr/%d' % pr], git_env(), path, check=False)
    return result


def doctor(t=None):
    """Read-only setup check. Prints IDs, names and flags only; its metadata-only token is revoked before returning."""
    t = t or Transport()
    signed, configured = app_jwt(t)
    app = app_call(t, 'GET', '/app', signed)
    inst = installation(t, signed, configured)
    result = app_call(t, 'POST', '/app/installations/%s/access_tokens' % inst['id'], signed, {'permissions': {'metadata': 'read'}})
    del signed
    token = result.get('token')
    require(isinstance(token, str) and token, 'No installation token returned.')
    names = set()
    try:
        for page in range(1, 21):
            batch = t.request('GET', '/installation/repositories?per_page=100&page=%d' % page, token)[0].get('repositories') or []
            names.update(r.get('full_name') for r in batch)
            if len(batch) < 100:
                break
    finally:
        try:
            t.request('DELETE', '/installation/token', token)
        except SafeError:
            pass
        token = result = None
    granted = inst.get('permissions') or {}
    visible = {r: r in names for r in sorted(REPOS)}
    return {'app': app.get('slug'), 'app_id': app.get('id'), 'installation_id': inst['id'],
            'installation_id_source': 'env' if configured else 'auto-discovered',
            'repository_selection': inst.get('repository_selection'),
            'app_permissions': {k: granted.get(k) for k in READ_SCOPES + ('metadata',)},
            'allowlisted_repos_visible': visible,
            'read_ready': all(visible.values()) and granted.get('contents') in ('read', 'write'),
            'publish_ready': all(visible.values()) and granted.get('contents') == 'write' and granted.get('pull_requests') == 'write'}


GH_READ = {'pr': {'view', 'list', 'diff', 'checks', 'status'}, 'issue': {'view', 'list', 'status'},
           'run': {'view', 'list', 'download'}, 'workflow': {'view', 'list'}, 'release': {'view', 'list', 'download'},
           'repo': {'view'}}


def gh_args(repo, args):
    """Read-only gh subcommands only, pinned to one allowlisted repo; the read-only token is the backstop."""
    require(repo in REPOS, 'Repository is not allowlisted.')
    require(bool(args) and (args[0] == 'api' or args[1:2] and args[1] in GH_READ.get(args[0], ())),
            'gh: allowed are ' + '; '.join('%s %s' % (k, '|'.join(sorted(v))) for k, v in GH_READ.items()) + '; api repos/%s/...' % repo)
    if args[0] == 'api':
        endpoint = args[1].lstrip('/') if len(args) > 1 else ''
        require(endpoint.startswith(('repos/' + repo + '/', 'repos/{owner}/{repo}/')) or endpoint in ('repos/' + repo, 'repos/{owner}/{repo}'),
                'gh api: endpoint must come right after api and be repos/%s/... (GET only).' % repo)
    for a in args:
        require(not re.match(r'(-R|--repo|--hostname)', a), 'gh: the repository is fixed by --repo of this helper.')
        require('github.com/' not in a or ('github.com/' + repo + '/') in a + '/', 'gh: URLs must point at %s.' % repo)
    return args


def run_gh(c, args):
    """Run gh with the token only in gh's own environment, an empty config dir, no prompts; token redacted from output."""
    require(time.time() < c.deadline, 'In-memory token use window expired; stop and re-run.')
    with tempfile.TemporaryDirectory(prefix='agent-gh-') as home:
        env = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8', 'HOME': home, 'GH_CONFIG_DIR': home, 'GH_TOKEN': c._token,
               'GH_HOST': 'github.com', 'GH_REPO': c.repo, 'GH_PROMPT_DISABLED': '1', 'GH_NO_UPDATE_NOTIFIER': '1',
               'GH_NO_EXTENSION_UPDATE_NOTIFIER': '1', 'GH_PAGER': 'cat', 'NO_COLOR': '1', 'GIT_TERMINAL_PROMPT': '0',
               'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
        try:
            r = subprocess.run(['gh'] + args, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
        except subprocess.TimeoutExpired:
            raise SafeError('gh timed out.') from None
    token = c._token.encode()
    sys.stdout.write(r.stdout.replace(token, b'[REDACTED]').decode(errors='replace'))
    sys.stderr.write(r.stderr.replace(token, b'[REDACTED]').decode(errors='replace'))
    return r.returncode


def run(argv=None):
    load_config()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('prepare', help='Offline: freeze inline-base64 spec into approval manifest')
    p.add_argument('--spec', required=True); p.add_argument('--out', required=True)
    sub.add_parser('doctor', help='Read-only: verify App ID/key, org installation, permissions and allowlisted repo access')
    p = sub.add_parser('gh', help='Read-only gh (pr/issue/run/workflow/release view|list..., api repos/<repo>/...) for one repo')
    p.add_argument('--repo', required=True); p.add_argument('gh_args', nargs=argparse.REMAINDER, help='after --, e.g. -- pr view 12')
    p = sub.add_parser('inspect', help='Read-only repository main/branch heads (mints read token)')
    p.add_argument('--repo', required=True); p.add_argument('--branch', required=True)
    p = sub.add_parser('clone', help='Read-only clone into a new workspace checkout (mints read token)')
    p.add_argument('--repo', required=True); p.add_argument('--dest', help='Directory name under ' + CHECKOUTS + ' (default: repo name)')
    p = sub.add_parser('fetch', help='Read-only fetch for an existing workspace checkout (mints read token)')
    p.add_argument('--repo', required=True); p.add_argument('--dest', help='Directory name under ' + CHECKOUTS + ' (default: repo name)')
    p.add_argument('--pr', type=int, help='Also fetch pull request N head into origin/pr/N')
    p = sub.add_parser('apply', help='Approved branch/commit/optional PR; no automatic retry')
    p.add_argument('--manifest', required=True); p.add_argument('--approved-sha256', required=True)
    p.add_argument('--acknowledge-write', action='store_true')
    args = parser.parse_args(argv)
    if args.command == 'prepare':
        manifest = prepare(load_json(args.spec))
        fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(canonical(manifest) + b'\n')
        print(json.dumps({'sha256': manifest['sha256'], 'prepared': True}))
    elif args.command == 'doctor':
        print(json.dumps(doctor(), indent=1))
    elif args.command == 'gh':
        gh = gh_args(args.repo, args.gh_args[1:] if args.gh_args[:1] == ['--'] else args.gh_args)
        c = authenticate(args.repo, read_all=True)
        try:
            return run_gh(c, gh)
        finally:
            c.close()
    elif args.command == 'inspect':
        repo_branch(args.repo, args.branch)
        c = authenticate(args.repo)
        try:
            result = {'repo': args.repo, 'branch': args.branch, 'main_oid': c.head('main')}
            # New branches return 404; main is printed first so it remains available.
            print(json.dumps(result))
            print(json.dumps({'expected_head_oid': c.head(args.branch)}))
        finally:
            c.close()
    elif args.command in ('clone', 'fetch'):
        path = checkout_path(args.repo, args.dest, args.command == 'clone')
        pr = getattr(args, 'pr', None)
        require(pr is None or 0 < pr < 10 ** 7, 'PR number must be a positive integer.')
        c = authenticate(args.repo)
        try:
            print(json.dumps(clone_or_fetch(c, path, args.command, pr)))
        finally:
            c.close()
    else:
        spec = approved(load_json(args.manifest), args.approved_sha256, args.acknowledge_write)
        c = authenticate(spec['repo'], write=True, pr=spec['pr'] is not None)
        try:
            print(json.dumps(apply(c, spec)))
        finally:
            c.close()


def main(argv=None):
    try:
        return run(argv) or 0
    except SafeError as e:
        print('ERROR: ' + str(e), file=sys.stderr)
    except KeyboardInterrupt:
        print('ERROR: Interrupted; inspect remote state before retry.', file=sys.stderr)
    except Exception:
        # Intentionally discard raw third-party exceptions, key material, tokens and bodies.
        print('ERROR: Operation failed; details suppressed to protect credentials. Inspect local inputs and remote state; do not blindly retry.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
