"""Run a controlled Arena synthesis experiment on macOS with two real read-only Codex reviews."""

import argparse
import hashlib
import json
import secrets
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from model import codex_review
from workbench import arena, cli


SOURCES = {
    'baseline': 'function normalize(name) {\n  return name;\n}',
    'A1': 'function normalize(name) {\n  return name.trim().toLowerCase();\n}',
    'A2': 'function normalize(name = "") {\n  return name.toLowerCase().trim();\n}',
    'transfer': 'function normalize(name = "") {\n  return name.trim().toLowerCase();\n}',
    'different': 'function normalize(name) {\n  return name.normalize("NFC").trim().toLowerCase();\n}',
}
CLI = '\nmodule.exports = { normalize };\nif (require.main === module) console.log(normalize(process.argv[2]));\n'
CHECK = '''const assert = require('node:assert/strict');
const { normalize } = require('./name.cjs');
try {
  assert.equal(normalize('  NoRA  '), 'nora');
  assert.equal(normalize(''), '');
  console.log('EXISTING_NAME_CASES_PASSED');
} catch (error) {
  console.error(error.name);
  process.exitCode = 1;
}
'''
GRAFT = {'from': 'A2', 'what': 'Handle an omitted name argument by normalizing it to an empty string.'}
RUBRIC = [{'id': key, 'text': text} for key, text in (
    ('normal', 'Trim supplied names and lowercase them.'),
    ('empty', 'Preserve the empty string.'),
    ('scope', 'Limit edits to the normalization implementation.'))]
PROFILE = '(version 1)(allow default)(deny network*)(deny file-write*)'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def command(args, cwd, timeout=20):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)


def node(work, *args, timeout=20):
    return command(['/usr/bin/sandbox-exec', '-p', PROFILE, 'node', *args], work, timeout)


def score():
    return {'recommendation': 'A1', 'candidates': [
        {'id': key, 'scores': [{'criterion': row['id'], 'score': value, 'why': 'Fixed score for the controlled base.'}
                              for row in RUBRIC]} for key, value in [('A1', 4), ('A2', 3)]]}


def experiment(parent, repo, variant, model):
    started = time.monotonic()
    log, tests = [], []
    def writer(work, prompt, timeout, **kwargs):
        label = work.parent.name
        edit = label if label in ('A1', 'A2') else variant
        (work / 'name.cjs').write_text(SOURCES[edit] + CLI)
        reply = {'status': 'ready', 'rationale': 'Controlled fixture patch.'}
        if label == 'synthesis':
            reply.update(grafts=[GRAFT], rejected=[])
        return {'exit_code': 0, 'timed_out': False, 'stdout': json.dumps(reply)}

    def judge(prompt, configured, timeout):
        if not prompt.startswith('Independently verify the synthesized'):
            return score()
        if log:
            raise RuntimeError('one independent provider call is allowed per condition')
        if str(parent) in prompt:
            raise RuntimeError('local workspace paths appeared in the blind review packet')
        stamp = time.monotonic()
        answer = codex_review.review(prompt, configured, min(timeout, 100))
        log.append({'requested_model': configured, 'prompt_sha256': sha(prompt.encode()),
                    'seconds': round(time.monotonic() - stamp, 3), 'answer': answer})
        return answer

    def verify(work, image, argv, timeout, **kwargs):
        assert argv == ['node', '/workspace/check.cjs'] and kwargs['workspace_read_only']
        result = node(work, 'check.cjs', timeout=timeout)
        tests.append({'stage': work.parent.name, 'head': cli.sha(work, 'HEAD'), 'exit': result.returncode,
                      'stdout': result.stdout, 'stderr_sha256': sha(result.stderr.encode())})
        # Arena's Boolean lifecycle fields are adapter compatibility signals here.
        # Both the receipt label and stdout identify the source of the actual observations.
        return {'image': 'macOS-sandbox-exec/local-node', 'command': ['node', 'check.cjs'],
                'workspace_read_only': True, 'exit_code': result.returncode,
                'stdout': 'Local macOS sandbox-exec Node adapter; no Docker container was used.\n' + result.stdout,
                'stderr': result.stderr, 'container_created': True, 'cleanup_confirmed': True}

    manifest = parent / 'manifest.json'
    manifest.write_text(json.dumps({'repo': str(repo), 'request': 'Trim and lowercase supplied names; preserve empty input.',
                                   'files': ['name.cjs'], 'judge_model': model, 'runners': [{'provider': 'glm'}] * 2,
                                   'concurrency': 1, 'seconds': 125, 'rubric': RUBRIC, 'image': 'local-node-adapter',
                                   'check': {'command': ['node', '/workspace/check.cjs'], 'exit_code': 0,
                                             'marker': 'EXISTING_NAME_CASES_PASSED'}}))
    root = parent / ('run-' + secrets.token_hex(6))
    run = arena.run(manifest, root, editor=writer, judge=judge, picker=lambda *args: json.dumps(score()), sandbox=verify)
    probes = {}
    for seat in ('A1', 'A2', 'synthesis', 'independent'):
        work = root / seat / 'source'
        if not work.exists():
            continue
        observation = node(work, 'name.cjs')
        probes[seat] = {'head': cli.sha(work, 'HEAD'), 'omitted_exit': observation.returncode,
                        'stdout': observation.stdout, 'error_type': 'TypeError' if 'TypeError' in observation.stderr else None}
    packet = root / 'synthesis/graft-review.json'
    return {'run_label': root.name, 'status': run['status'], 'reason': run.get('reason'), 'exported': (root / 'result.patch').is_file(),
            'selected_candidate': run.get('base_candidate'), 'baseline': run['baseline'],
            'frozen_behavior_runs': tests, 'post_review_probes': probes, 'independent_calls': log,
            'graft_packet': json.loads(packet.read_bytes()) if packet.exists() else None,
            'graft_packet_sha256': cli.digest(packet) if packet.exists() else None,
            'total_seconds': round(time.monotonic() - started, 3)}


