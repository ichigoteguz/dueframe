from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from updater.host import API, SOURCE, Updater, atomic_write, latest_release, read_json


class ReleaseValidationTests(unittest.TestCase):
    def test_official_asset_digest_and_tag_revision_are_required(self):
        version = 'v1.2.3'
        revision = 'a' * 40
        url = f'{SOURCE}/releases/download/{version}/dueframe-update.json'
        release = {'draft': False, 'prerelease': False, 'tag_name': version, 'assets': [{'browser_download_url': url}]}
        manifest = {'schema': 1, 'version': version, 'revision': revision, 'minimum_updater': 1,
                    'image': 'ghcr.io/ichigoteguz/dueframe@sha256:' + '1' * 64}
        responses = {f'{API}/releases/latest': release, url: manifest, f'{API}/commits/{version}': {'sha': revision}}
        with patch('updater.host.github_json', side_effect=responses.__getitem__):
            self.assertTrue(latest_release()['compatible'])
            manifest['minimum_updater'] = 2
            self.assertFalse(latest_release()['compatible'])
            manifest['revision'] = 'b' * 40
            with self.assertRaisesRegex(ValueError, 'does not match'):
                latest_release()
            release['prerelease'] = True
            with self.assertRaisesRegex(ValueError, 'stable release'):
                latest_release()

    def test_missing_first_release_is_a_normal_check(self):
        with patch('updater.host.github_json', side_effect=HTTPError(f'{API}/releases/latest', 404, '', {}, None)):
            self.assertIsNone(latest_release())


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        for directory in ('private', 'public', 'requests'):
            (self.root / directory).mkdir()
        config = self.root / 'config.json'
        atomic_write(config, {'services': ['web', 'backup'], 'docker': 'docker', 'project': 'synthetic',
                              'project_dir': str(self.root), 'compose_files': []})
        self.updater = Updater(config)

    def test_pull_failure_leaves_the_existing_stack_open(self):
        request = self.updater.requests / ('request-' + 'a' * 32 + '.json')
        atomic_write(request, {'action': 'install', 'version': 'v1.2.3'})
        with (patch.object(self.updater, 'check', return_value={
            'version': 'v1.2.3', 'compatible': True, 'image': 'synthetic-release-image',
        }), patch.object(self.updater, 'command', side_effect=OSError('Docker unavailable')) as docker):
            self.updater.tick()
        docker.assert_called_once_with('pull', 'synthetic-release-image', timeout=900)
        self.assertFalse(self.updater.journal.exists())
        self.assertFalse(self.updater.maintenance.exists())
        self.assertEqual(self.updater.status['phase'], 'idle')

    def test_failed_health_check_restores_checkpoint_then_starts_workers(self):
        record = {'phase': 'switching', 'version': 'v1.0.0', 'old_id': 'previous-image', 'old_tag': 'rollback-tag'}
        atomic_write(self.updater.journal, record)
        with (patch.object(self.updater, 'compose') as compose, patch.object(self.updater, 'restore') as restore,
              patch.object(self.updater, 'set_override') as override, patch.object(self.updater, 'switch_web') as web,
              patch.object(self.updater, 'container', return_value={'Image': 'previous-image'})):
            self.updater.tick()
        override.assert_called_once_with('rollback-tag')
        restore.assert_called_once()
        web.assert_called_once_with('previous-image')
        self.assertEqual(compose.call_args_list[0].args, ('stop', 'web', 'backup'))
        self.assertEqual(read_json(self.updater.public / 'status.json')['phase'], 'rolled_back')
        self.assertFalse(self.updater.journal.exists())

    def test_worker_failure_after_commit_keeps_writes_open_and_retries(self):
        record = {'phase': 'committed', 'version': 'v1.2.3', 'active_image': 'new-image'}
        atomic_write(self.updater.journal, record)
        atomic_write(self.updater.maintenance, b'1')
        with (patch.object(self.updater, 'compose', side_effect=[OSError('temporary Docker failure'), b'']),
              patch.object(self.updater, 'container', return_value={'Image': 'new-image'})):
            self.updater.tick()
            self.assertFalse(self.updater.maintenance.exists())
            self.assertTrue(self.updater.journal.exists())
            self.assertEqual(self.updater.status['phase'], 'restarting')
            self.updater.tick()
        self.assertEqual(self.updater.status['phase'], 'installed')
        self.assertFalse(self.updater.journal.exists())
