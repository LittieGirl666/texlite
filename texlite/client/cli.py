"""texlite — local client CLI.

  texlite remote add NAME --ssh user@host --token TOKEN     (or --url http://127.0.0.1:7700)
  texlite remote status [NAME]
  texlite open [DIR] [--remote NAME] [--port 8765] [--mode classic|ai]
  texlite compile [DIR] [--remote NAME]
  texlite mcp-config [DIR] [--port 8765] [--write]
"""
from __future__ import annotations

import argparse
import errno
import os
import sys
import webbrowser

from texlite import __version__
from texlite.client import config as cfgmod
from texlite.client.remote import Connection, RemoteError
from texlite.client.workspace import Workspace
from texlite.common import DEFAULT_DAEMON_PORT, DEFAULT_SERVER_PORT, ENGINES, atomic_write

C = {"r": "\033[31m", "g": "\033[32m", "y": "\033[33m", "m": "\033[35m", "d": "\033[2m", "0": "\033[0m"}
if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
    C = {k: "" for k in C}


def die(msg: str, code: int = 1):
    print("%serror:%s %s" % (C["r"], C["0"], msg), file=sys.stderr)
    sys.exit(code)


def _remote(cfg, name):
    rname, rcfg = cfgmod.get_remote(cfg, name)
    if not rcfg:
        if name:
            die("unknown remote %r (see: texlite remote list)" % name)
        die("no remote configured. Add one first:\n"
            "  texlite remote add myhost --ssh user@host --token <token from /etc/texlite/token>\n"
            "  texlite remote add local --url http://127.0.0.1:%d --token <token>" % DEFAULT_SERVER_PORT)
    return rname, rcfg


# ---- remote ---------------------------------------------------------------------
def cmd_remote(a):
    cfg = cfgmod.load()
    if a.action == "add":
        if not (a.ssh or a.url):
            die("give --ssh user@host or --url http://host:port")
        entry = {"token": a.token}
        if a.ssh:
            entry["ssh"] = a.ssh
            entry["remote_port"] = a.remote_port
            if a.ssh_port:
                entry["ssh_port"] = a.ssh_port
        else:
            entry["url"] = a.url.rstrip("/")
        cfg["remotes"][a.name] = entry
        if a.default or not cfg.get("default_remote"):
            cfg["default_remote"] = a.name
        cfgmod.save(cfg)
        print("saved remote %r%s" % (a.name, " (default)" if cfg["default_remote"] == a.name else ""))
        return _status(cfg, a.name)
    if a.action == "list":
        for n, r in cfg["remotes"].items():
            star = "*" if n == cfg.get("default_remote") else " "
            where = ("ssh %s → 127.0.0.1:%s" % (r["ssh"], r.get("remote_port", DEFAULT_SERVER_PORT))) if r.get("ssh") else r.get("url")
            print("%s %-12s %s" % (star, n, where))
        if not cfg["remotes"]:
            print("(none)")
        return 0
    if a.action == "rm":
        cfg["remotes"].pop(a.name, None)
        if cfg.get("default_remote") == a.name:
            cfg["default_remote"] = next(iter(cfg["remotes"]), None)
        cfgmod.save(cfg)
        print("removed %r" % a.name)
        return 0
    if a.action == "default":
        _remote(cfg, a.name)
        cfg["default_remote"] = a.name
        cfgmod.save(cfg)
        print("default remote: %s" % a.name)
        return 0
    if a.action == "status":
        return _status(cfg, a.name)
    return 0


def _status(cfg, name):
    rname, rcfg = _remote(cfg, name)
    conn = Connection(rname, rcfg)
    try:
        ok = conn.open()
        via = ("ssh tunnel %s → %s" % (rcfg["ssh"], conn.client.base)) if conn.tunnel else conn.client.base
        if not ok:
            print("%s✗%s %s (%s): %s" % (C["r"], C["0"], rname, via, conn.message))
            return 1
        h = conn.client.health()
        print("%s✓%s %s (%s)" % (C["g"], C["0"], rname, via))
        print("  server %s · engines: %s · sandbox: %s · timeout: %ss"
              % (h.get("version"), ", ".join(h.get("engines", [])) or "NONE", h.get("sandbox"), h.get("timeout")))
        missing = [k for k, v in h.get("tools", {}).items() if not v]
        if missing:
            print("  %smissing on server:%s %s" % (C["y"], C["0"], ", ".join(missing)))
        return 0
    finally:
        conn.close()


# ---- compile (headless) ------------------------------------------------------------
def cmd_compile(a):
    cfg = cfgmod.load()
    rname, rcfg = _remote(cfg, a.remote)
    ws = Workspace(a.dir or os.getcwd())
    if a.main:
        ws.project["main"] = a.main
    if a.engine:
        ws.project["engine"] = a.engine
    ws.save_project()
    conn = Connection(rname, rcfg)
    try:
        if not conn.open():
            die("remote %s unreachable: %s" % (rname, conn.message))
        files = ws.manifest()
        main, engine = ws.project["main"], ws.project["engine"]
        if main not in files:
            die("main file not found: %s" % main)
        print("%s▶ compiling %s with %s on %s (%d files)%s" % (C["m"], main, engine, rname, len(files), C["0"]))
        try:
            res = conn.client.sync_and_compile(ws.pid, files, ws.read_blob, main, engine)
        except RemoteError as e:
            die(e.message)
        out_pdf = None
        if res.get("pdf_sha"):
            data = conn.client.pdf(ws.pid)
            out_pdf = os.path.join(ws.meta, "out", os.path.splitext(os.path.basename(main))[0] + ".pdf")
            atomic_write(out_pdf, data)
        for x in res.get("diagnostics", []):
            if x["severity"] == "badbox" and not a.badboxes:
                continue
            col = C["r"] if x["severity"] == "error" else C["y"]
            loc = "%s:%s" % (x.get("file") or "?", x.get("line") or "?")
            print("%s%-7s%s %s  %s" % (col, x["severity"], C["0"], loc, x["message"]))
        c = res.get("counts", {})
        mark = C["g"] + "✓" if res["status"] == "ok" else C["r"] + "✗"
        print("%s %s%s  %.2fs  pages=%s  errors=%d warnings=%d badboxes=%d%s"
              % (mark, res["status"], C["0"], res.get("duration", 0), res.get("pages"), c.get("error", 0),
                 c.get("warning", 0), c.get("badbox", 0), " (cached)" if res.get("cached") else ""))
        if out_pdf:
            print("  PDF: %s" % out_pdf)
        return 0 if res["status"] == "ok" else 1
    finally:
        conn.close()


