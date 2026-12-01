#!/usr/bin/env python3
"""Post-install self-check for texlite-server (stdlib only).

    python3 selfcheck.py --port 7700 --token-file /etc/texlite/token [--dir selfcheck]

Uploads the documents in selfcheck/ and compiles: pdflatex.tex (pdflatex + bibtex + tikz),
xelatex-ctex.tex (xelatex + ctex), biblatex.tex (pdflatex + biber). Exit 0 if pdflatex works.
"""
import argparse
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

CASES = [("pdflatex.tex", "pdflatex", True), ("xelatex-ctex.tex", "xelatex", False), ("biblatex.tex", "pdflatex", False)]


def req(base, tok, method, path, body=None, raw=None, timeout=600):
    hdrs = {"Authorization": "Bearer " + tok}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    elif raw is not None:
        data = raw
        hdrs["Content-Type"] = "application/octet-stream"
    r = urllib.request.Request(base + "/api/v1" + path, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return e.code, {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7700)
    ap.add_argument("--token-file", default="/etc/texlite/token")
    ap.add_argument("--dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "selfcheck"))
    a = ap.parse_args()
    base = "http://127.0.0.1:%d" % a.port
    tok = open(a.token_file).read().strip()
    st, h = req(base, tok, "GET", "/health", timeout=10)
    if st != 200:
        print("✗ /health failed (%s): %s" % (st, h))
        return 2
    print("✓ texlite-server %s  engines: %s  sandbox: %s" % (h["version"], ", ".join(h["engines"]) or "NONE", h["sandbox"]))
    missing = [k for k, v in h["tools"].items() if not v]
    if missing:
        print("  ! missing tools: %s" % ", ".join(missing))
    files, blobs = {}, {}
    for fn in sorted(os.listdir(a.dir)):
        data = open(os.path.join(a.dir, fn), "rb").read()
        sha = hashlib.sha256(data).hexdigest()
        files[fn], blobs[sha] = sha, data
    pid = "selfcheck-" + hashlib.sha256(base.encode()).hexdigest()[:12]
    st, r = req(base, tok, "POST", "/projects/%s/sync" % pid, {"files": files})
    for sha in r.get("missing", []):
        req(base, tok, "PUT", "/blobs/" + sha, raw=blobs[sha])
    rc = 0
    for main, engine, required in CASES:
        st, r = req(base, tok, "POST", "/projects/%s/compile" % pid, {"main": main, "engine": engine, "files": files, "force": True})
        ok = st == 200 and r.get("status") == "ok"
        mark = "✓" if ok else ("✗" if required else "!")
        info = "%s pages, %.1fs" % (r.get("pages"), r.get("duration") or 0) if ok else (
            r.get("message") or "; ".join(d["message"] for d in r.get("diagnostics", []) if d["severity"] == "error")[:300])
        print("%s %-18s %-9s %s" % (mark, main, engine, info))
        if required and not ok:
            rc = 1
    req(base, tok, "DELETE", "/projects/%s" % pid)
    return rc


if __name__ == "__main__":
    sys.exit(main())
