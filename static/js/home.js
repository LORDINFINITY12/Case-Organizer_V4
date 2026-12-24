/* The home page: what is coming up, below the four boxes, and a case opened in
 * place among the search results.  Nothing here moves what was there before.
 */
(function () {
  'use strict';

  const { day } = Court;
  const make = (tag, cls, text) => Object.assign(el(tag, cls), text === undefined ? {} : { textContent: text });
  const icon = (name) => `<i class="fa-solid ${name}" aria-hidden="true"></i>`;
  const caseOf = (h) => ({ year: h.case_year, month: h.case_month, case: h.case_name });
  const SHOWN = 5;

  // ---- Next Hearings ----------------------------------------------------------
  const host = document.getElementById('next-hearings');
  async function next(limit = SHOWN) {
    if (!host) return;
    let data;
    try { data = await Court.load(`/api/hearings/next?limit=${limit}`); } catch (_) { return; }
    host.hidden = !data.hearings.length;
    if (host.hidden) return;
    const head = make('div', 'ct-card-head');
    const cal = make('a', 'btn-ghost');
    cal.href = '/calendar';
    cal.innerHTML = `${icon('fa-calendar-days')}<span>Calendar</span>`;
    head.append(make('h2', '', 'Next Hearings'), cal);

    const heads = ['Date', 'Case', 'Case No.', 'Court', 'Item'];
    const t = make('table', 'ct-table');
    const top = t.createTHead().insertRow();
    heads.forEach((h) => { const th = make('th', '', h); th.scope = 'col'; top.append(th); });
    const tb = t.createTBody();
    data.hearings.forEach((h) => {
      const tr = tb.insertRow();
      const link = make('a', 'ct-caselink', h.case_name);
      link.href = Court.pageUrl(caseOf(h));
      const court = [h.court?.court, h.court_room && `Room ${h.court_room}`].filter(Boolean).join(', ');
      const today = h.event_date === todayIso();
      [make('b', today ? 'ct-soon' : '', today ? 'Today' : day(h.event_date)), link,
        h.court?.case_no || (h.court?.diary_no && `Diary ${h.court.diary_no}`), court, h.item_no].forEach((v, i) => {
        const td = tr.insertCell();
        td.dataset.label = heads[i];
        if (v instanceof Node) td.append(v); else td.textContent = v || '—';
        if (!v) td.classList.add('is-empty');
      });
      tr.classList.add('is-link');
      tr.addEventListener('click', (e) => { if (!e.target.closest('a')) link.click(); });
    });
    host.replaceChildren(head, t);
    if (data.total > data.hearings.length) {
      const more = make('button', 'btn-ghost ct-more', `Show ${data.total - data.hearings.length} More`);
      more.type = 'button';
      more.addEventListener('click', () => next(50));
      host.append(more);
    }
  }
  next();

  // ---- a case opened in the search results --------------------------------------
  /** Called by main.js for every case it lists. */
  window.CaseQuickView = (row, actions, rec) => {
    const b = make('button', 'icon-btn ct-peek');
    b.type = 'button';
    b.title = 'Show case details';
    b.setAttribute('aria-label', 'Show case details');
    b.setAttribute('aria-expanded', 'false');
    b.innerHTML = icon('fa-chevron-down');
    actions.append(b);              // drawn first, but last here: a long press uses the first button
    const c = () => ({ year: rec.year, month: rec.month, case: rec.case });
    let view = null;

    async function draw() {
      const data = await Court.load(`/api/case?${Court.query(c())}`);
      const h = data.next_hearing;
      const f = h?.court || data.filings[0];
      const grid = make('div', 'ct-quick-grid');
      [['Filing', f?.label], ['Court', f?.court || data.court], ['Case No.', f?.case_no], ['Diary No.', f?.diary_no],
        ['Next Hearing', h && day(h.event_date)], ['Item No.', h?.item_no], ['Court Room', h?.court_room], ['Bench', f?.bench]].forEach(([k, v]) => {
        const box = make('div', v ? '' : 'is-empty');
        box.append(make('span', 'ct-label', k), make('b', '', v || '—'));
        grid.append(box);
      });
      const acts = make('div', 'ct-actions');
      const open = make('a', 'btn-primary');
      open.href = Court.pageUrl(c());
      open.innerHTML = `${icon('fa-up-right-from-square')}<span>Open Case</span>`;
      const act = (label, i, fn) => {
        const x = make('button', 'btn-ghost');
        x.type = 'button';
        x.innerHTML = `${icon(i)}<span>${label}</span>`;
        x.addEventListener('click', fn);
        return x;
      };
      acts.append(open,
        act('Add Files', 'fa-plus', () => openCaseInManage(rec.year, rec.month, rec.case)),
        act('Add Hearing', 'fa-calendar-plus', async () => {
          if (await Court.hearingForm(c(), data.filings)) { draw(); next(); }
        }));
      view.replaceChildren(grid, acts);
    }

    b.addEventListener('click', async (e) => {
      e.stopPropagation();
      if (view) {
        view.remove();
        view = null;
      } else {
        view = make('div', 'ct-quick');
        view.addEventListener('click', (ev) => ev.stopPropagation());
        view.addEventListener('contextmenu', (ev) => ev.stopPropagation());
        row.append(view);
        draw().catch((err) => view?.replaceChildren(make('p', 'ct-empty', err.message)));
      }
      const on = Boolean(view);
      b.setAttribute('aria-expanded', String(on));
      b.title = on ? 'Hide case details' : 'Show case details';
      b.setAttribute('aria-label', b.title);
      b.innerHTML = icon(on ? 'fa-chevron-up' : 'fa-chevron-down');
    });
  };
}());
