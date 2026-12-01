# TeXLite local daemon API (browser ⇄ `texlite open`)

The daemon listens on `127.0.0.1:<port>` (default 8765) and serves `texlite/client/web/` at `/`
(`/index.html`, `/css/…`, `/js/…`, `/img/…`, `/vendor/…`). Static files need no auth.

**Auth**: open `http://127.0.0.1:8765/?t=<token>`. The daemon sets the cookie `texlite_t`
(HttpOnly, SameSite=Strict) and redirects to `/`. All `/api/*` calls are same-origin `fetch`
and carry the cookie automatically. Requests with a foreign `Origin` header are rejected (403).
A 401 from any `/api/*` call means "open the URL printed in the terminal".

Conventions: JSON bodies use `Content-Type: application/json`. Errors return
`{"error": "<code>", "message": "<human text>"}` with a 4xx/5xx status.
**Line numbers are 1-based, `ch` columns are 0-based** everywhere.
Paths are workspace-relative POSIX paths (`sections/intro.tex`).

## State and config

`GET /api/state` →
```json
{
  "version": "0.1.0",
  "workspace": {"root": "/Users/me/paper", "name": "paper", "pid": "a1b2…"},
  "config": {"main": "main.tex", "engine": "pdflatex", "auto_compile": true, "mode": "classic"},
  "engines": ["pdflatex", "xelatex", "lualatex"],
  "tex_files": ["main.tex", "sections/intro.tex"],
  "remote": {"name": "local", "ok": true, "message": "", "via": "direct|ssh"},
  "last_compile": null,
  "pdf_sha": null,
  "mcp": {"url": "http://127.0.0.1:8765/mcp", "sessions": []},
  "annotations": [],
  "home": "/Users/me",
  "recent": ["/Users/me/paper"],
  "theme": {"name": "default", "colors": {}, "mascot": {}, "lines": {}}
}
```
- `mode` is `"classic"` or `"ai"`. `engine` is one of `engines`.
- `last_compile` is a **CompileResult** (below) or null.
- `mcp.sessions[]`: `{"id", "client": "claude-code", "version": "2.1.333", "created": ts, "last_seen": ts, "last_tool": "compile"|null}` (ts = unix seconds, float).
- `theme.colors`: map of CSS custom properties to override (e.g. `{"--primary": "#f48fb1"}`).
  `theme.mascot`: map state → image URL (`/theme/idle.png`); when a state has an image, show it
  instead of the SVG for that state. `theme.lines`: map state → list of speech lines overriding defaults.
  States: `idle`, `compiling`, `success`, `error`, `claude`.

`PUT /api/config` body: any subset of `{"main", "engine", "auto_compile", "mode"}` → the full `config`.
Also broadcast as SSE `config_changed`.

## Files

| Call | Body / query | Result |
|---|---|---|
| `GET /api/fs/tree` | | `{"tree": [Node]}`; Node = `{"name","path","type":"dir","children":[Node]}` or `{"name","path","type":"file","size"}`; dirs first, alphabetical |
| `GET /api/fs/file?path=P` | | text: `{"path","content","sha","binary":false}`; binary: `{"path","binary":true,"size","sha"}` |
| `GET /api/fs/raw?path=P` | | raw bytes with a guessed Content-Type (for image preview) |
| `PUT /api/fs/file?path=P` | `{"content": str, "base_sha": str\|null}` | 200 `{"sha"}`; 409 `{"error":"conflict","sha","content"}` when the disk sha ≠ `base_sha` |
| `PUT /api/fs/upload?path=P` | raw file bytes (any type) | `{"path","sha"}`; creates parent dirs, overwrites |
| `POST /api/fs/new` | `{"path", "kind": "file"\|"dir"}` | `{"path"}`; 409 if it exists |
| `POST /api/fs/rename` | `{"from", "to"}` | `{"path"}` |
| `POST /api/fs/delete` | `{"path"}` | `{"ok": true}` (directories recursively) |
| `GET /api/fs/browse?path=DIR` | DIR absolute, under `$HOME`; omitted = home | `{"path","parent"(null at home),"has_tex","dirs":[{"name","path","has_tex"}]}` |
| `POST /api/workspace/open` | `{"path"}` absolute dir | same object as `GET /api/state` (also SSE `workspace_changed`) |
| `POST /api/reveal-in-finder` | `{"path"?}` (default: compiled PDF) | `{"ok": true}` |

## Compile, PDF, SyncTeX

