"""texlite-server: remote LaTeX compile service (stdlib HTTP, Bearer token auth).

    python3 -m texlite.server --port 7700 --data /var/lib/texlite --token-file /etc/texlite/token
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from texlite import __version__
from texlite.common import API_PREFIX, DEFAULT_SERVER_PORT, ENGINES, dumps
from texlite.server import render, synctex
from texlite.server.compiler import Compiler, manifest_key
from texlite.server.store import Store, StoreError

MAX_JSON = 8 * 1024 * 1024
MAX_BLOB = 50 * 1024 * 1024 + 1024


class HttpError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class App:
    def __init__(self, data_dir: str, token: str, workers: int, timeout: int, sandbox: str,
                 mem_mb: int, quiet: bool = False, allow_read=None):
        self.store = Store(data_dir)
        self.token = token
        self.compiler = Compiler(self.store, workers=workers, timeout=timeout, sandbox=sandbox,
                                 mem_mb=mem_mb, allow_read=allow_read)
        self.quiet = quiet
        self.started = time.time()

    def health(self):
        tools = self.compiler.tools
        return {
            "service": "texlite-server",
            "version": __version__,
            "engines": self.compiler.engines(),
            "tools": {k: bool(v) for k, v in tools.items()},
            "sandbox": self.compiler.sandbox,
            "read_roots": len(self.compiler.read_roots),
            "timeout": self.compiler.timeout,
            "uptime": round(time.time() - self.started, 1),
        }


ROUTES = []


def route(method, pattern):
    rx = re.compile("^" + API_PREFIX + pattern + "$")

    def deco(fn):
        ROUTES.append((method, rx, fn))
        return fn
    return deco


class Handler(BaseHTTPRequestHandler):
    server_version = "texlite-server/" + __version__
    protocol_version = "HTTP/1.1"
    app: App = None  # set in main()

    # ---- plumbing ----------------------------------------------------------
    def log_message(self, fmt, *args):
        if not self.app.quiet:
            sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    def _send(self, status, body=b"", ctype="application/json", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, status=200, headers=None):
        self._send(status, dumps(obj), headers=headers)

    def _body(self, limit):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise HttpError(413, "too_large", "request body too large")
        return self.rfile.read(n) if n else b""

    def _json_body(self):
        raw = self._body(MAX_JSON)
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise HttpError(400, "bad_json", "invalid JSON body")

    def _auth(self):
        h = self.headers.get("Authorization", "")
        tok = h[7:] if h.startswith("Bearer ") else ""
        if not tok or not hmac.compare_digest(tok.encode(), self.app.token.encode()):
            raise HttpError(401, "unauthorized", "missing or invalid token")

    def _dispatch(self, method):
        u = urlparse(self.path)
        self.query = {k: v[-1] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/ping":
                return self._send(200, b"texlite-server\n", "text/plain")
            for m, rx, fn in ROUTES:
                if m == method:
                    mt = rx.match(u.path)
                    if mt:
                        self._auth()
                        return fn(self, *mt.groups())
            raise HttpError(404, "not_found", "no route %s %s" % (method, u.path))
        except HttpError as e:
            self._json({"error": e.code, "message": e.message}, e.status)
        except StoreError as e:
            self._json({"error": e.code, "message": e.message}, e.status)
        except (ValueError, FileNotFoundError) as e:
            self._json({"error": "bad_request", "message": str(e)}, 400)
        except RuntimeError as e:
            self._json({"error": "unavailable", "message": str(e)}, 503)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # pragma: no cover
            self.log_message("internal error: %r", e)
            self._json({"error": "internal", "message": repr(e)}, 500)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")


# ---- routes -------------------------------------------------------------------
@route("GET", r"/health")
def r_health(h):
    h._json(h.app.health())


@route("PUT", r"/blobs/([0-9a-f]{64})")
def r_put_blob(h, sha):
    h.app.store.put_blob(sha, h._body(MAX_BLOB))
    h._json({"ok": True, "sha": sha})


@route("POST", r"/projects/([A-Za-z0-9_-]+)/sync")
def r_sync(h, pid):
    body = h._json_body()
    store = h.app.store
    files = store.validate_manifest(body.get("files"))
    missing = store.missing(files)
    out = {"missing": missing}
    if not missing:
        with store.lock(pid):
            out["materialized"] = store.materialize(pid, files)
    h._json(out)


@route("POST", r"/projects/([A-Za-z0-9_-]+)/compile")
def r_compile(h, pid):
    body = h._json_body()
    app = h.app
    store = app.store
    main = body.get("main") or "main.tex"
    engine = body.get("engine") or "pdflatex"
    if engine not in ENGINES:
        raise HttpError(400, "bad_engine", "engine must be one of %s" % ", ".join(ENGINES))
    with store.lock(pid):
        files = body.get("files")
        if files is not None:
            files = store.validate_manifest(files)
            missing = store.missing(files)
            if missing:
                return h._json({"error": "missing_blobs", "message": "upload missing blobs first",
                                "missing": missing}, 409)
            store.materialize(pid, files)
        else:
            files = store.load_state(pid).get("synced")
            if files is None:
                raise HttpError(409, "not_synced", "project has no synced files")
        key = manifest_key(files, main, engine)
        st = store.load_state(pid)
        last = st.get("last") or {}
        if (not body.get("force") and st.get("last_key") == key and last.get("status") == "ok"
                and app.compiler.output_path(pid, "pdf")):
            res = {k: v for k, v in last.items() if k not in ("pdf_rel", "log_rel")}
            res["cached"] = True
            res["duration"] = 0.0
            log_p = app.compiler.output_path(pid, "log")
            res["log_tail"] = "\n".join(_read_text(log_p).splitlines()[-40:]) if log_p else ""
            return h._json(res)
        res = app.compiler.compile(pid, main, engine, body.get("timeout"))
        st = store.load_state(pid)
        st["last_key"] = key
        store.save_state(pid, st)
    res["cached"] = False
    h._json(res)


@route("GET", r"/projects/([A-Za-z0-9_-]+)/result")
def r_result(h, pid):
    last = h.app.store.load_state(pid).get("last")
    if not last:
        raise HttpError(404, "no_result", "not compiled yet")
    h._json({k: v for k, v in last.items() if k not in ("pdf_rel", "log_rel")})


@route("GET", r"/projects/([A-Za-z0-9_-]+)/pdf")
def r_pdf(h, pid):
    p = h.app.compiler.output_path(pid, "pdf")
    if not p:
        raise HttpError(404, "no_pdf", "no PDF available")
    sha = (h.app.store.load_state(pid).get("last") or {}).get("pdf_sha") or ""
    etag = '"%s"' % sha
    if sha and h.headers.get("If-None-Match") == etag:
        return h._send(304, b"", headers={"ETag": etag})
    with open(p, "rb") as f:
        data = f.read()
    h._send(200, data, "application/pdf", {"ETag": etag})


@route("GET", r"/projects/([A-Za-z0-9_-]+)/log")
def r_log(h, pid):
    p = h.app.compiler.output_path(pid, "log")
    if not p:
        raise HttpError(404, "no_log", "no log available")
    h._send(200, _read_text(p).encode("utf-8"), "text/plain; charset=utf-8")


@route("GET", r"/projects/([A-Za-z0-9_-]+)/synctex/view")
def r_sync_view(h, pid):
    q = h.query
    pdf = _need_pdf(h, pid)
    res = synctex.view(h.app.store.src_dir(pid), pdf, q.get("file", ""), int(q.get("line", "1")),
                       int(q.get("col", "0") or 0))
    if not res:
        raise HttpError(404, "no_match", "no SyncTeX match")
    h._json(res)


@route("GET", r"/projects/([A-Za-z0-9_-]+)/synctex/edit")
def r_sync_edit(h, pid):
    q = h.query
    pdf = _need_pdf(h, pid)
    res = synctex.edit(h.app.store.src_dir(pid), pdf, int(q.get("page", "1")),
                       float(q.get("x", "0")), float(q.get("y", "0")))
    if not res:
        raise HttpError(404, "no_match", "no SyncTeX match")
    h._json(res)


@route("GET", r"/projects/([A-Za-z0-9_-]+)/render")
def r_render(h, pid):
    q = h.query
    pdf = _need_pdf(h, pid)
    sha = (h.app.store.load_state(pid).get("last") or {}).get("pdf_sha") or "nosha"
    png = render.render_png(pdf, sha, int(q.get("page", "1")), int(q.get("dpi", "110")),
                            os.path.join(h.app.store.project_dir(pid), "cache"))
    h._send(200, png, "image/png")


@route("GET", r"/projects/([A-Za-z0-9_-]+)/text")
def r_text(h, pid):
    q = h.query
    pdf = _need_pdf(h, pid)
    first = int(q.get("first", "1"))
    txt = render.pdf_text(pdf, first, int(q.get("last", str(first))))
    h._send(200, txt.encode("utf-8"), "text/plain; charset=utf-8")


@route("DELETE", r"/projects/([A-Za-z0-9_-]+)")
def r_delete(h, pid):
    with h.app.store.lock(pid):
        h.app.store.delete_project(pid)
    h._json({"ok": True})


def _need_pdf(h, pid):
    p = h.app.compiler.output_path(pid, "pdf")
    if not p:
        raise HttpError(404, "no_pdf", "compile first")
    return p


def _read_text(p):
    with open(p, "rb") as f:
        return f.read().decode("utf-8", errors="replace")


# ---- entry point --------------------------------------------------------------
def load_or_create_token(path: str) -> str:
    if os.path.exists(path):
        with open(path) as f:
            tok = f.read().strip()
        if tok:
            return tok
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tok = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(tok + "\n")
    return tok


def _gc_loop(app: App, interval: float = 86400.0):
    while True:
        time.sleep(interval)
        try:
            app.store.gc()
        except Exception as e:  # pragma: no cover
            sys.stderr.write("gc error: %r\n" % e)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="texlite-server", description="TeXLite remote LaTeX compile service")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1; use an SSH tunnel)")
    ap.add_argument("--port", type=int, default=DEFAULT_SERVER_PORT)
    ap.add_argument("--data", default=os.environ.get("TEXLITE_DATA", os.path.expanduser("~/.texlite-server")))
    ap.add_argument("--token-file", default=None, help="default: <data>/token (created if missing)")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    ap.add_argument("--timeout", type=int, default=120, help="per-compile timeout in seconds")
    ap.add_argument("--sandbox", choices=("strict", "relaxed"), default="strict",
                    help="strict: no shell-escape + paranoid file access; relaxed: TeX Live defaults (restricted shell-escape)")
    ap.add_argument("--allow-read", action="append", default=[], metavar="DIR",
                    help="extra directory TeX may read in strict mode (repeatable), e.g. a shared font dir")
    ap.add_argument("--mem-mb", type=int, default=4096, help="address-space limit per TeX process (Linux)")
    ap.add_argument("--print-token", action="store_true", help="print the token and exit")
    ap.add_argument("--check", action="store_true", help="print tool detection as JSON and exit")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--version", action="version", version="texlite-server " + __version__)
    a = ap.parse_args(argv)

    token_file = a.token_file or os.path.join(a.data, "token")
    token = load_or_create_token(token_file)
    if a.print_token:
        print(token)
        return
    app = App(a.data, token, a.workers, a.timeout, a.sandbox, a.mem_mb, quiet=a.quiet,
              allow_read=a.allow_read)
    if a.check:
        print(json.dumps(app.health(), indent=2))
        return
    Handler.app = app
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=_gc_loop, args=(app,), daemon=True).start()
    h = app.health()
    print("texlite-server %s listening on http://%s:%d  data=%s  engines=%s  sandbox=%s"
          % (__version__, a.host, a.port, app.store.data, ",".join(h["engines"]) or "NONE", a.sandbox),
          flush=True)
    if not h["tools"].get("latexmk"):
        print("WARNING: latexmk not found; install TeX Live (see INSTALL.md)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
