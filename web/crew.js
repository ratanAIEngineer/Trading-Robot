// NOVA's team: five small moving people. Each one shows one real job of the AI robot.
export const CREW = [
  { name: 'Mia', job: 'Reads the candles', shirt: '#ffc233', hair: '#6b3f2a', skin: '#ffdcbf', style: 'bun', tool: 'lens' },
  { name: 'Leo', job: 'Draws the lines', shirt: '#3b9dff', hair: '#2a2f45', skin: '#eab88f', style: 'short', tool: 'pencil' },
  { name: 'Zoe', job: 'Marks the zones', shirt: '#35c98a', hair: '#e0633c', skin: '#ffe3cd', style: 'tails', tool: 'roller' },
  { name: 'Max', job: 'Plans entry, SL, TP', shirt: '#ff7a59', hair: '#1f6fd1', skin: '#b87b52', style: 'cap', tool: 'flag' },
  { name: 'Kai', job: 'Places the orders', shirt: '#eef6ff', hair: '#141c33', skin: '#f3c79f', style: 'headset', tool: 'phone' },
];
const EDGE = '#0b2440';
const dot = (c, x, y, rx, ry, color) => { c.fillStyle = color; c.beginPath(); c.ellipse(x, y, rx, ry, 0, 0, 7); c.fill(); };
const limb = (c, color, width, ...p) => { c.strokeStyle = color; c.lineWidth = width; c.beginPath(); c.moveTo(p[0], p[1]); for (let i = 2; i < p.length; i += 2) c.lineTo(p[i], p[i + 1]); c.stroke(); };
const box = (c, x, y, w, h, r, color, edge) => { c.fillStyle = color; c.beginPath(); c.roundRect(x, y, w, h, r); c.fill(); if (edge) { c.strokeStyle = edge; c.lineWidth = 1; c.stroke(); } };

const TOOLS = {
  lens(c) { limb(c, '#7a4a2b', 2.6, 0, 0, 5, -4); dot(c, 9.5, -7.5, 5.4, 5.4, 'rgba(190,232,255,.75)'); c.strokeStyle = '#fff'; c.lineWidth = 1.8; c.stroke(); limb(c, '#fff', 1.2, 7, -9, 9, -11); },
  pencil(c) { limb(c, '#ffd447', 3.4, -3, 3, 8, -8); limb(c, '#ff8fa3', 3.4, -4, 4, -3, 3); limb(c, '#fff3d6', 2.6, 8, -8, 10, -10); limb(c, EDGE, 1.6, 10, -10, 11.4, -11.4); },
  roller(c) { limb(c, '#dfeaf5', 2, 0, 0, 5, -5, 5, -8); box(c, 0, -13, 12, 5.4, 2, '#7cf0c0', EDGE); },
  flag(c) { limb(c, '#dfeaf5', 2, 0, 3, 2, -15); c.fillStyle = '#ff5470'; c.beginPath(); c.moveTo(2, -15); c.lineTo(13, -11.5); c.lineTo(1.4, -7.5); c.fill(); },
  phone(c) { box(c, -1, -9, 7, 11.5, 1.8, '#17263d', '#cfe6fb'); box(c, 0.4, -7.4, 4.2, 7.6, 0.8, '#6fd3ff'); },
};

function hair(c, w, back) {
  const h = w.hair;
  if (back) {
    if (w.style === 'tails') { dot(c, -11.5, -31, 3.6, 5.6, h); dot(c, 10.5, -31, 3.2, 5.2, h); }
    if (w.style === 'bun') { dot(c, -3, -46.5, 4.6, 4.4, h); dot(c, -5, -33, 8, 9.5, h); }
    return;
  }
  c.fillStyle = h; c.beginPath();
  c.arc(0, -35, 11.2, Math.PI * 0.98, Math.PI * 2.02);
  if (w.style === 'cap') c.lineTo(-11, -37.5); else if (w.style === 'short' || w.style === 'headset') { c.lineTo(8, -39); c.lineTo(5, -37); c.lineTo(1, -40); c.lineTo(-4, -37); c.lineTo(-9, -36); } else c.quadraticCurveTo(4, -43, -10.6, -33);
  c.fill();
  if (w.style === 'cap') { box(c, 3, -39.5, 14, 3, 1.5, h, EDGE); dot(c, 0, -46, 1.6, 1.4, '#fff'); }
  if (w.style === 'headset') { c.strokeStyle = '#58b8ff'; c.lineWidth = 2; c.beginPath(); c.arc(0, -35, 12, Math.PI * 1.05, Math.PI * 1.95); c.stroke(); box(c, -13.4, -37, 4, 7, 2, '#58b8ff', EDGE); limb(c, '#58b8ff', 1.4, -11, -30, -4, -26.5, 3, -27); }
}

