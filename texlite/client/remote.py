"""HTTP client for texlite-server, plus connection management (direct URL or SSH tunnel)."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional
from urllib.parse import urlencode

from texlite.common import API_PREFIX, DEFAULT_SERVER_PORT


class RemoteError(Exception):
    def __init__(self, status: int, code: str, message: str, data=None):
        super().__init__(message)
        self.status, self.code, self.message, self.data = status, code, message, data or {}


class RemoteClient:
    def __init__(self, base_url: str, token: str):
        self.base = base_url.rstrip("/")
        self.token = token

    def _req(self, method: str, path: str, body=None, raw: Optional[bytes] = None, query=None,
             headers=None, timeout: float = 30, want="json"):
        url = self.base + API_PREFIX + path
        if query:
            url += "?" + urlencode(query)
        data = None
        hdrs = {"Authorization": "Bearer " + self.token}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        elif raw is not None:
            data = raw
            hdrs["Content-Type"] = "application/octet-stream"
        hdrs.update(headers or {})
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                payload = r.read()
                if want == "json":
                    return json.loads(payload.decode("utf-8"))
                if want == "text":
                    return payload.decode("utf-8", errors="replace")
                return payload, dict(r.headers)
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return None
            try:
                d = json.loads(e.read().decode("utf-8"))
            except Exception:
                d = {}
            raise RemoteError(e.code, d.get("error", "http_%d" % e.code), d.get("message", str(e)), d)
        except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise RemoteError(0, "unreachable", "cannot reach server: %s" % reason)

    # ---- API ---------------------------------------------------------------
    def health(self, timeout: float = 5) -> Dict:
        return self._req("GET", "/health", timeout=timeout)

    def sync(self, pid: str, files: Dict[str, str]) -> List[str]:
        return self._req("POST", "/projects/%s/sync" % pid, body={"files": files}, timeout=120)["missing"]

    def put_blob(self, sha: str, data: bytes) -> None:
        self._req("PUT", "/blobs/" + sha, raw=data, timeout=300)

    def compile(self, pid: str, main: str, engine: str, files: Optional[Dict[str, str]] = None,
                timeout: Optional[int] = None, force: bool = False) -> Dict:
        body = {"main": main, "engine": engine}
        if files is not None:
            body["files"] = files
        if timeout:
            body["timeout"] = timeout
        if force:
            body["force"] = True
        return self._req("POST", "/projects/%s/compile" % pid, body=body, timeout=(timeout or 600) + 30)

    def pdf(self, pid: str, etag: Optional[str] = None):
        hdrs = {"If-None-Match": '"%s"' % etag} if etag else None
        res = self._req("GET", "/projects/%s/pdf" % pid, headers=hdrs, timeout=120, want="raw")
        return None if res is None else res[0]

    def log(self, pid: str) -> str:
        return self._req("GET", "/projects/%s/log" % pid, want="text", timeout=60)

    def synctex_view(self, pid: str, file: str, line: int, col: int = 0) -> Dict:
        return self._req("GET", "/projects/%s/synctex/view" % pid,
                         query={"file": file, "line": line, "col": col})

    def synctex_edit(self, pid: str, page: int, x: float, y: float) -> Dict:
        return self._req("GET", "/projects/%s/synctex/edit" % pid, query={"page": page, "x": x, "y": y})

    def render(self, pid: str, page: int, dpi: int = 110) -> bytes:
        return self._req("GET", "/projects/%s/render" % pid, query={"page": page, "dpi": dpi},
                         want="raw", timeout=90)[0]

    def text(self, pid: str, first: int, last: int) -> str:
        return self._req("GET", "/projects/%s/text" % pid, query={"first": first, "last": last},
                         want="text", timeout=90)

    def delete(self, pid: str) -> None:
        self._req("DELETE", "/projects/%s" % pid)

    # ---- high level ----------------------------------------------------------
    def sync_and_compile(self, pid: str, files: Dict[str, str], read_blob: Callable[[str], bytes],
                         main: str, engine: str, timeout: Optional[int] = None) -> Dict:
        for _attempt in range(2):
            missing = self.sync(pid, files)
            if missing:
                with ThreadPoolExecutor(max_workers=4) as ex:
                    list(ex.map(lambda s: self.put_blob(s, read_blob(s)), missing))
            try:
                return self.compile(pid, main, engine, files=files, timeout=timeout)
            except RemoteError as e:
                if e.code != "missing_blobs":
                    raise
        raise RemoteError(409, "missing_blobs", "server kept reporting missing blobs")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class SshTunnel:
    """Keeps `ssh -N -L <local>:127.0.0.1:<remote_port> target` alive."""

    def __init__(self, target: str, remote_port: int = DEFAULT_SERVER_PORT, ssh_port: Optional[int] = None,
                 ssh_bin: str = "ssh", on_status: Optional[Callable[[bool, str], None]] = None):
        self.target = target
        self.remote_port = remote_port
        self.ssh_port = ssh_port
        self.ssh_bin = ssh_bin
        self.local_port = free_port()
        self.proc: Optional[subprocess.Popen] = None
        self.on_status = on_status
        self._stop = threading.Event()
        self.last_error = ""

    @property
    def url(self) -> str:
        return "http://127.0.0.1:%d" % self.local_port

    def command(self) -> List[str]:
        cmd = [self.ssh_bin, "-N", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes",
               "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3", "-o", "ConnectTimeout=10",
               "-L", "127.0.0.1:%d:127.0.0.1:%d" % (self.local_port, self.remote_port)]
        if self.ssh_port:
            cmd += ["-p", str(self.ssh_port)]
        return cmd + [self.target]

    def start(self, wait: float = 20.0) -> bool:
        self._spawn()
        ok = self._wait_ready(wait)
        threading.Thread(target=self._monitor, daemon=True).start()
        return ok

    def _spawn(self):
        self.proc = subprocess.Popen(self.command(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, start_new_session=True)

    def _wait_ready(self, wait: float) -> bool:
        deadline = time.time() + wait
        while time.time() < deadline:
            if self.proc.poll() is not None:
                err = self.proc.stderr.read().decode(errors="replace").strip() if self.proc.stderr else ""
                self.last_error = err or "ssh exited with code %s" % self.proc.returncode
                if "Permission denied" in self.last_error or "publickey" in self.last_error:
                    self.last_error += "  (TeXLite needs key-based SSH login: ssh-copy-id %s)" % self.target
                return False
            if port_open(self.local_port):
                self.last_error = ""
                return True
            time.sleep(0.2)
        self.last_error = "timed out waiting for SSH tunnel"
        return False

    def _monitor(self):
        backoff = 1.0
        while not self._stop.is_set():
            time.sleep(2)
            if self._stop.is_set():
                return
            if self.proc and self.proc.poll() is None:
                backoff = 1.0
                continue
            if self.on_status:
                self.on_status(False, "SSH tunnel down, reconnecting… %s" % self.last_error)
            time.sleep(backoff)
            backoff = min(backoff * 2, 30)
            self._spawn()
            if self._wait_ready(20) and self.on_status:
                self.on_status(True, "SSH tunnel restored")

    def stop(self):
        self._stop.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class Connection:
    """A configured remote (direct URL or SSH) resolved into a live RemoteClient."""

    def __init__(self, name: str, cfg: Dict, on_status: Optional[Callable[[bool, str], None]] = None):
        self.name = name
        self.cfg = cfg
        self.tunnel: Optional[SshTunnel] = None
        self.via = "ssh" if cfg.get("ssh") else "direct"
        self.on_status = on_status
        self.message = ""
        if self.via == "ssh":
            self.tunnel = SshTunnel(cfg["ssh"], int(cfg.get("remote_port") or DEFAULT_SERVER_PORT),
                                    cfg.get("ssh_port"), os.environ.get("TEXLITE_SSH", "ssh"),
                                    on_status=on_status)
            url = self.tunnel.url
        else:
            url = cfg.get("url") or "http://127.0.0.1:%d" % DEFAULT_SERVER_PORT
        self.client = RemoteClient(url, cfg.get("token", ""))

    def open(self) -> bool:
        if self.tunnel and not self.tunnel.start():
            self.message = self.tunnel.last_error
            return False
        try:
            h = self.client.health()
            self.message = "texlite-server %s · %s" % (h.get("version"), ",".join(h.get("engines", [])))
            return True
        except RemoteError as e:
            self.message = e.message
            return False

    def close(self):
        if self.tunnel:
            self.tunnel.stop()
