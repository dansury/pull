"""Local HTTP regression for both standalone PHP panels, without provider calls."""
import http.cookiejar
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPCookieProcessor, HTTPRedirectHandler, Request

ROOT = pathlib.Path(__file__).resolve().parents[1]
PHP = os.getenv('PHP_BINARY') or shutil.which('php')
PASSWORD = 'local-test-fixture-only'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@unittest.skipUnless(PHP, 'PHP CLI is not installed')
class PanelTest(unittest.TestCase):
    def test_password_protected_controls(self):
        for relative in ('pull.php', 'gitlab/pull-gitlab.php'):
            with self.subTest(installer=relative), tempfile.TemporaryDirectory() as temp:
                root = pathlib.Path(temp)
                script = root / pathlib.Path(relative).name
                shutil.copyfile(ROOT / relative, script)
                config, state = (root / f'{script.stem}{suffix}' for suffix in ('-config.php', '-state.json'))
                subprocess.run([PHP, '-n', '-r',
                                'file_put_contents($argv[1], "<?php return ".var_export(["repo"=>"fixture/repo", "purge"=>true,'
                                '"password_hash"=>password_hash($argv[2], PASSWORD_DEFAULT)], true).";");',
                                str(config), PASSWORD], check=True)
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1', 0))
                    port = sock.getsockname()[1]
                base = f'http://127.0.0.1:{port}/{script.name}'
                browser = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()), NoRedirect())
                with subprocess.Popen([PHP, '-n', '-S', f'127.0.0.1:{port}', '-t', temp],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as runner:
                    try:
                        for _ in range(50):
                            try:
                                browser.open(base, timeout=1)
                            except HTTPError as exc:
                                self.assertEqual(exc.code, 401)
                                break
                            except URLError:
                                time.sleep(0.05)
                        else:
                            self.fail('PHP fixture did not start or did not require a password')
                        with browser.open(Request(base, headers={'X-Pull-Password': PASSWORD}), timeout=2) as res:
                            html = res.read().decode()
                        self.assertRegex(html, r'id="prune" type="checkbox">')
                        csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', html).group(1)
                        self.assertFalse(state.exists(), 'opening the controls must not deploy')
                        for interval, token, expected in (('301', 'bad', 403), ('14', csrf, 422), ('301', csrf, 303)):
                            body = urlencode(dict(pull_action='interval', interval=interval, csrf=token)).encode()
                            with self.assertRaises(HTTPError) as response:
                                browser.open(Request(base, data=body), timeout=2)
                            self.assertEqual(response.exception.code, expected)
                        self.assertEqual(json.loads(state.read_text())['watch_interval'], 301)
                        with browser.open(base + '?watch=1', timeout=2) as res:
                            self.assertIn('max="86400" required value="301"', res.read().decode())
                    finally:
                        runner.terminate()
