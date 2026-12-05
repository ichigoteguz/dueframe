"""Exercise the managed Compose package with a synthetic owner and two disposable projects."""

import http.cookiejar
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, HTTPSHandler, ProxyHandler, Request, build_opener
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
OWNER = {'username': 'wizard-test', 'password': 'Leaf-Quarry-Ribbon-68!'}


def unused_port():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return listener.getsockname()[1]


class Project:
    def __init__(self, directory):
        self.directory = directory
        self.name = f'dueframe-setup-test-{uuid4().hex[:12]}'
        self.port = unused_port()
        self.backups = directory / 'backups'
        self.backups.mkdir(parents=True)
        if os.name != 'nt':
            # The container runs under a different UID. The outer temporary directory stays private.
            self.backups.chmod(0o777)
        (directory / 'docker.env').write_text('', encoding='ascii')
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(('COMPOSE_', 'DUEFRAME_MANAGED_'))}
        self.env.update(DUEFRAME_MANAGED_IMAGE=os.environ['DUEFRAME_TEST_IMAGE'],
                        DUEFRAME_MANAGED_BACKUPS=self.backups.as_posix(),
                        DUEFRAME_MANAGED_PORT=str(self.port))

    def compose(self, *args, input=None, failure=None):
        context = os.environ.get('DUEFRAME_TEST_DOCKER_CONTEXT')
        docker = ['docker', '--context', context] if context else ['docker']
        result = subprocess.run([*docker, 'compose', '--project-name', self.name, '--env-file',
                                 str(self.directory / 'docker.env'), '-f', str(ROOT / 'compose.managed.yaml'), *args],
                                env=self.env, capture_output=True, encoding='utf-8', errors='replace',
                                input=input, timeout=240)
        if failure:
            assert result.returncode and failure in result.stderr, result.stderr
        elif result.returncode:
            raise RuntimeError(f'{self.name} {args} failed:\n{result.stdout}\n{result.stderr}')
        return result.stdout.strip()

    def setup(self, action, *args, **kwargs):
        method = ('exec', '-T') if self.running else ('run', '--rm', '-T', '--no-deps')
        return self.compose(*method, 'web', 'python', 'manage.py', 'prepare_dueframe_install', action, *args, **kwargs)

    running = False

    def start(self):
        self.compose('up', '-d', '--wait', '--wait-timeout', '110', 'web', 'backup', 'caddy')
        self.running = True
        assert self.compose('port', 'caddy', '443') == f'127.0.0.1:{self.port}'
        assert not self.compose('--profile', 'phone', 'ps', '-q', 'phone')
        root = self.directory / 'test-ca.crt'
        for attempt in range(15):
            try:
                self.compose('cp', 'caddy:/data/caddy/pki/authorities/local/root.crt', str(root))
                break
            except RuntimeError:
                if attempt == 14:
                    raise
                time.sleep(1)
        self.root = root
        self.site = f'https://127.0.0.1:{self.port}'
        self.browser = self.opener()
        for attempt in range(15):
            try:
                with self.browser.open(self.site + '/health/', timeout=5) as response:
                    assert response.read() == b'ok'
                break
            except OSError:
                if attempt == 14:
                    raise
                time.sleep(1)

    def opener(self):
        return build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=self.root)),
                            HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def sign_in(self):
        url = self.site + '/login/'
        browser = self.opener()
        with browser.open(url, timeout=5) as response:
            html = response.read().decode()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', html)[1]
        data = urlencode({**OWNER, 'csrfmiddlewaretoken': token}).encode()
        request = Request(url, data, headers={'Referer': url, 'Origin': self.site})
        with browser.open(request, timeout=10) as response:
            assert response.geturl() == self.site + '/', response.geturl()
            assert b'Overview' in response.read()

    def test_phone_gateway(self):
        # A second loopback address exercises the phone gateway without sharing test data on the LAN.
        self.env['DUEFRAME_MANAGED_LAN'] = '127.0.0.2'
        self.compose('up', '-d', '--wait', 'web', 'backup', 'caddy')
        self.compose('--profile', 'phone', 'up', '-d', '--no-deps', 'phone')
        assert self.compose('--profile', 'phone', 'port', 'phone', '443') == f'127.0.0.2:{self.port}'
        for attempt in range(15):
            try:
                with self.browser.open(f'https://127.0.0.2:{self.port}/health/', timeout=5) as response:
                    assert response.read() == b'ok'
                break
            except OSError:
                if attempt == 14:
                    raise
                time.sleep(1)
        self.compose('--profile', 'phone', 'stop', 'phone')
        assert not self.compose('--profile', 'phone', 'ps', '-q', 'phone')

    def close(self):
        self.compose('--profile', 'phone', 'down', '--volumes', '--remove-orphans')


def smoke():
    with tempfile.TemporaryDirectory(prefix='dueframe-installer-', dir=os.environ.get('DUEFRAME_TEST_DIRECTORY')) as work:
        first = Project(Path(work) / 'first')
        restored = Project(Path(work) / 'restored')
        try:
            assert first.setup('status') == 'empty'
            first.start()
            assert first.setup('status') == 'needs-owner'
            first.setup('owner', input=json.dumps({**OWNER, 'password': 'password'}), failure='too common')
            first.setup('owner', input=json.dumps(OWNER))
            assert first.setup('status') == 'ready'
            first.setup('owner', input=json.dumps(OWNER), failure='already exists')
            first.sign_in()
            original_certificate = first.root.read_bytes()
            first.start()
            assert first.root.read_bytes() == original_certificate
            first.sign_in()
            print('Verified first run, owner validation, repeat setup, local-only HTTPS, and browser sign-in.', flush=True)

            if os.name != 'nt' or os.environ.get('DUEFRAME_TEST_PHONE_GATEWAY') == '1':
                first.test_phone_gateway()
                print('Verified the optional gateway and shared CA on a second loopback address.', flush=True)

            backup_path = first.compose('exec', '-T', 'web', 'python', 'manage.py', 'backup_dueframe')
            filename = backup_path.rsplit('/', 1)[-1]
            shutil.copyfile(first.backups / filename, restored.backups / filename)
            (restored.backups / 'invalid.zip').write_text('Not a Dueframe archive', encoding='ascii')
            restored.setup('restore', '/backups/invalid.zip', failure='Unable to read or validate')
            assert restored.setup('status') == 'empty'
            restored.setup('restore', f'/backups/{filename}')
            assert restored.setup('status') == 'ready'
            restored.setup('restore', f'/backups/{filename}', failure='before creating or starting')
            restored.start()
            assert original_certificate != restored.root.read_bytes()
            restored.sign_in()
            first.sign_in()
            print('Verified invalid archive handling, backup restore, refusal to overwrite, and separate TLS/data volumes.', flush=True)
        finally:
            try:
                restored.close()
            finally:
                first.close()


if __name__ == '__main__':
    smoke()
