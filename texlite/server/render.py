"""PDF page rendering / text extraction via poppler (pdftoppm, pdftotext)."""
from __future__ import annotations

import os
import subprocess
import tempfile

from texlite.server.compiler import tool_path, which


def render_png(pdf_path: str, pdf_sha: str, page: int, dpi: int, cache_dir: str) -> bytes:
    dpi = int(min(max(dpi, 36), 220))
    page = int(page)
    if page < 1:
        raise ValueError("page must be >= 1")
    os.makedirs(cache_dir, exist_ok=True)
    cached = os.path.join(cache_dir, "%s-p%d-%d.png" % (pdf_sha[:16], page, dpi))
    if os.path.exists(cached):
        with open(cached, "rb") as f:
            return f.read()
    exe = which("pdftoppm")
    if not exe:
        raise RuntimeError("pdftoppm (poppler-utils) not installed on server")
    with tempfile.TemporaryDirectory() as td:
        prefix = os.path.join(td, "page")
        p = subprocess.run([exe, "-f", str(page), "-l", str(page), "-r", str(dpi), "-png",
                            "-singlefile", pdf_path, prefix],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                           env={"PATH": tool_path()})
        out = prefix + ".png"
        if p.returncode != 0 or not os.path.exists(out):
            raise ValueError("cannot render page %d: %s" % (page, p.stderr.decode(errors="replace").strip()))
        with open(out, "rb") as f:
            data = f.read()
    # keep the cache small: drop renders of older PDFs
    for name in os.listdir(cache_dir):
        if not name.startswith(pdf_sha[:16]):
            try:
                os.unlink(os.path.join(cache_dir, name))
            except OSError:
                pass
    with open(cached, "wb") as f:
        f.write(data)
    return data


def pdf_text(pdf_path: str, first: int, last: int) -> str:
    exe = which("pdftotext")
    if not exe:
        raise RuntimeError("pdftotext (poppler-utils) not installed on server")
    first = max(int(first), 1)
    last = max(int(last), first)
    if last - first > 30:
        last = first + 30
    p = subprocess.run([exe, "-f", str(first), "-l", str(last), "-layout", pdf_path, "-"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                       env={"PATH": tool_path()})
    if p.returncode != 0:
        raise ValueError(p.stderr.decode(errors="replace").strip() or "pdftotext failed")
    return p.stdout.decode("utf-8", errors="replace")
