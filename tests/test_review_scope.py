import hashlib
import json
import subprocess
import unittest
from unittest.mock import patch
import test_autopilot as fixtures
from workbench import autopilot, prompt_profiles


class ReviewScopeTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.AutopilotTests(methodName='test_direct_review_receives_both_versions_without_tools')
        self.f.setUp()
        self.addCleanup(self.f.tearDown)

    def commit(self, content):
        (self.f.workspace / 'code.txt').write_text(content)
        subprocess.run(['git', '-C', str(self.f.workspace), 'add', 'code.txt'], check=True)
        subprocess.run(['git', '-C', str(self.f.workspace), 'commit', '-qm', 'candidate'], check=True)

    def test_entrypoints_share_identical_content_but_keep_each_revision_and_role(self):
        source = '// original review driver\n' * 550
        self.commit(source)
        workspace = self.f.workspace
        base = autopilot.cli.sha(workspace, 'HEAD')
        (workspace / 'product.txt').write_text('candidate product change')
        subprocess.run(['git', '-C', str(workspace), 'add', 'product.txt'], check=True)
        subprocess.run(['git', '-C', str(workspace), 'commit', '-qm', 'fix product'], check=True)
        plan = {role: {'command': ['node', '/app/code.txt', role]}
                for role in ('reproduction', 'resolution', 'tests')}
        for candidate_source in (source, source + '// different assertion\n'):
            if candidate_source != source:
                self.commit(candidate_source)
            head = autopilot.cli.sha(workspace, 'HEAD')
            context = autopilot._review_scripts(workspace, base, head, plan, kind='bug', surface='non-ui')
            for role, version, body in (('reproduction', base, source), ('resolution', head, candidate_source),
                                        ('tests', head, candidate_source)):
                digest = hashlib.sha256(body.encode()).hexdigest()
                self.assertIn(f'{role} SCRIPT code.txt AT {version} SHA256 {digest}', context)
            self.assertEqual(context.count(source), len({source, candidate_source}))
            self.assertIn(candidate_source, context)

    def test_large_source_uses_real_read_only_adapter_and_records_accurate_scope(self):
        self.commit('SOURCE MUST BE READ VIA TOOLS\n' * 5000)
        result = {'exit_code': 0, 'timed_out': False,
                  'stdout': '{"status":"blocked","reason":"requires more inspection"}', 'stderr': ''}
        with patch.object(autopilot, 'execute_model', return_value=result) as cli, \
                patch.object(autopilot, 'direct_review') as direct:
            output = autopilot._model(self.f.task, 'final-review', 'ORIGINAL REPORT EVIDENCE',
                                      read_only=True, model=cli)
        direct.assert_not_called()
        self.assertTrue(cli.call_args.kwargs['read_only'])
        self.assertTrue(cli.call_args.kwargs['file_tools_only'])
        self.assertLessEqual(cli.call_args.args[2], 240)
        prompt = cli.call_args.args[1]
        self.assertIn('ORIGINAL REPORT EVIDENCE', prompt)
        self.assertIn('complete changed-file contents are NOT attached', prompt)
        self.assertIn('Inspect the exact git diff', prompt)
        self.assertIn('Return blocked', prompt)
        self.assertNotIn('SOURCE MUST BE READ VIA TOOLS', prompt)
        self.assertLessEqual(len(prompt), 100000)
        self.assertIn('blocked', output)
        saved = json.loads((self.f.task.parent / 'final-review-model.json').read_text())
        self.assertEqual(saved['review_scope'], 'read-only workspace inspection and supplied evidence')

    def test_small_source_keeps_tool_free_direct_review(self):
        self.commit('fixed small source')
        with patch.object(autopilot, 'execute_model') as cli, \
                patch.object(autopilot, 'direct_review', return_value='{"status":"blocked"}') as direct:
            autopilot._model(self.f.task, 'final-review', 'REPORT', read_only=True, model=cli)
        cli.assert_not_called()
        self.assertIn('fixed small source', direct.call_args.args[0])
        self.assertIn('no tools', direct.call_args.args[0])

    def test_impact_review_can_inspect_unchanged_callers_even_for_small_changes(self):
        self.commit('fixed small source')
        data = autopilot.cli.read(self.f.task)
        data['impact_review'] = 'runtime-v1'
        autopilot.cli.write(self.f.task, data)
        with patch.object(autopilot, 'execute_model', return_value={
                'exit_code': 0, 'timed_out': False, 'stdout': '{}', 'stderr': ''}) as adapter, \
                patch.object(autopilot, 'direct_review') as direct:
            autopilot._model(self.f.task, 'final-review', 'REPORT', read_only=True, model=adapter)
        direct.assert_not_called()
        self.assertIn('callers', adapter.call_args.args[1])
        self.assertTrue(adapter.call_args.kwargs['read_only'])
        self.assertTrue(adapter.call_args.kwargs['file_tools_only'])

    def test_oversized_original_evidence_never_falls_back_or_calls_any_model(self):
        with patch.object(autopilot, 'execute_model') as cli, patch.object(autopilot, 'direct_review') as direct:
            with self.assertRaisesRegex(autopilot.AutopilotError, '100000'):
                autopilot._model(self.f.task, 'final-review', 'x' * 100001, read_only=True, model=cli)
        cli.assert_not_called()
        direct.assert_not_called()

    def test_cli_failure_is_saved_and_cannot_masquerade_as_a_review(self):
        self.commit('large source\n' * 10000)
        with patch.object(autopilot, 'execute_model', return_value={
                'exit_code': 1, 'timed_out': False, 'stdout': '', 'stderr': 'adapter failed'}) as cli:
            with self.assertRaisesRegex(autopilot.AutopilotError, 'final-review model failed'):
                autopilot._model(self.f.task, 'final-review', 'REPORT', read_only=True, model=cli)
        saved = json.loads((self.f.task.parent / 'final-review-model.json').read_text())
        self.assertEqual(saved['exit_code'], 1)
        self.assertEqual(saved['review_scope'], 'read-only workspace inspection and supplied evidence')

    def test_small_untracked_command_forces_read_only_source_and_original_report_inspection(self):
        self.commit('fixed small source')
        prompt = 'REPORT contains summarized long base64 command. reproduction: entrypoint is not a tracked workspace script; inspect.'
        with patch.object(autopilot, 'execute_model', return_value={
                'exit_code': 0, 'timed_out': False, 'stdout': '{"status":"blocked"}', 'stderr': ''}) as cli, \
                patch.object(autopilot, 'direct_review') as direct:
            autopilot._model(self.f.task, 'final-review', prompt, read_only=True, model=cli)
        direct.assert_not_called()
        self.assertEqual(cli.call_args.kwargs['evidence_paths'], [self.f.task.parent])
        self.assertTrue(cli.call_args.kwargs['read_only'])
        self.assertIn('decode any embedded base64 script', cli.call_args.args[1])
        self.assertIn('Read the hash-bound original reports', cli.call_args.args[1])

    def test_baseline_review_receives_only_current_task_read_only_evidence(self):
        with patch.object(autopilot, 'execute_model', return_value={
                'exit_code': 0, 'timed_out': False, 'stdout': '{"status":"blocked"}', 'stderr': ''}) as cli:
            autopilot._model(self.f.task, 'baseline-review', 'actual report view', read_only=True, model=cli)
        self.assertEqual(cli.call_args.kwargs['evidence_paths'], [self.f.task.parent])
        self.assertTrue(cli.call_args.kwargs['read_only'])
        self.assertIn(str(self.f.task.parent), cli.call_args.args[1])
        self.assertIn('decode embedded scripts', cli.call_args.args[1])

    def test_planner_guidance_tracks_kind_and_preserves_read_only_adapter(self):
        for kind, observable in (('bug', 'same surface'), ('feature', 'side effects')):
            with self.subTest(kind=kind):
                data = autopilot.cli.read(self.f.task)
                data['kind'] = kind
                autopilot.cli.write(self.f.task, data)
                with patch.object(autopilot, 'execute_model', return_value={
                        'exit_code': 0, 'timed_out': False, 'stdout': '{}', 'stderr': ''}) as adapter:
                    autopilot._model(self.f.task, 'plan', 'UNTRUSTED TASK DESCRIPTION', read_only=True, model=adapter)
                prompt = adapter.call_args.args[1]
                guide, task = prompt.split('\n\nTASK STAGE AND UNTRUSTED INPUTS\n', 1)
                self.assertIn(observable, guide)
                self.assertIn('UNTRUSTED TASK DESCRIPTION', task)
                self.assertTrue(adapter.call_args.kwargs['read_only'])
                self.assertTrue(adapter.call_args.kwargs['file_tools_only'])
                record = json.loads((self.f.task.parent / 'plan-model.json').read_text())['workflow_guidance']
                self.assertEqual(record['pstack_commit'], prompt_profiles.PSTACK_COMMIT)
                self.assertEqual(record['kind'], kind)
                applied = guide.split('IBOARD WORKFLOW GUIDANCE\n', 1)[1]
                self.assertEqual(record['guidance_sha256'], hashlib.sha256(applied.encode()).hexdigest())

    def test_complete_diff_and_entrypoints_allow_bounded_tool_free_review(self):
        self.commit('large source\n' * 10000)
        prompt = 'REPORT\nDIFF (UNTRUSTED):\nexact diff\nVERIFICATION ENTRYPOINTS (UNTRUSTED):\ntracked script'
        with patch.object(autopilot, 'execute_model') as cli, \
                patch.object(autopilot, 'direct_review', return_value='{"status":"blocked"}') as direct:
            autopilot._model(self.f.task, 'final-review', prompt, read_only=True, model=cli)
        cli.assert_not_called()
        self.assertIn(prompt, direct.call_args.args[0])
        self.assertNotIn('large source', direct.call_args.args[0])

    def test_repair_context_keeps_diagnostics_and_tail_without_full_transcript(self):
        raw = json.dumps({'exit_code': 1, 'stdout': 'AssertionError: wrong result\n' + 'x' * 80000,
                          'stderr': 'important last message'})
        compact = autopilot._repair_context(raw)
        self.assertIn('AssertionError', compact)
        self.assertIn('important last message', compact)
        self.assertLess(len(compact), 5000)
