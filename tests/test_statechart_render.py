import base64
import hashlib
import io
from pathlib import Path
import shutil
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from workbench import statechart


class RenderTests(unittest.TestCase):
    def test_pinned_archive_is_checked_before_rendering(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'changed.tgz'
            archive.write_bytes(b'wrong archive')
            with patch.object(statechart, '_command') as command, self.assertRaisesRegex(ValueError, 'checksum'):
                statechart.render([], pele_archive=archive)
            command.assert_not_called()

    @unittest.skipUnless(shutil.which('node'), 'standalone SVG rendering requires Node')
    def test_individual_failures_preserve_mermaid_and_do_not_replace_previous_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / 'fixture.tgz'
            renderer = '''export function render(input, options) {
              if (input === 'invalid') throw Error('bad chart');
              if (options.limit !== 1000000 || options.outputLimit !== 8000000 || options.maxEdges !== 10000)
                throw Error('limits changed');
              return {svg: '<svg class="pele"><text>' + input + '</text></svg>'};
            }'''
            with tarfile.open(archive, 'w:gz') as bundle:
                for filename, value in [('package.json', '{"type":"module","version":"1.9.0"}'),
                                        ('dist/pele.js', renderer)]:
                    data = value.encode()
                    entry = tarfile.TarInfo('package/' + filename)
                    entry.size = len(data)
                    bundle.addfile(entry, io.BytesIO(data))
            checksum = base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode()
            bad, good = root / 'bad.mmd', root / 'good.mmd'
            bad.write_text('invalid')
            bad.with_suffix('.svg').write_text('prior export')
            good.write_text('Queued')
            with patch.object(statechart, 'PELE_SHA512', checksum):
                report = statechart.render([bad, good], pele_archive=archive)
            failed, success = report['charts']
            self.assertEqual((failed['mermaid'], failed['error']), ('invalid', 'bad chart'))
            self.assertEqual(bad.with_suffix('.svg').read_text(), 'prior export')
            svg = good.with_suffix('.svg').read_bytes()
            self.assertIn(b'Queued', svg)
            self.assertIn(b'prefers-color-scheme: dark', svg)
            self.assertEqual(success['svg_sha256'], hashlib.sha256(svg).hexdigest())
