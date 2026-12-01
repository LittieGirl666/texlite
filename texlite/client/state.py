"""In-memory session state shared by the browser API and the MCP endpoint."""
from __future__ import annotations

import collections
import queue
import threading
import time
import uuid
from typing import Dict, List, Optional


class EventBus:
    def __init__(self):
        self._subs = set()
        self._lock = threading.Lock()

    def subscribe(self) -> "queue.Queue":
        q: "queue.Queue" = queue.Queue(maxsize=500)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q) -> None:
        with self._lock:
            self._subs.discard(q)

    def publish(self, event: str, data) -> None:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait((event, data))
            except queue.Full:
                pass

    def count(self) -> int:
        with self._lock:
            return len(self._subs)


class SessionState:
    def __init__(self, bus: EventBus):
        self.bus = bus
        self.lock = threading.Lock()
        self.editor: Dict = {}
        self.editor_ts = 0.0
        self.annotations: List[Dict] = []
        self.mcp_sessions: Dict[str, Dict] = {}
        self.activity = collections.deque(maxlen=100)
        self.last_mcp_activity = 0.0

    # ---- editor context ----------------------------------------------------
    def set_editor(self, ctx: Dict) -> None:
        with self.lock:
            self.editor = ctx or {}
            self.editor_ts = time.time()

    # ---- annotations -------------------------------------------------------
    def add_annotation(self, file: str, frm: Dict, to: Dict, text: str, note: str) -> Dict:
        a = {"id": uuid.uuid4().hex[:8], "file": file, "from": frm, "to": to, "text": text or "",
             "note": note or "", "status": "open", "reply": None, "created": time.time()}
        with self.lock:
            self.annotations.append(a)
        self._broadcast_annotations()
        return a

    def resolve_annotation(self, aid: str, reply: Optional[str]) -> Optional[Dict]:
        with self.lock:
            for a in self.annotations:
                if a["id"] == aid:
                    a["status"] = "done"
                    a["reply"] = reply
                    break
            else:
                return None
        self._broadcast_annotations()
        return a

    def delete_annotation(self, aid: str) -> None:
        with self.lock:
            self.annotations = [a for a in self.annotations if a["id"] != aid]
        self._broadcast_annotations()

    def clear_annotations(self) -> None:
        with self.lock:
            self.annotations = []
        self._broadcast_annotations()

    def _broadcast_annotations(self):
        self.bus.publish("annotations", {"annotations": list(self.annotations)})

    # ---- MCP sessions / activity ----------------------------------------------
    def touch_session(self, sid: Optional[str], client: Optional[Dict] = None, tool: Optional[str] = None) -> str:
        now = time.time()
        with self.lock:
            if not sid and not client and self.mcp_sessions:
                # client did not echo Mcp-Session-Id: attribute to the most recently active session
                sid = max(self.mcp_sessions.values(), key=lambda s: s["last_seen"])["id"]
            if not sid or sid not in self.mcp_sessions:
                sid = sid or uuid.uuid4().hex
                ci = client or {}
                self.mcp_sessions[sid] = {"id": sid, "client": ci.get("name", "mcp-client"),
                                          "version": ci.get("version", ""), "created": now,
                                          "last_seen": now, "last_tool": None}
                new = True
            else:
                new = False
            s = self.mcp_sessions[sid]
            s["last_seen"] = now
            if client:
                s["client"] = client.get("name", s["client"])
                s["version"] = client.get("version", s["version"])
            if tool:
                s["last_tool"] = tool
        if new or client:
            self.bus.publish("mcp_session", {"sessions": self.sessions()})
        return sid

    def end_session(self, sid: str) -> None:
        with self.lock:
            self.mcp_sessions.pop(sid, None)
        self.bus.publish("mcp_session", {"sessions": self.sessions()})

    def sessions(self) -> List[Dict]:
        cutoff = time.time() - 6 * 3600
        return [dict(s) for s in self.mcp_sessions.values() if s["last_seen"] > cutoff]

    def log_activity(self, tool: str, args: str, ok: bool, ms: int) -> None:
        item = {"ts": time.time(), "tool": tool, "args": args, "ok": ok, "ms": ms}
        self.activity.append(item)
        self.last_mcp_activity = item["ts"]
        self.bus.publish("mcp_activity", item)
