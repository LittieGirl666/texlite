"""Turn TeX .log / BibTeX-Biber .blg text into structured diagnostics.

Diagnostic = {"file", "line", "severity": error|warning|badbox, "message", "external", "raw"}
"""
from __future__ import annotations

import os
import re
from typing import Dict, List, Optional

MAX_PRINT_LINE = 79

_FILE_OPEN_RE = re.compile(
    r'\("?((?:\.{1,2}/|/|[A-Za-z]:[\\/])[^\s()"]*'
    r'|[^\s()"/]+\.(?:tex|sty|cls|clo|cfg|def|fd|bbl|aux|toc|lof|lot|out|ltx|ldf|lua|bib|nav|snm|vrb|ind|gls))'
)
_FLE_RE = re.compile(r"^((?:\.{1,2}/|/)?[^:\s()][^:()]*?\.[A-Za-z0-9]+):(\d+): (.*)$")
_BANG_RE = re.compile(r"^! (.*)$")
_LNUM_RE = re.compile(r"^l\.(\d+)(.*)$")
_WARN_RE = re.compile(r"^(LaTeX(?: Font)?|Package [^\s]+|Class [^\s]+|Module [^\s]+) Warning: (.*)$")
_PDFTEX_WARN_RE = re.compile(r"^(?:pdfTeX|XeTeX|LuaTeX) warning(?: \([^)]*\))?: (.*)$")
_CONT_RE = re.compile(r"^\([^)\s]*\)\s+(.*)$")
_BADBOX_RE = re.compile(r"^((?:Over|Under)full \\[hv]box \([^)]*\))(.*)$")
_LINES_RE = re.compile(r"at lines? (\d+)")
_INPUT_LINE_RE = re.compile(r"on input line (\d+)")
_MISSING_CHAR_RE = re.compile(r"^Missing character: (.*)$")
_CS_RE = re.compile(r"(\\[A-Za-z@]+|\\.)\s*$")

_FATAL_NOISE = ("Emergency stop", "==> Fatal error occurred", "Fatal error occurred")
# Expected under the strict sandbox (no shell escape); shown on every graphicx document otherwise.
_BENIGN_WARNINGS = ("Shell escape feature is not enabled",)


def unwrap(text: str) -> List[str]:
    """Re-join lines TeX hard-wrapped at max_print_line characters."""
    out: List[str] = []
    buf = ""
    for raw in text.splitlines():
        if buf:
            buf += raw
        else:
            buf = raw
        if len(raw) == MAX_PRINT_LINE:
            continue
        out.append(buf)
        buf = ""
    if buf:
        out.append(buf)
    return out


class _FileStack:
    def __init__(self) -> None:
        self.stack: List[Optional[str]] = []

    def feed(self, line: str) -> None:
        i = 0
        n = len(line)
        while i < n:
            c = line[i]
            if c == "(":
                m = _FILE_OPEN_RE.match(line, i)
                if m:
                    self.stack.append(m.group(1))
                    i = m.end()
                    continue
                self.stack.append(None)
            elif c == ")":
                if self.stack:
                    self.stack.pop()
            i += 1

    def current(self) -> Optional[str]:
        for f in reversed(self.stack):
            if f:
                return f
        return None


def _relativize(path: Optional[str], root: Optional[str]):
    """Return (display_path, external)."""
    if not path:
        return None, False
    p = path.strip().strip('"')
    if root:
        root_n = os.path.normpath(root)
        if os.path.isabs(p):
            np = os.path.normpath(p)
            if np == root_n or np.startswith(root_n + os.sep):
                return os.path.relpath(np, root_n).replace(os.sep, "/"), False
            return p, True
    if os.path.isabs(p):
        return p, True
    np = os.path.normpath(p).replace(os.sep, "/")
    if np.startswith("../"):
        return p, True
    return np, False


