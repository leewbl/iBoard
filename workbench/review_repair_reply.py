"""Draft a local reply to the exact review discussion that authorized a bug repair."""
import argparse
import hashlib
import json
from pathlib import Path

from workbench import cli, delivery, pr_watch, review_repair, start, tdd
from workbench.task_lock import task_lock


class ReplyError(ValueError):
    pass


def _checked_report(ref, task):
    path = Path(ref['path'])
    if path.parent != task.parent or path.is_symlink():
        raise ReplyError('review and regression reports must belong to this repair task')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != ref['sha256']:
        raise ReplyError('repair evidence changed after verification')
    return json.loads(raw)


def _body(proof):
    lines = [f"Verified local candidate `{proof['candidate']}` against PR head `{proof['head']}`.",
             '', f"Focused regression: `{proof['regression_path']}`."]
    for outcome, prefix in (('Failed on the original PR head', 'TDD_RED'), ('Passed on the candidate', 'TDD_GREEN')):
        owner = proof['runs'][prefix + '_OWNER']
        verifier = proof['runs'][prefix]
        lines.append(f"- {outcome}. Implementer report `{owner['sha256']}`, "
                     f"independent verifier report `{verifier['sha256']}`.")
    lines.append('')
    for criterion in proof['criteria']:
        refs = ', '.join(f"{label} `{digest}`" for label, digest in criterion['proof'].items())
        lines.append(f"Criterion `{criterion['id']}` passed: {criterion['text']}\nEvidence: {refs}.")
    return '\n'.join(lines)


def verified_reply(plan, expected_sha256, task):
    """Revalidate local proof for a frozen repair without making a remote observation."""
    task = Path(task).expanduser().absolute()
    with task_lock(task):
        frozen = review_repair.load_frozen(plan, expected_sha256)
        data = review_repair.verify_origin(frozen, expected_sha256, task)
        stage = start._read_input_stage(task)
        state_path = task.with_name('autopilot.json')
        if state_path.is_symlink():
            raise ReplyError('local workflow state must belong to this repair task')
        state = cli.read(state_path)
        head = state.get('candidate_commit')
        spec = data.get('regression_test')
        criterion = frozen['contract']['criterion']
        if (state.get('phase') != 'delivery' or data['status'] != 'paused'
                or stage['phase'] != 'ready' or stage['run_settings']['pr_repo'] is not None
                or data['base_commit'] != frozen['head'] or not pr_watch.SHA.fullmatch(str(head))
                or state.get('issue_digest') != stage['request_digest']
                or state.get('input_digest') != stage['input_digest']
                or any(state.get(key) is not None for key in ('delivery', 'published_pr', 'verification'))):
            raise ReplyError('repair has not reached local delivery for the frozen request and revisions')
        if (not tdd.require_intake(data, stage) or state.get('require_regression') is not True
                or state.get('regression_policy') != tdd.CRITERION_POLICY
                or state.get('regression_settings') != data['regression_settings']
                or not spec or tdd.require_criterion(data, spec) != criterion['id']
                or data['criteria'] != [{**criterion, 'revision': 1}]
                or state['plan'].get('criteria') != [criterion] or state['plan'].get('tdd') != spec):
            raise ReplyError('local repair differs from the approved criterion or focused regression')
        cli.git(data['repo'], 'merge-base', '--is-ancestor', frozen['head'], head, timeout=30)
        actual, errors = cli.evidence_gate(data, head)
        if actual != head or errors:
            raise ReplyError('repair evidence gate failed: ' + '; '.join(errors))
        item = delivery._independent_verification(data, head)
        review = _checked_report(item, task)
        reports = review['reports']
        if (state.get('tdd_red_reports') != [reports[key]['path'] for key in ('TDD_RED_OWNER', 'TDD_RED')]
                or state.get('regression_baseline_review') != review['regression_baseline_review']):
            raise ReplyError('original baseline regression evidence differs from the independent review')
        runs = {}
        for label in ('TDD_RED_OWNER', 'TDD_RED', 'TDD_GREEN_OWNER', 'TDD_GREEN'):
            ref = reports[label]
            run = _checked_report(ref, task)
            runs[label] = {'sha256': ref['sha256'], **{key: run[key] for key in ('actor', 'commit', 'exit_code')}}
        criteria = []
        for assessment in review['assessments']:
            accepted = cli.find_criterion(data, assessment['id'])
            criteria.append({**accepted, 'proof': {ref: reports[ref]['sha256'] for ref in assessment['evidence']}})
        proof = {'schema': cli.SCHEMA, 'mode': 'local-review-repair-reply', 'status': 'verified-local-candidate',
                 **{key: frozen[key] for key in ('repo', 'pr', 'thread', 'comment', 'base', 'head')},
                 'task': str(task), 'candidate': head, 'runs': runs, 'criteria': criteria,
                 'regression_path': spec['path'], 'inputs': {
                     'plan': expected_sha256, 'discussion': frozen['discussion_sha256'], 'task': cli.digest(task),
                     'origin': cli.digest(task.with_name(review_repair.ORIGIN)), 'state': cli.digest(state_path),
                     'intake': cli.digest(task.with_name('input-stage.json')), 'request': stage['request_digest'],
                     'criteria': cli.criteria_digest(data), 'regression': tdd.digest(spec),
                     'independent_review': item['sha256']}}
        proof['body'] = _body(proof)
        return proof


def draft(plan, expected_sha256, task, output, *, reader=None, timeout=60):
    """Save a new draft only while the original PR head and complete discussion still match."""
    task = Path(task).expanduser().absolute()
    with task_lock(task):
        proof = verified_reply(plan, expected_sha256, task)
        path = Path(output).expanduser().absolute()
        if path.exists() or path.is_symlink() or path.resolve().is_relative_to(Path(cli.read(task)['repo']).resolve()):
            raise ReplyError('select a new draft file outside the candidate worktree')
        frozen = review_repair.load_frozen(plan, expected_sha256)
        current = review_repair.refresh(frozen, reader=reader, timeout=timeout)
        if verified_reply(plan, expected_sha256, task) != proof:
            raise ReplyError('local repair evidence changed during discussion refresh')
        record = {**proof, 'delivery_status': 'pending-push', 'observed_at': current['observed_at'],
                  'body': proof['body'] + '\n\nPush to this PR is pending.'}
        raw = (json.dumps(record, indent=2, ensure_ascii=False) + '\n').encode('utf-8')
        review_repair._new(path, raw)
        return {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(), 'candidate': proof['candidate'],
                'delivery_status': record['delivery_status']}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', required=True)
    parser.add_argument('--expected-sha256', '--sha256', required=True)
    parser.add_argument('--task', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--timeout', type=int, default=60)
    args = parser.parse_args(argv)
    try:
        result = draft(args.plan, args.expected_sha256, args.task, args.output, timeout=args.timeout)
    except (OSError, ValueError, KeyError, TypeError, cli.WorkbenchError, start.StartError,
            delivery.DeliveryError, pr_watch.WatchError) as error:
        parser.exit(1, f'{error}\n')
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
