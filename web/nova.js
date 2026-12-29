// AI Trading screen: NOVA draws its plan on the candles, one mark after another.
import { TF } from './chart.js';
import { CREW, Crew, person } from './crew.js';

const $ = (id) => document.getElementById(id);
const make = (tag, text = '', cls = '') => { const e = document.createElement(tag); e.textContent = text; if (cls) e.className = cls; return e; };
const put = (el, text) => { if (el.textContent !== text) el.textContent = text; };
const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
const C = { entry: '#0a66c2', tp: '#0b8a66', sl: '#d23a55', swing: '#2f86e0', path: '#123c66', high: '#a86400', low: '#4a5fd0', paper: 'rgba(255,255,255,.95)' };
const tone = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '');

// ---- the AI ball: real 3D, or flat dots when the graphics card cannot do 3D
let ball = null;
if (!still) import('./orb3d.js').then(({ Orb3D }) => document.fonts.load('600 40px Geist').then(() => { ball = new Orb3D(); })).catch(() => { ball = null; });
const DOTS = Array.from({ length: 520 }, (_, i) => { const y = 1 - (2 * (i + 0.5)) / 520, a = i * 2.399963; return [Math.cos(a) * Math.sqrt(1 - y * y), y, Math.sin(a) * Math.sqrt(1 - y * y)]; });
function orb(c, x, y, r, speed = 1) {
  const t = still ? 0 : (performance.now() / 1000) * speed, cos = Math.cos(t * 0.5), sin = Math.sin(t * 0.5), step = r < 60 ? 3 : 1;
  const glow = c.createRadialGradient(x, y, r * 0.1, x, y, r * 1.5);
  glow.addColorStop(0, 'rgba(56,160,255,.6)'); glow.addColorStop(0.55, 'rgba(56,160,255,.2)'); glow.addColorStop(1, 'rgba(56,189,248,0)');
  c.fillStyle = glow; c.beginPath(); c.arc(x, y, r * 1.5, 0, 7); c.fill();
  if (ball?.ok) return ball.draw(c, x, y, r * 0.78, speed);
  for (let i = 0; i < DOTS.length; i += step) {
    const [a, b, d] = DOTS[i], px = a * cos - d * sin, pz = a * sin + d * cos, wave = 1 + 0.05 * Math.sin(t * 2 + b * 6), near = (pz + 1) / 2;
    c.fillStyle = `hsla(${195 + 20 * near},95%,${62 + 18 * near}%,${0.2 + 0.75 * near})`;
    c.beginPath(); c.arc(x + px * r * wave, y + b * r * wave, (r / 75) * (0.5 + near), 0, 7); c.fill();
  }
  c.save(); c.font = `600 ${r * 0.62}px Geist, sans-serif`; c.textAlign = 'center'; c.textBaseline = 'middle'; c.shadowColor = '#0a6fd0'; c.shadowBlur = r * 0.35; c.fillStyle = '#fff'; c.fillText('AI', x, y); c.restore();
}

