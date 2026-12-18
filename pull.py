#!/usr/bin/env python3
"""Deploy a GitHub/GitLab repository incrementally (Python 3.9+, stdlib only)."""

import argparse
import base64
import time
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

STATE = '.pull-state.json'
LOCK = '.pull.lock'
ALWAYS_KEEP = {STATE, LOCK, '.git', 'pull.py', 'pull.php', 'pull-config.php', 'pull-state.json',
               'pull-deploy.lock', '.env', '.agents', '.claude', '.codex', '.github', '.gitlab',
               'data', 'storage', 'uploads', 'vendor',
               'node_modules', 'pull-archives', 'config.php', 'ai-config.php'}


class PullError(Exception):
    pass


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != 'https':
            raise PullError('Refusing a redirect without HTTPS')
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected and urlsplit(req.full_url).netloc != urlsplit(newurl).netloc:
            for name in ('Authorization', 'Private-token'):
                redirected.remove_header(name)
        return redirected


def open_url(url, token, provider):
    headers = {'User-Agent': 'pull.py', 'Accept': 'application/json'}
    if token:
        headers['PRIVATE-TOKEN' if provider == 'gitlab' else 'Authorization'] = (
            token if provider == 'gitlab' else 'Bearer ' + token)
    try:
        return build_opener(SafeRedirect()).open(Request(url, headers=headers), timeout=120)
    except HTTPError as exc:
        raise PullError(f'HTTP {exc.code}: check repository/ref, token access and API limits') from None
    except URLError:
        raise PullError('Network request failed; check connectivity and proxy settings') from None


def api(url, token, provider):
    with open_url(url, token, provider) as response:
        return read_api_json(response, dict)


def resolve(args, token):
    project = args.repo
    tree_id = None
    if args.provider == 'github':
        base = 'https://api.github.com/repos/' + project
        data = api(base + (f'/pulls/{args.pr}' if args.pr else '/commits/' + quote(args.branch, safe='')),
                   token, args.provider)
        sha = data.get('head', {}).get('sha') if args.pr else data.get('sha')
        label = f'PR #{args.pr}' if args.pr else f'branch {args.branch}'
        metadata = data.get('commit')
        tree = metadata.get('tree') if not args.pr and isinstance(metadata, dict) else None
        tree_id = tree.get('sha') if isinstance(tree, dict) else None
    else:
        base = args.gitlab_url + '/api/v4/projects/' + quote(project, safe='')
        data = api(base + (f'/merge_requests/{args.mr}' if args.mr else
                          '/repository/commits/' + quote(args.branch, safe='')), token, args.provider)
        sha = data.get('sha') if args.mr else data.get('id')
        if args.mr:
            project = str(data.get('source_project_id') or args.repo)
        label = f'MR !{args.mr}' if args.mr else f'branch {args.branch}'
    if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}', sha):
        raise PullError('API did not return a valid commit SHA; no files changed')
    return {'sha': sha, 'project': project, 'label': label,
            **({'tree_sha': tree_id} if isinstance(tree_id, str) and re.fullmatch(r'[a-f0-9]{40}', tree_id) else {})}


def relative_parts(value):
    if '\\' in value or '\x00' in value or value.startswith('/'):
        raise PullError('Paths must be relative and use forward slashes')
    if len(value) > 1024 or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise PullError('Invalid deployment path')
    parts = PurePosixPath(value).parts
    for part in parts:
        if (part == '..' or any(c in part for c in ':<>"|?*') or part.endswith((' ', '.'))
                or re.fullmatch(r'(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?', part)):
            raise PullError('Unsafe path in subdirectory or archive')
    return parts


