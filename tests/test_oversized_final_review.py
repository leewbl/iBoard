import hashlib
import json
from pathlib import Path
from unittest import TestCase

import test_autopilot as fixtures
from workbench import autopilot, cli, delivery, review_packets


class OversizedFinalReviewTests(TestCase):
    def setUp(self):
        self.f = fixtures.AutopilotTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.parts = []
        self.syntheses = []
        self.diff_file = ''.join(f'Expected user-visible state {index:04d}.\n' for index in range(3200))
        self.mutation = None
        self.block_section = None
        self.cited_section = 'R1'
        self.indexed_history = None
        self.escaped_term = 'Result includes {"state":"done"}.'

    def model(self, workspace, prompt, timeout, *, read_only):
        if 'PARTITIONED EVIDENCE REVIEW.' in prompt:
            self.assertTrue(read_only)
            self.assertLess(len(prompt), autopilot.REVIEW_PROMPT_LIMIT)
            part = json.loads(prompt.split('\nPART METADATA:\n')[1].split('\nORIGINAL PART:\n')[0])
            text = prompt.split('\nORIGINAL PART:\n', 1)[1]
            self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), part['sha256'])
            self.parts.append(part)
            if part['section'] == self.block_section:
                reply = {'status': 'blocked', 'reason': 'A required behavior has no observation.'}
            else:
                quote = 'FIXED' if part['section'] == 'R1' else text.strip()[:50]
                reply = {'status': 'ready', 'part': part['index'], 'part_sha256': part['sha256'],
                         'observations': [{'criteria': ['one'] if part['section'] in ('ISSUE', 'R1') else [],
                                           'quote': quote, 'reason': 'Read observed output from this part.'}]}
            if part['section'] == 'CRITERIA_HISTORY' and self.indexed_history is not None:
                indexed = review_packets.indexed_passages(text)
                matches = [i for i, line in enumerate(indexed) if '\\"state\\"' in line]
                self.assertEqual(len(matches), 1)
                number = matches[0] if self.indexed_history == 'valid' else len(indexed)
                self.assertIn(f'[{matches[0]}] {indexed[matches[0]]}', prompt)
                reply['observations'] = [{'criteria': ['one'], 'passage': number,
                                          'reason': 'Reads the quoted JSON acceptance requirement.'}]
            if self.mutation is not None:
                self.mutation()
            return {'exit_code': 0, 'timed_out': False, 'stdout': json.dumps(reply), 'stderr': ''}
        answer = self.f.model(workspace, prompt, timeout, read_only=read_only)
        if not read_only:
            (workspace / 'states.txt').write_text(self.diff_file)
        if 'PARTITIONED FINAL SYNTHESIS.' in prompt:
            self.assertTrue(read_only)
            self.assertLess(len(prompt), autopilot.REVIEW_PROMPT_LIMIT)
            self.syntheses.append(prompt)
            ref = json.loads(prompt.split('\nPACKET RECEIPT:\n', 1)[1].split('\nCRITERIA:\n', 1)[0])
            reply = json.loads(answer['stdout'])
            cited = next(row for row in self.parts if row['section'] == self.cited_section)
            reply.update(packet_sha256=ref['sha256'], packet_evidence={'one': [cited['index']]})
            answer['stdout'] = json.dumps(reply)
        return answer

    def run_task(self):
        return autopilot.run(self.f.task, self.f.issue, 'image', check=self.f.check, model=self.model,
                             local_handoff=True)

    def test_large_candidate_reaches_delivery_with_original_sections_and_independent_model_replies(self):
        result = self.run_task()
        self.assertEqual(result['phase'], 'delivery')
        data = cli.read(self.f.task)
        head = cli.sha(self.f.workspace, 'HEAD')
        verified = delivery._independent_verification(data, head)
        record = json.loads(Path(verified['path']).read_bytes())
        ref = record['review_packets']
        directory = Path(ref['path']).parent
        manifest = json.loads((directory / 'manifest.json').read_bytes())
        diff = delivery.candidate_diff(self.f.workspace, data['base_commit'], head, partitioned=True)
        self.assertGreater(len(diff), autopilot.REVIEW_PROMPT_LIMIT)
        chunks = [row for row in self.parts if row['section'] == 'DIFF']
        self.assertGreater(len(chunks), 1)
        self.assertEqual(b''.join((directory / p['path']).read_bytes() for p in chunks), diff)
        self.assertEqual(len(self.parts), len(manifest['parts']))
        self.assertEqual(len(self.syntheses), 1)
        self.assertIn('FIXED', self.syntheses[0])
        self.assertIn('correct behavior', self.syntheses[0])
        self.assertIn('one', record['packet_evidence'])
        review_packets.verify_synthesis(record['packet_synthesis'], ref, self.f.task.parent,
                                        record['assessments'], record['packet_evidence'])
        events = [e for e in data['events'] if e.get('type') == 'partitioned-review']
        self.assertEqual([(event['head'], event['review'], event['review_packets']) for event in events],
                         [(head, str(Path(verified['path'])), ref)])

    def test_blocked_diff_part_stops_before_any_final_approval(self):
        self.block_section = 'DIFF'
        with self.assertRaisesRegex(autopilot.AutopilotError, 'required behavior has no observation'):
            self.run_task()
        self.assertFalse(self.syntheses)
        self.assertFalse(any(self.f.task.parent.glob('independent-review-*.json')))
        raw = json.loads(self.f.task.with_name('final-review-model.json').read_bytes())
        self.assertEqual(json.loads(raw['stdout'])['status'], 'blocked')

    def test_changed_original_execution_report_stops_between_part_calls(self):
        def remove_report():
            p = next(self.f.task.parent.glob('*-resolution.json'))
            p.unlink()
        self.mutation = remove_report
        with self.assertRaisesRegex((cli.WorkbenchError, autopilot.AutopilotError), 'cannot read evidence|changed'):
            self.run_task()
        self.assertEqual(len(self.parts), 1)
        self.assertFalse(self.syntheses)
        self.assertFalse(any(self.f.task.parent.glob('independent-review-*.json')))

    def test_quoting_the_correct_issue_cannot_substitute_for_the_cited_run(self):
        self.cited_section = 'ISSUE'
        with self.assertRaisesRegex(autopilot.AutopilotError, 'partitioned final review incomplete'):
            self.run_task()
        self.assertEqual(len(self.syntheses), 1)
        self.assertFalse(any(self.f.task.parent.glob('independent-review-*.json')))
        self.assertFalse(any(e['type'] == 'partitioned-review' for e in cli.read(self.f.task)['events']))

    def test_model_can_cite_a_history_passage_without_reencoding_quoted_json(self):
        self.f.plan['criteria'][0]['text'] = self.escaped_term
        self.indexed_history = 'valid'
        self.assertEqual(self.run_task()['phase'], 'delivery')
        summary = json.loads(self.syntheses[0].split('\nPACKET OBSERVATIONS:\n', 1)[1])
        history = next(row for row in summary if row['section'] == 'CRITERIA_HISTORY')
        quote = history['observations'][0]['quote']
        self.assertIn(r'\"state\"', quote)
        original = json.loads(quote)
        self.assertEqual(original[0]['text'], self.escaped_term)

    def test_nonexistent_passage_in_original_history_blocks_before_synthesis(self):
        self.f.plan['criteria'][0]['text'] = self.escaped_term
        self.indexed_history = 'invalid'
        with self.assertRaisesRegex(autopilot.AutopilotError, 'partitioned final review incomplete'):
            self.run_task()
        self.assertFalse(self.syntheses)
