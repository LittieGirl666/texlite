"""Polling file watcher (stdlib only). Distinguishes the daemon's own writes from external edits."""
from __future__ import annotations

import threading
import time
from typing import Callable, Dict, List

from texlite.client.workspace import MAX_TEXT, Workspace, decode_text
from texlite.common import sha256_bytes


class Watcher(threading.Thread):
    def __init__(self, ws: Workspace, on_changes: Callable[[List[Dict]], None], interval: float = 0.5):
        super().__init__(daemon=True)
        self.ws = ws
        self.on_changes = on_changes
        self.interval = interval
        self._halt = threading.Event()
        self.own_deletes = set()

    def stop(self):
        self._halt.set()

    def run(self):
        ws = self.ws
        prev = ws.walk()
        for rel, (size, _) in prev.items():  # prime the "last known content" cache for snapshots
            if size <= 512 * 1024:
                try:
                    data = ws.read_raw(rel)
                except (OSError, ValueError):
                    continue
                if decode_text(data) is not None:
                    ws.text_cache.setdefault(rel, data)
        while not self._halt.wait(self.interval if len(prev) < 3000 else 2.0):
            try:
                cur = ws.walk()
            except OSError:
                continue
            changes = []
            for rel, sig in cur.items():
                old = prev.get(rel)
                if old == sig:
                    continue
                kind = "added" if old is None else "modified"
                try:
                    data = ws.read_raw(rel)
                except (OSError, ValueError):
                    continue
                sha = sha256_bytes(data)
                own = ws.own_writes.get(rel) == sha
                if own:
                    ws.own_writes.pop(rel, None)
                changes.append({"path": rel, "kind": kind, "own": own, "sha": sha,
                                "data": data if len(data) <= MAX_TEXT else None})
            for rel in set(prev) - set(cur):
                own = rel in self.own_deletes
                self.own_deletes.discard(rel)
                changes.append({"path": rel, "kind": "removed", "own": own, "sha": None, "data": None})
            prev = cur
            if changes:
                try:
                    self.on_changes(changes)
                except Exception as e:  # pragma: no cover
                    print("watcher callback error: %r" % e)
            if self._halt.is_set():
                return
            time.sleep(0)
