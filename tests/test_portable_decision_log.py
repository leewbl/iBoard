from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1] / 'skills' / 'show-me-your-work'
LOGGER = SKILL / 'scripts' / 'log.sh'
TEMPLATE = SKILL / 'references' / 'decision-log-template.tsv'
HEADER = b'ts\tphase\tdecision\twhy\tevidence\tresult\n'


class PortableDecisionLogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = self.root / 'nested directory' / '--chosen log.tsv'

    def run_logger(self, *args):
        return subprocess.run([LOGGER, *args], cwd=self.root, env={**os.environ, 'TZ': 'Pacific/Honolulu'},
                              capture_output=True, timeout=15)

    def test_portable_header_and_argument_boundaries(self):
        self.assertEqual(TEMPLATE.read_bytes(), HEADER)
        relative = self.log.relative_to(self.root)
        now = datetime.now(timezone.utc)
        result = self.run_logger(relative, '=E', '+1', '-quoted "\twhy"\n', '@foo\rbar', '记录 $HOME')
        self.assertEqual(result.returncode, 0, result.stderr)
        header, row = self.log.read_bytes().splitlines(keepends=True)
        self.assertEqual(header, HEADER)
        stamp, *fields = row[:-1].decode().split('\t')
        wall = datetime.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        self.assertLess(abs((wall - now).total_seconds()), 15)
        self.assertEqual(fields, ["'=E", "'+1", """'-quoted " why" """, "'@foo bar", '记录 $HOME'])
        original = self.log.read_bytes()
        result = self.run_logger(relative, '', 'ok', 'n/a', 'path with spaces', ' \t@unsafe')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.log.read_bytes().startswith(original))
        self.assertTrue(self.log.read_text().endswith("\t\tok\tn/a\tpath with spaces\t'  @unsafe\n"))

    def test_rejects_unrelated_files_incomplete_rows_and_links(self):
        self.log.parent.mkdir()
        for raw in (b'keep this file\n', HEADER + b'partial'):
            self.log.write_bytes(raw)
            self.assertNotEqual(self.run_logger(self.log, 'p','d','w','e','r').returncode, 0)
            self.assertEqual(self.log.read_bytes(), raw)
        target = self.root / 'original'
        self.log.rename(target)
        self.log.symlink_to(target)
        self.assertNotEqual(self.run_logger(self.log, 'p','d','w','e','r').returncode, 0)
        self.assertEqual(target.read_bytes(), HEADER + b'partial')
        self.log.unlink()
        self.assertNotEqual(self.run_logger(self.log, 'p','d','w','e').returncode, 0)
        self.assertFalse(self.log.exists())

    def test_concurrent_fresh_writers_each_append_one_whole_row(self):
        count = 24

        def append(index):
            return self.run_logger(self.log, 'plan', f'choice {index}', 'because', f'local path {index}', 'saved')

        with ThreadPoolExecutor(max_workers=12) as pool:
            for result in pool.map(append, range(count)):
                self.assertEqual(result.returncode, 0, result.stderr)
        header, *rows = self.log.read_text().splitlines()
        self.assertEqual(header.encode() + b'\n', HEADER)
        self.assertCountEqual([row.split('\t')[1:] for row in rows],
                              [['plan', f'choice {i}', 'because', f'local path {i}', 'saved'] for i in range(count)])
