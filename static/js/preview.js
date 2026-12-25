/* A file shown whole before it is sent.  It is read here, from the file itself;
 * nothing is asked of the server.  What a file holds is only ever set as text or
 * drawn, never as markup, since anyone may have made it.
 *
 *   FilePreview.draw(file, name, host, { signal, onInfo })
 */
const FilePreview = (() => {
  'use strict';

  const PDFJS = new URL('../bento/pdfjs-viewer/', document.currentScript.src).href;
  const LARGEST_XML = 24 * 1024 * 1024;         // a small Word file can unpack to gigabytes
  const LONGEST_TEXT = 300 * 1024;
  const MOST_PIXELS = 8e6;
  const MOST_PAGES = 3000;                      // a PDF can claim any number of them
  const el = (tag, cls = '', text = '') => Object.assign(document.createElement(tag), { className: cls, textContent: text });
  const kinds = {
    picture: ['png', 'jpg', 'jpeg', 'gif', 'webp'], pdf: ['pdf'], word: ['docx'], text: ['txt', 'json', 'csv'],
    film: ['mp4', 'm4v', 'mov', 'webm'], sound: ['mp3', 'aac', 'wav', 'ogg', 'opus', 'flac', 'm4a'],
  };
  const kindOf = (name) => {
    const ext = name.split('.').pop().toLowerCase();
    return Object.keys(kinds).find((k) => kinds[k].includes(ext)) || '';
  };

  function media(tag, file, signal) {
    const url = URL.createObjectURL(file);
    signal.addEventListener('abort', () => URL.revokeObjectURL(url));
    const node = Object.assign(el(tag, 'pv-media'), { src: url });
    return node;
  }
  const loaded = (node, event) => new Promise((yes, no) => {
    node.addEventListener(event, yes, { once: true });
    node.addEventListener('error', () => no(new Error()), { once: true });
  });

  // ---- PDF ---------------------------------------------------------------------
  let engine = null;
  function pdfjs() {
    engine ||= import(`${PDFJS}pdf.mjs`).then((lib) => {
      lib.GlobalWorkerOptions.workerSrc = `${PDFJS}pdf.worker.mjs`;
      return lib;
    });
    engine.catch(() => { engine = null; });
    return engine;
  }

  async function pdf(file, host, signal, onInfo) {
    const lib = await pdfjs();
    const data = await file.arrayBuffer();
    if (signal.aborted) return;
    const task = lib.getDocument({
      data, isEvalSupported: false, enableXfa: false, useSystemFonts: false, cMapUrl: `${PDFJS}cmaps/`, cMapPacked: true,
      standardFontDataUrl: `${PDFJS}standard_fonts/`, wasmUrl: `${PDFJS}wasm/`, iccUrl: `${PDFJS}iccs/`,
    });
    signal.addEventListener('abort', () => task.destroy());
    const doc = await task.promise;
    const first = (await doc.getPage(1)).getViewport({ scale: 1 });
    if (signal.aborted) return;
    onInfo(`${doc.numPages} ${doc.numPages === 1 ? 'page' : 'pages'}`);

    // Every page has its place at once; only those near the window are drawn.
    const pages = new Map();
    const near = new IntersectionObserver((seen) => seen.forEach((s) => {
      const p = pages.get(s.target);
      p.near = s.isIntersecting;
      if (p.near) paint(p); else clear(p);
    }), { root: host, rootMargin: '120% 0px' });
    signal.addEventListener('abort', () => near.disconnect());
    function clear(p) {
      p.job?.cancel();
      p.job = null;
      p.node.replaceChildren();
      p.drawn = false;
    }
    async function paint(p) {
      if (p.drawn) return;
      p.drawn = true;
      try {
        const page = await doc.getPage(p.number);
        const plain = page.getViewport({ scale: 1 });
        p.node.style.aspectRatio = `${plain.width} / ${plain.height}`;
        if (!p.near || signal.aborted) { p.drawn = false; return; }
        const sharp = (p.node.clientWidth / plain.width) * Math.min(window.devicePixelRatio || 1, 2);
        const scale = Math.min(sharp, Math.sqrt(MOST_PIXELS / (plain.width * plain.height)));
        const view = page.getViewport({ scale });
        const canvas = Object.assign(el('canvas'), { width: Math.max(1, Math.round(view.width)), height: Math.max(1, Math.round(view.height)) });
        p.job = page.render({ canvas, viewport: view });
        await p.job.promise;
        if (p.near) p.node.replaceChildren(canvas);
      } catch (err) {
        if (err?.name !== 'RenderingCancelledException' && !signal.aborted) p.node.replaceChildren(el('p', 'pv-note', 'This page cannot be shown.'));
      }
    }
    const nodes = Array.from({ length: Math.min(doc.numPages, MOST_PAGES) }, (_, i) => {
      const node = el('div', 'pv-page');
      node.style.aspectRatio = `${first.width} / ${first.height}`;
      node.setAttribute('role', 'img');
      node.setAttribute('aria-label', `Page ${i + 1}`);
      pages.set(node, { node, number: i + 1, near: false, drawn: false, job: null });
      return node;
    });
    host.replaceChildren(...nodes);
    nodes.forEach((n) => near.observe(n));
  }

  // ---- Word --------------------------------------------------------------------
  /** Reads named parts of a zip file, none of them beyond LARGEST_XML. */
  async function unzip(file) {
    const end = new DataView(await file.slice(Math.max(0, file.size - 65557)).arrayBuffer());
    let at = end.byteLength - 22;
    while (at >= 0 && end.getUint32(at, true) !== 0x06054b50) at -= 1;
    if (at < 0) throw new Error();
    const start = end.getUint32(at + 16, true);
    const list = new DataView(await file.slice(start, start + end.getUint32(at + 12, true)).arrayBuffer());
    const parts = new Map();
    for (let i = 0; i + 46 <= list.byteLength && list.getUint32(i, true) === 0x02014b50;) {
      const [n, extra, note] = [28, 30, 32].map((o) => list.getUint16(i + o, true));
      const name = new TextDecoder().decode(new Uint8Array(list.buffer, i + 46, n));
      parts.set(name, { how: list.getUint16(i + 10, true), size: list.getUint32(i + 20, true), at: list.getUint32(i + 42, true) });
      i += 46 + n + extra + note;
    }
    return async (name) => {
      const p = parts.get(name);
      if (!p) return null;
      const head = new DataView(await file.slice(p.at, p.at + 30).arrayBuffer());
      const from = p.at + 30 + head.getUint16(26, true) + head.getUint16(28, true);
      const packed = file.slice(from, from + p.size);
      if (p.how !== 0 && p.how !== 8) throw new Error();
      const reader = (p.how ? packed.stream().pipeThrough(new DecompressionStream('deflate-raw')) : packed.stream()).getReader();
      const got = [];
      let size = 0;
      for (let r = await reader.read(); !r.done; r = await reader.read()) {
        size += r.value.length;
        if (size > LARGEST_XML) { reader.cancel(); throw new Error(); }
        got.push(r.value);
      }
      return new DOMParser().parseFromString(await new Blob(got).text(), 'application/xml');
    };
  }

  const W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main';
  const child = (node, name) => (node ? [...node.children].find((c) => c.localName === name) : null) || null;
  const val = (node, name) => child(node, name)?.getAttributeNS(W, 'val') ?? null;
  const on = (node, name) => { const c = child(node, name); return c ? !['0', 'false', 'none', 'off'].includes(c.getAttributeNS(W, 'val')) : null; };
  const letters = (n) => String.fromCharCode(97 + ((n - 1) % 26)).repeat(Math.min(5, Math.ceil(n / 26)));
  const roman = (n) => [[1000, 'm'], [900, 'cm'], [500, 'd'], [400, 'cd'], [100, 'c'], [90, 'xc'], [50, 'l'], [40, 'xl'], [10, 'x'], [9, 'ix'], [5, 'v'], [4, 'iv'], [1, 'i']]
    .reduce((s, [v, t]) => { while (n >= v) { s += t; n -= v; } return s; }, '');
  const count = { decimal: String, lowerLetter: letters, upperLetter: (n) => letters(n).toUpperCase(), lowerRoman: roman, upperRoman: (n) => roman(n).toUpperCase(), decimalZero: (n) => String(n).padStart(2, '0') };

  /** The words, their weight and place, tables and numbering; not Word's page layout. */
  async function word(file, host, signal, onInfo) {
    const read = await unzip(file);
    const [text, looks, lists] = [await read('word/document.xml'), await read('word/styles.xml'), await read('word/numbering.xml')];
    const body = text?.getElementsByTagNameNS(W, 'body')[0];
    if (!body) throw new Error();
    if (signal.aborted) return;

    const styles = new Map([...(looks?.getElementsByTagNameNS(W, 'style') || [])].map((s) => [s.getAttributeNS(W, 'styleId'), s]));
    const usual = [...styles.values()].find((s) => s.getAttributeNS(W, 'type') === 'paragraph' && s.getAttributeNS(W, 'default') === '1');
    const chain = (id) => {
      const out = [];
      for (let s = styles.get(id); s && out.length < 20; s = styles.get(val(s, 'basedOn'))) out.push(s);
      return out;
    };
    const basic = child(child(looks?.documentElement, 'docDefaults'), 'rPrDefault');
    const runLook = (holders) => {
      const get = (f) => holders.map((h) => f(child(h, 'rPr'))).find((v) => v !== null);
      return { b: get((r) => on(r, 'b')), i: get((r) => on(r, 'i')), u: get((r) => on(r, 'u')), s: get((r) => on(r, 'strike')), caps: get((r) => on(r, 'caps')), size: Number(get((r) => val(r, 'sz'))) || 0, up: get((r) => val(r, 'vertAlign')), gone: get((r) => on(r, 'vanish')) };
    };

    const shapes = new Map([...(lists?.documentElement.children || [])].filter((n) => n.localName === 'abstractNum').map((n) => [n.getAttributeNS(W, 'abstractNumId'), n]));
    const nums = new Map([...(lists?.documentElement.children || [])].filter((n) => n.localName === 'num').map((n) => [n.getAttributeNS(W, 'numId'), val(n, 'abstractNumId')]));
    const counted = new Map();
    function number(props) {
      const holder = props.map((p) => child(p, 'numPr')).find((n) => n && val(n, 'numId') !== null);
      const shape = shapes.get(nums.get(holder && val(holder, 'numId')));
      if (!shape) return '';
      const level = Math.min(8, Number(val(holder, 'ilvl')) || 0);
      const levels = [...shape.children].filter((n) => n.localName === 'lvl');
      const of = (n) => levels.find((l) => Number(l.getAttributeNS(W, 'ilvl')) === n);
      const at = counted.get(shape) || counted.set(shape, []).get(shape);
      at[level] = (at[level] ?? (Number(val(of(level), 'start') ?? 1) - 1)) + 1;
      at.length = level + 1;
      if (val(of(level), 'numFmt') === 'bullet') return '•';
      return (val(of(level), 'lvlText') || '').replace(/%(\d)/g, (_, d) => {
        const n = at[d - 1] ?? Number(val(of(d - 1), 'start') ?? 1);
        return n < 1 ? String(n) : (count[val(of(d - 1), 'numFmt')] || String)(Math.min(n, 9999));
      });
    }

    let left = 20000;                           // paragraphs; beyond that the page would stand still
    function paragraph(p) {
      const props = child(p, 'pPr');
      const own = chain(val(props, 'pStyle'));
      if (!own.length && usual) own.push(usual);
      const all = [props, ...own.map((s) => child(s, 'pPr'))].filter(Boolean);
      const out = el('p');
      const side = all.map((x) => val(x, 'jc')).find((v) => v !== null);
      if (['center', 'right', 'end', 'both'].includes(side)) out.style.textAlign = { center: 'center', both: 'justify' }[side] || 'right';
      const inset = all.map((x) => child(x, 'ind')).find(Boolean);
      const wide = Number(inset?.getAttributeNS(W, 'left') ?? inset?.getAttributeNS(W, 'start')) || 0;
      if (wide > 0) out.style.marginLeft = `${Math.min(wide / 20, 220)}pt`;
      const mark = number(all);
      if (mark) out.append(`${mark}\u2002`);
      // Not inside a text box: Word keeps it twice, and it is not part of the line.
      const runs = (node) => [...node.children].flatMap((c) => (c.localName === 'r' ? [c] : ['hyperlink', 'ins', 'smartTag', 'sdt', 'sdtContent', 'fldSimple'].includes(c.localName) ? runs(c) : []));
      for (const r of runs(p)) {
        const look = runLook([r, ...chain(val(child(r, 'rPr'), 'rStyle')), ...own, basic].filter(Boolean));
        if (look.gone) continue;
        const words = [...r.children].map((c) => ({ t: c.textContent, tab: '\t', br: '\n', cr: '\n', noBreakHyphen: '-', drawing: '[picture] ', pict: '[picture] ' }[c.localName] || '')).join('');
        if (!words) continue;
        const span = el('span', '', look.caps ? words.toUpperCase() : words);
        if (look.b) span.style.fontWeight = '700';
        if (look.i) span.style.fontStyle = 'italic';
        if (look.u || look.s) span.style.textDecoration = [look.u && 'underline', look.s && 'line-through'].filter(Boolean).join(' ');
        if (look.up === 'superscript' || look.up === 'subscript') { span.style.verticalAlign = look.up.slice(0, look.up.startsWith('super') ? 5 : 3); span.style.fontSize = '.75em'; }
        else if (look.size) span.style.fontSize = `${Math.min(Math.max(look.size / 2, 6), 48)}pt`;
        out.append(span);
      }
      if (!out.childNodes.length) out.append(el('br'));
      return out;
    }
    function blocks(node, into, deep = 0) {
      for (const c of node.children) {
        if (left <= 0 || deep > 12) return;
        if (c.localName === 'p') { left -= 1; into.append(paragraph(c)); }
        else if (c.localName === 'sdt') blocks(child(c, 'sdtContent') || c, into, deep + 1);
        else if (c.localName === 'tbl') {
          const look = child(c, 'tblPr');
          const lines = [look, ...chain(val(look, 'tblStyle')).map((s) => child(s, 'tblPr'))].map((x) => child(x, 'tblBorders')).find(Boolean);
          const table = el('table', lines && [...lines.children].some((x) => !['nil', 'none'].includes(x.getAttributeNS(W, 'val'))) ? 'has-lines' : '');
          for (const tr of [...c.children].filter((x) => x.localName === 'tr')) {
            if (left <= 0) break;
            const row = table.insertRow();
            for (const tc of [...tr.children].filter((x) => x.localName === 'tc')) {
              left -= 1;
              const cell = row.insertCell();
              cell.colSpan = Math.min(Math.max(Number(val(child(tc, 'tcPr'), 'gridSpan')) || 1, 1), 60);
              blocks(tc, cell, deep + 1);
            }
          }
          into.append(table);
        }
      }
    }
    const page = el('div', 'pv-word');
    blocks(body, page);
    onInfo('Layout may differ');
    host.replaceChildren(page);
  }

  // ---- the rest ------------------------------------------------------------------
  async function draw(file, name, host, { signal, onInfo = () => {} }) {
    const kind = kindOf(name);
    host.replaceChildren(el('p', 'pv-note', 'Opening…'));
    try {
      if (kind === 'picture') {
        const img = Object.assign(media('img', file, signal), { alt: name, draggable: false });
        await loaded(img, 'load');
        if (!signal.aborted) host.replaceChildren(img);
      } else if (kind === 'pdf') await pdf(file, host, signal, onInfo);
      else if (kind === 'word') await word(file, host, signal, onInfo);
      else if (kind === 'text') {
        const text = await file.slice(0, LONGEST_TEXT).text();
        if (!signal.aborted) host.replaceChildren(el('pre', 'pv-text', text + (file.size > LONGEST_TEXT ? '\n…' : '')));
      } else if (kind === 'film' || kind === 'sound') {
        const node = Object.assign(media(kind === 'film' ? 'video' : 'audio', file, signal), { controls: true, preload: 'metadata' });
        const ready = loaded(node, 'loadedmetadata');
        host.replaceChildren(node);
        await ready;
      } else throw new Error();
    } catch (err) {
      if (signal.aborted) return;
      const note = err?.name === 'PasswordException' ? 'This PDF has a password, so it cannot be shown here.' : 'This file cannot be shown here.';
      host.replaceChildren(el('p', 'pv-note', `${note} It is sent as it is.`));
    }
  }

  return { draw, kindOf };
})();
