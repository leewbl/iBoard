import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from workbench import prompt_brief


class PromptBriefTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.request = Path(temp.name) / 'request.txt'

    def invoke(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            prompt_brief.main(['--request', str(self.request), *args])
        return output.getvalue()

    def test_reproduction_only_is_bound_to_source_even_after_continue(self):
        original = 'Reproduce the missing draft.\nLook up saved drafts. Expected count is 0.\nShow the CLI output.\nDo not edit or submit a PR.\n'
        self.request.write_text(original)
        update = self.request.with_name('follow-up.txt')
        update.write_text('Continue. The draft was created offline.')
        files = list(self.request.parent.iterdir())
        brief = json.loads(self.invoke('--follow-up', str(update), '--goal', 'Reproduce the missing draft.',
                               '--check', 'saved drafts', 'equals', '0', '--proof', 'CLI output',
                               '--constraint', 'Do not edit or submit a PR.', '--context', 'created offline',
                               '--format', 'json'))
        self.assertEqual(brief['scope'], 'follow-up')
        self.assertEqual(brief['effect'], 'read-only brief')
        self.assertEqual(brief['messages'][0]['text'], original)
        self.assertEqual(brief['constraints'][0]['lines'], ['request:4'])
        self.assertEqual(brief['context'][0]['lines'], ['follow-up-1:1'])
        self.assertEqual(brief['checks'][0]['expect']['lines'], ['request:2'])
        self.assertEqual(brief['open_questions'], {})
        self.assertEqual(list(self.request.parent.iterdir()), files)
        independent = json.loads(self.invoke('--format', 'json'))
        self.assertEqual(independent['scope'], 'new-task')
        self.assertEqual(len(independent['messages']), 1)

    def test_vague_request_exposes_missing_evidence_and_check(self):
        self.request.write_text('Make it better.')
        brief = json.loads(self.invoke('--format', 'json'))
        self.assertEqual(brief['goal'][0]['text'], 'Make it better.')
        self.assertEqual(brief['checks'], [])
        self.assertEqual(set(brief['open_questions']), {'checks', 'constraints', 'proof'})
        self.assertIn('Original wording', self.invoke())
        self.assertIn('Which observable result', self.invoke())

    def test_invented_words_and_invalid_comparisons_are_rejected(self):
        self.request.write_text('Observe the draft count. It should equal zero.\nDo not submit a PR.')
        for args in [('--constraint', 'Submit a PR'), ('--constraint', 'submit a PR.'), ('--check', 'draft count', 'equals', 'one'),
                     ('--check', 'draft count', 'equals', 'draft count'),
                     ('--check', 'draft count', 'unclear', 'zero')]:
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.invoke(*args)

    def test_multiple_updates_keep_order_and_all_citations(self):
        self.request.write_text('保存草稿。')
        first = self.request.with_name('first.txt')
        second = self.request.with_name('second.txt')
        first.write_text('只复现。')
        second.write_text('只复现。\n保留日志。')
        brief = json.loads(self.invoke('--follow-up', str(first), '--follow-up', str(second),
                               '--constraint', '只复现。', '--proof', '保留日志。', '--format', 'json'))
        self.assertEqual(brief['constraints'][0]['lines'], ['follow-up-1:1', 'follow-up-2:1'])
        self.assertEqual(brief['proof'][0]['lines'], ['follow-up-2:2'])
