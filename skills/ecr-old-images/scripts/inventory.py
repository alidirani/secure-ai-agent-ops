"""Read-only private ECR push-age inventory. No third-party Python dependencies.

Runs the AWS CLI with only the agent's own environment credentials: shared config,
profiles, endpoint overrides and instance metadata are all switched off."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
import subprocess
import sys

UTC = timezone.utc


def timestamp(value):
    if isinstance(value, bool) or value is None:
        raise ValueError('missing/invalid timestamp')
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, UTC)
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('timezone required')
    return parsed.astimezone(UTC)


def isolated_env(source):
    if not all(source.get(k) for k in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY')):
        raise ValueError('agent environment credentials unavailable')
    env = {k: v for k, v in source.items() if not k.startswith('AWS_')}
    for key in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN'):
        if source.get(key):
            env[key] = source[key]
    env.update(AWS_CONFIG_FILE='/dev/null', AWS_SHARED_CREDENTIALS_FILE='/dev/null',
               AWS_EC2_METADATA_DISABLED='true', AWS_PAGER='', AWS_MAX_ATTEMPTS='3',
               AWS_RETRY_MODE='standard')
    return env


def aws_runner(region, env):
    def call(service, operation, args):
        if (service, operation) not in {('sts', 'get-caller-identity'),
                                       ('ecr', 'describe-repositories'), ('ecr', 'describe-images')}:
            raise ValueError('operation not allowlisted')
        cmd = ['aws', service, operation, '--region', region, '--output', 'json',
               '--no-cli-pager', '--no-paginate', '--cli-connect-timeout', '10',
               '--cli-read-timeout', '60'] + args
        result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)
        if result.returncode:
            # Avoid exposing arbitrary CLI stderr or credentials. Keep AWS error code only.
            match = re.search(r'An error occurred \(([A-Za-z0-9_.-]+)\)', result.stderr)
            raise RuntimeError(match.group(1) if match else 'AWS CLI failed (stderr withheld)')
        return json.loads(result.stdout)
    return call


def pages(call, operation, key, args):
    token = None
    seen = set()
    while True:
        page = call('ecr', operation, args + ['--max-results', '100'] +
                    (['--next-token', token] if token else []))
        if not isinstance(page.get(key), list):
            raise ValueError('invalid page: missing list')
        yield page[key]
        token = page.get('nextToken')
        if not token:
            return
        if token in seen:
            raise ValueError('pagination token repeated')
        seen.add(token)


def inventory(call, account, region, now=None):
    now = now or datetime.now(UTC)
    now = now.astimezone(UTC)
    cutoff = now - timedelta(days=90)
    identity = call('sts', 'get-caller-identity', [])
    if identity.get('Account') != account or not identity.get('Arn'):
        raise ValueError('STS identity missing or account mismatch; ECR not queried')
    report = dict(account=account, region=region,
                  caller={'Account': identity['Account'], 'Arn': identity['Arn']},
                  now_utc=now.isoformat(), cutoff_utc=cutoff.isoformat(),
                  status='complete', repositories_discovered=0, repositories_completed=0,
                  old_digest_count=0, images=[], issues=[])
    def issue(operation, repository, error):
        report['issues'].append(dict(operation=operation, repository=repository, error=str(error)))
        report['status'] = 'partial'
    repos = set()
    try:
        for page in pages(call, 'describe-repositories', 'repositories', ['--registry-id', account]):
            for repo in page:
                name = repo.get('repositoryName')
                if name:
                    repos.add(name)
                else:
                    issue('describe-repositories', None, 'repositoryName missing')
    except Exception as exc:
        issue('describe-repositories', None, exc)
    report['repositories_discovered'] = len(repos)
    for repo in sorted(repos):
        records = {}
        try:
            args = ['--registry-id', account, '--repository-name', repo, '--filter', 'tagStatus=ANY']
            for page in pages(call, 'describe-images', 'imageDetails', args):
                for image in page:
                    digest = image.get('imageDigest')
                    if not digest:
                        issue('describe-images', repo, 'imageDigest missing')
                        continue
                    entry = records.setdefault(digest, {'tags': set(), 'times': set(), 'invalid': False})
                    entry['tags'].update(image.get('imageTags') or [])
                    try:
                        entry['times'].add(timestamp(image.get('imagePushedAt')))
                    except (ValueError, TypeError, AttributeError, OverflowError, OSError):
                        entry['invalid'] = True
                        issue('describe-images', repo, digest + ': missing/invalid imagePushedAt')
            report['repositories_completed'] += 1
        except Exception as exc:
            issue('describe-images', repo, exc)
        for digest, entry in sorted(records.items()):
            if len(entry['times']) > 1:
                issue('describe-images', repo, digest + ': conflicting imagePushedAt')
                continue
            if entry['invalid'] or not entry['times']:
                continue
            pushed = next(iter(entry['times']))
            if pushed < cutoff:
                report['images'].append(dict(repository=repo, digest=digest,
                    tags=sorted(entry['tags']), imagePushedAt=pushed.isoformat(),
                    age_days=round((now - pushed).total_seconds() / 86400, 6)))
    report['old_digest_count'] = len(report['images'])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--account', required=True)
    parser.add_argument('--region', required=True)
    parser.add_argument('--confirm-agent-credentials', action='store_true', required=True,
                        help='Confirm the AWS_* variables are the agent\'s own read-only credentials')
    args = parser.parse_args()
    if not re.fullmatch(r'[0-9]{12}', args.account) or not re.fullmatch(r'[a-z]{2}(?:-[a-z]+)+-[0-9]+', args.region):
        parser.error('explicit 12-digit account and valid region required')
    try:
        result = inventory(aws_runner(args.region, isolated_env(os.environ)), args.account, args.region)
    except Exception as exc:
        print(json.dumps({'status': 'failed', 'error': str(exc)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result['status'] == 'complete' else 2


if __name__ == '__main__':
    sys.exit(main())
