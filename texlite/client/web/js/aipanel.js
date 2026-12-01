// aipanel.js — AI drawer: MCP connection, activity feed, annotations, per-file history timeline.
import { api } from './api.js';
import { h, toast, modal, confirmDialog, promptDialog, relTime, clock, basename, fmtSize, copyText } from './dialogs.js';
import { renderDiff } from './diff.js';

const SRC = { user: '你的保存', claude: 'Claude 修改', external: '外部修改', restore: '恢复' };
const PROMPT = '请处理 TeXLite 中待处理的批注（调用 get_editor_context）';

export function initAiPanel(app, els) {
  let sessions = [];
  let annotations = [];
  const activity = [];
  let visible = false;
  let historyPath = null;
  let historyTimer = null;

  function renderConn() {
    const url = app.state && app.state.mcp && app.state.mcp.url;
    els.mcpUrl.textContent = url ? `MCP：${url}` : '';
    if (sessions.length) {
      els.conn.replaceChildren(...sessions.map((s) => h('div', { class: 'session' }, h('span', { class: 'dot dot-ok' }),
        h('div', {},
          h('div', { class: 'session-title' }, `已关联：${s.client || 'MCP 客户端'} ${s.version || ''}`),
          h('div', { class: 'session-sub' }, s.last_tool ? `最近调用 ${s.last_tool} · ${relTime(s.last_seen)}` : `连接于 ${relTime(s.created)}`)))));
      return;
    }
    els.conn.replaceChildren(h('div', { class: 'conn-empty' },
      h('div', { class: 'conn-hint' }, h('span', { class: 'dot dot-idle' }), '尚未关联 Claude Code'),
      h('p', { class: 'muted small' }, '在工作目录运行 ', h('code', {}, 'claude'), ' 即可关联（首次会询问是否信任 .mcp.json）。'),
      h('div', { class: 'btn-row' },
        h('button', { class: 'btn btn-soft btn-xs', onclick: writeMcp }, '写入 .mcp.json'),
        h('button', { class: 'btn btn-ghost btn-xs', onclick: copyCmd }, '复制 claude mcp add 命令'))));
  }

  async function writeMcp() {
    try { const r = await api.writeMcpConfig(); toast(`已写入 ${r.path} ✿`, 'ok'); } catch (e) { /* toast by api */ }
  }
  async function copyCmd() {
    let r;
    try { r = await api.mcpConfig(); } catch (e) { return; }
    if (await copyText(r.claude_cmd)) toast('已复制命令，粘贴到终端运行即可', 'ok');
    else toast('复制失败，请手动复制：' + r.claude_cmd, 'warn', 8000);
  }

  function renderActivity() {
    els.activity.replaceChildren(...(activity.length
      ? activity.map((a) => h('div', { class: 'act' + (a.ok === false ? ' act-fail' : '') },
        h('span', { class: 'act-time' }, clock(a.ts)), h('span', { class: 'act-tool' }, a.tool),
        h('span', { class: 'act-args', title: a.args || '' }, a.args || ''),
        h('span', { class: 'act-ms' }, a.ms != null ? `${Math.round(a.ms)}ms` : '')))
      : [h('div', { class: 'empty-note' }, 'Claude 的工具调用会显示在这里')]));
  }

  function renderAnnotations() {
    const open = annotations.filter((a) => a.status !== 'done').length;
    els.annCount.textContent = open ? `${open} 条待处理` : '';
    const sorted = [...annotations].sort((a, b) => (a.status === 'done') - (b.status === 'done') || (b.created || 0) - (a.created || 0));
    els.annotations.replaceChildren(...(sorted.length
      ? sorted.map((a) => h('div', { class: 'ann ' + (a.status === 'done' ? 'ann-done' : 'ann-open') },
        h('div', { class: 'ann-head' },
          h('button', { class: 'link', title: a.file, onclick: () => app.openFile(a.file, { line: (a.from && a.from.line) || 1, flash: true }) }, `${a.file}:${(a.from && a.from.line) || ''}`),
          h('span', { class: 'chip ' + (a.status === 'done' ? 'chip-ok' : 'chip-open') }, a.status === 'done' ? '已处理' : '待处理'),
          h('button', { class: 'icon-btn ann-x', title: '删除', onclick: () => delAnnotation(a.id) }, '×')),
        a.text ? h('div', { class: 'ann-quote' }, a.text.length > 160 ? a.text.slice(0, 160) + '…' : a.text) : null,
        h('div', { class: 'ann-note' }, a.note),
        a.reply ? h('div', { class: 'ann-reply' }, h('b', {}, 'Claude：'), a.reply) : null))
      : [h('div', { class: 'empty-note' }, '选中文字后点「留言给 Claude」')]));
  }

  async function annotate() {
    const sel = app.editor.getSelectionInfo();
    if (!sel) { toast('先打开一个文件，并选中要处理的文字', 'warn'); return; }
    const flat = sel.text.replace(/\s+/g, ' ').trim();
    const preview = flat.length > 120 ? flat.slice(0, 120) + '…' : flat;
    const range = sel.to.line !== sel.from.line ? `${sel.from.line}-${sel.to.line}` : `${sel.from.line}`;
    const note = await promptDialog('留言给 Claude', {
      label: `${sel.file}:${range}${preview ? ` 「${preview}」` : ''}`,
      placeholder: '比如：把这段改得更简洁 / 检查这里的公式和引用',
      multiline: true, okLabel: '留言',
    });
    if (!note) return;
    try { await api.addAnnotation({ file: sel.file, from: sel.from, to: sel.to, text: sel.text, note }); } catch (e) { return; }
    toast('已留言 ✿ 在 Claude Code 里让它「处理批注」即可', 'ok', 4200);
    try { setAnnotations((await api.annotations()).annotations || []); } catch (e) { /* SSE will catch up */ }
  }

  async function delAnnotation(id) {
    try { await api.deleteAnnotation(id); } catch (e) { return; }
    setAnnotations(annotations.filter((a) => a.id !== id));
  }

  function scheduleHistory() {
    clearTimeout(historyTimer);
    historyTimer = setTimeout(loadHistory, 400);
  }

  async function loadHistory() {
    const path = app.editor.currentPath();
    historyPath = path;
    els.histFile.textContent = path ? basename(path) : '';
    if (!path) { els.history.replaceChildren(h('div', { class: 'empty-note' }, '打开文件后显示它的版本时间线')); return; }
    if (!visible) return;
    let data;
    try { data = await api.history(path); } catch (e) { els.history.replaceChildren(h('div', { class: 'empty-note' }, '这个文件没有时间线')); return; }
    if (historyPath !== path) return;
    const items = data.items || [];
    els.history.replaceChildren(...(items.length
      ? items.map((it) => h('div', { class: 'hist' },
        h('span', { class: 'hist-dot src-' + it.source }),
        h('div', { class: 'hist-main' },
          h('div', { class: 'hist-title' }, SRC[it.source] || it.source, h('span', { class: 'hist-time' }, `${clock(it.ts)} · ${relTime(it.ts)}`)),
          h('div', { class: 'hist-meta' }, fmtSize(it.size))),
        h('div', { class: 'hist-actions' },
          h('button', { class: 'btn btn-ghost btn-xs', onclick: () => showDiff(path, it) }, '对比'),
          h('button', { class: 'btn btn-soft btn-xs', onclick: () => restore(path, it, false) }, '恢复'))))
      : [h('div', { class: 'empty-note' }, '还没有快照（保存或被修改后会自动记录）')]));
  }

  async function showDiff(path, it) {
    let snap;
    try { snap = await api.historyItem(path, it.id); } catch (e) { return; }
    let current = app.editor.currentPath() === path ? app.editor.currentContent() : null;
    if (current == null) {
      try { current = (await api.readFile(path)).content || ''; } catch (e) { return; }
    }
    const body = h('div', {}, h('div', { class: 'diff-legend' }, `− 历史版本（${clock(it.ts)}，${SRC[it.source] || it.source}）   + 当前内容`), renderDiff(snap.content, current));
    const v = await modal({
      title: `${basename(path)} · 版本对比`, body, wide: true,
      actions: [{ label: '关闭', kind: 'ghost', value: null }, { label: '恢复这个版本', kind: 'primary', value: 'restore' }],
    });
    if (v === 'restore') restore(path, it, true);
  }

  async function restore(path, it, confirmed) {
    if (!confirmed) {
      const ok = await confirmDialog('恢复历史版本', `把 ${basename(path)} 恢复到 ${clock(it.ts)} 的版本？当前内容也会保留在时间线里。`, { okLabel: '恢复' });
      if (!ok) return;
    }
    await app.editor.saveAll();
    try { await api.restore(path, it.id); } catch (e) { return; }
    toast('已恢复 ✿', 'ok');
    scheduleHistory();
  }

  function setSessions(list) { sessions = list || []; renderConn(); }
  function setAnnotations(list) { annotations = list || []; renderAnnotations(); }
  function addActivity(a) {
    activity.unshift(a);
    if (activity.length > 60) activity.length = 60;
    renderActivity();
    const s = sessions[0];
    if (s) { s.last_tool = a.tool; s.last_seen = a.ts || Date.now() / 1000; renderConn(); }
  }
  function setVisible(v) {
    visible = v;
    if (v) { renderConn(); scheduleHistory(); }
  }
  function onActiveFile() { scheduleHistory(); }
  function onFileChanged(ev) { if (visible && ev.path === historyPath) scheduleHistory(); }

  els.btnAnnotate.addEventListener('click', annotate);
  els.btnCopyPrompt.addEventListener('click', async () => {
    if (await copyText(PROMPT)) toast('已复制提示词，粘贴到 Claude Code 即可', 'ok');
  });
  setInterval(() => { if (visible && sessions.length) renderConn(); }, 5000);

  renderConn();
  renderActivity();
  renderAnnotations();
  return { setSessions, setAnnotations, addActivity, setVisible, onActiveFile, onFileChanged, annotate };
}
