// main.js — boots the UI, owns top-bar state, compile flow and SSE wiring.
import { api, setApiHooks, connectEvents, local } from './api.js';
import { toast, showUnauthorized, workspaceDialog, basename } from './dialogs.js';
import { initEditor } from './editor.js';
import { initPdf } from './pdfview.js';
import { initTree } from './filetree.js';
import { initDiagnostics } from './diagnostics.js';
import { initAiPanel } from './aipanel.js';
import { initMascot } from './mascot.js';

const $ = (id) => document.getElementById(id);
const QUIET_TOOLS = new Set(['get_editor_context', 'workspace_info', 'get_log', 'get_diagnostics', 'compile', 'notify_user', 'reveal', 'resolve_annotation']);

const app = {
  state: null,
  config: { mode: 'classic' },
  theme: {},
  compiling: false,
  lastTake: 0,
  handledTake: 0,
  wsKey: null,
};
let authFailed = false;
const unauthorized = () => { authFailed = true; showUnauthorized(); };
setApiHooks({ unauthorized, error: (e) => toast(e.message || '出错了', 'error', 4200) });

app.unauthorized = unauthorized;
app.toast = toast;
app.openFile = (path, opts) => app.editor.open(path, opts);
app.compile = compile;
app.setConfig = setConfig;
app.onActiveFile = (path) => {
  if (app.tree) app.tree.setActive(path);
  if (app.ai) app.ai.onActiveFile(path);
};

const wsKeyOf = (st) => (st && st.workspace ? `${st.workspace.root}|${st.workspace.pid}` : null);

// ---------------- boot ----------------
async function boot() {
  let state;
  try {
    state = await api.state({ quiet: true });
  } catch (e) {
    if (!authFailed) {
      $('boot').replaceChildren(document.createTextNode('连不上本地 TeXLite 服务，请确认 texlite open 仍在运行，然后刷新页面。'));
    }
    return;
  }
  app.state = state;
  app.config = { ...state.config };
  app.theme = state.theme || {};

  app.mascot = initMascot(app, {
    box: $('mascot'), figure: $('mascot-figure'), bubble: $('mascot-bubble'),
    hideBtn: $('mascot-hide'), showBtn: $('mascot-show'), petals: $('petal-layer'),
  });
  app.editor = initEditor(app, {
    host: $('editor-host'), tabs: $('tabs'), empty: $('editor-empty'), binary: $('binary-view'), chip: $('change-chip'),
    conflict: $('conflict-bar'), conflictText: $('conflict-text'), keepMine: $('btn-keep-mine'), takeDisk: $('btn-take-disk'),
    statusPos: $('status-pos'), statusSave: $('status-save'),
  });
  app.pdf = initPdf(app, {
    scroll: $('pdf-scroll'), pages: $('pdf-pages'), empty: $('pdf-empty'), indicator: $('pdf-indicator'),
    zoomIn: $('pdf-zoom-in'), zoomOut: $('pdf-zoom-out'), zoomLabel: $('pdf-zoom'), fit: $('pdf-fit'),
    download: $('pdf-download'), finder: $('pdf-finder'),
  });
  app.tree = initTree(app, {
    tree: $('tree'), upload: $('upload-input'),
    btnNewFile: $('btn-new-file'), btnNewDir: $('btn-new-dir'), btnUpload: $('btn-upload'), btnRefresh: $('btn-refresh'),
  });
  app.diag = initDiagnostics(app, {
    panel: $('diag-panel'), head: $('diag-head'), counts: $('diag-counts'), summary: $('diag-summary'),
    list: $('diag-list'), toggle: $('diag-toggle'), log: $('diag-log'),
  });
  app.ai = initAiPanel(app, {
    conn: $('ai-conn'), mcpUrl: $('ai-mcp-url'), annotations: $('ai-annotations'), annCount: $('ann-count'),
    activity: $('ai-activity'), history: $('ai-history'), histFile: $('hist-file'),
    btnAnnotate: $('btn-annotate'), btnCopyPrompt: $('btn-copy-prompt'),
  });

  bindTopbar();
  bindLayout();
  bindGlobal();
  await applyWorkspace(state, true);
  $('boot').remove();
  connectEvents(handlers);
}