export function setupNova({ chart, state, post, act }) {
  let on = false, quickOn = true, plan = null, data = null, began = 0, timer, lastKey = '', snap = null, floor = 0;
  const crew = new Crew(still), jobs = CREW.map(() => ({ x: 0, y: 0 })), at3 = { x: null, y: 0 };

  // Where each of the five stands when there is nothing to draw: they stroll along the bottom of the chart
  function rest(pw, ph) {
    const t = crew.time(), wide = Math.min(pw, 760); floor = ph - 3;
    jobs.forEach((j, i) => { Object.assign(j, { x: wide * (0.13 + i * 0.18) + Math.sin(t * 0.45 + i * 2.1) * wide * 0.055, y: floor, work: false, hurry: false, say: '' }); });
  }
  // Mia walks over the tops of the newest candles and looks at each one
  function readCandles(pw, fast) {
    const bars = chart.bars, n = Math.min(fast ? 70 : 40, bars.length - 1), t = crew.time() * (fast ? 0.5 : 0.09), k = 1 - Math.abs((t % 2) - 1), b = bars[bars.length - 1 - Math.round(n * (1 - k))];
    if (!b) return;
    const x = chart.x(b.time), y = chart.candles.priceToCoordinate(b.high);
    if (x > 8 && x < pw - 8 && y !== null) Object.assign(jobs[0], { x, y: Math.max(70, y - 3), hurry: true, work: fast });
  }
  function finish(c, pw, ph, busy, pen) {
    const size = Math.max(0.72, Math.min(1.3, pw / 680)), r = Math.min(40, pw / 15), t = crew.time();
    crew.draw(c, jobs, size, pw);
    // the ball floats in its corner, and comes along while the team draws
    const home = [r * 1.9 + Math.sin(t * 0.6) * r * 0.45, r * 1.6 + Math.sin(t * 0.9) * r * 0.2], to = pen ? [Math.max(r, Math.min(pw - r, pen[0] - 30)), Math.max(r, pen[1] - 95 * size)] : home;
    if (at3.x === null || still) [at3.x, at3.y] = to;
    at3.x += (to[0] - at3.x) * 0.05; at3.y += (to[1] - at3.y) * 0.05;
    orb(c, at3.x, at3.y, r, busy ? 2.4 : 1);
  }

  // ---- drawing on the chart: every mark has its own moment, so it looks and reads like a hand at work
  function paint(c, pw, ph) {
    if (!on) return;
    rest(pw, ph);
    if (!plan || data?.symbol !== chart.symbol || data?.tf !== chart.tf) { if (data?.on) readCandles(pw, true); return finish(c, pw, ph, data?.on, null); }
    const t = still ? 99 : (performance.now() - began) / 1000, sec = TF[chart.tf], Y = (p) => chart.candles.priceToCoordinate(p), X = (time) => chart.x(time);
    const part = (from, length) => Math.max(0, Math.min(1, (t - from) / length));
    const P = plan.path.map((p) => ({ x: X(plan.time + (p.bars + 1) * sec), y: Y(p.price) }));
    const S = plan.swings.map((s) => ({ ...s, x: X(s.time), y: Y(s.price) })).filter((s) => s.x !== null && s.y !== null);
    const y = { entry: Y(plan.entry), sl: Y(plan.sl), tp: Y(plan.tp), high: Y(plan.high), low: Y(plan.low) };
    if (P.some((p) => p.x === null || p.y === null) || Object.values(y).includes(null)) return finish(c, pw, ph, false, null);
    let pen = null, last = null;
    // whoever draws a mark stands at the tip of it
    const by = (who, say) => { if (pen) { Object.assign(jobs[who], { x: pen[0], y: Math.max(70, Math.min(floor, pen[1])), work: true, say: pw > 460 ? say : '' }); last = pen; pen = null; } };
    readCandles(pw, t < 1.6 || data.busy);
    if (t < 1.4 && pw > 460) jobs[0].say = 'Reading the candles';
    const line = (x1, y1, x2, y2, k) => { const x = x1 + (x2 - x1) * k, yy = y1 + (y2 - y1) * k; c.beginPath(); c.moveTo(x1, y1); c.lineTo(x, yy); c.stroke(); if (k > 0 && k < 1) pen = [x, yy]; };
    const tag = (text, x, yy, color, k) => {
      if (k <= 0) return;
      c.font = '600 11px Mono, monospace'; const w = c.measureText(text).width + 14; x = Math.min(x, pw - w - 4);
      c.globalAlpha = k; c.fillStyle = C.paper; c.strokeStyle = color; c.lineWidth = 1.2; c.beginPath(); c.roundRect(x, yy - 10, w, 20, 6); c.fill(); c.stroke();
      c.fillStyle = color; c.textBaseline = 'middle'; c.textAlign = 'left'; c.fillText(text, x + 7, yy + 0.5); c.globalAlpha = 1;
    };
    c.lineCap = 'round'; c.textBaseline = 'alphabetic';

    // 0. where strong moves began
    plan.zones.forEach((z, i) => {
      const a = Y(z.high), b = Y(z.low), x = X(z.time), k = part(1.2 + i * 0.6, 0.6), color = z.kind === 'demand' ? C.tp : C.sl;
      if (a === null || b === null || x === null || !k) return;
      const start = Math.max(0, x), wide = (P[0].x - start) * k, tall = Math.max(4, b - a);
      c.fillStyle = `${color}24`; c.fillRect(start, a, wide, tall); c.strokeStyle = `${color}80`; c.lineWidth = 1; c.strokeRect(start, a, wide, tall); if (k < 1) pen = [start + wide, b];
      if (k === 1 && pw > 460) { c.fillStyle = color; c.font = '11px Mono, monospace'; c.textAlign = 'left'; c.textBaseline = 'alphabetic'; c.fillText(z.kind === 'demand' ? 'Demand' : 'Supply', start + 5, z.kind === 'demand' ? b + 12 : a - 4); }
    });
    by(2, 'Marking zones');

    // 1. swings
    let at = 1.3;
    const each = 2.4 / Math.max(1, S.length);
    c.lineWidth = 2; c.strokeStyle = C.swing; c.shadowColor = 'rgba(47,155,255,.55)'; c.shadowBlur = 7;
    S.forEach((s, i) => { if (i) line(S[i - 1].x, S[i - 1].y, s.x, s.y, part(at + (i - 1) * each, each)); });
    by(1, 'Drawing the swings');
    c.shadowBlur = 0;
    S.forEach((s, i) => {
      const k = part(at + (i - 0.3) * each, 0.25), yy = s.y + (s.kind === 'high' ? -14 : 14);
      if (!k) return;
      c.fillStyle = '#1976d2'; c.strokeStyle = '#d3ecff'; c.lineWidth = 1.5; c.beginPath(); c.arc(s.x, yy, 9 * k, 0, 7); c.fill(); c.stroke();
      c.fillStyle = '#fff'; c.font = '600 10px Geist, sans-serif'; c.textAlign = 'center'; c.textBaseline = 'middle'; if (k === 1) c.fillText('ABCDEFG'[i], s.x, yy + 0.5);
    });
    // 2. the high and low of the last candles
    at += 2.4;
    const digits = plan.digits, from = X(plan.time - 60 * sec) ?? 0;
    for (const [name, color, text] of [['high', C.high, 'High'], ['low', C.low, 'Low']]) {
      c.strokeStyle = color; c.globalAlpha = 0.8; c.lineWidth = 1.2; line(from, y[name], P[0].x, y[name], part(at, 0.45)); c.globalAlpha = 1;
      if (part(at + 0.3, 0.2) && pw > 460) { c.fillStyle = color; c.font = '11px Mono, monospace'; c.textAlign = 'left'; c.textBaseline = 'alphabetic'; c.fillText(`${text} ${plan[name].toFixed(digits)}`, Math.max(6, from + 4), y[name] - 5); }
      at += 0.4;
    }
    by(2, 'High and low');
    // 3. target and stop zones, entry line
    const right = Math.min(pw, P.at(-1).x + 22), left = P[1].x, grow = part(at, 0.7), ended = ['STOPPED', 'TARGET HIT', 'MISSED', 'EXPIRED', 'NO TURN'].includes(plan.status);
    const zone = (a, b, color) => { const g = c.createLinearGradient(0, a, 0, b); g.addColorStop(0, `${color}18`); g.addColorStop(1, `${color}59`); c.fillStyle = g; c.fillRect(left, a, (right - left) * grow, b - a); c.strokeStyle = color; c.lineWidth = 1; c.strokeRect(left, a, (right - left) * grow, b - a); };
    if (grow) { c.globalAlpha = ended ? 0.4 : 1; zone(y.entry, y.tp, C.tp); zone(y.entry, y.sl, C.sl); c.globalAlpha = 1; if (grow < 1) pen = [left + (right - left) * grow, y.entry]; }
    by(3, 'Stop loss and take profit');
    at += 0.7;
    c.strokeStyle = C.entry; c.lineWidth = 2; line(P[0].x, y.entry, right, y.entry, part(at, 0.4)); at += 0.3;
    by(3, `Entry ${plan.entry.toFixed(digits)}`);
    // 4. the path the price may take
    const total = part(at, 2.2) * (P.length - 1);
    c.setLineDash([7, 6]); c.lineDashOffset = still ? 0 : -(performance.now() / 45) % 13; c.lineWidth = 2.6; c.strokeStyle = C.path; c.shadowColor = 'rgba(56,168,255,.7)'; c.shadowBlur = 9;
    for (let i = 1; i < P.length; i++) line(P[i - 1].x, P[i - 1].y, P[i].x, P[i].y, Math.max(0, Math.min(1, total - i + 1)));
    c.setLineDash([]); c.shadowBlur = 0;
    by(3, 'Where the price may go');
    if (total >= P.length - 1) {
      const a = P.at(-2), b = P.at(-1), turn = Math.atan2(b.y - a.y, b.x - a.x);
      c.fillStyle = C.path; c.save(); c.translate(b.x, b.y); c.rotate(turn); c.beginPath(); c.moveTo(4, 0); c.lineTo(-10, -6); c.lineTo(-10, 6); c.fill(); c.restore();
    }
    const show = part(at - 0.2, 0.4), room = Math.max(6, left - 2);
    tag(`TP ${plan.tp.toFixed(digits)}`, room, y.tp + (y.tp < y.entry ? -13 : 13), C.tp, show);
    tag(`${plan.side} ${plan.entry.toFixed(digits)}`, Math.max(6, P[0].x - 118), y.entry, C.entry, show);
    tag(`SL ${plan.sl.toFixed(digits)}`, room, y.sl + (y.sl > y.entry ? 13 : -13), C.sl, show);
    // when the plan is drawn, Max guards it, and Kai runs to the entry as soon as a trade is open
    if (total >= P.length - 1) Object.assign(jobs[3], { x: Math.min(pw - 14, right - 16), y: Math.max(70, y.entry), hurry: true });
    const trade = snap?.trades[0], open = trade && Y(trade.price_open);
    if (open) Object.assign(jobs[4], { x: Math.min(pw - 20, P[0].x + 14), y: Math.max(70, Math.min(floor, open)), hurry: true });
    if (last) { c.fillStyle = C.path; c.beginPath(); c.arc(...last, 3.5, 0, 7); c.fill(); }
    finish(c, pw, ph, data.busy || last, last);
  }
  chart.onPaint = paint;

  // ---- the bot panel
  const d2 = Math.min(2, Math.max(1, devicePixelRatio || 1));
  const faces = CREW.map((w) => {
    const card = make('div', '', 'mate'), k = document.createElement('canvas'), words = make('div'), now = make('span');
    k.width = 44 * d2; k.height = 58 * d2; words.append(make('b', w.name), make('small', w.job), now); card.append(k, words); $('crew').append(card);
    return [k.getContext('2d'), now];
  });
  let frame = 0;
  (function spin() {
    if (on && frame++ % 3 === 0) faces.forEach(([k], i) => { k.setTransform(d2, 0, 0, d2, 0, 0); k.clearRect(0, 0, 44, 58); person(k, i, 22, 54, 0.92, { t: crew.time(), work: busyNow(i), mood: crew.mood(i) }); });
    requestAnimationFrame(spin);
  })();

  // ---- the five names above the chart, with what each one is doing now
  const WAIT = { MARKET: 'the market to open', PLAN: 'a surer plan', ENTRY: 'the entry price', FLOW: 'the order flow', COST: 'a lower spread', NEWS: 'the news to pass', SLOT: 'the next free slot' };
  function busyNow(i) { return !!data?.on && (jobs[i].work || (i === 0 && !plan)); }
  function doing(i) {
    if (!data) return 'Connecting';
    if (!data.on) return i === 4 && snap?.trades.length ? 'Watching the open trades' : 'Waiting for Start';
    const trade = snap?.trades[0], miss = snap?.nova.gates.find((x) => !x.ok);
    const n4 = snap?.trades.length, sum = snap?.trades.reduce((s, p) => s + p.profit, 0);
    if (i === 4) return trade ? `Watching ${n4} ${trade.side}, ${sum > 0 ? '+' : ''}${sum.toFixed(2)}` : !plan ? 'Waiting for the plan' : miss ? `Waiting for ${WAIT[miss.name] || 'the checks'}` : 'Sending the order';
    if (i === 0) return !plan || data.busy ? 'Reading and asking the AI' : 'Checking new candles';
    if (!plan) return 'Waiting for Mia';
    if (jobs[i].work) return ['', 'Drawing the swings', 'Marking zones', 'Drawing entry, SL, TP'][i];
    const n = plan.zones.length;
    return ['', `${plan.swings.length} swing points drawn`, n ? `${n} zone${n > 1 ? 's' : ''} marked` : 'No clear zone now', `${plan.side} plan, ${plan.confidence}% sure`][i];
  }
  const STATUS = { WAITING: 'Waiting for the entry price', ACTIVE: 'Entry reached, waiting for a candle that turns', 'TARGET HIT': 'Target reached', STOPPED: 'Stop loss reached', MISSED: 'Price left without the entry', EXPIRED: 'Entry not reached in time', 'NO TURN': 'No candle turned at the entry, so no trade' };
  function panel() {
    const p = plan;
    $('redraw').disabled = !data?.on;
    put($('novastate'), !data ? 'Connecting ...' : !data.on ? 'Off. Press Start AI robot. NOVA then reads the market and draws.' : data.error || (data.busy || !p ? 'Reading the chart and choosing a side ...' : (quickOn && ['WAITING', 'ACTIVE'].includes(p.status) ? 'Quick trades: enters when the order flow agrees with the plan' : p.traded && p.status === 'ACTIVE' ? 'Trade is open at the drawn levels' : STATUS[p.status]) + (p.traded ? `. ${p.traded} position${p.traded > 1 ? 's' : ''} opened` : '')));
    $('novacard').hidden = !p; $('howto').hidden = !!p;
    if (!p) return;
    put($('novaside'), p.side); $('novaside').className = p.side === 'BUY' ? 'up' : 'down';
    put($('novasure'), `${p.confidence}% sure`); $('novabar').style.width = `${p.confidence}%`;
    const rows = [['Entry', p.entry.toFixed(p.digits), 'entry'], ['Take profit', p.tp.toFixed(p.digits), 'tp'], ['Stop loss', p.sl.toFixed(p.digits), 'sl'], ['Target / risk', `${p.ratio} x`, '']], box = $('novalevels');
    if (!box.childElementCount) box.append(...rows.map(() => { const d = make('div'); d.append(make('dt'), make('dd')); return d; }));
    rows.forEach(([k, v, cls], i) => { put(box.children[i].children[0], k); put(box.children[i].children[1], v); box.children[i].className = cls; });
    put($('novawhy'), p.summary);
    const why = p.reasons.map((x) => `${x.for}${x.text}`).join();
    if ($('reasons').dataset.key !== why) { $('reasons').dataset.key = why; $('reasons').replaceChildren(...p.reasons.map((x) => make('li', x.text, x.for ? 'for' : 'against'))); }
    put($('novasource'), `${data.symbol}, ${data.tf} chart. Drawn by ${p.source === 'rules' ? 'the price action rules, no AI answer this time' : p.source}.`);
  }

  // ---- order flow
  const grow = (box, n, build) => { while (box.childElementCount < n) box.append(build()); while (box.childElementCount > n) box.lastChild.remove(); };
  const size = (v) => (v >= 1e6 ? `${+(v / 1e6).toFixed(1)}M` : v >= 1e4 ? `${Math.round(v / 1e3)}K` : v.toLocaleString('en-US'));
  function flow() {
    const f = data?.flow.now, rows = data?.flow.table || [];
    put($('flowname'), state().symbol || '');
    put($('flownote'), !f ? 'Loading' : f.source === 'ticks' ? `Read from ${f.ticks.toLocaleString('en-US')} real price changes in the last hour` : 'This market has no tick data here, so it is estimated from 1-minute candles');
    if (f) {
      const bars = [['Now, 30 seconds', f.now], ['Last 5 minutes', f.short], ['Last hour', f.hour]];
      grow($('flowbars'), 3, () => { const d = make('div', '', 'push'), t = make('div'), i = make('i'); t.append(make('span'), make('b', '', 'up'), make('b', '', 'down')); i.append(make('u')); d.append(t, i); return d; });
      bars.forEach(([name, v], i) => { const [t, bar] = $('flowbars').children[i].children; put(t.children[0], name); put(t.children[1], `Buyers ${v.buy}%`); put(t.children[2], `Sellers ${100 - v.buy}%`); bar.firstChild.style.width = `${v.buy}%`; });
      const most = Math.max(1, ...f.minutes.map(Math.abs));
      grow($('minutes'), f.minutes.length, () => { const d = make('div'); d.append(make('i')); return d; });
      f.minutes.forEach((v, i) => { const d = $('minutes').children[i], b = d.firstChild, h = Math.abs(v) / most * 50, ago = f.minutes.length - 1 - i; b.className = v < 0 ? 'dn' : ''; b.style.height = `${Math.max(1, h)}%`; b.style[v < 0 ? 'top' : 'bottom'] = '50%'; b.style[v < 0 ? 'bottom' : 'top'] = 'auto'; d.title = `${ago ? `${ago} min ago` : 'This minute'}: ${v > 0 ? '+' : ''}${v}`; });
    }
    const book = f?.book;
    put($('booknote'), book ? `Buy orders ${book.buy}%, sell orders ${100 - book.buy}% of the total size.` : f ? 'Up moves minus down moves. Your broker shares no waiting orders for this market now.' : '');
    $('book').hidden = !book; $('halfhour').hidden = !!book || !f; put($('booktitle'), book || !f ? 'Waiting orders at your broker' : 'The last 30 minutes in numbers');
    if (f && !book) {
      const m = f.minutes, up = m.filter((v) => v > 0).length, down = m.filter((v) => v < 0).length, all = m.reduce((a, v) => a + v, 0), sign = (v) => `${v > 0 ? '+' : ''}${v}`;
      const rows = [['Minutes won by buyers', String(up), 'up'], ['Minutes won by sellers', String(down), 'down'], ['Strongest buying minute', sign(Math.max(0, ...m)), 'up'], ['Strongest selling minute', sign(Math.min(0, ...m)), 'down'], ['All minutes together', sign(all), tone(all)]];
      grow($('halfhour'), rows.length, () => { const d = make('div'); d.append(make('dt'), make('dd')); return d; });
      rows.forEach(([k, v, cls], i) => { const [dt, dd] = $('halfhour').children[i].children; put(dt, k); put(dd, v); dd.className = cls; });
    }
    const lines = book ? [...book.asks.slice(0, 6).reverse().map((r) => [r, 'dn']), ...book.bids.slice(0, 6).map((r) => [r, ''])] : [], top = Math.max(1, ...lines.map(([r]) => r.size));
    grow($('book'), lines.length, () => { const d = make('div'); d.append(make('u'), make('span'), make('b')); return d; });
    lines.forEach(([r, cls], i) => { const d = $('book').children[i]; d.className = cls; d.children[0].style.width = `${r.size / top * 100}%`; put(d.children[1], String(r.price)); put(d.children[2], size(r.size)); });
    grow($('flowrows'), rows.length, () => { const tr = make('tr'); for (let i = 0; i < 5; i++) tr.append(make('td')); return tr; });
    rows.forEach((r, i) => { const c = $('flowrows').children[i].children; [r.symbol, `${r.short}%`, `${r.hour}%`, r.change === null ? '-' : `${r.change > 0 ? '+' : ''}${r.change.toFixed(2)}%`, r.traded ? size(r.traded) : 'not shared'].forEach((v, n) => put(c[n], v)); c[1].className = tone(r.short - 50); c[2].className = tone(r.hour - 50); c[3].className = tone(r.change || 0); });
  }

  // ---- the data itself, in rows and columns
  const clock = (s) => new Date(s * 1000).toISOString().slice(11, 19);
  const table = (body, rows, columns) => { grow(body, rows.length, () => { const tr = make('tr'); for (let i = 0; i < columns; i++) tr.append(make('td')); return tr; }); rows.forEach((cells, i) => cells.forEach(([text, cls = ''], n) => { const td = body.children[i].children[n]; put(td, text); if (td.className !== cls) td.className = cls; })); };
  const DECIDE = { OFF: 'Robot is off', 'IN TRADE': 'In a trade', DRAWING: 'Drawing the plan', ENTER: 'Enter now', MARKET: 'Wait: market', PLAN: 'Wait: AI not sure', ENTRY: 'Wait: entry price', FLOW: 'Wait: order flow', COST: 'Wait: spread', NEWS: 'Wait: news', SLOT: 'Wait: next slot' };
  let tickAt = 0, tickSeen = 0, sentKey = '';
  function feed() {
    const f = data?.flow.now, d = chart.digits, name = state().symbol || '', share = (v) => [v === null ? 'not shared' : `${v}%`, v === null ? '' : tone(v - 50)];
    put($('feedname'), name);
    if (f && f.at !== tickAt) { tickAt = f.at; tickSeen = Date.now(); }
    const quiet = Math.round((Date.now() - tickSeen) / 1000), fresh = !!f && quiet < 20;
    for (const id of ['feedlive', 'novalive']) { put($(id), !f ? 'Waiting for data' : fresh ? `Order flow is live, ${f.ticks.toLocaleString('en-US')} price changes in the last hour` : `No new price for ${quiet} seconds`); $(id).classList.toggle('fresh', fresh); }
    const list = f?.changes || [];
    put($('noticks'), list.length ? '' : 'This market sends no single price changes now.');
    table($('tickrows'), list.map((r) => [[clock(r.time)], [r.bid.toFixed(d)], [r.ask.toFixed(d)], [`${r.move > 0 ? '+' : ''}${r.move.toFixed(d + 1)}`, tone(r.move)], [r.side === 'BUY' ? 'Buyers' : 'Sellers', tone(r.move)]]), 5);
    table($('readrows'), (data?.flow.readings || []).map((r) => [[clock(r.time)], share(r.now), share(r.short), share(r.hour), share(r.book), [r.plan || '-', r.plan ? (r.plan === 'BUY' ? 'up' : 'down') : ''], [DECIDE[r.decision] || r.decision, r.decision === 'ENTER' ? 'up' : '']]), 7);
    const s = data?.sent, key = s ? `${s.time}${data.symbol}${s.data.timeframe}` : `${!!data?.on}`;
    if (key === sentKey) return;
    sentKey = key;
    $('sentbox').hidden = $('sentcandles').hidden = !s;
    if (!s) return put($('sentnote'), data?.on ? 'NOVA is asking the AI now.' : 'Press Start AI robot. Then you see here everything the AI was given.');
    put($('sentnote'), `Sent at ${clock(s.time)}. ${s.answer ? `${s.model} answered in ${s.seconds} seconds.` : 'The AI gave no answer, so the price action rules made this plan.'}`);
    const x = s.data, o = x.order_flow_buy_percent, b = x.book, a = s.answer, won = x.my_last_trades.filter((r) => r.result > 0).length, sum = x.my_last_trades.reduce((n, r) => n + r.result, 0);
    table($('sentrows'), [
      ['Market', `${x.symbol}, ${x.timeframe} candles, price ${x.price}`],
      ['Order flow', typeof o === 'string' ? 'Not available' : `Buyers pushed ${o.now}% in 30 seconds, ${o.short}% in 5 minutes, ${o.hour}% in 1 hour`],
      ['Order book', typeof b === 'string' ? 'Not shared by your broker' : `Buy orders ${b.buy_percent}%. Biggest buy ${size(b.biggest_buy.size)} at ${b.biggest_buy.price}, biggest sell ${size(b.biggest_sell.size)} at ${b.biggest_sell.price}`],
      ['Highs and lows', x.swings.map((p) => `${p.kind} ${p.price}`).join(', ') || 'None'],
      ['Zones', x.zones.map((z) => `${z.kind} ${z.low} to ${z.high}`).join(', ') || 'None'],
      ['Signs in the data', x.signs.join('. ') || 'None'],
      ['Own last trades', x.my_last_trades.length ? `${x.my_last_trades.length} trades, ${won} won, ${sum > 0 ? '+' : ''}${sum.toFixed(2)}` : 'None since the app started'],
      ['Candles', `Last ${x.candles_open_high_low_close.length}, with open, high, low and close`],
      ['AI answer', a ? `${a.side}, ${a.confidence}% sure, entry ${a.entry}, stop ${a.sl}, target ${a.tp}` : 'No answer'],
      ['AI reason', a?.summary || '-'],
    ].map((r) => r.map((text) => [text])), 2);
    table($('candlerows'), [...x.candles_open_high_low_close].reverse().map((r, i) => [[i ? `${i + 1} back` : 'Newest closed'], ...r.map((v) => [v.toFixed(d)])]), 5);
  }

  // ---- quick trades or the full plan
  let quickKey = '';
  function update(s) {
    const trades = s.positions.filter((p) => p.magic === s.nova.magic), st = s.nova.stats, before = snap;
    snap = { nova: s.nova, trades, net: st.net, done: st.baskets };
    if (before && on) {
      const won = st.net - before.net;
      if (st.baskets > before.done) crew.tell(`Closed ${won > 0 ? '+' : ''}${won.toFixed(2)}`, won > 0 ? 'happy' : 'sad', won > 0);
      else { const fresh = trades.filter((p) => !before.trades.some((q) => q.ticket === p.ticket)); if (fresh.length) crew.tell(fresh.length > 1 ? `${fresh.length} ${fresh[0].side} orders placed` : `${fresh[0].side} order placed`, 'happy', false); }
    }
    faces.forEach(([, now], i) => put(now, doing(i)));
    const shared = s.risk?.settings, q = shared ? { ...s.nova.quick, positions: Math.min(s.nova.quick.positions, shared.max_positions) } : s.nova.quick, key = JSON.stringify([q, s.account?.currency, shared]), sum = trades.reduce((v, p) => v + p.profit, 0), cash = s.account?.currency || '';
    if (key === quickKey) return;
    quickKey = key; quickOn = q.style === 'quick';
    $('aistyle').querySelectorAll('button').forEach((b) => { b.classList.toggle('on', b.dataset.aistyle === q.style); b.setAttribute('aria-pressed', b.dataset.aistyle === q.style); });
    $('quickmoney').hidden = q.style !== 'quick'; $('qprofit').value = q.profit; $('qloss').value = q.loss; $('qcount').value = s.nova.quick.positions;
    const first = Math.min(shared?.group ?? 3, q.positions), most = (q.positions * q.loss).toFixed(2);
    const quick = q.style === 'quick', steps = ['Reads every price change and the candles', 'Draws entry, stop loss and take profit', ...(quick ? [] : ['Waits until the price reaches the entry and a candle turns there']), `Opens ${first} position${first > 1 ? 's' : ''} together when buyers or sellers agree`, q.positions > first ? `Adds ${Math.min(3, q.positions - first)} more only while they are winning` : 'Never adds to a losing trade', quick ? `Closes each one at +${q.profit} or -${q.loss} ${cash}` : q.style === 'safe' ? 'Moves the stop to the entry early, and takes the profit at half of the way' : 'Closes at the drawn stop loss or take profit'];
    $('howto').replaceChildren(...steps.map((text) => make('li', text)));
    put($('qrisk'), `Opens ${first} together${q.positions > first ? ', then more only while they are winning' : ''}. ${q.style === 'quick' ? `If all ${q.positions} hit their stop, the loss is about ${most} ${cash}.` : shared ? `Together they may lose ${shared.risk_pct}% of the account, so more positions make each lot smaller.` : `Each one has the drawn stop loss, so ${q.positions} positions can lose ${q.positions} times as much.`}`);
    for (const [id, text] of [['qprofit', 'Profit each'], ['qloss', 'Stop loss each']]) $(id).parentElement.firstChild.textContent = `${text} (${s.account?.currency || 'money'})`;
  }
  $('aistyle').onclick = (e) => { const style = e.target.dataset.aistyle; if (style) act(e.target, () => post('ai/options', { style })); };
  $('quick').onsubmit = (e) => { e.preventDefault(); act(e.submitter, () => post('ai/options', { profit: +$('qprofit').value, loss: +$('qloss').value, positions: +$('qcount').value }), 'Saved. It counts from the next trade.'); };

  function fit() { chart.setView(on ? { offset: plan ? Math.min(46, plan.path.at(-1).bars + 7) : 8, spacing: chart.box.clientWidth < 520 ? 4 : 8, prices: plan && data.symbol === chart.symbol ? [plan.tp, plan.sl, plan.entry] : null } : { offset: 8, spacing: 8, prices: null }); }
  async function poll() {
    clearTimeout(timer);
    if (!on) return;
    const s = state();
    try {
      const res = await fetch(`/api/ai/plan?tf=${s.tf}`), got = res.ok ? await res.json() : null;
      if (got && on) {
        data = got;
        if (got.plan?.id !== plan?.id) { plan = got.plan; began = performance.now(); } else plan = got.plan;
        const key = `${plan?.id}|${chart.symbol}|${chart.tf}|${chart.bars.length > 0}`;
        if (key !== lastKey) { lastKey = key; fit(); began = performance.now(); }
        panel(); flow(); feed();
      }
    } catch { /* the page shows that the server is gone */ }
    timer = setTimeout(poll, 1000);
  }
  $('redraw').onclick = () => act($('redraw'), () => post('ai/redraw'), 'NOVA is drawing a new plan');

  function show(next) {
    on = next; plan = data = null; lastKey = '';
    panel(); fit(); poll();
  }
  return { get on() { return on; }, show, update, push: (symbol) => { const r = data?.flow.table.find((x) => x.symbol === symbol); return r ? r.short - 50 : 0; }, soon: () => { if (on) { lastKey = ''; poll(); } } };
}
