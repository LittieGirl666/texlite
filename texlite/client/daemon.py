"""Local daemon: serves the web UI, the browser REST/SSE API (docs/API.md) and the MCP endpoint."""
from __future__ import annotations

import json
import mimetypes
import os
import subprocess
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, Optional
from urllib.parse import parse_qs, urlparse

from texlite import __version__
from texlite.client import config as cfgmod
from texlite.client.remote import Connection, RemoteError
from texlite.client.state import EventBus, SessionState
from texlite.client.watcher import Watcher
from texlite.client.workspace import Conflict, Workspace, browse, decode_text
from texlite.common import ENGINES, atomic_write, dumps, norm_relpath, read_json, write_json
import hmac

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
MIME = {".mjs": "text/javascript", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml",
        ".html": "text/html; charset=utf-8", ".json": "application/json", ".png": "image/png",
        ".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
        ".woff2": "font/woff2", ".pdf": "application/pdf"}


def _err_result(status: str, message: str, main: str, engine: str) -> Dict:
    return {"status": status, "duration": 0.0, "pages": None, "pdf_sha": None, "stale": False,
            "main": main, "engine": engine, "message": message,
            "diagnostics": [{"file": None, "line": None, "severity": "error", "message": message,
                             "external": False, "raw": ""}],
            "counts": {"error": 1, "warning": 0, "badbox": 0}, "log_tail": "", "finished_at": time.time()}


