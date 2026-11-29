"""Apply a bounded sequence of refactors, admitting each writer after the preceding evidence passes."""
import argparse
import json
import math
from pathlib import Path
import time
import uuid

from workbench import cli, project_verify, refactor, refactor_delivery, run_control
from workbench.task_lock import task_lock


ERRORS = refactor.ERRORS + (IndexError, RuntimeError)


def _git(repo, *args):
    return cli.git(repo, '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgSign=false',
                   '--literal-pathspecs', *args, timeout=30)


def _common(repo):
    return _git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')


def _plan(path, digest, repo, validate):
    payload = refactor._read(path, 180_000)
    if refactor._digest(payload) != digest:
        raise ValueError('sequence plan SHA-256 differs')
    plan = json.loads(payload)
    if (not isinstance(plan, dict) or set(plan) != {'schema', 'contract', 'units'}
            or type(plan['schema']) is not int or plan['schema'] != 1):
        raise ValueError('expected sequence schema 1, contract and units')
    contract, digest = refactor_delivery._reference(plan['contract'], 'contract')
    frozen = refactor.load_frozen(contract, digest)[0]
    units = plan['units']
    if not isinstance(units, list) or not 1 <= len(units) <= 8:
        raise ValueError('select one to eight units before starting')
    ids = set()
    for unit in units:
        if not isinstance(unit, dict) or set(unit) != {'id', 'instruction', 'paths', 'check'}:
            raise ValueError('each unit needs an id, instruction, exact paths and independent check')
        key = project_verify._slug(unit['id'])
        if key in ids:
            raise ValueError('duplicate unit id')
        ids.add(key)
        if (not isinstance(unit['instruction'], str) or not unit['instruction'].strip()
                or len(unit['instruction']) > 8000 or '\x00' in unit['instruction']):
            raise ValueError('invalid unit instruction')
        paths = unit['paths']
        if not isinstance(paths, list) or not 1 <= len(paths) <= 40 or len(set(paths)) != len(paths):
            raise ValueError('each unit needs one to forty distinct tracked files')
        for value in paths:
            project_verify._source_path(value)
            if not any(value == scope or value.startswith(scope + '/') for scope in frozen['spec']['scope']):
                raise ValueError('unit path is outside the original contract')
            tracked = _git(repo, 'ls-tree', '-z', frozen['baseline'], '--', value).rstrip('\0')
            if (not tracked.startswith(('100644 blob ', '100755 blob '))
                    or tracked.partition('\t')[2] != value):
                raise ValueError(f'unit path must be an exact tracked regular file: {value}')
        validate(unit['check'])
    return plan, frozen


def _clean(repo):
    if (_git(repo, 'status', '--porcelain=v1', '-z', '--untracked-files=all')
            or _git(repo, 'ls-files', '--others', '-z')):
        raise ValueError('sequence worktree or index is dirty')


def _remaining(state):
    seconds = int(state['deadline'] - time.time())
    if seconds < 1:
        raise ValueError('sequence time budget expired')
    return seconds


def _directory(root, index, suffix=''):
    return root / (f'check-{index}-{suffix}' if suffix else f'unit-{index}')


def _can_retry(folder, name):
    """Keep interrupted read-only runs for diagnosis; never overwrite any completed report."""
    if folder.is_symlink():
        raise ValueError('sequence evidence directory is symbolic')
    if folder.exists() and not (folder / name).exists():
        if not folder.is_dir():
            raise ValueError('sequence evidence path is not a directory')
        folder.rename(folder.with_name(folder.name + '-interrupted-' + uuid.uuid4().hex))


def _bound_report(folder, name, ref):
    path = folder / name
    if path.resolve(strict=True) != path or ref != {'path': str(path), 'sha256': cli.digest(path)}:
        raise ValueError(f'changed or unrelated sequence report: {path}')
    return path


def _report_ref(path):
    return {'path': str(path), 'sha256': cli.digest(path)}


def _unit_check(unit, revision, image, memory, folder, phase, ref, require_check):
    _bound_report(folder, 'check.json', ref)
    require_check(unit['check'], revision, image, memory, folder, phase, ref)


def _record_check(unit, revision, image, memory, folder, phase, remaining, observe, require_check):
    _can_retry(folder, 'check.json')
    path = folder / 'check.json'
    ref = (_report_ref(path) if path.exists()
           else observe(unit['check'], revision, image, memory, folder, phase, remaining()))
    _unit_check(unit, revision, image, memory, folder, phase, ref, require_check)
    return ref


