"""Thin wrappers around the `synctex` CLI with path mapping to workspace-relative paths."""
from __future__ import annotations

import os
import subprocess
from typing import Dict, List, Optional

from texlite.common import norm_relpath
from texlite.server.compiler import tool_path, which


def _run(args: List[str], cwd: str) -> str:
    exe = which("synctex")
    if not exe:
        raise RuntimeError("synctex not installed on server")
    p = subprocess.run([exe] + args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=20, env={"PATH": tool_path()})
    return p.stdout.decode("utf-8", errors="replace")


def _records(out: str) -> List[Dict[str, str]]:
    recs: List[Dict[str, str]] = []
    cur: Dict[str, str] = {}
    started = False
    for line in out.splitlines():
        if line.startswith("SyncTeX result begin"):
            started = True
            continue
        if line.startswith("SyncTeX result end"):
            break
        if not started or ":" not in line:
            continue
        k, v = line.split(":", 1)
        if k in ("Output", "Input") and cur and k in cur:
            recs.append(cur)
            cur = {}
        if k == "Page" and "Page" in cur:
            recs.append(cur)
            cur = {}
        cur[k] = v.strip()
    if cur:
        recs.append(cur)
    return recs


def view(src_root: str, pdf_path: str, rel: str, line: int, col: int = 0) -> Optional[Dict]:
    rel = norm_relpath(rel)
    candidates = [os.path.join(src_root, *rel.split("/")), "./" + rel, rel]
    for cand in candidates:
        out = _run(["view", "-i", "%d:%d:%s" % (line, max(col, 0), cand), "-o", pdf_path],
                   cwd=os.path.dirname(pdf_path))
        for r in _records(out):
            if "Page" not in r:
                continue
            try:
                page = int(r["Page"])
                h, v = float(r.get("h", r.get("x", 0))), float(r.get("v", r.get("y", 0)))
                w, hh = float(r.get("W", 0)), float(r.get("H", 0))
            except ValueError:
                continue
            return {"page": page, "x": round(h, 2), "y": round(v - hh, 2),
                    "w": round(w, 2), "h": round(hh, 2)}
    return None


def edit(src_root: str, pdf_path: str, page: int, x: float, y: float) -> Optional[Dict]:
    out = _run(["edit", "-o", "%d:%s:%s:%s" % (page, x, y, pdf_path)], cwd=os.path.dirname(pdf_path))
    for r in _records(out):
        inp = r.get("Input")
        if not inp:
            continue
        p = inp
        if not os.path.isabs(p):
            p = os.path.join(os.path.dirname(pdf_path), p)
        p = os.path.normpath(p)
        root = os.path.normpath(src_root)
        if not (p == root or p.startswith(root + os.sep)):
            continue
        try:
            line = int(r.get("Line", "0"))
            column = int(r.get("Column", "-1"))
        except ValueError:
            continue
        return {"file": os.path.relpath(p, root).replace(os.sep, "/"), "line": max(line, 1),
                "column": max(column, 0)}
    return None
