"""Minimal MCP server (Streamable HTTP transport, JSON responses only) exposing TeXLite tools.

Spec subset implemented: initialize / notifications/* / ping / tools/list / tools/call,
GET -> 405 (no server-initiated stream), DELETE -> end session. Batches are accepted.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
from typing import Dict, List, Optional, Tuple

from texlite import __version__
from texlite.client.remote import RemoteError
from texlite.common import ENGINES, norm_relpath

SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
LATEST = SUPPORTED_VERSIONS[0]

INSTRUCTIONS = """TeXLite links this Claude Code session to a LaTeX editor open in the user's browser.
- The workspace root is reported by workspace_info. Edit .tex/.bib files there directly with your own
  Read/Edit/Write tools; the browser editor reloads them live and keeps snapshots the user can restore.
- After editing, call compile, then get_diagnostics to check errors/warnings (line numbers are 1-based).
- When the user says "this", "here", "the selected text", "这里", "这段" or "选中的", call get_editor_context
  first: it returns the file/cursor/selection in the browser and any open annotations (notes the user left
  for you). Close each handled annotation with resolve_annotation.
- For layout problems (figures, overfull lines, tables) look at the page with render_pdf_page, or use
  read_pdf_text for cheap text checks; synctex_forward maps a source line to a PDF page.
