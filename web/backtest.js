// Backtest window: starts the test on the server, shows progress, then the result.
const $ = (id) => document.getElementById(id);
const make = (tag, text = '', cls = '') => { const e = document.createElement(tag); e.textContent = text; if (cls) e.className = cls; return e; };
const money = (v, sign) => (sign && v > 0 ? '+' : '') + v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const tone = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '');
const when = (t) => new Date(t * 1000).toLocaleString('en-GB', { timeZone: 'UTC', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });

const CURRENCY = /^(EUR|GBP|AUD|NZD|USD|CAD|CHF|JPY){2}/;
const METAL = /^XA[UG]/;
const TF = { M1: 60, M5: 300, M15: 900, H1: 3600 };
let chart, series, timer, shown = null, candles, bars, marks, lines = [], result = null, tf = 'M1', picked = -1, limit = 100;

function groups(live) {
  const all = live.markets.map((m) => m.symbol), metals = all.filter((s) => METAL.test(s)), pairs = all.filter((s) => CURRENCY.test(s));
  return [
    [`This chart (${live.symbol})`, [live.symbol]],
    ['Gold and silver', metals],
    ['Main currencies', pairs.filter((s) => s.includes('USD'))],
    ['All currencies', pairs],
    ['Indices', all.filter((s) => !metals.includes(s) && !pairs.includes(s))],
    ['All robot markets', all],
  ].filter(([, list]) => list.length);
}

