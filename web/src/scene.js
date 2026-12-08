// three.js view of one room: walls cut from the plan outline, windows and doors as
// openings, furniture as simple parametric pieces, and a sun light from the real sun path.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { CSS2DObject, CSS2DRenderer } from 'three/addons/renderers/CSS2DRenderer.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { add, fmtFtIn, len, mul, norm, sub } from './geometry.js';
import { CATALOG, bedUnderside, rectOf } from './layout.js';

const CUT_H = 1.25;          // dollhouse cut height for walls between camera and room
const DOOR_H = 80 / 12;      // standard 6′8″ door
const EYE_H = 5.25;          // standing eye height
const EXT_T = 1.0, INT_T = 0.45; // drawn wall thickness (visual only)
// Sunlight colour by sun height: deep amber near the horizon, golden higher up.
const SUN_STOPS = [[0, '#ff8424'], [6, '#ff9e33'], [15, '#ffb443'], [30, '#ffc65a'], [55, '#ffd472']];
function sunColor(el) {
  const c = new THREE.Color();
  for (let i = 1; i < SUN_STOPS.length; i++) {
    const [e0, c0] = SUN_STOPS[i - 1], [e1, c1] = SUN_STOPS[i];
    if (el <= e1 || i === SUN_STOPS.length - 1) {
      return c.lerpColors(new THREE.Color(c0), new THREE.Color(c1), Math.min(1, Math.max(0, (el - e0) / (e1 - e0))));
    }
  }
  return c;
}

// Light shaft through a sunlit window: additive, fading away from the glass.
const BEAM_MAT = new THREE.ShaderMaterial({
  uniforms: { color: { value: new THREE.Color('#ffc65a') }, strength: { value: 0.16 } },
  vertexShader: 'attribute float fade; varying float vFade; void main() { vFade = fade; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
  fragmentShader: 'uniform vec3 color; uniform float strength; varying float vFade; void main() { gl_FragColor = vec4(color * strength * vFade * vFade, 1.0); }',
  blending: THREE.AdditiveBlending, transparent: true, depthWrite: false, side: THREE.DoubleSide,
});

const CASTER_LAYER = 1;      // full-height shadow casters, seen only by the sun's shadow camera

const M = {
  wall: new THREE.MeshStandardMaterial({ color: '#f3f1ec', roughness: 0.95 }),
  // outside face of a wall: unlit, so the sun only shows where it really lands inside
  wallOut: new THREE.MeshBasicMaterial({ color: '#cfccc5' }),
  poche: new THREE.MeshBasicMaterial({ color: '#3a3d43' }), // cut wall tops, drawn flat like a plan
  caster: new THREE.MeshBasicMaterial({ color: '#000' }),
  // The slab's shadow depth comes from its top face, so nothing just under the ceiling leaks sun.
  ceilCaster: new THREE.MeshBasicMaterial({ color: '#000', shadowSide: THREE.FrontSide }),
  glass: new THREE.MeshStandardMaterial({ color: '#a9c9e8', transparent: true, opacity: 0.2, roughness: 0.05, depthWrite: false }),
  frame: new THREE.MeshStandardMaterial({ color: '#7b8088', roughness: 0.6 }),
  door: new THREE.MeshStandardMaterial({ color: '#cdb796', roughness: 0.75 }),
  closetFloor: new THREE.MeshStandardMaterial({ color: '#d8d1c5', roughness: 1 }),
  swing: new THREE.MeshBasicMaterial({ color: '#e0a100', transparent: true, opacity: 0.24, depthWrite: false }),
  swingLine: new THREE.LineBasicMaterial({ color: '#a87500' }),
  mattress: new THREE.MeshStandardMaterial({ color: '#f5f2ec', roughness: 0.9 }),
  pillow: new THREE.MeshStandardMaterial({ color: '#ffffff', roughness: 0.9 }),
  dark: new THREE.MeshStandardMaterial({ color: '#2f3237', roughness: 0.7 }),
};
const WALL_MATS = [M.wall, M.wall, M.poche, M.wall, M.wall, M.wall];

function gridTexture(step) {
  const px = 256;
  const c = document.createElement('canvas');
  c.width = c.height = px;
  const g = c.getContext('2d');
  g.fillStyle = '#ece6db';
  g.fillRect(0, 0, px, px);
  const n = Math.max(1, Math.round(1 / step));
  g.strokeStyle = 'rgba(70,55,40,0.12)';
  g.lineWidth = 2;
  for (let i = 1; i < n; i++) {
    const p = (i * px) / n;
    g.beginPath(); g.moveTo(p, 0); g.lineTo(p, px); g.moveTo(0, p); g.lineTo(px, p); g.stroke();
  }
  g.strokeStyle = 'rgba(70,55,40,0.3)';
  g.lineWidth = 3;
  g.beginPath(); g.moveTo(0, 0); g.lineTo(0, px); g.moveTo(0, 0); g.lineTo(px, 0);
  g.moveTo(px, 0); g.lineTo(px, px); g.moveTo(0, px); g.lineTo(px, px); g.stroke();
  const t = new THREE.CanvasTexture(c);
  t.wrapS = t.wrapT = THREE.RepeatWrapping;
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 8;
  return t;
}

