/* The chat page.  Who may read and write what is decided in services/chat.py.
 * Needs main.js and court.js.
 */
(function () {
  'use strict';

  const page = document.getElementById('chat-page');
  if (!page) return;
  const $id = (id) => document.getElementById(id);
  const { make, icon, send, load } = Court;
  const ME = Number(page.dataset.me);
  const INTERN = document.body.dataset.role === 'intern';
  const TOUCH = window.matchMedia('(pointer: coarse)').matches;
  const ASK_EVERY = 3000;
  const ASK_HIDDEN = 30000;
  const LARGEST = Number(page.dataset.largest);
  const MOST_FILES = 10;
  const LONGEST_VOICE = 600;                    // seconds

  const S = {
    chats: [], people: [], ready: false,
    chat: null,                 // the open chat's number
    to: null,                   // or a person not written to before
    msgs: new Map(), more: false, rev: 0,
    fresh: null,                // the first message not read when it was opened
    mark: null,                 // a message arrived at from the search
    links: [], files: [], once: false, reply: null, editing: null, opened: 0,
  };
  const drafts = new Map();

  // ---- words -------------------------------------------------------------------
  const when = (at) => new Date(`${at.replace(' ', 'T')}Z`);
  const clock = (d) => d.toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit', hour12: true }).toLowerCase();
  const midnight = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const daysAgo = (d) => Math.round((midnight(new Date()) - midnight(d)) / 86400000);
  function dayName(d) {
    const ago = daysAgo(d);
    if (ago === 0) return 'Today';
    if (ago === 1) return 'Yesterday';
    return d.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long', year: d.getFullYear() === new Date().getFullYear() ? undefined : 'numeric' });
  }
  function shortWhen(d) {
    const ago = daysAgo(d);
    if (ago === 0) return clock(d);
    if (ago === 1) return 'Yesterday';
    return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: d.getFullYear() === new Date().getFullYear() ? undefined : 'numeric' });
  }

  /** Text as it was typed, with web addresses to click. */
  function wordsOf(text) {
    const out = document.createDocumentFragment();
    let at = 0;
    for (const m of text.matchAll(/\bhttps?:\/\/[^\s<>"]+/g)) {
      const url = m[0].replace(/[.,;:!?)\]'”]+$/, '');
      out.append(text.slice(at, m.index), Object.assign(make('a', '', url), { href: url, target: '_blank', rel: 'noopener noreferrer' }));
      at = m.index + url.length;
    }
    out.append(text.slice(at));
    return out;
  }

  // ---- a case, a hearing or a file ----------------------------------------------
  const FILE_ICONS = { pdf: 'fa-file-pdf', doc: 'fa-file-word', docx: 'fa-file-word', xls: 'fa-file-excel', xlsx: 'fa-file-excel',
    png: 'fa-file-image', jpg: 'fa-file-image', jpeg: 'fa-file-image' };
  const fileIcon = (name) => FILE_ICONS[name.split('.').pop().toLowerCase()] || 'fa-file-lines';
  const fileUrl = (rel, download) => `/api/files/open?${new URLSearchParams({ rel, ...(download ? { download: 1 } : {}) })}`;

  function linkInside(k) {
    const picture = { case: 'fa-briefcase', hearing: 'fa-gavel' }[k.kind] || fileIcon(k.label);
    const under = k.gone ? 'No longer there'
      : k.kind === 'hearing' ? `${k.event_type === 'hearing' ? 'Hearing' : k.title}, ${Court.listed(k)}`
        : k.kind === 'file' ? k.case : 'Case';
    const text = make('span');
    text.append(make('b', '', k.label), make('small', '', under));
    const box = document.createDocumentFragment();
    box.append(...Object.assign(el('span'), { innerHTML: icon(picture) }).childNodes, text);
    return box;
  }

  function linkLine(k) {
    const url = k.gone ? '' : k.kind === 'hearing' && INTERN ? `/calendar?${Court.query(k)}`
      : INTERN ? '' : k.kind === 'file' ? fileUrl(k.rel) : Court.pageUrl(k);
    const line = make(url ? 'a' : 'div', `ch-link${k.gone ? ' is-gone' : ''}`);
    if (url) line.href = url;
    line.append(linkInside(k));
    if (url && k.kind === 'file') {
      line.addEventListener('click', (e) => {
        if (e.ctrlKey || e.metaKey || e.shiftKey) return;
        e.preventDefault();
        openDocViewer({ src: url, name: k.label, downloadHref: fileUrl(k.rel, true), opener: line });
      });
    }
    return line;
  }

  // ---- files, photos and voice --------------------------------------------------
  const sentUrl = (f, download) => `/api/chat/file/${f.id}${download ? '?download=1' : ''}`;
  const weight = (n) => (n < 1024 ? `${n} B` : n < 1048576 ? `${Math.round(n / 1024)} KB` : `${(n / 1048576).toFixed(1)} MB`);
  const minutes = (n) => `${Math.floor(n / 60)}:${String(Math.floor(n % 60)).padStart(2, '0')}`;
  const openSent = (f, opener) => openDocViewer({ src: sentUrl(f), name: f.name, downloadHref: sentUrl(f, true), opener });

  let sounding = null;                          // one at a time
  const players = new Map();                    // kept when a message is drawn again, or one being played would start over
  /** Play, a line to move along, and how long it is. */
  function player(f) {
    if (players.has(f.id)) return players.get(f.id);
    const box = make('div', 'ch-player');
    players.set(f.id, box);
    const b = make('button', 'ch-round');
    b.type = 'button';
    const line = Object.assign(el('input'), { type: 'range', min: 0, max: 1000, step: 'any', value: 0 });
    line.setAttribute('aria-label', 'Position');
    const track = make('span', 'ch-line');
    const past = make('i');
    const knob = make('b');
    track.append(past, knob, line);
    const time = make('small', '', f.seconds ? minutes(f.seconds) : '');
    let sound = null;
    let frame = 0;
    const long = () => (sound && Number.isFinite(sound.duration) ? sound.duration : f.seconds || 0);
    /** Drawn with every picture of the screen, so that it glides. */
    const move = (part) => {
      const p = Math.min(1, Math.max(0, part || 0));
      line.value = p * 1000;
      past.style.transform = `scaleX(${p})`;
      knob.style.transform = `translateX(${p * 100}%)`;
      const says = minutes(p && sound ? Math.min(sound.currentTime, long()) : long());
      if (time.textContent !== says) time.textContent = says;
    };
    const follow = () => { move(sound.currentTime / long()); frame = requestAnimationFrame(follow); };
    const show = () => {
      const on = Boolean(sound && !sound.paused);
      b.innerHTML = icon(on ? 'fa-pause' : 'fa-play');
      b.setAttribute('aria-label', on ? 'Pause' : 'Play');
      cancelAnimationFrame(frame);
      if (on) follow();
    };
    function ready() {
      if (sound) return;
      sound = new Audio(sentUrl(f));
      ['play', 'pause'].forEach((e) => sound.addEventListener(e, show));
      sound.addEventListener('ended', () => {
        move(1);
        setTimeout(() => { if (sound.paused) { sound.currentTime = 0; move(0); } }, 350);
      });
      sound.addEventListener('error', () => { time.textContent = 'Cannot be played here'; });
    }
    b.addEventListener('click', () => {
      ready();
      if (!sound.paused) { sound.pause(); return; }
      if (sounding && sounding !== sound) sounding.pause();
      sounding = sound;
      sound.play().catch(() => {});
    });
    line.addEventListener('input', () => {
      ready();
      const part = line.value / 1000;
      if (long()) sound.currentTime = part * long();
      move(part);
    });
    show();
    box.append(b, track, time);
    return box;
  }

  /** How wide a photo is shown; its message is made as wide. */
  const wide = (f) => Math.max(230, Math.round(f.width * Math.min(1, 330 / f.width, 400 / f.height)));

  /** A photo to be viewed once: a line to press, then the whole screen, then never again. */
  function oncePhoto(f, m) {
    const over = f.opened || f.gone || m.mine;
    const b = make(over ? 'div' : 'button', `ch-link ch-once${over && !(m.mine && !f.gone) ? ' is-over' : ''}`);
    const says = m.mine
      ? (f.seen >= f.to && f.seen ? 'Viewed' : f.gone ? 'Not viewed in time' : f.to > 1 ? `Viewed by ${f.seen} of ${f.to}` : 'Can be viewed once')
      : f.opened ? 'Viewed' : f.gone ? 'No longer there' : 'Can be viewed once';
    const text = make('span');
    text.append(make('b', '', 'Photo'), make('small', '', says));
    b.append(make('span', 'ch-one', '1'), text);
    if (over) return b;
    b.type = 'button';
    b.addEventListener('click', async () => {
      if (b.disabled) return;
      b.disabled = true;
      try {
        const r = await fetch(`/api/chat/file/${f.id}/open`, { method: 'POST', headers: { 'X-CSRF-Token': _csrfToken() } });
        if (!r.ok) throw new Error((await r.json().catch(() => ({}))).msg || 'The photo could not be opened.');
        viewOnce(URL.createObjectURL(await r.blob()));
      } catch (err) { wrong(err.message); b.disabled = false; }
      ask();
    });
    return b;
  }
  function viewOnce(src) {
    const cover = make('div', 'ch-viewer');
    cover.setAttribute('role', 'dialog');
    cover.setAttribute('aria-modal', 'true');
    cover.setAttribute('aria-label', 'Photo');
    const img = Object.assign(el('img'), { src, alt: 'Photo', draggable: false });
    const x = make('button', 'ch-round', '✕');
    x.type = 'button';
    x.setAttribute('aria-label', 'Close');
    const shut = () => {
      cover.remove();
      URL.revokeObjectURL(src);
      document.removeEventListener('keydown', keys, true);
      document.removeEventListener('visibilitychange', hidden);
      if (!TOUCH) box.focus({ preventScroll: true });
    };
    const keys = (e) => { e.stopPropagation(); if (e.key === 'Escape') shut(); else if (e.key === 'Tab') e.preventDefault(); };
    const hidden = () => { if (document.hidden) shut(); };              // not left open on an unattended screen
    x.addEventListener('click', shut);
    cover.addEventListener('contextmenu', (e) => e.preventDefault());
    document.addEventListener('keydown', keys, true);
    document.addEventListener('visibilitychange', hidden);
    cover.append(make('p', '', 'This photo cannot be opened again after you close it.'), x, img);
    document.body.append(cover);
    x.focus();
  }

  function sentFile(f) {
    if (f.kind === 'voice') return player(f);
    if (f.kind === 'picture') {
      const a = Object.assign(make('a', 'ch-picture'), { href: sentUrl(f), title: f.name });
      a.style.aspectRatio = `${f.width} / ${f.height}`;
      a.append(Object.assign(el('img'), { src: `/api/chat/file/${f.id}/picture`, alt: f.name }));
      a.addEventListener('click', (e) => { if (!(e.ctrlKey || e.metaKey || e.shiftKey)) { e.preventDefault(); openSent(f, a); } });
      return a;
    }
    const a = Object.assign(make('a', 'ch-link'), { href: sentUrl(f) });
    const text = make('span');
    text.append(make('b', '', f.name), make('small', '', weight(f.size)));
    a.innerHTML = icon({ film: 'fa-film', sound: 'fa-music' }[f.kind] || fileIcon(f.name));
    a.append(text);
    a.addEventListener('click', (e) => { if (!(e.ctrlKey || e.metaKey || e.shiftKey)) { e.preventDefault(); openSent(f, a); } });
    if (f.kind !== 'sound') return a;
    const both = make('div');
    both.append(a, player(f));
    return both;
  }

  /** A small list of things to do, beside *by*. */
  function menu(by, items) {
    document.querySelector('.ch-menu')?.remove();
    const m = make('div', 'case-action-menu ch-menu');
    m.setAttribute('role', 'menu');
    const shut = () => { m.remove(); document.removeEventListener('pointerdown', away, true); document.removeEventListener('keydown', esc, true); };
    const away = (e) => { if (!m.contains(e.target)) shut(); };
    const esc = (e) => { if (e.key === 'Escape') { e.stopPropagation(); shut(); by.focus(); } };
    items.forEach(([label, name, onClick, danger]) => {
      const b = make('button', danger ? 'danger' : '');
      b.type = 'button';
      b.setAttribute('role', 'menuitem');
      b.innerHTML = icon(name);
      b.append(label);
      b.addEventListener('click', () => { shut(); onClick(); });
      m.append(b);
    });
    document.body.append(m);
    const r = by.getBoundingClientRect();
    m.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - m.offsetWidth - 8))}px`;
    m.style.top = `${r.bottom + m.offsetHeight + 8 > window.innerHeight ? Math.max(8, r.top - m.offsetHeight - 6) : r.bottom + 6}px`;
    document.addEventListener('pointerdown', away, true);
    document.addEventListener('keydown', esc, true);
    m.querySelector('button').focus();
  }

  // ---- faces and ticks -----------------------------------------------------------
  const COLOURS = 8;
  /** A round picture: initials for a person, a sign for a group or the reminders. */
  function face({ id = 0, name = '', kind = 'direct' }) {
    const f = make('span', `ch-face is-${Math.abs(id || 0) % COLOURS}`);
    f.setAttribute('aria-hidden', 'true');
    if (kind === 'group') f.innerHTML = icon('fa-user-group');
    else if (kind === 'notices') f.innerHTML = icon('fa-bell');
    else {
      const words = name.replace(/@.*/, '').split(/[\s._-]+/).filter(Boolean);
      f.textContent = [words[0], words.length > 1 ? words.at(-1) : ''].map((w) => [...(w || '')][0] || '').join('').toUpperCase();
    }
    return f;
  }
  const faceOf = (c) => face({ id: c.kind === 'direct' ? c.people[0]?.id : c.id, name: c.name, kind: c.kind });

  /** One tick once it is sent, two when everyone has seen it. */
  function ticks(c, id) {
    const all = c.people.filter((p) => p.active);
    const who = all.filter((p) => p.read >= id);
    const seen = all.length > 0 && who.length === all.length;
    const t = make('span', `ch-ticks${seen ? ' is-seen' : ''}`);
    t.innerHTML = icon(seen ? 'fa-check-double' : 'fa-check');
    const says = seen ? 'Seen' : who.length ? `Seen by ${who.map((p) => p.name).join(', ')}` : 'Sent';
    t.title = says;
    t.setAttribute('role', 'img');
    t.setAttribute('aria-label', says);
    return t;
  }

  // ---- the list of chats --------------------------------------------------------
  const chatOf = (id) => S.chats.find((c) => c.id === id);
  const search = $id('chat-search');
  let hits = [];
  let listed = '';

  function row({ picture, name, at, under, tick, count, open, isNew, found, onClick }) {
    const b = make('button', `ch-row${open ? ' is-open' : ''}${isNew ? ' is-new' : ''}${found ? ' is-found' : ''}`);
    b.type = 'button';
    if (open) b.setAttribute('aria-current', 'true');
    const top = make('span', 'ch-row-line');
    top.append(make('b', '', name), make('small', '', at || ''));
    const below = make('span', 'ch-row-line');
    const words = make('small', 'ch-row-last');
    if (tick) words.append(tick);
    words.append(under || '');
    below.append(words);
    if (count) below.append(make('span', 'badge', count > 99 ? '99+' : String(count)));
    const text = make('span', 'ch-row-text');
    text.append(top, below);
    b.append(picture, text);
    b.addEventListener('click', onClick);
    return b;
  }

  function lastWords(c) {
    if (!c.last) return '';
    const text = c.last.text.replace(/\s+/g, ' ');
    if (c.last.kind === 'note') return `${c.last.mine ? 'You' : c.last.by} ${text}`;
    return c.last.mine ? text : c.kind === 'group' ? `${c.last.by}: ${text}` : text;
  }

  function drawList() {
    const typed = search.value.trim().toLowerCase();
    const words = typed.split(/\s+/).filter(Boolean);
    const has = (text) => words.every((w) => text.toLowerCase().includes(w));
    const mine = S.chats.filter((c) => !typed || has(`${c.name} ${c.people.map((p) => p.name).join(' ')}`));
    const known = new Set(S.chats.filter((c) => c.kind === 'direct').flatMap((c) => c.people.map((p) => p.id)));
    const others = typed ? S.people.filter((p) => !known.has(p.id) && has(`${p.name} ${p.email}`)) : [];
    const now = JSON.stringify([typed, S.chat, S.to, mine, others, hits, new Date().toDateString()]);
    if (now === listed) return;
    listed = now;

    const list = $id('chat-list');
    const top = list.scrollTop;
    const out = mine.map((c) => row({
      picture: faceOf(c), tick: c.last?.mine && c.last.kind === 'text' && !c.last.deleted ? ticks(c, c.last.id) : null,
      name: c.name, at: c.last && shortWhen(when(c.last.at)), under: lastWords(c), count: c.unread, open: c.id === S.chat, isNew: c.unread > 0,
      onClick: () => openChat({ chat: c.id }),
    }));
    if (others.length) {
      out.push(make('h2', '', 'People'), ...others.map((p) => row({ picture: face(p), name: p.name, under: p.name === p.email ? '' : p.email, open: p.id === S.to, onClick: () => openChat({ to: p.id }) })));
    }
    if (typed && hits.length) {
      out.push(make('h2', '', 'Messages'), ...hits.map((m) => row({
        picture: chatOf(m.chat) ? faceOf(chatOf(m.chat)) : face({ id: m.by_id, name: m.by }), name: chatOf(m.chat)?.name || m.by, at: shortWhen(when(m.at)), found: true,
        under: `${m.mine ? 'You' : m.by}: ${around(m.body, words) || [...m.links.map((k) => k.label), ...m.files.map((f) => f.name)].join(', ')}`,
        onClick: () => openChat({ chat: m.chat, message: m.id }),
      })));
    }
    if (!out.length) out.push(make('p', 'ch-empty', typed ? 'Nothing was found.' : 'No chats yet. Start one with New Chat.'));
    list.replaceChildren(...out);
    list.scrollTop = top;
  }

  /** The part of a long message where the first word was found. */
  function around(body, words) {
    const text = body.replace(/\s+/g, ' ');
    const at = text.toLowerCase().indexOf(words[0]);
    return at > 40 ? `…${text.slice(at - 20)}` : text;
  }

  let asked = 0;
  let waiting = null;
  search.addEventListener('input', () => {
    clearTimeout(waiting);
    const mine = ++asked;
    const q = search.value.trim();
    if (q.length < 2) hits = [];
    drawList();
    if (q.length < 2) return;
    waiting = setTimeout(async () => {
      const found = await load(`/api/chat/search?${new URLSearchParams({ q })}`).catch(() => ({ messages: [] }));
      if (mine !== asked) return;
      hits = found.messages;
      drawList();
    }, 250);
  });
  search.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { search.value = ''; search.dispatchEvent(new Event('input')); }
    if (e.key === 'Enter') $id('chat-list').querySelector('.ch-row')?.click();
  });

  // ---- the open chat -----------------------------------------------------------
  const log = $id('chat-messages');
  const atBottom = () => log.scrollHeight - log.scrollTop - log.clientHeight < 60;
  const toBottom = () => { log.scrollTop = log.scrollHeight; };
  let resting = true;                           // at the end, and staying there when the box below grows
  log.addEventListener('scroll', () => { resting = atBottom(); }, { passive: true });
  new ResizeObserver(() => { if (resting) toBottom(); }).observe(log);

  function drawHead() {
    const c = chatOf(S.chat);
    const person = S.people.find((p) => p.id === S.to);
    $id('chat-face').replaceChildren(...(c ? [faceOf(c)] : person ? [face(person)] : []));
    $id('chat-name').textContent = c?.name || person?.name || '';
    const whoElse = c?.kind === 'group' ? ['You', ...c.people.map((p) => p.name)].join(', ')
      : c?.kind === 'notices' ? 'Reminders from the calendar' : '';
    $id('chat-people').textContent = whoElse;
    $id('chat-people').title = whoElse;
    $id('chat-people').hidden = !whoElse;
    const group = $id('chat-group');
    group.hidden = c?.kind !== 'group';
    group.textContent = INTERN ? 'Leave Group' : 'Edit Group';
    const shut = c && !c.can_write;
    $id('chat-write').hidden = Boolean(shut);
    $id('chat-closed').hidden = !shut;
    $id('chat-closed').textContent = c?.kind === 'notices' ? 'Reminders cannot be answered.' : 'This person no longer has an account.';
  }

  /** One message.  *first* and *last* of those one person sent together have the
   *  name, the picture and the corner. */
  function said(m, first, last) {
    if (m.kind === 'note') return make('p', 'ch-note', `${m.mine ? 'You' : m.by} ${m.body}`);
    const c = chatOf(m.chat);
    const many = c?.kind === 'group' && !m.mine;
    const line = make('div', `ch-said${m.mine ? ' is-mine' : ''}${first ? ' is-first' : ''}${last ? ' is-last' : ''}${m.id === S.mark ? ' is-found' : ''}`);
    line.dataset.id = m.id;
    if (many) line.append(last ? face({ id: m.by_id, name: m.by }) : make('span', 'ch-face is-none'));
    const box = make('div', 'ch-bubble');
    const at = when(m.at);
    if (many && first) box.append(make('b', `ch-who is-${Math.abs(m.by_id || 0) % COLOURS}`, m.by));
    if (m.reply) box.append(quote(m.reply));
    box.append(...m.files.map((f) => (f.kind === 'once' ? oncePhoto(f, m) : sentFile(f))), ...m.links.map(linkLine));
    const photos = m.files.filter((f) => f.kind === 'picture');
    if (photos.length) box.style.width = `${Math.max(...photos.map(wide)) + 13}px`;
    if (m.deleted) box.append(make('span', 'ch-text is-gone', 'Message deleted'));
    else if (m.body) {
      const text = make('span', 'ch-text');
      text.append(wordsOf(m.body));
      box.append(text);
    }
    const under = make('small', 'ch-meta', `${m.edited && !m.deleted ? 'Edited ' : ''}${clock(at)}`);
    under.title = `${dayName(at)}, ${clock(at)}`;
    if (m.mine && !m.deleted && c) under.append(ticks(c, m.id));
    box.append(under);
    if (m.todo) box.append(todoLine(m));
    line.append(box);
    const can = m.deleted ? [] : [
      ...(!INTERN && !m.todo && c?.kind !== 'notices' ? [['Make To-Do', 'fa-list-check', () => todoWindow(m)]] : []),
      ...(!INTERN && m.files.some((f) => f.kind !== 'once') ? [['Save in Case', 'fa-folder-plus', () => saveInCase(m.files.filter((f) => f.kind !== 'once'))]] : []),
      ...(m.mine && m.files[0]?.kind !== 'voice' ? [['Edit', 'fa-pen', () => startEdit(m)]] : []),
      ...(m.mine || c?.kind === 'notices' ? [['Delete', 'fa-trash', () => remove(m), true]] : []),
    ];
    const reply = !m.deleted && c?.can_write ? [['Reply', 'fa-reply', () => startReply(m)]] : [];
    if (TOUCH) onTap(box, [...reply, ...can]);
    else if (reply.length || can.length) {
      const tools = make('div', 'ch-tools');
      const tool = (label, name, onClick) => {
        const b = make('button', 'ch-round');
        b.type = 'button';
        b.title = label;
        b.setAttribute('aria-label', label);
        b.innerHTML = icon(name);
        b.addEventListener('click', () => onClick(b));
        tools.append(b);
      };
      reply.forEach((r) => tool(...r));
      if (can.length) tool('More', 'fa-ellipsis-vertical', (b) => menu(b, can));
      line.append(tools);
    }
    return line;
  }

  /** On a phone: a tap on a message, or a long press on what a tap would open, asks what to do with it. */
  function onTap(bubble, items) {
    if (!items.length) return;
    const inside = (e) => e.target.closest('a, button, input');
    let held = null;
    let asked = false;
    const letGo = () => { clearTimeout(held); held = null; };
    bubble.addEventListener('pointerdown', (e) => {
      asked = false;
      if (inside(e) && !e.target.closest('input')) held = setTimeout(() => { asked = true; menu(bubble, items); }, 500);
    });
    ['pointerup', 'pointercancel', 'pointerleave'].forEach((t) => bubble.addEventListener(t, letGo));
    bubble.addEventListener('contextmenu', (e) => { if (inside(e)) e.preventDefault(); });
    bubble.addEventListener('click', (e) => {
      if (asked) { e.preventDefault(); e.stopPropagation(); asked = false; return; }
      if (!inside(e) && !String(window.getSelection())) menu(bubble, items);
    }, true);
  }

  /** What a message answers.  Clicking goes there. */
  function quote(q) {
    const b = make(q.id ? 'button' : 'div', 'ch-quote');
    if (q.by) b.append(make('b', '', q.by));
    b.append(make('span', '', q.text));
    if (q.id) {
      b.type = 'button';
      b.addEventListener('click', () => {
        const there = log.querySelector(`[data-id="${q.id}"]`);
        if (!there) { openChat({ chat: S.chat, message: q.id }); return; }
        there.scrollIntoView({ block: 'center', behavior: 'smooth' });
        there.classList.add('is-found');
        setTimeout(() => there.classList.remove('is-found'), 1800);
      });
    }
    return b;
  }

  function todoLine(m) {
    const t = m.todo;
    const box = make('div', `ch-todo${t.done ? ' is-done' : ''}`);
    const tick = make(INTERN ? 'span' : 'button', 'ch-tick');
    tick.innerHTML = icon('fa-check');
    if (!INTERN) {
      tick.type = 'button';
      tick.title = t.done ? 'Not Done Yet' : 'Mark Done';
      tick.setAttribute('aria-label', tick.title);
      tick.addEventListener('click', async () => {
        tick.disabled = true;
        try { await send(`/api/chat/message/${m.id}/todo`, { done: !t.done }, 'PUT'); await ask(); } catch (err) { wrong(err.message); tick.disabled = false; }
      });
    }
    const text = make(INTERN ? 'span' : 'a', 'ch-todo-text');
    if (!INTERN) text.href = `/calendar?date=${t.due}`;
    text.append(make('b', '', t.what), make('small', '', [t.who, `by ${Court.day(t.due)}`].filter(Boolean).join(', ')), make('small', '', t.case));
    box.append(tick, text);
    return box;
  }

  let drawn = '';
  /** What has not changed is not made again, or a voice message would stop playing. */
  let kept = new Map();
  let days = new Map();
  /** Put *nodes* in *into*, not touching those already in their place. */
  function fill(into, nodes) {
    const stay = new Set(nodes);
    [...into.children].forEach((n) => { if (!stay.has(n)) n.remove(); });
    nodes.forEach((n, i) => { if (into.children[i] !== n) into.insertBefore(n, into.children[i] || null); });
  }
  function drawMessages() {
    const all = [...S.msgs.values()].sort((a, b) => a.id - b.id);
    const reads = chatOf(S.chat)?.people.map((p) => [p.name, p.active, p.read]);
    const now = JSON.stringify([S.chat, S.to, all, S.more, S.fresh, S.mark, reads, new Date().toDateString()]);
    if (now === drawn) return;
    drawn = now;
    const out = [];
    const fresh = new Map();
    const freshDays = new Map();
    let today = null;                           // the messages of one day, under its date
    if (S.more) {
      const b = make('button', 'btn-ghost ct-small ch-more', 'Show Earlier Messages');
      b.type = 'button';
      b.addEventListener('click', () => earlier(b));
      out.push(b);
    }
    const newDay = (m, o) => !o || midnight(when(o.at)) !== midnight(when(m.at));
    const apart = (m, o) => newDay(m, o) || m.id === S.fresh || o.kind !== m.kind || o.by_id !== m.by_id || when(m.at) - when(o.at) > 300000;
    all.forEach((m, i) => {
      if (newDay(m, all[i - 1])) {
        const id = midnight(when(m.at));
        today = { box: days.get(id) || make('div'), nodes: [make('p', 'ch-day', dayName(when(m.at)))] };
        freshDays.set(id, today.box);
        out.push(today);
      }
      if (m.id === S.fresh) today.nodes.push(make('p', 'ch-day is-new', 'New Messages'));
      const first = apart(m, all[i - 1]);
      const last = !all[i + 1] || apart(all[i + 1], m);
      const same = JSON.stringify([m, first, last, m.id === S.mark, m.mine && reads]);
      const old = kept.get(m.id);
      const node = old?.same === same ? old.node : said(m, first, last);
      fresh.set(m.id, { same, node });
      today.nodes.push(node);
    });
    kept = fresh;
    days = freshDays;
    fill(log, out.map((o) => o.box || o));
    out.forEach((o) => { if (o.box) fill(o.box, o.nodes); });
  }

  async function earlier(b) {
    b.disabled = true;
    const chat = S.chat;
    try {
      const got = await load(`/api/chat/${chat}/messages?before=${Math.min(...S.msgs.keys())}`);
      if (chat !== S.chat) return;
      const below = log.scrollHeight - log.scrollTop;
      got.messages.forEach((m) => S.msgs.set(m.id, m));
      S.more = got.more;
      drawMessages();
      log.scrollTop = log.scrollHeight - below;
    } catch (err) { wrong(err.message); b.disabled = false; }
  }

  function wrong(text) {
    $id('chat-wrong').textContent = text || '';
    $id('chat-wrong').hidden = !text;
  }

  const key = () => (S.chat ? `chat ${S.chat}` : S.to ? `to ${S.to}` : '');
  const box = $id('chat-text');
  function fit() {
    box.style.height = 'auto';
    box.style.height = `${Math.min(box.scrollHeight + 2, 180)}px`;
    box.style.overflowY = box.scrollHeight > 180 ? 'auto' : 'hidden';
  }
  function setDraft({ text = '', links = [], files = [], once = false, reply = null } = {}) {
    box.value = text;
    Object.assign(S, { links, files, once, reply });
    drawReply();
    drawChosen();
    fit();
  }
  function keepDraft() {
    if (!key() || S.editing) return;
    if (box.value.trim() || S.links.length || S.files.length || S.reply) {
      drafts.set(key(), { text: box.value, links: S.links, files: S.files, once: S.once, reply: S.reply });
    } else drafts.delete(key());
  }

  /** Open a chat, or a person not written to before; nothing closes it. */
  async function openChat({ chat = null, to = null, message = null } = {}, { push = true } = {}) {
    if (to) chat = S.chats.find((c) => c.kind === 'direct' && c.people.some((p) => p.id === to))?.id || null;
    if (chat && !chatOf(chat)) chat = null;
    if (chat || !S.people.some((p) => p.id === to)) to = null;
    stopVoice();
    stopEdit();
    keepDraft();
    S.sending = false;
    sounding?.pause();
    kept = new Map();
    players.clear();
    days = new Map();
    const mine = ++S.opened;
    const c = chatOf(chat);
    Object.assign(S, { chat, to, msgs: new Map(), more: false, mark: message, fresh: null });
    const url = chat ? `/chat?chat=${chat}` : to ? `/chat?to=${to}` : '/chat';
    if (push && url !== location.pathname + location.search) history.pushState({}, '', url);
    else if (!push || message) history.replaceState({}, '', url);
    page.classList.toggle('has-open', Boolean(chat || to));
    $id('chat-none').hidden = Boolean(chat || to);
    $id('chat-open').hidden = !(chat || to);
    wrong('');
    drawList();
    if (!chat && !to) return;
    drawHead();
    drawMessages();
    setDraft(drafts.get(key()));
    if (!TOUCH && (!c || c.can_write)) box.focus();
    if (!chat) return;
    try {
      // From the first one not read, however far back that is.
      const from = message || (c.unread ? c.read + 1 : 0);
      const got = await load(`/api/chat/${chat}/messages${from ? `?around=${from}` : ''}`);
      if (mine !== S.opened) return;
      got.messages.forEach((m) => S.msgs.set(m.id, m));
      S.more = got.more;
      S.rev = got.rev;
      S.ready = true;
      S.fresh = c.unread ? got.messages.find((m) => m.id > c.read && !m.mine && m.kind === 'text')?.id || null : null;
      drawMessages();
      const spot = message ? log.querySelector(`[data-id="${message}"]`) : log.querySelector('.is-new');
      if (spot) log.scrollTop += spot.getBoundingClientRect().top - log.getBoundingClientRect().top - (message ? log.clientHeight / 3 : 20);
      else toBottom();
      read();
    } catch (err) { if (mine === S.opened) wrong(err.message); }
  }

  /** Tell the server how far it has been read, when somebody is looking. */
  function read() {
    const c = chatOf(S.chat);
    const last = Math.max(0, ...S.msgs.keys());
    if (!c || document.visibilityState === 'hidden' || last <= c.read) return;
    c.read = last;
    c.unread = 0;
    drawList();
    count();
    send(`/api/chat/${c.id}/read`, { upto: last }).catch(() => { c.read = 0; });
  }
  const count = () => showUnread(S.chats.reduce((n, c) => n + c.unread, 0));

  // ---- asking what is new --------------------------------------------------------
  let timer = null;
  let busy = false;
  async function ask() {
    clearTimeout(timer);
    if (busy) return;
    busy = true;
    const mine = S.opened;
    const looking = document.visibilityState !== 'hidden';
    try {
      const got = await load(`/api/chat/updates?${new URLSearchParams({ here: looking ? 1 : 0, ...(S.chat ? { chat: S.chat, since: S.rev } : {}) })}`);
      if (S.lost) { S.lost = false; wrong(''); }
      const known = new Map(S.chats.map((c) => [c.id, c.read]));
      S.chats = got.chats;
      S.chats.forEach((c) => {                  // read here while the question was on its way
        if ((known.get(c.id) || 0) > c.read) { c.read = known.get(c.id); if (c.last && c.last.id <= c.read) c.unread = 0; }
      });
      if (mine === S.opened && S.chat) {
        if (!chatOf(S.chat)) openChat({}, { push: false });             // removed from the group
        else if (S.msgs.size || S.ready) take(got);
      }
      if (S.chat) drawHead();
      drawList();
      count();
      if (S.chat) read();
    } catch (err) {
      if (err.status === 401) { location.href = '/login'; return; }
      S.lost = true;
      if (looking) wrong('The server could not be reached. Trying again.');
    } finally {
      busy = false;
      timer = setTimeout(ask, looking ? ASK_EVERY : ASK_HIDDEN);
    }
  }

  function take({ messages = [], rev }) {
    const stay = atBottom();
    const oldest = Math.min(...S.msgs.keys());
    messages.forEach((m) => { if (S.msgs.has(m.id) || !S.more || m.id > oldest) S.msgs.set(m.id, m); });
    S.rev = rev;
    drawMessages();
    if (stay && messages.length) toBottom();
  }
  document.addEventListener('visibilitychange', () => { if (document.visibilityState !== 'hidden') ask(); });

  // ---- writing -------------------------------------------------------------------
  function drawChosen() {
    $id('chat-chosen').replaceChildren(...S.links.map((k) => {
      const chip = make('div', 'ch-link');
      const x = make('button', 'icon-btn', '✕');
      x.type = 'button';
      x.setAttribute('aria-label', `Take out ${k.label}`);
      x.addEventListener('click', () => { S.links = S.links.filter((o) => o !== k); drawChosen(); });
      chip.append(linkInside(k), x);
      return chip;
    }));
    const photos = S.files.filter((f) => f.preview && !f.wrong).length;
    if (!photos) S.once = false;
    const one = $id('chat-once');
    one.hidden = !photos;
    one.setAttribute('aria-pressed', S.once);
    $id('chat-once-text').textContent = S.once ? `${photos > 1 ? 'Each photo' : 'The photo'} can be viewed once, then it is erased` : 'View Once';
    drawBefore();
    drawButton();
  }

  // ---- files about to be sent: the whole window, each file shown as it is -------------
  const open = $id('chat-open');
  const before = $id('chat-before');
  const stage = $id('chat-stage');
  const strip = $id('chat-strip');
  let inView = null;
  function drawBefore() {
    const on = S.files.length > 0;
    if (on === before.hidden) {
      before.hidden = !on;
      open.classList.toggle('has-files', on);
      document.querySelectorAll('.topbar, .ch-side, .m-bottombar').forEach((n) => { n.inert = on; });
      box.placeholder = on ? 'Add a caption' : 'Write a message';
      fit();
    }
    if (!on) { inView = null; stage.replaceChildren(); strip.replaceChildren(); return; }
    const old = inView;
    if (!S.files.includes(inView)) [inView] = S.files;
    for (const f of S.files) if (!f.slide) dressFile(f);
    const plus = strip.querySelector('.ch-thumb-add') || addButton();
    fill(stage, S.files.map((f) => f.slide));
    fill(strip, [...S.files.map((f) => f.thumb), plus]);
    if (inView !== old) lookAt(inView, false); else drawInView();
  }
  function dressFile(f) {
    f.slide = make('div', 'ch-slide');
    f.over = new AbortController();
    f.thumb = make('div', 'ch-thumb');
    const pick = make('button');
    pick.type = 'button';
    pick.setAttribute('aria-label', `Show ${f.name}`);
    if (f.preview) pick.append(Object.assign(el('img'), { src: f.preview, alt: '' })); else pick.innerHTML = icon(fileIcon(f.name));
    pick.addEventListener('click', () => { lookAt(f); if (!TOUCH) box.focus(); });
    const x = make('button', 'ch-thumb-out', '✕');
    x.type = 'button';
    x.title = 'Take Out';
    x.setAttribute('aria-label', `Take out ${f.name}`);
    x.addEventListener('click', () => dropFile(f));
    f.thumb.append(pick, x);
  }
  function addButton() {
    const b = make('button', 'ch-thumb-add');
    b.type = 'button';
    b.title = 'Add';
    b.setAttribute('aria-label', 'Add more');
    b.innerHTML = icon('fa-plus');
    b.addEventListener('click', () => attachMenu(b));
    return b;
  }
  /** The name, size and state of the file in view, and its neighbours made ready. */
  function drawInView() {
    const at = S.files.indexOf(inView);
    if (at < 0) return;
    const f = inView;
    $id('chat-before-name').textContent = f.name;
    const says = $id('chat-before-size');
    says.classList.toggle('is-wrong', Boolean(f.wrong));
    says.textContent = f.wrong || [S.files.length > 1 ? `${at + 1} of ${S.files.length}` : '', weight(f.size), f.info,
      f.done ? '' : f.part < 1 ? `Uploading ${Math.round(f.part * 100)}%` : 'Checking…'].filter(Boolean).join(', ');
    S.files.forEach((o) => { o.thumb.classList.toggle('is-on', o === f); o.thumb.classList.toggle('is-wrong', Boolean(o.wrong)); });
    $id('chat-before-prev').hidden = at === 0;
    $id('chat-before-next').hidden = at === S.files.length - 1;
    for (const near of S.files.slice(Math.max(0, at - 1), at + 2)) {
      if (near.drawn) continue;
      near.drawn = true;
      FilePreview.draw(near.file, near.name, near.slide, { signal: near.over.signal, onInfo: (t) => { near.info = t; if (near === inView) drawInView(); } });
    }
  }
  function lookAt(f, glide = true) {
    inView = f;
    drawInView();
    stage.scrollTo({ left: f.slide.offsetLeft, behavior: glide ? 'smooth' : 'instant' });
    f.thumb.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  const step = (by) => { const f = S.files[S.files.indexOf(inView) + by]; if (f) lookAt(f); };
  let settling = 0;
  stage.addEventListener('scroll', () => {      // swept with a finger
    clearTimeout(settling);
    settling = setTimeout(() => {
      const f = S.files[Math.round(stage.scrollLeft / (stage.clientWidth || 1))];
      if (f && f !== inView) { inView = f; drawInView(); f.thumb.scrollIntoView({ block: 'nearest', inline: 'nearest' }); }
    }, 90);
  });
  new ResizeObserver(() => { if (inView) stage.scrollTo({ left: inView.slide.offsetLeft, behavior: 'instant' }); }).observe(stage);
  // Back to the caption, so that Enter sends.
  [['prev', -1], ['next', 1]].forEach(([id, by]) => $id(`chat-before-${id}`).addEventListener('click', () => { step(by); if (!TOUCH) box.focus(); }));
  const noFiles = () => { S.sending = false; wrong(''); [...S.files].forEach(dropFile); if (!TOUCH) box.focus(); };
  $id('chat-before-close').addEventListener('click', noFiles);
  document.addEventListener('keydown', (e) => {
    if (before.hidden || e.defaultPrevented || e.isComposing || document.querySelector('.app-dialog, .ch-menu')) return;
    if (e.key === 'Escape') noFiles();
    const by = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (by && !e.altKey && !(e.target === box && box.value) && !e.target.closest?.('audio, video')) { e.preventDefault(); step(by); }
  });

  /** Take files along: each goes up at once and is only seen when the message is sent. */
  function addFiles(files) {
    if (!files.length || S.editing || $id('chat-write').hidden || !key()) return;
    wrong('');
    let first = null;
    for (const file of files) {
      const name = file.name || 'Picture.png';
      const why = !isCaseFile(name) ? `“${name}” cannot be sent. This kind of file is not accepted.`
        : file.size > LARGEST ? `“${name}” is over ${weight(LARGEST).replace('.0', '')}. Put it in the case on the Files page, and link it here.`
          : !file.size ? `“${name}” is empty.`
            : S.files.length >= MOST_FILES ? `A message can have up to ${MOST_FILES} files.` : '';
      if (why) { wrong(why); continue; }
      const f = { file, name, size: file.size, part: 0, done: null, wrong: '', stop: new AbortController() };
      if (FilePreview.kindOf(name) === 'picture') f.preview = URL.createObjectURL(file);
      first ||= f;
      S.files = [...S.files, f];
      upload(file, f).then(() => { drawChosen(); if (S.sending) sendNow(); });
    }
    drawChosen();
    if (first) lookAt(first, false);
    if (!TOUCH) box.focus();
  }
  async function upload(file, f, seconds = null) {
    const data = new FormData();
    data.append('file', file, f.name);
    if (seconds !== null) data.append('seconds', seconds);
    const r = await uploadWithProgress('/api/chat/upload', data, (part) => {
      f.part = part;
      if (f === inView) drawInView();
    }, f.stop?.signal);
    if (r.ok && r.data?.ok) f.done = r.data.file;
    else f.wrong = r.data?.msg || 'This could not be sent. Take it out and try again.';
  }
  $id('chat-once').addEventListener('click', () => { S.once = !S.once; drawChosen(); if (!TOUCH) box.focus(); });
  /** Its preview is over: sent, or taken out. */
  function letGo(f) {
    f.over?.abort();
    if (f.preview) URL.revokeObjectURL(f.preview);
  }
  function dropFile(f) {
    f.stop.abort();
    if (f.done) send(`/api/chat/file/${f.done.id}`, undefined, 'DELETE').catch(() => {});
    letGo(f);
    const at = S.files.indexOf(f);
    S.files = S.files.filter((o) => o !== f);
    if (f === inView && S.files.length) { inView = S.files[Math.min(at, S.files.length - 1)]; drawChosen(); lookAt(inView, false); } else drawChosen();
  }

  function drawReply() {
    const at = $id('chat-replying');
    at.hidden = !S.reply;
    if (!S.reply) { at.replaceChildren(); return; }
    const m = S.reply;
    const text = make('div', 'ch-quote');
    text.append(make('b', '', m.mine ? 'You' : m.by),
      make('span', '', m.body || m.links[0]?.label || { voice: 'Voice message', picture: 'Photo', once: 'Photo' }[m.files[0]?.kind] || m.files[0]?.name || ''));
    const x = make('button', 'ch-round', '✕');
    x.type = 'button';
    x.setAttribute('aria-label', 'Do not reply to this');
    x.addEventListener('click', () => { S.reply = null; drawReply(); });
    at.replaceChildren(text, x);
  }
  function startReply(m) {
    stopEdit();
    S.reply = m;
    drawReply();
    box.focus();
  }

  let line = Promise.resolve();                 // one after the other, so they arrive in order
  function sendNow() {
    const text = box.value.trim();
    if (S.editing) return saveEdit(text);
    if (!text && !S.links.length && !S.files.length) return undefined;
    S.sending = false;
    if (S.files.some((f) => f.wrong)) { wrong('Take out the file that could not be sent.'); return undefined; }
    if (S.files.some((f) => !f.done)) {         // goes by itself when the last file is up
      S.sending = true;
      wrong('');
      drawButton();
      return undefined;
    }
    const from = { text: box.value, links: S.links, files: S.files, once: S.once, reply: S.reply };
    setDraft();
    return post(text, from);
  }

  function post(text, draft) {
    const from = { chat: S.chat, to: S.to, key: key(), opened: S.opened };
    drafts.delete(from.key);
    wrong('');
    line = line.then(async () => {
      try {
        // Written to for the first time a moment ago: it is a chat by now.
        const chat = from.chat || S.chats.find((c) => c.kind === 'direct' && c.people.some((p) => p.id === from.to))?.id;
        const got = await send('/api/chat/send', {
          ...(chat ? { chat } : { to: from.to }), body: text,
          links: draft.links.map(({ kind, rel, event_id }) => ({ kind, rel, event_id })),
          files: draft.files.map((f) => f.done.id),
          ...(draft.once && draft.files.some((f) => f.done.kind === 'picture') ? { once: true } : {}),
          ...(draft.reply ? { reply_to: draft.reply.id } : {}),
        });
        if (!from.chat && !chatOf(got.chat)) {
          S.chats = (await load('/api/chat/updates')).chats;
          if (S.opened === from.opened) {
            Object.assign(S, { chat: got.chat, to: null, ready: true, rev: 0 });
            history.replaceState({}, '', `/chat?chat=${got.chat}`);
          }
        }
        draft.files.forEach(letGo);
        if (S.chat === got.chat) {
          S.msgs.set(got.message.id, got.message);
          S.fresh = null;
          drawHead();
          drawMessages();
          toBottom();
        }
        ask();
      } catch (err) {                           // what was typed is never lost
        if (key() === from.key) {
          setDraft({ text: [draft.text, box.value].filter((t) => t.trim()).join('\n'), links: [...draft.links, ...S.links], files: [...draft.files, ...S.files], once: draft.once || S.once, reply: draft.reply || S.reply });
          wrong(`Not sent. ${err.message}`);
        } else drafts.set(from.key, draft);
      }
    });
    return line;
  }
  $id('chat-write').addEventListener('submit', (e) => {
    e.preventDefault();
    if (does === 'Record a Voice Message') startVoice(); else sendNow();
  });
  box.addEventListener('input', () => { fit(); drawButton(); });
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && (S.editing || S.reply)) { e.preventDefault(); if (S.editing) stopEdit(); else { S.reply = null; drawReply(); } }
    if (e.key !== 'Enter' || e.shiftKey || e.isComposing || TOUCH) return;
    e.preventDefault();
    sendNow();
  });

  /** The round button: send, save, or, when there is nothing to send, the microphone. */
  const VOICE = [['audio/webm;codecs=opus', 'webm'], ['audio/mp4', 'm4a'], ['audio/ogg;codecs=opus', 'ogg']]
    .find(([type]) => navigator.mediaDevices?.getUserMedia && window.MediaRecorder?.isTypeSupported(type));
  let does = '';
  function drawButton() {
    const empty = !box.value.trim() && !S.links.length && !S.files.length;
    const now = S.editing ? 'Save' : S.sending ? 'Sending' : empty && VOICE ? 'Record a Voice Message' : 'Send';
    if (now === does) return;
    does = now;
    const b = $id('chat-send');
    b.innerHTML = icon({ Save: 'fa-check', Send: 'fa-paper-plane', Sending: 'fa-spinner fa-spin' }[now] || 'fa-microphone');
    b.title = now;
    b.setAttribute('aria-label', now);
  }
  function startEdit(m) {
    stopEdit();
    keepDraft();
    S.editing = m;
    setDraft({ text: m.body });
    $id('chat-editing').hidden = false;
    drawButton();
    $id('chat-attach').hidden = true;
    box.focus();
    box.setSelectionRange(m.body.length, m.body.length);
  }
  function stopEdit() {
    if (!S.editing) return;
    S.editing = null;
    $id('chat-editing').hidden = true;
    $id('chat-attach').hidden = false;
    wrong('');
    setDraft(drafts.get(key()));
  }
  $id('chat-edit-stop').addEventListener('click', stopEdit);
  async function saveEdit(text) {
    const m = S.editing;
    try {
      const got = await send(`/api/chat/message/${m.id}`, { body: text }, 'PUT');
      if (S.editing !== m) return;
      S.msgs.set(m.id, got.message);
      stopEdit();
      drawMessages();
    } catch (err) { wrong(err.message); }
  }
  async function remove(m) {
    const ok = await openConfirm(m.mine ? 'Delete this message for everyone? This cannot be undone.' : 'Delete this reminder? This cannot be undone.');
    if (!ok) return;
    if (S.editing?.id === m.id) stopEdit();
    try {
      await send(`/api/chat/message/${m.id}`, undefined, 'DELETE');
      if (S.msgs.has(m.id)) S.msgs.set(m.id, { ...m, body: '', links: [], deleted: true });
      drawMessages();
      ask();
    } catch (err) { wrong(err.message); }
  }

  // ---- the windows ---------------------------------------------------------------
  function pickRow({ name, under, picture, onClick, tick = null }) {
    const r = make(tick ? 'label' : 'button', 'ch-pick-row');
    if (tick) r.append(tick); else r.type = 'button';
    if (picture) r.insertAdjacentHTML('beforeend', icon(picture));
    const text = make('span', '', name);
    if (under) text.append(make('small', '', under));
    r.append(text);
    if (onClick) r.addEventListener('click', onClick);
    return r;
  }
  const underName = (p) => [p.name === p.email ? '' : p.email, p.role === 'intern' ? 'Intern' : ''].filter(Boolean).join(', ');
  const getPeople = async () => { S.people = (await load('/api/chat/people')).people; };

  function searchBox(label, onType) {
    const i = Object.assign(make('input', 'ch-box'), { type: 'search', placeholder: label, autocomplete: 'off' });
    i.setAttribute('aria-label', label);
    i.addEventListener('input', () => onType(i.value.trim().toLowerCase()));
    return i;
  }

  $id('chat-new').addEventListener('click', async () => {
    try { await getPeople(); } catch (err) { showClientFlash(err.message, 'error'); return; }
    const body = make('div', 'ch-pick');
    const list = make('div', 'ch-pick-list');
    const draw = (typed = '') => {
      const found = S.people.filter((p) => `${p.name} ${p.email}`.toLowerCase().includes(typed));
      list.replaceChildren(...found.map((p) => pickRow({ name: p.name, under: underName(p), onClick: () => dlg.close(p.id) })));
      if (!found.length) list.append(make('p', 'ch-empty', S.people.length ? 'Nobody was found.' : 'Nobody else has an account yet.'));
    };
    const find = searchBox('Search people', draw);
    find.addEventListener('keydown', (e) => { if (e.key === 'Enter') list.querySelector('button')?.click(); });
    body.append(find, list);
    draw();
    const dlg = openDialog({ title: 'New Chat', body });
    find.focus();
    const to = await dlg.done;
    if (to) openChat({ to });
  });

  /** Make a group, or change *chat*. */
  async function groupWindow(chat = null) {
    try { await getPeople(); } catch (err) { showClientFlash(err.message, 'error'); return; }
    const inside = new Set((chat?.people || []).map((p) => p.id));
    const body = make('div', 'ch-pick');
    const name = Object.assign(make('input', 'ch-box'), { type: 'text', maxLength: 80, placeholder: 'Name of the group', value: chat?.name || '', autocomplete: 'off' });
    name.setAttribute('aria-label', 'Name of the group');
    const list = make('div', 'ch-pick-list');
    list.append(...S.people.map((p) => {
      const tick = Object.assign(el('input'), { type: 'checkbox', checked: inside.has(p.id) });
      tick.addEventListener('change', () => (tick.checked ? inside.add(p.id) : inside.delete(p.id)));
      return pickRow({ name: p.name, under: underName(p), tick });
    }));
    const bad = make('p', 'ct-wrong');
    bad.hidden = true;
    body.append(name, list, bad);
    const run = (work) => async (b) => {
      b.disabled = true;
      try { dlg.close(await work()); } catch (err) { bad.textContent = err.message; bad.hidden = false; b.disabled = false; }
    };
    const dlg = openDialog({
      title: chat ? 'Edit Group' : 'New Group',
      body,
      actions: [
        ...(chat ? [{ label: 'Leave Group', cls: 'btn-ghost ct-delete', onClick: () => dlg.close('leave') }] : []),
        { label: 'Cancel', value: null },
        { label: chat ? 'Save' : 'Make Group', cls: 'btn-primary', onClick: run(() => {
          const people = S.people.map((p) => p.id).filter((id) => inside.has(id));
          return send(chat ? `/api/chat/groups/${chat.id}` : '/api/chat/groups', { name: name.value, people }, chat ? 'PUT' : 'POST');
        }) },
      ],
    });
    name.focus();
    name.addEventListener('keydown', (e) => { if (e.key === 'Enter') dlg.buttons.at(-1).click(); });
    const done = await dlg.done;
    if (done === 'leave') { leave(chat); return; }
    if (!done) return;
    await ask();
    if (!chat) {
      S.chats = (await load('/api/chat/updates')).chats;
      openChat({ chat: done.chat });
    }
  }
  async function leave(chat) {
    if (!await openConfirm(`Leave “${chat.name}”? You will not be able to read it any more.`, 'Leave Group')) return;
    try {
      await send(`/api/chat/groups/${chat.id}`, undefined, 'DELETE');
      drafts.delete(`chat ${chat.id}`);
      S.chats = S.chats.filter((c) => c.id !== chat.id);
      openChat({});
    } catch (err) { wrong(err.message); }
  }
  $id('chat-new-group')?.addEventListener('click', () => groupWindow());
  $id('chat-group').addEventListener('click', () => (INTERN ? leave(chatOf(S.chat)) : groupWindow(chatOf(S.chat))));
  $id('chat-back').addEventListener('click', () => openChat({}));

  /** Choose a case, then the case itself, one of its hearings or a file. */
  async function linkWindow() {
    const body = make('div', 'ch-pick');
    const list = make('div', 'ch-pick-list');
    let turn = 0;
    const say = (text) => list.replaceChildren(make('p', 'ch-empty', text));
    const trying = (work) => async (...given) => {
      const mine = ++turn;
      try {
        const rows = await work(...given);
        if (mine === turn && rows) { list.replaceChildren(...rows); list.scrollTop = 0; }
      } catch (err) { if (mine === turn) say(err.message); }
    };
    const caseRow = (c, under) => pickRow({ name: c.case, under, picture: 'fa-briefcase', onClick: () => inCase(c) });
    const find = searchBox('Search your cases', trying(async (typed) => {
      if (!typed) {
        const next = (await load('/api/hearings/next?limit=30')).hearings;
        const caseOf = (h) => `${h.case_year}/${h.case_month}/${h.case_name}`;
        const once = next.filter((h, i) => next.findIndex((o) => caseOf(o) === caseOf(h)) === i);
        if (!once.length) return [make('p', 'ch-empty', 'Type the name or number of a case.')];
        return [make('h4', '', 'Next Hearings'), ...once.slice(0, 8).map((h) => caseRow({ year: h.case_year, month: h.case_month, case: h.case_name }, Court.listed(h)))];
      }
      const found = (await load(`/api/cases/search?${new URLSearchParams({ q: typed })}`)).cases.slice(0, 40);
      return found.length ? found.map((c) => caseRow(c, [`${c.month} ${c.year}`, c.found].filter(Boolean).join(', '))) : [make('p', 'ch-empty', 'No case was found.')];
    }));
    const inCase = trying(async (c, path = `${c.year}/${c.month}/${c.case}`, all = false) => {
      const top = `${c.year}/${c.month}/${c.case}`;
      const back = pickRow({ name: path === top ? 'All Cases' : 'Back', picture: 'fa-arrow-left',
        onClick: () => (path === top ? find.dispatchEvent(new Event('input')) : inCase(c, path.slice(0, path.lastIndexOf('/')))) });
      const inside = await load(`/api/files/list?${new URLSearchParams({ path })}`);
      const files = [
        ...inside.dirs.map((d) => pickRow({ name: d.name, picture: 'fa-folder', onClick: () => inCase(c, d.rel) })),
        ...inside.files.map((f) => pickRow({ name: f.name, picture: fileIcon(f.name), onClick: () => dlg.close({ ...c, kind: 'file', rel: f.rel, label: f.name }) })),
      ];
      if (path !== top) return [back, make('h4', '', path.slice(top.length + 1).replaceAll('/', ', ')), ...(files.length ? files : [make('p', 'ch-empty', 'This folder is empty.')])];
      const { hearings } = await load(`/api/case?${Court.query(c)}`);
      const shown = all ? hearings : hearings.slice(0, 4);
      return [back,
        pickRow({ name: c.case, under: 'The case itself', picture: 'fa-briefcase', onClick: () => dlg.close({ ...c, kind: 'case', rel: top, label: c.case }) }),
        ...(shown.length ? [make('h4', '', 'Hearings')] : []),
        ...shown.map((h) => pickRow({ name: Court.listed(h), under: h.purpose || h.outcome || '', picture: 'fa-gavel', onClick: () => dlg.close({ ...c, ...h, kind: 'hearing', rel: top, event_id: h.id, label: c.case }) })),
        ...(shown.length < hearings.length ? [pickRow({ name: `Show All ${hearings.length} Hearings`, picture: 'fa-chevron-down', onClick: () => inCase(c, path, true) })] : []),
        ...(files.length ? [make('h4', '', 'Files'), ...files] : []),
      ];
    });
    body.append(find, list);
    const dlg = openDialog({ title: 'Link a Case, Hearing or File', body, wide: true });
    say('Loading…');
    find.dispatchEvent(new Event('input'));
    find.focus();
    const got = await dlg.done;
    if (!got) return;
    if (!S.links.some((k) => k.kind === got.kind && k.rel === got.rel && k.event_id === got.event_id)) S.links = [...S.links, got];
    drawChosen();
    box.focus();
  }

  $id('chat-file').accept = CASE_FILE_ACCEPT;
  ['chat-file', 'chat-photo'].forEach((id) => $id(id).addEventListener('change', (e) => { addFiles([...e.target.files]); e.target.value = ''; }));
  function attachMenu(by) {
    menu(by, [['Photo', 'fa-image', () => $id('chat-photo').click()], ['File', 'fa-file-lines', () => $id('chat-file').click()],
      ...(INTERN ? [] : [['Case, Hearing or Case File', 'fa-link', linkWindow]])]);
  }
  $id('chat-attach').addEventListener('click', (e) => attachMenu(e.currentTarget));
  document.addEventListener('paste', (e) => {
    const files = [...(e.clipboardData?.files || [])];
    if (!files.length || !(e.target === document.body || open.contains(e.target))) return;
    e.preventDefault();
    addFiles(files);
  });
  const carries = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
  ['dragenter', 'dragover'].forEach((t) => window.addEventListener(t, (e) => {
    if (!carries(e)) return;
    e.preventDefault();                         // dropped beside it, the browser would leave the page
    const here = open.contains(e.target) && !S.editing && !$id('chat-write').hidden;
    e.dataTransfer.dropEffect = here ? 'copy' : 'none';
    open.classList.toggle('is-dropping', here);
  }));
  window.addEventListener('dragleave', (e) => { if (!e.relatedTarget) open.classList.remove('is-dropping'); });
  window.addEventListener('drop', (e) => {
    if (!carries(e)) return;
    e.preventDefault();
    const here = open.classList.contains('is-dropping');
    open.classList.remove('is-dropping');
    if (here) addFiles([...e.dataTransfer.files]);
  });

  // ---- voice messages --------------------------------------------------------------
  let voice = null;
  /** The sound as it comes in, newest at the right.  Returns how to end it. */
  function listen(stream) {
    const canvas = $id('chat-wave');
    const pen = canvas.getContext('2d');
    const EVERY = 55;                           // ms for one bar
    let ear;
    try { ear = new AudioContext(); } catch { return () => {}; }
    ear.resume().catch(() => {});
    const hear = ear.createAnalyser();
    hear.fftSize = 2048;
    ear.createMediaStreamSource(stream).connect(hear);
    const now = new Float32Array(hear.fftSize);
    const bars = [];
    const began = performance.now();
    let last = began;
    let loud = 0;
    let any = false;
    let said = false;
    let frame = requestAnimationFrame(function draw(at) {
      frame = requestAnimationFrame(draw);
      hear.getFloatTimeDomainData(now);
      loud = Math.max(loud, Math.sqrt(now.reduce((s, v) => s + v * v, 0) / now.length));
      if (at - last > 1000) last = at - EVERY;  // the page was hidden meanwhile
      while (at - last >= EVERY) { bars.unshift(loud); last += EVERY; loud = 0; }
      any ||= bars[0] > 0.002;
      if (any ? said : !said && at - began > 3000) { said = !any; wrong(said ? 'No sound is reaching the microphone.' : ''); }
      const sharp = window.devicePixelRatio || 1;
      const [w, h] = [canvas.clientWidth, canvas.clientHeight];
      if (canvas.width !== Math.round(w * sharp) || canvas.height !== Math.round(h * sharp)) Object.assign(canvas, { width: Math.round(w * sharp), height: Math.round(h * sharp) });
      pen.setTransform(sharp, 0, 0, sharp, 0, 0);
      pen.clearRect(0, 0, w, h);
      pen.fillStyle = getComputedStyle(canvas).color;
      const fits = Math.ceil(w / 5) + 2;
      bars.length = Math.min(bars.length, fits);
      const on = Math.max(0, (at - last) / EVERY) * 5;
      for (let i = 0; i < fits; i += 1) {
        const tall = Math.max(3, Math.min(1, ((bars[i] || 0) * 6) ** 0.6) * h);
        pen.fillRect(w - 3 - on - i * 5, (h - tall) / 2, 3, tall);
      }
    });
    return () => { cancelAnimationFrame(frame); ear.close().catch(() => {}); };
  }
  async function startVoice() {
    if (voice) return;
    const mine = { parts: [], began: 0 };
    voice = mine;
    wrong('');
    try {
      mine.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      voice = null;
      wrong(err.name === 'NotFoundError' ? 'No microphone was found.' : 'The microphone is blocked. Allow it for this site in the browser, then try again.');
      return;
    }
    if (voice !== mine) { mine.stream.getTracks().forEach((t) => t.stop()); return; }       // another chat was opened
    mine.recorder = new MediaRecorder(mine.stream, { mimeType: VOICE[0] });
    mine.recorder.addEventListener('dataavailable', (e) => mine.parts.push(e.data));
    mine.recorder.start();
    mine.began = Date.now();
    $id('chat-row').hidden = true;
    $id('chat-recording').hidden = false;
    mine.deaf = listen(mine.stream);
    const show = () => {
      const n = (Date.now() - mine.began) / 1000;
      $id('chat-voice-time').textContent = minutes(n);
      if (n >= LONGEST_VOICE) sendVoice();
    };
    show();
    mine.timer = setInterval(show, 250);
    $id('chat-voice-send').focus();
  }
  /** Stop recording; resolves with the recording, or null when nothing was. */
  function stopVoice() {
    const v = voice;
    voice = null;
    if (!v?.recorder) return Promise.resolve(null);
    clearInterval(v.timer);
    v.deaf();
    wrong('');
    $id('chat-row').hidden = false;
    $id('chat-recording').hidden = true;
    return new Promise((resolve) => {
      v.recorder.addEventListener('stop', () => {
        v.stream.getTracks().forEach((t) => t.stop());
        resolve({ file: new Blob(v.parts, { type: VOICE[0].split(';')[0] }), seconds: Math.max(1, v.length) });
      });
      v.length = Math.round((Date.now() - v.began) / 100) / 10;
      v.recorder.stop();
    });
  }
  async function sendVoice() {
    const reply = S.reply;
    const where = key();
    const got = await stopVoice();
    if (!got) return;
    const f = { name: `Voice message.${VOICE[1]}`, size: got.file.size };
    $id('chat-send').disabled = true;
    await upload(got.file, f, got.seconds);
    $id('chat-send').disabled = false;
    if (f.wrong) { wrong(f.wrong); return; }
    if (key() !== where) return;                // left meanwhile: not sent to somebody else
    S.reply = null;
    drawReply();
    post('', { text: '', links: [], files: [f], reply });
  }
  $id('chat-voice-drop').addEventListener('click', () => { stopVoice(); box.focus(); });
  $id('chat-voice-send').addEventListener('click', sendVoice);

  // ---- a message as a to-do --------------------------------------------------------
  function todoWindow(m) {
    const grid = Court.newGrid();
    const c = chatOf(S.chat);
    // The case it is about is most likely the last one that was linked.
    const near = [...S.msgs.values()].filter((o) => o.id <= m.id).sort((a, b) => b.id - a.id)
      .map((o) => o.todo || o.links.find((k) => !k.gone)).find(Boolean);
    const inCase = Court.caseBox(near ? { year: near.year, month: near.month, case: near.case } : null);
    const due = Court.dateBox('');
    const who = el('select');
    const everyone = [{ id: ME, name: 'Me' }, ...S.people];
    who.append(new Option('Nobody in particular', ''), ...everyone.map((p) => new Option(everyone.filter((o) => o.name === p.name).length > 1 ? `${p.name}, ${p.email}` : p.name, p.id)));
    who.value = m.mine ? (c?.kind === 'direct' ? c.people[0]?.id || '' : '') : ME;
    const what = Court.field('what', 'What Has To Be Done', { value: m.body.replace(/\s+/g, ' ').trim().slice(0, 300), maxLength: 300 }, true);
    grid.append(what, Court.field('', 'Case', inCase.node, true), Court.field('', 'By Whom', who), Court.field('', 'By When', due.node));
    return Court.formDialog('Make To-Do', grid, async () => {
      const picked = inCase.get();
      if (!picked) throw new Error('Choose the case.');
      await send(`/api/chat/message/${m.id}/todo`, {
        what: what.querySelector('input').value, who: Number(who.value) || null, due: due.get(), year: picked.year, month: picked.month, case: picked.case,
      });
      ask();
    }, { ready: [due] });
  }

  // ---- a file kept in the case too --------------------------------------------------
  const formModal = $id('files-form');
  const closeForm = () => { formModal.hidden = true; $id('form-host').innerHTML = ''; };
  $id('files-form-close').addEventListener('click', closeForm);
  /** The Manage Case form, as everywhere else, with the files already in it. */
  async function saveInCase(files) {
    let got;
    try {
      got = await Promise.all(files.map(async (f) => {
        const r = await fetch(sentUrl(f));
        if (!r.ok) throw new Error('That file could not be opened.');
        return new File([await r.blob()], f.name);
      }));
    } catch (err) { wrong(err.message); return; }
    $id('files-form-title').textContent = 'Save in Case';
    formModal.hidden = false;
    manageCaseForm({ files: got, onUploaded: ({ count }) => { closeForm(); showClientFlash(count ? 'Saved in the case.' : 'Nothing was saved.', count ? 'success' : 'info'); } });
  }

  // ---- phones: the keyboard takes its room from the page, not from what is typed ----
  const view = window.visualViewport;
  if (TOUCH && view) {
    view.addEventListener('resize', () => {
      const typing = view.height < window.innerHeight - 120 && document.activeElement === box;
      document.body.classList.toggle('is-typing', typing);
      document.body.style.height = typing ? `${view.height}px` : '';
      if (typing) window.scrollTo(0, 0);
    });
  }

  // ---- begin ---------------------------------------------------------------------
  const fromUrl = () => {
    const p = new URLSearchParams(location.search);
    return { chat: Number(p.get('chat')) || null, to: Number(p.get('to')) || null, message: Number(p.get('message')) || null };
  };
  window.addEventListener('popstate', () => {
    if (S.files.length) {                       // Back leaves the files, not the chat
      noFiles();
      history.pushState({}, '', S.chat ? `/chat?chat=${S.chat}` : `/chat?to=${S.to}`);
    } else openChat(fromUrl(), { push: false });
  });
  (async () => {
    try {
      const [got] = await Promise.all([load('/api/chat/updates?here=1'), getPeople()]);
      S.chats = got.chats;
      S.ready = true;
      count();
      await openChat(fromUrl(), { push: false });
    } catch (err) {
      $id('chat-list').replaceChildren(make('p', 'ch-empty', err.message));
    }
    timer = setTimeout(ask, ASK_EVERY);
  })();
}());
