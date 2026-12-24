/* The page of one case: its court details, hearings and newest files. */
(function () {
  'use strict';

  const page = document.getElementById('case-page');
  if (!page) return;
  const body = document.getElementById('case-body');
  const c = { year: page.dataset.year, month: page.dataset.month, case: page.dataset.case };
  const { day } = Court;
  let S = null;

  // ---- small pieces ----------------------------------------------------------
  const make = (tag, cls, text) => Object.assign(el(tag, cls), text === undefined ? {} : { textContent: text });

  function button(label, icon, onClick, cls = 'btn-ghost') {
    const b = make('button', cls);
    b.type = 'button';
    b.innerHTML = `<i class="fa-solid ${icon}" aria-hidden="true"></i>`;
    b.append(make('span', '', label));
    b.addEventListener('click', () => onClick(b));
    return b;
  }

  function iconButton(label, icon, onClick, danger = false) {
    const b = make('button', `icon-btn${danger ? ' icon-danger' : ''}`);
    b.type = 'button';
    b.title = label;
    b.setAttribute('aria-label', label);
    b.innerHTML = `<i class="fa-solid ${icon}" aria-hidden="true"></i>`;
    b.addEventListener('click', (e) => { e.stopPropagation(); onClick(b); });
    return b;
  }

  function card(title, action, cls = '') {
    const box = make('section', `form-card ct-card ${cls}`);
    const head = make('div', 'ct-card-head');
    head.append(make('h2', '', title));
    if (action) head.append(action);
    box.append(head);
    return box;
  }

  /** Rows of cells; on a phone each row becomes a block and *heads* its labels. */
  function table(heads, rows, cls = '') {
    const t = make('table', `ct-table ${cls}`);
    const top = t.createTHead().insertRow();
    heads.forEach((h) => { const th = make('th', '', h); th.scope = 'col'; top.append(th); });
    const tb = t.createTBody();
    rows.forEach(({ cells, tail, onOpen, name, on }) => {
      const tr = tb.insertRow();
      if (on) tr.className = 'is-next';
      cells.forEach((cell, i) => {
        const td = tr.insertCell();
        td.dataset.label = heads[i];
        if (cell instanceof Node) td.append(cell); else td.textContent = cell || '—';
        if (!(cell instanceof Node) && !cell) td.classList.add('is-empty');
      });
      const td = tr.insertCell();
      td.className = 'ct-tail';
      const icons = make('div', 'icon-row');
      icons.append(...tail);
      td.append(icons);
      if (onOpen) {
        tr.classList.add('is-link');
        tr.tabIndex = 0;
        tr.setAttribute('aria-label', name);
        tr.addEventListener('click', onOpen);
        tr.addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target === tr) onOpen(); });
      }
    });
    if (rows.length) top.append(make('th'));
    return t;
  }

  let toastTimer = 0;
  function toast(text, undo) {
    const t = document.getElementById('case-toast');
    t.innerHTML = '';
    t.append(make('span', 'files-toast-text', text));
    if (undo) {
      const b = make('button', 'files-toast-btn', 'Undo');
      b.type = 'button';
      b.addEventListener('click', async () => {
        t.hidden = true;
        try { await undo(); } catch (err) { toast(err.message); }
        load();
      });
      t.append(b);
    }
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 7000);
  }

  // ---- actions -----------------------------------------------------------------
  async function editFiling(filing) {
    const first = !S.filings.length;
    if (await Court.filingForm(c, filing, { court: first ? S.court : '' })) { await load(); toast(filing ? 'Saved' : 'Filing added'); }
  }

  async function removeFiling(f) {
    const { undo } = await Court.send(`/api/case/filings/${f.id}`, {}, 'DELETE').catch((err) => { toast(err.message); return {}; });
    if (!undo) return;
    await load();
    toast(`“${f.label}” deleted`, () => Court.send('/api/case/filings/restore', { undo }));
  }

  async function editHearing(h) {
    if (await Court.hearingForm(c, S.filings, h)) { await load(); toast(h ? 'Saved' : 'Hearing added'); }
  }

  async function removeHearing(h) {
    const { undo } = await Court.send(`/api/calendar/events/${h.id}`, {}, 'DELETE').catch((err) => { toast(err.message); return {}; });
    if (!undo) return;
    await load();
    toast(`Hearing on ${day(h.event_date, false)} deleted`, () => Court.send('/api/calendar/events/restore', { undo }));
  }

  const formModal = document.getElementById('files-form');
  function closeForm() {
    formModal.hidden = true;
    document.getElementById('form-host').innerHTML = '';
    window.__refreshNoteButton = noteSaved;
  }
  document.getElementById('files-form-close').addEventListener('click', closeForm);

  function addFiles() {
    document.getElementById('files-form-title').textContent = 'Add Files';
    formModal.hidden = false;
    manageCaseForm({
      preset: { ...c },
      onUploaded: async ({ count }) => {
        closeForm();
        await load();
        toast(count ? `${count} ${count === 1 ? 'file' : 'files'} added` : 'Nothing was added');
      },
    });
  }

  let note = null;
  async function openNote() {
    const r = await fetch(`/api/note/${[c.year, c.month, c.case].map(encodeURIComponent).join('/')}`);
    const data = await r.json().catch(() => ({}));
    if (!r.ok) { toast('The note could not be opened.'); return; }
    note = { kind: 'case', year: c.year, month: c.month, caseName: c.case };
    openNotesModal(data.content || '', data.content ? 'update' : 'create', note);
  }
  /* The folder follows the party names, so saving the note can rename the case. */
  function noteSaved() {
    if (note && note.caseName !== c.case) location.replace(Court.pageUrl({ ...c, case: note.caseName }));
    else load();
  }
  window.__refreshNoteButton = noteSaved;

  // ---- the page ------------------------------------------------------------------
  function head() {
    const box = make('header', 'ct-head');
    const left = make('div', 'ct-head-text');
    left.append(make('h1', '', S.case));
    left.append(make('p', '', [S.category, S.our_party && `For the ${S.our_party}`, `Opened ${S.month} ${S.year}`].filter(Boolean).join('  ·  ')));
    const right = make('div', 'ct-actions');
    right.append(
      button('Add Files', 'fa-plus', addFiles, 'btn-primary'),
      button('Add Hearing', 'fa-calendar-plus', () => editHearing(null), 'btn-primary'),
      button('Case Note', 'fa-note-sticky', openNote),
    );
    box.append(left, right);
    return box;
  }

  function filings() {
    const box = card('Court Details', button('Add Filing', 'fa-plus', () => editFiling(null)));
    if (!S.filings.length) {
      box.append(make('p', 'ct-empty', 'Add the diary number, case number and court once. Every hearing then fills itself in.'));
      return box;
    }
    const order = ['title', 'court', 'diary_no', 'case_no', 'cnr', 'bench'];
    box.append(table(order.map((k) => Court.FIELDS.find(([n]) => n === k)[1]), S.filings.map((f) => ({
      cells: order.map((k) => (k === 'title' && f.title ? make('b', '', f.title) : f[k])),
      tail: [iconButton('Edit', 'fa-pen', () => editFiling(f)), iconButton('Delete', 'fa-trash', () => removeFiling(f), true)],
    })), 'is-filings'));
    return box;
  }

  function hearings() {
    const link = make('a', 'btn-ghost');
    link.href = '/calendar';
    link.innerHTML = '<i class="fa-solid fa-calendar-days" aria-hidden="true"></i><span>Calendar</span>';
    const box = card('Hearings', link);
    if (!S.hearings.length) {
      box.append(make('p', 'ct-empty', 'No hearings yet.'));
      return box;
    }
    const next = S.next_hearing?.id;
    box.append(table(['Date', 'Filing', 'Item', 'What Happened'], S.hearings.map((h) => {
      const what = h.id === next ? make('span', 'ct-soon', 'Next hearing')
        : h.outcome || { adjourned: 'Adjourned', cancelled: 'Cancelled', done: 'Done' }[h.status] || '';
      return {
        cells: [make('b', '', day(h.event_date, false)), h.court?.label || '', h.item_no || '', what],
        tail: [iconButton('Edit', 'fa-pen', () => editHearing(h)), iconButton('Delete', 'fa-trash', () => removeHearing(h), true)],
        on: h.id === next,
      };
    })));
    return box;
  }

  function when(seconds) {
    const d = new Date(seconds * 1000);
    if (d.toDateString() === new Date().toDateString()) return 'Today';
    return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
  }

  const KIND = [[/^pdf$/, 'fa-file-pdf', 'pdf'], [/^(docx?|rtf|odt|txt)$/, 'fa-file-lines', 'doc'], [/^(xlsx?|csv)$/, 'fa-file-excel', 'sheet'],
    [/^(png|jpe?g|gif|webp|heic|tiff?)$/, 'fa-file-image', 'image'], [/^(mp3|aac|wav|ogg|opus|flac|amr|m4a)$/, 'fa-file-audio', 'media'],
    [/^(mp4|m4v|mov|3gp|webm|mkv|avi)$/, 'fa-file-video', 'media']];

  function files() {
    const open = make('a', 'btn-ghost');
    open.href = `/files?${new URLSearchParams({ path: S.rel })}`;
    open.innerHTML = '<i class="fa-solid fa-folder" aria-hidden="true"></i><span>Open in Files</span>';
    const box = card('Files', open);
    if (!S.files.length) {
      box.append(make('p', 'ct-empty', 'No files yet.'));
      return box;
    }
    const src = (f) => `/api/files/open?${new URLSearchParams({ rel: f.rel })}`;
    const show = (i, opener) => {
      const f = S.files[i];
      if (!f) return;
      openDocViewer({ src: src(f), name: f.name, downloadHref: `${src(f)}&download=1`, opener, onStep: (by) => show(i + by, opener) });
    };
    box.append(table(['Name', 'Added'], S.files.map((f, i) => {
      const ext = f.name.split('.').pop().toLowerCase();
      const [, icon, kind] = KIND.find(([re]) => re.test(ext)) || [null, 'fa-file', 'other'];
      const name = make('span', `ct-file is-${kind}`);
      name.innerHTML = `<i class="fa-solid ${icon}" aria-hidden="true"></i>`;
      const text = make('span');
      text.append(make('b', '', f.name), make('small', '', f.rel.split('/').slice(3, -1).join(' › ')));
      name.append(text);
      const dl = make('a', 'icon-btn');
      dl.href = `${src(f)}&download=1`;
      dl.title = 'Download';
      dl.setAttribute('aria-label', `Download ${f.name}`);
      dl.innerHTML = '<i class="fa-solid fa-download" aria-hidden="true"></i>';
      dl.addEventListener('click', (e) => e.stopPropagation());
      return { cells: [name, when(f.mtime)], tail: [dl], onOpen: () => show(i), name: f.name };
    }), 'is-files'));
    return box;
  }

  async function load() {
    try {
      S = await Court.load(`/api/case?${Court.query(c)}`);
    } catch (err) {
      body.innerHTML = '';
      const box = make('div', 'form-card ct-card');
      const home = make('a', 'btn-primary', 'Home');
      home.href = '/';
      box.append(make('p', 'ct-empty', err.status === 404 ? 'This case is no longer here. It may have been renamed or deleted.' : err.message), home);
      body.append(box);
      return;
    }
    const at = window.scrollY;
    const pair = make('div', 'ct-pair');
    pair.append(hearings(), files());
    body.replaceChildren(head(), filings(), pair);
    window.scrollTo(0, at);
  }
  load();
}());