// A flat polygon on the floor plane. Shape space is (x, -z) so world UVs stay in feet.
function floorGeometry(poly) {
  const shape = new THREE.Shape(poly.map(([x, z]) => new THREE.Vector2(x, -z)));
  const g = new THREE.ShapeGeometry(shape);
  g.rotateX(-Math.PI / 2);
  return g;
}

function boxAlong(a, u, n, s0, s1, t, y0, y1, mats) {
  const L = s1 - s0, H = y1 - y0;
  const m = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), mats);
  const c = add(add(a, mul(u, (s0 + s1) / 2)), mul(n, t / 2));
  m.scale.set(L, H, t);
  m.position.set(c[0], y0 + H / 2, c[1]);
  m.rotation.y = Math.atan2(-u[1], u[0]);
  return m;
}

function label(text, cls) {
  const el = document.createElement('div');
  el.className = cls;
  el.textContent = text;
  return new CSS2DObject(el);
}

export class RoomScene {
  constructor(container, cb) {
    this.el = container;
    this.cb = cb;
    this.view = '3d';
    this.selectedId = null;
    this.items = [];
    this.status = new Map();
    this.pieces = [];
    this.showDims = true;
    this.pad = { top: 56, bottom: 130 }; // px covered by the controls at the top and the sun timeline (setPadding)

    const r = (this.renderer = new THREE.WebGLRenderer({ antialias: true }));
    r.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    r.shadowMap.enabled = true;
    r.shadowMap.type = THREE.PCFShadowMap;
    r.toneMapping = THREE.NeutralToneMapping;
    container.appendChild(r.domElement);
    this.labels = new CSS2DRenderer();
    Object.assign(this.labels.domElement.style, { position: 'absolute', inset: '0', pointerEvents: 'none', zIndex: '1', overflow: 'hidden' });
    container.appendChild(this.labels.domElement);

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color('#e4e8ec');
    this.persp = new THREE.PerspectiveCamera(42, 1, 0.1, 400);
    this.ortho = new THREE.OrthographicCamera(-10, 10, 10, -10, 0.1, 400);
    this.ortho.up.set(0, 0, -1); // top of the screen = top of the plan page
    this.orbit = new OrbitControls(this.persp, r.domElement);
    this.orbit.enableDamping = true;
    this.orbit.maxPolarAngle = Math.PI * 0.47;
    this.planCtl = new OrbitControls(this.ortho, r.domElement);
    this.planCtl.enableRotate = false;
    this.planCtl.mouseButtons = { LEFT: THREE.MOUSE.PAN, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };
    this.planCtl.screenSpacePanning = true;
    this.planCtl.enabled = false;

    this.hemi = new THREE.HemisphereLight('#ffffff', '#cfc6b8', 1.5);
    this.scene.add(this.hemi);
    this.fill = new THREE.DirectionalLight('#ffffff', 0.55);
    this.fill.position.set(-30, 60, -20);
    this.scene.add(this.fill);
    this.sun = new THREE.DirectionalLight('#ffc65a', 0);
    this.sun.castShadow = true;
    this.sun.shadow.mapSize.set(2048, 2048);
    this.sun.shadow.bias = -0.0004;
    this.sun.shadow.normalBias = 0.03;
    this.sun.shadow.radius = 1.5;
    this.sun.shadow.camera.layers.enable(CASTER_LAYER);
    this.scene.add(this.sun, this.sun.target);

    // Bloom: sunlit surfaces glow the way bright daylight does to the eye.
    this.composer = new EffectComposer(r);
    this.renderPass = new RenderPass(this.scene, this.persp);
    this.bloom = new UnrealBloomPass(new THREE.Vector2(256, 256), 0.55, 0.6, 1.15);
    this.bloom.enabled = false;
    this.composer.addPass(this.renderPass);
    this.composer.addPass(this.bloom);
    this.composer.addPass(new OutputPass());

    this.beams = new THREE.Group();
    this.scene.add(this.beams);

    this.roomGroup = new THREE.Group();
    this.furnGroup = new THREE.Group();
    this.overlay = new THREE.Group();
    this.scene.add(this.roomGroup, this.furnGroup, this.overlay);

    this.ghost = new THREE.Mesh(new THREE.PlaneGeometry(1, 1).rotateX(-Math.PI / 2),
      new THREE.MeshBasicMaterial({ color: '#1b64be', transparent: true, opacity: 0.28, depthWrite: false }));
    this.ghost.visible = false;
    this.ghost.renderOrder = 2;
    this.overlay.add(this.ghost);

    this.ray = new THREE.Raycaster();
    this.ground = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
    this.eye = { pos: new THREE.Vector3(), yaw: 0, pitch: -0.05 };
    this.bindEvents();
    new ResizeObserver(() => this.resize()).observe(container);
    this.resize();
    r.setAnimationLoop(() => this.frame());
  }

