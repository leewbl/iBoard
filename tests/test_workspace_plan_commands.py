import json
from unittest import TestCase

import test_autopilot as fixtures
from workbench import autopilot, cli, tdd, workflow


class WorkspacePlanCommandsTests(TestCase):
    def setUp(self):
        self.f = fixtures.AutopilotTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)

    def test_planner_paths_are_resolved_and_archived_with_the_original_argv(self):
        f = self.f
        for name, driver in [('reproduction', 'repro.js'), ('resolution', './repro.js'), ('tests', 'test.js')]:
            f.plan[name]['command'] = ['node', driver, '59', '--format', 'name with spaces']

        def check(**kwargs):
            workflow._verify_workspace_entry(f.workspace, kwargs['command'])
            return f.check(**kwargs)

        autopilot.run(f.task, f.issue, 'image', model=f.model, check=check, local_handoff=True)
        original = json.loads(json.loads(f.task.with_name('plan-model.json').read_bytes())['stdout'])
        plan = cli.read(f.task.with_name('autopilot.json'))['plan']
        for name in ('reproduction', 'resolution', 'tests'):
            argv = original[name]['command']
            self.assertEqual(argv, f.plan[name]['command'])
            self.assertEqual(plan[name]['command'], [argv[0], '/workspace/' + argv[1].removeprefix('./'), *argv[2:]])
            with self.assertRaisesRegex(workflow.WorkflowError, '/workspace script'):
                workflow._verify_workspace_entry(f.workspace, argv)

    def test_only_exact_tracked_regular_scripts_can_be_rewritten(self):
        root = self.f.workspace
        for link, target in [('alias.js', 'repro.js'), ('external.js', self.f.issue), ('loop.js', 'loop.js')]:
            (root / link).symlink_to(target)
        cli.git(root, 'add', '--', 'alias.js', 'external.js', 'loop.js')
        cli.git(root, 'commit', '-qm', 'Track symlink fixtures')
        (root / 'untracked.js').touch()
        (root / '*.js').touch()
        for command in (['node', '-e', 'example'], ['python', '-m', 'example'], ['sh', '-c', 'example'],
                        ['node', '../repro.js'], ['node', './sub/../repro.js'], ['node', '*.js'],
                        ['node', 'untracked.js'], ['node', 'alias.js'], ['node', 'external.js'],
                        ['node', 'loop.js'], ['node', '/app/repro.js'], ['env', 'repro.js'],
                        ['/workspace/repro.js', 'test.js'], ['node', '/workspace/repro.js']):
            with self.subTest(command=command):
                self.assertEqual(autopilot._workspace_plan_command(root, command), command)

    def marker_trial(self, *, response=None, mutate=None, criterion='whole'):
        f = self.f
        f._require_regression()
        for path in (f.task, f.task.with_name('input-stage.json')):
            cli.write(path, {**cli.read(path), 'regression_policy': tdd.CRITERION_POLICY})
        f.plan['criteria'] = [{'id': 'whole', 'text': 'Count only complete minutes.'}]
        spec = f._focused_plan()
        spec.update(criterion=criterion, red='RED wholeMinutes(59) must floor to 0 complete minutes, got 1',
                    green='GREEN_PARTIAL_MINUTE_FLOORS_TO_ZERO',
                    source="import assert from 'node:assert/strict';\nimport * as subject from './duration.mjs';\n"
                           "assert.equal(subject.wholeMinutes(59), 0, "
                           "'RED wholeMinutes(59) must floor to 0 complete minutes, got ' + subject.wholeMinutes(59));\n"
                           "console.log('GREEN_PARTIAL_MINUTE_FLOORS_TO_ZERO');\n")
        red = 'RED wholeMinutes(59) must floor to 0 complete minutes'
        source = spec['source'].replace("'RED wholeMinutes(59) must floor to 0 complete minutes, got ' "
                                        "+ subject.wholeMinutes(59)", repr(red))
        corrected = {'status': 'ready', 'source': source, 'red': red, 'green': spec['green']}

        def model(workspace, prompt, timeout, *, read_only):
            if 'Correct only the literal assertion markers' not in prompt:
                return f.model(workspace, prompt, timeout, read_only=read_only)
            self.assertTrue(read_only)
            f.calls.append('correct-markers')
            if mutate:
                mutate()
            return {'exit_code': 0, 'timed_out': False, 'stdout': json.dumps(
                response(corrected) if response is not None else corrected), 'stderr': ''}

        def checked(**kwargs):
            self.assertEqual(kwargs['kind'], 'reproduction')
            f.calls.append('reproduction')
            raise autopilot.AutopilotError('observed frozen plan at reproduction')

        return model, checked

    def run_marker_trial(self, **options):
        model, check = self.marker_trial(**options)
        autopilot.run(self.f.task, self.f.issue, self.f.pinned_image, model=model, check=check)

    def test_literal_markers_with_shared_prefix_need_correction_before_freeze(self):
        model, check = self.marker_trial()
        spec = self.f.plan['tdd']
        spec.update(red='PARTIAL_MINUTE', green='PARTIAL_MINUTE_OK',
                    source="assert.equal(wholeMinutes(59), 0, 'PARTIAL_MINUTE'); console.log('PARTIAL_MINUTE_OK');")
        with self.assertRaisesRegex(autopilot.AutopilotError, 'observed frozen plan'):
            autopilot.run(self.f.task, self.f.issue, self.f.pinned_image, model=model, check=check)
        self.assertEqual(self.f.calls, ['plan', 'correct-markers', 'reproduction'])

    def test_dynamic_marker_is_corrected_once_without_regenerating_the_plan(self):
        with self.assertRaisesRegex(autopilot.AutopilotError, 'observed frozen plan'):
            self.run_marker_trial()
        f = self.f
        self.assertEqual(f.calls, ['plan', 'correct-markers', 'reproduction'])
        latest = json.loads(f.task.with_name('plan-model.json').read_bytes())
        corrected = json.loads(latest['stdout'])
        old, = f.task.parent.glob('plan-model-previous-*.json')
        original = json.loads(json.loads(old.read_bytes())['stdout'])
        state = cli.read(f.task.with_name('autopilot.json'))
        self.assertEqual(state['marker_correction']['original_plan_sha256'], cli.digest(old))
        expected = {**original, 'tdd': {**original['tdd'],
                                        **{k: corrected[k] for k in ('source', 'red', 'green')}}}
        self.assertEqual(state['plan'], expected)
        self.assertEqual(cli.read(f.task)['regression_test'], expected['tdd'])

    def test_second_literal_mismatch_stops_before_freeze_and_cannot_retry_on_resume(self):
        with self.assertRaisesRegex(autopilot.AutopilotError, 'both markers'):
            self.run_marker_trial(response=lambda reply: {**reply, 'red': 'missing literal'})
        self.assertEqual(self.f.calls, ['plan', 'correct-markers'])
        self.assertNotIn('regression_test', cli.read(self.f.task))
        cli.write(self.f.task, {**cli.read(self.f.task), 'status': 'running'})
        with self.assertRaisesRegex(autopilot.AutopilotError, 'both markers'):
            autopilot.run(self.f.task, self.f.issue, self.f.pinned_image, model=self.f.model)
        self.assertEqual(self.f.calls, ['plan', 'correct-markers', 'plan'])

    def test_marker_correction_cannot_retarget_the_criterion(self):
        with self.assertRaisesRegex(autopilot.AutopilotError, 'only source, red and green'):
            self.run_marker_trial(response=lambda reply: {**reply, 'criterion': 'neighbor'})
        self.assertEqual(self.f.calls, ['plan', 'correct-markers'])
        self.assertEqual(cli.read(self.f.task)['criteria'], [])

    def test_invalid_original_criterion_cannot_trigger_marker_correction(self):
        with self.assertRaisesRegex(autopilot.AutopilotError, 'existing acceptance criterion'):
            self.run_marker_trial(criterion='unknown')
        self.assertEqual(self.f.calls, ['plan'])

    def test_changed_request_cannot_accept_marker_correction(self):
        with self.assertRaisesRegex(autopilot.AutopilotError, 'inputs changed'):
            self.run_marker_trial(mutate=lambda: self.f.issue.write_text('different issue'))
        self.assertEqual(self.f.calls, ['plan', 'correct-markers'])
        self.assertNotIn('regression_test', cli.read(self.f.task))

    def test_explicitly_blocked_correction_pauses_before_any_checks(self):
        with self.assertRaisesRegex(autopilot.AutopilotError, 'model reported blocker: cannot establish behavior'):
            self.run_marker_trial(response=lambda reply: {'status': 'blocked', 'reason': 'cannot establish behavior'})
        self.assertEqual(self.f.calls, ['plan', 'correct-markers'])
        self.assertEqual(cli.read(self.f.task)['status'], 'paused')
