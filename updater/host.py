"""Run the Dueframe update queue on the Docker host using only the standard library."""

import argparse
import hashlib
import json
import logging
import os
import re
import ssl
import stat
import subprocess
import tarfile
import tempfile
import time
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


REPO = 'ichigoteguz/dueframe'
SOURCE = f'https://github.com/{REPO}'
API = f'https://api.github.com/repos/{REPO}'
IMAGE = re.compile(rf'ghcr\.io/{REPO}@sha256:[0-9a-f]{{64}}')
VERSION = re.compile(r'v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')
PROTOCOL = 1
ACTIVE_PHASES = {'checking', 'installing', 'restarting'}
LOG = logging.getLogger(__name__)

CHECKPOINT = '''
import sqlite3, sys, tarfile
from pathlib import Path

root = Path('/var/lib/dueframe')
with sqlite3.connect(f'file:{root / "dueframe.sqlite3"}?mode=ro', uri=True) as db:
    if db.execute('PRAGMA quick_check').fetchall() != [('ok',)] or db.execute('PRAGMA foreign_key_check').fetchone():
        raise RuntimeError('The database failed checkpoint verification')
with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as out:
    for path in sorted(root.iterdir()):
        out.add(path, arcname=path.name)
'''

RESTORE = '''
import shutil, sys, tarfile, tempfile
from pathlib import Path

root = Path('/var/lib/dueframe')
with tempfile.TemporaryDirectory(dir=root, prefix='.update-restore-') as temporary:
    staging = Path(temporary)
    with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as snapshot:
        snapshot.extractall(staging, filter='data')
    for path in root.iterdir():
        if path != staging:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
    for path in staging.iterdir():
        path.replace(root / path.name)
'''


def version_key(raw):
    match = VERSION.fullmatch(raw) if isinstance(raw, str) and len(raw) <= 40 else None
    return tuple(map(int, match.groups())) if match else ()


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return default


