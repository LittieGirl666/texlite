// mascot.js — sidebar mascot card. The illustration (/img/mascot.webp) is shown exactly as drawn; state is
// conveyed around it (status label, ring colour, progress line, speech bubble) instead of altering the art.
// Theme overrides: state.theme.mascot[state] swaps the image for that state, state.theme.lines the lines.
import { local } from './api.js';
import { h } from './dialogs.js';

const DEFAULT_IMG = '/img/mascot.webp';
const LINES = {
  idle: ['今天也一起把论文写好吧。', '写累了就休息一下。', '⌘↵ 编译，⌘J 在 PDF 中定位。', '改动会自动保存，放心写。', '双击 PDF 可以回到对应的源码。'],
  compiling: ['正在编译第 {take} 次…', '编译中，请稍候。'],
  success: ['编译完成，共 {pages} 页。', '完成了，用时 {duration} 秒。', '这一版没有错误。'],
  error: ['{file} 第 {line} 行有问题，去看看吧。', '编译出错：{message}', '有错误需要处理。'],
  claude: ['Claude 修改了 {file}。', 'Claude 调用了 {tool}。', 'Claude 正在协助。'],
};
const LABELS = { idle: '待命', compiling: '编译中…', success: '完成', error: '有错误', claude: 'Claude 协作中' };
const STATES = Object.keys(LABELS);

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
  const img = els.figure.querySelector('.mascot-img');
  const label = els.figure.querySelector('.mascot-label');
  let state = 'idle';
  let stateTimer = null;
  let bubbleTimer = null;
  let hidden = local.get('texlite.mascot.hidden', false);
  const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function pickLine(s, vars) {
    const custom = app.theme && app.theme.lines && app.theme.lines[s];
    const pool = Array.isArray(custom) && custom.length ? custom : LINES[s] || [];
    const filled = pool.map((t) => fill(t, vars)).filter(Boolean);
    if (!filled.length) return null;
    return filled[Math.floor(Math.random() * filled.length)];
  }

  function applyState(vars = {}) {
    els.box.className = 'mascot m-state-' + state + (hidden ? ' hidden' : '');
    els.showBtn.hidden = !hidden;
    const custom = app.theme && app.theme.mascot && (app.theme.mascot[state] || app.theme.mascot.idle);
    const src = custom || DEFAULT_IMG;
    if (img && img.getAttribute('src') !== src) img.src = src;
    if (label) {
      let text = LABELS[state];
      if (state === 'success' && vars.pages) text = `完成 · ${vars.pages} 页`;
      if (state === 'error' && vars.file && vars.line) text = `${vars.file}:${vars.line}`;
      label.textContent = text;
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
    applyState(vars);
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

  // a light drift of real-looking petals (see /img/petal.svg) after a successful compile
  function celebrate() {
    if (reduceMotion || !els.petals) return;
    const W = window.innerWidth;
    for (let i = 0; i < 14; i++) {
      const p = h('span', { class: 'petal' });
      const size = 11 + Math.random() * 9;
      const dur = 3200 + Math.random() * 2200;
      const delay = Math.random() * 900;
      p.style.cssText = `left:${(Math.random() * W * 1.1 - W * 0.05).toFixed(0)}px;width:${size.toFixed(1)}px;height:${(size * 1.2).toFixed(1)}px;` +
        `--dx:${(-90 + Math.random() * 240).toFixed(0)}px;--rot:${(Math.random() * 360).toFixed(0)}deg;` +
        `animation-duration:${dur.toFixed(0)}ms;animation-delay:${delay.toFixed(0)}ms`;
      els.petals.append(p);
      setTimeout(() => p.remove(), dur + delay + 100);
    }
  }

  function setHidden(v) {
    hidden = v;
    local.set('texlite.mascot.hidden', v);
    applyState();
  }

  els.hideBtn.addEventListener('click', (e) => { e.stopPropagation(); setHidden(true); });
  els.showBtn.addEventListener('click', () => { setHidden(false); speak('我在这里。', 'info'); });
  els.figure.addEventListener('click', () => {
    els.box.classList.add('m-poke');
    setTimeout(() => els.box.classList.remove('m-poke'), 500);
    if (state === 'idle') speak(pickLine('idle', {}), 'info');
  });
  setInterval(() => {
    if (state === 'idle' && els.bubble.hidden && !document.hidden && !hidden && Math.random() < 0.35) speak(pickLine('idle', {}), 'info');
  }, 60000);

  applyState();
  return {
    setState, notify, celebrate,
    say: speak,
    isHidden: () => hidden,
    refreshTheme: () => applyState(),
  };
}
