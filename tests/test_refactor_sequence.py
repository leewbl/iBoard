import hashlib
import itertools
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from workbench import cli, refactor, refactor_sequence as sequence, refactor_unit_check, run_control


def digest(value):
    return hashlib.sha256(value).hexdigest()


class SequenceTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        cli.git(self.repo, 'init', '-q')
        cli.git(self.repo, 'config', 'user.name', 'Fixture')
        cli.git(self.repo, 'config', 'user.email', 'fixture@example.invalid')
        for path in ('app.js', 'other.js'):
            (self.repo / path).write_text('original\n')
        cli.git(self.repo, 'add', '.')
        cli.git(self.repo, 'commit', '-qm', 'fixture')
        self.base = cli.sha(self.repo, 'HEAD')
        self.revisions = {}
        self.serial = itertools.count(1)
        self.calls = []
        self.writers = []
        self.contract = self.root / 'baseline' / 'contract.json'
        self.path = self.root / 'plan.json'
        self.out = self.root / 'out'
        self.helper = self.root / 'shape.mjs'
        self.helper.write_text('fixture shape observer')
        (self.root / 'public.mjs').write_text('fixture public observer')
        manifest = {'schema': 1, 'intent': 'Change internal structure', 'target_shape': 'Three explicit units',
                    'scope': ['app.js', 'other.js'], 'cases': [{'id': 'public', 'helper': 'public.mjs', 'args': [],
                                                               'exit_code': 0, 'behavior': 'Same observed result'}]}
        cli.write(self.root / 'manifest.json', manifest)
        refactor.freeze(repo=self.repo, base=self.base, image=self.image(self.base),
                        manifest=self.root / 'manifest.json', helpers=self.root, out=self.contract.parent,
                        sandbox=self.sandbox, attest=self.attest)
        self.plan = {'schema': 1, 'contract': self.reference(self.contract), 'units': [
            {'id': name, 'instruction': 'Implement ' + name, 'paths': ['app.js'],
             'check': {'helper': str(self.helper), 'sha256': cli.digest(self.helper), 'args': [name],
                       'before': 'missing ' + name, 'after': 'present ' + name}}
            for name in ('one', 'two', 'three')]}
        cli.write(self.path, self.plan)

    def reference(self, path):
        return {'path': str(path), 'sha256': cli.digest(path)}

    def image(self, revision):
        image = 'sha256:' + digest(revision.encode())
        self.revisions[image] = revision
        return image

    def attest(self, repo, image, timeout, *, commit):
        self.assertEqual(image, self.image(commit))
        return image

    def sandbox(self, workspace, image, command, timeout, **settings):
        revision = self.revisions[image]
        source = cli.git(self.repo, 'show', revision + ':app.js').splitlines()
        code = 0
        if command[1] == '/workspace/public.mjs':
            output = 'different' if 'bad' in source else 'same'
        else:
            key = command[-1]
            code = 0 if key in source else 1
            output = ('missing ' if code else 'present ') + key
        self.calls.append((revision, output))
        output += '\n'
        return {'command': command, 'image': image, **settings, 'create_stdout': f'{next(self.serial):064x}',
                'create_exit_code': 0, 'container_created': True, 'cleanup_confirmed': True, 'timed_out': False,
                'exit_code': code, 'stdout': output, 'stderr': '', 'stdout_truncated': False, 'stderr_truncated': False,
                'stdout_sha256': digest(output.encode()), 'stderr_sha256': digest(b''),
                'runtime_diagnostics': {'state': {'status': 'exited', 'exit_code': code, 'oom_killed': False}}}

    def writer(self, workspace, unit, timeout):
        self.assertEqual(set(unit), {'id', 'instruction', 'paths'})
        self.writers.append(unit['id'])
        with (workspace / 'app.js').open('a') as target:
            target.write(unit['id'] + '\n')
        return {'exit_code': 0}

    def verify(self, **kwargs):
        def derive(repo, base, head, image, timeout):
            self.assertEqual(base, self.base)
            return self.image(head)
        return refactor.verify(**kwargs, derive=derive, attest=self.attest, sandbox=self.sandbox)

    def observe(self, *args):
        return refactor_unit_check.observe(*args, sandbox=self.sandbox)

    def execute(self, **kwargs):
        return sequence.run(self.repo, self.path, cli.digest(self.path), self.out, kwargs.pop('seconds', 600),
                            writer=kwargs.pop('writer', self.writer), verify=kwargs.pop('verify', self.verify),
                            observe=kwargs.pop('observe', self.observe), **kwargs)

    def test_validates_every_prefix_then_resumes_without_writing_or_running_containers(self):
        result = self.execute()
        self.assertEqual(result['status'], 'complete', result.get('error'))
        self.assertEqual(self.writers, ['one', 'two', 'three'])
        self.assertEqual(cli.sha(self.repo, 'HEAD'), self.base)
        self.assertEqual(cli.git(self.repo, 'status', '--porcelain'), '')
        final = result['units'][2]
        self.assertEqual(set(final['retained']), {'one', 'two'})
        self.assertEqual([output for rev, output in self.calls if rev == result['candidate']].count('present one'), 2)
        before = list(self.calls)
        self.assertEqual(self.execute(), result)
        self.assertEqual(self.calls, before)
        self.assertEqual(len(self.writers), 3)

    def test_public_behavior_change_blocks_second_writer_even_with_correct_first_shape(self):
        def break_public(work, unit, timeout):
            receipt = self.writer(work, unit, timeout)
            with (work / 'app.js').open('a') as target:
                target.write('bad\n')
            return receipt
        result = self.execute(writer=break_public)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(self.writers, ['one'])
        self.assertEqual(json.loads((self.out / 'unit-1/report.json').read_text())['status'], 'behavior-changed')
        self.assertIn('public (stdout_sha256)', result['error'])
        self.assertIn(result['units'][0]['commit'], result['error'])
        self.assertFalse((self.out / 'check-2-before').exists())
        self.assertEqual(self.execute()['status'], 'blocked')
        self.assertEqual(self.writers, ['one'])

    def test_equivalent_public_behavior_cannot_cover_loss_of_prior_unit(self):
        def revert_first(work, unit, timeout):
            receipt = self.writer(work, unit, timeout)
            if unit['id'] == 'two':
                path = work / 'app.js'
                path.write_text(path.read_text().replace('one\n', ''))
            return receipt
        result = self.execute(writer=revert_first)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(self.writers, ['one', 'two'])
        self.assertIn('after structural check', result['error'])
        self.assertEqual(json.loads((self.out / 'unit-2/report.json').read_text())['status'], 'equivalent')
        self.assertTrue((self.out / 'check-2-retain-1/check.json').exists())
        self.assertFalse((self.out / 'check-3-before').exists())

    def test_failed_structure_on_cosmetic_edit_cannot_advance(self):
        def cosmetic(work, unit, timeout):
            self.writers.append(unit['id'])
            (work / 'app.js').write_text('original\n// comment only\n')
            return {'exit_code': 0}
        result = self.execute(writer=cosmetic)
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('after structural check', result['error'])
        self.assertEqual(self.writers, ['one'])
        self.assertEqual(json.loads((self.out / 'unit-1/report.json').read_text())['status'], 'equivalent')

    def test_revalidates_all_raw_evidence_after_terminal_success(self):
        self.assertEqual(self.execute()['status'], 'complete')
        path = self.out / 'check-2-retain-1/shape-1.json'
        path.write_bytes(path.read_bytes() + b' ')
        result = self.execute()
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('receipt changed', result['error'])
        self.assertEqual(self.writers, ['one', 'two', 'three'])

    def test_stopped_during_verification_reuses_candidate_without_dispatching_writer_again(self):
        def interrupt(**kwargs):
            self.verify(**kwargs)
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.execute(verify=interrupt)
        self.assertEqual(self.writers, ['one'])
        self.assertEqual(self.execute()['status'], 'complete')
        self.assertEqual(self.writers, ['one', 'two', 'three'])

    def test_interrupted_writer_is_not_repeated(self):
        def interrupt(work, unit, timeout):
            self.writer(work, unit, timeout)
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.execute(writer=interrupt)
        result = self.execute()
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('uncertain', result['error'])
        self.assertEqual(self.writers, ['one'])

    def test_rejects_changed_plan_and_budget_on_restart(self):
        self.assertEqual(self.execute()['status'], 'complete')
        with self.assertRaisesRegex(ValueError, 'different approval'):
            self.execute(seconds=601)
        self.plan['units'][0]['paths'] = ['other.js']
        cli.write(self.path, self.plan)
        with self.assertRaisesRegex(ValueError, 'different approval'):
            self.execute()

    def test_refuses_scope_leak_before_commit(self):
        def leak(work, unit, timeout):
            result = self.writer(work, unit, timeout)
            (work / 'other.js').write_text('out of batch')
            return result
        result = self.execute(writer=leak)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(self.base, cli.sha(self.out / 'worktree', 'HEAD'))
        self.assertIn('outside the admitted paths', result['error'])


    def test_failed_before_never_starts_writer(self):
        self.plan['units'][0]['check']['before'] = 'a different observation'
        cli.write(self.path, self.plan)
        state = self.execute()
        self.assertEqual(state['status'], 'blocked')
        self.assertIn('before structural check', state['error'])
        self.assertEqual(self.writers, [])
        self.assertEqual(cli.sha(self.out / 'worktree', 'HEAD'), self.base)

    def test_previous_proof_tampered_during_next_before_check_stops_next_writer(self):
        def tamper(*args):
            result = self.observe(*args)
            if args[4].name == 'check-2-before':
                previous = self.out / 'unit-1/step-1/public-2.json'
                previous.write_bytes(previous.read_bytes() + b' ')
            return result
        state = self.execute(observe=tamper)
        self.assertEqual(state['status'], 'blocked')
        self.assertIn('receipt changed', state['error'])
        self.assertEqual(self.writers, ['one'])

    def test_hold_during_writer_stops_commit_and_cannot_be_released_while_active(self):
        journal = self.out / 'sequence.json'

        def holding_writer(work, unit, timeout):
            result = self.writer(work, unit, timeout)
            run_control.hold(journal, 'Hold this staged unit')
            with self.assertRaisesRegex(run_control.ControlError, 'still finishing'):
                run_control.release(journal)
            return result

        with self.assertRaises(run_control.Held):
            self.execute(writer=holding_writer)
        self.assertEqual(cli.read(journal)['units'][0]['state'], 'staged')
        self.assertEqual(cli.sha(self.out / 'worktree', 'HEAD'), self.base)
        self.assertFalse((self.out / 'unit-1').exists())
        run_control.release(journal)
        self.assertEqual(self.execute()['status'], 'complete')
        self.assertEqual(self.writers, ['one', 'two', 'three'])

    def test_hold_after_public_verification_stops_next_structural_run(self):
        journal = self.out / 'sequence.json'

        def holding_verifier(**kwargs):
            result = self.verify(**kwargs)
            run_control.hold(journal, 'Inspect the public comparison')
            return result

        with self.assertRaises(run_control.Held):
            self.execute(verify=holding_verifier)
        pinned = cli.read(journal)['units'][0]['report']
        self.assertEqual(pinned, self.reference(self.out / 'unit-1/report.json'))
        self.assertFalse((self.out / 'check-1-after').exists())
        run_control.release(journal)
        self.assertEqual(self.execute()['status'], 'complete')
        self.assertEqual(self.writers, ['one', 'two', 'three'])

    def test_verifying_checkpoint_with_saved_digest_refuses_changed_report_on_reuse(self):
        journal = self.out / 'sequence.json'
        with patch.object(sequence, '_behavior', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.execute()
        row = cli.read(journal)['units'][0]
        self.assertEqual(row['state'], 'verifying')
        path = self.out / 'unit-1/report.json'
        original = row['report']
        self.assertEqual(original, self.reference(path))
        path.write_bytes(path.read_bytes() + b' ')
        result = self.execute()
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('changed or unrelated sequence report', result['error'])
        self.assertEqual(result['units'][0]['report'], original)
        self.assertEqual(self.writers, ['one'])

    def test_hold_during_retention_stops_next_check_and_pins_completed_receipts(self):
        journal = self.out / 'sequence.json'
        def hold_between_retained(*args):
            result = self.observe(*args)
            if args[4].name == 'check-3-retain-1':
                run_control.hold(journal, 'Review prior shape')
            return result
        with self.assertRaises(run_control.Held):
            self.execute(observe=hold_between_retained)
        row = cli.read(journal)['units'][-1]
        self.assertEqual(set(row['retained']), {'one'})
        self.assertFalse((self.out / 'check-3-retain-2').exists())
        path = self.out / 'check-3-retain-1/check.json'
        path.write_bytes(path.read_bytes() + b' ')
        run_control.release(journal)
        result = self.execute()
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['units'][-1]['retained'], row['retained'])
        self.assertFalse((self.out / 'check-3-retain-2').exists())
