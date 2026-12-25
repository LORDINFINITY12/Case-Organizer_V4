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

  const S = {
    chats: [], people: [], ready: false,
    chat: null,                 // the open chat's number
    to: null,                   // or a person not written to before
    msgs: new Map(), more: false, rev: 0,
    fresh: null,                // the first message not read when it was opened
    mark: null,                 // a message arrived at from the search
    links: [], editing: null, opened: 0,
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
        under: `${m.mine ? 'You' : m.by}: ${around(m.body, words) || m.links.map((k) => k.label).join(', ')}`,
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
    box.append(...m.links.map(linkLine));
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
    line.append(box);
    if (!m.deleted && (m.mine || c?.kind === 'notices')) {
      const tools = make('div', 'ch-tools');
      const tool = (label, name, onClick) => {
        const b = make('button', 'ch-round');
        b.type = 'button';
        b.title = label;
        b.setAttribute('aria-label', label);
        b.innerHTML = icon(name);
        b.addEventListener('click', onClick);
        return b;
      };
      if (m.mine) tools.append(tool('Edit', 'fa-pen', () => startEdit(m)));
      tools.append(tool('Delete', 'fa-trash', () => remove(m)));
      line.append(tools);
      if (TOUCH) line.tabIndex = 0;             // a tap brings out the buttons
    }
    return line;
  }

  let drawn = '';
  function drawMessages() {
    const all = [...S.msgs.values()].sort((a, b) => a.id - b.id);
    const reads = chatOf(S.chat)?.people.map((p) => [p.name, p.active, p.read]);
    const now = JSON.stringify([S.chat, S.to, all, S.more, S.fresh, S.mark, reads, new Date().toDateString()]);
    if (now === drawn) return;
    drawn = now;
    const out = [];
    if (S.more) {
      const b = make('button', 'btn-ghost ct-small ch-more', 'Show Earlier Messages');
      b.type = 'button';
      b.addEventListener('click', () => earlier(b));
      out.push(b);
    }
    const newDay = (m, o) => !o || midnight(when(o.at)) !== midnight(when(m.at));
    const apart = (m, o) => newDay(m, o) || m.id === S.fresh || o.kind !== m.kind || o.by_id !== m.by_id || when(m.at) - when(o.at) > 300000;
    all.forEach((m, i) => {
      if (newDay(m, all[i - 1])) out.push(make('p', 'ch-day', dayName(when(m.at))));
      if (m.id === S.fresh) out.push(make('p', 'ch-day is-new', 'New Messages'));
      out.push(said(m, apart(m, all[i - 1]), !all[i + 1] || apart(all[i + 1], m)));
    });
    log.replaceChildren(...out);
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
  function setDraft({ text = '', links = [] } = {}) {
    box.value = text;
    S.links = links;
    drawChosen();
    fit();
  }
  function keepDraft() {
    if (!key() || S.editing) return;
    if (box.value.trim() || S.links.length) drafts.set(key(), { text: box.value, links: S.links }); else drafts.delete(key());
  }

  /** Open a chat, or a person not written to before; nothing closes it. */
  async function openChat({ chat = null, to = null, message = null } = {}, { push = true } = {}) {
    if (to) chat = S.chats.find((c) => c.kind === 'direct' && c.people.some((p) => p.id === to))?.id || null;
    if (chat && !chatOf(chat)) chat = null;
    if (chat || !S.people.some((p) => p.id === to)) to = null;
    stopEdit();
    keepDraft();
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
      const line = make('div', 'ch-link');
      const drop = make('button', 'icon-btn', '✕');
      drop.type = 'button';
      drop.setAttribute('aria-label', `Do not link ${k.label}`);
      drop.addEventListener('click', () => { S.links = S.links.filter((o) => o !== k); drawChosen(); });
      line.append(linkInside(k), drop);
      return line;
    }));
  }

  let line = Promise.resolve();                 // one after the other, so they arrive in order
  function sendNow() {
    const text = box.value.trim();
    if (S.editing) return saveEdit(text);
    if (!text && !S.links.length) return undefined;
    const from = { chat: S.chat, to: S.to, key: key(), links: S.links, text: box.value, opened: S.opened };
    setDraft();
    drafts.delete(from.key);
    wrong('');
    line = line.then(async () => {
      try {
        // Written to for the first time a moment ago: it is a chat by now.
        const chat = from.chat || S.chats.find((c) => c.kind === 'direct' && c.people.some((p) => p.id === from.to))?.id;
        const got = await send('/api/chat/send', {
          ...(chat ? { chat } : { to: from.to }), body: text,
          links: from.links.map(({ kind, rel, event_id }) => ({ kind, rel, event_id })),
        });
        if (!from.chat && !chatOf(got.chat)) {
          S.chats = (await load('/api/chat/updates')).chats;
          if (S.opened === from.opened) {
            Object.assign(S, { chat: got.chat, to: null, ready: true, rev: 0 });
            history.replaceState({}, '', `/chat?chat=${got.chat}`);
          }
        }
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
          setDraft({ text: [from.text, box.value].filter((t) => t.trim()).join('\n'), links: [...from.links, ...S.links] });
          wrong(`Not sent. ${err.message}`);
        } else drafts.set(from.key, { text: from.text, links: from.links });
      }
    });
    return line;
  }
  $id('chat-write').addEventListener('submit', (e) => { e.preventDefault(); sendNow(); });
  box.addEventListener('input', fit);
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && S.editing) stopEdit();
    if (e.key !== 'Enter' || e.shiftKey || e.isComposing || TOUCH) return;
    e.preventDefault();
    sendNow();
  });

  function sendButton(label, name) {
    const b = $id('chat-send');
    b.innerHTML = icon(name);
    b.title = label;
    b.setAttribute('aria-label', label);
  }
  function startEdit(m) {
    stopEdit();
    keepDraft();
    S.editing = m;
    setDraft({ text: m.body });
    $id('chat-editing').hidden = false;
    sendButton('Save', 'fa-check');
    if ($id('chat-link')) $id('chat-link').hidden = true;
    box.focus();
    box.setSelectionRange(m.body.length, m.body.length);
  }
  function stopEdit() {
    if (!S.editing) return;
    S.editing = null;
    $id('chat-editing').hidden = true;
    sendButton('Send', 'fa-paper-plane');
    if ($id('chat-link')) $id('chat-link').hidden = false;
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
  $id('chat-link')?.addEventListener('click', async () => {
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
  });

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
  window.addEventListener('popstate', () => openChat(fromUrl(), { push: false }));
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
