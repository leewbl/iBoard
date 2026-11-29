"""Read an explicitly selected Cursor project transcript for preference mining."""

import json
import re

from workbench.automate_me import _date, _digest, _read, _require, _user_text, _week
from workbench.recall_sessions import _workspace, cursor_identity


# Cursor can put workspace metadata beside <user_query> in the same message.
_CONTEXT_START = r'^\s*<(user_info|open_and_recently_viewed_files|git_status|agent_transcripts|rules)\b'
_CONTEXT = re.compile(_CONTEXT_START + r'[^>]*>.*?</\1>\s*', flags=re.DOTALL)
_QUERY = re.compile(r'<user_query>(.*?)</user_query>', flags=re.DOTALL)


def _without_context_prefix(text):
    text = text.strip()
    while match := _CONTEXT.match(text):
        text = text[match.end():].strip()
    _require(not re.match(_CONTEXT_START, text), 'Cursor workspace context has ambiguous boundaries')
    return text


def _text(message):
    if not isinstance(message, dict) or message.get('role', 'user') != 'user':
        return ''
    # Reuse the same host-wrapper and tool-result exclusion as the Claude adapter.
    text = _user_text({**message, 'role': 'user'})
    text = re.sub(r'<(/?)system_reminder(?=[\s>])', r'<\1system-reminder', text)
    text = _without_context_prefix(_user_text({'role': 'user', 'content': text}))
    if text.startswith('<user_query>'):
        query = _QUERY.match(text)
        _require(query and '<user_query>' not in query[1] and not _without_context_prefix(text[query.end():]),
                 'Cursor user query has ambiguous boundaries')
        # The user's own XML examples inside the query are part of the evidence.
        text = query[1]
    return _user_text({'role': 'user', 'content': text})


def selected_session(path, repo, since):
    session = cursor_identity(path, repo)
    _require(session is not None, 'select a canonical Cursor transcript from this workspace')
    raw = _read(path, 3_000_000)
    seen, turns, has_user = {}, [], False
    for line, data in enumerate(raw.splitlines(), 1):
        if not data.strip():
            continue
        row = json.loads(data)
        _require(isinstance(row, dict), 'Cursor transcript rows must be JSON objects')
        if row.get('role') != 'user' or row.get('isMeta') or row.get('isSidechain'):
            continue
        message = row.get('message')
        text = _text(message)
        if not text:
            continue
        _require(all(value is None or _workspace(value, repo) for value in [row.get('cwd'), message.get('cwd')]),
                 f'Cursor line {line} belongs to a different workspace')
        for value in (row.get('sessionId'), message.get('sessionId')):
            _require(value is None or (isinstance(value, str) and value.lower() == session.lower()),
                     'Cursor session ID differs from its canonical filename')
        has_user = True
        value = row.get('timestamp')
        _require(value is None or isinstance(value, str), 'Cursor message needs an ISO timestamp or no timestamp')
        stamp = _date(value) if value is not None else None
        _require(stamp is not None or since is None,
                 'an undated Cursor user turn cannot be compared to the selected cutoff')
        key = row.get('uuid') or line
        _require(isinstance(key, (str, int)), 'invalid Cursor receipt ID')
        if key in seen:
            _require(seen[key] == (stamp, text), 'conflicting Cursor user messages have the same event ID')
            continue
        seen[key] = (stamp, text)
        if since and stamp <= since:
            continue
        _require(not re.search(r'-----BEGIN [A-Z ]*PRIVATE KEY-----', text),
                 'a selected message contains private key material')
        turns.append({'line': line, 'at': stamp.isoformat() if stamp else None,
                      'week': _week(stamp) if stamp else None, 'text': text})
    _require(has_user, 'selected Cursor transcript contains no project user text')
    return session, _digest(raw), turns
