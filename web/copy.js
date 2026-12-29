// Copy Trading screen: 20 real top traders, what they hold now, and what the robot copies from them.
const $ = (id) => document.getElementById(id);
const make = (tag, text = '', cls = '') => { const e = document.createElement(tag); e.textContent = text; if (cls) e.className = cls; return e; };
const put = (el, text) => { if (el.textContent !== text) el.textContent = text; };
const tone = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '');
const big = (v) => { const a = Math.abs(v), s = v < 0 ? '-' : ''; return s + (a >= 1e6 ? `${(a / 1e6).toFixed(1)}M` : a >= 1e3 ? `${Math.round(a / 1e3)}K` : a.toFixed(0)); };
const pct = (v) => `${v > 0 ? '+' : ''}${v.toFixed(1)}%`;
const long = (s) => (s === null ? '-' : s < 3600 ? `${Math.max(1, Math.round(s / 60))} min` : s < 172800 ? `${(s / 3600).toFixed(1)} h` : `${Math.round(s / 86400)} days`);
const clock = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

const when = (t) => { const d = new Date(t * 1000); return `${d.toDateString() === new Date().toDateString() ? '' : `${d.toLocaleDateString([], { day: 'numeric', month: 'short' })}, `}${clock(t)}`; };

function fill(body, rows, columns, build) {
  while (body.childElementCount < rows.length) { const tr = make('tr'); for (let i = 0; i < columns; i++) tr.append(make('td')); build?.(tr); body.append(tr); }
  while (body.childElementCount > rows.length) body.lastChild.remove();
  rows.forEach((cells, i) => cells.forEach((cell, n) => { if (!cell) return; const [text, cls = ''] = cell, td = body.children[i].children[n]; put(td, String(text)); if (td.className !== cls) td.className = cls; }));
}

