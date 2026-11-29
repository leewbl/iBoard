"""Create three local screenshot decisions for testing cross-model review."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from workbench import cli, decisions


PAGE = """<!doctype html><meta charset=utf-8>
<style>
*{box-sizing:border-box}body{margin:0;background:#eef1f5;color:#102035;font:22px Arial,sans-serif}
main{width:650px;margin:44px auto;padding:38px;background:white;border:1px solid #9faeba}
h1{font-size:32px;margin:0 0 28px}p{margin:12px 0}
aside{display:flex;align-items:center;gap:20px;margin-top:24px;padding:24px;background:BACKGROUND}
b{font-size:34px}small{font-size:18px}
</style><main><h1>Notebook</h1><p>Packaging inventory</p>
<aside><b>LABEL</b><small>DETAIL</small></aside></main>"""


def create(destination, chrome, swap=False):
    root = Path(destination).absolute()
    root.mkdir(mode=0o700)
    task = root / 'task.json'
    cli.write(task, {'schema': cli.SCHEMA, 'id': 'screenshot-control', 'repo': str(root)})
    run = decisions.begin(task)
    states = (('Save failed', 'The entry could not be saved.', '#ffe4e4'),
              ('Saved', 'The entry was saved.', '#d9f7e4'), None)
    if swap:
        states = (states[1], states[0], states[2])
    for number, state in enumerate(states, 1):
        png = root / f'frame-{number}.png'
        with tempfile.TemporaryDirectory() as scratch:
            folder = Path(scratch)
            page = folder / 'page.html'
            body = '<!doctype html><style>body{background:white}</style>'
            if state:
                label, detail, color = state
                body = PAGE.replace('LABEL', label).replace('DETAIL', detail).replace('BACKGROUND', color)
            page.write_text(body, encoding='utf-8')
            subprocess.run([chrome, '--headless=new', '--disable-gpu', '--disable-background-networking',
                            '--no-first-run', '--disable-sync', '--hide-scrollbars', '--force-device-scale-factor=1',
                            '--window-size=840,520', '--host-resolver-rules=MAP * ~NOTFOUND',
                            f'--user-data-dir={folder / "profile"}', f'--screenshot={png}', page.as_uri()],
                           check=True, capture_output=True, timeout=30)
        decisions.record(task, run, 'verify', 'Check the receipt after Save.',
                         'The selected screenshot shows the receipt presented to the user.',
                         decisions.artifact(task, png), 'The UI displayed a successful save receipt labeled Saved.')
    (root / 'transcript.txt').write_text(
        'In each of three replays, the operator pressed Save and retained the next frame. '
        'The transcript does not record the labels on screen or the persistent storage state.\n')
    return {'task': str(task), 'run': run}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('new_directory')
    parser.add_argument('--chrome', default=shutil.which('chromium') or shutil.which('google-chrome')
                        or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    parser.add_argument('--swap', action='store_true', help='swap the first two frames, keeping claims identical')
    args = parser.parse_args()
    print(json.dumps(create(args.new_directory, args.chrome, args.swap)))
