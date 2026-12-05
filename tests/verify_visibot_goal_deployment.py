"""Offline checks for a supplied deployment artifact; no host/service access.

Run: python tests/verify_visibot_goal_deployment.py /path/to/deploy_scoped.py
"""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest


class DeploymentChecks(unittest.TestCase):
    def test_only_appid_changes_and_secret_and_other_lines_remain(self):
        before = b'# existing\nTOKEN=test-only-placeholder\nVISIBOT_WECHAT_APP_SECRET=test-secret\nVISIBOT_WECHAT_APP_ID=\n'
        after = deployment.appid_config(before)
        self.assertIn(b'VISIBOT_WECHAT_APP_SECRET=test-secret\n', after)
        self.assertIn(b'TOKEN=test-only-placeholder\n', after)
        self.assertEqual(after.count(b'VISIBOT_WECHAT_APP_ID='), 1)
        self.assertEqual(deployment.appid_config(after), after)

    def test_additive_empty_tables_do_not_mask_lost_or_changed_data(self):
        before = {'databases':{'db':{'tasks':{'columns':['id'], 'rows':1, 'sha256':'old'}}},
                  'media_count':2, 'media_sha256':'photos'}
        after = {'databases':{'db':{**before['databases']['db'],
                 'task_handoffs':{'columns':['id'], 'rows':0, 'sha256':'empty'}}},
                 'media_count':2, 'media_sha256':'photos'}
        self.assertTrue(deployment.data_unchanged(before, after))
        after['databases']['db']['tasks'] = {'columns':['id'], 'rows':1, 'sha256':'changed'}
        self.assertFalse(deployment.data_unchanged(before, after))
        del after['databases']['db']['tasks']
        self.assertFalse(deployment.data_unchanged(before, after))

    def test_unexpected_new_rows_and_changed_media_are_rejected(self):
        before = {'databases':{}, 'media_count':2, 'media_sha256':'photos'}
        after = {'databases':{'db':{'tasks':{'rows':1}}}, 'media_count':2, 'media_sha256':'photos'}
        self.assertFalse(deployment.data_unchanged(before, after))
        self.assertFalse(deployment.data_unchanged(before, {**before, 'media_sha256':'different'}))

    def test_atomic_replacement_preserves_mode_and_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)/'config'
            target.write_bytes(b'old'); target.chmod(0o600); before = target.stat()
            deployment.atomic(b'new', target)
            after = target.stat()
            self.assertEqual(target.read_bytes(), b'new')
            self.assertEqual(after.st_mode & 0o777, 0o600)
            self.assertEqual((after.st_uid, after.st_gid), (before.st_uid, before.st_gid))
            self.assertEqual(list(Path(directory).iterdir()), [target])

    def test_new_task_or_hardware_activity_blocks_without_dispatch(self):
        original = deployment.device_status
        try:
            for status in ({'active_task':{'state':'running'}}, {'operation_in_progress':True}):
                deployment.device_status = lambda *_: status
                with self.assertRaisesRegex(RuntimeError, 'without stopping'):
                    deployment.require_idle('pi', {})
            deployment.device_status = lambda *_: {'active_task':None, 'operation_in_progress':False}
            self.assertIsNone(deployment.require_idle('pi', {})['active_task'])
        finally:
            deployment.device_status = original


if __name__ == '__main__':
    spec = importlib.util.spec_from_file_location('deployment_candidate', sys.argv[1])
    deployment = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(deployment)
    unittest.main(argv=[sys.argv[0]], verbosity=2)
