import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from workbench import pstack_help, pstack_recipes


# Position of each Markdown bullet in the source with this catalog digest.
PINNED_BULLETS = {
    'Understand': (7, 'explain-thread restate-request sharpen-prompt investigate-symptom explain-regression '
                      'recall-then-read explain-tradeoff resume-branch'),
    'Build': (18, 'reproduce-fix app-bug-video cheap-regression add-compatible-feature refactor-one-module '
                  'measure-slow-operation'),
    'Design and plan': (27, 'compare-prototypes design-before-build teach-package-first second-opinion '
                            'plan-small-prs plan-exact-migration'),
    'Review and ship': (36, 'review-whole-branch prove-and-maintain check-packages open-verified-pr follow-pr '
                            'land-stack'),
    'Away and back': (45, 'overnight-work overnight-audit catch-up-chat run-independent-queue '
                          'prepare-without-merge reflect-on-session simplify-last-reply'),
}


def output(*args):
    with contextlib.redirect_stdout(io.StringIO()) as stdout:
        pstack_recipes.main(args)
    return stdout.getvalue()


def lookup(*args):
    return json.loads(output(*args))


class PstackRecipeTests(unittest.TestCase):
    def test_list_and_show_cover_every_bullet_at_its_pinned_line(self):
        catalog = pstack_help._load_catalog()
        self.assertEqual(pstack_recipes.SOURCE_COMMIT, catalog['commit'])
        reference = next(row for row in catalog['entries'] if row['source'] == pstack_recipes.SOURCE_PATH)
        self.assertEqual(reference['sha256'], '5323aca73a39a3b607c2bb22cd33551fe893563dfd4b104df838da010e9fc702')
        source = f"{catalog['source']}/blob/{catalog['commit']}/pstack/{reference['source']}"
        listed = lookup('list')
        self.assertEqual(listed['source'], source)
        self.assertEqual(list(listed['sections']), reference['headings'][1:])
        self.assertEqual(sum(map(len, listed['sections'].values())), 33)
        for section, (start, keys) in PINNED_BULLETS.items():
            expected = list(zip(keys.split(), range(start, start + len(keys.split()))))
            observed = [(row['key'], row['line']) for row in listed['sections'][section]]
            self.assertEqual(observed, expected)
            for key, line in expected:
                with self.subTest(key=key):
                    shown = lookup('show', key)
                    self.assertEqual(shown['section'], section)
                    self.assertEqual(shown['source'], f'{source}#L{line}')
                    self.assertTrue(shown['scope'])
                    self.assertTrue(shown['prompt'])
                    self.assertTrue(shown['unfilled_fields'])
                    self.assertTrue(shown['local_help'])
                    for route in shown['local_help']:
                        self.assertTrue(route.startswith('python3 -m workbench.pstack_help scenario '))
                        name = route.split()[-1]
                        native = pstack_help._scenario(name, catalog)
                        self.assertEqual(native['status'], 'native-entry')

    def test_preserves_key_evidence_and_authorization_differences(self):
        for key, terms in {
            'investigate-symptom': ('证据', '先不要改代码'),
            'app-bug-video': ('只有 main', '视频', '录像驱动'),
            'add-compatible-feature': ('逐字节', '新行为'),
            'design-before-build': ('在我确认前', '原型'),
            'second-opinion': ('补丁', '纯聊天'),
            'plan-exact-migration': ('必须保留', '缺陷'),
            'review-whole-branch': ('不要改代码', 'Dropped'),
            'prove-and-maintain': ('交错', '重试', '重新验证'),
            'land-stack': ('合并授权', '门禁'),
            'overnight-work': ('工作树', '提交', '预算', '阻塞原因'),
            'overnight-audit': ('Attention', '缺少审查'),
            'run-independent-queue': ('各自', '1–24', '已有授权'),
            'prepare-without-merge': ('不要合并', 'verified', 'published'),
            'reflect-on-session': ('具体决定', '我批准'),
        }.items():
            with self.subTest(key=key):
                item = lookup('show', key)
                for term in terms:
                    self.assertIn(term, item['prompt'] + item['scope'])

    def test_follow_pr_status_is_a_distinct_copyable_request(self):
        active = lookup('show', 'follow-pr')
        status = lookup('show', 'follow-pr', '--status-only', '--set', 'pr=org/project#19')
        self.assertEqual(status['source'], active['source'])
        self.assertEqual(status['local_help'], ['python3 -m workbench.pstack_help scenario pr-status'])
        self.assertIn('python3 -m workbench.pstack_help scenario fix-bug', active['local_help'])
        self.assertIn('已有任务的修复授权', active['prompt'])
        self.assertIn('只查一次 org/project#19', status['prompt'])
        self.assertIn('不要改代码', status['prompt'])
        self.assertNotIn('fix-bug', status['prompt'])
        self.assertEqual(output('show', 'follow-pr', '--status-only', '--set', 'pr=org/project#19', '--prompt-only'),
                         status['prompt'] + '\n')

    def test_assignment_is_literal_and_missing_fields_stay_visible(self):
        text = r'{existing_output} = \1; $HOME'
        shown = lookup('show', 'add-compatible-feature', '--set', 'behavior=' + text)
        self.assertEqual(shown['unfilled_fields'], ['existing_output'])
        self.assertIn(text, shown['prompt'])
        filled = lookup('show', 'add-compatible-feature', '--set', 'behavior=' + text,
                        '--set', 'existing_output=line one\nline two')
        self.assertEqual(filled['unfilled_fields'], [])
        self.assertIn(text, filled['prompt'])
        self.assertIn('line one\nline two', filled['prompt'])

    def test_mistyped_fields_or_options_do_not_print_a_different_recipe(self):
        for args in (
            ('show', 'unknown'),
            ('show', 'land-stack', '--status-only'),
            ('show', 'follow-pr', '--set', 'bad=19'),
            ('show', 'follow-pr', '--set', 'pr'),
            ('show', 'follow-pr', '--set', 'pr= '),
            ('show', 'follow-pr', '--set', 'pr=1', '--set', 'pr=2'),
            ('show', 'follow-pr', '--execute'),
        ):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
                output(*args)
            self.assertEqual(e.exception.code, 2)

    def test_public_cli_prints_action_requests_without_executing_them(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as scratch:
            # Forbid even an attempted subprocess, network call, or filesystem write.
            # Invoke via run_module so imports and argparse follow the public entry point.
            instrument = """
import os
import runpy
import sys

def check(event, args):
    if (event == "open" and args[2] & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_TRUNC)
            or event in ("os.system", "subprocess.Popen", "os.posix_spawn")
            or event.startswith("socket.")):
        raise RuntimeError(event)

sys.addaudithook(check)
runpy.run_module("workbench.pstack_recipes", run_name="__main__")
"""
            text = '$(touch ran); `touch ran`'
            result = subprocess.run([sys.executable, '-B', '-c', instrument, 'show', 'land-stack',
                                     '--set', 'stack=' + text, '--prompt-only'],
                                    cwd=scratch, env={**os.environ, 'PYTHONPATH': str(root)},
                                    check=True, capture_output=True, text=True)
            self.assertIn(text, result.stdout)
            self.assertEqual(list(Path(scratch).iterdir()), [])


if __name__ == '__main__':
    unittest.main()
