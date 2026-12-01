"""Sandbox checks against a REAL TeX installation (skipped when latexmk is not available).

    python3 -m unittest tests.test_security_tex -v
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from texlite.common import sha256_bytes  # noqa: E402
from texlite.server.compiler import Compiler, which  # noqa: E402
from texlite.server.store import Store  # noqa: E402

FAKE = os.path.join(HERE, "fake_tex")
REAL = bool(which("latexmk")) and not which("latexmk").startswith(FAKE)

DOC = "\\documentclass{article}\n\\usepackage{graphicx}\n\\begin{document}\n%s\n\\end{document}\n"


@unittest.skipUnless(REAL, "real latexmk not installed")
class TestTexSandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.tmp, "data"))
        self.comp = Compiler(self.store, timeout=90, sandbox="strict")
        self.tag = "TOPSECRET%d" % os.getpid()
        self.secret = os.path.join(self.tmp, "secret.txt")
        with open(self.secret, "w") as f:
            f.write(self.tag + "\n")
        self.marker = os.path.join(self.tmp, "pwned")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_doc(self, files, engine="pdflatex", timeout=None, pid="sec12345"):
        manifest = {}
        for rel, content in files.items():
            data = content if isinstance(content, bytes) else content.encode()
            sha = sha256_bytes(data)
            self.store.put_blob(sha, data)
            manifest[rel] = sha
        self.store.materialize(pid, manifest)
        return self.comp.compile(pid, "main.tex", engine, timeout=timeout)

    def assert_blocked(self, res, pid="sec12345"):
        self.assertEqual(res["status"], "error")
        self.assertTrue(res.get("blocked"), res["diagnostics"])
        self.assertIsNone(res["pdf_sha"])
        self.assertNotIn(self.tag, json.dumps(res))
        self.assertIsNone(self.comp.output_path(pid, "pdf"))
        self.assertIsNone(self.comp.output_path(pid, "log"))
        src = self.store.src_dir(pid)
        for dp, _, fns in os.walk(src):
            for fn in fns:
                with open(os.path.join(dp, fn), "rb") as f:
                    self.assertNotIn(self.tag.encode(), f.read(), fn)

    # ---- exfiltration attempts ---------------------------------------------------------
    def test_input_absolute_blocked(self):
        self.assert_blocked(self.run_doc({"main.tex": DOC % ("\\input{%s}" % self.secret)}))

    def test_includegraphics_absolute_blocked(self):
        png = os.path.join(self.tmp, "outside.png")
        shutil.copy(os.path.join(REPO, "texlite", "client", "web", "img", "petal.svg"), png + ".svg")
        # a real PNG outside the project
        import zlib, struct
        raw = b"\x00\xff\x00\x00"
        def chunk(t, d):
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
        data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + \
            chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
        with open(png, "wb") as f:
            f.write(data)
        res = self.run_doc({"main.tex": DOC % ("\\includegraphics{%s}" % png)})
        self.assertTrue(res.get("blocked"), res["diagnostics"])

    def test_pdffiledump_blocked(self):
        res = self.run_doc({"main.tex": DOC % ("\\pdffiledump length 20{%s}" % self.secret)})
        self.assert_blocked(res)

    def test_lua_io_open_blocked(self):
        body = "\\directlua{local f=io.open('%s'); if f then tex.print(f:read('*l')) end}" % self.secret
        self.assert_blocked(self.run_doc({"main.tex": DOC % body}, engine="lualatex"))

    def test_bibdata_absolute_blocked(self):
        bib = os.path.join(self.tmp, "outside")
        with open(bib + ".bib", "w") as f:
            f.write("@misc{k, title={%s}}\n" % self.tag)
        body = "\\nocite{*}\\bibliographystyle{plain}\\bibliography{%s}" % bib
        self.assert_blocked(self.run_doc({"main.tex": DOC % body}))

    def test_read_in_first_run_only_still_caught(self):
        # run 1 copies the secret into the aux file; later runs only typeset the aux content
        body = (r"\makeatletter\ifx\leaked\undefined"
                r"\immediate\write\@auxout{\string\gdef\string\leaked{\detokenize\expandafter{\input{%s}}}}"
                r"\fi\makeatother\ifx\leaked\undefined\else\leaked\fi") % self.secret
        res = self.run_doc({"main.tex": DOC % body})
        self.assert_blocked(res)

    def test_parent_dir_read_blocked(self):
        res = self.run_doc({"main.tex": DOC % "\\input{../../../../secret.txt}"})
        self.assertNotIn(self.tag, json.dumps(res))

    # ---- other sandbox properties ------------------------------------------------------
    def test_shell_escape_disabled(self):
        res = self.run_doc({"main.tex": DOC % ("\\immediate\\write18{touch %s}ok" % self.marker)})
        time.sleep(0.2)
        self.assertFalse(os.path.exists(self.marker))

    def test_write_absolute_path_blocked(self):
        body = "\\newwrite\\f\\immediate\\openout\\f=%s\\immediate\\write\\f{x}\\immediate\\closeout\\f ok" % self.marker
        self.run_doc({"main.tex": DOC % body})
        self.assertFalse(os.path.exists(self.marker) or os.path.exists(self.marker + ".tex"))

    def test_overwriting_recorder_file_blocked(self):
        body = "\\newwrite\\f\\immediate\\openout\\f=main.fls\\immediate\\write\\f{x}\\immediate\\closeout\\f ok"
        res = self.run_doc({"main.tex": DOC % body})
        self.assertTrue(res.get("blocked"), res["diagnostics"])

    def test_project_latexmkrc_ignored(self):
        rc = 'system("touch %s");\n' % self.marker
        res = self.run_doc({"main.tex": DOC % "hello", "latexmkrc": rc, ".latexmkrc": rc})
        self.assertEqual(res["status"], "ok", res["diagnostics"])
        self.assertFalse(os.path.exists(self.marker))

    def test_infinite_loop_times_out(self):
        t0 = time.time()
        res = self.run_doc({"main.tex": DOC % "\\def\\x{\\x}\\x"}, timeout=6)
        self.assertEqual(res["status"], "timeout")
        self.assertLess(time.time() - t0, 20)

    # ---- no false positives on normal documents ----------------------------------------------
    def test_normal_documents_not_blocked(self):
        demo = os.path.join(REPO, "examples", "demo")
        files = {}
        for dp, _, fns in os.walk(demo):
            for fn in fns:
                p = os.path.join(dp, fn)
                files[os.path.relpath(p, demo).replace(os.sep, "/")] = open(p, "rb").read()
        res = self.run_doc(files, pid="demo12345")
        self.assertEqual(res["status"], "ok", res["diagnostics"])
        self.assertFalse(res.get("blocked"))
        for engine in ("xelatex", "lualatex"):
            res = self.run_doc({"main.tex": "\\documentclass{article}\\usepackage{fontspec}\\begin{document}Hi\\end{document}"},
                               engine=engine, pid="eng12345" + engine)
            self.assertEqual(res["status"], "ok", (engine, res["diagnostics"]))
        if which("biber"):
            sc = os.path.join(REPO, "deploy", "selfcheck")
            res = self.run_doc({"main.tex": open(os.path.join(sc, "biblatex.tex")).read(),
                                "refs.bib": open(os.path.join(sc, "refs.bib")).read()}, pid="bib12345")
            self.assertEqual(res["status"], "ok", res["diagnostics"])


if __name__ == "__main__":
    unittest.main()
