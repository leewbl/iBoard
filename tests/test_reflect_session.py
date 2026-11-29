import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from workbench import cli


class ReflectSessionSelectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / 'project'
        self.repo.mkdir()
        cli.git(self.repo, 'init', '-q')
        self.skill = self.root / 'demo' / 'SKILL.md'
        self.skill.parent.mkdir()
        self.skill.write_text('---\nname: demo\ndescription: Describe a demo.\n---\nKeep the result.\n')
        config = self.root / 'claude'
        self.env = {**os.environ, 'CLAUDE_CONFIG_DIR': str(config), 'CLAUDE_CODE_SESSION_ID': 'active'}
        self.project = config / 'projects' / re.sub(r'[^A-Za-z0-9-]', '-', self.repo.as_posix())
        self.project.mkdir(parents=True)
        for name in ['active', 'archived']:
            self.transcript(name, name)
        (self.project / 'unselected.jsonl').write_text('unrelated invalid JSON')

    def transcript(self, name, ident):
        row = dict(type='user', sessionId=ident, cwd=str(self.repo),
                   message={'role': 'user', 'content': 'Learning from ' + name})
        path = self.project / (name + '.jsonl')
        path.write_text(json.dumps(row) + '\n')
        return str(path)

    def capture(self, output, *args):
        return subprocess.run([sys.executable, '-m', 'workbench.reflect', 'collect', '--repo', str(self.repo),
                               '--skill', str(self.skill), '--out', str(self.root / output), *args],
                              capture_output=True, text=True, env=self.env, cwd=Path(__file__).resolve().parents[1])

    def test_uses_only_selected_or_current_session(self):
        for ident, args in [('active', []), ('archived', ['--session-id', 'archived'])]:
            out = ident + '.json'
            result = self.capture(out, *args)
            self.assertEqual(result.returncode, 0, result.stderr)
            evidence = json.loads((self.root / out).read_bytes())
            self.assertEqual(Path(evidence['transcript']['path']).stem, ident)
            self.assertEqual(evidence['events']['E1.1']['text'], 'Learning from ' + ident)

    def test_wrong_identity_or_missing_session_never_falls_back(self):
        self.transcript('active', 'some-other-session')
        for ident in ['active', 'missing']:
            result = self.capture('failed.json', '--session-id', ident)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((self.root / 'failed.json').exists())
        result = self.capture('both.json', '--session-id', 'active', '--session', str(self.project / 'active.jsonl'))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / 'both.json').exists())