def project_url(args, entry):
    project = entry['project']
    if not isinstance(project, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*', project):
        raise PullError('Invalid source project')
    if any(part in ('.', '..') for part in project.split('/')):
        raise PullError('Invalid source project')
    if args.provider == 'github':
        if project.count('/') != 1:
            raise PullError('Invalid GitHub source project')
        return 'https://api.github.com/repos/' + project
    return args.gitlab_url + '/api/v4/projects/' + quote(project, safe='')


def read_api_json(response, expected):
    try:
        # Keep malformed provider responses from exhausting memory.
        body = response.read(150 * 1024 * 1024 + 1)
        if len(body) > 150 * 1024 * 1024:
            raise PullError('API response exceeds size limit')
        data = json.loads(body)
    except (ValueError, UnicodeError):
        raise PullError('API returned invalid JSON') from None
    if not isinstance(data, expected):
        raise PullError('API returned an unexpected response')
    return data


def tree_rows(args, entry, token):
    sha = entry['sha']
    if not isinstance(sha, str) or not re.fullmatch(r'[a-f0-9]{40}', sha):
        raise PullError('Invalid commit SHA')
    base = project_url(args, entry)
    if args.provider == 'github':
        tree_id = entry.get('tree_sha')
        if tree_id is None:
            commit = api(f'{base}/git/commits/{sha}', token, args.provider)
            if commit.get('sha') != sha or not isinstance(commit.get('tree'), dict):
                raise PullError('GitHub did not return the requested immutable commit')
            tree_id = commit['tree'].get('sha')
        if not isinstance(tree_id, str) or not re.fullmatch(r'[a-f0-9]{40}', tree_id):
            raise PullError('GitHub did not return a valid tree SHA')
        tree = api(f'{base}/git/trees/{tree_id}?recursive=1', token, args.provider)
        if tree.get('truncated') is not False or tree.get('sha') != tree_id or not isinstance(tree.get('tree'), list):
            raise PullError('GitHub did not return a complete tree at the requested revision')
        return tree['tree']
    rows = []
    seen = set()
    for page in range(1, 1001):
        params = urlencode(dict(ref=sha, recursive='true', page=page, per_page=100))
        with open_url(f'{base}/repository/tree?{params}', token, args.provider) as response:
            batch = read_api_json(response, list)
            next_page = getattr(response, 'headers', {}).get('X-Next-Page')
        for row in batch:
            path = row.get('path') if isinstance(row, dict) else None
            if not isinstance(path, str) or path in seen:
                raise PullError('Invalid or repeated GitLab tree page')
            seen.add(path)
        if len(batch) > 100 or (next_page and (not batch or next_page != str(page + 1))):
            raise PullError('Invalid GitLab pagination')
        rows.extend(batch)
        # Some GitLab installations hide pagination headers; probe after full pages.
        if len(batch) < 100 and not next_page:
            return rows
    raise PullError('GitLab repository tree exceeds the supported page limit')


def kept(path, keep):
    folded = path.casefold()
    return any(folded == rule or folded.startswith(rule + '/') for rule in keep)


def tree_index(rows, subdir, keep):
    prefix = relative_parts(subdir)
    found = not prefix
    index = {}
    seen = set()
    for row in rows:
        path = row.get('path') if isinstance(row, dict) else None
        if not isinstance(path, str):
            raise PullError('Invalid path in repository tree')
        parts = relative_parts(path)
        if not parts or '/'.join(parts) != path:
            raise PullError('Non-canonical path in repository tree')
        kind = row.get('type')
        if parts == prefix and kind == 'tree':
            found = True
        if parts[:len(prefix)] != prefix or len(parts) == len(prefix):
            continue
        path = '/'.join(parts[len(prefix):])
        key = path.casefold()
        if key in seen:
            raise PullError('Duplicate path in repository tree')
        seen.add(key)
        if kind == 'tree' or kept(path, keep):
            continue
        sha = row.get('sha', row.get('id'))
        if (kind != 'blob' or row.get('mode') not in ('100644', '100755')
                or not isinstance(sha, str) or not re.fullmatch(r'[a-f0-9]{40}', sha)):
            raise PullError(f'Unsupported repository entry: {path}')
        index[path] = sha
    if not found:
        raise PullError('Deployment subdirectory does not exist in this commit')
    return index


def fetch_blob(args, entry, token, sha):
    base = project_url(args, entry)
    endpoint = '/git/blobs/' if args.provider == 'github' else '/repository/blobs/'
    blob = api(base + endpoint + sha, token, args.provider)
    try:
        if blob.get('encoding') != 'base64' or blob.get('sha') != sha:
            raise ValueError()
        content = base64.b64decode(''.join(blob['content'].split()), validate=True)
        if type(blob.get('size')) is not int or blob['size'] != len(content):
            raise ValueError()
        if sha != hashlib.sha1(f'blob {len(content)}\0'.encode() + content).hexdigest():
            raise ValueError()
    except (ValueError, TypeError, KeyError, AttributeError):
        raise PullError('Blob integrity check failed') from None
    if content.startswith(b'version https://git-lfs.github.com/spec/v1\n'):
        raise PullError('Git LFS content is not supported')
    return content


def local_path(target, relative):
    parts = relative_parts(relative)
    if not parts or '/'.join(parts) != relative:
        raise PullError('Invalid deployment index path')
    path = target
    for i, part in enumerate(parts):
        path /= part
        if path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()):
            raise PullError(f'Destination contains a link: {relative}')
        if path.exists() and not (path.is_file() if i == len(parts) - 1 else path.is_dir()):
            raise PullError(f'File/directory conflict: {relative}')
    return path


