"""Shared, dependency-free helpers: hashing, canonical JSON, atomic writes, path safety."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import secrets
import threading
from pathlib import Path

_append_locks_guard = threading.Lock()
_append_locks: dict[str, threading.Lock] = {}


def _lock_for_path(path: Path) -> threading.Lock:
    key = os.path.realpath(path)
    with _append_locks_guard:
        lock = _append_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _append_locks[key] = lock
        return lock


def now_iso() -> str:
    """UTC timestamp, ISO-8601 with 'Z'. Timestamps are recorded, never used to decide anything."""
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso(s: str) -> _dt.datetime:
    return _dt.datetime.strptime(s.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S.%f%z") if "." in s \
        else _dt.datetime.strptime(s.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z")


def canonical_json(obj) -> bytes:
    """Canonical encoding used for every hash and every signature (see SPEC.md §2).

    sort_keys + compact separators + UTF-8. Any language can reproduce it byte-for-byte.
    """
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(path) -> str | None:
    """SAFETY: the before/after proof for every touched file. None means 'did not exist'."""
    p = Path(path)
    if not p.is_file():
        return None
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def atomic_write_text(path, text: str, *, mode: int | None = None) -> None:
    """Write-temp, fsync, rename with a unique temporary filename in the target directory.

    If `mode` is provided (e.g. 0o600), the temporary file is created with those permissions
    before any data is written and before it becomes visible at `path`.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.parent / f".{p.name}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    open_mode = 0o666 if mode is None else mode
    fd = os.open(str(tmp), flags, open_mode)
    try:
        if mode is not None and hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, mode)
            except OSError:
                pass
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path, obj, *, mode: int | None = None, indent: int | None = 2, sort_keys: bool = True) -> None:
    """Write-temp, fsync, rename. A crash leaves either the old file or the new one, never half."""
    text = json.dumps(obj, indent=indent, sort_keys=sort_keys, ensure_ascii=False) + "\n"
    atomic_write_text(path, text, mode=mode)


def append_jsonl_batch(path, objs) -> None:
    """Append multiple JSON lines in one write and fsync once per batch."""
    items = list(objs)
    if not items:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(obj, sort_keys=True, ensure_ascii=False) + "\n" for obj in items)
    with _lock_for_path(p):
        with open(p, "a", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())


def append_jsonl(path, obj) -> None:
    """Append one JSON line and fsync, so a logged event survives power loss."""
    append_jsonl_batch(path, (obj,))


def read_jsonl(path) -> list:
    p = Path(path)
    if not p.exists():
        return []
    out = []
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                # A torn final line from a crash is ignored, never guessed at.
                continue
    return out


def is_within(path, root) -> bool:
    """SAFETY: true only if `path` resolves inside `root`. Blocks ../ escapes and symlink escapes."""
    try:
        rp = Path(os.path.realpath(path))
        rr = Path(os.path.realpath(root))
        return rp == rr or rr in rp.parents
    except (OSError, ValueError):
        return False


SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def safe_id(s) -> bool:
    """SAFETY: IDs become file names (receipts, quarantine dirs, screenshots). Only plain names allowed."""
    return isinstance(s, str) and bool(SAFE_ID.fullmatch(s)) and ".." not in s


def to_posix_rel(path, root) -> str:
    try:
        return Path(os.path.relpath(path, root)).as_posix()
    except ValueError:
        return Path(os.path.abspath(path)).as_posix()
