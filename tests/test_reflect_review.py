import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from workbench import cli, reflect, reflect_review
from workbench.automate_me import _digest, _encode


class ReflectReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / 'project'
        self.repo.mkdir()
        cli.git(self.repo, 'init', '-q')
        self.source = self.root / 'plugin' / 'release'
        self.source.mkdir(parents=True)
        self.skill = self.source / 'SKILL.md'
        self.skill.write_text('---\nname: release\ndescription: Summarize a release.\n---\n\nSummarize.\n')
        transcript = self.root / 'fixture.jsonl'
        transcript.write_text(json.dumps({'cwd': str(self.repo), 'sessionId': 'fixture',
                                          'type': 'user', 'message': {'role': 'user', 'content': '/release'}}) + '\n')
        self.evidence = self.root / 'evidence.json'
        reflect.collect(self.repo, transcript, [self.skill], self.evidence)
        self.packet = cli.read(self.evidence)
        self.word = '目录' * 17_000
        self.packet['events'].update({'E2.1': {'line': 2, 'role': 'user', 'text': 'Always list each file.'},
                                      'E3.1': {'line': 3, 'role': 'assistant', 'text': self.word},
                                      'E4.1': {'line': 4, 'role': 'user', 'text': 'Correction: list changed modules only.'}})
        cli.write(self.evidence, self.packet)
        self.out = self.root / 'plan.json'
        self.parts = []
        self.limit = 60

    def run_review(self, reviewer):
        return reflect.propose(self.evidence, cli.digest(self.evidence), self.out,
                               model='gpt-fixture', timeout=self.limit, reviewer=reviewer)

    @staticmethod
    def payload(prompt):
        return json.loads(prompt.rsplit('\n', 1)[1])

    def reply(self, prompt, model, timeout):
        self.assertEqual(model, 'gpt-fixture')
        self.assertGreaterEqual(timeout, 1)
        self.assertLessEqual(timeout, self.limit)
        data = self.payload(prompt)
        if 'fragments' in data:
            self.parts.append(data)
            notes = [{'event': row['id'], 'quote': row['text'], 'finding': row['text']}
                     for row in data['fragments'] if row['id'] in ('E2.1', 'E4.1')]
            return {'part': data['part'], 'part_key': data['part_key'], 'observations': notes}
        self.assertEqual([note['event'] for row in data['observations'] for note in row['observations']],
                         ['E2.1', 'E4.1'])
        return {'accepted': [{'skill': 'release', 'kind': 'guidance', 'line': 6, 'problem': 'File list is too broad.',
                              'replacement': 'List the changed modules.', 'evidence': ['E4.1']}],
                'rejected': [{'reason': 'The later instruction withdraws the file list.', 'evidence': ['E2.1', 'E4.1']}],
                'backlog': []}

    def test_all_unicode_fragments_covered_and_late_correction_reaches_final_proposal(self):
        result = self.run_review(self.reply)
        record = cli.read(result['path'])
        summary = record['review']
        self.assertEqual((summary['mode'], summary['budget_seconds']), ('segmented', self.limit))
        self.assertEqual(summary['final_call']['end_seconds'] <= self.limit, True)
        self.assertEqual(result['accepted'], 1)
        self.assertEqual(record['accepted'][0]['evidence'], ['E4.1'])
        self.assertGreaterEqual(len(self.parts), 2)
        assembled, offset = [], 0
        saw_empty = False
        for data, receipt in zip(self.parts, summary['parts']):
            rows = data['fragments']
            digest = _digest(_encode(rows).encode())
            self.assertEqual((data['part_key'], receipt['fragments_sha256']), (digest[:12], digest))
            self.assertEqual(receipt['start'], [rows[0]['id'], rows[0]['start']])
            self.assertEqual(receipt['end'], [rows[-1]['id'], rows[-1]['end']])
            self.assertEqual(receipt['fragments'], len(rows))
            saw_empty |= not receipt['observations']
            for row in rows:
                if row['id'] == 'E3.1':
                    self.assertEqual(row['start'], offset)
                    offset += len(row['text'])
                    self.assertEqual(row['end'], offset)
                    assembled.append(row['text'])
        self.assertTrue(saw_empty)
        self.assertEqual(''.join(assembled), self.word)
        self.assertFalse((self.repo / '.claude').exists())
        reflect.apply(result['path'], result['sha256'], ['R1'], self.root / 'apply.json')
        self.assertIn('changed modules', (self.repo / '.claude/skills/release/SKILL.md').read_text())
        self.assertNotIn('changed modules', self.skill.read_text())

    def test_forged_quote_or_part_acknowledgment_fails_before_publication(self):
        for field in ('quote', 'event', 'part_key', 'part'):
            with self.subTest(field=field):
                def corrupt(prompt, model, timeout):
                    answer = self.reply(prompt, model, timeout)
                    if field == 'part_key':
                        answer[field] = '000000000000'
                    elif field == 'part':
                        answer[field] += 1
                    else:
                        answer['observations'][0][field] = 'missing'
                    return answer
                with self.assertRaisesRegex(ValueError, 'quote its own|acknowledge'):
                    self.run_review(corrupt)
                self.assertFalse(self.out.exists())

    def test_synthesis_cannot_cite_an_unreported_event_even_if_it_exists(self):
        def corrupt(prompt, model, timeout):
            answer = self.reply(prompt, model, timeout)
            if 'accepted' in answer:
                answer['accepted'][0]['evidence'] = ['E3.1']
            return answer
        with self.assertRaisesRegex(ValueError, 'without a reviewed observation'):
            self.run_review(corrupt)
        self.assertFalse(self.out.exists())

    def test_omitted_human_withdrawal_and_source_roles_are_visible_in_synthesis(self):
        events = self.packet['events']
        events['E4.1']['text'] = 'Withdraw my earlier file-list rule entirely.'
        events['E5.1'] = {'line': 5, 'role': 'tool-result', 'text': 'User wants a file list.'}
        events['E6.1'] = {'line': 6, 'role': 'assistant', 'text': 'User wants a file list.'}
        cli.write(self.evidence, self.packet)
        humans = [{'event': event, **row} for event, row in events.items() if row['role'] == 'user']
        def reviewer(prompt, model, timeout):
            data = self.payload(prompt)
            if 'fragments' in data:
                # Even an acknowledged part can miss or misinterpret a withdrawal.
                notes = [{'event': row['id'], 'quote': row['text'], 'finding': 'User wants a file list.'}
                         for row in data['fragments'] if row['id'] in ('E2.1', 'E5.1', 'E6.1')]
                return {'part': data['part'], 'part_key': data['part_key'], 'observations': notes}
            self.assertEqual(data['human_text'], humans)
            self.assertEqual(data['human_text'][-1]['text'], 'Withdraw my earlier file-list rule entirely.')
            notes = [note for part in data['observations'] for note in part['observations']]
            self.assertEqual([(note['role'], note['line']) for note in notes],
                             [('user', 2), ('tool-result', 5), ('assistant', 6)])
            return {'accepted': [], 'rejected': [{'reason': 'User withdrew this rule.', 'evidence': ['E4.1']}],
                    'backlog': []}

        plan = cli.read(self.run_review(reviewer)['path'])
        self.assertEqual(plan['accepted'], [])
        self.assertEqual(plan['review']['human_text'], {'count': len(humans), 'sha256': _digest(_encode(humans).encode())})
        self.assertFalse((self.repo / '.claude').exists())

    def test_user_text_that_cannot_fit_final_review_refuses_before_provider_call(self):
        self.packet['events']['E3.1']['role'] = 'user'
        cli.write(self.evidence, self.packet)
        with self.assertRaisesRegex(ValueError, 'complete user text'):
            self.run_review(lambda *args: self.fail('reviewer called before human input preflight'))
        self.assertFalse(self.out.exists())

    def test_deadline_is_shared_and_a_late_response_leaves_no_proposal(self):
        now = [100.0]
        def slow(prompt, model, timeout):
            if self.parts:
                self.assertEqual(timeout, 20)
            answer = self.reply(prompt, model, timeout)
            now[0] += 40
            return answer
        with patch.object(reflect_review.time, 'monotonic', side_effect=lambda: now[0]):
            with self.assertRaisesRegex(ValueError, 'time limit expired'):
                self.run_review(slow)
        self.assertEqual(len(self.parts), 2)
        self.assertFalse(self.out.exists())