def _behavior(work, base, candidate, plan, folder, ref, *, current):
    path = _bound_report(folder, 'report.json', ref)
    report = json.loads(refactor._read(path, 512_000))
    data = dict(repo=str(work), base_commit=base, refactor_contract=plan['contract'], refactor_result=ref)
    if report.get('status') != 'equivalent':
        if (report.get('status') != 'behavior-changed' or report.get('baseline') != base
                or report.get('candidate') != candidate or report.get('source') != refactor.SOURCE
                or report.get('schema') != cli.SCHEMA or report.get('contract_sha256') != plan['contract']['sha256']):
            raise ValueError(f'inconclusive public behavior evidence for candidate {candidate}')
        frozen, helpers, expected, containers = refactor_delivery._frozen(data)
        chain = list(refactor._steps(work, base, candidate, frozen['spec']['scope'], refactor._deadline(30)))
        steps = report['steps']
        if not 1 <= len(steps) <= len(chain):
            raise ValueError('inconclusive public behavior report: unexpected step count')
        commit = chain[len(steps) - 1]
        step = steps[-1]
        if (step.get('commit') != commit or step.get('status') != 'behavior-changed'
                or not refactor.IMAGE.fullmatch(str(step.get('image')))):
            raise ValueError('inconclusive public behavior report: unexpected failing revision')
        actual = refactor._receipts(folder / f'step-{len(steps)}', step['runs'], frozen['spec'], helpers,
                                    commit, step['image'], frozen['memory_mb'], containers)
        changes = {case: [field for field in refactor.OBSERVATION_FIELDS if observed[field] != expected[case][field]]
                   for case, observed in actual.items() if observed != expected[case]}
        if not changes or changes != step.get('differences') or actual != step.get('observed'):
            raise ValueError('inconclusive public behavior report: claimed changes differ from raw observations')
        summary = '; '.join(f'{case} ({", ".join(fields)})' for case, fields in changes.items())
        raise ValueError(f'public behavior changed at {commit}: {summary}')
    (refactor_delivery.require if current else refactor_delivery.require_revision)(data, candidate)
    return report['steps'][-1]['image']


def _lineage(work, row, unit):
    commit, parent = row['commit'], row['parent']
    if (not refactor.COMMIT.fullmatch(commit) or _git(work, 'rev-list', '--parents', '-n1', commit).split()
            != [commit, parent] or _git(work, 'rev-parse', commit + '^{tree}') != row['tree']):
        raise ValueError('unexpected unit commit, parent or tree')
    paths = _git(work, 'diff', '--name-only', '--no-renames', '-z', parent, commit, '--').rstrip('\0').split('\0')
    if not set(paths) <= set(unit['paths']):
        raise ValueError('unit commit includes paths outside the admitted batch')


def _accepted(root, work, plan, frozen, rows, require_check):
    parent, image = frozen['baseline'], frozen['image']
    memory = frozen['memory_mb']
    for index, row in enumerate(rows, 1):
        unit = plan['units'][index - 1]
        if row['id'] != unit['id'] or row['parent'] != parent or row['state'] != 'accepted':
            raise ValueError('accepted prefix does not match the frozen sequence')
        _lineage(work, row, unit)
        _unit_check(unit, parent, image, memory, _directory(root, index, 'before'), 'before',
                    row['before'], require_check)
        parent = row['commit']
        image = _behavior(work, frozen['baseline'], parent, plan, _directory(root, index), row['report'], current=False)
        _unit_check(unit, parent, image, memory, _directory(root, index, 'after'), 'after', row['after'], require_check)
        if set(row.get('retained', {})) != {u['id'] for u in plan['units'][:index - 1]}:
            raise ValueError('missing prior structural evidence at the admitted revision')
        for earlier, prior in enumerate(plan['units'][:index - 1], 1):
            _unit_check(prior, parent, image, memory, _directory(root, index, f'retain-{earlier}'),
                        'after', row['retained'][prior['id']], require_check)
    return parent, image


