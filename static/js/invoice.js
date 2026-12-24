/* ── Invoices page ─────────────────────────────────────────────────
 *
 * Two cards, as on Interns: New Invoice and Manage Invoices, each rendering
 * into #form-host.  Editing an invoice uses the same form as a new one.
 *
 * Loaded after main.js, which supplies el, escapeHtml, setActive,
 * convertAllSelectsToLLD, initIndianDateField, todayIso, openDocViewer and
 * _csrfToken.
 */
(function () {
  const host = document.getElementById('form-host');
  const newCard = document.getElementById('card-invoice-new');
  const manageCard = document.getElementById('card-invoice-manage');
  if (!host || !newCard || !manageCard) return;

  const PERSON = {
    signatory: [['name', 'Name'], ['designation', 'Designation'], ['firm', 'Firm'], ['email', 'Email']],
    client: [['name', 'Client Name'], ['address', 'Address'], ['phone', 'Phone'], ['email', 'Email']],
  };

  async function getJSON(url) {
    const data = await fetch(url).then((r) => r.json());
    if (data.ok === false) throw new Error(data.msg || 'Could not load.');
    return data;
  }

  // ---- amounts: whole paise, so sums never drift --------------------------
  function toPaise(text) {
    const clean = String(text || '').replace(/[,\s]/g, '');
    return /^\d*\.?\d*$/.test(clean) && /\d/.test(clean) ? Math.round(parseFloat(clean) * 100) : 0;
  }
  function currencyCode(text) {
    const m = /\(([A-Za-z]{3})\)/.exec(text) || /^\s*([A-Za-z]{3})\s*$/.exec(text);
    return m ? m[1].toUpperCase() : text.trim();
  }
  function money(paise, code) {
    return (paise / 100).toLocaleString(code === 'INR' ? 'en-IN' : 'en-US',
      { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function field(label, inner, cls = '') {
    return `<label class="ln-field ${cls}"><span>${escapeHtml(label)}</span>${inner}</label>`;
  }
  const dmyToIso = (text) => {
    const m = /^(\d{2})-(\d{2})-(\d{4})$/.exec(text || '');
    return m ? `${m[3]}-${m[2]}-${m[1]}` : '';
  };

  // ---- the form: new, or an existing invoice ------------------------------
  async function invoiceForm(existing) {
    host.innerHTML = '';
    let known;
    try {
      known = await getJSON('/api/invoices');
    } catch (err) {
      host.innerHTML = `<div class="result-item">${escapeHtml(err.message)}</div>`;
      return;
    }
    const party = (key, title, pick) => `
      <div class="inv-party">
        <div class="intern-doc-title">${title}</div>
        ${known[key === 'client' ? 'clients' : 'signatories'].length ? `
          <div class="ln-field"><select data-pick="${key}"><option value="">${pick}</option></select></div>` : ''}
        ${PERSON[key].map(([k, label]) => field(label + (k === 'name' ? ' *' : ''),
          `<input type="text" data-${key}="${k}" maxlength="${k === 'address' ? 400 : 160}" />`)).join('')}
      </div>`;

    const card = el('div', 'form-card inv-form');
    card.innerHTML = `
      <h3>${existing ? `Edit Invoice ${escapeHtml(existing.number)}` : 'New Invoice'}</h3>
      <div class="intern-section">
        <div class="intern-doc-title">Case <span class="ln-optional">(optional)</span></div>
        <div class="ln-grid inv-case">
          <div class="ln-field"><select data-case="year"><option value="">Year</option></select></div>
          <div class="ln-field"><select data-case="month" disabled><option value="">Month</option></select></div>
          <div class="ln-field"><select data-case="name" disabled><option value="">Case (Petitioner v. Respondent)</option></select></div>
        </div>
      </div>
      <div class="ln-grid inv-three">
        ${field('Invoice Number', '<input type="text" id="inv-number" maxlength="40" />')}
        ${field('Invoice Date', '<input type="date" id="inv-date" />')}
        ${field('Currency', '<input type="text" id="inv-currency" maxlength="60" />')}
      </div>
      <div class="inv-parties">
        ${party('signatory', 'From (signs the invoice)', 'Choose a saved person')}
        ${party('client', 'To', 'Choose a saved client')}
      </div>
      <div class="intern-section">
        <div class="intern-doc-title">Items</div>
        <div class="inv-items-head" aria-hidden="true">
          <span>S/N</span><span>Item</span><span>Description</span><span class="inv-amount-head">Amount</span><span></span>
        </div>
        <div class="inv-items"></div>
        <div class="inv-total">
          <button type="button" class="btn-secondary" data-act="add">Add Item</button>
          <div><span>Total&ensp;</span><strong data-total>0.00</strong></div>
        </div>
      </div>
      <div class="intern-section">
        <div class="cl-name-option page-numbers">
          <label class="page-numbers-toggle"><input type="checkbox" id="inv-paid" /><span>Payment Received</span></label>
        </div>
        <div class="inv-pay-fields" hidden>
          <div class="ln-grid inv-three">
            ${field('Amount Received', '<input type="text" id="inv-pay-amount" inputmode="decimal" placeholder="0.00" />')}
            ${field('Date', '<input type="date" id="inv-pay-date" />')}
            ${field('Time', '<input type="time" id="inv-pay-time" />')}
          </div>
          <div class="ln-grid inv-mode"></div>
        </div>
      </div>
      ${field('Notes', '<textarea id="inv-notes" maxlength="2000" placeholder="Printed above the signature, e.g. 50% advance."></textarea>')}
      <div class="letterhead-picker">
        <div class="intern-doc-title">Letterhead</div>
        <div class="letterhead-thumbs"></div>
      </div>
      <div class="form-actions form-actions-right">
        ${existing ? '<button type="button" class="btn-ghost" data-act="back">Cancel</button>' : ''}
        <button type="button" class="btn-primary" data-act="save">Save &amp; Download</button>
      </div>`;
    host.append(card);
    const $in = (sel) => card.querySelector(sel);

    // -- currency, items, total
    const currency = $in('#inv-currency');
    currency.value = existing?.currency || known.currency;
    const code = () => currencyCode(currency.value || known.currency);
    const items = $in('.inv-items');
    const payAmount = $in('#inv-pay-amount');
    let payTyped = Boolean(existing?.payment);    // until then it follows the total

    function tidy(input) {
      const n = toPaise(input.value);
      if (n) input.value = money(n, code());
    }
    function retotal() {
      let sum = 0;
      items.querySelectorAll('.inv-item').forEach((row, i) => {
        row.querySelector('.inv-sn').textContent = i + 1;
        sum += toPaise(row.querySelector('.inv-amount').value);
      });
      $in('[data-total]').textContent = `${code()} ${money(sum, code())}`;
      if (!payTyped) payAmount.value = sum ? money(sum, code()) : '';
    }
    function addItem(values = {}) {
      const row = el('div', 'inv-item');
      row.innerHTML = `
        <div class="inv-sn"></div>
        <label>Item</label><textarea class="inv-name" maxlength="200" aria-label="Item" placeholder="Professional Fees"></textarea>
        <label>Description</label><textarea class="inv-desc" maxlength="2000" aria-label="Description" placeholder="Towards…"></textarea>
        <label>Amount</label><input type="text" class="inv-amount" inputmode="decimal" aria-label="Amount" placeholder="0.00" />
        <button type="button" class="icon-btn icon-danger" title="Remove item"><i class="fa-solid fa-trash" aria-hidden="true"></i><span class="sr-only">Remove item</span></button>`;
      row.querySelector('.inv-name').value = values.item || '';
      row.querySelector('.inv-desc').value = values.description || '';
      const amount = row.querySelector('.inv-amount');
      amount.value = values.amount ? money(toPaise(values.amount), code()) : '';
      amount.addEventListener('input', retotal);
      amount.addEventListener('blur', () => tidy(amount));
      row.querySelector('button').addEventListener('click', () => {
        row.remove();
        if (!items.children.length) addItem(); else retotal();
      });
      items.append(row);
      retotal();
      return row;
    }
    (existing?.items?.length ? existing.items : [{}]).forEach(addItem);
    $in('[data-act="add"]').addEventListener('click', () => addItem().querySelector('.inv-name').focus());
    currency.addEventListener('input', retotal);
    currency.addEventListener('blur', () => {
      if (!currency.value.trim()) currency.value = known.currency;
      card.querySelectorAll('.inv-amount, #inv-pay-amount').forEach(tidy);
      retotal();
    });

    // -- people
    Object.keys(PERSON).forEach((key) => {
      const box = (k) => $in(`[data-${key}="${k}"]`);
      const fill = (p) => PERSON[key].forEach(([k]) => { box(k).value = p[k] || ''; });
      if (existing) fill(existing[key]);
      const pick = $in(`[data-pick="${key}"]`);
      if (!pick) return;
      const list = known[key === 'client' ? 'clients' : 'signatories'];
      list.forEach((p, i) => { const o = el('option'); o.value = String(i); o.textContent = p.name; pick.append(o); });
      pick.addEventListener('change', () => { if (pick.value) fill(list[Number(pick.value)]); });
    });

    // -- payment
    const paid = $in('#inv-paid');
    const mode = $in('.inv-mode');
    const typed = { ...(existing?.payment || {}) };   // survives switching the mode
    function drawMode(name) {
      mode.innerHTML = `<div class="ln-field"><span>Mode of Payment</span><select id="inv-mode">
        <option value="">Choose…</option>${known.modes.map((m) => `<option>${escapeHtml(m.name)}</option>`).join('')}</select></div>`;
      const fields = known.modes.find((m) => m.name === name)?.fields || [];
      fields.forEach((f) => {
        const wrap = el('div');
        wrap.innerHTML = field(f.label, f.key === 'dated' ? '<input type="date" id="inv-dated" />'
          : `<input type="text" data-pay="${f.key}" maxlength="${f.key === 'card' ? 4 : 80}"${f.key === 'card' ? ' inputmode="numeric" placeholder="Last 4 digits"' : ''} />`);
        mode.append(wrap.firstElementChild);
        const input = mode.querySelector(`[data-pay="${f.key}"]`);
        if (input) {
          input.value = typed[f.key] || '';
          input.addEventListener('input', () => { typed[f.key] = input.value; });
        }
      });
      if (mode.querySelector('#inv-dated')) initIndianDateField('inv-dated', typed.dated || '');
      const select = mode.querySelector('#inv-mode');
      select.value = name;
      select.addEventListener('change', () => {
        typed.dated = document.getElementById('inv-dated')?.value || typed.dated;
        drawMode(select.value);
      });
      convertAllSelectsToLLD(mode);
    }
    drawMode(existing?.payment?.mode || '');
    paid.addEventListener('change', () => { $in('.inv-pay-fields').hidden = !paid.checked; });
    if (existing?.payment) {
      paid.checked = true;
      $in('.inv-pay-fields').hidden = false;
      payAmount.value = money(toPaise(existing.payment.amount), code());
      $in('#inv-pay-time').value = existing.payment.paid_time || '';
    }
    payAmount.addEventListener('input', () => { payTyped = payAmount.value.trim() !== ''; });
    payAmount.addEventListener('blur', () => tidy(payAmount));

    // -- the rest
    initIndianDateField('inv-date', existing ? dmyToIso(existing.invoice_date) : todayIso());
    initIndianDateField('inv-pay-date', existing?.payment ? existing.payment.paid_on : todayIso());
    $in('#inv-notes').value = existing?.notes || '';
    const number = $in('#inv-number');
    if (existing) {
      number.value = existing.number;
      number.disabled = true;
    } else {
      getJSON('/api/invoices/next-number').then((d) => { if (!number.value) number.value = d.invoice_number; }).catch(() => {});
    }
    convertAllSelectsToLLD(card);
    const chosenCase = casePicker(card, existing
      ? { year: existing.case_year, month: existing.case_month, name: existing.case_name }
      : { year: host.dataset.caseYear, month: host.dataset.caseMonth, name: host.dataset.caseName });
    const chosenLetterhead = letterheads($in('.letterhead-thumbs'), existing?.letterhead_id ?? null);

    $in('[data-act="back"]')?.addEventListener('click', manageForm);
    const save = $in('[data-act="save"]');
    save.addEventListener('click', async () => {
      const picked = chosenCase();
      if (picked.case_year && !picked.case_name) { alert('Choose the case, or set Year back to “Year”.'); return; }
      const person = (key) => Object.fromEntries(PERSON[key].map(([k]) => [k, $in(`[data-${key}="${k}"]`).value]));
      const payload = {
        ...picked,
        invoice_number: number.value,
        invoice_date: document.getElementById('inv-date').value,
        currency: currency.value,
        signatory: person('signatory'),
        client: person('client'),
        items: Array.from(items.children, (row) => ({
          item: row.querySelector('.inv-name').value,
          description: row.querySelector('.inv-desc').value,
          amount: row.querySelector('.inv-amount').value,
        })),
        payment: null,
        notes: $in('#inv-notes').value,
        letterhead_id: chosenLetterhead(),
      };
      if (paid.checked) {
        payload.payment = {
          amount: payAmount.value,
          paid_on: document.getElementById('inv-pay-date').value,
          paid_time: $in('#inv-pay-time').value,
          mode: mode.querySelector('#inv-mode').value,
          dated: document.getElementById('inv-dated')?.value || '',
        };
        mode.querySelectorAll('[data-pay]').forEach((i) => { payload.payment[i.dataset.pay] = i.value; });
      }
      save.disabled = true;
      try {
        const r = await fetch(existing ? `/api/invoices/${existing.id}` : '/invoice/save', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': _csrfToken() },
          body: JSON.stringify(payload),
        });
        if (!r.ok) {
          const data = await r.json().catch(() => ({}));
          alert(data.msg || 'The invoice could not be saved.');
          return;
        }
        const id = existing ? existing.id : r.headers.get('X-Invoice-Id');
        const a = el('a');
        a.href = `/api/invoices/${id}/pdf?download=1`;
        a.download = '';
        document.body.append(a);
        a.click();
        a.remove();
        setActive(manageCard, [newCard]);
        manageForm();
      } catch (err) {
        alert(`The invoice could not be saved: ${err.message || err}`);
      } finally {
        save.disabled = false;
      }
    });
  }

  // ---- Year / Month / Case -------------------------------------------------
  function casePicker(card, start) {
    const [year, month, name] = ['year', 'month', 'name'].map((k) => card.querySelector(`[data-case="${k}"]`));
    const fill = (sel, first, list) => {
      sel.innerHTML = '';
      [first, ...list].forEach((v, i) => { const o = el('option'); o.value = i ? v : ''; o.textContent = v; sel.append(o); });
      sel.value = '';
      sel.disabled = !list.length;
    };
    const months = async () => {
      fill(name, 'Case (Petitioner v. Respondent)', []);
      fill(month, 'Month', year.value ? (await getJSON(`/api/months?${new URLSearchParams({ year: year.value })}`)).months || [] : []);
    };
    const cases = async () => {
      fill(name, 'Case (Petitioner v. Respondent)', month.value
        ? (await getJSON(`/api/cases?${new URLSearchParams({ year: year.value, month: month.value })}`)).cases || [] : []);
    };
    year.addEventListener('change', months);
    month.addEventListener('change', cases);
    (async () => {
      fill(year, 'Year', (await getJSON('/api/years')).years || []);
      if (!start.year) return;
      year.value = start.year; await months();
      month.value = start.month; await cases();
      name.value = start.name;
    })().catch(() => {});
    return () => ({ case_year: year.value, case_month: month.value, case_name: name.value });
  }

  // ---- letterhead pictures ---------------------------------------------------
  function letterheads(box, start) {
    let chosen = start;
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

  // ---- Manage Invoices -------------------------------------------------------
  async function manageForm() {
    host.innerHTML = '';
    const card = el('div', 'form-card');
    card.innerHTML = `
      <h3>Manage Invoices</h3>
      <div class="form-grid"><input type="text" id="inv-search" class="full-span" placeholder="Search by client, case or invoice number…" aria-label="Search invoices" /></div>
      <div class="results inv-list"></div>`;
    host.append(card);
    const list = card.querySelector('.inv-list');
    const say = (text) => { list.innerHTML = `<div class="result-item">${escapeHtml(text)}</div>`; };
    let rows;
    try {
      rows = (await getJSON('/api/invoices')).invoices;
    } catch (err) {
      say(err.message);
      return;
    }
    const draw = () => {
      const q = card.querySelector('#inv-search').value.trim().toLowerCase();
      const found = rows.filter((r) => [r.number, r.client.name, r.case_name, r.signatory.name]
        .some((v) => (v || '').toLowerCase().includes(q)));
      list.innerHTML = '';
      if (!found.length) say(rows.length ? 'No invoice matches.' : 'No invoices yet.');
      found.forEach((r) => list.append(invoiceRow(r)));
    };
    card.querySelector('#inv-search').addEventListener('input', draw);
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
    icon('button', 'Edit', 'fa-pen').addEventListener('click', () => invoiceForm(r));
    row.append(info, total, icons);
    return row;
  }

  // ---- cards: choosing the active one again closes it --------------------------
  [[newCard, manageCard, () => invoiceForm()], [manageCard, newCard, manageForm]].forEach(([card, other, open]) => {
    const activate = () => {
      if (card.classList.contains('active')) {
        card.classList.remove('active');
        card.setAttribute('aria-pressed', 'false');
        host.innerHTML = '';
        return;
      }
      setActive(card, [other]);
      open();
    };
    card.addEventListener('click', activate);
    card.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); activate(); }
    });
  });
  if (host.dataset.caseName) newCard.click();     // came from a case
})();
