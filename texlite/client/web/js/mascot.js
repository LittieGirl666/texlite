// mascot.js — the sidebar mascot: inlined SVG with CSS-driven states, speech bubble,
// theme overrides (state.theme.mascot / state.theme.lines), hide toggle, petal burst.
import { local } from './api.js';
import { h } from './dialogs.js';

const LINES = {
  idle: ['今天也要好好写论文哦～', '写累了就伸个懒腰吧 ✿', '⌘↵ 就能开拍哦！', '保存是自动的，放心写吧～', '双击 PDF 可以跳回源码哦', '樱花开了，灵感也会开的！'],
  compiling: ['Take {take}，Action!', '场记板准备——开拍！', '编译中，稍等一下下～'],
  success: ['Cut！完美～共 {pages} 页', '这条过了！{pages} 页 ✿', 'OK！{duration} 秒拍完～'],
  error: ['NG！{file} 第 {line} 行', 'NG 了…去看看 {file} 第 {line} 行吧', '啊咧？{message}'],
  claude: ['Claude 改了 {file}～', 'Claude 调用了 {tool}～', 'Claude 正在帮忙哦 ✦'],
};
const STATES = ['idle', 'compiling', 'success', 'error', 'claude'];

function fill(tpl, vars) {
  let ok = true;
  const out = tpl.replace(/\{(\w+)\}/g, (m, k) => {
    const v = vars[k];
    if (v == null || v === '') { ok = false; return ''; }
    return String(v);
  });
  return ok ? out : null;
}

export function initMascot(app, els) {
  let svg = null;
  let img = null;
  let state = 'idle';
  let stateTimer = null;
  let bubbleTimer = null;
  let hidden = local.get('texlite.mascot.hidden', false);
  const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  fetch('/img/mascot.svg').then((r) => r.text()).then((txt) => {
    const tpl = document.createElement('template');
    tpl.innerHTML = txt.replace(/<\?xml[^>]*\?>/, '').trim();
    svg = tpl.content.querySelector('svg');
    if (svg) { els.figure.prepend(svg); applyState(); }
  }).catch(() => {});

  function pickLine(s, vars) {
    const custom = app.theme && app.theme.lines && app.theme.lines[s];
    const pool = Array.isArray(custom) && custom.length ? custom : LINES[s] || [];
    const filled = pool.map((t) => fill(t, vars)).filter(Boolean);
    if (!filled.length) return null;
    return filled[Math.floor(Math.random() * filled.length)];
  }

  function applyState() {
    els.box.className = 'mascot m-state-' + state + (hidden ? ' hidden' : '');
    els.showBtn.hidden = !hidden;
    const custom = app.theme && app.theme.mascot && app.theme.mascot[state];
    if (custom) {
      if (!img) { img = h('img', { class: 'mascot-img', alt: '看板娘' }); els.figure.append(img); }
      if (img.getAttribute('src') !== custom) img.src = custom;
      img.hidden = false;
      if (svg) svg.style.display = 'none';
    } else {
      if (img) img.hidden = true;
      if (svg) svg.style.display = '';
    }
  }

  function speak(text, mood = 'info', ms) {
    if (!text) return;
    els.bubble.textContent = text;
    els.bubble.className = 'bubble mood-' + mood;
    els.bubble.hidden = false;
    clearTimeout(bubbleTimer);
    bubbleTimer = setTimeout(() => { els.bubble.hidden = true; }, ms || Math.max(3500, text.length * 170));
  }

  // setState('error', {file, line, message}); returns to idle automatically except while compiling.
  function setState(s, vars = {}, { say = true, hold } = {}) {
    if (!STATES.includes(s)) s = 'idle';
    state = s;
    clearTimeout(stateTimer);
    applyState();
    if (say) {
      const mood = s === 'error' ? 'error' : s === 'success' ? 'happy' : 'info';
      speak(pickLine(s, vars), mood, s === 'error' ? 7000 : undefined);
    }
    const back = hold != null ? hold : s === 'compiling' ? 0 : s === 'error' ? 9000 : 5000;
    if (back > 0 && s !== 'idle') stateTimer = setTimeout(() => { state = 'idle'; applyState(); }, back);
  }

  function notify(text, mood = 'info') {
    const pose = mood === 'happy' ? 'success' : mood === 'warn' || mood === 'error' ? 'error' : 'claude';
    setState(pose, {}, { say: false, hold: 6000 });
    speak(text, mood, 6500);
  }

  function celebrate() {
    if (reduceMotion || !els.petals) return;
    const W = window.innerWidth;
    for (let i = 0; i < 22; i++) {
      const p = h('span', { class: 'petal' });
      const size = 8 + Math.random() * 8;
      const dur = 900 + Math.random() * 450;
      const delay = Math.random() * 250;
      p.style.cssText = `left:${(Math.random() * W).toFixed(0)}px;width:${size.toFixed(1)}px;height:${(size * 0.8).toFixed(1)}px;` +
        `--dx:${((Math.random() - 0.5) * 180).toFixed(0)}px;--rot:${(Math.random() * 360).toFixed(0)}deg;` +
        `animation-duration:${dur.toFixed(0)}ms;animation-delay:${delay.toFixed(0)}ms`;
      els.petals.append(p);
      setTimeout(() => p.remove(), dur + delay + 80);
    }
  }

  function setHidden(v) {
    hidden = v;
    local.set('texlite.mascot.hidden', v);
    applyState();
  }

  els.hideBtn.addEventListener('click', (e) => { e.stopPropagation(); setHidden(true); });
  els.showBtn.addEventListener('click', () => { setHidden(false); speak('我回来啦～', 'happy'); });
  els.figure.addEventListener('click', () => {
    els.box.classList.add('m-poke');
    setTimeout(() => els.box.classList.remove('m-poke'), 500);
    if (state === 'idle') speak(pickLine('idle', {}), 'info');
  });
  setInterval(() => {
    if (state === 'idle' && els.bubble.hidden && !document.hidden && !hidden && Math.random() < 0.45) speak(pickLine('idle', {}), 'info');
  }, 50000);

  applyState();
  return {
    setState, notify, celebrate,
    say: speak,
    isHidden: () => hidden,
    refreshTheme: applyState,
  };
}
