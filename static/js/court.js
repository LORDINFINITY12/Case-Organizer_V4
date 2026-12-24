/* Court details, shared by the case page and the home page: the two windows
 * (a filing, a hearing) and how dates and hearings are written.  The rules are
 * in services/court.py.  Needs main.js.
 */
window.Court = (function () {
  'use strict';

  const FIELDS = [
    ['title', 'Filing', 'Anticipatory Bail'],
    ['court', 'Court', ''],
    ['case_no', 'Case No.', 'SLP (Crl.) 678/2026'],
    ['diary_no', 'Diary No.', '12345/2026'],
    ['cnr', 'CNR No.', '16 letters and digits'],
    ['bench', 'Bench', 'Justice A, Justice B'],
  ];
  const PURPOSES = ['Appearance', 'Arguments', 'Evidence', 'Final Hearing', 'Judgment', 'Mention', 'Directions'];

  async function send(url, body, method = 'POST') {
    let r;
    try {
      r = await fetch(url, {
        method,
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': _csrfToken() },
        body: JSON.stringify(body || {}),
      });
    } catch (_) { throw new Error('The server could not be reached.'); }
    const data = await r.json().catch(() => ({}));
    if (!r.ok || !data.ok) throw new Error(data.msg || 'That did not work. Try again.');
    return data;
  }

  async function load(url) {
    const r = await fetch(url);
    const data = await r.json().catch(() => ({}));
    if (!r.ok || !data.ok) throw Object.assign(new Error(data.msg || 'This could not be loaded.'), { status: r.status });
    return data;
  }

  /** "Mon, 28 Dec 2026" */
  function day(iso, weekday = true) {
    const [y, m, d] = iso.split('-').map(Number);
    return new Date(y, m - 1, d).toLocaleDateString('en-GB', {
      weekday: weekday ? 'short' : undefined, day: 'numeric', month: 'short', year: 'numeric',
    });
  }

  const query = (c) => new URLSearchParams({ year: c.year, month: c.month, case: c.case });
  const pageUrl = (c) => `/case?${query(c)}`;

  /** A labelled box.  *control* is an element, or an attribute list for an input. */
  function field(name, label, control, wide = false) {
    const box = el('div', `ct-field${wide ? ' full-span' : ''}`);
    const text = el('span', 'ct-label');
    text.textContent = label;
    let node = control;
    if (!(control instanceof Element)) {
      node = Object.assign(el('input'), { type: 'text', autocomplete: 'off', ...control });
      node.dataset.field = name;
    }
    (node.matches('input,select,textarea') ? node : node.querySelector('input'))?.setAttribute('aria-label', label);
    box.append(text, node);
    return box;
  }

  /** Open a form; *save* gets the button's click, throws to say what is wrong. */
  function formDialog(title, grid, save) {
    const wrong = el('p', 'ct-wrong');
    wrong.setAttribute('role', 'alert');
    wrong.hidden = true;
    let out = null;
    const dlg = openDialog({
      title,
      wide: true,
      body: [grid, wrong],
      actions: [
        { label: 'Cancel', value: null },
        {
          label: 'Save',
          cls: 'btn-primary',
          onClick: async (b) => {
            b.disabled = true;
            wrong.hidden = true;
            try {
              out = await save();
              dlg.close(out);
            } catch (err) {
              wrong.textContent = err.message;
              wrong.hidden = false;
              b.disabled = false;
            }
          },
        },
      ],
    });
    grid.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' || e.defaultPrevented || !e.target.matches('input')) return;
      e.preventDefault();
      dlg.buttons[1].click();
    });
    return dlg;
  }

  /** Add a filing to *c*, or change *filing*.  Resolves with the saved filing, or null. */
  function filingForm(c, filing = null, { court = '' } = {}) {
    const grid = el('div', 'form-grid ct-grid');
    const dd = buildSearchableDropdown('ct-court-text', 'ct-court', 'Choose or type a court', {
      includeSupremeCourt: true, allowFreeText: true,
    });
    dd.setVal(filing ? filing.court : court);
    FIELDS.forEach(([name, label, hint]) => {
      grid.append(name === 'court' ? field(name, label, dd.wrapper)
        : field(name, label, { value: filing ? filing[name] : '', placeholder: hint }));
    });
    const dlg = formDialog(filing ? 'Edit Filing' : 'Add Filing', grid, async () => {
      const values = { court: dd.input.value.trim() };
      grid.querySelectorAll('[data-field]').forEach((i) => { values[i.dataset.field] = i.value; });
      return (await (filing
        ? send(`/api/case/filings/${filing.id}`, values, 'PUT')
        : send('/api/case/filings', { year: c.year, month: c.month, case: c.case, ...values }))).filing;
    });
    grid.querySelector('input').focus();
    return dlg.done;
  }

  function select(name, options, value) {
    const s = el('select');
    s.dataset.field = name;
    options.forEach(([v, text]) => s.append(Object.assign(el('option'), { value: v, textContent: text })));
    s.value = value ?? '';
    return s;
  }

  /**
   * Add a hearing to *c*, or change *hearing*.  The filing fills in the court
   * and the numbers; only what belongs to the day is typed.
   */
  function hearingForm(c, filings, hearing = null) {
    const grid = el('div', 'form-grid ct-grid');
    const chosen = hearing ? hearing.filing_id : filings[0]?.id;
    const pick = select('filing_id', [['', filings.length ? 'Not in a filing' : 'No filings yet'],
      ...filings.map((f) => [f.id, f.label])], chosen || '');
    pick.disabled = !filings.length;
    const purposes = [...PURPOSES];
    if (hearing?.purpose && !purposes.includes(hearing.purpose)) purposes.push(hearing.purpose);
    const known = el('div', 'ct-known full-span');
    known.setAttribute('aria-live', 'polite');
    const date = Object.assign(el('input'), { type: 'date', id: 'ct-date' });
    const bench = field('bench', 'Bench', {});
    grid.append(
      field('filing_id', 'Filing', pick),
      field('event_date', 'Date', date),
      known,
      field('item_no', 'Item No.', { value: hearing?.item_no || '' }),
      field('court_room', 'Court Room', { value: hearing?.court_room || '' }),
      field('purpose', 'Purpose', select('purpose', [['', 'Purpose'], ...purposes.map((p) => [p, p])], hearing?.purpose)),
      bench,
    );
    const next = Object.assign(el('input'), { type: 'date', id: 'ct-next' });
    if (hearing) {
      grid.append(field('outcome', 'What Happened', { value: hearing.outcome || '', placeholder: 'Notice issued' }));
      if (hearing.status === 'pending') grid.append(field('adjourned_to', 'Next Date', next));
    }

    const benchBox = bench.querySelector('input');
    let filled = hearing ? (hearing.bench || hearing.court?.bench || '') : null;
    function fill() {
      const f = filings.find((x) => String(x.id) === pick.value);
      known.innerHTML = '';
      const shown = f ? [['Court', f.court], ['Case No.', f.case_no], ['Diary No.', f.diary_no], ['CNR No.', f.cnr]].filter(([, v]) => v) : [];
      shown.forEach(([label, value]) => {
        const b = el('div');
        b.append(Object.assign(el('span', 'ct-label'), { textContent: label }), Object.assign(el('b'), { textContent: value }));
        known.append(b);
      });
      known.hidden = !shown.length;
      benchBox.value = filled ?? (f?.bench || '');
      filled = null;
    }
    pick.addEventListener('change', fill);
    fill();

    let when;
    let after;
    const dlg = formDialog(hearing ? 'Edit Hearing' : 'Add Hearing', grid, async () => {
      const f = filings.find((x) => String(x.id) === pick.value);
      const values = {};
      grid.querySelectorAll('[data-field]').forEach((i) => { values[i.dataset.field] = i.value.trim(); });
      values.event_date = when.get();
      if (!values.event_date) throw new Error('Enter the date.');
      if (values.bench === (f?.bench || '')) values.bench = '';       // the usual bench: nothing to note
      if (!hearing) {
        return (await send('/api/calendar/events', {
          ...values, event_type: 'hearing', title: 'Hearing', case_year: c.year, case_month: c.month, case_name: c.case,
        })).event;
      }
      if (after) {
        const to = after.get();
        if (!to && grid.querySelector('#ct-next').closest('.date-in-wrap').querySelector('.date-in-text').value.trim()) {
          throw new Error('The next date is not a real date.');
        }
        if (to && to <= values.event_date) throw new Error('The next date must be after this hearing.');
        if (to) Object.assign(values, { status: 'adjourned', adjourned_to: to });
        else if (values.outcome && values.event_date <= todayIso()) values.status = 'done';
      }
      return (await send(`/api/calendar/events/${hearing.id}`, values, 'PUT')).event;
    });
    grid.querySelectorAll('select').forEach(convertSelectToLLD);
    when = initIndianDateField('ct-date', hearing?.event_date);
    after = initIndianDateField('ct-next');
    grid.querySelector('.date-in-text').focus();
    return dlg.done;
  }

  return { FIELDS, send, load, day, query, pageUrl, filingForm, hearingForm };
}());
