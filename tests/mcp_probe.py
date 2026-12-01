#!/usr/bin/env python3
"""Simulated MCP client: checks that a running `texlite open` daemon exposes a working MCP service.

    python3 tests/mcp_probe.py --port 8765 --token <local token from ~/.texlite/config.json>

It speaks MCP Streamable HTTP the way Claude Code does (POST JSON-RPC, Mcp-Session-Id header), calls every
tool, and cross-checks side effects through the browser API + SSE stream. Exit code 0 = all checks passed.
NOTE: it temporarily switches the editor to AI mode, appends+removes a comment line in the main file,
and creates/resolves one annotation.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

PASS, FAIL = "\033[32m✓\033[0m", "\033[31m✗\033[0m"
if not sys.stdout.isatty():
    PASS, FAIL = "PASS", "FAIL"


class Probe:
    def __init__(self, port: int, token: str, verbose: bool = False):
        self.port = port
        self.base = "http://127.0.0.1:%d" % port
        self.token = token
        self.sid = None
        self.next_id = 1
        self.failures = 0
        self.checks = 0
        self.events = []
        self.verbose = verbose

    # ---- plumbing ----------------------------------------------------------------
    def check(self, name, cond, detail=""):
        self.checks += 1
        if not cond:
            self.failures += 1
        print("%s %s%s" % (PASS if cond else FAIL, name, ("  — " + detail) if detail and (not cond or self.verbose) else ""))
        return cond

    def http(self, method, path, body=None, headers=None, auth=True, raw=None):
        hdrs = {"Accept": "application/json, text/event-stream"}
        if auth:
            hdrs["Authorization"] = "Bearer " + self.token
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        elif raw is not None:
            data = raw
        hdrs.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def rpc(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            msg["id"] = self.next_id
            self.next_id += 1
        hdrs = {"MCP-Protocol-Version": "2025-06-18"}
        if self.sid:
            hdrs["Mcp-Session-Id"] = self.sid
        st, h, body = self.http("POST", "/mcp", msg, hdrs)
        sid = h.get("Mcp-Session-Id") or h.get("mcp-session-id")
        if sid:
            self.sid = sid
        return st, (json.loads(body) if body else None)

    def call(self, name, args=None):
        st, r = self.rpc("tools/call", {"name": name, "arguments": args or {}})
        res = (r or {}).get("result") or {}
        text = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        return res, text

    def sse(self):
        def run():
            req = urllib.request.Request(self.base + "/api/events",
                                         headers={"Authorization": "Bearer " + self.token})
            try:
                with urllib.request.urlopen(req, timeout=600) as r:
                    ev = None
                    for line in r:
                        line = line.decode().rstrip("\n")
                        if line.startswith("event: "):
                            ev = line[7:]
                        elif line.startswith("data: ") and ev:
                            self.events.append((ev, json.loads(line[6:]), time.time()))
                            ev = None
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()
        time.sleep(0.5)

    def wait_event(self, name, pred=lambda d: True, since=0.0, timeout=8.0):
        end = time.time() + timeout
        while time.time() < end:
            for ev, data, ts in list(self.events):
                if ev == name and ts >= since and pred(data):
                    return data
            time.sleep(0.1)
        return None

    # ---- the probe ------------------------------------------------------------------
    def run(self):
        print("TeXLite MCP probe → %s/mcp" % self.base)
        s = socket.socket()
        s.settimeout(1)
        try:
            s.connect(("127.0.0.1", self.port))
            listening = True
        except OSError:
            listening = False
        finally:
            s.close()
        if not self.check("port %d listening on 127.0.0.1" % self.port, listening):
            return self.summary()

        st, _, _ = self.http("POST", "/mcp", {"jsonrpc": "2.0", "id": 0, "method": "ping"}, auth=False)
        self.check("no token → 401", st == 401, "got %s" % st)
        st, _, _ = self.http("POST", "/mcp", {"jsonrpc": "2.0", "id": 0, "method": "ping"},
                             headers={"Origin": "http://evil.example"})
        self.check("foreign Origin → 403", st == 403, "got %s" % st)
        st, _, _ = self.http("GET", "/mcp")
        self.check("GET /mcp → 405 (no server stream)", st == 405, "got %s" % st)

        st, r = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "mcp-probe", "version": "1.0"}})
        res = (r or {}).get("result") or {}
        self.check("initialize → protocolVersion 2025-06-18", res.get("protocolVersion") == "2025-06-18", str(r))
        self.check("initialize → serverInfo texlite + tools capability",
                   (res.get("serverInfo") or {}).get("name") == "texlite" and "tools" in (res.get("capabilities") or {}))
        self.check("initialize → Mcp-Session-Id header", bool(self.sid))
        self.check("initialize → instructions present", len(res.get("instructions") or "") > 50)
        st, r = self.rpc("notifications/initialized", notify=True)
        self.check("notifications/initialized → 202", st == 202, "got %s" % st)
        st, r = self.rpc("ping", {})
        self.check("ping → {}", st == 200 and (r or {}).get("result") == {}, str(r))
        st, r = self.rpc("no/such_method", {})
        self.check("unknown method → -32601", ((r or {}).get("error") or {}).get("code") == -32601, str(r))

        st, r = self.rpc("tools/list", {})
        tools = ((r or {}).get("result") or {}).get("tools") or []
        names = sorted(t["name"] for t in tools)
        expected = sorted(["workspace_info", "compile", "get_diagnostics", "get_log", "get_editor_context",
                           "resolve_annotation", "render_pdf_page", "read_pdf_text", "synctex_forward",
                           "reveal", "notify_user"])
        self.check("tools/list → 11 tools", names == expected, str(names))
        self.check("every tool has description + object inputSchema",
                   all(t.get("description") and (t.get("inputSchema") or {}).get("type") == "object" for t in tools))

        # mode gate
        st, _, b = self.http("GET", "/api/state")
        state = json.loads(b)
        orig_mode = state["config"]["mode"]
        self.http("PUT", "/api/config", {"mode": "classic"})
        res, text = self.call("workspace_info")
        self.check("classic mode → tools/call isError", res.get("isError") is True, text)
        self.http("PUT", "/api/config", {"mode": "ai"})
        self.sse()

        res, text = self.call("workspace_info")
        info = json.loads(text) if not res.get("isError") else {}
        root, main = info.get("root"), info.get("main")
        self.check("workspace_info → root & main", bool(root and main), text[:200])

        t0 = time.time()
        res, text = self.call("compile")
        self.check("compile → status ok", "status: ok" in text, text[:400])
        self.check("compile → SSE compile_done seen", self.wait_event("compile_done", since=t0) is not None)

        res, text = self.call("get_diagnostics", {"include_warnings": True})
        self.check("get_diagnostics → text", not res.get("isError") and bool(text), text[:200])
        res, text = self.call("get_log", {"tail": 20})
        self.check("get_log → log text", not res.get("isError") and len(text) > 0, text[:120])
        res, _ = self.call("render_pdf_page", {"page": 1, "dpi": 60})
        img = [c for c in res.get("content", []) if c.get("type") == "image"]
        png = base64.b64decode(img[0]["data"]) if img else b""
        self.check("render_pdf_page → PNG image", png[:8] == b"\x89PNG\r\n\x1a\n", "%d bytes" % len(png))
        res, text = self.call("read_pdf_text", {"first": 1})
        self.check("read_pdf_text → text", not res.get("isError") and len(text.strip()) > 0, text[:120])
        res, text = self.call("synctex_forward", {"file": main, "line": 5})
        self.check("synctex_forward → page", not res.get("isError") and '"page"' in text, text[:200])

        self.http("POST", "/api/editor/context", {"file": main, "cursor": {"line": 3, "ch": 0},
                                                  "selection": {"from": {"line": 3, "ch": 0}, "to": {"line": 3, "ch": 9},
                                                                "text": "probe-sel"},
                                                  "open_tabs": [main], "dirty": []})
        st, _, b = self.http("POST", "/api/annotations", {"file": main, "from": {"line": 3, "ch": 0},
                                                          "to": {"line": 3, "ch": 9}, "text": "probe-sel",
                                                          "note": "probe: please ignore"})
        ann = json.loads(b) if st == 200 else {}
        res, text = self.call("get_editor_context")
        self.check("get_editor_context → selection + open annotation",
                   "probe-sel" in text and ann.get("id", "?") in text, text[:300])
        t0 = time.time()
        res, text = self.call("resolve_annotation", {"id": ann.get("id", ""), "reply": "done by probe"})
        ev = self.wait_event("annotations", lambda d: any(a["id"] == ann.get("id") and a["status"] == "done"
                                                         for a in d["annotations"]), since=t0)
        self.check("resolve_annotation → SSE annotations (done)", ev is not None, text)
        self.http("POST", "/api/annotations/delete", {"id": ann.get("id", "")})

        t0 = time.time()
        self.call("reveal", {"file": main, "line": 3})
        ev = self.wait_event("reveal", lambda d: d.get("file") == main and d.get("line") == 3, since=t0)
        self.check("reveal → SSE reveal event", ev is not None)
        t0 = time.time()
        self.call("notify_user", {"message": "probe says hi", "mood": "happy"})
        ev = self.wait_event("notify", lambda d: d.get("message") == "probe says hi", since=t0)
        self.check("notify_user → SSE notify event", ev is not None)

        # external edit (as Claude Code would do with its own Edit tool)
        path = os.path.join(root, *main.split("/"))
        with open(path, "rb") as f:
            original = f.read()
        t0 = time.time()
        with open(path, "ab") as f:
            f.write(b"\n% texlite-probe was here\n")
        ev = self.wait_event("file_changed", lambda d: d.get("path") == main, since=t0)
        self.check("external edit → SSE file_changed source=claude", ev is not None and ev.get("source") == "claude",
                   str(ev))
        st, _, b = self.http("GET", "/api/history?path=" + main)
        items = json.loads(b).get("items", []) if st == 200 else []
        self.check("external edit → snapshot history", any(i["source"] == "claude" for i in items), str(items[:3]))
        with open(path, "wb") as f:
            f.write(original)
        time.sleep(1.0)

        self.http("PUT", "/api/config", {"mode": orig_mode})
        st, _, _ = self.http("DELETE", "/mcp", headers={"Mcp-Session-Id": self.sid or ""})
        self.check("DELETE /mcp → 200", st == 200, "got %s" % st)
        return self.summary()

    def summary(self):
        ok = self.failures == 0
        print("\n%s %d/%d checks passed" % (PASS if ok else FAIL, self.checks - self.failures, self.checks))
        return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--token", default=None, help="default: local_token from $TEXLITE_HOME/config.json")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    tok = a.token
    if not tok:
        home = os.environ.get("TEXLITE_HOME") or os.path.expanduser("~/.texlite")
        with open(os.path.join(home, "config.json")) as f:
            tok = json.load(f)["local_token"]
    sys.exit(Probe(a.port, tok, a.verbose).run())


if __name__ == "__main__":
    main()
