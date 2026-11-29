from pathlib import Path
import unittest

import test_correct
from workbench import cli, correct, correct_rules


class RuleTableTests(unittest.TestCase):
    def setUp(self):
        f = self.fixture = test_correct.HistoryCorrectionTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.repo = f.repo
        self.table = self.repo / 'AGENTS.md'
        self.approval = f.freeze()
        proof = correct.run(**self.approval, out=f.root / 'proof', sandbox=f.sandbox)
        self.proof_path = Path(proof['report'])
        self.inputs = dict(**self.approval, report=proof['report'], report_sha256=proof['sha256'], repo=self.repo)

    def test_record_replays_audit_and_preserves_outside_block_and_other_work(self):
        prefix = b'# Team\r\n\r\nUser instructions.\r\n'
        self.table.write_bytes(prefix)
        self.table.chmod(0o640)
        other = self.repo / 'notes.txt'
        other.write_text('draft')
        with self.assertRaisesRegex(ValueError, 'does not contain'):
            correct_rules.record(**self.inputs, check=True)
        row = correct_rules.record(**self.inputs)
        first = self.table.read_bytes()
        self.assertTrue(first.startswith(prefix))
        self.assertNotIn(str(self.repo).encode(), first)
        self.assertIn(b'An authoritative router', first)
        self.assertEqual(first.replace(b'\r\n', b'').count(b'\n'), 0)
        self.assertEqual(self.table.stat().st_mode & 0o777, 0o640)
        self.table.write_bytes(first + b'\r\nAnother owner writes here.')
        before = self.table.stat()
        for options in ({}, {'check': True}):
            result = correct_rules.record(**self.inputs, **options)
            self.assertEqual(result['status'], 'current')
            self.assertEqual(result['row_sha256'], row['row_sha256'])
        self.assertEqual(self.table.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(other.read_text(), 'draft')
        self.assertEqual(correct_rules.replay_inputs(self.repo, 'one-path')['spec'], self.fixture.spec)
        with (self.proof_path.parent / 'run-3.json').open('ab') as f:
            f.write(b' ')
        with self.assertRaisesRegex(ValueError, 'digest changed'):
            correct_rules.record(**self.inputs)

    def test_rejects_stale_target_digest_and_managed_edits(self):
        other = self.fixture.root / 'clone'
        cli.git(self.fixture.root, 'clone', '-q', str(self.repo), str(other))
        with self.assertRaisesRegex(ValueError, 'different target'):
            correct_rules.record(**(self.inputs | {'repo': other}))
        self.assertFalse((other / 'AGENTS.md').exists())
        cli.git(self.repo, 'commit', '--allow-empty', '-qm', 'unrelated')
        with self.assertRaisesRegex(ValueError, 'HEAD differs'):
            correct_rules.record(**self.inputs)
        cli.git(self.repo, 'checkout', '-q', self.fixture.current)
        correct_rules.record(**self.inputs)
        changed = self.table.read_bytes().replace(b'An authoritative router', b'Manual override', 1)
        self.table.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, 'managed correction table was edited'):
            correct_rules.record(**self.inputs)
        self.assertEqual(self.table.read_bytes(), changed)

    def test_revision_update_needs_matching_digest_and_preserves_other_rows(self):
        first = correct_rules.record(**self.inputs)
        old_table = self.table.read_bytes()
        self.fixture.spec['rule']['id'] = 'second'
        self.fixture.spec['rule']['description'] = 'Quote the <table> | `row`.'
        def register(tag, **options):
            manifest = self.fixture.root / (tag+'-manifest.json')
            cli.write(manifest, self.fixture.spec)
            plan = correct.freeze(manifest, self.repo, self.fixture.current, self.fixture.current,
                                  self.fixture.root / (tag+'-plan.json'))
            proof = correct.run(**plan, out=self.fixture.root / (tag+'-proof'), sandbox=self.fixture.sandbox)
            return correct_rules.record(**plan, report=proof['report'], report_sha256=proof['sha256'],
                                        repo=self.repo, **options)
        register('new')
        self.assertIn(b'&lt;table&gt; &#124;', self.table.read_bytes())
        table = self.table.read_bytes()
        self.fixture.spec['rule'].update(id='one-path', description='Current owner.')
        with self.assertRaisesRegex(ValueError, 'digest'):
            register('stale', previous_sha256='0'*64)
        self.assertEqual(self.table.read_bytes(), table)
        register('replace', previous_sha256=first['row_sha256'])
        self.assertEqual(set(correct_rules.check(self.repo)['rules']), {'one-path', 'second'})
        self.assertNotEqual(old_table, self.table.read_bytes())

    def test_retirement_cites_changed_commit_and_survives_fresh_checkout(self):
        row = correct_rules.record(**self.inputs)
        cli.git(self.repo, 'add', 'AGENTS.md')
        cli.git(self.repo, 'commit', '-qm', 'register guard')
        original = self.table.read_bytes()
        unchanged = cli.sha(self.repo, 'HEAD')
        settings = dict(repo=self.repo, rule_id='one-path', previous_sha256=row['row_sha256'],
                        reason='The old route was removed.', evidence_path='routes.txt')
        with self.assertRaisesRegex(ValueError, 'committed change'):
            correct_rules.retire(**settings, revision=unchanged)
        self.assertEqual(self.table.read_bytes(), original)
        (self.repo / 'routes.txt').unlink()
        cli.git(self.repo, 'commit', '-qam', 'remove obsolete path')
        removal = cli.sha(self.repo, 'HEAD')
        with self.assertRaisesRegex(ValueError, 'digest'):
            correct_rules.retire(**(settings | {'previous_sha256': '0'*64}), revision=removal)
        self.assertEqual(correct_rules.retire(**settings, revision=removal)['status'], 'retired')
        self.assertEqual(correct_rules.retire(**settings, revision=removal)['status'], 'current')
        with self.assertRaisesRegex(ValueError, 'active'):
            correct_rules.replay_inputs(self.repo, 'one-path')
        cli.git(self.repo, 'commit', '-qam', 'retain retirement evidence')
        other = self.fixture.root / 'elsewhere'
        cli.git(self.fixture.root, 'clone', '-q', str(self.repo), str(other))
        self.assertFalse(correct_rules.check(other)['rules']['one-path']['active'])

    def test_missing_tracked_instructions_and_symlinks_are_never_overwritten(self):
        outside = self.fixture.root / 'outside'
        outside.write_text('untouched')
        self.table.symlink_to(outside)
        with self.assertRaises(OSError):
            correct_rules.record(**self.inputs)
        self.assertEqual(outside.read_text(), 'untouched')
        self.table.unlink()
        correct_rules.record(**self.inputs)
        cli.git(self.repo, 'add', 'AGENTS.md')
        cli.git(self.repo, 'commit', '-qm', 'publish table')
        current = cli.sha(self.repo, 'HEAD')
        self.table.unlink()
        plan = correct.freeze(self.fixture.root / 'manifest.json', self.repo, current, self.fixture.current,
                              self.fixture.root / 'new-plan.json')
        proof = correct.run(**plan, out=self.fixture.root / 'new-proof', sandbox=self.fixture.sandbox)
        with self.assertRaisesRegex(ValueError, 'removed'):
            correct_rules.record(**plan, report=proof['report'], report_sha256=proof['sha256'], repo=self.repo)
        self.assertFalse(self.table.exists())

    def test_replay_pins_committed_rules_and_rejects_unrelated_revisions(self):
        correct_rules.record(**self.inputs)
        cli.git(self.repo, 'add', 'AGENTS.md')
        cli.git(self.repo, 'commit', '-qm', 'register rule')
        anchor = cli.sha(self.repo, 'HEAD')
        spec = self.fixture.spec
        approved = correct_rules.replay_inputs(self.repo, 'one-path', revision=anchor)
        self.assertEqual(approved['spec'], spec)
        first = spec['cases'][0]['observation'].encode()
        changed = self.table.read_bytes().replace(first, b'altered', 1)
        self.table.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, 'digest'):
            correct_rules.replay_inputs(self.repo, 'one-path')
        self.table.unlink()
        cli.git(self.repo, 'commit', '-qam', 'remove registry')
        self.assertEqual(correct_rules.replay_inputs(self.repo, 'one-path', revision=anchor), approved)
        cli.git(self.repo, 'checkout', '-q', self.fixture.current)
        with self.assertRaisesRegex(ValueError, 'ancestor'):
            correct_rules.replay_inputs(self.repo, 'one-path', revision=anchor)

    def prove(self, tag, driver):
        f = self.fixture
        manifest = f.root / (tag + '-manifest.json')
        cli.write(manifest, f.spec)
        plan = correct.freeze(manifest, self.repo, f.current, driver, f.root / (tag + '-plan.json'))
        proof = correct.run(**plan, out=f.root / (tag + '-proof'), sandbox=f.sandbox)
        self.assertEqual(proof['status'], 'proved', proof)
        return dict(**plan, report=proof['report'], report_sha256=proof['sha256'], repo=self.repo)

    def assert_unpublishable(self, inputs):
        plan = cli.read(inputs['plan'])
        with self.assertRaisesRegex(ValueError, 'ancestor'):
            correct_rules.record(**inputs)
        self.assertFalse(self.table.exists())
        # A registry written by an older producer must fail the same check.
        row = {k: plan[k] for k in ('spec', 'candidate', 'driver_revision', 'driver_sha256')}
        row['report_sha256'] = inputs['report_sha256']
        self.table.write_bytes(correct_rules._block({'one-path': row}))
        with self.assertRaisesRegex(ValueError, 'ancestor'):
            correct_rules.check(self.repo)
        self.table.unlink()

    def test_historical_repairs_must_be_merged_before_registration(self):
        f = self.fixture
        f.sibling_repairs(inherited=False)
        self.assert_unpublishable(self.prove('sibling', f.current))
        cli.git(self.repo, 'merge', '--no-ff', '-m', 'Both histories', 'main')
        f.current = cli.sha(self.repo, 'HEAD')
        correct_rules.record(**self.prove('merged', f.current))
        cli.git(self.repo, 'add', 'AGENTS.md')
        cli.git(self.repo, 'commit', '-qm', 'Publish reachable rule')
        other = f.root / 'single-branch'
        cli.git(f.root, 'clone', '-q', '--single-branch', '-b', 'second-history', self.repo.as_uri(), str(other))
        self.assertEqual(correct_rules.replay_inputs(other, 'one-path')['spec'], f.spec)
        replay = correct.check_guard(other, 'one-path', f.root / 'clone-guard', sandbox=f.sandbox)
        self.assertEqual(replay['status'], 'proved', replay)

    def test_side_branch_driver_stays_exploratory_until_merged(self):
        cli.git(self.repo, 'checkout', '-qb', 'probe-only')
        cli.git(self.repo, 'commit', '--allow-empty', '-qm', 'Select probe version')
        driver = cli.sha(self.repo, 'HEAD')
        cli.git(self.repo, 'checkout', '-q', 'main')
        self.assert_unpublishable(self.prove('probe-only', driver))

    def test_invalid_nested_schema_cannot_be_audited_and_registered(self):
        plan_path = Path(self.approval['plan'])
        plan = cli.read(plan_path)
        for schema in (2, True, 1.0):
            with self.subTest(schema=repr(schema)):
                plan['spec']['schema'] = schema
                cli.write(plan_path, plan)
                digest = cli.digest(plan_path)
                proof = cli.read(self.proof_path)
                proof['plan_sha256'] = digest
                cli.write(self.proof_path, proof)
                with self.assertRaisesRegex(ValueError, 'schema'):
                    correct_rules.record(plan_path, digest, self.proof_path, cli.digest(self.proof_path), self.repo)
                self.assertFalse(self.table.exists())