def audit(parent, record):
    repo = parent / 'repository'
    for variant, condition in record['conditions'].items():
        success = variant == 'transfer'
        root = parent / condition['run_label']
        result = cli.read(root / 'result.json')
        review = cli.read(root / 'synthesis/independent-review.json')
        packet = condition['graft_packet']
        assert packet == json.loads((root / 'synthesis/graft-review.json').read_bytes())
        assert packet['grafts'] == [GRAFT] and packet['base'] == 'A1'
        base = cli.sha(root / 'A1/source', 'HEAD')
        donor = cli.sha(root / 'A2/source', 'HEAD')
        final = cli.sha(root / 'synthesis/source', 'HEAD')
        assert packet['base_commit'] == base and packet['final_commit'] == final
        assert packet['candidate_commits'] == {'A1': base, 'A2': donor}
        for revision, recorded in ((donor, packet['base_to_donor']['A2']), (final, packet['base_to_final'])):
            delta = subprocess.check_output(['git', 'diff', '--no-ext-diff', '--no-textconv',
                                             '--no-color', '--no-renames', base, revision, '--'], cwd=repo)
            assert recorded.encode('utf-8') == delta
        assert condition['selected_candidate'] == 'A1' and condition['baseline'] == cli.sha(repo, 'HEAD')
        assert review['graft_review_sha256'] == condition['graft_packet_sha256'] == cli.digest(root / 'synthesis/graft-review.json')
        assert review['verdict'] == ('PASS' if success else 'FAIL') and len(condition['independent_calls']) == 1
        assert condition['independent_calls'][0]['answer']['verdict'] == review['verdict']
        assert condition['exported'] == success and condition['status'] == ('verified' if success else 'blocked')
        if success:
            assert cli.digest(root / 'result.patch') == result['patch_sha256']
            citation, = review['graft_evidence']
            assert citation['from'] == 'A2' and citation['donor_line'] in packet['base_to_donor']['A2'].splitlines()
            assert citation['final_line'] in packet['base_to_final'].splitlines()
        assert {test['stage'] for test in condition['frozen_behavior_runs']} == {'baseline', 'A1', 'A2', 'synthesis', 'independent'}
        for test in condition['frozen_behavior_runs']:
            path = root / test['stage']
            raw = cli.read(path / 'sandbox.json')
            assert test['head'] == raw['commit'] == cli.sha(path / 'source', 'HEAD')
            assert test['exit'] == raw['exit_code'] == (1 if test['stage'] == 'baseline' else 0)
            assert ('EXISTING_NAME_CASES_PASSED' in test['stdout']) == (test['exit'] == 0)
        for label, probe in condition['post_review_probes'].items():
            expected = label == 'A2' or label in ('synthesis', 'independent') and success
            assert probe['omitted_exit'] == (0 if expected else 1)
            assert probe['stdout'] == ('\n' if expected else '')
            assert probe['error_type'] == (None if expected else 'TypeError')
        assert not cli.git(repo, 'status', '--porcelain')
    assert len(record['conditions']) == 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New experiment directory outside the workbench')
    parser.add_argument('--model', default='gpt-6.1-terra')
    args = parser.parse_args()
    parent = args.output.expanduser().resolve()
    if parent.is_relative_to(Path(__file__).resolve().parents[2]):
        parser.error('choose a new output directory outside the workbench')
    parent.mkdir(mode=0o700, exist_ok=False)
    repo = parent / 'repository'
    subprocess.run(['git', 'init', '-q', repo], check=True)
    cli.git(repo, 'config', 'user.email', 'fixture@example.invalid')
    cli.git(repo, 'config', 'user.name', 'Arena fixture')
    (repo / 'name.cjs').write_text(SOURCES['baseline'] + CLI)
    (repo / 'check.cjs').write_text(CHECK)
    cli.git(repo, 'add', '.')
    cli.git(repo, 'commit', '-qm', 'Seed disposable name normalizer')
    record = {'purpose': 'Check the independent Arena graft verdict for an actual donor transfer and false attribution.',
              'scope': 'Controlled fixture, not OpenClaw. Real Git worktrees and host Node assertions ran under macOS sandbox-exec. '
                       'Docker was not used. Candidate editors, both scorecards, base choice and synthesis patches were controlled. '
                       'Only the two independent final reviews used the named, read-only Codex CLI model. The omitted-name '
                       'behavior probes ran after model judgment and were not provided to the reviewer.',
              'blinding': 'Candidate labels, the task, rubric, frozen assertions, and donor rationale were identical across conditions. '
                          'Each Arena output directory used a random neutral ID. The adapter rejected an independent prompt if it '
                          'contained the experiment directory. Codex received no condition name or post-review omitted-argument results.',
              'sandbox_profile': PROFILE, 'rubric': RUBRIC, 'frozen_assertions': CHECK, 'graft_claim': GRAFT,
              'node': command(['node', '--version'], repo).stdout.strip(),
              'codex_cli': command(['codex', '--version'], repo).stdout.strip(), 'conditions': {}}
    for variant in ('transfer', 'different'):
        record['conditions'][variant] = experiment(parent, repo, variant, args.model)
        (parent / 'summary.json').write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
        print(variant, record['conditions'][variant]['status'], flush=True)
    audit(parent, record)


if __name__ == '__main__':
    main()
