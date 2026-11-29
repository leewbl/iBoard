"""Verify one owner-defined structural change alongside the frozen public-behavior contract."""
import json
from pathlib import Path
import re

from runner.sandbox import run_sandbox
from workbench import cli, project_verify, refactor


def _inputs(check):
    if not isinstance(check, dict) or set(check) != {'helper', 'sha256', 'args', 'before', 'after'}:
        raise ValueError('each batch needs a pinned structural check and distinct before/after markers')
    if not isinstance(check['helper'], str):
        raise ValueError('structural check must identify an absolute helper file')
    helper = Path(check['helper'])
    if (not helper.is_absolute() or helper.resolve(strict=True) != helper
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}', helper.name)
            or helper.suffix not in project_verify.ENGINES):
        raise ValueError('select a canonical, regular standalone check script')
    source = project_verify._helper(helper.parent, helper.name)
    if refactor._digest(source) != check['sha256']:
        raise ValueError('structural check source changed')
    args = check['args']
    if (not isinstance(args, list) or len(args) > 12
            or any(not isinstance(arg, str) or len(arg) > 256 or not arg.isprintable() for arg in args)):
        raise ValueError('invalid structural check arguments')
    for phase in ('before', 'after'):
        marker = check[phase]
        if not isinstance(marker, str) or not 1 <= len(marker) <= 160 or not marker.isprintable() or marker != marker.strip():
            raise ValueError('use one nonempty printable line for each structural check marker')
    if check['before'] == check['after']:
        raise ValueError('structural check markers must differ')
    return {'cases': [{'id': 'shape', 'helper': helper.name, 'args': args}]}, {helper.name: source}


def validate(check):
    _inputs(check)


def _metadata(check, commit, image, memory_mb, phase):
    if phase not in ('before', 'after') or not refactor.COMMIT.fullmatch(commit) or not refactor.IMAGE.fullmatch(image):
        raise ValueError('a before/after check needs an exact source commit and image ID')
    return {'schema': cli.SCHEMA, 'phase': phase, 'commit': commit, 'image': image,
            'memory_mb': refactor._memory(memory_mb), 'check': check}


def require(check, commit, image, memory_mb, out, phase, ref):
    spec, frozen = _inputs(check)
    out = Path(out)
    path = out / 'check.json'
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError('structural evidence must be in its original directory')
    raw = refactor._read(path, 128_000)
    if ref != {'path': str(path), 'sha256': refactor._digest(raw)}:
        raise ValueError('structural check receipt changed')
    receipt = json.loads(raw)
    meta = _metadata(check, commit, image, memory_mb, phase)
    if not isinstance(receipt, dict) or receipt != {**meta, 'runs': receipt.get('runs')}:
        raise ValueError('structural evidence does not match the approved check and revision')
    observed = refactor._receipts(out, receipt['runs'], spec, frozen, commit, image, memory_mb, set())['shape']
    expected = {'exit_code': 1 if phase == 'before' else 0,
                'stdout_sha256': refactor._digest((check[phase] + '\n').encode()),
                'stderr_sha256': refactor._digest(b'')}
    if observed != expected:
        raise ValueError(f'{phase} structural check did not produce the approved observation')
    # Match the visible diagnostic to its claimed digest, even on a receipt-only restart.
    for entry in receipt['runs']['shape']:
        report = json.loads(refactor._read(out / entry['report'], 12 * refactor.MAX_OUTPUT + 512_000))
        execution = report['execution']
        if execution.get('stdout') != check[phase] + '\n' or execution.get('stderr') != '':
            raise ValueError('structural check output does not match its retained digest')
    return ref


def observe(check, commit, image, memory_mb, out, phase, seconds, *, sandbox=run_sandbox):
    spec, frozen = _inputs(check)
    remaining = refactor._deadline(seconds)
    receipt = {**_metadata(check, commit, image, memory_mb, phase), 'runs': {}}
    out = Path(out).absolute()
    if out.resolve() != out:
        raise ValueError('structural evidence directory cannot be redirected')
    out.mkdir(mode=0o700)
    path = out / 'check.json'
    try:
        refactor._cases(out, spec, frozen, commit, image, memory_mb, remaining, sandbox, set(), receipt['runs'])
    except Exception:
        # Record ordinary sandbox failures. Process interruption leaves raw runs for recovery.
        cli.write(path, receipt)
        raise
    cli.write(path, receipt)
    return require(check, commit, image, memory_mb, out, phase, {'path': str(path), 'sha256': cli.digest(path)})