  get camera() { return this.view === 'plan' ? this.ortho : this.persp; }

  resize() {
    const w = this.el.clientWidth, h = this.el.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h);
    this.composer.setPixelRatio(this.renderer.getPixelRatio());
    this.composer.setSize(w, h);
    this.labels.setSize(w, h);
    this.persp.aspect = w / h;
    this.applyOffset();
    this.fitOrtho();
  }

  // The page measures its overlays, which scale with the window, and passes their size here.
  setPadding(top, bottom) {
    if (Math.abs(top - this.pad.top) < 1 && Math.abs(bottom - this.pad.bottom) < 1) return;
    this.pad = { top, bottom };
    this.applyOffset();
    this.fitOrtho();
  }

  // Keep the room in the part of the view not covered by the controls (top) and sun timeline (bottom).
  applyOffset() {
    const w = this.el.clientWidth, h = this.el.clientHeight;
    const dy = this.view === 'eye' ? 0 : (this.pad.bottom - this.pad.top) / 2;
    for (const cam of [this.persp, this.ortho]) {
      if (dy) cam.setViewOffset(w, h, 0, dy, w, h); else cam.clearViewOffset();
      cam.updateProjectionMatrix();
    }
  }

  fitOrtho() {
    if (!this.ctx) return;
    const w = this.el.clientWidth, h = this.el.clientHeight;
    const { box } = this.ctx;
    const usable = Math.max(200, h - this.pad.top - this.pad.bottom);
    const aspect = w / h;
    const halfH = Math.max(((box.maxZ - box.minZ + 3) / 2) * (h / usable), (box.maxX - box.minX + 3) / 2 / aspect);
    this.ortho.left = -halfH * aspect; this.ortho.right = halfH * aspect;
    this.ortho.top = halfH; this.ortho.bottom = -halfH;
    this.ortho.updateProjectionMatrix();
  }

  // ---------------------------------------------------------------- room
  setRoom(ctx, assume, grid) {
    this.ctx = ctx;
    this.assume = assume;
    this.clear(this.roomGroup);
    this.pieces = [];
    const { poly, edges, convex, box } = ctx;
    const H = assume.ceiling;
    this.gridTex?.dispose();
    this.gridTex = gridTexture(grid);
    const floor = new THREE.Mesh(floorGeometry(poly), new THREE.MeshStandardMaterial({ map: this.gridTex, roughness: 0.92 }));
    floor.receiveShadow = true;
    floor.userData.floor = true;
    this.floor = floor;
    this.roomGroup.add(floor);

    const center = ctx.center;
    edges.forEach((e, i) => {
      if (e.L < 0.05) return;
      const t = e.exterior ? EXT_T : INT_T;
      const prev = edges[(i - 1 + edges.length) % edges.length];
      const next = edges[(i + 1) % edges.length];
      const e0 = convex[i] ? (prev.exterior ? EXT_T : INT_T) : 0;
      const e1 = convex[(i + 1) % edges.length] ? (next.exterior ? EXT_T : INT_T) : 0;
      const cuts = [];
      for (const w of e.windows) cuts.push({ s0: w.from_ft, s1: w.to_ft, kind: 'window', assumed: w.assumed });
      for (const d of e.doors) cuts.push({ s0: d.from_ft, s1: d.to_ft, kind: 'door' });
      cuts.sort((a, b) => a.s0 - b.s0);
      const breaks = [-e0, ...cuts.flatMap((c) => [c.s0, c.s1]), e.L + e1];
      for (let k = 0; k < breaks.length - 1; k++) {
        const s0 = breaks[k], s1 = breaks[k + 1];
        if (s1 - s0 < 0.01) continue;
        const cut = cuts.find((c) => c.s0 <= s0 + 1e-6 && c.s1 >= s1 - 1e-6);
        const spans = !cut ? [[0, H]] : cut.kind === 'window' ? [[0, assume.sill], [assume.head, H]] : [[DOOR_H, H]];
        for (const [y0, y1] of spans) {
          if (y1 - y0 < 0.01) continue;
          const vis = boxAlong(e.a, e.u, e.n, s0, s1, t, y0, y1, WALL_MATS);
          const th = vis.rotation.y; // box local +z in world: (sin th, cos th)
          const mats = [...WALL_MATS];
          mats[Math.sin(th) * e.n[0] + Math.cos(th) * e.n[1] > 0 ? 4 : 5] = M.wallOut;
          if (s0 <= -e0 + 1e-6) mats[1] = M.wallOut;       // wall ends at the room's corners face outside;
          if (s1 >= e.L + e1 - 1e-6) mats[0] = M.wallOut;  // ends at a window or door (jambs) stay lit
          vis.material = mats;
          vis.receiveShadow = true;
          this.roomGroup.add(vis);
          this.pieces.push({ mesh: vis, y0, y1, n: e.n });
          const cast = boxAlong(e.a, e.u, e.n, s0, s1, t, y0, y1, M.caster);
          cast.castShadow = true;
          cast.layers.set(CASTER_LAYER);
          this.roomGroup.add(cast);
        }
        if (cut?.kind === 'window') this.addWindow(e, s0, s1, t, assume);
        if (cut?.assumed) { // not on the plan: say so where the plan view shows it
          const p = add(add(e.a, mul(e.u, (s0 + s1) / 2)), mul(e.n, t + 0.9));
          const lab = label('Window (assumed)', 'tag tag-room');
          lab.position.set(p[0], 0.05, p[1]);
          lab.userData.plan = true;
          this.roomGroup.add(lab);
        }
      }
      if (this.showDims && e.L >= 1.5) {
        const mid = add(add(e.a, mul(e.u, e.L / 2)), mul(e.n, -0.85));
        const lab = label(fmtFtIn(e.L), 'dim');
        lab.position.set(mid[0], 0.05, mid[1]);
        lab.userData.dim = true;
        this.roomGroup.add(lab);
      }
    });

    ctx.openings.forEach((o) => this.addDoor(o));
    (ctx.room.closets || []).forEach((c) => this.addCloset(c, H, center));

    // Ceiling caster: the floor slab above stops sun coming in over the walls.
    const pad = EXT_T + 0.2;
    const ceil = new THREE.Mesh(new THREE.BoxGeometry(box.maxX - box.minX + 2 * pad, 0.5, box.maxZ - box.minZ + 2 * pad), M.ceilCaster);
    ceil.position.set((box.minX + box.maxX) / 2, H + 0.25, (box.minZ + box.maxZ) / 2);
    ceil.castShadow = true;
    ceil.layers.set(CASTER_LAYER);
    this.roomGroup.add(ceil);

    const span = ctx.size;
    const sc = this.sun.shadow.camera;
    sc.left = sc.bottom = -span; sc.right = sc.top = span;
    sc.near = 1; sc.far = 200;
    sc.updateProjectionMatrix();
    this.fitOrtho();
    if (this.lastSun) this.setSun(...this.lastSun);
  }

  addWindow(e, s0, s1, t, assume) {
    const mid = t / 2;
    const glass = boxAlong(add(e.a, mul(e.n, mid - 0.03)), e.u, e.n, s0, s1, 0.06, assume.sill, assume.head, M.glass);
    this.roomGroup.add(glass);
    this.pieces.push({ mesh: glass, y0: assume.sill, y1: assume.head, n: e.n, hideWhenCut: true });
    const sill = boxAlong(add(e.a, mul(e.n, -0.12)), e.u, e.n, s0, s1, mid + 0.12, assume.sill - 0.08, assume.sill, M.frame);
    sill.receiveShadow = true;
    this.roomGroup.add(sill);
    this.pieces.push({ mesh: sill, y0: assume.sill - 0.08, y1: assume.sill, n: e.n, hideWhenCut: true });
    const nMull = Math.max(1, Math.round((s1 - s0) / 3));
    for (let k = 1; k < nMull; k++) {
      const s = s0 + ((s1 - s0) * k) / nMull;
      const mull = boxAlong(add(e.a, mul(e.n, mid - 0.06)), e.u, e.n, s - 0.04, s + 0.04, 0.12, assume.sill, assume.head, M.frame);
      this.roomGroup.add(mull);
      this.pieces.push({ mesh: mull, y0: assume.sill, y1: assume.head, n: e.n, hideWhenCut: true });
    }
  }

  addDoor(o) {
    // swing zone on the floor
    const pts = [o.hinge];
    const dir = o.swingIn ? o.inward : o.n;
    for (let a = 0; a <= 90; a += 5) {
      const t = (a * Math.PI) / 180;
      pts.push(add(o.hinge, add(mul(o.toward, o.width * Math.cos(t)), mul(dir, o.width * Math.sin(t)))));
    }
    if (o.swingIn) {
      const zone = new THREE.Mesh(floorGeometry(pts), M.swing);
      zone.position.y = 0.012;
      zone.renderOrder = 1;
      this.roomGroup.add(zone);
      const arc = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts.slice(1).map(([x, z]) => new THREE.Vector3(x, 0.02, z))), M.swingLine);
      this.roomGroup.add(arc);
    }
    // leaf drawn open, as on the plan
    const h = o.kind === 'closet' ? Math.min(DOOR_H, this.assume.ceiling - 0.5) : DOOR_H;
    const leaf = new THREE.Mesh(new THREE.BoxGeometry(0.14, h, o.width), M.door);
    const c = add(o.hinge, mul(dir, o.width / 2 + (o.swingIn ? 0 : INT_T)));
    leaf.position.set(c[0] + o.toward[0] * 0.07, h / 2, c[1] + o.toward[1] * 0.07);
    leaf.rotation.y = Math.atan2(-dir[1], dir[0]) + Math.PI / 2;
    leaf.castShadow = true;
    leaf.receiveShadow = true;
    this.roomGroup.add(leaf);
    this.pieces.push({ mesh: leaf, y0: 0, y1: h, n: o.n, hideWhenCut: true });
    if (o.kind === 'door') {
      const lab = label('Door', 'tag tag-room');
      const p = add(o.mid, mul(o.n, 1.2));
      lab.position.set(p[0], 0.05, p[1]);
      lab.userData.plan = true;
      this.roomGroup.add(lab);
    }
  }

  addCloset(c, H, center) {
    const poly = c.polygon_ft;
    const f = new THREE.Mesh(floorGeometry(poly), M.closetFloor);
    f.position.y = 0.005;
    f.receiveShadow = true;
    this.roomGroup.add(f);
    const cc = poly.reduce((s, p) => add(s, p), [0, 0]).map((v) => v / poly.length);
    const n = norm(sub(cc, center));
    for (let i = 0; i < poly.length; i++) {
      const a = poly[i], b = poly[(i + 1) % poly.length];
      const L = len(sub(b, a));
      if (L < 0.3) continue;
      const m = add(a, mul(sub(b, a), 0.5));
      if (this.onRoomBoundary(m)) continue;
      const u = norm(sub(b, a));
      const w = boxAlong(add(a, mul([u[1], -u[0]], 0.1)), u, [-u[1], u[0]], 0, L, 0.2, 0, H, WALL_MATS);
      w.receiveShadow = true;
      this.roomGroup.add(w);
      this.pieces.push({ mesh: w, y0: 0, y1: H, n });
    }
    const lab = label('Closet', 'tag tag-room');
    lab.position.set(cc[0], 0.05, cc[1]);
    lab.userData.plan = true;
    this.roomGroup.add(lab);
  }

  onRoomBoundary(p) {
    for (const e of this.ctx.edges) {
      const ap = sub(p, e.a);
      const t = Math.max(0, Math.min(e.L, ap[0] * e.u[0] + ap[1] * e.u[1]));
      if (len(sub(p, add(e.a, mul(e.u, t)))) < 0.35) return true;
    }
    return false;
  }

  // ---------------------------------------------------------------- furniture
  setItems(items, status, selectedId) {
    this.items = items;
    this.status = status;
    this.selectedId = selectedId;
    this.clear(this.furnGroup);
    for (const it of items) this.furnGroup.add(this.itemMesh(it, status.get(it.id), it.id === selectedId));
  }

  itemMesh(it, st, selected) {
    const c = CATALOG[it.type];
    const g = new THREE.Group();
    const mat = new THREE.MeshStandardMaterial({ color: c.color, roughness: 0.8 });
    if (st && !st.ok) mat.emissive = new THREE.Color('#b3261e'), mat.emissiveIntensity = 0.35;
    const box = (w, h, d, x, y, z, m = mat) => {
      const b = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), m);
      b.position.set(x, y, z);
      b.castShadow = b.receiveShadow = true;
      g.add(b);
      return b;
    };
    const { w, d, h } = it;
    if (it.type === 'bed') {
      const under = bedUnderside(it);
      const post = 0.17;
      for (const sx of [-1, 1]) for (const sz of [-1, 1]) box(post, under + 0.25, post, sx * (w / 2 - post / 2), (under + 0.25) / 2, sz * (d / 2 - post / 2));
      box(w, 0.25, d, 0, under + 0.125, 0);
      box(w - 0.17, 8 / 12, d - 0.17, 0, under + 0.25 + 4 / 12, 0, M.mattress);
      box(w - 0.7, 0.32, 1.2, 0, h + 0.1, -d / 2 + 0.85, M.pillow);
      box(w, Math.min(1.2, h * 0.6) + 0.6, 0.12, 0, (h + 0.6) / 2 + 0.05, -d / 2 + 0.06);
      if (under > 4) box(0.12, 1.1, d * 0.7, w / 2 - 0.06, h + 0.55, 0); // loft guard rail
    } else if (it.type === 'desk') {
      box(w, 0.1, d, 0, h - 0.05, 0);
      box(0.12, h - 0.1, d - 0.1, -w / 2 + 0.06, (h - 0.1) / 2, 0);
      box(Math.min(1.3, w * 0.35), h - 0.1, d - 0.1, w / 2 - Math.min(1.3, w * 0.35) / 2, (h - 0.1) / 2, 0);
      box(w - 0.2, h * 0.45, 0.06, 0, h - 0.1 - h * 0.225, -d / 2 + 0.05);
    } else if (it.type === 'chair') {
      box(w, 0.15, d * 0.9, 0, 1.5, 0.02, M.dark);
      box(w, h - 1.6, 0.12, 0, 1.6 + (h - 1.6) / 2, -d / 2 + 0.08, M.dark);
      box(0.12, 1.45, 0.12, 0, 0.73, 0, M.dark);
      box(w * 0.9, 0.08, 0.12, 0, 0.06, 0, M.dark);
      box(0.12, 0.08, d * 0.8, 0, 0.06, 0, M.dark);
    } else {
      box(w, h, d, 0, h / 2, 0);
    }
    const [fw, fd] = it.rot % 2 ? [d, w] : [w, d];
    g.rotation.y = (it.rot * Math.PI) / 2;
    const r = rectOf(it);
    g.position.set((r.minX + r.maxX) / 2, 0, (r.minZ + r.maxZ) / 2);

    // footprint outline: blue when selected, red when it breaks a rule
    const bad = st && !st.ok;
    if (selected || bad) {
      const pts = [[-fw / 2, -fd / 2], [fw / 2, -fd / 2], [fw / 2, fd / 2], [-fw / 2, fd / 2], [-fw / 2, -fd / 2]];
      const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts.map(([x, z]) => new THREE.Vector3(x, 0.03, z))),
        new THREE.LineBasicMaterial({ color: bad ? '#c62828' : '#1b64be' }));
      line.rotation.y = -g.rotation.y;
      g.add(line);
      const fill = new THREE.Mesh(new THREE.PlaneGeometry(fw, fd).rotateX(-Math.PI / 2),
        new THREE.MeshBasicMaterial({ color: bad ? '#c62828' : '#1b64be', transparent: true, opacity: 0.16, depthWrite: false }));
      fill.position.y = 0.02;
      fill.rotation.y = -g.rotation.y;
      g.add(fill);
    }
    const tag = label(it.name, `tag${selected ? ' tag-on' : ''}${bad ? ' tag-bad' : ''}`);
    tag.position.set(0, Math.min(h, 3) + 0.4, 0);
    tag.userData.item = true;
    g.add(tag);
    g.traverse((o) => { o.userData.itemId = it.id; });
    return g;
  }

  showGhost(rect, ok) {
    if (!rect) { this.ghost.visible = false; return; }
    this.ghost.visible = true;
    this.ghost.scale.set(rect.maxX - rect.minX, 1, rect.maxZ - rect.minZ);
    this.ghost.position.set((rect.minX + rect.maxX) / 2, 0.025, (rect.minZ + rect.maxZ) / 2);
    this.ghost.material.color.set(ok ? '#1b64be' : '#c62828');
  }

  setWalkway(w) {
    if (this.walkMesh) { this.overlay.remove(this.walkMesh); this.walkMesh.geometry.dispose(); this.walkMesh.material.map.dispose(); this.walkMesh = null; }
    if (!w) return;
    const { cols, rows, cell, reach } = w;
    const data = new Uint8Array(cols * rows * 4);
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        if (!reach[r * cols + c]) continue;
        const k = ((rows - 1 - r) * cols + c) * 4; // texture rows run from +z to -z
        data.set([31, 157, 85, 95], k);
      }
    }
    const tex = new THREE.DataTexture(data, cols, rows);
    tex.needsUpdate = true;
    const { box } = this.ctx;
    const m = new THREE.Mesh(new THREE.PlaneGeometry(cols * cell, rows * cell).rotateX(-Math.PI / 2),
      new THREE.MeshBasicMaterial({ map: tex, transparent: true, depthWrite: false }));
    m.position.set(box.minX + (cols * cell) / 2, 0.016, box.minZ + (rows * cell) / 2);
    m.renderOrder = 1;
    this.walkMesh = m;
    this.overlay.add(m);
  }

  // ---------------------------------------------------------------- sun
  // dir points from the room toward the sun; winLit says which windows the sun reaches.
  setSun(dir, lit, winLit = []) {
    this.lastSun = [dir, lit, winLit];
    const c = this.ctx.center;
    const el = (Math.asin(Math.max(-1, Math.min(1, dir.y))) * 180) / Math.PI;
    const gold = sunColor(el);
    this.sun.target.position.set(c[0], 0, c[1]);
    this.sun.position.set(c[0] + dir.x * 60, dir.y * 60, c[1] + dir.z * 60);
    this.sun.color.copy(gold);
    // Direct sun is many times brighter than indoor light; low sun passes through more air.
    this.sun.intensity = lit ? 3 + 7 * (1 - Math.exp(-Math.max(el, 0) / 10)) : 0;
    // With sun in the room the eye adapts: the rest of the room reads dimmer, and the
    // sunlit floor bounces warm light back up.
    this.hemi.intensity = lit ? 1.0 : 1.6;
    this.hemi.groundColor.set(lit ? '#e2b77a' : '#cfc6b8');
    this.fill.intensity = lit ? 0.3 : 0.55;
    this.bloom.enabled = lit;
    M.glass.emissive.copy(gold);
    M.glass.emissiveIntensity = lit ? 0.6 : 0;
    BEAM_MAT.uniforms.color.value.copy(gold);
    this.updateBeams(dir, lit ? winLit : []);
  }

  updateBeams(dir, winLit) {
    for (const b of [...this.beams.children]) { this.beams.remove(b); b.geometry.dispose(); }
    if (!this.ctx || dir.y <= 0.02) return;
    const { box } = this.ctx;
    const L = new THREE.Vector3(-dir.x, -dir.y, -dir.z); // direction the light travels
    const exitT = (o) => { // how far a ray from o runs before it leaves the room's box or hits the floor
      let t = o.y / dir.y;
      if (L.x > 1e-6) t = Math.min(t, (box.maxX - o.x) / L.x); else if (L.x < -1e-6) t = Math.min(t, (box.minX - o.x) / L.x);
      if (L.z > 1e-6) t = Math.min(t, (box.maxZ - o.z) / L.z); else if (L.z < -1e-6) t = Math.min(t, (box.minZ - o.z) / L.z);
      return Math.max(0, Math.min(t, 40));
    };
    this.ctx.windows.forEach((w, i) => {
      if (!winLit[i]) return;
      const { sill, head } = this.assume;
      const near = [[w.p, sill], [w.q, sill], [w.q, head], [w.p, head]].map(([[x, z], y]) => new THREE.Vector3(x, y, z));
      const far = near.map((v) => v.clone().addScaledVector(L, exitT(v)));
      const pos = [], fade = [], idx = [];
      [...near, ...far].forEach((v, k) => { pos.push(v.x, v.y, v.z); fade.push(k < 4 ? 1 : 0); });
      for (let k = 0; k < 4; k++) {
        const a = k, b = (k + 1) % 4;
        idx.push(a, b, b + 4, a, b + 4, a + 4);
      }
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
      g.setAttribute('fade', new THREE.Float32BufferAttribute(fade, 1));
      g.setIndex(idx);
      const beam = new THREE.Mesh(g, BEAM_MAT);
      beam.renderOrder = 3;
      this.beams.add(beam);
    });
  }

  // ---------------------------------------------------------------- views
  setView(view) {
    this.view = view;
    this.orbit.enabled = view === '3d';
    this.planCtl.enabled = view === 'plan';
    this.ghost.visible = false;
    this.persp.fov = view === 'eye' ? 68 : 42;
    this.applyOffset();
    this.frameView();
  }

  frameView() {
    if (!this.ctx) return;
    const { center, size, windows, entry } = this.ctx;
    const [cx, cz] = center;
    if (this.view === 'plan') {
      this.ortho.position.set(cx, 80, cz);
      this.planCtl.target.set(cx, 0, cz);
      this.ortho.zoom = 1;
      this.fitOrtho();
      this.ortho.lookAt(cx, 0, cz);
      this.planCtl.update();
    } else if (this.view === '3d') {
      // look from the side opposite the main window, so the window wall is the far wall
      const w = windows[0];
      const away = w ? mul(w.n, -1) : [0.6, 0.8];
      const side = [-away[1], away[0]];
      const span = Math.max(size, 9); // an outline a few feet across is still seen from outside its walls
      const p = add([cx, cz], add(mul(away, span * 1.25), mul(side, span * 0.5)));
      this.persp.position.set(p[0], span * 1.5, p[1]);
      this.orbit.target.set(cx, 1.5, cz);
      this.orbit.update();
    } else {
      const start = entry ? add(entry.mid, mul(entry.inward, 2.2)) : [cx, cz];
      const look = windows[0] ? windows[0].mid : [cx, cz];
      this.eye.pos.set(start[0], EYE_H, start[1]);
      this.eye.yaw = Math.atan2(-(look[0] - start[0]), -(look[1] - start[1]));
      this.eye.pitch = -0.08;
      this.applyEye();
    }
  }

  applyEye() {
    this.persp.position.copy(this.eye.pos);
    this.persp.rotation.set(this.eye.pitch, this.eye.yaw, 0, 'YXZ');
  }

  // ---------------------------------------------------------------- input
  pointer(ev) {
    const r = this.renderer.domElement.getBoundingClientRect();
    return new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  }

  hitItem(ev) {
    this.ray.setFromCamera(this.pointer(ev), this.camera);
    const hit = this.ray.intersectObjects(this.furnGroup.children, true).find((h) => h.object.isMesh);
    return hit ? hit.object.userData.itemId : null;
  }

  hitGround(ev, floorOnly = false) {
    this.ray.setFromCamera(this.pointer(ev), this.camera);
    if (floorOnly) {
      const h = this.ray.intersectObject(this.floor, false)[0];
      return h ? [h.point.x, h.point.z] : null;
    }
    const p = new THREE.Vector3();
    return this.ray.ray.intersectPlane(this.ground, p) ? [p.x, p.z] : null;
  }

  bindEvents() {
    const el = this.el;
    let down = null;
    el.addEventListener('pointerdown', (ev) => {
      if (ev.button !== 0) return;
      down = { x: ev.clientX, y: ev.clientY, moved: false, drag: null, look: null };
      if (this.view === 'eye') {
        down.look = { yaw: this.eye.yaw, pitch: this.eye.pitch };
        return;
      }
      const id = this.cb.onSelect && this.hitItem(ev); // furniture moves only when the page asks for it
      if (id) {
        this.orbit.enabled = this.planCtl.enabled = false; // runs before OrbitControls (capture)
        const it = this.items.find((i) => i.id === id);
        const g = this.hitGround(ev);
        down.drag = { id, off: g ? [g[0] - it.x0, g[1] - it.z0] : [0, 0] };
        this.cb.onSelect(id);
      }
    }, { capture: true });

    window.addEventListener('pointermove', (ev) => {
      if (down) {
        if (Math.hypot(ev.clientX - down.x, ev.clientY - down.y) > 4) down.moved = true;
        if (down.look) {
          this.eye.yaw = down.look.yaw - (ev.clientX - down.x) * 0.005;
          this.eye.pitch = Math.max(-1.2, Math.min(1.2, down.look.pitch - (ev.clientY - down.y) * 0.005));
          this.applyEye();
        } else if (down.drag && down.moved) {
          const g = this.hitGround(ev);
          if (g) this.cb.onDrag(down.drag.id, g[0] - down.drag.off[0], g[1] - down.drag.off[1]);
        }
        return;
      }
      if (ev.target !== this.renderer.domElement) return;
      if (this.view === 'eye' || !this.cb.onSelect) return;
      const over = this.hitItem(ev);
      this.renderer.domElement.style.cursor = over ? 'grab' : this.selectedId ? 'crosshair' : 'default';
      if (this.selectedId && !over) {
        const g = this.hitGround(ev, true);
        this.cb.onHover(g);
      } else this.cb.onHover(null);
    });

    window.addEventListener('pointerup', (ev) => {
      if (!down) return;
      const d = down;
      down = null;
      this.orbit.enabled = this.view === '3d';
      this.planCtl.enabled = this.view === 'plan';
      if (d.drag) { if (d.moved) this.cb.onDragEnd(d.drag.id); return; }
      if (d.moved || ev.target !== this.renderer.domElement) return;
      if (this.view === 'eye') {
        const g = this.hitGround(ev, true);
        if (g) { this.eye.pos.set(g[0], EYE_H, g[1]); this.applyEye(); }
        return;
      }
      const g = this.hitGround(ev, true);
      if (g) this.cb.onFloorClick?.(g);
      else this.cb.onEmptyClick?.();
    });
    this.renderer.domElement.addEventListener('pointerleave', () => this.cb.onHover?.(null));
  }

  // ---------------------------------------------------------------- frame
  frame() {
    if (this.view === '3d') this.orbit.update();
    if (this.view === 'plan') this.planCtl.update();
    if (this.ctx) {
      const cam = this.camera;
      const [cx, cz] = this.ctx.center;
      const vx = cam.position.x - cx, vz = cam.position.z - cz;
      const steep = this.view === 'plan' || Math.atan2(cam.position.y, Math.hypot(vx, vz)) > 1.25;
      for (const p of this.pieces) {
        const cut = this.view === '3d' && !steep && p.n[0] * vx + p.n[1] * vz > 0;
        if (p.hideWhenCut) { p.mesh.visible = !cut; continue; }
        const top = cut ? Math.min(p.y1, CUT_H) : p.y1;
        const h = top - p.y0;
        p.mesh.visible = h > 0.01;
        if (h > 0.01) { p.mesh.scale.y = h; p.mesh.position.y = p.y0 + h / 2; }
      }
      this.roomGroup.traverse((o) => {
        if (o.isCSS2DObject) {
          o.visible = this.view !== 'eye' && (o.userData.dim ? this.showDims : this.view === 'plan' || !o.userData.plan);
        }
      });
      this.furnGroup.traverse((o) => { if (o.isCSS2DObject) o.visible = this.view !== 'eye'; });
      if (this.walkMesh) this.walkMesh.visible = this.view !== 'eye';
      // compass: where true north points on screen
      const n = this.ctx.room.north_dir;
      const a = new THREE.Vector3(cx, 0, cz).project(cam);
      const b = new THREE.Vector3(cx + n[0] * 3, 0, cz + n[1] * 3).project(cam);
      this.cb.onCompass?.(Math.atan2(b.x - a.x, b.y - a.y) * (180 / Math.PI));
    }
    this.beams.visible = this.view !== 'plan';
    if (this.bloom.enabled) {
      this.renderPass.camera = this.camera;
      this.composer.render();
    } else {
      this.renderer.render(this.scene, this.camera);
    }
    this.labels.render(this.scene, this.camera);
  }

  clear(group) {
    for (const o of [...group.children]) {
      group.remove(o);
      o.traverse((c) => {
        if (c.isCSS2DObject) c.element.remove();
        if (c.geometry) c.geometry.dispose();
        if (c.material && !Object.values(M).includes(c.material) && !Array.isArray(c.material)) c.material.dispose?.();
      });
    }
  }
}
