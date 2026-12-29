// Risk control: the same panel on every dashboard, the settings of the shared risk engine, and the preview before an order.
const $ = (id) => document.getElementById(id);
const make = (tag, text = '', cls = '') => { const e = document.createElement(tag); e.textContent = text; if (cls) e.className = cls; return e; };
const put = (el, text) => { if (el.textContent !== text) el.textContent = text; };
const cash = (v, sign) => (v === null || v === undefined ? '-' : (sign && v > 0 ? '+' : '') + v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const tone = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '');
const NUMBERS = {
  risk_pct: 'Risk for one trade (%)', max_risk_pct: 'Never more in one market (%)', portfolio_pct: 'All open trades together (%)', daily_loss_pct: 'Daily loss limit (%)', group: 'Positions opened together in one trade', max_positions: 'Most positions at once, all robots', min_profit: 'Smallest profit target of a robot trade (account money)', reference: 'Account size you plan with',
};

function tiles(box, rows) {
  if (box.childElementCount !== rows.length) box.replaceChildren(...rows.map(() => { const d = make('div'); d.append(make('dt'), make('dd')); return d; }));
  rows.forEach(([k, v, cls = ''], i) => { const [dt, dd] = box.children[i].children; put(dt, k); put(dd, v); if (dd.className !== cls) dd.className = cls; });
}
const lots = (p) => `${p.count > 1 ? `${p.count} x ` : ''}${p.lot}`;
const plan = (p, currency) => {
  const f = (v) => (v ? v.toFixed(p.digits) : '-');
  return [['Trade', `${p.side} ${p.symbol}`, p.side === 'BUY' ? 'up' : 'down'], ['Positions x lot', p.ok ? lots(p) : '-'], ['Entry', f(p.entry)], ['Stop loss', f(p.sl)], ['Take profit', p.tp ? f(p.tp) : 'by the robot'],
    [`Most you can lose, ${currency}`, p.ok ? cash(p.risk) : '-', 'down'], [`Can win, ${currency}`, p.ok ? cash(p.reward) : '-', 'up'], ['Reward / risk', p.rr ? `${p.rr.toFixed(2)} : 1` : '-'], ['Margin needed', p.ok ? cash(p.margin) : '-']];
};

