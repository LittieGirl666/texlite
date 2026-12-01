"""~/.texlite/config.json: remotes, local token, recent workspaces, theme."""
from __future__ import annotations

import os
import secrets
from typing import Dict, Optional

from texlite.common import read_json, write_json


def home_dir() -> str:
    return os.environ.get("TEXLITE_HOME") or os.path.expanduser("~/.texlite")


def config_path() -> str:
    return os.path.join(home_dir(), "config.json")


def load() -> Dict:
    cfg = read_json(config_path(), {}) or {}
    cfg.setdefault("remotes", {})
    cfg.setdefault("recent", [])
    cfg.setdefault("theme", "default")
    if not cfg.get("local_token"):
        cfg["local_token"] = secrets.token_urlsafe(24)
        save(cfg)
    return cfg


def save(cfg: Dict) -> None:
    os.makedirs(home_dir(), exist_ok=True)
    write_json(config_path(), cfg)
    try:
        os.chmod(config_path(), 0o600)
    except OSError:
        pass


def get_remote(cfg: Dict, name: Optional[str]):
    remotes = cfg.get("remotes", {})
    if not name:
        name = cfg.get("default_remote") or (next(iter(remotes)) if len(remotes) == 1 else None)
    if not name or name not in remotes:
        return None, None
    return name, remotes[name]


def add_recent(cfg: Dict, path: str, limit: int = 10) -> None:
    rec = [p for p in cfg.get("recent", []) if p != path]
    cfg["recent"] = [path] + rec[: limit - 1]
    save(cfg)


def load_theme(cfg: Dict) -> Dict:
    """Theme pack in ~/.texlite/themes/<name>/theme.json (user-supplied; never bundled)."""
    name = cfg.get("theme") or "default"
    tdir = os.path.join(home_dir(), "themes", name)
    data = read_json(os.path.join(tdir, "theme.json"), {}) or {}
    mascot = {}
    for state, fname in (data.get("mascot") or {}).items():
        if isinstance(fname, str) and os.path.isfile(os.path.join(tdir, fname)):
            mascot[state] = "/theme/" + fname
    return {"name": name, "dir": tdir, "colors": data.get("colors") or {}, "mascot": mascot,
            "lines": data.get("lines") or {}}
