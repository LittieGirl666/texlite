// api.js — fetch wrapper for the local daemon (docs/API.md), SSE helper, small utilities.
const enc = encodeURIComponent;

export class ApiError extends Error {
  constructor(status, code, message, body) {
    super(message || code);
    this.status = status;
    this.code = code;
    this.body = body;
  }
}

const hooks = { unauthorized: null, error: null };
export function setApiHooks(h) { Object.assign(hooks, h); }

async function request(method, url, opts = {}) {
  const init = { method, credentials: 'same-origin', headers: {} };
  if (opts.json !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opts.json);
  } else if (opts.body !== undefined) {
    init.headers['Content-Type'] = opts.contentType || 'application/octet-stream';
    init.body = opts.body;
  }
  let res;
  try {
    res = await fetch(url, init);
  } catch (e) {
    const err = new ApiError(0, 'network', '连不上本地 TeXLite 服务（texlite open 还在运行吗？）');
    if (!opts.quiet && hooks.error) hooks.error(err);
    throw err;
  }
  if (res.status === 401) {
    if (hooks.unauthorized) hooks.unauthorized();
    throw new ApiError(401, 'unauthorized', '未授权');
  }
  let data = null;
  const ct = res.headers.get('Content-Type') || '';
  if (opts.text) data = await res.text();
  else if (ct.includes('json')) { try { data = await res.json(); } catch (e) { data = null; } }
  else data = await res.text();
  if (!res.ok) {
    const body = data && typeof data === 'object' ? data : null;
    const msg = (body && (body.message || body.error)) || (typeof data === 'string' && data.slice(0, 200)) || res.statusText;
    const err = new ApiError(res.status, (body && body.error) || 'http_' + res.status, msg, body);
    const silent = opts.quiet || (opts.expect && opts.expect.includes(res.status));
    if (!silent && hooks.error) hooks.error(err);
    throw err;
  }
  return data;
}

export const api = {
  state: (o = {}) => request('GET', '/api/state', o),
  setConfig: (patch) => request('PUT', '/api/config', { json: patch }),
  tree: () => request('GET', '/api/fs/tree'),
  readFile: (p, o = {}) => request('GET', '/api/fs/file?path=' + enc(p), o),
  rawUrl: (p) => '/api/fs/raw?path=' + enc(p),
  writeFile: (p, content, baseSha) => request('PUT', '/api/fs/file?path=' + enc(p), { json: { content, base_sha: baseSha || null }, expect: [409] }),
  upload: (p, blob) => request('PUT', '/api/fs/upload?path=' + enc(p), { body: blob, contentType: (blob && blob.type) || 'application/octet-stream' }),
  newPath: (path, kind) => request('POST', '/api/fs/new', { json: { path, kind } }),
  rename: (from, to) => request('POST', '/api/fs/rename', { json: { from, to } }),
  remove: (path) => request('POST', '/api/fs/delete', { json: { path } }),
  browse: (path) => request('GET', '/api/fs/browse' + (path ? '?path=' + enc(path) : '')),
  openWorkspace: (path) => request('POST', '/api/workspace/open', { json: { path } }),
  revealInFinder: (path) => request('POST', '/api/reveal-in-finder', { json: path ? { path } : {} }),
  compile: (opts = {}) => request('POST', '/api/compile', { json: opts }),
  pdfUrl: (sha) => '/api/pdf?v=' + enc(sha || String(Date.now())),
  log: () => request('GET', '/api/log', { text: true }),
  synctexView: (file, line, col) => request('GET', `/api/synctex/view?file=${enc(file)}&line=${line}&col=${col || 0}`, { quiet: true }),
  synctexEdit: (page, x, y) => request('GET', `/api/synctex/edit?page=${page}&x=${x.toFixed(2)}&y=${y.toFixed(2)}`, { quiet: true }),
  editorContext: (ctx) => request('POST', '/api/editor/context', { json: ctx, quiet: true }),
  annotations: () => request('GET', '/api/annotations'),
  addAnnotation: (a) => request('POST', '/api/annotations', { json: a }),
  deleteAnnotation: (id) => request('POST', '/api/annotations/delete', { json: { id } }),
  history: (p) => request('GET', '/api/history?path=' + enc(p), { quiet: true }),
  historyItem: (p, id) => request('GET', `/api/history/item?path=${enc(p)}&id=${enc(id)}`),
  restore: (p, id) => request('POST', '/api/history/restore', { json: { path: p, id } }),
  mcpConfig: () => request('GET', '/api/mcp-config'),
  writeMcpConfig: () => request('POST', '/api/mcp-config/write', { json: {} }),
};

const EVENTS = ['hello', 'file_changed', 'tree_changed', 'compile_started', 'compile_done', 'server_status',
  'config_changed', 'workspace_changed', 'mcp_session', 'mcp_activity', 'reveal', 'notify', 'annotations'];

// EventSource with our own exponential-backoff reconnect.
export function connectEvents(handlers) {
  let es = null;
  let delay = 1000;
  let stopped = false;
  let timer = null;
  const open = () => {
    es = new EventSource('/api/events');
    es.onopen = () => { delay = 1000; if (handlers.onOpen) handlers.onOpen(); };
    EVENTS.forEach((name) => es.addEventListener(name, (ev) => {
      let data = {};
      try { data = JSON.parse(ev.data || '{}'); } catch (e) { /* ignore malformed */ }
      const fn = handlers[name];
      if (fn) { try { fn(data); } catch (e) { console.error('[sse]', name, e); } }
    }));
    es.onerror = () => {
      if (es) es.close();
      es = null;
      if (handlers.onDrop) handlers.onDrop();
      if (!stopped) { timer = setTimeout(open, delay); delay = Math.min(delay * 2, 15000); }
    };
  };
  open();
  return { close() { stopped = true; clearTimeout(timer); if (es) es.close(); } };
}

export async function sha256Hex(text) {
  try {
    const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
    return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, '0')).join('');
  } catch (e) {
    return null;
  }
}

// localStorage for UI conveniences only; every access may throw (private mode, blocked storage).
export const local = {
  get(key, fallback) {
    try { const v = localStorage.getItem(key); return v == null ? fallback : JSON.parse(v); } catch (e) { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* ignore */ }
  },
};
