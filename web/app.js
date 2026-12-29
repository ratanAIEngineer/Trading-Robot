import { DeskChart, TF } from './chart.js';
import { mountHackers } from './hacker.js';
import { setupBacktest } from './backtest.js';
import { setupNova } from './nova.js';
import { setupCopy } from './copy.js';
import { setupChampions } from './champions.js';
import { setupRisk } from './risk.js';

const $ = (id) => document.getElementById(id);
const make = (tag, text = '', cls = '') => { const e = document.createElement(tag); e.textContent = text; if (cls) e.className = cls; return e; };
const money = (v, sign) => (sign && v > 0 ? '+' : '') + v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const tone = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '');
const put = (el, text) => { if (el.textContent !== text) el.textContent = text; };
const pick = (box, attr, value) => box.querySelectorAll('button').forEach((b) => { b.classList.toggle('on', b.dataset[attr] === value); b.setAttribute('aria-pressed', b.dataset[attr] === value); });

let live = null, tf = localStorage.getItem('tf') || 'M1', loaded = '', loading = false, ws, closed = [], view3d = null, dim = '2d';

// ---- server calls
async function post(path, body = {}) {
  const res = await fetch(`/api/${path}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'The request was not accepted');
  return data;
}
let toastTimer;
function toast(text, bad) {
  $('toast').textContent = text; $('toast').className = `show${bad ? ' bad' : ''}`;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { $('toast').className = ''; }, bad ? 7000 : 3000);
}
async function act(button, work, ok) {
  if (button) button.disabled = true;
  try { await work(); if (ok) toast(ok); } catch (e) { toast(e.message, true); }
  if (button) button.disabled = false;
}
function confirmLive(text) {
  if (!live?.account?.is_real) return Promise.resolve('');
  $('livetext').textContent = text; $('liveword').value = '';
  const box = $('live'); box.returnValue = 'no'; box.showModal();
  return new Promise((done) => box.addEventListener('close', () => done(box.returnValue === 'yes' ? $('liveword').value.trim() : null), { once: true }));
}

// ---- chart
const chart = new DeskChart($('chart'), $('draw'), (p, levels) => screen === 'champions' ? toast('CHAMPIONS moves its stop by its own rules. You can close the trade in the table.', true) : act(null, () => post('modify', { ticket: p.ticket, ...levels }), 'Levels updated'));
chart.onDrawn = () => setTool('cursor');
const setTool = (t) => pick($('tools'), 'tool', chart.setTool(t));
$('tools').onclick = (e) => { const b = e.target.closest('button'); if (b) setTool(b.dataset.tool); };
addEventListener('keydown', (e) => {
  if (e.target.matches('input')) return;
  if (e.key === 'Delete' && chart.selected) setTool('clear');
  if (e.key === 'Escape' || e.key === 'v') setTool('cursor');
});
Object.keys(TF).forEach((name) => { const b = make('button', name); b.dataset.tf = name; $('tfs').append(b); });
$('tfs').onclick = (e) => { if (!e.target.dataset.tf) return; tf = e.target.dataset.tf; localStorage.setItem('tf', tf); pick($('tfs'), 'tf', tf); sendTf(); nova.soon(); };
const sendTf = () => ws?.readyState === 1 && ws.send(JSON.stringify({ tf }));

// ---- 2D / 3D
// four screens, each with its own robot. Every trade belongs to one of them: the robot's own and the orders placed by hand there
let screen = 'classic';
const NAMES = { classic: 'The first robot', ai: 'NOVA', copy: 'The copy robot', champions: 'CHAMPIONS' }, NO_BOT = { running: false, state: 'IDLE', detail: 'Restart the app once to turn this robot on', gates: [], stages: [], magic: -9, problem: null };
const botOf = (s, name) => (name === 'ai' ? s.nova : name === 'copy' ? s.copy || NO_BOT : name === 'champions' ? s.champions || NO_BOT : s.robot);
const home = (t) => ['ai', 'copy', 'champions'].find((n) => live && [0, 1].includes(t.magic - botOf(live, n).magic)) || 'classic';
const mine = (t) => home(t) === screen;
const logOf = (text) => (text.startsWith('NOVA: ') ? 'ai' : text.startsWith('COPY: ') ? 'copy' : text.startsWith('CHAMPIONS: ') ? 'champions' : 'classic');
// CHAMPIONS can trade on its own practice account. Those trades come with its part of the stream
const ownPaper = () => screen === 'champions' && live?.champions?.paper;
const held = () => (ownPaper() ? live.champions.positions : (live?.positions || []).filter(mine));
// a closed trade whose market is shut: the broker keeps it until the market opens, so it is not shown as an open trade
const isParked = (p) => !!live?.waiting?.includes(p.ticket) && !live.markets.some((m) => m.symbol === p.symbol && m.live);
const openTrades = () => held().filter((p) => !isParked(p)), parked = () => held().filter(isParked);
const finished = () => (screen === 'champions' ? champ.closed() : closed.filter(mine));
const sumOf = (list) => list.reduce((s, p) => s + p.profit, 0);
const trades = () => [...finished(), ...held().map((p) => ({ ...p, time_open: p.time, time: null }))].filter((t) => t.symbol === live?.symbol);
const draw3d = () => { if (dim === '3d' && view3d) view3d.update({ bars: chart.bars, digits: chart.digits, seconds: TF[chart.tf], trades: trades(), positions: held().filter((p) => p.symbol === chart.symbol) }); };
function setDim(next) {
  dim = next; pick($('dim'), 'dim', dim);
  $('chart3d').hidden = dim !== '3d'; $('tools').hidden = dim === '3d';
  const spin = $('view').querySelector('[data-view=rotate]'); spin.hidden = dim !== '3d'; spin.classList.toggle('on', !!view3d?.controls.autoRotate);
  view3d?.show(dim === '3d'); draw3d();
}
function flat(why) { setDim('2d'); toast(`3D is not available here (${why}), showing the 2D chart`, true); }
$('dim').onclick = async (e) => {
  const next = e.target.dataset.dim;
  if (!next) return;
  if (next === '3d' && !view3d) {
    try { const { Candles3D } = await import('./scene3d.js'); $('chart3d').hidden = false; $('chart3d').replaceChildren(); view3d = new Candles3D($('chart3d'), () => { view3d = null; flat('the graphics card stopped it'); }); view3d.setLight(document.body.classList.contains('ai')); } catch { view3d = null; return flat('WebGL is turned off'); }
  }
  setDim(next);
};
$('view').onclick = (e) => {
  const what = e.target.dataset.view, target = dim === '3d' ? view3d : chart;
  if (what === 'rotate') e.target.classList.toggle('on', view3d.rotate());
  else if (what === 'reset') { target.reset(); setDim(dim); }
  else if (what) target.zoom(dim === '3d' ? (what === 'in' ? 0.8 : 1.25) : (what === 'in' ? 1.3 : 0.77));
};

async function loadCandles(key) {
  if (loading) return;
  loading = true;
  const symbol = live.symbol, want = tf;
  try {
    const res = await fetch(`/api/candles?symbol=${encodeURIComponent(symbol)}&tf=${want}&count=600`);
    const bars = res.ok ? await res.json() : [];
    if (bars.length) {
      const fresh = symbol !== chart.symbol || loaded.split('|')[2] !== live.mode;
      chart.load(symbol, want, bars, live.info.digits);
      loaded = key;
      if (fresh) {
        const day = bars.slice(-30), range = day.reduce((s, b) => s + b.high - b.low, 0) / day.length;
        const d = Math.max(range * 2, live.info.point * 20).toFixed(live.info.digits);
        $('sld').value = d; $('tpd').value = d; $('lot').value = live.risk ? '' : live.info.volume_min; $('lot').step = live.info.volume_step; $('lot').min = live.info.volume_min;
        if (live.risk) { put($('lotname'), 'Largest lot'); $('lot').placeholder = 'calculated'; $('lot').title = 'Leave it empty. The lot is calculated from your risk. A number here can only make it smaller.'; }
      }
      chart.sign = null; drawMarkers();
    }
  } catch { /* retried on the next update */ }
  loading = false;
}
let jump = null;  // a closed trade that was clicked: the chart moves to it as soon as its candles are there
const drawMarkers = () => { if (jump && jump.symbol === chart.symbol && loaded) { chart.goTo(jump); jump = null; } const list = trades(); chart.setMarkers(list); chart.past = list.filter((t) => t.time && t.time_open && t.price_open).slice(0, 8); draw3d(); };

// ---- agent terminals: real log lines are typed out, live market data fills the gaps
class Terminal {
  constructor(id) { this.id = id; this.root = $(id); this.el = this.root.querySelector('.term'); this.queue = []; this.line = null; this.idle = 0; setInterval(() => this.tick(), 28); }
  push(text) { this.queue.push(text); if (this.queue.length > 60) this.queue.splice(0, this.queue.length - 60); }
  tick() {
    if (!this.line) {
      const text = this.queue.shift();
      if (text === undefined) return;
      const stick = this.el.scrollHeight - this.el.scrollTop - this.el.clientHeight < 40;
      this.line = { text, at: 0, stick, el: make('div', '', { $: 'cmd', '>': 'out', '!': 'err' }[text[0]] || '') };
      this.el.append(this.line.el);
      while (this.el.childElementCount > 140) this.el.firstChild.remove();
    }
    const l = this.line;
    l.at += this.queue.length > 12 ? 12 : 3;
    l.el.textContent = l.text.slice(0, l.at);
    if (l.stick) this.el.scrollTop = this.el.scrollHeight;
    if (l.at >= l.text.length) this.line = null;
  }
  fill(text) { if (!this.queue.length && !this.line && Date.now() - this.idle > 1300) { this.idle = Date.now(); this.push(text); } }
}
const cipher = new Terminal('cipher'), oracle = new Terminal('oracle');
let feedIndex = 0, lastTick = '';

function idleLines(s) {
  if (s.tick) {
    const m = s.robot.gates.find((g) => g.name === 'MOMENTUM'), text = `  tick ${s.tick.bid.toFixed(s.info.digits)}  spread ${s.tick.spread_points.toFixed(0)}${m ? `  move ${m.text.split(' ')[0]}` : ''}`;
    if (text !== lastTick) { cipher.fill(text); lastTick = text; }
  }
  const items = [...s.events.map((e) => {
    const min = Math.round((e.time - s.now) / 60), left = min < 0 ? 'now' : min > 90 ? `in ${Math.round(min / 60)}h` : `in ${min}m`;
    return `  watch ${e.currency} ${e.title} ${left}`;
  }), ...s.headlines.map((h) => `  read "${h.title}"`)];
  if (items.length && Date.now() - oracle.idle > 3500) oracle.fill(items[feedIndex++ % items.length]);
}

function drawAgent(root, a) {
  root.classList.toggle('busy', a.busy);
  const b = root.querySelector('.verdict b');
  put(b, a.bias); b.className = a.bias === 'BUY' ? 'up' : a.bias === 'SELL' ? 'down' : '';
  root.querySelector('u').style.width = `${a.confidence}%`;
  put(root.querySelector('.verdict span'), `${a.confidence}%`);
  root.querySelector('.summary').title = a.summary;
  const age = a.age === null ? '' : a.age < 90 ? ' (just now)' : ` (${Math.round(a.age / 60)} min ago)`;
  put(root.querySelector('.summary'), a.busy ? 'Analysing...' : `${a.summary.replace(/\.$/, '')}${a.source ? `. ${a.source}${age}` : ''}`);
}

// ---- live update
function facts(box, rows) {
  if (box.childElementCount !== rows.length) box.replaceChildren(...rows.map(() => { const d = make('div'); d.append(make('dt'), make('dd')); return d; }));
  rows.forEach(([k, v, cls = ''], i) => { const [dt, dd] = box.children[i].children; put(dt, k); put(dd, v); if (dd.className !== cls) dd.className = cls; });
}

// a new number lights up green when it went up and red when it went down
function flash(el, text, value, light = true) {
  const old = +el.dataset.value;
  if (el.textContent === text) return;
  el.textContent = text; el.dataset.value = value; el.classList.remove('fu', 'fd');
  if (light && old !== value && !Number.isNaN(old)) { void el.offsetWidth; el.classList.add(value > old ? 'fu' : 'fd'); }
}
function drawMoney(rows) {
  const box = $('money'), n = Math.max(8, ...rows.map((r) => r[1].length));
  if (box.childElementCount !== rows.length) box.replaceChildren(...rows.map(() => { const d = make('div'); d.append(make('dt'), make('dd')); return d; }));
  if (box.dataset.n !== String(n)) { box.dataset.n = n; box.style.setProperty('--n', n); }  // the longest number decides the text size, so it always fits
  const from = `${live.mode}|${screen}`, same = box.dataset.from === from; box.dataset.from = from;
  rows.forEach(([k, v, cls = ''], i) => { const [dt, dd] = box.children[i].children; put(dt, k); flash(dd, v, +v.replace(/[+,]/g, ''), same); for (const c of ['up', 'down']) dd.classList.toggle(c, cls === c); });
}

// currencies open on Sunday at 17:00 in New York; shown in the time zone of this PC
const NY = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', weekday: 'short', hour: 'numeric', hourCycle: 'h23' });
const nextOpen = () => {
  for (let t = Math.ceil(Date.now() / 36e5) * 36e5, i = 0; i < 169; i++, t += 36e5) {
    const p = Object.fromEntries(NY.formatToParts(t).map((x) => [x.type, x.value]));
    if (p.weekday === 'Sun' && +p.hour === 17) return new Date(t).toLocaleString([], { weekday: 'long', hour: 'numeric', minute: '2-digit' });
  }
  return 'Monday';
};
const GATE = { PLAN: 'AI plan', ENTRY: 'Entry price', MARKET: 'Market', TREND: 'Trend', NEWS: 'News', SPREAD: 'Spread', SLOT: 'Free slot', FLOW: 'Order flow', COST: 'Spread cost', MOMENTUM: 'Speed', TRADERS: 'Top traders', TRADES: 'Their trades', MATCH: 'Good to copy' };
// why the first robot has opened nothing yet, from the live prices
const cheapNow = (s) => s.signals.filter((x) => x.live && x.agree.includes('low spread') && (s.robot.scope !== 'single' || x.symbol === s.symbol)).length;
const openNow = (s) => s.markets.filter((m) => m.live && m.tradable && (s.robot.scope !== 'single' || m.symbol === s.symbol)).length;
// automatic groups accept a wider spread (robot_engine.py FIRST_SPREAD_PCT) than the single signals do
let rules = null;
const readRules = () => fetch('/api/settings').then((x) => x.json()).then((x) => { rules = x.values; }).catch(() => {});
readRules(); setInterval(readRules, 30000);
function groupSpread(g) {
  const m = screen === 'classic' && g.name === 'SPREAD' && rules?.nonstop && /^(\d+)% of (\d+)%$/.exec(g.text);
  if (!m) return g;
  const most = Math.max(15, +m[2]);
  return { ...g, ok: +m[1] <= most, text: `${m[1]}%, needs ${most}% or less` };
}
function waitingFor(s) {
  if (screen !== 'classic' || !s.robot.running || openTrades().length) return '';
  const n = openNow(s);
  if (!n) return '';
  if (!cheapNow(s)) return `The robot is ON. ${n} market${n > 1 ? 's are' : ' is'} open, but the spread (the broker's cost) is too high in ${n > 1 ? 'all of them' : 'it'} now. It opens trades by itself when the spread falls.`;
  return `The robot is ON and looks for the next trade. ${cheapNow(s)} of ${n} open markets have a low spread now.`;
}
const HERO = { classic: ['First robot', 'Group trading on every market', 'gold'], ai: ['AI Trading', 'NOVA reads, draws and trades', 'robot'], copy: ['Copy Trading', 'Trade beside the top traders', 'copy'], champions: ['CHAMPIONS', 'Patience first, then the strike', 'trophy'] };
function drawHero(s, r) {
  const [kick, title, art] = HERO[screen], img = $('heroart'), src = `/img/${art}.webp`, count = openTrades().length, stop = parked().length;
  put($('herokick'), kick); put($('herotitle'), title); if (img.getAttribute('src') !== src) img.setAttribute('src', src);
  put($('herosay'), r === NO_BOT ? r.detail : r.running ? `${waitingFor(s) || r.detail || 'The robot is ON.'}` : 'This robot is OFF. Press its Start button to let it trade.');
  const moving = s.markets.filter((m) => m.live).length, rows = [[r.running ? 'ON' : 'OFF', 'robot', r.running ? 'good' : ''], [String(count), count === 1 ? 'open trade' : 'open trades', ''], [String(moving), 'markets moving', ''], ...(screen === 'classic' ? [[String(cheapNow(s)), 'with low spread', '']] : []), ...(stop ? [[String(stop), 'closing at market open', '']] : [])];
  const box = $('herofacts'); if (box.childElementCount !== rows.length) box.replaceChildren(...rows.map(() => { const li = make('li'); li.append(make('b'), make('span')); return li; }));
  rows.forEach(([v, k, cls], i) => { const li = box.children[i]; put(li.children[0], v); put(li.children[1], k); li.className = cls; });
  for (const [id, name] of [['firstbtn', 'classic'], ['champbtn', 'champions'], ['aibtn', 'ai'], ['copybtn', 'copy']]) {
    const b = botOf(s, name), list = (name === 'champions' && b.paper ? b.positions || [] : s.positions.filter((p) => home(p) === name && !isParked(p))), chip = $(id).querySelector('.chip');
    put(chip, `${b.running ? 'ON' : 'OFF'}${list.length ? `, ${list.length} open ${money(sumOf(list), true)}` : ''}`); chip.classList.toggle('on', !!b.running);
  }
}
const noMarket = (s) => !(nova.on && !s.markets.some((m) => m.symbol === s.symbol)) && s.connected && s.markets.length > 0 && !s.markets.some((m) => m.live && m.tradable && (screen === 'copy' || !(nova.on || s.robot.scope === 'single') || m.symbol === s.symbol));
function render(s) {
  live = s;
  const why = waitingFor(s), base = botOf(s, screen), r = why && !openTrades().length && ['MANAGING', 'SCANNING', 'CLOSING'].includes(base.state) ? { ...base, state: 'SCANNING', detail: why } : !base.running && !openTrades().length ? { ...base, detail: base.detail.replace(/\. \d+ older still open.*/, '') } : base;
  const a = s.account, purse = ownPaper() ? s.champions.account : a, own = held(), open = sumOf(own), closing = parked().length;
  pick($('mode'), 'mode', s.mode);
  const link = $('link');
  put(link, s.connecting ? 'Connecting' : !s.connected ? 'MT5 offline' : a.simulated ? (s.recording ? `Paper, real prices of ${new Date(s.recording.clock * 1000).toLocaleString('en-GB', { timeZone: 'UTC', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })}` : 'Offline, made-up prices') : a.is_real ? `REAL MONEY ${a.login}` : `Demo ${a.login} ${a.server}`);
  link.className = `pill ${!s.connected || a?.is_real ? 'bad' : a.simulated ? 'warn' : 'ok'}`;
  $('reconnect').hidden = s.connected || s.connecting;
  const locked = a?.is_real && !s.live_allowed;
  const waiting = r.running && r.state === 'WAITING' && !a.simulated && s.algo;
  const refused = r.problem && s.now - r.problem.time < 45 && !(why && /^Trying to open|^First order/.test(r.problem.text));
  const note = s.error || (locked ? 'This is a REAL MONEY account, but the app is in demo mode, so it will not trade. Log in to a demo account, or set APP_ENV=live and BROKER_MODE=live in .env.' : waiting ? `The robot is ON and waiting. Your broker's markets are closed, so no order is possible yet. Currencies usually open ${nextOpen()}, your time. Trading then begins by itself.` : refused ? `Order not placed. ${r.problem.text}` : s.connected && !s.algo ? 'Algo Trading is off in MetaTrader 5, so orders will be rejected. Click the Algo Trading button in the MT5 toolbar.'
    : s.recording?.ended ? 'The recorded prices have ended. Press Start to play them again.' : noMarket(s) && !a.simulated ? `${s.symbol} is not sending new prices, so its market is closed now. Gold and indices also pause for about an hour every night, and most markets close on weekends. Choose another market, or switch to Paper.` : '');
  $('banner').hidden = !note; put($('banner'), note); $('banner').classList.toggle('bad', !!(s.error || locked || !waiting && refused));
  const day = finished().filter((t) => screen !== 'champions' || t.time > (s.tick?.time || s.now) - 86400), net = sumOf(day), wins = day.filter((t) => t.profit > 0).length;  // real closed trades of this screen, also after a restart
  drawMoney(purse ? [[`Balance, ${purse.currency}`, money(purse.balance)], [`Equity, ${purse.currency}`, money(purse.equity)], [`Profit or loss now, ${own.length - closing} open${closing ? `, ${closing} closing` : ''}`, money(open, true), tone(open)], [`Last 24 hours, ${wins} of ${day.length} won`, money(net, true), tone(net)]] : []);
  facts($('summary'), a ? [['Balance', money(a.balance)], ['Equity', money(a.equity)], ['Margin used', money(a.margin)], ['Free margin', money(a.margin_free)],
    ['Margin level', a.margin ? `${a.margin_level.toFixed(0)}%` : 'no trades', a.margin && a.margin_level < 200 ? 'down' : ''], ['Open P/L here', money(open, true), tone(open)],
    ['Result, 24 hours', money(net, true), tone(net)], ['Trades won', `${wins} of ${day.length}`], ['Win rate', day.length ? `${Math.round((wins / day.length) * 100)}%` : 'no trades'], ['Leverage', `1:${a.leverage}`]] : []);

  if (nova.on) { const all = day.map((t) => t.profit); facts($('novaday'), [['Trades', String(day.length)], ['Won', day.length ? `${wins} (${Math.round((wins / day.length) * 100)}%)` : '0'], ['Result', money(net, true), tone(net)], ['Best', all.length ? money(Math.max(...all), true) : '0.00', all.length ? tone(Math.max(...all)) : ''], ['Worst', all.length ? money(Math.min(...all), true) : '0.00', all.length ? tone(Math.min(...all)) : ''], ['Open now', String(own.length)]]); }
  put($('start'), r.running ? 'Stop robot' : { classic: 'Start robot', ai: 'Start AI robot', copy: 'Start copying', champions: 'Start CHAMPIONS' }[screen]); $('start').classList.toggle('running', r.running); $('start').disabled = $('test').disabled = r === NO_BOT;
  playStages(r); drawOther(s); drawHero(s, r);
  if ($('gates').childElementCount !== r.gates.length) $('gates').replaceChildren(...r.gates.map(() => { const li = make('li'); li.append(make('b'), make('span')); return li; }));
  r.gates.map(groupSpread).forEach((g, i) => { const li = $('gates').children[i]; li.className = g.ok ? 'ok' : ''; put(li.children[0], GATE[g.name] || g.name); put(li.children[1], g.text); li.title = `${g.name}: ${g.text}`; });

  if ($('gates').hidden !== !r.gates.length) $('gates').hidden = !r.gates.length;
  drawPrices(s);
  for (const [id, attr, value] of [['style', 'style', s.robot.mode], ['scope', 'scope', s.robot.scope], ['lotmode', 'lotmode', s.robot.lot_mode]]) if ($(id).dataset.on !== value) { $(id).dataset.on = value; pick($(id), attr, value); }
  drawMemory(s.memory);

  drawAgent($('cipher'), s.chart_agent); drawAgent($('oracle'), s.news_agent);
  put($('symname'), s.symbol); put($('fullname'), s.info?.description || ''); coin($('coin'), s.symbol);
  put($('change'), s.change === null || s.change === undefined ? '-' : `${s.change > 0 ? '+' : ''}${s.change.toFixed(2)}%`); $('change').className = tone(s.change || 0); $('change').title = 'Change today';
  if (s.tick && s.info) {
    const d = s.info.digits;
    for (const [id, value] of [['qbid', s.tick.bid], ['qask', s.tick.ask]]) {
      const el = $(id), same = el.dataset.symbol === s.symbol; el.dataset.symbol = s.symbol;
      flash(el, value.toFixed(d), value, same);
    }
    put($('spread'), `${s.tick.spread_points.toFixed(0)} pts`); put($('bid'), s.tick.bid.toFixed(d)); put($('ask'), s.tick.ask.toFixed(d));
  }
  if (s.connected && s.info) {
    const key = `${s.symbol}|${tf}|${s.mode}`;
    if (loaded !== key) loadCandles(key);
    else if (s.tf === tf) { if (!chart.push(s.bars)) loaded = ''; draw3d(); }
    chart.setPositions(own);
    drawShown(s, own);
    idleLines(s);
  }
  nova.update(s); watchMoves(s); champ.draw(); risk.draw(s, screen);
  for (const row of s.logs) route(row);
  drawSignals(s); drawPulse(s);
  drawOpen();
}

// ---- Copy Trading: the chart goes to the market of a new trade by itself, and every trade has a button above the chart
let seen = null;
const showTrade = async (symbol, t) => { jump = t?.time ? t : null; if (symbol === live.symbol) { if (jump) drawMarkers(); else chart.reset(); } else await showSymbol(symbol); };
function drawShown(s, own) {
  $('shown').hidden = screen !== 'copy'; chart.showTrades = screen === 'copy' || screen === 'champions';
  if (screen !== 'copy') return;
  const byAge = [...own].sort((a, b) => b.time - a.time), fresh = seen ? byAge.find((p) => !seen.has(p.ticket)) : own.some((p) => p.symbol === s.symbol) ? null : byAge[0];
  seen = new Set(own.map((p) => p.ticket));
  const busy = s.nova.running || s.robot.running && s.robot.scope === 'single';  // those robots trade the market on the chart, so it must not change
  if (fresh && fresh.symbol !== s.symbol && !busy) act(null, () => showSymbol(fresh.symbol));
  const groups = new Map();
  for (const p of byAge) { const g = groups.get(p.symbol); if (g) { g.profit += p.profit; g.n++; if (g.side !== p.side) g.side = 'BUY + SELL'; } else groups.set(p.symbol, { symbol: p.symbol, side: p.side, profit: p.profit, n: 1 }); }
  for (const t of closed.filter(mine).sort((a, b) => b.time - a.time)) { if (groups.size >= 8) break; if (!groups.has(t.symbol)) groups.set(t.symbol, { symbol: t.symbol, side: t.side, profit: t.profit, done: true, trade: t }); }
  const list = [...groups.values()], box = $('shownlist'), key = list.map((g) => g.symbol).join();
  if (box.dataset.key !== key) { box.dataset.key = key; box.replaceChildren(...list.map((g) => { const b = make('button'); b.type = 'button'; b.append(make('b'), make('span')); b.onclick = () => act(b, () => showTrade(g.symbol, b.trade)); return b; })); }
  list.forEach((g, i) => {
    const b = box.children[i], [name, sum] = b.children; b.trade = g.trade;
    put(name, `${g.n > 1 ? `${g.n} x ` : ''}${g.side} ${g.symbol}`); put(sum, `${g.done ? 'closed ' : ''}${money(g.profit, true)}`); sum.className = tone(g.profit);
    b.className = `${g.side === 'BUY' ? 'isbuy' : 'issell'}${g.done ? ' done' : ''}${g.symbol === s.symbol ? ' on' : ''}`; b.setAttribute('aria-pressed', g.symbol === s.symbol);
  });
  const d = s.info.digits, at = (t) => new Date(t * 1000).toISOString().slice(11, 16), here = byAge.filter((p) => p.symbol === s.symbol), last = closed.filter((t) => mine(t) && t.symbol === s.symbol).sort((a, b) => b.time - a.time)[0], who = copy.owner(s.symbol);
  put($('shownwhat'), here.length ? here.slice(0, 3).map((p) => `${p.side} ${p.volume} ${p.symbol}, ${p.magic === s.copy?.magic ? `copied from ${who || 'a top trader'}` : 'opened by your click'} at ${at(p.time)} chart time. Entry ${p.price_open.toFixed(d)}, now ${p.price_current.toFixed(d)}, stop loss ${p.sl ? p.sl.toFixed(d) : 'none'}, take profit ${p.tp ? p.tp.toFixed(d) : p.magic === s.copy?.magic ? 'when the trader closes' : 'none'}.`).join(' ') + (chart.symbol === s.symbol && chart.bars.length && here[0].time >= chart.bars.at(-1).time + TF[chart.tf] ? ` The broker sends the candles of ${s.symbol} late, so the entry is drawn at the newest candle for now.` : '')
    : last ? `Last trade here: ${last.side} ${last.volume} ${last.symbol}${last.price_open ? `, entry ${last.price_open.toFixed(d)}` : ''}, closed at ${last.price_close.toFixed(d)} (${last.exit || 'closed'}), result ${money(last.profit, true)}.`
    : own.length ? `You have no trade in ${s.symbol}. Click a trade above to see its entry, stop and target.` : 'No copied trade is open. When one opens, the chart goes to its market by itself.');
}

// ---- what the robot of the other screen is doing, so that nothing is hidden
function drawOther(s) {
  const others = Object.keys(NAMES).filter((n) => n !== screen), list = s.positions.filter((p) => !mine(p)), n = list.length, name = others.find((x) => botOf(s, x).running) || (n && home(list[0])), on = name && botOf(s, name).running;
  $('other').hidden = !name; $('other').dataset.go = name || '';
  if (!name) return;
  put($('other'), `${NAMES[name]} is ${on ? 'running. Start here stops it first, because only one robot can work.' : 'off.'}${n ? ` ${n} trade${n > 1 ? 's are' : ' is'} open on another screen, ${money(sumOf(list), true)}.` : ''} Show it`);
}
$('other').onclick = () => go($('other').dataset.go);

// ---- on the chart: which market this is, and whether its price is moving
const clockOf = (s) => new Date(s * 1000).toISOString().slice(11, 19), here = (s) => new Date(s * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
const candlesOf = (symbol, tf2, count) => fetch(`/api/candles?symbol=${encodeURIComponent(symbol)}&tf=${tf2}&count=${count}`).then((r) => (r.ok ? r.json() : []));
let broker = null, brokerAt = 0, pause = { key: '', at: 0, open: null, last: null };
const moved = new Map();  // symbol -> [last price, when this page saw it change]
function watchMoves(s) { for (const m of s.markets) { const old = moved.get(m.symbol); if (!old) moved.set(m.symbol, [m.bid, 0]); else if (old[0] !== m.bid) moved.set(m.symbol, [m.bid, Date.now()]); } }
const active = (s) => s.markets.filter((x) => x.live && x.tradable && Date.now() - (moved.get(x.symbol)?.[1] || 0) < 30000);
let fresh = [];  // markets whose candles really move now
async function readClock(s) {  // broker time minus the time of this PC, from the newest candle of several moving markets
  const list = active(s).sort((a, b) => moved.get(b.symbol)[1] - moved.get(a.symbol)[1]).slice(0, 8);
  if (!list.length || Date.now() - brokerAt < 60000) return;
  brokerAt = Date.now();
  try {
    const last = await Promise.all(list.map(async (m) => [m.symbol, (await candlesOf(m.symbol, 'M1', 10)).at(-1)?.time || 0])), top = Math.max(...last.map(([, t]) => t));
    if (!top) return;
    broker = Math.round((top - Date.now() / 1000) / 1800) * 1800;
    fresh = last.filter(([, t]) => top - t <= 180).map(([name]) => name).sort();
  } catch { brokerAt = 0; }
}
async function readPause(symbol) {  // when did this market open again after its earlier pauses at the same hour?
  if (pause.key === symbol && Date.now() - pause.at < 300000) return;
  pause = { key: symbol, at: Date.now(), open: null, last: null };
  try {
    const [hours, minutes] = await Promise.all([candlesOf(symbol, 'H1', 700), candlesOf(symbol, 'M1', 10)]);
    if (pause.key !== symbol || !hours.length) return;
    const end = hours.at(-1).time, day = (t) => new Date(t * 1000).getUTCDay(), gaps = hours.slice(1).map((b, i) => ({ from: hours[i].time, long: b.time - hours[i].time })).filter((g) => g.long > 3600 && g.from % 86400 === end % 86400);
    const same = gaps.filter((g) => day(g.from) === day(end)), use = (same.length ? same : gaps.filter((g) => g.long < 86400)).sort((a, b) => a.long - b.long);
    pause.open = use.length ? end + use[use.length >> 1].long : null; pause.last = minutes.at(-1)?.time ?? null;
  } catch { pause.at = 0; }
}
function drawStamp() {
  const s = live;
  if (!s) return;
  const m = s.markets.find((x) => x.symbol === s.symbol), moving = s.connected && !!s.tick && (m ? m.live : !!s.recording), paper = !!s.recording;
  put($('stname'), s.symbol || '-'); put($('stfull'), `${s.info?.description || ''}${s.info ? ', ' : ''}${tf}`);
  $('stlive').classList.toggle('fresh', moving);
  put($('stlive'), !s.connected ? 'MT5 not connected' : moving ? (paper ? 'Recorded prices are moving' : 'LIVE from MT5') : 'MT5 connected, this market is paused');
  if (s.connected && !paper) { readClock(s); if (!moving) readPause(s.symbol); }
  const now = paper ? s.recording.clock : broker === null ? null : Date.now() / 1000 + broker, left = now === null ? null : Math.ceil(TF[tf] - (now % TF[tf]));
  if (moving) put($('stnote'), left !== null && TF[tf] <= 3600 ? `Next candle in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}` : '');
  else {
    const mine2 = pause.key === s.symbol, open = mine2 && pause.open && broker !== null ? pause.open - broker : null, wait = open === null ? 0 : Math.round((open - Date.now() / 1000) / 60);
    put($('stnote'), !s.connected ? '' : `${mine2 && pause.last ? `Last price about ${clockOf(pause.last).slice(0, 5)} broker time. ` : ''}${wait > 0 ? `Usually opens again at ${wait > 720 ? new Date(open * 1000).toLocaleDateString([], { weekday: 'long' }) + ' ' : ''}${here(open)} your time, in ${wait >= 60 ? `${Math.floor(wait / 60)} h ` : ''}${wait % 60} min.` : 'The candles move again when new prices arrive.'}`);
  }
  const list = moving || !s.connected ? [] : s.markets.filter((x) => fresh.includes(x.symbol) && x.symbol !== s.symbol).slice(0, 6), box = $('stmoving'), key = list.map((x) => x.symbol).join();
  box.hidden = !list.length;
  if (box.dataset.key !== key) {
    box.dataset.key = key;
    box.replaceChildren('Moving now:', ...list.map((x) => { const b = make('button', x.symbol, 'ghost small'); b.title = `Show ${x.symbol}. NOVA always trades the market on the chart.`; b.onclick = () => act(b, () => showSymbol(x.symbol)); return b; }));
  }
}
setInterval(drawStamp, 1000);

// ---- ranked signals for manual orders
function drawSignals(s) {
  const list = s.signals, body = $('sigrows'), open = list.some((x) => x.live);
  put($('signote'), !s.connected ? 'Waiting for prices' : !list.length ? 'No market has a direction yet' : open ? 'Strongest first, updated every 2 seconds' : 'The market is closed. These use the last prices and will change when it opens.');
  while (body.childElementCount < list.length) {
    const tr = make('tr'), name = make('td'), meter = make('td'), last = make('td'), b = make('button', '', 'small');
    name.append(make('b'), make('small')); meter.append(make('b'), make('i')); meter.lastChild.append(make('u')); last.append(b);
    tr.append(name, make('td'), meter, make('td'), make('td'), make('td'), make('td'), make('td'), last); body.append(tr);
    tr.onclick = (e) => { if (e.target !== b) act(null, () => showSymbol(tr.signal.symbol)); };
    b.onclick = () => act(b, () => manualOrder(tr.signal));
  }
  while (body.childElementCount > list.length) body.lastChild.remove();
  list.forEach((x, i) => {
    const tr = body.children[i], c = tr.children, buy = x.side === 'BUY', p = (v) => v.toFixed(x.digits); tr.signal = x;
    tr.classList.toggle('off', !x.live);
    put(c[0].children[0], x.symbol); put(c[0].children[1], x.name); put(c[1], x.side); c[1].className = buy ? 'up' : 'down';
    put(c[2].children[0], `${x.percent}%`); c[2].children[1].firstChild.style.width = `${x.percent}%`;
    [p(x.entry), p(x.sl), p(x.tp), x.lot ? String(x.lot) : '-'].forEach((v, n) => put(c[n + 3], v));
    put(c[7], `${x.agree.join(', ')}${x.against.length ? `. Against: ${x.against.join(', ')}` : ''}`);
    const b = c[8].firstChild; put(b, x.live ? `Place ${x.side}` : 'Closed'); b.className = `small ${buy ? 'buy' : 'sell'}`; b.dataset.closed = x.live && !x.why ? '' : '1'; b.title = x.why ? `Not possible now: ${x.why}` : x.lose ? `Can lose about ${money(x.lose)}` : '';
  });
}
async function manualOrder(x) {
  if (!x.live) throw new Error(`${x.symbol} is closed, so the broker takes no order now.`);
  let lot = x.lot;
  if (live.risk) { const p = await risk.review({ ...x, lot: 0 }); if (!p) return; lot = p.lot; }
  const confirm = await confirmLive(`${x.side} ${lot} lot of ${x.symbol} with real money.`);
  if (confirm === null) return;
  const r = await post('order', { symbol: x.symbol, side: x.side, lot, sl: x.sl, tp: x.tp, confirm, bot: screen, trader: x.trader || '', coin: x.key || '' });
  toast(`${x.side} ${r.volume ?? lot} ${x.symbol} placed${r.risk ? `, it can lose about ${money(r.risk)}` : ` with stop ${x.sl.toFixed(x.digits)}`}`);
}

// ---- profit or loss of the open trades: it appears and fades again for as long as a trade is open
let resultUntil = 0;
function drawPulse(s) {
  const box = $('pulse'), own = openTrades(), n = own.length, [head, value, info] = box.children;
  const last = s.logs.filter((r) => r.ch === 'RESULT' && logOf(r.text) === screen && Date.now() / 1000 - r.t < 3).at(-1), net = last && last.text.match(/basket ([+-][\d.]+)/);
  if (net) { const v = +net[1]; put(head, v > 0 ? 'CLOSED IN PROFIT' : v < 0 ? 'CLOSED IN LOSS' : 'CLOSED EVEN'); put(value, money(v, true)); put(info, last.text.replace(/ basket.* in /, ', ')); box.className = `${v < 0 ? 'loss' : 'gain'} result`; resultUntil = Date.now() + 2600; box.hidden = false; return; }
  if (Date.now() < resultUntil) return;
  box.hidden = !n;
  if (!n) return;
  const v = sumOf(own), cls = v < 0 ? 'loss' : 'gain';
  put(head, v > 0 ? 'PROFIT NOW' : v < 0 ? 'LOSS NOW' : 'EVEN'); put(value, `${money(v, true)} ${s.account?.currency || ''}`);
  put(info, `${n} open: ${[...new Set(own.map((p) => `${p.side} ${p.symbol}`))].slice(0, 3).join(', ')}`);
  if (box.className !== cls) box.className = cls;
}

// ---- robot stages: short ones are held on screen long enough to be seen
const STEPS = ['SCANNING', 'SIGNAL FOUND', 'OPENING', 'OPEN', 'MANAGING', 'CLOSING', 'DONE'];
$('steps').append(...STEPS.map((name) => make('li', name[0] + name.slice(1).toLowerCase())));
let stageId = null, stageQueue = [], stageUntil = 0;
function playStages(r) {
  if (stageId === null) stageId = r.stages.at(-1)?.id || 0;
  const fresh = r.stages.filter((x) => x.id > stageId);
  if (fresh.length) { stageId = fresh.at(-1).id; stageQueue.push(...fresh); if (stageQueue.length > 9) stageQueue.splice(0, stageQueue.length - 9); }
  if (stageQueue.length && Date.now() >= stageUntil) { showStage(stageQueue.shift()); stageUntil = Date.now() + 320; } else if (!stageQueue.length && Date.now() >= stageUntil) showStage({ name: r.state, text: r.detail });
}
function showStage({ name, text }) {
  put($('state'), name); put($('detail'), text);
  const at = STEPS.indexOf(name);
  [...$('steps').children].forEach((li, i) => { const cls = i === at ? 'now' : i < at ? 'past' : ''; if (li.className !== cls) li.className = cls; });
}

// ---- memory panel
function drawMemory(m) {
  put($('memstate'), m.ready ? `${m.where}. ${m.counts.trade_journal} trades, ${m.counts.strategy_notes} notes, ${m.counts.market_events} news items.` : m.error || 'Starting. The first start downloads a free language model, about 90 MB.');
}
$('askform').onsubmit = (e) => {
  e.preventDefault();
  const text = $('question').value.trim();
  if (text) act(e.submitter, async () => {
    const { answer, matches } = await post('memory/ask', { text });
    const kinds = { trade_journal: 'Past trade', strategy_notes: 'Note', market_events: 'News' };
    $('answers').replaceChildren(make('p', answer, 'answer'), ...matches.map((m) => { const d = make('div', '', 'match'); d.append(make('small', `${kinds[m.kind]}, ${new Date(m.time * 1000).toLocaleString('en-GB')}, match ${Math.round(m.score * 100)}%`), m.text); return d; }));
  });
};
$('savenote').onclick = () => { const text = $('question').value.trim(); if (text) act($('savenote'), async () => { await post('memory/note', { text }); $('question').value = ''; }, 'Note saved'); };

// ---- choosing a market: a small list with live prices, and a search over everything the broker has
// one colour per family: gold, silver, indices, stocks, and currency pairs by their first currency
const family = (name) => /XAU|GOLD/i.test(name) ? 'gold' : /XAG|SILVER/i.test(name) ? 'silver' : /^\W?(EUR|GBP|AUD|NZD|USD|CAD|CHF)[A-Z]{3}/.exec(name)?.[1].toLowerCase() || (/\d{2}|USTEC/.test(name) ? 'index' : 'stock');
const SIGN = { gold: 'Au', silver: 'Ag', eur: '\u20AC', gbp: '\u00A3', usd: '$', aud: 'A$', nzd: 'N$', cad: 'C$', chf: 'Fr' };
function coin(el, name) { const f = family(name); if (el.dataset.family !== f) el.dataset.family = f; put(el, SIGN[f] || name.replace(/\W/g, '').slice(0, f === 'index' ? 2 : 1)); }
const showSymbol = (symbol) => post('symbol', { symbol });

const MINE = 'My list';
let group = MINE, searchTimer, asked = 0, at = 0;
const lines = () => [...$('found').querySelectorAll('.line')];
function openPicker(open) {
  $('picker').hidden = !open; $('symbol').setAttribute('aria-expanded', open);
  if (open) { $('query').value = ''; group = MINE; search(); $('query').focus(); }
}
$('symbol').onclick = () => openPicker($('picker').hidden);
addEventListener('pointerdown', (e) => { if (!$('picker').hidden && !$('pickwrap').contains(e.target)) openPicker(false); });
$('pickwrap').onkeydown = (e) => {
  if ($('picker').hidden) return;
  if (e.key === 'Escape') { e.stopPropagation(); openPicker(false); $('symbol').focus(); }
  if (e.target !== $('query')) return;
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); mark(at + (e.key === 'ArrowDown' ? 1 : -1)); }
  if (e.key === 'Enter') { e.preventDefault(); lines()[at]?.querySelector('.pick').click(); }
};
function mark(next) {
  const all = lines(); at = Math.max(0, Math.min(all.length - 1, next));
  all.forEach((l, i) => l.classList.toggle('at', i === at)); all[at]?.scrollIntoView({ block: 'nearest' });
}
$('groups').onclick = (e) => { if (e.target.dataset.group === undefined) return; group = e.target.dataset.group; search(); $('query').focus(); };
$('query').oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(search, 120); };
async function search() {
  const id = ++asked, text = $('query').value.trim(), own = group === MINE;
  const r = await fetch(`/api/symbols?q=${encodeURIComponent(text)}&group=${encodeURIComponent(own ? '' : group)}`).then((x) => (x.ok ? x.json() : null)).catch(() => null);
  if (id !== asked || !r || !live) return;  // a newer search is already on its way
  const list = own && !text ? live.markets.map((m) => ({ name: m.symbol, description: m.name || '', on: true })) : [...r.items.filter((x) => x.on), ...r.items.filter((x) => !x.on)];
  $('groups').replaceChildren(...[[MINE, live.markets.length], ['', r.all], ...Object.entries(r.groups)].map(([name, n]) => { const b = make('button', `${name || 'All'} ${n.toLocaleString('en-US')}`, name === group ? 'on' : ''); b.type = 'button'; b.dataset.group = name; return b; }));
  put($('total'), own && !text ? 'The star keeps a market in your list. Type to search all markets of your broker.' : `${r.total.toLocaleString('en-US')} found${r.total > r.items.length ? `, first ${r.items.length} shown` : ''}. Click a star to add a market to your list.`);
  $('found').replaceChildren(...(list.length ? list.map((x) => {
    const line = make('div', '', 'line'), b = make('button', '', 'pick'), dot = make('i', '', 'coin'), who = make('span', '', 'who'), price = make('span', '', 'px'), star = make('button', '', 'star');
    line.dataset.symbol = x.name; coin(dot, x.name); b.type = star.type = 'button';
    who.append(make('b', x.name), make('small', x.description + (x.note ? ` (${x.note})` : ''))); price.append(make('b'), make('small'));
    b.append(dot, who, price);
    b.onclick = () => act(b, async () => { await showSymbol(x.name); openPicker(false); $('symbol').focus(); });
    const paint = () => { star.textContent = x.on ? '\u2605' : '\u2606'; star.classList.toggle('on', x.on); star.title = x.on ? 'Remove from your list' : 'Add to your list'; star.setAttribute('aria-label', `${star.title}: ${x.name}`); star.setAttribute('aria-pressed', x.on); };
    star.onclick = () => act(star, async () => { await post('market', { symbol: x.name, on: !x.on }); x.on = !x.on; paint(); });
    paint(); line.append(b, star); return line;
  }) : [make('p', 'Your broker has no market like this.', 'empty')]));
  const here2 = text ? 0 : list.findIndex((x) => x.name === live.symbol);
  mark(Math.max(0, here2)); drawPrices(live);
}
// live prices in the open list; each screen shows its own robot's trades
function drawPrices(s) {
  if ($('picker').hidden) return;
  const all = new Map(s.markets.map((m) => [m.symbol, m])), own = held();
  for (const line of lines()) {
    const m = all.get(line.dataset.symbol), [price, info] = line.querySelector('.px').children;
    line.classList.toggle('on', line.dataset.symbol === s.symbol);
    if (!m) { put(price, ''); put(info, ''); continue; }
    flash(price, m.bid === null ? '-' : m.bid.toFixed(m.digits), m.bid);
    const list = own.filter((p) => p.symbol === m.symbol), sum = sumOf(list), change = m.change === null || m.change === undefined ? '' : `${m.change > 0 ? '+' : ''}${m.change.toFixed(2)}%`;
    put(info, list.length ? `${list[0].side} ${money(sum, true)}` : !m.tradable ? `${change} view only` : !m.live ? `${change} closed` : change);
    const cls = tone(list.length ? sum : m.change || 0); if (info.className !== cls) info.className = cls;
  }
}