def atomic_write(path, value, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        pending = Path(handle.name)
        try:
            payload = value if isinstance(value, bytes) else json.dumps(value).encode('utf-8')
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
            pending.chmod(mode)
            handle.close()
            pending.replace(path)
            if os.name != 'nt':
                directory = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            pending.unlink(missing_ok=True)


@contextmanager
def exclusive(path):
    with path.open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def github_json(url):
    request = Request(url, headers={'Accept': 'application/json', 'User-Agent': 'Dueframe-updater'})
    with urlopen(request, timeout=12) as response:
        payload = response.read(1024 * 1024 + 1)
    if len(payload) > 1024 * 1024:
        raise ValueError('Release metadata exceeds the size limit.')
    return json.loads(payload)


def latest_release():
    try:
        release = github_json(f'{API}/releases/latest')
    except HTTPError as error:
        if error.code == 404:
            return None
        raise
    version = release.get('tag_name')
    if release.get('draft') is not False or release.get('prerelease') is not False or not version_key(version):
        raise ValueError('The official repository did not return a stable release.')
    url = f'{SOURCE}/releases/download/{version}/dueframe-update.json'
    notes = f'{SOURCE}/releases/tag/{version}'
    if not any(asset.get('browser_download_url') == url for asset in release.get('assets', [])):
        return {'version': version, 'notes': notes, 'compatible': False, 'missing_manifest': True}
    manifest = github_json(url)
    digest, revision = manifest.get('image'), manifest.get('revision')
    if (manifest.get('schema') != 1 or manifest.get('version') != version
            or not isinstance(digest, str) or not IMAGE.fullmatch(digest)
            or not isinstance(revision, str) or not re.fullmatch('[0-9a-f]{40}', revision)
            or github_json(f'{API}/commits/{version}').get('sha') != revision):
        raise ValueError('The release manifest does not match the official stable release.')
    minimum = manifest.get('minimum_updater')
    return {'version': version, 'notes': notes, 'compatible': type(minimum) is int and 1 <= minimum <= PROTOCOL,
            'image': digest, 'revision': revision}


class Updater:
    def __init__(self, config_file):
        self.config = read_json(config_file)
        self.root = config_file.parent
        self.private = self.root / 'private'
        self.public = self.root / 'public'
        self.requests = self.root / 'requests'
        self.override = self.root / 'compose.dueframe-update.json'
        self.journal = self.private / 'journal.json'
        self.installed = self.private / 'installed.json'
        self.maintenance = self.public / 'maintenance'
        self.services = self.config['services']
        self.env = dict(os.environ, **self.config.get('environment', {}))
        self.docker = [self.config['docker'], *self.config.get('docker_options', [])]
        self.compose_base = ['compose', '-p', self.config['project'], '--project-directory', self.config['project_dir']]
        for file in self.config['compose_files']:
            self.compose_base.extend(['-f', file])
        self.status = read_json(self.public / 'status.json', {})

    def installed_version(self):
        return read_json(self.installed, self.config.get('installed', 'Local build'))

    def publish(self, phase, message, **fields):
        self.status.update(fields, phase=phase, message=message, installed=self.installed_version())
        atomic_write(self.public / 'status.json', self.status, 0o644)

    def command(self, *args, stdout=subprocess.PIPE, stdin=None, timeout=180):
        process = subprocess.run([*self.docker, *args], cwd=self.config['project_dir'], env=self.env,
                                 stdin=stdin if stdin is not None else subprocess.DEVNULL,
                                 stdout=stdout, stderr=subprocess.PIPE, timeout=timeout,
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if process.returncode:
            raise RuntimeError(f'Docker step failed ({process.returncode}): {process.stderr.decode(errors="replace")[-2000:]}')
        return process.stdout

    def compose(self, *args, **kwargs):
        return self.command(*self.compose_base, '-f', str(self.override), *args, **kwargs)

    def set_override(self, image=None):
        services = {name: {'image': image, 'pull_policy': 'never'} if image else {} for name in self.services}
        services['web'].update({
            'environment': {'DUEFRAME_UPDATE_DIR': '/run/dueframe-updates'},
            'volumes': [
                {'type': 'bind', 'source': self.public.as_posix(), 'target': '/run/dueframe-updates/public',
                 'read_only': True, 'bind': {'create_host_path': False}},
                {'type': 'bind', 'source': self.requests.as_posix(), 'target': '/run/dueframe-updates/requests',
                 'bind': {'create_host_path': False}},
            ],
        })
        atomic_write(self.override, {'services': services})

    def container(self, service):
        container = self.compose('ps', '-a', '-q', service).decode().strip()
        if not re.fullmatch('[0-9a-f]{12,64}', container):
            raise RuntimeError(f'Could not identify the {service} container.')
        return json.loads(self.command('inspect', container))[0]

    def verify_web(self, image_id):
        container = self.container('web')
        if container['Image'] != image_id or container['State']['Health']['Status'] != 'healthy':
            raise RuntimeError('Web did not start using the expected image.')
        self.compose('exec', '-T', 'web', 'python', 'manage.py', 'migrate', '--check')
        context = ssl.create_default_context(cafile=self.config['certificate'])
        for attempt in range(12):
            try:
                with urlopen(self.config['health_url'], context=context, timeout=4) as response:
                    if response.status == 200 and response.read(16) == b'ok':
                        return
            except OSError:
                pass
            time.sleep(2)
        raise RuntimeError('Trusted HTTPS did not report a healthy Dueframe database.')

    def switch_web(self, image_id):
        self.compose('up', '-d', '--no-build', '--no-deps', '--wait', '--wait-timeout', '120', 'web')
        self.verify_web(image_id)

    def checkpoint(self, destination):
        with destination.with_suffix('.tmp').open('wb') as output:
            self.compose('run', '--rm', '-T', '--no-deps', '--entrypoint', 'python', 'web', '-c', CHECKPOINT,
                         stdout=output, timeout=600)
            output.flush()
            os.fsync(output.fileno())
        pending = destination.with_suffix('.tmp')
        with tarfile.open(pending, mode='r:') as archive:
            if not archive.getmember('dueframe.sqlite3').isfile():
                raise RuntimeError('Checkpoint has no database.')
            for member in archive.getmembers():
                if not (member.isdir() or member.isfile()):
                    raise RuntimeError('Checkpoint contains an unsupported file type.')
                if member.isfile():
                    with archive.extractfile(member) as source:
                        hashlib.file_digest(source, 'sha256')
        pending.replace(destination)
        with destination.open('rb') as checkpoint:
            return hashlib.file_digest(checkpoint, 'sha256').hexdigest()

    def restore(self, record):
        with (self.private / record['checkpoint']).open('rb') as checkpoint:
            if hashlib.file_digest(checkpoint, 'sha256').hexdigest() != record['checksum']:
                raise RuntimeError('Saved checkpoint failed verification.')
            checkpoint.seek(0)
            self.compose('run', '--rm', '-T', '--no-deps', '--entrypoint', 'python', 'web', '-c', RESTORE,
                         stdin=checkpoint, timeout=600)

    def restart_workers(self, record):
        self.maintenance.unlink(missing_ok=True)
        final = 'rolled_back' if record.get('rolled_back') else 'installed'
        try:
            for name in self.services:
                if name != 'web':
                    self.compose('up', '-d', '--no-build', '--no-deps', '--wait', '--wait-timeout', '90', name)
                    if self.container(name)['Image'] != record['active_image']:
                        raise RuntimeError(f'{name} is using the wrong image.')
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            LOG.error('%s', error)
            self.publish('restarting', 'Dueframe is available. Retrying a background service.')
            return
        self.publish(final, 'Previous version restored.' if final == 'rolled_back' else 'Update installed.', available=None)
        self.journal.unlink(missing_ok=True)

    def recover(self, record):
        if record['phase'] == 'committed':
            atomic_write(self.installed, record['version'])
            self.restart_workers(record)
            return
        self.publish('installing', 'Restoring the previous version.')
        atomic_write(self.maintenance, b'1', 0o644)
        if record['phase'] == 'switching':
            self.compose('stop', *self.services)
            self.set_override(record['old_tag'])
            self.restore(record)
        else:
            self.set_override(record['old_tag'])
        self.switch_web(record['old_id'])
        record.update(phase='committed', active_image=record['old_id'], rolled_back=True)
        atomic_write(self.journal, record)
        self.recover(record)

    def check(self):
        self.publish('checking', 'Checking GitHub for a stable Dueframe release.')
        available = latest_release()
        message = 'No stable release is available from GitHub yet.'
        if available:
            if version_key(available['version']) > version_key(self.installed_version()):
                if available.get('missing_manifest'):
                    message = 'Waiting for a stable release with an in-app update manifest.'
                elif not available['compatible']:
                    message = 'This release requires a newer host updater.'
                else:
                    message = 'Update available.'
            else:
                available = None
                message = 'Dueframe is up to date.'
        self.publish('idle', message, available=available, checked_at=time.time())
        return available

    def install(self, version):
        release = self.check()
        if not release or not release['compatible'] or release['version'] != version:
            self.publish('idle', 'The requested update is unavailable. Check the release shown above.')
            return
        self.publish('installing', 'Downloading and verifying the update before restarting.')
        image = release['image']
        self.command('pull', image, timeout=900)
        candidate = json.loads(self.command('image', 'inspect', image))[0]
        labels = candidate['Config'].get('Labels') or {}
        if (image not in candidate['RepoDigests'] or labels.get('org.opencontainers.image.source') != SOURCE
                or labels.get('org.opencontainers.image.revision') != release['revision']
                or labels.get('io.github.ichigoteguz.dueframe.updater') != str(PROTOCOL)):
            raise RuntimeError('The downloaded image does not match the official release.')
        self.activate(image, candidate['Id'], version)

    def activate(self, image, image_id, version):
        old_id = self.container('web')['Image']
        old_tag = f'dueframe-rollback:{old_id.removeprefix("sha256:")[:16]}'
        self.command('image', 'tag', old_id, old_tag)
        record = {'phase': 'pausing', 'old_id': old_id, 'old_tag': old_tag, 'version': self.installed_version()}
        atomic_write(self.journal, record)
        self.publish('installing', 'Pausing ledger writes and verifying a recovery checkpoint.')
        atomic_write(self.maintenance, b'1', 0o644)
        self.compose('stop', *self.services)
        checkpoint = self.private / f'checkpoint-{time.time_ns()}.tar'
        checksum = self.checkpoint(checkpoint)
        record.update(phase='switching', checkpoint=checkpoint.name, checksum=checksum)
        atomic_write(self.journal, record)
        self.publish('restarting', 'Running migrations and verifying trusted HTTPS.')
        self.set_override(image)
        self.switch_web(image_id)
        record.update(phase='committed', active_image=image_id, version=version)
        atomic_write(self.journal, record)
        self.recover(record)

    def take_request(self):
        queued = next((path for path in self.requests.glob('request-*.json')
                       if re.fullmatch(r'request-[a-f0-9]{32}\.json', path.name)), None)
        if queued is None:
            return None
        path = self.private / 'received.json'
        try:
            queued.replace(path)
        except FileNotFoundError:
            return None
        try:
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
            details = path.lstat()
            if (not stat.S_ISREG(details.st_mode) or details.st_size > 128
                    or getattr(details, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
                return {}
            with os.fdopen(os.open(path, flags), 'rb') as handle:
                request = json.loads(handle.read(129))
            return request if isinstance(request, dict) else {}
        except (OSError, ValueError):
            return {}
        finally:
            if path.is_dir() and not path.is_symlink():
                path.rename(self.private / f'invalid-request-{time.time_ns()}')
            else:
                path.unlink(missing_ok=True)

    def tick(self):
        if record := read_json(self.journal):
            try:
                self.recover(record)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                LOG.error('%s', error)
                self.publish('attention', 'Update recovery needs attention. The host will retry.')
            return
        request = self.take_request()
        due = time.time() - self.status.get('checked_at', 0) >= 86400
        if request is None and not due and self.status.get('phase') not in ACTIVE_PHASES:
            return
        try:
            if request and request.get('action') == 'install' and version_key(request.get('version')):
                self.install(request['version'])
            elif request is None or request.get('action') == 'check':
                self.check()
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            LOG.error('%s', error)
            if not self.journal.exists():
                self.publish('idle', 'The update could not be checked or prepared. Try checking again.',
                             checked_at=time.time(), available=None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--init', action='store_true')
    mode.add_argument('--install', metavar='VERSION')
    args = parser.parse_args()
    root = args.config.resolve().parent
    for directory, mode in (('private', 0o700), ('public', 0o755), ('requests', 0o1777)):
        path = root / directory
        path.mkdir(exist_ok=True, mode=mode)
        if os.name != 'nt':
            path.chmod(mode)
    updater = Updater(args.config.resolve())
    log_file = RotatingFileHandler(updater.private / 'updater.log', maxBytes=1024 * 1024, backupCount=2,
                                   encoding='utf-8')
    logging.basicConfig(handlers=[log_file], level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    with exclusive(updater.private / 'lock'):
        if not updater.override.exists():
            updater.set_override()
        if not updater.status:
            updater.publish('idle', 'Ready to check for updates.')
        if args.install:
            if not version_key(args.install) or updater.journal.exists():
                raise SystemExit('Use a valid stable version and resolve any interrupted update first.')
            try:
                updater.install(args.install)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                LOG.error('%s', error)
                if record := read_json(updater.journal):
                    updater.recover(record)
                raise SystemExit('Update did not complete. See private/updater.log.') from error
        while not (args.init or args.install):
            updater.tick()
            time.sleep(3 if not updater.journal.exists() else 12)


if __name__ == '__main__':
    main()