- Use reveal to point the user at a location, and notify_user for a short status message.
Compilation runs on a remote TeX Live server; local files are the source of truth."""


def _schema(props: Dict, required: Optional[List[str]] = None) -> Dict:
    s = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        s["required"] = required
    return s


TOOLS = [
    {"name": "workspace_info",
     "description": "Workspace root, main file, engine, mode, tracked files and the last compile summary.",
     "inputSchema": _schema({})},
    {"name": "compile",
     "description": "Sync the workspace to the remote server and compile it with latexmk. Optional main/engine are saved as the new defaults. Returns status, pages and an error/warning summary.",
     "inputSchema": _schema({"main": {"type": "string", "description": "main .tex file (workspace-relative)"},
                             "engine": {"type": "string", "enum": list(ENGINES)}})},
    {"name": "get_diagnostics",
     "description": "Structured errors/warnings/bad boxes from the last compile, each with ±3 lines of source context.",
     "inputSchema": _schema({"include_warnings": {"type": "boolean", "default": True},
                             "include_badboxes": {"type": "boolean", "default": False},
                             "max": {"type": "integer", "default": 30, "minimum": 1, "maximum": 200}})},
    {"name": "get_log",
     "description": "Raw TeX log of the last compile: the last `tail` lines, or only lines matching the regex `grep` (with 2 lines of context).",
     "inputSchema": _schema({"tail": {"type": "integer", "default": 120, "minimum": 1, "maximum": 2000},
                             "grep": {"type": "string"}})},
    {"name": "get_editor_context",
     "description": "What the user is looking at in the browser editor: active file, cursor, selected text with its line range, open tabs, unsaved files, and open annotations (instructions the user left for Claude).",
     "inputSchema": _schema({})},
    {"name": "resolve_annotation",
     "description": "Mark an annotation as handled and optionally leave a short reply shown to the user.",
     "inputSchema": _schema({"id": {"type": "string"}, "reply": {"type": "string"}}, ["id"])},
    {"name": "render_pdf_page",
     "description": "Render one page of the compiled PDF as a PNG image. Give `page`, or `file`+`line` to render the page that line appears on.",
     "inputSchema": _schema({"page": {"type": "integer", "minimum": 1}, "file": {"type": "string"},
                             "line": {"type": "integer", "minimum": 1},
                             "dpi": {"type": "integer", "default": 110, "minimum": 36, "maximum": 200}})},
    {"name": "read_pdf_text",
     "description": "Extract the text of PDF pages first..last (max 30 pages) — cheaper than images.",
     "inputSchema": _schema({"first": {"type": "integer", "minimum": 1, "default": 1},
                             "last": {"type": "integer", "minimum": 1}})},
    {"name": "synctex_forward",
     "description": "Map a source location to the PDF: returns page and box (PDF points, top-left origin).",
     "inputSchema": _schema({"file": {"type": "string"}, "line": {"type": "integer", "minimum": 1}},
                            ["file", "line"])},
    {"name": "reveal",
     "description": "Make the user's browser jump to file:line (and the matching PDF spot) with a highlight.",
     "inputSchema": _schema({"file": {"type": "string"}, "line": {"type": "integer", "minimum": 1},
                             "pdf": {"type": "boolean", "default": True}}, ["file", "line"])},
    {"name": "notify_user",
     "description": "Show a short message to the user in the editor's mascot speech bubble.",
     "inputSchema": _schema({"message": {"type": "string", "maxLength": 300},
                             "mood": {"type": "string", "enum": ["happy", "info", "warn", "error"],
                                      "default": "info"}}, ["message"])},
]
TOOL_NAMES = {t["name"] for t in TOOLS}


class ToolError(Exception):
    pass


def _text(s: str) -> Dict:
    return {"type": "text", "text": s}


class McpServer:
    def __init__(self, daemon):
        self.d = daemon

    # ---- HTTP transport ------------------------------------------------------------
    def handle_http(self, h, method: str):
        if method == "GET":
            return h.send_bytes(405, b"", "text/plain", {"Allow": "POST, DELETE"})
        sid = h.headers.get("Mcp-Session-Id")
        if method == "DELETE":
            if sid:
                self.d.session.end_session(sid)
            return h.send_bytes(200, b"", "text/plain")
        if method != "POST":
            return h.send_bytes(405, b"", "text/plain", {"Allow": "POST, DELETE"})
        raw = h.body_bytes(8 * 1024 * 1024)
        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            return h.send_json({"jsonrpc": "2.0", "id": None,
                                "error": {"code": -32700, "message": "parse error"}}, 400)
        headers = {}
        if isinstance(msg, list):
            replies = []
            for m in msg:
                r, new_sid = self.dispatch(m, sid)
                if new_sid:
                    headers["Mcp-Session-Id"] = sid = new_sid
                if r is not None:
                    replies.append(r)
            if not replies:
                return h.send_bytes(202, b"", "text/plain", headers)
            return h.send_json(replies, 200, headers)
        reply, new_sid = self.dispatch(msg, sid)
        if new_sid:
            headers["Mcp-Session-Id"] = new_sid
        if reply is None:
            return h.send_bytes(202, b"", "text/plain", headers)
        return h.send_json(reply, 200, headers)

    # ---- JSON-RPC ----------------------------------------------------------------
    def dispatch(self, msg, sid: Optional[str]) -> Tuple[Optional[Dict], Optional[str]]:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}, None
        method = msg.get("method")
        mid = msg.get("id")
        params = msg.get("params") or {}
        if method is None:  # a response from the client; we never send requests
            return None, None
        if mid is None:  # notification
            if sid:
                self.d.session.touch_session(sid)
            return None, None
        new_sid = None
        try:
            if method == "initialize":
                req_v = params.get("protocolVersion")
                ver = req_v if req_v in SUPPORTED_VERSIONS else LATEST
                new_sid = self.d.session.touch_session(None, client=params.get("clientInfo") or {})
                result = {"protocolVersion": ver,
                          "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": {"name": "texlite", "title": "TeXLite", "version": __version__},
                          "instructions": INSTRUCTIONS}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                self.d.session.touch_session(sid)
                result = {"tools": TOOLS}
            elif method == "tools/call":
                self.d.session.touch_session(sid, tool=params.get("name"))
                result = self.call_tool(params.get("name"), params.get("arguments") or {})
            elif method in ("resources/list", "prompts/list"):
                result = {"resources": []} if method.startswith("resources") else {"prompts": []}
            else:
                return {"jsonrpc": "2.0", "id": mid,
                        "error": {"code": -32601, "message": "method not found: %s" % method}}, None
        except Exception as e:  # pragma: no cover
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": repr(e)}}, None
        return {"jsonrpc": "2.0", "id": mid, "result": result}, new_sid

    def call_tool(self, name: str, args: Dict) -> Dict:
        if name not in TOOL_NAMES:
            return {"content": [_text("unknown tool: %s" % name)], "isError": True}
        t0 = time.time()
        summary = ", ".join("%s=%s" % (k, (str(v)[:40])) for k, v in args.items())
        if self.d.mode != "ai":
            self.d.session.log_activity(name, summary, False, 0)
            self.d.bus.publish("notify", {"message": "Claude 想调用 %s，请切换到 AI 模式" % name,
                                          "mood": "warn", "from": "system"})
            return {"content": [_text("TeXLite is in classic mode. Ask the user to switch the editor to AI mode "
                                      "(top bar toggle), then retry.")], "isError": True}
        ok = True
        try:
            content = getattr(self, "t_" + name)(**args)
        except ToolError as e:
            ok = False
            content = [_text(str(e))]
        except RemoteError as e:
            ok = False
            content = [_text("remote error: %s" % e.message)]
        except TypeError as e:
            ok = False
            content = [_text("bad arguments: %s" % e)]
        except (ValueError, FileNotFoundError, OSError, KeyError) as e:
            ok = False
            content = [_text("error: %s" % e)]
        self.d.session.log_activity(name, summary, ok, int((time.time() - t0) * 1000))
        out = {"content": content}
        if not ok:
            out["isError"] = True
        return out

    # ---- tools -------------------------------------------------------------------
    def t_workspace_info(self):
        d, ws = self.d, self.d.ws
        files = sorted(ws.walk())
        lc = d.last_compile or {}
        info = {
            "root": ws.root,
            "main": ws.project.get("main"),
            "engine": ws.project.get("engine"),
            "mode": d.mode,
            "auto_compile": bool(ws.project.get("auto_compile")),
            "remote": {"name": d.conn.name, "ok": d.remote_ok, "message": d.remote_msg},
            "files": files[:500],
            "file_count": len(files),
            "pdf": d.pdf_path() if d.pdf_sha else None,
            "last_compile": {k: lc.get(k) for k in ("status", "take", "pages", "counts", "duration")} if lc else None,
        }
        return [_text(json.dumps(info, ensure_ascii=False, indent=1))]

    def t_compile(self, main: Optional[str] = None, engine: Optional[str] = None):
        if main:
            main = norm_relpath(main)
        res = self.d.compile(main, engine, reason="mcp")
        c = res.get("counts") or {}
        lines = ["status: %s (take %s, %.2fs)" % (res.get("status"), res.get("take"), res.get("duration") or 0),
                 "main: %s  engine: %s  pages: %s" % (res.get("main"), res.get("engine"), res.get("pages")),
                 "errors: %d  warnings: %d  badboxes: %d" % (c.get("error", 0), c.get("warning", 0), c.get("badbox", 0))]
        if res.get("message"):
            lines.append("message: %s" % res["message"])
        if res.get("stale"):
            lines.append("note: PDF is stale (from an earlier successful run)")
        errs = [x for x in res.get("diagnostics", []) if x["severity"] == "error"][:10]
        for e in errs:
            lines.append("  ERROR %s:%s  %s" % (e.get("file") or "?", e.get("line") or "?", e["message"]))
        if errs or c.get("warning"):
            lines.append("Use get_diagnostics for details with source context.")
        return [_text("\n".join(lines))]

    def t_get_diagnostics(self, include_warnings: bool = True, include_badboxes: bool = False, max: int = 30):
        res = self.d.last_compile
        if not res:
            raise ToolError("no compile yet — call compile first")
        sev = {"error"} | ({"warning"} if include_warnings else set()) | ({"badbox"} if include_badboxes else set())
        diags = [x for x in res.get("diagnostics", []) if x["severity"] in sev][:max]
        if not diags:
            return [_text("No %s in the last compile (status %s)." % ("/".join(sorted(sev)), res.get("status")))]
        out = []
        for x in diags:
            head = "[%s] %s:%s  %s" % (x["severity"].upper(), x.get("file") or "?", x.get("line") or "?", x["message"])
            ctx = self._context(x.get("file"), x.get("line")) if not x.get("external") else ""
            out.append(head + ("\n" + ctx if ctx else ""))
        return [_text("\n\n".join(out))]

    def _context(self, rel: Optional[str], line: Optional[int], radius: int = 3) -> str:
        if not rel or not line:
            return ""
        try:
            data = self.d.ws.read_raw(norm_relpath(rel))
        except (OSError, ValueError):
            return ""
        lines = data.decode("utf-8", errors="replace").splitlines()
        lo, hi = max(1, line - radius), min(len(lines), line + radius)
        return "\n".join("%s%5d| %s" % (">" if i == line else " ", i, lines[i - 1]) for i in range(lo, hi + 1))

    def t_get_log(self, tail: int = 120, grep: Optional[str] = None):
        log = self.d.conn.client.log(self.d.ws.pid)
        lines = log.splitlines()
        if grep:
            rx = re.compile(grep, re.I)
            keep = set()
            for i, l in enumerate(lines):
                if rx.search(l):
                    keep.update(range(max(0, i - 2), min(len(lines), i + 3)))
            sel = [lines[i] for i in sorted(keep)][:400]
            return [_text("\n".join(sel) or "(no lines match %r)" % grep)]
        return [_text("\n".join(lines[-max(1, min(tail, 2000)):]))]

    def t_get_editor_context(self):
        s = self.d.session
        ctx = dict(s.editor or {})
        ctx["age_seconds"] = round(time.time() - s.editor_ts, 1) if s.editor_ts else None
        ctx["open_annotations"] = [a for a in s.annotations if a["status"] == "open"]
        if not s.editor_ts:
            ctx["note"] = "the browser has not reported an editor state yet (is the editor open?)"
        return [_text(json.dumps(ctx, ensure_ascii=False, indent=1))]

    def t_resolve_annotation(self, id: str, reply: Optional[str] = None):
        a = self.d.session.resolve_annotation(id, reply)
        if not a:
            raise ToolError("no annotation with id %s" % id)
        return [_text("annotation %s marked done" % id)]

    def t_render_pdf_page(self, page: Optional[int] = None, file: Optional[str] = None,
                          line: Optional[int] = None, dpi: int = 110):
        d = self.d
        if not d.pdf_sha:
            raise ToolError("no PDF yet — call compile first")
        if page is None:
            if not (file and line):
                raise ToolError("give page, or file and line")
            loc = d.conn.client.synctex_view(d.ws.pid, norm_relpath(file), int(line), 0)
            page = loc["page"]
        png = d.conn.client.render(d.ws.pid, int(page), int(dpi))
        pages = (d.last_compile or {}).get("pages")
        return [{"type": "image", "data": base64.b64encode(png).decode("ascii"), "mimeType": "image/png"},
                _text("page %s of %s (dpi %s)" % (page, pages or "?", dpi))]

    def t_read_pdf_text(self, first: int = 1, last: Optional[int] = None):
        if not self.d.pdf_sha:
            raise ToolError("no PDF yet — call compile first")
        last = last or first
        return [_text(self.d.conn.client.text(self.d.ws.pid, int(first), int(last)))]

    def t_synctex_forward(self, file: str, line: int):
        loc = self.d.conn.client.synctex_view(self.d.ws.pid, norm_relpath(file), int(line), 0)
        return [_text(json.dumps(loc))]

    def t_reveal(self, file: str, line: int, pdf: bool = True):
        rel = norm_relpath(file)
        if not os.path.isfile(self.d.ws.abspath(rel)):
            raise ToolError("file not found: %s" % rel)
        loc = None
        if pdf and self.d.pdf_sha:
            try:
                loc = self.d.conn.client.synctex_view(self.d.ws.pid, rel, int(line), 0)
            except RemoteError:
                loc = None
        self.d.bus.publish("reveal", {"file": rel, "line": int(line), "pdf": loc})
        return [_text("revealed %s:%d%s" % (rel, line, " (PDF page %s)" % loc["page"] if loc else ""))]

    def t_notify_user(self, message: str, mood: str = "info"):
        if mood not in ("happy", "info", "warn", "error"):
            mood = "info"
        self.d.bus.publish("notify", {"message": message[:300], "mood": mood, "from": "claude"})
        return [_text("shown to user")]