async function applyWorkspace(state, first = false) {
  app.state = state;
  app.wsKey = wsKeyOf(state);
  app.config = { ...state.config };
  app.theme = state.theme || {};
  applyThemeColors(app.theme.colors);
  if (!first) { app.editor.reset(); app.pdf.reset(); }
  document.title = `${state.workspace.name} · TeXLite`;
  const last = state.last_compile || null;
  app.lastTake = app.handledTake = last && last.take ? last.take : 0;
  setTake(app.lastTake);
  app.diag.setResult(last);
  app.editor.setDiagnostics(last ? last.diagnostics : []);
  if (state.pdf_sha) app.pdf.load(state.pdf_sha);
  app.ai.setSessions(state.mcp ? state.mcp.sessions : []);
  app.ai.setAnnotations(state.annotations || []);
  setRemote(state.remote);
  renderTopbar();
  applyMode();
  app.mascot.refreshTheme();
  await app.tree.refresh();
  const restored = await app.editor.restoreTabs();
  if (!restored && app.config.main) await app.openFile(app.config.main);
  if (!first) app.mascot.say(`切换到 ${state.workspace.name} 啦～`, 'happy');
}

function applyThemeColors(colors) {
  Object.entries(colors || {}).forEach(([k, v]) => {
    if (/^--[\w-]+$/.test(k) && typeof v === 'string') document.documentElement.style.setProperty(k, v);
  });
}

// ---------------- top bar ----------------
function renderTopbar() {
  const st = app.state;
  const cfg = app.config;
  $('ws-name').textContent = st.workspace.name;
  $('ws-btn').title = `${st.workspace.root}\n点击切换工作目录`;
  const mainSel = $('main-select');
  const files = [...new Set([cfg.main, ...(st.tex_files || [])].filter(Boolean))];
  mainSel.replaceChildren(...files.map((f) => new Option(f, f, false, f === cfg.main)));
  if (!files.length) mainSel.append(new Option('（无 .tex 文件）', '', true, true));
  const engSel = $('engine-select');
  const engines = st.engines && st.engines.length ? st.engines : [cfg.engine];
  engSel.replaceChildren(...engines.map((e) => new Option(e, e, false, e === cfg.engine)));
  $('auto-toggle').checked = !!cfg.auto_compile;
  document.querySelectorAll('#mode-seg button').forEach((b) => b.classList.toggle('active', b.dataset.mode === cfg.mode));
}

function bindTopbar() {
  $('ws-btn').addEventListener('click', async () => {
    const path = await workspaceDialog(app);
    if (!path) return;
    await app.editor.saveAll();
    let st;
    try { st = await api.openWorkspace(path); } catch (e) { return; }
    if (wsKeyOf(st) !== app.wsKey) await applyWorkspace(st);
  });
  $('main-select').addEventListener('change', (e) => { if (e.target.value) setConfig({ main: e.target.value }); });
  $('engine-select').addEventListener('change', (e) => setConfig({ engine: e.target.value }));
  $('auto-toggle').addEventListener('change', (e) => setConfig({ auto_compile: e.target.checked }));
  document.querySelectorAll('#mode-seg button').forEach((b) => b.addEventListener('click', () => {
    if (b.dataset.mode !== app.config.mode) setConfig({ mode: b.dataset.mode });
  }));
  $('compile-btn').addEventListener('click', () => compile());
  $('btn-locate').addEventListener('click', () => app.editor.syncToPdf());
  $('btn-annotate-quick').addEventListener('click', () => app.ai.annotate());
}

async function setConfig(patch) {
  try {
    onConfig(await api.setConfig(patch));
  } catch (e) {
    renderTopbar();
  }
}

function onConfig(cfg) {
  if (!cfg) return;
  const modeChanged = cfg.mode !== app.config.mode;
  app.config = { ...cfg };
  if (app.state) app.state.config = { ...cfg };
  renderTopbar();
  applyMode();
  app.tree.render();
  app.editor.renderTabs();
  if (modeChanged) app.mascot.say(cfg.mode === 'ai' ? 'AI 模式开启！在工作目录运行 claude 就能一起写啦 ✦' : '回到传统模式～', 'info');
}

function applyMode() {
  const ai = app.config.mode === 'ai';
  document.body.classList.toggle('mode-ai', ai);
  document.body.classList.toggle('mode-classic', !ai);
  const collapsed = ai && local.get('texlite.ai.collapsed', false);
  document.body.classList.toggle('ai-collapsed', collapsed);
  $('ai-expand').hidden = !collapsed;
  app.ai.setVisible(ai && !collapsed);
  requestAnimationFrame(() => app.editor.refresh());
}

