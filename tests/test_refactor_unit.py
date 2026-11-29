import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from workbench import refactor_unit


def success():
    return {'provider': 'zhipu', 'model': 'glm-5.3[1m]', 'trace': [
                {'type': 'tool_use', 'tool': 'Edit', 'id': 'edit'},
                {'type': 'tool_result', 'id': 'edit', 'error': False}],
            'exit_code': 0, 'trace_completed': True, 'trace_truncated': False, 'timed_out': False}


class UnitWriterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / 'repo'
        self.work.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.email', 'test@example.org')
        self.git('config', 'user.name', 'Unit test')
        (self.work / 'src').mkdir()
        (self.work / 'src' / 'value.txt').write_bytes(b'old\n')
        (self.work / 'helper.txt').write_bytes(b'helper\n')
        (self.work / 'separate.txt').write_bytes(b'only in source checkout\n')
        (self.work / 'glm.ini').write_bytes(b'fake value for testing')
        (self.work / 'private.txt').write_bytes(b'-----BEGIN PRIVATE KEY-----')
        (self.work / 'linked').symlink_to(self.work / 'separate.txt')
        (self.work / 'real-directory').symlink_to(self.work / 'src', target_is_directory=True)
        self.git('add', '.')
        self.git('commit', '-qm', 'test fixture')
        self.unit = {'id': 'format', 'instruction': 'Use the new value formatter', 'paths': ['src/value.txt']}

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.work, text=True).strip()

    def edit(self, func):
        with patch.object(refactor_unit.claude_glm, 'execute', side_effect=func) as model:
            try:
                return refactor_unit.edit(self.work, self.unit, 15)
            finally:
                self.calls = model.call_count

    def test_only_unit_sources_are_visible_and_only_changed_bytes_return(self):
        self.unit['paths'].append('helper.txt')
        initial_mode = (self.work / 'src' / 'value.txt').stat().st_mode
        def model(cwd, prompt, seconds, **kwargs):
            self.private_path = cwd
            self.assertNotEqual(cwd.parent, self.work)
            self.assertEqual(sorted(p.relative_to(cwd).as_posix() for p in cwd.rglob('*')),
                             ['helper.txt', 'src', 'src/value.txt'])
            self.assertEqual((cwd / 'src' / 'value.txt').read_bytes(), b'old\n')
            self.assertEqual(kwargs, {'private_workspace': True, 'file_tools_only': True, 'capture_trace': True})
            self.assertLessEqual(seconds, 15)
            (cwd / 'src' / 'value.txt').write_bytes(b'new\n')
            return success()

        receipt = self.edit(model)
        self.assertEqual(receipt['files']['src/value.txt']['after'], hashlib.sha256(b'new\n').hexdigest())
        self.assertEqual(receipt['files']['helper.txt']['before'], receipt['files']['helper.txt']['after'])
        self.assertEqual((self.work / 'src' / 'value.txt').read_bytes(), b'new\n')
        self.assertEqual((self.work / 'src' / 'value.txt').stat().st_mode, initial_mode)
        self.assertEqual(self.git('diff', '--name-only'), 'src/value.txt')
        self.assertEqual(self.git('diff', '--cached', '--name-only'), '')
        self.assertFalse(self.private_path.exists())

    def test_provider_stop_never_copies_bytes_or_retries(self):
        def stopped(cwd, *args, **kwargs):
            (cwd / 'src' / 'value.txt').write_bytes(b'partial edit')
            return dict(success(), exit_code=1, stderr='simulated provider capacity stop')

        with self.assertRaisesRegex(ValueError, 'did not complete'):
            self.edit(stopped)
        self.assertEqual(self.calls, 1)
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_bad_receipts_do_not_authorize_copyback(self):
        for override in ({'trace_truncated': True}, {'timed_out': True}, {'model': 'elsewhere'}, {'trace': []},
                         {'trace': [{'type': 'tool_use', 'tool': 'Edit', 'id': 'unconfirmed'}]},
                         {'trace': [{'type': 'tool_use', 'tool': 'Bash'}]}):
            def incomplete(cwd, *args, **kwargs):
                (cwd / 'src/value.txt').write_text('modified')
                return {**success(), **override}
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.edit(incomplete)
            self.assertEqual(self.git('status', '--porcelain'), '')

    def test_rejects_traversal_untracked_linked_and_credential_inputs_before_model(self):
        (self.work / 'untracked.txt').write_text('untracked')
        for name in ('../outside', '.git/config', 'untracked.txt', 'glm.ini', 'private.txt',
                     'linked', 'real-directory/value.txt'):
            self.unit['paths'] = [name]
            with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                self.edit(lambda *a, **kw: self.fail('unexpected model call'))
            self.assertEqual(self.calls, 0)

    def test_unapproved_file_link_or_missing_source_rejects_whole_unit(self):
        def altered(work, variant):
            p = work / 'src/value.txt'
            p.write_text('temporary')
            if variant == 'extra':
                (work / 'other').touch()
            elif variant == 'symlink':
                p.unlink()
                p.symlink_to(self.work / 'separate.txt')
            elif variant == 'hardlink':
                p.unlink()
                os.link(self.work / 'separate.txt', p)
            elif variant == 'delete':
                p.unlink()
            else:
                (work / 'pipe').mkdir()

        for variant in ('extra', 'symlink', 'hardlink', 'delete', 'directory'):
            def model(cwd, *a, **kw):
                altered(cwd, variant)
                return success()
            with self.subTest(variant=variant), self.assertRaises((ValueError, OSError)):
                self.edit(model)
            self.assertEqual(self.git('status', '--porcelain'), '')

    def test_input_and_output_bounds_or_changed_original(self):
        def big(cwd, *args, **kwargs):
            (cwd / 'src/value.txt').write_bytes(b'x' * 9)
            return success()
        with patch.object(refactor_unit, 'MAX_FILE_BYTES', 8), self.assertRaisesRegex(ValueError, 'bounded files'):
            self.edit(big)
        with patch.object(refactor_unit, 'MAX_FILE_BYTES', 3), self.assertRaisesRegex(ValueError, 'bounded files'):
            self.edit(lambda *a, **kw: self.fail('unexpected model call'))
        self.assertEqual(self.calls, 0)

        def outside_edit(cwd, *args, **kwargs):
            (cwd / 'src/value.txt').write_bytes(b'model')
            (self.work / 'src/value.txt').write_bytes(b'concurrent change')
            return success()
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.edit(outside_edit)
        self.assertEqual((self.work / 'src/value.txt').read_bytes(), b'concurrent change')

    def test_failure_between_two_replacements_restores_both_originals(self):
        self.unit['paths'].append('helper.txt')
        def model(cwd, *args, **kwargs):
            for name in self.unit['paths']:
                (cwd / name).write_text('updated')
            return success()
        replace = os.replace
        def fail_second(src, dst, **kwargs):
            if dst == 'helper.txt':
                raise OSError('simulated full disk')
            replace(src, dst, **kwargs)
        with patch.object(refactor_unit.os, 'replace', side_effect=fail_second), self.assertRaises(OSError):
            self.edit(model)
        self.assertEqual(self.git('status', '--porcelain'), '')
