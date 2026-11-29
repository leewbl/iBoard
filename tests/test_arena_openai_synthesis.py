import json
from pathlib import Path
import tempfile
import unittest

from workbench import arena, cli


class OpenAISynthesisTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        repo = root / 'repo'
        repo.mkdir()
        cli.git(repo, 'init', '-q')
        cli.git(repo, 'config', 'user.name', 'Fixture')
        cli.git(repo, 'config', 'user.email', 'fixture@example.invalid')
        (repo / 'app.txt').write_text('original\n')
        (repo / 'fixed.txt').write_text('fixed\n')
        cli.git(repo, 'add', '.')
        cli.git(repo, 'commit', '-qm', 'original')
        config = {'repo': str(repo), 'seconds': 60, 'files': ['app.txt'], 'model_profile': {'sha256': 'c'*64}}
        out = root / 'arena'
        out.mkdir()
        self.answers = []
        self.prompts = []
        def judge(prompt, model, timeout, *, effort):
            self.prompts.append(prompt)
            return self.answers.pop(0)
        self.arena = arena.Arena(config, out, None, judge, None, None)
        (repo / 'app.txt').write_text('selected\n')
        cli.git(repo, 'commit', '-qam', 'chosen candidate')
        self.selected = cli.sha(repo, 'HEAD')
        self.work = self.arena.workspace('synthesis', self.selected)
        self.route = {'provider': 'openai', 'model': 'gpt-fixture', 'effort': 'high'}

    @staticmethod
    def decision(patch, *, graft=False):
        return {'status': 'ready', 'patch': patch,
                'grafts': [{'from': 'A2', 'what': 'Retain the additional example.'}] if graft else [],
                'rejected': [] if graft else [{'from': 'A2', 'why': 'Same behavior without further benefit.'}]}

    def test_unchanged_selected_candidate_preserves_model_rejection(self):
        answer = self.decision('')
        self.answers.append(answer)
        decision = self.arena.edit(self.work, 'Synthesize.', self.route)
        self.assertEqual(decision['rejected'], answer['rejected'])
        self.assertEqual(decision['grafts'], [])
        self.assertEqual(self.arena.snapshot(self.work, self.selected, self.arena.base)[0], self.selected)
        receipt = json.loads((self.work.parent / 'patch-attempt-1.json').read_bytes())
        self.assertEqual(receipt['answer'], answer)

    def test_retry_diff_against_selected_commit_retains_successful_graft(self):
        invalid = self.decision('not a diff', graft=True)
        valid = self.decision('--- a/app.txt\n+++ b/app.txt\n@@ -1 +1,2 @@\n selected\n+example', graft=True)
        self.answers.extend([invalid, valid])
        decision = self.arena.edit(self.work, 'Synthesize.', self.route)
        self.assertEqual(decision['grafts'], valid['grafts'])
        self.assertEqual(decision['rejected'], [])
        self.assertEqual((self.work / 'app.txt').read_text(), 'selected\nexample\n')
        self.assertTrue(json.loads((self.work.parent / 'patch-attempt-1.json').read_bytes())['git_apply_error'])
        head, patch = self.arena.snapshot(self.work, self.selected, self.arena.base)
        self.assertNotEqual(head, self.selected)
        self.assertIn('+example', patch)

    def test_cross_scope_synthesis_cannot_pass_snapshot(self):
        self.answers.append(self.decision('--- a/fixed.txt\n+++ b/fixed.txt\n@@ -1 +1 @@\n-fixed\n+changed', graft=True))
        with self.assertRaisesRegex(arena.ArenaError, 'scope'):
            self.arena.edit(self.work, 'Synthesize.', self.route)
            self.arena.snapshot(self.work, self.selected, self.arena.base)

    def test_empty_patch_cannot_claim_to_have_grafted_changes(self):
        self.answers.append(self.decision('', graft=True))
        with self.assertRaises(arena.ArenaError):
            self.arena.edit(self.work, 'Synthesize.', self.route)
        self.assertEqual(cli.sha(self.work, 'HEAD'), self.selected)

    def test_model_block_or_missing_alternative_notes_cannot_edit_the_selected_candidate(self):
        valid = self.decision('--- a/app.txt\n+++ b/app.txt\n@@ -1 +1 @@\n-selected\n+changed', graft=True)
        for answer in ({**valid, 'status': 'blocked'}, {k: v for k, v in valid.items() if k != 'rejected'}):
            with self.subTest(answer=answer):
                self.answers.append(answer)
                with self.assertRaisesRegex(arena.ArenaError, 'ready decision'):
                    self.arena.edit(self.work, 'Synthesize.', self.route)
                self.assertEqual((self.work / 'app.txt').read_text(), 'selected\n')

    def test_ordinary_openai_candidate_still_requires_a_patch(self):
        work = self.arena.workspace('A1', self.arena.base)
        self.answers.append({'patch': '', 'rationale': 'Nothing to do.'})
        with self.assertRaises(arena.ArenaError):
            self.arena.edit(work, 'Implement.', self.route)
