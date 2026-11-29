import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import test_interrogate
from workbench import blast_radius, cli, impact_control, interrogate


class BlastRadiusTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_interrogate.InterrogateTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.directory
        self.repo = self.fixture.repo
        self.client_line = "  return value === 'active';"
        (self.repo / 'client.mjs').write_text(
            "import state from './state.mjs';\n"
            "export function recognizesActive(value = state) {\n"
            f"{self.client_line}\n"
            "}\n", encoding='utf-8')
        self.fixture.entry.write_text(
            "import { recognizesActive } from './client.mjs';\n"
            "console.log(recognizesActive() ? 'ACTIVE_MARKER' : 'CLIENT_INACTIVE');\n", encoding='utf-8')
        (self.repo / 'unrelated.mjs').write_text("console.log('ACTIVE_MARKER');\n", encoding='utf-8')
        (self.repo / 'hardcoded.mjs').write_text(
            "import { recognizesActive } from './client.mjs';\n"
            "console.log(recognizesActive('active') ? 'ACTIVE_MARKER' : 'CLIENT_INACTIVE');\n", encoding='utf-8')
        self.provider_line = "export default 'active';"
        self.stable_line = "export const flavor = 'stable';"
        (self.repo / 'state.mjs').write_text(f"export default 'pending';\n{self.stable_line}\n", encoding='utf-8')
        cli.git(self.repo, 'add', '.')
        cli.git(self.repo, 'commit', '-qm', 'freeze downstream reader and compatibility probes')
        self.baseline = self.fixture.baseline = cli.sha(self.repo, 'HEAD')
        (self.repo / 'state.mjs').write_text(f"{self.provider_line}\n{self.stable_line}\n", encoding='utf-8')
        cli.git(self.repo, 'commit', '-qam', 'activate the public state value')
        self.candidate = self.fixture.candidate = cli.sha(self.repo, 'HEAD')
        self.control = {'before': self.client_line, 'after': self.client_line.replace("'active'", "'archived'"),
                        'marker': 'CLIENT_INACTIVE',
                        'upstream': {'source': 'S2', 'line': 1, 'before': self.provider_line,
                                     'after': "export default 'archived';", 'marker': 'CLIENT_INACTIVE'}}
        self.observed = []
        self.intent = self.root / 'issue.txt'
        self.intent.write_text(self.fixture.intent, encoding='utf-8')
        self.source = ['client.mjs:3', 'state.mjs:1-2']
        self.probes = self.root / 'probes.json'
        self.assessments = {
            'summary': 'Activation changes the observed client state.',
            'facts': [
                {'surface': 'Client read', 'invariant': 'Client still recognizes active.',
                 'risk': 'Changing the literal would leave the client pending.', 'likelihood': 'medium',
                 'impact': 'high', 'source': 'S1', 'line': 3},
                {'surface': 'Stored representation', 'invariant': 'Old data can be interpreted.',
                 'risk': 'A different persisted literal might no longer deserialize.', 'likelihood': 'unknown',
                 'impact': 'medium', 'source': 'S2', 'line': 1},
            ],
        }

    def analyze(self):
        return blast_radius.analyze(repo=self.repo, baseline=self.baseline, candidate=self.candidate,
                                    intent_file=self.intent, source=self.source, model='gpt-fixture',
                                    out=self.root / 'analysis.json', reviewer=lambda *_: self.assessments)

    def run_node(self, workspace, image, command, timeout, **settings):
        # Execute only the checked-in synthetic fixture. Docker and reviewer receipts are test doubles.
        name = Path(command[-1]).name
        self.assertIn(name, ('check.mjs', 'unrelated.mjs', 'hardcoded.mjs'))
        self.assertEqual(command, ['node', settings['source_root'] + '/' + name])
        if not shutil.which('node'):
            self.skipTest('Node is required for the downstream compatibility fixture')
        with tempfile.TemporaryDirectory() as image_dir:
            source = workspace
            overlay = settings.pop('impact_overlay', None)
            if overlay is not None:
                path, modified = overlay
                self.assertEqual(settings['source_root'], '/app')
                before = {'client.mjs': self.client_line, 'state.mjs': self.provider_line}
                self.assertIn(path, before)
                self.assertIn(before[path], (Path(workspace) / path).read_text())
                source = Path(image_dir)
                for tracked in ('check.mjs', 'client.mjs', 'state.mjs', 'unrelated.mjs', 'hardcoded.mjs'):
                    shutil.copyfile(Path(workspace) / tracked, source / tracked)
                (source / path).write_bytes(modified)
                settings['impact_overlay'] = {'path': path, 'sha256': interrogate._hash(modified.decode())}
            actual = subprocess.run(['node', name], cwd=source, capture_output=True, text=True,
                                    check=False, timeout=min(timeout, 10))
        self.observed.append((name, actual.stdout.strip()))
        return {'image': image, 'command': command, 'workspace': str(workspace), 'exit_code': actual.returncode,
                'container_created': True, 'create_exit_code': 0, 'cleanup_confirmed': True, 'timed_out': False,
                'stdout_truncated': False, 'stderr_truncated': False, 'create_stdout_truncated': False,
                'stdout': actual.stdout, 'stderr': actual.stderr, 'create_stdout': f'{len(self.observed):064x}',
                'stdout_sha256': interrogate._hash(actual.stdout), 'stderr_sha256': interrogate._hash(actual.stderr),
                **settings}

    def run_check(self, *, check=True, controls=True, sandbox=None, control_sandbox=None):
        analysis = self.analyze()
        config = {'checks': {'fact-1': 'init'} if check else {}, 'required': ['fact-1'],
                  'interrogate': self.fixture.config if check else None}
        if check and controls:
            config['controls'] = {'fact-1': self.control}
        self.probes.write_text(json.dumps(config), encoding='utf-8')

        def review(prompt):
            self.assertIn('Verified candidate diff excerpt', prompt)
            self.assertIn('source_file_changed', prompt)
            return self.fixture._answer(prompt, 'clear')

        def engine(**kwargs):
            return interrogate.run(**kwargs, resolve_image=lambda *_: self.fixture.image,
                                   build_image=lambda *_: self.fixture.image, sandbox=sandbox or self.fixture._sandbox,
                                   glm=lambda prompt, remaining: json.dumps(review(prompt)),
                                   openai=lambda prompt, model, remaining: review(prompt))

        return blast_radius.run(repo=self.repo, analysis=analysis['path'], sha256=analysis['sha256'],
                               probes=self.probes, out=self.root / 'blast', runner=engine,
                               control_sandbox=control_sandbox or self.run_node)

    def attach(self, report):
        task = self.root / 'task.json'
        cli.write(task, {'schema': cli.SCHEMA, 'id': 'impact', 'base_commit': self.baseline, 'repo': str(self.repo),
                         'kind': 'feature', 'criteria': [], 'criterion_changes': [], 'evidence': [],
                         'implementer': 'editor', 'surface': 'non-ui'})
        blast_radius.attach(task, report['path'], report['sha256'])
        return cli.read(task)

    def test_independent_runs_clear_one_unchanged_downstream_caller(self):
        result = self.run_check(sandbox=self.run_node)
        self.assertEqual(result['status'], 'clear', result)
        self.assertEqual(self.observed, [('check.mjs', 'ACTIVE_MARKER'), ('check.mjs', 'ACTIVE_MARKER'),
                                        ('check.mjs', 'CLIENT_INACTIVE'), ('check.mjs', 'CLIENT_INACTIVE')])
        self.assertEqual(cli.git(self.repo, 'status', '--porcelain'), '')
        self.assertEqual(cli.sha(self.repo, 'HEAD'), self.candidate)
        self.assertEqual(result['facts']['fact-1']['status'], 'proven')
        self.assertTrue(result['facts']['fact-1']['outside_diff'])
        self.assertEqual(result['facts']['fact-1']['tested_scope'], 'provider-and-consumer')
        self.assertEqual(result['facts']['fact-2']['status'], 'unproven')
        data = self.attach(result)
        self.assertEqual(blast_radius.require(data, self.candidate)['status'], 'clear')
        self.assertFalse(any('blast-radius evidence:' in term for term in cli.evidence_gate(data, self.candidate)[1]))
        raw = self.root / 'blast' / 'interrogate' / 'init-b.json'
        raw.write_bytes(raw.read_bytes() + b' ')
        with self.assertRaisesRegex(cli.WorkbenchError, 'facts are unproven or the evidence changed'):
            blast_radius.require(data, self.candidate)
        self.assertTrue(any('blast-radius evidence:' in term for term in cli.evidence_gate(data, self.candidate)[1]))

    def test_changed_cited_line_with_one_control_reports_only_that_line_as_tested(self):
        self.assessments['facts'] = [{**self.assessments['facts'][0], 'surface': 'Public state',
                                      'invariant': 'The public state value is active.', 'source': 'S2', 'line': 1}]
        upstream = self.control['upstream']
        self.control = {key: upstream[key] for key in ('before', 'after', 'marker')}
        result = self.run_check(sandbox=self.run_node)
        self.assertEqual(result['status'], 'blocked', result)
        fact = result['facts']['fact-1']
        self.assertEqual((fact['status'], fact['proof_level'], fact['tested_scope']),
                         ('local-effect-observed', 'executed-real-code', 'cited-line'))
        self.assertEqual(len(self.observed), 3)
        with self.assertRaises(cli.WorkbenchError):
            self.attach(result)

    def test_real_broken_consumer_and_unrelated_probe_cannot_clear_a_fact(self):
        self.control['upstream']['before'] = "export default 'enabled';"
        (self.repo / 'state.mjs').write_text(f"export default 'enabled';\n{self.stable_line}\n", encoding='utf-8')
        cli.git(self.repo, 'commit', '-qam', 'rename public API state')
        self.candidate = self.fixture.candidate = cli.sha(self.repo, 'HEAD')
        if not shutil.which('node'):
            self.skipTest('Node is required for the downstream compatibility fixture')
        actual = subprocess.check_output(['node', 'check.mjs'], cwd=self.repo, text=True)
        self.assertEqual(actual.strip(), 'CLIENT_INACTIVE')
        self.fixture.config['probes'][0]['command'] = ['node', '/workspace/unrelated.mjs']
        report = self.run_check(sandbox=self.run_node)
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual(report['facts']['fact-1']['status'], 'unproven')
        self.assertGreaterEqual(len(self.observed), 3)
        self.assertEqual(set(self.observed), {('unrelated.mjs', 'ACTIVE_MARKER')})
        with self.assertRaises(cli.WorkbenchError):
            self.attach(report)

    def test_probe_with_a_hardcoded_provider_value_cannot_clear_the_product_path(self):
        self.fixture.config['probes'][0]['command'] = ['node', '/workspace/hardcoded.mjs']
        result = self.run_check(sandbox=self.run_node)
        self.assertEqual(self.observed, [
            ('hardcoded.mjs', 'ACTIVE_MARKER'), ('hardcoded.mjs', 'ACTIVE_MARKER'),
            ('hardcoded.mjs', 'CLIENT_INACTIVE'), ('hardcoded.mjs', 'ACTIVE_MARKER'),
        ])
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['facts']['fact-1']['status'], 'unproven')
        with self.assertRaises(cli.WorkbenchError):
            self.attach(result)

    def test_comment_edit_on_consumer_line_cannot_clear_a_hardcoded_input(self):
        self.fixture.config['probes'][0]['command'] = ['node', '/workspace/hardcoded.mjs']
        comment = ' // Preserve existing clients.'
        client = self.repo / 'client.mjs'
        client.write_text(client.read_text().replace(self.client_line, self.client_line + comment))
        (self.repo / 'state.mjs').write_text(f"export default 'enabled';\n{self.stable_line}\n")
        cli.git(self.repo, 'commit', '-qam', 'change provider response and comment on the reader')
        self.candidate = self.fixture.candidate = cli.sha(self.repo, 'HEAD')
        del self.control['upstream']
        self.control['before'] += comment
        self.control['after'] += comment
        result = self.run_check(sandbox=self.run_node)
        actual = subprocess.check_output(['node', 'check.mjs'], cwd=self.repo, text=True)
        self.assertEqual(actual.strip(), 'CLIENT_INACTIVE')
        self.assertEqual(self.observed, [('hardcoded.mjs', 'ACTIVE_MARKER'), ('hardcoded.mjs', 'ACTIVE_MARKER'),
                                        ('hardcoded.mjs', 'CLIENT_INACTIVE')])
        self.assertEqual(result['status'], 'blocked', result)
        fact = result['facts']['fact-1']
        self.assertEqual((fact['status'], fact['proof_level'], fact['tested_scope']),
                         ('local-effect-observed', 'executed-real-code', 'cited-line'))
        with self.assertRaises(cli.WorkbenchError):
            self.attach(result)

    def test_unchanged_consumer_with_no_upstream_control_cannot_clear(self):
        del self.control['upstream']
        result = self.run_check(sandbox=self.run_node)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['facts']['fact-1']['status'], 'local-effect-observed')
        with self.assertRaises(cli.WorkbenchError):
            self.attach(result)

    def test_unchanged_fact_line_still_needs_upstream_evidence_when_its_file_changed(self):
        with (self.repo / 'client.mjs').open('a', encoding='utf-8') as client:
            client.write("// Document the client entry point.\n")
        cli.git(self.repo, 'commit', '-qam', 'document the unchanged client predicate')
        self.candidate = self.fixture.candidate = cli.sha(self.repo, 'HEAD')
        del self.control['upstream']
        result = self.run_check(sandbox=self.run_node)
        self.assertFalse(result['facts']['fact-1']['outside_diff'])
        self.assertEqual(result['facts']['fact-1']['status'], 'local-effect-observed')
        self.assertEqual(result['status'], 'blocked')

    def test_unchanged_line_in_a_changed_file_cannot_serve_as_the_upstream_control(self):
        self.control['upstream'].update(line=2, before=self.stable_line,
                                        after=self.stable_line.replace("'stable'", "'other'"))
        result = self.run_check(sandbox=self.run_node)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['facts']['fact-1']['status'], 'unproven')
        self.assertLessEqual(len(self.observed), 3)
        with self.assertRaises(cli.WorkbenchError):
            self.attach(result)

    def test_legacy_check_without_a_control_stays_unproven(self):
        report = self.run_check(controls=False)
        self.assertEqual(len(self.fixture.calls), 2)
        self.assertEqual(self.observed, [])
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual(report['facts']['fact-1']['status'], 'unproven')
        with self.assertRaises(cli.WorkbenchError):
            self.attach(report)

    def test_replay_cannot_publish_a_legacy_clear_without_control_evidence(self):
        report = self.run_check(controls=False)
        path = Path(report['path'])
        legacy = cli.read(path)
        legacy.pop('control_evidence', None)
        legacy['scope'].pop('controls', None)
        legacy.update(status='clear', reason=None)
        legacy['facts']['fact-1'].update(status='proven', proof_level='executed-real-code')
        cli.write(path, legacy)
        with self.assertRaises(cli.WorkbenchError):
            self.attach({'path': str(path), 'sha256': cli.digest(path)})

    def test_delivery_rechecks_the_control_receipt(self):
        report = self.run_check(sandbox=self.run_node)
        data = self.attach(report)
        root = Path(report['path']).parent
        persisted = cli.read(Path(report['path']))
        raw = root / persisted['control_evidence']['fact-1']['path']
        self.assertTrue(raw.is_file())
        raw.write_bytes(raw.read_bytes() + b' ')
        with self.assertRaises(cli.WorkbenchError):
            blast_radius.require(data, self.candidate)
        self.assertTrue(any('blast-radius evidence:' in term for term in cli.evidence_gate(data, self.candidate)[1]))

    def test_delivery_rejects_missing_upstream_evidence_and_reused_control_identity(self):
        result = self.run_check(sandbox=self.run_node)
        data = self.attach(result)
        path = Path(result['path'])
        report = cli.read(path)
        evidence = report['control_evidence']
        first = cli.read(path.parent / evidence['fact-1']['path'])
        ref = evidence.pop('fact-1-upstream')
        cli.write(path, report)
        data['blast_radius']['report']['sha256'] = cli.digest(path)
        with self.assertRaises(cli.WorkbenchError):
            blast_radius.require(data, self.candidate)

        upstream_path = path.parent / ref['path']
        upstream = cli.read(upstream_path)
        upstream['execution']['create_stdout'] = first['execution']['create_stdout']
        cli.write(upstream_path, upstream)
        evidence['fact-1-upstream'] = {**ref, 'sha256': cli.digest(upstream_path)}
        cli.write(path, report)
        data['blast_radius']['report']['sha256'] = cli.digest(path)
        with self.assertRaises(cli.WorkbenchError):
            blast_radius.require(data, self.candidate)

    def use_image_probe(self):
        self.fixture.config.update(image=self.fixture.image, source_mode='image')
        self.fixture.config['probes'][0]['command'] = ['node', '/app/check.mjs']

    def test_image_control_overlay_identifies_the_mutated_source_through_delivery(self):
        self.use_image_probe()
        result = self.run_check(sandbox=self.run_node)
        self.assertEqual(result['status'], 'clear', result)
        self.assertEqual(self.observed, [('check.mjs', 'ACTIVE_MARKER'), ('check.mjs', 'ACTIVE_MARKER'),
                                        ('check.mjs', 'CLIENT_INACTIVE'), ('check.mjs', 'CLIENT_INACTIVE')])
        data = self.attach(result)
        report_path = Path(result['path'])
        report = cli.read(report_path)
        receipt_ref = report['control_evidence']['fact-1']
        receipt_path = report_path.parent / receipt_ref['path']
        row = cli.read(receipt_path)
        overlay = row['execution']['impact_overlay']
        self.assertEqual(overlay, {'path': 'client.mjs', 'sha256': row['mutation']['modified_sha256']})
        # Recompute the outer hashes as well. Delivery must recheck the binding to the Git source.
        for changed in ({'path': 'state.mjs'}, {'sha256': '0' * 64}):
            with self.subTest(changed=changed):
                row['execution']['impact_overlay'] = {**overlay, **changed}
                cli.write(receipt_path, row)
                receipt_ref['sha256'] = cli.digest(receipt_path)
                cli.write(report_path, report)
                data['blast_radius']['report']['sha256'] = cli.digest(report_path)
                with self.assertRaises(cli.WorkbenchError):
                    blast_radius.require(data, self.candidate)

    def test_an_overlaid_candidate_cannot_be_a_positive_control(self):
        self.use_image_probe()

        def substituted(*args, **kw):
            return {**self.run_node(*args, **kw),
                    'impact_overlay': {'path': 'client.mjs', 'sha256': 'f' * 64}}

        report = self.run_check(sandbox=substituted)
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual(report['facts']['fact-1']['status'], 'unproven')
        with self.assertRaises(cli.WorkbenchError):
            self.attach(report)

    def test_timeout_after_negative_output_is_not_a_sensitivity_proof(self):
        def timeout(*args, **kw):
            return {**self.run_node(*args, **kw), 'timed_out': True}

        report = self.run_check(sandbox=self.run_node, control_sandbox=timeout)
        self.assertEqual(self.observed[-1], ('check.mjs', 'CLIENT_INACTIVE'))
        self.assertEqual(report['facts']['fact-1']['status'], 'unproven')
        self.assertEqual(report['status'], 'blocked')

    def test_nonzero_exit_after_printing_negative_marker_stays_unproven(self):
        def crashed(*args, **kw):
            return {**self.run_node(*args, **kw), 'exit_code': 1,
                    'runtime_diagnostics': {'state': {'status': 'exited', 'exit_code': 1, 'oom_killed': False}}}

        report = self.run_check(sandbox=self.run_node, control_sandbox=crashed)
        self.assertEqual(self.observed[-1], ('check.mjs', 'CLIENT_INACTIVE'))
        self.assertEqual(report['facts']['fact-1']['status'], 'unproven')
        self.assertEqual(report['status'], 'blocked')

    def test_control_printing_both_markers_stays_unproven(self):
        def ambiguous(*args, **kw):
            receipt = self.run_node(*args, **kw)
            receipt['stdout'] += 'ACTIVE_MARKER\n'
            receipt['stdout_sha256'] = interrogate._hash(receipt['stdout'])
            return receipt

        report = self.run_check(sandbox=self.run_node, control_sandbox=ambiguous)
        self.assertEqual(report['facts']['fact-1']['status'], 'unproven')
        self.assertEqual(report['status'], 'blocked')

    def test_control_cannot_reuse_a_candidate_container_id(self):
        def reused(*args, **kw):
            return {**self.run_node(*args, **kw), 'create_stdout': f'{1:064x}'}

        report = self.run_check(sandbox=self.run_node, control_sandbox=reused)
        self.assertEqual(self.observed[-1], ('check.mjs', 'CLIENT_INACTIVE'))
        self.assertEqual(report['facts']['fact-1']['status'], 'unproven')
        self.assertEqual(report['status'], 'blocked')

    def test_repeatable_real_mismatch_is_reported_and_cannot_be_attached(self):
        self.fixture.matchers = ['pending', 'pending']
        result = self.run_check()
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['facts']['fact-1']['status'], 'probe-mismatch')
        self.assertEqual(result['facts']['fact-1']['proof_level'], 'repeatable-probe-output')
        with self.assertRaisesRegex(cli.WorkbenchError, 'unproven or the evidence changed'):
            self.attach(result)

    def test_required_but_unchecked_risk_is_unproven(self):
        result = self.run_check(check=False)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['facts']['fact-1']['proof_level'], 'source-anchor')
        self.assertEqual(self.fixture.calls, [])

    def test_a_control_must_change_a_product_literal_at_the_actual_citation(self):
        path = Path(self.analyze()['path'])
        analysis = cli.read(path)
        checks = {'fact-1': 'init'}
        config = interrogate.settings(self.fixture.config)
        for change in (
            {'before': self.client_line.lstrip()},
            {'after': "  return false;"},
            {'after': "  return 'CLIENT_INACTIVE' === state;"},
            {'marker': 'ACTIVE_MARKER'},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                impact_control.normalize(analysis, checks, config, {'fact-1': {**self.control, **change}})

        config['probes'][0]['command'] = ['node', '/workspace/client.mjs']
        with self.assertRaisesRegex(ValueError, 'distinct from the observer'):
            impact_control.normalize(analysis, checks, config, {'fact-1': self.control})

    def test_model_cannot_cite_a_line_outside_selected_source(self):
        self.assessments['facts'][0]['line'] = 1
        with self.assertRaisesRegex(ValueError, 'captured downstream source line'):
            self.analyze()

    def test_two_receipts_from_one_container_leave_the_risk_unproven(self):
        def duplicate(*args, **kwargs):
            return {**self.fixture._sandbox(*args, **kwargs), 'create_stdout': 'f' * 64}

        result = self.run_check(sandbox=duplicate)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['facts']['fact-1']['status'], 'unproven')


if __name__ == '__main__':
    unittest.main()
