"""Unit + in-process integration tests (stdlib unittest; no TeX needed — uses tests/fake_tex).

    python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
FIX = os.path.join(HERE, "fixtures")

from texlite.common import norm_relpath, safe_join, sha256_bytes  # noqa: E402
from texlite.server import logparse  # noqa: E402
from texlite.server.store import Store, StoreError  # noqa: E402


class TestPaths(unittest.TestCase):
    def test_norm(self):
        self.assertEqual(norm_relpath("a/./b//c.tex"), "a/b/c.tex")
        self.assertEqual(norm_relpath("a\\b.tex"), "a/b.tex")
        for bad in ("../x", "a/../../x", "/etc/passwd", "C:/x", "", ".", "a/\x00b"):
            with self.assertRaises(ValueError, msg=bad):
                norm_relpath(bad)

    def test_safe_join_symlink_escape(self):
        d = tempfile.mkdtemp()
        out = tempfile.mkdtemp()
        try:
            os.symlink(out, os.path.join(d, "link"))
            with self.assertRaises(ValueError):
                safe_join(d, "link/secret.txt")
            self.assertTrue(safe_join(d, "ok/new.tex").startswith(d))
        finally:
            shutil.rmtree(d)
            shutil.rmtree(out)


class TestLogParse(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(FIX, "pdflatex_errors.log")) as f:
            self.text = f.read()
        self.diags = logparse.parse_log(self.text, root="/nonexistent/src")

    def find(self, sev, needle):
        return [d for d in self.diags if d["severity"] == sev and needle in d["message"]]

    def test_file_line_errors(self):
        e = self.find("error", "Undefined control sequence")
        self.assertEqual(len(e), 1)
        self.assertEqual((e[0]["file"], e[0]["line"]), ("sections/intro.tex", 7))
        self.assertIn("\\foo", e[0]["message"])
        e = self.find("error", "Environment equtaion undefined")
        self.assertEqual((e[0]["file"], e[0]["line"]), ("sections/method.tex", 12))

    def test_warnings_attributed_to_current_file(self):
        w = self.find("warning", "sec:missing")
        self.assertEqual((w[0]["file"], w[0]["line"]), ("sections/intro.tex", 9))
        w = self.find("warning", "nobody2020")
        self.assertEqual(w[0]["line"], 12)
        self.assertTrue(w[0]["message"].startswith("[natbib]"))
        w = self.find("warning", "Font shape")
        self.assertEqual(w[0]["line"], 30)
        self.assertIn("textbraceleft", w[0]["message"])  # continuation lines joined

    def test_badboxes(self):
        b = [d for d in self.diags if d["severity"] == "badbox"]
        self.assertEqual([(d["file"], d["line"]) for d in b], [("sections/method.tex", 4), ("sections/method.tex", 20)])

    def test_counts_and_pages(self):
        c = logparse.counts(self.diags)
        self.assertEqual(c["error"], 2)
        self.assertEqual(logparse.pages_from_log(self.text), 3)

    def test_unwrap_79(self):
        long = "LaTeX Warning: Reference `a-very-long-label-name-for-testing' on page 1 undefined"
        first, rest = long[:79], long[79:] + " on input line 42."
        d = logparse.parse_log("(./main.tex\n%s\n%s\n)\n" % (first, rest), root=None)
        self.assertEqual(d[0]["line"], 42)
        self.assertEqual(d[0]["file"], "main.tex")

    def test_absolute_paths(self):
        d = logparse.parse_log("/srv/p/src/main.tex:3: Missing $ inserted.\nl.3 x\n", root="/srv/p/src")
        self.assertEqual((d[0]["file"], d[0]["external"]), ("main.tex", False))
        d = logparse.parse_log("/usr/share/texmf/x.sty:3: Boom.\nl.3 x\n", root="/srv/p/src")
        self.assertTrue(d[0]["external"])

    def test_blg(self):
        with open(os.path.join(FIX, "bibtex.blg")) as f:
            d = logparse.parse_blg(f.read())
        errs = [x for x in d if x["severity"] == "error"]
        self.assertEqual((errs[0]["file"], errs[0]["line"]), ("refs.bib", 12))
        self.assertEqual(len([x for x in d if x["severity"] == "warning"]), 2)
        with open(os.path.join(FIX, "biber.blg")) as f:
            d = logparse.parse_blg(f.read())
        self.assertEqual([x["severity"] for x in d], ["warning", "error"])


class TestStore(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.s = Store(self.d)

    def tearDown(self):
        shutil.rmtree(self.d)

    def put(self, data: bytes) -> str:
        sha = sha256_bytes(data)
        self.s.put_blob(sha, data)
        return sha

    def test_blob_verification(self):
        with self.assertRaises(StoreError):
            self.s.put_blob("0" * 64, b"x")

    def test_materialize_mirror_keeps_outputs(self):
        pid = "proj12345"
        a, b = self.put(b"A"), self.put(b"B")
        files = {"main.tex": a, "sec/x.tex": b}
        self.assertEqual(self.s.missing(files), [])
        self.s.materialize(pid, files)
        src = self.s.src_dir(pid)
        with open(os.path.join(src, "main.aux"), "w") as f:
            f.write("aux")  # TeX output
        self.s.materialize(pid, {"main.tex": a})
        self.assertFalse(os.path.exists(os.path.join(src, "sec")))  # removed file + empty dir pruned
        self.assertTrue(os.path.exists(os.path.join(src, "main.aux")))  # output kept

    def test_manifest_validation(self):
        for bad in ({"../x.tex": "0" * 64}, {"a.tex": "nothex"}, ["a"]):
            with self.assertRaises(StoreError):
                self.s.validate_manifest(bad)


# ---------------------------------------------------------------------------------------
def _free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class TestIntegration(unittest.TestCase):
    """Server + daemon in-process with the fake TeX toolchain."""

    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in ("PATH", "TEXLITE_HOME")}
        os.environ["PATH"] = os.path.join(HERE, "fake_tex") + os.pathsep + os.environ["PATH"]
        cls.tmp = tempfile.mkdtemp()
        os.environ["TEXLITE_HOME"] = os.path.join(cls.tmp, "home")
        from http.server import ThreadingHTTPServer
        from texlite.server import app as sapp
        from texlite.client import config as cfgmod
        from texlite.client.daemon import Daemon
        from texlite.client.remote import Connection
        from texlite.client.workspace import Workspace

        cls.sport = _free_port()
        app = sapp.App(os.path.join(cls.tmp, "srv"), "srvtoken", 1, 30, "strict", 2048, quiet=True)
        sapp.Handler.app = app
        cls.srv = ThreadingHTTPServer(("127.0.0.1", cls.sport), sapp.Handler)
        cls.srv.daemon_threads = True
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

        cls.ws_dir = os.path.join(cls.tmp, "demo")
        shutil.copytree(os.path.join(REPO, "examples", "demo"), cls.ws_dir)
        cfg = cfgmod.load()
        conn = Connection("t", {"url": "http://127.0.0.1:%d" % cls.sport, "token": "srvtoken"})
        assert conn.open(), conn.message
        cls.dport = _free_port()
        cls.daemon = Daemon(cfg, conn, Workspace(cls.ws_dir), cls.dport, mode="classic")
        cls.daemon.ws.project["auto_compile"] = False
        cls.dsrv = cls.daemon.serve()
        threading.Thread(target=cls.dsrv.serve_forever, daemon=True).start()
        cls.tok = cfg["local_token"]

    @classmethod
    def tearDownClass(cls):
        cls.daemon.watcher.stop()
        cls.dsrv.shutdown()
        cls.dsrv.server_close()
        cls.srv.shutdown()
        cls.srv.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        for k, v in cls._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def req(self, method, path, body=None, raw=None, headers=None, auth=True):
        hdrs = dict(headers or {})
        if auth:
            hdrs["Authorization"] = "Bearer " + self.tok
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        elif raw is not None:
            data = raw
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (self.dport, path), data=data, method=method,
                                   headers=hdrs)
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                b = resp.read()
                return resp.status, (json.loads(b) if resp.headers.get("Content-Type", "").startswith("application/json") else b)
        except urllib.error.HTTPError as e:
            b = e.read()
            try:
                return e.code, json.loads(b)
            except ValueError:
                return e.code, b

    def test_01_compile_ok_and_pdf(self):
        st, res = self.req("POST", "/api/compile", {})
        self.assertEqual(st, 200)
        self.assertEqual(res["status"], "ok", res)
        self.assertEqual(res["pages"], 1)
        st, pdf = self.req("GET", "/api/pdf")
        self.assertEqual(pdf[:5], b"%PDF-")

    def test_02_error_diagnostics(self):
        st, f = self.req("GET", "/api/fs/file?path=sections/intro.tex")
        st, _ = self.req("PUT", "/api/fs/file?path=main.tex", {"content": "\\documentclass{article}\n\\begin{document}\n\\undefinedcs\n\\end{document}\n", "base_sha": None})
        st, res = self.req("POST", "/api/compile", {})
        self.assertEqual(res["status"], "error")
        errs = [d for d in res["diagnostics"] if d["severity"] == "error"]
        self.assertEqual((errs[0]["file"], errs[0]["line"]), ("main.tex", 3))
        self.assertFalse(any("Emergency stop" in d["message"] for d in errs))

    def test_03_conflict_and_upload(self):
        st, f = self.req("GET", "/api/fs/file?path=refs.bib")
        base = f["sha"]
        with open(os.path.join(self.ws_dir, "refs.bib"), "a") as fh:
            fh.write("\n% external edit\n")
        st, res = self.req("PUT", "/api/fs/file?path=refs.bib", {"content": "mine", "base_sha": base})
        self.assertEqual(st, 409)
        self.assertIn("external edit", res["content"])
        png = b"\x89PNG\r\n\x1a\nfake"
        st, res = self.req("PUT", "/api/fs/upload?path=figs/a.png", raw=png)
        self.assertEqual(st, 200)
        st, f = self.req("GET", "/api/fs/file?path=figs/a.png")
        self.assertTrue(f["binary"])

    def test_04_path_traversal_rejected(self):
        for p in ("../x.tex", "/etc/passwd", "a/../../x"):
            st, _ = self.req("GET", "/api/fs/file?path=" + p)
            self.assertEqual(st, 400, p)
        st, _ = self.req("POST", "/api/workspace/open", {"path": "/etc"})
        self.assertEqual(st, 400)

    def test_05_auth_and_origin(self):
        st, _ = self.req("GET", "/api/state", auth=False)
        self.assertEqual(st, 401)
        st, _ = self.req("GET", "/api/state", headers={"Origin": "http://evil.example"})
        self.assertEqual(st, 403)
        st, _ = self.req("GET", "/api/state", headers={"Host": "evil.example:80"})
        self.assertEqual(st, 403)

    def test_06_history_restore(self):
        p = os.path.join(self.ws_dir, "sections", "method.tex")
        with open(p, "rb") as f:
            orig = f.read()
        self.daemon.ws.text_cache["sections/method.tex"] = orig
        with open(p, "ab") as f:
            f.write(b"\n% changed outside\n")
        time.sleep(1.5)  # watcher interval
        st, h = self.req("GET", "/api/history?path=sections/method.tex")
        self.assertGreaterEqual(len(h["items"]), 2, h)
        oldest = h["items"][-1]
        st, r = self.req("POST", "/api/history/restore", {"path": "sections/method.tex", "id": oldest["id"]})
        self.assertEqual(st, 200)
        with open(p, "rb") as f:
            self.assertEqual(f.read(), orig)

    def test_07_server_timeout_kills(self):
        from texlite.server.compiler import Compiler
        st = Store(os.path.join(self.tmp, "srv2"))
        files = {"main.tex": sha256_bytes(b"\\loopforever\n")}
        st.put_blob(files["main.tex"], b"\\loopforever\n")
        st.materialize("loop12345", files)
        c = Compiler(st, timeout=5)
        t0 = time.time()
        res = c.compile("loop12345", "main.tex", "pdflatex", timeout=5)
        self.assertEqual(res["status"], "timeout")
        self.assertLess(time.time() - t0, 15)



class TestSshTunnel(unittest.TestCase):
    def test_tunnel_forward_and_auth_failure(self):
        from http.server import ThreadingHTTPServer
        from texlite.server import app as sapp
        from texlite.client.remote import Connection
        tmp = tempfile.mkdtemp()
        os.environ["TEXLITE_SSH"] = os.path.join(HERE, "fake_ssh")
        try:
            port = _free_port()
            app = sapp.App(os.path.join(tmp, "srv"), "tok", 1, 30, "strict", 0, quiet=True)
            sapp.Handler.app = app
            srv = ThreadingHTTPServer(("127.0.0.1", port), sapp.Handler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            conn = Connection("t", {"ssh": "me@host", "remote_port": port, "token": "tok"})
            self.assertTrue(conn.open(), conn.message)
            self.assertNotEqual(conn.tunnel.local_port, port)
            self.assertEqual(conn.client.health()["service"], "texlite-server")
            conn.close()
            bad = Connection("t", {"ssh": "deny@host", "remote_port": port, "token": "tok"})
            self.assertFalse(bad.open())
            self.assertIn("ssh-copy-id", bad.message)
            bad.close()
            srv.shutdown()
            srv.server_close()
        finally:
            os.environ.pop("TEXLITE_SSH", None)
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
