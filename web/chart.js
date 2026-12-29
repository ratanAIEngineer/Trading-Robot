// Candle chart with editable drawings and draggable stop / target lines.
const LC = window.LightweightCharts;
export const TF = { M1: 60, M5: 300, M15: 900, M30: 1800, H1: 3600, H4: 14400, D1: 86400 };
const UP = '#4fb82f', DOWN = '#e5484d';
const LOOKS = {
  light: { text: '#3f5f6b', grid: 'rgba(120,180,200,.22)', edge: '#a9cfdb', candles: [UP, DOWN], mark: 'rgba(90,80,150,.13)', pen: ['#234753', '#01579b'] },
  studio: { text: '#4a4470', grid: 'rgba(130,110,220,.1)', edge: '#cfc6f3', candles: ['#00b86b', '#7c3aff'], mark: 'rgba(98,60,230,.13)', pen: ['#234753', '#01579b'] },
};
const FIBS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];

export class DeskChart {
  constructor(box, canvas, onModify) {
    Object.assign(this, { box, canvas, onModify, bars: [], drawings: [], lines: [], positions: [], tool: 'cursor', selected: null, drag: null, draft: null, digits: 2, tf: 'M1', symbol: '', offset: 8, spacing: 8, colors: [UP, DOWN], style: LOOKS.light, prices: null, showTrades: false, past: [] });
    this.ctx = canvas.getContext('2d');
    this.chart = LC.createChart(box, {
      autoSize: true,
      layout: { background: { color: 'transparent' }, textColor: '#3f5f6b', fontFamily: 'Mono, monospace', fontSize: 11 },
      grid: { vertLines: { color: 'rgba(120,180,200,.22)' }, horzLines: { color: 'rgba(120,180,200,.22)' } },
      crosshair: { mode: LC.CrosshairMode.Normal },
      rightPriceScale: { borderColor: '#a9cfdb' },
      timeScale: { borderColor: '#a9cfdb', timeVisible: true, rightOffset: 8, barSpacing: 8 },
    });
    this.candles = this.chart.addSeries(LC.CandlestickSeries, { upColor: UP, downColor: DOWN, wickUpColor: UP, wickDownColor: DOWN, borderVisible: false,
      autoscaleInfoProvider: (original) => {  // the AI's stop and target stay on the screen
        const r = original();
        const range = r?.priceRange, own = range && this.showTrades ? this.positions : [], size = range ? range.maxValue - range.minValue : 0;
        if (own.length) {  // entry, stop and target of your trades stay on the screen, unless a far level would squash the candles
          const wide = (v) => ({ minValue: Math.min(range.minValue, ...v), maxValue: Math.max(range.maxValue, ...v) }), all = wide(own.flatMap((p) => [p.price_open, p.sl, p.tp]).filter(Boolean));
          r.priceRange = all.maxValue - all.minValue <= size * 8 ? all : wide(own.map((p) => p.price_open));
        }
        if (r?.priceRange && this.prices) r.priceRange = { minValue: Math.min(r.priceRange.minValue, ...this.prices), maxValue: Math.max(r.priceRange.maxValue, ...this.prices) };
        return r;
      } });
    this.volume = this.chart.addSeries(LC.HistogramSeries, { priceScaleId: 'vol', priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false });
    this.chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.86, bottom: 0 } });
    this.markers = LC.createSeriesMarkers(this.candles, []);
    this.mark = LC.createTextWatermark(this.chart.panes()[0], { horzAlign: 'center', vertAlign: 'center', lines: [] });
    box.addEventListener('pointerdown', (e) => this.down(e), true);
    window.addEventListener('pointermove', (e) => this.moveTo(e));
    window.addEventListener('pointerup', (e) => this.up(e));
    const paint = () => { this.paint(); requestAnimationFrame(paint); };
    requestAnimationFrame(paint);
  }

  // ---- data
  load(symbol, tf, bars, digits) {
    if (symbol !== this.symbol) {
      try { this.drawings = JSON.parse(localStorage.getItem(`draw:${symbol}`)) || []; } catch { this.drawings = []; }
      this.selected = null;
    }
    Object.assign(this, { symbol, tf, bars, digits });
    this.drawMark();
    this.candles.applyOptions({ priceFormat: { type: 'price', precision: digits, minMove: 10 ** -digits } });
    this.candles.setData(bars);
    this.volume.setData(bars.map((b) => this.volumeBar(b)));
    this.chart.priceScale('right').applyOptions({ autoScale: true });
    this.chart.timeScale().applyOptions({ rightOffset: this.offset, barSpacing: this.spacing });
    this.chart.timeScale().scrollToPosition(this.offset, false);
  }

  setView({ offset, spacing, prices }) { Object.assign(this, { offset, spacing, prices }); if (this.bars.length) this.reset(); }
  drawMark() { const color = this.style.mark; this.mark.applyOptions({ lines: [{ text: this.symbol, color, fontSize: Math.max(34, Math.min(84, this.box.clientWidth / 9)), fontFamily: 'Geist, sans-serif', fontStyle: '600' }, { text: this.tf, color, fontSize: 26, fontFamily: 'Geist, sans-serif' }] }); }
  setLook(name) {
    const s = LOOKS[name], grid = { color: s.grid }, edge = { borderColor: s.edge };
    this.style = s;
    this.chart.applyOptions({ layout: { textColor: s.text }, grid: { vertLines: grid, horzLines: grid }, rightPriceScale: edge, timeScale: edge });
    this.setColors(s.candles); this.drawMark();
  }
  setColors([up, down]) {
    this.colors = [up, down];
    this.candles.applyOptions({ upColor: up, downColor: down, wickUpColor: up, wickDownColor: down });
    if (this.bars.length) this.volume.setData(this.bars.map((b) => this.volumeBar(b)));
  }
  volumeBar(b) { return { time: b.time, value: b.volume, color: `${this.colors[b.close >= b.open ? 0 : 1]}4d` }; }

  // Returns false when candles were missed and a full reload is needed.
  push(rows) {
    for (const b of rows) {
      const last = this.bars.at(-1);
      if (!last || b.time < last.time) continue;
      if (b.time > last.time && b !== rows.at(-1) && rows.length > 1 && b === rows[0]) return false;
      const i = b.time === last.time ? this.bars.length - 1 : this.bars.length;
      this.bars[i] = b;
      this.candles.update(b);
      this.volume.update(this.volumeBar(b));
    }
    return true;
  }

  zoom(factor) { const ts = this.chart.timeScale(); ts.applyOptions({ barSpacing: Math.min(60, Math.max(1.5, ts.options().barSpacing * factor)) }); }
  reset() { this.chart.priceScale('right').applyOptions({ autoScale: true }); this.chart.timeScale().applyOptions({ barSpacing: this.spacing, rightOffset: this.offset }); this.chart.timeScale().scrollToPosition(this.offset, false); }

  setMarkers(trades) {
    if (!this.bars.length) return;
    const sec = TF[this.tf], first = this.bars[0].time, end = this.bars.at(-1).time, out = [];
    // a basket opens and closes together, so it gets one marker with its total
    const groups = new Map();
    for (const t of trades) {
      if (t.symbol !== this.symbol) continue;
      const candle = (s) => s - (s % sec), key = `${t.side}${candle(t.time_open)}${t.time ? candle(t.time) : ''}`, g = groups.get(key);
      if (g) { g.profit += t.profit; g.count += 1; } else groups.set(key, { ...t, count: 1 });
    }
    // only the newest trades get words, so that the words do not cover each other
    const words = new Set([...groups.values()].sort((a, b) => b.time_open - a.time_open).slice(0, 5));
    for (const t of groups.values()) {
      const at = (s) => s - (s % sec);
      if (t.time_open >= first && at(t.time_open) <= end) out.push({ time: at(t.time_open), position: t.side === 'BUY' ? 'belowBar' : 'aboveBar', shape: t.side === 'BUY' ? 'arrowUp' : 'arrowDown', color: t.side === 'BUY' ? UP : DOWN, text: !words.has(t) ? '' : t.count > 1 ? `${t.count} ${t.side}` : t.side });
      if (t.time && t.time >= first && at(t.time) <= end) out.push({ time: at(t.time), position: 'inBar', shape: 'circle', size: 0.6, color: t.profit >= 0 ? UP : DOWN, text: words.has(t) ? `${t.profit >= 0 ? '+' : ''}${t.profit.toFixed(2)}` : '' });
    }
    this.markers.setMarkers(out.sort((a, b) => a.time - b.time));
  }

  setPositions(all) {
    this.positions = all.filter((p) => p.symbol === this.symbol);
    if (this.drag?.kind === 'level') return;
    const want = [], seen = new Set();
    const add = (p, field, price, color, title, style) => {
      const key = field + price.toFixed(this.digits);
      if (price && !seen.has(key)) { seen.add(key); want.push({ p, field, price, color, title, style }); }
    };
    for (const p of this.positions) {
      if (p === this.positions[0]) { const total = this.positions.reduce((s, q) => s + q.profit, 0); add(p, 'open', p.price_open, total >= 0 ? UP : DOWN, `${p.side} P/L ${total >= 0 ? '+' : ''}${total.toFixed(2)}`, 0); }
      add(p, 'sl', p.sl, DOWN, 'SL', 2);
      add(p, 'tp', p.tp, UP, 'TP', 2);
    }
    const sign = want.map((w) => w.p.ticket + w.field + w.price + w.title).join();
    if (sign === this.sign) return;
    this.sign = sign;
    this.lines.forEach((l) => this.candles.removePriceLine(l.line));
    this.lines = want.map((w) => ({ ...w, line: this.candles.createPriceLine({ price: w.price, color: w.color, lineWidth: 1, lineStyle: w.style, title: w.title, axisLabelVisible: true }) }));
  }

  // ---- coordinates (drawings store time + price, so they survive zoom and timeframe changes)
  x(time) {
    const b = this.bars, ts = this.chart.timeScale(), sec = TF[this.tf];
    if (!b.length) return null;
    let lo = 0, hi = b.length - 1, i;
    if (time >= b[hi].time) i = hi + (time - b[hi].time) / sec;
    else if (time <= b[0].time) i = (time - b[0].time) / sec;
    else {
      while (hi - lo > 1) { const m = (lo + hi) >> 1; if (b[m].time <= time) lo = m; else hi = m; }
      i = lo + (time - b[lo].time) / (b[hi].time - b[lo].time);
    }
    const f = Math.floor(i), a = ts.logicalToCoordinate(f), c = ts.logicalToCoordinate(f + 1);
    return a === null || c === null ? null : a + (c - a) * (i - f);
  }

  point(e) {
    const r = this.box.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top, b = this.bars;
    const i = this.chart.timeScale().coordinateToLogical(px), sec = TF[this.tf], n = b.length - 1;
    const time = i > n ? b[n].time + (i - n) * sec : i < 0 ? b[0].time + i * sec : b[Math.round(i)]?.time;
    const plotW = r.width - this.chart.priceScale('right').width(), plotH = r.height - this.chart.timeScale().height();
    return { px, py, time, price: this.candles.coordinateToPrice(py), inside: px >= 0 && py >= 0 && px < plotW && py < plotH };
  }

  // ---- editing
  setTool(tool) {
    if (tool === 'clear') {
      if (this.selected) this.drawings = this.drawings.filter((d) => d !== this.selected);
      else if (this.drawings.length && confirm('Delete all drawings on this symbol?')) this.drawings = [];
      this.selected = null;
      this.save();
      tool = 'cursor';
    }
    this.tool = tool; this.draft = null;
    this.box.style.cursor = tool === 'cursor' ? '' : 'crosshair';
    return tool;
  }

  save() { localStorage.setItem(`draw:${this.symbol}`, JSON.stringify(this.drawings)); }

  hit(p) {
    for (const d of [...this.drawings].reverse()) {
      const y = d.pts.map((q) => this.candles.priceToCoordinate(q.price)), x = d.pts.map((q) => this.x(q.time));
      if (d.type === 'hline') { if (Math.abs(p.py - y[0]) < 6) return { d, i: 0 }; continue; }
      for (let i = 0; i < 2; i++) if (Math.hypot(p.px - x[i], p.py - y[i]) < 9) return { d, i };
      if (d.type === 'trend') {
        const len = (x[1] - x[0]) ** 2 + (y[1] - y[0]) ** 2 || 1;
        const t = Math.max(0, Math.min(1, ((p.px - x[0]) * (x[1] - x[0]) + (p.py - y[0]) * (y[1] - y[0])) / len));
        if (Math.hypot(p.px - x[0] - t * (x[1] - x[0]), p.py - y[0] - t * (y[1] - y[0])) < 6) return { d, i: -1 };
      } else {
        const inX = p.px > Math.min(...x) && p.px < Math.max(...x), ys = d.type === 'fib' ? FIBS.map((f) => y[1] + (y[0] - y[1]) * f) : y;
        if (inX && ys.some((v) => Math.abs(v - p.py) < 6)) return { d, i: -1 };
      }
    }
    return null;
  }

  down(e) {
    if (e.button || !this.bars.length) return;
    const p = this.point(e);
    if (!p.inside || p.price === null) return;
    const take = () => { e.stopPropagation(); e.preventDefault(); this.chart.applyOptions({ handleScroll: false, handleScale: false }); };
    if (this.tool !== 'cursor') {
      take();
      const q = { time: p.time, price: p.price };
      this.draft = { type: this.tool, pts: this.tool === 'hline' ? [q] : [q, { ...q }] };
      this.drag = { kind: 'draft', px: p.px, py: p.py };
      return;
    }
    const found = this.hit(p);
    this.selected = found?.d || null;
    if (found) { take(); this.drag = { kind: 'shape', ...found, from: p, start: structuredClone(found.d.pts) }; return; }
    // stop and target win over the entry line when they overlap
    const near = this.lines.filter((l) => Math.abs(this.candles.priceToCoordinate(l.price) - p.py) < 6).sort((a, b) => (a.field === 'open') - (b.field === 'open'))[0];
    if (near) { take(); this.drag = { kind: 'level', l: near, price: near.price, py: p.py, moved: false }; }
  }

  moveTo(e) {
    if (!this.drag) return;
    const p = this.point(e), g = this.drag;
    if (p.price === null || p.time === undefined) return;
    if (g.kind === 'draft') this.draft.pts[this.draft.pts.length - 1] = { time: p.time, price: p.price };
    else if (g.kind === 'shape') {
      if (g.i >= 0) g.d.pts[g.i] = { time: p.time, price: p.price };
      else g.d.pts = g.start.map((q) => ({ time: q.time + p.time - g.from.time, price: q.price + p.price - g.from.price }));
    } else {
      g.moved ||= Math.abs(p.py - g.py) > 4;
      g.price = p.price;
      const pos = g.l.p, winning = pos.side === 'BUY' ? p.price > pos.price_open : p.price < pos.price_open;
      g.field = g.l.field === 'open' ? (winning ? 'tp' : 'sl') : g.l.field;
    }
  }

  up() {
    const g = this.drag;
    if (!g) return;
    this.drag = null;
    this.chart.applyOptions({ handleScroll: true, handleScale: true });
    if (g.kind === 'draft') {
      this.drawings.push(this.draft); this.selected = this.draft; this.draft = null; this.save();
      this.onDrawn?.();
    } else if (g.kind === 'shape') this.save();
    else if (g.moved) {
      const price = +g.price.toFixed(this.digits), field = g.field;
      // a burst shares one stop line, so move every trade that sits on it
      const group = g.l.field === 'open' ? [g.l.p] : this.positions.filter((p) => p[field].toFixed(this.digits) === g.l.price.toFixed(this.digits));
      group.forEach((p) => this.onModify(p, { sl: p.sl, tp: p.tp, [field]: price }));
      this.sign = null;
    }
  }

  // moves the chart to a closed trade, with some candles before and after it
  goTo(t) {
    const sec = TF[this.tf], i = (time) => { const n = this.bars.findIndex((b) => b.time + sec > time); return n < 0 ? this.bars.length - 1 : n; }, a = i(t.time_open), b = i(t.time), room = Math.max(12, Math.round((b - a) * 0.25));
    this.chart.priceScale('right').applyOptions({ autoScale: true });
    this.chart.timeScale().setVisibleLogicalRange({ from: a - room, to: b + room });
  }

  // ---- your trades: from the entry on, green up to the target and red up to the stop. Closed ones are a line from entry to exit
  paintTrades(c, pw) {
    const Y = (v) => this.candles.priceToCoordinate(v), first = this.bars[0].time;
    c.font = '600 12px Geist, sans-serif'; c.textBaseline = 'middle'; c.textAlign = 'left';
    for (const t of this.past) {
      const x = [this.x(t.time_open), this.x(t.time)], y = [Y(t.price_open), Y(t.price_close)];
      if (t.time < first || x.includes(null) || y.includes(null)) continue;
      c.strokeStyle = c.fillStyle = t.profit >= 0 ? UP : DOWN; c.lineWidth = 2; c.setLineDash([6, 4]);
      c.beginPath(); c.moveTo(x[0], y[0]); c.lineTo(x[1], y[1]); c.stroke(); c.setLineDash([]);
      x.forEach((v, i) => { c.beginPath(); c.arc(v, y[i], 4, 0, 7); c.fill(); });
    }
    this.positions.forEach((p, n) => {
      const at = this.x(Math.min(p.time, this.bars.at(-1).time)), y = Y(p.price_open);  // some markets send their candles late: then the newest candle is the nearest place
      if (at === null || y === null) return;
      const x = Math.max(0, at), color = p.side === 'BUY' ? UP : DOWN;
      for (const [level, fill] of [[p.tp, UP], [p.sl, DOWN]]) { const l = level ? Y(level) : null; if (l !== null && n < 3) { c.globalAlpha = 0.13; c.fillStyle = fill; c.fillRect(x, Math.min(y, l), pw - x, Math.abs(l - y)); c.globalAlpha = 1; } }
      c.strokeStyle = c.fillStyle = color; c.lineWidth = 2; c.beginPath(); c.moveTo(x, y); c.lineTo(pw, y); c.stroke();
      if (at >= 0) { c.beginPath(); c.arc(x, y, 6, 0, 7); c.fill(); c.strokeStyle = '#fff'; c.stroke(); }
      const text = `${p.side} ${p.volume} at ${p.price_open.toFixed(this.digits)}`, w = c.measureText(text).width + 16, left = Math.max(6, Math.min(pw - w - 6, x - w - 12 > 6 ? x - w - 12 : x + 12)), top = y - 11 - n * 25;
      c.fillStyle = color; c.beginPath(); c.roundRect(left, top, w, 22, 7); c.fill(); c.fillStyle = '#fff'; c.fillText(text, left + 8, top + 11.5);
    });
  }

  // ---- overlay
  paint() {
    const w = this.box.clientWidth, h = this.box.clientHeight, dpr = devicePixelRatio || 1, c = this.ctx;
    if (!w || !this.bars.length) return;
    if (this.canvas.width !== Math.round(w * dpr) || this.canvas.height !== Math.round(h * dpr)) {
      this.canvas.width = Math.round(w * dpr); this.canvas.height = Math.round(h * dpr);
      this.canvas.style.width = `${w}px`; this.canvas.style.height = `${h}px`;
    }
    const pw = w - this.chart.priceScale('right').width(), ph = h - this.chart.timeScale().height();
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.clearRect(0, 0, w, h);
    c.save(); c.beginPath(); c.rect(0, 0, pw, ph); c.clip();
    this.onPaint?.(c, pw, ph);
    if (this.showTrades) this.paintTrades(c, pw);
    c.font = '11px Mono, monospace'; c.textAlign = 'left'; c.textBaseline = 'alphabetic';
    for (const d of this.draft ? [...this.drawings, this.draft] : this.drawings) {
      const y = d.pts.map((q) => this.candles.priceToCoordinate(q.price)), x = d.pts.map((q) => this.x(q.time));
      if (y.includes(null) || x.includes(null)) continue;
      const on = d === this.selected || d === this.draft;
      c.strokeStyle = c.fillStyle = this.style.pen[on ? 1 : 0]; c.lineWidth = on ? 2 : 1.3;
      const line = (x1, y1, x2, y2) => { c.beginPath(); c.moveTo(x1, y1); c.lineTo(x2, y2); c.stroke(); };
      if (d.type === 'hline') { line(0, y[0], pw, y[0]); c.fillText(d.pts[0].price.toFixed(this.digits), 8, y[0] - 5); }
      if (d.type === 'trend') line(x[0], y[0], x[1], y[1]);
      if (d.type === 'rect') { c.globalAlpha = 0.12; c.fillRect(x[0], y[0], x[1] - x[0], y[1] - y[0]); c.globalAlpha = 1; c.strokeRect(x[0], y[0], x[1] - x[0], y[1] - y[0]); }
      if (d.type === 'fib') for (const f of FIBS) {
        const fy = y[1] + (y[0] - y[1]) * f, price = d.pts[1].price + (d.pts[0].price - d.pts[1].price) * f;
        c.globalAlpha = 0.85; line(Math.min(...x), fy, Math.max(...x), fy); c.globalAlpha = 1;
        c.fillText(`${f}  ${price.toFixed(this.digits)}`, Math.min(...x) + 4, fy - 4);
      }
      if (on) d.pts.forEach((_, i) => { c.beginPath(); c.arc(d.type === 'hline' ? pw / 2 : x[i], y[i], 4.5, 0, 7); c.fill(); });
    }
    if (this.drag?.kind === 'level' && this.drag.moved) {
      const y = this.candles.priceToCoordinate(this.drag.price);
      c.strokeStyle = c.fillStyle = this.drag.field === 'tp' ? UP : DOWN; c.setLineDash([5, 4]);
      c.beginPath(); c.moveTo(0, y); c.lineTo(pw, y); c.stroke();
      c.fillText(`${this.drag.field.toUpperCase()} ${this.drag.price.toFixed(this.digits)}  release to set`, 10, y - 6);
    }
    c.restore();
  }
}
