import json
import os
from pathlib import Path
import tempfile
import unittest

from workbench import automate_me, cli


FIRST = 'd35884ad-67f2-4fc3-b2eb-660a21f7cc7a'
SECOND = 'ae8e45fa-4712-4ad8-9512-d917d92f8a24'
DATE = '2026-11-16T09:00:00Z'


class CursorModeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root/'project'/'name'
        self.repo.mkdir(parents=True)
        cli.git(self.repo, 'init', '-q')
        self.out = self.root/'input.json'

    def path(self, ident=FIRST, repo=None):
        slug = (repo or self.repo).as_posix().lstrip('/').replace('/', '-')
        return self.root/'.cursor'/'projects'/slug/'agent-transcripts'/ident/(ident+'.jsonl')

    def write(self, path, rows):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        return path

    @staticmethod
    def user(text, **extra):
        return {'role': 'user', 'message': {'content': [{'type': 'text', 'text': text}]}, **extra}

    def collect(self, *paths, **kwargs):
        return automate_me.collect(self.repo, self.out, cursor_sessions=list(paths), **kwargs)

    def test_explicit_canonical_full_query_and_reminders(self):
        long_text = 'ordinary prose ' * 201 + 'Record the exact tested revision.'
        url = self.write(self.path(), [
            self.user('<user_info>Ambient settings</user_info>\n<user_query>\n' + long_text +
                      '<system-reminder>PRIVATE HOST NOTICE</system-reminder>\n</user_query>', timestamp=DATE),
            {'role': 'assistant', 'message': {'role': 'assistant', 'content': 'Suggestion from assistant.'}},
            {'role': 'user', 'message': {'content': [{'type': 'tool_result','content':'tool-provided text'},
                                                    {'type': 'text','text':'tool wrapper'}]}},
            self.user('Sidechain example', isSidechain=True),
            self.user('Host notice', isMeta=True),
            self.user('<system_reminder>Skip this embedded Cursor instruction.</system_reminder>\nKeep the result.', timestamp=DATE)])
        result = self.collect(url)
        self.assertEqual(result['weeks'], ['2026-W47'])
        data = cli.read(self.out)
        self.assertEqual([row['text'] for row in data['turns'].values()], [long_text, 'Keep the result.'])
        self.assertEqual([row['line'] for row in data['turns'].values()], [1, 6])
        self.assertEqual(data['sources'][0]['host'], 'cursor')
        self.assertEqual(data['sources'][0]['sha256'], cli.digest(url))
        self.assertEqual(data['sources'][0]['undated_turns'], 0)

    def test_wrapped_user_query_preserves_its_own_xml_and_excludes_host_context(self):
        text = 'Use this setting when formatting notes:\n<rules>keep reviewer names</rules>'
        path = self.write(self.path(), [self.user('<user_info>Ambient</user_info>\n<user_query>' + text +
                                                  '</user_query>\n<git_status>Ambient</git_status>')])
        self.collect(path)
        self.assertEqual(cli.read(self.out)['turns']['U1']['text'], text)

    def test_malformed_host_context_cannot_become_user_preferences(self):
        log = self.write(self.path(), [self.user('<user_info>ambient data\n<user_query>Real input.</user_query>')])
        with self.assertRaisesRegex(ValueError, 'context has ambiguous boundaries'):
            self.collect(log)
        self.assertFalse(self.out.exists())

    def test_canonical_scope_and_session_collisions_stop_before_output(self):
        for path, row, reason in (
            (self.path(repo=self.root), self.user('Other project.'), 'canonical Cursor'),
            (self.path(), self.user('Foreign cwd.', cwd=str(self.root)), 'different workspace'),
            (self.path(), self.user('Different ID.', sessionId=SECOND), 'filename'),
            (self.root/'export.jsonl', self.user('Unscoped export.'), 'canonical Cursor')):
            with self.subTest(reason=reason):
                self.write(path, [row])
                with self.assertRaisesRegex(ValueError, reason):
                    self.collect(path)
                self.assertFalse(self.out.exists())
        path = self.write(self.path(), [self.user('Check evidence.', timestamp=DATE)])
        claude = self.write(self.root/'claude.jsonl', [
            {'type':'user', 'cwd':str(self.repo), 'sessionId':FIRST.upper(), 'timestamp':DATE,
             'message':{'role':'user', 'content':'Check evidence.'}}])
        with self.assertRaisesRegex(ValueError, 'once'):
            self.collect(path, sessions=[claude])
        (self.root/'project-name').mkdir()
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            self.collect(path)

    def test_undated_turn_stays_visible_and_cannot_be_filtered_by_cutoff(self):
        path = self.write(self.path(), [self.user('Undated but important.'), self.user('Dated.', timestamp=DATE)])
        os.utime(path, (1, 1))
        with self.assertRaisesRegex(ValueError, 'cutoff'):
            self.collect(path, since='2026-11-01T00:00:00Z')
        result = self.collect(path)
        self.assertEqual(result['weeks'], ['2026-W47'])
        data = cli.read(self.out)
        self.assertEqual(data['turns']['U2'], {'session':FIRST, 'line':1, 'at':None, 'week':None,
                                               'text':'Undated but important.'})
        self.assertEqual(data['sources'][0]['undated_turns'], 1)

    def test_session_slice_preserves_conflicting_undated_evidence_and_week_slice_refuses(self):
        rule = 'Always record the reviewer name.'
        withdraw = 'I withdraw the reviewer name preference.'
        a = self.write(self.path(), [self.user(rule)])
        b = self.write(self.path(SECOND), [self.user(rule), self.user(withdraw)])
        os.utime(a, (1, 1))
        os.utime(b, (2_000_000_000, 2_000_000_000))
        capture = self.collect(a,b)
        self.assertEqual(capture['weeks'], [])
        with self.assertRaisesRegex(ValueError, '--slice-by session'):
            automate_me.mine(self.out, capture['sha256'], self.root/'weekly.json',
                             model='fixture', reviewer=lambda *a: self.fail('weekly reviewer should not run'))

        def reviewer(prompt, model, timeout):
            payload = json.loads(prompt.rsplit('\n', 1)[1])
            if 'user_turns' not in payload:
                ident = next(k for k, v in payload.items() if v == rule)
                return {'signals':[{'area':'delivery','statement':rule,'direction':'supports','evidence':[ident]}]}
            self.assertTrue(all(row['week'] is None for row in payload['user_turns']))
            if 'patterns' not in payload:
                return {'patterns':[{'area':'delivery','rule':rule,'signals':list(payload['signals'])}]}
            return {'assessments':[{'id':'P1','verdict':'withhold','reason':'The rule was withdrawn in the session.',
                                    'quotes':[{'id':'U3','quote':withdraw}]}]}
        mined = automate_me.mine(self.out, capture['sha256'], self.root/'result.json',
                                  model='fixture', slice_by='session', reviewer=reviewer)
        self.assertEqual(mined['patterns'], 0)
        self.assertEqual(cli.read(Path(mined['path']))['assessments'][0]['quotes'][0]['quote'], withdraw)
