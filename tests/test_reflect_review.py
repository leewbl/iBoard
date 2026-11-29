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

    def oversized_session(self):
        self.packet['events']['E3.1']['role'] = 'user'
        cli.write(self.evidence, self.packet)

    def human_review_reply(self, data):
        if data.get('stage') == 'human-review':
            wrong = 'files' in data['draft']['accepted'][0]['replacement']
            objections = []
            for fragment in data['fragments']:
                if wrong and fragment['event'] == 'E4.1':
                    objections.append({'event': 'E4.1', 'quote': fragment['text'],
                                       'reason': 'The user replaced the earlier file list with a module list.'})
            return {'draft_sha256': data['draft_sha256'], 'part': data['part'], 'part_key': data['part_key'],
                    'verdict': 'object' if objections else 'clear', 'objections': objections}
        if data.get('stage') in ('draft', 'revise'):
            revised = data['stage'] == 'revise'
            return {'accepted': [{'skill': 'release', 'kind': 'guidance', 'line': 6, 'problem': 'Unclear detail.',
                                  'replacement': 'List changed modules.' if revised else 'List all files.',
                                  'evidence': ['E4.1' if revised else 'E2.1']}], 'backlog': [], 'rejected': []}
        # The initial pass deliberately omits the late correction.
        notes = [{'event': 'E2.1', 'quote': 'Always list each file.', 'finding': 'List all files.'}
                 for fragment in data['fragments'] if fragment['id'] == 'E2.1']
        return {'part': data['part'], 'part_key': data['part_key'], 'observations': notes}

    def test_oversized_human_text_rechecks_every_fragment_of_the_revised_draft(self):
        self.oversized_session()
        passes = {}
        def reviewer(prompt, model, timeout):
            data = self.payload(prompt)
            if data.get('stage') == 'human-review':
                self.assertEqual(data['draft_sha256'], _digest(_encode(data['draft']).encode()))
                passes.setdefault(data['draft_sha256'], []).extend(data['fragments'])
            return self.human_review_reply(data)

        plan = cli.read(self.run_review(reviewer)['path'])
        self.assertEqual(plan['accepted'][0]['evidence'], ['E4.1'])
        self.assertEqual(len(passes), 2)
        rounds = plan['review']['human_review']['rounds']
        self.assertEqual([r['draft_sha256'] for r in rounds], list(passes))
        self.assertTrue(all(w['verdict'] == 'clear' for w in rounds[-1]['windows']))
        for raw in passes.values():
            texts = {}
            for row in raw:
                self.assertEqual(row['role'], 'user')
                text = texts.get(row['event'], '')
                self.assertEqual(row['start'], len(text))
                texts[row['event']] = text + row['text']
                self.assertEqual(row['end'], len(texts[row['event']]))
            self.assertEqual(texts, {k: v['text'] for k, v in self.packet['events'].items()})
        self.assertFalse((self.repo / '.claude').exists())

    def test_foreign_or_missing_human_review_cannot_release_proposal(self):
        self.oversized_session()
        for fault in ('wrong draft', 'borrowed quote', 'overlong quote', 'unresolved', 'missing window'):
            with self.subTest(fault=fault):
                triggered = []
                def reviewer(prompt, model, timeout):
                    data = self.payload(prompt)
                    result = self.human_review_reply(data)
                    if data.get('stage') == 'human-review':
                        if fault == 'wrong draft':
                            triggered.append(fault)
                            result['draft_sha256'] = '0' * 64
                        if fault == 'borrowed quote' and data['part'] == 1:
                            triggered.append(fault)
                            result.update(verdict='object', objections=[{'event': 'E4.1',
                                          'quote': 'Correction: list changed modules only.', 'reason': 'Case.'}])
                        if fault == 'overlong quote':
                            row = next((r for r in data['fragments'] if len(r['text']) > 320), None)
                            if row:
                                triggered.append(fault)
                                self.assertIn('320 characters', prompt)
                                result.update(verdict='object', objections=[{'event': row['event'],
                                              'quote': row['text'][:321], 'reason': 'Invalid excerpt.'}])
                        if fault == 'missing window' and data['part'] == 2:
                            triggered.append(fault)
                            raise ValueError('provider stopped')
                        if fault == 'unresolved' and any(f['event'] == 'E4.1' for f in data['fragments']):
                            triggered.append(data['draft_sha256'])
                            result.update(verdict='object', objections=[{'event': 'E4.1',
                                          'quote': 'Correction: list changed modules only.', 'reason': 'Still open.'}])
                    return result
                with self.assertRaises(ValueError):
                    self.run_review(reviewer)
                self.assertEqual(len(set(triggered)), 2 if fault == 'unresolved' else 1)
                self.assertFalse(self.out.exists())
                self.assertFalse((self.repo / '.claude').exists())

    def test_identical_draft_cannot_get_a_second_vote_on_the_same_objection(self):
        self.oversized_session()
        drafts = []
        restarts = []
        def reviewer(prompt, model, timeout):
            data = self.payload(prompt)
            if data.get('stage') == 'draft':
                drafts.append(self.human_review_reply(data))
                return drafts[0]
            if data.get('stage') == 'revise':
                restarts.append(data['draft_sha256'])
                return drafts[0]
            if data.get('stage') == 'human-review' and restarts:
                self.fail('unchanged draft resubmitted after an objection')
            return self.human_review_reply(data)
        diagnostic = self.root / 'blocked.json'
        with self.assertRaisesRegex(ValueError, 'unchanged'):
            reflect.propose(self.evidence, cli.digest(self.evidence), self.out, model='gpt-fixture',
                            timeout=self.limit, reviewer=reviewer, blocked_report=diagnostic)
        blocked = cli.read(diagnostic)
        self.assertEqual(blocked['kind'], 'reflection-blocked')
        self.assertEqual(blocked['input']['sha256'], cli.digest(self.evidence))
        self.assertEqual(blocked['rounds'][0]['windows'][-1]['objections'][0]['event'], 'E4.1')
        self.assertEqual(blocked['rounds'][0]['draft_sha256'], blocked['rounds'][1]['draft_sha256'])
        self.assertFalse(blocked['rounds'][1]['windows'])
        with self.assertRaisesRegex(ValueError, 'reflection record'):
            reflect.apply(diagnostic, cli.digest(diagnostic), ['R1'], self.root / 'apply.json')
        self.assertEqual(len(restarts), 1)
        self.assertFalse(self.out.exists())

    def test_review_artifacts_cannot_be_saved_in_selected_skills(self):
        dst = self.repo / '.claude/skills/release'
        for path in (self.skill.parent / 'review.json', dst / 'review.json'):
            with self.subTest(path=path):
                for target, blocked in [(path, None), (self.out, path)]:
                    with self.assertRaisesRegex(ValueError, 'skill folders'):
                        reflect.propose(self.evidence, cli.digest(self.evidence), target, model='fixture',
                                        reviewer=lambda *a: self.fail('review admitted'), blocked_report=blocked)
                    self.assertFalse(path.exists())
        self.assertFalse(dst.exists())

    def test_deadline_covers_validation_of_the_revised_draft(self):
        self.oversized_session()
        clock = [0.0]
        revisions = []
        def reviewer(prompt, model, timeout):
            data = self.payload(prompt)
            if data.get('stage') == 'revise':
                revisions.append(data['draft_sha256'])
                clock[0] = self.limit - 1
            elif revisions and data.get('stage') == 'human-review':
                self.assertEqual(timeout, 1)
                clock[0] += 2
            return self.human_review_reply(data)
        with patch.object(reflect_review.time, 'monotonic', side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(ValueError, 'time limit expired'):
                self.run_review(reviewer)
        self.assertEqual(len(revisions), 1)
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