function route(row) {
  if (row.ch === 'CIPHER') return cipher.push(row.text);
  if (row.ch === 'ORACLE') return oracle.push(row.text);
  const box = $('log'), line = make('div', '', `${row.ch} by${logOf(row.text)}`), stick = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  if (logOf(row.text) === 'champions') { line.append(make('time', new Date(row.t * 1000).toLocaleTimeString('en-GB')), row.text.slice(11)); champ.log(line); return; }  // it has its own log
  line.append(make('time', new Date(row.t * 1000).toLocaleTimeString('en-GB')), row.text);
  box.append(line);
  while (box.childElementCount > 300) box.firstChild.remove();
  if (stick) box.scrollTop = box.scrollHeight;
  if (['CLOSE', 'RESULT', 'ORDER'].includes(row.ch)) refreshHistory();
}

let historyTimer;
function refreshHistory() {
  clearTimeout(historyTimer);
  historyTimer = setTimeout(async () => {
    try { const res = await fetch('/api/history'); if (res.ok) closed = await res.json(); } catch { return; }
    drawMarkers(); drawClosed();
  }, 400);
}

// ---- tables
function row(cells) { const tr = make('tr'); for (const c of cells) { if (c instanceof Node) { const td = make('td'); td.append(c); tr.append(td); } else tr.append(make('td', c[0], c[1])); } return tr; }
// Copy Trading only: on the other screens the market on the chart decides what a robot trades
const onChart = (tr, symbol, trade) => { tr.onclick = (e) => { if (screen === 'copy' && !e.target.closest('button')) act(null, async () => { await showTrade(symbol, trade); $('shown').scrollIntoView({ behavior: 'smooth', block: 'center' }); }); }; return tr; };
const owner = (t) => (t.magic === live?.nova.magic ? ' (NOVA)' : t.magic === live?.copy?.magic ? ' (copy)' : t.magic === live?.robot.magic ? ' (robot)' : ' (you)');
function drawParked() {
  const list = parked(), box = $('parked'), key = list.map((p) => p.ticket).join(); box.hidden = !list.length;
  if (box.dataset.key !== key) {
    box.dataset.key = key;
    box.replaceChildren(...list.map((p) => {
      const d = make('div'), b = make('button', 'Keep it open', 'ghost small');
      b.onclick = () => act(b, async () => { await post('close', { ticket: p.ticket, cancel: true }); toast('The trade stays open.'); });
      d.append(make('p'), b); return d;
    }));
  }
  list.forEach((p, i) => put(box.children[i].firstChild, `You closed ${p.side} ${p.symbol} ${p.volume}. The ${p.symbol} market is shut, so the broker finishes it when that market opens. Result until then: ${money(p.profit, true)} ${live.account?.currency || ''}`));
}
function drawOpen() {
  drawParked();
  const list = openTrades(), body = $('open'), key = list.map((p) => p.ticket).join(), sum = sumOf(list);
  put($('opentitle'), { classic: 'Open positions of the first robot', ai: 'Open positions of NOVA', copy: 'Copied positions, open now', champions: 'CHAMPIONS' }[screen]);
  put($('opensum'), list.length ? `${list.length} open, ${money(sum, true)} ${live.account?.currency || ''}` : ''); $('opensum').className = tone(sum);
  put($('noopen'), list.length ? '' : { classic: 'No open position here.', ai: 'NOVA has no open position.', copy: 'Nothing is copied now.', champions: '' }[screen]);
  if (body.dataset.key !== key) {
    body.dataset.key = key;
    body.replaceChildren(...list.map((p) => {
      const b = make('button', 'Close', 'ghost small');
      b.onclick = () => act(b, async () => {
        const cancel = !!live.waiting?.includes(p.ticket), r = await post('close', { ticket: p.ticket, cancel });
        if (r.waiting) toast(`The ${r.symbol} market is closed now, so the broker takes no order. Your close is saved: the trade closes by itself when the market opens.`, true);
        else if (cancel) toast('The trade stays open.');
      });
      return onChart(row([[String(p.ticket)], [`${p.side} ${p.symbol}${owner(p)}`, p.side === 'BUY' ? 'up' : 'down'], [''], [''], [''], [''], [''], [''], b]), p.symbol);
    }));
    drawMarkers();
  }
  list.forEach((p, i) => {
    const c = body.children[i].children, d = p.symbol === live.symbol ? live.info.digits : live.markets.find((m) => m.symbol === p.symbol)?.digits ?? 5;
    [String(p.volume), p.price_open.toFixed(d), p.price_current.toFixed(d), p.sl ? p.sl.toFixed(d) : '-', p.tp ? p.tp.toFixed(d) : '-', money(p.profit, true)].forEach((v, j) => put(c[j + 2], v));
    c[7].className = tone(p.profit);
    const b = c[8].firstChild, waits = !!live.waiting?.includes(p.ticket);
    put(b, waits ? 'Closes at market open' : 'Close'); b.title = waits ? 'The market is closed. Click to keep the trade open.' : '';
  });
}
function drawClosed() {
  const list = finished();
  put($('noclosed'), list.length ? '' : nova.on ? 'NOVA has closed no trade in the last 24 hours.' : 'Nothing closed here in the last 24 hours.');
  $('closedrows').replaceChildren(...list.slice(0, 200).map((t) => onChart(row([[String(t.ticket)], [`${t.side} ${t.symbol}${owner(t)}`, t.side === 'BUY' ? 'up' : 'down'], [String(t.volume)],
    [t.price_open ? String(t.price_open) : '-'], [String(t.price_close)], [t.time_open ? `${t.time - t.time_open}s` : '-'], [t.exit || '-'], [money(t.profit, true), tone(t.profit)]]), t.symbol, t)));
}