function setRemote(r) {
  const dot = $('remote-dot');
  if (!r) return;
  dot.classList.toggle('ok', !!r.ok);
  dot.classList.toggle('bad', !r.ok);
  const name = (app.state && app.state.remote && app.state.remote.name) || '';
  dot.title = `远端 ${name}${r.via ? '（' + r.via + '）' : ''}：${r.ok ? '正常' : '不可达'}${r.message ? '\n' + r.message : ''}`;
  if (app.state && app.state.remote) Object.assign(app.state.remote, r);
}

function setTake(n) { $('take-chip').textContent = `Take ${n || 0}`; }

// ---------------- compile ----------------
function setCompiling(on, take) {
  app.compiling = on;
  $('compile-btn').classList.toggle('compiling', on);
  $('compile-label').textContent = on ? '拍摄中…' : 'Action!';
  if (on && take) setTake(take);
}

async function compile() {
  if (app.compiling) { app.mascot.say('还在拍上一条呢，稍等一下下～', 'info'); return; }
  const take = app.lastTake + 1;
  setCompiling(true, take);
  app.mascot.setState('compiling', { take });
  const saved = await app.editor.saveAll();
  if (!saved) {
    setCompiling(false);
    toast('有文件存在冲突，先处理冲突再编译吧', 'warn');
    app.mascot.setState('idle', {}, { say: false });
    return;
  }
  try {
    onCompileDone(await api.compile({}));
  } catch (e) {
    setCompiling(false);
    app.mascot.setState('error', { message: e.message });
  }
}

function onCompileStarted(ev) {
  const take = ev.take || app.lastTake + 1;
  const already = app.compiling;
  setCompiling(true, take);
  if (!already) app.mascot.setState('compiling', { take });
}

function onCompileDone(res) {
  if (!res) return;
  if (res.status === 'busy') { app.mascot.say('已有一条在拍了，等它结束～', 'info'); return; }
  if (res.take && res.take <= app.handledTake) { setCompiling(false); return; }
  if (res.take) app.handledTake = res.take;
  app.lastTake = Math.max(app.lastTake, res.take || 0);
  setCompiling(false);
  setTake(res.take || app.lastTake);
  if (app.state) app.state.last_compile = res;
  app.diag.setResult(res);
  app.editor.setDiagnostics(res.diagnostics || []);
  if (res.pdf_sha && res.pdf_sha !== app.pdf.currentSha()) {
    if (app.state) app.state.pdf_sha = res.pdf_sha;
    app.pdf.load(res.pdf_sha);
  }
  if (res.status === 'ok') {
    app.mascot.setState('success', { pages: res.pages, duration: typeof res.duration === 'number' ? res.duration.toFixed(1) : null, take: res.take });
    app.mascot.celebrate();
  } else if (res.status === 'error') {
    const d = (res.diagnostics || []).find((x) => x.severity === 'error') || null;
    app.mascot.setState('error', { file: d && d.file ? basename(d.file) : null, line: d && d.line, message: (d && d.message) || res.message || '编译失败了' });
  } else if (res.status === 'timeout') {
    app.mascot.setState('error', { message: '编译超时了…是不是有死循环？' });
  } else if (res.status === 'unreachable') {
    app.mascot.setState('error', { message: res.message || '远端连不上了' });
    setRemote({ ok: false, message: res.message || '' });
  }
}

// ---------------- SSE ----------------
let treeTimer = null;
function scheduleTree() {
  clearTimeout(treeTimer);
  treeTimer = setTimeout(async () => {
    app.tree.refresh();
    try {
      const st = await api.state({ quiet: true });
      if (wsKeyOf(st) === app.wsKey) { app.state.tex_files = st.tex_files; renderTopbar(); }
    } catch (e) { /* ignore */ }
  }, 300);
}

let dropped = false;
async function resync() {
  let st;
  try { st = await api.state({ quiet: true }); } catch (e) { return; }
  if (wsKeyOf(st) !== app.wsKey) { await applyWorkspace(st); return; }
  app.state.tex_files = st.tex_files;
  onConfig(st.config);
  setRemote(st.remote);
  app.ai.setSessions(st.mcp ? st.mcp.sessions : []);
  app.ai.setAnnotations(st.annotations || []);
  if (st.last_compile && (st.last_compile.take || 0) > app.handledTake) onCompileDone(st.last_compile);
  app.tree.refresh();
}

