"""Compare the real Slack routing function at two image-backed OpenClaw revisions."""
import hashlib
import json
from pathlib import Path
import re

from workbench import interrogate_examples as examples


DRIVER = Path(__file__).with_suffix('.mjs')
COMMAND = ['node', '/workspace/' + DRIVER.name]
PRODUCT_PATH = 'extensions/slack/src/threading-tool-context.ts'
KIND = 'openclaw-slack-threading'
IMAGE = re.compile(r'sha256:[0-9a-f]{64}')


def catalog():
    controls = [('top-control', 'top', 'top', 'A top-level message in off mode has no current thread.'),
                ('thread-control', 'thread', 'original-thread', 'A genuine thread retains its inbound parent timestamp.')]
    return {'probes': [{'id': ident, 'command': [*COMMAND, origin], 'marker': 'IBOARD_RESULT ' + json.dumps(expected),
                        'exit_code': 0, 'intent': intent} for ident, origin, expected, intent in controls],
            'example_drivers': [{'id': 'slack-route', 'command': list(COMMAND),
                'intent': 'Observe delivery routing in off mode: top has only the current message ID, thread supplies MessageThreadId, transport-thread supplies TransportThreadId, and reply-thread supplies a distinct ReplyToId. All three thread inputs identify a genuine thread; top means no thread, original-thread means the original parent, current-message means the incoming message itself.',
                'inputs': {'clock': {'min': 1, 'max': 60}, 'origin': ['top', 'thread', 'transport-thread', 'reply-thread']},
                'result': ['top', 'original-thread', 'current-message', 'other']}]}


def expected_route(probe):
    origin = probe['example']['input']['origin'] if 'example' in probe else probe['command'][-1]
    if origin == 'top':
        return 'top'
    if origin in ('thread', 'transport-thread', 'reply-thread'):
        return 'original-thread'
    raise ValueError('unknown origin for native Slack routing')


def validate_prediction(probe):
    if 'example' in probe and probe['example']['expected'] != expected_route(probe):
        raise ValueError(f"{probe['id']}: proposed route contradicts the required Slack routing behavior; "
                         f"expected {expected_route(probe)!r} for {probe['example']['input']['origin']!r}")


def validate(config):
    runtime = config['native_runtime']
    if (not isinstance(runtime, dict) or set(runtime) != {'kind', 'baseline_image'} or runtime['kind'] != KIND
            or not isinstance(runtime['baseline_image'], str) or not IMAGE.fullmatch(runtime['baseline_image'])
            or not IMAGE.fullmatch(config['image']) or runtime['baseline_image'] == config['image']
            or config['source_mode'] != 'image' or 'model_profile' not in config):
        raise ValueError('OpenClaw routing needs two distinct immutable images and a profiled image-source run')
    fixed = catalog()
    static = [probe for probe in config['probes'] if 'example' not in probe]
    if static != fixed['probes'] or config.get('example_drivers') != fixed['example_drivers']:
        raise ValueError('keep the two required OpenClaw controls and the built-in routing driver')
    for probe in config['probes']:
        if 'example' in probe:
            validate_prediction(probe)
            case = probe['example']
            if probe['command'] != [*COMMAND, '--iboard-input', examples.canonical(case['input'])]:
                raise ValueError('unexpected OpenClaw driver command')


def source():
    data = DRIVER.read_bytes()
    return {'path': 'iBoard/workbench/' + DRIVER.name, 'text': data.decode('utf-8'),
            'sha256': hashlib.sha256(data).hexdigest()}


def manifest(git, repo, revision):
    raw = git(repo, 'ls-tree', '-rz', '--full-tree', revision)
    if not raw or b'\t' + PRODUCT_PATH.encode() + b'\0' not in raw:
        raise ValueError('revision does not contain the OpenClaw Slack routing source')
    digest = hashlib.sha256(raw).hexdigest()
    return raw, {'commit': revision, 'manifest_sha256': digest, 'files': raw.count(b'\0')}


def observed(raw, proof):
    if raw.get('exit_code') != 0 or not isinstance(raw.get('stdout'), str):
        return None
    marker = f"IBOARD_TREE {proof['manifest_sha256']} {proof['files']}"
    lines = raw['stdout'].splitlines()
    if [line for line in lines if line.startswith('IBOARD_TREE ')] != [marker]:
        return None
    route = examples.observed(raw)
    return route if route in ('top', 'original-thread', 'current-message', 'other') else None


def baseline_observation(raw, proof, probe, outcome):
    route = observed(raw, proof)
    expected = {'top-control': 'current-message', 'thread-control': 'original-thread'}.get(probe['id'])
    if outcome == 'inconclusive' or route is None or (expected is not None and route != expected):
        raise ValueError('baseline lacks the original Slack routing symptom or its real thread control')
    return {'outcome': outcome, 'actual': route, 'stdout_sha256': raw['stdout_sha256']}


def main(argv=None):
    """Print a validated discovery catalog without starting Docker or calling a model."""
    import argparse
    from workbench import arena, cli, interrogate

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument('--baseline-image', required=True)
    parser.add_argument('--candidate-image', required=True)
    parser.add_argument('--profile', type=Path, required=True)
    parser.add_argument('--profile-sha256', required=True)
    parser.add_argument('--seconds', type=int, default=360)
    parser.add_argument('--memory-mb', type=int, default=768)
    args = parser.parse_args(argv)
    spec = {'source_mode': 'image', 'image': args.candidate_image,
            'native_runtime': {'kind': KIND, 'baseline_image': args.baseline_image},
            'seconds': args.seconds, 'memory_mb': args.memory_mb,
            'model_profile': {'path': str(args.profile.expanduser().absolute()), 'sha256': args.profile_sha256},
            **catalog()}
    try:
        interrogate.settings(spec)
    except (ValueError, OSError, arena.ArenaError, cli.WorkbenchError) as error:
        parser.error(str(error))
    print(json.dumps({'schema': 1, **spec}, indent=2))


if __name__ == '__main__':
    main()
