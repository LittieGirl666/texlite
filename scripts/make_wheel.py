#!/usr/bin/env python3
"""Build a pure-Python wheel for texlite with the stdlib only (no pip/setuptools needed).

    python3 scripts/make_wheel.py dist/
"""
import base64
import hashlib
import os
import sys
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
from texlite import __version__ as VER  # noqa: E402

NAME = "texlite"
SKIP_DIRS = {"__pycache__"}


def files():
    base = os.path.join(REPO, "texlite")
    for dp, dns, fns in os.walk(base):
        dns[:] = sorted(d for d in dns if d not in SKIP_DIRS)
        for fn in sorted(fns):
            if fn.endswith((".pyc", ".DS_Store")) or fn == ".DS_Store":
                continue
            full = os.path.join(dp, fn)
            yield full, os.path.relpath(full, REPO).replace(os.sep, "/")


def rec(data):
    d = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
    return "sha256=%s,%d" % (d, len(data))


def main(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    whl = os.path.join(out_dir, "%s-%s-py3-none-any.whl" % (NAME, VER))
    di = "%s-%s.dist-info" % (NAME, VER)
    meta = {
        di + "/METADATA": ("Metadata-Version: 2.1\nName: %s\nVersion: %s\n"
                           "Summary: Lightweight remote LaTeX compile service with a local editor and MCP bridge\n"
                           "License: MIT\nRequires-Python: >=3.8\n" % (NAME, VER)),
        di + "/WHEEL": "Wheel-Version: 1.0\nGenerator: texlite-make-wheel\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        di + "/entry_points.txt": ("[console_scripts]\ntexlite = texlite.client.cli:main\n"
                                   "texlite-server = texlite.server.app:main\n"),
        di + "/top_level.txt": "texlite\n",
    }
    records = []
    with zipfile.ZipFile(whl, "w", zipfile.ZIP_DEFLATED) as z:
        for full, arc in files():
            with open(full, "rb") as f:
                data = f.read()
            z.writestr(arc, data)
            records.append("%s,%s" % (arc, rec(data)))
        for arc, text in meta.items():
            data = text.encode()
            z.writestr(arc, data)
            records.append("%s,%s" % (arc, rec(data)))
        records.append(di + "/RECORD,,")
        z.writestr(di + "/RECORD", "\n".join(records) + "\n")
    print(whl)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "dist")
