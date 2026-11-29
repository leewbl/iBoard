"""Freeze a focused regression test before modifying the implementation."""
import hashlib
import json
import re
import subprocess
from pathlib import Path

from workbench import cli, local_vitest


COMMAND = ['node', '/workbench-regression/check.mjs']
VITEST = 'openclaw-vitest'
CRITERION_POLICY = 'criterion-v1'
CRITERION_INSTRUCTION = (
    'Inside tdd include "criterion": the exact ID of the acceptance criterion for the original fault. '
    'Use short constant markers that appear literally in the source, including the assertion message. '
    'For example, assert.equal(actual, expected, "PARTIAL_MINUTE"); copy PARTIAL_MINUTE as the red marker. '
    'Use an unrelated literal such as "WHOLE_MINUTES_CORRECT" for success. Neither marker may '
    'contain the other. Let the assertion report observed values separately. '
    'Choose the criterion whose expected user-visible behavior the test assertion directly checks. '
    'Use this ID for both adapters. If the criteria do not describe the fault, return blocked.'
)
KINDS = ('tdd-red', 'tdd-green')
REPORTS = {'TDD_RED': 'tdd-red', 'TDD_GREEN': 'tdd-green'}
STANDALONE_IMPORT_EXAMPLE = """import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
const subject = await import(pathToFileURL(resolve(process.cwd(), 'src/subject.mjs')).href);"""
STANDALONE_INSTRUCTION = (
    'For a standalone Node regression test return '
    '"tdd":{"path":"scripts/example.regression.test.mjs","source":"complete ESM source",'
    '"red":"specific assertion message","green":"specific success marker"}. Use node:assert/strict, '
    'assert the intended behavior with the red message, and print the green marker only after the assertion. '
    'Node executes the frozen script at /workbench-regression/check.mjs with the project root as process.cwd(). '
    'File-relative imports and import.meta.url resolve beside that external harness. Load application modules '
    'from the project root instead. Adapt this example to the tracked module and its real exports:\n'
    + STANDALONE_IMPORT_EXAMPLE + '\n'
    'The same frozen test runs first on the clean baseline and then on the candidate. '
    'Keep the ordinary reproduction, resolution, and neighboring tests in the plan. '
)
PLAN_INSTRUCTION = (STANDALONE_INSTRUCTION +
                    'Omit tdd if this focused test is impractical; an ordinary executable reproduction is still required.\n')
REQUIRED_INSTRUCTION = (
    'The selected task requires a focused regression. Include a tdd contract in the plan. '
    'If no supported test can demonstrate the original fault, return status blocked and explain why. '
    + STANDALONE_INSTRUCTION + '\n'
)
VITEST_INSTRUCTION = (
    'For an OpenClaw change with an existing Vitest project, first consider a native test. Return '
    '"tdd":{"adapter":"openclaw-vitest","project":"unit, unit-fast, gateway, or agents-core",'
    '"path":"src/.../example.regression.test.ts","source":"complete Vitest source",'
    '"red":"specific assertion message","test_name":"exact full test name"}. Include one focused Vitest '
    'top-level test using an expectation message. Import the real code using the repository test conventions. '
    'Choose the actual registered project for the new file; lightweight agent tests can belong to unit-fast. '
    'Keep the native project configuration untouched. A standalone test is appropriate if the native '
    'project cannot cover this scenario.\n'
)


class RegressionError(cli.WorkbenchError):
    pass


class MarkerMismatchError(RegressionError):
    pass