`POST /api/compile` body `{"main"?, "engine"?}` → **CompileResult** (blocks until done):
```json
{
  "status": "ok|error|timeout|unreachable|busy",
  "take": 12, "reason": "user|auto|mcp",
  "duration": 1.83, "pages": 12, "pdf_sha": "…", "stale": false,
  "main": "main.tex", "engine": "pdflatex",
  "diagnostics": [{"file": "main.tex", "line": 42, "severity": "error|warning|badbox",
                   "message": "Undefined control sequence \\foo", "external": false}],
  "counts": {"error": 1, "warning": 3, "badbox": 2},
  "log_tail": "…last ~40 log lines…",
  "message": "human summary, e.g. remote unreachable reason",
  "finished_at": 1764470000.5
}
```
- `external: true` = the file is outside the workspace (e.g. a system .sty); not clickable.
- `line` may be null.
- `pdf_sha` may be set even when `status` is `error` (TeX produced a PDF anyway); `stale: true` means
  the PDF is from an earlier successful run.

`GET /api/pdf` → `application/pdf` of the latest compiled PDF (404 if none). Use `/api/pdf?v=<pdf_sha>` to bust caches.
`GET /api/log` → `text/plain` full TeX log of the latest compile.
`GET /api/synctex/view?file=F&line=L&col=C` → `{"page","x","y","w","h"}` — rectangle in PDF points
(1/72 in), origin at the **top-left** of the page; 404 if no match.
`GET /api/synctex/edit?page=N&x=X&y=Y` (PDF points, top-left origin) → `{"file","line","column"}`; 404 if no match.

## Editor context, annotations, history (AI mode)

`POST /api/editor/context` body (send debounced ~300 ms on cursor/selection/tab change):
```json
{"file": "main.tex", "cursor": {"line": 10, "ch": 4},
 "selection": {"from": {"line": 10, "ch": 0}, "to": {"line": 12, "ch": 5}, "text": "…"} ,
 "open_tabs": ["main.tex", "refs.bib"], "dirty": []}
```
`selection` is null when empty. → `{"ok": true}`.

Annotation = `{"id","file","from":{"line","ch"},"to":{"line","ch"},"text","note","status":"open|done","reply":null|str,"created":ts}`
- `GET /api/annotations` → `{"annotations": [Annotation]}`
- `POST /api/annotations` body `{"file","from","to","text","note"}` → Annotation
- `POST /api/annotations/delete` body `{"id"}` → `{"ok": true}`
- changes broadcast as SSE `annotations` with the full list.

History item = `{"id","ts","source":"user|claude|external|restore","sha","size"}`
- `GET /api/history?path=P` → `{"items": [Item]}` (newest first)
- `GET /api/history/item?path=P&id=ID` → `{"content"}`
- `POST /api/history/restore` body `{"path","id"}` → `{"sha"}` (writes the file; SSE `file_changed` with source `restore` follows)

`GET /api/mcp-config` → `{"url","mcp_json": "<.mcp.json text>","claude_cmd": "claude mcp add …","written": bool}`
`POST /api/mcp-config/write` → `{"path"}` (writes `<workspace>/.mcp.json`).

## Server-sent events: `GET /api/events`

`EventSource('/api/events')`. Each message has `event: <name>` and `data: <JSON>`.

| event | data |
|---|---|
| `hello` | `{}` (on connect) |
| `file_changed` | `{"path","kind":"modified\|added\|removed","source":"user\|claude\|external\|restore","sha"}` — `user` = saved from this UI |
| `tree_changed` | `{}` |
| `compile_started` | `{"take","reason"}` |
| `compile_done` | CompileResult |
| `server_status` | `{"ok","message"}` |
| `config_changed` | config |
| `workspace_changed` | state (as `GET /api/state`) |
| `mcp_session` | `{"sessions": [...]}` |
| `mcp_activity` | `{"ts","tool","args":"short summary","ok":bool,"ms"}` |
| `reveal` | `{"file","line","pdf":{"page","x","y","w","h"}\|null}` — jump editor (and PDF) there and flash-highlight |
| `notify` | `{"message","mood":"happy\|info\|warn\|error","from":"claude\|system"}` — mascot speech bubble/toast |
| `annotations` | `{"annotations": [...]}` |

A heartbeat comment line is sent every 15 s.

## MCP endpoint

`POST /mcp` (JSON-RPC, MCP Streamable HTTP, `Authorization: Bearer <token>`), not used by the browser.
See `texlite/client/mcp.py`.
