import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request
from zipfile import ZipFile, ZipInfo

SPEC = importlib.util.spec_from_file_location('pull', Path(__file__).parents[1] / 'pull.py')
pull = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pull)


def archive(files):
    output = io.BytesIO()
    with ZipFile(output, 'w') as zip_file:
        for name, body in files.items():
            zip_file.writestr(name, body)
    return output.getvalue()


class PullTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.target = Path(self.temporary.name) / 'site'
        self.target.mkdir()
        self.sha = 'a' * 40
        self.content = archive({'repo-root/public/index.html': 'new', 'repo-root/public/.env': 'remote',
                                'repo-root/public/pull.py': 'remote updater'})

    def args(self, *extra):
        return pull.parse_args(['owner/repo', '--target', str(self.target), '--subdir', 'public', *extra])

    def deploy(self, args):
        with patch.object(pull, 'api', return_value={'sha': self.sha}), patch.object(
                pull, 'open_url', side_effect=lambda *unused: io.BytesIO(self.content)), contextlib.redirect_stdout(io.StringIO()):
            pull.run(args)

    def test_deploy_keep_purge_check_rollback_and_unpin(self):
        (self.target / '.env').write_text('local')
        (self.target / 'pull.py').write_text('updater')
        (self.target / 'obsolete').write_text('old')
        self.deploy(self.args('--keep', '.env', '--purge'))
        self.assertEqual((self.target / 'index.html').read_text(), 'new')
        self.assertEqual((self.target / '.env').read_text(), 'local')
        self.assertEqual((self.target / 'pull.py').read_text(), 'updater')
        self.assertFalse((self.target / 'obsolete').exists())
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
        with patch.object(pull, 'api', return_value={'sha': self.sha}), patch.object(
                pull, 'open_url', side_effect=pull.PullError('HTTP 404')):
            with self.assertRaises(pull.PullError):
                pull.run(self.args('--purge'))
        self.assertTrue((self.target / 'obsolete').exists())
        self.assertFalse((self.target / pull.STATE).exists())
        self.assertFalse((self.target / pull.LOCK).exists())

    def test_failed_copy_prevents_purge_and_state_write(self):
        (self.target / 'obsolete').write_text('old')
        with patch.object(pull.shutil, 'copy2', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.deploy(self.args('--purge'))
        self.assertTrue((self.target / 'obsolete').exists())
        self.assertFalse((self.target / pull.STATE).exists())

    def test_archive_rejects_traversal_absolute_paths_and_symlinks(self):
        for name in ['root/../../escape', '/absolute', 'root/C:/bad', 'root/..\\escape', 'root/NUL.txt']:
            with self.subTest(name=name), self.assertRaises(pull.PullError):
                pull.unpack(io.BytesIO(archive({name: 'bad'})), self.target / 'extract', '.')
        data = io.BytesIO()
        with ZipFile(data, 'w') as zip_file:
            info = ZipInfo('root/link')
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zip_file.writestr(info, '../../outside')
        with self.assertRaises(pull.PullError):
            pull.unpack(io.BytesIO(data.getvalue()), self.target / 'extract', '.')

    def test_gitlab_nested_project_slash_branch_and_fork_mr(self):
        args = pull.parse_args(['team/group/project', '--provider', 'gitlab', '--branch', 'feature/test'])
        with patch.object(pull, 'api', return_value={'id': self.sha}) as api:
            pull.resolve(args, 'secret')
            self.assertIn('projects/team%2Fgroup%2Fproject/repository/commits/feature%2Ftest', api.call_args.args[0])
        args.mr = 42
        with patch.object(pull, 'api', return_value={'sha': self.sha, 'source_project_id': 123}) as api:
            entry = pull.resolve(args, 'secret')
            self.assertIn('/merge_requests/42', api.call_args.args[0])
        self.assertIn('/projects/123/repository/archive.zip?sha=' + self.sha, pull.archive_url(args, entry))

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
