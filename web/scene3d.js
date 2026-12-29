// WebGL scenes: the market burst at the top, and the live 3D candle chart.
import * as THREE from './vendor/three.module.js';
import { OrbitControls } from './vendor/OrbitControls.js';

const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
const UP = 0x4fb82f, DOWN = 0xe5484d, BLUE = 0x0288d1;

// A text label that always faces the camera.
class Label {
  constructor(scene) {
    this.canvas = document.createElement('canvas'); this.canvas.width = 384; this.canvas.height = 72;
    this.texture = new THREE.CanvasTexture(this.canvas); this.texture.colorSpace = THREE.SRGBColorSpace;
    this.sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: this.texture, depthTest: false }));
    this.sprite.scale.set(6.4, 1.2, 1); this.sprite.renderOrder = 5; scene.add(this.sprite); this.text = '';
  }
  set(text, color, x, y) {
    this.sprite.visible = !!text; this.sprite.position.set(x, y, 1.6);
    if (text + color === this.text) return;
    this.text = text + color;
    const g = this.canvas.getContext('2d'); g.clearRect(0, 0, 384, 72);
    g.fillStyle = color; g.beginPath(); g.roundRect(2, 6, 380, 60, 14); g.fill();
    g.fillStyle = '#fff'; g.font = '600 34px Mono, monospace'; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText(text, 192, 38);
    this.texture.needsUpdate = true;
  }
}

export class Candles3D {
  constructor(box, onLost) {
    this.box = box; this.on = false; this.count = 64; this.step = 0.52;
    this.renderer = new THREE.WebGLRenderer({ antialias: true });
    this.renderer.setPixelRatio(Math.min(2, devicePixelRatio));
    this.renderer.domElement.addEventListener('webglcontextlost', (e) => { e.preventDefault(); onLost(); });
    box.append(this.renderer.domElement);
    this.scene = new THREE.Scene(); this.scene.background = new THREE.Color(0xe6f6fb); this.scene.fog = new THREE.Fog(0xe6f6fb, 50, 110);
    this.camera = new THREE.PerspectiveCamera(42, 1, 0.1, 200);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    Object.assign(this.controls, { enableDamping: true, maxPolarAngle: 1.52, minDistance: 9, maxDistance: 75, autoRotateSpeed: 1.4 });
    this.reset();
    const sun = new THREE.DirectionalLight(0xffffff, 2.6); sun.position.set(12, 24, 18);
    const sky = new THREE.HemisphereLight(0xffffff, 0xbfe8c4, 1.7);
    this.floor = new THREE.GridHelper(90, 60, 0xa5d8ec, 0xcdeaf1); this.scene.add(sun, sky, this.floor);
    const mesh = (geometry, n = this.count) => {
      const m = new THREE.InstancedMesh(geometry, new THREE.MeshStandardMaterial({ roughness: 0.3, metalness: 0.08 }), n);
      m.count = 0; m.frustumCulled = false; this.scene.add(m); return m;
    };
    this.bodies = mesh(new THREE.BoxGeometry(0.42, 1, 0.42)); this.wicks = mesh(new THREE.BoxGeometry(0.07, 1, 0.07));
    this.entries = mesh(new THREE.ConeGeometry(0.34, 0.8, 20), 200); this.exits = mesh(new THREE.SphereGeometry(0.27, 18, 14), 200);
    const width = this.count * this.step + 3, sheet = (color, opacity) => { const s = new THREE.Mesh(new THREE.PlaneGeometry(width, 6), new THREE.MeshBasicMaterial({ color, transparent: true, opacity, side: THREE.DoubleSide, depthWrite: false })); s.rotation.x = -Math.PI / 2; this.scene.add(s); return s; };
    this.priceSheet = sheet(BLUE, 0.16); this.profitSheet = sheet(UP, 0.26);
    this.priceLabel = new Label(this.scene); this.profitLabel = new Label(this.scene);
    new ResizeObserver(() => this.size()).observe(box);
  }

  size() {
    const { clientWidth: w, clientHeight: h } = this.box;
    if (!w || !h) return;
    this.renderer.setSize(w, h); this.camera.aspect = w / h; this.camera.updateProjectionMatrix();
  }

  reset() { this.camera.position.set(10.5, 11, 30); this.controls.target.set(2.2, 6.4, 0); this.controls.autoRotate = false; this.controls.update(); }
  rotate() { this.controls.autoRotate = !this.controls.autoRotate; return this.controls.autoRotate; }
  zoom(factor) {
    const arm = this.camera.position.clone().sub(this.controls.target);
    arm.setLength(Math.min(75, Math.max(9, arm.length() * factor))); this.camera.position.copy(this.controls.target).add(arm);
  }

