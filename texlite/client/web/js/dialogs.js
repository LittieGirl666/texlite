// dialogs.js — DOM helper, toasts, modals, prompt/confirm, context menu, workspace browser.
import { api } from './api.js';

export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'text') el.textContent = v;
      else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
      else if (k === 'dataset') Object.assign(el.dataset, v);
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? '' : v);
    }
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

export const basename = (p) => (p || '').split('/').pop();
export const dirname = (p) => { const i = (p || '').lastIndexOf('/'); return i <= 0 ? '' : p.slice(0, i); };
export const joinPath = (dir, name) => {
  const n = String(name || '').replace(/^\/+/, '');
  return dir ? dir.replace(/\/+$/, '') + '/' + n : n;
};
export function fmtSize(n) {
  if (n == null) return '';
  if (n < 1024) return n + ' B';
  if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
  return (n / 1048576).toFixed(1) + ' MB';
}
export function relTime(ts) {
  if (!ts) return '';
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 5) return '刚刚';
  if (s < 60) return Math.floor(s) + 's 前';
  if (s < 3600) return Math.floor(s / 60) + ' 分钟前';
  if (s < 86400) return Math.floor(s / 3600) + ' 小时前';
  return Math.floor(s / 86400) + ' 天前';
}
export function clock(ts) {
  if (!ts) return '';
  return new Date(ts * 1000).toTimeString().slice(0, 8);
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (e) {
    const ta = h('textarea', { style: { position: 'fixed', opacity: '0' } });
    ta.value = text;
    document.body.append(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (e2) { ok = false; }
    ta.remove();
    return ok;
  }
}

export function toast(message, kind = 'info', ms = 3200) {
  const box = document.getElementById('toasts');
  if (!box) return;
  const t = h('div', { class: `toast toast-${kind}`, role: 'status' }, h('span', { class: 'toast-dot' }), h('span', { text: message }));
  box.append(t);
  requestAnimationFrame(() => t.classList.add('show'));
  setTimeout(() => { t.classList.remove('show'); setTimeout(() => t.remove(), 300); }, ms);
}

// Generic modal. actions: [{label, kind, value, primary}] — value may be a function; returning
// undefined from it keeps the dialog open (validation). Resolves with the value, or null on dismiss.
export function modal({ title, body, actions = [{ label: '关闭', kind: 'ghost', value: null }], wide = false, onOpen } = {}) {
  return new Promise((resolve) => {
    const back = h('div', { class: 'modal-back' });
    let done = false;
    const close = (v) => {
      if (done) return;
      done = true;
      document.removeEventListener('keydown', onKey, true);
      back.classList.remove('show');
      setTimeout(() => back.remove(), 180);
      resolve(v);
    };
    const run = (a) => { const v = typeof a.value === 'function' ? a.value() : a.value; if (v !== undefined) close(v); };
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(null); return; }
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.target.tagName !== 'TEXTAREA') {
        const p = actions.find((a) => a.primary);
        if (p) { e.preventDefault(); run(p); }
      }
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && e.target.tagName === 'TEXTAREA') {
        const p = actions.find((a) => a.primary);
        if (p) { e.preventDefault(); run(p); }
      }
    };
    const box = h('div', { class: 'modal' + (wide ? ' modal-wide' : ''), role: 'dialog', 'aria-modal': 'true' },
      h('div', { class: 'modal-head' },
        h('span', { class: 'modal-flower', 'aria-hidden': 'true' }),
        h('h3', { text: title || '' }),
        h('button', { class: 'icon-btn', title: '关闭', onclick: () => close(null) }, '×')),
      h('div', { class: 'modal-body' }, body),
      h('div', { class: 'modal-foot' }, actions.map((a) => h('button', { class: 'btn btn-sm ' + (a.kind ? 'btn-' + a.kind : 'btn-ghost'), onclick: () => run(a) }, a.label))));
    back.append(box);
    back.addEventListener('mousedown', (e) => { if (e.target === back) close(null); });
    document.addEventListener('keydown', onKey, true);
    document.body.append(back);
    requestAnimationFrame(() => back.classList.add('show'));
    if (onOpen) onOpen(box, close);
  });
}

export function promptDialog(title, { label = '', value = '', placeholder = '', multiline = false, okLabel = '确定' } = {}) {
  const input = multiline ? h('textarea', { class: 'input', rows: 4, placeholder }) : h('input', { class: 'input', type: 'text', placeholder });
  input.value = value;
  const body = h('label', { class: 'field' }, label ? h('span', { class: 'field-label', text: label }) : null, input,
    multiline ? h('span', { class: 'muted small' }, '⌘↵ 提交') : null);
  return modal({
    title, body,
    actions: [
      { label: '取消', kind: 'ghost', value: null },
      { label: okLabel, kind: 'primary', primary: true, value: () => input.value.trim() || undefined },
    ],
    onOpen: () => {
      input.focus();
      if (!multiline && value) {
        const dot = value.lastIndexOf('.');
        const slash = value.lastIndexOf('/');
        input.setSelectionRange(slash + 1, dot > slash + 1 ? dot : value.length);
      }
    },
  });
}

export function confirmDialog(title, message, { okLabel = '确定', danger = false } = {}) {
  return modal({
    title,
    body: h('p', { class: 'modal-text', text: message }),
    actions: [
      { label: '取消', kind: 'ghost', value: false },
      { label: okLabel, kind: danger ? 'danger' : 'primary', primary: true, value: true },
    ],
  }).then((v) => v === true);
}