// (x, y) is the point between the feet; at scale 1 a person is about 50 pixels tall
export function person(c, i, x, y, scale, { face = 1, walk = false, mood = '', work = false, t = 0 }) {
  const w = CREW[i], step = walk ? Math.sin(t * 12 + i) : 0, hop = mood === 'happy' ? Math.abs(Math.sin(t * 7 + i)) * 8 : walk ? Math.abs(Math.cos(t * 12 + i)) * 1.8 : Math.sin(t * 2.3 + i * 1.7) * 0.5 + 0.5;
  c.save(); c.translate(x, y); c.scale(scale * face, scale); c.lineCap = c.lineJoin = 'round'; c.setLineDash([]); c.shadowBlur = 0; c.globalAlpha = 1;
  dot(c, 0, 0, 10 - hop * 0.4, 2.3, 'rgba(10,50,95,.22)');
  c.translate(0, -hop);
  const lift = Math.max(0, step) * 2.5, lift2 = Math.max(0, -step) * 2.5;
  limb(c, '#2c4a70', 4.6, -3.2, -13, -3.2 + step * 5, -2.4 - lift); limb(c, '#35588a', 4.6, 3.2, -13, 3.2 - step * 5, -2.4 - lift2);
  dot(c, -2.2 + step * 5, -1.6 - lift, 3.9, 2.1, '#fff'); dot(c, 4.2 - step * 5, -1.6 - lift2, 3.9, 2.1, '#fff');
  // the arm behind the body
  const cheer = mood === 'happy', swing = cheer ? -10 : step * 5;
  limb(c, w.skin, 3.6, -6, -22, -10, cheer ? -32 : -16 + swing * 0.4);
  hair(c, w, true);
  box(c, -7.8, -26, 15.6, 15, 6, w.shirt, EDGE);
  if (i === 4) { c.fillStyle = '#2f86ff'; c.beginPath(); c.moveTo(1, -25); c.lineTo(3.4, -20); c.lineTo(1, -14); c.lineTo(-1.4, -20); c.fill(); }
  // head
  dot(c, 0, -35, 10.8, 10.4, w.skin); c.strokeStyle = EDGE; c.lineWidth = 0.9; c.stroke();
  hair(c, w, false);
  const shut = (t + i * 0.9) % 3.6 < 0.14, ex = 1.2 + (work ? 0.8 : Math.sin(t * 0.8 + i) * 0.8);
  if (shut || cheer) for (const e of [-3, 4.6]) { c.strokeStyle = EDGE; c.lineWidth = 1.3; c.beginPath(); c.arc(ex + e, -33.4, 1.9, Math.PI, 0); c.stroke(); } else for (const e of [-3, 4.6]) { dot(c, ex + e, -34, 1.9, 2.7, EDGE); dot(c, ex + e + 0.6, -35, 0.75, 0.9, '#fff'); }
  dot(c, ex - 5.6, -30.4, 1.9, 1.2, 'rgba(255,110,130,.5)'); dot(c, ex + 7, -30.4, 1.7, 1.2, 'rgba(255,110,130,.5)');
  c.strokeStyle = EDGE; c.lineWidth = 1.2; c.beginPath();
  if (mood === 'sad') { c.arc(ex + 0.8, -27.2, 2.2, Math.PI * 1.15, Math.PI * 1.85); c.stroke(); } else if (cheer) { c.arc(ex + 0.8, -31, 2.7, 0, Math.PI); c.fillStyle = '#c2334d'; c.fill(); } else { c.arc(ex + 0.8, -31.3, 2.4, 0.25, Math.PI - 0.25); c.stroke(); }
  // the arm with the tool
  const hand = cheer ? [11, -33] : work ? [12, -23 + Math.sin(t * 16) * 1.6] : [10.5, -17 - step * 1.4 + Math.sin(t * 2 + i)];
  limb(c, w.skin, 3.6, 5.6, -22, ...hand);
  c.translate(...hand); c.rotate(work ? Math.sin(t * 16) * 0.12 : 0); TOOLS[w.tool](c);
  c.restore();
}

export class Crew {
  constructor(still) { this.still = still; this.people = CREW.map(() => ({ x: null, y: 0, face: 1, walk: false })); this.last = 0; this.cheer = { mood: '', until: 0 }; this.talk = null; }

  // news from the robot, shown for a few seconds: { who, text, mood }
  tell(text, mood, everyone) { this.talk = { text, until: performance.now() + 4500 }; this.cheer = { mood, everyone, until: performance.now() + 3500 }; }
  mood(i) { const m = this.cheer; return performance.now() < m.until && (m.everyone || i === 4) ? m.mood : ''; }
  time() { return this.still ? 1 : performance.now() / 1000; }

  // jobs: one { x, y, work, say } for each person, in chart pixels
  draw(c, jobs, scale, width) {
    const now = performance.now(), dt = Math.min(0.1, (now - this.last) / 1000), t = this.time(); this.last = now;
    const bubbles = [];
    this.people.forEach((p, i) => {
      const j = jobs[i];
      if (p.x === null || this.still) { p.x = j.x; p.y = j.y; }
      const dx = j.x - p.x, dy = j.y - p.y, far = Math.hypot(dx, dy), pace = (j.work ? Math.max(260, far * 9) : j.hurry ? 240 : 46) * dt, k = far < 0.5 ? 0 : Math.min(1, pace / far);
      p.x += dx * k; p.y += dy * k;
      p.walk = !this.still && far > 2; if (Math.abs(dx) > 1.5) p.face = dx > 0 ? 1 : -1;
      person(c, i, p.x, p.y, scale, { face: p.face, walk: p.walk, work: j.work, mood: this.mood(i), t });
      const say = i === 4 && this.talk && now < this.talk.until ? this.talk.text : j.say;
      if (say) bubbles.push([say, p.x, p.y - 58 * scale]);
    });
    for (const [text, x, y] of bubbles) {
      c.font = '600 11px Geist, sans-serif'; const w = c.measureText(text).width + 14, left = Math.max(3, Math.min(width - w - 3, x - w / 2)), top = Math.max(14, y);
      c.fillStyle = '#0d3157'; c.beginPath(); c.roundRect(left, top - 11, w, 20, 8); c.moveTo(x - 4, top + 8); c.lineTo(x, top + 14); c.lineTo(x + 4, top + 8); c.fill();
      c.fillStyle = '#fff'; c.textAlign = 'left'; c.textBaseline = 'middle'; c.fillText(text, left + 7, top - 0.5);
    }
  }
}