class Daemon:
    def __init__(self, cfg: Dict, conn: Connection, ws: Workspace, port: int, mode: Optional[str] = None,
                 verbose: bool = False):
        from texlite.client.mcp import McpServer
        self.cfg = cfg
        self.conn = conn
        self.port = port
        self.verbose = verbose
        self.token = cfg["local_token"]
        self.bus = EventBus()
        self.session = SessionState(self.bus)
        self.compile_lock = threading.Lock()
        self.auto_timer: Optional[threading.Timer] = None
        self.pending_auto = False
        self.remote_ok = False
        self.remote_msg = conn.message
        self.remote_health: Dict = {}
        self.mode = mode or cfg.get("mode") or "classic"
        self.theme = cfgmod.load_theme(cfg)
        self.ws: Optional[Workspace] = None
        self.watcher: Optional[Watcher] = None
        self.last_compile: Optional[Dict] = None
        self.pdf_sha: Optional[str] = None
        self._last_key: Optional[str] = None
        self.mcp = McpServer(self)
        self._attach(ws)
        conn.on_status = self._on_remote_status
        if conn.tunnel:
            conn.tunnel.on_status = self._on_remote_status

    # ---- workspace -------------------------------------------------------------
    def _attach(self, ws: Workspace):
        if self.watcher:
            self.watcher.stop()
        self.ws = ws
        self._last_key = None
        saved = read_json(os.path.join(ws.meta, "last_compile.json"), None)
        self.last_compile = saved
        self.pdf_sha = (saved or {}).get("pdf_sha") if self.pdf_path() and os.path.exists(self.pdf_path()) else None
        self.watcher = Watcher(ws, self._on_changes)
        self.watcher.start()
        cfgmod.add_recent(self.cfg, ws.root)
        if self.mode == "ai":
            self.write_mcp_json(only_if_missing=True)

    def open_workspace(self, path: str) -> Dict:
        ws = Workspace(path)
        with self.compile_lock:
            self._attach(ws)
        self.session.clear_annotations()
        st = self.state()
        self.bus.publish("workspace_changed", st)
        return st

    def pdf_path(self) -> Optional[str]:
        if not self.ws:
            return None
        stem = os.path.splitext(os.path.basename(self.ws.project.get("main", "main.tex")))[0]
        return os.path.join(self.ws.meta, "out", stem + ".pdf")

    def config(self) -> Dict:
        p = self.ws.project
        return {"main": p.get("main"), "engine": p.get("engine"), "auto_compile": bool(p.get("auto_compile")),
                "mode": self.mode}

    def set_config(self, body: Dict) -> Dict:
        p = self.ws.project
        if "main" in body:
            main = norm_relpath(body["main"])
            if not main.endswith(".tex") or not os.path.isfile(self.ws.abspath(main)):
                raise ValueError("main must be an existing .tex file")
            p["main"] = main
        if "engine" in body:
            if body["engine"] not in ENGINES:
                raise ValueError("engine must be one of %s" % ", ".join(ENGINES))
            p["engine"] = body["engine"]
        if "auto_compile" in body:
            p["auto_compile"] = bool(body["auto_compile"])
        if "mode" in body:
            if body["mode"] not in ("classic", "ai"):
                raise ValueError("mode must be classic or ai")
            self.mode = body["mode"]
            self.cfg["mode"] = self.mode
            cfgmod.save(self.cfg)
            if self.mode == "ai":
                self.write_mcp_json(only_if_missing=True)
        self.ws.save_project()
        c = self.config()
        self.bus.publish("config_changed", c)
        return c

    def state(self) -> Dict:
        ws = self.ws
        engines = self.remote_health.get("engines") or list(ENGINES)
        return {
            "version": __version__,
            "workspace": {"root": ws.root, "name": ws.name, "pid": ws.pid},
            "config": self.config(),
            "engines": engines,
            "tex_files": ws.tex_files(),
            "remote": {"name": self.conn.name, "ok": self.remote_ok, "message": self.remote_msg,
                       "via": self.conn.via},
            "last_compile": self.last_compile,
            "pdf_sha": self.pdf_sha,
            "mcp": {"url": self.mcp_url(), "sessions": self.session.sessions()},
            "annotations": list(self.session.annotations),
            "home": os.path.expanduser("~"),
            "recent": self.cfg.get("recent", []),
            "theme": {k: v for k, v in self.theme.items() if k != "dir"},
        }

    # ---- remote status -----------------------------------------------------------
    def _on_remote_status(self, ok: bool, message: str):
        changed = ok != self.remote_ok or message != self.remote_msg
        self.remote_ok, self.remote_msg = ok, message
        if changed:
            self.bus.publish("server_status", {"ok": ok, "message": message})

    def health_loop(self):
        while True:
            try:
                h = self.conn.client.health()
                self.remote_health = h
                self._on_remote_status(True, "texlite-server %s · %s" % (h.get("version"),
                                                                         ",".join(h.get("engines", []))))
            except RemoteError as e:
                self._on_remote_status(False, e.message)
            time.sleep(15)

    # ---- file changes --------------------------------------------------------------
    def classify_external(self) -> str:
        if self.mode == "ai" and time.time() - self.session.last_mcp_activity < 30:
            return "claude"
        return "external"

    def _on_changes(self, changes):
        ws = self.ws
        tree = False
        for c in changes:
            rel, kind = c["path"], c["kind"]
            if kind in ("added", "removed"):
                tree = True
            source = ws.last_source.get(rel, "user") if c["own"] else self.classify_external()
            data = c.get("data")
            if kind != "removed" and data is not None and decode_text(data) is not None:
                if c["own"]:
                    ws.snapshot(rel, data, source, coalesce_s=60 if source == "user" else 0)
                else:
                    old = ws.text_cache.get(rel)
                    if old is not None and old != data:
                        ws.snapshot(rel, old, ws.last_source.get(rel, "user"))
                    ws.snapshot(rel, data, source)
                    ws.last_source[rel] = source
                ws.text_cache[rel] = data
            if kind == "removed":
                ws.text_cache.pop(rel, None)
            self.bus.publish("file_changed", {"path": rel, "kind": kind, "source": source, "sha": c["sha"]})
        if tree:
            self.bus.publish("tree_changed", {})
        if ws.project.get("auto_compile"):
            self._schedule_auto()

    def _schedule_auto(self, delay: float = 1.5):
        if self.auto_timer:
            self.auto_timer.cancel()
        self.auto_timer = threading.Timer(delay, self._auto_fire)
        self.auto_timer.daemon = True
        self.auto_timer.start()

    def _auto_fire(self):
        if self.compile_lock.locked():
            self.pending_auto = True
            return
        self.compile(reason="auto")

    # ---- compile -------------------------------------------------------------------
    def compile(self, main: Optional[str] = None, engine: Optional[str] = None, reason: str = "user") -> Dict:
        ws = self.ws
        upd = {}
        if main:
            upd["main"] = main
        if engine:
            upd["engine"] = engine
        if upd:
            self.set_config(upd)
        main = ws.project.get("main", "main.tex")
        engine = ws.project.get("engine", "pdflatex")
        if not self.compile_lock.acquire(timeout=0 if reason == "auto" else 900):
            r = _err_result("busy", "another compile is running", main, engine)
            r["counts"] = {"error": 0, "warning": 0, "badbox": 0}
            r["diagnostics"] = []
            return r
        try:
            try:
                files = ws.manifest()
            except OSError as e:
                files = None
                manifest_err = str(e)
            key = None
            if files is not None:
                key = "%s|%s|%s" % (main, engine, sorted(files.items()))
                if reason == "auto" and key == self._last_key and self.last_compile:
                    return self.last_compile  # nothing changed since the last compile: stay quiet
            take = int(ws.project.get("take", 0)) + 1
            ws.project["take"] = take
            ws.save_project()
            self.bus.publish("compile_started", {"take": take, "reason": reason})
            t0 = time.time()
            try:
                if files is None:
                    raise OSError(manifest_err)
                if main not in files:
                    res = _err_result("error", "main file not found: %s" % main, main, engine)
                else:
                    res = self.conn.client.sync_and_compile(ws.pid, files, ws.read_blob, main, engine)
                    self._on_remote_status(True, self.remote_msg if self.remote_ok else "connected")
            except RemoteError as e:
                status = "unreachable" if e.status == 0 else "error"
                if e.status == 0:
                    self._on_remote_status(False, e.message)
                res = _err_result(status, e.message, main, engine)
            except (OSError, ValueError, KeyError) as e:
                res = _err_result("error", "sync failed: %s" % e, main, engine)
            res["take"] = take
            res["reason"] = reason
            res["roundtrip"] = round(time.time() - t0, 2)
            res.setdefault("message", "")
            if res.get("pdf_sha") and (res["pdf_sha"] != self.pdf_sha or not os.path.exists(self.pdf_path())):
                try:
                    data = self.conn.client.pdf(ws.pid)
                    if data:
                        atomic_write(self.pdf_path(), data)
                        self.pdf_sha = res["pdf_sha"]
                except RemoteError as e:
                    res["message"] = "PDF download failed: %s" % e.message
            elif res.get("pdf_sha"):
                self.pdf_sha = res["pdf_sha"]
            self.last_compile = res
            self._last_key = key if res.get("status") in ("ok", "error", "timeout") else None
            try:
                write_json(os.path.join(ws.meta, "last_compile.json"), res)
            except OSError:
                pass
            self.bus.publish("compile_done", res)
            return res
        finally:
            self.compile_lock.release()
            if self.pending_auto:
                self.pending_auto = False
                self._schedule_auto(0.3)

    # ---- MCP config ----------------------------------------------------------------
    def mcp_url(self) -> str:
        return "http://127.0.0.1:%d/mcp" % self.port

    def mcp_config(self) -> Dict:
        url = self.mcp_url()
        entry = {"type": "http", "url": url, "headers": {"Authorization": "Bearer " + self.token}}
        mcp_json = json.dumps({"mcpServers": {"texlite": entry}}, indent=2)
        cmd = 'claude mcp add --transport http texlite %s --header "Authorization: Bearer %s"' % (url, self.token)
        cur = read_json(os.path.join(self.ws.root, ".mcp.json"), {}) or {}
        written = (cur.get("mcpServers") or {}).get("texlite", {}).get("url") == url
        return {"url": url, "mcp_json": mcp_json, "claude_cmd": cmd, "written": written}

    def write_mcp_json(self, only_if_missing: bool = False) -> str:
        p = os.path.join(self.ws.root, ".mcp.json")
        cur = read_json(p, {}) or {}
        servers = cur.setdefault("mcpServers", {})
        entry = {"type": "http", "url": self.mcp_url(), "headers": {"Authorization": "Bearer " + self.token}}
        if only_if_missing and servers.get("texlite") == entry:
            return p
        servers["texlite"] = entry
        write_json(p, cur)
        return p

    # ---- serving -------------------------------------------------------------------
    def serve(self, host: str = "127.0.0.1"):
        Handler.d = self
        srv = ThreadingHTTPServer((host, self.port), Handler)
        srv.daemon_threads = True
        threading.Thread(target=self.health_loop, daemon=True).start()
        return srv