def regression_settings(settings):
    fields = ('image', 'candidate_image', 'source_mode', 'memory_mb', 'build_source_image')
    if not isinstance(settings, dict) or not all(key in settings for key in fields):
        raise RegressionError('required focused regression settings are missing')
    image, candidate, mode, memory, build = (settings[key] for key in fields)
    if (not isinstance(image, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', image)
            or (candidate is not None and (
                not isinstance(candidate, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', candidate)))
            or mode not in ('workspace', 'image') or type(memory) is not int or not 128 <= memory <= 8192
            or type(build) is not bool or (candidate is not None and build)
            or (mode == 'workspace' and (candidate is not None or build))):
        raise RegressionError('required focused regression settings are invalid')
    return {key: settings[key] for key in fields}


def require_intake(data, stage):
    if 'regression_policy' in data or 'regression_policy' in stage:
        if (data.get('regression_policy') != CRITERION_POLICY or stage.get('regression_policy') != CRITERION_POLICY
                or data.get('require_regression') is not True):
            raise RegressionError('focused regression criterion policy differs from the frozen intake')
    if 'require_regression' not in data and 'require_regression' not in stage and 'regression_settings' not in data:
        return False
    if (data.get('require_regression') is not True or stage.get('require_regression') is not True
            or data.get('kind') != 'bug' or any(data.get(key) is not None for key in
                                               ('adoption', 'phase_binding', 'verification_target'))):
        raise RegressionError('required focused regression differs from the approved new bug intake')
    frozen = data.get('regression_settings')
    if regression_settings(frozen) != frozen or frozen != regression_settings(stage.get('run_settings')):
        raise RegressionError('required focused regression settings differ from the frozen intake')
    return True


def baseline_image(data):
    settings = regression_settings(data.get('regression_settings'))
    if settings['source_mode'] == 'image' and data.get('baseline_replay'):
        return _built_image(data.get('regression_baseline_image'), data['base_commit'], settings['image'])
    return settings['image']


def verify_environment(data, kind, source_mode, image, memory_mb, commit):
    settings = regression_settings(data.get('regression_settings'))
    expected = baseline_image(data)
    if kind == 'tdd-green':
        expected = (_built_image(data.get('regression_candidate_image'), commit, expected)
                    if settings['build_source_image'] else settings['candidate_image'] or expected)
    if (kind not in KINDS or source_mode != settings['source_mode'] or type(memory_mb) is not int
            or memory_mb != settings['memory_mb'] or image != expected):
        raise RegressionError('focused regression execution differs from its frozen environment')


def _built_image(binding, commit, base_image):
    if (not isinstance(binding, dict) or binding.get('commit') != commit or binding.get('base_image') != base_image
            or not isinstance(binding.get('image'), str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', binding['image'])):
        raise RegressionError('focused regression lacks a matching source image build')
    return binding['image']


def contract(spec):
    if not isinstance(spec, dict):
        raise RegressionError('focused regression must be an object')
    native = spec.get('adapter') == VITEST
    required = {'adapter', 'project', 'path', 'source', 'red', 'test_name'} if native else {'path', 'source', 'red', 'green'}
    if 'criterion' in spec:
        required.add('criterion')
        if not isinstance(spec['criterion'], str) or not re.fullmatch(r'[A-Za-z0-9._-]+', spec['criterion']):
            raise RegressionError('focused regression criterion must be an exact acceptance criterion ID')
    if set(spec) != required:
        raise RegressionError('focused regression fields do not match its test adapter')
    path, source, red = (spec[key] for key in ('path', 'source', 'red'))
    green = spec['test_name'] if native else spec['green']
    if native:
        command(spec)
    elif not isinstance(path, str) or len(path) > 240 or not re.fullmatch(
            r'(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.regression\.test\.mjs', path):
        raise RegressionError('invalid standalone focused regression path')
    if not isinstance(source, str) or not source.strip() or '\0' in source or len(source.encode()) > 16_384:
        raise RegressionError('focused regression must be bounded JavaScript or TypeScript source')
    if any(not isinstance(s, str) or not s or s != s.strip() or len(s) > 160 or not s.isprintable()
           for s in (red, green)):
        raise RegressionError('focused regression needs distinct bounded red and green markers')
    if red in green or green in red:
        raise MarkerMismatchError('focused regression red and green markers must not contain each other')
    if red not in source or green not in source:
        raise MarkerMismatchError('focused regression source must contain both markers')
    return spec


def command(spec):
    if spec.get('adapter') != VITEST:
        return COMMAND
    try:
        return local_vitest.regression_command(spec['path'], spec['project'])
    except local_vitest.GuardError as error:
        raise RegressionError(str(error)) from error


def require_native_context(data, spec, source_mode, revision, kind):
    if spec.get('adapter') != VITEST:
        return
    repo = data['repo']
    base = data['base_commit']
    if source_mode != 'image' or json.loads(cli.git(repo, 'show', f'{base}:package.json')).get('name') != 'openclaw':
        raise RegressionError('native focused regression requires a source-verified OpenClaw image')
    path = destination(repo, spec)
    baseline_entry = cli.git(repo, 'ls-tree', base, '--', spec['path'])
    if baseline_entry or (kind == 'tdd-red' and (path.exists() or not path.parent.is_dir())):
        raise RegressionError('native baseline may mount only a new test under an existing source directory')
    if kind == 'tdd-green' and cli.git(
            repo, 'diff', '--name-only', base, revision, '--', 'test/vitest', 'test/setup.ts', 'test/setup',
            'package.json', 'pnpm-lock.yaml', 'tsconfig.json'):
        raise RegressionError('native focused regression requires unchanged Vitest configuration and dependencies')


def digest(spec):
    return hashlib.sha256(contract(spec)['source'].encode()).hexdigest()


def destination(workspace, spec):
    root = Path(workspace).resolve(strict=True)
    path = root / contract(spec)['path']
    if any(part.is_symlink() for part in (*path.parents, path) if part.is_relative_to(root)):
        raise RegressionError('focused regression path crosses a symlink')
    return path


def add_test(workspace, spec):
    path = destination(workspace, spec)
    ignored = subprocess.run(
        ['git', '-C', str(workspace), 'check-ignore', '--quiet', '--', spec['path']], timeout=30, check=False)
    if ignored.returncode != 1:
        raise RegressionError('focused regression path must be trackable in Git')
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open('xb') as file:
            file.write(contract(spec)['source'].encode())
    except FileExistsError as error:
        raise RegressionError('focused regression path must be new on the baseline') from error


def verify_test(workspace, spec, commit=None):
    path = destination(workspace, spec)
    try:
        if commit is None:
            content = path.read_bytes() if path.is_file() and path.stat().st_size <= 16_384 else b''
        else:
            entry = cli.git(workspace, 'ls-tree', commit, '--', spec['path'], timeout=30)
            if not entry.startswith(('100644 blob ', '100755 blob ')):
                raise RegressionError('candidate must keep the frozen focused regression as a regular Git blob')
            blob = entry.split()[2]
            size = cli.git(workspace, 'cat-file', '-s', blob, timeout=30)
            if not size.isdecimal() or int(size) > 16_384:
                raise RegressionError('candidate focused regression source exceeds size limit')
            content = subprocess.run(
                ['git', '-C', str(workspace), 'cat-file', 'blob', blob],
                capture_output=True, timeout=30, check=True).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise RegressionError('candidate focused regression source unavailable') from error
    if hashlib.sha256(content).hexdigest() != digest(spec):
        raise RegressionError('candidate changed the frozen focused regression test')


def expected(spec, kind):
    spec = contract(spec)
    if kind == 'tdd-red':
        return 1, spec['red']
    if kind == 'tdd-green':
        return 0, spec['test_name'] if spec.get('adapter') == VITEST else spec['green']
    raise RegressionError('invalid focused regression evidence type')


def matches(report, spec, kind):
    code, marker = expected(spec, kind)
    stdout, stderr = report.get('stdout'), report.get('stderr')
    if (not isinstance(stdout, str) or not isinstance(stderr, str)
            or report.get('command') != command(spec) or report.get('regression_sha256') != digest(spec)
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', str(report.get('image', '')))
            or report.get('workspace_read_only') is not True or report.get('exit_code') != code
            or report.get('expected_exit') != code or report.get('expected_marker') != marker
            or report.get('stdout_truncated') or report.get('stderr_truncated')):
        return False
    if spec.get('adapter') == VITEST:
        if (report.get('source_mode') != 'image' or report.get('regression_file') != spec['path']
                or report.get('regression_input') != ('isolated-input' if kind == 'tdd-red' else 'verified-image')):
            return False
        try:
            local_vitest.validate_regression_json(stdout, spec['path'], spec['test_name'],
                                                 red=marker if kind == 'tdd-red' else None, stderr=stderr)
        except local_vitest.GuardError:
            return False
        return True
    if kind == 'tdd-red':
        headers = {f'AssertionError [ERR_ASSERTION]: {marker}', f'AssertionError: {marker}'}
        return bool(headers.intersection(stderr.splitlines())) and spec['green'] not in stdout.splitlines()
    return marker in stdout.splitlines() and spec['red'] not in stderr


def require_criterion(data, spec):
    """Return the preselected acceptance ID, preserving the format of historical unbound tasks."""
    if 'regression_policy' not in data and (not isinstance(spec, dict) or 'criterion' not in spec):
        return None
    if data.get('regression_policy') != CRITERION_POLICY:
        raise RegressionError('focused regression criterion policy is missing or unsupported')
    criterion = spec.get('criterion') if isinstance(spec, dict) else None
    criteria = data.get('criteria')
    if (not isinstance(criterion, str) or not re.fullmatch(r'[A-Za-z0-9._-]+', criterion)
            or not isinstance(criteria, list)
            or not any(isinstance(row, dict) and row.get('id') == criterion for row in criteria)):
        raise RegressionError('focused regression must name an existing acceptance criterion')
    return criterion


def verify_baseline_review(ref, task_dir, criterion):
    """Check the original model response against the criterion bound before implementation."""
    from workbench import autopilot

    path = Path(task_dir) / 'baseline-review-model.json'
    if (not isinstance(ref, dict) or ref.get('path') != str(path) or path.is_symlink()
            or not path.is_file()):
        raise RegressionError('focused regression baseline review receipt is missing or misplaced')
    try:
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != ref.get('sha256'):
            raise RegressionError('focused regression baseline review receipt changed')
        raw = json.loads(content)
        if (not isinstance(raw, dict) or type(raw.get('exit_code')) is not int or raw['exit_code'] != 0
                or raw.get('timed_out') is not False or not isinstance(raw.get('stdout'), str)):
            raise RegressionError('focused regression baseline review did not complete')
        result = autopilot._result(raw['stdout'])
    except (OSError, ValueError, autopilot.AutopilotError) as error:
        raise RegressionError('focused regression baseline review is unreadable or invalid') from error
    if result.get('verdict') != 'PASS' or result.get('regression_criterion') != criterion:
        raise RegressionError('independent baseline review did not confirm the frozen regression criterion')


def validate_citations(assessments, criterion=None):
    for row in assessments:
        if (criterion is None or row['id'] == criterion) and REPORTS.keys() <= set(row['evidence']):
            return
    name = f' {criterion}' if criterion is not None else ' for the bug'
    raise RegressionError(f'the criterion{name} must cite both independent regression runs')
