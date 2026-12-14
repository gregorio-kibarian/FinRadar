/* FinRadar globe: the Earth in WebGL (three.js), drawn in about ten draw calls whatever the data.
   - countries: Natural Earth 1:50m shapes (data/world.json), filled, with coastlines and borders,
     tinted by the open roles in each country;
   - one stick per city, as tall as its open roles, with a glowing tip;
   - pulses on cities with new roles, arcs from companies to the cities where they hire;
   - a radar sweep, an atmosphere and a graticule.
   Drag to turn the globe, wheel or pinch to zoom, click a stick to lock on its city. */
import * as THREE from "https://cdn.jsdelivr.net/npm/three@0.170.0/build/three.module.min.js";

THREE.ColorManagement.enabled = false;        // colours are used as written, like the CSS around the globe

const R = 100;                                // globe radius, in scene units
const DEG = Math.PI / 180;
const TAU = Math.PI * 2;
const FOV = 40;
const ALT_MIN = 0.45, ALT_MAX = 4.4;          // camera altitude above the surface, in globe radii
const LAT_MIN = -72, LAT_MAX = 80;
const GRID = R + 0.04, LAND = R + 0.1, LINE = R + 0.2, RING = R + 0.3;
const CAP = { sticks: 600, rings: 48 };
const FILL_EDGE = 3;                          // longest edge of a land triangle, degrees (keeps it on the sphere)
const LINE_EDGE = 1.5;                        // longest coastline or border segment, degrees
const SWEEP_SPEED = TAU / 9;                  // one turn of the radar sweep every 9 s

const UP = new THREE.Vector3(0, 1, 0), ZAX = new THREE.Vector3(0, 0, 1), WHITE = new THREE.Color(1, 1, 1);

/* lat/lng to a unit vector: lng 0 faces +z, east is +x, north is +y */
export function unit(lat, lng, out = new THREE.Vector3()) {
  const p = lat * DEG, l = lng * DEG, c = Math.cos(p);
  return out.set(c * Math.sin(l), Math.sin(p), c * Math.cos(l));
}

/* the radar sweep: a meridian of light turning east, with a fading trail behind it */
const SWEEP = `
uniform float uSweep;
uniform float uSweepOn;
float sweep(vec3 n) {
  float d = mod(uSweep - atan(n.x, n.z), 6.2831853);
  return uSweepOn * (exp(-d * 2.4) * 0.7 + smoothstep(0.035, 0.0, d));
}`;

const hash = (a, b) => { const s = Math.sin(a * 12.9898 + b * 78.233) * 43758.5453; return s - Math.floor(s); };
const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
const clampLat = (v) => Math.max(LAT_MIN, Math.min(LAT_MAX, v));
const clampAlt = (v) => Math.max(ALT_MIN, Math.min(ALT_MAX, v));
const wrapLng = (v) => ((((v + 180) % 360) + 360) % 360) - 180;
const nextTask = () => new Promise((r) => setTimeout(r, 0));

