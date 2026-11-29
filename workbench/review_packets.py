"""Preserve and independently recheck the evidence read across multiple final-review calls."""
import hashlib
import json
from pathlib import Path
import re
import tempfile

from workbench import cli


PART_CHARS = 24_000
MAX_PARTS = 128
MAX_CHARS = PART_CHARS * MAX_PARTS
_RAW_LIMIT = 8_000_000
_JSON_LIMIT = 1_000_000


class PacketError(cli.WorkbenchError):
    pass


def _check(ok, reason):
    if not ok:
        raise PacketError(reason)


def _sha(content):
    return hashlib.sha256(content).hexdigest()


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def _save(path, content):
    try:
        with path.open('xb') as handle:
            handle.write(content)
    except OSError as error:
        raise PacketError(f'could not create a new review artifact {path.name}') from error
    return {'path': str(path), 'sha256': _sha(content)}


def _read(path, limit, digest=None):
    _check(not path.is_symlink() and path.is_file(), f'missing or redirected review artifact {path.name}')
    try:
        with path.open('rb') as handle:
            value = handle.read(limit + 1)
    except OSError as error:
        raise PacketError(f'unreadable review artifact {path.name}') from error
    _check(len(value) <= limit, f'review artifact {path.name} exceeds its size bound')
    if digest is not None:
        _check(_sha(value) == digest, f'review artifact {path.name} changed')
    return value


def _json(path, digest=None):
    try:
        return json.loads(_read(path, _JSON_LIMIT, digest))
    except (UnicodeError, ValueError) as error:
        raise PacketError(f'invalid review artifact {path.name}') from error


def _criteria(criteria):
    _check(isinstance(criteria, list) and criteria and all(
        isinstance(row, dict) and isinstance(row.get('id'), str) and row['id'].strip() for row in criteria),
        'independent packet review requires named acceptance criteria')
    ids = {row['id'] for row in criteria}
    _check(len(ids) == len(criteria), 'duplicate acceptance ID in packet review')
    return ids


def _reports(reports):
    _check(isinstance(reports, dict) and reports, 'missing original reports for packet review')
    for label, ref in reports.items():
        _check(isinstance(label, str) and isinstance(ref, dict) and isinstance(ref.get('sha256'), str)
               and re.fullmatch(r'[0-9a-f]{64}', ref['sha256']), 'invalid packet report reference')
        if 'path' in ref:
            _check(isinstance(ref['path'], str), 'invalid packet report path')
            path = Path(ref['path'])
            _check(path.is_absolute() and not path.is_symlink() and path.is_file()
                   and cli.digest(path) == ref['sha256'], f'original packet report {label} changed')
        else:
            _check(label == 'DIFF' and ref.get('kind') == 'git-diff', 'missing original packet report path')


def _source_sections(sections, reports, base, head):
    hashes = {row['name']: row['sha256'] for row in sections}
    for label, ref in reports.items():
        _check(hashes.get(label) == ref['sha256'], f'packet section {label} differs from original evidence')
    if 'DIFF' in reports:
        diff = reports['DIFF']
        _check(diff.get('base') == base and diff.get('head') == head, 'packet diff addresses a different revision')