# ---- open (daemon + browser UI) -----------------------------------------------------------
def cmd_open(a):
    from texlite.client.daemon import Daemon
    cfg = cfgmod.load()
    rname, rcfg = _remote(cfg, a.remote)
    ws = Workspace(a.dir or os.getcwd())
    conn = Connection(rname, rcfg)
    print("%s✿ TeXLite %s%s  workspace: %s" % (C["m"], __version__, C["0"], ws.root))
    ok = conn.open()
    print("  remote %s: %s%s%s" % (rname, C["g"] if ok else C["r"], conn.message or ("ok" if ok else "unreachable"), C["0"]))
    d = Daemon(cfg, conn, ws, a.port, mode=a.mode, verbose=a.verbose)
    d.remote_ok = ok
    try:
        srv = d.serve()
    except OSError as e:
        conn.close()
        if e.errno == errno.EADDRINUSE:
            die("port %d is busy (another texlite open?). Use --port." % a.port)
        raise
    url = "http://127.0.0.1:%d/?t=%s" % (a.port, cfg["local_token"])
    print("  editor : %s" % url)
    print("  mcp    : http://127.0.0.1:%d/mcp  (mode: %s; `texlite mcp-config` for Claude Code)" % (a.port, d.mode))
    print("%s  Ctrl+C to stop%s" % (C["d"], C["0"]))
    if not a.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye ✿")
    finally:
        srv.server_close()
        if d.watcher:
            d.watcher.stop()
        conn.close()
    return 0


# ---- mcp-config ----------------------------------------------------------------------------
def cmd_mcp_config(a):
    import json
    cfg = cfgmod.load()
    url = "http://127.0.0.1:%d/mcp" % a.port
    entry = {"type": "http", "url": url, "headers": {"Authorization": "Bearer " + cfg["local_token"]}}
    if a.write:
        root = os.path.realpath(a.dir or os.getcwd())
        p = os.path.join(root, ".mcp.json")
        from texlite.common import read_json, write_json
        cur = read_json(p, {}) or {}
        cur.setdefault("mcpServers", {})["texlite"] = entry
        write_json(p, cur)
        print("wrote %s — run `claude` in %s and approve the 'texlite' server" % (p, root))
    else:
        print(json.dumps({"mcpServers": {"texlite": entry}}, indent=2))
        print("\n# or register it for your user:")
        print('claude mcp add --transport http texlite %s --header "Authorization: Bearer %s"'
              % (url, cfg["local_token"]))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="texlite", description="TeXLite local client")
    ap.add_argument("--version", action="version", version="texlite " + __version__)
    sub = ap.add_subparsers(dest="cmd")

    r = sub.add_parser("remote", help="manage remote compile servers")
    rs = r.add_subparsers(dest="action")
    ra = rs.add_parser("add")
    ra.add_argument("name")
    ra.add_argument("--ssh", help="user@host (key-based login); server must listen on 127.0.0.1")
    ra.add_argument("--ssh-port", type=int)
    ra.add_argument("--url", help="direct URL, e.g. http://127.0.0.1:7700 (local testing)")
    ra.add_argument("--token", required=True)
    ra.add_argument("--remote-port", type=int, default=DEFAULT_SERVER_PORT)
    ra.add_argument("--default", action="store_true")
    rs.add_parser("list")
    for act in ("rm", "default"):
        x = rs.add_parser(act)
        x.add_argument("name")
    st = rs.add_parser("status")
    st.add_argument("name", nargs="?")

    o = sub.add_parser("open", help="start the editor for a workspace directory")
    o.add_argument("dir", nargs="?")
    o.add_argument("--remote")
    o.add_argument("--port", type=int, default=DEFAULT_DAEMON_PORT)
    o.add_argument("--mode", choices=("classic", "ai"))
    o.add_argument("--no-browser", action="store_true")
    o.add_argument("--verbose", action="store_true")

    c = sub.add_parser("compile", help="one-shot headless compile")
    c.add_argument("dir", nargs="?")
    c.add_argument("--remote")
    c.add_argument("--main")
    c.add_argument("--engine", choices=ENGINES)
    c.add_argument("--badboxes", action="store_true", help="also print over/underfull boxes")

    m = sub.add_parser("mcp-config", help="print or write the Claude Code MCP config")
    m.add_argument("dir", nargs="?")
    m.add_argument("--port", type=int, default=DEFAULT_DAEMON_PORT)
    m.add_argument("--write", action="store_true", help="write <dir>/.mcp.json")

    a = ap.parse_args(argv)
    if a.cmd == "remote" and a.action:
        sys.exit(cmd_remote(a))
    if a.cmd == "open":
        sys.exit(cmd_open(a))
    if a.cmd == "compile":
        sys.exit(cmd_compile(a))
    if a.cmd == "mcp-config":
        sys.exit(cmd_mcp_config(a))
    ap.print_help()


if __name__ == "__main__":
    main()