export function createGlobe(el, opts = {}) {
  const reduce = !!opts.reduceMotion;
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "high-performance" });
  renderer.outputColorSpace = THREE.LinearSRGBColorSpace;
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setClearColor(0x000000, 0);
  const canvas = renderer.domElement;
  canvas.style.touchAction = "none";
  canvas.style.cursor = "grab";
  el.appendChild(canvas);
  const tip = document.createElement("div");
  tip.className = "globe-tip";
  tip.hidden = true;
  el.appendChild(tip);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(FOV, 1, 1, 6000);
  const col = (c) => new THREE.Color(c);
  let accent = opts.accent || "#4df2ff";
  const OCEAN = col("#041326");
  const U = {
    uTime: { value: 0 }, uSweep: { value: 0.6 }, uSweepOn: { value: reduce ? 0 : 1 }, uMotion: { value: reduce ? 0 : 1 },
    uAccent: { value: col(accent) }, uHolo: { value: col("#7de8ff") }, uOcean: { value: OCEAN },
    uFade: { value: 0 }, uMix: { value: 1 }, uScale: { value: 1 }, uLv: { value: null },
    uHS: { value: 1 }, uRS: { value: 1 },       // stick height and width scale: sticks get shorter and thinner as the camera comes down
  };

  /* per-country values, read by the land and line shaders: r = level shown before the last change,
     g = level after it (uMix blends them), b = 1 for the highlighted country */
  const lv = new Uint8Array(256 * 4);
  const levelTex = new THREE.DataTexture(lv, 256, 1, THREE.RGBAFormat, THREE.UnsignedByteType);
  levelTex.minFilter = levelTex.magFilter = THREE.NearestFilter;
  levelTex.needsUpdate = true;
  U.uLv.value = levelTex;

  const add = (obj, order = 0) => { obj.renderOrder = order; scene.add(obj); return obj; };
  const lineMat = (o) => new THREE.ShaderMaterial({ transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, ...o });

  /* ocean: dark glass with a lit rim */
  add(new THREE.Mesh(new THREE.SphereGeometry(R, 128, 96), new THREE.ShaderMaterial({
    uniforms: { uOcean: U.uOcean, uRim: { value: col("#1d7fb3") }, uAccent: U.uAccent, uSweep: U.uSweep, uSweepOn: U.uSweepOn },
    vertexShader: `varying vec3 vN; varying vec3 vW;
      void main() { vN = normal; vW = (modelMatrix * vec4(position, 1.0)).xyz; gl_Position = projectionMatrix * viewMatrix * vec4(vW, 1.0); }`,
    fragmentShader: `uniform vec3 uOcean; uniform vec3 uRim; uniform vec3 uAccent; varying vec3 vN; varying vec3 vW; ${SWEEP}
      void main() {
        vec3 n = normalize(vN);
        float f = 1.0 - max(dot(n, normalize(cameraPosition - vW)), 0.0);
        vec3 c = uOcean * (0.55 + 0.6 * (1.0 - f)) + uRim * pow(f, 2.4) * 0.55 + uAccent * sweep(n) * 0.06;
        gl_FragColor = vec4(c, 1.0);
      }`,
  })));

  /* atmosphere: a halo just outside the globe's edge */
  add(new THREE.Mesh(new THREE.SphereGeometry(R * 1.1, 96, 64), new THREE.ShaderMaterial({
    uniforms: { uAccent: U.uAccent, uHolo: U.uHolo },
    vertexShader: `varying vec3 vN; varying vec3 vP;
      void main() { vN = normalize(normalMatrix * normal); vec4 mv = modelViewMatrix * vec4(position, 1.0); vP = mv.xyz; gl_Position = projectionMatrix * mv; }`,
    fragmentShader: `uniform vec3 uAccent; uniform vec3 uHolo; varying vec3 vN; varying vec3 vP;
      void main() {
        float d = -dot(normalize(vN), normalize(-vP));
        float i = pow(clamp(d / 0.42, 0.0, 1.0), 3.2);
        gl_FragColor = vec4(mix(uHolo, uAccent, 0.65) * i * 0.34, 1.0);
      }`,
    side: THREE.BackSide, blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  })), 6);

  /* graticule every 10 degrees, under the land */
  {
    const p = [], v = new THREE.Vector3();
    const push = (lat, lng) => { unit(lat, lng, v).multiplyScalar(GRID); p.push(v.x, v.y, v.z); };
    for (let lat = -80; lat <= 80; lat += 10) for (let lng = -180; lng < 180; lng += 2) { push(lat, lng); push(lat, lng + 2); }
    for (let lng = -180; lng < 180; lng += 10) for (let lat = -86; lat < 86; lat += 2) { push(lat, lng); push(lat + 2, lng); }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(p, 3));
    add(new THREE.LineSegments(g, lineMat({
      uniforms: { uHolo: U.uHolo, uSweep: U.uSweep, uSweepOn: U.uSweepOn },
      vertexShader: `varying vec3 vN; void main() { vN = position; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
      fragmentShader: `uniform vec3 uHolo; varying vec3 vN; ${SWEEP}
        void main() { gl_FragColor = vec4(uHolo, 0.07 + sweep(normalize(vN)) * 0.1); }`,
    })), 1);
  }

  /* countries: filled land and its outlines, built by setWorld() */
  const landMat = new THREE.ShaderMaterial({
    uniforms: { uLv: U.uLv, uMix: U.uMix, uFade: U.uFade, uLand: { value: col("#0d2a40") }, uOcean: U.uOcean,
      uAccent: U.uAccent, uHolo: U.uHolo, uSweep: U.uSweep, uSweepOn: U.uSweepOn },
    vertexShader: `attribute float aC; uniform sampler2D uLv; uniform float uMix;
      varying float vLv; varying float vHi; varying vec3 vN; varying vec3 vW;
      void main() {
        vec4 t = texelFetch(uLv, ivec2(int(aC + 0.5), 0), 0);
        vLv = mix(t.r, t.g, uMix); vHi = t.b;
        vN = position; vW = position;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: `uniform vec3 uLand; uniform vec3 uOcean; uniform vec3 uAccent; uniform vec3 uHolo; uniform float uFade;
      varying float vLv; varying float vHi; varying vec3 vN; varying vec3 vW; ${SWEEP}
      void main() {
        vec3 n = normalize(vN);
        float f = 1.0 - max(dot(n, normalize(cameraPosition - vW)), 0.0);
        vec3 c = uLand * (0.6 + 0.55 * (1.0 - f));
        c += uAccent * (vLv * 0.11 + vHi * 0.07) + uHolo * (pow(f, 3.0) * 0.14 + sweep(n) * 0.06);
        gl_FragColor = vec4(mix(uOcean * 0.9, c, uFade), 1.0);
      }`,
    side: THREE.DoubleSide,
  });
  const edgeMat = lineMat({
    uniforms: { uLv: U.uLv, uMix: U.uMix, uFade: U.uFade, uAccent: U.uAccent, uHolo: U.uHolo, uSweep: U.uSweep, uSweepOn: U.uSweepOn },
    vertexShader: `attribute vec2 aAB; uniform sampler2D uLv; uniform float uMix;
      varying float vCoast; varying float vHi; varying float vLv; varying vec3 vN;
      void main() {
        vec4 a = texelFetch(uLv, ivec2(int(aAB.x + 0.5), 0), 0);
        vec4 b = aAB.y < 0.0 ? vec4(0.0) : texelFetch(uLv, ivec2(int(aAB.y + 0.5), 0), 0);
        vCoast = aAB.y < 0.0 ? 1.0 : 0.0;
        vHi = max(a.b, b.b);
        vLv = max(mix(a.r, a.g, uMix), mix(b.r, b.g, uMix));
        vN = position;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: `uniform vec3 uAccent; uniform vec3 uHolo; uniform float uFade;
      varying float vCoast; varying float vHi; varying float vLv; varying vec3 vN; ${SWEEP}
      void main() {
        vec3 c = mix(uHolo, uAccent, vLv * 0.55);
        float a = mix(0.24, 0.62, vCoast) + vLv * 0.12 + sweep(normalize(vN)) * 0.22;
        c = mix(c, vec3(1.0), vHi * 0.6);
        a = max(a, vHi * 0.95);
        gl_FragColor = vec4(c, a * uFade);
      }`,
  });
  let land = null, edges = null, index = new Map(), pendingLevels = null;

  /* sticks: one instanced cylinder per city, lit at the top */
  const stickGeo = new THREE.CylinderGeometry(1, 1, 1, 12, 1, true).translate(0, 0.5, 0);
  const stickHi = new THREE.InstancedBufferAttribute(new Float32Array(CAP.sticks), 1).setUsage(THREE.DynamicDrawUsage);
  stickGeo.setAttribute("aHi", stickHi);
  const sticks = add(new THREE.InstancedMesh(stickGeo, new THREE.ShaderMaterial({
    uniforms: { uHS: U.uHS, uRS: U.uRS },
    vertexShader: `attribute float aHi; uniform float uHS; uniform float uRS;
      varying float vY; varying vec3 vC; varying float vHi; varying vec3 vN; varying vec3 vW;
      void main() {
        mat4 m = modelMatrix * instanceMatrix;
        vec4 w = m * vec4(position * vec3(uRS, uHS, uRS), 1.0);
        vY = position.y; vC = instanceColor; vHi = aHi; vW = w.xyz;
        vN = mat3(m) * normal;
        gl_Position = projectionMatrix * viewMatrix * w;
      }`,
    fragmentShader: `varying float vY; varying vec3 vC; varying float vHi; varying vec3 vN; varying vec3 vW;
      void main() {
        float rim = 1.0 - abs(dot(normalize(vN), normalize(cameraPosition - vW)));
        vec3 c = mix(vC * 0.42, mix(vC, vec3(1.0), 0.22), pow(vY, 0.8)) + vC * rim * 0.35;
        gl_FragColor = vec4(mix(c, vec3(1.0), vHi * 0.75), 1.0);
      }`,
  }), CAP.sticks), 2);
  sticks.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
  sticks.setColorAt(0, WHITE);
  sticks.instanceColor.setUsage(THREE.DynamicDrawUsage);
  sticks.count = 0;
  sticks.frustumCulled = false;

  /* glowing tips on the sticks and a light at the foot of each */
  const dotPos = new THREE.BufferAttribute(new Float32Array(CAP.sticks * 6), 3).setUsage(THREE.DynamicDrawUsage);
  const dotCol = new THREE.BufferAttribute(new Float32Array(CAP.sticks * 6), 3).setUsage(THREE.DynamicDrawUsage);
  const dotSize = new THREE.BufferAttribute(new Float32Array(CAP.sticks * 2), 1).setUsage(THREE.DynamicDrawUsage);
  const dotLift = new THREE.BufferAttribute(new Float32Array(CAP.sticks * 2), 1).setUsage(THREE.DynamicDrawUsage);
  const dotGeo = new THREE.BufferGeometry();
  dotGeo.setAttribute("position", dotPos);
  dotGeo.setAttribute("aCol", dotCol);
  dotGeo.setAttribute("aSize", dotSize);
  dotGeo.setAttribute("aLift", dotLift);
  dotGeo.setDrawRange(0, 0);
  const dots = add(new THREE.Points(dotGeo, lineMat({
    uniforms: { uScale: U.uScale, uHS: U.uHS, uRS: U.uRS },
    vertexShader: `attribute vec3 aCol; attribute float aSize; attribute float aLift; uniform float uScale; uniform float uHS; uniform float uRS; varying vec3 vC;
      void main() {
        vC = aCol;
        vec4 mv = modelViewMatrix * vec4(position + normalize(position) * aLift * uHS, 1.0);
        gl_PointSize = aSize * uRS * uScale / -mv.z;
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `varying vec3 vC;
      void main() { float d = length(gl_PointCoord - 0.5) * 2.0; if (d > 1.0) discard; gl_FragColor = vec4(vC, pow(1.0 - d, 2.0)); }`,
  })), 5);
  dots.frustumCulled = false;

  /* pulses: expanding rings on the surface */
  const ringGeo = new THREE.PlaneGeometry(2, 2);
  const ringInfo = new THREE.InstancedBufferAttribute(new Float32Array(CAP.rings * 2), 2).setUsage(THREE.DynamicDrawUsage);
  ringGeo.setAttribute("aRing", ringInfo);
  const rings = add(new THREE.InstancedMesh(ringGeo, lineMat({
    uniforms: { uTime: U.uTime, uMotion: U.uMotion, uRS: U.uRS },
    vertexShader: `attribute vec2 aRing; uniform float uRS; varying vec2 vUv; varying vec2 vR; varying vec3 vC;
      void main() {
        vUv = uv * 2.0 - 1.0; vR = aRing; vC = instanceColor;
        gl_Position = projectionMatrix * viewMatrix * modelMatrix * instanceMatrix * vec4(position.xy * max(0.4, uRS), position.z, 1.0);
      }`,
    fragmentShader: `uniform float uTime; uniform float uMotion; varying vec2 vUv; varying vec2 vR; varying vec3 vC;
      float wave(float r, float t) { return smoothstep(0.075, 0.0, abs(r - t)) * (1.0 - t); }
      void main() {
        float r = length(vUv);
        if (r > 1.0) discard;
        float t = fract(uTime / vR.y + vR.x);
        float a = uMotion > 0.5 ? wave(r, t) + wave(r, fract(t + 0.5)) : smoothstep(0.06, 0.0, abs(r - 0.6)) * 0.6;
        gl_FragColor = vec4(vC, a * 0.8);
      }`,
    side: THREE.DoubleSide,
  }), CAP.rings), 3);
  rings.setColorAt(0, WHITE);
  rings.count = 0;
  rings.frustumCulled = false;

  /* arcs: streams from a company to the cities where it hires, a bright head running along each */
  const arcs = add(new THREE.LineSegments(new THREE.BufferGeometry(), lineMat({
    uniforms: { uTime: U.uTime, uMotion: U.uMotion },
    vertexShader: `attribute float aT; attribute float aSeed; attribute vec3 aCol; attribute float aW;
      varying float vT; varying float vSeed; varying vec3 vC; varying float vW;
      void main() { vT = aT; vSeed = aSeed; vC = aCol; vW = aW; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: `uniform float uTime; uniform float uMotion; varying float vT; varying float vSeed; varying vec3 vC; varying float vW;
      void main() {
        float d = fract(uTime / 2.6 + vSeed) * 1.4 - vT;
        float head = d >= 0.0 ? exp(-d * 6.0) : 0.0;
        gl_FragColor = vec4(vC, (uMotion > 0.5 ? 0.1 + head * 0.95 : 0.4) * vW);
      }`,
  })), 4);
  arcs.frustumCulled = false;

  /* ------------------------------------------------------------------ world shapes */
  async function setWorld(world) {
    const S = world.scale || 100;
    const list = (world.countries || []).slice(0, 255);
    index = new Map(list.map((c, i) => [c.a3, i]));
    const P = [], C = [], I = [], E = new Map();
    const v = new THREE.Vector3();
    let t0 = performance.now();
    for (let ci = 0; ci < list.length; ci++) {
      for (const poly of list[ci].polys) {
        const rings = poly.map((r) => { const o = []; let x = 0, y = 0; for (let i = 0; i < r.length; i += 2) { x += r[i]; y += r[i + 1]; o.push([x, y]); } return o; });
        fill(rings, ci, S, P, C, I, v);
        for (const ring of rings) outline(ring, ci, E);
      }
      if (performance.now() - t0 > 12) { await nextTask(); t0 = performance.now(); }
    }
    const lg = new THREE.BufferGeometry();
    lg.setAttribute("position", new THREE.Float32BufferAttribute(P, 3));
    lg.setAttribute("aC", new THREE.Float32BufferAttribute(C, 1));
    lg.setIndex(new THREE.BufferAttribute(new Uint32Array(I), 1));
    await nextTask();
    const LP = [], AB = [];
    for (const e of E.values()) {
      const [a, b, x1, y1, x2, y2] = e;
      const lat1 = y1 / S, lng1 = x1 / S, lat2 = y2 / S, lng2 = x2 / S;
      const len = Math.hypot(lat2 - lat1, (lng2 - lng1) * Math.cos((lat1 + lat2) * 0.5 * DEG));
      const k = Math.max(1, Math.ceil(len / LINE_EDGE));
      for (let i = 0; i < k; i++) {
        for (const t of [i / k, (i + 1) / k]) {
          unit(lat1 + (lat2 - lat1) * t, lng1 + (lng2 - lng1) * t, v).multiplyScalar(LINE);
          LP.push(v.x, v.y, v.z);
          AB.push(a, b);
        }
      }
    }
    const eg = new THREE.BufferGeometry();
    eg.setAttribute("position", new THREE.Float32BufferAttribute(LP, 3));
    eg.setAttribute("aAB", new THREE.Float32BufferAttribute(AB, 2));
    land = add(new THREE.Mesh(lg, landMat), 0);
    edges = add(new THREE.LineSegments(eg, edgeMat), 2);
    if (pendingLevels) setCountries(...pendingLevels);
    if (reduce) U.uFade.value = 1;
    needs = true;
  }

  /* fill one polygon: earcut in lng/lat, then split long edges so the land follows the curve of
     the globe. Edges are split by their own length only, so neighbours split them the same way. */
  function fill(rings, ci, S, P, C, I, v) {
    const contour = rings[0].map(([x, y]) => new THREE.Vector2(x, y));
    const holes = rings.slice(1).map((r) => r.map(([x, y]) => new THREE.Vector2(x, y)));
    const faces = THREE.ShapeUtils.triangulateShape(contour, holes);
    const lng = [], lat = [];
    for (const p of contour) { lng.push(p.x / S); lat.push(p.y / S); }
    for (const h of holes) for (const p of h) { lng.push(p.x / S); lat.push(p.y / S); }
    const long = (a, b) => {
      const dy = lat[b] - lat[a], dx = (lng[b] - lng[a]) * Math.cos((lat[a] + lat[b]) * 0.5 * DEG);
      return dx * dx + dy * dy > FILL_EDGE * FILL_EDGE;
    };
    const mids = new Map();
    const mid = (a, b) => {
      const key = a < b ? a * 1048576 + b : b * 1048576 + a;
      let m = mids.get(key);
      if (m === undefined) { m = lng.length; lng.push((lng[a] + lng[b]) / 2); lat.push((lat[a] + lat[b]) / 2); mids.set(key, m); }
      return m;
    };
    const tris = [];
    const stack = faces.map((f) => [f[0], f[1], f[2]]);
    while (stack.length) {
      const [a, b, c] = stack.pop();
      const ab = long(a, b), bc = long(b, c), ca = long(c, a);
      if (!ab && !bc && !ca) { tris.push(a, b, c); continue; }
      if (ab && bc && ca) { const x = mid(a, b), y = mid(b, c), z = mid(c, a); stack.push([a, x, z], [x, b, y], [z, y, c], [x, y, z]); }
      else if (ab && bc) { const x = mid(a, b), y = mid(b, c); stack.push([x, b, y], [a, x, y], [a, y, c]); }
      else if (bc && ca) { const y = mid(b, c), z = mid(c, a); stack.push([y, c, z], [b, y, z], [b, z, a]); }
      else if (ca && ab) { const z = mid(c, a), x = mid(a, b); stack.push([z, a, x], [c, z, x], [c, x, b]); }
      else if (ab) { const x = mid(a, b); stack.push([a, x, c], [x, b, c]); }
      else if (bc) { const y = mid(b, c); stack.push([b, y, a], [y, c, a]); }
      else { const z = mid(c, a); stack.push([c, z, b], [z, a, b]); }
    }
    const base = P.length / 3;
    for (let i = 0; i < lng.length; i++) {
      unit(lat[i], lng[i], v).multiplyScalar(LAND);
      P.push(v.x, v.y, v.z);
      C.push(ci);
    }
    for (const t of tris) I.push(base + t);
  }

  /* each edge once: a coastline if one country has it, a border if two share it */
  function outline(ring, ci, E) {
    for (let i = 0; i < ring.length; i++) {
      let [x1, y1] = ring[i], [x2, y2] = ring[(i + 1) % ring.length];
      if (x2 < x1 || (x2 === x1 && y2 < y1)) [x1, y1, x2, y2] = [x2, y2, x1, y1];
      const key = `${x1},${y1},${x2},${y2}`;
      const e = E.get(key);
      if (!e) E.set(key, [ci, -1, x1, y1, x2, y2]);
      else if (e[1] < 0) e[1] = ci;
    }
  }

  /* country tint (0..1 by a3) and the highlighted country, blended in over 0.7 s */
  const shown = new Float32Array(256), goal = new Float32Array(256);
  function setCountries(levels, hi) {
    pendingLevels = [levels, hi];
    if (!land) return;
    const m = U.uMix.value;
    for (let i = 0; i < 256; i++) shown[i] = shown[i] + (goal[i] - shown[i]) * m;
    goal.fill(0);
    for (const [a3, x] of levels || []) { const i = index.get(a3); if (i !== undefined) goal[i] = Math.max(0, Math.min(1, x)); }
    const h = hi ? index.get(hi) : undefined;
    for (let i = 0; i < 256; i++) {
      lv[i * 4] = Math.round(shown[i] * 255);
      lv[i * 4 + 1] = Math.round(goal[i] * 255);
      lv[i * 4 + 2] = i === h ? 255 : 0;
    }
    levelTex.needsUpdate = true;
    U.uMix.value = reduce ? 1 : 0;
    needs = true;
  }

  /* ------------------------------------------------------------------ sticks */
  const cities = new Map();         // key -> animated stick
  let sticksLive = false, hovered = null;
  const m4 = new THREE.Matrix4(), q = new THREE.Quaternion(), pos = new THREE.Vector3(), scl = new THREE.Vector3(), nrm = new THREE.Vector3();
  const tipCol = new THREE.Color(), baseCol = new THREE.Color();

  function setSticks(list, { max = 1, target = null } = {}) {
    const seen = new Set();
    for (const c of list) {
      const t = Math.sqrt(Math.max(0, c.n) / Math.max(1, max));
      let s = cities.get(c.key);
      if (!s) {
        s = { key: c.key, lat: c.lat, lng: c.lng, h: 0, r: 0, color: new THREE.Color() };
        cities.set(c.key, s);
        s.r = 0.24 + 0.5 * t;
      }
      s.t = t;
      s.ht = R * (0.01 + 0.3 * t);
      s.rt = 0.26 + 0.5 * t;
      s.color.set(accent).lerp(WHITE, Math.min(0.3, t * 0.35));
      s.target = c.key === target;
      seen.add(c.key);
    }
    for (const [k, s] of cities) if (!seen.has(k)) { s.ht = 0; s.target = false; }
    sticksLive = true;
  }

  function stepSticks(dt) {
    if (!sticksLive) return false;
    const k = reduce ? 1 : 1 - Math.exp(-dt * 7);
    let moving = false, i = 0;
    for (const [key, s] of cities) {
      s.h += (s.ht - s.h) * k;
      s.r += (s.rt - s.r) * k;
      if (Math.abs(s.ht - s.h) > 0.03 || Math.abs(s.rt - s.r) > 0.003) moving = true;
      else { s.h = s.ht; s.r = s.rt; }
      if (s.ht === 0 && s.h < 0.05) { cities.delete(key); continue; }
      if (i >= CAP.sticks) continue;
      const hi = s.target || key === hovered ? 1 : 0;
      unit(s.lat, s.lng, nrm);
      q.setFromUnitVectors(UP, nrm);
      m4.compose(pos.copy(nrm).multiplyScalar(LAND), q, scl.set(s.r, Math.max(0.001, s.h), s.r));
      sticks.setMatrixAt(i, m4);
      sticks.setColorAt(i, s.color);
      stickHi.array[i] = hi;
      tipCol.copy(s.color).lerp(WHITE, hi ? 0.9 : 0.3).multiplyScalar(hi ? 1 : 0.85);
      pos.copy(nrm).multiplyScalar(LAND);
      dotPos.setXYZ(i * 2, pos.x, pos.y, pos.z);
      dotLift.setX(i * 2, s.h);
      dotCol.setXYZ(i * 2, tipCol.r, tipCol.g, tipCol.b);
      dotSize.setX(i * 2, (2.6 + 5 * s.t) * (hi ? 1.6 : 1) * Math.min(1, s.h / 2 + 0.2));
      baseCol.set(accent).multiplyScalar(0.8);
      dotPos.setXYZ(i * 2 + 1, pos.x, pos.y, pos.z);
      dotLift.setX(i * 2 + 1, 0.1);
      dotCol.setXYZ(i * 2 + 1, baseCol.r, baseCol.g, baseCol.b);
      dotSize.setX(i * 2 + 1, 1.8 + 2.6 * s.t);
      i++;
    }
    sticks.count = i;
    sticks.instanceMatrix.needsUpdate = true;
    sticks.instanceColor.needsUpdate = true;
    stickHi.needsUpdate = true;
    dotPos.needsUpdate = dotCol.needsUpdate = dotSize.needsUpdate = dotLift.needsUpdate = true;
    dotGeo.setDrawRange(0, i * 2);
    sticksLive = moving;
    return true;
  }

  /* ------------------------------------------------------------------ rings and arcs */
  function setRings(list) {
    const n = Math.min(list.length, CAP.rings);
    for (let i = 0; i < n; i++) {
      const r = list[i], size = R * (r.r || 2.2) * DEG;
      unit(r.lat, r.lng, nrm);
      q.setFromUnitVectors(ZAX, nrm);
      rings.setMatrixAt(i, m4.compose(pos.copy(nrm).multiplyScalar(RING), q, scl.set(size, size, 1)));
      rings.setColorAt(i, tipCol.set(r.color || (r.alert ? "#ffb02e" : accent)));
      ringInfo.setXY(i, hash(r.lat, r.lng), Math.max(0.7, (r.r || 2.2) / 1.6) * (r.period ? r.period / 1600 : 1));
    }
    rings.count = n;
    rings.instanceMatrix.needsUpdate = true;
    if (rings.instanceColor) rings.instanceColor.needsUpdate = true;
    ringInfo.needsUpdate = true;
    needs = true;
  }

  function setArcs(list) {
    const P = [], T = [], SEED = [], CL = [], W = [];
    const a = new THREE.Vector3(), b = new THREE.Vector3(), p = new THREE.Vector3(), c = new THREE.Color();
    const N = 48;
    for (const d of list) {
      unit(d.from[0], d.from[1], a);
      unit(d.to[0], d.to[1], b);
      const w = Math.acos(Math.max(-1, Math.min(1, a.dot(b))));
      if (w < 0.01 || w > Math.PI - 0.02) continue;     // same place, or antipodes (no single great circle)
      const lift = R * Math.min(0.5, 0.05 + 0.3 * w), s = Math.sin(w);
      const seed = hash(d.from[0] + d.to[1], d.to[0] - d.from[1]);
      const wt = Math.max(0.55, Math.min(1.5, (d.stroke || 0.35) / 0.4));
      c.set(d.color || accent);
      let prev = null;
      for (let i = 0; i <= N; i++) {
        const t = i / N;
        p.copy(a).multiplyScalar(Math.sin((1 - t) * w) / s).addScaledVector(b, Math.sin(t * w) / s)
          .multiplyScalar(LAND + lift * Math.sin(Math.PI * t));
        if (prev) {
          P.push(prev[0], prev[1], prev[2], p.x, p.y, p.z);
          T.push(prev[3], t);
          SEED.push(seed, seed);
          CL.push(c.r, c.g, c.b, c.r, c.g, c.b);
          W.push(wt, wt);
        }
        prev = [p.x, p.y, p.z, t];
      }
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(P, 3));
    g.setAttribute("aT", new THREE.Float32BufferAttribute(T, 1));
    g.setAttribute("aSeed", new THREE.Float32BufferAttribute(SEED, 1));
    g.setAttribute("aCol", new THREE.Float32BufferAttribute(CL, 3));
    g.setAttribute("aW", new THREE.Float32BufferAttribute(W, 1));
    arcs.geometry.dispose();
    arcs.geometry = g;
    needs = true;
  }

  function setAccent(hex) {
    accent = hex;
    U.uAccent.value.set(hex);
    for (const s of cities.values()) s.color.set(hex).lerp(WHITE, Math.min(0.3, s.t * 0.35));
    sticksLive = true;
    needs = true;
  }

  /* ------------------------------------------------------------------ camera */
  const view = { lat: 30, lng: 0, alt: 3.4 };
  const vel = { lat: 0, lng: 0 };
  let zoomTo = view.alt, flight = null, camMoved = true;
  let shift = 0, shiftTo = 0;          // horizontal offset of the globe's centre, px (panels cover the sides)

  function setInsets(left = 0, right = 0) {
    shiftTo = Math.round((left - right) / 2);
    if (reduce) shift = shiftTo - 0.5;
  }

  function flyTo(pov, ms = 1200) {
    const to = { lat: clampLat(pov.lat ?? view.lat), lng: wrapLng(pov.lng ?? view.lng), alt: clampAlt(pov.altitude ?? view.alt) };
    vel.lat = vel.lng = 0;
    if (!ms || reduce) { Object.assign(view, to); zoomTo = to.alt; flight = null; camMoved = true; return; }
    const dLng = ((to.lng - view.lng + 540) % 360) - 180;
    const arc = Math.hypot(to.lat - view.lat, dLng * Math.cos(((to.lat + view.lat) / 2) * DEG));
    flight = { from: { ...view }, dLat: to.lat - view.lat, dLng, dAlt: to.alt - view.alt, hop: Math.min(1.1, arc / 110) * 0.9, t0: performance.now(), ms };
  }

  function stepCamera(now, dt) {
    let moved = camMoved;
    camMoved = false;
    if (flight) {
      const t = Math.min(1, (now - flight.t0) / flight.ms), e = ease(t);
      view.lat = flight.from.lat + flight.dLat * e;
      view.lng = wrapLng(flight.from.lng + flight.dLng * e);
      view.alt = clampAlt(flight.from.alt + flight.dAlt * e + flight.hop * Math.sin(Math.PI * e));
      if (t >= 1) { zoomTo = view.alt; flight = null; }
      moved = true;
    } else {
      if (!drag && (vel.lat || vel.lng)) {
        view.lng = wrapLng(view.lng + vel.lng * dt);
        view.lat = clampLat(view.lat + vel.lat * dt);
        const f = Math.exp(-dt * 3.2);
        vel.lat *= f; vel.lng *= f;
        if (Math.abs(vel.lat) + Math.abs(vel.lng) < 0.3) vel.lat = vel.lng = 0;
        moved = true;
      }
      if (Math.abs(zoomTo - view.alt) > 1e-4) {
        view.alt += (zoomTo - view.alt) * (1 - Math.exp(-dt * 10));
        if (Math.abs(zoomTo - view.alt) < 1e-3) view.alt = zoomTo;
        moved = true;
      }
    }
    if (shift !== shiftTo) {
      shift += (shiftTo - shift) * (1 - Math.exp(-dt * 6));
      if (Math.abs(shiftTo - shift) < 0.5) shift = shiftTo;
      camera.setViewOffset(W, H, -shift, 0, W, H);
      moved = true;
    }
    if (moved) {
      unit(view.lat, view.lng, camera.position).multiplyScalar(R * (1 + view.alt));
      camera.lookAt(0, 0, 0);
      camera.updateMatrixWorld();
      U.uHS.value = Math.max(0.45, Math.min(1, 0.3 + 0.35 * view.alt));
      U.uRS.value = Math.max(0.3, Math.min(1, view.alt / 2.1));
    }
    return moved;
  }

  /* ------------------------------------------------------------------ pointer */
  const pointers = new Map();
  let drag = null, pinch = 0, hoverAt = null;
  const degPerPx = () => (1.25 * view.alt * 2 * Math.tan((camera.fov * DEG) / 2)) / H / DEG;
  const spread = () => { const [p, q2] = [...pointers.values()]; return Math.hypot(p.x - q2.x, p.y - q2.y) || 1; };

  canvas.addEventListener("pointerdown", (e) => {
    canvas.setPointerCapture(e.pointerId);
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    flight = null;
    vel.lat = vel.lng = 0;
    if (pointers.size === 1) drag = { x: e.clientX, y: e.clientY, moved: 0, t0: performance.now(), last: performance.now() };
    else { drag = null; pinch = spread(); }
    showTip(null);
  });
  canvas.addEventListener("pointermove", (e) => {
    const p = pointers.get(e.pointerId);
    if (!p) { hoverAt = { x: e.clientX, y: e.clientY }; return; }
    p.x = e.clientX; p.y = e.clientY;
    if (pointers.size >= 2) {
      const d = spread();
      if (pinch) zoomTo = clampAlt(zoomTo * pinch / d);
      pinch = d;
      return;
    }
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y, now = performance.now();
    drag.x = e.clientX; drag.y = e.clientY;
    drag.moved += Math.abs(dx) + Math.abs(dy);
    const k = degPerPx(), dt = Math.max(8, now - drag.last) / 1000;
    drag.last = now;
    view.lng = wrapLng(view.lng - dx * k);
    view.lat = clampLat(view.lat + dy * k);
    vel.lng = vel.lng * 0.6 + (-dx * k / dt) * 0.4;
    vel.lat = vel.lat * 0.6 + (dy * k / dt) * 0.4;
    if (drag.moved > 4) canvas.style.cursor = "grabbing";
    camMoved = true;
  });
  const release = (e) => {
    if (!pointers.has(e.pointerId)) return;
    pointers.delete(e.pointerId);
    if (pointers.size < 2) pinch = 0;
    if (drag) {
      const click = drag.moved < 6 && performance.now() - drag.t0 < 600;
      if (performance.now() - drag.last > 90) vel.lat = vel.lng = 0;      // held still before letting go: no fling
      drag = null;
      canvas.style.cursor = "grab";
      if (click && e.type === "pointerup") {
        vel.lat = vel.lng = 0;
        const key = pick(e.clientX, e.clientY);
        if (key && opts.onCityClick) opts.onCityClick(key);
      }
    }
  };
  canvas.addEventListener("pointerup", release);
  canvas.addEventListener("pointercancel", release);
  canvas.addEventListener("pointerleave", () => { hoverAt = null; setHover(null); });
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    const d = e.deltaMode === 1 ? e.deltaY * 18 : e.deltaY;
    zoomTo = clampAlt(zoomTo * Math.exp(Math.max(-120, Math.min(120, d)) * 0.0015));
    flight = null;
  }, { passive: false });

  /* the stick under the pointer: distance to each visible stick's segment on screen */
  const a3v = new THREE.Vector3(), b3v = new THREE.Vector3();
  function pick(x, y) {
    let best = null, bestD = 11;
    const rect = canvas.getBoundingClientRect();
    x -= rect.left; y -= rect.top;
    for (const [key, s] of cities) {
      if (s.ht <= 0) continue;
      unit(s.lat, s.lng, nrm);
      a3v.copy(nrm).multiplyScalar(LAND);
      if (nrm.dot(b3v.copy(camera.position).sub(a3v)) <= 0) continue;          // far side of the globe
      b3v.copy(nrm).multiplyScalar(LAND + Math.max(s.h * U.uHS.value, 1.5));
      const p = toScreen(a3v), t = toScreen(b3v);
      const vx = t.x - p.x, vy = t.y - p.y, l2 = vx * vx + vy * vy || 1;
      const u = Math.max(0, Math.min(1, ((x - p.x) * vx + (y - p.y) * vy) / l2));
      const d = Math.hypot(x - (p.x + vx * u), y - (p.y + vy * u));
      if (d < bestD) { bestD = d; best = key; }
    }
    return best;
  }
  function setHover(key) {
    if (key === hovered) return;
    hovered = key;
    sticksLive = true;
    canvas.style.cursor = key ? "pointer" : drag ? "grabbing" : "grab";
    showTip(key);
  }
  function showTip(key) {
    const html = key && opts.tooltip ? opts.tooltip(key) : "";
    tip.hidden = !html;
    if (html) tip.innerHTML = html;
  }
  function placeTip(x, y) {
    if (tip.hidden) return;
    const w = tip.offsetWidth, h = tip.offsetHeight;
    const left = x + 18 + w > W ? x - w - 14 : x + 18, top = y + 18 + h > H ? y - h - 12 : y + 18;
    tip.style.transform = `translate(${Math.round(left)}px, ${Math.round(top)}px)`;
  }

  /* ------------------------------------------------------------------ screen helpers */
  const sv = new THREE.Vector3(), sn = new THREE.Vector3();
  function toScreen(v) {
    sv.copy(v).project(camera);
    return { x: ((sv.x + 1) / 2) * W, y: ((1 - sv.y) / 2) * H };
  }
  function screen(lat, lng, alt = 0) {
    return toScreen(unit(lat, lng, sn).multiplyScalar(LAND + R * alt));
  }
  function visible(lat, lng, alt = 0) {
    unit(lat, lng, sn);
    sv.copy(sn).multiplyScalar(LAND + R * alt);
    sv.subVectors(camera.position, sv).normalize();
    return sn.dot(sv) > 0.12;
  }

  /* ------------------------------------------------------------------ loop */
  let W = 1, H = 1, raf = 0, paused = false, last = 0, needs = true;
  function resize() {
    W = el.clientWidth || window.innerWidth;
    H = el.clientHeight || window.innerHeight;
    renderer.setSize(W, H);
    camera.aspect = W / H;
    // on a portrait screen the field of view is widened so that the globe fits the width
    camera.fov = camera.aspect >= 1 ? FOV : (2 * Math.atan(Math.tan((FOV * DEG) / 2) / camera.aspect)) / DEG;
    camera.setViewOffset(W, H, -shift, 0, W, H);
    U.uScale.value = (H * renderer.getPixelRatio()) / (2 * Math.tan((camera.fov * DEG) / 2));
    camMoved = needs = true;
  }
  window.addEventListener("resize", resize);
  resize();

  function frame(now) {
    raf = requestAnimationFrame(frame);
    const dt = last ? Math.min(0.05, (now - last) / 1000) : 1 / 60;
    last = now;
    let changed = stepCamera(now, dt);
    if (stepSticks(dt)) changed = true;
    let draw = changed || needs;
    if (land && U.uFade.value < 1) { U.uFade.value = Math.min(1, U.uFade.value + dt / 0.9); draw = true; }
    if (U.uMix.value < 1) { U.uMix.value = Math.min(1, U.uMix.value + dt / 0.7); draw = true; }
    if (!reduce) {
      U.uTime.value += dt;
      U.uSweep.value = (U.uSweep.value + dt * SWEEP_SPEED) % TAU;
      draw = true;
    }
    if (hoverAt && !drag && pointers.size === 0) {
      if (changed || hoverAt.fresh !== false) setHover(pick(hoverAt.x, hoverAt.y));
      hoverAt.fresh = false;
      placeTip(hoverAt.x, hoverAt.y);
    }
    if (draw) { renderer.render(scene, camera); needs = false; }
    if (opts.onFrame) opts.onFrame(changed);
  }
  raf = requestAnimationFrame(frame);

  return {
    setWorld, setCountries, setSticks, setRings, setArcs, setAccent, flyTo,
    view: (pov) => flyTo(pov, 0),
    pov: () => ({ lat: view.lat, lng: view.lng, altitude: view.alt }),
    screen, visible,
    heightOf: (key) => { const s = cities.get(key); return s ? (s.h * U.uHS.value) / R : 0; },
    setInsets,
    pause() { if (paused) return; paused = true; cancelAnimationFrame(raf); hoverAt = null; setHover(null); },
    resume() { if (!paused) return; paused = false; last = 0; needs = camMoved = true; raf = requestAnimationFrame(frame); },
    renderer, camera,
  };
}