export function setupRisk({ post, act, toast, state }) {
  let info = null, screen = 'classic';

  function draw(s, name) {
    screen = name;
    const r = s.risk;
    $('risk').hidden = !r;
    if (!r) return;
    const a = (name === 'champions' && r.champions) || r.main, set = r.settings, p = r.next?.[name], box = $('risk');
    box.classList.toggle('stopped', r.stopped);
    $('riskrelease').hidden = !r.stopped;
    put($('riskwhy'), !a ? 'Waiting for the account' : a.why ? `New trades are blocked: ${a.why}.` : a.locked ? 'Daily loss limit reached' : `New trades are allowed. One trade may lose ${set.risk_pct}% = ${cash(a.per_trade)} ${a.currency}.`);
    $('riskwhy').classList.toggle('fresh', !!a && !a.why);
    if (!a) return;
    tiles($('risknow'), [['Free margin', cash(a.margin_free)], ['Closed today', cash(a.realized, true), tone(a.realized)], ['Open P/L of the robots', cash(a.floating, true), tone(a.floating)], ['Left of the daily limit', cash(a.day_left), a.day_left < a.day_limit / 3 ? 'down' : ''],
      ['Below the highest equity', `${cash(a.drawdown)} (${a.drawdown_pct.toFixed(2)}%)`], ['Value of open trades', cash(a.exposure)], ['Open risk / limit', `${cash(a.risk)} / ${cash(a.risk_limit)}`, a.risk > a.risk_limit ? 'down' : ''], ['Positions, all robots', `${a.positions} of ${set.max_positions}`]]);
    $('risknext').hidden = !p; $('risknone').hidden = !!p;
    if (p) tiles($('risknext'), plan(p, a.currency));
    put($('riskno'), p && !p.ok ? `It would not be opened: ${p.why}.` : p?.limited_by ? `The lot is smaller than your risk allows, because of ${p.limited_by}.` : '');
    put($('risknone'), { classic: 'No market has a direction now.', ai: 'NOVA shows its trade here as soon as it has drawn a plan.', copy: 'No trade of a trader can be copied now.', champions: 'No complete plan on this market now.' }[name]);
  }

  // ---- settings
  async function open() {
    info = await fetch('/api/risk').then((r) => r.json());
    $('riskfields').replaceChildren(...Object.entries(NUMBERS).filter(([k]) => k in info.settings).map(([k, text]) => {
      const l = make('label', text), i = make('input'); Object.assign(i, { type: 'number', name: k, step: ['max_positions', 'group'].includes(k) ? 1 : 'any', min: info.limits[k][0], max: info.limits[k][1], value: info.settings[k], required: true }); l.append(i); return l;
    }));
    $('riskcap').checked = info.settings.cap_reference; $('riskfixed').checked = info.settings.fixed_on; $('risklot').value = info.settings.fixed_lot; $('risklive').checked = info.settings.live; $('riskword').value = '';
    put($('riskenv'), info.live_allowed ? '' : 'Real money also stays off because APP_ENV and BROKER_MODE in .env do not both say live.');
    look(); put($('riskbad'), ''); $('riskbox').showModal();
  }
  function look() {
    const a = state()?.risk?.main, size = +$('riskfields').querySelector('[name=reference]')?.value, off = a && Math.abs(a.equity / size - 1) > 0.2;
    $('risklotbox').hidden = !$('riskfixed').checked; $('riskwordbox').hidden = !$('risklive').checked || info.settings.live;
    put($('riskbase'), a ? `Your account has ${cash(a.equity)} ${a.currency} now.${off ? ` That is not the ${cash(size)} you plan with. ${$('riskcap').checked ? 'The lot is calculated from the smaller one.' : 'The lot is calculated from the real account. Tick the box to use the smaller one.'}` : ''}` : '');
  }
  $('riskopen').onclick = () => act($('riskopen'), open);
  $('riskform').oninput = look;
  $('riskcancel').onclick = () => $('riskbox').close();
  $('riskform').onsubmit = async (e) => {
    e.preventDefault();
    const changes = { ...Object.fromEntries(Object.keys(NUMBERS).map((k) => [k, +$('riskfields').querySelector(`[name=${k}]`).value])), cap_reference: $('riskcap').checked, fixed_on: $('riskfixed').checked, live: $('risklive').checked };
    if (changes.fixed_on) changes.fixed_lot = +$('risklot').value;
    try { await post('risk', { changes, confirm: $('riskword').value.trim() }); $('riskbox').close(); toast('Saved. It counts for all robots from the next order.'); } catch (err) { put($('riskbad'), err.message); }
  };
  $('riskrelease').onclick = () => act($('riskrelease'), () => post('risk/stop', { on: false }), 'Emergency stop released. The robots are still off until you start one.');

  // ---- the preview before an order. Answers the order to send, or null
  async function review(o) {
    const p = await post('risk/preview', { symbol: o.symbol, side: o.side, sl: o.sl || 0, tp: o.tp || 0, lot: o.lot || 0, bot: screen });
    const s = state(), money = s.account?.currency || '';
    put($('ordertitle'), p.ok ? `${p.side} ${p.lot} ${p.symbol}?` : `${p.side} ${p.symbol} is not possible now`);
    tiles($('orderplan'), plan({ ...p, tp: p.tp || 0 }, money));
    $('orderplan').children[4].children[1].textContent = p.tp ? p.tp.toFixed(p.digits) : o.trader ? 'when the trader closes' : 'none';
    put($('ordernote'), !p.ok ? `${p.why[0].toUpperCase()}${p.why.slice(1)}.` : `If the stop loss is hit, about ${cash(p.risk)} ${money} is lost, ${p.risk_pct.toFixed(2)}% of the account. In a fast market the price can jump over the stop and the loss can be bigger.${p.limited_by ? ` The lot is smaller because of ${p.limited_by}.` : ''}`);
    $('ordergo').hidden = !p.ok; $('ordergo').className = p.side === 'BUY' ? 'buy' : 'sell'; put($('ordergo'), `Place ${p.side}`); put($('orderno'), p.ok ? 'Cancel' : 'Close');
    const box = $('orderbox'); box.returnValue = 'no'; box.showModal();
    return new Promise((done) => box.addEventListener('close', () => done(box.returnValue === 'yes' && p.ok ? p : null), { once: true }));
  }
  return { draw, review };
}
