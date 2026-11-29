import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from workbench import automate_me as mode, cli


class PreferenceReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        cli.git(self.root, 'init', '-q')
        self.rule = 'Attach the raw log.'
        self.objection = 'Going forward, omit raw logs from handoffs.'
        sessions = []
        for week, text in enumerate([self.rule, self.rule, 'x' * 2500 + ' ' + self.objection], 1):
            path = self.root / f'selected-{week}.jsonl'
            message = [{'type':'text', 'text':'<task-notification>Internal content</task-notification>'},
                       {'type':'text', 'text':text}, {'type':'image'}]
            row = {'type':'user', 'sessionId':f'private-id-{week}', 'cwd':str(self.root),
                   'timestamp':f'2026-11-{week*7:02d}T12:00:00Z', 'message':{'role':'user', 'content':message}}
            path.write_text(json.dumps(row) + '\n')
            sessions.append(path)
        self.receipt = mode.collect(self.root, self.root/'evidence.json', sessions)

    def reviewer(self, prompt, model, timeout):
        data = json.loads(prompt.rsplit('\n', 1)[-1])
        self.assertNotIn('Internal content', prompt)
        self.assertNotIn('private-id-', prompt)
        if 'week of user messages' in prompt:
            key, = data
            if key == 'U3':
                return {'signals': []}
            return {'signals':[{'area':'delivery','statement':self.rule,'direction':'supports','evidence':[key]}]}
        self.assertIn(self.objection, data['user_turns'][-1]['text'])
        self.assertEqual([t['id'] for t in data['user_turns']], ['U1','U2','U3'])
        if 'signals' in data:
            return {'patterns':[{'area':'delivery', 'rule':self.rule, 'signals':['S1','S2']}]}
        return {'assessments':[{'id':'P1','verdict':'withhold','reason':'The user withdrew this rule.',
                                'quotes':[{'id':'U3','quote':self.objection}]}]}

    def mine(self, judge):
        return mode.mine(self.receipt['path'], self.receipt['sha256'], self.root/'proposal.json',
                         model='gpt-fixture', reviewer=judge)

    def test_uncited_long_withdrawal_blocks_selection_but_allows_a_direct_choice(self):
        result = self.mine(self.reviewer)
        self.assertEqual(result['patterns'], 0)
        report = cli.read(result['path'])
        self.assertEqual(report['assessments'][0]['quotes'][0]['quote'], self.objection)
        approval = self.root/'approval.json'
        choices = {'mode':'river-mode','direct':[], 'remove':[], 'selected':['P1']}
        approval.write_text(json.dumps(choices))
        with self.assertRaisesRegex(ValueError, 'P1 was withheld'):
            mode.draft(result['path'], result['sha256'], approval, self.root/'draft')
        choices.update(selected=[], direct=[{'area':'response','rule':'Start with the result.'}],
                       allow_model_invocation=True)
        approval.write_text(json.dumps(choices))
        skill = Path(mode.draft(result['path'], result['sha256'], approval, self.root/'draft')['path']).read_text()
        self.assertIn('disable-model-invocation: false', skill)
        self.assertNotIn(self.rule, skill)
        self.assertIn('Start with the result.', skill)

    def test_discovery_lists_only_the_selected_project_without_parsing_messages(self):
        import re
        home = self.root / 'fixture-home'
        store = home / '.claude/projects'
        folder = store / re.sub(r'[^A-Za-z0-9-]', '-', self.root.as_posix())
        folder.mkdir(parents=True)
        selected = folder/'wanted.jsonl'
        selected.write_text('Not JSON. File discovery does not parse messages.')
        (folder/'current.jsonl').touch()
        other = store/'different-project'
        other.mkdir()
        (other/'private.jsonl').touch()
        result = mode.sources(self.root, host='claude', current_session='current', home=home)
        self.assertEqual(result['paths'], [str(selected)])
        self.assertEqual(result['paths_scanned'], 2)
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR':str(home/'.claude')}):
            self.assertEqual(mode.sources(self.root, current_session='current')['paths'], [str(selected)])

    def test_invented_quote_and_single_week_support_cannot_validate_a_proposal(self):
        for key, second, error in [('U2','Not from the transcript.','match the cited'), ('U1',self.rule,'two weeks')]:
            with self.subTest(key=key):
                def judge(prompt, model, timeout):
                    reply = self.reviewer(prompt, model, timeout)
                    if 'assessments' in reply:
                        reply['assessments'][0].update(verdict='retain', quotes=[
                            {'id':'U1','quote':self.rule}, {'id':key,'quote':second}])
                    return reply
                with self.assertRaisesRegex(ValueError, error):
                    self.mine(judge)
                self.assertFalse((self.root/'proposal.json').exists())

    def test_legacy_omissions_require_recollection(self):
        old = cli.read(self.receipt['path'])
        old.pop('collection_version')
        old['sources'][0]['omitted_long_turns'] = 1
        path = self.root/'old.json'
        cli.write(path, old)
        with self.assertRaisesRegex(ValueError, 'recollect'):
            mode.mine(path, cli.digest(path), self.root/'proposal.json', model='gpt-fixture',
                      reviewer=lambda *_: self.fail('incomplete old snapshot reached the model'))
