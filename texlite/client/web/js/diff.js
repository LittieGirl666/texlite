// diff.js — tiny line diff (common prefix/suffix trim + LCS) and a unified diff renderer.
import { h } from './dialogs.js';

const splitLines = (t) => (t == null ? [] : String(t).split('\n'));

// ops: {t:'=', a, b} | {t:'-', a} | {t:'+', b}   (a/b are 0-based line indices)
export function diffLines(a, b) {
  let pre = 0;
  while (pre < a.length && pre < b.length && a[pre] === b[pre]) pre++;
  let suf = 0;
  while (suf < a.length - pre && suf < b.length - pre && a[a.length - 1 - suf] === b[b.length - 1 - suf]) suf++;
  const A = a.slice(pre, a.length - suf);
  const B = b.slice(pre, b.length - suf);
  const ops = [];
  for (let i = 0; i < pre; i++) ops.push({ t: '=', a: i, b: i });
  const n = A.length;
  const m = B.length;
  if (n * m > 4e6) {
    for (let i = 0; i < n; i++) ops.push({ t: '-', a: pre + i });
    for (let j = 0; j < m; j++) ops.push({ t: '+', b: pre + j });
  } else {
    const w = m + 1;
    const dp = new Uint32Array((n + 1) * (m + 1));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        dp[i * w + j] = A[i] === B[j] ? dp[(i + 1) * w + j + 1] + 1 : Math.max(dp[(i + 1) * w + j], dp[i * w + j + 1]);
      }
    }
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (A[i] === B[j]) { ops.push({ t: '=', a: pre + i, b: pre + j }); i++; j++; }
      else if (dp[(i + 1) * w + j] >= dp[i * w + j + 1]) { ops.push({ t: '-', a: pre + i }); i++; }
      else { ops.push({ t: '+', b: pre + j }); j++; }
    }
    while (i < n) ops.push({ t: '-', a: pre + i++ });
    while (j < m) ops.push({ t: '+', b: pre + j++ });
  }
  for (let k = 0; k < suf; k++) ops.push({ t: '=', a: a.length - suf + k, b: b.length - suf + k });
  return ops;
}

// 0-based indices of lines in newText that are new or changed relative to oldText.
export function changedLines(oldText, newText) {
  return diffLines(splitLines(oldText), splitLines(newText)).filter((o) => o.t === '+').map((o) => o.b);
}

export function renderDiff(oldText, newText, { context = 3 } = {}) {
  const a = splitLines(oldText);
  const b = splitLines(newText);
  const ops = diffLines(a, b);
  const box = h('div', { class: 'diff' });
  const rows = [];
  const row = (cls, na, nb, sign, text) => h('div', { class: 'diff-row ' + cls },
    h('span', { class: 'diff-no' }, na == null ? '' : na + 1), h('span', { class: 'diff-no' }, nb == null ? '' : nb + 1),
    h('span', { class: 'diff-sign' }, sign), h('span', {}, text));
  let k = 0;
  if (!ops.some((o) => o.t !== '=')) return h('div', { class: 'empty-note' }, '两个版本完全相同');
  while (k < ops.length) {
    if (ops[k].t !== '=') {
      const o = ops[k];
      rows.push(o.t === '-' ? row('diff-del', o.a, null, '−', a[o.a]) : row('diff-add', null, o.b, '+', b[o.b]));
      k++;
      continue;
    }
    let end = k;
    while (end < ops.length && ops[end].t === '=') end++;
    const run = end - k;
    const head = k === 0 ? 0 : context;
    const tail = end === ops.length ? 0 : context;
    if (run > head + tail + 1) {
      for (let x = k; x < k + head; x++) rows.push(row('', ops[x].a, ops[x].b, ' ', a[ops[x].a]));
      rows.push(h('div', { class: 'diff-skip' }, `… ${run - head - tail} 行未变 …`));
      for (let x = end - tail; x < end; x++) rows.push(row('', ops[x].a, ops[x].b, ' ', a[ops[x].a]));
    } else {
      for (let x = k; x < end; x++) rows.push(row('', ops[x].a, ops[x].b, ' ', a[ops[x].a]));
    }
    k = end;
  }
  box.append(...rows);
  return box;
}
