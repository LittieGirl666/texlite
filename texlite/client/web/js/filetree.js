// filetree.js — workspace tree, context menu, new/rename/delete/set-main, upload & drag-drop.
import { api, local } from './api.js';
import { h, toast, contextMenu, promptDialog, confirmDialog, dirname, joinPath } from './dialogs.js';

const EXT = [
  [/\.(tex|ltx)$/i, 'TeX', 'ext-tex'],
  [/\.bib$/i, 'BIB', 'ext-bib'],
  [/\.(sty|cls|bst|bbx|cbx|def)$/i, 'STY', 'ext-sty'],
  [/\.(png|jpe?g|gif|svg|webp|eps|bmp)$/i, 'IMG', 'ext-img'],
  [/\.pdf$/i, 'PDF', 'ext-pdf'],
];
function extBadge(name) {
  const hit = EXT.find(([re]) => re.test(name));
  return h('span', { class: 'ext ' + (hit ? hit[2] : '') }, hit ? hit[1] : (name.split('.').pop() || '·').slice(0, 3).toUpperCase());
}

export function initTree(app, els) {
  let tree = [];
  let uploadDir = '';
  const collapsed = new Set(local.get('texlite.tree.collapsed', []));

  async function refresh() {
    try { tree = (await api.tree()).tree || []; } catch (e) { return; }
    render();
  }

  function render() {
    const main = app.config && app.config.main;
    const cur = app.editor ? app.editor.currentPath() : null;
    const build = (nodes, depth) => h('ul', { class: 'tree-list', role: depth ? 'group' : 'tree' },
      nodes.map((n) => (n.type === 'dir' ? dirNode(n, depth) : fileNode(n, depth))));
    const dirNode = (n, depth) => {
      const open = !collapsed.has(n.path);
      return h('li', { class: 'tree-dir' + (open ? ' open' : ''), dataset: { dir: n.path } },
        h('div', { class: 'tree-row', style: { paddingLeft: 8 + depth * 14 + 'px' }, title: n.path, onclick: () => toggle(n.path), oncontextmenu: (e) => menuFor(e, n) },
          h('span', { class: 'tree-caret' }, open ? '▾' : '▸'), h('span', { class: 'tree-ico' }, open ? '📂' : '📁'), h('span', { class: 'tree-name' }, n.name)),
        open ? build(n.children || [], depth + 1) : null);
    };
    const fileNode = (n, depth) => h('li', { class: 'tree-file' + (n.path === cur ? ' active' : ''), dataset: { file: n.path } },
      h('div', { class: 'tree-row', style: { paddingLeft: 22 + depth * 14 + 'px' }, title: n.path + (n.path === main ? '（主文件）' : ''), onclick: () => app.openFile(n.path), oncontextmenu: (e) => menuFor(e, n) },
        extBadge(n.name), h('span', { class: 'tree-name' }, n.name), n.path === main ? h('span', { class: 'tree-main', title: '主文件' }, '★') : null));
    els.tree.replaceChildren(tree.length ? build(tree, 0) : h('div', { class: 'empty-note' }, '空空如也～把文件拖进来吧'));
  }

  function setActive(path) {
    els.tree.querySelectorAll('.tree-file.active').forEach((x) => x.classList.remove('active'));
    if (!path) return;
    const li = els.tree.querySelector(`[data-file="${CSS.escape(path)}"]`);
    if (li) li.classList.add('active');
  }

  function toggle(path) {
    if (collapsed.has(path)) collapsed.delete(path); else collapsed.add(path);
    local.set('texlite.tree.collapsed', [...collapsed]);
    render();
  }

  function menuFor(e, node) {
    e.preventDefault();
    e.stopPropagation();
    const dir = node ? (node.type === 'dir' ? node.path : dirname(node.path)) : '';
    const items = [
      { label: '新建文件…', action: () => newFile(dir) },
      { label: '新建文件夹…', action: () => newDir(dir) },
      { label: '添加本地文件到这里…', action: () => pickUpload(dir) },
    ];
    if (node) {
      items.push('-');
      if (node.type === 'file' && /\.tex$/i.test(node.path)) {
        const isMain = node.path === app.config.main;
        items.push({ label: isMain ? '★ 已是主文件' : '设为主文件', disabled: isMain, action: () => app.setConfig({ main: node.path }) });
      }
      items.push({ label: '重命名…', action: () => rename(node) });
      items.push({ label: '删除', danger: true, action: () => remove(node) });
    }
    contextMenu(e.clientX, e.clientY, items);
  }

  async function newFile(dir) {
    const name = await promptDialog('新建文件', { label: '位置：' + (dir ? dir + '/' : '工作目录根'), placeholder: 'chapter.tex', okLabel: '创建' });
    if (!name) return;
    const path = joinPath(dir, name);
    try { await api.newPath(path, 'file'); } catch (e) { return; }
    await refresh();
    app.openFile(path);
  }

  async function newDir(dir) {
    const name = await promptDialog('新建文件夹', { label: '位置：' + (dir ? dir + '/' : '工作目录根'), placeholder: 'figures', okLabel: '创建' });
    if (!name) return;
    const path = joinPath(dir, name);
    try { await api.newPath(path, 'dir'); } catch (e) { return; }
    collapsed.delete(path);
    refresh();
  }

  async function rename(node) {
    const to = await promptDialog('重命名', { label: '新的路径（相对工作目录）', value: node.path, okLabel: '重命名' });
    if (!to || to === node.path) return;
    let res;
    try { res = await api.rename(node.path, to); } catch (e) { return; }
    const newPath = (res && res.path) || to;
    app.editor.renamePath(node.path, newPath);
    const main = app.config.main;
    if (main && (main === node.path || main.startsWith(node.path + '/'))) app.setConfig({ main: newPath + main.slice(node.path.length) });
    refresh();
  }

  async function remove(node) {
    const ok = await confirmDialog('删除', `确定删除 ${node.path}${node.type === 'dir' ? ' 及其中全部内容' : ''}？此操作不可撤销。`, { okLabel: '删除', danger: true });
    if (!ok) return;
    try { await api.remove(node.path); } catch (e) { return; }
    app.editor.closeUnder(node.path);
    refresh();
  }

  function pickUpload(dir) {
    uploadDir = dir || '';
    els.upload.value = '';
    els.upload.click();
  }
  els.upload.addEventListener('change', () => {
    uploadFiles([...els.upload.files].map((f) => ({ file: f, rel: f.name })), uploadDir);
  });

  async function uploadFiles(items, dir) {
    if (!items.length) return;
    let ok = 0;
    for (const it of items) {
      try { await api.upload(joinPath(dir, it.rel), it.file); ok++; } catch (e) { /* toast shown by api */ }
    }
    if (ok) {
      toast(`已添加 ${ok} 个文件${dir ? '到 ' + dir : ''} ✿`, 'ok');
      if (dir) collapsed.delete(dir);
      refresh();
    }
  }

  // ---- drag & drop from the OS (files and folders) ----
  const hasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
  function targetDir(e) {
    const li = e.target.closest ? e.target.closest('li') : null;
    if (!li) return '';
    if (li.dataset.dir != null) return li.dataset.dir;
    return dirname(li.dataset.file || '');
  }
  function markDrop(dir) {
    els.tree.classList.toggle('drop-root', dir === '');
    els.tree.querySelectorAll('.drop-target').forEach((x) => x.classList.remove('drop-target'));
    if (dir) {
      const li = els.tree.querySelector(`[data-dir="${CSS.escape(dir)}"]`);
      if (li) li.classList.add('drop-target');
    }
  }
  async function collectDropped(dt) {
    const entries = [...(dt.items || [])].map((it) => (it.webkitGetAsEntry ? it.webkitGetAsEntry() : null)).filter(Boolean);
    const files = [...(dt.files || [])];
    if (!entries.length) return files.map((f) => ({ file: f, rel: f.name }));
    const out = [];
    const walk = async (entry, prefix) => {
      if (entry.isFile) {
        const file = await new Promise((res, rej) => entry.file(res, rej));
        out.push({ file, rel: prefix + entry.name });
      } else if (entry.isDirectory) {
        const reader = entry.createReader();
        let batch;
        do {
          batch = await new Promise((res, rej) => reader.readEntries(res, rej));
          for (const child of batch) await walk(child, prefix + entry.name + '/');
        } while (batch.length);
      }
    };
    for (const en of entries) { try { await walk(en, ''); } catch (e) { /* skip unreadable */ } }
    return out;
  }
  els.tree.addEventListener('dragover', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
    markDrop(targetDir(e));
  });
  els.tree.addEventListener('dragleave', (e) => { if (!els.tree.contains(e.relatedTarget)) markDrop(null); });
  els.tree.addEventListener('drop', async (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    const dir = targetDir(e);
    markDrop(null);
    const items = await collectDropped(e.dataTransfer);
    uploadFiles(items, dir);
  });
  els.tree.addEventListener('contextmenu', (e) => { if (!e.target.closest('.tree-row')) menuFor(e, null); });

  els.btnNewFile.addEventListener('click', () => newFile(''));
  els.btnNewDir.addEventListener('click', () => newDir(''));
  els.btnUpload.addEventListener('click', () => pickUpload(''));
  els.btnRefresh.addEventListener('click', () => refresh());

  return { refresh, render, setActive };
}
