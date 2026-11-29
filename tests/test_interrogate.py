import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from workbench import cli, interrogate, interrogate_discovery, interrogate_examples, interrogate_snapshot, model_profiles


class InterrogateTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.directory = Path(self.scratch.name)
        self.repo = self.directory / 'repo'
        self.repo.mkdir()
        cli.git(self.repo, 'init', '-q')
        cli.git(self.repo, 'config', 'user.email', 'fixture@example.invalid')
        cli.git(self.repo, 'config', 'user.name', 'Interrogate Fixture')
        self.entry = self.repo / 'check.mjs'
        self.entry.write_text("import state from './state.mjs';\n"
                              "if (state === 'active') console.log('ACTIVE_MARKER');\n", encoding='utf-8')
        (self.repo / 'state.mjs').write_text("export default 'pending';\n", encoding='utf-8')
        cli.git(self.repo, 'add', '.')
        cli.git(self.repo, 'commit', '-qm', 'initial fixture')
        self.baseline = cli.sha(self.repo, 'HEAD')
        (self.repo / 'state.mjs').write_text("export default 'active';\n", encoding='utf-8')
        cli.git(self.repo, 'commit', '-qam', 'activate state')
        self.candidate = cli.sha(self.repo, 'HEAD')
        self.intent = 'Activate the state on initialization.\n'
        self.digest = hashlib.sha256(self.intent.encode()).hexdigest()
        self.image = 'sha256:' + 'a' * 64
        self.out = self.directory / 'interrogate'
        self.config = {'image': 'local-verified:node', 'review_model': 'gpt-fixture', 'probes': [
            {'id': 'init', 'command': ['node', '/workspace/check.mjs'], 'exit_code': 0,
             'marker': 'ACTIVE_MARKER', 'intent': 'Confirm initialization transitions to active.'}]}
        self.calls = []
        self.matchers = ['ACTIVE_MARKER', 'ACTIVE_MARKER']
        self.verdict_glm = self.verdict_openai = 'clear'

    def _sandbox(self, workspace, image, command, timeout, **settings):
        self.assertEqual(cli.sha(workspace, 'HEAD'), self.candidate)
        self.assertFalse(cli.git(workspace, 'status', '--porcelain'))
        stdout = self.matchers[len(self.calls)]
        self.calls.append(workspace)
        identity = hashlib.sha256(f'{len(self.calls)}'.encode()).hexdigest()
        return {'image': image, 'command': command, 'workspace': str(workspace), 'exit_code': 0,
                'container_created': True, 'create_exit_code': 0, 'cleanup_confirmed': True,
                'timed_out': False, 'stdout_truncated': False, 'stderr_truncated': False,
                'stdout': stdout, 'stderr': '', 'create_stdout': identity,
                'stdout_sha256': hashlib.sha256(stdout.encode()).hexdigest(),
                'stderr_sha256': hashlib.sha256(b'').hexdigest(), **settings}

    def _answer(self, prompt, verdict):
        self.assertIn('ACTIVE_MARKER', prompt)
        self.assertIn('Activate the state', prompt)
        self.assertIn('init', prompt)
        return {'summary': 'I independently assessed both candidate observations.', 'verdict': verdict,
                'checks': [{'id': 'init', 'verdict': verdict, 'reason': 'The probe tracks the active state.',
                            'observations': ['a', 'b']}]}

    def _run(self, **options):
        params = {'repo': self.repo, 'baseline': self.baseline, 'candidate': self.candidate,
                  'request_sha256': self.digest, 'intent': self.intent, 'config': self.config, 'out': self.out,
                  'resolve_image': lambda name, remaining: self.image, 'sandbox': self._sandbox,
                  'glm': lambda prompt, timeout: json.dumps(self._answer(prompt, self.verdict_glm)),
                  'openai': lambda prompt, model, timeout: self._answer(prompt, self.verdict_openai)}
        return interrogate.run(**{**params, **options})

    def _validate(self, report=None, **overrides):
        path = self.out / 'result.json'
        fields = {'repo': self.repo, 'baseline': self.baseline, 'candidate': self.candidate,
                  'request_sha256': self.digest, 'config': self.config}
        receipt = json.loads(path.read_text(encoding='utf-8')) if report is None else report
        return interrogate.validate_receipt(path, receipt, **{**fields, **overrides})

    def _profile(self):
        provider = {'provider': 'glm', 'model': 'glm-interrogate'}
        external = {'provider': 'openai', 'model': 'gpt-fixture'}
        path = self.directory / 'probe.json'
        cli.write(path, {'schema': 1, 'seconds': 30, 'engines': [{**provider, 'efforts': ['low']},
                                                               {**external, 'efforts': ['low']}]})
        inventory = model_profiles.probe(path, self.directory/'inventory.json',
            editor=lambda work, prompt, seconds, **kwargs: {
                'exit_code': 0, 'trace_completed': True, 'model': provider['model'],
                'requested_effort': kwargs['requested_effort'], 'stdout': '{"available":true}'},
            reviewer=lambda *args, **kwargs: {'available': True})
        path = self.directory / 'choices.json'
        cli.write(path, {'schema': 1, 'budget': 'small', 'parent': provider,
                        'roles': {'interrogate-reviewers': ['inherit-parent', external]}})
        installed = model_profiles.draft(inventory['path'], inventory['sha256'], path, self.directory/'profile.json')
        self.config.pop('review_model')
        self.config['model_profile'] = {'path': installed['path'], 'sha256': installed['sha256']}

    @staticmethod
    def _profile_reply(route, answer):
        return {'answer': answer, 'requested_effort': route['effort'],
                'observed_model': route['model'] if route['provider'] == 'glm' else None}

    def test_checks_candidate_in_two_detached_worktrees_and_replays_receipt(self):
        root_ref = cli.git(self.repo, 'symbolic-ref', 'HEAD')
        result = self._run(seconds_limit=30)
        self.assertEqual(result['status'], 'clear', result.get('reason'))
        self.assertEqual(result['seconds_used_limit'], 30)
        self.assertEqual(len(self.calls), len(set(self.calls)))
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(any(workspace.exists() for workspace in self.calls))
        self.assertEqual(cli.git(self.repo, 'symbolic-ref', 'HEAD'), root_ref)
        self.assertFalse(cli.git(self.repo, 'status', '--porcelain'))
        self.assertEqual(self._validate()['status'], 'clear')
        with self.assertRaisesRegex(interrogate.InterrogateError, 'different candidate'):
            self._validate(candidate=self.baseline)
        with self.assertRaisesRegex(interrogate.InterrogateError, 'configuration changed'):
            self._validate(config={**self.config, 'memory_mb': 1024})
        raw = self.out / 'init-b.json'
        raw.write_bytes(raw.read_bytes() + b' ')
        with self.assertRaisesRegex(interrogate.InterrogateError, 'evidence digest'):
            self._validate()

    def test_repeatable_mismatch_blocks_even_with_favorable_review(self):
        self.matchers = ['pending state', 'pending state']
        result = self._run()
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['findings'], ['init'])
        self.assertEqual([row['outcome'] for row in result['probes']['init'].values()], ['mismatch', 'mismatch'])
        self.assertEqual(result['worktree_cleanup'], {'a': True, 'b': True})
        with self.assertRaisesRegex(interrogate.InterrogateError, 'did not clear'):
            self._validate()

    def test_nonrepeatable_failure_is_not_attributed(self):
        self.matchers[1] = 'pending state'
        result = self._run()
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['findings'], [])
        self.assertEqual([row['outcome'] for row in result['probes']['init'].values()], ['matched', 'mismatch'])

    def test_unresolved_review_prevents_publication(self):
        self.verdict_openai = 'blocked'
        result = self._run()
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('withheld approval', result['reason'])
        self.assertEqual(set(result['reviews']), {'openai', 'glm'})

    def test_glm_format_gets_one_corrective_retry_with_original_response_retained(self):
        prompts = []

        def glm(prompt, timeout):
            prompts.append(prompt)
            payload = json.dumps(self._answer(prompt, 'clear'))
            return payload + '\nTrailing note.' if len(prompts) == 1 else f'```json\n{payload}\n```'

        result = self._run(glm=glm)
        self.assertEqual(result['status'], 'clear', result.get('reason'))
        self.assertEqual(len(prompts), 2)
        self.assertIn('The previous reply was not one valid JSON object.', prompts[1])
        attempts = json.loads((self.out / 'review-glm.json').read_text())['attempts']
        self.assertIn('Trailing note.', attempts[0]['answer'])
        self.assertEqual(self._validate()['status'], 'clear')

    def test_glm_quota_error_does_not_retry(self):
        count = 0

        def glm(prompt, timeout):
            nonlocal count
            count += 1
            raise RuntimeError('GLM returned HTTP 429')

        result = self._run(glm=glm)
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('GLM returned HTTP 429', result['reason'])
        self.assertEqual(count, 1)

    def test_changed_probe_or_request_cannot_execute(self):
        with self.assertRaisesRegex(interrogate.InterrogateError, 'request digest changed'):
            self._run(intent='a different requirement')
        self.entry.write_text("console.log('patently unrelated');\n", encoding='utf-8')
        cli.git(self.repo, 'commit', '-qam', 'change verification entrypoint')
        with self.assertRaisesRegex(interrogate.InterrogateError, 'entrypoint is missing or changed'):
            self._run(candidate=cli.sha(self.repo, 'HEAD'))
        self.assertFalse(self.calls)

    def test_profiled_panel_observations_and_receipts_are_independent(self):
        self._profile()
        result = self._run(profile_invoke=lambda route, prompt, _: self._profile_reply(
            route, self._answer(prompt, 'clear')))
        self.assertEqual(result['status'], 'clear', result.get('reason'))
        self.assertEqual(set(result['reviews']), {'reviewer-1', 'reviewer-2'})
        Path(self.config['model_profile']['path']).unlink()
        self.assertEqual(self._validate()['status'], 'clear')
        path = self.out/'review-reviewer-1.json'
        proof = cli.read(path)
        proof['attempts'][0]['requested_effort'] = 'xhigh'
        cli.write(path, proof)
        result['reviews']['reviewer-1']['sha256'] = cli.digest(path)
        with self.assertRaisesRegex(interrogate.InterrogateError, 'approved model or prompt'):
            self._validate(result)

    def test_profile_rejects_reused_docker_container_and_unstable_mismatches(self):
        self._profile()
        def invoke(route, prompt, seconds):
            return self._profile_reply(route, self._answer(prompt, 'clear'))

        def reused(*args, **kwargs):
            return {**self._sandbox(*args, **kwargs), 'create_stdout': 'a' * 64}

        result = self._run(profile_invoke=invoke, sandbox=reused)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['probes']['init']['b']['outcome'], 'inconclusive')
        self.matchers = ['First mismatch.', 'Different mismatch.']
        self.calls.clear()
        result = self._run(profile_invoke=invoke, out=self.directory/'unstable')
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['findings'], [])

    def test_discovery_keeps_required_probes_and_freezes_the_selected_catalog(self):
        self._profile()
        extra = {**self.config['probes'][0], 'id': 'compatibility'}
        self.config['probes'].append(extra)
        path = self.directory/'catalog.json'
        cli.write(path, {'schema': 1, **self.config})

        def invoke(route, prompt, seconds):
            self.assertNotIn('/workspace/check.mjs', prompt)
            answer={'cases': [{'id': 'compatibility', 'line': 'L2',
                               'reason': 'Initialization should be observable by existing callers.'}]}
            return self._profile_reply(route, answer)

        result = interrogate_discovery.propose(repo=self.repo, baseline=self.baseline, candidate=self.candidate,
            intent=self.intent, catalog=path, scope=['state.mjs'], out=self.directory/'discover',
            required=['init'], invoke=invoke)
        self.assertEqual(result['status'], 'ready', result.get('reason'))
        self.assertEqual(result['selected'], ['init', 'compatibility'])
        self.assertEqual(self.calls, [])
        Path(self.config['model_profile']['path']).unlink()
        pinned, selected = interrogate_discovery.load(result['plan'], result['sha256'])
        self.assertEqual([item['id'] for item in selected['probes']], ['init', 'compatibility'])
        self.assertEqual(pinned['drivers'].keys(), {'init', 'compatibility'})
        file = self.directory/'discover/proposal-reviewer-1.json'
        file.write_bytes(file.read_bytes()+b' ')
        with self.assertRaisesRegex(ValueError, 'evidence digest'):
            interrogate_discovery.load(result['plan'], result['sha256'])

    def test_snapshot_flows_through_discovery_and_verification_after_source_moves(self):
        self._profile()
        catalog = self.directory / 'catalog.json'
        cli.write(catalog, {'schema': 1, **self.config})
        state = self.repo / 'state.mjs'
        state.write_text("export default 'active'; // review this draft\n")
        frozen = interrogate_snapshot.freeze(repo=self.repo, baseline=self.baseline,
                                             out=self.directory / 'snapshot.json', files=['state.mjs'])
        ref = {'path': frozen['snapshot'], 'sha256': frozen['sha256']}
        self.candidate = frozen['candidate']
        plan = interrogate_discovery.propose(repo=self.repo, baseline=self.baseline, candidate=self.candidate,
            intent=self.intent, catalog=catalog, scope=None, out=self.directory / 'discover',
            required=['init'], snapshot=ref,
            invoke=lambda route, prompt, seconds: self._profile_reply(route, {'cases': []}))
        self.assertEqual(plan['status'], 'ready', plan.get('reason'))
        self.assertEqual(plan['scope'], ['state.mjs'])
        state.write_text("export default 'different later edit';\n")

        def sandbox(workspace, *args, **kwargs):
            self.assertIn('review this draft', (workspace / 'state.mjs').read_text())
            return self._sandbox(workspace, *args, **kwargs)

        result = interrogate_discovery.execute(plan['plan'], plan['sha256'], self.out,
            run=lambda **args: self._run(**args, sandbox=sandbox,
                profile_invoke=lambda route, prompt, seconds: self._profile_reply(
                    route, self._answer(prompt, 'clear'))))
        self.assertEqual(result['status'], 'clear', result.get('reason'))
        self.assertEqual(result['snapshot'], ref)
        self.assertEqual(self._validate()['status'], 'clear')
        no_snapshot = {key: value for key, value in result.items() if key != 'snapshot'}
        with self.assertRaisesRegex(interrogate.InterrogateError, 'different intent or configuration'):
            self._validate(no_snapshot)
        self.assertIn('different later edit', state.read_text())
        self.assertEqual(len(self.calls), 2)

    def _new_examples(self, *answers):
        self._profile()
        self.config['example_drivers'] = [{
            'id': 'sample', 'command': ['node', '/workspace/check.mjs'], 'intent': 'Observe the named state.',
            'inputs': {'step': {'min': 0, 'max': 10}}, 'result': ['active', 'pending']}]
        path = self.directory / 'catalog.json'
        cli.write(path, {'schema': 1, **self.config})
        row = {'driver': 'sample', 'input': {'step': 0}, 'expected': 'active', 'line': 'L2',
               'issue_line': 'I1', 'reason': 'The first observation must already be active.'}

        def propose(route, prompt, _):
            self.assertNotIn('/workspace/check.mjs', prompt)
            self.assertIn('issue_lines', prompt)
            override = answers[0 if route['provider'] == 'glm' else 1] if answers else {}
            return self._profile_reply(route, {'cases': [], 'examples': [{**row, **override}]})

        return interrogate_discovery.propose(repo=self.repo, baseline=self.baseline, candidate=self.candidate,
            intent=self.intent, catalog=path, scope=['state.mjs'], out=self.directory/'discovery',
            required=['init'], invoke=propose)

    def test_fresh_examples_preserve_required_checks_and_compare_independent_observations(self):
        result = self._new_examples()
        self.assertEqual(result['status'], 'ready', result.get('reason'))
        plan, config = interrogate_discovery.load(result['plan'], result['sha256'])
        self.assertEqual(len(plan['selected']), 2)
        original, fresh = config['probes']
        self.assertEqual(original['id'], 'init')
        self.assertEqual(fresh['command'], ['node', '/workspace/check.mjs', '--iboard-input', '{"step":0}'])
        self.assertEqual(plan['examples']['reviewer-1'][0]['issue_quote'], self.intent.rstrip())
        def final(route, prompt, _):
            disposition = 'contradicts-requirement' if 'ADJUDICATE OPTIONAL' in prompt else None
            return self._example_review(route, prompt, fresh, disposition, 'pending')

        for name, actual, expected_status in [('mismatch', 'pending', 'blocked'), ('passing', 'active', 'clear')]:
            self.calls.clear()
            self.matchers = ['ACTIVE_MARKER', 'IBOARD_RESULT "' + actual + '"'] * 2
            output = self.directory / name
            report = interrogate_discovery.execute(result['plan'], result['sha256'], output,
                run=lambda **args: self._run(**args, profile_invoke=final))
            self.assertEqual(report['status'], expected_status, report.get('reason'))
            self.assertEqual(report['findings'], [fresh['id']] if name == 'mismatch' else [])
            self.assertEqual(report['observed_example_mismatches'], [fresh['id']] if name == 'mismatch' else [])
            self.assertEqual(report['example_dispositions'][fresh['id']]['status'],
                             'confirmed-finding' if name == 'mismatch' else 'matched')
            self.assertEqual(len(self.calls), 4)
            self.assertEqual(len(set(self.calls)), 2)
            if expected_status == 'clear':
                self.assertEqual(interrogate.validate_receipt(output/'result.json', report, repo=self.repo,
                    baseline=self.baseline, candidate=self.candidate, request_sha256=self.digest)['status'], 'clear')
                del report['discovery']
                with self.assertRaisesRegex(ValueError, 'digest-bound'):
                    interrogate.validate_receipt(output/'result.json', report, repo=self.repo,
                        baseline=self.baseline, candidate=self.candidate, request_sha256=self.digest)

    def _example_review(self, route, prompt, fresh, disposition, actual):
        reply = self._answer(prompt, 'clear')
        verdict = 'blocked' if disposition in ('contradicts-requirement', 'unsupported') else 'clear'
        reply['checks'].append({**reply['checks'][0], 'id': fresh['id'], 'verdict': verdict})
        reply['verdict'] = verdict
        if disposition:
            reply['example_assessments'] = [{
                'id': fresh['id'], 'disposition': disposition, 'issue_line': 'I1', 'expected': fresh['example']['expected'],
                'actual': actual, 'driver_line': 'D1', 'observations': ['a', 'b'],
                'reason': 'The driver reads the actual state after initialization; compare it with the requested active state.'}]
        return self._profile_reply(route, reply)

    def test_dismissed_prediction_requires_grounded_unanimity_and_passing_controls_in_replay(self):
        plan = self._new_examples({'expected': 'pending'}, {'expected': 'pending'})
        _, config = interrogate_discovery.load(plan['plan'], plan['sha256'])
        fresh = config['probes'][1]
        for name, disposition, control, expected_status in [
                ('dismissed', 'satisfies-requirement', 'ACTIVE_MARKER', 'clear'),
                ('disputed', 'unsupported', 'ACTIVE_MARKER', 'blocked'),
                ('missing', None, 'ACTIVE_MARKER', 'blocked'),
                ('failed-control', 'satisfies-requirement', 'wrong state', 'blocked')]:
            self.calls.clear()
            self.matchers = [control, 'IBOARD_RESULT "active"'] * 2
            output = self.directory / name
            result = interrogate_discovery.execute(plan['plan'], plan['sha256'], output, run=lambda **args: self._run(
                **args, profile_invoke=lambda route, prompt, _: self._example_review(route, prompt, fresh,
                    'satisfies-requirement' if route['provider'] == 'glm' else disposition, 'active')))
            self.assertEqual(result['status'], expected_status, result.get('reason'))
            verdict = result['example_dispositions'][fresh['id']]
            self.assertEqual(verdict['status'], {'failed-control': 'dismissed', 'missing': 'incomplete-review'}.get(name, name))
            self.assertEqual(result['findings'], ['init'] if name == 'failed-control' else [])
            if expected_status == 'clear':
                kwargs = dict(repo=self.repo, baseline=self.baseline, candidate=self.candidate, request_sha256=self.digest)
                self.assertEqual(interrogate.validate_receipt(output/'result.json', result, **kwargs)['status'], 'clear')
                downgraded = {key: value for key, value in result.items() if key != 'example_review_protocol'}
                with self.assertRaisesRegex(ValueError, 'recorded example dispositions'):
                    interrogate.validate_receipt(output/'result.json', downgraded, **kwargs)
                verdict['reviews']['reviewer-1']['reason'] = 'Edited after the review.'
                with self.assertRaisesRegex(ValueError, 'recorded example dispositions'):
                    interrogate.validate_receipt(output/'result.json', result, **kwargs)

    def test_disagreeing_or_ungrounded_expectations_do_not_authorize_execution(self):
        plan = self._new_examples({}, {'expected': 'pending'})
        self.assertEqual(plan['status'], 'inconclusive')
        self.assertIn('conflicting expected results', plan['reason'])
        self.assertEqual(set(plan['examples']), {'reviewer-1', 'reviewer-2'})
        with self.assertRaisesRegex(ValueError, 'approve a completed'):
            interrogate_discovery.execute(plan['plan'], plan['sha256'], self.out)
        original = plan['examples']['reviewer-1'][0]
        row = {k: original[k] for k in ('driver', 'input', 'expected', 'line', 'issue_line', 'reason')}
        for change in ({'input': {'step': True}}, {'input': {'step': 20}}, {'expected': 'unknown'},
                       {'line': 'L9'}, {'issue_line': 'I9'}, {'command': ['sh', 'new.sh']}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                interrogate_examples.inspect({**row, **change}, self.config['example_drivers'],
                                             {'L2': 'changed text'}, {'I1': 'original intent'})

    def test_semantic_disposition_needs_grounded_source_and_exact_typed_observation(self):
        case = {'observation': 'needs-review', 'expected': 1, 'actual': 0}
        row = {'id': 'switch', 'disposition': 'contradicts-requirement', 'issue_line': 'I1',
               'source_quote': 'observe_switch()', 'expected': 1, 'actual': 0, 'observations': ['a', 'b'],
               'reason': 'The original issue requires this switch to be active.'}
        def assess(detail):
            answer = {'checks': [{'id': 'switch', 'verdict': 'blocked'}], 'example_assessments': [detail]}
            return interrogate_examples.assess(answer, {'switch': case}, {'switch': {'text': 'observe_switch()'}},
                                               'New switches should be active.')
        self.assertEqual(assess(row)[1]['switch']['issue_quote'], 'New switches should be active.')
        for override in ({'issue_line': 'I9'}, {'source_quote': 'some_other_source()'}, {'actual': False},
                         {'expected': True}, {'observations': ['a']}, {'disposition': 'satisfies-requirement'}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                assess({**row, **override})

    def test_tray_review_protocol_replays_original_and_resolves_new_driver_references(self):
        # Grounding shapes returned by the two reviewers in the six-cup packing experiment.
        source = ('const stdout = execFileSync(process.execPath, [new URL("./cli.mjs", import.meta.url).pathname, '
                  'String(cups)], { encoding: "utf8" });\n'
                  'console.log("IBOARD_RESULT " + JSON.stringify(JSON.parse(stdout)));')
        sources = {'trays': {'path': 'observe.mjs', 'sha256': interrogate._hash(source), 'text': source}}
        requirement = 'Exactly full trays do not add an empty tray.'
        rejected_quote = 'return cups === 0 ? 0 : Math.floor(cups / 6) + 1;'
        cases = {'trays': {'observation': 'needs-review', 'expected': 1, 'actual': 2}}
        base = {'id': 'trays', 'issue_line': 'I1', 'expected': 1, 'actual': 2,
                'disposition': 'contradicts-requirement', 'observations': ['a', 'b'],
                'reason': 'Six cups fill a single tray and the CLI reported two.'}

        def review(protocol, **row):
            return interrogate_examples.assess({'checks': [{'id': 'trays', 'verdict': 'blocked'}],
                'example_assessments': [{**base, **row}]}, cases, sources, requirement, protocol=protocol)[1]['trays']

        v2 = interrogate_examples.DRIVER_PASSAGES
        for protocol in (None, v2):
            with self.assertRaises(ValueError):
                review(protocol, source_quote=rejected_quote)
        with self.assertRaises(ValueError):
            review(None, actual=[2, 2], source_quote=source)
        self.assertEqual(review(None, source_quote=source)['source_quote'], source)
        self.assertEqual(review(v2, actual=[2, 2], source_quote=source)['actual'], 2)
        self.assertEqual(review(v2, driver_line='D1')['source_quote'], source.splitlines()[0])
        self.assertEqual(review(v2, driver_line='D2')['source_quote'], source.splitlines()[1])
        for wrong_pair in ([2, 1], [True, 2], [2], [2, 2, 2]):
            with self.subTest(actual=wrong_pair), self.assertRaises(ValueError):
                review(v2, actual=wrong_pair, driver_line='D1')
        for ref in ('L1', 'D7', rejected_quote):
            with self.assertRaises(ValueError):
                review(v2, driver_line=ref)
        v2_prompt = interrogate_examples.review_prompt(cases, requirement, sources, protocol=v2)
        self.assertIn('"D2":', v2_prompt)
        self.assertIn('one observed JSON scalar', v2_prompt)
        self.assertNotIn('drivers[id].lines', interrogate_examples.review_prompt(cases, requirement, sources))

    def test_repeatable_optional_mismatch_alias_can_only_represent_a_grounded_block(self):
        v2, v3 = interrogate_examples.DRIVER_PASSAGES, interrogate_examples.GROUNDED_VERDICTS
        driver = 'const cups = JSON.parse(argv);\nconst trays = operate(cups);'
        sources = {'six-cups': {'text': driver}}
        cases = {'six-cups': {'observation': 'needs-review', 'expected': 1, 'actual': 2}}
        ids = {'empty-order', 'six-cups'}
        check = {'verdict': 'clear', 'reason': 'Two concordant executions.', 'observations': ['a', 'b']}
        original = {'verdict': 'blocked', 'summary': 'One first extra tray.',
                    'checks': [{**check, 'id': 'empty-order'}, {**check, 'id': 'six-cups', 'verdict': 'mismatch'}],
                    'example_assessments': [{'id': 'six-cups', 'disposition': 'contradicts-requirement',
                        'issue_line': 'I1', 'expected': 1, 'actual': 2, 'driver_line': 'D2',
                        'observations': ['a', 'b'], 'reason': 'Six cups fill precisely one tray, but this returns two.'}]}
        def assess(answer, protocol=v3, challenge=cases):
            standard, assessed = interrogate_examples.assess(answer, challenge, sources, 'Full trays add no empty tray.',
                                                             protocol=protocol)
            return interrogate._review_verdict(standard, ids), assessed

        verdict, assessed = assess(original)
        self.assertEqual(verdict, 'blocked')
        self.assertEqual(assessed['six-cups']['reported_check_verdict'], 'mismatch')
        self.assertEqual(original['checks'][1]['verdict'], 'mismatch')
        with self.assertRaises(ValueError):
            assess(original, v2)
        options = [
            {**original, 'verdict': 'clear'},
            {**original, 'checks': [{**original['checks'][0], 'verdict': 'mismatch'}, original['checks'][1]]},
            {**original, 'checks': [original['checks'][0], {**original['checks'][1], 'unexpected': True}]},
        ]
        for override in ({'disposition': 'satisfies-requirement'}, {'disposition': 'unsupported'},
                         {'actual': 3}, {'issue_line': 'I9'}, {'driver_line': 'D9'}):
            options.append({**original, 'example_assessments': [{**original['example_assessments'][0], **override}]})
        for answer in options:
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                assess(answer)
        with self.assertRaises(ValueError):
            assess(original, challenge={'six-cups': {**cases['six-cups'], 'observation': 'inconclusive'}})
        opposite = {'six-cups': {**assessed['six-cups'], 'disposition': 'unsupported'}}
        recorded = interrogate_examples.dispositions(
            {'six-cups': {**cases['six-cups'], 'proposed_by': {'first': []}}}, ['glm', 'openai'],
            {'glm': assessed, 'openai': opposite})
        self.assertEqual(recorded['six-cups']['status'], 'disputed')

    def test_missing_or_ambiguous_driver_output_is_inconclusive(self):
        for output in ('', 'IBOARD_RESULT   ', 'IBOARD_RESULT {"value":1}', 'IBOARD_RESULT 1\nIBOARD_RESULT 0'):
            with self.subTest(output=output):
                self.assertEqual(interrogate_examples.outcome({'stdout': output, 'exit_code': 0}, 1), 'inconclusive')
        self.assertEqual(interrogate_examples.outcome({'stdout': 'IBOARD_RESULT 1', 'exit_code': 1}, 1), 'inconclusive')
        self.assertEqual(interrogate_examples.outcome({'stdout': 'IBOARD_RESULT true', 'exit_code': 0}, 1), 'mismatch')

    def test_discovery_does_not_accept_model_authored_commands(self):
        self._profile()
        catalog = self.directory/'catalog.json'
        cli.write(catalog, {'schema': 1, **self.config})
        result = interrogate_discovery.propose(repo=self.repo, baseline=self.baseline, candidate=self.candidate,
            intent=self.intent, catalog=catalog, scope=['state.mjs'], out=self.directory/'discover',
            invoke=lambda route, prompt, seconds: self._profile_reply(route,
                {'cases': [{'id': 'init', 'line': 'L2', 'reason': 'Existing behavior.',
                            'command': ['node', 'unapproved.js']}]}))
        self.assertEqual(result['status'], 'inconclusive')
        with self.assertRaisesRegex(ValueError, 'completed functional discovery'):
            interrogate_discovery.execute(result['plan'], result['sha256'], self.out)
        self.assertFalse(self.out.exists())


if __name__ == '__main__':
    unittest.main()
