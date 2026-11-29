import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from workbench import pstack_help


class PstackHelpTests(unittest.TestCase):
    def lookup(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            pstack_help.main(args)
        return json.loads(output.getvalue())

    def test_named_scenarios_point_to_distinct_verification_lanes(self):
        expected = {
            'setup-models': 'model_profiles probe',
            'poteto-mode': 'poteto_mode list',
            'explain-performance-number': 'benchmark --explain-number',
            'test-first': 'start --kind bug --require-regression',
            'prove-bug-cause': 'start --kind bug --require-root-cause',
            'ketchup-video': 'ketchup_video collect',
            'make-bot-ui': 'bot_ui create',
            'bro': 'intent_review collect --mode bro',
            'in-your-own-words': 'intent_review collect --mode in-your-own-words',
            'reframe': 'intent_review collect --mode reframe',
            'sharpen': 'intent_review collect --mode sharpen',
            'technical-writing': 'technical_writing collect --mode technical-writing',
            'unslop': 'technical_writing collect --mode unslop',
            'typescript-best-practices': 'typescript_discipline check',
            'pr-status': 'pr_watch --mode check',
            'verify-pr': 'verify_pr',
            'verify-existing-fix': 'verify_existing_fix',
            'setup-benny': 'benny freeze',
            'triage-issue-reports': 'benny_triage',
            'benny-handoff': 'benny_handoff prepare',
            'benny-followup': 'benny_followup',
            'benny-reproduce': 'benny verify',
            'benny-reproduce-new': 'benny_reproduce reproduce',
            'benny-verify-candidate': 'benny_reproduce verify-candidate',
            'benny-repair': 'benny_repair',
            'benny-draft': 'benny_draft',
            'review-browser-recording': 'browser_recording',
            'review-pr': 'interrogate',
            'ship-stack': 'stack_ship plan',
            'inspect-task': 'pickup',
            'resume-task': 'resume',
            'pause-task': 'run_control hold',
            'autonomous-run': 'autonomous_run freeze',
            'autopilot-full': 'autopilot_full freeze',
            'generate-verify': 'project_verify create',
            'maintain-verify': 'project_verify maintain',
            'create-formal-verify': 'formal_verify create',
            'maintain-formal-verify': 'formal_verify maintain',
            'draw-statechart': 'statechart check',
        }
        for name, command in expected.items():
            with self.subTest(name=name):
                result = self.lookup('scenario', name)
                self.assertEqual(result['command'], 'python3 -m workbench.' + command)
                self.assertEqual(result['status'], 'native-entry')
                self.assertTrue(result['expected_evidence'])
                self.assertIn('/blob/' + result['pstack_commit'] + '/pstack/', result['pstack_source'])
        self.assertEqual(self.lookup('show', 'autopilot-full')['native_routes'][0]['scenario'], 'autopilot-full')

    def test_all_pinned_skill_names_resolve_to_their_local_plugin_guide(self):
        catalog = pstack_help._load_catalog()
        skills = [entry for entry in catalog['entries'] if entry['role'] == 'skill']
        self.assertEqual(len(skills), 62)
        for entry in skills:
            name = entry['metadata']['name']
            with self.subTest(name=name):
                result = pstack_help._show('/agent-workbench:' + name, catalog)
                self.assertEqual(result['plugin_command'], '/agent-workbench:' + name)
                guide = pstack_help.ROOT / result['plugin_guide']
                header = guide.read_text().split('\n---\n', 1)[0]
                self.assertIn('name: ' + name, header.splitlines())

    def test_babysit_exposes_the_three_review_repair_stages(self):
        routes = self.lookup('show', 'babysit')['native_routes']
        commands = {row['command'] for row in routes}
        self.assertTrue({'python3 -m workbench.review_repair freeze',
                         'python3 -m workbench.review_repair_reply',
                         'python3 -m workbench.review_repair_followup preview'} <= commands)

    def test_every_advertised_route_has_a_pinned_source_and_local_files(self):
        catalog = pstack_help._load_catalog()
        listed = self.lookup('list')
        self.assertEqual(listed['pstack_commit'], catalog['commit'])
        for name in listed['scenarios']:
            with self.subTest(name=name):
                route = pstack_help._scenario(name, catalog)
                self.assertEqual(route['status'], 'native-entry')
                self.assertTrue(route['command'])
                self.assertTrue(route['local_guide'])

    def test_catalog_only_and_prompt_guidance_have_no_runnable_route(self):
        for name, expected_status in (
            ('automations/benny/templates/configuration.example.yaml', 'catalog-only'),
            ('agents/poteto-agent.md', 'guidance-only'),
        ):
            with self.subTest(name=name):
                result = self.lookup('show', name)
                self.assertEqual(result['status'], expected_status)
                self.assertEqual(result['native_routes'], [])
        command = '/agent-workbench:principle-prove-it-works'
        result = self.lookup('show', command)
        self.assertEqual(result['plugin_command'], command)
        self.assertEqual(result['status'], 'native-entry')
        self.assertIn('final-review/*', result['guidance_stages'])

    def test_local_entry_is_withheld_when_implementation_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            guide = root / 'skills' / 'babysit' / 'SKILL.md'
            guide.parent.mkdir(parents=True)
            guide.write_text('Stale local guide', encoding='utf-8')
            with patch.object(pstack_help, 'ROOT', root):
                result = self.lookup('scenario', 'pr-status')
        self.assertEqual(result['status'], 'missing-local-files')
        self.assertIsNone(result['command'])
        self.assertIsNone(result['local_guide'])

    def test_name_and_path_match_and_unknown_entries_give_recovery_hint(self):
        with contextlib.redirect_stderr(io.StringIO()) as error:
            with self.assertRaises(SystemExit) as exited:
                self.lookup('show', 'not-an-available-skill')
        self.assertEqual(exited.exception.code, 2)
        self.assertIn('exact source path', error.getvalue())
        result = self.lookup('show', 'skills/poteto-mode/playbooks/hillclimb.md')
        self.assertEqual(result, self.lookup('show', 'hillclimb'))
        self.assertEqual(result['native_routes'][0]['scenario'], 'improve-performance')

    def test_catalog_version_mismatch_fails_without_rendering_a_route(self):
        with patch.object(pstack_help, 'PSTACK_COMMIT', 'different'):
            with self.assertRaisesRegex(ValueError, 'different pstack commits'):
                pstack_help._load_catalog()


if __name__ == '__main__':
    unittest.main()
