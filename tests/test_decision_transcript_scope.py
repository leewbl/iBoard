import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from workbench import cli, decision_review, decisions


class DecisionTranscriptScopeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.task = self.root / 'task.json'
        cli.write(self.task, {'id': 'case', 'schema': cli.SCHEMA, 'repo': str(self.root)})
        proof = self.root / 'observation.txt'
        proof.write_text('observed')
        self.run = decisions.begin(self.task)
        decisions.record(self.task, self.run, 'plan', 'Plan one change', 'requested',
                         decisions.artifact(self.task, proof), 'plan complete')
        self.native = self.stage(self.run, 'selected run')
        self.other = self.stage(decisions.begin(self.task), 'OTHER RUN PRIVATE CONTENT')

    def stage(self, run, text):
        decisions.retain_stage(self.task, run, 'plan', cli.now(),
                               {'provider': 'zhipu', 'stdout': text, 'trace_truncated': True})
        return next(decisions.transcript_dir(self.task, run).glob('*.json'))

    def blocked(self, path, vendor='zhipu'):
        with self.assertRaises(decisions.DecisionError):
            decision_review.review(self.task, self.run, 'fixture', transcript=path, work_provider=vendor,
                                   reviewer=lambda *args: self.fail('reviewer saw rejected transcript'))

    def test_foreign_path_alias_and_plain_file_in_foreign_run_fail_before_review(self):
        imported = self.other.parent / 'mail.txt'
        imported.write_text('foreign plain import')
        alias = self.root / 'alias'
        alias.symlink_to(self.other.parent, target_is_directory=True)
        for path in (self.other, imported, alias / self.other.name, alias / imported.name,
                     self.native.parent / '..' / self.other.parent.name / imported.name):
            with self.subTest(path=path):
                self.blocked(path)

    def test_copied_or_mislabeled_receipts_and_wrong_claimed_provider_fail(self):
        copy = self.root / 'my-session.log'
        copy.write_bytes(self.other.read_bytes())
        self.blocked(copy)
        copy.write_bytes(self.native.read_bytes())
        self.blocked(copy, 'google')
        self.blocked(self.native, 'anthropic')
        native = json.loads(self.native.read_bytes())
        native['run'] = self.other.parent.name
        self.native.write_text(json.dumps(native))
        self.blocked(self.native)

    def test_imported_array_nested_or_jsonl_cannot_hide_a_foreign_stage(self):
        imported = self.root / 'export.txt'
        native, foreign = (json.loads(path.read_bytes()) for path in (self.native, self.other))
        for payload in (json.dumps([native, foreign]), json.dumps({'transcript': [foreign]}),
                        '\n'.join(map(json.dumps, [native, foreign]))):
            imported.write_text(payload)
            self.blocked(imported)
        imported.write_bytes(self.native.read_bytes())
        receipts, vendor, basis = decision_review._transcript(self.task, self.run, imported, 'zhipu')
        self.assertEqual((vendor, basis, receipts['T1']['output']), ('zhipu', 'declared', 'selected run'))

    def test_recognized_native_provider_and_explicit_plain_import(self):
        receipts, vendor, basis = decision_review._transcript(self.task, self.run, self.native, None)
        self.assertEqual((vendor, basis), ('zhipu', 'recorded'))
        self.assertEqual(receipts['T1']['output'], 'selected run')
        self.assertTrue(receipts['T1']['trace_truncated'])
        text = self.root / 'selected.txt'
        text.write_text('User selected from the older run.')
        imported, vendor, basis = decision_review._transcript(self.task, self.run, text, 'google')
        self.assertEqual((vendor, basis, imported['T1']['text']), ('google', 'declared', text.read_text()))
        self.blocked(text, None)
