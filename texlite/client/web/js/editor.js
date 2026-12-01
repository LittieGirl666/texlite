// editor.js — one CodeMirror 5 instance, one CodeMirror.Doc per tab, autosave with base_sha,
// conflict bar, diagnostics gutter, external-change highlight, editor-context reporting, SyncTeX.
import { api, sha256Hex, local } from './api.js';
import { h, toast, basename, fmtSize, confirmDialog } from './dialogs.js';
import { changedLines } from './diff.js';

const IMG_EXT = /\.(png|jpe?g|gif|svg|webp|bmp)$/i;
const TEX_EXT = /\.(tex|sty|cls|ltx|bbl|bib|dtx|ins|tikz)$/i;
const SEV_RANK = { error: 3, warning: 2, badbox: 1 };
const SEV_LABEL = { error: '错误', warning: '警告', badbox: '排版' };
const SRC_LABEL = { claude: 'Claude', external: '外部程序', restore: '历史恢复', user: '另一个窗口' };

export function initEditor(app, els) {
  const tabs = new Map();
  let active = null;
  let diags = [];
  let marked = [];
  let ctxTimer = null;
  let chipTimer = null;
  const emptyDoc = CodeMirror.Doc('', 'stex');

  const cm = CodeMirror(els.host, {
    value: emptyDoc,
    theme: 'sakura',
    lineNumbers: true,
    lineWrapping: true,
    styleActiveLine: true,
    matchBrackets: true,
    indentUnit: 2,
    tabSize: 2,
    gutters: ['tl-diag', 'CodeMirror-linenumbers'],
    extraKeys: {
      'Cmd-S': () => saveActive(true), 'Ctrl-S': () => saveActive(true),
      'Cmd-Enter': () => app.compile(), 'Ctrl-Enter': () => app.compile(),
      'Cmd-J': () => syncToPdf(), 'Ctrl-J': () => syncToPdf(),
      'Cmd-/': toggleComment, 'Ctrl-/': toggleComment,
    },
  });
  cm.on('cursorActivity', () => { reportContext(); updateStatus(); });

  const modeFor = (path) => (TEX_EXT.test(path) ? 'stex' : 'text/plain');
  const isDirty = (t) => !!(t && t.doc && !t.doc.isClean(t.savedGen));

  function newTab(path, data) {
    const tab = { path, sha: data.sha, binary: !!data.binary, size: data.size || 0, doc: null, savedGen: 0,
      saving: false, again: false, timer: null, conflict: null, pending: new Set(), wasDirty: false, applying: false, scroll: null };
    if (!tab.binary) {
      tab.doc = CodeMirror.Doc(data.content || '', modeFor(path));
      tab.savedGen = tab.doc.changeGeneration();
      tab.doc.on('change', () => onDocChange(tab));
    }
    return tab;
  }

  async function open(path, opts = {}) {
    let tab = tabs.get(path);
    if (!tab) {
      let data;
      try { data = await api.readFile(path, { quiet: !!opts.quiet }); } catch (e) { return null; }
      tab = tabs.get(path) || newTab(path, data);
      tabs.set(path, tab);
    }
    if (opts.background) { renderTabs(); return tab; }
    activate(path);
    if (opts.line && tab.doc) jump(opts.line, opts.ch || 0, opts.flash !== false);
    persistTabs();
    return tab;
  }

  function activate(path) {
    const tab = tabs.get(path);
    if (!tab) return;
    if (active && active !== tab && active.doc) active.scroll = cm.getScrollInfo();
    active = tab;
    els.empty.hidden = true;
    if (tab.binary) {
      cm.swapDoc(emptyDoc);
      showBinary(tab);
    } else {
      els.binary.hidden = true;
      cm.swapDoc(tab.doc);
      if (tab.scroll) cm.scrollTo(tab.scroll.left, tab.scroll.top);
      requestAnimationFrame(() => cm.refresh());
    }
    renderTabs();
    renderMarkers();
    renderConflict();
    updateStatus();
    persistTabs();
    if (app.onActiveFile) app.onActiveFile(path);
    reportContext();
  }

  function showEmpty() {
    active = null;
    cm.swapDoc(emptyDoc);
    els.binary.hidden = true;
    els.empty.hidden = false;
    renderConflict();
    updateStatus();
    if (app.onActiveFile) app.onActiveFile(null);
  }

  function showBinary(tab) {
    const isImg = IMG_EXT.test(tab.path);
    els.binary.replaceChildren(h('div', { class: 'binary-card' },
      isImg ? h('img', { class: 'binary-img', src: api.rawUrl(tab.path) + '&v=' + String(tab.sha || '').slice(0, 10), alt: tab.path }) : h('div', { class: 'binary-icon' }, '📦'),
      h('div', { class: 'binary-name' }, tab.path),
      h('div', { class: 'binary-meta' }, `${fmtSize(tab.size)} · 二进制文件，不能在这里编辑`)));
    els.binary.hidden = false;
  }

  function renderTabs() {
    const main = app.config && app.config.main;
    els.tabs.replaceChildren(...[...tabs.values()].map((t) => h('div', {
      class: 'tab' + (t === active ? ' active' : '') + (isDirty(t) ? ' dirty' : '') + (t.conflict ? ' conflict' : ''),
      title: t.path + (t.path === main ? '（主文件）' : ''),
      onclick: () => activate(t.path),
      onauxclick: (e) => { if (e.button === 1) close(t.path); },
    }, h('span', {}, (t.path === main ? '★ ' : '') + basename(t.path)), h('span', { class: 'tab-dot' }),
    h('button', { class: 'tab-x', title: '关闭', onclick: (e) => { e.stopPropagation(); close(t.path); } }, '×'))));
    const el = els.tabs.querySelector('.tab.active');
    if (el) el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }

  function updateDirty(tab) {
    const d = isDirty(tab);
    if (d !== tab.wasDirty) { tab.wasDirty = d; renderTabs(); }
    if (tab === active) updateStatus();
  }

  function onDocChange(tab) {
    if (tab.applying) return;
    updateDirty(tab);
    if (isDirty(tab) && !tab.conflict) scheduleSave(tab);
  }

  function scheduleSave(tab) {
    clearTimeout(tab.timer);
    tab.timer = setTimeout(() => save(tab), app.config && app.config.mode === 'ai' ? 500 : 1000);
  }

  function save(tab, { force = false } = {}) {
    if (!tab || !tab.doc) return Promise.resolve(true);
    if (tab.conflict && !force) return Promise.resolve(false);
    clearTimeout(tab.timer);
    tab.timer = null;
    if (!force && !isDirty(tab)) return Promise.resolve(true);
    if (tab.saving) { tab.again = true; return tab.savingPromise; }
    tab.saving = true;
    updateStatus();
    tab.savingPromise = (async () => {
      const content = tab.doc.getValue();
      const gen = tab.doc.changeGeneration();
      const sha = await sha256Hex(content);
      if (sha) tab.pending.add(sha);
      try {
        const res = await api.writeFile(tab.path, content, tab.sha);
        tab.sha = res.sha;
        tab.savedGen = gen;
        return true;
      } catch (e) {
        if (e.status === 409 && e.body) {
          tab.conflict = { sha: e.body.sha, content: e.body.content, source: 'external' };
          if (tab === active) renderConflict();
          renderTabs();
        }
        return false;
      } finally {
        tab.saving = false;
        if (tab.pending.size > 20) tab.pending = new Set([...tab.pending].slice(-10));
        updateDirty(tab);
        if (tab.again) { tab.again = false; if (isDirty(tab) && !tab.conflict) scheduleSave(tab); }
      }
    })();
    return tab.savingPromise;
  }

  async function saveActive(manual) {
    if (!active || !active.doc) return true;
    const ok = await save(active, { force: false });
    if (manual && ok) flashStatus('已保存 ✓');
    return ok;
  }

  async function saveAll() {
    const results = await Promise.all([...tabs.values()].map((t) => save(t)));
    return results.every(Boolean);
  }

  async function close(path) {
    const tab = tabs.get(path);
    if (!tab) return;
    if (tab.conflict) {
      const ok = await confirmDialog('关闭标签', `${basename(path)} 有未解决的冲突，关闭会丢弃这里未保存的内容。`, { okLabel: '丢弃并关闭', danger: true });
      if (!ok) return;
    } else if (isDirty(tab)) {
      await save(tab);
    }
    forceClose(path);
  }

  function forceClose(path) {
    const tab = tabs.get(path);
    if (!tab) return;
    clearTimeout(tab.timer);
    tabs.delete(path);
    if (active === tab) {
      active = null;
      const rest = [...tabs.keys()];
      if (rest.length) activate(rest[rest.length - 1]); else showEmpty();
    }
    renderTabs();
    persistTabs();
  }

  function jump(line, ch = 0, flash = true) {
    if (!active || !active.doc) return;
    const l = Math.max(0, Math.min(cm.lineCount() - 1, (line || 1) - 1));
    cm.setCursor({ line: l, ch: ch || 0 });
    cm.scrollIntoView({ line: l, ch: ch || 0 }, Math.round(cm.getScrollInfo().clientHeight / 3));
    cm.focus();
    if (flash) flashLines(active.doc, [l], 'tl-flash-line', 1600);
  }

  function flashLines(doc, lines, cls, ms) {
    const handles = lines.slice(0, 400).filter((l) => l < doc.lineCount()).map((l) => doc.addLineClass(l, 'background', cls));
    setTimeout(() => handles.forEach((hd) => doc.removeLineClass(hd, 'background', cls)), ms);
  }

  function setDiagnostics(list) { diags = list || []; renderMarkers(); }

  function renderMarkers() {
    marked.forEach((m) => m.doc.removeLineClass(m.handle, 'background', 'tl-line-error'));
    marked = [];
    cm.clearGutter('tl-diag');
    if (!active || !active.doc) return;
    const doc = active.doc;
    const byLine = new Map();
    diags.forEach((d) => {
      if (d.file !== active.path || !d.line || d.external) return;
      const k = d.line - 1;
      if (k >= doc.lineCount()) return;
      if (!byLine.has(k)) byLine.set(k, []);
      byLine.get(k).push(d);
    });
    byLine.forEach((arr, line) => {
      arr.sort((x, y) => (SEV_RANK[y.severity] || 0) - (SEV_RANK[x.severity] || 0));
      const sev = arr[0].severity;
      const title = arr.map((d) => `[${SEV_LABEL[d.severity] || d.severity}] ${d.message}`).join('\n');
      cm.setGutterMarker(line, 'tl-diag', h('span', { class: `tl-mark tl-mark-${sev}`, title }, sev === 'error' ? '✕' : sev === 'warning' ? '!' : '~'));
      if (sev === 'error') marked.push({ doc, handle: doc.addLineClass(line, 'background', 'tl-line-error') });
    });
  }

  async function onFileChanged(ev) {
    const tab = tabs.get(ev.path);
    if (!tab) return;
    if (ev.kind === 'removed') {
      if (!isDirty(tab)) { toast(`${basename(ev.path)} 已被删除`, 'warn'); forceClose(ev.path); }
      return;
    }
    if (ev.sha && (ev.sha === tab.sha || tab.pending.has(ev.sha))) return;
    if (ev.source === 'user' && tab.saving) return; // echo of our own in-flight save
    let data;
    try { data = await api.readFile(ev.path, { quiet: true }); } catch (e) { return; }
    if (data.sha === tab.sha || tab.pending.has(data.sha)) return;
    if (tab.binary || data.binary) {
      tab.sha = data.sha; tab.size = data.size || tab.size;
      if (tab === active && tab.binary) showBinary(tab);
      return;
    }
    if (isDirty(tab) || tab.saving) {
      tab.conflict = { sha: data.sha, content: data.content, source: ev.source };
      clearTimeout(tab.timer);
      if (tab === active) renderConflict();
      renderTabs();
      return;
    }
    applyContent(tab, data.content, data.sha, ev.source);
  }

  function applyContent(tab, content, sha, source) {
    const old = tab.doc.getValue();
    const isActive = tab === active;
    const scroll = isActive ? cm.getScrollInfo() : null;
    const cursor = tab.doc.getCursor();
    tab.applying = true;
    tab.doc.setValue(content);
    tab.doc.setCursor(cursor);
    tab.applying = false;
    if (isActive && scroll) cm.scrollTo(scroll.left, scroll.top);
    tab.sha = sha;
    tab.savedGen = tab.doc.changeGeneration();
    tab.conflict = null;
    const changed = changedLines(old, content);
    if (changed.length) flashLines(tab.doc, changed, 'tl-changed-line', 4000);
    if (isActive) { renderMarkers(); renderConflict(); showChangeChip(source, changed.length); }
    updateDirty(tab);
    renderTabs();
  }

  function showChangeChip(source, n) {
    const who = source === 'claude' ? '✿ Claude 修改了' : source === 'restore' ? '↺ 已恢复历史版本，变化' : '✎ 外部修改了';
    els.chip.textContent = n ? `${who} ${n} 行` : (source === 'claude' ? '✿ Claude 修改了此文件' : '✎ 文件已更新');
    els.chip.hidden = false;
    clearTimeout(chipTimer);
    chipTimer = setTimeout(() => { els.chip.hidden = true; }, 4000);
  }

  function renderConflict() {
    const c = active && active.conflict;
    els.conflict.hidden = !c;
    if (c) els.conflictText.textContent = `磁盘上的 ${basename(active.path)} 被${SRC_LABEL[c.source] || '外部程序'}修改了，而这里还有未保存的内容。`;
  }

  els.keepMine.addEventListener('click', () => {
    const tab = active;
    if (!tab || !tab.conflict) return;
    tab.sha = tab.conflict.sha;
    tab.conflict = null;
    renderConflict();
    save(tab, { force: true });
  });
  els.takeDisk.addEventListener('click', () => {
    const tab = active;
    if (!tab || !tab.conflict) return;
    const c = tab.conflict;
    applyContent(tab, c.content, c.sha, c.source);
  });

  function updateStatus() {
    if (!active) { els.statusPos.textContent = '—'; els.statusSave.textContent = ''; return; }
    if (active.doc) {
      const c = active.doc.getCursor();
      els.statusPos.textContent = `${active.path} · 行 ${c.line + 1}，列 ${c.ch + 1}`;
    } else {
      els.statusPos.textContent = active.path;
    }
    els.statusSave.textContent = active.conflict ? '⚠ 冲突' : active.saving ? '保存中…' : isDirty(active) ? '● 未保存' : '已保存';
  }
  let statusTimer = null;
  function flashStatus(text) {
    els.statusSave.textContent = text;
    clearTimeout(statusTimer);
    statusTimer = setTimeout(updateStatus, 1500);
  }

  function reportContext() {
    clearTimeout(ctxTimer);
    ctxTimer = setTimeout(sendContext, 300);
  }
  function sendContext() {
    if (!active) return;
    const payload = {
      file: active.path,
      cursor: { line: 1, ch: 0 },
      selection: null,
      open_tabs: [...tabs.keys()],
      dirty: [...tabs.values()].filter(isDirty).map((t) => t.path),
    };
    if (active.doc) {
      const doc = active.doc;
      const c = doc.getCursor();
      payload.cursor = { line: c.line + 1, ch: c.ch };
      if (doc.somethingSelected()) {
        const f = doc.getCursor('from');
        const t = doc.getCursor('to');
        payload.selection = { from: { line: f.line + 1, ch: f.ch }, to: { line: t.line + 1, ch: t.ch }, text: doc.getSelection().slice(0, 20000) };
      }
    }
    api.editorContext(payload).catch(() => {});
  }

  function getSelectionInfo() {
    if (!active || !active.doc) return null;
    const doc = active.doc;
    if (doc.somethingSelected()) {
      const f = doc.getCursor('from');
      const t = doc.getCursor('to');
      return { file: active.path, from: { line: f.line + 1, ch: f.ch }, to: { line: t.line + 1, ch: t.ch }, text: doc.getSelection() };
    }
    const c = doc.getCursor();
    const text = doc.getLine(c.line);
    return { file: active.path, from: { line: c.line + 1, ch: 0 }, to: { line: c.line + 1, ch: text.length }, text };
  }

  async function syncToPdf() {
    if (!active || !active.doc) return;
    const c = active.doc.getCursor();
    try {
      const r = await api.synctexView(active.path, c.line + 1, c.ch);
      app.pdf.showRect(r);
    } catch (e) {
      toast('没有找到对应的 PDF 位置（先编译一下？）', 'warn');
    }
  }

  function toggleComment(editor) {
    const doc = editor.getDoc();
    editor.operation(() => {
      doc.listSelections().forEach((r) => {
        const from = Math.min(r.anchor.line, r.head.line);
        const to = Math.max(r.anchor.line, r.head.line);
        const lines = [];
        for (let l = from; l <= to; l++) lines.push(doc.getLine(l));
        const uncomment = lines.every((t) => /^\s*%/.test(t) || !t.trim());
        for (let l = from; l <= to; l++) {
          const t = doc.getLine(l);
          if (uncomment) {
            const m = t.match(/^(\s*)% ?/);
            if (m) doc.replaceRange(m[1], { line: l, ch: 0 }, { line: l, ch: m[0].length });
          } else if (t.trim()) {
            doc.replaceRange('% ', { line: l, ch: 0 });
          }
        }
      });
    });
  }

  function renamePath(from, to) {
    const entries = [...tabs.entries()];
    let changed = false;
    tabs.clear();
    entries.forEach(([p, t]) => {
      if (p === from || p.startsWith(from + '/')) { t.path = to + p.slice(from.length); changed = true; }
      tabs.set(t.path, t);
    });
    if (changed) { renderTabs(); persistTabs(); if (active && app.onActiveFile) app.onActiveFile(active.path); }
  }

  function closeUnder(path) {
    [...tabs.keys()].filter((p) => p === path || p.startsWith(path + '/')).forEach(forceClose);
  }

  function reset() {
    tabs.forEach((t) => clearTimeout(t.timer));
    tabs.clear();
    diags = [];
    showEmpty();
    renderTabs();
  }

  const tabsKey = () => 'texlite.tabs.' + ((app.state && app.state.workspace && app.state.workspace.pid) || 'default');
  function persistTabs() { local.set(tabsKey(), { open: [...tabs.keys()], active: active ? active.path : null }); }
  async function restoreTabs() {
    const saved = local.get(tabsKey(), null);
    if (!saved || !Array.isArray(saved.open) || !saved.open.length) return false;
    for (const p of saved.open.slice(0, 12)) await open(p, { quiet: true, background: true });
    if (!tabs.size) return false;
    activate(saved.active && tabs.has(saved.active) ? saved.active : [...tabs.keys()][0]);
    return true;
  }

  return {
    open, activate, close, jump, saveAll, setDiagnostics, onFileChanged, getSelectionInfo, syncToPdf,
    renamePath, closeUnder, reset, restoreTabs, renderTabs,
    save: saveActive,
    refresh: () => cm.refresh(),
    currentPath: () => (active ? active.path : null),
    currentContent: () => (active && active.doc ? active.doc.getValue() : null),
    isDirtyAny: () => [...tabs.values()].some(isDirty),
  };
}
