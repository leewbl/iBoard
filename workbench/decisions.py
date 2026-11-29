"""Record and audit a task's append-only pstack decision log."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from urllib.parse import quote, unquote
import uuid

from workbench import cli
from workbench.task_lock import observe_task_lock, task_lock


PSTACK_SOURCE = 'skills/show-me-your-work/SKILL.md'
FIELDS = ('ts', 'phase', 'decision', 'why', 'evidence', 'result')
HEADER = '\t'.join(FIELDS) + '\n'
COMMIT = re.compile(r'(?:[a-f0-9]{40}|[a-f0-9]{64})')
RUN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')
PR = re.compile(r'https://github\.com/[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*/pull/[1-9][0-9]*')


class DecisionError(Exception):
    pass


def _open(task, flags):
    path = task.parent / 'decisions.tsv'
    fd = os.open(path, flags | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise DecisionError('decision log must be a regular file')
    return fd


def read(task):
    try:
        with os.fdopen(_open(task, os.O_RDONLY), encoding='utf-8', newline='') as stream:
            contents = stream.read()
    except FileNotFoundError:
        return []
    if not contents:
        return []
    lines = contents.split('\n')
    if lines.pop() != '' or not lines or lines.pop(0) != HEADER.rstrip('\n'):
        raise DecisionError('decision log has an invalid header or incomplete final row')
    rows = []
    for index, line in enumerate(lines, 2):
        cells = line.split('\t')
        if len(cells) != len(FIELDS) or any(not cell.strip() or '\r' in cell or '\0' in cell for cell in cells):
            raise DecisionError(f'invalid decision log row {index}')
        row = dict(zip(FIELDS, cells))
        stamp = row['ts']
        if stamp.endswith('Z'):
            stamp = stamp[:-1] + '+00:00'
        if (datetime.fromisoformat(stamp).tzinfo is None or
                (row['phase'] == 'start' and not _marked_run(row))):
            raise DecisionError(f'invalid timestamp or run marker on row {index}')
        rows.append(row)
    return rows


def _cell(value):
    if not isinstance(value, str) or '\0' in value or len(value) > 8192:
        raise DecisionError('decision fields must be text under 8193 characters without NUL')
    cleaned = ' '.join(re.split(r'[\r\n\t]+', value)).strip()
    if not cleaned:
        raise DecisionError('decision fields must not be empty')
    return "'" + cleaned if cleaned[0] in '=+-@' else cleaned


def _append(task, cells):
    line = '\t'.join((cli.now(), *cells)) + '\n'
    # The task lock protects the header and semantic run markers across writers.
    with os.fdopen(_open(task, os.O_WRONLY | os.O_CREAT | os.O_APPEND), 'wb') as stream:
        header = HEADER if os.fstat(stream.fileno()).st_size == 0 else ''
        stream.write((header + line).encode('utf-8'))
        stream.flush()
        os.fsync(stream.fileno())


def _marked_run(row):
    marker = row['evidence'].removeprefix('run:')
    return marker if marker != row['evidence'] and RUN.fullmatch(marker) else None


def _ensure_run(task, rows, run):
    if not RUN.fullmatch(run):
        raise DecisionError('invalid decision run identifier')
    active = next((_marked_run(row) for row in reversed(rows) if row['phase'] == 'start'), None)
    if active == run:
        return rows
    reason = (f'Previous decisions retained from {rows[0]["ts"]} through {rows[-1]["ts"]}.'
              if rows else 'This task has no earlier decision rows.')
    _append(task, ('start', 'Started a decision run.', reason, f'run:{run}', 'Run identified.'))


def begin(task):
    run = uuid.uuid4().hex
    with task_lock(task):
        _ensure_run(task, read(task), run)
    return run


def transcript_dir(task, run):
    if not RUN.fullmatch(run):
        raise DecisionError('invalid decision run identifier')
    root = task.parent / 'decision-runs'
    path = root / run
    if root.is_symlink() or path.is_symlink():
        raise DecisionError('decision transcript directory cannot be a symbolic link')
    return path


def retain_stage(task, run, phase, started_at, response):
    path = transcript_dir(task, run)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path.mkdir(mode=0o700, exist_ok=True)
    receipt = {key:response[key] for key in ('provider', 'model', 'elapsed_seconds', 'exit_code',
               'timed_out', 'trace', 'trace_completed', 'trace_truncated', 'review_scope', 'model_route')
               if key in response}
    stdout = response.get('stdout', '')
    cli.write(path / f'{uuid.uuid4().hex}.json', {
        'schema':cli.SCHEMA, 'run':run, 'phase':phase, 'started_at':started_at, 'finished_at':cli.now(),
        **receipt, 'output':stdout[:6000], 'output_truncated':len(stdout) > 6000,
    })


def artifact(task, path):
    path = Path(path)
    if not path.is_absolute():
        path = task.parent / path
    resolved = path.resolve(strict=True)
    if (path.is_symlink() or not resolved.is_relative_to(task.parent) or not resolved.is_file()
            or resolved.name in {'decisions.tsv', '.task.lock'}):
        raise DecisionError('decision artifact must be a regular file in the task directory')
    relative = resolved.relative_to(task.parent).as_posix()
    return f'artifact:{quote(relative)}#sha256={cli.digest(resolved)}'


def _source_line(repo, reference):
    revision, _, location = reference.removeprefix('source:').partition(':')
    path, _, number = location.rpartition(':')
    if (not COMMIT.fullmatch(revision) or not re.fullmatch(r'[1-9][0-9]{0,6}', number)
            or len(path) > 500 or any(ord(c) < 32 for c in path)
            or any(part in ('', '.', '..') for part in path.split('/'))):
        raise DecisionError('source evidence needs COMMIT:relative/path:line')
    args = ('--no-replace-objects', '--literal-pathspecs')
    if cli.git(repo, *args, 'cat-file', '-t', revision, timeout=10) != 'commit':
        raise DecisionError('source evidence requires an exact commit')
    entry = cli.git(repo, *args, 'ls-tree', '-lz', revision, '--', path, timeout=10)
    fields, _, name = entry.partition('\t')
    meta = fields.split()
    if (name != path + '\0' or len(meta) != 4 or meta[0] not in ('100644', '100755')
            or meta[1] != 'blob' or not COMMIT.fullmatch(meta[2]) or int(meta[3]) > 1_000_000):
        raise DecisionError('source evidence must be a regular tracked file of at most 1 MB')
    try:
        raw = subprocess.check_output(['git', '-C', str(repo), '--no-replace-objects', 'cat-file', 'blob', meta[2]],
                                      timeout=10)
    except subprocess.SubprocessError as error:
        raise DecisionError('source line could not be read from the selected commit') from error
    lines = raw.decode('utf-8').removesuffix('\n').split('\n')
    index = int(number) - 1
    if not raw or b'\0' in raw or index >= len(lines) or len(lines[index]) > 2000:
        raise DecisionError('source evidence requires an existing text line of at most 2000 characters')
    return lines[index].removesuffix('\r')


def _proof(task, workspace, reference, commits):
    if reference.startswith('source:'):
        try:
            _source_line(workspace, reference)
            return 'source-line-resolves'
        except (DecisionError, cli.WorkbenchError, OSError, ValueError):
            return 'source-line-unavailable'
    if reference.startswith('artifact:'):
        path, marker, digest = reference.removeprefix('artifact:').rpartition('#sha256=')
        relative = Path(unquote(path))
        if not marker or not re.fullmatch(r'[a-f0-9]{64}', digest) or relative.is_absolute() or '..' in relative.parts:
            return 'invalid-reference'
        try:
            return 'hash-matches' if artifact(task, relative) == reference else 'artifact-changed'
        except (DecisionError, cli.WorkbenchError, OSError, ValueError):
            return 'artifact-unavailable'
    if reference.startswith('commit:') and COMMIT.fullmatch(commit := reference.removeprefix('commit:')):
        if commit not in commits:
            try:
                commits[commit] = ('commit-resolves' if cli.sha(workspace, commit, timeout=10) == commit
                                   else 'commit-unavailable')
            except (OSError, cli.WorkbenchError):
                commits[commit] = 'commit-unavailable'
        return commits[commit]
    if PR.fullmatch(reference):
        return 'remote-not-checked'
    if reference == 'record:task.json':
        return 'mutable-record'
    return 'invalid-reference'


def record(task, run, phase, decision, why, evidence, result):
    cells = tuple(_cell(value) for value in (phase, decision, why, evidence, result))
    if cells[0] == 'start':
        raise DecisionError('start is reserved for run markers')
    if not (evidence.startswith(('artifact:', 'commit:', 'source:')) or PR.fullmatch(evidence)
            or evidence == 'record:task.json'):
        raise DecisionError('use a task artifact, commit, source line or exact GitHub PR as evidence')
    with task_lock(task):
        _ensure_run(task, read(task), run)
        _append(task, cells)


def audit(task, *, run=None):
    task = Path(task).expanduser().resolve(strict=True)
    with observe_task_lock(task) as lock:
        if lock == 'held':
            raise DecisionError('task is active; audit the log after the current operation')
        data = cli.read(task)
        rows = read(task)
        current_run, results, commits = None, [], {}
        for number, row in enumerate(rows, 2):
            if row['phase'] == 'start':
                current_run = _marked_run(row)
            if run is not None and current_run != run:
                continue
            status = (_proof(task, data['repo'], row['evidence'], commits) if row['phase'] != 'start'
                      else 'run-identified')
            results.append({'row':number, 'run':current_run, **row, 'evidence_status':status})
    bad = {'invalid-reference', 'artifact-changed', 'artifact-unavailable', 'commit-unavailable', 'source-line-unavailable'}
    if run is not None and not results:
        raise DecisionError('decision run does not exist in the selected task')
    unresolved = [result['row'] for result in results if result['evidence_status'] in bad]
    return {'task':data['id'], 'lock':lock, 'rows':results, 'unresolved_rows':unresolved}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('template', help='Print the six-column decision log header')
    inspect = commands.add_parser('audit', help='Resolve the evidence pointers in the selected task log')
    inspect.add_argument('--task', required=True)
    inspect.add_argument('--run')
    append = commands.add_parser('record', help='Append a decision under an explicitly chosen run')
    for key in ('task', 'run', 'phase', 'decision', 'why', 'result'):
        append.add_argument('--' + key, required=True)
    source = append.add_mutually_exclusive_group(required=True)
    source.add_argument('--artifact', help='Path to a retained artifact within the task directory')
    source.add_argument('--commit', help='Full commit SHA in the task workspace')
    source.add_argument('--source-line', metavar='COMMIT:PATH:LINE', help='One exact line of committed text')
    source.add_argument('--pr', help='Canonical GitHub pull request URL')
    args = parser.parse_args(argv)
    if args.command == 'template':
        print(HEADER, end='')
        return 0
    try:
        task = Path(args.task).expanduser().resolve(strict=True)
        if args.command == 'audit':
            report = audit(task, run=args.run)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1 if report['unresolved_rows'] else 0
        data = cli.read(task)
        if args.artifact is not None:
            evidence = artifact(task, args.artifact)
        elif args.source_line is not None:
            evidence = 'source:' + args.source_line
        elif args.commit is not None:
            evidence = 'commit:' + args.commit
        else:
            evidence = args.pr
        if _proof(task, data['repo'], evidence, {}) not in {'hash-matches', 'commit-resolves', 'remote-not-checked', 'source-line-resolves'}:
            parser.error('the selected decision evidence is unavailable or invalid')
        record(task, args.run, args.phase, args.decision, args.why, evidence, args.result)
        return 0
    except (DecisionError, OSError, ValueError, cli.WorkbenchError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    raise SystemExit(main())