def prepare(task_dir, *, base, head, criteria, sections, reports):
    """Freeze each section losslessly. Empty sections have a hash but need no model call."""
    _criteria(criteria)
    _reports(reports)
    _check(isinstance(sections, (list, tuple)) and 0 < len(sections) <= MAX_PARTS,
           'invalid number of independent review sections')
    names = set()
    size = 0
    part_count = 0
    for name, text in sections:
        _check(isinstance(name, str) and 0 < len(name) <= 256 and name.strip() and name not in names
               and isinstance(text, str), 'invalid or duplicate independent review section')
        names.add(name)
        size += len(text)
        part_count += (len(text) + PART_CHARS - 1) // PART_CHARS
    _check(0 < part_count <= MAX_PARTS and size <= MAX_CHARS, 'complete review exceeds bounded packet capacity')
    directory = Path(tempfile.mkdtemp(prefix='review-packets-', dir=Path(task_dir).resolve(strict=True)))
    manifest = {'schema': cli.SCHEMA, 'kind': 'independent-review-packets', 'base': base, 'head': head,
                'criteria': criteria, 'criteria_sha256': cli.criteria_digest({'criteria': criteria}),
                'reports': reports, 'sections': [], 'parts': []}
    for name, text in sections:
        manifest['sections'].append({'name': name, 'chars': len(text), 'sha256': _sha(text.encode('utf-8'))})
        for start in range(0, len(text), PART_CHARS):
            content = text[start:start + PART_CHARS].encode('utf-8')
            index = len(manifest['parts'])
            filename = f'part-{index:04d}.txt'
            ref = _save(directory / filename, content)
            manifest['parts'].append({'index': index, 'section': name, 'path': filename, 'sha256': ref['sha256']})
    _source_sections(manifest['sections'], reports, base, head)
    body = _json_bytes(manifest)
    _check(len(body) <= _JSON_LIMIT, 'packet manifest exceeds its size bound')
    _save(directory / 'manifest.json', body)
    return directory, manifest


def _raw_result(content):
    from workbench import autopilot

    try:
        raw = json.loads(content)
        _check(isinstance(raw, dict) and type(raw.get('exit_code')) is int and raw['exit_code'] == 0
               and raw.get('timed_out') is False and isinstance(raw.get('stdout'), str),
               'independent packet reviewer did not return a completed reply')
        return autopilot._result(raw['stdout'], allow_blocked=True)
    except (ValueError, UnicodeError, autopilot.AutopilotError) as error:
        raise PacketError('unreadable original packet reviewer response') from error


def _source_response(directory, raw_model_path, reply):
    path = Path(raw_model_path)
    _check(path.parent.resolve(strict=True) == directory.parent and path.name == 'final-review-model.json',
           'misplaced raw packet model receipt')
    raw = _read(path, _RAW_LIMIT)
    _check(_json_bytes(_raw_result(raw)) == _json_bytes(reply), 'packet reply differs from the original model response')
    return raw


def indexed_passages(text):
    """Return bounded exact excerpts, preferring complete lines without a table row per line."""
    passages = []
    start = 0
    while start < len(text):
        end = min(start + 350, len(text))
        if end < len(text):
            boundary = text.rfind('\n', start + 262, end)
            if boundary >= 0:
                end = boundary + 1
        passage = text[start:end].strip()
        if passage:
            passages.append(passage)
        start = end
    return passages


def _observations(reply, part, text, criteria):
    if reply.get('status') == 'blocked':
        raise PacketError(f'packet {part["index"]} blocked: {str(reply.get("reason", ""))[:1000]}')
    _check(set(reply) == {'status', 'part', 'part_sha256', 'observations'} and reply['status'] == 'ready'
           and type(reply['part']) is int and reply['part'] == part['index'] and reply['part_sha256'] == part['sha256'],
           'packet response does not identify the original evidence part')
    rows = reply['observations']
    _check(isinstance(rows, list) and (1 <= len(rows) <= 4 if text.strip() else not rows),
           'each nonblank part needs one to four original observations')
    valid = _criteria(criteria)
    passages = indexed_passages(text)
    normalized = []
    for row in rows:
        _check(isinstance(row, dict) and set(row) in ({'criteria', 'quote', 'reason'}, {'criteria', 'passage', 'reason'}),
               'packet observation must cite either a literal quote or a single passage index')
        ids, reason = row['criteria'], row['reason']
        if 'passage' in row:
            index = row['passage']
            _check(type(index) is int and 0 <= index < len(passages), 'invalid packet passage index')
            quote = passages[index]
        else:
            quote = row['quote']
        _check(isinstance(ids, list) and all(isinstance(i, str) and i in valid for i in ids)
               and len(set(ids)) == len(ids), 'unknown or repeated criterion in packet observation')
        _check(isinstance(quote, str) and 0 < len(quote) <= 500 and quote.strip() and quote in text,
               'packet observation lacks an exact quote from its own evidence')
        _check(isinstance(reason, str) and reason.strip() and len(reason) <= 800, 'missing or oversized packet reasoning')
        normalized.append({'criteria': ids, 'quote': quote, 'reason': reason})
    return normalized


