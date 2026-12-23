// Shared by the demo and the desk.
export const $ = id => document.getElementById(id);
export const el = (tag, props = {}, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids.filter(k => k != null)); return n; };
export const when = s => s ? new Date(s).toLocaleString([], {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'}) : '–';
export const LANG = {en: 'English', hinglish: 'Hinglish', hi: 'Hindi', ta: 'Tamil'};
export const REASON = {CUSTOMER_NOT_REACHABLE: 'Not reachable', ADDRESS_ISSUE: 'Address issue', FUTURE_DELIVERY_REQUESTED: 'Asked for later', COD_NOT_READY: 'Cash not ready', CUSTOMER_REFUSED: 'Refused'};

export async function api(path, body) {
  const r = await fetch('/api/' + path, body === undefined ? {} : {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify(body)});
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(typeof d.detail === 'string' ? d.detail : 'That did not work. Check the values and try again.'), {status: r.status});
  return d;
}

// Bars drawn from the idempotency key: same key, same barcode. For the eye, not for scanners.
export function barcode(key) {
  const NS = 'http://www.w3.org/2000/svg', svg = document.createElementNS(NS, 'svg');
  let x = 0, d = '';
  for (const c of key.slice(0, 40)) { const v = parseInt(c, 16), bar = 1 + (v & 3), gap = 1 + (v >> 2); d += `M${x} 0h${bar}v10h-${bar}z`; x += bar + gap; }
  svg.setAttribute('viewBox', `0 0 ${x} 10`); svg.setAttribute('preserveAspectRatio', 'none'); svg.setAttribute('aria-hidden', 'true');
  const p = document.createElementNS(NS, 'path'); p.setAttribute('d', d); svg.append(p); return svg;
}

const TITLE = {reattempt: 'Re-attempt booked', address: 'Address updated', 'payment-mode': 'Switched to prepaid', rto: 'Return to seller', 'opt-out': 'Messages stopped'};
export function label(card, awb) {
  const p = card.payload, day = p.date && new Date(p.date + 'T00:00').toLocaleDateString('en-IN', {weekday: 'short', day: 'numeric', month: 'short'});
  const head = card.action === 'reattempt' ? `${day}, ${p.slot}` : TITLE[card.action];
  const facts = el('dl'), fact = (k, v) => v && facts.append(el('dt', {textContent: k}), el('dd', {textContent: v}));
  if (card.desk) fact('Booked by', card.desk + ' at the desk'); else fact('Customer said', card.words.map(w => '“' + w + '”').join(' → '));
  fact('Agreed to', card.plan);
  if (card.action === 'address') fact('New address', [p.line1, p.landmark, p.city, p.pincode].filter(Boolean).join(', '));
  const tries = card.retries.length ? el('ol', {className: 'tries'}, ...card.retries.map((why, i) => el('li', {}, barcode(card.key), el('span', {className: 'lost', textContent: `Send ${i + 1}: ${/^\d+$/.test(why) ? 'TMS error ' + why : 'answer lost'}`}))),
    el('li', {}, barcode(card.key), el('span', {className: 'ok', textContent: `Send ${card.retries.length + 1}: same key, confirmed`}))) : null;
  return el('article', {className: 'label'}, el('div', {className: 'big'}, el('b', {textContent: head}), el('span', {textContent: (card.action === 'reattempt' ? TITLE.reattempt + '\n' : '') + awb, style: 'white-space:pre'})),
    facts, tries, el('div', {className: 'code'}, barcode(card.key), el('code', {textContent: 'Idempotency-Key ' + card.key})));
}
export function verdict(v) {
  const names = {reattempt: 'booking', address: 'address update', 'payment-mode': 'payment link', rto: 'return'};
  const say = Object.entries(v.counts).map(([a, c]) => `${c.in_tms} ${names[a]}${c.in_tms === 1 ? '' : 's'} (we sent ${c.sent})`).join(', ');
  return el('p', {className: 'verdict ' + (v.match ? 'good' : 'bad'), textContent: !say ? 'The TMS has no changes for this shipment.' : v.match ? `The TMS holds ${say}. No duplicates.` : `Counts differ. The TMS holds ${say}.`});
}

// Shows messages in the reader's language. The original stays one click away, and shows first while we wait.
export class Reader {
  constructor(select, post, key) {
    Object.assign(this, {select, post, key, items: new Map(), known: new Map(), asked: new Set(), tried: new Set(), room: ''});
    select.onchange = () => { try { localStorage.setItem(key, select.value); } catch {} for (const i of this.items.values()) i.original = false; this.asked.clear(); this.draw(); this.fetch(); };
  }
  languages(list) {
    const names = Object.entries(list || {}); if (this.select.options.length > 1 || !names.length) return;
    this.select.replaceChildren(el('option', {value: '', textContent: 'As written'}), ...names.map(([v, t]) => el('option', {value: v, textContent: t})));
    try { this.select.value = localStorage.getItem(this.key) || ''; } catch {} if (!this.select.value) this.select.value = '';
    this.select.parentNode.hidden = false;
  }
  reset(room) { this.items.clear(); if (room !== this.room) { this.room = room; this.known.clear(); this.asked.clear(); } }
  node(id, text) { const n = el('div', {className: 'said'}); this.items.set(id, {n, text, original: false}); this.show(id); return n; }
  draw() { for (const id of this.items.keys()) this.show(id); }
  show(id) {
    const item = this.items.get(id), lang = this.select.value, got = lang && this.known.get(lang + id), note = el('div', {className: 'tr'});
    const link = (t, fn) => el('button', {type: 'button', textContent: t, onclick: fn}), flip = () => { item.original = !item.original; this.show(id); };
    const body = el('span', {textContent: got?.text && !item.original ? got.text : item.text}); if (got?.text && !item.original && lang !== 'hinglish') body.lang = lang;
    if (!lang || got?.text === item.text) note.hidden = true;
    else if (!got) note.append('Translating…');
    else if (got.text) note.append(link(item.original ? 'Show translation' : 'Translated. Show original', flip));
    else if (got.private) note.append('Has an address, so it was not sent for translation');
    else note.append('Could not translate. ', link('Try again', () => { this.known.delete(lang + id); this.asked.delete(lang + id); this.show(id); this.fetch(); }));
    item.n.replaceChildren(body, note);
  }
  async fetch() {
    const lang = this.select.value, room = this.room; if (!lang) return;
    const ids = [...this.items.keys()].filter(i => !this.known.has(lang + i) && !this.asked.has(lang + i)).slice(-40); if (!ids.length) return;
    ids.forEach(i => this.asked.add(lang + i));
    let d; try { d = await this.post({lang, ids}); } catch { d = {text: {}, private: [], failed: ids}; }
    if (room !== this.room) return;
    for (const i of ids) { this.known.set(lang + i, d.text[i] ? {text: d.text[i]} : {private: d.private.includes(i)}); this.asked.delete(lang + i); if (this.items.has(i) && lang === this.select.value) this.show(i); }
    const again = ids.filter(i => !d.text[i] && !d.private.includes(i) && !this.tried.has(lang + i)); // busy model: one quiet second try
    again.forEach(i => this.tried.add(lang + i));
    if (again.length) setTimeout(() => { if (room !== this.room) return; again.forEach(i => { if (!this.known.get(lang + i)?.text) this.known.delete(lang + i); }); this.draw(); this.fetch(); }, 4000);
    this.fetch();
  }
}
