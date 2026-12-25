/* The office report: filled in from the case, typed on like the invoice, and
 * saved as a PDF in the case.  The names of the fields, and the filling in,
 * are in services/reports.py.  Needs main.js and court.js.
 */
(function () {
  'use strict';

  const page = document.getElementById('report-page');
  if (!page) return;
  const sheet = document.getElementById('report-sheet');
  const saveBtn = document.getElementById('report-save');
  const said = document.getElementById('report-said');
  const c = { year: page.dataset.year, month: page.dataset.month, case: page.dataset.case };
  const { make } = Court;
  const LONG = new Set(['order', 'this_time', 'notes', 'happened']);
  let id = new URLSearchParams(location.search).get('id');
  let shape = [];                       // the fields in order; those with columns are rows
  const field = (name) => shape.find((f) => f.name === name);
  let earlier = [];
  let dirty = false;

  function tell(text, wrong = false) {
    said.textContent = text;
    said.hidden = !text;
    said.classList.toggle('is-wrong', wrong);
  }

  // ---- text on the sheet ---------------------------------------------------
  const read = (node) => node.innerText.replace(/\u00a0/g, ' ').trim();
  function box(name, text, hint, cls = '') {
    const n = make(LONG.has(name) ? 'div' : 'span', `invoice-field ${LONG.has(name) ? 'description-field' : ''} ${cls}`, text || '');
    n.contentEditable = 'true';
    n.dataset.f = name;
    n.dataset.placeholder = hint;
    n.setAttribute('role', 'textbox');
    n.setAttribute('aria-label', hint);
    return n;
  }
  sheet.addEventListener('input', () => { dirty = true; tell(''); });
  sheet.addEventListener('paste', (e) => {          // plain text only
    if (!e.target.closest('[contenteditable="true"]')) return;
    e.preventDefault();
    document.execCommand('insertText', false, e.clipboardData.getData('text/plain'));
  });
  sheet.addEventListener('keydown', (e) => {        // Enter leaves a one-line field
    const field = e.target.closest('[contenteditable="true"]');
    if (!field || e.key !== 'Enter' || field.classList.contains('description-field')) return;
    e.preventDefault();
    field.blur();
  });
  sheet.addEventListener('focusout', (e) => {       // a stray <br> would hide the hint
    const field = e.target.closest?.('[contenteditable="true"]');
    if (field && !read(field)) field.textContent = '';
  });
  window.addEventListener('beforeunload', (e) => { if (dirty) e.preventDefault(); });

  function adder(text, onClick) {
    const b = make('button', 'invoice-add', `+ ${text}`);
    b.type = 'button';
    b.addEventListener('click', () => { dirty = true; onClick(); });
    return b;
  }
  function remover(what, node, then) {
    const x = make('button', 'invoice-remove', '×');
    x.type = 'button';
    x.setAttribute('aria-label', `Remove ${what}`);
    x.addEventListener('click', () => { node.remove(); dirty = true; then(); });
    return x;
  }

  // ---- parts -----------------------------------------------------------------
  const PARTS = [['hearings', 'Last Date'], ['steps', 'To Be Done'], ['this_time', 'This Time'],
    ['notes', 'Our Notes'], ['parties', 'Notice and Replies'], ['applications', 'Pending Applications']];
  /** Number the parts that will be printed, as the PDF does. */
  function number() {
    let n = 0;
    sheet.querySelectorAll('[data-part]').forEach((part) => {
      const used = [...part.querySelectorAll('[data-f]')].some((f) => read(f));
      const h = part.querySelector('h3');
      h.classList.toggle('is-unused', !used);
      h.textContent = `${used ? `${n += 1}. ` : ''}${part.dataset.title}`;
    });
  }
  sheet.addEventListener('input', number);

  function hearings(rows) {
    const list = make('div');
    const add = (h) => {
      const one = make('div', 'rp-hearing');
      one.dataset.row = '';
      one.append(box('date', h.date, 'Date'), box('happened', h.happened, 'What happened'), box('order', h.order, 'What the court said', 'rp-order'),
        remover('this date', one, choices));
      list.append(one);
    };
    const more = make('div');
    function choices() {                // the earlier dates that are not on the sheet
      const on = new Set([...list.querySelectorAll('[data-f="date"]')].map(read));
      const next = earlier.find((h) => !on.has(h.date) && (h.order || h.happened));
      more.replaceChildren(...(next ? [adder(`Add ${next.date}`, () => { add(next); choices(); })] : []),
        adder('Add Date', () => { add({}); list.lastChild.querySelector('[data-f]').focus(); number(); }));
      number();
    }
    rows.forEach(add);
    return [list, more, choices];
  }

  function table(name, rows) {
    const t = make('table');
    const heads = t.createTHead().insertRow();
    field(name).columns.forEach(({ label }) => heads.append(make('th', '', label)));
    heads.append(make('th', 'rp-x'));
    const tb = t.createTBody();
    const settle = () => { t.hidden = !tb.rows.length; number(); };
    const add = (r = {}) => {
      const tr = tb.insertRow();
      tr.dataset.row = '';
      field(name).columns.forEach(({ name: k, label }) => {
        const td = tr.insertCell();
        td.dataset.label = label;
        td.append(box(k, r[k], ''));
        td.firstChild.setAttribute('aria-label', label);
      });
      const td = tr.insertCell();
      td.className = 'rp-x';
      td.append(remover('row', tr, settle));
    };
    rows.forEach(add);
    return [t, adder('Add Row', () => { add(); settle(); tb.lastChild.querySelector('[data-f]').focus(); }), settle];
  }

  function draw(d) {
    const top = make('div', 'rp-head');
    [['court', 'Court'], ['case_no', 'Case number'], ['title', 'Case name']].forEach(([k, hint]) => {
      const p = make('p');
      p.append(box(k, d[k], hint));
      top.append(p);
    });
    top.append(make('h2', '', 'OFFICE REPORT'));
    const place = make('div', 'rp-place');      // the date on the left, the court and item on the right
    const right = make('div');
    [['court_room', 'Court'], ['item_no', 'Item']].forEach(([k, label]) => {
      const p = make('p', '', `${label} `);
      p.append(box(k, d[k], 'No.'));
      right.append(p);
    });
    place.append(box('listed_on', d.listed_on, 'Next date'), right);
    const bench = make('p', 'rp-bench');
    bench.append(make('b', '', 'Bench: '), box('bench', d.bench, 'Judges'));
    sheet.replaceChildren(place, top, bench);
    const after = [];
    PARTS.forEach(([name, title]) => {
      const part = make('div');
      part.dataset.part = name;
      part.dataset.title = title;
      part.append(make('h3'));
      if (!field(name).columns) part.append(box(name, d[name], field(name).label));
      else {
        const [main, more, settle] = name === 'hearings' ? hearings(d[name]) : table(name, d[name]);
        part.append(main, more);
        after.push(settle);
      }
      sheet.append(part);
    });
    after.forEach((f) => f());
    number();
  }

  function collect() {
    const out = {};
    shape.forEach(({ name, columns }) => {
      out[name] = !columns ? read(sheet.querySelector(`[data-f="${name}"]`))
        : [...sheet.querySelectorAll(`[data-part="${name}"] [data-row]`)].map((row) => Object.fromEntries(
          columns.map(({ name: k }) => [k, read(row.querySelector(`[data-f="${k}"]`))])));
    });
    return out;
  }

  saveBtn.addEventListener('click', async () => {
    saveBtn.disabled = true;
    saveBtn.classList.add('is-busy');
    tell('');
    try {
      const made = await Court.send('/api/report', { ...c, report: collect() });
      dirty = false;
      id = made.id;
      history.replaceState(null, '', `/report?${Court.query(c)}&id=${id}`);
      const a = Object.assign(el('a'), { href: `/api/files/open?${new URLSearchParams({ rel: made.rel, download: 1 })}` });
      document.body.append(a);
      a.click();
      a.remove();
      tell(`Saved in the case, in Office Reports.${/[\u0900-\u097f]/.test(sheet.textContent) ? ' Hindi letters are kept here, but the PDF cannot print them.' : ''}`);
    } catch (err) { tell(err.message, true); }
    saveBtn.disabled = false;
    saveBtn.classList.remove('is-busy');
  });

  (async () => {
    try {
      const got = await Court.load(`/api/report?${Court.query(c)}${id ? `&id=${encodeURIComponent(id)}` : ''}`);
      shape = got.fields;
      earlier = got.earlier;
      draw(got.report);
      saveBtn.disabled = false;
    } catch (err) { tell(err.message, true); }
  })();
}());