# =====================================================================================
API = {}


def api(method, path):
    def deco(fn):
        API[(method, path)] = fn
        return fn
    return deco


class HttpErr(Exception):
    def __init__(self, status, code, message, extra=None):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra or {}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "texlite/" + __version__
    d: Daemon = None

    def log_message(self, fmt, *args):
        if self.d.verbose:
            sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    # ---- helpers -----------------------------------------------------------
    def send_bytes(self, status, body, ctype, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, obj, status=200, headers=None):
        self.send_bytes(status, dumps(obj), "application/json; charset=utf-8", headers)

    def body_bytes(self, limit=60 * 1024 * 1024) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise HttpErr(413, "too_large", "body too large")
        return self.rfile.read(n) if n else b""

    def body_json(self) -> Dict:
        raw = self.body_bytes(16 * 1024 * 1024)
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise HttpErr(400, "bad_json", "invalid JSON")

    def q(self, key, default=None):
        v = self.query.get(key)
        return v[-1] if v else default

    def _allowed_origins(self):
        p = self.d.port
        return {"http://127.0.0.1:%d" % p, "http://localhost:%d" % p}

    def _guard(self):
        p = self.d.port
        host = self.headers.get("Host", "")
        if host not in ("127.0.0.1:%d" % p, "localhost:%d" % p):
            raise HttpErr(403, "bad_host", "unexpected Host header")
        origin = self.headers.get("Origin")
        if origin and origin not in self._allowed_origins():
            raise HttpErr(403, "bad_origin", "cross-origin request rejected")

    def _token_ok(self) -> bool:
        tok = None
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            tok = auth[7:].strip()
        else:
            c = SimpleCookie(self.headers.get("Cookie", ""))
            if "texlite_t" in c:
                tok = c["texlite_t"].value
        return bool(tok) and hmac.compare_digest(tok.encode(), self.d.token.encode())

    # ---- dispatch --------------------------------------------------------------
    def _handle(self, method):
        u = urlparse(self.path)
        self.query = parse_qs(u.query)
        path = u.path
        try:
            self._guard()
            if path == "/mcp":
                if not self._token_ok():
                    raise HttpErr(401, "unauthorized", "missing or invalid token")
                return self.d.mcp.handle_http(self, method)
            if path.startswith("/api/"):
                if not self._token_ok():
                    raise HttpErr(401, "unauthorized", "open the URL printed in the terminal")
                fn = API.get((method, path))
                if not fn:
                    raise HttpErr(404, "not_found", "no route %s %s" % (method, path))
                return fn(self)
            if method not in ("GET", "HEAD"):
                raise HttpErr(405, "method", "method not allowed")
            if path.startswith("/theme/"):
                return self._static(self.d.theme["dir"], path[len("/theme/"):])
            if path in ("/", "/index.html"):
                t = self.q("t")
                if t and hmac.compare_digest(t.encode(), self.d.token.encode()):
                    return self.send_bytes(302, b"", "text/plain", {
                        "Location": "/",
                        "Set-Cookie": "texlite_t=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=2592000" % t})
                return self._static(WEB_DIR, "index.html")
            return self._static(WEB_DIR, path.lstrip("/"))
        except HttpErr as e:
            out = {"error": e.code, "message": e.message}
            out.update(e.extra)
            self.send_json(out, e.status)
        except Conflict as e:
            self.send_json({"error": "conflict", "message": "file changed on disk", "sha": e.sha,
                            "content": e.content}, 409)
        except RemoteError as e:
            st = e.status if e.status in (404, 409) else 502
            self.send_json({"error": e.code, "message": e.message}, st)
        except FileNotFoundError as e:
            self.send_json({"error": "not_found", "message": "not found: %s" % e}, 404)
        except FileExistsError as e:
            self.send_json({"error": "exists", "message": "already exists: %s" % e}, 409)
        except (ValueError, KeyError, TypeError) as e:
            self.send_json({"error": "bad_request", "message": str(e)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # pragma: no cover
            sys.stderr.write("internal error: %r\n" % e)
            try:
                self.send_json({"error": "internal", "message": repr(e)}, 500)
            except Exception:
                pass

    def do_GET(self):
        self._handle("GET")

    def do_HEAD(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    def _static(self, base, rel):
        rel = rel or "index.html"
        try:
            rel = norm_relpath(rel)
        except ValueError:
            raise HttpErr(404, "not_found", "not found")
        p = os.path.join(base, *rel.split("/"))
        if not os.path.isfile(p):
            raise HttpErr(404, "not_found", "not found: /%s" % rel)
        ext = os.path.splitext(p)[1].lower()
        ctype = MIME.get(ext) or mimetypes.guess_type(p)[0] or "application/octet-stream"
        with open(p, "rb") as f:
            self.send_bytes(200, f.read(), ctype)


# ---- browser API --------------------------------------------------------------------
@api("GET", "/api/state")
def a_state(h):
    h.send_json(h.d.state())


@api("PUT", "/api/config")
def a_config(h):
    h.send_json(h.d.set_config(h.body_json()))


@api("GET", "/api/fs/tree")
def a_tree(h):
    h.send_json({"tree": h.d.ws.tree()})


@api("GET", "/api/fs/file")
def a_file_get(h):
    h.send_json(h.d.ws.read_file(h.q("path", "")))


@api("GET", "/api/fs/raw")
def a_raw(h):
    rel = norm_relpath(h.q("path", ""))
    data = h.d.ws.read_raw(rel)
    ctype = MIME.get(os.path.splitext(rel)[1].lower()) or mimetypes.guess_type(rel)[0] or "application/octet-stream"
    h.send_bytes(200, data, ctype)


@api("PUT", "/api/fs/file")
def a_file_put(h):
    b = h.body_json()
    if not isinstance(b.get("content"), str):
        raise ValueError("content must be a string")
    sha = h.d.ws.write_text(h.q("path", ""), b["content"], b.get("base_sha"), source="user")
    h.send_json({"sha": sha})


@api("PUT", "/api/fs/upload")
def a_upload(h):
    rel = norm_relpath(h.q("path", ""))
    sha = h.d.ws.write_bytes(rel, h.body_bytes(), source="user")
    h.send_json({"path": rel, "sha": sha})


@api("POST", "/api/fs/new")
def a_new(h):
    b = h.body_json()
    h.send_json({"path": h.d.ws.new(b.get("path", ""), b.get("kind", "file"))})


@api("POST", "/api/fs/rename")
def a_rename(h):
    b = h.body_json()
    h.send_json({"path": h.d.ws.rename(b.get("from", ""), b.get("to", ""))})


@api("POST", "/api/fs/delete")
def a_delete(h):
    rel = norm_relpath(h.body_json().get("path", ""))
    ws = h.d.ws
    p = ws.abspath(rel)
    if os.path.isdir(p):
        for dp, _, fns in os.walk(p):
            for fn in fns:
                h.d.watcher.own_deletes.add(os.path.relpath(os.path.join(dp, fn), ws.root).replace(os.sep, "/"))
    else:
        h.d.watcher.own_deletes.add(rel)
    ws.delete(rel)
    h.send_json({"ok": True})


@api("GET", "/api/fs/browse")
def a_browse(h):
    h.send_json(browse(h.q("path"), os.path.expanduser("~")))


@api("POST", "/api/workspace/open")
def a_ws_open(h):
    p = h.body_json().get("path", "")
    home = os.path.realpath(os.path.expanduser("~"))
    rp = os.path.realpath(os.path.expanduser(p))
    if not (rp == home or rp.startswith(home + os.sep)):
        raise ValueError("workspace must be under %s" % home)
    h.send_json(h.d.open_workspace(rp))


@api("POST", "/api/reveal-in-finder")
def a_reveal(h):
    b = h.body_json()
    target = h.d.ws.abspath(b["path"]) if b.get("path") else h.d.pdf_path()
    if not target or not os.path.exists(target):
        raise FileNotFoundError(b.get("path") or "compiled PDF")
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", target])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(target)])
    h.send_json({"ok": True})


@api("POST", "/api/compile")
def a_compile(h):
    b = h.body_json()
    h.send_json(h.d.compile(b.get("main"), b.get("engine"), reason="user"))


@api("GET", "/api/pdf")
def a_pdf(h):
    p = h.d.pdf_path()
    if not p or not os.path.exists(p):
        raise HttpErr(404, "no_pdf", "no PDF yet — compile first")
    with open(p, "rb") as f:
        h.send_bytes(200, f.read(), "application/pdf", {"ETag": '"%s"' % (h.d.pdf_sha or "")})


@api("GET", "/api/log")
def a_log(h):
    h.send_bytes(200, h.d.conn.client.log(h.d.ws.pid).encode("utf-8"), "text/plain; charset=utf-8")


@api("GET", "/api/synctex/view")
def a_sv(h):
    h.send_json(h.d.conn.client.synctex_view(h.d.ws.pid, norm_relpath(h.q("file", "")),
                                             int(h.q("line", "1")), int(h.q("col", "0") or 0)))


@api("GET", "/api/synctex/edit")
def a_se(h):
    h.send_json(h.d.conn.client.synctex_edit(h.d.ws.pid, int(h.q("page", "1")), float(h.q("x", "0")),
                                             float(h.q("y", "0"))))


@api("POST", "/api/editor/context")
def a_ctx(h):
    h.d.session.set_editor(h.body_json())
    h.send_json({"ok": True})


@api("GET", "/api/annotations")
def a_ann(h):
    h.send_json({"annotations": list(h.d.session.annotations)})


@api("POST", "/api/annotations")
def a_ann_add(h):
    b = h.body_json()
    a = h.d.session.add_annotation(norm_relpath(b.get("file", "")), b.get("from") or {}, b.get("to") or {},
                                   b.get("text", ""), b.get("note", ""))
    h.send_json(a)


@api("POST", "/api/annotations/delete")
def a_ann_del(h):
    h.d.session.delete_annotation(h.body_json().get("id", ""))
    h.send_json({"ok": True})


@api("GET", "/api/history")
def a_hist(h):
    h.send_json({"items": h.d.ws.history(h.q("path", ""))})


@api("GET", "/api/history/item")
def a_hist_item(h):
    data = h.d.ws.history_item(h.q("path", ""), h.q("id", ""))
    h.send_json({"content": data.decode("utf-8", errors="replace")})


@api("POST", "/api/history/restore")
def a_hist_restore(h):
    b = h.body_json()
    rel = norm_relpath(b.get("path", ""))
    ws = h.d.ws
    data = ws.history_item(rel, b.get("id", ""))
    cur = ws.text_cache.get(rel)
    if cur is not None and cur != data:
        ws.snapshot(rel, cur, ws.last_source.get(rel, "user"))
    sha = ws.write_bytes(rel, data, source="restore")
    h.send_json({"sha": sha})


@api("GET", "/api/mcp-config")
def a_mcp_cfg(h):
    h.send_json(h.d.mcp_config())


@api("POST", "/api/mcp-config/write")
def a_mcp_write(h):
    h.send_json({"path": h.d.write_mcp_json()})


@api("GET", "/api/events")
def a_events(h):
    d = h.d
    q = d.bus.subscribe()
    h.close_connection = True
    try:
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream; charset=utf-8")
        h.send_header("Cache-Control", "no-store")
        h.send_header("Connection", "close")
        h.send_header("X-Accel-Buffering", "no")
        h.end_headers()
        h.wfile.write(b"retry: 2000\nevent: hello\ndata: {}\n\n")
        h.wfile.flush()
        import queue as _q
        while True:
            try:
                ev, data = q.get(timeout=15)
                h.wfile.write(("event: %s\ndata: %s\n\n" % (ev, json.dumps(data, ensure_ascii=False))).encode("utf-8"))
            except _q.Empty:
                h.wfile.write(b": ping\n\n")
            h.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        d.bus.unsubscribe(q)
