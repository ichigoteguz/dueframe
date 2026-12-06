"""Exercise a Docker update and interruption recovery using only synthetic data."""

import argparse
import json
import os
import shutil
import ssl
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

from installer.smoke import OWNER, Project
from updater.host import SOURCE, Updater, read_json


def rehearse(baseline, candidate, project):
    services = ['web', 'backup', 'bank-refresh', 'reminders']
    compose = project.directory / 'services.json'
    compose.write_text(json.dumps({'services': {
        name: {'image': baseline, 'command': ['python', 'manage.py', command, '--watch'],
               'environment': {'DUEFRAME_DATA_DIR': '/var/lib/dueframe'},
               'volumes': ['app_data:/var/lib/dueframe']}
        for name, command in (('bank-refresh', 'refresh_bank_imports'), ('reminders', 'send_dueframe_reminders'))
    }}))
    updater_dir = project.directory / 'updater'
    for name in ('public', 'private', 'requests'):
        directory = updater_dir / name
        directory.mkdir(parents=True)
        if name == 'requests' and os.name != 'nt':
            directory.chmod(0o1777)
    config = updater_dir / 'config.json'
    config.write_text(json.dumps({
        'docker': shutil.which('docker'), 'project': project.name, 'project_dir': str(project.directory),
        'compose_files': [str(Path(__file__).resolve().parents[1] / 'compose.managed.yaml'), str(compose)],
        'services': services, 'environment': {key: value for key, value in project.env.items() if key.startswith('DUEFRAME_MANAGED_')},
        'installed': 'v1.0.0', 'certificate': str(project.root), 'health_url': f'{project.site}/health/',
    }))
    updater = Updater(config)
    updater.set_override()
    updater.compose('up', '-d', '--wait', *services)
    original = updater.container('web')['Image']
    updater.compose('exec', '-T', 'web', 'python', '-c',
                    'from pathlib import Path; Path("/var/lib/dueframe/synthetic-original").write_text("retained")')
    backup = updater.compose('exec', '-T', 'web', 'python', 'manage.py', 'backup_dueframe').decode().strip()
    assert (project.backups / Path(backup).name).is_file()
    ca = project.root.read_bytes()
    fake_digest = 'ghcr.io/ichigoteguz/dueframe@sha256:' + '1' * 64
    manifest = {'image': fake_digest, 'revision': 'a' * 40, 'compatible': True, 'version': 'v1.1.0'}
    candidate_id = json.loads(updater.command('image', 'inspect', candidate))[0]['Id']
    docker = updater.command
    override = updater.set_override
    switch = updater.switch_web

    def local_registry(*args, **kwargs):
        if args == ('pull', fake_digest):
            return b''
        if args == ('image', 'inspect', fake_digest):
            return json.dumps([{'Id': candidate_id, 'RepoDigests': [fake_digest], 'Config': {'Labels': {
                'org.opencontainers.image.source': SOURCE, 'org.opencontainers.image.revision': manifest['revision'],
                'io.github.ichigoteguz.dueframe.updater': '1',
            }}}]).encode()
        return docker(*args, **kwargs)

    def interrupt(image_id):
        switch(image_id)
        try:
            urlopen(f'{project.site}/login/', context=ssl.create_default_context(cafile=project.root), timeout=5)
        except HTTPError as error:
            assert error.code == 503
        else:
            raise AssertionError('The new image opened for writes before verification committed.')
        updater.compose('exec', '-T', 'web', 'python', '-c',
                        'from pathlib import Path; Path("/var/lib/dueframe/synthetic-original").unlink()')
        raise KeyboardInterrupt

    try:
        with (patch('updater.host.latest_release', return_value=manifest), patch.object(updater, 'command', side_effect=local_registry),
              patch.object(updater, 'set_override', side_effect=lambda image=None: override(candidate if image == fake_digest else image))):
            with patch.object(updater, 'switch_web', side_effect=interrupt):
                try:
                    updater.install(manifest['version'])
                except KeyboardInterrupt:
                    pass
                else:
                    raise AssertionError('Expected an interruption after the candidate migrated the database.')
            restarted = Updater(config)
            restarted.tick()
            assert restarted.status['phase'] == 'rolled_back', restarted.status
            assert restarted.container('web')['Image'] == original
            assert restarted.compose('exec', '-T', 'web', 'cat', '/var/lib/dueframe/synthetic-original') == b'retained'
            project.sign_in()
            updater.install(manifest['version'])
            assert read_json(updater.public / 'status.json')['phase'] == 'installed'
            assert updater.installed_version() == manifest['version']
            assert all(updater.container(name)['Image'] == candidate_id for name in services)
            assert (project.backups / Path(backup).name).is_file()
            assert project.root.read_bytes() == ca
            project.sign_in()
            print('Verified trusted HTTPS, maintenance, interrupted migration recovery, exact images, and retained synthetic data.')
    finally:
        updater.compose('down', '--volumes', '--remove-orphans')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline')
    parser.add_argument('candidate')
    args = parser.parse_args()
    os.environ['DUEFRAME_TEST_IMAGE'] = args.baseline
    with TemporaryDirectory(prefix='dueframe-updater-test-') as root:
        project = Project(Path(root) / 'first')
        try:
            project.start()
            project.setup('owner', input=json.dumps(OWNER))
            rehearse(args.baseline, args.candidate, project)
        finally:
            project.close()


if __name__ == '__main__':
    main()
