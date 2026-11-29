import json
from pathlib import Path
import unittest
from unittest.mock import Mock

import test_autopilot as fixtures
from workbench import autopilot, cli, delivery


class FinalReviewCitationsTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.AutopilotTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.f._require_regression()
        self.f._focused_plan()
        data = cli.read(self.f.task)
        cli.write(self.f.task, {**data, 'impact_review': 'runtime-v1'})
        self.prompts = []
        self.snapshots = []
        self.publisher = Mock(side_effect=AssertionError('unexpected PR write'))

    def exercise(self, responses):
        def reviewer(workspace, prompt, timeout, *, read_only):
            reply = self.f.model(workspace, prompt, timeout, read_only=read_only)
            if self.f.calls[-1] == 'final-review':
                self.assertTrue(read_only)
                self.prompts.append(prompt)
                data = cli.read(self.f.task)
                self.snapshots.append((cli.sha(workspace, 'HEAD'), cli.criteria_digest(data),
                                       [(e['path'], cli.digest(e['path'])) for e in data['evidence']]))
                result = json.loads(reply['stdout'])
                result['assessments'][0]['evidence'].extend(['TDD_RED', 'TDD_GREEN'])
                result['impact'] = {'surface': 'caller', 'invariant': 'compatible response',
                                    'path': 'code.txt', 'line': 1, 'observed': 'independent check saw FIXED',
                                    'evidence': responses[len(self.prompts) - 1]}
                reply['stdout'] = json.dumps(result)
            return reply
        return autopilot.run(self.f.task, self.f.issue, self.f.pinned_image, model=reviewer,
                             check=self.f._focused_sandbox, local_handoff=True, publisher=self.publisher)

    def assert_review_only(self):
        self.assertEqual(len(self.prompts), 2)
        self.assertTrue(self.prompts[1].startswith(self.prompts[0] + '\nThe previous response'))
        self.assertIn('ineligible report ID in impact.evidence', self.prompts[1])
        self.assertEqual(self.snapshots[0], self.snapshots[1])
        self.assertEqual(self.f.calls.count('implement'), 1)
        self.assertEqual(self.f.calls[-2:], ['final-review', 'final-review'])
        self.publisher.assert_not_called()
        previous, = self.f.task.parent.glob('final-review-model-previous-*.json')
        preserved = json.loads(json.loads(previous.read_bytes())['stdout'])
        self.assertEqual(preserved['impact']['evidence'], ['R1', 'R5'])

    def test_verifier_can_correct_its_own_references_once(self):
        result = self.exercise([['R1', 'R5'], ['R4']])
        self.assert_review_only()
        review = delivery._independent_verification(cli.read(self.f.task), result['candidate_commit'])
        self.assertEqual(json.loads(Path(review['path']).read_bytes())['impact']['evidence'], ['R4'])

    def test_repeated_invalid_reference_pauses_without_a_code_repair(self):
        with self.assertRaisesRegex(autopilot.AutopilotError, 'ineligible report ID'):
            self.exercise([['R1', 'R5'], ['R1']])
        self.assert_review_only()
        data = cli.read(self.f.task)
        self.assertEqual(data['status'], 'paused')
        self.assertEqual(cli.read(self.f.task.with_name('autopilot.json'))['phase'], 'verify')
        self.assertFalse(any(e['kind'] == 'independent-review' for e in data['evidence']))
        self.assertEqual(cli.sha(self.f.workspace, 'HEAD'), self.snapshots[0][0])
