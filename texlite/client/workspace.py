"""Local workspace: file operations, ignore rules, hashed manifest, snapshot history."""
from __future__ import annotations

import fnmatch
import os
import re
import shutil
import threading
import time
import uuid
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote

from texlite.common import atomic_write, norm_relpath, read_json, safe_join, sha256_bytes, write_json

META = ".texlite"
DEFAULT_IGNORE = [
    "*.aux", "*.log", "*.fls", "*.fdb_latexmk", "*.synctex.gz", "*.synctex(busy)", "*.synctex",
    "*.out", "*.toc", "*.lof", "*.lot", "*.bcf", "*.run.xml", "*.blg", "*.xdv", "*.nav", "*.snm",
    "*.vrb", "*.idx", "*.ilg", "*.ind", "*.glg", "*.glo", "*.gls", "*.swp", "*~",
    "node_modules/", "__pycache__/",
]
TEXT_EXT = {".tex", ".bib", ".sty", ".cls", ".bst", ".bbx", ".cbx", ".lbx", ".dbx", ".txt", ".md",
            ".cfg", ".def", ".ltx", ".dtx", ".ins", ".lua", ".csv", ".tsv", ".dat", ".json",
            ".yaml", ".yml", ".py", ".bbl", ".clo", ".tikz", ".pgf", ".gp", ".r", ".m", ".sh",
            ".fd", ".ist", ".xmpdata", ".latexmkrc", ".gitignore"}
MAX_TEXT = 4 * 1024 * 1024
HISTORY_KEEP = 30


class Conflict(Exception):
    def __init__(self, sha: str, content: str):
        super().__init__("conflict")
        self.sha, self.content = sha, content


def is_text_name(rel: str) -> bool:
    ext = os.path.splitext(rel)[1].lower()
    return ext in TEXT_EXT or rel.rsplit("/", 1)[-1] in ("latexmkrc", "Makefile", "README")


def decode_text(data: bytes) -> Optional[str]:
    if b"\x00" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