  setLight(on) {  // the AI and copy screens have a violet floor
    const air = on ? 0xeee9ff : 0xe6f6fb;
    this.scene.background.set(air); this.scene.fog.color.set(air);
    this.scene.remove(this.floor); this.floor.geometry.dispose(); this.floor.material.dispose();
    this.floor = on ? new THREE.GridHelper(90, 60, 0x8f6bff, 0xcfc2ff) : new THREE.GridHelper(90, 60, 0xa5d8ec, 0xcdeaf1);
    this.scene.add(this.floor);
  }

  show(on) {
    if (on === this.on) return;
    this.on = on;
    if (!on) return;
    this.size();
    const loop = () => { if (!this.on) return; requestAnimationFrame(loop); this.controls.update(); this.renderer.render(this.scene, this.camera); };
    loop();
  }

  // trades: closed and open ones of this symbol, positions: open ones only
  update({ bars, digits, seconds, trades, positions }) {
    if (!this.on || !bars.length) return;
    const rows = bars.slice(-this.count), from = bars.length - rows.length, entries = positions.map((p) => p.price_open);
    const lo = Math.min(...rows.map((b) => b.low), ...entries), hi = Math.max(...rows.map((b) => b.high), ...entries), k = 13 / (hi - lo || 1);
    const y = (p) => (p - lo) * k + 0.6, x = (i) => (i - rows.length / 2) * this.step, m = new THREE.Matrix4(), flip = new THREE.Matrix4().makeRotationX(Math.PI), color = new THREE.Color();
    this.bodies.count = this.wicks.count = rows.length;
    rows.forEach((b, i) => {
      const body = Math.max(0.05, Math.abs(b.close - b.open) * k), wick = Math.max(0.05, (b.high - b.low) * k);
      color.setHex(b.close >= b.open ? UP : DOWN);
      this.bodies.setMatrixAt(i, m.makeScale(1, body, 2.2).setPosition(x(i), (y(b.open) + y(b.close)) / 2, 0)); this.bodies.setColorAt(i, color);
      this.wicks.setMatrixAt(i, m.makeScale(1, wick, 1).setPosition(x(i), (y(b.high) + y(b.low)) / 2, 0)); this.wicks.setColorAt(i, color);
    });
    const at = new Map(rows.map((b, i) => [b.time, i])), spot = (t) => at.get(t - (t % seconds));
    let e = 0, c = 0;
    for (const t of trades) {
      const i = spot(t.time_open), j = t.time ? spot(t.time) : undefined, buy = t.side === 'BUY';
      if (i !== undefined && t.price_open && e < 200) {
        m.identity(); if (!buy) m.copy(flip);
        this.entries.setMatrixAt(e, m.setPosition(x(i), y(t.price_open) + (buy ? -0.7 : 0.7), 1.5)); this.entries.setColorAt(e++, color.setHex(buy ? UP : DOWN));
      }
      if (j !== undefined && t.price_close && c < 200) { this.exits.setMatrixAt(c, m.identity().setPosition(x(j), y(t.price_close), 1.5)); this.exits.setColorAt(c++, color.setHex(t.profit >= 0 ? UP : DOWN)); }
    }
    this.entries.count = e; this.exits.count = c;
    for (const o of [this.bodies, this.wicks, this.entries, this.exits]) { o.instanceMatrix.needsUpdate = true; if (o.instanceColor) o.instanceColor.needsUpdate = true; }
    const price = rows.at(-1).close, edge = x(rows.length) + 2.2;
    this.priceSheet.position.y = y(price); this.priceLabel.set(price.toFixed(digits), '#0277bd', edge, y(price));
    const held = positions.length > 0;
    this.profitSheet.visible = held;
    if (held) {
      const entry = positions.reduce((s, p) => s + p.price_open * p.volume, 0) / positions.reduce((s, p) => s + p.volume, 0), profit = positions.reduce((s, p) => s + p.profit, 0);
      this.profitSheet.position.y = y(entry); this.profitSheet.material.color.setHex(profit >= 0 ? UP : DOWN);
      this.profitLabel.set(`P/L ${profit >= 0 ? '+' : ''}${profit.toFixed(2)}`, profit >= 0 ? '#2e7d32' : '#c62828', -edge + 3, y(entry));
    } else this.profitLabel.set('', '', 0, 0);
  }
}
