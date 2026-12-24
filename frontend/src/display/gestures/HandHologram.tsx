/**
 * Your hand on screen as a hologram: a volumetric hand (fingers and palm with thickness, following
 * the camera's 3D points, so it turns and bends with yours) in a glass-like material with glowing
 * blue, white and violet edges, brighter creases at the joints, light particles drifting from the
 * fingertips and a burst at the index tip when you pinch. The index tip is the pointer.
 *
 * Loaded only on displays with hand gestures on (three.js is large).
 */
import { useEffect, useRef } from "react";
import * as THREE from "three";
import { ConvexGeometry } from "three/examples/jsm/geometries/ConvexGeometry.js";
import { mergeVertices } from "three/examples/jsm/utils/BufferGeometryUtils.js";

export interface HoloHand {
  /** 21 points in screen pixels (x right, y down); z in pixels, towards the viewer negative. */
  pts: { x: number; y: number; z: number }[];
  /** 0 open … 1 thumb and index touching. */
  pinch: number;
}

export interface HoloSource {
  subscribe(fn: (hands: HoloHand[]) => void): () => void;
}

const FINGERS = [
  [1, 2, 3, 4],
  [5, 6, 7, 8],
  [9, 10, 11, 12],
  [13, 14, 15, 16],
  [17, 18, 19, 20],
];
// Radius at the base and at the tip of each finger, in hand sizes (wrist to middle knuckle).
const RADII: [number, number][] = [
  [0.17, 0.115],
  [0.125, 0.095],
  [0.13, 0.097],
  [0.122, 0.09],
  [0.108, 0.08],
];
const PALM = [0, 1, 2, 5, 9, 13, 17];
const TIPS = [4, 8, 12, 16, 20];
const MAX_PARTICLES = 220;

// Pass 1: the hand as one solid volume (depth tested, so no inner edges): r = inside, g = how much
// the surface turns away (for the glass shading), b = which part (finger, joint, palm) for creases.
const solidVertex = /* glsl */ `
  varying vec3 vNormal;
  void main() {
    vNormal = normalize(normalMatrix * normal);
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;
const solidFragment = /* glsl */ `
  uniform float uPart;
  varying vec3 vNormal;
  void main() {
    float f = 1.0 - abs(normalize(vNormal).z);
    gl_FragColor = vec4(1.0, f, uPart, 1.0);
  }
`;
// Pass 2: the hologram from it: glowing outline, glass inside, a halo around, creases at the joints.
const holoVertex = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = vec4(position.xy, 0.0, 1.0);
  }
`;
const holoFragment = /* glsl */ `
  uniform sampler2D tMask;
  uniform vec2 uTexel;
  uniform float uTime;
  uniform float uAlpha;
  varying vec2 vUv;
  float maskAt(vec2 o) { return texture2D(tMask, vUv + o * uTexel).r; }
  void main() {
    vec4 c = texture2D(tMask, vUv);
    float m = c.r;
    float near = 0.0;
    float far = 0.0;
    float crease = 0.0;
    for (int i = 0; i < 12; i++) {
      float a = float(i) * 0.5236;
      vec2 d = vec2(cos(a), sin(a));
      near += maskAt(d * 2.5);
      far += maskAt(d * 9.0);
      vec4 n = texture2D(tMask, vUv + d * 2.0 * uTexel);
      crease += step(0.2, abs(n.b - c.b)) * n.r;
    }
    near /= 12.0;
    far /= 12.0;
    crease = clamp(crease / 4.0, 0.0, 1.0) * m;
    float outline = m * (1.0 - near) * 2.2;          // the bright edge, just inside
    float halo = (1.0 - m) * far * 0.55;              // the glow just outside
    float glass = m * (0.08 + pow(c.g, 2.2) * 0.55);  // the surface turning away shines
    vec3 cyan = vec3(0.45, 0.93, 1.0);
    vec3 violet = vec3(0.72, 0.58, 1.0);
    vec3 col = mix(cyan, violet, clamp(vUv.x * 0.8 + 0.25 * sin(uTime * 0.6 + vUv.y * 5.0), 0.0, 1.0));
    float scan = 0.9 + 0.1 * sin(gl_FragCoord.y * 0.8 - uTime * 6.0);
    vec3 rgb = col * (glass * scan + halo) + mix(col, vec3(1.0), 0.7) * outline + vec3(0.85, 0.95, 1.0) * crease * 0.35;
    float a = clamp((glass * scan + halo + outline + crease * 0.3) * uAlpha, 0.0, 1.0);
    gl_FragColor = vec4(rgb * uAlpha, a);
  }
`;

