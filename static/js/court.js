/* What is noted about a case in court, shared by the case page and the home
 * page: talking to the server, writing dates, and the windows to type in.
 * The rules are in services/court.py.  Needs main.js.
 */
window.Court = (function () {
  'use strict';

  const COURT = [['court', 'Court'], ['case_no', 'Case No.'], ['diary_no', 'Diary No.'], ['cnr', 'CNR No.']];
  const STAGES = [['notice', 'Notice Issued'], ['pf', 'PF Filed'], ['served', 'Served'], ['appeared', 'Appeared'],
    ['reply', 'Reply Filed'], ['rejoinder', 'Rejoinder']];
  const PURPOSES = ['Appearance', 'Arguments', 'Evidence', 'Final Hearing', 'Judgment', 'Mention', 'Directions'];

  const make = (tag, cls, text) => Object.assign(el(tag, cls), text === undefined ? {} : { textContent: text });
  const icon = (name) => `<i class="fa-solid ${name}" aria-hidden="true"></i>`;
  const isIso = (text) => /^\d{4}-\d\d-\d\d$/.test(text || '');
  const query = (c) => new URLSearchParams({ year: c.year, month: c.month, case: c.case });
  const pageUrl = (c) => `/case?${query(c)}`;

  async function answer(asked, fallback) {
    let r;
    try { r = await asked; } catch (_) { throw new Error('The server could not be reached.'); }
    const data = await r.json().catch(() => ({}));
    if (!r.ok || !data.ok) throw Object.assign(new Error(data.msg || fallback), { status: r.status });
    return data;
  }
  const load = (url) => answer(fetch(url), 'This could not be loaded.');
  function send(url, body, method = 'POST') {
    const file = body instanceof FormData;
    return answer(fetch(url, {
      method,
      headers: { ...(file ? {} : { 'Content-Type': 'application/json' }), 'X-CSRF-Token': _csrfToken() },
      body: file ? body : JSON.stringify(body || {}),
    }), 'That did not work. Try again.');
  }

  /** "Mon, 28 Dec 2026"; *how* leaves out the weekday, or the year when it is this year. */
  function day(iso, { weekday = true, short = false } = {}) {
    const [y, m, d] = iso.split('-').map(Number);
    return new Date(y, m - 1, d).toLocaleDateString('en-GB', {
      weekday: weekday ? 'short' : undefined,
      day: 'numeric',
      month: 'short',
      year: short && y === new Date().getFullYear() ? undefined : 'numeric',
    });
  }
  /** "Mon, 28 Dec 2026, Item 14, Court 3" */
  const listed = (h) => [day(h.event_date), h.item_no && `Item ${h.item_no}`, h.court_room && `Court ${h.court_room}`].filter(Boolean).join(', ');

  function button(label, name, onClick, cls = 'btn-ghost') {
    const b = make('button', cls);
    b.type = 'button';
    b.innerHTML = icon(name);
    b.append(make('span', '', label));
    b.addEventListener('click', () => onClick(b));
    return b;
  }

  // ---- the bench ---------------------------------------------------------------
  const benchList = (names) => {
    const ol = make('ol', 'ct-judges');
    names.forEach((n, i) => {
      const li = make('li', '', n);
      if (!i && names.length > 1) li.append(make('small', '', ' (presiding)'));
      ol.append(li);
    });
    return ol;
  };
  const tip = make('div', 'ct-tip');
  tip.setAttribute('role', 'tooltip');
  tip.id = 'ct-tip';
  tip.hidden = true;
  document.body.append(tip);
  /** The whole bench on one line; the names come up when the mouse is on it. */
  /** The judges on one line, with all of them on hover; *short* names the
   *  presiding judge and counts the rest. */
  function benchLine(names, short = false) {
    const rest = names.length - 1;
    const line = make('b', `ct-line${names.length ? '' : ' is-empty'}`, names.join(', ') || '—');
    if (short && rest > 0) {            // a long name is shortened, never the count
      line.classList.add('is-short');
      line.replaceChildren(make('span', '', names[0]), make('span', '', `and ${rest} ${rest > 1 ? 'others' : 'other'}`));
    }
    if (!names.length) return line;
    line.tabIndex = 0;
    line.setAttribute('aria-describedby', 'ct-tip');
    const show = () => {
      tip.replaceChildren(benchList(names));
      tip.hidden = false;
      const r = line.getBoundingClientRect();
      tip.style.left = `${Math.max(12, Math.min(r.left, window.innerWidth - tip.offsetWidth - 12))}px`;
      tip.style.top = `${r.bottom + 8}px`;
    };
    const hide = () => { tip.hidden = true; };
    ['mouseenter', 'focus', 'click'].forEach((e) => line.addEventListener(e, show));
    ['mouseleave', 'blur'].forEach((e) => line.addEventListener(e, hide));
    return line;
  }
  window.addEventListener('scroll', () => { tip.hidden = true; }, { passive: true });

  // ---- boxes -------------------------------------------------------------------
  /** A labelled box.  *control* is an element, or the attributes of an input. */
  function field(name, label, control = {}, wide = false) {
    const box = make('div', `ct-field${wide ? ' full-span' : ''}`);
    let node = control;
    if (!(control instanceof Element)) {
      const { rows, ...attrs } = control;
      node = Object.assign(el(rows ? 'textarea' : 'input'), rows ? { rows } : { type: 'text', autocomplete: 'off' }, attrs);
      node.dataset.field = name;
    }
    (node.matches('input,select,textarea') ? node : node.querySelector('input'))?.setAttribute('aria-label', label);
    box.append(make('span', 'ct-label', label), node);
    return box;
  }

  function select(name, options, value) {
    const s = el('select');
    s.dataset.field = name;
    if (value && !options.includes(value)) options = [...options, value];
    s.append(Object.assign(el('option'), { value: '', textContent: 'Choose' }));
    options.forEach((v) => s.append(Object.assign(el('option'), { value: v, textContent: v })));
    s.value = value || '';
    return s;
  }

  let dates = 0;
  /** A box for a date.  get() gives the ISO date, or throws when it is not one. */
  function dateBox(iso) {
    const holder = el('div');
    const id = `ct-date-${++dates}`;
    holder.append(Object.assign(el('input'), { type: 'date', id }));
    let api = null;
    return {
      node: holder,
      ready() { api = initIndianDateField(id, isIso(iso) ? iso : ''); },
      get() {
        const typed = holder.querySelector('.date-in-text').value.trim();
        if (typed && !api.get()) throw new Error(`“${typed}” is not a real date.`);
        return api.get();
      },
    };
  }

  function courtBox(value) {
    const dd = buildSearchableDropdown('ct-court-text', 'ct-court', 'Choose or type a court', { includeSupremeCourt: true, allowFreeText: true });
    dd.setVal(value || '');
    return dd;
  }

  const typed = (grid) => Object.fromEntries([...grid.querySelectorAll('[data-field]')]
    .map((i) => [i.dataset.field, i.type === 'checkbox' ? i.checked : i.value.trim()]));

  /**
   * A window to type in.  *save* throws to say what is wrong.  Resolves with
   * what it returned, or null; *remove* adds a Delete button.
   */
  function formDialog(title, grid, save, { remove = null, ready = [] } = {}) {
    const wrong = make('p', 'ct-wrong');
    wrong.setAttribute('role', 'alert');
    wrong.hidden = true;
    const run = (work) => async (b) => {
      b.disabled = true;
      wrong.hidden = true;
      try {
        dlg.close(await work() || true);
      } catch (err) {
        wrong.textContent = err.message;
        wrong.hidden = false;
        b.disabled = false;
      }
    };
    const dlg = openDialog({
      title,
      wide: true,
      body: [grid, wrong],
      actions: [
        ...(remove ? [{ label: 'Delete', cls: 'btn-ghost ct-delete', onClick: run(remove) }] : []),
        { label: 'Cancel', value: null },
        { label: 'Save', cls: 'btn-primary', onClick: run(save) },
      ],
    });
    grid.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' || e.defaultPrevented || !e.target.matches('input')) return;
      e.preventDefault();
      dlg.buttons.at(-1).click();
    });
    grid.querySelectorAll('select').forEach(convertSelectToLLD);
    ready.forEach((d) => d.ready());
    grid.querySelector('input:not([type="hidden"], .search-dropdown-input), textarea')?.focus();     // a list would open over the rest
    return dlg.done;
  }
  const newGrid = () => make('div', 'form-grid ct-grid');
  const keep = (c, kind, values) => send(`/api/case/${kind}`, { ...values, year: c.year, month: c.month, case: c.case });

  // ---- court details, parties, applications, earlier cases -----------------------
  function courtForm(c, now) {
    const grid = newGrid();
    const court = courtBox(now.court);
    const hints = { case_no: 'SLP (Crl.) 678/2026', diary_no: '12345/2026', cnr: '16 letters and digits' };
    COURT.forEach(([name, label]) => grid.append(name === 'court' ? field(name, label, court.wrapper)
      : field(name, label, { value: now[name] || '', placeholder: hints[name] })));
    grid.append(field('bench', 'Bench, one judge on each line, the presiding judge first', { rows: 4, value: now.bench || '' }, true));
    return formDialog('Court Details', grid, () => keep(c, 'court', { ...typed(grid), court: court.input.value.trim() }));
  }

  function partyForm(c, party, remove) {
    const grid = newGrid();
    grid.append(field('name', 'Respondent', { value: party?.name || '', placeholder: 'State of Delhi' }),
      field('note', 'Who They Are', { value: party?.note || '', placeholder: 'Complainant' }));
    return formDialog(party ? 'Edit Respondent' : 'Add Respondent', grid,
      () => keep(c, 'parties', { id: party?.id, ...typed(grid) }), { remove });
  }

  /** How far a party has come at one step: a date, or a few words. */
  function stageForm(c, party, stage, label) {
    const grid = newGrid();
    const now = party[stage];
    const on = dateBox(now || (stage === 'appeared' ? '' : todayIso()));
    const hint = { appeared: 'Name of the advocate', served: 'Unserved', notice: 'Dasti' }[stage] || 'Not filed';
    grid.append(field('', 'Date', on.node), field('words', 'Or in Words', { value: isIso(now) ? '' : now, placeholder: hint }));
    return formDialog(`${label}, ${party.name}`, grid, () => keep(c, 'parties', { id: party.id, [stage]: typed(grid).words || on.get() }), {
      ready: [on], remove: now ? () => keep(c, 'parties', { id: party.id, [stage]: '' }) : null,
    });
  }

  function applicationForm(c, app, remove, first) {
    const grid = newGrid();
    const on = dateBox(app?.filed_on);
    const main = Object.assign(el('input'), { type: 'checkbox', checked: app ? Boolean(app.main) : first });
    main.dataset.field = 'main';
    const tick = make('label', 'ct-tick full-span');
    tick.append(main, 'This is the main case or application');
    grid.append(
      field('title', 'Application', { value: app?.title || '', placeholder: 'Condonation of Delay' }),
      field('number', 'No.', { value: app?.number || '', placeholder: 'I.A. 88972/2026' }),
      field('status', 'Status', { value: app?.status || '', placeholder: 'Pending' }),
      field('filed_by', 'Filed By', { value: app?.filed_by || '', placeholder: 'Us' }),
      field('', 'Filed On', on.node), tick,
    );
    return formDialog(app ? 'Edit Application' : 'Add Application', grid,
      () => keep(c, 'applications', { id: app?.id, ...typed(grid), filed_on: on.get() }), { ready: [on], remove });
  }

  /** A box that finds one of our cases.  get() is the case, null when it is empty. */
  function caseBox(chosen = null, { not = null, hint = 'Search your cases', onPick = null } = {}) {
    const box = Object.assign(el('input'), { type: 'text', autocomplete: 'off', placeholder: hint, value: chosen?.case || '' });
    const list = make('div', 'search-dropdown-panel');
    const node = make('div', 'search-dropdown');
    node.append(box, list);
    let asked = 0;
    const same = (a, b) => a.case === b.case && a.year === b.year && a.month === b.month;
    function pick(found) {
      chosen = found;
      box.value = found.case;
      list.classList.remove('open');
      onPick?.(found);
    }
    box.addEventListener('input', async () => {
      const mine = ++asked;
      chosen = null;
      const typedIn = box.value.trim();
      const found = typedIn.length > 1 ? (await load(`/api/cases/search?q=${encodeURIComponent(typedIn)}`)).cases : [];
      if (mine !== asked) return;
      list.replaceChildren(...found.filter((f) => !not || !same(f, not)).slice(0, 8).map((f) => {
        const o = make('div', 'sd-option', `${f.case}, ${f.month} ${f.year}`);
        o.addEventListener('mousedown', (e) => { e.preventDefault(); pick(f); });
        return o;
      }));
      list.classList.toggle('open', Boolean(list.children.length));
    });
    box.addEventListener('blur', () => setTimeout(() => list.classList.remove('open'), 150));
    return {
      node,
      get() {
        if (box.value.trim() && !chosen) throw new Error('Choose the case from the list, or leave that box empty.');
        return chosen;
      },
    };
  }

  function linkForm(c, link, remove) {
    const grid = newGrid();
    const court = courtBox(link?.court);
    const no = field('case_no', 'Case No.', { value: link?.case_no || '', placeholder: 'Bail Appln. 90/2026' });
    const on = dateBox(link?.decided_on);
    let own = link?.link_name ? { court: link.court, case_no: link.case_no } : null;        // what our case itself says
    const ours = caseBox(link?.link_name ? { year: link.link_year, month: link.link_month, case: link.link_name } : null, {
      not: c,
      hint: 'Search your cases, or leave empty',
      onPick: async (found) => {
        own = (await load(`/api/case?${query(found)}`)).court;
        court.setVal(own.court);
        no.querySelector('input').value = own.case_no;
      },
    });
    grid.append(field('', 'Our Case', ours.node, true), field('court', 'Court', court.wrapper), no,
      field('result', 'Result', { value: link?.result || '', placeholder: 'Dismissed' }), field('', 'Decided On', on.node));
    return formDialog(link ? 'Edit Earlier Case' : 'Link Earlier Case', grid, () => {
      const picked = ours.get();
      const values = { ...typed(grid), court: court.input.value.trim(), decided_on: on.get() };
      if (picked) ['court', 'case_no'].forEach((k) => { if (values[k] === own?.[k]) values[k] = ''; });     // follows that case
      return keep(c, 'links', { id: link?.id, ...values, link_year: picked?.year || '', link_month: picked?.month || '', link_name: picked?.case || '' });
    }, { ready: [on], remove });
  }

  // ---- hearings ------------------------------------------------------------------
  /** Add a hearing to *c*, or change *hearing*.  *court* is the case's court details. */
  /** When, where and before whom: the boxes for one hearing. */
  function hearingBoxes(court, h) {
    const on = dateBox(h?.event_date);
    const usual = court.bench || '';
    return {
      on,
      nodes: [
        field('', 'Date', on.node),
        field('purpose', 'For', select('purpose', PURPOSES, h?.purpose)),
        field('item_no', 'Item No.', { value: h?.item_no || '' }),
        field('court_room', 'Court Room', { value: h?.court_room || '' }),
        field('bench', 'Bench, one judge on each line, the presiding judge first', { rows: 3, value: h?.bench || usual }, true),
      ],
      values(grid) {
        const { purpose, item_no, court_room, bench } = typed(grid);
        const event_date = on.get();
        if (!event_date) throw new Error('Enter the date.');
        return { event_date, purpose, item_no, court_room, bench: bench === usual ? '' : bench };   // the usual bench: nothing to note
      },
    };
  }
  const saveHearing = (id, values) => send(`/api/calendar/events/${id}`, values, 'PUT');

  /** Add a hearing, or correct one that is still to come.  Adding starts from
   *  the next date that is already in the calendar, if there is one: kept, that
   *  hearing is filled in; changed, another is added. */
  function hearingForm(c, S, hearing = null) {
    const next = hearing ? null : S.hearings.filter((h) => h.status === 'pending' && h.event_date > S.today).at(-1);
    const boxes = hearingBoxes(S.court, hearing || next);
    const grid = newGrid();
    grid.append(...boxes.nodes);
    if (next) {
      const told = make('small', 'ct-label', 'This next date is already in the calendar. Change it to add another hearing.');
      boxes.nodes[0].append(told);
      const moved = () => {              // another day: its own item and court room
        let on = null;
        try { on = boxes.on.get(); } catch { /* still being typed */ }
        if (!on || on === next.event_date) return;
        told.remove();
        ['item_no', 'court_room'].forEach((k) => {
          const i = grid.querySelector(`[data-field="${k}"]`);
          if (i.value === (next[k] || '')) i.value = '';
        });
      };
      ['input', 'change'].forEach((e) => boxes.nodes[0].addEventListener(e, moved));
    }
    return formDialog(hearing ? 'Edit Hearing' : 'Add Hearing', grid, () => {
      const values = boxes.values(grid);
      const same = hearing || (next?.event_date === values.event_date && next);
      return same ? saveHearing(same.id, values) : send('/api/calendar/events', {
        ...values, event_type: 'hearing', title: 'Hearing', case_year: c.year, case_month: c.month, case_name: c.case,
      });
    }, { ready: [boxes.on] });
  }

  /** What happened at a hearing; with *all*, everything about it in one place. */
  function afterForm(hearing, S, all = false) {
    const grid = newGrid();
    const boxes = all ? hearingBoxes(S.court, hearing) : null;
    if (boxes) grid.append(...boxes.nodes);
    const follow = S.hearings.find((h) => h.id === hearing.related_event_id)
      || S.hearings.filter((h) => h.event_date > hearing.event_date && h.status !== 'cancelled').at(-1);
    const next = dateBox(follow?.event_date);
    const order = field('order_text', 'What the Court Said', { rows: 6, value: hearing.order_text || '', placeholder: 'Paste the order, or attach the PDF and it is read for you' }, true);
    const words = order.querySelector('textarea');

    const file = Object.assign(el('input'), { type: 'file', accept: '.pdf', hidden: true });
    const told = make('small', 'ct-label');
    const attach = button(hearing.order_rel ? 'Replace Order PDF' : 'Attach Order PDF', 'fa-file-arrow-up', () => file.click());
    file.addEventListener('change', async () => {
      if (!file.files[0]) return;
      const data = new FormData();
      data.append('file', file.files[0]);
      file.value = '';
      attach.disabled = true;
      told.textContent = 'Reading the order…';
      try {
        const got = await send(`/api/case/hearing/${hearing.id}/order`, data);
        if (got.text && !words.value.trim()) words.value = got.text;
        told.textContent = `Kept in Judgments & Orders.${got.text ? '' : ' It is a scan, so type or paste what matters.'}`;
      } catch (err) { told.textContent = err.message; }
      attach.disabled = false;
    });
    const under = make('div', 'ct-attach');
    under.append(attach, told, file);
    order.append(under);

    const todo = make('div', 'ct-todo full-span');
    const heads = make('div', 'ct-todo-row');
    heads.append(...['What Has To Be Done', 'By Whom', 'By When'].map((t) => make('span', 'ct-label', t)));
    todo.append(heads);
    const rows = [];
    function addRow(old = null) {
      const row = make('div', 'ct-todo-row');
      const [what, who] = [['What has to be done', 'File process fee'], ['By whom', 'Us']].map(([label, hint]) => {
        const i = Object.assign(el('input'), { type: 'text', autocomplete: 'off', placeholder: rows.length ? '' : hint, value: (old && old[label === 'By whom' ? 'who' : 'what']) || '' });
        i.setAttribute('aria-label', label);
        return i;
      });
      const due = dateBox(old?.due);
      const entry = { id: old?.id, what, who, due };
      row.append(what, who, due.node);
      if (!old) {                        // one that is saved is deleted from the hearing itself, with Undo
        const drop = make('button', 'icon-btn', '✕');
        drop.type = 'button';
        drop.setAttribute('aria-label', 'Remove');
        drop.addEventListener('click', () => { rows.splice(rows.indexOf(entry), 1); row.remove(); });
        row.append(drop);
      }
      more.before(row);
      rows.push(entry);
      if (due.node.isConnected) { due.ready(); what.focus(); }
    }
    const more = button('Add', 'fa-plus', () => addRow());
    todo.append(more);
    S.steps.filter((s) => s.hearing === hearing.id).forEach(addRow);
    if (!rows.length) addRow();

    grid.append(field('outcome', 'What Happened', { value: hearing.outcome || '', placeholder: 'Notice issued' }, true), order, todo,
      field('', 'Next Date', next.node), field('next_purpose', 'For', select('next_purpose', PURPOSES, follow?.purpose)));
    const title = `${all ? 'Edit Hearing' : 'After the Hearing'}, ${day(hearing.event_date, { weekday: false })}`;
    return formDialog(title, grid, async () => {
      if (boxes) await saveHearing(hearing.id, boxes.values(grid));
      const { outcome, order_text, next_purpose } = typed(grid);
      return send(`/api/case/hearing/${hearing.id}/after`, {
        outcome,
        order_text,
        next_purpose,
        next_date: next.get(),
        steps: rows.map((r) => ({ id: r.id, what: r.what.value, who: r.who.value, due: r.due.get() })),
      });
    }, { ready: [...(boxes ? [boxes.on] : []), next, ...rows.map((r) => r.due)] });
  }

  return { COURT, STAGES, make, icon, isIso, button, benchList, benchLine, send, load, day, listed, query, pageUrl,
    field, dateBox, caseBox, formDialog, newGrid,
    courtForm, partyForm, stageForm, applicationForm, linkForm, hearingForm, afterForm };
}());
