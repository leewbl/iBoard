import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from workbench import automate_me, cli
from workbench.mode_location import locate


class ModeLocationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.repo = root / 'workspace'
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True)
        self.project = self.repo / '.claude/skills'
        self.personal = root / 'personal-skills'

    def locate(self, **options):
        return locate(self.repo, '@Priya', personal_root=self.personal, **options)

    @staticmethod
    def skill(path, name='priya-mode'):
        f = path / 'SKILL.md'
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f'---\nname: {name}\ndescription: My working conventions.\n---\nOriginal.\n')
        return f

    def test_new_skills_default_to_project_or_explicit_personal_root_without_writes(self):
        self.assertEqual(self.locate()['target'], str(self.project / 'priya-mode/SKILL.md'))
        self.assertEqual(self.locate(scope='personal')['target'], str(self.personal / 'priya-mode/SKILL.md'))
        self.assertFalse(self.project.exists())
        self.assertFalse(self.personal.exists())

    def test_new_mode_uses_claude_direct_path_and_cursor_project_category(self):
        self.skill(self.project / 'priya/notes', 'notes')
        self.assertEqual(self.locate()['target'], str(self.project / 'priya-mode/SKILL.md'))
        cursor = self.repo / '.cursor/skills'
        self.skill(cursor / 'priya/notes', 'notes')
        self.assertEqual(self.locate(host='cursor')['target'], str(cursor / 'priya/priya-mode/SKILL.md'))
        self.skill(cursor / 'priya', 'priya')
        self.assertEqual(self.locate(host='cursor')['target'], str(cursor / 'priya-mode/SKILL.md'))

    def test_default_claude_personal_root_uses_host_configuration_and_explicit_override(self):
        config = self.repo.parent / 'configured-claude'
        installed = self.skill(config / 'skills/priya-mode')
        fake_home = self.repo.parent / 'home'
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(config)}), patch.object(Path, 'home', return_value=fake_home):
            result = locate(self.repo, 'priya', update=True)
            self.assertEqual((result['status'], result['target']), ('update-selected', str(installed)))
            self.assertNotIn('host_discovery_note', result)
            self.assertEqual(self.locate()['personal_root'], str(self.personal))
            self.assertEqual(locate(self.repo, 'priya', host='cursor')['personal_root'],
                             str(fake_home / '.cursor/skills'))

    def test_deep_mode_found_update_requires_explicit_selection_and_collision_is_preserved(self):
        local = self.skill(self.project / 'people/team/priya/priya-mode')
        original = local.read_bytes()
        found = self.locate()
        self.assertEqual((found['status'], found['suggested'], found['target']), ('update-available', str(local), None))
        self.assertIn('Claude Code discovery', found['host_discovery_note'])
        selected = self.locate(update=True)
        self.assertEqual((selected['target'], selected['sha256']), (str(local), cli.digest(local)))
        self.assertEqual(selected['host_discovery_note'], found['candidates'][0]['host_discovery_note'])
        other = self.skill(self.personal / 'categories/priya-mode')
        result = self.locate(update=True)
        self.assertEqual((result['status'], result['target']), ('choose-existing', None))
        self.assertEqual([r['path'] for r in result['candidates']], list(map(str, [local, other])))
        picked = self.locate(select=other)
        self.assertEqual((picked['status'], picked['target']), ('update-selected', str(other)))
        self.assertEqual(local.read_bytes(), original)

    def test_fresh_target_can_use_other_scope_and_never_overwrites(self):
        existing = self.skill(self.project / 'priya-mode')
        self.assertEqual(self.locate(fresh=True)['status'], 'destination-conflict')
        self.assertEqual(self.locate(fresh=True, scope='personal')['target'], str(self.personal / 'priya-mode/SKILL.md'))
        self.assertEqual(self.locate(update=True)['target'], str(existing))
        existing.unlink()
        self.assertEqual(self.locate(update=True)['status'], 'no-existing')

    def test_wrong_host_and_nested_example_are_excluded(self):
        self.skill(self.project / 'guide', 'guide')
        self.skill(self.project / 'guide/examples/priya-mode')
        cur = self.skill(self.repo / '.cursor/skills/team/priya-mode')
        self.assertEqual(self.locate()['candidates'], [])
        self.assertEqual(self.locate(host='cursor', update=True)['target'], str(cur))
        with self.assertRaisesRegex(ValueError, 'discovered'):
            self.locate(select=cur)

    def test_invalid_name_and_redirects_cannot_be_selected_or_overwritten(self):
        path = self.skill(self.project / 'priya-mode', 'wrong-mode')
        self.assertEqual(self.locate(update=True)['status'], 'unusable-existing')
        self.assertEqual(self.locate(fresh=True)['status'], 'destination-conflict')
        path.unlink()
        self.personal.mkdir()
        other = self.skill(self.personal / 'unrelated/elsewhere', 'elsewhere')
        path.symlink_to(other)
        self.assertEqual(self.locate(select=path)['status'], 'unusable-existing')
        self.assertEqual(self.locate(fresh=True)['status'], 'destination-conflict')
        with self.assertRaisesRegex(ValueError, 'handle'):
            locate(self.repo, '../priya', personal_root=self.personal)

    def test_cli_outputs_selected_candidate_and_hash_for_collection(self):
        existing = self.skill(self.repo / '.cursor/skills/owners/priya-mode')
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = automate_me.main(['locate', '--repo', str(self.repo), '--handle', 'priya', '--host', 'cursor',
                                     '--personal-root', str(self.personal), '--select', str(existing)])
        result = json.loads(buffer.getvalue())
        self.assertEqual((code, result['status'], result['sha256']), (0, 'update-selected', cli.digest(existing)))


    def transcript(self):
        path = self.repo / 'selected.jsonl'
        rows = [
            {'type': 'user', 'message': {'role': 'user', 'content': date}, 'sessionId': 'fixture',
             'timestamp': date, 'cwd': str(self.repo)}
            for date in ('2026-01-05T09:00:00Z', '2026-01-12T09:00:00Z', '2026-01-19T09:00:00Z')
        ]
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        return path

    def test_external_mode_uses_its_last_path_commit_and_later_explicit_cutoff(self):
        subprocess.run(['git', 'init', '-q', str(self.personal)], check=True)
        existing = self.skill(self.personal / 'owners/priya-mode')
        cli.git(self.personal, 'add', '.')
        def commit(day):
            date = f'2026-01-{day}T10:00:00+00:00'
            subprocess.run(['git', '-C', str(self.personal), '-c', 'user.name=Test',
                            '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'fixture'], check=True,
                           env=dict(os.environ, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date))
        commit('07')
        (self.personal / 'unrelated').write_text('later change')
        cli.git(self.personal, 'add', 'unrelated')
        commit('18')
        session = self.transcript()
        selected = self.locate(update=True)
        for day, cutoff, expected in (('one', None, ('2026-01-07T10:00:00+00:00', 2)),
                                      ('two', '2026-01-17T09:00:00Z', ('2026-01-17T09:00:00+00:00', 1))):
            kept = automate_me.collect(self.repo, self.repo / day, [session], existing=selected['target'], since=cutoff)
            data = cli.read(kept['path'])
            self.assertEqual((data['since'], len(data['turns'])), expected)
            self.assertEqual(data['existing']['sha256'], cli.digest(existing))

    def test_untracked_skill_in_empty_repository_requires_cutoff_before_session_read(self):
        existing = self.skill(self.project / 'priya-mode')
        session = self.transcript()
        with self.assertRaisesRegex(ValueError, 'provide --since'):
            automate_me.collect(self.repo, self.repo / 'missing', [session], existing=existing)
        receipt = automate_me.collect(self.repo, self.repo / 'ok', [session], existing=existing,
                                      since='2026-01-10T09:00:00Z')
        self.assertEqual(receipt['turns'], 2)

    def test_corrupt_personal_git_metadata_cannot_enable_unbounded_history(self):
        existing = self.skill(self.personal / 'priya-mode')
        (self.personal / '.git').write_text('invalid git pointer')
        output = self.repo / 'evidence'
        with self.assertRaises(cli.WorkbenchError):
            automate_me.collect(self.repo, output, [self.transcript()], existing=existing)
        self.assertFalse(output.exists())

    def test_oversized_and_unreadable_manifest_leave_healthy_candidate_selectable(self):
        bad = self.skill(self.project / 'priya-mode')
        good = self.skill(self.personal / 'priya-mode')
        bad.write_bytes(b'x' * 45001)
        self.assertIn('problem', self.locate()['candidates'][0])
        self.assertEqual(self.locate(select=good)['target'], str(good))
        read = automate_me._read
        def denied(path, limit):
            if path == bad:
                raise PermissionError('unreadable synthetic mode')
            return read(path, limit)
        with patch('workbench.mode_location._read', side_effect=denied):
            result = self.locate(select=good)
            self.assertEqual(result['status'], 'update-selected')
            self.assertIn('unreadable', result['candidates'][0]['problem'])
