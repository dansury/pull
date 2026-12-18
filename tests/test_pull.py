import base64
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request

SPEC = importlib.util.spec_from_file_location('pull', Path(__file__).parents[1] / 'pull.py')
pull = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pull)


def git_sha(content):
    data = content.encode()
    return hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()


class PullTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.target = Path(self.temporary.name) / 'site'
        self.target.mkdir()
        self.sha = 'a' * 40
        self.content = {'index.html': 'new', '.env': 'remote', 'pull.py': 'remote updater'}
        self.downloads = []
        self.tree = {}
        self.fail_blob = None

    def args(self, *extra):
        return pull.parse_args(['owner/repo', '--target', str(self.target), '--subdir', 'public', *extra])

    @staticmethod
    def tree_id(commit):
        return hashlib.sha1(('tree:' + commit).encode()).hexdigest()

    def fixture_api(self, url, token, provider):
        if '/git/trees/' in url:
            revision = url.split('/git/trees/', 1)[1].split('?', 1)[0]
            contents = self.tree[revision]
            return {'sha': revision, 'truncated': False, 'tree': [
                {'path': 'public', 'type': 'tree'},
                *[{'path': 'public/' + file, 'sha': git_sha(body), 'mode': '100644', 'type': 'blob'}
                  for file, body in contents.items()]]}
        if '/git/blobs/' in url:
            sha = url.rsplit('/', 1)[-1]
            self.downloads.append(sha)
            if sha == self.fail_blob:
                raise pull.PullError('Blob unavailable')
            content = next(body for files in self.tree.values() for body in files.values() if git_sha(body) == sha)
            return {'content': base64.b64encode(content.encode()).decode(), 'encoding': 'base64',
                    'size': len(content.encode()), 'sha': sha}
        if '/git/commits/' in url:
            revision = url.rsplit('/', 1)[-1]
            return {'sha': revision, 'tree': {'sha': self.tree_id(revision)}}
        if '/commits/' in url:
            return {'sha': self.sha, 'commit': {'tree': {'sha': self.tree_id(self.sha)}}}
        raise AssertionError('Unexpected URL: ' + url)

    def deploy(self, args):
        self.tree[self.tree_id(self.sha)] = self.content.copy()
        with patch.object(pull, 'api', side_effect=self.fixture_api), contextlib.redirect_stdout(io.StringIO()):
            pull.run(args)

    def test_deploy_keep_purge_check_rollback_and_unpin(self):
        (self.target / '.env').write_text('local')
        (self.target / 'pull.py').write_text('updater')
        (self.target / 'obsolete').write_text('old')
        self.deploy(self.args('--keep', '.env', '--purge'))
        self.assertEqual((self.target / 'index.html').read_text(), 'new')
        self.assertEqual((self.target / '.env').read_text(), 'local')
        self.assertEqual((self.target / 'pull.py').read_text(), 'updater')
        self.assertTrue((self.target / 'obsolete').exists())
        self.assertEqual(self.downloads, [git_sha('new')])
        first = self.sha
        self.sha = 'b' * 40
        self.deploy(self.args())
        self.deploy(self.args('--rollback', first[:8]))
        self.assertTrue(pull.read_state(self.target)['pinned'])
        with patch.object(pull, 'api', return_value={'sha': self.sha}), patch.object(pull, 'open_url') as download:
            with contextlib.redirect_stdout(io.StringIO()) as output:
                pull.run(self.args('--check'))
            self.assertEqual(output.getvalue().strip(), 'PINNED')
            download.assert_not_called()
        self.deploy(self.args())
        self.assertFalse(pull.read_state(self.target)['pinned'])
        with patch.object(pull, 'api', return_value={'sha': self.sha}), patch.object(pull, 'open_url') as download:
            with contextlib.redirect_stdout(io.StringIO()) as output:
                pull.run(self.args('--check'))
            self.assertEqual(output.getvalue().strip(), 'UP-TO-DATE')
            download.assert_not_called()

    def test_failed_download_does_not_copy_purge_or_update_state(self):
        (self.target / 'obsolete').write_text('keep on failure')
        self.content.update(a='staged', z='failure')
        self.fail_blob = git_sha('failure')
        with self.assertRaises(pull.PullError):
            self.deploy(self.args('--purge'))
        self.assertFalse((self.target / 'a').exists())
        self.assertTrue((self.target / 'obsolete').exists())
        self.assertFalse((self.target / pull.STATE).exists())
        self.assertFalse((self.target / pull.LOCK).exists())

    def test_failed_copy_prevents_purge_and_state_write(self):
        (self.target / 'obsolete').write_text('old')
        with patch.object(pull.shutil, 'copyfile', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.deploy(self.args('--purge'))
        self.assertTrue((self.target / 'obsolete').exists())
        self.assertFalse((self.target / pull.STATE).exists())

    def test_rejects_traversal_absolute_paths_and_symlinks(self):
        for name in ['root/../../escape', '/absolute', 'root/C:/bad', 'root/..\\escape', 'root/NUL.txt']:
            with self.subTest(name=name), self.assertRaises(pull.PullError):
                pull.tree_index([{'path': name}], '.', set())
        with self.assertRaises(pull.PullError):
            pull.tree_index([{'path':'link','type':'blob','mode':'120000','sha':git_sha('outside')}], '.', set())

    def test_delete_is_manual_and_preserves_local_edits(self):
        self.content.update(old='previous', edited='previous', steady='unchanged')
        self.deploy(self.args())
        (self.target / 'edited').write_text('operator edit')
        self.sha = 'b' * 40
        self.downloads.clear()
        self.content = {'index.html':'revised','steady':'unchanged'}
        self.deploy(self.args('--check'))
        self.assertEqual(self.downloads, [git_sha('revised')])
        self.assertTrue((self.target / 'old').exists())
        self.deploy(self.args('--purge'))
        self.assertFalse((self.target / 'old').exists())
        self.assertEqual((self.target / 'edited').read_text(), 'operator edit')
        self.assertEqual(self.downloads, [git_sha('revised')])

    def test_manual_unchanged_head_skips_tree_and_blob_requests(self):
        self.deploy(self.args())
        (self.target / 'index.html').write_text('local edit')
        with patch.object(pull, 'api', return_value={'sha': self.sha}) as requests, contextlib.redirect_stdout(io.StringIO()) as output:
            pull.run(self.args())
        self.assertEqual(output.getvalue().strip(), 'UP-TO-DATE')
        requests.assert_called_once()
        self.assertIn('/commits/', requests.call_args.args[0])
        self.assertEqual((self.target / 'index.html').read_text(), 'local edit')

    def test_repository_delta_does_not_restore_local_drift(self):
        self.content.update(steady='original', removed='old', missing='original missing')
        self.deploy(self.args())
        (self.target / 'steady').write_text('local edit')
        (self.target / 'missing').unlink()
        self.content.update({'index.html': 'revised'})
        del self.content['removed']
        self.sha = 'b' * 40
        self.downloads.clear()
        self.deploy(self.args())
        self.assertEqual(self.downloads, [git_sha('revised')])
        self.assertEqual((self.target / 'steady').read_text(), 'local edit')
        self.assertFalse((self.target / 'missing').exists())
        self.assertTrue((self.target / 'removed').exists())
        self.deploy(self.args('--purge'))
        self.assertEqual(self.downloads, [git_sha('revised')])
        self.assertFalse((self.target / 'removed').exists())

    def test_same_revision_rechecks_when_keep_configuration_changes(self):
        self.content.update({'extra.txt': 'optional', '.claude/skills/tool': 'source tooling'})
        self.deploy(self.args('--keep', 'extra.txt'))
        self.assertFalse((self.target / 'extra.txt').exists())
        self.downloads.clear()
        self.deploy(self.args())
        self.assertEqual(self.downloads, [git_sha('optional')])
        self.assertEqual((self.target / 'extra.txt').read_text(), 'optional')
        self.assertFalse((self.target / '.claude').exists())

    def test_gitlab_paginated_tree_and_fork_blob(self):
        args = pull.parse_args(['group/repo', '--provider', 'gitlab', '--mr', '42'])
        entry = {'sha': self.sha, 'project': '123'}
        page = [{'path': f'file{i}'} for i in range(100)]
        with patch.object(pull, 'open_url', side_effect=[io.BytesIO(json.dumps(page).encode()),
                                                         io.BytesIO(b'[{"path":"last"}]')]) as rpc:
            rows = pull.tree_rows(args, entry, 'test')
        self.assertEqual(len(rows), 101)
        self.assertIn(f'/projects/123/repository/tree?ref={self.sha}', rpc.call_args.args[0])
        self.assertIn('page=2', rpc.call_args.args[0])
        sha = git_sha('data')
        with patch.object(pull, 'api', return_value={'sha':sha,'size':4,'encoding':'base64','content':'ZGF0YQ=='}) as rpc:
            self.assertEqual(pull.fetch_blob(args, entry, '', sha), b'data')
        self.assertTrue(rpc.call_args.args[0].endswith('/projects/123/repository/blobs/' + sha))

    def test_watch_interval_and_no_purge(self):
        args = self.args('--watch','--interval','450')
        self.assertEqual(args.interval, 450)
        self.assertFalse(args.purge)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.args('--watch','--purge')

    def test_watch_uses_requested_cadence_and_check_mode(self):
        with patch.object(pull, 'run') as check, patch.object(pull.time, 'sleep', side_effect=KeyboardInterrupt) as sleep:
            status = pull.main(['owner/repo', '--watch', '--interval', '300'])
        self.assertEqual(status, 130)
        self.assertTrue(check.call_args.args[0].check)
        self.assertFalse(check.call_args.args[0].purge)
        sleep.assert_called_once_with(300)

    def test_blob_with_wrong_hash_or_size_is_rejected(self):
        args = self.args()
        sha = git_sha('data')
        entry = {'sha': self.sha, 'project': 'owner/repo'}
        for blob in ({'sha': sha, 'size': 3, 'encoding': 'base64', 'content': 'ZGF0YQ=='},
                     {'sha': sha, 'size': 4, 'encoding': 'base64', 'content': 'aGFjaw=='}):
            with patch.object(pull, 'api', return_value=blob), self.assertRaises(pull.PullError):
                pull.fetch_blob(args, entry, '', sha)

    def test_github_reads_distinct_immutable_tree_for_commit(self):
        tree = self.tree_id(self.sha)
        entry = {'sha': self.sha, 'project': 'owner/repo'}
        replies = [{'sha': self.sha, 'tree': {'sha': tree}}, {'sha': tree, 'truncated': False, 'tree': []}]
        with patch.object(pull, 'api', side_effect=replies) as api:
            self.assertEqual(pull.tree_rows(self.args(), entry, ''), [])
            self.assertTrue(api.call_args_list[0].args[0].endswith('/git/commits/' + self.sha))
            self.assertTrue(api.call_args_list[1].args[0].endswith('/git/trees/' + tree + '?recursive=1'))

    def test_truncated_github_tree_never_downloads(self):
        with patch.object(pull, 'api', side_effect=[{'sha': self.sha, 'commit': {'tree': {'sha': self.tree_id(self.sha)}}}, {'truncated': True, 'tree': []}]), \
                self.assertRaises(pull.PullError):
            pull.run(self.args())
        self.assertFalse((self.target / pull.STATE).exists())

    def test_gitlab_nested_project_slash_branch_and_fork_mr(self):
        args = pull.parse_args(['team/group/project', '--provider', 'gitlab', '--branch', 'feature/test'])
        with patch.object(pull, 'api', return_value={'id': self.sha}) as api:
            pull.resolve(args, 'secret')
            self.assertIn('projects/team%2Fgroup%2Fproject/repository/commits/feature%2Ftest', api.call_args.args[0])
        args.mr = 42
        with patch.object(pull, 'api', return_value={'sha': self.sha, 'source_project_id': 123}) as api:
            entry = pull.resolve(args, 'secret')
            self.assertIn('/merge_requests/42', api.call_args.args[0])
        self.assertTrue(pull.project_url(args, entry).endswith('/projects/123'))

    def test_github_pr_and_slash_branch(self):
        args = self.args('--pr', '5')
        with patch.object(pull, 'api', return_value={'head': {'sha': self.sha}}) as api:
            self.assertEqual(pull.resolve(args, '')['sha'], self.sha)
            self.assertTrue(api.call_args.args[0].endswith('/pulls/5'))
        args.pr = None
        args.branch = 'feature/test'
        with patch.object(pull, 'api', return_value={'sha': self.sha}) as api:
            pull.resolve(args, '')
            self.assertTrue(api.call_args.args[0].endswith('/commits/feature%2Ftest'))

    def test_history_does_not_request_network(self):
        self.deploy(self.args())
        with patch.object(pull, 'open_url') as request, contextlib.redirect_stdout(io.StringIO()) as output:
            pull.run(self.args('--history'))
        request.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())[0]['sha'], self.sha)

    def test_changed_subdirectory_is_not_skipped(self):
        self.deploy(self.args())
        args = self.args('--check')
        args.subdir = '.'
        self.deploy(args)
        self.assertTrue((self.target / 'public/index.html').exists())

    def test_lock_prevents_concurrent_update(self):
        (self.target / pull.LOCK).write_text('another process')
        with patch.object(pull, 'open_url') as request, self.assertRaises(pull.PullError):
            pull.run(self.args())
        request.assert_not_called()
        self.assertTrue((self.target / pull.LOCK).exists())

    def test_redirect_strips_cross_host_credentials(self):
        req = Request('https://api.github.com/archive', headers={'Authorization': 'Bearer secret', 'Private-token': 'secret'})
        handler = pull.SafeRedirect()
        redirected = handler.redirect_request(req, None, 302, '', {}, 'https://codeload.github.com/archive')
        self.assertIsNone(redirected.get_header('Authorization'))
        self.assertIsNone(redirected.get_header('Private-token'))
        with self.assertRaises(pull.PullError):
            handler.redirect_request(req, None, 302, '', {}, 'http://example.com/archive')

    def test_destination_symlink_is_rejected(self):
        outside = Path(self.temporary.name) / 'outside'
        outside.mkdir()
        try:
            (self.target / 'index.html').symlink_to(outside / 'file')
        except OSError:
            self.skipTest('Creating symlinks requires Windows developer mode')
        with self.assertRaises(pull.PullError):
            self.deploy(self.args())
        self.assertFalse((outside / 'file').exists())


if __name__ == '__main__':
    unittest.main()
