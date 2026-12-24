/* ── Invoices page ─────────────────────────────────────────────────
 *
 * The invoice is typed straight onto the sheet, which is laid out like the
 * printed one.  Past Invoices lists what was made before; editing one puts it
 * back on the same sheet.
 *
 * Loaded after main.js, which supplies el, escapeHtml, convertSelectToLLD,
 * openDocViewer and _csrfToken.
 */
(function () {
  const page = document.getElementById('invoice-page');
  if (!page) return;
  const $id = (id) => document.getElementById(id);
  const sheet = $id('invoice-sheet');
  const items = $id('invoice-items');
  const payment = $id('invoice-payment');
  const saveBtn = $id('invoice-download');
  const at = (sel) => sheet.querySelector(sel);

  const PEOPLE = {
    signatory: ['name', 'designation', 'firm', 'email'],
    client: ['name', 'address', 'phone', 'email'],
  };
  const NOT_PAID = 'Not paid yet';

  let known = { currency: 'Indian Rupee (INR)', modes: [], signatories: [], clients: [], invoices: [] };
  let current = null;          // the saved invoice on the sheet, or null for a new one
  let theCase = {};            // {case_year, case_month, case_name}
  let pay = {};                // payment details as typed; survives changing the mode
  let amountTyped = false;     // until then the amount received follows the total
  let chosenLetterhead = () => null;

  async function getJSON(url) {
    const data = await fetch(url).then((r) => r.json());
    if (data.ok === false) throw new Error(data.msg || 'Could not load.');
    return data;
  }

  // ---- text on the sheet ---------------------------------------------------
  const read = (node) => (node ? node.innerText.replace(/\u00a0/g, ' ').trim() : '');
  const write = (node, text) => { node.textContent = text || ''; };
  function editable(tag, placeholder, text, cls = '') {
    const n = el(tag, `invoice-field ${cls}`);
    n.contentEditable = 'true';
    n.dataset.placeholder = placeholder;
    n.setAttribute('aria-label', placeholder);
    write(n, text);
    return n;
  }
  sheet.addEventListener('paste', (e) => {          // plain text only
    if (!e.target.closest('[contenteditable="true"]')) return;
    e.preventDefault();
    document.execCommand('insertText', false, e.clipboardData.getData('text/plain'));
  });
  sheet.addEventListener('keydown', (e) => {        // Enter leaves a one-line field
    const field = e.target.closest('[contenteditable="true"]');
    if (field && e.key === 'Enter' && !field.classList.contains('description-field')) {
      e.preventDefault();
      field.blur();
    }
  });
  sheet.addEventListener('focusout', (e) => {       // a stray <br> would hide the hint
    const field = e.target.closest?.('[contenteditable="true"]');
    if (field && !read(field)) write(field, '');
  });

  // ---- amounts: whole paise, so sums never drift ----------------------------
  function toPaise(text) {
    const clean = String(text || '').replace(/[,\s]/g, '');
    return /^\d*\.?\d*$/.test(clean) && /\d/.test(clean) ? Math.round(parseFloat(clean) * 100) : 0;
  }
  const currency = () => pay.currency || known.currency;
  function code() {
    const m = /\(([A-Za-z]{3})\)/.exec(currency()) || /^\s*([A-Za-z]{3})\s*$/.exec(currency());
    return m ? m[1].toUpperCase() : currency().trim();
  }
  const money = (paise) => (paise / 100).toLocaleString(code() === 'INR' ? 'en-IN' : 'en-US',
    { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const tidy = (node) => { const n = toPaise(read(node)); if (n) write(node, money(n)); };

  function retotal() {
    let sum = 0;
    items.querySelectorAll('tr').forEach((row, i) => {
      row.querySelector('.sn').textContent = i + 1;
      sum += toPaise(read(row.querySelector('.amount-field')));
    });
    $id('invoice-total').textContent = money(sum);
    at('[data-code]').textContent = code();
    if (!amountTyped) {
      pay.amount = sum ? money(sum) : '';
      const box = payment.querySelector('[data-pay="amount"]');
      if (box) write(box, pay.amount);
    }
  }

  // ---- dates and time, typed as they are printed -----------------------------
  const pad = (n) => String(n).padStart(2, '0');
  const today = () => { const d = new Date(); return `${pad(d.getDate())}-${pad(d.getMonth() + 1)}-${d.getFullYear()}`; };
  function tidyDate(node) {
    const m = /^(\d{1,2})[-/. ](\d{1,2})[-/. ](\d{4})$/.exec(read(node));
    if (m) write(node, `${pad(m[1])}-${pad(m[2])}-${m[3]}`);
  }
  const isoToDmy = (iso) => (iso ? iso.split('-').reverse().join('-') : '');
  function to12h(hhmm) {
    const [h, m] = (hhmm || '').split(':').map(Number);
    return hhmm ? `${h % 12 || 12}:${pad(m)} ${h < 12 ? 'AM' : 'PM'}` : '';
  }
  function to24h(text) {                             // '2:59 pm' or '14:59' -> '14:59'
    const m = /^(\d{1,2})[:.](\d{2})\s*([ap])?\.?m?\.?$/i.exec((text || '').trim());
    if (!m) return text || '';                       // the server says what is wrong
    let h = Number(m[1]);
    if (m[3]) h = (h % 12) + (m[3].toLowerCase() === 'p' ? 12 : 0);
    return `${pad(h)}:${m[2]}`;
  }

  // ---- items ---------------------------------------------------------------
  function addItem(values = {}) {
    const row = el('tr', 'item');
    const cell = (cls, ...nodes) => { const td = el('td', cls); td.append(...nodes); row.append(td); };
    const amount = editable('span', '0.00', values.amount ? money(toPaise(values.amount)) : '', 'amount-field');
    amount.addEventListener('input', retotal);
    amount.addEventListener('blur', () => tidy(amount));
    const remove = el('button', 'invoice-remove');
    remove.type = 'button';
    remove.setAttribute('aria-label', 'Remove item');
    remove.innerHTML = '&times;';
    remove.addEventListener('click', () => {
      row.remove();
      if (!items.children.length) addItem(); else retotal();
    });
    const wrap = el('div', 'amount-wrapper');
    wrap.append(amount, remove);
    cell('sn');
    cell('', editable('div', 'Service or item', values.item, 'item-field description-field'));
    cell('', editable('div', 'Description', values.description, 'text-field description-field'));
    cell('amount-cell', wrap);
    items.append(row);
    retotal();
    return row;
  }

  // ---- payment: rows follow the mode -------------------------------------------
  function drawPayment() {
    payment.innerHTML = '';
    const mode = known.modes.find((m) => m.name === pay.mode);
    const row = (label, ...nodes) => {
      const tr = el('tr');
      const th = el('th');
      th.scope = 'row';
      th.textContent = label;
      const td = el('td');
      td.append(...nodes);
      tr.append(th, td);
      payment.append(tr);
    };
    const typed = (key, hint, onBlur) => {
      const n = editable('span', hint, pay[key]);
      n.dataset.pay = key;
      n.addEventListener('input', () => { pay[key] = read(n); });
      n.addEventListener('blur', () => { onBlur?.(n); pay[key] = read(n); });
      return n;
    };

    const cur = typed('currency', known.currency, () => {
      items.querySelectorAll('.amount-field').forEach(tidy);
      const got = payment.querySelector('[data-pay="amount"]');
      if (got) { tidy(got); pay.amount = read(got); }
    });
    cur.addEventListener('input', retotal);
    cur.addEventListener('blur', retotal);
    row('Currency', cur);
    if (mode) {
      const amount = typed('amount', '0.00', tidy);
      amount.addEventListener('input', () => { amountTyped = read(amount) !== ''; });
      row('Amount Received', amount);
      row('Date and Time', typed('paid_on', 'DD-MM-YYYY', tidyDate), Object.assign(el('span', 'pay-at'), { textContent: ' at ' }),
        typed('paid_time', '2:59 PM', (n) => {
          const t = to24h(read(n));
          if (/^([01]\d|2[0-3]):[0-5]\d$/.test(t)) write(n, to12h(t));
        }));
    }
    const select = el('select');
    select.setAttribute('aria-label', 'Mode of payment');
    [NOT_PAID, ...known.modes.map((m) => m.name)].forEach((name) => {
      const o = el('option');
      o.value = name;
      o.textContent = name;
      select.append(o);
    });
    select.value = mode ? mode.name : NOT_PAID;
    select.addEventListener('change', () => {
      pay.mode = select.value;
      if (!('paid_on' in pay)) pay.paid_on = today();
      drawPayment();
      retotal();
    });
    row('Mode of Payment', select);
    convertSelectToLLD(select);
    (mode?.fields || []).forEach((f) => row(f.label, typed(f.key,
      f.key === 'dated' ? 'DD-MM-YYYY' : f.key === 'card' ? 'Last 4 digits' : f.label,
      f.key === 'dated' ? tidyDate : undefined)));
  }

  // ---- people: the signature follows "From"; names used before are offered --------
  const person = (kind) => Object.fromEntries(PEOPLE[kind].map((k) => [k, read(at(`[data-${kind}="${k}"]`))]));
  function setPerson(kind, values = {}) {
    PEOPLE[kind].forEach((k) => write(at(`[data-${kind}="${k}"]`), values[k]));
    sign();
  }
  function sign() {
    const who = person('signatory');
    at('[data-sign="name"]').textContent = who.name || 'Advocate Name';
    at('[data-sign="under"]').textContent = [who.designation, who.firm].filter(Boolean).join(', ');
  }
  PEOPLE.signatory.forEach((k) => at(`[data-signatory="${k}"]`).addEventListener('input', sign));

  function offerNames(kind, list) {
    const field = at(`[data-${kind}="name"]`);
    const panel = el('div', 'll-dropdown-panel invoice-names');
    document.body.append(panel);
    const close = () => panel.classList.remove('open');
    const show = (all) => {
      const q = all ? '' : read(field).toLowerCase();
      const found = list().filter((p) => p.name.toLowerCase().includes(q) && p.name !== read(field));
      panel.innerHTML = '';
      found.slice(0, 8).forEach((p) => {
        const o = el('div', 'll-option');
        o.textContent = p.name;
        o.addEventListener('mousedown', (e) => { e.preventDefault(); setPerson(kind, p); close(); field.blur(); });
        panel.append(o);
      });
      if (!found.length) { close(); return; }
      const r = field.getBoundingClientRect();
      const width = Math.min(Math.max(r.width, 240), window.innerWidth - 24);
      const left = kind === 'client' ? r.right - width : r.left;
      Object.assign(panel.style, { position: 'fixed', top: `${r.bottom + 4}px`, right: 'auto', zIndex: 1000,
        width: `${width}px`, left: `${Math.max(12, Math.min(left, window.innerWidth - width - 12))}px` });
      panel.classList.add('open');
    };
    field.addEventListener('focus', () => show(true));
    field.addEventListener('input', () => show(false));
    field.addEventListener('blur', close);
    window.addEventListener('scroll', close, { passive: true });
  }
  offerNames('signatory', () => known.signatories);
  offerNames('client', () => known.clients);

  // ---- putting an invoice on the sheet -------------------------------------------
  async function openSheet(invoice) {
    current = invoice || null;
    amountTyped = Boolean(invoice?.payment);
    const p = invoice?.payment;
    pay = { currency: invoice?.currency || known.currency };
    if (p) {
      Object.assign(pay, p, { paid_on: isoToDmy(p.paid_on), paid_time: to12h(p.paid_time) });
      if (p.dated) pay.dated = isoToDmy(p.dated);
      pay.amount = money(toPaise(p.amount));
    }
    theCase = invoice
      ? { case_year: invoice.case_year, case_month: invoice.case_month, case_name: invoice.case_name }
      : { case_year: page.dataset.caseYear, case_month: page.dataset.caseMonth, case_name: page.dataset.caseName };
    drawPayment();
    items.innerHTML = '';
    (invoice?.items?.length ? invoice.items : [{}]).forEach(addItem);
    write(at('[data-f="date"]'), invoice?.invoice_date || today());
    write(at('[data-f="notes"]'), invoice?.notes);
    setPerson('client', invoice?.client);
    // The list is newest invoice first, so this is whoever signed last.
    setPerson('signatory', invoice?.signatory || known.invoices.find((i) => !i.older)?.signatory);
    chosenLetterhead = letterheads($id('letterhead-thumbs'), invoice?.letterhead_id ?? null);
    const number = at('[data-f="number"]');
    write(number, invoice?.number);
    show('sheet');
    if (!invoice) {
      const next = await getJSON('/api/invoices/next-number').catch(() => null);
      if (next && !current && !read(number)) write(number, next.invoice_number);
    }
  }

  function show(what) {
    const list = what === 'list';
    sheet.hidden = list;
    $id('letterhead-picker').hidden = list;
    saveBtn.hidden = list;
    $id('invoice-list').hidden = !list;
    $id('invoice-past').hidden = list;
    $id('invoice-new').hidden = !(list || current);
    $id('invoice-heading').textContent = list ? 'Past Invoices' : current ? `Invoice ${current.number}` : 'New Invoice';
    at('[data-f="number"]').contentEditable = String(!current);    // a saved number is final
    const banner = $id('invoice-case');
    banner.hidden = list || !theCase.case_name;
    banner.textContent = theCase.case_name ? `For ${theCase.case_name} (${theCase.case_year} / ${theCase.case_month})` : '';
  }

  // ---- saving ----------------------------------------------------------------------
  saveBtn.addEventListener('click', async () => {
    const paid = known.modes.some((m) => m.name === pay.mode);
    const payload = {
      ...theCase,
      invoice_number: read(at('[data-f="number"]')),
      invoice_date: read(at('[data-f="date"]')) || today(),
      currency: currency(),
      signatory: person('signatory'),
      client: person('client'),
      items: Array.from(items.children, (row) => ({
        item: read(row.querySelector('.item-field')),
        description: read(row.querySelector('.text-field')),
        amount: read(row.querySelector('.amount-field')),
      })),
      payment: paid ? { ...pay, paid_time: to24h(pay.paid_time) } : null,
      notes: read(at('[data-f="notes"]')),
      letterhead_id: chosenLetterhead(),
    };
    saveBtn.disabled = true;
    try {
      const r = await fetch(current ? `/api/invoices/${current.id}` : '/invoice/save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': _csrfToken() },
        body: JSON.stringify(payload),
      });
      if (!r.ok) {
        const data = await r.json().catch(() => ({}));
        alert(data.msg || 'The invoice could not be saved.');
        return;
      }
      const id = current ? current.id : Number(r.headers.get('X-Invoice-Id'));
      const a = el('a');
      a.href = `/api/invoices/${id}/pdf?download=1`;
      a.download = '';
      document.body.append(a);
      a.click();
      a.remove();
      // It stays on the sheet: further changes update this same invoice.
      known = await getJSON('/api/invoices');
      current = known.invoices.find((i) => i.id === id) || { id, number: payload.invoice_number };
      write(at('[data-f="number"]'), current.number);
      show('sheet');
    } catch (err) {
      alert(`The invoice could not be saved: ${err.message || err}`);
    } finally {
      saveBtn.disabled = false;
    }
  });

  // ---- letterhead pictures ---------------------------------------------------
  function letterheads(box, start) {
    let chosen = start;
    box.innerHTML = '';
    const add = (id, label, thumb) => {
      const tile = el('div', `letterhead-thumb${id === chosen ? ' selected' : ''}`);
      tile.tabIndex = 0;
      tile.setAttribute('role', 'button');
      if (thumb) {
        const frame = el('div', 'letterhead-thumb-preview');
        const img = el('img');
        img.alt = '';
        img.loading = 'lazy';
        img.src = thumb;
        img.addEventListener('error', () => {
          frame.innerHTML = '<span class="letterhead-thumb-fallback"><i class="fa-solid fa-file-lines"></i></span>';
        });
        frame.append(img);
        tile.append(frame);
      }
      const text = el('span', 'letterhead-thumb-label');
      text.textContent = label;
      tile.append(text);
      const pick = () => {
        chosen = id;
        box.querySelectorAll('.letterhead-thumb').forEach((t) => t.classList.toggle('selected', t === tile));
      };
      tile.addEventListener('click', pick);
      tile.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } });
      box.append(tile);
    };
    add(null, 'None');
    getJSON('/api/letterheads').then((data) => {
      (data.letterheads || []).forEach((lh) => add(lh.id, lh.label, lh.thumbnail_url || lh.image_url));
    }).catch(() => {});
    return () => chosen;
  }

  // ---- Past Invoices ------------------------------------------------------------------
  async function pastInvoices() {
    const box = $id('invoice-list');
    box.innerHTML = `
      <div class="form-card">
        <div class="form-grid"><input type="text" id="inv-search" class="full-span" placeholder="Search by client, case or invoice number…" aria-label="Search invoices" /></div>
        <div class="results inv-list"></div>
      </div>`;
    show('list');
    const list = box.querySelector('.inv-list');
    const say = (text) => { list.innerHTML = `<div class="result-item">${escapeHtml(text)}</div>`; };
    try {
      known = await getJSON('/api/invoices');
    } catch (err) {
      say(err.message);
      return;
    }
    const draw = () => {
      const q = box.querySelector('#inv-search').value.trim().toLowerCase();
      const found = known.invoices.filter((r) => [r.number, r.client.name, r.case_name, r.signatory.name]
        .some((v) => (v || '').toLowerCase().includes(q)));
      list.innerHTML = '';
      if (!found.length) say(known.invoices.length ? 'No invoice matches.' : 'No invoices yet.');
      found.forEach((r) => list.append(invoiceRow(r)));
    };
    box.querySelector('#inv-search').addEventListener('input', draw);
    draw();
  }

  function invoiceRow(r) {
    const row = el('div', 'result-item case-result');
    const info = el('div');
    info.style.cssText = 'flex:1;min-width:0;';
    const name = el('div', 'name');
    name.textContent = r.client.name || 'No client name';
    const meta = el('div', 'case-meta');
    meta.textContent = [r.number, r.invoice_date, r.case_name,
      r.payment ? `Paid by ${r.payment.mode}` : r.older ? '' : 'No payment recorded'].filter(Boolean).join(' · ');
    info.append(name, meta);
    const total = el('span', 'badge');
    total.textContent = r.total_text;
    const icons = el('div', 'icon-row');
    const icon = (tag, title, fa) => {
      const b = el(tag, 'icon-btn');
      if (tag === 'button') b.type = 'button';
      b.title = title;
      b.innerHTML = `<i class="fa-solid ${fa}" aria-hidden="true"></i><span class="sr-only">${title}</span>`;
      icons.append(b);
      return b;
    };
    const src = `/api/invoices/${r.id}/pdf`;
    const view = icon('button', 'Preview', 'fa-eye');
    view.addEventListener('click', () => openDocViewer({
      src, name: r.file || `Invoice ${r.number}.pdf`, downloadHref: `${src}?download=1`, opener: view }));
    icon('a', 'Download', 'fa-download').href = `${src}?download=1`;
    icon('button', 'Edit', 'fa-pen').addEventListener('click', () => openSheet(r));
    row.append(info, total, icons);
    return row;
  }

  // ---- start -----------------------------------------------------------------------------
  $id('add-invoice-item').addEventListener('click', () => addItem().querySelector('.item-field').focus());
  $id('invoice-past').addEventListener('click', pastInvoices);
  $id('invoice-new').addEventListener('click', () => openSheet());
  at('[data-f="date"]').addEventListener('blur', (e) => tidyDate(e.target));
  getJSON('/api/invoices').then((data) => { known = data; }).catch((err) => alert(err.message)).then(() => openSheet());
})();