function glowTexture(): THREE.Texture {
  const c = document.createElement("canvas");
  c.width = c.height = 64;
  const g = c.getContext("2d")!;
  const r = g.createRadialGradient(32, 32, 0, 32, 32, 32);
  r.addColorStop(0, "rgba(255,255,255,1)");
  r.addColorStop(0.25, "rgba(200,240,255,0.8)");
  r.addColorStop(1, "rgba(160,140,255,0)");
  g.fillStyle = r;
  g.fillRect(0, 0, 64, 64);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

/** One drawn hand: a tapered tube per finger bone, a sphere per joint, a solid palm. */
class HandMesh {
  group = new THREE.Group();
  private bones: { mesh: THREE.Mesh; a: number; b: number; r0: number; r1: number }[] = [];
  private joints: { mesh: THREE.Mesh; i: number; r: number }[] = [];
  private palm: THREE.Mesh;
  private tip: THREE.Sprite;

  constructor(mats: { bone: THREE.Material; joint: THREE.Material; palm: THREE.Material }, glow: THREE.Texture, fx: THREE.Object3D) {
    const material = mats.bone;
    FINGERS.forEach((chain, f) => {
      const [base, top] = RADII[f];
      const steps = chain.length - 1;
      // From the knuckle row (or the wrist side for the thumb) along the finger.
      const from = f === 0 ? [1, 2, 3] : [chain[0], chain[1], chain[2]];
      from.forEach((a, k) => {
        const r0 = base + ((top - base) * k) / steps;
        const r1 = base + ((top - base) * (k + 1)) / steps;
        const geo = new THREE.CylinderGeometry(r1 / r0, 1, 1, 18, 1, true);
        geo.translate(0, 0.5, 0);
        const mesh = new THREE.Mesh(geo, material);
        this.group.add(mesh);
        this.bones.push({ mesh, a, b: chain[k + 1] ?? a, r0, r1 });
      });
      chain.forEach((i, k) => {
        const mesh = new THREE.Mesh(new THREE.SphereGeometry(1, 20, 16), mats.joint);
        this.group.add(mesh);
        this.joints.push({ mesh, i, r: base + ((top - base) * Math.max(0, k - 0.15)) / steps });
      });
    });
    // the thumb's first bone, from the wrist side of the palm
    const thumbRoot = new THREE.CylinderGeometry(1, 1.15, 1, 18, 1, true);
    thumbRoot.translate(0, 0.5, 0);
    const root = new THREE.Mesh(thumbRoot, material);
    this.group.add(root);
    this.bones.push({ mesh: root, a: 0, b: 1, r0: 0.2, r1: 0.18 });

    this.palm = new THREE.Mesh(new THREE.BufferGeometry(), mats.palm);
    this.group.add(this.palm);

    this.tip = new THREE.Sprite(new THREE.SpriteMaterial({ map: glow, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true }));
    fx.add(this.tip);
  }

  update(hand: HoloHand) {
    const p = hand.pts.map((q) => new THREE.Vector3(q.x, -q.y, -q.z));
    const size = Math.max(20, p[0].distanceTo(p[9]));
    const up = new THREE.Vector3(0, 1, 0);
    for (const b of this.bones) {
      const a = p[b.a];
      const dir = new THREE.Vector3().subVectors(p[b.b], a);
      const len = Math.max(1, dir.length());
      b.mesh.position.copy(a);
      b.mesh.quaternion.setFromUnitVectors(up, dir.normalize());
      b.mesh.scale.set(b.r0 * size, len, b.r0 * size);
    }
    for (const j of this.joints) {
      j.mesh.position.copy(p[j.i]);
      j.mesh.scale.setScalar(j.r * size * 1.06);
    }
    // The palm: its outline, given thickness along its own normal.
    const n = new THREE.Vector3().crossVectors(new THREE.Vector3().subVectors(p[5], p[0]), new THREE.Vector3().subVectors(p[17], p[0])).normalize();
    const pts: THREE.Vector3[] = [];
    for (const i of PALM) {
      const thick = (i === 0 ? 0.16 : 0.12) * size;
      pts.push(p[i].clone().addScaledVector(n, thick), p[i].clone().addScaledVector(n, -thick));
    }
    const old = this.palm.geometry;
    try {
      const g = mergeVertices(new ConvexGeometry(pts).deleteAttribute("normal").deleteAttribute("uv"), 1);
      g.computeVertexNormals();
      this.palm.geometry = g;
      old.dispose();
    } catch {
      /* a degenerate palm (hand edge-on): keep the last one */
    }
    // the pointer: the index fingertip, brighter while pinching
    this.tip.position.copy(p[8]);
    const s = size * (0.55 + hand.pinch * 0.7);
    this.tip.scale.set(s, s, 1);
    (this.tip.material as THREE.SpriteMaterial).opacity = 0.55 + hand.pinch * 0.45;
    return p;
  }

  show(on: boolean) {
    this.group.visible = on;
    this.tip.visible = on;
  }

  dispose() {
    this.group.traverse((o) => (o as THREE.Mesh).geometry?.dispose?.());
  }
}

export default function HandHologram({ source, dim }: { source: HoloSource; dim: boolean }) {
  const host = useRef<HTMLDivElement>(null);
  const dimRef = useRef(dim);
  dimRef.current = dim;

  useEffect(() => {
    const el = host.current;
    if (!el) return;
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true, powerPreference: "low-power" });
    } catch {
      return; // no WebGL: the pointer still works
    }
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    renderer.setClearColor(0x000000, 0);
    el.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    const camera = new THREE.OrthographicCamera(0, 1, 0, -1, -5000, 5000);
    camera.position.z = 1000;
    const resize = () => {
      renderer.setSize(innerWidth, innerHeight);
      camera.right = innerWidth;
      camera.bottom = -innerHeight;
      camera.updateProjectionMatrix();
    };
    resize();
    addEventListener("resize", resize);

    const solid = (part: number) => new THREE.ShaderMaterial({ uniforms: { uPart: { value: part } }, vertexShader: solidVertex, fragmentShader: solidFragment });
    const mats = { bone: solid(0), joint: solid(1), palm: solid(0.5) };
    const glow = glowTexture();
    const fx = new THREE.Scene(); // particles and the fingertip glow, drawn over the hologram
    const hands = [new HandMesh(mats, glow, fx), new HandMesh(mats, glow, fx)];
    hands.forEach((h) => {
      h.show(false);
      scene.add(h.group);
    });
    const target = new THREE.WebGLRenderTarget(1, 1, { depthBuffer: true });
    const material = new THREE.ShaderMaterial({
      uniforms: { tMask: { value: target.texture }, uTexel: { value: new THREE.Vector2() }, uTime: { value: 0 }, uAlpha: { value: 1 } },
      vertexShader: holoVertex,
      fragmentShader: holoFragment,
      transparent: true,
      depthTest: false,
      depthWrite: false,
      blending: THREE.CustomBlending,
      blendSrc: THREE.OneFactor,
      blendDst: THREE.OneMinusSrcAlphaFactor,
    });
    const composite = new THREE.Scene();
    composite.add(new THREE.Mesh(new THREE.PlaneGeometry(2, 2), material));
    const sizeTarget = () => {
      const w = Math.round(innerWidth * renderer.getPixelRatio());
      const h = Math.round(innerHeight * renderer.getPixelRatio());
      target.setSize(w, h);
      material.uniforms.uTexel.value.set(1 / w, 1 / h);
    };
    sizeTarget();
    addEventListener("resize", sizeTarget);

    // Light particles drifting off the fingertips.
    const pos = new Float32Array(MAX_PARTICLES * 3);
    const vel = new Float32Array(MAX_PARTICLES * 3);
    const life = new Float32Array(MAX_PARTICLES);
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    const dots = new THREE.Points(
      geo,
      new THREE.PointsMaterial({ size: 7, map: glow, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, color: 0xbfe9ff, sizeAttenuation: false }),
    );
    fx.add(dots);
    let next = 0;
    const emit = (at: THREE.Vector3, n: number, speed: number) => {
      for (let k = 0; k < n; k++) {
        const i = next++ % MAX_PARTICLES;
        pos.set([at.x, at.y, at.z], i * 3);
        const a = Math.random() * Math.PI * 2;
        const v = speed * (0.3 + Math.random());
        vel.set([Math.cos(a) * v, Math.sin(a) * v + speed * 0.4, 0], i * 3);
        life[i] = 0.6 + Math.random() * 0.9;
      }
    };

    let latest: HoloHand[] = [];
    let changed = false;
    const off = source.subscribe((h) => {
      latest = h;
      changed = true;
    });

    const wasPinched = [false, false];
    let last = performance.now();
    let raf = 0;
    let alive = 0;
    const frame = (now: number) => {
      raf = requestAnimationFrame(frame);
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      material.uniforms.uTime.value = now / 1000;
      material.uniforms.uAlpha.value += ((dimRef.current ? 0.45 : 1) - material.uniforms.uAlpha.value) * 0.1;
      if (changed) {
        changed = false;
        hands.forEach((mesh, i) => {
          const h = latest[i];
          mesh.show(!!h);
          if (!h) return;
          const p = mesh.update(h);
          for (const t of TIPS) if (Math.random() < 0.35) emit(p[t], 1, 18);
          const pinched = h.pinch > 0.8;
          if (pinched && !wasPinched[i]) emit(p[8], 26, 110);
          wasPinched[i] = pinched;
        });
      }
      alive = 0;
      for (let i = 0; i < MAX_PARTICLES; i++) {
        if (life[i] <= 0) {
          pos[i * 3 + 2] = 99999; // out of sight
          continue;
        }
        alive++;
        life[i] -= dt;
        pos[i * 3] += vel[i * 3] * dt;
        pos[i * 3 + 1] += vel[i * 3 + 1] * dt;
        vel[i * 3] *= 0.97;
        vel[i * 3 + 1] *= 0.97;
      }
      geo.attributes.position.needsUpdate = true;
      // the solid hand into the mask, the hologram from it, then the light on top
      renderer.setRenderTarget(target);
      renderer.setClearColor(0x000000, 0);
      renderer.clear();
      renderer.render(scene, camera);
      renderer.setRenderTarget(null);
      renderer.clear();
      renderer.render(composite, camera);
      renderer.autoClear = false;
      renderer.render(fx, camera);
      renderer.autoClear = true;
      // Nothing to draw: rest until the next hand.
      if (!latest.length && !alive) {
        cancelAnimationFrame(raf);
        raf = 0;
      }
    };
    const wake = source.subscribe(() => {
      if (!raf) {
        last = performance.now();
        raf = requestAnimationFrame(frame);
      }
    });
    raf = requestAnimationFrame(frame);

    return () => {
      cancelAnimationFrame(raf);
      off();
      wake();
      removeEventListener("resize", resize);
      removeEventListener("resize", sizeTarget);
      target.dispose();
      Object.values(mats).forEach((m) => m.dispose());
      hands.forEach((h) => h.dispose());
      geo.dispose();
      material.dispose();
      glow.dispose();
      renderer.dispose();
      renderer.domElement.remove();
    };
  }, [source]);

  return <div ref={host} className="pointer-events-none fixed inset-0 z-[78]" aria-hidden />;
}
