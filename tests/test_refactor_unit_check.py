import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from workbench import cli, refactor_sequence, refactor_unit_check as gate


class UnitShapeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.helper = self.root / 'shape.mjs'
        self.helper.write_text('console.log("shape fixture")')
        self.check = {'helper': str(self.helper), 'sha256': cli.digest(self.helper), 'args': [],
                      'before': 'ORIGINAL', 'after': 'SIMPLIFIED'}
        self.serial = 0
        self.exit_code = 1
        self.output = 'ORIGINAL\n'
        self.image = 'sha256:' + '9' * 64
        self.commit = 'a' * 40

    def sandbox(self, scratch, image, command, timeout, **options):
        self.assertEqual((Path(scratch) / self.helper.name).read_bytes(), self.helper.read_bytes())
        self.assertEqual(command, ['node', '/workspace/shape.mjs'])
        self.assertTrue(options['workspace_read_only'])
        self.serial += 1
        return dict(command=command, image=image, **options, create_stdout=f'{self.serial:064x}',
                    create_exit_code=0, container_created=True, cleanup_confirmed=True, timed_out=False,
                    stdout=self.output, stderr='', stdout_truncated=False, stderr_truncated=False,
                    stdout_sha256=hashlib.sha256(self.output.encode()).hexdigest(),
                    stderr_sha256=hashlib.sha256(b'').hexdigest(), exit_code=self.exit_code,
                    runtime_diagnostics={'state': {'status': 'exited', 'exit_code': self.exit_code, 'oom_killed': False}})

    def observe(self, phase):
        return gate.observe(self.check, self.commit, self.image, 256, self.root / phase, phase, 20,
                            sandbox=self.sandbox)

    def test_two_fresh_observations_of_each_declared_state(self):
        self.observe('before')
        self.exit_code, self.output = 0, 'SIMPLIFIED\n'
        ref = self.observe('after')
        self.assertEqual(self.serial, 4)
        gate.require(self.check, self.commit, self.image, 256, self.root / 'after', 'after', ref)
        with self.assertRaisesRegex(ValueError, 'approved check and revision'):
            gate.require(self.check, 'b'*40, self.image, 256, self.root / 'after', 'after', ref)

    def test_no_baseline_or_equivalent_public_output_is_not_a_shape_verdict(self):
        self.exit_code, self.output = 0, 'SIMPLIFIED\n'
        with self.assertRaisesRegex(ValueError, 'before structural'):
            self.observe('before')
        self.exit_code, self.output = 0, 'PUBLIC BEHAVIOR UNCHANGED\n'
        with self.assertRaisesRegex(ValueError, 'after structural'):
            self.observe('after')
        self.assertTrue((self.root / 'after' / 'check.json').is_file())

    def test_interrupted_observation_preserves_raw_run_and_can_restart(self):
        def interrupted(*args, **kwargs):
            if self.serial == 1:
                raise KeyboardInterrupt
            return self.sandbox(*args, **kwargs)

        out = self.root / 'before'
        with self.assertRaises(KeyboardInterrupt):
            gate.observe(self.check, self.commit, self.image, 256, out, 'before', 20, sandbox=interrupted)
        self.assertFalse((out / 'check.json').exists())
        first = (out / 'shape-1.json').read_bytes()
        refactor_sequence._can_retry(out, 'check.json')
        archived, = self.root.glob('before-interrupted-*')
        self.assertEqual((archived / 'shape-1.json').read_bytes(), first)
        ref = self.observe('before')
        gate.require(self.check, self.commit, self.image, 256, out, 'before', ref)
        self.assertEqual(self.serial, 3)

    def test_helper_change_and_receipt_change_block_reuse(self):
        ref = self.observe('before')
        record = self.root / 'before' / 'shape-1.json'
        data = json.loads(record.read_bytes())
        data['execution']['stdout'] = 'unrelated'
        cli.write(record, data)
        with self.assertRaisesRegex(ValueError, 'receipt changed'):
            gate.require(self.check, self.commit, self.image, 256, record.parent, 'before', ref)
        self.helper.write_text('process.exit(0)')
        with self.assertRaisesRegex(ValueError, 'source changed'):
            gate.validate(self.check)

    def test_cannot_change_the_expected_state_to_accept_the_current_one(self):
        ref = self.observe('before')
        modified = {**self.check, 'before': 'NEW'}
        with self.assertRaisesRegex(ValueError, 'approved check'):
            gate.require(modified, self.commit, self.image, 256, self.root / 'before', 'before', ref)
        with self.assertRaisesRegex(ValueError, 'must differ'):
            gate.validate({**self.check, 'after': self.check['before']})