export function setupCopy({ post, act, showSymbol, order }) {
  let on = false, data = null, timer, optionsKey = '', onlyTrader = '', shownTrader = '', filter = localStorage.getItem('copyfilter') || 'mine';
  const FILTERS = { mine: ['Your broker\'s markets', (r) => r.symbol], all: ['All', () => true], buy: ['Buy', (r) => r.side === 'BUY'], sell: ['Sell', (r) => r.side === 'SELL'], now: ['You can take it now', (r) => r.lot], other: ['Not at your broker', (r) => !r.symbol] };
  const save = async (changes) => { data.options = await post('copy/options', changes); await poll(); };
  const toggle = (id) => { const off = new Set(data.options.off); if (off.has(id)) off.delete(id); else off.add(id); return save({ off: [...off] }); };

  // one card for each idea. The button is there only while the server says that the idea is ready
  function drawAdvice(a, d) {
    if (!a) return;
    const go = a.ideas.filter((x) => x.side !== 'WAIT'), wait = a.ideas.filter((x) => x.side === 'WAIT'), box = $('ideas');
    put($('advicestate'), a.error || (a.busy ? 'The AI is thinking ...' : a.asked === null ? 'The first answer comes in about a minute' : `Last asked ${a.asked < 60 ? `${a.asked} seconds` : `${Math.round(a.asked / 60)} min`} ago, ${a.ideas[0]?.source || 'no open market to judge'}`));
    $('advicestate').classList.toggle('fresh', !a.error && a.ideas.length > 0);
    while (box.childElementCount > go.length) box.lastChild.remove();
    while (box.childElementCount < go.length) {
      const card = make('div', '', 'idea'), b = make('button');
      card.append(make('b'), make('span', '', 'sure'), make('p'), make('small'), b, make('em'));
      b.onclick = () => act(b, () => order(card.idea)); box.append(card);
    }
    go.forEach((x, i) => {
      const card = box.children[i], [name, sure, why, info, b, no] = card.children, f = (v) => v.toFixed(x.digits);
      card.idea = { ...x, symbol: x.symbol }; card.classList.toggle('sell', x.side === 'SELL'); card.classList.toggle('dull', !x.ready);
      put(name, `${x.side} ${x.symbol}`); put(sure, `${x.confidence}% sure`); put(why, x.reason);
      put(info, `${x.buyers} trader${x.buyers === 1 ? '' : 's'} on buy, ${x.sellers} on sell. Stop loss ${f(x.sl)}, take profit ${f(x.tp)}. ${x.lot ? `Can lose about ${x.lose.toFixed(2)}.` : ''}`);
      b.hidden = !x.ready; b.className = x.side === 'BUY' ? 'buy' : 'sell'; put(b, `${x.side === 'BUY' ? 'Buy' : 'Sell'} ${x.lot} ${x.symbol} at ${f(x.price)}`); put(no, x.why); no.hidden = x.ready;
    });
    const r = a.record, done = r.right + r.wrong;
    put($('airecord'), done ? `Checked with real prices: ${r.right} of ${done} finished suggestions reached the target before the stop (${Math.round(100 * r.right / done)}%). ${r.open} still open. More than half is needed to earn.` : `Every suggestion is checked with the real prices that follow. ${r.open ? `${r.open} still open, none finished yet.` : 'None yet.'}`);
    put($('noideas'), wait.length ? `The AI says wait for: ${wait.map((x) => x.symbol).join(', ')}` : go.length ? '' : d.traders.length ? 'No suggestion yet.' : 'The traders are being loaded first.');
  }

  const mine = (t, copied) => { const open = copied.filter((c) => c.trader === t.id).length, r = t.copies; return [open ? `${open} open` : '', r ? `${r.won} of ${r.copies} won, ${r.money > 0 ? '+' : ''}${r.money.toFixed(2)}` : ''].filter(Boolean).join(', ') || '-'; };

  function drawChips(d) {
    const box = $('copychips');
    if (!box.childElementCount) for (const key of Object.keys(FILTERS)) { const b = make('button'); b.type = 'button'; b.onclick = () => { filter = key; onlyTrader = ''; localStorage.setItem('copyfilter', key); draw(); }; box.append(b); }
    Object.entries(FILTERS).forEach(([key, [name, test]], i) => { put(box.children[i], `${name} (${d.rows.filter(test).length})`); box.children[i].classList.toggle('on', !onlyTrader && key === filter); });
  }

  // all traders together, one row for each market
  function drawCrowd(d) {
    const groups = new Map();
    for (const r of d.rows) if (r.symbol) { const g = groups.get(r.symbol) || { symbol: r.symbol, buyers: 0, sellers: 0, bought: 0, sold: 0, profit: 0 }; if (r.side === 'BUY') { g.buyers++; g.bought += r.value; } else { g.sellers++; g.sold += r.value; } g.profit += r.profit; groups.set(r.symbol, g); }
    const rows = [...groups.values()].sort((a, b) => b.buyers + b.sellers - a.buyers - a.sellers || b.bought + b.sold - a.bought - a.sold);
    fill($('crowdrows'), rows.map((g) => [[g.symbol], [g.buyers || '-', g.buyers ? 'up' : ''], [g.sellers || '-', g.sellers ? 'down' : ''], [big(g.bought)], [big(g.sold)], null, [`${g.profit > 0 ? '+' : ''}${big(g.profit)}`, tone(g.profit)]]), 7, (tr) => { const m = make('i', '', 'split2'); m.append(make('b')); tr.children[5].append(m, make('span')); tr.onclick = () => act(null, () => showSymbol(tr.dataset.symbol)); });
    rows.forEach((g, i) => { const tr = $('crowdrows').children[i], share = Math.round(100 * g.bought / (g.bought + g.sold || 1)), [bar, text] = tr.children[5].children; tr.dataset.symbol = g.symbol; bar.firstChild.style.width = `${share}%`; put(text, `${share}%`); });
    put($('nocrowd'), rows.length ? '' : 'The traders are being loaded.');
  }

  // ---- one trader
  function line(svg, points) {
    svg.replaceChildren();
    if (points.length < 2) return;
    const xs = points.map((p) => p[0]), ys = points.map((p) => p[1]), x0 = Math.min(...xs), x1 = Math.max(...xs), low = Math.min(0, ...ys), top = Math.max(0, ...ys), y = (v) => 106 - (v - low) / (top - low || 1) * 102;
    const add = (d, cls) => { const p = document.createElementNS('http://www.w3.org/2000/svg', 'path'); p.setAttribute('d', d); p.setAttribute('class', cls); svg.append(p); };
    const path = points.map((p, i) => `${i ? 'L' : 'M'}${((p[0] - x0) / (x1 - x0 || 1) * 400).toFixed(1)} ${y(p[1]).toFixed(1)}`).join('');
    add(`M0 ${y(0)}H400`, 'zero'); add(path, ys.at(-1) >= 0 ? 'gain' : 'fall');
  }
  function drawTrader() {
    const t = data?.traders.find((x) => x.id === shownTrader);
    if (!t || !$('trader').open) return;
    put($('tname'), t.label); put($('tpublic'), `${t.public ? `Public name: ${t.public}. ` : 'This trader chose no public name. '}Address ${t.id}`);
    const cells = [['Account', `${big(t.value)} USD`], ['Last 30 days', pct(t.month)], ['Last 7 days', pct(t.week)], ['Earned in total', `${big(t.ever)} USD`], ['Deepest fall, 30 days', t.drop === null || t.drop === undefined ? '-' : `-${t.drop.toFixed(1)}%`], ['Trades won', t.won === null ? 'few trades' : `${t.won}% of ${t.trades}`],
      ['Average win', t.win ? big(t.win) : '-'], ['Average loss', t.loss ? `-${big(t.loss)}` : '-'], ['Won per 1 USD lost', t.factor?.toFixed(2) ?? '-'], ['Usual time in a trade', long(t.hold)], ['Finished trades a day', t.per_day], ['Money in trades / account', `${t.lever.toFixed(1)}x`], ['Open trades', `${t.open}, ${t.floating > 0 ? '+' : ''}${big(t.floating)}`], ['Last trade', t.last ? when(t.last) : '-'], ['Your copies', mine(t, Object.values(data.owners))]];
    const box = $('tstats');
    while (box.childElementCount < cells.length) { const c = make('div'); c.append(make('small'), make('b')); box.append(c); }
    cells.forEach(([k, v], i) => { put(box.children[i].children[0], k); put(box.children[i].children[1], String(v)); });
    put($('tfollow'), t.on ? 'Copying is on. Switch off' : 'Switch copying on');
  }
  async function openTrader(id) {
    shownTrader = id; const t = data.traders.find((x) => x.id === id);
    $('tnick').value = t.nick; $('tnick').placeholder = t.label; $('trader').showModal(); drawTrader();
    fill($('trecent'), [], 7); put($('tnone'), 'Loading ...'); line($('tmonth'), []); line($('tever'), []); put($('tmonthcap'), 'Profit, last 30 days'); put($('tevercap'), 'Profit since the start');
    try {
      const res = await fetch(`/api/copy/trader?id=${encodeURIComponent(id)}`), p = await res.json();
      if (!res.ok) throw new Error(p.detail);
      if (shownTrader !== id) return;
      for (const [svg, cap, w, text] of [['tmonth', 'tmonthcap', p.month, 'Profit, last 30 days'], ['tever', 'tevercap', p.ever, 'Profit since the start']]) { line($(svg), w.points); if (w.points.length) put($(cap), `${text}: ${big(w.points.at(-1)[1])} USD`); }
      fill($('trecent'), p.recent.map((x) => [[when(x.close)], [x.coin], [x.side, x.side === 'BUY' ? 'up' : 'down'], [Number(x.entry.toPrecision(6))], [Number(x.exit.toPrecision(6))], [long(x.close - x.open)], [`${x.profit > 0 ? '+' : ''}${big(x.profit)}`, tone(x.profit)]]), 7);
      put($('tnone'), p.recent.length ? '' : 'No finished trade is known.');
    } catch (e) { put($('tnone'), e.message || 'The data did not come. Try again.'); }
  }

  function draw() {
    const d = data;
    if (!d) return;
    put($('copystate'), d.error || d.status);
    $('copystate').classList.toggle('fresh', !d.error && d.traders.some((t) => t.age !== null && t.age < 45));
    drawAdvice(d.advice, d);
    const none = d.traders.length > 0 && d.traders.every((t) => !t.on);
    $('alloff').hidden = !none; $('followall').hidden = d.traders.every((t) => t.on); $('followno').hidden = none;
    const copied = Object.values(d.owners), names = new Map(d.traders.map((t) => [t.id, t]));
    fill($('traderrows'), d.traders.map((t, i) => [[i + 1], [t.label, t.public || t.nick ? 'named' : ''], null, [(t.markets || []).slice(0, 3).join(', ') || '-', 'dimmed'], [big(t.value)], [big(t.before)], [pct(t.month), tone(t.month)], [pct(t.week), tone(t.week)], [t.drop === null || t.drop === undefined ? 'loading' : `-${t.drop.toFixed(1)}%`, t.drop > 25 ? 'down' : ''], [t.won === null ? 'few trades' : `${t.won}%`], [t.factor === null || t.factor === undefined ? '-' : t.factor.toFixed(2), t.factor >= 1 ? 'up' : t.factor ? 'down' : ''], [long(t.hold)], [t.open], [mine(t, copied), tone(t.copies?.money || 0)]]), 14, (tr) => {
      const b = make('button', '', 'switch'); b.type = 'button'; b.setAttribute('role', 'switch'); tr.children[2].append(b);
      b.onclick = (e) => { e.stopPropagation(); act(b, () => toggle(tr.dataset.id)); };
      tr.onclick = () => openTrader(tr.dataset.id);
    });
    d.traders.forEach((t, i) => { const tr = $('traderrows').children[i]; tr.dataset.id = t.id; tr.className = `${t.on ? '' : 'off'}${onlyTrader === t.id ? ' chosen' : ''}`; const b = tr.children[2].firstChild; put(b, t.on ? 'On' : 'Off'); b.classList.toggle('on', t.on); b.setAttribute('aria-checked', t.on); b.setAttribute('aria-label', `Copy ${t.label}`); b.title = t.on ? 'The robot may copy this trader. Click to switch off.' : 'The robot does not copy this trader. Click to switch on.'; });
    drawTrader(); drawCrowd(d);
    put($('notraders'), d.traders.length ? '' : d.error || d.status);

    const rows = d.rows.filter((r) => (onlyTrader ? r.trader === onlyTrader : (FILTERS[filter] || FILTERS.mine)[1](r)));
    drawChips(d);
    put($('copyfilter'), onlyTrader ? `Only ${names.get(onlyTrader)?.label}` : 'Click a trade to see its chart.');
    fill($('copyrows'), rows.map((r) => [[r.label], [r.symbol || r.coin], [r.side, r.side === 'BUY' ? 'up' : 'down'], [big(r.value)], [r.entry.toFixed(r.digits)], [r.price ? r.price.toFixed(r.digits) : '-'], [`${r.profit > 0 ? '+' : ''}${big(r.profit)}`, tone(r.profit)], [`${r.with} / ${r.against}`], [r.why === 'copied' ? 'Copied by the robot' : r.why === 'copy now' ? 'Can be copied now' : `Not copied: ${r.why}`, r.why === 'copied' || r.why === 'copy now' ? 'up' : 'dimmed'], null]), 10, (tr) => {
      const b = make('button'), small = make('small'); tr.lastChild.className = 'take'; tr.lastChild.append(b, small);
      b.onclick = (e) => { e.stopPropagation(); act(b, () => order(tr.trade)); };
      tr.onclick = () => { if (tr.dataset.symbol) act(null, () => showSymbol(tr.dataset.symbol)); }; });
    rows.forEach((r, i) => { const tr = $('copyrows').children[i], [b, small] = tr.lastChild.children; tr.dataset.symbol = r.symbol || ''; tr.trade = { ...r, live: true };
      b.hidden = !r.lot; small.hidden = !r.lot && !r.no; if (!r.lot) { put(small, r.no ? `Not possible: ${r.no}` : ''); return; }
      b.className = r.side === 'BUY' ? 'buy' : 'sell'; put(b, `${r.side === 'BUY' ? 'Buy' : 'Sell'} ${r.lot}`); put(small, `can lose ${r.lose.toFixed(0)}`); b.title = `Stop loss ${r.sl.toFixed(r.digits)}, take profit ${r.tp ? r.tp.toFixed(r.digits) : 'none'}. It also closes when this trader closes.`; });
    put($('nocopyrows'), rows.length ? '' : d.traders.length ? 'Nothing in this list now.' : 'The traders are being loaded.');

    fill($('moverows'), d.moves.map((m) => [[when(m.time)], [m.label], [`${m.what} ${m.side}`, m.what === 'closed' ? '' : m.side === 'BUY' ? 'up' : 'down'], [m.symbol || m.coin], [Number(m.price.toPrecision(6))]]), 5);
    put($('nomoves'), d.moves.length ? '' : 'No change yet. Every new, bigger, smaller or closed trade appears here a few seconds after it happens.');

    const key = JSON.stringify(d.options);
    if (key !== optionsKey) { optionsKey = key; $('cpositions').value = d.options.positions; $('cstop').value = d.options.stop; $('clate').value = d.options.late; $('ccut').value = d.options.cut; $('clock2').value = d.options.lock;
      const style = d.options.style, short = style === 'short'; $('copystylebox').hidden = !style; $('shortfields').hidden = !short;
      if (style) {
        $('chours').value = d.options.hours; $('creach').value = d.options.reach; $('cfresh').value = d.options.fresh;
        $('copystyle').querySelectorAll('button').forEach((b) => { b.classList.toggle('on', b.dataset.copystyle === style); b.setAttribute('aria-pressed', b.dataset.copystyle === style); });
        put($('cstopname'), short ? 'Largest stop loss (% of the price)' : 'Stop loss (% of the price)');
        put($('copyends'), short ? `Closes at its take profit or stop loss, when that trader closes, or after ${d.options.hours} hours at the latest` : 'Closes when that trader closes, or at the stop loss');
        put($('copynote'), short ? 'Short trades: the stop is as far away as the market moved in the last hour. Tested on 74 trades these traders really opened, on your broker\'s prices: 53% won and a copy gained 0.08 of its risk on average. That is too small and too few trades to be proof. Waiting for the trader to close lost 0.05 on average, and the worst one fell 12% of the price. The lot comes from Risk settings.' : 'The stop is far away, so the lot is small. Tested on 74 real trades: 49% won, a copy lost a little on average, and the worst one fell 12% of the price before the trader closed. The lot comes from Risk settings.');
      } }
  }

  async function poll() {
    clearTimeout(timer);
    if (!on) return;
    try { const res = await fetch(`/api/copy${document.hidden ? '' : '?watch=true'}`); if (res.ok && on) { data = await res.json(); draw(); } } catch { /* the page shows that the server is gone */ }
    timer = setTimeout(poll, 2000);
  }
  $('copyform').onsubmit = (e) => { e.preventDefault(); act(e.submitter, async () => { await post('copy/options', { positions: +$('cpositions').value, stop: +$('cstop').value, late: +$('clate').value, cut: +$('ccut').value, lock: +$('clock2').value, ...(data.options.style === 'short' ? { hours: +$('chours').value, reach: +$('creach').value, fresh: +$('cfresh').value } : {}) }); await poll(); }, 'Saved. It counts from the next copy.'); };

  $('copystyle').onclick = (e) => { const style = e.target.dataset.copystyle; if (style) act(e.target, () => save({ style }), style === 'short' ? 'Copies are short trades now' : 'Copies stay open until the trader closes'); };
  $('followall').onclick = (e) => act(e.currentTarget, () => save({ off: [] }), 'All traders are switched on');
  $('followno').onclick = (e) => act(e.currentTarget, () => save({ off: data.traders.map((t) => t.id) }), 'All traders are switched off');
  $('tfollow').onclick = (e) => act(e.currentTarget, () => toggle(shownTrader));
  $('tonly').onclick = () => { onlyTrader = shownTrader; $('trader').close(); draw(); $('copytrades').scrollIntoView({ behavior: 'smooth' }); };
  $('tclose').onclick = () => $('trader').close();
  $('tform').onsubmit = (e) => { e.preventDefault(); act(e.submitter, () => save({ names: { ...data.options.names, [shownTrader]: $('tnick').value } }), 'Name saved'); };

  return { get on() { return on; }, owner: (symbol) => data?.owners?.[symbol]?.label || '', show(next) { on = next; document.body.classList.toggle('copy', on); poll(); } };
}
