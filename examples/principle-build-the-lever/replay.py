"""Replay the original and repaired Node programs with an independent, exact-number oracle on macOS."""
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import resource
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parent
PRECISION = '''{"profiles":[{"enabled":true,"shade":"x","archiveId":9007199254740993},
{"enabled":true,"shade":0.12345678901234567890123456789},
{"enabled":true,"shade":0,"color":1e400}],
"unrelated":[-9007199254740995,1.234567890123456789e-200]}'''


def decode(raw):
    return json.loads(raw, parse_int=Decimal, parse_float=Decimal)


def same(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def expected(raw):
    doc = decode(raw)
    for profile in doc['profiles']:
        if profile.get('enabled') is True and 'shade' in profile:
            profile.setdefault('color', profile.pop('shade'))
    return doc


def limits():
    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (1_048_576, 1_048_576))


def invoke(node, script, raw):
    policy = ('(version 1) (allow default) (deny network*) (deny file-write*) (deny process-fork) '
              '(deny file-read-data (subpath "/Users") (subpath "/private/var/folders")) '
              f'(allow file-read-data (literal {json.dumps(str(script))}) (literal {json.dumps(str(node))}))')
    with tempfile.TemporaryFile() as stdout:
        subprocess.run(['/usr/bin/sandbox-exec', '-p', policy, str(node), '--permission',
                        '--max-old-space-size=64', '--allow-fs-read=' + str(script), str(script)],
                       cwd=script.parent, env={'PATH': '/usr/bin:/bin'}, input=raw, stdout=stdout,
                       check=True, timeout=6, preexec_fn=limits)
        stdout.seek(0)
        return stdout.read()


def main():
    node = Path(shutil.which('node')).resolve(strict=True)
    previous = json.loads((ROOT / 'verification.json').read_text())
    cases = {'sample': (ROOT / 'sample.json').read_bytes(),
             'unseen': json.dumps(previous['results']['unseen']['input'], ensure_ascii=False).encode(),
             'precision': PRECISION.encode()}
    report = {'node': subprocess.check_output([str(node), '--version'], text=True).strip(),
              'precision_input': PRECISION, 'versions': {}}
    for name in ('migrate.mjs', 'revised/migrate.mjs'):
        script = ROOT / name
        outputs = {}
        for case, raw in cases.items():
            first = invoke(node, script, raw)
            second = invoke(node, script, first)
            matched = same(decode(first), expected(raw))
            repeated = same(decode(second), decode(first))
            outputs[case] = {'matches_expected': matched, 'unchanged_second_pass': repeated,
                             'first_sha256': hashlib.sha256(first).hexdigest(),
                             'second_sha256': hashlib.sha256(second).hexdigest()}
            if case == 'precision':
                outputs[case]['first_output'] = first.decode()
            if not repeated or matched != (name != 'migrate.mjs' or case != 'precision'):
                raise ValueError(f'unexpected behavior in {name} on {case}')
        report['versions'][name] = {'sha256': hashlib.sha256(script.read_bytes()).hexdigest(), 'cases': outputs}
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