def _runner(root, repo, plan, frozen, state, writer, verify, observe, require_check):
    journal = root / 'sequence.json'
    work = root / 'worktree'
    save = lambda: cli.write(journal, state)
    remaining = lambda: _remaining(state)
    if state['status'] == 'blocked':
        return state
    if state['status'] not in ('running', 'complete'):
        raise ValueError('unrecognized sequence state')
    if not isinstance(state['units'], list) or len(state['units']) > len(plan['units']):
        raise ValueError('unit ledger differs from plan')
    if not work.exists() and not state['units'] and 'git_dir' not in state:
        run_control.admit(journal)
        remaining()
        _git(repo, 'worktree', 'add', '--detach', str(work), frozen['baseline'])
    def work_identity():
        if (work.is_symlink() or _git(work, 'rev-parse', '--show-toplevel') != str(work)
                or _common(work) != _common(repo) or _git(work, 'rev-parse', '--abbrev-ref', 'HEAD') != 'HEAD'):
            raise ValueError('sequence worktree identity changed')
        git_dir = _git(work, 'rev-parse', '--absolute-git-dir')
        if 'git_dir' in state and state['git_dir'] != git_dir:
            raise ValueError('sequence worktree registration changed')
        return git_dir
    state['git_dir'] = work_identity()
    save()
    rows = state['units']
    accepted = next((i for i, item in enumerate(rows) if item['state'] != 'accepted'), len(rows))
    if len(rows) - accepted > 1 or (state['status'] == 'complete' and accepted != len(plan['units'])):
        raise ValueError('a later unit exists before its predecessor passed')
    parent, image = _accepted(root, work, plan, frozen, rows[:accepted], require_check)
    memory = frozen['memory_mb']
    for n, unit in enumerate(plan['units'][accepted:], accepted + 1):
        before, behavior, after = _directory(root, n, 'before'), _directory(root, n), _directory(root, n, 'after')
        if len(rows) < n:
            row = {'id': unit['id'], 'parent': parent, 'state': 'before'}
            rows.append(row)
            save()
        else:
            row = rows[n - 1]
        if row['id'] != unit['id'] or row['parent'] != parent:
            raise ValueError('sequence ledger does not match unit order or parent')
        remaining()
        run_control.admit(journal)
        if row['state'] == 'before':
            _clean(work)
            if cli.sha(work, 'HEAD', timeout=15) != parent:
                raise ValueError('the next unit cannot start from this worktree head')
            row['before'] = _record_check(unit, parent, image, memory, before, 'before', remaining,
                                          observe, require_check)
            row['state'] = 'ready'
            save()
        _unit_check(unit, parent, image, memory, before, 'before', row['before'], require_check)
        if row['state'] == 'writing':
            raise ValueError('previous writer outcome is uncertain; retained workspace for inspection')
        if row['state'] == 'ready':
            if _accepted(root, work, plan, frozen, rows[:n - 1], require_check) != (parent, image):
                raise ValueError('previously accepted parent no longer matches its evidence')
            refactor.load_frozen(Path(plan['contract']['path']), plan['contract']['sha256'])
            _clean(work)
            if cli.sha(work, 'HEAD', timeout=15) != parent:
                raise ValueError('the writer parent has moved')
            run_control.admit(journal)
            remaining()
            row['state'] = 'writing'
            save()
            result = writer(work, {k: unit[k] for k in ('id', 'instruction', 'paths')}, remaining())
            if not isinstance(result, dict) or result.get('exit_code', 0) != 0:
                raise ValueError('writer did not complete the admitted unit')
            row['writer'] = result
            remaining()
            work_identity()
            if (cli.sha(work, 'HEAD', timeout=15) != parent or _git(work, 'diff', '--cached', '--name-only', '-z')
                    or _git(work, 'ls-files', '--others', '-z')):
                raise ValueError('writer changed Git history, staged changes or created untracked files')
            changed = _git(work, 'diff', '--name-only', '--no-renames', '-z', '--').rstrip('\0').split('\0')
            if not set(changed) <= set(unit['paths']):
                raise ValueError('writer produced no change or edited outside the admitted paths')
            for name in changed:
                if not (work / name).is_file() or (work / name).is_symlink():
                    raise ValueError('writer must retain tracked regular files')
            _git(work, 'add', '--', *changed)
            row.update(tree=_git(work, 'write-tree'), state='staged')
            save()
        if row['state'] == 'staged':
            run_control.admit(journal)
            if cli.sha(work, 'HEAD', timeout=15) == parent:
                remaining()
                if (_git(work, 'write-tree') != row['tree'] or _git(work, 'diff', '--name-only', '-z')
                        or _git(work, 'ls-files', '--others', '-z')):
                    raise ValueError('staged unit changed before commit')
                _git(work, 'commit', '-m', f"Preserve behavior while applying {unit['id']}",
                     '-m', 'Constraint: Apply exactly one ordered refactoring unit against the approved baseline.')
            row['commit'] = cli.sha(work, 'HEAD', timeout=15)
            _lineage(work, row, unit)
            row['state'] = 'verifying'
            save()
        _clean(work)
        if row['state'] not in ('verifying', 'after') or cli.sha(work, 'HEAD', timeout=15) != row['commit']:
            raise ValueError('unexpected sequence phase or candidate')
        _lineage(work, row, unit)
        if row['state'] == 'verifying' and 'report' not in row:
            run_control.admit(journal)
            _can_retry(behavior, 'report.json')
            path = behavior / 'report.json'
            if not path.exists():
                verify(repo=work, contract=Path(plan['contract']['path']), contract_sha256=plan['contract']['sha256'],
                       candidate=row['commit'], out=behavior, seconds=remaining())
            row['report'] = _report_ref(path)
            save()
        image = _behavior(work, frozen['baseline'], row['commit'], plan, behavior, row['report'], current=True)
        row['state'] = 'after'
        save()
        if 'after' not in row:
            run_control.admit(journal)
            row['after'] = _record_check(unit, row['commit'], image, memory, after, 'after', remaining,
                                         observe, require_check)
            save()
        _unit_check(unit, row['commit'], image, memory, after, 'after', row['after'], require_check)
        retained = row.setdefault('retained', {})
        for earlier, prior in enumerate(plan['units'][:n - 1], 1):
            folder = _directory(root, n, f'retain-{earlier}')
            if prior['id'] not in retained:
                run_control.admit(journal)
                retained[prior['id']] = _record_check(
                    prior, row['commit'], image, memory, folder, 'after', remaining, observe, require_check)
                save()
            _unit_check(prior, row['commit'], image, memory, folder, 'after', retained[prior['id']], require_check)
        run_control.admit(journal)
        remaining()
        row['state'] = 'accepted'
        save()
        parent = row['commit']
    parent, _ = _accepted(root, work, plan, frozen, state['units'], require_check)
    _clean(work)
    if cli.sha(work, 'HEAD', timeout=15) != parent:
        raise ValueError('accepted tip moved')
    if state['status'] != 'complete':
        run_control.admit(journal)
        remaining()
    state.update(status='complete', candidate=parent)
    save()
    return state


