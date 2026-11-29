import json
import unittest
from unittest.mock import patch

import test_autopilot as fixtures
from workbench import autopilot, cli, tdd


class RegressionCriterionAutopilotTests(unittest.TestCase):
    def fixture(self):
        f = fixtures.AutopilotTests()
        f.setUp()
        self.addCleanup(f.tearDown)
        f._require_regression()
        for path in (f.task, f.task.with_name('input-stage.json')):
            cli.write(path, {**cli.read(path), 'regression_policy': tdd.CRITERION_POLICY})
        f.plan['criteria'] = [
            {'id': 'correct-state', 'text': 'Return the fixed state.'},
            {'id': 'neighbor', 'text': 'Retain the existing CLI output format.'},
        ]
        f._focused_plan()['criterion'] = 'correct-state'
        return f

    def reviewer(self, f, baseline_id):
        def model(workspace, prompt, timeout, *, read_only):
            result = f.model(workspace, prompt, timeout, read_only=read_only)
            if f.calls[-1] == 'baseline-review':
                self.assertTrue(read_only)
                self.assertIn('Return the fixed state.', prompt)
                if baseline_id is not None:
                    review = json.loads(result['stdout'])
                    review['regression_criterion'] = baseline_id
                    result['stdout'] = json.dumps(review)
            return result
        return model

    def test_planner_must_select_an_existing_criterion_before_running_any_check(self):
        for target in (None, 'unknown-id'):
            with self.subTest(target=target):
                f = self.fixture()
                if target is None:
                    del f.plan['tdd']['criterion']
                else:
                    f.plan['tdd']['criterion'] = target
                with self.assertRaisesRegex(autopilot.AutopilotError, 'criterion'):
                    autopilot.run(f.task, f.issue, f.pinned_image, model=f.model, check=f._focused_sandbox)
                self.assertEqual(f.calls, ['plan'])
                data = cli.read(f.task)
                self.assertEqual(data['criteria'], [])
                self.assertNotIn('regression_test', data)

    def test_baseline_review_must_confirm_the_planners_specific_criterion_before_edits(self):
        for target in (None, 'neighbor'):
            with self.subTest(target=target):
                f = self.fixture()
                model = self.reviewer(f, target)
                with self.assertRaisesRegex(autopilot.AutopilotError, 'baseline review did not confirm'):
                    autopilot.run(f.task, f.issue, f.pinned_image, model=model, check=f._focused_sandbox)
                self.assertEqual(f.calls[-2:], ['tdd-red:independent-verifier', 'baseline-review'])
                self.assertEqual(cli.read(f.task)['iterations'], 0)
                self.assertFalse((f.workspace / f.plan['tdd']['path']).exists())

    def test_resume_rechecks_original_model_receipt_before_entering_implementation(self):
        f = self.fixture()
        model = self.reviewer(f, 'correct-state')
        record = autopilot.decisions.record

        def pause_after_baseline(task, journal, phase, *args):
            record(task, journal, phase, *args)
            if phase == 'reproduce':
                raise autopilot.AutopilotError('pause after reproduced behavior')

        with patch.object(autopilot.decisions, 'record', side_effect=pause_after_baseline):
            with self.assertRaisesRegex(autopilot.AutopilotError, 'pause after reproduced behavior'):
                autopilot.run(f.task, f.issue, f.pinned_image, model=model, check=f._focused_sandbox)
        state = cli.read(f.task.with_name('autopilot.json'))
        self.assertEqual(state['phase'], 'implement')
        receipt = f.task.with_name('baseline-review-model.json')
        self.assertEqual(state['regression_baseline_review'], {'path': str(receipt), 'sha256': cli.digest(receipt)})
        raw = json.loads(receipt.read_text())
        review = json.loads(raw['stdout'])
        review['regression_criterion'] = 'neighbor'
        cli.write(receipt, {**raw, 'stdout': json.dumps(review)})
        cli.write(f.task, {**cli.read(f.task), 'status': 'running'})
        calls = list(f.calls)
        with self.assertRaisesRegex(autopilot.AutopilotError, 'baseline review receipt changed'):
            autopilot.run(f.task, f.issue, f.pinned_image, model=model, check=f._focused_sandbox)
        self.assertEqual(f.calls, calls)
        self.assertEqual(cli.read(f.task)['iterations'], 0)
        self.assertFalse((f.workspace / f.plan['tdd']['path']).exists())
