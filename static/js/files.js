/* The Files page: a Drive-like view of the case folders.
 *
 * The server (services/files.py) decides what may go where and refuses the
 * rest; `place()` below only mirrors it so the page can grey things out first.
 * Shared pieces come from main.js: the two forms, dialogs, viewer, uploads.
 */
(function () {
  'use strict';

  const by = (id) => document.getElementById(id);
  const bodyEl = by('files-body');
  if (!bodyEl) return;

  const ADMIN = CASEORG_IS_ADMIN;
  const CASE_FOLDERS = ['Primary Documents', 'Case Laws', 'Legal Notices', 'Invoices', 'Judgments & Orders', 'Office Reports'];
  const PLACES = {
    recent: { name: 'Recent', icon: 'fa-regular fa-clock', get: 'recent', empty: 'Nothing here yet' },
    starred: { name: 'Starred', icon: 'fa-regular fa-star', get: 'starred', empty: 'Star a file or folder to find it here' },
    bin: { name: 'Bin', icon: 'fa-regular fa-trash-can', get: 'bin', empty: 'The bin is empty' },
  };
  const COLUMNS = [['name', 'Name'], ['by', 'Added by'], ['mtime', 'Modified'], ['size', 'Size']];
  const phone = matchMedia('(max-width: 640px)');
  const finePointer = matchMedia('(pointer: fine)').matches;

  const remembered = (key, fallback) => {
    try { return JSON.parse(localStorage.getItem(`caseOrg.files.${key}`)) ?? fallback; } catch (_) { return fallback; }
  };
  const remember = (key, value) => localStorage.setItem(`caseOrg.files.${key}`, JSON.stringify(value));

  const S = {
    view: 'folder',             // folder | recent | starred | bin | search
    path: '', q: '',
    data: null,                 // the folder on show, as the server listed it
    items: [],                  // rows on show, in order
    open: new Map(),            // folders opened in place: rel -> listing
    sel: new Set(), focus: null, anchor: null, selecting: false,
    clip: null,                 // { rels, cut }
    grid: remembered('grid', false),
    sort: remembered('sort', [['name', 1]]),
    info: false,
    overview: null,
  };

  // ---- talking to the server ---------------------------------------------
  async function get(what, args = {}) {
    const r = await fetch(`/api/files/${what}?${new URLSearchParams(args)}`);
    const data = await r.json().catch(() => ({ msg: `HTTP ${r.status}` }));
    if (!r.ok || !data.ok) throw Object.assign(new Error(data.msg || `HTTP ${r.status}`), { status: r.status, data });
    return data;
  }
  const post = (what, body) => postJson(`/api/files/${what}`, body);
  const link = (what, args) => `/api/files/${what}?${new URLSearchParams(args)}`;
  const fail = (err) => toast(err.message || String(err), { bad: true });

  // ---- where things may go -------------------------------------------------
  function place(rel) {
    const p = rel ? rel.split('/') : [];
    if (p.length && !/^\d{4}$/.test(p[0])) return 'firm';
    if (p.length < 4) return ['root', 'year', 'month', 'case'][p.length];
    if (CASE_FOLDERS.includes(p[3]) || p.slice(4).some((n) => STANDARD_SUBDIRS.includes(n))) return 'final';
    return p.length === 4 ? 'type' : 'sub';
  }
  const inCase = (rel) => ['case', 'type', 'sub', 'final'].includes(place(rel));
  const parentOf = (rel) => rel.split('/').slice(0, -1).join('/');
  const nameOf = (rel) => rel.split('/').pop();
  const pathName = (rel) => rel.split('/').join(' › ');

  // ---- small pieces ---------------------------------------------------------
  const KINDS = {
    pdf: ['pdf'], image: ['png', 'jpg', 'jpeg', 'gif', 'webp', 'heic', 'tif', 'tiff'],
    media: ['mp3', 'aac', 'wav', 'ogg', 'opus', 'flac', 'amr', 'm4a', 'mp4', 'm4v', 'mov', '3gp', 'webm', 'mkv', 'avi'],
    doc: ['doc', 'docx', 'odt', 'rtf', 'txt', 'json', 'csv', 'xls', 'xlsx', 'ppt', 'pptx', 'eml', 'msg'],
  };
  const ext = (name) => (/\.([^.]+)$/.exec(name) || ['', ''])[1].toLowerCase();
  const kindOf = (it) => (it.kind === 'dir' ? 'dir'
    : Object.keys(KINDS).find((k) => KINDS[k].includes(ext(it.name))) || 'other');
  function icon(it) {
    if (it.kind === 'dir') return `<i class="fa-solid fa-folder files-ico ${it.ghost ? 'is-ghost' : 't-dir'}" aria-hidden="true"></i>`;
    const e = ext(it.name);
    const [cls, tint] = {
      pdf: ['fa-file-pdf', 't-pdf'], image: ['fa-file-image', 't-image'],
      media: [['mp3', 'aac', 'wav', 'ogg', 'opus', 'flac', 'amr', 'm4a'].includes(e) ? 'fa-file-audio' : 'fa-file-video', 't-media'],
      doc: [{ xls: 'fa-file-excel', xlsx: 'fa-file-excel', csv: 'fa-file-csv', ppt: 'fa-file-powerpoint', pptx: 'fa-file-powerpoint',
        eml: 'fa-envelope', msg: 'fa-envelope', txt: 'fa-file-lines', json: 'fa-file-lines' }[e] || 'fa-file-word', 't-doc'],
    }[kindOf(it)] || ['fa-file', 't-other'];
    return `<i class="fa-solid ${cls} files-ico ${tint}" aria-hidden="true"></i>`;
  }
  function size(n) {
    if (n == null) return '—';
    if (n < 1024) return `${n} B`;
    for (const u of ['KB', 'MB', 'GB']) {
      n /= 1024;
      if (n < 1000) return `${n < 10 ? n.toFixed(1) : Math.round(n)} ${u}`;
    }
    return `${(n / 1024).toFixed(1)} TB`;
  }
  function day(when, full) {
    if (!when) return '—';
    const d = typeof when === 'number' ? new Date(when * 1000) : new Date(`${when.replace(' ', 'T')}Z`);
    const now = new Date();
    if (full) return d.toLocaleString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' });
    if (d.toDateString() === now.toDateString()) return d.toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit' });
    return d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', ...(d.getFullYear() !== now.getFullYear() && { year: 'numeric' }) });
  }
  const many = (n, one, more = `${one}s`) => `${n} ${n === 1 ? one : more}`;
  const button = (cls, html, title, fn) => {
    const b = el('button', cls);
    b.type = 'button';
    b.innerHTML = html;
    if (title) { b.title = title; b.setAttribute('aria-label', title); }
    if (fn) b.addEventListener('click', fn);
    return b;
  };
  const fa = (name) => `<i class="fa-solid ${name}" aria-hidden="true"></i>`;

  let toastTimer;
  /** *text* may be [before, name, after]: only the name is cut short when there is no room. */
  function toast(text, { undo: canUndo = false, bad = false } = {}) {
    const t = by('files-toast');
    t.innerHTML = '';
    const named = Array.isArray(text);
    const span = el('span', `files-toast-text${named ? ' has-name' : ''}`);
    if (named) span.title = text.join('');
    [].concat(text).forEach((part, i) => span.append(Object.assign(el(named && i === 1 ? 'b' : 'span'), { textContent: part })));
    t.append(span);
    if (canUndo) t.append(button('files-toast-btn', 'Undo', '', () => undo()));
    t.classList.toggle('is-bad', bad);
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, bad ? 7000 : 6000);
  }

  // ---- undo ------------------------------------------------------------------
  // The server keeps what each action did; the page only remembers their order.
  const UNDO_KEY = `caseOrg.files.undo.${CASEORG_STATE.userId}`;
  const history_ = (() => {
    try { return JSON.parse(sessionStorage.getItem(UNDO_KEY)) || { undo: [], redo: [] }; } catch (_) { return { undo: [], redo: [] }; }
  })();
  const saveHistory = () => sessionStorage.setItem(UNDO_KEY, JSON.stringify(history_));
  function did(op, text) {
    const ids = [].concat(op || []);
    for (const id of ids) {
      if (!history_.undo.includes(id)) history_.undo.push(id);
    }
    history_.undo = history_.undo.slice(-100);
    if (ids.length) history_.redo = [];
    saveHistory();
    if (text) toast(text, { undo: ids.length > 0 });
  }
  let undoing = false;
  async function undo(redo = false) {
    if (undoing) return;
    const from = redo ? history_.redo : history_.undo;
    const op = from[from.length - 1];
    if (!op) { toast(redo ? 'Nothing to redo' : 'Nothing to undo'); return; }
    undoing = true;
    try {
      const { kind } = await post('undo', { op, redo });
      from.pop();
      (redo ? history_.undo : history_.redo).push(op);
      toast(`${redo ? 'Done again' : 'Undone'}: ${kind}`);
    } catch (err) {
      if (err.status) from.pop();       // refused for good; the one before it can still be undone
      fail(err);
    } finally {
      undoing = false;
      saveHistory();
      await refresh();
    }
  }

  // ---- going places ------------------------------------------------------------
  const url = () => {
    const q = S.view === 'folder' ? (S.path && { path: S.path }) : { view: S.view, ...(S.q && { q: S.q }) };
    return `/files${q ? `?${new URLSearchParams(q)}` : ''}`;
  };
  let loads = 0;

  async function go(where, { push = true, keep = false, focus = null } = {}) {
    const turn = ++loads;
    const next = { view: 'folder', path: '', q: '', ...where };
    let data;
    bodyEl.classList.add('is-loading');
    try {
      data = next.view === 'folder' ? await get('list', { path: next.path })
        : next.view === 'search' ? await get('search', { q: next.q })
          : await get(PLACES[next.view].get);
      if (keep) {
        for (const rel of [...S.open.keys()]) {
          try { S.open.set(rel, await get('list', { path: rel })); } catch (_) { S.open.delete(rel); }
        }
      }
    } catch (err) {
      if (turn !== loads) return;
      bodyEl.classList.remove('is-loading');
      // Gone, by someone else or by undo: step up to what is still there.
      if (next.view === 'folder' && next.path && (err.status === 404 || err.status === 400)) {
        if (!keep) toast(err.message, { bad: true });
        go({ path: parentOf(next.path) }, { push: false });
        return;
      }
      fail(err);
      return;
    }
    if (turn !== loads) return;
    const scroll = keep ? bodyEl.scrollTop : 0;
    const old = new Set(S.sel);
    Object.assign(S, next, { data });
    if (!keep) {
      S.open.clear();
      S.focus = focus;
      S.anchor = null;
      S.selecting = false;
    }
    S.sel = new Set();
    if (push && `${location.pathname}${location.search}` !== url()) history.pushState({ files: true }, '', url());
    bodyEl.classList.remove('is-loading');
    if (S.view !== 'search' && document.activeElement !== by('files-search')) by('files-search').value = '';
    build();
    if (keep) S.items.forEach((it) => { if (old.has(it.rel)) S.sel.add(it.rel); });
    if (focus) S.sel.add(focus);
    draw();
    bodyEl.scrollTop = scroll;
    if (focus) rowOf(focus)?.scrollIntoView({ block: 'nearest' });
    showInfo();
  }

  function refresh(focus) {
    loadOverview();
    const keepSel = !focus;
    return go({ view: S.view, path: S.path, q: S.q }, { push: false, keep: true }).then(() => {
      if (keepSel || !focus.length) return;
      S.sel = new Set(focus);
      S.focus = focus[0];
      draw();
      rowOf(focus[0])?.scrollIntoView({ block: 'nearest' });
    });
  }
  const up = () => {
    if (S.view !== 'folder') go({});
    else if (S.path) go({ path: parentOf(S.path) }, { focus: S.path });
  };

  /** Arriving at a folder deep in the tree: Back steps up instead of leaving. */
  function arrive() {
    const p = new URLSearchParams(location.search);
    const view = p.get('view');
    const where = PLACES[view] || view === 'search' ? { view, q: p.get('q') || '' } : { path: p.get('path') || '' };
    if (where.path && !history.state?.files) {
      const parts = where.path.split('/');
      history.replaceState({ files: true }, '', '/files');
      parts.forEach((_, i) => history.pushState({ files: true }, '',
        `/files?${new URLSearchParams({ path: parts.slice(0, i + 1).join('/') })}`));
    } else if (!history.state?.files) history.replaceState({ files: true }, '');
    return go(where, { push: false });
  }
  window.addEventListener('popstate', () => {
    closeForm();
    const p = new URLSearchParams(location.search);
    const view = p.get('view');
    const from = S.view === 'folder' ? S.path : null;
    const path = p.get('path') || '';
    const came = from && from.startsWith(path ? `${path}/` : '') && parentOf(from) === path ? from : null;
    go(PLACES[view] || view === 'search' ? { view, q: p.get('q') || '' } : { path }, { push: false, focus: came });
  });

  // ---- what is on show -----------------------------------------------------------
  function sorted(items) {
    const value = {
      name: (a) => a.name, by: (a) => a.by || '', mtime: (a) => a.mtime || 0, size: (a) => a.size ?? -1,
      type: (a) => (a.kind === 'dir' ? '' : ext(a.name)),
    };
    const text = new Intl.Collator('en-IN', { numeric: true, sensitivity: 'base' });
    return [...items].sort((a, b) => {
      if (a.kind !== b.kind && S.view === 'folder') return a.kind === 'dir' ? -1 : 1;
      for (const [key, dir] of S.sort) {
        const [x, y] = [value[key](a), value[key](b)];
        const c = typeof x === 'string' ? text.compare(x, y) : x - y;
        if (c) return c * dir;
      }
      return text.compare(a.name, b.name);
    });
  }

  function passes(it) {
    const type = by('files-type').value;
    const days = Number(by('files-when').value);
    if (type && kindOf(it) !== type) return false;
    if (!days) return true;
    if (it.ghost) return false;
    const since = new Date();
    if (days === 1) since.setHours(0, 0, 0, 0); else since.setDate(since.getDate() - days);
    return it.mtime * 1000 >= since;
  }

  function rowsOf(listing, depth) {
    const items = [...listing.dirs, ...listing.files];
    if (listing.place !== 'firm') {
      for (const name of listing.ghosts) {
        items.push({ name, kind: 'dir', ghost: true, rel: `${listing.path}/${name}`, mtime: 0, size: null, by: '' });
      }
    }
    return sorted(items.filter(passes)).flatMap((it) => {
      const row = { ...it, depth };
      const inside = !S.grid && S.open.get(it.rel);
      return inside ? [row, ...rowsOf(inside, depth + 1)] : [row];
    });
  }

  function build() {
    if (S.view === 'folder') {
      S.items = rowsOf(S.data, 0);
    } else if (S.view === 'bin') {
      S.items = S.data.items.map((b) => ({ ...b, rel: b.token, mtime: Date.parse(`${b.at.replace(' ', 'T')}Z`) / 1000 })).filter(passes);
      if (S.sort.length > 1 || S.sort[0]?.[0] !== 'name' || S.sort[0]?.[1] !== 1) S.items = sorted(S.items);
    } else {
      S.items = S.data.items.filter(passes);
      if (S.sort.length > 1 || S.sort[0]?.[0] !== 'name' || S.sort[0]?.[1] !== 1) S.items = sorted(S.items);
    }
    S.items.forEach((it) => { it.depth = it.depth || 0; });
    if (!S.items.some((it) => it.rel === S.focus)) S.focus = null;
  }

  const item = (rel) => S.items.find((it) => it.rel === rel);
  const chosen = () => S.items.filter((it) => S.sel.has(it.rel) && !it.ghost);
  const rowOf = (rel) => bodyEl.querySelector(`[data-rel="${CSS.escape(rel)}"]`);
  const isFirm = (it) => S.view !== 'bin' && place(it.rel) === 'firm';
  /** The case's own two files, which the app finds by name. */
  const isFixed = (it) => it.rel.split('/').length === 4 && ['Note.json', 'Brief.pdf'].includes(it.name) && !isFirm(it);
  const isCase = (it) => S.view !== 'bin' && place(it.rel) === 'case' && it.kind === 'dir';
  const isShelf = (it) => S.view !== 'bin' && ['year', 'month'].includes(place(it.rel));

  // ---- drawing ------------------------------------------------------------------
  function draw() {
    drawPath();
    drawNav();
    drawHead();
    drawRows();
    drawSelection();
  }

  function drawPath() {
    const host = by('files-crumbs');
    host.innerHTML = '';
    const crumbs = S.view === 'folder' ? [{ name: 'All Cases', rel: '' }, ...S.data.crumbs]
      : [{ name: S.view === 'search' ? `Search: ${S.q}` : PLACES[S.view].name }];
    if (S.view === 'folder' && S.data.place === 'firm') crumbs.shift();
    crumbs.forEach((c, i) => {
      if (i) host.insertAdjacentHTML('beforeend', '<i class="fa-solid fa-chevron-right files-crumb-sep" aria-hidden="true"></i>');
      const last = i === crumbs.length - 1;
      const b = button(`files-crumb${last ? ' is-here' : ''}`, escapeHtml(c.name), '', last ? null : () => go({ path: c.rel }));
      b.title = c.name;
      if (last) b.setAttribute('aria-current', 'page');
      if (c.rel !== undefined && inCase(c.rel)) b.dataset.drop = c.rel;
      host.append(b);
    });
    host.scrollLeft = host.scrollWidth;
    document.title = `${crumbs[crumbs.length - 1].name} – Files`;
  }

  function drawNav() {
    const host = by('files-nav');
    host.innerHTML = '';
    const o = S.overview || { years: [], firm: [], bin: { count: 0 } };
    const year = S.view === 'folder' && S.data?.place !== 'firm' ? S.path.split('/')[0] : null;
    const firm = S.view === 'folder' && S.data?.place === 'firm' ? S.path.split('/')[0] : null;
    const add = (name, ico, on, where, cls = '') => {
      const b = button(`files-navitem ${cls} ${on ? 'is-on' : ''}`, `<i class="${ico}" aria-hidden="true"></i><span>${escapeHtml(name)}</span>`, '', () => go(where));
      if (on) b.setAttribute('aria-current', 'page');
      host.append(b);
      return b;
    };
    const label = (text) => host.insertAdjacentHTML('beforeend', `<div class="files-navlabel">${text}</div>`);
    add('All Cases', 'fa-solid fa-folder', year === '', {});
    for (const [view, p] of Object.entries(PLACES)) {
      const b = add(p.name, p.icon, S.view === view, { view });
      if (view === 'bin') {
        b.dataset.drop = 'bin';
        if (o.bin.count) b.insertAdjacentHTML('beforeend', `<em>${o.bin.count}</em>`);
      }
    }
    if (o.years.length) label('Years');
    o.years.forEach((y) => add(y, 'fa-regular fa-calendar', year === y, { path: y }, 'is-year'));
    if (o.firm.length) label('Firm Files');
    o.firm.forEach((f) => add(f.name, 'fa-regular fa-folder', firm === f.rel, { path: f.rel }));

    const box = by('files-storage');
    box.hidden = !o.total;
    if (o.total) {
      box.querySelector('span').style.width = `${Math.round(((o.total - o.free) / o.total) * 100)}%`;
      box.querySelector('p').textContent = `Cases: ${size(o.used)} · ${size(o.free)} free`;
    }
    const can = S.view === 'folder' && S.data && inCase(S.path);
    by('files-new').disabled = !can;
    by('files-new').title = can ? '' : 'Open a case first';
  }
  async function loadOverview() {
    try { S.overview = await get('overview'); drawNav(); } catch (_) { /* the listing says what is wrong */ }
  }

  const sortRank = (key) => S.sort.findIndex(([k]) => k === key);
  function setSort(key, add) {
    const at = sortRank(key);
    if (!add) S.sort = [[key, at === 0 && S.sort.length === 1 ? -S.sort[0][1] : (at >= 0 ? S.sort[at][1] : 1)]];
    else if (at < 0) S.sort.push([key, 1]);
    else if (S.sort[at][1] === 1) S.sort[at][1] = -1;
    else S.sort.splice(at, 1);
    if (!S.sort.length) S.sort = [['name', 1]];
    remember('sort', S.sort);
    build();
    draw();
    drawSortMenu();
  }

  function drawHead() {
    const head = by('files-thead');
    head.innerHTML = '';
    head.hidden = S.grid;
    const all = el('input', 'files-check');
    all.type = 'checkbox';
    all.setAttribute('aria-label', 'Select all');
    const real = S.items.filter((it) => !it.ghost);
    all.checked = real.length > 0 && S.sel.size === real.length;
    all.indeterminate = S.sel.size > 0 && !all.checked;
    all.addEventListener('change', () => (S.sel.size ? clearSel() : selectAll()));
    const box = el('label', 'files-c-check');
    box.append(all);
    head.append(box);
    for (const [key, label] of COLUMNS) {
      const at = sortRank(key);
      const shown = S.view === 'bin' ? ({ by: 'Deleted by', mtime: 'Deleted' }[key] || label) : label;
      const arrow = at < 0 ? '' : fa(S.sort[at][1] > 0 ? 'fa-arrow-up' : 'fa-arrow-down') + (S.sort.length > 1 ? `<sup>${at + 1}</sup>` : '');
      const b = button(`files-th files-c-${key}${at < 0 ? '' : ' is-on'}`, `${shown} ${arrow}`, '', (e) => setSort(key, e.shiftKey));
      b.title = 'Hold Shift to sort by more than one';
      head.append(b);
    }
    head.append(el('span'));
    by('files-list').classList.toggle('is-on', !S.grid);
    by('files-grid').classList.toggle('is-on', S.grid);
    by('files-empty-bin').hidden = !(S.view === 'bin' && ADMIN && S.items.length);
  }

  function drawRows() {
    bodyEl.innerHTML = '';
    bodyEl.classList.toggle('is-grid', S.grid);
    bodyEl.classList.toggle('is-selecting', S.selecting);
    if (!S.items.length) {
      const filtered = by('files-type').value || by('files-when').value;
      const text = filtered ? 'Nothing matches the filters'
        : S.view === 'search' ? 'Nothing found'
          : S.view !== 'folder' ? PLACES[S.view].empty
            : S.data.place === 'final' ? 'Drop files here, or use New' : 'This folder is empty';
      bodyEl.innerHTML = `<div class="files-none"><i class="fa-regular ${S.view === 'bin' ? 'fa-trash-can' : 'fa-folder-open'}" aria-hidden="true"></i><p>${text}</p></div>`;
      return;
    }
    const frag = document.createDocumentFragment();
    S.items.forEach((it) => frag.append(S.grid ? tile(it) : row(it)));
    if (S.view === 'search' && S.data.more) {
      frag.append(Object.assign(el('p', 'files-more'), { textContent: 'Only the first 300 are shown. Type more to narrow it.' }));
    }
    bodyEl.append(frag);
  }

  function shell(it, cls) {
    const r = el('div', `${cls}${S.sel.has(it.rel) ? ' is-sel' : ''}${it.ghost ? ' is-ghost' : ''}${S.focus === it.rel ? ' is-focus' : ''}`
      + `${S.clip?.cut && S.clip.rels.includes(it.rel) ? ' is-cut' : ''}`);
    r.dataset.rel = it.rel;
    r.draggable = finePointer && !it.ghost && S.view !== 'bin' && !isShelf(it) && !isFirm(it);
    if (it.kind === 'dir' && S.view !== 'bin' && inCase(it.rel)) r.dataset.drop = it.rel;
    return r;
  }
  function checkbox(it) {
    const box = el('label', 'files-c-check');
    if (it.ghost) return box;
    const c = el('input', 'files-check');
    c.type = 'checkbox';
    c.checked = S.sel.has(it.rel);
    c.setAttribute('aria-label', `Select ${it.name}`);
    c.tabIndex = -1;
    c.addEventListener('change', () => toggle(it.rel));
    box.append(c);
    return box;
  }
  const marks = (it) => (it.star ? '<i class="fa-solid fa-star files-star" title="Starred"></i>' : '')
    + (it.versions ? `<i class="fa-solid fa-clock-rotate-left files-ver" title="${many(it.versions, 'previous version')}"></i>` : '');
  const more = (it) => (it.ghost ? el('span') : button('files-iconbtn files-dots', fa('fa-ellipsis-vertical'), `Actions for ${it.name}`, (e) => {
    e.stopPropagation();
    if (!S.sel.has(it.rel)) only(it.rel);
    const r = e.currentTarget.getBoundingClientRect();
    openMenu(menuFor(), r.right, r.bottom + 4, true);
  }));

  function row(it) {
    const r = shell(it, 'files-row');
    r.setAttribute('role', 'row');
    const name = el('div', 'files-c-name');
    name.style.setProperty('--in', it.depth);
    if (S.view === 'folder' && it.kind === 'dir' && !it.ghost) {
      const opened = S.open.has(it.rel);
      name.append(button(`files-twist${opened ? ' is-open' : ''}`, fa('fa-caret-right'), opened ? 'Close' : 'Show what is inside', (e) => {
        e.stopPropagation();
        twist(it.rel);
      }));
    }
    const where = S.view !== 'folder' && it.where !== undefined ? `<small>${escapeHtml(pathName(it.where) || 'Cases')}</small>` : '';
    name.insertAdjacentHTML('beforeend', `${icon(it)}<span class="files-label"><b title="${escapeHtml(it.name)}">${escapeHtml(it.name)}</b>${where}`
      + `<small class="files-phone">${it.ghost ? 'Not used yet' : [day(it.mtime), it.size == null ? '' : size(it.size), it.by].filter(Boolean).join(' · ')}</small></span>${marks(it)}`);
    const cell = (cls, text) => Object.assign(el('div', cls), { textContent: text });
    r.append(checkbox(it), name, cell('files-c-by', it.by || (it.ghost ? '' : '—')),
      cell('files-c-mtime', it.ghost ? 'Not used yet' : day(it.mtime)), cell('files-c-size', size(it.size)), more(it));
    return r;
  }

  function tile(it) {
    const r = shell(it, 'files-tile');
    const pic = el('div', 'files-pic');
    pic.innerHTML = icon(it);
    const thumbs = ['pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp'].includes(ext(it.name));
    if (it.kind === 'file' && S.view !== 'bin' && thumbs) {
      const img = el('img');
      img.loading = 'lazy';
      img.alt = '';
      img.draggable = false;
      img.addEventListener('load', () => pic.classList.add('has-pic'));
      img.addEventListener('error', () => img.remove());
      img.src = link('thumb', { rel: it.rel, v: it.mtime });
      pic.append(img);
    }
    const foot = el('div', 'files-tile-foot');
    foot.innerHTML = `${icon(it)}<span class="files-label"><b title="${escapeHtml(it.name)}">${escapeHtml(it.name)}</b></span>${marks(it)}`;
    foot.append(more(it));
    r.append(checkbox(it), pic, foot);
    return r;
  }

  async function twist(rel, want) {
    if (S.open.has(rel)) {
      if (want === true) return;
      for (const k of [...S.open.keys()]) if (k === rel || k.startsWith(`${rel}/`)) S.open.delete(k);
    } else {
      if (want === false) return;
      try { S.open.set(rel, await get('list', { path: rel })); } catch (err) { fail(err); return; }
    }
    build();
    S.sel = new Set([...S.sel].filter((r) => item(r)));
    draw();
  }

  // ---- choosing ------------------------------------------------------------------
  function mark() {                 // selection only: rows stay put, so dragging survives
    bodyEl.querySelectorAll('[data-rel]').forEach((r) => {
      const on = S.sel.has(r.dataset.rel);
      r.classList.toggle('is-sel', on);
      r.classList.toggle('is-focus', r.dataset.rel === S.focus);
      const c = r.querySelector('.files-check');
      if (c) c.checked = on;
    });
    bodyEl.classList.toggle('is-selecting', S.selecting);
    drawHead();
    drawSelection();
    showInfo();
  }
  function only(rel) { S.sel = new Set(item(rel)?.ghost ? [] : [rel]); S.focus = S.anchor = rel; mark(); }
  function toggle(rel) {
    if (item(rel)?.ghost) return;
    if (S.sel.has(rel)) S.sel.delete(rel); else S.sel.add(rel);
    S.focus = S.anchor = rel;
    if (!S.sel.size) S.selecting = false;
    mark();
  }
  function span(rel, add) {
    const at = (r) => S.items.findIndex((it) => it.rel === r);
    const [a, b] = [at(S.anchor ?? rel), at(rel)].sort((x, y) => x - y);
    if (!add) S.sel.clear();
    S.items.slice(Math.max(a, 0), b + 1).forEach((it) => { if (!it.ghost) S.sel.add(it.rel); });
    S.focus = rel;
    mark();
  }
  function selectAll() { S.sel = new Set(S.items.filter((it) => !it.ghost).map((it) => it.rel)); mark(); }
  function clearSel() { S.sel.clear(); S.selecting = false; mark(); }

  let lastPointer = 'mouse', held = null, heldFired = false;
  bodyEl.addEventListener('pointerdown', (e) => {
    lastPointer = e.pointerType;
    const r = e.target.closest('[data-rel]');
    if (e.pointerType !== 'touch' || !r) return;
    heldFired = false;
    held = setTimeout(() => {       // a long press starts choosing, as in Drive
      heldFired = true;
      S.selecting = true;
      toggle(r.dataset.rel);
      navigator.vibrate?.(15);
    }, 450);
  });
  ['pointerup', 'pointercancel', 'pointermove'].forEach((t) => bodyEl.addEventListener(t, (e) => {
    if (t !== 'pointermove' || Math.abs(e.movementY) > 4 || Math.abs(e.movementX) > 4) clearTimeout(held);
  }));

  bodyEl.addEventListener('click', (e) => {
    if (swallowClick) { swallowClick = false; return; }
    const r = e.target.closest('[data-rel]');
    if (!r) { if (S.sel.size) clearSel(); return; }
    if (e.target.closest('button, .files-c-check')) return;
    const rel = r.dataset.rel;
    if (lastPointer === 'touch') {
      if (heldFired) { heldFired = false; return; }
      if (S.selecting) toggle(rel); else openItem(item(rel));
      return;
    }
    if (e.shiftKey) span(rel, e.ctrlKey || e.metaKey);
    else if (e.ctrlKey || e.metaKey) toggle(rel);
    else only(rel);
  });
  bodyEl.addEventListener('dblclick', (e) => {
    const r = e.target.closest('[data-rel]');
    if (r && !e.target.closest('button, .files-c-check') && lastPointer !== 'touch') openItem(item(r.dataset.rel));
  });
  bodyEl.addEventListener('contextmenu', (e) => {
    e.preventDefault();
    e.stopPropagation();            // main.js closes every open menu on a right click
    if (lastPointer === 'touch') return;
    const r = e.target.closest('[data-rel]');
    if (r && !S.sel.has(r.dataset.rel)) only(r.dataset.rel);
    if (!r) clearSel();
    openMenu(r ? menuFor() : menuHere(), e.clientX, e.clientY);
  });

  // A box drawn over empty space chooses what it touches.
  let swallowClick = false;
  bodyEl.addEventListener('mousedown', (e) => {
    if (e.button || e.target.closest('[data-rel], .files-none') || e.offsetX >= bodyEl.clientWidth) return;
    e.preventDefault();
    document.activeElement?.blur?.();
    const start = { x: e.clientX, y: e.clientY + bodyEl.scrollTop };
    const before = e.ctrlKey || e.metaKey ? new Set(S.sel) : new Set();
    let box = null;
    const move = (m) => {
      const y = m.clientY + bodyEl.scrollTop;
      if (!box && Math.hypot(m.clientX - start.x, y - start.y) < 6) return;
      if (!box) { box = el('div', 'files-lasso'); document.body.append(box); }
      const area = bodyEl.getBoundingClientRect();
      if (m.clientY > area.bottom - 24) bodyEl.scrollTop += 12;
      if (m.clientY < area.top + 24) bodyEl.scrollTop -= 12;
      const [l, rr] = [Math.min(start.x, m.clientX), Math.max(start.x, m.clientX)];
      const [t, b] = [Math.min(start.y, y) - bodyEl.scrollTop, Math.max(start.y, y) - bodyEl.scrollTop];
      const top = Math.max(t, area.top), bottom = Math.min(b, area.bottom);
      box.style.cssText = `left:${l}px;top:${top}px;width:${rr - l}px;height:${Math.max(0, bottom - top)}px`;
      S.sel = new Set(before);
      bodyEl.querySelectorAll('[data-rel]:not(.is-ghost)').forEach((n) => {
        const q = n.getBoundingClientRect();
        if (q.left < rr && q.right > l && q.top < b && q.bottom > t) S.sel.add(n.dataset.rel);
      });
      mark();
    };
    const stop = () => {
      document.removeEventListener('mousemove', move);
      document.removeEventListener('mouseup', stop);
      if (box) { box.remove(); swallowClick = true; setTimeout(() => { swallowClick = false; }, 0); }
    };
    document.addEventListener('mousemove', move);
    document.addEventListener('mouseup', stop);
  });

  // ---- opening -------------------------------------------------------------------
  function openItem(it) {
    if (!it) return;
    if (S.view === 'bin') { toast('Restore it first to open it'); return; }
    if (it.kind === 'dir') { go({ path: it.rel }); return; }
    if (it.name === 'Note.json' && place(parentOf(it.rel)) === 'case') { openNote(parentOf(it.rel)); return; }
    preview(it);
  }
  function preview(it) {
    const files = S.items.filter((f) => f.kind === 'file');
    const show = (f) => {
      if (S.view !== 'bin') { S.sel = new Set([f.rel]); S.focus = f.rel; mark(); }
      openDocViewer({
        src: link('open', { rel: f.rel, v: f.mtime }), name: f.name, downloadHref: link('open', { rel: f.rel, download: 1 }),
        opener: bodyEl,
        onStep: files.length > 1 ? (d) => show(files[(files.findIndex((x) => x.rel === f.rel) + d + files.length) % files.length]) : null,
      });
    };
    show(it);
  }
  async function openNote(rel) {
    const [year, month, caseName] = rel.split('/');
    const r = await fetch(`/api/note/${year}/${month}/${encodeURIComponent(caseName)}`);
    const data = await r.json().catch(() => null);
    if (!r.ok || !data?.ok) { toast('This case has no note', { bad: true }); return; }
    openNotesModal(data.content || '', 'update', { kind: 'case', year, month, caseName });
  }

  // ---- menus ----------------------------------------------------------------------
  const menuEl = el('div', 'case-action-menu files-menu');
  menuEl.setAttribute('role', 'menu');
  document.body.append(menuEl);
  let menuBack = null;
  function closeMenu() {
    menuEl.classList.remove('open');
    menuBack?.remove();
    menuBack = null;
  }
  function openMenu(entries, x, y, right = false) {
    closeMenu();
    menuEl.innerHTML = '';
    entries.filter(Boolean).forEach((m) => {
      if (m === '-') { menuEl.append(el('hr')); return; }
      const b = button(m.danger ? 'danger' : '', `${fa(m.icon)}<span>${escapeHtml(m.label)}</span>${m.key && finePointer ? `<kbd>${m.key}</kbd>` : ''}`, '', (e) => {
        e.stopPropagation();
        closeMenu();
        m.run();
      });
      b.disabled = Boolean(m.off);
      b.setAttribute('role', 'menuitem');
      menuEl.append(b);
    });
    if (phone.matches) {
      menuBack = el('div', 'm-menu-backdrop');
      menuBack.addEventListener('click', closeMenu);
      document.body.append(menuBack);
    }
    const [w, h] = [menuEl.offsetWidth, menuEl.offsetHeight];
    menuEl.style.left = `${Math.max(8, Math.min(right ? x - w : x, innerWidth - w - 8))}px`;
    menuEl.style.top = `${Math.max(8, Math.min(y, innerHeight - h - 8))}px`;
    menuEl.style.transformOrigin = right ? 'top right' : 'top left';
    menuEl.classList.add('open');
  }
  // main.js closes open menus on any click; take the phone's dimming with it.
  document.addEventListener('click', (e) => { if (!menuEl.contains(e.target)) closeMenu(); }, true);
  bodyEl.addEventListener('scroll', () => { if (!phone.matches) closeMenu(); }, { passive: true });

  function casePage(rel) {
    const [year, month, name] = rel.split('/');
    location.href = `/case?${new URLSearchParams({ year, month, case: name })}`;
  }

  function menuFor() {
    const its = chosen();
    const one = its.length === 1 ? its[0] : null;
    if (S.view === 'bin') {
      return [
        { icon: 'fa-rotate-left', label: 'Restore', run: restore },
        ADMIN && { icon: 'fa-trash', label: 'Delete Forever', danger: true, run: () => purge(false) },
      ];
    }
    const shelf = its.some(isShelf);
    const firm = its.some(isFirm);
    const theCase = its.some(isCase);
    const fixed = its.some(isFixed);
    const change = !shelf && !firm;
    const depth = one ? one.rel.split('/').length : 0;
    const typeDir = one?.kind === 'dir' && depth === 4;
    return [
      one && { icon: one.kind === 'dir' ? 'fa-folder-open' : 'fa-eye', label: 'Open', key: 'Enter', run: () => openItem(one) },
      one && theCase && { icon: 'fa-briefcase', label: 'Open Case Page', run: () => casePage(one.rel) },
      one && theCase && { icon: 'fa-note-sticky', label: 'View / Edit Note', run: () => openNote(one.rel) },
      !shelf && { icon: 'fa-download', label: 'Download', run: download },
      '-',
      one && change && !fixed && (!(theCase || typeDir) || ADMIN)
        && { icon: 'fa-pen', label: theCase ? 'Edit Case Name' : 'Rename', key: 'F2', run: rename },
      change && !theCase && !fixed && { icon: 'fa-arrow-right-to-bracket', label: 'Move To', run: () => transferTo(false) },
      change && !theCase && !fixed && { icon: 'fa-copy', label: 'Copy To', run: () => transferTo(true) },
      one?.kind === 'file' && change && { icon: 'fa-clock-rotate-left', label: 'Previous Versions', run: () => versions(one) },
      canCombine(its) && { icon: 'fa-object-group', label: 'Combine into One PDF', run: combine },
      one?.kind === 'dir' && change && !theCase && ADMIN && { icon: 'fa-code-merge', label: 'Merge Into', run: () => mergeInto(one.rel) },
      '-',
      change && { icon: 'fa-star', label: its.every((i) => i.star) ? 'Remove Star' : 'Add Star', run: star },
      one && { icon: 'fa-circle-info', label: 'Details', run: () => { S.info = true; showInfo(); } },
      change && (ADMIN || !(theCase || its.some((i) => isFixed(i) && i.name === 'Note.json')))
        && { icon: 'fa-trash', label: theCase ? 'Delete Case' : 'Delete', key: 'Del', danger: true, run: remove },
    ].filter((m, i, a) => m && !(m === '-' && (!a.slice(0, i).some((x) => x && x !== '-') || !a.slice(i + 1).some((x) => x && x !== '-'))));
  }

  function menuHere() {
    const can = S.view === 'folder' && inCase(S.path);
    return [
      ...newMenu(),
      can && { icon: 'fa-briefcase', label: 'Open Case Page', run: () => casePage(S.path) },
      '-',
      can && { icon: 'fa-paste', label: 'Paste', key: 'Ctrl+V', off: !S.clip, run: paste },
      { icon: 'fa-check-double', label: 'Select All', key: 'Ctrl+A', run: selectAll },
      { icon: 'fa-rotate-left', label: 'Undo', key: 'Ctrl+Z', off: !history_.undo.length, run: () => undo() },
      { icon: 'fa-keyboard', label: 'Shortcuts', key: '?', run: shortcuts },
    ];
  }

  function newMenu() {
    const where = S.view === 'folder' ? place(S.path) : 'none';
    return [
      { icon: 'fa-folder-plus', label: 'New Case', run: newCase },
      where === 'final' && { icon: 'fa-file-arrow-up', label: 'Upload Files', key: 'Shift+U', run: () => by('files-pick').click() },
      where === 'final' && finePointer && { icon: 'fa-folder-tree', label: 'Upload Folder', run: () => by('files-pick-folder').click() },
      where === 'final' && { icon: 'fa-folder', label: 'New Folder', key: 'Shift+N', run: newFolder },
      ['case', 'type', 'sub'].includes(where) && { icon: 'fa-file-arrow-up', label: 'Add Files', key: 'Shift+U', run: () => addForm(S.path) },
    ];
  }

  function drawSelection() {
    const bar = by('files-selbar');
    const its = chosen();
    bar.hidden = !its.length;
    by('files-chips').classList.toggle('is-covered', its.length > 0);
    document.body.classList.toggle('files-choosing', its.length > 0);
    if (!its.length) return;
    bar.innerHTML = '';
    bar.append(button('files-iconbtn', fa('fa-xmark'), 'Clear selection', clearSel),
      Object.assign(el('span', 'files-selcount'), { textContent: `${its.length} selected` }));
    const quick = ['Download', 'Move To', 'Combine into One PDF', 'Delete', 'Delete Case', 'Restore', 'Delete Forever'];
    menuFor().filter((m) => m !== '-' && quick.includes(m.label)).forEach((m) => {
      bar.append(button('files-iconbtn', fa(m.icon), m.label, m.run));
    });
    bar.append(button('files-iconbtn', fa('fa-ellipsis-vertical'), 'More', (e) => {
      e.stopPropagation();
      const r = e.currentTarget.getBoundingClientRect();
      openMenu(menuFor(), r.right, r.bottom + 4, true);
    }));
  }

  // ---- details ---------------------------------------------------------------------
  let infoTurn = 0;
  async function showInfo() {
    const host = by('files-info');
    host.hidden = !S.info;
    by('files-info-btn').classList.toggle('is-on', S.info);
    document.querySelector('.files-page').classList.toggle('has-info', S.info);
    if (!S.info) return;
    const its = chosen();
    const turn = ++infoTurn;
    const head = (title) => {
      host.innerHTML = '';
      const h = el('div', 'files-info-head');
      h.append(Object.assign(el('h3'), { textContent: title }),
        button('files-iconbtn', fa('fa-xmark'), 'Close details', () => { S.info = false; showInfo(); }));
      host.append(h);
    };
    if (its.length > 1) {
      head(`${its.length} selected`);
      host.insertAdjacentHTML('beforeend', `<dl><dt>Files</dt><dd>${size(its.reduce((n, i) => n + (i.size || 0), 0))}</dd></dl>`);
      return;
    }
    const rel = its[0]?.rel ?? (S.view === 'folder' && !S.data?.ghost ? S.path : '');
    if (S.view === 'bin' || !rel) { head('Details'); host.insertAdjacentHTML('beforeend', '<p class="files-hint">Choose a file or folder.</p>'); return; }
    let d;
    try { d = await get('details', { rel }); } catch (_) { return; }
    if (turn !== infoTurn) return;
    head(d.name);
    const lines = [['Kind', d.kind === 'dir' ? 'Folder' : `${ext(d.name).toUpperCase()} file`],
      ['Size', size(d.size)], d.kind === 'dir' && ['Files', d.files], ['Where', pathName(d.where) || 'All Cases'],
      ['Modified', day(d.mtime, true)], d.by && ['Added by', d.by], d.added_at && ['Added', day(d.added_at, true)]].filter(Boolean);
    host.insertAdjacentHTML('beforeend', `<div class="files-info-pic">${icon(d)}</div><dl>${lines.map(([k, v]) => `<dt>${k}</dt><dd>${escapeHtml(String(v))}</dd>`).join('')}</dl>`
      + (d.activity.length ? `<h4>Activity</h4><ul class="files-activity">${d.activity.map((a) => `<li><b>${escapeHtml(a.by === 'me' ? 'You' : a.by)}</b> ${escapeHtml(a.action)}`
        + `${d.kind === 'dir' ? ` ${escapeHtml(a.name)}` : ''}<small>${day(a.at, true)}</small></li>`).join('')}</ul>` : ''));
  }

  // ---- doing things ------------------------------------------------------------------
  function download() {
    const its = chosen();
    if (!its.length) return;
    const a = el('a');
    if (its.length === 1 && its[0].kind === 'file') {
      a.href = link('open', { rel: its[0].rel, download: 1 });
      a.click();
      return;
    }
    // A form, so a long selection is not cut off by the length of an address.
    const f = el('form');
    f.method = 'post';
    f.action = '/api/files/zip';
    const add = (name, value) => { const i = el('input'); i.type = 'hidden'; i.name = name; i.value = value; f.append(i); };
    add('_csrf_token', _csrfToken());
    its.forEach((i) => add('rel', i.rel));
    document.body.append(f);
    f.submit();
    f.remove();
    toast('Preparing the ZIP…');
  }

  async function rename() {
    const [it] = chosen();
    if (!it || S.sel.size !== 1 || isFirm(it) || isShelf(it) || isFixed(it)) return;
    const name = await openRenamePrompt(it.name, { title: isCase(it) ? 'Edit Case Name' : 'Rename' });
    if (!name) return;
    try {
      const done = await post('rename', { rel: it.rel, name });
      await refresh([done.rel]);
      did(done.op, ['Renamed to ', name, '']);
    } catch (err) { fail(err); }
  }

  /** Same name already there: one answer for all of them. */
  function askClash(list, { version = true } = {}) {
    return askTaken(list.map((c) => nameOf(c.name)), { version: version && list.every((c) => !c.dir) });
  }

  async function transfer(rels, dest, copy) {
    let choice = 'ask';
    for (;;) {
      try {
        const done = await post('transfer', { rels, dest, copy, choice });
        const n = done.done.length;
        await refresh(S.path === dest ? done.done : undefined);
        did(done.op, n ? [`${many(n, 'item')} ${copy ? 'copied' : 'moved'} to `, nameOf(dest), ''] : 'Nothing was changed');
        return true;
      } catch (err) {
        if (!err.data?.conflicts) { fail(err); return false; }
        choice = await askClash(err.data.conflicts);
        if (!choice) return false;
      }
    }
  }

  async function transferTo(copy) {
    const rels = chosen().map((i) => i.rel);
    if (!rels.length) return;
    const start = S.view === 'folder' && S.path ? S.path : parentOf(rels[0]);
    const dest = await pickFolder(copy ? 'Copy To' : 'Move To', copy ? 'Copy Here' : 'Move Here', start, rels);
    if (dest) transfer(rels, dest, copy);
  }

  function clip(cut) {
    const its = chosen().filter((i) => !isCase(i) && !isShelf(i) && !isFirm(i) && !isFixed(i));
    if (!its.length || S.view === 'bin') return;
    S.clip = { rels: its.map((i) => i.rel), cut };
    drawRows();
    toast(`${many(its.length, 'item')} ${cut ? 'cut' : 'copied'}. Open a folder and press Ctrl+V.`);
  }
  async function paste() {
    if (!S.clip || S.view !== 'folder') return;
    if (!inCase(S.path)) { toast('Open a case first', { bad: true }); return; }
    const { rels, cut } = S.clip;
    if (await transfer(rels, S.path, !cut) && cut) { S.clip = null; drawRows(); }
  }

  async function star() {
    const its = chosen();
    const on = !its.every((i) => i.star);
    try {
      await post('star', { rels: its.map((i) => i.rel), on });
      await refresh();
    } catch (err) { fail(err); }
  }

  async function remove() {
    const its = chosen().filter((i) => !isShelf(i) && !isFirm(i));
    if (!its.length || S.view === 'bin') return;
    if (its.some(isCase)) {
      const what = its.length === 1 ? `“${its[0].name}”` : `${its.length} items`;
      const yes = await openConfirm(`Delete ${what}? The case, its files and its hearings go to the bin.`, 'Delete Case');
      if (!yes) return;
    }
    try {
      const done = await post('delete', { rels: its.map((i) => i.rel) });
      await refresh();
      did(done.op, ['', its.length === 1 ? its[0].name : many(its.length, 'item'), ' moved to the bin']);
    } catch (err) { fail(err); }
  }

  async function restore() {
    const tokens = chosen().map((i) => i.token);
    let choice = 'ask';
    for (;;) {
      try {
        const done = await post('restore', { tokens, choice });
        await refresh();
        did(done.op, `${many(done.done.length, 'item')} restored`);
        return;
      } catch (err) {
        if (!err.data?.conflicts) { fail(err); return; }
        const names = err.data.conflicts.map((c) => `“${c.name}”`).join(', ');
        const both = await openChoice('Name Taken', `${names} is in use again. Restore it beside the new one?`,
          [{ value: 'both', label: 'Keep Both', cls: 'btn-primary' }]);
        if (!both) return;
        choice = both;
      }
    }
  }
  async function purge(all) {
    const tokens = chosen().map((i) => i.token);
    const n = all ? S.data.items.length : tokens.length;
    if (!n || !ADMIN) return;
    const yes = await openConfirm(`Delete ${many(n, 'item')} for good? This cannot be undone.`, all ? 'Empty Bin' : 'Delete Forever');
    if (!yes) return;
    try {
      const done = await post('purge', all ? { all: true } : { tokens });
      await refresh();
      toast(`${many(done.count, 'item')} deleted for good`);
    } catch (err) { fail(err); }
  }

  async function newFolder() {
    if (S.view !== 'folder' || place(S.path) !== 'final') { if (S.view === 'folder' && inCase(S.path)) addForm(S.path); return; }
    const name = await openRenamePrompt('', { title: 'New Folder', save: 'Create' });
    if (!name) return;
    try {
      // A folder of your own may be there under another spelling too.
      const near = (await post('close-names', { rel: S.path, name })).names;
      if (near.length) {
        const use = await openChoice('Similar Folder', `“${near[0]}” is already here.`, [
          { value: 'open', label: `Open “${near[0]}”`, cls: 'btn-primary' }, { value: 'both', label: 'Create Anyway', cls: 'btn-ghost' }]);
        if (!use) return;
        if (use === 'open') { go({ path: `${S.path}/${near[0]}` }); return; }
      }
      const done = await post('new-folder', { rel: S.path, name });
      await refresh([done.rel]);
      did(done.op, ['Folder ', name, ' created']);
    } catch (err) { fail(err); }
  }

  // ---- the two forms --------------------------------------------------------------------
  const formModal = by('files-form');
  function openForm(title) {
    by('files-form-title').textContent = title;
    formModal.hidden = false;
  }
  function closeForm() {
    if (formModal.hidden) return;
    formModal.hidden = true;
    by('form-host').innerHTML = '';
    delete window.__refreshNoteButton;
  }
  by('files-form-close').addEventListener('click', closeForm);

  function newCase() {
    // In a year or month, the date starts there.
    const [y, m] = S.view === 'folder' ? S.path.split('/') : [];
    const now = new Date();
    let date = todayIso();
    const at = new Date(`1 ${m || 'Jan'} ${y}`);
    if (/^\d{4}$/.test(y || '') && !Number.isNaN(+at) && !(at.getFullYear() === now.getFullYear() && (!m || at.getMonth() === now.getMonth()))) {
      date = `${y}-${String(at.getMonth() + 1).padStart(2, '0')}-01`;
    }
    openForm('New Case');
    createCaseForm({
      date,
      onCreated: async (data, note) => {
        closeForm();
        if (note && !/^Brief attached/.test(note)) alert(note);
        loadOverview();
        await go({ path: `${data.year}/${data.month}/${data.case}` });
        did(data.op, 'Case created');
      },
    });
    by('pn')?.focus();
  }

  function addForm(rel, files = []) {
    const [year, month, caseName, ...rest] = rel.split('/');
    openForm(`Add to ${rest.length ? rest[rest.length - 1] : caseName}`);
    manageCaseForm({
      preset: { year, month, case: caseName, type: rest[0], misc: rest[1] },
      files,
      onUploaded: async ({ ops, count, folder }) => {
        closeForm();
        loadOverview();
        await go({ path: folder || rel }, { keep: S.path === folder });
        did(ops, count ? [`${many(count, 'file')} added to `, nameOf(folder || rel), ''] : 'Nothing was added');
      },
    });
  }

  // ---- uploads -----------------------------------------------------------------------------
  const pack = el('div');
  const jobs = [];
  let running = 0;

  /** Files for folder *rel*; what the folder does not already say, the form asks. */
  async function give(rel, files) {
    if (!files.length) return;
    const where = place(rel);
    if (!inCase(rel)) {
      toast(where === 'firm' ? 'These are managed on their own pages' : 'Open a case first. Files go inside a case.', { bad: true });
      return;
    }
    const ok = acceptedFiles(files);
    if (!ok.length) return;
    if (where !== 'final') { addForm(rel, ok); return; }
    const named = (f) => (f._folder ? `${f._folder}/${f.name}` : f.name);
    let choice = 'ask';
    try {
      const { refused, conflicts } = await post('check', { rel, names: ok.map(named) });
      if (refused.length) alert(refused.map((r) => `${r.name}: ${r.why}`).join('\n'));
      const no = new Set(refused.map((r) => r.name));
      if (conflicts.length) {
        choice = await askClash(conflicts);
        if (!choice) return;
      }
      const batch = { op: null, left: 0, done: 0, rels: [], rel };
      const skip = new Set(choice === 'skip' ? conflicts.map((c) => c.name) : []);
      ok.filter((f) => !no.has(named(f)) && !skip.has(named(f))).forEach((file) => {
        batch.left += 1;
        jobs.push({ file, rel, name: named(file), choice, batch, state: 'waiting', part: 0 });
      });
      drawUploads();
      work();
    } catch (err) { fail(err); }
  }

  function work() {
    while (running < 3) {
      // The first file of a drop goes alone: its action is the one the rest join.
      const next = jobs.find((j) => j.state === 'waiting' && (j.batch.op || !jobs.some((o) => o.batch === j.batch && o.state === 'sending')));
      if (!next) return;
      send(next);
    }
  }

  async function send(job) {
    running += 1;
    job.state = 'sending';
    job.part = 0;
    job.stop = new AbortController();
    drawUploads();
    const fd = new FormData();
    fd.set('rel', job.rel);
    fd.set('name', job.name);
    fd.set('choice', job.choice);
    if (job.batch.op) fd.set('op', job.batch.op);
    const show = (p) => { job.part = p; job.bar?.style.setProperty('width', `${Math.round(p * 100)}%`); };
    let r;
    try {
      if (job.file.size >= CHUNK_THRESHOLD_BYTES) {
        fd.set('chunked', JSON.stringify([await uploadInChunks(job.file, (p) => show(p * 0.95), job.stop.signal)]));
      } else fd.append('file', job.file);
      r = await uploadWithProgress('/api/files/upload', fd, (p) => { if (!fd.has('chunked')) show(p); }, job.stop.signal);
    } catch (err) { r = { ok: false, data: { msg: err.message } }; }
    running -= 1;
    if (r.ok && r.data?.ok) {
      job.state = 'done';
      job.batch.done += 1;
      job.batch.op = r.data.op || job.batch.op;
      if (r.data.rel) job.batch.rels.push(r.data.rel);
    } else if (job.stop.signal.aborted) {
      job.state = 'stopped';
    } else if (r.data?.twins) {
      job.state = 'same';
      [job.twin] = r.data.twins;
    } else {
      job.state = 'failed';
      job.why = r.data?.msg || (r.status ? `HTTP ${r.status}` : 'No connection');
    }
    drawUploads();
    work();
    const b = job.batch;
    if (!jobs.some((j) => j.batch === b && ['waiting', 'sending'].includes(j.state))) {
      const same = jobs.filter((j) => j.batch === b && j.state === 'same');
      if (same.length) {
        const keep = await askTaken(same.map((j) => j.twin), { same: true }) === 'both';
        if (keep) same.forEach((j) => { j.state = 'waiting'; j.choice = 'both'; });
        else same.forEach((j) => jobs.splice(jobs.indexOf(j), 1));
        drawUploads();
        if (keep) { work(); return; }
      }
      if (b.done) {
        await refresh(S.view === 'folder' && S.path === b.rel ? b.rels.filter((x) => parentOf(x) === b.rel) : undefined);
        did(b.op, [`${many(b.done, 'file')} added to `, nameOf(b.rel), '']);
      }
      if (!jobs.some((j) => j.state !== 'done')) setTimeout(() => { if (!jobs.some((j) => j.state !== 'done')) closeUploads(); }, 2500);
    }
  }
  function closeUploads() {
    jobs.length = 0;
    by('files-uploads').hidden = true;
  }
  function drawUploads() {
    const host = by('files-uploads');
    host.hidden = !jobs.length;
    host.innerHTML = '';
    const busy = jobs.filter((j) => ['waiting', 'sending'].includes(j.state)).length;
    const bad = jobs.filter((j) => j.state === 'failed').length;
    const done = jobs.filter((j) => j.state === 'done').length;
    const head = el('div', 'files-uploads-head');
    head.append(Object.assign(el('b'), {
      textContent: busy ? `Uploading ${done + 1} of ${jobs.length}` : bad ? `${many(bad, 'file')} not uploaded` : `${many(done, 'file')} uploaded`,
    }), button('files-iconbtn', fa('fa-xmark'), busy ? 'Cancel all' : 'Close', () => {
      if (!busy) { closeUploads(); return; }
      jobs.forEach((j) => { if (j.state === 'waiting') j.state = 'stopped'; j.stop?.abort(); });
      drawUploads();
    }));
    pack.className = 'files-uploads-list';
    pack.innerHTML = '';
    jobs.forEach((j) => {
      const r = el('div', `files-job is-${j.state}`);
      const name = Object.assign(el('span'), { textContent: j.name });
      name.title = j.why ? `${j.name}: ${j.why}` : j.name;
      r.append(name);
      if (j.why && j.state === 'failed') r.append(Object.assign(el('small'), { textContent: j.why }));
      if (j.state === 'sending') {
        const track = el('i', 'files-job-bar');
        j.bar = el('b');
        j.bar.style.width = `${Math.round(j.part * 100)}%`;
        track.append(j.bar);
        r.append(track);
      }
      if (j.state === 'done') r.insertAdjacentHTML('beforeend', fa('fa-circle-check'));
      else if (['failed', 'stopped'].includes(j.state)) {
        r.append(button('files-iconbtn', fa('fa-rotate-right'), 'Try again', () => { j.state = 'waiting'; j.why = ''; drawUploads(); work(); }));
      } else {
        r.append(button('files-iconbtn', fa('fa-xmark'), 'Cancel', () => {
          if (j.state === 'waiting') { j.state = 'stopped'; drawUploads(); } else j.stop.abort();
        }));
      }
      pack.append(r);
    });
    host.append(head, pack);
  }
  window.addEventListener('beforeunload', (e) => { if (jobs.some((j) => ['waiting', 'sending'].includes(j.state))) e.preventDefault(); });

  const picked = (input) => {
    const files = Array.from(input.files);
    files.forEach((f) => { f._folder = parentOf(f.webkitRelativePath || ''); });
    input.value = '';
    // Folders bring along files nobody made, such as Thumbs.db.
    give(S.path, files.filter((f) => !/^(\.|Thumbs\.db$|desktop\.ini$)/i.test(f.name)));
  };
  by('files-pick').addEventListener('change', (e) => picked(e.target));
  by('files-pick-folder').addEventListener('change', (e) => picked(e.target));

  /** Everything in a drop, with the folder each file was in. */
  async function dropped(dt) {
    const entries = Array.from(dt.items || []).map((i) => i.webkitGetAsEntry?.()).filter(Boolean);
    if (!entries.length) return Array.from(dt.files);
    const out = [];
    const walk = async (entry, folder) => {
      if (entry.isFile) {
        const f = await new Promise((ok, no) => { entry.file(ok, no); });
        if (/^(\.|Thumbs\.db$|desktop\.ini$)/i.test(f.name)) return;
        f._folder = folder;
        out.push(f);
        return;
      }
      const reader = entry.createReader();
      for (;;) {                    // a folder is read a hundred names at a time
        const some = await new Promise((ok, no) => { reader.readEntries(ok, no); });
        if (!some.length) return;
        for (const s of some) await walk(s, folder ? `${folder}/${entry.name}` : entry.name);
      }
    };
    for (const e of entries) await walk(e, '');
    return out;
  }

  // ---- dragging -------------------------------------------------------------------------------
  let dragging = null, over = null, ghost = null;
  const light = (node) => {
    if (over === node) return;
    over?.classList.remove('is-over');
    over = node;
    over?.classList.add('is-over');
  };
  const veil = (text) => {
    const v = by('files-veil');
    v.hidden = !text;
    if (text && v.textContent !== text) v.innerHTML = `<div>${fa(/first|own/.test(text) ? 'fa-ban' : 'fa-cloud-arrow-up')}<p>${escapeHtml(text)}</p></div>`;
  };
  bodyEl.addEventListener('dragstart', (e) => {
    const r = e.target.closest('[data-rel]');
    if (!r) return;
    if (!S.sel.has(r.dataset.rel)) only(r.dataset.rel);
    dragging = chosen().map((i) => i.rel);
    e.dataTransfer.effectAllowed = 'copyMove';
    e.dataTransfer.setData('text/plain', chosen().map((i) => i.name).join('\n'));
    ghost = Object.assign(el('div', 'files-ghost'), { textContent: dragging.length === 1 ? nameOf(dragging[0]) : `${dragging.length} items` });
    document.body.append(ghost);
    e.dataTransfer.setDragImage(ghost, 12, 12);
  });
  document.addEventListener('dragend', () => { dragging = null; ghost?.remove(); light(null); });
  const outside = (e) => !dragging && Array.from(e.dataTransfer?.types || []).includes('Files');
  const modalOpen = () => Boolean(document.querySelector('.modal:not([hidden]), .rename-overlay'));

  document.addEventListener('dragover', (e) => {
    if (modalOpen()) return;
    const node = e.target.closest?.('[data-drop]');
    if (dragging) {
      const dest = node?.dataset.drop;
      const ok = dest && !dragging.includes(dest) && dest !== S.path;
      light(ok ? node : null);
      if (!ok) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = e.ctrlKey && dest !== 'bin' ? 'copy' : 'move';
    } else if (outside(e)) {
      e.preventDefault();
      const row_ = node && node.dataset.drop !== 'bin' ? node : null;
      light(row_);
      const rel = row_ ? row_.dataset.drop : S.path;
      const can = S.view === 'folder' || row_;
      veil(!can || !inCase(rel) ? (place(rel) === 'firm' ? 'These have their own pages' : 'Open a case first') : row_ ? '' : `Drop into ${nameOf(rel)}`);
      e.dataTransfer.dropEffect = can && inCase(rel) ? 'copy' : 'none';
    }
  });
  document.addEventListener('dragleave', (e) => { if (!e.relatedTarget) { veil(''); light(null); } });
  document.addEventListener('drop', async (e) => {
    if (modalOpen()) { if (outside(e) && !e.target.closest('.dropzone')) e.preventDefault(); return; }
    const dest = over?.dataset.drop;
    veil('');
    light(null);
    if (dragging) {
      e.preventDefault();
      const rels = dragging;
      dragging = null;
      if (dest === 'bin') remove(); else if (dest) transfer(rels, dest, e.ctrlKey);
    } else if (outside(e)) {
      e.preventDefault();
      const rel = dest && dest !== 'bin' ? dest : S.path;
      const files = await dropped(e.dataTransfer);
      if (S.view !== 'folder' && !dest) { toast('Open a case first. Files go inside a case.', { bad: true }); return; }
      give(rel, files);
    }
  });

  // ---- choosing a folder --------------------------------------------------------------------------
  function pickFolder(title, label, start, moving = []) {
    let at = start;
    const crumbs = el('nav', 'files-crumbs is-small');
    const list = el('div', 'files-picker');
    const dlg = openDialog({
      title, body: [crumbs, list], cls: 'files-picker-box',
      actions: [{ label, cls: 'btn-primary', disabled: true, onClick: () => dlg.close(at) }, { label: 'Cancel', value: null }],
    });
    const show = async (rel) => {
      let data;
      try { data = await get('list', { path: rel }); } catch (_) { if (rel) show(parentOf(rel)); return; }
      at = rel;
      crumbs.innerHTML = '';
      [{ name: 'All Cases', rel: '' }, ...data.crumbs].forEach((c, i, all) => {
        if (i) crumbs.insertAdjacentHTML('beforeend', '<i class="fa-solid fa-chevron-right files-crumb-sep" aria-hidden="true"></i>');
        crumbs.append(button(`files-crumb${i === all.length - 1 ? ' is-here' : ''}`, escapeHtml(c.name), '', () => show(c.rel)));
      });
      crumbs.scrollLeft = crumbs.scrollWidth;
      list.innerHTML = '';
      const dirs = [...data.dirs, ...data.ghosts.map((name) => ({ name, rel: `${rel}/${name}`, kind: 'dir', ghost: true }))]
        .filter((d) => !moving.includes(d.rel)).sort((a, b) => a.name.localeCompare(b.name, 'en-IN', { numeric: true }));
      dirs.forEach((d) => list.append(button(`files-pickrow${d.ghost ? ' is-ghost' : ''}`,
        `${icon(d)}<span>${escapeHtml(d.name)}</span>${fa('fa-chevron-right')}`, '', () => show(d.rel))));
      if (!dirs.length) list.insertAdjacentHTML('beforeend', '<p class="files-hint">No folders in here.</p>');
      const where = data.place;
      dlg.buttons[0].disabled = !['type', 'sub', 'final'].includes(where)
        && !(where === 'case' && moving.length && moving.every((r) => r.split('/').length === 4 && item(r)?.kind === 'dir'));
    };
    show(inCase(start) ? start : (start || ''));
    return dlg.done;
  }

  // ---- previous versions ------------------------------------------------------------------------------
  async function versions(it) {
    let list;
    try { list = (await get('versions', { rel: it.rel })).versions; } catch (err) { fail(err); return; }
    const body = el('div', 'files-versions');
    const dlg = openDialog({ title: 'Previous Versions', body, wide: true });
    list.forEach((v) => {
      const r = el('div', 'files-version');
      const src = v.id ? link('version', { id: v.id }) : link('open', { rel: it.rel, v: v.mtime });
      r.innerHTML = `<div><b>${v.id ? day(v.at || v.mtime, true) : 'Current version'}</b><small>${[v.id ? '' : day(v.at || v.mtime, true), v.by, size(v.size)].filter(Boolean).map(escapeHtml).join(' · ')}</small></div>`;
      r.append(button('btn-secondary', 'Preview', '', () => openDocViewer({ src, name: it.name, downloadHref: `${src}&download=1` })));
      const dl = el('a', 'btn-secondary');
      dl.href = `${src}&download=1`;
      dl.textContent = 'Download';
      r.append(dl);
      const cur = button('btn-primary', 'Make Current', '', async () => {
        try {
          const done = await post('version', { id: v.id });
          dlg.close();
          await refresh();
          did(done.op, 'Went back to an earlier version');
        } catch (err) { fail(err); }
      });
      cur.disabled = !v.id;
      r.append(cur);
      body.append(r);
    });
    if (list.length === 1) body.insertAdjacentHTML('beforeend', '<p class="files-hint">No earlier versions. Upload a file with the same name and choose New Version.</p>');
  }

  // ---- combining into one PDF ----------------------------------------------------------------------------
  const JOINS = ['pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp', 'tif', 'tiff'];
  const canCombine = (its) => its.length > 1 && its.every((i) => i.kind === 'file' && JOINS.includes(ext(i.name)) && !isFirm(i));
  function combine() {
    const its = chosen();
    if (!canCombine(its)) return;
    let dest = S.view === 'folder' && place(S.path) !== 'case' && inCase(S.path) ? S.path : parentOf(its[0].rel);
    if (place(dest) === 'case') dest = '';
    const list = el('div', 'files-order');
    const name = el('input', 'files-field');
    name.placeholder = 'Name of the new PDF';
    name.setAttribute('aria-label', 'Name of the new PDF');
    const nums = el('select');
    nums.innerHTML = '<option value="">No page numbers</option><option value="left">Page numbers, left</option><option value="center">Page numbers, centre</option><option value="right">Page numbers, right</option>';
    const folder = button('ll-dropdown-trigger files-field', '', 'Folder', async () => {
      const got = await pickFolder('Save In', 'Save Here', dest || parentOf(its[0].rel));
      if (got) { dest = got; label(); }
    });
    const label = () => { folder.textContent = dest ? `In ${nameOf(dest)}` : 'Choose a folder'; };
    label();
    const fields = el('div', 'files-fields');
    fields.append(name, nums, folder);
    let held_ = null;
    const drawList = () => {
      list.innerHTML = '';
      its.forEach((it, i) => {
        const r = el('div', 'files-orderrow');
        r.draggable = finePointer;
        r.innerHTML = `<em>${i + 1}</em>${icon(it)}<span title="${escapeHtml(it.name)}">${escapeHtml(it.name)}</span>`;
        const swap = (d) => { [its[i], its[i + d]] = [its[i + d], its[i]]; drawList(); };
        const upBtn = button('files-iconbtn', fa('fa-arrow-up'), 'Earlier', () => swap(-1));
        const downBtn = button('files-iconbtn', fa('fa-arrow-down'), 'Later', () => swap(1));
        upBtn.disabled = !i;
        downBtn.disabled = i === its.length - 1;
        r.append(upBtn, downBtn);
        r.addEventListener('dragstart', (e) => { held_ = i; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', it.name); });
        r.addEventListener('dragover', (e) => { if (held_ !== null) e.preventDefault(); });
        r.addEventListener('drop', (e) => { e.preventDefault(); if (held_ === null) return; its.splice(i, 0, ...its.splice(held_, 1)); held_ = null; drawList(); });
        list.append(r);
      });
    };
    drawList();
    const dlg = openDialog({
      title: 'Combine into One PDF', body: [list, fields], wide: true,
      actions: [{ label: 'Combine', cls: 'btn-primary', onClick: run }, { label: 'Cancel', value: null }],
    });
    convertAllSelectsToLLD(fields);
    name.focus();
    async function run(btn, choice = 'ask') {
      if (!name.value.trim()) { alert('Give the new PDF a name.'); name.focus(); return; }
      if (!dest) { alert('Choose a folder for it.'); return; }
      btn.disabled = true;
      btn.textContent = 'Combining…';
      try {
        const done = await post('combine', { rels: its.map((i) => i.rel), name: name.value, dest, numbers: nums.value, choice });
        dlg.close();
        await refresh(S.path === dest ? [done.rel] : undefined);
        did(done.op, ['', nameOf(done.rel), ` made in ${nameOf(dest)}`]);
      } catch (err) {
        btn.disabled = false;
        btn.textContent = 'Combine';
        if (err.data?.conflicts) {
          const c = await askClash(err.data.conflicts);
          if (c && c !== 'skip') run(btn, c);
        } else alert(err.message);
      }
    }
  }

  // ---- merging an old folder into the right one ---------------------------------------------------------------
  async function mergeInto(rel) {
    const old = nameOf(rel);
    let groups;
    try {
      const inside = await get('list', { path: parentOf(rel) });
      const here = inside.dirs.map((d) => d.name).filter((n) => n !== old);
      const right = place(rel) === 'type'
        ? ['Criminal', 'Civil', 'Commercial'].flatMap((b) => primarySubcats(b, 'Petitioner').concat(primarySubcats(b, 'Respondent'))
          .map((g) => ({ group: `${b}: ${g.group}`, items: g.items.map(folderName).filter((n) => n !== old) })))
        : [{ group: 'Standard', items: STANDARD_SUBDIRS.filter((n) => n !== old) }];
      const seen = new Set();
      const once = right.filter((g) => !seen.has(g.group) && seen.add(g.group));
      const all = [...new Set([...here, ...once.flatMap((g) => g.items)])];
      const near = (await post('close-names', { name: old, among: all })).names;
      groups = [{ group: 'Close to this name', items: near }, { group: 'Already in this case', items: here.filter((n) => !near.includes(n)) }, ...once].filter((g) => g.items.length);
    } catch (err) { fail(err); return; }

    const hint = Object.assign(el('p', 'app-dialog-text'), { textContent: `“${old}” becomes part of the folder you choose.` });
    const host = el('div');
    const list = el('div', 'files-plan');
    let plan = null, target = '';
    const dlg = openDialog({
      title: 'Merge Into', body: [hint, host, list], wide: true, cls: 'files-merge',
      actions: [{ label: 'Merge', cls: 'btn-primary', disabled: true, onClick: run }, { label: 'Cancel', value: null }],
    });
    buildGroupedSearchableDropdown(host, 'files-merge-name', 'Search the correct name…', groups);
    host.addEventListener('change', async () => {
      target = by('files-merge-name').value;
      list.innerHTML = '';
      dlg.buttons[0].disabled = true;
      if (!target) return;
      try { plan = await post('merge', { rel, name: target }); } catch (err) { alert(err.message); return; }
      const note = { same: 'Already there, kept once', both: 'Both kept', move: '' };
      list.innerHTML = plan.rows.length
        ? plan.rows.map((r) => `<div class="files-planrow is-${r.act}"><span>${escapeHtml(r.from)}</span>${fa('fa-arrow-right')}<span>${escapeHtml(`${target}/${r.to}`)}</span><em>${note[r.act]}</em></div>`).join('')
        : '<p class="files-hint">There are no files in it. Only the empty folder goes away.</p>';
      dlg.buttons[0].disabled = false;
    });
    async function run(btn) {
      btn.disabled = true;
      let done;
      try { done = await post('merge', { rel, name: target, stamp: plan.stamp }); } catch (err) { alert(err.message); return; }
      dlg.close();
      await refresh([done.rel]);
      did(done.op, ['Merged into ', target, '']);
      if (!done.others.length) return;
      const next = await openChoice('Other Cases', `“${old}” is also in ${done.others.map((o) => `“${o.case}”`).join(', ')}.`,
        done.others.slice(0, 4).map((o, i) => ({ value: o.rel, label: `Open ${o.case}`, cls: i ? 'btn-secondary' : 'btn-primary' })));
      if (next) { await go({ path: parentOf(next) }, { focus: next }); mergeInto(next); }
    }
  }

  // ---- shortcuts -------------------------------------------------------------------------------------------------
  function shortcuts() {
    const keys = [
      ['Open', 'Enter'], ['Up one folder', 'Backspace'], ['Preview', 'Space'], ['Move around', '↑ ↓ ← →'],
      ['Find by typing', 'A–Z'], ['Select more', 'Shift + ↑ ↓'], ['Select all', 'Ctrl + A'], ['Clear', 'Esc'],
      ['Copy', 'Ctrl + C'], ['Cut', 'Ctrl + X'], ['Paste', 'Ctrl + V'], ['Undo', 'Ctrl + Z'], ['Redo', 'Ctrl + Shift + Z'],
      ['Rename', 'F2'], ['Delete', 'Del'], ['New folder', 'Shift + N'], ['Upload', 'Shift + U'], ['Search', '/'],
    ];
    const body = el('div', 'files-keys');
    body.innerHTML = keys.map(([what, key]) => `<div><span>${what}</span><kbd>${key}</kbd></div>`).join('');
    openDialog({ title: 'Shortcuts', body, wide: true });
  }

  let typed = '', typedAt = 0;
  function step(d, e) {
    const at = S.items.findIndex((it) => it.rel === S.focus);
    const to = Math.max(0, Math.min(S.items.length - 1, at < 0 ? (d > 0 ? 0 : S.items.length - 1) : at + d));
    const it = S.items[to];
    if (!it) return;
    if (e.shiftKey) { S.anchor = S.anchor ?? S.focus ?? it.rel; span(it.rel); }
    else if (e.ctrlKey || e.metaKey) { S.focus = it.rel; mark(); }
    else only(it.rel);
    rowOf(it.rel)?.scrollIntoView({ block: 'nearest' });
  }
  const across = () => {
    const t = [...bodyEl.querySelectorAll('.files-tile')];
    return Math.max(1, t.filter((n) => n.offsetTop === t[0].offsetTop).length);
  };

  document.addEventListener('keydown', (e) => {
    if (modalOpen()) {
      if (e.key === 'Escape' && !formModal.hidden && !document.querySelector('.app-dialog, .ll-dropdown-panel.open, .search-dropdown-panel.open')) closeForm();
      return;
    }
    if (menuEl.classList.contains('open')) { if (e.key === 'Escape') { closeMenu(); e.preventDefault(); } return; }
    const t = e.target;
    if (t.closest?.('input:not([type=checkbox]), textarea, select, [contenteditable=true], .ll-dropdown, .user-menu-panel')) return;
    const ctrl = e.ctrlKey || e.metaKey;
    const k = e.key;
    const it = S.focus && item(S.focus);
    const onButton = t.closest?.('button, a') && !bodyEl.contains(t);
    const on = (fn) => { e.preventDefault(); fn(); };

    if (ctrl && !e.altKey) {
      const l = k.toLowerCase();
      if (l === 'a') return on(selectAll);
      if (l === 'z') return on(() => undo(e.shiftKey));
      if (l === 'y') return on(() => undo(true));
      if (l === 'c' && !String(getSelection())) return on(() => clip(false));
      if (l === 'x') return on(() => clip(true));
      if (l === 'v') return on(paste);
      if (k === ' ' && S.focus) return on(() => toggle(S.focus));
    }
    if (e.altKey) { if (k === 'ArrowUp') on(up); return undefined; }
    if (k === 'ArrowDown') return on(() => step(S.grid ? across() : 1, e));
    if (k === 'ArrowUp') return on(() => step(S.grid ? -across() : -1, e));
    if (k === 'ArrowRight' || k === 'ArrowLeft') {
      const right = k === 'ArrowRight';
      if (S.grid) return on(() => step(right ? 1 : -1, e));
      if (it?.kind === 'dir' && !it.ghost && S.view === 'folder') return on(() => twist(it.rel, right));
      return undefined;
    }
    if (k === 'Home') return on(() => step(-S.items.length, e));
    if (k === 'End') return on(() => step(S.items.length, e));
    if (ctrl) return undefined;
    if (k === 'Enter' && !onButton) return on(() => it && openItem(it));
    if (k === 'Backspace') return on(up);
    if (k === 'Escape') return on(clearSel);
    if (k === 'F2') return on(rename);
    if (k === 'Delete') return on(() => (S.view === 'bin' ? purge(false) : remove()));
    if (k === ' ' && !onButton) {
      if (typed && Date.now() - typedAt < 800) return on(() => find(' '));
      return on(() => { if (it && S.view !== 'bin') { if (it.kind === 'file') preview(it); else openItem(it); } });
    }
    if (k === '/') return on(() => by('files-search').focus());
    if (k === '?') return on(shortcuts);
    if (e.shiftKey && k === 'N') return on(newFolder);
    if (e.shiftKey && k === 'U') return on(() => upload());
    if (k.length === 1) return on(() => find(k));
    return undefined;
  });
  function find(ch) {
    typed = Date.now() - typedAt < 800 ? typed + ch.toLowerCase() : ch.toLowerCase();
    typedAt = Date.now();
    const hit = S.items.find((i) => i.name.toLowerCase().startsWith(typed));
    if (hit) { only(hit.rel); rowOf(hit.rel)?.scrollIntoView({ block: 'nearest' }); }
  }
  function upload() {
    if (S.view !== 'folder' || !inCase(S.path)) toast('Open a case first. Files go inside a case.', { bad: true });
    else if (place(S.path) === 'final') by('files-pick').click();
    else addForm(S.path);
  }

  // The end of the path is the folder you are in: keep it in sight.
  new ResizeObserver(([entry]) => { entry.target.scrollLeft = entry.target.scrollWidth; }).observe(by('files-crumbs'));

  // ---- the controls ----------------------------------------------------------------------------------------------------
  by('files-new-case').addEventListener('click', newCase);
  by('files-new').addEventListener('click', (e) => {
    if (place(S.path) !== 'final') { addForm(S.path); return; }
    e.stopPropagation();
    const r = e.currentTarget.getBoundingClientRect();
    openMenu(newMenu().slice(1), r.left, r.bottom + 6);
  });
  by('files-fab').addEventListener('click', (e) => { e.stopPropagation(); openMenu(newMenu(), 0, 0); });
  by('files-empty-bin').addEventListener('click', () => purge(true));
  by('files-list').addEventListener('click', () => setGrid(false));
  by('files-grid').addEventListener('click', () => setGrid(true));
  function setGrid(on) { S.grid = on; remember('grid', on); build(); draw(); }
  by('files-info-btn').addEventListener('click', () => { S.info = !S.info; showInfo(); });
  convertAllSelectsToLLD(by('files-chips'));
  ['files-type', 'files-when'].forEach((id) => by(id).addEventListener('change', () => { build(); S.sel.clear(); draw(); }));

  // Sort stays open while rules are added; each press goes up, down, off.
  const sortBox = by('files-sort');
  const sortPanel = sortBox.querySelector('.ll-dropdown-panel');
  function drawSortMenu() {
    sortPanel.innerHTML = '';
    [...COLUMNS, ['type', 'Type']].forEach(([key, label]) => {
      const at = sortRank(key);
      const o = el('div', `ll-option${at < 0 ? '' : ' selected'}`);
      o.innerHTML = `<span>${label}</span>${at < 0 ? '' : `<em>${S.sort.length > 1 ? at + 1 : ''} ${fa(S.sort[at][1] > 0 ? 'fa-arrow-up' : 'fa-arrow-down')}</em>`}`;
      o.addEventListener('click', (e) => { e.stopPropagation(); setSort(key, true); });
      sortPanel.append(o);
    });
  }
  sortBox.querySelector('button').addEventListener('click', (e) => {
    e.stopPropagation();
    drawSortMenu();
    if (sortPanel.classList.toggle('open')) {
      const r = sortBox.getBoundingClientRect();
      sortPanel.style.cssText = `position:fixed;top:${r.bottom + 4}px;left:${Math.min(r.left, innerWidth - 208)}px;width:200px;right:auto`;
    }
  });
  document.addEventListener('click', (e) => { if (!sortBox.contains(e.target)) sortPanel.classList.remove('open'); });

  let typing, before = null;
  const search = by('files-search');
  search.addEventListener('input', () => {
    clearTimeout(typing);
    typing = setTimeout(() => {
      const q = search.value.trim();
      if (S.view !== 'search') before = { view: S.view, path: S.path };
      if (q) go({ view: 'search', q }, { push: S.view !== 'search' }).then(() => history.replaceState({ files: true }, '', url()));
      else if (S.view === 'search') go(before || {});
    }, 250);
  });
  search.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { search.value = ''; search.blur(); if (S.view === 'search') go(before || {}); }
    if (e.key === 'Enter' || e.key === 'ArrowDown') { e.preventDefault(); search.blur(); if (S.items[0]) only(S.items[0].rel); }
  });

  // Files change over the network drive too; look again on coming back.
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !modalOpen() && !jobs.some((j) => j.state === 'sending')) refresh();
  });
  // main.js marks its own save of a case note; the list shows the new time.
  loadOverview();
  arrive();
}());
