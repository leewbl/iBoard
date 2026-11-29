#!/bin/sh
# Portable task-free logger. The advisory lock is held on the log itself.
if [ "$#" -ne 6 ]; then
    echo 'usage: log.sh <logfile> <phase> <decision> <why> <evidence> <result>' >&2
    exit 1
fi

exec python3 - "$@" <<'PY'
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import stat
import sys


HEADER = b"ts\tphase\tdecision\twhy\tevidence\tresult\n"


def cell(value):
    text = value.translate(str.maketrans({"\t": " ", "\r": " ", "\n": " "}))
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def append(logfile, fields):
    path = Path(logfile)
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("select a regular decision log with one link")
        fcntl.flock(fd, fcntl.LOCK_EX)
        info = os.fstat(fd)
        if not os.path.samestat(info, path.lstat()):
            raise ValueError("the selected log changed while waiting for its lock")
        if info.st_size:
            if os.pread(fd, len(HEADER), 0) != HEADER or os.pread(fd, 1, info.st_size - 1) != b"\n":
                raise ValueError("existing log has a different header or an incomplete final row")
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = "\t".join([stamp, *(cell(field) for field in fields)]) + "\n"
        data = memoryview((b"" if info.st_size else HEADER) + row.encode("utf-8"))
        while data:
            count = os.write(fd, data)
            if count == 0:
                raise OSError("no bytes written to decision log")
            data = data[count:]
    finally:
        os.close(fd)


try:
    append(sys.argv[1], sys.argv[2:])
except (OSError, ValueError) as error:
    sys.exit(f"log.sh: {error}")
PY
