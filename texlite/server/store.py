"""Content-addressed blob store + per-project source mirrors."""
from __future__ import annotations

import os
import shutil
import threading
import time
from typing import Dict, List

from texlite.common import (atomic_write, is_pid, is_sha, norm_relpath, read_json,
                            sha256_bytes, write_json)

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_PROJECT_BYTES = 500 * 1024 * 1024
MAX_FILES = 5000


class StoreError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class Store:
    def __init__(self, data_dir: str):
        self.data = os.path.abspath(data_dir)
        self.blobs = os.path.join(self.data, "blobs")
        self.projects = os.path.join(self.data, "projects")
        self.home = os.path.join(self.data, "home")  # HOME for TeX (font caches etc.)
        for d in (self.blobs, self.projects, self.home):
            os.makedirs(d, exist_ok=True)
        self._locks: Dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    # ---- blobs -------------------------------------------------------------
    def blob_path(self, sha: str) -> str:
        return os.path.join(self.blobs, sha[:2], sha[2:])

    def has_blob(self, sha: str) -> bool:
        return os.path.exists(self.blob_path(sha))

    def put_blob(self, sha: str, data: bytes) -> None:
        if not is_sha(sha):
            raise StoreError(400, "bad_sha", "invalid sha256")
        if len(data) > MAX_FILE_BYTES:
            raise StoreError(413, "too_large", "file exceeds %d MB" % (MAX_FILE_BYTES >> 20))
        if sha256_bytes(data) != sha:
            raise StoreError(400, "sha_mismatch", "content does not match sha256")
        p = self.blob_path(sha)
        if not os.path.exists(p):
            atomic_write(p, data)

    # ---- projects ----------------------------------------------------------
    def lock(self, pid: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(pid, threading.Lock())

    def project_dir(self, pid: str) -> str:
        if not is_pid(pid):
            raise StoreError(400, "bad_pid", "invalid project id")
        return os.path.join(self.projects, pid)

    def src_dir(self, pid: str) -> str:
        return os.path.join(self.project_dir(pid), "src")

    def state_path(self, pid: str) -> str:
        return os.path.join(self.project_dir(pid), "state.json")

    def load_state(self, pid: str) -> Dict:
        return read_json(self.state_path(pid), {}) or {}

    def save_state(self, pid: str, state: Dict) -> None:
        os.makedirs(self.project_dir(pid), exist_ok=True)
        state["last_used"] = time.time()
        write_json(self.state_path(pid), state)

    def validate_manifest(self, files) -> Dict[str, str]:
        if not isinstance(files, dict):
            raise StoreError(400, "bad_manifest", "files must be an object {path: sha256}")
        if len(files) > MAX_FILES:
            raise StoreError(413, "too_many_files", "more than %d files" % MAX_FILES)
        out = {}
        for rel, sha in files.items():
            try:
                r = norm_relpath(rel)
            except ValueError as e:
                raise StoreError(400, "bad_path", str(e))
            if not is_sha(sha):
                raise StoreError(400, "bad_sha", "invalid sha for %s" % rel)
            out[r] = sha
        return out

    def missing(self, files: Dict[str, str]) -> List[str]:
        return sorted({sha for sha in files.values() if not self.has_blob(sha)})

    def materialize(self, pid: str, files: Dict[str, str]) -> Dict[str, int]:
        """Mirror `files` into src/. Only files we previously synced are deleted, so TeX
        outputs (aux, bbl, synctex …) survive and latexmk stays incremental. Caller holds lock."""
        src = self.src_dir(pid)
        os.makedirs(src, exist_ok=True)
        state = self.load_state(pid)
        synced: Dict[str, str] = state.get("synced", {})
        total = 0
        for sha in set(files.values()):
            total += os.path.getsize(self.blob_path(sha))
        if total > MAX_PROJECT_BYTES:
            raise StoreError(413, "project_too_large", "project exceeds %d MB" % (MAX_PROJECT_BYTES >> 20))
        removed = written = 0
        for rel in set(synced) - set(files):
            p = os.path.join(src, *rel.split("/"))
            if os.path.isfile(p) or os.path.islink(p):
                os.unlink(p)
                removed += 1
                _prune_empty_dirs(os.path.dirname(p), src)
        for rel, sha in files.items():
            p = os.path.join(src, *rel.split("/"))
            if synced.get(rel) == sha and os.path.isfile(p) and not os.path.islink(p):
                continue
            parent = os.path.dirname(p)
            _ensure_dir(parent, src)
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p)
            elif os.path.lexists(p):
                os.unlink(p)
            shutil.copyfile(self.blob_path(sha), p)
            written += 1
        state["synced"] = dict(files)
        self.save_state(pid, state)
        return {"written": written, "removed": removed, "files": len(files)}

    def clean_generated(self, pid: str) -> int:
        """Delete every file in src/ that was not synced from the client (TeX outputs) + render cache."""
        src = self.src_dir(pid)
        synced = set(self.load_state(pid).get("synced", {}))
        removed = 0
        for dp, _dns, fns in os.walk(src):
            for fn in fns:
                p = os.path.join(dp, fn)
                rel = os.path.relpath(p, src).replace(os.sep, "/")
                if rel not in synced:
                    try:
                        os.unlink(p)
                        removed += 1
                    except OSError:
                        pass
        shutil.rmtree(os.path.join(self.project_dir(pid), "cache"), ignore_errors=True)
        return removed

    def delete_project(self, pid: str) -> None:
        shutil.rmtree(self.project_dir(pid), ignore_errors=True)

    # ---- GC ----------------------------------------------------------------
    def gc(self, max_age_days: float = 14.0) -> Dict[str, int]:
        now = time.time()
        dropped = 0
        referenced = set()
        for pid in os.listdir(self.projects):
            if not is_pid(pid):
                continue
            st = self.load_state(pid)
            if now - st.get("last_used", 0) > max_age_days * 86400:
                with self.lock(pid):
                    self.delete_project(pid)
                dropped += 1
                continue
            referenced.update(st.get("synced", {}).values())
        blobs_removed = 0
        for d in os.listdir(self.blobs):
            dp = os.path.join(self.blobs, d)
            if not os.path.isdir(dp):
                continue
            for f in os.listdir(dp):
                sha = d + f
                p = os.path.join(dp, f)
                if sha not in referenced and now - os.path.getmtime(p) > 86400:
                    os.unlink(p)
                    blobs_removed += 1
        return {"projects_removed": dropped, "blobs_removed": blobs_removed}


def _ensure_dir(path: str, root: str) -> None:
    """mkdir -p, replacing any plain file that sits where a directory is needed."""
    rel = os.path.relpath(path, root)
    if rel == ".":
        return
    cur = root
    for seg in rel.split(os.sep):
        cur = os.path.join(cur, seg)
        if os.path.lexists(cur) and not os.path.isdir(cur):
            os.unlink(cur)
        if not os.path.isdir(cur):
            os.mkdir(cur)


def _prune_empty_dirs(path: str, root: str) -> None:
    while path != root and path.startswith(root):
        try:
            os.rmdir(path)
        except OSError:
            return
        path = os.path.dirname(path)