def local_sha(path):
    if not path.is_file():
        return None
    with path.open('rb') as stream:
        size = os.fstat(stream.fileno()).st_size
        digest = hashlib.sha1(f'blob {size}\0'.encode())
        count = 0
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
            count += len(block)
    if count != size:
        raise PullError('Existing file changed while checking content')
    return digest.hexdigest()


def apply_index(target, new, previous, pending, keep, prune, fetch):
    with tempfile.TemporaryDirectory(prefix='pull-blobs-') as staged:
        loaded = {}
        writes = {}
        for path, sha in new.items():
            if previous is not None and previous.get(path) == sha:
                continue
            dest = local_path(target, path)
            if local_sha(dest) == sha:
                continue
            if sha not in loaded:
                loaded[sha] = Path(staged) / sha
                loaded[sha].write_bytes(fetch(sha))
            writes[path] = sha

        # No writes or deletions are attempted until every needed download is verified.
        for path, sha in writes.items():
            dest = local_path(target, path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest = local_path(target, path)
            mode = (dest.stat().st_mode & 0o777) if dest.is_file() else 0o644
            fd, temporary = tempfile.mkstemp(prefix='.pull-copy-', dir=dest.parent)
            os.close(fd)
            try:
                shutil.copyfile(loaded[sha], temporary)
                os.chmod(temporary, mode)
                os.replace(temporary, dest)
            finally:
                Path(temporary).unlink(missing_ok=True)

        next_names = {path.casefold() for path in new}
        removed = {path: sha for path, sha in {**(previous or {}), **pending}.items()
                   if path.casefold() not in next_names and not kept(path, keep)}
        deleted = blocked = 0
        if prune:
            for path, sha in list(removed.items()):
                try:
                    dest = local_path(target, path)
                    actual = local_sha(dest)
                except (PullError, OSError):
                    blocked += 1
                    continue
                if actual is None:
                    removed.pop(path)
                elif actual == sha:
                    dest.unlink()
                    removed.pop(path)
                    deleted += 1
                else:
                    blocked += 1
        return len(writes), len(loaded), deleted, blocked, removed


def read_state(target):
    path = target / STATE
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise PullError(f'Unsafe {STATE} path')
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if (not isinstance(data, dict) or not isinstance(data.get('history', []), list)
                or any(not isinstance(item, dict) for item in data.get('history', []))):
            raise ValueError()
        for field in ('managed', 'pending_removals'):
            entries = data.get(field, {})
            if not isinstance(entries, dict) or any(not isinstance(sha, str) or not re.fullmatch(r'[a-f0-9]{40}', sha)
                                                         for sha in entries.values()):
                raise ValueError()
        return data
    except (ValueError, UnicodeError):
        raise PullError(f'Invalid {STATE}; inspect it before proceeding') from None


def run(args):
    target = Path(args.target).absolute()
    # Refuse linked ancestors as well as a linked destination.
    for node in (target, *target.parents):
        if node.is_symlink() or (hasattr(node, 'is_junction') and node.is_junction()):
            raise PullError('Target path contains a symlink or junction')
    target.mkdir(parents=True, exist_ok=True)
    lock = target / LOCK
    try:
        handle = lock.open('x')
    except FileExistsError:
        raise PullError(f'{LOCK} exists: another pull may be running; inspect before removing it') from None
    try:
        with handle:
            handle.write(str(os.getpid()))
        state = read_state(target)
        identity = {'provider': args.provider, 'host': args.gitlab_url if args.provider == 'gitlab' else 'github.com',
                    'repo': args.repo, 'subdir': args.subdir}
        matches = state.get('identity') == identity
        if args.history:
            print(json.dumps(state.get('history', []), indent=2))
            return
        if args.rollback:
            choices = [item for item in state.get('history', []) if item['sha'].startswith(args.rollback)] if matches else []
            choices = {item['sha']: item for item in choices}
            if len(choices) != 1:
                raise PullError('Rollback must match exactly one deployed commit for this repository/subdirectory')
            entry = next(iter(choices.values())).copy()
        else:
            token = os.environ.get('GITLAB_TOKEN' if args.provider == 'gitlab' else 'GITHUB_TOKEN', '')
            entry = resolve(args, token)
        if args.status:
            print(json.dumps({'deployed': state.get('sha') if matches else None,
                              'tracked': entry, 'pinned': bool(matches and state.get('pinned'))}, indent=2))
            return
        history = state.get('history', [])
        active = next((item for item in history if item.get('sha') == state.get('sha')), {})
        same_project = matches and active.get('project') == entry['project']
        keep = {name.casefold() for name in ALWAYS_KEEP | set(args.keep)}
        keep_fingerprint = hashlib.sha256(json.dumps(sorted(keep)).encode()).hexdigest()
        unchanged = same_project and state.get('sha') == entry['sha'] and state.get('keep_fingerprint') == keep_fingerprint
        if args.check and matches and state.get('pinned'):
            print('PINNED')
            return
        if unchanged and not args.purge and not args.rollback and not state.get('pinned'):
            print('UP-TO-DATE')
            return
        token = os.environ.get('GITLAB_TOKEN' if args.provider == 'gitlab' else 'GITHUB_TOKEN', '')
        index = tree_index(tree_rows(args, entry, token), args.subdir, keep)
        managed = state.get('managed') if same_project else None
        pending = state.get('pending_removals', {}) if same_project else {}
        if same_project and managed is None:
            try:
                managed = index if active['sha'] == entry['sha'] else tree_index(
                    tree_rows(args, active, token), args.subdir, keep)
            except PullError:
                print('Warning: previous tree unavailable; preserving untracked files', file=sys.stderr)
        copied, downloaded, deleted, blocked, pending = apply_index(
            target, index, managed, pending, keep, args.purge and not args.check and not args.rollback,
            lambda sha: fetch_blob(args, entry, token, sha))
        entry.update(at=datetime.now(timezone.utc).isoformat(), files=copied, deleted=deleted)
        history = [entry] + [item for item in state.get('history', []) if item.get('sha') != entry['sha']] if matches else [entry]
        new_state = dict(identity=identity, sha=entry['sha'], pinned=bool(args.rollback), history=history[:20],
                         managed=index, pending_removals=pending, keep_fingerprint=keep_fingerprint)
        fd, temporary = tempfile.mkstemp(prefix='.pull-state-', dir=target)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as output:
                json.dump(new_state, output, indent=2)
                output.write('\n')
            os.replace(temporary, target / STATE)
        finally:
            Path(temporary).unlink(missing_ok=True)
        print(f'DEPLOYED {entry["sha"]}: downloaded {downloaded}, copied {copied}, removed {deleted}' + ('; PINNED' if args.rollback else ''))
        if blocked:
            print(f'Kept {blocked} locally modified or unsafe removal candidates')
    finally:
        lock.unlink(missing_ok=True)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo', help='owner/repo or GitLab group/subgroup/project')
    parser.add_argument('--target', default='.', help='Destination directory (default: current directory)')
    parser.add_argument('--provider', choices=('github', 'gitlab'), default='github')
    parser.add_argument('--gitlab-url', default=os.environ.get('GITLAB_URL', 'https://gitlab.com'))
    parser.add_argument('--branch', default='main')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--pr', type=int, help='GitHub pull request number')
    source.add_argument('--mr', type=int, help='GitLab merge request IID')
    parser.add_argument('--subdir', default='.', help='Deploy only this repository subdirectory')
    parser.add_argument('--keep', action='append', default=[], help='Preserve a top-level name; repeat as needed')
    parser.add_argument('--purge', action='store_true', help='Remove unchanged copies of previously tracked files deleted from Git (manual run only)')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--check', action='store_true', help='Skip unchanged or pinned deployments')
    action.add_argument('--status', action='store_true', help='Print deployed/tracked state as JSON')
    action.add_argument('--history', action='store_true', help='Print deployment history as JSON')
    action.add_argument('--rollback', metavar='SHA', help='Deploy a recorded commit and pause --check')
    action.add_argument('--watch', action='store_true', help='Repeat --check while this process is running (never deletes)')
    parser.add_argument('--interval', type=int, default=60, help='Watch interval in seconds, 15–86400 (default: 60); does not change external cron')
    args = parser.parse_args(argv)
    if not 15 <= args.interval <= 86400:
        parser.error('--interval must be between 15 and 86400 seconds')
    if args.purge and (args.watch or args.check or args.rollback or args.status or args.history):
        parser.error('--purge must be used with a manual pull only')
    if (not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+', args.repo)
            or any(part in ('.', '..') for part in args.repo.split('/'))):
        parser.error('repo must be a repository path, not a URL')
    if args.provider == 'github' and len(args.repo.split('/')) != 2:
        parser.error('GitHub repo must be owner/name')
    if (args.pr is not None and (args.provider != 'github' or args.pr < 1)
            or args.mr is not None and (args.provider != 'gitlab' or args.mr < 1)):
        parser.error('--pr requires GitHub and --mr requires GitLab; numbers must be positive')
    parsed = urlsplit(args.gitlab_url)
    if parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        parser.error('--gitlab-url must be an HTTPS instance URL without credentials, query or fragment')
    args.gitlab_url = args.gitlab_url.rstrip('/')
    if args.rollback and not re.fullmatch(r'[0-9a-f]{7,40}', args.rollback):
        parser.error('--rollback must be a commit SHA or prefix (at least 7 characters)')
    relative_parts(args.subdir)
    for name in args.keep:
        if len(relative_parts(name)) != 1:
            parser.error('--keep must name a top-level file or directory')
    return args


def main(argv=None):
    try:
        args = parse_args(argv)
        if args.watch:
            args.check = True
            while True:
                try:
                    run(args)
                except (PullError, OSError, ValueError, RuntimeError) as exc:
                    print(f'error: {exc}', file=sys.stderr)
                time.sleep(args.interval)
        run(args)
        return 0
    except (PullError, OSError, ValueError, RuntimeError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    sys.exit(main())
