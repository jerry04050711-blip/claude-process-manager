// Claude 程序管理 — 前端
// 安全：資料一律以 textContent／createElement 插入，不使用 innerHTML；
//       配合 CSP style-src 'self'：只用 CSSOM（el.style.setProperty）與 Web Animations，不寫 style 屬性。
'use strict';

(function () {
  const REFRESH_MS = 15000;
  const XRW = 'claude-proc-manager';
  const MAX_ITEMS = 40;

  const STATUS = {
    idle: { label: '閒置', tone: 'green' },
    active: { label: '可能執行中', tone: 'blue' },
    busy_children: { label: '有背景工作', tone: 'indigo' },
    unknown: { label: '無法辨識', tone: 'gray' }
  };
  const RESULT = {
    terminated: { label: '已結束', tone: 'green' },
    refused: { label: '已拒絕', tone: 'red' },
    still_running: { label: '仍在執行', tone: 'orange' },
    opened: { label: '已開啟', tone: 'blue' },
    failed: { label: '失敗', tone: 'red' }
  };
  const PRESET_MIN = { '1': 60, '6': 360, '24': 1440, all: 0 };
  const PRESET_TEXT = { '1': '閒置超過 1 小時', '6': '閒置超過 6 小時', '24': '閒置超過 24 小時', all: '全部閒置' };
  const TOAST_ICON = { status: 'info', completion: 'check', warning: 'warn', error: 'error' };

  const $ = (id) => document.getElementById(id);
  const mqReduce = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;
  const reduced = () => !!(mqReduce && mqReduce.matches);
  const SPRING = (window.CSS && CSS.supports && CSS.supports('transition-timing-function', 'linear(0, 1)'))
    ? 'linear(0, 0.0576, 0.1806, 0.3213, 0.4558, 0.5736, 0.6717, 0.7507, 0.8127, 0.8606, 0.897, 0.9243, 0.9447, 0.9598, 0.9709, 0.979, 0.9849, 0.9892, 0.9923, 0.9945, 0.9961, 0.9972, 0.998, 0.9986, 1)'
    : 'cubic-bezier(0.2, 0.8, 0.2, 1)';
  const SPRING_MS = 520;
  const EXIT_MS = 240;

  const state = {
    data: null,
    selected: new Set(), // key = pid|session_id
    preset: null,
    loading: false,
    reloadPending: null,
    busy: false,
    rendered: false,
    days: 14,
    query: '',
    maxRss: 1,
    lastTrigger: null,
    pendingRows: null,
    rowMap: new Map(),
    termMap: new Map(),
    closedMap: new Map(),
    segMap: new Map(),
    segFocusKey: null
  };
  let uid = 0;

  // ───────── 小工具 ─────────

  function el(tag, opts, children) {
    const node = document.createElement(tag);
    if (opts) {
      for (const [k, v] of Object.entries(opts)) {
        if (v === undefined || v === null) continue;
        if (k === 'text') node.textContent = v;
        else if (k === 'cls') node.className = v;
        else if (k === 'dataset') Object.assign(node.dataset, v);
        else node.setAttribute(k, v);
      }
    }
    (children || []).forEach((c) => {
      if (c === null || c === undefined) return;
      node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
    });
    return node;
  }
  function icon(name) { return el('span', { cls: 'icon icon-' + name, 'aria-hidden': 'true' }); }
  function setText(node, v) { const s = String(v); if (node.textContent !== s) node.textContent = s; }
  function setAttr(node, k, v) {
    if (v === null || v === undefined || v === '') { if (node.hasAttribute(k)) node.removeAttribute(k); return; }
    if (node.getAttribute(k) !== v) node.setAttribute(k, v);
  }
  function keyOf(d) { return d.pid + '|' + d.session_id; }
  function isSelectable(d) { return !!(d && d.can_terminate && d.session_id); }
  function shortModel(m) { return m ? String(m).replace(/^claude-/, '') : ''; }

  function fmtMB(mb) {
    if (mb === null || mb === undefined) return '–';
    if (mb >= 1024) return (mb / 1024).toFixed(2) + ' GB';
    return Math.round(mb) + ' MB';
  }
  function fmtDuration(sec) {
    if (sec === null || sec === undefined) return '–';
    const d = Math.floor(sec / 86400);
    const h = Math.floor((sec % 86400) / 3600);
    const m = Math.floor((sec % 3600) / 60);
    if (d > 0) return d + ' 天 ' + h + ' 小時';
    if (h > 0) return h + ' 小時 ' + m + ' 分';
    return m + ' 分';
  }
  function fmtRelative(ms) {
    if (!ms) return '–';
    const diff = Math.max(0, Date.now() - ms);
    const min = Math.floor(diff / 60000);
    if (min < 1) return '剛剛';
    if (min < 60) return min + ' 分鐘前';
    const hr = Math.floor(min / 60);
    if (hr < 24) return hr + ' 小時前';
    const day = Math.floor(hr / 24);
    if (day < 30) return day + ' 天前';
    return Math.floor(day / 30) + ' 個月前';
  }
  function fmtAbs(ms) {
    if (!ms) return '';
    try { return new Date(ms).toLocaleString('zh-TW', { hour12: false }); } catch (e) { return ''; }
  }
  function storeGet(k) { try { return window.localStorage.getItem(k); } catch (e) { return null; } }
  function storeSet(k, v) { try { window.localStorage.setItem(k, v); } catch (e) { /* 無痕或封鎖時忽略 */ } }

  // 數值短暫過渡（不支援減少動態時直接設定）
  const tweenIds = new WeakMap();
  function setNumber(node, value, format) {
    const prev = node._v;
    node._v = value;
    if (prev === undefined || prev === value || reduced() || !state.rendered) {
      tweenIds.delete(node);
      setText(node, format(value));
      return;
    }
    const id = {};
    tweenIds.set(node, id);
    const start = performance.now();
    const dur = 480;
    const step = (now) => {
      if (tweenIds.get(node) !== id) return;
      const t = Math.min(1, (now - start) / dur);
      const e = 1 - Math.pow(1 - t, 3);
      setText(node, format(prev + (value - prev) * e));
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
  function setMem(numNode, unitNode, mb) {
    const gb = mb >= 1024;
    setText(unitNode, gb ? 'GB' : 'MB');
    setNumber(numNode, mb, (v) => (gb ? (v / 1024).toFixed(2) : String(Math.round(v))));
  }

  // ───────── 動畫（Web Animations；只動 transform／opacity，列離場依規格加高度收合） ─────────

  function animateEnter(node) {
    if (!node.animate) return;
    if (reduced()) { node.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 200, easing: 'ease' }); return; }
    node.animate([
      { opacity: 0, transform: 'translateY(-0.375rem)' },
      { opacity: 1, transform: 'none' }
    ], { duration: SPRING_MS, easing: SPRING });
  }
  function animateLeave(node) {
    if (node._leaving) return node._leaving;
    node.classList.add('is-leaving');
    node.setAttribute('aria-hidden', 'true');
    node.inert = true;
    const done = () => { if (node.parentNode) node.parentNode.removeChild(node); };
    if (!node.animate) { done(); node._leaving = Promise.resolve(); return node._leaving; }
    let anim;
    if (reduced()) {
      anim = node.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 200, easing: 'ease', fill: 'forwards' });
    } else {
      const h = node.getBoundingClientRect().height;
      anim = node.animate([
        { opacity: 1, height: h + 'px', transform: 'scale(1)' },
        { opacity: 0, height: h + 'px', transform: 'scale(0.98)', offset: 0.4 },
        { opacity: 0, height: '0px', paddingTop: '0px', paddingBottom: '0px', transform: 'scale(0.98)' }
      ], { duration: 460, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)', fill: 'forwards' });
    }
    node._leaving = anim.finished.then(done, done);
    return node._leaving;
  }

  // 依 key 差異更新：新增列淡入、移除列收合、既有列就地更新（不整個重繪，保留捲動與焦點）
  function placeInOrder(container, els) {
    let cursor = container.firstElementChild;
    for (const node of els) {
      while (cursor && cursor.classList.contains('is-leaving')) cursor = cursor.nextElementSibling;
      if (cursor === node) { cursor = cursor.nextElementSibling; continue; }
      container.insertBefore(node, cursor);
    }
  }
  function reconcile(map, groups, keyFn, create, update) {
    const seen = new Set();
    const fresh = [];
    for (const g of groups) {
      const els = [];
      for (const item of g.items) {
        const k = keyFn(item);
        seen.add(k);
        let rec = map.get(k);
        if (!rec) { rec = create(item, k); map.set(k, rec); fresh.push(rec.el); }
        update(rec, item, k);
        els.push(rec.el);
      }
      placeInOrder(g.container, els);
    }
    for (const [k, rec] of Array.from(map)) {
      if (!seen.has(k)) { map.delete(k); animateLeave(rec.el); }
    }
    if (state.rendered) fresh.forEach(animateEnter);
  }

  // ───────── toast／HUD（status／completion／warning／error） ─────────

  function toast(kind, msg, opts) {
    const box = $('toasts');
    const close = el('button', { type: 'button', cls: 'toast-close', 'aria-label': '關閉通知' }, [icon('xmark')]);
    const t = el('div', { cls: 'toast toast-' + kind }, [
      icon(TOAST_ICON[kind] || 'info'),
      el('div', { cls: 'toast-text' }, [
        el('div', { cls: 'toast-msg', text: msg }),
        opts && opts.detail ? el('div', { cls: 'toast-detail', text: opts.detail }) : null
      ]),
      close
    ]);
    box.appendChild(t);
    const live = Array.from(box.children).filter((x) => !x._gone);
    if (live.length > 4) live.slice(0, live.length - 4).forEach((x) => x._dismiss && x._dismiss());
    void t.offsetWidth;
    t.classList.add('is-in');
    const dismiss = () => {
      if (t._gone) return;
      t._gone = true;
      t.classList.remove('is-in');
      setTimeout(() => t.remove(), reduced() ? 220 : EXIT_MS + 40);
    };
    t._dismiss = dismiss;
    close.addEventListener('click', dismiss);
    const ms = opts && opts.sticky ? 0 : (kind === 'error' ? 9000 : kind === 'warning' ? 7000 : 4500);
    if (ms) setTimeout(dismiss, ms);
    return dismiss;
  }

  // ───────── API ─────────

  async function api(path, opts) {
    const init = Object.assign({ cache: 'no-store', credentials: 'same-origin' }, opts || {});
    if (init.method === 'POST') {
      init.headers = { 'Content-Type': 'application/json', 'X-Requested-With': XRW };
    }
    const res = await fetch(path, init);
    let body = null;
    try { body = await res.json(); } catch (e) { body = null; }
    if (!res.ok && !(body && body.results)) {
      const msg = (body && body.error) ? body.error : ('HTTP ' + res.status);
      const err = new Error(msg);
      err.body = body;
      throw err;
    }
    return body;
  }

  // ───────── 載入與渲染 ─────────

  async function load({ manual = false } = {}) {
    // 保留載入期間排入的手動刷新及最新天數。
    if (state.loading) {
      state.reloadPending = { manual: manual || Boolean(state.reloadPending && state.reloadPending.manual) };
      return;
    }
    state.loading = true;
    state.reloadPending = null;
    const btn = $('refreshBtn');
    btn.classList.add('is-loading');
    btn.setAttribute('aria-busy', 'true');
    const started = performance.now();
    try {
      const query = 'days=' + encodeURIComponent(state.days) + (manual ? '&refresh=1' : '');
      const data = await api('/api/state?' + query);
      state.data = data;
      $('errorBar').hidden = true;
      render();
      setText($('updated'), '更新於 ' + new Date(data.generated_ms).toLocaleTimeString('zh-TW', { hour12: false }));
    } catch (e) {
      const bar = $('errorBar');
      bar.textContent = '';
      bar.appendChild(icon('error'));
      bar.appendChild(el('span', { text: '讀取狀態失敗：' + e.message + '（15 秒後自動重試）' }));
      bar.hidden = false;
    } finally {
      state.loading = false;
      if (state.reloadPending) {
        load(state.reloadPending);
      } else {
        // 手動刷新時讓旋轉至少持續 0.5 秒，按下才看得到回饋
        const wait = manual ? Math.max(0, 500 - (performance.now() - started)) : 0;
        setTimeout(() => {
          if (state.loading) return;
          btn.classList.remove('is-loading');
          btn.removeAttribute('aria-busy');
        }, wait);
      }
    }
  }

  function presetKeys(p) {
    if (!state.data) return [];
    const min = PRESET_MIN[p];
    return state.data.desktop
      .filter((x) => isSelectable(x) && (p === 'all' || (x.idle_minutes !== null && x.idle_minutes >= min)))
      .map(keyOf);
  }
  function sameSet(arr, set) { return arr.length === set.size && arr.every((k) => set.has(k)); }

  function render() {
    const d = state.data;
    if (!d) return;
    // 保留勾選：只留下仍存在且可結束的
    const valid = new Set(d.desktop.filter(isSelectable).map(keyOf));
    for (const k of Array.from(state.selected)) if (!valid.has(k)) state.selected.delete(k);
    if (state.preset && !sameSet(presetKeys(state.preset), state.selected)) state.preset = null;

    renderSummary(d);
    renderGovernor(d.governor || []);
    renderDesktop(d.desktop);
    renderMemBar(d);
    renderTerminal(d.terminal);
    renderClosed(d.closed);
    updateSelectionUi();
    state.rendered = true;
  }

  function renderSummary(d) {
    const s = d.summary;
    setNumber($('sumTotal'), s.total, (v) => String(Math.round(v)));
    setText($('sumSplit'), 'Desktop ' + s.desktop + ' · 終端機 ' + s.terminal);
    setMem($('sumRss'), $('sumRssUnit'), s.total_rss_mb || 0);
    const free = d.desktop.filter(isSelectable).reduce((a, x) => a + (x.rss_mb || 0), 0);
    setMem($('sumFree'), $('sumFreeUnit'), free);
    setText($('sumIdle'), s.idle + ' 個閒置程序可結束');
  }

  function renderGovernor(lines) {
    const bar = $('governorBar');
    const atCap = lines.some((l) => l.indexOf('at cap') >= 0);
    const pressure = lines.some((l) => l.indexOf('memory pressure') >= 0);
    if (!atCap && !pressure) { bar.hidden = true; bar.textContent = ''; return; }
    const sig = (atCap ? 'c' : '') + (pressure ? 'p' : '') + '|' + (lines[lines.length - 1] || '');
    if (bar._sig === sig && !bar.hidden) return;
    bar._sig = sig;
    bar.textContent = '';
    const pills = el('div', { cls: 'gov-pills' }, [
      atCap ? el('span', { cls: 'pill pill-solid-orange', text: '已達程序上限' }) : null,
      pressure ? el('span', { cls: 'pill pill-solid-orange', text: '記憶體壓力' }) : null
    ]);
    const parts = [];
    if (atCap) parts.push('App 已達同時程序上限（at cap），打開舊 session 時不會預熱程序');
    if (pressure) parts.push('App 回報記憶體壓力（memory pressure）');
    const text = el('div', { cls: 'gov-text' }, [
      el('span', { text: parts.join('；') + '。結束閒置程序可釋放名額與記憶體。' }),
      el('small', { cls: 'gov-log', text: '最近一筆日誌：' + (lines[lines.length - 1] || '') })
    ]);
    bar.appendChild(icon('warn'));
    bar.appendChild(pills);
    bar.appendChild(text);
    const wasHidden = bar.hidden;
    bar.hidden = false;
    if (wasHidden && state.rendered) animateEnter(bar);
  }

  // ───── Desktop session 列 ─────

  function createSessionRow(r, key) {
    const id = 'cb-' + (++uid);
    const cb = el('input', { type: 'checkbox', cls: 'check', id: id });
    cb.addEventListener('change', () => toggleSelect(key, cb.checked));
    const title = el('span', { cls: 'srow-title' });
    const sub = el('span', { cls: 'srow-sub' });
    const reason = el('span', { cls: 'srow-reason' });
    const main = el('label', { cls: 'srow-main', for: id }, [title, sub, reason]);
    const memVal = el('span', { cls: 'mem-val' });
    const barFill = el('i');
    const lastVal = el('span', { cls: 'last-val' });
    const upVal = el('span', { cls: 'up-val' });
    const pill = el('span', { cls: 'pill pill-dot' });
    const btn = el('button', { type: 'button', cls: 'btn btn-sm btn-destructive-tinted', text: '結束' });
    const btnWrap = el('span', { cls: 'srow-action' }, [btn]);
    const li = el('li', { cls: 'srow', dataset: { key: key } }, [
      el('span', { cls: 'srow-check' }, [cb]),
      main,
      el('div', { cls: 'srow-mem' }, [memVal, el('span', { cls: 'minibar', 'aria-hidden': 'true' }, [barFill])]),
      el('div', { cls: 'srow-last' }, [lastVal, upVal]),
      el('div', { cls: 'srow-status' }, [pill]),
      btnWrap
    ]);
    const rec = { el: li, cb, title, sub, reason, memVal, barFill, lastVal, upVal, pill, btn, btnWrap, data: r };
    btn.addEventListener('click', () => { if (rec.data) confirmAndTerminate([rec.data], btn); });
    return rec;
  }

  function updateSessionRow(rec, r, key) {
    rec.data = r;
    const sel = isSelectable(r);
    const st = STATUS[r.status] || { label: r.status, tone: 'gray' };
    setText(rec.title, r.title);
    const model = shortModel(r.model) + (r.effort ? '·' + r.effort : '');
    setText(rec.sub, [r.folder || '–', model || '–', 'PID ' + r.pid].join(' · '));
    setAttr(rec.sub, 'title', [r.cwd || '', r.model ? '模型 ' + r.model + (r.effort ? '（effort ' + r.effort + '）' : '') : ''].filter(Boolean).join('\n'));
    rec.reason.hidden = sel;
    if (!sel) {
      setText(rec.reason, r.reason || '');
      rec.reason.className = 'srow-reason tone-' + st.tone;
    }
    setText(rec.memVal, fmtMB(r.rss_mb));
    rec.barFill.style.setProperty('--p', Math.min(1, (r.rss_mb || 0) / state.maxRss).toFixed(4));
    setText(rec.lastVal, fmtRelative(r.last_activity_ms));
    setAttr(rec.lastVal, 'title', fmtAbs(r.last_activity_ms));
    const up = r.uptime ? r.uptime.seconds : (r.uptime_seconds !== undefined ? r.uptime_seconds : null);
    setText(rec.upVal, '存活 ' + fmtDuration(up));
    setAttr(rec.upVal, 'title', r.uptime && r.uptime.etime ? 'etime ' + r.uptime.etime : '');
    const pillCls = 'pill pill-dot pill-' + st.tone;
    if (rec.pill.className !== pillCls) rec.pill.className = pillCls;
    setText(rec.pill, st.label);
    setAttr(rec.pill, 'title', r.reason || '');

    const on = sel && state.selected.has(key);
    rec.cb.disabled = !sel;
    if (rec.cb.checked !== on) rec.cb.checked = on;
    setAttr(rec.cb, 'aria-label', sel ? '勾選「' + r.title + '」' : '無法勾選「' + r.title + '」：' + (r.reason || ''));
    setAttr(rec.cb, 'title', sel ? '' : (r.reason || ''));
    rec.el.classList.toggle('is-selected', on);
    rec.el.classList.toggle('is-busy', !sel);
    rec.btn.disabled = !sel || state.busy;
    setAttr(rec.btn, 'aria-label', sel ? '結束「' + r.title + '」的程序' : '無法結束「' + r.title + '」：' + (r.reason || ''));
    setAttr(rec.btnWrap, 'title', sel ? '送出 SIGTERM 結束此閒置程序' : (r.reason || ''));
  }

  function renderDesktop(rows) {
    const idle = rows.filter(isSelectable);
    const busy = rows.filter((r) => !isSelectable(r));
    state.maxRss = Math.max(1, ...rows.map((r) => r.rss_mb || 0));
    reconcile(state.rowMap, [
      { container: $('idleList'), items: idle },
      { container: $('busyList'), items: busy }
    ], keyOf, createSessionRow, updateSessionRow);
    setText($('idleCount'), idle.length);
    setText($('busyCount'), busy.length);
    $('idleEmpty').textContent = '目前沒有可結束的閒置程序';
    $('idleEmpty').hidden = idle.length > 0;
    $('busyEmpty').hidden = busy.length > 0;
  }

  // ───── 記憶體分布橫條 ─────

  function renderMemBar(d) {
    const items = [];
    const byMb = (a, b) => b.mb - a.mb;
    const idle = [], busy = [], term = [];
    d.desktop.forEach((r) => {
      const sel = isSelectable(r);
      (sel ? idle : busy).push({
        key: 'd:' + keyOf(r), kind: sel ? 'idle' : 'busy', title: r.title, mb: r.rss_mb || 0,
        rowKey: keyOf(r), status: (STATUS[r.status] || { label: r.status }).label
      });
    });
    d.terminal.forEach((t) => term.push({ key: 't:' + t.pid, kind: 'term', title: '終端機 PID ' + t.pid, mb: t.rss_mb || 0, status: '終端機（唯讀）' }));
    items.push(...idle.sort(byMb), ...busy.sort(byMb), ...term.sort(byMb));
    const total = items.reduce((a, x) => a + x.mb, 0) || 1;
    const bar = $('memBar');
    reconcileSegs(bar, items, total);
  }

  function reconcileSegs(bar, items, total) {
    const seen = new Set();
    const els = [];
    items.forEach((it) => {
      seen.add(it.key);
      let seg = state.segMap.get(it.key);
      if (!seg) {
        seg = el('button', { type: 'button', cls: 'seg', tabindex: '-1' });
        seg.addEventListener('mouseenter', () => showTip(seg));
        seg.addEventListener('mouseleave', () => { if (document.activeElement !== seg) hideTip(); });
        seg.addEventListener('focus', () => { state.segFocusKey = seg._item.key; setRoving(seg); showTip(seg); });
        seg.addEventListener('blur', hideTip);
        seg.addEventListener('click', (ev) => jumpTo(seg._item, ev.detail === 0));
        state.segMap.set(it.key, seg);
      }
      seg._item = it;
      const pct = (it.mb / total) * 100;
      seg._pct = pct;
      seg.className = 'seg seg-' + it.kind;
      seg.style.flexGrow = String(Math.max(it.mb, 0.01));
      setAttr(seg, 'aria-label', it.title + '：' + fmtMB(it.mb) + '，' + it.status + '，佔 ' + pct.toFixed(1) + '%');
      els.push(seg);
    });
    for (const [k, seg] of Array.from(state.segMap)) {
      if (!seen.has(k)) { state.segMap.delete(k); if (document.activeElement === seg) hideTip(); seg.remove(); }
    }
    placeInOrder(bar, els);
    const current = state.segMap.get(state.segFocusKey) || els[0];
    if (current) setRoving(current);
    if (bar._tipFor && !state.segMap.has(bar._tipFor)) hideTip();
  }
  function setRoving(seg) {
    state.segMap.forEach((s) => { const v = s === seg ? '0' : '-1'; if (s.getAttribute('tabindex') !== v) s.setAttribute('tabindex', v); });
  }
  function showTip(seg) {
    const it = seg._item;
    if (!it) return;
    const tip = $('memTip');
    setText($('memTipTitle'), it.title);
    setText($('memTipSub'), fmtMB(it.mb) + ' · ' + it.status + ' · 佔 ' + seg._pct.toFixed(1) + '%');
    tip.hidden = false;
    $('memBar')._tipFor = it.key;
    const wrap = $('memBarWrap').getBoundingClientRect();
    const r = seg.getBoundingClientRect();
    const tw = tip.offsetWidth;
    let x = r.left - wrap.left + r.width / 2 - tw / 2;
    x = Math.max(0, Math.min(x, wrap.width - tw));
    tip.style.transform = 'translateX(' + Math.round(x) + 'px)';
  }
  function hideTip() { $('memTip').hidden = true; $('memBar')._tipFor = null; }
  function jumpTo(it, fromKeyboard) {
    const smooth = reduced() ? 'auto' : 'smooth';
    if (it.kind === 'term') {
      const g = $('terminalGroup');
      g.open = true;
      const rec = state.termMap.get(it.key.slice(2));
      const target = rec ? rec.el : g;
      target.scrollIntoView({ block: 'center', behavior: smooth });
      return;
    }
    const rec = state.rowMap.get(it.rowKey);
    if (!rec) return;
    rec.el.scrollIntoView({ block: 'center', behavior: smooth });
    rec.el.classList.remove('is-flash');
    void rec.el.offsetWidth;
    rec.el.classList.add('is-flash');
    setTimeout(() => rec.el.classList.remove('is-flash'), 1500);
    if (fromKeyboard) {
      const target = rec.cb.disabled ? null : rec.cb;
      if (target) target.focus({ preventScroll: true });
    }
  }

  // ───── 終端機（唯讀） ─────

  function createTermRow(r) {
    const title = el('span', { cls: 'trow-title' });
    const meta = el('span', { cls: 'trow-meta' });
    const cwd = el('span', { cls: 'mono' });
    const args = el('span', { cls: 'mono' });
    const chain = el('span', { cls: 'mono' });
    const li = el('li', { cls: 'trow' }, [
      el('div', { cls: 'trow-head' }, [title, meta]),
      el('div', { cls: 'trow-line' }, [el('span', { cls: 'trow-key', text: '工作資料夾' }), cwd]),
      el('div', { cls: 'trow-line' }, [el('span', { cls: 'trow-key', text: '參數' }), args]),
      el('div', { cls: 'trow-line' }, [el('span', { cls: 'trow-key', text: '父程序鏈' }), chain])
    ]);
    return { el: li, title, meta, cwd, args, chain };
  }
  function updateTermRow(rec, r) {
    setText(rec.title, 'PID ' + r.pid);
    setText(rec.meta, fmtMB(r.rss_mb) + ' · 存活 ' + fmtDuration(r.uptime ? r.uptime.seconds : null));
    setAttr(rec.meta, 'title', r.uptime && r.uptime.etime ? 'etime ' + r.uptime.etime : '');
    setText(rec.cwd, r.cwd || '–');
    setText(rec.args, (r.args || []).join(' ') || '–');
    setText(rec.chain, (r.parent_chain || []).join(' ← ') || '–');
  }
  function renderTerminal(rows) {
    reconcile(state.termMap, [{ container: $('termList'), items: rows }], (r) => String(r.pid), createTermRow, updateTermRow);
    setText($('termCount'), rows.length);
    $('termEmpty').hidden = rows.length > 0;
  }

  // ───── 已關閉的 session ─────

  function createClosedRow(r) {
    const title = el('span', { cls: 'crow-title' });
    const sub = el('span', { cls: 'crow-sub' });
    const last = el('span', { cls: 'crow-last' });
    const btn = el('button', { type: 'button', cls: 'btn btn-sm btn-tinted' }, [icon('open'), el('span', { text: '在 App 開啟' })]);
    const li = el('li', { cls: 'crow' }, [
      el('div', { cls: 'crow-main' }, [title, sub]),
      last,
      el('span', { cls: 'crow-action' }, [btn])
    ]);
    const rec = { el: li, title, sub, last, btn, data: r, pending: false };
    btn.addEventListener('click', () => openSession(rec));
    return rec;
  }
  function updateClosedRow(rec, r) {
    rec.data = r;
    setText(rec.title, r.title);
    setText(rec.sub, [r.folder || '–', shortModel(r.model) || '–'].join(' · '));
    setText(rec.last, fmtRelative(r.last_activity_ms));
    setAttr(rec.last, 'title', fmtAbs(r.last_activity_ms));
    setAttr(rec.btn, 'aria-label', '在 App 開啟「' + r.title + '」');
  }
  function renderClosed(rows) {
    reconcile(state.closedMap, [{ container: $('closedList'), items: rows }], (r) => r.session_id, createClosedRow, updateClosedRow);
    applyClosedFilter();
  }
  function applyClosedFilter() {
    const q = state.query.trim().toLowerCase();
    let shown = 0;
    let total = 0;
    state.closedMap.forEach((rec) => {
      total++;
      const r = rec.data;
      const hit = !q || String(r.title).toLowerCase().indexOf(q) >= 0 || String(r.folder || '').toLowerCase().indexOf(q) >= 0;
      if (rec.el.hidden === hit) rec.el.hidden = !hit;
      if (hit) shown++;
    });
    setText($('closedCount'), q ? shown + '／' + total : total);
    const empty = $('closedEmpty');
    if (total === 0) { empty.textContent = '最近 ' + state.days + ' 天內沒有已關閉的 session'; empty.hidden = false; }
    else if (shown === 0) { empty.textContent = '沒有符合「' + state.query.trim() + '」的 session'; empty.hidden = false; }
    else empty.hidden = true;
  }

  // ───────── 選取與批次 ─────────

  function selectedRows() {
    return state.data ? state.data.desktop.filter((x) => isSelectable(x) && state.selected.has(keyOf(x))) : [];
  }
  function toggleSelect(key, on) {
    if (on) state.selected.add(key); else state.selected.delete(key);
    state.preset = null;
    syncSelection();
  }
  function syncSelection() {
    state.rowMap.forEach((rec, k) => {
      const on = isSelectable(rec.data) && state.selected.has(k);
      if (rec.cb.checked !== on) rec.cb.checked = on;
      rec.el.classList.toggle('is-selected', on);
    });
    updateSelectionUi();
  }
  function clearSelection() {
    state.selected.clear();
    state.preset = null;
    syncSelection();
  }
  function applyPreset(p) {
    if (state.busy || !state.data) return;
    if (state.preset === p) { clearSelection(); toast('status', '已清除勾選'); return; }
    const keys = presetKeys(p);
    state.selected = new Set(keys);
    state.preset = keys.length ? p : null;
    syncSelection();
    if (keys.length) toast('status', '已勾選' + PRESET_TEXT[p] + '的 ' + keys.length + ' 個程序');
    else toast('warning', '沒有' + PRESET_TEXT[p] + '的程序');
  }

  function updateSelectionUi() {
    const rows = selectedRows();
    const n = rows.length;
    const mb = rows.reduce((a, x) => a + (x.rss_mb || 0), 0);
    const bar = $('actionBar');
    const visible = n > 0;
    if (!visible && bar.contains(document.activeElement)) $('hSessions').focus({ preventScroll: true });
    bar.classList.toggle('is-visible', visible);
    bar.inert = !visible;
    bar.setAttribute('aria-hidden', visible ? 'false' : 'true');
    document.body.classList.toggle('has-selection', visible);
    setText($('abCount'), '已選 ' + n + ' 個');
    const free = $('abFree');
    if (n > MAX_ITEMS) { setText(free, '一次最多結束 ' + MAX_ITEMS + ' 個，請減少勾選'); free.classList.add('is-warn'); }
    else { setText(free, '可釋放 ' + fmtMB(mb)); free.classList.remove('is-warn'); }
    const tb = $('terminateSelBtn');
    setText(tb, '結束 ' + n + ' 個程序');
    tb.disabled = n === 0 || n > MAX_ITEMS || state.busy;
    $('clearSelBtn').disabled = n === 0;
    document.querySelectorAll('#presetSeg .seg-btn').forEach((b) => {
      b.setAttribute('aria-pressed', state.preset === b.dataset.preset ? 'true' : 'false');
    });
    state.rowMap.forEach((rec) => { rec.btn.disabled = !isSelectable(rec.data) || state.busy; });
  }

  // ───────── 確認對話框（modal sheet） ─────────

  function confirmAndTerminate(rows, trigger) {
    if (state.busy || !rows.length) return;
    if (rows.length > MAX_ITEMS) { toast('warning', '一次最多結束 ' + MAX_ITEMS + ' 個，請減少勾選'); return; }
    const dlg = $('confirmDlg');
    if (dlg.open) return;
    state.lastTrigger = trigger || document.activeElement;
    state.pendingRows = rows;
    const list = $('dlgList');
    list.textContent = '';
    let total = 0;
    rows.forEach((r) => {
      total += r.rss_mb || 0;
      list.appendChild(el('li', null, [
        el('span', { cls: 'li-title', text: r.title }),
        el('span', { cls: 'li-sub', text: (r.folder || '–') + ' · PID ' + r.pid + ' · ' + fmtMB(r.rss_mb) + ' · ' + fmtRelative(r.last_activity_ms) })
      ]));
    });
    setText($('dlgCount'), rows.length);
    setText($('dlgTotal'), fmtMB(total));
    setText($('dlgOk'), rows.length === 1 ? '結束程序' : '結束 ' + rows.length + ' 個程序');
    if (typeof dlg.showModal !== 'function') {
      state.pendingRows = null;
      if (window.confirm('確定結束 ' + rows.length + ' 個程序？對話紀錄不受影響；之後在 App 打開並送出訊息即可恢復；Remote Control 需重新開啟。')) doTerminate(rows);
      return;
    }
    // 背景「往後退」的縮放以目前視窗中心為原點，避免捲到下方時內容跳動
    const wrap = $('main');
    wrap.style.transformOrigin = '50% ' + Math.round(window.scrollY + window.innerHeight / 2 - wrap.offsetTop) + 'px';
    dlg.showModal();
    // 清單可捲動時才讓它可用鍵盤聚焦
    if (list.scrollHeight > list.clientHeight + 1) { list.setAttribute('tabindex', '0'); list.setAttribute('aria-label', '將結束的 session 清單'); }
    else { list.removeAttribute('tabindex'); list.removeAttribute('aria-label'); }
    document.body.classList.add('modal-open');
    $('dlgCancel').focus();
    void dlg.offsetWidth; // 強制 reflow 後再加 class，轉場從起始狀態開始（不依賴 rAF，背景分頁也不會卡住）
    dlg.classList.add('is-open');
  }

  function closeDialog(confirmed) {
    const dlg = $('confirmDlg');
    if (!dlg.open || dlg._closing) return;
    dlg._closing = true;
    const rows = state.pendingRows;
    state.pendingRows = null;
    dlg.classList.remove('is-open');
    document.body.classList.remove('modal-open');
    setTimeout(() => {
      // _closing 保留到非同步的 close 事件，讓該事件知道是本程式關閉、不要重複還原焦點
      if (dlg.open) dlg.close(); else dlg._closing = false;
      restoreFocus();
      if (confirmed && rows) doTerminate(rows);
    }, reduced() ? 200 : EXIT_MS);
  }

  function restoreFocus() {
    const t = state.lastTrigger;
    state.lastTrigger = null;
    if (t && document.contains(t) && !t.disabled && t.getClientRects().length && !t.closest('[inert]')) { t.focus(); return; }
    const tb = $('terminateSelBtn');
    if (!tb.disabled && $('actionBar').classList.contains('is-visible')) { tb.focus(); return; }
    $('hSessions').focus({ preventScroll: true });
  }

  function trapFocus(ev) {
    if (ev.key !== 'Tab') return;
    const dlg = $('confirmDlg');
    const f = Array.from(dlg.querySelectorAll('button:not([disabled]), [tabindex="0"]')).filter((x) => x.getClientRects().length);
    if (!f.length) return;
    const first = f[0];
    const last = f[f.length - 1];
    if (ev.shiftKey && (document.activeElement === first || !dlg.contains(document.activeElement))) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && (document.activeElement === last || !dlg.contains(document.activeElement))) { ev.preventDefault(); first.focus(); }
  }

  // ───────── 動作 ─────────

  async function doTerminate(rows) {
    state.busy = true;
    updateSelectionUi();
    const dismissStatus = toast('status', '正在結束 ' + rows.length + ' 個程序…', { sticky: true });
    let results = [];
    try {
      const items = rows.slice(0, MAX_ITEMS).map((r) => ({ pid: r.pid, session_id: r.session_id }));
      const res = await api('/api/terminate', { method: 'POST', body: JSON.stringify({ items: items }) });
      results = (res && res.results) || [];
    } catch (e) {
      toast('error', '結束失敗：' + e.message);
    }
    dismissStatus();
    if (results.length) {
      const leaving = [];
      let freed = 0;
      results.forEach((x) => {
        const k = x.pid + '|' + x.session_id;
        if (x.result !== 'terminated') return;
        state.selected.delete(k);
        const rec = state.rowMap.get(k);
        if (rec) {
          freed += (rec.data && rec.data.rss_mb) || 0;
          state.rowMap.delete(k);
          leaving.push(animateLeave(rec.el));
        }
      });
      state.preset = null;
      showResults(results);
      const ok = results.filter((x) => x.result === 'terminated').length;
      if (ok === results.length) toast('completion', '已結束 ' + ok + ' 個程序', { detail: '約釋放 ' + fmtMB(freed) + '。對話紀錄不受影響。' });
      else if (ok > 0) toast('warning', '已結束 ' + ok + ' / ' + results.length + ' 個程序', { detail: '其餘原因請看「上次動作結果」。' });
      else toast('error', '沒有程序被結束', { detail: '原因請看「上次動作結果」。' });
      updateSelectionUi();
      await Promise.all(leaving);
    }
    state.busy = false;
    updateSelectionUi();
    await load();
  }

  function showResults(results) {
    const list = $('resultsList');
    list.textContent = '';
    results.forEach((x) => {
      const r = RESULT[x.result] || { label: x.result, tone: 'gray' };
      list.appendChild(el('li', { cls: 'rrow' }, [
        el('span', { cls: 'pill pill-' + r.tone, text: r.label }),
        el('div', { cls: 'rrow-text' }, [
          el('span', { cls: 'rrow-title', text: x.title || '（未知 session）' }),
          el('span', { cls: 'rrow-sub', text: 'PID ' + x.pid + (x.reason ? ' · ' + x.reason : '') })
        ])
      ]));
    });
    const panel = $('resultsPanel');
    const wasHidden = panel.hidden;
    panel.hidden = results.length === 0;
    if (wasHidden && !panel.hidden) animateEnter(panel);
  }

  async function openSession(rec) {
    if (rec.pending) return;
    rec.pending = true;
    const btn = rec.btn;
    btn.disabled = true;
    const r = rec.data;
    try {
      const res = await api('/api/open', { method: 'POST', body: JSON.stringify({ session_id: r.session_id }) });
      toast('completion', '已請 App 開啟「' + ((res && res.title) || r.title) + '」', { detail: '接著送出任一訊息讓程序啟動，再到工具列開啟 Remote Control。' });
    } catch (e) {
      toast('error', '開啟失敗：' + e.message);
    } finally {
      setTimeout(() => { rec.pending = false; btn.disabled = false; }, 1500);
    }
  }

  // ───────── 事件 ─────────

  $('refreshBtn').addEventListener('click', () => load({ manual: true }));
  document.querySelectorAll('#presetSeg .seg-btn').forEach((b) => b.addEventListener('click', () => applyPreset(b.dataset.preset)));
  $('clearSelBtn').addEventListener('click', clearSelection);
  $('abClearBtn').addEventListener('click', clearSelection);
  $('terminateSelBtn').addEventListener('click', (ev) => {
    const rows = selectedRows();
    if (rows.length > MAX_ITEMS) { toast('warning', '一次最多結束 ' + MAX_ITEMS + ' 個，請減少勾選'); return; }
    confirmAndTerminate(rows, ev.currentTarget);
  });
  $('closeResultsBtn').addEventListener('click', () => { $('resultsPanel').hidden = true; $('hSessions').focus({ preventScroll: true }); });

  document.querySelectorAll('#daysSeg .seg-btn').forEach((b) => b.addEventListener('click', () => {
    const d = Number(b.dataset.days);
    if (!Number.isFinite(d) || d === state.days) return;
    state.days = d;
    document.querySelectorAll('#daysSeg .seg-btn').forEach((x) => x.setAttribute('aria-pressed', x === b ? 'true' : 'false'));
    storeSet('cpm.days', String(d));
    load();
  }));
  $('closedSearch').addEventListener('input', (ev) => { state.query = ev.target.value; applyClosedFilter(); });

  // 確認框：預設焦點在「取消」、Esc 關閉、點 scrim 關閉、焦點鎖在框內
  const dlg = $('confirmDlg');
  $('dlgCancel').addEventListener('click', () => closeDialog(false));
  $('dlgOk').addEventListener('click', () => closeDialog(true));
  dlg.addEventListener('cancel', (ev) => { ev.preventDefault(); closeDialog(false); });
  dlg.addEventListener('keydown', trapFocus);
  dlg.addEventListener('click', (ev) => { if (ev.target === dlg) closeDialog(false); });
  dlg.addEventListener('close', () => {
    // 瀏覽器強制關閉（例如連按兩次 Esc）時也要收尾
    if (dlg._closing) { dlg._closing = false; return; }
    dlg.classList.remove('is-open');
    document.body.classList.remove('modal-open');
    state.pendingRows = null;
    restoreFocus();
  });

  // 記憶體橫條：方向鍵移動（roving tabindex）
  $('memBar').addEventListener('keydown', (ev) => {
    const segs = Array.from($('memBar').children);
    const i = segs.indexOf(document.activeElement);
    if (i < 0) return;
    let j = -1;
    if (ev.key === 'ArrowRight' || ev.key === 'ArrowDown') j = Math.min(segs.length - 1, i + 1);
    else if (ev.key === 'ArrowLeft' || ev.key === 'ArrowUp') j = Math.max(0, i - 1);
    else if (ev.key === 'Home') j = 0;
    else if (ev.key === 'End') j = segs.length - 1;
    if (j < 0) return;
    ev.preventDefault();
    segs[j].focus();
  });
  window.addEventListener('resize', hideTip);

  // disclosure 展開狀態記在本機（失敗就用預設）
  ['terminalGroup', 'closedGroup'].forEach((id) => {
    const d = $(id);
    if (storeGet('cpm.open.' + id) === '1') d.open = true;
    d.addEventListener('toggle', () => storeSet('cpm.open.' + id, d.open ? '1' : '0'));
  });
  const savedDays = Number(storeGet('cpm.days'));
  if ([7, 14, 30, 90].indexOf(savedDays) >= 0) {
    state.days = savedDays;
    document.querySelectorAll('#daysSeg .seg-btn').forEach((x) => x.setAttribute('aria-pressed', Number(x.dataset.days) === savedDays ? 'true' : 'false'));
  }

  // 工具列 scroll edge：內容捲到工具列下方時才出現漸層
  if ('IntersectionObserver' in window) {
    const io = new IntersectionObserver((entries) => {
      entries.forEach((e) => $('topbar').classList.toggle('is-scrolled', !e.isIntersecting));
    }, { rootMargin: '-56px 0px 0px 0px' });
    io.observe($('scrollSentinel'));
  }

  if ($('footAddr') && window.location && window.location.host) {
    setText($('footAddr'), window.location.host);
  }
  $('idleEmpty').textContent = '載入中…';
  $('idleEmpty').hidden = false;
  load();
  setInterval(() => { if (!state.busy && !document.hidden) load(); }, REFRESH_MS);
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !state.busy) load(); });
})();