def run(repo, plan, sha256, out, seconds, *, writer=None, verify=None, observe=None, require_check=None):
    from workbench import refactor_unit_check
    if writer is None:
        from workbench.refactor_unit import edit as writer
    if type(seconds) is not int or not 1 <= seconds <= 86400:
        raise ValueError('sequence time budget must be between one second and one day')
    start = time.time()
    repo = Path(repo).expanduser().resolve(strict=True)
    plan_path = Path(plan).expanduser().absolute()
    plan, frozen = _plan(plan_path, sha256, repo, refactor_unit_check.validate)
    root = Path(out).expanduser().resolve()
    if (root.is_relative_to(repo) or repo.is_relative_to(root)
            or Path(plan['contract']['path']).is_relative_to(root) or plan_path.resolve().is_relative_to(root)):
        raise ValueError('select a fresh sequence output outside the repository and inputs')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    anchor = root / '.sequence-anchor'
    if anchor.is_symlink():
        raise ValueError('sequence lock anchor is unsafe')
    anchor.touch(exist_ok=True)
    journal = root / 'sequence.json'
    with task_lock(anchor, lock_name='.sequence.lock'), task_lock(anchor):
        binding = dict(repo=str(repo), git_common_dir=_common(repo), plan_sha256=sha256, base=frozen['baseline'],
                       workspace=str(root / 'worktree'), seconds=seconds)
        if journal.exists() or journal.is_symlink():
            state = json.loads(refactor._read(journal, 512_000))
            if (state['schema'] != 1 or any(state.get(k) != v for k, v in binding.items())
                    or not math.isfinite(state['started']) or state['deadline'] != state['started'] + seconds):
                raise ValueError('sequence journal has a different approval, budget or workspace')
        else:
            if any(path.name not in ('.sequence-anchor', '.sequence.lock', '.task.lock') for path in root.iterdir()):
                raise ValueError('fresh sequence output must be empty')
            state = dict(schema=1, **binding, started=start, deadline=start + seconds, status='running', units=[])
            cli.write(journal, state)
        try:
            return _runner(root, repo, plan, frozen, state, writer, verify or refactor.verify,
                           observe or refactor_unit_check.observe, require_check or refactor_unit_check.require)
        except run_control.Held:
            raise
        except ERRORS as error:
            state.pop('candidate', None)
            state.update(status='blocked', error=str(error))
            cli.write(journal, state)
            return state


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(dest='command', required=True).add_parser('run')
    for name in ('repo', 'plan', 'sha256', 'out'):
        cmd.add_argument('--' + name, required=True)
    cmd.add_argument('--seconds', type=int, required=True)
    args = parser.parse_args(argv)
    try:
        result = run(args.repo, args.plan, args.sha256, args.out, args.seconds)
    except ERRORS as error:
        parser.exit(1, str(error) + '\n')
    print(json.dumps(result, indent=2))
    return 0 if result['status'] == 'complete' else 1


if __name__ == '__main__':
    raise SystemExit(main())