def _part_text(directory, part, index):
    filename = f'part-{index:04d}.txt'
    _check(part.get('path') == filename and type(part.get('index')) is int and part['index'] == index
           and isinstance(part.get('sha256'), str), 'review packet sequence changed')
    try:
        text = _read(directory / filename, PART_CHARS * 4, part['sha256']).decode('utf-8')
    except UnicodeError as error:
        raise PacketError('review packet is not valid UTF-8') from error
    _check(0 < len(text) <= PART_CHARS, 'review packet text exceeds its character bound')
    return text


def record_part(directory, manifest, index, reply, raw_model_path):
    _check(type(index) is int and 0 <= index < len(manifest['parts']), 'unknown packet index')
    part = manifest['parts'][index]
    text = _part_text(directory, part, index)
    raw = _source_response(directory, raw_model_path, reply)
    _save(directory / f'raw-{index:04d}.json', raw)
    return _observations(reply, part, text, manifest['criteria'])


def _review(directory, manifest, raw_digests=None):
    parts = manifest['parts']
    _check(isinstance(parts, list) and 0 < len(parts) <= MAX_PARTS, 'incomplete or oversized packet review')
    _check(raw_digests is None or (isinstance(raw_digests, list) and len(raw_digests) == len(parts)
           and all(isinstance(h, str) for h in raw_digests)), 'missing packet reviewer receipt')
    observed, digests, reconstructed = {}, [], []
    size = 0
    for index, part in enumerate(parts):
        text = _part_text(directory, part, index)
        size += len(text)
        _check(size <= MAX_CHARS, 'packet evidence exceeds its total size bound')
        raw = _read(directory / f'raw-{index:04d}.json', _RAW_LIMIT, raw_digests[index] if raw_digests else None)
        observed[index] = _observations(_raw_result(raw), part, text, manifest['criteria'])
        reconstructed.append((part['section'], text))
        digests.append(_sha(raw))
    cursor = 0
    names = set()
    for section in manifest['sections']:
        name = section['name']
        _check(name not in names, 'duplicate packet section')
        names.add(name)
        content = []
        while cursor < len(reconstructed) and reconstructed[cursor][0] == name:
            content.append(reconstructed[cursor][1])
            cursor += 1
        text = ''.join(content)
        _check(len(text) == section['chars'] and _sha(text.encode('utf-8')) == section['sha256'],
               'packets do not reconstruct their original section')
    _check(cursor == len(parts), 'packet review has uncovered or reordered material')
    return digests, observed


def finish(directory, manifest):
    manifest_hash = _sha(_json_bytes(manifest))
    _read(directory / 'manifest.json', _JSON_LIMIT, manifest_hash)
    _reports(manifest['reports'])
    digests, _ = _review(directory, manifest)
    receipt = {'schema': cli.SCHEMA, 'kind': 'completed-evidence-packets', 'manifest_sha256': manifest_hash,
               'model_sha256': digests}
    return _save(directory / 'receipt.json', _json_bytes(receipt))


def _directory(ref, task_dir, filename):
    _check(isinstance(ref, dict) and isinstance(ref.get('path'), str) and isinstance(ref.get('sha256'), str),
           'missing packet receipt')
    path = Path(ref['path'])
    directory = path.parent
    _check(directory.parent == Path(task_dir).resolve(strict=True) and directory.name.startswith('review-packets-')
           and not directory.is_symlink() and path.name == filename, 'misplaced packet receipt')
    return directory


