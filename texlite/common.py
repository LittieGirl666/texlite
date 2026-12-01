"""Helpers shared by the TeXLite server and client (stdlib only, Python >= 3.8)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile

API_PREFIX = "/api/v1"
DEFAULT_SERVER_PORT = 7700
DEFAULT_DAEMON_PORT = 8765
ENGINES = ("pdflatex", "xelatex", "lualatex")

_PID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_sha(s: str) -> bool:
    return isinstance(s, str) and bool(_SHA_RE.match(s))


def is_pid(s: str) -> bool:
    return isinstance(s, str) and bool(_PID_RE.match(s))


def norm_relpath(p: str) -> str:
    """Normalise a workspace-relative POSIX path; raise ValueError if it could escape the root."""
    if not isinstance(p, str) or not p or "\x00" in p:
        raise ValueError("empty or invalid path")
    p = p.replace("\\", "/")
    if p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        raise ValueError("absolute path not allowed: %s" % p)
    parts = []
    for seg in p.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            raise ValueError("parent reference not allowed: %s" % p)
        parts.append(seg)
    if not parts:
        raise ValueError("empty path")
    return "/".join(parts)


def safe_join(root: str, rel: str) -> str:
    """Join a relative path onto root and verify (via realpath) it stays inside root."""
    rel = norm_relpath(rel)
    path = os.path.join(root, *rel.split("/"))
    real_root = os.path.realpath(root)
    # Check the deepest existing ancestor so symlinked directories cannot point outside.
    probe = path
    while not os.path.lexists(probe) and probe != root:
        probe = os.path.dirname(probe)
    real = os.path.realpath(probe)
    if real != real_root and not real.startswith(real_root + os.sep):
        raise ValueError("path escapes workspace: %s" % rel)
    return path


def atomic_write(path: str, data: bytes) -> None:
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tl-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path: str, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path: str, obj) -> None:
    atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))


def dumps(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")
