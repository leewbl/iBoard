import hashlib
from pathlib import Path
import tempfile
import unittest

from workbench import cli, correct


class HistoryCorrectionTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.repo = self.root / 'repository'
        self.repo.mkdir()
        cli.git(self.repo, 'init', '-q', '-b', 'main')
        for key, value in (('user.name', 'Fixture'), ('user.email', 'fixture@example.invalid'),
                           ('commit.gpgsign', 'false')):
            cli.git(self.repo, 'config', key, value)
        (self.repo / 'probe.py').write_text('print("private check")\n')
        self.spec = {'schema': 1, 'rule': {'id': 'one-path', 'level': 'architecture',
                     'description': 'Keep a single route.', 'mechanism': 'An authoritative router.', 'higher_levels': {}},
                     'scope': ['routes.txt'], 'cases': [],
                     'driver': {'engine': 'python3', 'path': 'probe.py'},
                     'image': 'sha256:' + 'a' * 64, 'seconds': 30}
        for case in ('left', 'right'):
            bad = self.commit(f'missed-{case}')
            fix = self.commit(f'guarded-{case}')
            self.spec['cases'].append({'id': case, 'bad': bad, 'fix': fix, 'paths': ['routes.txt'],
                                       'observation': f'Accepted an obsolete {case} route.'})
        self.current = self.commit('all-guarded')
        self.calls = []
        self.bad_values = {}
        self.misses = lambda folder, case: (folder / 'routes.txt').read_text() == self.bad_values.get(case, f'missed-{case}')

    def commit(self, body):
        (self.repo / 'routes.txt').write_text(body)
        cli.git(self.repo, 'add', '.')
        cli.git(self.repo, 'commit', '-qm', body)
        return cli.sha(self.repo, 'HEAD')

    def freeze(self):
        path = self.root / 'manifest.json'
        cli.write(path, self.spec)
        return correct.freeze(path, self.repo, self.current, self.current, self.root / 'plan.json')

    def sandbox(self, folder, image, command, seconds, **options):
        folder = Path(folder).resolve()
        self.assertEqual((folder / correct.PROBE).read_text(), 'print("private check")\n')
        self.assertFalse((folder / '.git').exists())
        self.calls.append(folder)
        case = command[-1]
        missed = self.misses(folder, case)
        code = 7 if missed else 0
        marker = f'GUARD_{"MISSED" if missed else "HOLDS"} {case}\n'
        return {'image': image, 'workspace': str(folder), 'source_root': '/workspace', 'command': command,
                'memory_mb': options['memory_mb'], 'workspace_read_only': options['workspace_read_only'],
                'container_created': True, 'cleanup_confirmed': True, 'create_exit_code': 0,
                'timed_out': False, 'stdout_truncated': False, 'stderr_truncated': False,
                'create_stdout': hashlib.sha256(str(folder).encode()).hexdigest(), 'exit_code': code,
                'stdout': marker, 'stderr': '', 'stdout_sha256': hashlib.sha256(marker.encode()).hexdigest(),
                'stderr_sha256': hashlib.sha256(b'').hexdigest(), 'runtime_diagnostics': {
                    'state': {'status': 'exited', 'exit_code': code, 'oom_killed': False}}}

    def test_replays_distinct_past_misses_and_fixed_controls_and_rejects_tampering(self):
        approved = self.freeze()
        result = correct.run(**approved, out=self.root / 'proof', sandbox=self.sandbox)
        self.assertEqual(result['status'], 'proved', result)
        self.assertEqual([x['observation']['exit_code'] for x in result['runs']], [7, 0, 0, 7, 0, 0])
        self.assertEqual(len(set(self.calls)), 6)
        self.assertTrue(all(not workspace.exists() for workspace in self.calls))
        proof = correct.audit(**approved, report=result['report'], report_sha256=result['sha256'])
        self.assertEqual(proof['cases'], ['left', 'right'])
        record = Path(result['report']).parent / 'run-2.json'
        record.write_bytes(record.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'digest changed'):
            correct.audit(**approved, report=result['report'], report_sha256=result['sha256'])

    def test_receipt_without_expected_observation_remains_blocked(self):
        def unavailable(*args, **kwargs):
            return {**self.sandbox(*args, **kwargs), 'cleanup_confirmed': False}

        result = correct.run(**self.freeze(), out=self.root / 'proof', sandbox=unavailable)
        self.assertEqual(result['status'], 'blocked')
        self.assertNotIn('observation', result['runs'][0])
        with self.assertRaisesRegex(ValueError, 'complete correction'):
            correct.audit(self.root / 'plan.json', result['plan_sha256'], result['report'], result['sha256'])

    def same_guard_cases(self, first, second):
        self.spec['cases'] = [
            {'id': name, 'bad': bad, 'fix': fix, 'paths': ['routes.txt'], 'observation': 'The obsolete route still works.'}
            for name, (bad, fix) in zip(('first', 'second'), (first, second))]
        self.bad_values = {'first': 'broken', 'second': 'broken'}

    def sibling_repairs(self, *, inherited):
        fork = self.commit('broken' if inherited else 'healthy')
        if inherited:
            first_bad = fork
        else:
            first_bad = self.commit('broken')
        first_fix = self.commit('fixed')
        cli.git(self.repo, 'checkout', '-qb', 'second-history', fork)
        (self.repo / 'unrelated.txt').write_text('sibling only')
        cli.git(self.repo, 'add', 'unrelated.txt')
        cli.git(self.repo, 'commit', '-qm', 'independent branch metadata')
        second_bad = cli.sha(self.repo, 'HEAD') if inherited else self.commit('broken')
        cli.git(self.repo, 'cherry-pick', first_fix)
        second_fix = cli.sha(self.repo, 'HEAD')
        self.assertNotEqual(first_fix, second_fix)
        self.current = second_fix
        self.same_guard_cases((first_bad, first_fix), (second_bad, second_fix))
        return fork

    def test_cherry_pick_from_one_inherited_mistake_is_not_recurrence(self):
        self.sibling_repairs(inherited=True)
        result = correct.run(**self.freeze(), out=self.root / 'proof', sandbox=self.sandbox)
        self.assertEqual(result['status'], 'blocked')
        self.assertTrue(any(row['role'] == 'fork-control' for row in result['runs']))
        raw = cli.read(Path(result['report']).parent / result['runs'][-1]['file'])
        self.assertEqual((result['runs'][-1]['role'], raw['execution']['exit_code']), ('peer-control', 0))
        self.assertIn('sibling repair also resolved', result['error'])

    def test_separate_branch_introductions_with_same_patch_can_count(self):
        fork = self.sibling_repairs(inherited=False)
        plan = self.freeze()
        result = correct.run(**plan, out=self.root / 'proof', sandbox=self.sandbox)
        self.assertEqual(result['status'], 'proved', result)
        controls = [cli.read(Path(result['report']).parent / row['file'])
                    for row in result['runs'] if row['role'] == 'fork-control']
        self.assertEqual([(row['case'], row['commit']) for row in controls], [('first', fork), ('second', fork)])
        proof = correct.audit(**plan, report=result['report'], report_sha256=result['sha256'])
        self.assertEqual(proof['runs'], 8)

    def split_path_repairs(self):
        (self.repo / 'settings.txt').write_text('broken')
        fork = self.commit('broken')
        first_fix = self.commit('fixed')
        cli.git(self.repo, 'checkout', '-qb', 'other-route', fork)
        (self.repo / 'settings.txt').write_text('fixed')
        cli.git(self.repo, 'add', 'settings.txt')
        cli.git(self.repo, 'commit', '-qm', 'Repair configuration')
        second_fix = cli.sha(self.repo, 'HEAD')
        cli.git(self.repo, 'checkout', '-q', 'main')
        cli.git(self.repo, 'merge', '--no-ff', '-m', 'Integrate both repairs', 'other-route')
        self.current = cli.sha(self.repo, 'HEAD')
        self.same_guard_cases((fork, first_fix), (fork, second_fix))
        self.spec['scope'].append('settings.txt')
        self.spec['cases'][1]['paths'] = ['settings.txt']

    def test_inherited_distinct_cases_have_independent_peer_controls(self):
        self.split_path_repairs()
        case_paths = {'first': 'routes.txt', 'second': 'settings.txt'}
        self.misses = lambda folder, case: (folder / case_paths[case]).read_text() == 'broken'
        plan = self.freeze()
        result = correct.run(**plan, out=self.root / 'proof', sandbox=self.sandbox)
        self.assertEqual(result['status'], 'proved', result)
        self.assertEqual(sum(row['role'] == 'peer-control' for row in result['runs']), 2)
        proof = correct.audit(**plan, report=result['report'], report_sha256=result['sha256'])
        self.assertEqual(proof['runs'], 10)

    def test_alternative_fixes_in_different_files_do_not_inflate_one_inherited_case(self):
        self.split_path_repairs()
        self.misses = lambda folder, case: all((folder / path).read_text() == 'broken'
                                                for path in self.spec['scope'])
        result = correct.run(**self.freeze(), out=self.root / 'proof', sandbox=self.sandbox)
        self.assertEqual(result['status'], 'blocked', result)
        self.assertIn('sibling repair also resolved', result['error'])

    def test_same_patch_after_reintroduction_is_a_second_occurrence(self):
        first_bad = self.commit('broken')
        first_fix = self.commit('fixed')
        cli.git(self.repo, 'revert', '--no-edit', first_fix)
        second_bad = cli.sha(self.repo, 'HEAD')
        cli.git(self.repo, 'cherry-pick', first_fix)
        self.current = cli.sha(self.repo, 'HEAD')
        self.same_guard_cases((first_bad, first_fix), (second_bad, self.current))
        self.spec['cases'].reverse()
        result = correct.run(**self.freeze(), out=self.root / 'proof', sandbox=self.sandbox)
        self.assertEqual(result['status'], 'proved', result)
        self.assertEqual(len(result['runs']), 6)

    def test_previous_repair_may_be_the_bad_parent_for_a_separate_case(self):
        first, second = self.spec['cases']
        second['bad'] = first['fix']
        second['fix'] = cli.sha(self.repo, 'HEAD~2')
        self.bad_values['right'] = 'guarded-left'
        result = correct.run(**self.freeze(), out=self.root / 'proof', sandbox=self.sandbox)
        self.assertEqual(result['status'], 'proved', result)
        self.assertEqual(len(result['runs']), 6)

    def test_later_repair_cannot_count_as_history_for_an_earlier_candidate(self):
        self.current = self.spec['cases'][0]['fix']
        with self.assertRaisesRegex(ValueError, 'after the selected'):
            self.freeze()

    def test_rejects_one_occurrence_and_invalid_repair_chain(self):
        cases = self.spec['cases']
        self.spec['cases'] = cases[:1]
        with self.assertRaisesRegex(ValueError, 'separate events'):
            self.freeze()
        self.spec['cases'] = cases
        cases[0]['fix'] = self.current
        with self.assertRaisesRegex(ValueError, 'repair parent'):
            self.freeze()


if __name__ == '__main__':
    unittest.main()
