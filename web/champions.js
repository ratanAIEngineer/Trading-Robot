// CHAMPIONS screen. Everything shown here comes from /api/champions, nothing is calculated or invented in the page.
const $ = (id) => document.getElementById(id);
const make = (tag, text = '', cls = '') => { const e = document.createElement(tag); e.textContent = text; if (cls) e.className = cls; return e; };
const put = (el, text) => { if (el.textContent !== text) el.textContent = text; };
const cls = (el, name) => { if (el.className !== name) el.className = name; };
const tone = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '');
const cash = (v, sign) => (v === null || v === undefined ? '-' : (sign && v > 0 ? '+' : '') + v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const when = (t) => new Date(t * 1000).toLocaleString('en-GB', { timeZone: 'UTC', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });  // broker time, like the chart
const range = (low, high) => (low === null || high === null ? 'too few trades' : `${low.toFixed(2)} to ${high.toFixed(2)}`);
const GROUPS = { robot: 'Robot', money: 'Money and safety', setup: 'Setup', exit: 'Stop and target', switch: 'Rules on or off' };
const CHOICES = { paper: 'Paper account', mt5: 'MetaTrader 5', single: 'Market on the chart', watchlist: 'My whole list', fixed: 'Fixed lot', risk: 'From risk %', both: 'Candle and price changes', candles: 'Candle only', off: 'Not needed' };
const ENV = { 'VALUE UP': 'Value moves up', 'VALUE DOWN': 'Value moves down', BALANCED: 'Balanced', TRANSITION: 'Unclear, no direction' };
const WAY = { 1: 'Up', '-1': 'Down', 0: 'No clear direction' };

function rows(body, list, columns, build) {
  while (body.childElementCount > list.length) body.lastChild.remove();
  while (body.childElementCount < list.length) { const tr = make('tr'); for (let i = 0; i < columns; i++) tr.append(make('td')); build?.(tr); body.append(tr); }
  list.forEach((cells, i) => cells.forEach((cell, n) => { if (!cell) return; const td = body.children[i].children[n]; put(td, String(cell[0])); cls(td, cell[1] || ''); }));
}
function facts(box, list) {
  if (box.childElementCount !== list.length) box.replaceChildren(...list.map(() => { const d = make('div'); d.append(make('dt'), make('dd')); return d; }));
  list.forEach(([k, v, c = ''], i) => { const [dt, dd] = box.children[i].children; put(dt, k); put(dd, v); cls(dd, c); });
}

export function setupChampions({ chart, post, act, toast, confirmLive, state, changed }) {
  let on = false, data = null, missing = false, timer, side = null, form = null, sent = '', levels = localStorage.getItem('chlevels') !== '0', test = null, testTimer;
  const get = (path) => fetch(`/api/${path}`).then((r) => (r.ok ? r.json() : Promise.reject(new Error(r.status))));

  async function poll() {
    clearTimeout(timer);
    if (!on) return;
    try {
      const fresh = await get('champions');
      const key = fresh.closed.map((t) => t.ticket).join(); data = fresh; missing = false;
      if (!form) await loadForm();
      if (key !== sent) { sent = key; changed(); }
    } catch (e) { if (e.message === '404') missing = true; }
    draw();
    timer = setTimeout(poll, 1000);
  }

  // ---- the setup that is looked at: the better side, or the one you clicked
  const shown = () => data?.answer?.sides[side || data.answer.best] || null;
  const f = (v) => (v === null || v === undefined ? '-' : v.toFixed(data.digits));

  function drawBar() {
    const s = state(), d = data, run = !!d?.running;
    put($('chstatus'), missing ? 'NOT READY' : d ? d.status : 'LOADING');
    $('chstatus').dataset.status = missing ? 'STOPPED' : d?.status || 'STOPPED';
    put($('chdetail'), missing ? 'Restart the app once to turn CHAMPIONS on.' : !s?.connected ? 'Waiting for prices from MetaTrader 5.' : d ? (run ? d.detail : 'Press Start CHAMPIONS. It watches first and trades only when every rule has passed.') : '');
    put($('chstart'), run ? 'Stop CHAMPIONS' : 'Start CHAMPIONS'); $('chstart').classList.toggle('running', run); $('chstart').disabled = missing || !d;
    const kind = d?.account?.kind;
    put($('chkind'), !d ? '' : { paper: 'Paper account, no real orders', 'app paper': 'Paper account of the app', demo: 'MetaTrader 5 demo account', real: 'REAL MONEY account' }[kind] || (d.options.execution === 'paper' ? 'Paper account' : 'MetaTrader 5'));
    cls($('chkind'), `pill ${kind === 'real' ? 'bad' : 'warn'}`);
    const others = d?.others || [], problem = d?.problem && s && s.now - d.problem.time < 60 ? `Order not placed. ${d.problem.text}` : '';
    $('chother').hidden = !others.length && !problem;
    put($('chother'), problem || `${{ classic: 'The first robot', ai: 'NOVA', copy: 'The copy robot' }[others[0]]} is running. Starting CHAMPIONS stops it first, because only one robot can work. Its open trades keep their stop loss.`);
  }

  function drawChecks() {
    const s = shown(), list = s?.checks || [];
    for (const b of $('chside').children) { const x = data?.answer?.sides[b.dataset.side], me = b.dataset.side === (side || data?.answer?.best); put(b, x ? `${b.dataset.side} ${x.passed} of ${x.checks.length}` : b.dataset.side); b.classList.toggle('on', me); b.setAttribute('aria-pressed', me); }
    const box = $('chchecks');
    if (box.childElementCount !== list.length) box.replaceChildren(...list.map(() => { const li = make('li'), t = make('div'); t.append(make('b'), make('span')); li.append(t, make('em')); return li; }));
    list.forEach((c, i) => { const li = box.children[i], [t, em] = li.children; cls(li, c.status.toLowerCase()); put(t.children[0], c.name + (c.needed ? '' : ' (not needed)')); put(t.children[1], c.text); put(em, c.status); });
    put($('chnochecks'), list.length ? '' : data?.error || 'Reading the candles.');
  }

  function drawDecision() {
    const a = data?.answer, s = shown(), p = s?.plan, m = data?.money, same = m && s && m.side === s.side;
    const said = a?.decision || 'NO TRADE';
    put($('chsay'), said); cls($('chsay'), said === 'BUY' ? 'up' : said === 'SELL' ? 'down' : '');
    put($('chenv'), a ? ENV[a.env] : ''); $('chenv').dataset.env = a?.env || '';
    put($('chcount'), s ? `${s.side}: ${s.passed} of ${s.checks.length} rules passed. This counts rules, it is not a chance of profit.` : '');
    facts($('chplan'), [['Entry', f(p?.entry)], ['Stop loss', f(p?.sl), 'down'], ['Take profit', f(p?.tp), 'up'], ['Reward after costs', p ? `${p.rr.toFixed(2)} R` : '-'],
      ['Lot', same ? String(m.lot) : '-'], ['Can lose', same ? cash(m.risk) : '-'], ['Can win, after costs', same ? cash(m.reward) : '-'], ['Costs', same ? cash(m.cost) : '-']]);
    const why = data?.explain || [], box = $('chwhy');
    if (box.childElementCount !== why.length) box.replaceChildren(...why.map(() => make('li')));
    why.forEach((t, i) => put(box.children[i], t));
  }

  function drawMarket() {
    const a = data?.answer, c = data?.context, s = shown(), v = a?.value, va = v?.now;
    if (!a || !c) return;
    const two = (list) => (list.length ? list.map(f).join(', before ') : '-'), src = c.source === 'volume' ? 'exchange volume' : 'time at price, not volume';
    facts($('chstructure'), [['H1', `${WAY[a.h1]}: ${a.h1_text}`], ['M15', `${WAY[a.m15]}: ${a.m15_text}`], ['Value', v.text], ['H1 swing high', two(c.swings.H1.high)], ['H1 swing low', two(c.swings.H1.low)], ['M15 swing high', two(c.swings.M15.high)], ['M15 swing low', two(c.swings.M15.low)]]);
    facts($('chlocation'), [['Previous day', c.day ? `${f(c.day.low)} to ${f(c.day.high)}` : '-'], ...c.sessions.map((x) => [`${x.name}${x.open ? ', open now' : ''}`, `${f(x.low)} to ${f(x.high)}`]),
      ['Value area', va ? `${f(va.val)} to ${f(va.vah)}` : 'not available'], ['Point of control', va ? f(va.poc) : 'not available'], ['Value area from', va ? `${src}, ${v.name}` : src],
      ['Premium or discount', s?.place === null || s?.place === undefined ? '-' : `${s.place <= 0.5 ? 'Discount' : 'Premium'}, ${Math.round(s.place * 100)}% of the H1 range`], [`Fib zone, ${s?.side || ''}`, s?.zone ? `${f(s.zone.from)} to ${f(s.zone.to)}` : 'no leg found']]);
    const get2 = (k) => s?.checks.find((x) => x.key === k) || { status: '-', text: '' }, line = (k) => `${get2(k).status}${get2(k).text ? `: ${get2(k).text}` : ''}`;
    facts($('chflow'), [['Swept level', s?.level ? `${s.level.name} at ${f(s.level.price)}` : 'none'], ['Swept side', s?.level ? (s.side === 'BUY' ? 'Below the lows, sellers may be trapped' : 'Above the highs, buyers may be trapped') : '-'], ['Reclaimed', s?.level ? (s.level.reclaimed ? 'Yes' : 'No') : '-'], ['State', s?.sweep || 'unavailable'],
      ['Trapped traders', line('trapped')], ['Aggression', line('effort')], ['No progress', line('noprogress')], ['Shift of dominance', line('shift')], ['Second attempt', line('second')]]);
    put($('chdata'), `Real bid and ask volume (delta), footprint, options and gamma data are not sent by MetaTrader 5, so they are not shown and not used. ${c.ticks ? 'Aggression is judged by candle size and by the number of price changes.' : 'This market sends no price-change count, so the strict aggression rule is unavailable.'} The value area uses ${src}.`);
  }

  function drawTrades() {
    const list = data?.open || [], d = (p) => p.digits ?? data.digits, n = (p, v) => (v ? v.toFixed(d(p)) : '-');
    put($('chopensum'), list.length ? `${list.length} open, ${cash(list.reduce((s, p) => s + p.profit, 0), true)} ${data.account?.currency || ''}` : '');
    put($('chnoopen'), list.length ? '' : 'No CHAMPIONS trade is open.');
    rows($('chopen'), list.map((p) => [[`${p.side} ${p.symbol}`, p.side === 'BUY' ? 'up' : 'down'], [p.volume], [n(p, p.price_open)], [n(p, p.price_current)], [n(p, p.first_sl)], [n(p, p.sl)], [n(p, p.tp)], [cash(p.risk)], [cash(p.reward)], [`${cash(p.profit, true)}`, tone(p.profit)], [p.r === undefined ? '-' : `${p.r.toFixed(2)} R`, tone(p.r)], null]), 12, (tr) => {
      const b = make('button', 'Close', 'ghost small'); tr.lastChild.append(b);
      b.onclick = () => act(b, async () => { const r = await post('champions/close', { ticket: tr.ticket }); toast(`Trade closed ${cash(r.profit, true)}`); await poll(); });
    });
    [...$('chopen').children].forEach((tr, i) => { tr.ticket = list[i].ticket; });
    const done = data?.closed || [];
    put($('chnoclosed'), done.length ? '' : 'No finished CHAMPIONS trade yet.');
    rows($('chclosed'), done.map((t) => [[when(t.closed)], [`${t.side} ${t.symbol}`, t.side === 'BUY' ? 'up' : 'down'], [t.lot], [t.entry.toFixed(t.digits)], [t.exit.toFixed(t.digits)], [t.first_sl.toFixed(t.digits)], [t.tp.toFixed(t.digits)], [t.why], [`${t.r.toFixed(2)} R`, tone(t.r)], [cash(t.profit, true), tone(t.profit)]]), 10);
    const s = data?.stats;
    if (s) facts($('chstats'), [['Finished trades', String(s.trades)], ['Result', cash(s.net, true), tone(s.net)], ['Win rate', s.trades ? `${Math.round((100 * s.won) / s.trades)}%` : '-'], ['Profit factor', s.profit_factor === null ? '-' : s.profit_factor.toFixed(2)], ['Deepest fall', cash(s.drawdown)], ['Average result', s.avg_r === null ? '-' : `${s.avg_r.toFixed(2)} R`, tone(s.avg_r)], ['True average may be', range(s.low, s.high)], ['Spread paid', cash(s.spread)], ['All costs, estimated', cash(s.costs)]]);
    put($('chsample'), !s || s.trades >= 100 ? '' : `${s.trades} trades are too few to know whether the rules earn money. Look again after 100 or more.`);
    $('chreset').hidden = data?.account?.kind !== 'paper';
  }

  function drawSignals() {
    const list = data?.signals || [];
    put($('chnosignals'), list.length ? '' : 'No level has been swept since the app started.');
    rows($('chsignals'), list.map((x) => [[when(x.time)], [`${x.side} ${x.symbol}`, x.side === 'BUY' ? 'up' : 'down'], [x.what], [ENV[x.env] || x.env], [x.why]]), 5);
    $('chothers').hidden = !data?.others_list?.length;
    rows($('chotherrows'), (data?.others_list || []).map((x) => [[x.symbol], [ENV[x.env] || x.env], [x.side, x.side === 'BUY' ? 'up' : 'down'], [`${x.passed} of 15`]]), 4, (tr) => { tr.onclick = () => act(null, () => post('symbol', { symbol: tr.firstChild.textContent })); });
  }

  function draw() {
    if (!on) return;
    drawBar();
    if (!data) return;
    drawChecks(); drawDecision(); drawMarket(); drawTrades(); drawSignals();
  }

  // ---- levels on the chart
  const paintOld = chart.onPaint;
  chart.onPaint = (c, w, h) => { paintOld?.(c, w, h); if (on && levels && data?.answer && data.symbol === chart.symbol) paint(c, w); };
  function paint(c, w) {
    const Y = (v) => chart.candles.priceToCoordinate(v), s = shown(), x = data.context, va = data.answer.value.now, used = [];
    c.save(); c.font = '600 11px Geist, sans-serif'; c.textBaseline = 'middle'; c.textAlign = 'left';
    const band = (a, b, color) => { const p = Y(a), q = Y(b); if (p !== null && q !== null) { c.fillStyle = color; c.fillRect(0, Math.min(p, q), w, Math.abs(q - p)); } };
    const line = (price, text, color, dash = [5, 4], wide = 1.2) => {
      const y = price ? Y(price) : null;
      if (y === null) return;
      c.strokeStyle = c.fillStyle = color; c.lineWidth = wide; c.setLineDash(dash); c.beginPath(); c.moveTo(0, y); c.lineTo(w, y); c.stroke(); c.setLineDash([]);
      let left = 8;
      while (used.some(([l, r, v]) => Math.abs(v - y) < 14 && l < left + c.measureText(text).width + 10 && r > left)) left += 120;   // labels never cover each other
      const long = c.measureText(text).width + 10; used.push([left, left + long, y]);
      c.fillStyle = 'rgba(255,255,255,.9)'; c.beginPath(); c.roundRect(left, y - 8, long, 16, 5); c.fill(); c.fillStyle = color; c.fillText(text, left + 5, y + 0.5);
    };
    if (va) band(va.val, va.vah, 'rgba(79, 195, 247, .10)');
    if (s?.zone) band(s.zone.from, s.zone.to, 'rgba(214, 158, 20, .16)');
    if (!data.open.some((p) => p.symbol === data.symbol)) {
      if (s?.plan) { line(s.plan.tp, 'Target', '#1b7a34', [], 1.8); line(s.plan.entry, `${s.side} entry`, '#01679d', [], 1.8); line(s.plan.sl, 'Stop', '#c62828', [], 1.8); }
    }
    if (s?.level) line(s.level.price, `Swept: ${s.level.name}`, '#8a3ab9', [], 1.8);
    if (va) { line(va.vah, 'Value area high', '#2b7fa8'); line(va.poc, 'Point of control', '#2b7fa8', [2, 3]); line(va.val, 'Value area low', '#2b7fa8'); }
    if (s?.zone) line(s.zone.mid, 'Fib zone', '#8a6200', [2, 3]);
    if (x?.day) { line(x.day.high, 'Previous day high', '#4d6b76'); line(x.day.low, 'Previous day low', '#4d6b76'); }
    for (const z of (x?.sessions || []).slice(0, 2)) { line(z.high, `${z.name} high`, '#7a8f98', [1, 4]); line(z.low, `${z.name} low`, '#7a8f98', [1, 4]); }
    c.restore();
  }

  // ---- settings, drawn from the server's own list
  async function loadForm() {
    const { schema, values } = await get('champions/options');
    form = schema;
    $('chfields').replaceChildren(...Object.entries(GROUPS).map(([group, title]) => {
      const box = make('fieldset'), grid = make('div', '', group === 'switch' ? 'checks' : 'fields'); box.append(make('legend', title), grid);
      for (const o of schema.filter((x) => x.group === group)) {
        const label = make('label'), input = make(o.choices ? 'select' : 'input'); input.name = o.key;
        if (o.choices) { input.append(...o.choices.map((c) => new Option(CHOICES[c] || c, c))); label.append(o.label, input); }
        else if (typeof o.first === 'boolean') { input.type = 'checkbox'; label.append(input, make('span', o.label)); }
        else { Object.assign(input, { type: 'number', min: o.low, max: o.high, step: 'any', required: true }); label.append(o.label, input); }
        grid.append(label);
      }
      return box;
    }));
    fillForm(values);
  }
  const fillForm = (values) => { for (const o of form) { const i = $('chform').elements[o.key]; if (typeof o.first === 'boolean') i.checked = values[o.key]; else i.value = values[o.key]; } };
  const say = (text) => { put($('chsaved'), text); setTimeout(() => put($('chsaved'), ''), 2500); };
  $('chform').onsubmit = (e) => { e.preventDefault(); act(e.submitter, async () => {
    const values = Object.fromEntries(form.map((o) => { const i = $('chform').elements[o.key]; return [o.key, typeof o.first === 'boolean' ? i.checked : o.choices ? i.value : +i.value]; }));
    if (values.execution === 'mt5' && data.options.execution !== 'mt5' && !confirm('From now on CHAMPIONS sends its orders to the account that is open in MetaTrader 5, not to its paper account. It still starts only when you press Start. Continue?')) return fillForm(data.options);
    fillForm(await post('champions/options', values)); say('Saved'); await poll();
  }); };
  $('chstandard').onclick = () => act($('chstandard'), async () => { fillForm({ ...Object.fromEntries(form.map((o) => [o.key, o.first])), execution: data.options.execution }); say('Standard values are filled in. Press Save.'); });

  // ---- buttons
  $('chstart').onclick = () => act($('chstart'), async () => {
    if (data.running) await post('robot', { action: 'stop', bot: 'champions' });
    else {
      const word = data.options.execution === 'mt5' ? await confirmLive('CHAMPIONS will place real orders by itself. You can lose real money.') : '';
      if (word === null) return;
      await post('robot', { action: 'start', bot: 'champions', confirm: word });
    }
    await poll();
  });
  $('chside').onclick = (e) => { const b = e.target.dataset.side; if (b) { side = b; draw(); } };
  $('chlevels').checked = levels; $('chlevels').onchange = () => { levels = $('chlevels').checked; localStorage.setItem('chlevels', levels ? '1' : '0'); };
  $('chreset').onclick = () => act($('chreset'), async () => { if (!confirm('Start again with a fresh paper account? The finished paper trades of CHAMPIONS are deleted.')) return; await post('champions/paper/reset'); await poll(); toast('The paper account is fresh again'); });

  // ---- backtest
  function drawTest() {
    if (!test) return;
    const r = test.result;
    $('chtrun').disabled = test.running; $('chtstop').hidden = !test.running; $('chtprogress').hidden = !test.running;
    $('chtbar').style.width = `${test.progress}%`; put($('chtstep'), test.text || ''); put($('chterror'), test.error || '');
    $('chtresult').hidden = !r;
    if (!r) return;
    const R = (v) => (v === null || v === undefined ? '-' : `${v > 0 ? '+' : ''}${v.toFixed(3)} R`), sure = r.low > 0 && r.last_part.avg_r > 0 && r.trades >= 100;
    put($('chtverdict'), !r.trades ? 'No setup passed every rule in this period.' : r.trades < 100 ? `Only ${r.trades} trades. That is too few to judge the rules.` : r.high < 0 ? 'The rules lost money in this test.' : sure ? 'Positive in this test, also in its last part. That is still no proof for the future.' : 'No proven advantage: the true average may be zero or below.');
    facts($('chttiles'), [['Trades', String(r.trades)], ['Average per trade', R(r.avg_r), tone(r.avg_r)], ['True average may be', range(r.low, r.high)], ['Win rate', `${r.win_rate}%`], ['Profit factor', r.profit_factor === null ? '-' : String(r.profit_factor)], ['Result', `${cash(r.net, true)} ${r.currency}`, tone(r.net)], ['Deepest fall', `${r.drawdown_pct}%`], ['Costs', cash(r.costs)]]);
    const line = (name, x) => [[name], [x.trades], [`${x.win_rate}%`], [R(x.avg_r), tone(x.avg_r)], [range(x.low, x.high)], [x.profit_factor ?? '-']];
    rows($('chtcompare'), [line('CHAMPIONS, whole test', r), line(`First part, until ${when(r.split_at)}`, r.first_part), line('Last part', r.last_part), [['Random entries with the same stops and targets'], ['-'], ['-'], [R(r.random_r), tone(r.random_r)], ['-'], ['-']],
      ...(r.existing ? [[[`First robot, last ${r.existing.days} days`], [r.existing.trades], [`${r.existing.win_rate}%`], [`${cash(r.existing.net, true)} ${r.currency}`, tone(r.existing.net)], ['-'], [r.existing.profit_factor ?? '-']]] : []), ...r.markets.map((m) => line(m.symbol, m)), ...r.by_exit.map((m) => line(`Exit: ${m.name}`, m))], 6);
    rows($('chttrades'), [...r.list].reverse().slice(0, 300).map((t) => [[when(t.opened)], [`${t.side} ${t.symbol}`, t.side === 'BUY' ? 'up' : 'down'], [t.entry.toFixed(t.digits)], [t.exit.toFixed(t.digits)], [t.level], [t.why], [R(t.r), tone(t.r)], [cash(t.profit, true), tone(t.profit)]]), 8);
    put($('chtnotes'), `${when(r.from)} to ${when(r.to)}. ${r.problems.length ? `Left out: ${r.problems.join('; ')}.` : ''}`);
  }
  async function pollTest() { clearTimeout(testTimer); if (!on) return; try { test = await get('champions/backtest'); } catch { return; } drawTest(); if (test.running) testTimer = setTimeout(pollTest, 700); }
  $('chtform').onsubmit = (e) => { e.preventDefault(); act(e.submitter, async () => {
    const s = state(), all = $('chtmarkets').value === 'list', symbols = all ? s.markets.filter((m) => m.tradable).slice(0, 6).map((m) => m.symbol) : [s.symbol];
    await post('champions/backtest', { symbols, days: +$('chtdays').value, balance: +$('chtbalance').value, existing: $('chtexisting').checked }); await pollTest();
  }).then(() => { $('chtrun').disabled = !!test?.running; }); };
  $('chtstop').onclick = () => act($('chtstop'), async () => { await post('champions/backtest/cancel'); await pollTest(); });

  return {
    show(next) { on = next; if (on) { poll(); pollTest(); } else { clearTimeout(timer); clearTimeout(testTimer); } },
    draw,
    log(line) { const box = $('chlog'), stick = box.scrollHeight - box.scrollTop - box.clientHeight < 40; box.append(line); while (box.childElementCount > 300) box.firstChild.remove(); if (stick) box.scrollTop = box.scrollHeight; },
    clearLog() { $('chlog').replaceChildren(); },
    // finished trades in the form that the chart uses
    closed: () => (data?.closed || []).map((t) => ({ ticket: t.ticket, symbol: t.symbol, side: t.side, volume: t.lot, price_open: t.entry, price_close: t.exit, time_open: t.opened, time: t.closed, profit: t.profit, exit: t.why, champions: true })),
  };
}