const handlers = {
  onOpen: () => { if (dropped) { dropped = false; resync(); } },
  onDrop: () => { dropped = true; },
  file_changed: (ev) => {
    app.editor.onFileChanged(ev);
    app.ai.onFileChanged(ev);
    if (ev.source === 'claude' && ev.kind !== 'removed') app.mascot.setState('claude', { file: basename(ev.path) });
    if (ev.kind !== 'modified') scheduleTree();
  },
  tree_changed: () => scheduleTree(),
  compile_started: (ev) => onCompileStarted(ev),
  compile_done: (res) => onCompileDone(res),
  server_status: (s) => setRemote(s),
  config_changed: (cfg) => onConfig(cfg),
  workspace_changed: (st) => { if (wsKeyOf(st) !== app.wsKey) applyWorkspace(st); },
  mcp_session: (d) => app.ai.setSessions(d.sessions || []),
  mcp_activity: (a) => {
    app.ai.addActivity(a);
    if (app.config.mode === 'ai' && a.tool !== 'compile') app.mascot.setState('claude', { tool: a.tool }, { say: !QUIET_TOOLS.has(a.tool) });
  },
  reveal: async (r) => {
    if (r.file) await app.openFile(r.file, { line: r.line || 1, flash: true });
    if (r.pdf) app.pdf.showRect(r.pdf);
  },
  notify: (n) => {
    const text = (n.from === 'claude' ? 'Claude：' : '') + (n.message || '');
    if (app.mascot.isHidden()) toast(text, n.mood === 'error' ? 'error' : n.mood === 'warn' ? 'warn' : n.mood === 'happy' ? 'ok' : 'info', 5000);
    else app.mascot.notify(text, n.mood || 'info');
  },
  annotations: (d) => app.ai.setAnnotations(d.annotations || []),
};

// ---------------- layout & global ----------------
function bindLayout() {
  const ws = $('workspace');
  const div = $('film-divider');
  const applySplit = (f) => {
    ws.style.setProperty('--ed', f + 'fr');
    ws.style.setProperty('--pdf', 1 - f + 'fr');
  };
  let split = local.get('texlite.split', 0.5);
  applySplit(split);
  div.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    div.setPointerCapture(e.pointerId);
    document.body.classList.add('dragging');
    const left = $('editor-pane').getBoundingClientRect().left;
    const right = $('pdf-pane').getBoundingClientRect().right;
    let raf = 0;
    const move = (ev) => {
      split = Math.min(0.8, Math.max(0.2, (ev.clientX - left) / Math.max(1, right - left)));
      applySplit(split);
      if (!raf) raf = requestAnimationFrame(() => { raf = 0; app.editor.refresh(); });
    };
    const up = () => {
      div.removeEventListener('pointermove', move);
      div.removeEventListener('pointerup', up);
      document.body.classList.remove('dragging');
      local.set('texlite.split', split);
      app.editor.refresh();
    };
    div.addEventListener('pointermove', move);
    div.addEventListener('pointerup', up);
  });
  div.addEventListener('dblclick', () => { split = 0.5; applySplit(split); local.set('texlite.split', split); app.editor.refresh(); });

  $('ai-collapse').addEventListener('click', () => { local.set('texlite.ai.collapsed', true); applyMode(); });
  $('ai-expand').addEventListener('click', () => { local.set('texlite.ai.collapsed', false); applyMode(); });
}

function bindGlobal() {
  document.addEventListener('keydown', (e) => {
    if (e.defaultPrevented) return;
    const mod = e.metaKey || e.ctrlKey;
    if (mod && (e.key === 's' || e.key === 'S')) { e.preventDefault(); app.editor.save(true); }
    else if (mod && e.key === 'Enter') { e.preventDefault(); compile(); }
  });
  window.addEventListener('beforeunload', (e) => {
    if (app.editor && app.editor.isDirtyAny()) { e.preventDefault(); e.returnValue = ''; }
  });
  const inTree = (e) => e.target && e.target.closest && e.target.closest('#tree');
  window.addEventListener('dragover', (e) => { if (!inTree(e)) e.preventDefault(); });
  window.addEventListener('drop', (e) => {
    if (inTree(e)) return;
    e.preventDefault();
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) toast('把文件拖到左侧文件树即可添加 ✿', 'info');
  });
}

boot();
