import hashlib
import unittest

from scripts.update_pstack_catalog import parse_markdown
from workbench import prompt_profiles, pstack_agents, pstack_help
from workbench.pstack_principles import PRINCIPLES


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class PstackGuidanceTests(unittest.TestCase):
    def test_all_skill_names_preserve_the_pinned_invocation_policy(self):
        catalog = pstack_help._load_catalog()
        entries = [row for row in catalog['entries'] if row['role'] == 'skill']
        # At this pin, the 59 Claude variants agree with the source flags; Benny uses the three source skills.
        self.assertEqual(catalog['commit'], '41e400932eca14f289e7db717a70455256b6d388')
        self.assertEqual(len({row['metadata']['name'] for row in entries}), 62)
        auto = set()
        for row in entries:
            name = row['metadata']['name']
            with self.subTest(skill=name):
                local = pstack_help.ROOT / 'skills' / name / 'SKILL.md'
                metadata, _, _ = parse_markdown(local.read_text(encoding='utf-8'))
                self.assertEqual(metadata['name'], name)
                expected = row['metadata'].get('disable-model-invocation', 'false')
                self.assertEqual(metadata.get('disable-model-invocation', 'false'), expected)
                if expected == 'false':
                    auto.add(name)
        self.assertEqual(auto, {'setup-pstack'})
        for name, expected in (
            ('typescript-best-practices', ['paths: ["**/*.ts", "**/*.tsx"]']),
            ('poteto-mode', ['icon: crown', 'color: yellow']),
        ):
            header = (pstack_help.ROOT / 'skills' / name / 'SKILL.md').read_text().split('\n---\n', 1)[0]
            for line in expected:
                self.assertIn(line, header.splitlines())

    def test_all_pinned_principles_reach_a_real_stage_with_individual_provenance(self):
        catalog = pstack_help._load_catalog()
        expected = {entry['source'] for entry in catalog['entries']
                    if entry['source'].startswith('skills/principle-')}
        self.assertEqual(len(expected), 24)
        self.assertEqual(set(PRINCIPLES), expected)
        for source, (phases, text) in PRINCIPLES.items():
            with self.subTest(source=source):
                for phase in phases:
                    guidance, receipt = prompt_profiles.guidance(phase, 'bug')
                    self.assertIn(text, guidance)
                    self.assertIn({'sources': [source], 'sha256': digest(text)}, receipt['sections'])
                    self.assertEqual(receipt['guidance_sha256'], digest(guidance))
                lookup = pstack_help._show(source, catalog)
                name = source.split('/')[1]
                self.assertEqual(lookup['plugin_command'], '/agent-workbench:' + name)
                self.assertEqual(lookup['plugin_guide'], source)
                path = pstack_help.ROOT / source
                header, body = path.read_text().split('\n---\n', 1)
                self.assertIn('name: ' + name, header.splitlines())
                self.assertIn('disable-model-invocation: true', header.splitlines())
                self.assertEqual(body.strip(), text)
                if source == 'skills/principle-attack-the-premise/SKILL.md':
                    self.assertEqual(lookup['status'], 'native-entry')
                    self.assertEqual([route['scenario'] for route in lookup['native_routes']],
                                     ['diagnose-repeated-failure'])
                    self.assertIn('premise-diagnosis/*', lookup['guidance_stages'])
                elif source == 'skills/principle-guard-the-context-window/SKILL.md':
                    self.assertEqual(lookup['status'], 'native-entry')
                    self.assertEqual([(route['scenario'], route['command']) for route in lookup['native_routes']],
                                     [('review-large-change', 'python3 -m workbench.start')])
                elif source == 'skills/principle-sequence-verifiable-units/SKILL.md':
                    self.assertEqual([(route['scenario'], route['command']) for route in lookup['native_routes']],
                                     [('verify-each-refactor-unit', 'python3 -m workbench.refactor_sequence run')])
                elif source == 'skills/principle-explain-the-number/SKILL.md':
                    self.assertEqual(lookup['status'], 'native-entry')
                    self.assertEqual([(route['scenario'], route['command']) for route in lookup['native_routes']],
                                     [('explain-performance-number', 'python3 -m workbench.benchmark --explain-number')])
                else:
                    self.assertEqual(lookup['status'], 'native-entry')
                    self.assertEqual(lookup['native_routes'], [])
                self.assertTrue(set(phases) <= {stage.split('/')[0] for stage in lookup['guidance_stages']})

    def test_roles_apply_only_to_their_execution_paths(self):
        catalog = pstack_help._load_catalog()
        expected = {row['source'] for row in catalog['entries'] if row['role'] == 'agent-prompt'}
        _, ordinary = prompt_profiles.guidance('implementation', 'feature')
        _, delegated = prompt_profiles.guidance('implementation', 'feature', delegated=True)
        _, benny = prompt_profiles.guidance('repair-2', 'bug', benny=True)
        actual = (set(delegated['sources']) | set(benny['sources'])) & expected
        self.assertFalse(expected & set(ordinary['sources']))
        self.assertEqual(actual, {pstack_agents.POTETO_AGENT, pstack_agents.WORKER, pstack_agents.BENNY_OPERATOR})
        self.assertEqual(benny['phase'], 'repair')
        for role in ('benny-triage', 'comment-review', 'swarm-investigation'):
            text, receipt = prompt_profiles.specialist(role)
            self.assertEqual(receipt['guidance_sha256'], digest(text))
            actual.update(receipt['sources'])
            for source in receipt['sources']:
                self.assertIn(role + '/*', pstack_help._show(source, catalog)['guidance_stages'])
        self.assertEqual(actual, expected)
