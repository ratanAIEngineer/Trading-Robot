// The AI ball in real 3D. It is rendered once and then drawn both on the chart and in the panel.
import * as THREE from './vendor/three.module.js';

const VIEW = 1.95; // how much of the scene, from the middle to the edge, fits in the picture

export class Orb3D {
  constructor() {
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
    this.renderer.setSize(420, 420, false);
    this.canvas = this.renderer.domElement; this.ok = true; this.at = 0; this.t = 0;
    this.canvas.addEventListener('webglcontextlost', (e) => { e.preventDefault(); this.ok = false; });
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(30, 1, 0.1, 50); this.camera.position.z = VIEW / Math.tan(Math.PI / 12);
    this.lamp = new THREE.PointLight(0xffffff, 60); this.rim = new THREE.PointLight(0x4fe3ff, 45);
    this.scene.add(new THREE.HemisphereLight(0xe6f6ff, 0x1c5fae, 1.5), this.lamp, this.rim);
    this.ball = new THREE.Group(); this.scene.add(this.ball);
    const shiny = (color, extra = {}) => new THREE.MeshStandardMaterial({ color, roughness: 0.18, metalness: 0.25, ...extra });
    this.core = new THREE.Mesh(new THREE.SphereGeometry(1, 48, 32), shiny(0x2590f5)); this.ball.add(this.core);
    // a net around the ball makes the turning visible
    this.net = new THREE.LineSegments(new THREE.WireframeGeometry(new THREE.IcosahedronGeometry(1.03, 2)), new THREE.LineBasicMaterial({ color: 0xbfe9ff, transparent: true, opacity: 0.38 })); this.ball.add(this.net);
    // the letters lie on the curved front of the ball
    const paper = document.createElement('canvas'); paper.width = 512; paper.height = 512;
    const g = paper.getContext('2d'); g.font = '600 290px Geist, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle'; g.shadowColor = '#04427f'; g.shadowBlur = 26; g.fillStyle = '#fff'; g.fillText('AI', 256, 270);
    const map = new THREE.CanvasTexture(paper); map.colorSpace = THREE.SRGBColorSpace;
    const wide = 1.5; this.sign = new THREE.Mesh(new THREE.SphereGeometry(1.05, 32, 24, Math.PI / 2 - wide / 2, wide, Math.PI / 2 - wide / 2, wide), new THREE.MeshBasicMaterial({ map, transparent: true })); this.ball.add(this.sign);
    // rings with small balls that fly in front of and behind the ball
    this.rings = [[1.42, 0x8fdcff, 1.25, 0.25, 0.9, 0xffd447], [1.58, 0x4fc3f7, 1.9, -0.55, -0.65, 0x35e0a1], [1.7, 0xd6f1ff, 1.45, 0.85, 0.5, 0xff8a65]].map(([r, color, rx, rz, speed, moon]) => {
      const tilt = new THREE.Group(), spin = new THREE.Group(), m = new THREE.Mesh(new THREE.SphereGeometry(0.1, 20, 14), shiny(moon, { emissive: moon, emissiveIntensity: 0.25 }));
      tilt.rotation.set(rx, 0, rz); m.position.x = r; spin.add(new THREE.Mesh(new THREE.TorusGeometry(r, 0.018, 10, 90), shiny(color, { emissive: color, emissiveIntensity: 0.45 })), m); tilt.add(spin); this.ball.add(tilt);
      return { tilt, spin, speed };
    });
  }

  render(speed) {
    const now = performance.now();
    if (now - this.at < 28) return; // about 30 pictures a second is smooth enough and keeps the PC free
    this.t += Math.min(0.1, (now - this.at) / 1000) * speed; this.at = now;
    const t = this.t, b = this.ball;
    b.position.y = Math.sin(t * 1.6) * 0.09; b.rotation.set(Math.sin(t * 0.9) * 0.22, Math.sin(t * 0.7) * 0.5, Math.sin(t * 0.55) * 0.1);
    b.scale.setScalar(0.98 + Math.sin(t * 2.4) * 0.025);
    this.net.rotation.set(t * 0.25, t * 0.6, 0);
    for (const r of this.rings) { r.spin.rotation.z = t * r.speed * 1.6; r.tilt.rotation.y = Math.sin(t * 0.4 + r.speed) * 0.5; }
    this.lamp.position.set(Math.cos(t * 0.8) * 3.5, 3, 4); this.rim.position.set(-Math.cos(t * 0.8) * 4, -2.5, 1.5);
    this.renderer.render(this.scene, this.camera);
  }

  // r is the radius of the ball itself
  draw(c, x, y, r, speed) { this.render(speed); const half = r * VIEW; c.drawImage(this.canvas, x - half, y - half, half * 2, half * 2); }
}
