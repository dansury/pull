#!/usr/bin/env python3
"""Deploy a GitHub/GitLab repository archive locally (Python 3.9+, stdlib only)."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
import tempfile
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

STATE = '.pull-state.json'
LOCK = '.pull.lock'
ALWAYS_KEEP = {STATE, LOCK, '.git', 'pull.py'}


class PullError(Exception):
    pass


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != 'https':
            raise PullError('Refusing an archive redirect without HTTPS')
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
        try:
            data = json.load(response)
        except (ValueError, UnicodeError):
            raise PullError('API returned invalid JSON') from None
    if not isinstance(data, dict):
        raise PullError('API returned an unexpected response')
    return data


def resolve(args, token):
    project = args.repo
    if args.provider == 'github':
        base = 'https://api.github.com/repos/' + project
        data = api(base + (f'/pulls/{args.pr}' if args.pr else '/commits/' + quote(args.branch, safe='')),
                   token, args.provider)
        sha = data.get('head', {}).get('sha') if args.pr else data.get('sha')
        label = f'PR #{args.pr}' if args.pr else f'branch {args.branch}'
    else:
        base = args.gitlab_url + '/api/v4/projects/' + quote(project, safe='')
        data = api(base + (f'/merge_requests/{args.mr}' if args.mr else
                          '/repository/commits/' + quote(args.branch, safe='')), token, args.provider)
        sha = data.get('sha') if args.mr else data.get('id')
        if args.mr:
            project = str(data.get('source_project_id') or args.repo)
        label = f'MR !{args.mr}' if args.mr else f'branch {args.branch}'
    if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-fA-F]{40,64}', sha):
        raise PullError('API did not return a valid commit SHA; no files changed')
    return {'sha': sha, 'project': project, 'label': label}


def archive_url(args, entry):
    if args.provider == 'github':
        return f'https://api.github.com/repos/{args.repo}/zipball/{entry["sha"]}'
    return (args.gitlab_url + '/api/v4/projects/' + quote(entry['project'], safe='')
            + '/repository/archive.zip?' + urlencode({'sha': entry['sha']}))


def relative_parts(value):
    if '\\' in value or '\x00' in value or value.startswith('/'):
        raise PullError('Paths must be relative and use forward slashes')
    parts = PurePosixPath(value).parts
    for part in parts:
        if (part == '..' or any(c in part for c in ':<>"|?*') or part.endswith((' ', '.'))
                or re.fullmatch(r'(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?', part)):
            raise PullError('Unsafe path in subdirectory or archive')
    return parts


def unpack(archive, destination, subdir):
    with ZipFile(archive) as zip_file:
        members = []
        roots = set()
        for info in zip_file.infolist():
            parts = relative_parts(info.filename)
            if not parts:
                continue
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)):
                raise PullError('Archive contains a symlink or special file')
            roots.add(parts[0])
            members.append((info, parts))
        if len(roots) != 1:
            raise PullError('Expected an archive with one repository root directory')
        # Validate every entry before extracting anything.
        for info, parts in members:
            path = destination.joinpath(*parts)
            if info.is_dir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with zip_file.open(info) as source, path.open('wb') as output:
                    shutil.copyfileobj(source, output)
                if mode := (info.external_attr >> 16) & 0o777:
                    path.chmod(mode)
    source = destination.joinpath(next(iter(roots)), *relative_parts(subdir))
    if not source.is_dir():
        raise PullError(f'Subdirectory {subdir!r} does not exist in archive')
    return source


def same_file(a, b):
    if not b.is_file() or a.stat().st_size != b.stat().st_size:
        return False
    def digest(path):
        result = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                result.update(block)
        return result.digest()
    return digest(a) == digest(b)


def sync_tree(source, target, keep, purge):
    # Preflight the destination before writes: never follow existing links/junctions.
    files, directories = [], []
    for path in source.rglob('*'):
        relative = path.relative_to(source)
        if relative.parts[0].casefold() in keep:
            continue
        dest = target / relative
        for node in (dest, *dest.parents):
            if node == target:
                break
            if node.is_symlink() or (hasattr(node, 'is_junction') and node.is_junction()):
                raise PullError(f'Destination contains a link: {relative}')
        if dest.exists() and path.is_dir() != dest.is_dir():
            raise PullError(f'File/directory conflict: {relative}')
        (directories if path.is_dir() else files).append((path, dest))
    for _, dest in sorted(directories, key=lambda pair: len(pair[1].parts)):
        dest.mkdir(parents=True, exist_ok=True)
    copied = 0
    for path, dest in files:
        if same_file(path, dest):
            continue
        # Complete each individual file before replacing the old version.
        fd, temporary = tempfile.mkstemp(prefix='.pull-copy-', dir=dest.parent)
        os.close(fd)
        try:
            shutil.copy2(path, temporary)
            os.replace(temporary, dest)
        finally:
            Path(temporary).unlink(missing_ok=True)
        copied += 1
    deleted = 0
    if purge:
        # Only run after all copies succeeded. Do not descend into destination links.
        def remove_extra(src, dst):
            nonlocal deleted
            for path in dst.iterdir():
                if dst == target and path.name.casefold() in keep:
                    continue
                expected = src / path.name
                linked = path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())
                if not expected.exists():
                    if path.is_dir() and not linked:
                        shutil.rmtree(path)
                    elif linked and path.is_dir() and not path.is_symlink():
                        path.rmdir()
                    else:
                        path.unlink()
                    deleted += 1
                elif path.is_dir() and not linked:
                    remove_extra(expected, path)
        remove_extra(source, target)
    return copied, deleted


def read_state(target):
    path = target / STATE
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or not isinstance(data.get('history', []), list):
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
        if args.check and matches and (state.get('pinned') or state.get('sha') == entry['sha']):
            print('PINNED' if state.get('pinned') else 'UP-TO-DATE')
            return
        token = os.environ.get('GITLAB_TOKEN' if args.provider == 'gitlab' else 'GITHUB_TOKEN', '')
        with tempfile.TemporaryDirectory(prefix='pull-') as temporary:
            temp = Path(temporary)
            archive = temp / 'repo.zip'
            with open_url(archive_url(args, entry), token, args.provider) as response, archive.open('wb') as output:
                shutil.copyfileobj(response, output)
            source = unpack(archive, temp / 'extracted', args.subdir)
            keep = {name.casefold() for name in ALWAYS_KEEP | set(args.keep)}
            copied, deleted = sync_tree(source, target, keep, args.purge)
        entry.update(at=datetime.now(timezone.utc).isoformat(), files=copied, deleted=deleted)
        history = [entry] + [item for item in state.get('history', []) if item.get('sha') != entry['sha']] if matches else [entry]
        new_state = dict(identity=identity, sha=entry['sha'], pinned=bool(args.rollback), history=history[:20])
        fd, temporary = tempfile.mkstemp(prefix='.pull-state-', dir=target)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as output:
                json.dump(new_state, output, indent=2)
                output.write('\n')
            os.replace(temporary, target / STATE)
        finally:
            Path(temporary).unlink(missing_ok=True)
        print(f'DEPLOYED {entry["sha"]}: copied {copied}, removed {deleted}' + ('; PINNED' if args.rollback else ''))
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
    parser.add_argument('--purge', action='store_true', help='Remove extra destination files except preserved names')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--check', action='store_true', help='Skip unchanged or pinned deployments')
    action.add_argument('--status', action='store_true', help='Print deployed/tracked state as JSON')
    action.add_argument('--history', action='store_true', help='Print deployment history as JSON')
    action.add_argument('--rollback', metavar='SHA', help='Deploy a recorded commit and pause --check')
    args = parser.parse_args(argv)
    if not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+', args.repo):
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
    if args.rollback and not re.fullmatch(r'[0-9a-fA-F]{7,64}', args.rollback):
        parser.error('--rollback must be a commit SHA or prefix (at least 7 characters)')
    relative_parts(args.subdir)
    for name in args.keep:
        if len(relative_parts(name)) != 1:
            parser.error('--keep must name a top-level file or directory')
    return args


def main(argv=None):
    try:
        run(parse_args(argv))
        return 0
    except (PullError, OSError, ValueError, RuntimeError, BadZipFile) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