export function setupBacktest(getLive, post, toast) {
  let choices = [];
  $('backtest').onclick = () => {
    const live = getLive();
    if (!live) return;
    choices = groups(live);
    const old = $('btmarkets').selectedIndex;
    $('btmarkets').replaceChildren(...choices.map(([name, list]) => make('option', list.length > 1 ? `${name} (${list.length})` : name)));
    $('btmarkets').selectedIndex = old > 0 && old < choices.length ? old : 0;
    if (live.account && !$('btbalance').dataset.touched) $('btbalance').value = Math.round(live.account.balance);
    $('btbox').showModal();
    poll();
  };
  $('btbalance').oninput = () => { $('btbalance').dataset.touched = '1'; };
  $('btclose').onclick = () => $('btbox').close();
  $('btsymbol').onchange = () => { picked = -1; loadCandles(); };
  $('bttfs').onclick = (e) => { if (e.target.dataset.tf) { tf = e.target.dataset.tf; loadCandles(); } };
  $('btmove').onclick = (e) => {
    const go = e.target.dataset.go;
    if (go === undefined) return;
    if (go === '0') return choose(-1);
    const mine = result.trades.map((t, i) => i).filter((i) => result.trades[i].symbol === $('btsymbol').value), at = mine.indexOf(picked);
    if (mine.length) choose(mine[at < 0 ? (go === '1' ? 0 : mine.length - 1) : Math.min(mine.length - 1, Math.max(0, at + +go))]);
  };
  $('btfilter').onchange = () => { limit = 100; drawTrades(); };
  $('btmore').onclick = () => { limit += 300; drawTrades(); };
  $('bttrades').onclick = (e) => { const tr = e.target.closest('tr[data-i]'); if (tr) { choose(+tr.dataset.i); $('btcandles').scrollIntoView({ block: 'center', behavior: 'smooth' }); } };
  $('btcsv').onclick = () => {
    const keys = ['symbol', 'side', 'orders', 'lots', 'opened', 'closed', 'entry', 'exit', 'stop', 'target', 'why', 'profit', 'balance'], stamp = (t) => new Date(t * 1000).toISOString().slice(0, 19).replace('T', ' ');
    const text = [keys.join(), ...result.trades.map((t) => keys.map((k) => (k === 'side' ? (t.side > 0 ? 'BUY' : 'SELL') : k === 'opened' || k === 'closed' ? stamp(t[k]) : t[k])).join())].join('\r\n');
    const a = make('a'); a.href = URL.createObjectURL(new Blob([text], { type: 'text/csv' })); a.download = 'astra-backtest.csv'; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  $('btform').onsubmit = async (e) => {
    e.preventDefault();
    try {
      if ($('btrun').dataset.running) return void await post('backtest/cancel');
      await post('backtest', { symbols: choices[$('btmarkets').selectedIndex][1], days: +$('btdays').value, balance: +$('btbalance').value, commission: +$('btcommission').value });
      poll();
    } catch (error) { toast(error.message, true); }
  };
}

async function poll() {
  clearTimeout(timer);
  const state = await fetch('/api/backtest').then((r) => r.json()).catch(() => null);
  if (!state) return;
  $('btprogress').hidden = !state.running;
  $('btbar').style.width = `${state.progress}%`;
  $('btstep').textContent = `${state.text} (${state.progress}%)`;
  $('btrun').textContent = state.running ? 'Cancel' : 'Run backtest';
  if (state.running) $('btrun').dataset.running = '1'; else delete $('btrun').dataset.running;
  $('bterror').textContent = state.error || '';
  $('btresult').hidden = !state.result;
  const key = state.result && `${state.result.from}${state.result.net}${state.result.baskets}${state.result.markets.length}${state.result.days}`;
  if (state.result && key !== shown) { shown = key; show(state.result); }
  if (state.running) shown = null;
  if (state.running && $('btbox').open) timer = setTimeout(poll, 400);
}

function table(id, names, rows) {
  const head = make('tr'), body = rows.map((cells) => { const tr = make('tr'); tr.append(...cells.map(([text, cls]) => make('td', text, cls))); return tr; });
  head.append(...names.map((n) => make('th', n)));
  $(id).replaceChildren(head, ...body);
}

function show(r) {
  result = r; picked = -1; limit = 100;
  const days = `${r.days} day${r.days > 1 ? 's' : ''}`;
  $('btverdict').textContent = !r.baskets ? `The robot found no trades in ${days} with these settings.`
    : r.net > 0 ? `Made ${money(r.net)} in ${days} of past prices. A few good days do not prove it keeps working.`
      : `Lost ${money(-r.net)} in ${days} of past prices. Do not use these settings with real money.`;
  $('btverdict').className = `btverdict ${tone(r.net)}`;
  const tiles = [['Net result', money(r.net, true), tone(r.net)], ['Return', `${r.return_pct}%`, tone(r.return_pct)], ['Baskets', String(r.baskets)], ['Won', `${r.win_rate}%`],
    ['Profit factor', r.profit_factor === null ? '-' : String(r.profit_factor)], ['Largest drop', `${r.max_drawdown_pct}%`], ['Average win', money(r.avg_win, true)], ['Average loss', money(r.avg_loss)], ['Average time', `${r.avg_seconds}s`], ['Paid for spread', money(-r.cost), 'down'], ['Without that cost', money(r.net + r.cost, true), tone(r.net + r.cost)]];
  $('bttiles').replaceChildren(...tiles.map(([k, v, cls = '']) => { const d = make('div'); d.append(make('dt', k), make('dd', v, cls)); return d; }));

  $('btproof').textContent = `Tested on ${r.ticks.toLocaleString('en-US')} real price ticks from ${r.server}, ${when(r.from)} to ${when(r.to)} (broker time).`;

  const points = new Map([[Math.floor(r.from), r.start], ...r.curve.map(([t, v]) => [Math.floor(t), v])]);
  if (!chart) {
    chart = LightweightCharts.createChart($('btchart'), {
      autoSize: true, layout: { background: { color: 'transparent' }, textColor: '#4d6b76', fontFamily: 'Mono, monospace', attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { color: '#cfe4ea' } }, rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false, timeVisible: true },
    });
    series = chart.addSeries(LightweightCharts.LineSeries, { color: '#0277bd', lineWidth: 2, priceLineVisible: false, lastValueVisible: true });
    chart.subscribeCrosshairMove((p) => { const v = p.seriesData.get(series); $('btread').textContent = v ? `${when(p.time)}  ${money(v.value)}` : $('btread').dataset.rest; });
    chart.startLine = series.createPriceLine({ price: r.start, color: '#4d6b76', lineWidth: 1, lineStyle: 2, axisLabelVisible: false, title: 'start' });
  }
  chart.startLine.applyOptions({ price: r.start });
  series.setData([...points].sort((a, b) => a[0] - b[0]).map(([time, value]) => ({ time, value })));
  chart.timeScale().fitContent();
  $('btread').dataset.rest = `${when(r.from)} to ${when(r.to)} (broker time)`;
  $('btread').textContent = $('btread').dataset.rest;

  table('btmarketsout', ['Market', 'Baskets', 'Won', 'Net'], [...r.markets].sort((a, b) => (b.baskets > 0) - (a.baskets > 0) || b.net - a.net).map((m) => [[m.symbol], [String(m.baskets)], [m.baskets ? `${m.win_rate}%` : '-'], [money(m.net, true), tone(m.net)]]));
  const part = (id, title, rows, name = (x) => x) => table(id, [title, 'Baskets', 'Won', 'Net'], rows.map((x) => [[name(x.name)], [String(x.baskets)], [`${x.win_rate}%`], [money(x.net, true), tone(x.net)]]));
  part('btexits', 'Closed by', [...r.by_exit, ...r.by_side], (n) => (n === 'BUY' || n === 'SELL' ? `${n} trades` : n)); part('btdaysout', 'Day', r.by_day);
  const traded = r.markets.filter((m) => m.baskets), names = (traded.length ? traded : r.markets).map((m) => m.symbol);
  $('btsymbol').replaceChildren(...names.map((n) => make('option', n))); $('btsymbol').hidden = names.length < 2;
  drawTrades(); loadCandles();
  $('btnotes').textContent = [r.problems.length ? `Left out: ${r.problems.join('; ')}.` : '', r.locked_days ? `The daily loss limit stopped the robot on ${r.locked_days} of the days.` : '', r.skipped ? `${r.skipped} entries skipped because the lot or margin did not fit.` : ''].join(' ');
}

