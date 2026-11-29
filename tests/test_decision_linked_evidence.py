import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from workbench import cli, decision_review, decisions


class LinkedEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.task = self.root / 'task.json'
        self.image = self.root / 'captured.png'
        self.image.write_bytes(b'\x89PNG\r\n\x1a\n')

    def ref(self, path):
        return {'path': str(path), 'sha256': cli.digest(path)}

    def proof(self, payload):
        path = self.root / 'proved.json'
        path.write_text(json.dumps(payload))
        entry = {'row': 3, 'evidence': decisions.artifact(self.task, path), 'evidence_status': 'hash-matches'}
        return decision_review._evidence(self.task, [entry])['E3']

    def test_linked_image_blocks_even_when_parent_reports_successful_capture(self):
        proof = self.proof({'exit_code': 0, 'stdout': 'Screenshot file saved.',
                            'reports': {'capture': self.ref(self.image)}})
        self.assertFalse(decision_review._reviewed_content(proof, None))
        self.assertIn('PNG', proof['inspection'])

    def test_unseen_pixels_cannot_support_either_assertion_about_the_badge(self):
        proof = self.proof({'stdout': 'Screenshot file saved.', 'reports': {'image': self.ref(self.image)}})
        data = {'decisions': [{'row': 3, 'evidence_status': 'hash-matches'}], 'attachments': [],
                'evidence': {'E3': proof}, 'transcript': {'T1': {'text': 'Screenshot file saved.'}}}
        for verdict in ('supported', 'contradicted', 'uncertain'):
            with self.subTest(verdict=verdict):
                entry = {'row': 3, 'verdict': verdict, 'reason': 'The capture report does not show the badge.',
                         'citations': ['E3', 'T1'], 'transcript_quote': 'Screenshot file saved.'}
                answer = {'decisions': [entry], 'gaps': []}
                if verdict == 'uncertain':
                    self.assertIn(proof['inspection'], decision_review._validate(answer, data)[0][0]['reason'])
                else:
                    with self.assertRaisesRegex(decisions.DecisionError, 'requires an uncertain verdict'):
                        decision_review._validate(answer, data)

    def test_unseen_observation_is_qualified_in_rows_and_evidence_only_gaps(self):
        proof = self.proof({'stdout': 'Screenshot file saved.', 'reports': {'image': self.ref(self.image)}})
        data = {'decisions': [{'row': 3, 'evidence_status': 'hash-matches'}], 'attachments': [],
                'evidence': {'E3': proof}, 'transcript': {'T1': {'text': ''}}}
        claim = 'I inspected the screenshot and saw a yellow alert.'
        response = {'decisions': [{'row': 3, 'verdict': 'uncertain', 'reason': claim, 'citations': ['E3']}],
                    'gaps': [{'description': claim, 'citations': ['E3', 'T1']}]}
        rows, gaps = decision_review._validate(response, data)
        self.assertNotIn(claim, json.dumps([rows, gaps]))
        self.assertIn(proof['inspection'], gaps[0]['description'])
        self.assertEqual(response['gaps'][0]['description'], claim)

    def test_unvisited_report_of_reports_cannot_support_a_visual_claim(self):
        child = self.root / 'child.json'
        child.write_text(json.dumps({'stdout': 'Capture succeeded.', 'reports': {'image': self.ref(self.image)}}))
        proof = self.proof({'verdict': 'PASS', 'reports': {'child': self.ref(child)}})
        self.assertFalse(decision_review._reviewed_content(proof, None))
        self.assertIn('nested', proof['inspection'])

    def test_inline_runner_screenshot_indicators_are_detected_at_depth(self):
        proof = self.proof({'runs': {'check': {'exit_code': 0, 'stdout': 'Screenshot file saved.',
                                               'screenshot_path': str(self.image), 'screenshot_sha256': cli.digest(self.image)}}})
        self.assertFalse(decision_review._reviewed_content(proof, None))

    def test_direct_runtime_observations_and_one_reviewed_text_leaf_still_qualify(self):
        body = {'exit_code': 0, 'stdout': 'Expected 2 records and saw 2.'}
        self.assertTrue(decision_review._reviewed_content(self.proof(body), None))
        child = self.root / 'text.json'
        child.write_text(json.dumps(body))
        self.assertTrue(decision_review._reviewed_content(self.proof({'reports': {'child': self.ref(child)}}), None))