class Workspace:
    def __init__(self, root: str):
        root = os.path.realpath(os.path.expanduser(root))
        if not os.path.isdir(root):
            raise ValueError("not a directory: %s" % root)
        self.root = root
        self.name = os.path.basename(root) or root
        self.meta = os.path.join(root, META)
        os.makedirs(os.path.join(self.meta, "out"), exist_ok=True)
        self.lock = threading.RLock()
        self.own_writes: Dict[str, str] = {}
        self.text_cache: Dict[str, bytes] = {}
        self.last_source: Dict[str, str] = {}
        self._sha_to_rel: Dict[str, str] = {}
        self._hash_cache: Dict[str, list] = read_json(os.path.join(self.meta, "hashcache.json"), {}) or {}
        self.ignore = DEFAULT_IGNORE + self._read_ignore_file()
        proj = read_json(os.path.join(self.meta, "project.json"), {}) or {}
        changed = False
        if not proj.get("pid"):
            proj["pid"] = uuid.uuid4().hex
            changed = True
        if not proj.get("main"):
            proj["main"] = self.guess_main() or "main.tex"
            changed = True
        if not proj.get("engine"):
            proj["engine"] = self.guess_engine(proj["main"])
            changed = True
        proj.setdefault("auto_compile", True)
        self.project = proj
        if changed:
            self.save_project()
        self._ensure_gitignore_hint()

    # ---- project config ----------------------------------------------------
    def save_project(self):
        write_json(os.path.join(self.meta, "project.json"), self.project)

    @property
    def pid(self) -> str:
        return self.project["pid"]

    def guess_main(self) -> Optional[str]:
        cands = []
        for rel in self.walk():
            if rel.endswith(".tex"):
                try:
                    with open(self.abspath(rel), "rb") as f:
                        head = f.read(65536)
                except OSError:
                    continue
                if re.search(rb"^[^%\n]*\\documentclass", head, re.M):
                    cands.append(rel)
        if not cands:
            return None
        pref = ("main.tex", "paper.tex", "thesis.tex", "ms.tex", "article.tex", "report.tex")
        cands.sort(key=lambda r: (r not in pref, r.count("/"), r))
        return cands[0]

    def guess_engine(self, main: str) -> str:
        try:
            with open(self.abspath(main), "rb") as f:
                head = f.read(65536)
        except (OSError, ValueError):
            return "pdflatex"
        if re.search(rb"\\(usepackage|documentclass)(\[[^\]]*\])?\{[^}]*(ctex|xeCJK|fontspec|unicode-math|polyglossia)", head):
            return "xelatex"
        return "pdflatex"

    def _read_ignore_file(self) -> List[str]:
        p = os.path.join(self.root, ".texliteignore")
        try:
            with open(p, encoding="utf-8") as f:
                return [l.strip() for l in f if l.strip() and not l.startswith("#")]
        except OSError:
            return []

    def _ensure_gitignore_hint(self):
        p = os.path.join(self.meta, ".gitignore")
        if not os.path.exists(p):
            with open(p, "w") as f:
                f.write("*\n")

    # ---- paths & ignore ----------------------------------------------------
    def abspath(self, rel: str) -> str:
        return safe_join(self.root, rel)

    def ignored(self, rel: str, is_dir: bool) -> bool:
        base = rel.rsplit("/", 1)[-1]
        if base.startswith("."):
            return True
        if not is_dir and "/" not in rel:
            main = self.project.get("main", "main.tex") if hasattr(self, "project") else "main.tex"
            if base == os.path.splitext(main)[0] + ".pdf":
                return True
        for pat in self.ignore:
            if pat.endswith("/"):
                if is_dir and (fnmatch.fnmatch(base, pat[:-1]) or fnmatch.fnmatch(rel, pat[:-1])):
                    return True
                continue
            if fnmatch.fnmatch(base, pat) or fnmatch.fnmatch(rel, pat):
                return True
        return False

    def walk(self) -> Dict[str, Tuple[int, int]]:
        """rel -> (size, mtime_ns) for every tracked file."""
        out: Dict[str, Tuple[int, int]] = {}
        for dirpath, dirnames, filenames in os.walk(self.root):
            reldir = os.path.relpath(dirpath, self.root)
            reldir = "" if reldir == "." else reldir.replace(os.sep, "/")
            keep = []
            for d in dirnames:
                r = (reldir + "/" + d) if reldir else d
                if not self.ignored(r, True) and not os.path.islink(os.path.join(dirpath, d)):
                    keep.append(d)
            dirnames[:] = keep
            for fn in filenames:
                r = (reldir + "/" + fn) if reldir else fn
                if self.ignored(r, False):
                    continue
                try:
                    st = os.stat(os.path.join(dirpath, fn))
                except OSError:
                    continue
                if not os.path.isfile(os.path.join(dirpath, fn)):
                    continue
                out[r] = (st.st_size, st.st_mtime_ns)
        return out

    # ---- manifest ----------------------------------------------------------
    def sha_of(self, rel: str, size: int, mtime_ns: int) -> str:
        c = self._hash_cache.get(rel)
        if c and c[0] == size and c[1] == mtime_ns:
            return c[2]
        with open(self.abspath(rel), "rb") as f:
            sha = sha256_bytes(f.read())
        self._hash_cache[rel] = [size, mtime_ns, sha]
        return sha

    def manifest(self) -> Dict[str, str]:
        with self.lock:
            files = {}
            for rel, (size, mt) in self.walk().items():
                try:
                    files[rel] = self.sha_of(rel, size, mt)
                except OSError:
                    continue
            self._hash_cache = {k: v for k, v in self._hash_cache.items() if k in files}
            self._sha_to_rel = {sha: rel for rel, sha in files.items()}
            try:
                write_json(os.path.join(self.meta, "hashcache.json"), self._hash_cache)
            except OSError:
                pass
            return files

    def read_blob(self, sha: str) -> bytes:
        rel = self._sha_to_rel[sha]
        with open(self.abspath(rel), "rb") as f:
            data = f.read()
        if sha256_bytes(data) != sha:
            raise IOError("file changed during sync: %s" % rel)
        return data

    # ---- tree / file ops -----------------------------------------------------
    def tree(self) -> List[Dict]:
        root: Dict = {"children": {}}
        files = self.walk()
        dirs = set()
        for dirpath, dirnames, _ in os.walk(self.root):
            reldir = os.path.relpath(dirpath, self.root)
            reldir = "" if reldir == "." else reldir.replace(os.sep, "/")
            keep = []
            for d in dirnames:
                r = (reldir + "/" + d) if reldir else d
                if not self.ignored(r, True) and not os.path.islink(os.path.join(dirpath, d)):
                    keep.append(d)
                    dirs.add(r)
            dirnames[:] = keep

        def node_for(path: str) -> Dict:
            cur = root
            acc = []
            for seg in path.split("/"):
                acc.append(seg)
                cur = cur["children"].setdefault(seg, {"name": seg, "path": "/".join(acc), "type": "dir",
                                                       "children": {}})
            return cur

        for d in dirs:
            node_for(d)
        for rel, (size, _) in files.items():
            parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
            p = node_for(parent) if parent else root
            name = rel.rsplit("/", 1)[-1]
            p["children"][name] = {"name": name, "path": rel, "type": "file", "size": size}

        def fin(n: Dict) -> List[Dict]:
            items = list(n["children"].values())
            items.sort(key=lambda x: (x["type"] != "dir", x["name"].lower()))
            out = []
            for it in items:
                if it["type"] == "dir":
                    out.append({"name": it["name"], "path": it["path"], "type": "dir", "children": fin(it)})
                else:
                    out.append(it)
            return out
        return fin(root)

    def tex_files(self) -> List[str]:
        return sorted((r for r in self.walk() if r.endswith(".tex")), key=lambda r: (r.count("/"), r))

    def read_file(self, rel: str) -> Dict:
        rel = norm_relpath(rel)
        p = self.abspath(rel)
        if not os.path.isfile(p):
            raise FileNotFoundError(rel)
        with open(p, "rb") as f:
            data = f.read()
        sha = sha256_bytes(data)
        text = decode_text(data) if (len(data) <= MAX_TEXT and (is_text_name(rel) or len(data) < 256 * 1024)) else None
        if text is None:
            return {"path": rel, "binary": True, "size": len(data), "sha": sha}
        self.text_cache[rel] = data
        return {"path": rel, "content": text, "sha": sha, "binary": False}

    def read_raw(self, rel: str) -> bytes:
        with open(self.abspath(rel), "rb") as f:
            return f.read()

    def current_sha(self, rel: str) -> Optional[str]:
        try:
            with open(self.abspath(rel), "rb") as f:
                return sha256_bytes(f.read())
        except (OSError, ValueError):
            return None

    def write_text(self, rel: str, content: str, base_sha: Optional[str], source: str = "user") -> str:
        rel = norm_relpath(rel)
        data = content.encode("utf-8")
        with self.lock:
            p = self.abspath(rel)
            if base_sha is not None and os.path.exists(p):
                with open(p, "rb") as f:
                    disk = f.read()
                dsha = sha256_bytes(disk)
                if dsha != base_sha and dsha != sha256_bytes(data):
                    raise Conflict(dsha, disk.decode("utf-8", errors="replace"))
            return self._write(rel, data, source)

    def write_bytes(self, rel: str, data: bytes, source: str = "user") -> str:
        rel = norm_relpath(rel)
        with self.lock:
            return self._write(rel, data, source)

    def _write(self, rel: str, data: bytes, source: str) -> str:
        p = self.abspath(rel)
        sha = sha256_bytes(data)
        self.own_writes[rel] = sha
        atomic_write(p, data)
        if decode_text(data) is not None and len(data) <= MAX_TEXT:
            self.text_cache[rel] = data
        self.last_source[rel] = source
        return sha

    def new(self, rel: str, kind: str) -> str:
        rel = norm_relpath(rel)
        p = self.abspath(rel)
        if os.path.lexists(p):
            raise FileExistsError(rel)
        if kind == "dir":
            os.makedirs(p)
        else:
            self._write(rel, b"", "user")
        return rel

    def rename(self, src: str, dst: str) -> str:
        src, dst = norm_relpath(src), norm_relpath(dst)
        ps, pd = self.abspath(src), self.abspath(dst)
        if not os.path.lexists(ps):
            raise FileNotFoundError(src)
        if os.path.lexists(pd):
            raise FileExistsError(dst)
        os.makedirs(os.path.dirname(pd), exist_ok=True)
        os.rename(ps, pd)
        if self.project.get("main") == src:
            self.project["main"] = dst
            self.save_project()
        return dst

    def delete(self, rel: str) -> None:
        rel = norm_relpath(rel)
        p = self.abspath(rel)
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p)
        elif os.path.lexists(p):
            os.unlink(p)
        else:
            raise FileNotFoundError(rel)

    # ---- history -------------------------------------------------------------
    def _hist_dir(self, rel: str) -> str:
        return os.path.join(self.meta, "history", quote(norm_relpath(rel), safe=""))

    def history(self, rel: str) -> List[Dict]:
        d = self._hist_dir(rel)
        try:
            names = sorted((n for n in os.listdir(d) if n.endswith(".snap")), reverse=True)
        except OSError:
            return []
        items = []
        for n in names:
            stem = n[:-5]
            try:
                ts_ms, source, sha8 = stem.split("-", 2)
                size = os.path.getsize(os.path.join(d, n))
            except (ValueError, OSError):
                continue
            items.append({"id": stem, "ts": int(ts_ms) / 1000.0, "source": source, "sha": sha8, "size": size})
        return items

    def history_item(self, rel: str, item_id: str) -> bytes:
        if not re.match(r"^\d+-[a-z]+-[0-9a-f]{8}$", item_id or ""):
            raise ValueError("bad history id")
        with open(os.path.join(self._hist_dir(rel), item_id + ".snap"), "rb") as f:
            return f.read()

    def snapshot(self, rel: str, data: bytes, source: str, coalesce_s: float = 0.0) -> None:
        if decode_text(data) is None or len(data) > MAX_TEXT:
            return
        d = self._hist_dir(rel)
        os.makedirs(d, exist_ok=True)
        sha8 = sha256_bytes(data)[:8]
        items = self.history(rel)
        if items and items[0]["sha"] == sha8:
            return
        if coalesce_s and items and items[0]["source"] == source and time.time() - items[0]["ts"] < coalesce_s:
            try:
                os.unlink(os.path.join(d, items[0]["id"] + ".snap"))
            except OSError:
                pass
            items = items[1:]
        ts_ms = int(time.time() * 1000)
        if items:  # keep ids strictly increasing so "newest first" ordering is exact
            ts_ms = max(ts_ms, int(round(items[0]["ts"] * 1000)) + 1)
        name = "%d-%s-%s.snap" % (ts_ms, re.sub(r"[^a-z]", "", source) or "user", sha8)
        with open(os.path.join(d, name), "wb") as f:
            f.write(data)
        for old in items[HISTORY_KEEP - 1:]:
            try:
                os.unlink(os.path.join(d, old["id"] + ".snap"))
            except OSError:
                pass


def browse(path: Optional[str], home: str) -> Dict:
    home = os.path.realpath(home)
    p = os.path.realpath(os.path.expanduser(path)) if path else home
    if not (p == home or p.startswith(home + os.sep)) or not os.path.isdir(p):
        raise ValueError("can only browse directories under %s" % home)

    def has_tex(d: str) -> bool:
        try:
            return any(n.endswith(".tex") for n in os.listdir(d))
        except OSError:
            return False

    dirs = []
    try:
        names = sorted(os.listdir(p), key=str.lower)
    except OSError:
        names = []
    for n in names:
        if n.startswith(".") or n == "Library":
            continue
        full = os.path.join(p, n)
        if os.path.isdir(full):
            dirs.append({"name": n, "path": full, "has_tex": has_tex(full)})
    return {"path": p, "parent": None if p == home else os.path.dirname(p), "has_tex": has_tex(p), "dirs": dirs}