// ---- controls
async function begin() {
  if (botOf(live, screen) === NO_BOT) return;
  const confirm = await confirmLive('The robot will place real orders by itself. You can lose real money.');
  if (confirm !== null) await post('robot', { action: 'start', confirm, bot: screen });
  nova.soon();
}
const until = async (test, seconds) => { for (let i = 0; i < seconds * 10; i++) { if (test()) return true; await new Promise((r) => setTimeout(r, 100)); } return false; };
$('start').onclick = () => act($('start'), async () => {
  if (live && botOf(live, screen).running) { await post('robot', { action: 'stop', bot: screen }); return nova.soon(); }
  if (live && noMarket(live) && !live.account.simulated) { $('closedsymbol').textContent = nova.on || screen === 'classic' && live.robot.scope === 'single' ? live.symbol : 'the markets in your list'; $('closed').showModal(); return; }
  await begin();
});
$('closedcancel').onclick = () => $('closed').close();
$('closedwait').onclick = () => { $('closed').close(); act($('start'), begin); };
$('closedpaper').onclick = () => {
  $('closed').close(); toast('Loading real recorded prices');
  act($('start'), async () => {
    await post('mode', { mode: 'paper' }); closed = []; refreshHistory();
    if (!await until(() => live.mode === 'paper' && live.connected && live.markets.some((m) => m.live), 60)) throw new Error(live.error || 'The recorded prices are still loading. Press Start again in a moment.');
    await begin();
  });
};
$('test').onclick = () => act($('test'), async () => { const r = await post('test-order', { bot: screen }); toast(`Test order works: #${r.ticket} ${r.symbol} filled in ${r.ms} ms at ${r.price}. It closes by itself.`); });
$('panic').onclick = () => act($('panic'), async () => { const r = await post('robot', { action: 'panic' }), held2 = live.risk ? ' New trades stay blocked until you release the emergency stop in Risk control.' : ''; toast(r.waiting ? `Robots stopped. ${r.waiting} trade${r.waiting > 1 ? 's' : ''} cannot close now because the market is closed. It closes by itself when the market opens.${held2}` : `Robots stopped and their trades closed.${held2}`, !!r.waiting); });
$('mode').onclick = (e) => {
  const mode = e.target.dataset.mode;
  if (!mode) return;
  if (mode === live?.mode) { if (screen !== 'classic') go('classic'); return; }   // already on this account: back to the first robot
  if (live && Object.keys(NAMES).some((n) => botOf(live, n).running) && !confirm('This stops the robot. Switch mode?')) return;
  act(e.target, async () => { await post('mode', { mode }); closed = []; refreshHistory(); });
};
$('reconnect').onclick = () => act($('reconnect'), () => post('connect'));
$('ticket').onsubmit = (e) => e.preventDefault();
$('ticket').onclick = (e) => {
  const b = e.target.closest('[data-side]');
  if (!b || !live?.tick) return;
  act(b, async () => {
    const symbol = live.symbol, side = b.dataset.side, up = side === 'BUY' ? 1 : -1, price = up > 0 ? live.tick.ask : live.tick.bid, d = live.info.digits;
    const sl = +$('sld').value, tp = +$('tpd').value;
    const o = { symbol, side, lot: +$('lot').value, sl: sl ? +(price - up * sl).toFixed(d) : 0, tp: tp ? +(price + up * tp).toFixed(d) : 0 };
    if (live.risk) { const p = await risk.review(o); if (!p) return; o.lot = p.lot; }
    const confirm = await confirmLive(`${side} ${o.lot} lot of ${symbol} with real money.`);
    if (confirm === null) return;
    const r = await post('order', { ...o, confirm, bot: screen });
    toast(`${side} ${r.volume ?? o.lot} ${symbol} filled${r.risk ? `, it can lose about ${money(r.risk)}` : ''}`);
  });
};

