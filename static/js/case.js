/* The page of one case.  Every row opens a window to read or change it. */
(function () {
  'use strict';

  const page = document.getElementById('case-page');
  if (!page) return;
  const body = document.getElementById('case-body');
  const c = { year: page.dataset.year, month: page.dataset.month, case: page.dataset.case };
  const { make, icon, isIso, button, day, benchList } = Court;
  const MOST = 6;                       // hearings shown before Show All
  let S = null;
  let allHearings = false;

  // ---- small pieces ----------------------------------------------------------
  function card(title, actions, ...inner) {
    const box = make('section', 'form-card ct-card');
    const head = make('div', 'ct-card-head');
    const right = make('div', 'ct-actions');
    right.append(...[].concat(actions));
    head.append(make('h2', '', title), right);
    box.append(head, ...inner);
    return box;
  }
  const empty = (text) => make('p', 'ct-empty', text);

  function linkButton(label, name, href) {
    const a = make('a', 'btn-ghost');
    a.href = href;
    a.innerHTML = icon(name);
    a.append(make('span', '', label));
    return a;
  }

  /** Rows of cells; on a phone each row becomes a block and *heads* its labels. */
  function table(heads, rows, cls = '') {
    const t = make('table', `ct-table ${cls}`);
    const top = t.createTHead().insertRow();
    heads.forEach((h) => { const th = make('th', '', h); th.scope = 'col'; top.append(th); });
    const tb = t.createTBody();
    rows.forEach(({ cells, onOpen, name }) => {
      const tr = tb.insertRow();
      cells.forEach((cell, i) => {
        const td = tr.insertCell();
        td.dataset.label = heads[i];
        if (cell instanceof Node) td.append(cell); else td.textContent = cell || '—';
        if (!cell) td.classList.add('is-empty');
      });
      if (!onOpen) return;
      tr.classList.add('is-link');
      tr.tabIndex = 0;
      tr.setAttribute('aria-label', name);
      tr.addEventListener('click', (e) => { if (!e.target.closest('button, a')) onOpen(); });
      tr.addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target === tr) onOpen(); });
    });
    return t;
  }

  let toastTimer = 0;
  function toast(text, undo) {
    const t = document.getElementById('case-toast');
    t.replaceChildren(make('span', 'files-toast-text', text));
    if (undo) {
      const b = make('button', 'files-toast-btn', 'Undo');
      b.type = 'button';
      b.addEventListener('click', async () => {
        t.hidden = true;
        try { await undo(); await load(); } catch (err) { toast(err.message); }
      });
      t.append(b);
    }
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 7000);
  }

  /** Wait for a window; show what it saved. */
  async function saved(asked) {
    const out = await asked;
    if (!out) return;
    await load();
    if (out.undo) toast('Deleted', out.undo); else toast('Saved');
  }
  const remover = (kind, row) => async () => {
    const { undo } = await Court.send(`/api/case/${kind}/${row.id}`, {}, 'DELETE');
    return { undo: () => Court.send(`/api/case/${kind}/restore`, { undo }) };
  };

  // ---- files, brief and note ---------------------------------------------------
  const KIND = [[/^pdf$/, 'fa-file-pdf', 'pdf'], [/^(docx?|rtf|odt|txt)$/, 'fa-file-lines', 'doc'], [/^(xlsx?|csv)$/, 'fa-file-excel', 'sheet'],
    [/^(png|jpe?g|gif|webp|heic|tiff?)$/, 'fa-file-image', 'image'], [/^(mp3|aac|wav|ogg|opus|flac|amr|m4a)$/, 'fa-file-audio', 'media'],
    [/^(mp4|m4v|mov|3gp|webm|mkv|avi)$/, 'fa-file-video', 'media']];


  function fileCell(name, under) {
    const [, look, type] = KIND.find(([re]) => re.test(name.split('.').pop().toLowerCase())) || [null, 'fa-file', 'other'];
    const cell = make('span', `ct-file is-${type}`);
    cell.innerHTML = icon(look);
    const text = make('span');
    text.append(Object.assign(make('b', '', name), { title: name }), make('small', '', under));
    cell.append(text);
    return cell;
  }
  const fileUrl = (rel) => `/api/files/open?${new URLSearchParams({ rel })}`;
  function openFile(rel, name, onStep) {
    openDocViewer({ src: fileUrl(rel), name, downloadHref: `${fileUrl(rel)}&download=1`, opener: document.activeElement, onStep });
  }
  function when(seconds) {
    const d = new Date(seconds * 1000);
    if (d.toDateString() === new Date().toDateString()) return 'Today';
    return day(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`, { weekday: false, short: true });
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

  const briefFile = Object.assign(el('input'), { type: 'file', accept: '.pdf', hidden: true });
  page.append(briefFile);
  briefFile.addEventListener('change', async () => {
    const file = briefFile.files[0];
    briefFile.value = '';
    if (!file) return;
    const data = new FormData();
    Object.entries({ Year: c.year, Month: c.month, 'Case Name': c.case, Domain: 'Brief' }).forEach(([k, v]) => data.set(k, v));
    data.append('file', file);
    toast('Uploading the brief…');
    try {
      await offloadLargeFiles(data, 'file', [file], () => {});
      await Court.send('/manage-case/upload', data);
      await load();
      toast('Brief saved');
    } catch (err) { toast(err.message); }
  });
  const briefUrl = () => `/api/case-brief/file?${Court.query(c)}`;

  async function dropEvent(id) {
    try {
      const { undo } = await Court.send(`/api/calendar/events/${id}`, {}, 'DELETE');
      await load();
      toast('Deleted', () => Court.send('/api/calendar/events/restore', { undo }));
    } catch (err) { toast(err.message); }
  }

  // ---- a hearing -----------------------------------------------------------------
  /** Labels and values, without the empty ones. */
  function facts(rows) {
    const t = make('table', 'ct-facts');
    rows.filter(([, v]) => v).forEach(([k, v]) => {
      const tr = t.insertRow();
      tr.append(make('th', '', k));
      tr.insertCell().append(v);
    });
    return t;
  }

  function stepList(steps, close) {
    const box = make('div', 'ct-steps');
    steps.forEach((s) => {
      const row = make('div');
      row.append(make('span', '', [s.what, s.who, `by ${day(s.due, { weekday: false })}`].filter(Boolean).join(', ')));
      if (s.done) row.append(make('span', 'ct-label', s.done_on ? `Done on ${day(s.done_on, { weekday: false })}` : 'Done'));
      else {
        row.append(button('Mark Done', 'fa-check', async (b) => {
          b.disabled = true;
          try {
            await Court.send(`/api/calendar/events/${s.id}/${s.type === 'filing' ? 'mark-filed' : 'mark-complete'}`, {});
            close();
            await load();
            toast('Marked done', () => Court.send(`/api/calendar/events/${s.id}`, { status: 'pending', filed_on: null }, 'PUT'));
          } catch (err) { b.disabled = false; toast(err.message); }
        }, 'btn-ghost ct-small'));
      }
      const drop = make('button', 'icon-btn', '✕');
      drop.type = 'button';
      drop.setAttribute('aria-label', `Delete ${s.what}`);
      drop.addEventListener('click', () => { close(); dropEvent(s.id); });
      row.append(drop);
      box.append(row);
    });
    return box;
  }

  function openHearing(h) {
    const past = h.event_date <= S.today;
    const follow = S.hearings.find((x) => x.id === h.related_event_id);
    const order = h.order_text && make('div', 'ct-order', h.order_text);
    const steps = past ? S.steps.filter((s) => s.hearing === h.id) : S.steps.filter((s) => !s.done);
    const go = (fn) => () => { dlg.close(); fn(); };
    const dlg = openDialog({
      title: `Hearing, ${day(h.event_date)}`,
      wide: true,
      body: facts([
        ['Where', [h.court?.court || S.court.court, h.court_room && `Court ${h.court_room}`, h.item_no && `Item ${h.item_no}`].filter(Boolean).join(', ')],
        ['Bench', h.court?.judges.length ? benchList(h.court.judges) : ''],
        ['For', h.purpose],
        ['What Happened', h.outcome],
        ['Order', order],
        [past ? 'To Be Done After It' : 'To Be Done', steps.length ? stepList(steps, () => dlg.close()) : ''],
        ['Next Date', follow && day(follow.event_date)],
        ['Notes', h.notes],
      ]),
      actions: [
        { label: 'Delete', cls: 'btn-ghost ct-delete', onClick: go(() => dropEvent(h.id)) },
        ...(h.order_rel ? [{ label: 'View Order PDF', onClick: () => openFile(h.order_rel, h.order_rel.split('/').pop()) }] : []),
        { label: 'Edit', cls: past ? 'btn-primary' : undefined, onClick: go(() => editHearing(h)) },
      ],
    });
  }
  const writeAfter = (h, all) => Court.afterForm(h, S, all).then((out) => (out ? saved(out) : load()));   // an order may have been attached
  const editHearing = (h) => (h.event_date <= S.today ? writeAfter(h, true) : saved(Court.hearingForm(c, S, h)));

  // ---- the page ------------------------------------------------------------------
  function head() {
    const box = make('header', 'ct-head');
    const left = make('div', 'ct-head-text');
    left.append(make('h1', '', S.case),
      make('p', '', [S.category, S.our_party && `For the ${S.our_party}`, `Opened ${S.month} ${S.year}`].filter(Boolean).join('  ·  ')));
    const right = make('div', 'ct-actions');
    right.append(button('Add Files', 'fa-plus', addFiles, 'btn-primary'),
      button('Add Hearing', 'fa-calendar-plus', () => saved(Court.hearingForm(c, S)), 'btn-primary'));
    box.append(left, right);
    return box;
  }

  function fact(label, value, cls = '') {
    const box = make('div');
    box.append(make('span', 'ct-label', label), make('b', value ? cls : 'is-empty', value || '—'));
    return box;
  }

  const nextLine = () => (S.next_hearing ? Court.listed(S.next_hearing) : '');

  function viewCourt() {
    const heard = S.hearings.filter((h) => h.event_date <= S.today && h.status !== 'cancelled');
    const dlg = openDialog({
      title: 'Court Details',
      wide: true,
      body: facts([
        ...Court.COURT.map(([k, label]) => [label, S.court[k]]),
        ['Bench', S.court.judges.length ? benchList(S.court.judges) : ''],
        ['Next Hearing', nextLine()],
        ['Listed For', S.next_hearing?.purpose],
        ['Last Hearing', heard[0] && [day(heard[0].event_date), heard[0].outcome].filter(Boolean).join(', ')],
        ['First Hearing', heard.length > 1 && day(heard.at(-1).event_date)],
        ['Category', S.category], ['We Are For', S.our_party && `The ${S.our_party}`],
      ]),
      actions: [{ label: 'Edit', onClick: () => { dlg.close(); editCourt(); } }, { label: 'Close', cls: 'btn-primary', value: null }],
    });
  }
  const editCourt = () => saved(Court.courtForm(c, S.court));

  function courtCard() {
    const strip = make('div', 'ct-strip');
    strip.append(...Court.COURT.map(([k, label]) => fact(label, S.court[k])), fact('Next Hearing', nextLine(), 'ct-soon'));
    const usual = S.next_hearing?.court?.judges.length ? S.next_hearing.court.judges : S.court.judges;
    const bench = make('div', 'ct-bench');
    bench.append(make('span', 'ct-label', 'Bench'), Court.benchLine(usual));
    return card('Court Details', [button('View', 'fa-eye', viewCourt), button('Edit', 'fa-pen', editCourt)], strip, bench);
  }

  const NOT_YET = /^(un|not?\b|refus|return|await|pending|left|incomplete|nil|none)/i;
  function notices() {
    const add = button('Add Respondent', 'fa-plus', () => saved(Court.partyForm(c)));
    if (!S.parties.length) return card('Notice and Replies', add, empty('Add the respondents to follow notice, service and replies.'));
    return card('Notice and Replies', add, table(['Respondent', ...Court.STAGES.map(([, label]) => label)], S.parties.map((p, n) => {
      let open = true;                  // the first step still to come says Mark
      const cells = Court.STAGES.map(([k, label]) => {
        const done = p[k] && !NOT_YET.test(p[k]);
        const b = make('button', `ct-stage${done ? ' is-done' : p[k] ? ' is-not' : ''}`);
        b.type = 'button';
        if (done) b.innerHTML = icon('fa-check');
        b.append(make('span', '', p[k] ? (isIso(p[k]) ? day(p[k], { weekday: false, short: true }) : p[k]) : open ? 'Mark' : '—'));
        b.title = p[k] && !isIso(p[k]) ? p[k] : label;
        b.setAttribute('aria-label', `${label}, ${p.name}: ${p[k] || 'mark'}`);
        if (!done) open = false;
        b.addEventListener('click', () => saved(Court.stageForm(c, p, k, label)));
        return b;
      });
      const name = make('span');
      name.append(make('b', '', `${n + 1}. ${p.name}`));
      if (p.note) name.append(' ', make('small', 'ct-label', p.note));
      return { cells: [name, ...cells], name: p.name, onOpen: () => saved(Court.partyForm(c, p, remover('parties', p))) };
    }), 'is-stages'));
  }

  function hearings() {
    const link = linkButton('Calendar', 'fa-calendar-days', '/calendar');
    if (!S.hearings.length) return card('Hearings', link, empty('No hearings yet.'));
    const shown = allHearings ? S.hearings : S.hearings.slice(0, MOST);
    const t = table(['Date', 'Item', 'What Happened', ''], shown.map((h) => {
      let what = h.outcome || { adjourned: 'Adjourned', cancelled: 'Cancelled', done: 'Done' }[h.status] || h.purpose || '';
      if (h.id === S.next_hearing?.id) what = make('span', 'ct-soon', 'Next hearing');
      else if (h.status === 'pending' && h.event_date <= S.today) {
        what = button('Write What Happened', 'fa-pen', () => writeAfter(h), 'btn-ghost ct-small');
      }
      const edit = make('button', 'icon-btn');
      edit.type = 'button';
      edit.title = 'Edit';
      edit.setAttribute('aria-label', `Edit the hearing on ${day(h.event_date)}`);
      edit.innerHTML = icon('fa-pen');
      edit.addEventListener('click', () => editHearing(h));
      return { cells: [make('b', '', day(h.event_date, { weekday: false })), h.item_no, what, edit], name: `Hearing on ${day(h.event_date)}`, onOpen: () => openHearing(h) };
    }), 'is-hearings');
    if (shown.length === S.hearings.length) return card('Hearings', link, t);
    const more = make('button', 'btn-ghost ct-more', `Show All ${S.hearings.length}`);
    more.type = 'button';
    more.addEventListener('click', () => { allHearings = true; draw(); });
    return card('Hearings', link, t, more);
  }

  function files() {
    const link = linkButton('Open in Files', 'fa-folder', `/files?${new URLSearchParams({ path: S.rel })}`);
    if (!S.files.length) return card('Files', link, empty('No files yet.'));
    const show = (i) => { if (S.files[i]) openFile(S.files[i].rel, S.files[i].name, (by) => show(i + by)); };
    return card('Files', link, table(['Name', 'Added'], S.files.map((f, i) => ({
      cells: [fileCell(f.name, f.rel.split('/').slice(3, -1).join(' › ')), when(f.mtime)], name: f.name, onOpen: () => show(i),
    })), 'is-files'));
  }

  function applications() {
    const add = button('Add', 'fa-plus', () => saved(Court.applicationForm(c, null, null, !S.applications.length)));
    if (!S.applications.length) return card('Applications', add, empty('Add the main case and the applications in it.'));
    return card('Applications', add, table(['Application', 'No.', 'Status'], S.applications.map((a) => {
      const name = make('span');
      name.append(make(a.main ? 'b' : 'span', '', a.title));
      if (a.main) name.append(' ', make('span', 'ct-main', 'Main'));
      return { cells: [name, a.number, a.status], name: a.title, onOpen: () => saved(Court.applicationForm(c, a, remover('applications', a))) };
    })));
  }

  function earlier() {
    const add = button('Link', 'fa-link', () => saved(Court.linkForm(c)));
    if (!S.links.length) return card('Earlier Cases', add, empty('Link the cases this one came from, in any court.'));
    const list = make('ol', 'ct-chain');
    const row = (cls, title, under, tail, onOpen) => {
      const li = make('li', cls);
      const text = make(onOpen ? 'button' : 'div', 'ct-chain-text');
      text.append(make('b', '', title), make('small', '', under.filter(Boolean).join('  ·  ')));
      if (onOpen) { text.type = 'button'; text.title = 'Edit'; text.addEventListener('click', onOpen); }
      li.append(text, ...(tail ? [tail] : []));
      list.append(li);
    };
    const entry = (l) => {
      const open = linkButton('Open Case', 'fa-arrow-up-right-from-square', Court.pageUrl({ year: l.link_year, month: l.link_month, case: l.link_name }));
      open.classList.add('ct-small');
      const result = [l.result || (l.decided_on && 'Decided'), l.decided_on && day(l.decided_on, { weekday: false })].filter(Boolean).join(' ');
      row('', l.court || l.link_name || l.case_no, [(l.court || l.link_name) && l.case_no, l.later ? 'Later case' : result],
        l.ours ? open : make('span', 'ct-label', l.link_name ? 'No longer here' : 'Not our case'),
        l.later ? null : () => saved(Court.linkForm(c, l, remover('links', l))));
    };
    S.links.filter((l) => !l.later).forEach(entry);
    row('is-now', S.court.court || S.case, [S.court.case_no, 'This case']);
    S.links.filter((l) => l.later).forEach(entry);
    return card('Earlier Cases', add, list);
  }

  function caseNote() {
    const note = make('div', 'ct-note note-markdown');
    note.innerHTML = renderMarkdown(S.note);        // escapes what is written; the same as in the note window
    return card('Case Note', button('View / Edit', 'fa-pen', openNote), S.note ? note : empty('Nothing written yet.'));
  }

  function brief() {
    const add = button(S.brief ? 'Replace' : 'Upload', 'fa-file-arrow-up', () => briefFile.click());
    if (!S.brief) return card('Case Brief', add, empty('No brief yet. Upload it as a PDF.'));
    const name = `Brief - ${S.case}.pdf`;
    const open = make('button', 'ct-open');
    open.type = 'button';
    open.append(fileCell(name, `Added ${when(S.brief)}`));
    open.addEventListener('click', () => openDocViewer({ src: briefUrl(), name, downloadHref: `${briefUrl()}&download=1`, opener: open }));
    return card('Case Brief', add, open);
  }

  function reports() {
    const url = (id) => `/report?${Court.query(c)}${id ? `&id=${id}` : ''}`;
    const add = linkButton('New Report', 'fa-plus', url());
    if (!S.reports.length) return card('Office Reports', add, empty('No reports yet.'));
    return card('Office Reports', add, table(['Report', ''], S.reports.map((r) => {
      const edit = linkButton('Edit', 'fa-pen', url(r.id));
      edit.classList.add('ct-small');
      return { cells: [fileCell(r.name.replace(/^(Office Report \d\d-\d\d-\d{4}) - .*(\.pdf)$/i, '$1$2'), `Added ${when(r.mtime)}`), r.id ? edit : make('span')],
        name: r.name, onOpen: () => openFile(r.rel, r.name) };
    }), 'is-files'));
  }

  function row(cls, ...cards) {
    const box = make('div', cls);
    box.append(...cards);
    return box;
  }
  function draw() {
    const at = window.scrollY;
    body.replaceChildren(head(), courtCard(), notices(), row('ct-pair', hearings(), files()),
      row('ct-pair', applications(), earlier()), row('ct-three', caseNote(), brief(), reports()));
    window.scrollTo(0, at);
  }

  async function load() {
    try {
      S = await Court.load(`/api/case?${Court.query(c)}`);
    } catch (err) {
      const home = make('a', 'btn-primary', 'Home');
      home.href = '/';
      const box = make('div', 'form-card ct-card');
      box.append(empty(err.status === 404 ? 'This case is no longer here. It may have been renamed or deleted.' : err.message), home);
      body.replaceChildren(box);
      return;
    }
    draw();
  }
  load();
}());