def parse_log(text: str, root: Optional[str] = None) -> List[Dict]:
    lines = unwrap(text)
    files = _FileStack()
    diags: List[Dict] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        m = _FLE_RE.match(line)
        if m and not line.startswith("l."):
            file_, lno, msg = m.group(1), int(m.group(2)), m.group(3).strip()
            raw = [line]
            j = i + 1
            recent = None
            while j < n and j < i + 12:
                raw.append(lines[j])
                rm = re.match(r"^<recently read> (\\\S+)", lines[j])
                if rm:
                    recent = rm.group(1)
                lm = _LNUM_RE.match(lines[j])
                if lm:
                    if "Undefined control sequence" in msg:
                        cs = _CS_RE.search(lm.group(2))
                        name = recent or (cs.group(1) if cs else None)
                        if name:
                            msg = "%s %s" % (msg.rstrip("."), name)
                    break
                if lines[j] == "":
                    break
                j += 1
            diags.append(_diag(file_, lno, "error", msg, root, raw))
            i += 1
            continue
        m = _BANG_RE.match(line)
        if m:
            msg = m.group(1).strip()
            lno = None
            raw = [line]
            for j in range(i + 1, min(n, i + 14)):
                raw.append(lines[j])
                lm = _LNUM_RE.match(lines[j])
                if lm:
                    lno = int(lm.group(1))
                    if "Undefined control sequence" in msg:
                        cs = _CS_RE.search(lm.group(2))
                        if cs:
                            msg = "%s %s" % (msg.rstrip("."), cs.group(1))
                    break
            diags.append(_diag(files.current(), lno, "error", msg, root, raw))
            files.feed(line)
            i += 1
            continue
        m = _WARN_RE.match(line)
        if m:
            parts = [m.group(2).strip()]
            raw = [line]
            j = i + 1
            while j < n:
                cm = _CONT_RE.match(lines[j])
                if not cm:
                    break
                parts.append(cm.group(1).strip())
                raw.append(lines[j])
                j += 1
            msg = " ".join(p for p in parts if p)
            lm = _INPUT_LINE_RE.search(msg)
            prefix = m.group(1)
            label = "" if prefix == "LaTeX" else "[%s] " % prefix.split(" ", 1)[-1]
            diags.append(_diag(files.current(), int(lm.group(1)) if lm else None,
                               "warning", label + msg, root, raw))
            i = j
            continue
        m = _PDFTEX_WARN_RE.match(line)
        if m:
            diags.append(_diag(files.current(), None, "warning", m.group(1).strip(), root, [line]))
            files.feed(line)
            i += 1
            continue
        m = _BADBOX_RE.match(line)
        if m:
            lm = _LINES_RE.search(m.group(2))
            diags.append(_diag(files.current(), int(lm.group(1)) if lm else None,
                               "badbox", m.group(1), root, [line]))
            i += 1
            continue
        m = _MISSING_CHAR_RE.match(line)
        if m:
            diags.append(_diag(files.current(), None, "warning", "Missing character: " + m.group(1), root, [line]))
            i += 1
            continue
        files.feed(line)
        i += 1
    return _postprocess(diags)


def parse_blg(text: str) -> List[Dict]:
    """BibTeX or Biber .blg -> diagnostics (file/line only when BibTeX reports them)."""
    diags: List[Dict] = []
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"^\[\d+\][^>]*> (WARN|ERROR) - (.*)$", s)  # biber
        if m:
            sev = "error" if m.group(1) == "ERROR" else "warning"
            diags.append(_diag(None, None, sev, "[biber] " + m.group(2), None, [line]))
            continue
        m = re.match(r"^Warning--(.*)$", s)  # bibtex
        if m:
            diags.append(_diag(None, None, "warning", "[bibtex] " + m.group(1), None, [line]))
            continue
        m = re.match(r"^(.*?)---line (\d+) of file (.*)$", s)
        if m:
            diags.append(_diag(m.group(3).strip(), int(m.group(2)), "error",
                               "[bibtex] " + (m.group(1).strip() or "syntax error"), None, [line]))
            continue
        if s.startswith("I couldn't open") or s.startswith("I found no"):
            diags.append(_diag(None, None, "error", "[bibtex] " + s, None, [line]))
    return _postprocess(diags)


def _diag(file_, line, severity, message, root, raw) -> Dict:
    path, external = _relativize(file_, root)
    return {
        "file": path,
        "line": line,
        "severity": severity,
        "message": message,
        "external": bool(external),
        "raw": "\n".join(raw)[:2000],
    }


def _postprocess(diags: List[Dict]) -> List[Dict]:
    has_real_error = any(d["severity"] == "error" and not d["message"].startswith(_FATAL_NOISE) for d in diags)
    seen = set()
    out = []
    for d in diags:
        if has_real_error and d["severity"] == "error" and d["message"].startswith(_FATAL_NOISE):
            continue
        if d["severity"] == "warning" and any(b in d["message"] for b in _BENIGN_WARNINGS):
            continue
        key = (d["file"], d["line"], d["severity"], d["message"])
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def counts(diags: List[Dict]) -> Dict[str, int]:
    c = {"error": 0, "warning": 0, "badbox": 0}
    for d in diags:
        c[d["severity"]] = c.get(d["severity"], 0) + 1
    return c


_PAGES_RE = re.compile(r"Output written on .*?\((\d+) pages?")


def pages_from_log(text: str) -> Optional[int]:
    found = _PAGES_RE.findall(text.replace("\n", ""))
    return int(found[-1]) if found else None
