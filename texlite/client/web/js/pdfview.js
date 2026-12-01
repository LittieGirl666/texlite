// pdfview.js — PDF.js viewer: lazy page rendering, fit-width/zoom, polaroid frames,
// position kept across reloads, SyncTeX double-click (PDF → source) and highlight (source → PDF).
import * as pdfjsLib from '/vendor/pdfjs/pdf.min.mjs';
import { api, local } from './api.js';
import { h, toast } from './dialogs.js';

pdfjsLib.GlobalWorkerOptions.workerSrc = '/vendor/pdfjs/pdf.worker.min.mjs';

const FRAME_X = 24;   // .pdf-page horizontal padding (12 + 12)
const SCROLL_X = 48;  // .pdf-scroll horizontal padding (24 + 24)

export function initPdf(app, els) {
  let doc = null;
  let sha = null;
  let pages = [];
  let scale = 1;
  let fit = local.get('texlite.pdf.fit', true);
  let zoom = local.get('texlite.pdf.zoom', 1);
  let loadSeq = 0;
  let observer = null;
  let scrollRaf = 0;
  const dpr = () => window.devicePixelRatio || 1;

  function computeScale() {
    if (!pages.length) return 1;
    if (!fit) return zoom;
    const maxW = Math.max(...pages.map((p) => p.w));
    const avail = els.scroll.clientWidth - SCROLL_X - FRAME_X;
    return Math.max(0.2, Math.min(4, avail / maxW));
  }

  async function load(newSha) {
    const seq = ++loadSeq;
    let buf;
    try {
      const res = await fetch(api.pdfUrl(newSha), { credentials: 'same-origin' });
      if (res.status === 401) { app.unauthorized(); return; }
      if (res.status === 404) { if (seq === loadSeq) showEmpty(); return; }
      if (!res.ok) throw new Error('HTTP ' + res.status);
      buf = await res.arrayBuffer();
    } catch (e) {
      if (seq === loadSeq) toast('PDF 加载失败：' + e.message, 'error');
      return;
    }
    if (seq !== loadSeq) return;
    let newDoc;
    try {
      newDoc = await pdfjsLib.getDocument({ data: buf, isEvalSupported: false }).promise;
    } catch (e) {
      toast('PDF 解析失败：' + e.message, 'error');
      return;
    }
    const sizes = [];
    try {
      for (let i = 1; i <= newDoc.numPages; i++) {
        const page = await newDoc.getPage(i);
        const vp = page.getViewport({ scale: 1 });
        sizes.push({ page, w: vp.width, h: vp.height });
      }
    } catch (e) {
      newDoc.destroy();
      return;
    }
    if (seq !== loadSeq) { newDoc.destroy(); return; }
    const anchor = captureAnchor();
    const old = doc;
    doc = newDoc;
    sha = newSha;
    els.empty.hidden = true;
    els.pages.hidden = false;
    buildPages(sizes);
    restoreAnchor(anchor);
    renderVisible();
    if (old) old.destroy();
    const stem = ((app.config && app.config.main) || 'output.tex').split('/').pop().replace(/\.[^.]+$/, '');
    els.download.href = api.pdfUrl(sha);
    els.download.setAttribute('download', stem + '.pdf');
    els.download.classList.remove('disabled');
  }

  function buildPages(sizes) {
    if (observer) observer.disconnect();
    pages = sizes.map((s, i) => ({ num: i + 1, page: s.page, w: s.w, h: s.h, el: null, box: null, canvas: null, rendered: 0, task: null }));
    scale = computeScale();
    const frag = document.createDocumentFragment();
    pages.forEach((p) => {
      p.box = h('div', { class: 'pdf-canvas-box', title: '双击跳到源码' });
      p.el = h('div', { class: 'pdf-page', dataset: { page: p.num } }, p.box, h('div', { class: 'pdf-caption' }, `— ${p.num} —`));
      sizeBox(p);
      p.box.addEventListener('dblclick', (e) => onDblClick(e, p));
      frag.append(p.el);
    });
    els.pages.replaceChildren(frag);
    observer = new IntersectionObserver(onIntersect, { root: els.scroll, rootMargin: '800px 0px' });
    pages.forEach((p) => observer.observe(p.el));
    updateIndicator();
    updateZoomLabel();
  }

  function sizeBox(p) {
    p.box.style.width = Math.round(p.w * scale) + 'px';
    p.box.style.height = Math.round(p.h * scale) + 'px';
    if (p.canvas) {
      p.canvas.style.width = Math.round(p.w * scale) + 'px';
      p.canvas.style.height = Math.round(p.h * scale) + 'px';
    }
  }

  function onIntersect(entries) {
    entries.forEach((en) => {
      if (!en.isIntersecting) return;
      const p = pages[Number(en.target.dataset.page) - 1];
      if (p && p.rendered !== scale) render(p);
    });
  }

  function renderVisible() {
    const top = els.scroll.scrollTop - 800;
    const bottom = els.scroll.scrollTop + els.scroll.clientHeight + 800;
    pages.forEach((p) => {
      const y = p.el.offsetTop;
      if (y + p.el.offsetHeight >= top && y <= bottom && p.rendered !== scale) render(p);
    });
  }

  async function render(p) {
    const s = scale;
    if (p.task) { try { p.task.cancel(); } catch (e) { /* ignore */ } p.task = null; }
    const vp = p.page.getViewport({ scale: s * dpr() });
    const canvas = document.createElement('canvas');
    canvas.width = Math.floor(vp.width);
    canvas.height = Math.floor(vp.height);
    canvas.style.width = Math.round(p.w * s) + 'px';
    canvas.style.height = Math.round(p.h * s) + 'px';
    const task = p.page.render({ canvasContext: canvas.getContext('2d'), viewport: vp });
    p.task = task;
    try { await task.promise; } catch (e) { return; }
    if (p.task !== task || s !== scale) return;
    p.task = null;
    p.rendered = s;
    if (p.canvas) p.canvas.replaceWith(canvas); else p.box.prepend(canvas);
    p.canvas = canvas;
  }

  function currentIndex() {
    if (!pages.length) return 0;
    const mid = els.scroll.scrollTop + els.scroll.clientHeight * 0.35;
    for (let i = 0; i < pages.length; i++) {
      const p = pages[i];
      if (p.el.offsetTop + p.el.offsetHeight > mid) return i;
    }
    return pages.length - 1;
  }

  function captureAnchor() {
    if (!pages.length) return null;
    const i = currentIndex();
    const el = pages[i].el;
    return { index: i, ratio: (els.scroll.scrollTop - el.offsetTop) / Math.max(1, el.offsetHeight) };
  }

  function restoreAnchor(a) {
    if (!a || !pages.length) { els.scroll.scrollTop = 0; return; }
    const el = pages[Math.min(a.index, pages.length - 1)].el;
    els.scroll.scrollTop = el.offsetTop + a.ratio * el.offsetHeight;
  }

  function updateIndicator() {
    els.indicator.textContent = pages.length ? `📷 ${currentIndex() + 1}/${pages.length}` : '📷 0/0';
  }
  function updateZoomLabel() { els.zoomLabel.textContent = Math.round(scale * 100) + '%'; }

  function applyScale() {
    if (!pages.length) return;
    const a = captureAnchor();
    scale = computeScale();
    pages.forEach(sizeBox);
    restoreAnchor(a);
    renderVisible();
    updateZoomLabel();
    local.set('texlite.pdf.fit', fit);
    local.set('texlite.pdf.zoom', zoom);
  }

  async function onDblClick(e, p) {
    const r = p.box.getBoundingClientRect();
    const x = (e.clientX - r.left) / scale;
    const y = (e.clientY - r.top) / scale;
    try {
      const res = await api.synctexEdit(p.num, x, y);
      if (res && res.file) app.openFile(res.file, { line: res.line || 1, ch: res.column > 0 ? res.column : 0, flash: true });
    } catch (err) {
      toast('这里找不到对应的源码位置', 'warn');
    }
  }

  function showRect(r) {
    if (!r || !pages.length) return;
    const p = pages[Math.max(1, Math.min(pages.length, r.page || 1)) - 1];
    const left = (r.x || 0) * scale;
    const top = (r.y || 0) * scale;
    const w = Math.max((r.w || 0) * scale, 40);
    const hh = Math.max((r.h || 0) * scale, 14);
    const mark = h('div', { class: 'pdf-highlight', style: { left: left + 'px', top: top + 'px', width: w + 'px', height: hh + 'px' } });
    p.box.append(mark);
    setTimeout(() => mark.remove(), 2700);
    els.scroll.scrollTo({ top: Math.max(0, p.el.offsetTop + p.box.offsetTop + top - els.scroll.clientHeight / 3), behavior: 'smooth' });
  }

  function showEmpty() {
    if (observer) observer.disconnect();
    pages = [];
    els.pages.replaceChildren();
    els.pages.hidden = true;
    els.empty.hidden = false;
    els.download.classList.add('disabled');
    els.download.href = '#';
    updateIndicator();
  }

  function reset() {
    loadSeq++;
    if (doc) doc.destroy();
    doc = null;
    sha = null;
    showEmpty();
  }

  els.scroll.addEventListener('scroll', () => {
    if (scrollRaf) return;
    scrollRaf = requestAnimationFrame(() => { scrollRaf = 0; updateIndicator(); });
  }, { passive: true });
  els.zoomIn.addEventListener('click', () => { fit = false; zoom = Math.min(4, scale * 1.15); applyScale(); });
  els.zoomOut.addEventListener('click', () => { fit = false; zoom = Math.max(0.2, scale / 1.15); applyScale(); });
  els.fit.addEventListener('click', () => { fit = true; applyScale(); });
  els.finder.addEventListener('click', () => { api.revealInFinder().catch(() => {}); });
  let resizeTimer = null;
  new ResizeObserver(() => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { if (fit && pages.length && Math.abs(computeScale() - scale) / scale > 0.01) applyScale(); }, 150);
  }).observe(els.scroll);

  return { load, reset, showRect, currentSha: () => sha };
}
