"""Bind explicit decision rows to the static PNG samples sent to a reviewer."""

from contextlib import ExitStack
import hashlib
import os
import stat
from pathlib import Path
from urllib.parse import unquote

from runner.sandbox import MAX_SCREENSHOT
from workbench import decisions, visual_pixels


PNG = b'\x89PNG\r\n\x1a\n'
MAX_PIXELS = 4_000_000


def _read_image(root, relative):
    if relative.is_absolute() or '..' in relative.parts or relative.suffix.lower() != '.png':
        raise decisions.DecisionError('choose a directly referenced task-local PNG')
    with ExitStack() as stack:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open(root, flags)
        stack.callback(os.close, parent)
        for name in relative.parts[:-1]:
            parent = os.open(name, flags, dir_fd=parent)
            stack.callback(os.close, parent)
        fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_SCREENSHOT:
                raise decisions.DecisionError('selected PNG is not a regular bounded file')
            return stream.read(MAX_SCREENSHOT + 1)


def capture(root, rows, selection):
    if (not isinstance(selection, (tuple, list)) or len(selection) > 4
            or any(type(item) is not int for item in selection) or len(set(selection)) != len(selection)):
        raise decisions.DecisionError('select up to four distinct PNG decision row numbers')
    by_number = {row['row']: row for row in rows}
    images = []
    for index, number in enumerate(selection, 1):
        row = by_number.get(number)
        if not row or row['evidence_status'] != 'hash-matches' or not row['evidence'].startswith('artifact:'):
            raise decisions.DecisionError(f'row {number} needs a resolved artifact in the selected decision run')
        filename, _, expected = row['evidence'][len('artifact:'):].rpartition('#sha256=')
        try:
            raw = _read_image(root, Path(unquote(filename)))
        except OSError as error:
            raise decisions.DecisionError(f'row {number} PNG must be a regular task-local file without links') from error
        if len(raw) > MAX_SCREENSHOT or hashlib.sha256(raw).hexdigest() != expected:
            raise decisions.DecisionError(f'selected PNG at row {number} has changed or exceeds the image limit')
        try:
            encoded = visual_pixels.normalize(raw, max_pixels=MAX_PIXELS)
        except visual_pixels.VisualPixelError as error:
            raise decisions.DecisionError(f'row {number} PNG cannot be inspected: {error}') from error
        # Keep numeric display information while stripping text and arbitrary profile data.
        color_chunks = []
        seen = set()
        pos = 8
        while pos < len(raw):
            size = int.from_bytes(raw[pos:pos + 4], 'big')
            end = pos + size + 12
            kind, value = raw[pos + 4:pos + 8], raw[pos + 8:end - 4]
            if kind == b'eXIf':
                from workbench.publish import _safe_exif_orientation
                if not _safe_exif_orientation(value):
                    raise decisions.DecisionError(f'row {number} PNG has unsupported EXIF orientation')
            elif kind in (b'iCCP', b'cICP', b'mDCV', b'cLLI'):
                raise decisions.DecisionError(f'row {number} needs a static sRGB export for color-managed review')
            elif kind in (b'gAMA', b'cHRM', b'sRGB'):
                lengths = {b'gAMA': 4, b'cHRM': 32, b'sRGB': 1}
                if (kind in seen or size != lengths[kind] or kind == b'gAMA' and not any(value)
                        or kind == b'sRGB' and value[0] > 3):
                    raise decisions.DecisionError(f'row {number} PNG has invalid color information')
                seen.add(kind)
                color_chunks.append(raw[pos:end])
            pos = end
        # normalize emits an RGBA image with a fixed 25-byte IHDR chunk after the signature.
        if color_chunks:
            encoded = encoded[:33] + b''.join(color_chunks) + encoded[33:]
        image = visual_pixels._read(encoded)
        scanlines = image.rows()
        first = next(scanlines)
        pixel = bytes(first[:4])
        # Different RGB values hidden under zero alpha cannot establish visible detail.
        if pixel[3]:
            expected_row = pixel * image.width
            uniform = first == expected_row and all(line == expected_row for line in scanlines)
        else:
            uniform = not any(first[3::4]) and all(not any(line[3::4]) for line in scanlines)
        entry = {'id': f'I{index}', 'row': number, 'evidence': f'E{number}', 'source_sha256': expected,
                 'submitted_sha256': hashlib.sha256(encoded).hexdigest(), 'width': image.width,
                 'height': image.height, 'uniform': uniform}
        images.append((entry, encoded))
    return images
