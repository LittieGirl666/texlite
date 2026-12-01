// diagnostics.js — the compile diagnostics panel: counts, severity filters, clickable items, full log.
import { api, local } from './api.js';
import { h, basename, textModal } from './dialogs.js';

const SEV = { error: { label: '错误', icon: '✕' }, warning: { label: '警告', icon: '!' }, badbox: { label: '排版', icon: '~' } };
const STATUS_TEXT = { timeout: '编译超时（是不是有死循环？）', unreachable: '远端编译服务连不上', busy: '已有编译在进行中' };

export function initDiagnostics(app, els) {
  let result = null;
  const hidden = new Set();
  let collapsed = local.get('texlite.diag.collapsed', false);

  function setCollapsed(v) {
    collapsed = v;
    els.panel.classList.toggle('collapsed', v);
    local.set('texlite.diag.collapsed', v);
    requestAnimationFrame(() => app.editor && app.editor.refresh());
  }

  function summaryText(r) {
    if (!r) return '尚未编译';
    const take = r.take ? `第 ${r.take} 次` : '';
    const dur = typeof r.duration === 'number' ? `${r.duration.toFixed(1)} s` : '';
    const parts = [take];
    if (r.status === 'ok') parts.push(dur, r.pages ? `${r.pages} 页` : '');
    else if (r.status === 'error') parts.push('出错', dur);
    else if (r.status === 'timeout') parts.push('超时');
    else if (r.status === 'unreachable') parts.push('远端不可达');
    if (r.stale) parts.push('PDF 为上一版');
    return parts.filter(Boolean).join(' · ');
  }

  function render() {
    const counts = (result && result.counts) || { error: 0, warning: 0, badbox: 0 };
    els.counts.replaceChildren(...Object.keys(SEV).map((s) => h('button', {
      class: `chip chip-${s}` + (hidden.has(s) ? ' off' : ''),
      title: `显示/隐藏${SEV[s].label}`,
      onclick: (e) => { e.stopPropagation(); if (hidden.has(s)) hidden.delete(s); else hidden.add(s); render(); },
    }, `${SEV[s].label} ${counts[s] || 0}`)));
    els.summary.textContent = summaryText(result);
    const rows = [];
    if (result && STATUS_TEXT[result.status]) {
      rows.push(h('div', { class: 'diag-item diag-system' }, h('span', { class: 'diag-ico sev-error' }, '✕'), h('span', { class: 'diag-loc' }, result.status),
        h('span', { class: 'diag-msg' }, result.message || STATUS_TEXT[result.status])));
    }
    ((result && result.diagnostics) || []).filter((d) => !hidden.has(d.severity)).forEach((d) => {
      const clickable = !!d.file && !d.external;
      const loc = d.file ? `${d.external ? basename(d.file) : d.file}${d.line ? ':' + d.line : ''}` : '—';
      rows.push(h('div', {
        class: 'diag-item' + (clickable ? ' clickable' : ''),
        title: d.message,
        onclick: clickable ? () => app.openFile(d.file, { line: d.line || 1, flash: true }) : null,
      }, h('span', { class: `diag-ico sev-${d.severity}` }, (SEV[d.severity] || {}).icon || '·'), h('span', { class: 'diag-loc' }, loc), h('span', { class: 'diag-msg' }, d.message)));
    });
    if (!rows.length) {
      rows.push(h('div', { class: 'empty-note' }, !result ? '还没有编译记录' : result.status === 'ok' ? '没有错误或警告' : '没有可显示的条目'));
    }
    els.list.replaceChildren(...rows);
  }

  function setResult(r) {
    result = r || null;
    render();
    if (r && ((r.counts && r.counts.error > 0) || STATUS_TEXT[r.status]) && collapsed) setCollapsed(false);
  }

  els.head.addEventListener('click', (e) => { if (!e.target.closest('button') || e.target === els.toggle) setCollapsed(!collapsed); });
  els.log.addEventListener('click', async (e) => {
    e.stopPropagation();
    let text;
    try { text = await api.log(); } catch (err) { return; }
    textModal('完整编译日志', text);
  });

  els.panel.classList.toggle('collapsed', collapsed);
  render();
  return { setResult };
}
