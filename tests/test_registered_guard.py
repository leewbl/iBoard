import shutil
import tempfile
import unittest
from pathlib import Path

import test_correct
from workbench import cli, correct, correct_rules


class RegisteredGuardReplayTests(unittest.TestCase):
    def test_another_checkout_detects_recurrence_without_original_evidence_directory(self):
        fixture = test_correct.HistoryCorrectionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        plan = fixture.freeze()
        proof = correct.run(**plan, out=fixture.root / 'proof', sandbox=fixture.sandbox)
        self.assertEqual(proof['status'], 'proved')
        correct_rules.record(repo=fixture.repo, **plan, report=proof['report'], report_sha256=proof['sha256'])
        cli.git(fixture.repo, 'add', 'AGENTS.md')
        cli.git(fixture.repo, 'commit', '-qm', 'Publish the guard in the project instructions')

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            clone = root / 'checkout'
            cli.git(fixture.repo, 'clone', '--no-local', '--quiet', str(fixture.repo), str(clone))
            cli.git(clone, 'config', 'user.name', 'Fixture')
            cli.git(clone, 'config', 'user.email', 'fixture@example.invalid')
            shutil.rmtree(fixture.root)
            self.assertNotIn(str(fixture.root), (clone / 'AGENTS.md').read_text())

            accepted = correct.check_guard(clone, 'one-path', root / 'accepted', sandbox=fixture.sandbox)
            self.assertEqual(accepted['status'], 'proved')
            self.assertEqual(accepted['candidate'], cli.sha(clone, 'HEAD'))
            self.assertEqual(accepted['audit']['runs'], 6)

            rules_revision = accepted['candidate']
            # The candidate drops the instruction as well as regressing the implementation.
            (clone / 'AGENTS.md').unlink()
            (clone / 'routes.txt').write_text('missed-left')
            cli.git(clone, 'commit', '-qam', 'Fixture reintroduces the obsolete left route')
            rejected = correct.check_guard(clone, 'one-path', root / 'rejected',
                                           rules_revision=rules_revision, sandbox=fixture.sandbox)
            self.assertEqual(rejected['status'], 'blocked')
            self.assertEqual(rejected['rules_revision'], rules_revision)
            self.assertNotIn('audit', rejected)
            state = cli.read(Path(rejected['report']))
            failure = state['runs'][-1]
            self.assertEqual(failure['role'], 'current')
            raw = cli.read(Path(rejected['report']).parent / failure['file'])
            self.assertEqual(raw['execution']['stdout'], 'GUARD_MISSED left\n')
            self.assertEqual(raw['commit'], cli.sha(clone, 'HEAD'))
