import hashlib
import json
from pathlib import Path
import unittest

import test_autopilot as fixtures
from workbench import autopilot, cli, tdd


class PlanSummaryTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.AutopilotTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.f._require_regression()
        for path in (self.f.task, self.f.task.with_name('input-stage.json')):
            cli.write(path, {**cli.read(path), 'regression_policy': tdd.CRITERION_POLICY})
        self.f._focused_plan().update(criterion='one')
        self.summary = '\n\nPlan summary: baseline prints `{"wholeMinutes":1}`. The fixed CLI must return zero.'
        self.answer = json.dumps(self.f.plan) + self.summary
        encoded = json.dumps(self.f.plan, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
        self.plan_hash = hashlib.sha256(encoded).hexdigest()

    def drive(self, *, confirmation=None, mutate=None):
        def model(workspace, prompt, timeout, *, read_only):
            self.assertTrue(read_only)
            if not self.f.calls:
                self.f.calls.append('plan')
                answer = self.answer
            else:
                self.f.calls.append('confirm')
                self.assertIn(self.plan_hash, prompt)
                self.assertIn(self.answer, prompt)
                if mutate:
                    mutate()
                answer = confirmation if isinstance(confirmation, str) else json.dumps(confirmation or {'status':'ready', 'confirmed_plan_sha256':self.plan_hash})
            return {'stdout':answer, 'exit_code':0, 'timed_out':False, 'stderr':''}

        def check(**kwargs):
            self.f.calls.append(kwargs['kind'])
            raise autopilot.AutopilotError('reached baseline check')
        return autopilot.run(self.f.task, self.f.issue, self.f.pinned_image, model=model, check=check)

    def test_confirms_the_original_plan_then_performs_ordinary_validation(self):
        with self.assertRaisesRegex(autopilot.AutopilotError, 'reached baseline check'):
            self.drive()
        self.assertEqual(self.f.calls, ['plan','confirm','reproduction'])
        state = cli.read(self.f.task.with_name('autopilot.json'))
        self.assertEqual(state['plan'], self.f.plan)
        confirmation = state['plan_summary_confirmation']
        self.assertEqual(confirmation['plan_sha256'], self.plan_hash)
        for key in ('original','confirmation'):
            ref = confirmation[key]
            self.assertEqual(cli.digest(ref['path']), ref['sha256'])
        raw = json.loads(Path(confirmation['original']['path']).read_bytes())['stdout']
        self.assertEqual(raw, self.answer)

    def test_confirmation_cannot_replace_the_plan_and_resume_cannot_retry_it(self):
        with self.assertRaisesRegex(autopilot.AutopilotError, 'unchanged planning object'):
            self.drive(confirmation={**self.f.plan,'confirmed_plan_sha256':self.plan_hash})
        cli.write(self.f.task, {**cli.read(self.f.task), 'status':'running'})
        with self.assertRaisesRegex(autopilot.AutopilotError, 'already attempted'):
            self.drive()
        self.assertEqual(self.f.calls, ['plan','confirm'])

    def test_competing_or_blocked_proposal_never_starts_a_confirmation(self):
        ready = json.dumps(self.f.plan)
        for answer in (ready+'\n'+ready, ready+self.summary+' {"status":"blocked","reason":"conflict"}',
                       '{"status":"blocked","reason":"missing evidence"}' + self.summary):
            with self.subTest(answer=answer[:45]):
                self.f.calls.clear()
                self.answer = answer
                cli.write(self.f.task, {**cli.read(self.f.task), 'status':'running'})
                with self.assertRaises(autopilot.AutopilotError):
                    self.drive()
                self.assertEqual(self.f.calls, ['plan'])

    def test_changed_issue_discards_an_otherwise_valid_confirmation(self):
        with self.assertRaisesRegex(autopilot.AutopilotError, 'inputs changed'):
            self.drive(mutate=lambda: self.f.issue.write_text('Changed requirement'))
        self.assertEqual(self.f.calls, ['plan','confirm'])
        self.assertNotIn('regression_test', cli.read(self.f.task))

    def test_explicit_confirming_blocker_remains_a_blocker(self):
        with self.assertRaisesRegex(autopilot.AutopilotError, 'model reported blocker'):
            self.drive(confirmation={'status':'blocked','reason':'two different proposals'})
        self.assertEqual(self.f.calls, ['plan','confirm'])

    def test_duplicate_fields_in_an_apparent_confirmation_do_not_count(self):
        duplicate = '{"status":"blocked","status":"ready","confirmed_plan_sha256":"' + self.plan_hash + '"}'
        with self.assertRaisesRegex(autopilot.AutopilotError, 'duplicate JSON key'):
            self.drive(confirmation=duplicate)
        self.assertNotIn('regression_test', cli.read(self.f.task))

    def test_proposal_changing_existing_criteria_is_rejected_before_clarification(self):
        data = cli.read(self.f.task)
        data['criteria'] = [{'id':'one', 'text':'original condition', 'revision':1}]
        cli.write(self.f.task, data)
        with self.assertRaisesRegex(autopilot.AutopilotError, 'changed the existing acceptance criteria'):
            self.drive()
        self.assertEqual(self.f.calls, ['plan'])