const MAIN = {
  lot: 'Lot size', risk_pct: 'Risk per trade basket (%)', burst: 'Max positions per symbol', max_total: 'Max total positions', tp_points: 'Take profit (points)', sl_points: 'Stop loss (points)',
  trail_points: 'Trailing stop (points)', max_spread_points: 'Max spread (points)', daily_loss_pct: 'Daily loss limit (%)', magic: 'Magic number',
};
const MORE = {
  tp_ratio: 'Automatic target (x risk)', sl_atr: 'Automatic stop (x usual M1 candle)', max_hold_sec: 'Max hold (seconds)', cooldown_sec: 'Wait after exit (seconds)', max_spread_pct: 'Max spread (% of usual M1 candle)',
  momentum_atr: 'Speed needed (x usual M1 candle)', momentum_sec: 'Speed is measured over (sec)', min_confidence: 'Min AI confidence (%)', news_minutes: 'News block (minutes)', nonstop: 'Trade nonstop on practice accounts (1 = yes, 0 = no)', quick_profit: 'Fast exit: take profit at (x usual M1 candle, 0 = off)', quick_loss: 'Fast exit: cut loss at (x usual M1 candle, 0 = off)', quick_hold_sec: 'Fast exit: longest hold (seconds)', max_losses: 'Losses before pause', pause_min: 'Pause length (minutes, 0 = never)',
};
async function loadSettings() {
  const { values, limits, central } = await fetch('/api/settings').then((r) => r.json()), shared = central ? ['lot', 'risk_pct', 'daily_loss_pct', 'burst', 'max_total'] : [];  // these are in Risk settings
  $('lotchoice').hidden = !!central;
  for (const [id, labels] of [['fields', MAIN], ['morefields', MORE]]) $(id).replaceChildren(...Object.entries(labels).filter(([k]) => !shared.includes(k)).map(([k, text]) => {
    const l = make('label', text), i = make('input'), whole = !['lot', 'risk_pct', 'daily_loss_pct', 'tp_ratio', 'sl_atr', 'max_spread_pct', 'momentum_atr', 'momentum_sec', 'quick_profit', 'quick_loss'].includes(k);
    Object.assign(i, { type: 'number', name: k, step: whole ? 1 : 'any', min: limits[k][0], max: limits[k][1], value: values[k], required: true });
    l.append(i); return l;
  }));
}
const choose = (id, attr, key) => { $(id).onclick = (e) => { const value = e.target.dataset[attr]; if (value) act(e.target, () => post('settings', { [key]: value })); }; };
choose('style', 'style', 'mode'); choose('scope', 'scope', 'scope'); choose('lotmode', 'lotmode', 'lot_mode');
const saved = (text) => { $('saved').textContent = text; setTimeout(() => { $('saved').textContent = ''; }, 2500); };
$('settings').addEventListener('invalid', () => { $('settings').querySelector('details').open = true; }, true);
$('settings').onsubmit = (e) => { e.preventDefault(); act(e.submitter, async () => { await post('settings', Object.fromEntries([...new FormData(e.target)].map(([k, v]) => [k, +v]))); saved('Saved'); }); };
$('resetsettings').onclick = () => act($('resetsettings'), async () => { await post('settings/reset'); await loadSettings(); saved('Back to the .env values'); });