// ---- every trade as a table row
function drawTrades() {
  const want = $('btfilter').value, digits = Object.fromEntries(result.markets.map((m) => [m.symbol, m.digits]));
  const rows = result.trades.map((t, i) => [t, i]).filter(([t]) => !want || (want === 'won') === t.profit > 0).reverse(), part = rows.slice(0, limit);
  table('bttrades', ['Opened', 'Trade', 'Orders', 'Lots', 'Entry', 'Stop', 'Target', 'Exit', 'Held', 'Closed by', 'Result', 'Balance'], part.map(([t]) => {
    const p = (v) => [v.toFixed(digits[t.symbol])];
    return [[whenSeconds(t.opened)], [`${t.side > 0 ? 'BUY' : 'SELL'} ${t.symbol}`, t.side > 0 ? 'up' : 'down'], [String(t.orders)], [String(t.lots)], p(t.entry), p(t.stop), p(t.target), p(t.exit), [`${(t.closed - t.opened).toFixed(0)}s`], [t.why], [money(t.profit, true), tone(t.profit)], [money(t.balance)]];
  }));
  [...$('bttrades').rows].slice(1).forEach((tr, n) => { tr.dataset.i = part[n][1]; tr.classList.toggle('on', part[n][1] === picked); });
  $('btmore').hidden = rows.length <= limit; $('btmore').textContent = `Show more (${rows.length - limit} left)`;
}
const whenSeconds = (t) => new Date(t * 1000).toLocaleString('en-GB', { timeZone: 'UTC', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' });

// ---- the trades on the broker's own candles
async function loadCandles() {
  const symbol = $('btsymbol').value;
  $('bttfs').querySelectorAll('button').forEach((b) => b.classList.toggle('on', b.dataset.tf === tf));
  if (!candles) {
    candles = LightweightCharts.createChart($('btcandles'), {
      autoSize: true, layout: { background: { color: 'transparent' }, textColor: '#3f5f6b', fontFamily: 'Mono, monospace', attributionLogo: false },
      grid: { vertLines: { color: 'rgba(120,180,200,.22)' }, horzLines: { color: 'rgba(120,180,200,.22)' } }, crosshair: { mode: 0 }, rightPriceScale: { borderColor: '#a9cfdb' }, timeScale: { borderColor: '#a9cfdb', timeVisible: true },
    });
    bars = candles.addSeries(LightweightCharts.CandlestickSeries, { upColor: '#4fb82f', wickUpColor: '#4fb82f', downColor: '#e5484d', wickDownColor: '#e5484d', borderVisible: false, priceLineVisible: false });
    marks = LightweightCharts.createSeriesMarkers(bars, []);
    let wait; candles.timeScale().subscribeVisibleTimeRangeChange(() => { clearTimeout(wait); wait = setTimeout(drawMarks, 60); });
  }
  const answer = await fetch(`/api/backtest/candles?symbol=${encodeURIComponent(symbol)}&tf=${tf}`).then((r) => r.json()).catch(() => null);
  if (symbol !== $('btsymbol').value) return;
  if (!Array.isArray(answer)) { $('btpicked').textContent = answer?.detail || 'The candles could not be loaded.'; bars.setData([]); return; }
  const digits = result.markets.find((m) => m.symbol === symbol).digits;
  bars.applyOptions({ priceFormat: { type: 'price', precision: digits, minMove: 10 ** -digits } });
  bars.setData(answer); bars.all = answer; choose(picked);
}
function drawMarks() {
  const range = candles.timeScale().getVisibleRange(), step = TF[tf], slot = (t) => Math.floor(t / step) * step;
  if (!range || !result) return;
  const mine = result.trades.map((t, i) => [t, i]).filter(([t]) => t.symbol === $('btsymbol').value && t.closed >= range.from && t.opened <= range.to + step), named = picked < 0 && mine.length <= 25, list = [];
  for (const [t, i] of mine) {
    if (picked >= 0 && i !== picked && mine.length > 25) continue;
    const up = t.side > 0, big = i === picked;
    list.push({ time: slot(t.opened), position: up ? 'belowBar' : 'aboveBar', shape: up ? 'arrowUp' : 'arrowDown', color: up ? '#2f8f17' : '#c62828', size: big ? 2 : 1, text: named || big ? (up ? 'BUY' : 'SELL') : '' });
    list.push({ time: slot(t.closed), position: up ? 'aboveBar' : 'belowBar', shape: 'circle', color: t.profit > 0 ? '#2f8f17' : '#c62828', size: big ? 1.4 : 0.7, text: named || big ? `CLOSE ${money(t.profit, true)}` : '' });
  }
  marks.setMarkers(list.sort((a, b) => a.time - b.time));
}
function choose(i) {
  picked = i;
  const t = result.trades[i], ts = candles.timeScale();
  lines.forEach((l) => bars.removePriceLine(l)); lines = [];
  if (!t) {
    $('btpicked').textContent = result.baskets ? 'Arrows are entries and circles are exits. Click a trade in the table to see it on the chart.' : 'No trades to show on the chart.';
    ts.fitContent();
  } else {
    if (t.symbol !== $('btsymbol').value) { $('btsymbol').value = t.symbol; loadCandles(); return; }
    const d = result.markets.find((m) => m.symbol === t.symbol).digits;
    for (const [price, color, title] of [[t.entry, '#0277bd', 'entry'], [t.exit, t.profit > 0 ? '#2f8f17' : '#c62828', 'exit'], [t.stop, '#c62828', 'stop'], [t.target, '#2f8f17', 'target']]) lines.push(bars.createPriceLine({ price, color, title, lineWidth: 1, lineStyle: title === 'entry' || title === 'exit' ? 0 : 2 }));
    $('btpicked').textContent = `${t.side > 0 ? 'BUY' : 'SELL'} ${t.lots} lot ${t.symbol} at ${t.entry.toFixed(d)} on ${whenSeconds(t.opened)}. Closed at ${t.exit.toFixed(d)} after ${(t.closed - t.opened).toFixed(0)}s by ${t.why}: ${money(t.profit, true)}.`;
    const at = bars.all.findIndex((b) => b.time + TF[tf] > t.opened);
    if (at >= 0) ts.setVisibleLogicalRange({ from: at - 30, to: at + 25 });
  }
  drawMarks(); drawTrades();
}