export function textModal(title, text) {
  const pre = h('pre', { class: 'log-pre' }, text || '（空）');
  return modal({ title, body: pre, wide: true, onOpen: () => { pre.scrollTop = pre.scrollHeight; } });
}

let openMenu = null;
function onOutside(e) { if (openMenu && !openMenu.contains(e.target)) closeMenu(); }
function onMenuKey(e) { if (e.key === 'Escape') closeMenu(); }
export function closeMenu() {
  if (openMenu) { openMenu.remove(); openMenu = null; }
  document.removeEventListener('mousedown', onOutside, true);
  document.removeEventListener('keydown', onMenuKey, true);
}
export function contextMenu(x, y, items) {
  closeMenu();
  const menu = h('div', { class: 'ctx-menu', role: 'menu' }, items.map((it) => (it === '-'
    ? h('div', { class: 'ctx-sep' })
    : h('button', { class: 'ctx-item' + (it.danger ? ' danger' : ''), disabled: !!it.disabled, role: 'menuitem', onclick: () => { closeMenu(); it.action(); } }, it.label))));
  document.body.append(menu);
  const r = menu.getBoundingClientRect();
  menu.style.left = Math.max(6, Math.min(x, innerWidth - r.width - 8)) + 'px';
  menu.style.top = Math.max(6, Math.min(y, innerHeight - r.height - 8)) + 'px';
  openMenu = menu;
  setTimeout(() => {
    document.addEventListener('mousedown', onOutside, true);
    document.addEventListener('keydown', onMenuKey, true);
  }, 0);
}

// Workspace browser (GET /api/fs/browse). Resolves with an absolute directory path or null.
export function workspaceDialog(app) {
  const st = app.state || {};
  const home = st.home || '';
  const tilde = (p) => (home && p.startsWith(home) ? '~' + p.slice(home.length) : p);
  const crumbs = h('div', { class: 'ws-crumbs' });
  const list = h('div', { class: 'ws-list' });
  const current = h('code', { class: 'ws-current' });
  let cur = null;
  let closeFn = null;

  async function go(path) {
    list.classList.add('loading');
    let data;
    try { data = await api.browse(path); } catch (e) { list.classList.remove('loading'); return; }
    list.classList.remove('loading');
    cur = data;
    current.textContent = tilde(data.path);
    crumbs.replaceChildren(h('button', { class: 'crumb', onclick: () => go(home || undefined) }, '🏠 ~'));
    const rel = home && data.path.startsWith(home) ? data.path.slice(home.length) : data.path;
    let acc = home && data.path.startsWith(home) ? home : '';
    rel.split('/').filter(Boolean).forEach((seg) => {
      acc = acc + '/' + seg;
      const target = acc;
      crumbs.append(h('span', { class: 'crumb-sep' }, '/'), h('button', { class: 'crumb', onclick: () => go(target) }, seg));
    });
    list.replaceChildren();
    if (data.parent) list.append(h('button', { class: 'ws-item', onclick: () => go(data.parent) }, h('span', { class: 'ws-ico' }, '↑'), h('span', { class: 'ws-name' }, '上一级')));
    if (!data.dirs || !data.dirs.length) list.append(h('div', { class: 'empty-note' }, '这里没有子文件夹'));
    (data.dirs || []).forEach((d) => list.append(
      h('button', { class: 'ws-item', title: d.path, onclick: () => go(d.path), ondblclick: () => closeFn && closeFn(d.path) },
        h('span', { class: 'ws-ico' }, '📁'), h('span', { class: 'ws-name' }, d.name),
        d.has_tex ? h('span', { class: 'badge' }, '✿ TeX') : null)));
  }

  const recent = (st.recent || []).filter((p) => !st.workspace || p !== st.workspace.root).slice(0, 6);
  const body = h('div', { class: 'ws-dialog' },
    recent.length ? h('div', { class: 'ws-section-title' }, '最近打开') : null,
    recent.length ? h('div', { class: 'ws-recent' }, recent.map((p) => h('button', { class: 'ws-item', title: p, onclick: () => closeFn && closeFn(p) },
      h('span', { class: 'ws-ico' }, '🌸'), h('span', { class: 'ws-name' }, tilde(p))))) : null,
    h('div', { class: 'ws-section-title' }, '浏览'),
    crumbs, list,
    h('div', { class: 'muted small' }, '将打开：', current, h('span', {}, '（双击文件夹可直接打开）')));

  const start = st.workspace && st.workspace.root ? dirname(st.workspace.root) : '';
  return modal({
    title: '选择工作目录', body, wide: false,
    actions: [
      { label: '取消', kind: 'ghost', value: null },
      { label: '打开此目录', kind: 'primary', primary: true, value: () => (cur ? cur.path : undefined) },
    ],
    onOpen: (box, close) => { closeFn = close; go(start && (!home || start.startsWith(home)) ? start : undefined); },
  });
}

export function showUnauthorized() {
  if (document.getElementById('unauth')) return;
  const boot = document.getElementById('boot');
  if (boot) boot.remove();
  document.body.append(h('div', { id: 'unauth', class: 'unauth' },
    h('div', { class: 'unauth-card' },
      h('div', { class: 'unauth-flower' }, '✿'),
      h('h2', {}, '需要授权'),
      h('p', {}, '请打开终端里 ', h('code', {}, 'texlite open'), ' 打印的链接（带 ', h('code', {}, '?t=…'), '）。'),
      h('p', { class: 'muted small' }, '这个链接只需打开一次，之后浏览器会记住登录状态。'))));
}