// ---- start
function connect() {
  ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onopen = () => { $('log').replaceChildren(); champ.clearLog(); sendTf(); refreshHistory(); };
  ws.onmessage = (e) => render(JSON.parse(e.data));
  ws.onclose = () => { $('banner').hidden = false; $('banner').textContent = 'The server is not running. Start it with: python app.py'; $('link').textContent = 'Disconnected'; $('link').className = 'pill bad'; setTimeout(connect, 1500); };
}
pick($('tfs'), 'tf', tf); pick($('tools'), 'tool', 'cursor'); pick($('dim'), 'dim', '2d');
setupBacktest(() => live, post, toast);
const risk = setupRisk({ post, act, toast, state: () => live });
const nova = setupNova({ chart, state: () => ({ tf, symbol: live?.symbol }), post, act }), copy = setupCopy({ post, act, showSymbol, order: manualOrder }),
  champ = setupChampions({ chart, post, act, toast, confirmLive, state: () => live, changed: () => { if (live && screen === 'champions') drawMarkers(); } });

// ---- screens
function look() {
  const c = document.body.classList;
  c.toggle('ai', ['ai', 'copy'].includes(screen)); c.toggle('copy', screen === 'copy'); c.toggle('champ', screen === 'champions');
  chart.setLook(c.contains('ai') ? 'studio' : 'light'); view3d?.setLight(c.contains('ai'));
}
function go(name) {
  screen = name; localStorage.setItem('screen', name); setDim('2d');
  if (name === 'ai' && (!['M1', 'M5', 'M15', 'H1'].includes(tf) || tf === 'M1' && !localStorage.getItem('m5'))) { tf = 'M5'; localStorage.setItem('m5', '1'); localStorage.setItem('tf', tf); pick($('tfs'), 'tf', tf); sendTf(); }  // once: 5 minutes lost far less than 1 minute in the tests
  if (name === 'champions' && !localStorage.getItem('chtf')) { tf = 'M5'; localStorage.setItem('chtf', '1'); localStorage.setItem('tf', tf); pick($('tfs'), 'tf', tf); sendTf(); }  // its rules work on 5 minute candles
  for (const [id, one] of [['firstbtn', 'classic'], ['champbtn', 'champions'], ['aibtn', 'ai'], ['copybtn', 'copy']]) $(id).setAttribute('aria-pressed', name === one);
  look(); nova.show(name === 'ai'); copy.show(name === 'copy'); champ.show(name === 'champions');
  stageId = null; stageQueue = []; chart.sign = null; seen = null; $('shown').hidden = name !== 'copy'; chart.showTrades = name === 'copy' || name === 'champions';
  if (live) { render({ ...live, logs: [] }); drawMarkers(); drawClosed(); }
}
for (const [id, name] of [['firstbtn', 'classic'], ['champbtn', 'champions'], ['aibtn', 'ai'], ['copybtn', 'copy']]) $(id).onclick = () => { if (screen !== name) go(name); };
// the robot cards and the picture lean toward the mouse
if (matchMedia('(hover: hover) and (prefers-reduced-motion: no-preference)').matches) for (const el of [$('hero'), ...document.querySelectorAll('.bot')]) {
  el.addEventListener('pointermove', (e) => { const q = el.getBoundingClientRect(); el.style.setProperty('--mx', ((e.clientX - q.left) / q.width - .5).toFixed(3)); el.style.setProperty('--my', ((e.clientY - q.top) / q.height - .5).toFixed(3)); });
  el.addEventListener('pointerleave', () => { el.style.setProperty('--mx', 0); el.style.setProperty('--my', 0); });
}
const last = localStorage.getItem('screen') || (localStorage.getItem('ai') ? 'ai' : 'classic');
go(NAMES[last] ? last : 'classic');
mountHackers(); loadSettings(); connect();
