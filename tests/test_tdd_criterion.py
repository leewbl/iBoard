import json
from pathlib import Path
import tempfile
import unittest

from workbench import cli, tdd


class RegressionCriterionTests(unittest.TestCase):
    criteria = [{'id': 'round-down', 'text': 'Discard partial minutes.'},
                {'id': 'reject-negative', 'text': 'Reject negative durations.'}]
    reports = ['TDD_RED', 'TDD_GREEN']

    def test_neighbor_cannot_claim_the_regression_pair(self):
        assessments = [{'id': 'round-down', 'evidence': ['R5']},
                       {'id': 'reject-negative', 'evidence': self.reports}]
        with self.assertRaisesRegex(tdd.RegressionError, 'round-down'):
            tdd.validate_citations(assessments, 'round-down')
        assessments[0]['evidence'] = self.reports
        tdd.validate_citations(assessments, 'round-down')

    def test_new_policy_demands_a_real_criterion_and_legacy_tasks_remain_readable(self):
        data = {'criteria': self.criteria, 'regression_policy': 'criterion-v1'}
        for value in [None, '', 'wrong-id', 'round-down ', 1]:
            with self.subTest(value=value), self.assertRaises(tdd.RegressionError):
                tdd.require_criterion(data, {} if value is None else {'criterion': value})
        self.assertEqual(tdd.require_criterion(data, {'criterion': 'round-down'}), 'round-down')
        self.assertIsNone(tdd.require_criterion({'criteria': self.criteria}, {}))

    def test_retained_baseline_requires_the_original_successful_model_output(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'baseline-review-model.json'
            result = {'status': 'ready', 'verdict': 'PASS', 'regression_criterion': 'round-down'}
            raw = {'exit_code': 0, 'timed_out': False, 'stdout': json.dumps(result)}

            def save(value):
                path.write_text(json.dumps(value))
                return {'path': str(path), 'sha256': cli.digest(path)}

            receipt = save(raw)
            tdd.verify_baseline_review(receipt, path.parent, 'round-down')
            with self.assertRaisesRegex(tdd.RegressionError, 'criterion'):
                tdd.verify_baseline_review(receipt, path.parent, 'reject-negative')
            for change in [{'exit_code': 1}, {'timed_out': True}, {'stdout': 'PASS'},
                           {'stdout': json.dumps({**result, 'status': 'blocked'})}]:
                with self.subTest(change=change), self.assertRaises(tdd.RegressionError):
                    tdd.verify_baseline_review(save({**raw, **change}), path.parent, 'round-down')
            with self.assertRaisesRegex(tdd.RegressionError, 'changed'):
                tdd.verify_baseline_review(receipt, path.parent, 'round-down')
            other = path.with_suffix('.copy')
            path.rename(other)
            path.symlink_to(other)
            with self.assertRaisesRegex(tdd.RegressionError, 'misplaced'):
                tdd.verify_baseline_review({'path': str(path), 'sha256': cli.digest(other)}, path.parent, 'round-down')