def verify(ref, task_dir, base, head, criteria, reports):
    directory = _directory(ref, task_dir, 'receipt.json')
    receipt = _json(directory / 'receipt.json', ref['sha256'])
    _check(isinstance(receipt, dict) and receipt.get('kind') == 'completed-evidence-packets'
           and isinstance(receipt.get('manifest_sha256'), str) and isinstance(receipt.get('model_sha256'), list),
           'invalid completed packet receipt')
    manifest = _json(directory / 'manifest.json', receipt['manifest_sha256'])
    _check(isinstance(manifest, dict) and manifest.get('kind') == 'independent-review-packets'
           and manifest.get('base') == base and manifest.get('head') == head and manifest.get('criteria') == criteria
           and manifest.get('criteria_sha256') == cli.criteria_digest({'criteria': criteria})
           and manifest.get('reports') == reports, 'packet review does not match the candidate, criteria or reports')
    _reports(reports)
    _source_sections(manifest['sections'], reports, base, head)
    _, observed = _review(directory, manifest, receipt['model_sha256'])
    return observed


def validate_coverage(observations_by_index, criteria, packet_evidence, *, assessments=None, manifest=None):
    ids = _criteria(criteria)
    _check(isinstance(packet_evidence, dict) and set(packet_evidence) == ids,
           'packet synthesis must cover every acceptance criterion')
    claims = None
    if assessments is not None or manifest is not None:
        _check(isinstance(assessments, list) and isinstance(manifest, dict) and all(
            isinstance(row, dict) and isinstance(row.get('id'), str) and isinstance(row.get('evidence'), list)
            and all(isinstance(ref, str) for ref in row['evidence']) for row in assessments),
            'missing claim or original section for synthesis coverage')
        claims = {row['id']: row['evidence'] for row in assessments}
        _check(len(assessments) == len(ids) and set(claims) == ids, 'incomplete final packet assessments')
    for cid, indexes in packet_evidence.items():
        _check(isinstance(indexes, list) and indexes and all(type(i) is int and i in observations_by_index
               and any(cid in row['criteria'] for row in observations_by_index[i]) for i in indexes)
               and len(set(indexes)) == len(indexes), f'packet synthesis lacks a reviewed observation for {cid}')
        if claims is not None:
            _check(any(manifest['parts'][i]['section'] in claims[cid] for i in indexes),
                   f'packet synthesis for {cid} must cite an observation from its original evidence')


def verify_coverage(packet_ref, task_dir, base, head, criteria, reports, assessments, packet_evidence):
    observed = verify(packet_ref, task_dir, base, head, criteria, reports)
    directory = _directory(packet_ref, task_dir, 'receipt.json')
    receipt = _json(directory / 'receipt.json', packet_ref['sha256'])
    manifest = _json(directory / 'manifest.json', receipt['manifest_sha256'])
    validate_coverage(observed, criteria, packet_evidence, assessments=assessments, manifest=manifest)


def retain_synthesis(packet_ref, task_dir, raw_model_path, reply):
    directory = _directory(packet_ref, task_dir, 'receipt.json')
    raw = _source_response(directory, raw_model_path, reply)
    _check(reply.get('status') == 'ready' and reply.get('verdict') == 'PASS'
           and reply.get('packet_sha256') == packet_ref['sha256'], 'synthesis did not confirm the reviewed packet')
    return _save(directory / 'synthesis-model.json', raw)


def verify_synthesis(synthesis_ref, packet_ref, task_dir, assessments, packet_evidence):
    directory = _directory(packet_ref, task_dir, 'receipt.json')
    _check(directory == _directory(synthesis_ref, task_dir, 'synthesis-model.json'), 'synthesis packet changed')
    _read(directory / 'receipt.json', _JSON_LIMIT, packet_ref['sha256'])
    reply = _raw_result(_read(directory / 'synthesis-model.json', _RAW_LIMIT, synthesis_ref['sha256']))
    _check(reply.get('status') == 'ready' and reply.get('verdict') == 'PASS'
           and reply.get('packet_sha256') == packet_ref['sha256']
           and _json_bytes(reply.get('assessments')) == _json_bytes(assessments)
           and isinstance(assessments, list) and isinstance(packet_evidence, dict)
           and _json_bytes(reply.get('packet_evidence')) == _json_bytes(packet_evidence), 'synthesis does not match the original packet verdict')
