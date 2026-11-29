"""Freeze one selected review discussion and launch its owner-defined local functional repair."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from workbench import autopilot, cli, delivery, pr_watch, review_discussion, start, tdd, workflow


MODE = 'review-repair'
ORIGIN = 'review-repair-origin.json'
MAX_PLAN = 8 * 1024 * 1024
ERRORS = (ValueError, OSError, cli.WorkbenchError, start.StartError, workflow.WorkflowError,
          autopilot.AutopilotError, pr_watch.WatchError, delivery.DeliveryError)


def _read(path, limit):
    path = Path(path).expanduser()
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'expected a regular file: {path}')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f'input exceeds the size bound: {path}')
    return raw


def _bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()


def _new(path, raw):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent) as staged:
        staged.write(raw)
        staged.flush()
        os.fsync(staged.fileno())
        os.link(staged.name, path)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def discussion_digest(discussion):
    return _sha(_bytes({k: v for k, v in discussion.items() if k != 'observed_at'}))


def _text(value, limit):
    return isinstance(value, str) and 0 < len(value) <= limit and bool(value.strip()) and '\x00' not in value


def _identity(plan):
    if (not pr_watch.REPO.fullmatch(str(plan.get('repo', ''))) or type(plan.get('pr')) is not int or plan['pr'] < 1
            or not all(_text(plan.get(key), 256) for key in ('thread', 'comment'))
            or not all(isinstance(plan.get(key), str) and pr_watch.SHA.fullmatch(plan[key]) for key in ('base', 'head'))
            or not isinstance(plan.get('task_id'), str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', plan['task_id'])):
        raise ValueError('select one repository, PR, thread, root comment, exact revisions and task ID')


def _contract(value):
    if (not isinstance(value, dict) or set(value) != {'kind', 'issue', 'criterion'}
            or value['kind'] != 'ordinary-functional' or not _text(value['issue'], 64_000)):
        raise ValueError('supply an ordinary-functional owner contract with a nonempty issue')
    criterion = value['criterion']
    if (not isinstance(criterion, dict) or set(criterion) != {'id', 'text'}
            or not isinstance(criterion['id'], str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,128}', criterion['id'])
            or not _text(criterion['text'], 4000) or criterion['text'] != criterion['text'].strip()):
        raise ValueError('supply one named acceptance criterion for the original functional fault')
    return value


class _OpenPull:
    def __init__(self, reader):
        self.reader = reader

    def set_deadline(self, deadline):
        self.reader.set_deadline(deadline)

    def page(self, *args):
        page = self.reader.page(*args)
        pull = page.get('pullRequest') if isinstance(page, dict) else None
        if not isinstance(pull, dict) or pull.get('state') != 'OPEN':
            raise ValueError('the selected review must belong to an open PR')
        return page


def _validate_discussion(plan, data):
    if (not isinstance(data, dict) or data.get('status') != 'unresolved' or data.get('outdated') is not False
            or any(data.get(k) != plan[k] for k in ('repo', 'pr', 'thread', 'base', 'head'))
            or not _text(data.get('path'), 4096) or data['path'].startswith('/')
            or any(p in ('', '.', '..') for p in data['path'].split('/'))):
        raise ValueError('expected the selected unresolved, current discussion and file')
    rows = data.get('comments')
    if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
        raise ValueError('review comments are missing')
    url = f"https://github.com/{plan['repo']}/pull/{plan['pr']}#discussion_r"
    seen = set()
    for i, row in enumerate(rows):
        if (not isinstance(row, dict) or not _text(row.get('id'), 256) or row['id'] in seen
                or not isinstance(row.get('body'), str) or 'replyTo' not in row or 'author' not in row
                or not all(_text(row.get(k), 64) for k in ('createdAt', 'updatedAt'))
                or not re.fullmatch(re.escape(url) + r'[1-9][0-9]*', str(row.get('url')), re.IGNORECASE)
                or type(row.get('outdated')) is not bool or not {'commit', 'originalCommit'} <= row.keys()
                or any(ref is not None and (not isinstance(ref, dict) or not pr_watch.SHA.fullmatch(str(ref.get('oid'))))
                       for ref in (row['commit'], row['originalCommit']))):
            raise ValueError('incomplete review comment identity, timestamps or content')
        if i == 0:
            if row['id'] != plan['comment'] or row['replyTo'] is not None or row['outdated']:
                raise ValueError('select the current root comment of this thread')
        elif not isinstance(row['replyTo'], dict) or row['replyTo'].get('id') not in seen:
            raise ValueError('a reply does not belong to the selected review discussion')
        seen.add(row['id'])


def _observe(plan, reader, timeout):
    data = review_discussion.read(plan['repo'], plan['pr'], plan['thread'], expected_head=plan['head'],
                                  expected_base=plan['base'], include_anchor=True, timeout=timeout,
                                  reader=_OpenPull(reader or review_discussion.DiscussionReader()))
    _validate_discussion(plan, data)
    return data


def freeze(*, repo, pr, thread, comment, base, head, task_id, contract, output, reader=None, timeout=60):
    plan = dict(schema=cli.SCHEMA, mode=MODE, repo=repo, pr=pr, thread=thread, comment=comment,
                base=base, head=head, task_id=task_id)
    _identity(plan)
    plan['contract'] = _contract(json.loads(_read(contract, 300_000)))
    plan['discussion'] = _observe(plan, reader, timeout)
    plan['discussion_sha256'] = discussion_digest(plan['discussion'])
    raw = _bytes(plan)
    if len(raw) > MAX_PLAN:
        raise ValueError('serialized review exceeds the bounded plan size')
    _new(output, raw)
    return dict(plan=str(Path(output).expanduser().resolve()), sha256=_sha(raw),
                discussion_sha256=plan['discussion_sha256'])


def load_frozen(plan, expected_sha256):
    raw = _read(plan, MAX_PLAN)
    if _sha(raw) != expected_sha256:
        raise ValueError('approved review repair plan digest differs')
    frozen = json.loads(raw)
    if (not isinstance(frozen, dict) or frozen.get('schema') != cli.SCHEMA or frozen.get('mode') != MODE):
        raise ValueError('invalid review repair plan')
    _identity(frozen)
    _contract(frozen.get('contract'))
    _validate_discussion(frozen, frozen.get('discussion'))
    if discussion_digest(frozen['discussion']) != frozen.get('discussion_sha256'):
        raise ValueError('frozen discussion digest differs')
    return frozen


def refresh(frozen, *, reader=None, timeout=60):
    current = _observe(frozen, reader, timeout)
    if discussion_digest(current) != frozen['discussion_sha256']:
        raise ValueError('selected discussion changed since approval')
    return current


def _source(frozen, digest):
    return f"{frozen['discussion']['comments'][0]['url']} (local review repair {digest})"


def _common_dir(checkout):
    return cli.git(checkout, 'rev-parse', '--path-format=absolute', '--git-common-dir', timeout=15)


def verify_origin(frozen, expected_sha256, task):
    task = Path(task).expanduser().absolute()
    if task.is_symlink() or task.name != 'task.json':
        raise ValueError('select the original repair task')
    task = task.resolve(strict=True)
    data = cli.read(task)
    receipt = json.loads(_read(task.with_name(ORIGIN), 32_768))
    # Bind the native task to the approved owner input and Git worktree before using its evidence.
    expected = dict(schema=cli.SCHEMA, mode=MODE, plan_sha256=expected_sha256, task=str(task),
                    task_id=frozen['task_id'], workspace=data.get('repo'), base_commit=frozen['head'],
                    discussion_sha256=frozen['discussion_sha256'])
    if (not isinstance(receipt, dict) or any(receipt.get(k) != v for k, v in expected.items())
            or data.get('id') != frozen['task_id'] or task.parent.name != frozen['task_id']
            or data.get('base_commit') != frozen['head']
            or data.get('source') != _source(frozen, expected_sha256) or data.get('original_source') != data['source']
            or data.get('review_repair_origin_sha256') != cli.digest(task.with_name(ORIGIN))):
        raise ValueError('task does not match the approved review repair origin')
    stage_path = task.with_name('input-stage.json')
    stage = start._read_input_stage(task)
    # Native issue-file intake reads text with universal newlines. The approved plan
    # keeps the owner's exact text, including original line endings.
    issue = frozen['contract']['issue'].replace('\r\n', '\n').replace('\r', '\n')
    issue_sha = _sha(issue.encode())
    if (receipt.get('input_stage_sha256') != cli.digest(stage_path) or stage.get('request_digest') != issue_sha
            or stage.get('base_digest') != issue_sha or stage.get('phase') != 'ready'
            or stage['run_settings']['pr_repo'] is not None or not tdd.require_intake(data, stage)
            or data.get('regression_policy') != tdd.CRITERION_POLICY
            or data.get('criteria') != [{**frozen['contract']['criterion'], 'revision': 1}]):
        raise ValueError('native task input differs from the approved issue, criterion or local regression settings')
    workspace, checkout = Path(data['repo']), Path(receipt['checkout'])
    if (workspace.resolve(strict=True) != workspace or not checkout.is_absolute()
            or _common_dir(workspace) != _common_dir(checkout)
            or cli.git(workspace, 'rev-parse', '--show-toplevel', timeout=15) != str(workspace)
            or cli.git(workspace, 'branch', '--show-current', timeout=15) != 'workbench/' + frozen['task_id']):
        raise ValueError('repair task worktree differs from the original Git checkout')
    return data


def launch(*, plan, expected_sha256, checkout, tasks_root, workspaces_root, iterations, seconds, image,
           source_mode='workspace', memory_mb=2048, reader=None, run=None):
    frozen = load_frozen(plan, expected_sha256)
    if (type(iterations) is not int or iterations < 1 or type(seconds) is not int or seconds < 1
            or source_mode not in ('workspace', 'image') or type(memory_mb) is not int or not 128 <= memory_mb <= 8192):
        raise ValueError('supply positive iteration and time limits, a source mode and 128–8192 MiB of memory')
    checkout = Path(checkout).expanduser().resolve(strict=True)
    for revision in (frozen['base'], frozen['head']):
        if cli.sha(checkout, revision, timeout=min(seconds, 15)) != revision:
            raise ValueError('checkout must contain both exact PR commits')
    refresh(frozen, reader=reader, timeout=min(seconds, 60))
    task_id = frozen['task_id']
    task = Path(tasks_root).expanduser().resolve() / task_id / 'task.json'
    workspace = Path(workspaces_root).expanduser().resolve() / task_id

    def prepare(**kwargs):
        return workflow.prepare(**kwargs, base_commit=frozen['head'])

    def local_run(task_path, issue_path, image, **settings):
        data = cli.read(task_path)
        if (task_path != task or data.get('id') != task_id or data.get('repo') != str(workspace)
                or data.get('base_commit') != frozen['head'] or cli.sha(workspace, 'HEAD', timeout=15) != frozen['head']):
            raise ValueError('prepared repair task or checkout differs from the selected PR head')
        receipt = dict(schema=cli.SCHEMA, mode=MODE, plan_sha256=expected_sha256, task=str(task),
                       task_id=task_id, checkout=str(checkout), workspace=str(workspace), base_commit=frozen['head'],
                       discussion_sha256=frozen['discussion_sha256'],
                       input_stage_sha256=cli.digest(task.with_name('input-stage.json')))
        raw = _bytes(receipt)
        _new(task.with_name(ORIGIN), raw)
        data['review_repair_origin_sha256'] = _sha(raw)
        cli.write(task, data)
        verify_origin(frozen, expected_sha256, task)
        return (run or autopilot.run)(task, issue_path, image, local_handoff=True, **settings)

    with TemporaryDirectory() as tmp:
        issue = Path(tmp) / 'issue.txt'
        issue.write_bytes(frozen['contract']['issue'].encode())
        state = start.start(task_id=task_id, repo=checkout, issue_file=issue, source=_source(frozen, expected_sha256),
                            kind='bug', surface='non-ui', iterations=iterations, seconds=seconds, image=image,
                            tasks_root=tasks_root, workspaces_root=workspaces_root, source_mode=source_mode,
                            build_source_image=source_mode == 'image', memory_mb=memory_mb, require_regression=True,
                            criteria=[frozen['contract']['criterion']], prepare=prepare, run=local_run)
    return dict(task=str(task), origin=str(task.with_name(ORIGIN)), phase=state.get('phase'),
                candidate_commit=state.get('candidate_commit'))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    snapshot = commands.add_parser('freeze', help='retain one current unresolved review and its owner contract')
    for name in ('repo', 'thread', 'comment', 'base', 'head', 'task-id', 'contract', 'output'):
        snapshot.add_argument('--' + name, required=True)
    snapshot.add_argument('--pr', type=int, required=True)
    snapshot.add_argument('--timeout', type=int, default=60)
    launch_parser = commands.add_parser('start', help='recheck the frozen review and start a local bug task')
    for name in ('plan', 'checkout', 'tasks-root', 'workspaces-root', 'image'):
        launch_parser.add_argument('--' + name, required=True)
    launch_parser.add_argument('--sha256', dest='expected_sha256', required=True)
    for name in ('iterations', 'seconds'):
        launch_parser.add_argument('--' + name, type=int, required=True)
    launch_parser.add_argument('--memory-mb', type=int, default=2048)
    launch_parser.add_argument('--source-mode', choices=('workspace', 'image'), default='workspace')
    args = vars(parser.parse_args(argv))
    operation = freeze if args.pop('command') == 'freeze' else launch
    try:
        result = operation(**args)
    except ERRORS as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
