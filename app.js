/* FinRadar: a holographic radar of hiring in investment banking, quant finance and commodities
   trading. A 3D globe carries one stick per city, as tall as the city's open roles; the HUD
   around it reads out the sector. Static site: config/*.json and data/*.json are refreshed
   every day by the GitHub Actions pipeline. */

const NEW_H = 72;            // a role is "new" for 72 hours after it is first seen
const PAGE = 150;            // rows rendered per "show more"
const IDLE_MS = 35000;       // idle time before the globe starts scanning its densest cities
const MAX_STICKS = 220;      // cities drawn as sticks (the long tail of one-role towns adds nothing)
const MAX_ARCS = 40;
const MAX_RINGS = 16;
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (ch) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
const safeUrl = (u) => (typeof u === "string" && /^https?:\/\//i.test(u) ? u : null);
const fmt = (n) => Number(n || 0).toLocaleString("en-US");
const plural = (n, w, p) => `${fmt(n)} ${n === 1 ? w : (p || w + "s")}`;
const norm = (s) => String(s || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase();

const S = {
  cfg: null, geo: null, sources: {}, runs: [], companies: [], byId: new Map(),
  jobs: [], closed: [], rejected: null, cityTable: {}, bySector: {}, closedBySector: {},
  sector: "ib", view: "globe",
  q: "", desk: "",                                   // globe filters
  agg: null, target: null,                           // aggregation of the current sector, locked target
  comp: { q: "", category: "", country: "", board: "", sort: "roles" },
  jb: { status: "open", q: "", desk: "", level: "", city: "", mode: "", onlyNew: false, core: false, company: "", shown: PAGE },
};
let globe = null;
let countries = [];
let idleTimer = null, scanTimer = null, scanIndex = 0;

/* ================================================================== loading */
async function getJSON(url, fallback) {
  try {
    const r = await fetch(url, { cache: "no-cache" });
    if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
    return await r.json();
  } catch (e) {
    if (fallback !== undefined) return fallback;
    throw e;
  }
}

async function init() {
  const [cfg, geo, sources, companies, jobs, closed, runs, cities, shapes] = await Promise.all([
    getJSON("config/sectors.json"), getJSON("config/geo.json"), getJSON("config/sources.json", { sources: {} }),
    getJSON("data/companies.json"), getJSON("data/jobs.json", []), getJSON("data/jobs_closed.json", []),
    getJSON("data/runs.json", []), getJSON("data/cities.json", {}), getJSON("data/countries.geojson", { features: [] }),
  ]);
  Object.assign(S, { cfg, geo, sources: sources.sources || {}, runs, cityTable: cities });
  S.companies = companies.filter((c) => c.sectors && Object.keys(c.sectors).length);
  S.companies.forEach((c) => S.byId.set(c.id, c));
  S.jobs = jobs.filter((j) => S.byId.has(j.company_id));
  S.closed = closed.filter((j) => S.byId.has(j.company_id));
  countries = shapes.features || [];
  indexJobs();

  const h = parseHash();
  let saved = null;
  try { saved = localStorage.getItem("finradar.sector"); } catch { /* storage blocked */ }
  S.sector = h.sector || (saved in cfg.sectors ? saved : "ib");
  bindEvents();
  if (window.matchMedia("(max-width: 860px)").matches) {
    $("readout").classList.add("collapsed");
    $("toggleReadout").setAttribute("aria-expanded", "false");
  }
  buildGlobe();
  setSector(S.sector, { fly: false, push: false });
  route(h);
  boot();
  setInterval(tick, 1000);
  tick();
}

function indexJobs() {
  const now = Date.now();
  const prep = (j) => {
    j._c = S.byId.get(j.company_id);
    j._new = !j.baseline && !j.closed_at && (now - Date.parse(j.first_seen_at)) / 36e5 < NEW_H;
    return j;
  };
  for (const s of Object.keys(S.cfg.sectors)) { S.bySector[s] = []; S.closedBySector[s] = []; }
  for (const j of S.jobs) { prep(j); for (const s of j.sectors || []) S.bySector[s]?.push(j); }
  for (const j of S.closed) { prep(j); for (const s of j.sectors || []) S.closedBySector[s]?.push(j); }
}

/* ================================================================== helpers */
const sc = () => S.cfg.sectors[S.sector];
const inSector = (c) => !!(c.sectors && c.sectors[S.sector]);
const catOf = (c) => c.sectors[S.sector] || Object.values(c.sectors)[0];
const catInfo = (k) => sc().categories[k] || { label: k || "Other", color: "#8aa9bb" };
const colorOf = (c) => catInfo(catOf(c)).color;
const famLabel = (f) => S.cfg.families[f] || f || "Other";
const levelLabel = (l) => S.cfg.seniority[l] || "";
const countryName = (cc) => (S.geo.countries[cc] || {}).name || cc || "";
const cityName = (key) => (S.cityTable[key] || {}).city || String(key).split("|")[0];
const cityLine = (key) => { const p = S.cityTable[key]; return p ? `${p.city}, ${countryName(p.country)}` : key; };
const sectorCompanies = () => S.companies.filter(inSector);
const accepted = (c) => [c.ats, ...(c.ats_extra || [])].filter((b) => b && b.accepted_at);
const pendingBoards = (c) => [c.ats, ...(c.ats_extra || [])].filter((b) => b && !b.accepted_at && ATS[b.type]?.reads);
const jobsOf = (c) => S.bySector[S.sector].filter((j) => j.company_id === c.id);
const isNewCompany = (c) => c.added_at && Date.now() - Date.parse(c.added_at) < 30 * 864e5;

const ATS = {
  greenhouse: { label: "Greenhouse", reads: true }, lever: { label: "Lever", reads: true }, ashby: { label: "Ashby", reads: true },
  workable: { label: "Workable", reads: true }, personio: { label: "Personio", reads: true }, recruitee: { label: "Recruitee", reads: true },
  smartrecruiters: { label: "SmartRecruiters", reads: true }, bamboohr: { label: "BambooHR", reads: true },
  breezy: { label: "Breezy HR", reads: true }, workday: { label: "Workday", reads: true }, oracle: { label: "Oracle Recruiting", reads: true },
  eightfold: { label: "Eightfold", reads: true }, icims: { label: "iCIMS" }, taleo: { label: "Taleo" }, avature: { label: "Avature" },
  successfactors: { label: "SAP SuccessFactors" }, jobvite: { label: "Jobvite" }, teamtailor: { label: "Teamtailor" },
  oleeo: { label: "Oleeo" }, hibob: { label: "HiBob" }, adp: { label: "ADP" }, rippling: { label: "Rippling" },
  pinpoint: { label: "Pinpoint" }, join: { label: "JOIN" }, jazzhr: { label: "JazzHR" }, brassring: { label: "BrassRing" },
};
const atsLabel = (t) => (ATS[t] || {}).label || t;

function where(c) {
  const city = c.city || c.approx_city;
  const cc = c.country || c.approx_country;
  return [city, countryName(cc)].filter(Boolean).join(", ") || "Headquarters not known yet";
}

function ago(iso) {
  if (!iso) return "";
  const d = (Date.now() - Date.parse(iso)) / 864e5;
  if (d < 1 / 24) return "just now";
  if (d < 1) return `${Math.max(1, Math.round(d * 24))} h ago`;
  if (d < 2) return "yesterday";
  if (d < 60) return `${Math.floor(d)} days ago`;
  return new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

function jobText(j) {
  if (!j._q) {
    const c = j._c || {};
    j._q = norm(`${j.title} ${j.location} ${(j.cities || []).map(cityName).join(" ")} ${c.name} ${(c.aliases || []).join(" ")} ${famLabel(j.family)}`);
  }
  return j._q;
}

function hexA(hex, a) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${Math.max(0, Math.min(1, a)).toFixed(3)})`;
}
function mix(hex, to, t) {
  const a = parseInt(hex.slice(1), 16), b = parseInt(to.slice(1), 16);
  const ch = (x, y) => Math.round(x + (y - x) * t);
  const r = ch((a >> 16) & 255, (b >> 16) & 255), g = ch((a >> 8) & 255, (b >> 8) & 255), bl = ch(a & 255, b & 255);
  return `#${((1 << 24) | (r << 16) | (g << 8) | bl).toString(16).slice(1)}`;
}

/* ================================================================== aggregation */
function queryJobs() {
  const q = norm(S.q.trim());
  return q ? S.bySector[S.sector].filter((j) => jobText(j).includes(q)) : S.bySector[S.sector];
}

function aggregate() {
  const matched = queryJobs();
  const fams = new Map();
  for (const j of matched) fams.set(j.family, (fams.get(j.family) || 0) + 1);
  const jobs = S.desk ? matched.filter((j) => j.family === S.desk) : matched;
  const cities = new Map(), hiring = new Set();
  let fresh = 0;
  for (const j of jobs) {
    hiring.add(j.company_id);
    if (j._new) fresh++;
    for (const k of j.cities || []) {
      const p = S.cityTable[k];
      if (!p) continue;
      let a = cities.get(k);
      if (!a) {
        a = { key: k, city: p.city, country: p.country, lat: p.lat, lng: p.lng, n: 0, fresh: 0, comps: new Map(), fams: new Map(), jobs: [] };
        cities.set(k, a);
      }
      a.n++;
      if (j._new) a.fresh++;
      a.comps.set(j.company_id, (a.comps.get(j.company_id) || 0) + 1);
      a.fams.set(j.family, (a.fams.get(j.family) || 0) + 1);
      a.jobs.push(j);
    }
  }
  const list = [...cities.values()].sort((a, b) => b.n - a.n || a.city.localeCompare(b.city));
  const byCountry = new Map();
  for (const a of list) byCountry.set(a.country, (byCountry.get(a.country) || 0) + a.n);
  S.agg = { jobs, cities: list, byKey: cities, hiring, fresh, fams, max: list[0]?.n || 1, byCountry };
  return S.agg;
}

/* ================================================================== sector, views, routing */
function setSector(sector, { fly = true, push = true } = {}) {
  if (!S.cfg.sectors[sector]) sector = "ib";
  S.sector = sector;
  document.body.dataset.sector = sector;
  try { localStorage.setItem("finradar.sector", sector); } catch { /* storage blocked */ }
  document.querySelectorAll(".sector").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.sector === sector)));
  S.desk = "";
  S.target = null;
  Object.assign(S.comp, { category: "", country: "" });
  Object.assign(S.jb, { desk: "", company: "", city: "", shown: PAGE });
  $("target").hidden = true;
  refresh();
  if (globe) {
    globe.atmosphereColor(sc().accent);
    if (fly) flyTo(sc().pov, 1600);
  }
  if (push) writeHash();
}

function refresh() {
  aggregate();
  renderReadout();
  renderGlobeLayers();
  renderTicker();
  renderCallouts(true);
  if (S.view === "companies") renderCompanies();
  if (S.view === "jobs") renderJobs();
  $("nCompanies").textContent = sectorCompanies().length;
  $("nJobs").textContent = fmt(S.bySector[S.sector].length);
}

function setView(view, push = true) {
  S.view = view;
  document.body.dataset.view = view;
  document.querySelectorAll(".view[data-view]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === view)));
  $("companiesView").hidden = view !== "companies";
  $("jobsView").hidden = view !== "jobs";
  if (view === "companies") renderCompanies();
  if (view === "jobs") renderJobs();
  renderLoop();
  calloutsDirty = true;
  if (push) writeHash();
}

/* the globe stops drawing while a board or a dialog covers it, and starts again on return */
function renderLoop() {
  if (!globe || typeof globe.pauseAnimation !== "function") return;
  const covered = S.view !== "globe" || !!document.querySelector("dialog[open]");
  if (covered && !renderLoop.paused) { globe.pauseAnimation(); renderLoop.paused = true; }
  if (!covered && renderLoop.paused) { globe.resumeAnimation(); renderLoop.paused = false; }
}

function parseHash() {
  const parts = decodeURIComponent(location.hash.replace(/^#\/?/, "")).split("/").filter(Boolean);
  const out = {};
  if (parts[0] && S.cfg && S.cfg.sectors[parts[0]]) out.sector = parts.shift();
  if (["globe", "companies", "jobs"].includes(parts[0])) out.view = parts.shift();
  if (parts[0] === "company" && parts[1]) out.company = parts[1];
  if (parts[0] === "city" && parts[1]) out.city = parts.slice(1).join("/");
  return out;
}

function writeHash() {
  let extra = "";
  if (S.view === "globe" && S.target) extra = S.target.type === "city" ? `/city/${S.target.key}` : `/company/${S.target.id}`;
  const h = `#${S.sector}${S.view !== "globe" ? "/" + S.view : ""}${extra}`;
  try {
    if (decodeURIComponent(location.hash) !== h) history.replaceState(null, "", encodeURI(h));
  } catch { /* a sandboxed frame may refuse: the page works without the address */ }
}

function route(h) {
  if (h.sector && h.sector !== S.sector) setSector(h.sector, { push: false, fly: false });
  setView(h.view || "globe", false);
  if (h.company && S.byId.has(h.company)) {
    const c = S.byId.get(h.company);
    if (!inSector(c)) setSector(Object.keys(c.sectors)[0], { push: false, fly: false });
    if (h.view) openDossier(c); else targetCompany(c, true);
  } else if (h.city && S.agg.byKey.has(h.city)) {
    targetCity(h.city, true);
  }
}

/* ================================================================== readout (left HUD) */
const shown = {};
function countTo(id, value) {
  const el = $(id);
  const from = shown[id] ?? 0;
  shown[id] = value;
  if (reduceMotion || from === value) { el.textContent = fmt(value); return; }
  const t0 = performance.now(), dur = 700;
  const step = (t) => {
    const k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 3);
    el.textContent = fmt(Math.round(from + (value - from) * e));
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

function lastRun(kind) { return [...S.runs].reverse().find((r) => r.kind === kind); }

function renderReadout() {
  const a = S.agg;
  $("sectorCode").textContent = sc().code || sc().short;
  countTo("kRoles", a.jobs.length);
  countTo("kNew", a.fresh);
  countTo("kCompanies", a.hiring.size);
  countTo("kCities", a.cities.length);
  const tracked = sectorCompanies();
  const read = tracked.filter((c) => accepted(c).length).length;
  const run = lastRun("jobs");
  $("updated").textContent = `${plural(tracked.length, "company", "companies")} tracked, ${fmt(read)} with a job board read daily. ` +
    (run ? `Roles updated ${ago(run.at)}.` : "Roles appear after the first daily run.");

  const fams = [...a.fams.entries()].sort((x, y) => y[1] - x[1]);
  const max = fams[0]?.[1] || 1;
  $("desks").classList.toggle("filtered", !!S.desk);
  $("clearDesk").hidden = !S.desk;
  const all = fams.slice(0, 9);
  if (S.desk && !all.some(([f]) => f === S.desk)) all.push([S.desk, a.fams.get(S.desk) || 0]);
  $("desks").innerHTML = all.length ? all.map(([f, n]) => `<li><button class="desk" data-desk="${esc(f)}" aria-pressed="${S.desk === f}"
      style="--w:${Math.max(2, (n / max) * 100)}%"><span>${esc(famLabel(f))}</span><em>${fmt(n)}</em><i></i></button></li>`).join("")
    : `<li class="empty">No roles yet.</li>`;

  $("topCities").innerHTML = a.cities.length ? a.cities.slice(0, 14).map((c) => `<li><button data-city="${esc(c.key)}">
      <span><b>${esc(c.city)}</b><small>${esc(countryName(c.country))}</small></span>
      <em class="${c.fresh ? "new" : ""}" data-new="+${c.fresh}">${fmt(c.n)}</em></button></li>`).join("")
    : `<li class="empty">${S.jobs.length ? "No city matches this filter." : "Cities light up after the first daily run."}</li>`;
}

/* ================================================================== globe */
function buildGlobe() {
  if (typeof Globe !== "function") {
    $("globe").innerHTML = `<p class="globe-missing">The 3D globe could not load. The Companies and Jobs views still work.</p>`;
    return;
  }
  globe = Globe({ animateIn: false, rendererConfig: { antialias: true, alpha: true, powerPreference: "high-performance" } })($("globe"))
    .backgroundColor("rgba(0,0,0,0)")
    .showAtmosphere(true)
    .atmosphereColor(sc().accent)
    .atmosphereAltitude(0.16)
    .showGraticules(true)
    .hexPolygonsData(countries)
    .hexPolygonResolution(3)
    .hexPolygonMargin(0.42)
    .hexPolygonAltitude(0.003)
    .hexPolygonColor(hexColor)
    .pointLat("lat").pointLng("lng")
    .pointAltitude((a) => stickAlt(a))
    .pointRadius((a) => 0.14 + 0.18 * Math.sqrt(a.n / S.agg.max) + (isTarget(a) ? 0.08 : 0))
    .pointColor((a) => (isTarget(a) ? "#ffffff" : mix(sc().accent, "#ffffff", Math.min(0.75, Math.sqrt(a.n / S.agg.max) * 0.8))))
    .pointResolution(6)
    .pointsMerge(false)
    .pointsTransitionDuration(reduceMotion ? 0 : 600)
    .pointLabel((a) => {
      const top = [...a.comps.entries()].sort((x, y) => y[1] - x[1]).slice(0, 3)
        .map(([id, n]) => `${esc(S.byId.get(id)?.name || id)} ${n}`).join(", ");
      return `<div class="tt"><b>${esc(a.city)}, ${esc(countryName(a.country))}</b>
        <span class="hot">${plural(a.n, "open role")}${a.fresh ? `, ${a.fresh} new` : ""}</span><span>${top}</span></div>`;
    })
    .onPointClick((a) => targetCity(a.key, true))
    .ringLat("lat").ringLng("lng")
    .ringColor((r) => (t) => hexA(r.color || (r.alert ? "#ffb02e" : sc().accent), 1 - t))
    .ringMaxRadius((r) => r.r || 2.2)
    .ringPropagationSpeed(1.6)
    .ringRepeatPeriod((r) => r.period || 1600)
    .arcStartLat((d) => d.from[0]).arcStartLng((d) => d.from[1])
    .arcEndLat((d) => d.to[0]).arcEndLng((d) => d.to[1])
    .arcColor((d) => [hexA(d.color, 0.05), hexA(d.color, 0.9)])
    .arcStroke((d) => d.stroke || 0.32)
    .arcDashLength(0.4).arcDashGap(1.2)
    .arcDashInitialGap(() => Math.random() * 1.6)
    .arcDashAnimateTime(reduceMotion ? 0 : 2400)
    .arcAltitudeAutoScale(0.38)
    .arcsTransitionDuration(0);

  // optional knobs, depending on the globe.gl build: hexagonal dots, no colour tweening
  if (typeof globe.hexPolygonUseDots === "function") globe.hexPolygonUseDots(true);
  if (typeof globe.hexPolygonDotResolution === "function") globe.hexPolygonDotResolution(6);
  if (typeof globe.hexPolygonsTransitionDuration === "function") globe.hexPolygonsTransitionDuration(0);
  // a retina screen would draw four times the pixels for no visible gain on a dark globe
  const renderer = globe.renderer && globe.renderer();
  if (renderer && renderer.setPixelRatio) renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
  const mat = globe.globeMaterial && globe.globeMaterial();
  if (mat && mat.color) {
    mat.color.set("#051428");
    if (mat.emissive) mat.emissive.set("#020a16");
    if ("shininess" in mat) mat.shininess = 8;
  }
  const controls = globe.controls();
  controls.autoRotate = false;
  controls.autoRotateSpeed = 0.35;
  controls.enableDamping = true;
  controls.minDistance = 130;
  controls.maxDistance = 900;
  globe.pointOfView({ ...sc().pov, altitude: 3.4 }, 0);
  const resize = () => { globe.width(window.innerWidth).height(window.innerHeight); calloutsDirty = true; };
  window.addEventListener("resize", resize);
  resize();
  requestAnimationFrame(frame);
}

function hexColor(f) {
  const n = S.agg ? S.agg.byCountry.get(f.properties.a3) || 0 : 0;
  if (!n) return "rgba(125,232,255,0.13)";
  const t = Math.min(1, Math.log(1 + n) / Math.log(1 + S.agg.max * 2));
  return hexA(sc().accent, 0.28 + 0.6 * t);
}

const isTarget = (a) => S.target && S.target.type === "city" && S.target.key === a.key;
const stickAlt = (a) => 0.012 + 0.45 * Math.sqrt(a.n / S.agg.max);

function renderGlobeLayers() {
  if (!globe) return;
  const a = S.agg;
  globe.hexPolygonColor((f) => hexColor(f));
  globe.pointsData(a.cities.slice(0, MAX_STICKS));      // a new array: colours and sizes are recomputed
  // rings: new roles pulse in amber, the locked city in the sector colour, a locked company's HQ in white
  const rings = a.cities.filter((c) => c.fresh).sort((x, y) => y.fresh - x.fresh).slice(0, MAX_RINGS)
    .map((c) => ({ lat: c.lat, lng: c.lng, alert: true, r: 1.6 + Math.min(2.4, c.fresh / 4) }));
  if (S.target?.type === "city") {
    const t = a.byKey.get(S.target.key);
    if (t) rings.push({ lat: t.lat, lng: t.lng, r: 3.4, period: 1100 });
  }
  if (S.target?.type === "company") {
    const c = S.byId.get(S.target.id);
    if (c && typeof c.lat === "number") rings.push({ lat: c.lat, lng: c.lng, r: 3, period: 1000, color: "#ffffff" });
  }
  globe.ringsData(rings);
  globe.arcsData(arcs());
  calloutsDirty = true;
}

/* data streams: company headquarters -> the cities where it hires */
function arcs() {
  const a = S.agg;
  const accent = sc().accent;
  if (S.target?.type === "company") {
    const c = S.byId.get(S.target.id);
    if (!c || typeof c.lat !== "number") return [];
    const per = new Map();
    for (const j of a.jobs) if (j.company_id === c.id) for (const k of j.cities || []) per.set(k, (per.get(k) || 0) + 1);
    return [...per.entries()].sort((x, y) => y[1] - x[1]).slice(0, MAX_ARCS)
      .map(([k, n]) => S.cityTable[k] && ({ from: [c.lat, c.lng], to: [S.cityTable[k].lat, S.cityTable[k].lng], color: "#ffffff", stroke: 0.25 + Math.min(0.6, n / 30) }))
      .filter(Boolean).filter((d) => Math.abs(d.from[0] - d.to[0]) + Math.abs(d.from[1] - d.to[1]) > 1.5);
  }
  const fresh = a.jobs.filter((j) => j._new);
  const flows = new Map();
  for (const j of (fresh.length >= 8 ? fresh : a.jobs)) {
    const c = j._c;
    if (!c || typeof c.lat !== "number") continue;
    for (const k of j.cities || []) {
      const p = S.cityTable[k];
      if (!p || Math.abs(p.lat - c.lat) + Math.abs(p.lng - c.lng) < 1.5) continue;
      const key = `${c.id}>${k}`;
      const f = flows.get(key) || { from: [c.lat, c.lng], to: [p.lat, p.lng], n: 0 };
      f.n++;
      flows.set(key, f);
    }
  }
  const color = fresh.length >= 8 ? "#ffb02e" : accent;
  return [...flows.values()].sort((x, y) => y.n - x.n).slice(0, MAX_ARCS).map((f) => ({ ...f, color, stroke: 0.22 + Math.min(0.5, f.n / 40) }));
}

function flyTo(pov, ms = 1200) {
  if (!globe) return;
  globe.pointOfView(pov, reduceMotion ? 0 : ms);
}

/* HUD callouts on the densest cities, and the targeting reticle: DOM layers that follow the globe */
let calloutEls = [];
let calloutsDirty = true, lastCam = "";
function renderCallouts(rebuild) {
  if (!rebuild) return;
  const top = S.agg.cities.slice(0, 8);
  $("callouts").innerHTML = top.map((c) => `<div class="callout off" data-key="${esc(c.key)}"><i></i><span>${esc(c.city)}<b>${fmt(c.n)}</b></span></div>`).join("");
  calloutEls = [...$("callouts").children].map((el) => ({ el, c: S.agg.byKey.get(el.dataset.key) }));
  calloutsDirty = true;
}

function facing(lat, lng, alt) {
  const cam = globe.camera().position;
  const p = globe.getCoords(lat, lng, alt);
  const dot = (p.x * cam.x + p.y * cam.y + p.z * cam.z) / (Math.hypot(p.x, p.y, p.z) * Math.hypot(cam.x, cam.y, cam.z) || 1);
  return dot > 0.2;
}

function frame() {
  requestAnimationFrame(frame);
  if (!globe || S.view !== "globe" || document.hidden) return;
  const cam = globe.camera().position;
  const key = `${cam.x.toFixed(2)},${cam.y.toFixed(2)},${cam.z.toFixed(2)}`;
  if (key === lastCam && !calloutsDirty) return;          // nothing moved: no DOM work this frame
  lastCam = key;
  calloutsDirty = false;
  const placed = [];
  for (const { el, c } of calloutEls) {             // densest first: a label never covers a denser city's
    if (!c) continue;
    const alt = stickAlt(c);
    let vis = facing(c.lat, c.lng, alt);
    if (vis) {
      const p = globe.getScreenCoords(c.lat, c.lng, alt);
      const box = { x: p.x + 20, y: p.y - 38, w: 18 + 8.5 * (c.city.length + String(c.n).length), h: 22 };
      vis = !placed.some((b) => box.x < b.x + b.w && b.x < box.x + box.w && box.y < b.y + b.h && b.y < box.y + box.h);
      if (vis) {
        placed.push(box);
        el.style.transform = `translate(${p.x.toFixed(1)}px, ${p.y.toFixed(1)}px)`;
      }
    }
    el.classList.toggle("off", !vis);
  }
  const t = targetPoint();
  const r = $("reticle");
  if (t && facing(t.lat, t.lng, t.alt)) {
    const p = globe.getScreenCoords(t.lat, t.lng, t.alt);
    r.style.transform = `translate(${p.x.toFixed(1)}px, ${p.y.toFixed(1)}px)`;
    r.hidden = false;
  } else {
    r.hidden = true;
  }
}

function targetPoint() {
  if (!S.target) return null;
  if (S.target.type === "city") {
    const a = S.agg.byKey.get(S.target.key);
    return a ? { lat: a.lat, lng: a.lng, alt: stickAlt(a) } : null;
  }
  const c = S.byId.get(S.target.id);
  return c && typeof c.lat === "number" ? { lat: c.lat, lng: c.lng, alt: 0.01 } : null;
}

function relock() {
  const r = $("reticle");
  r.hidden = true;
  r.innerHTML = "<i></i><b></b>";     // restart the lock-on animation
  calloutsDirty = true;
}

/* ================================================================== target panel (right HUD) */
function targetCity(key, fly) {
  const a = S.agg.byKey.get(key);
  if (!a) return;
  stopScan();
  S.target = { type: "city", key };
  relock();
  renderGlobeLayers();
  if (fly) flyTo({ lat: a.lat, lng: a.lng, altitude: 1.35 }, 1300);
  const comps = [...a.comps.entries()].sort((x, y) => y[1] - x[1]);
  const fams = [...a.fams.entries()].sort((x, y) => y[1] - x[1]);
  const fmax = fams[0]?.[1] || 1;
  const newest = [...a.jobs].sort((x, y) => (y._new - x._new) || Date.parse(y.first_seen_at) - Date.parse(x.first_seen_at)).slice(0, 6);
  const el = $("target");
  el.innerHTML = `
    <div class="lock"><span>Target locked</span><button class="close" data-untarget aria-label="Close">✕</button></div>
    <h2 class="target-name">${esc(a.city)}</h2>
    <div class="coords">${esc(countryName(a.country))} ${coord(a.lat, "N", "S")} ${coord(a.lng, "E", "W")}</div>
    <div class="stats-row"><div><b>${fmt(a.n)}</b><span>open roles</span></div>
      <div class="alert"><b>${fmt(a.fresh)}</b><span>new in 72h</span></div>
      <div><b>${fmt(a.comps.size)}</b><span>companies</span></div></div>
    <h3 class="sub-title">Desks</h3>
    <div class="bars">${fams.slice(0, 6).map(([f, n]) => `<div><span>${esc(famLabel(f))}</span><em>${fmt(n)}</em><i style="--w:${(n / fmax) * 100}%"></i></div>`).join("")}</div>
    <h3 class="sub-title">Hiring here</h3>
    <ul class="mini">${comps.slice(0, 8).map(([id, n]) => `<li><button data-company="${esc(id)}">${esc(S.byId.get(id)?.name || id)}</button><em>${fmt(n)}</em></li>`).join("")}</ul>
    <h3 class="sub-title">Latest roles</h3>
    <ul class="mini">${newest.map((j) => `<li><a href="${esc(safeUrl(j.url) || "#")}" target="_blank" rel="noopener">${esc(j.title)}</a>
      <em class="${j._new ? "new" : ""}">${esc(j._c?.name || "")}</em></li>`).join("")}</ul>
    <div class="actions"><button class="primary" data-city-jobs="${esc(key)}">All ${fmt(a.n)} roles in ${esc(a.city)}</button></div>`;
  el.hidden = false;
  writeHash();
}

function targetCompany(c, fly) {
  stopScan();
  S.target = { type: "company", id: c.id };
  relock();
  renderGlobeLayers();
  if (fly && typeof c.lat === "number") flyTo({ lat: c.lat, lng: c.lng, altitude: 1.6 }, 1300);
  const jobs = jobsOf(c);
  const fresh = jobs.filter((j) => j._new).length;
  const per = new Map();
  for (const j of jobs) for (const k of j.cities || []) per.set(k, (per.get(k) || 0) + 1);
  const cities = [...per.entries()].sort((x, y) => y[1] - x[1]);
  const cat = catInfo(catOf(c));
  const el = $("target");
  el.innerHTML = `
    <div class="lock"><span>Company</span><button class="close" data-untarget aria-label="Close">✕</button></div>
    <h2 class="target-name">${esc(c.name)}${isNewCompany(c) ? `<span class="tag-new">New</span>` : ""}</h2>
    <div class="coords">${esc(where(c))}${typeof c.lat === "number" ? ` ${coord(c.lat, "N", "S")} ${coord(c.lng, "E", "W")}` : ""}</div>
    <span class="badge" style="--c:${cat.color}">${esc(cat.label)}</span>
    <div class="stats-row"><div><b>${fmt(jobs.length)}</b><span>open roles</span></div>
      <div class="alert"><b>${fmt(fresh)}</b><span>new in 72h</span></div>
      <div><b>${fmt(cities.length)}</b><span>cities</span></div></div>
    <p class="note">${esc(boardLine(c))}</p>
    ${cities.length ? `<h3 class="sub-title">Where it hires</h3>
      <ul class="mini">${cities.slice(0, 8).map(([k, n]) => `<li><button data-city="${esc(k)}">${esc(cityLine(k))}</button><em>${fmt(n)}</em></li>`).join("")}</ul>` : ""}
    <div class="actions">
      <button class="primary" data-dossier="${esc(c.id)}">Dossier</button>
      ${jobs.length ? `<button class="ghost" data-company-jobs="${esc(c.id)}">Roles</button>` : ""}
      ${safeUrl(c.careers_url) ? `<a class="ghost" href="${esc(c.careers_url)}" target="_blank" rel="noopener">Careers page</a>` : ""}
    </div>`;
  el.hidden = false;
  writeHash();
}

function untarget() {
  S.target = null;
  $("target").hidden = true;
  $("reticle").hidden = true;
  calloutsDirty = true;
  renderGlobeLayers();
  writeHash();
}

const coord = (v, pos, neg) => `${Math.abs(v).toFixed(2)}°${v >= 0 ? pos : neg}`;

function boardLine(c) {
  const ok = accepted(c), wait = pendingBoards(c);
  if (ok.length) return `Roles read every day from ${[...new Set(ok.map((b) => atsLabel(b.type)))].join(" and ")}.`;
  if (wait.length) return `${atsLabel(wait[0].type)} board found: published once its postings show it is ${c.name}'s and about the sector.`;
  if (c.careers_status === "ats_unsupported" && c.ats) return `Careers run on ${atsLabel(c.ats.type)}, which FinRadar cannot read yet.`;
  if (c.careers_status === "custom_page") return "Roles are on the company's own careers page.";
  if (c.status && c.status !== "active") return c.parent ? `Part of ${c.parent}.` : "No longer independent.";
  return c.careers_checked_at ? "No careers page found yet: searched again every week." : "Careers page not checked yet: the weekly run looks for it.";
}

/* ================================================================== live feed */
function renderTicker() {
  const jobs = [...S.bySector[S.sector]].sort((a, b) => (b._new - a._new) || Date.parse(b.first_seen_at) - Date.parse(a.first_seen_at)).slice(0, 36);
  if (!jobs.length) {
    $("tickerTrack").innerHTML = `<span class="feed-item"><span>Waiting for the first daily reading of the job boards.</span></span>`;
    return;
  }
  const items = jobs.map((j) => `<a class="feed-item" href="${esc(safeUrl(j.url) || "#")}" target="_blank" rel="noopener">
      <b>${j._new ? "NEW" : "OPEN"}</b>${esc(j.title)} <span>${esc(j._c?.name || "")}${j.cities?.length ? `, ${esc(cityName(j.cities[0]))}` : ""}</span></a>`).join("");
  const lane = $("tickerTrack");
  lane.innerHTML = items + items;            // two copies scroll as one endless band
  lane.style.setProperty("--dur", `${Math.max(40, jobs.length * 4.5)}s`);
}

/* ================================================================== idle scan */
function resetIdle() {
  stopScan();
  clearTimeout(idleTimer);
  if (reduceMotion) return;
  idleTimer = setTimeout(startScan, IDLE_MS);
}
function startScan() {
  if (S.view !== "globe" || S.target || !S.agg.cities.length || document.querySelector("dialog[open]")) return;
  const top = S.agg.cities.slice(0, 6);
  const step = () => {
    const c = top[scanIndex++ % top.length];
    flyTo({ lat: c.lat, lng: c.lng, altitude: 1.9 }, 2600);
    S.target = { type: "city", key: c.key, scan: true };
    relock();
    globe && globe.pointsData(S.agg.cities.slice(0, MAX_STICKS));
  };
  step();
  scanTimer = setInterval(step, 6500);
}
function stopScan() {
  if (scanTimer) {
    clearInterval(scanTimer);
    scanTimer = null;
    if (S.target?.scan) {
      S.target = null;
      $("reticle").hidden = true;
      globe && globe.pointsData(S.agg.cities.slice(0, MAX_STICKS));
    }
  }
}

/* ================================================================== companies view */
function boardState(c) {
  if (accepted(c).length) return "ats";
  if (pendingBoards(c).length) return "ats_pending";
  if (c.careers_url || c.careers_status === "ats_unsupported") return "page";
  return "none";
}

function buildCompanyFilters() {
  const comps = sectorCompanies();
  const counts = {};
  comps.forEach((c) => { counts[catOf(c)] = (counts[catOf(c)] || 0) + 1; });
  $("cCategory").innerHTML = `<option value="">All categories</option>` + Object.entries(sc().categories)
    .filter(([k]) => counts[k]).map(([k, v]) => `<option value="${k}">${esc(v.label)} (${counts[k]})</option>`).join("");
  const cc = {};
  comps.forEach((c) => { if (c.country) cc[c.country] = (cc[c.country] || 0) + 1; });
  $("cCountry").innerHTML = `<option value="">All countries</option>` + Object.entries(cc).sort((a, b) => countryName(a[0]).localeCompare(countryName(b[0])))
    .map(([k, n]) => `<option value="${k}">${esc(countryName(k))} (${n})</option>`).join("");
}

function renderCompanies() {
  buildCompanyFilters();
  const f = S.comp, q = norm(f.q);
  ["cCategory", "cCountry", "cBoard", "cSort"].forEach((id) => { $(id).value = f[{ cCategory: "category", cCountry: "country", cBoard: "board", cSort: "sort" }[id]]; });
  ["cCategory", "cCountry", "cBoard"].forEach((id) => $(id).classList.toggle("active", !!$(id).value));
  const count = new Map(), fresh = new Map();
  for (const j of S.bySector[S.sector]) {
    count.set(j.company_id, (count.get(j.company_id) || 0) + 1);
    if (j._new) fresh.set(j.company_id, (fresh.get(j.company_id) || 0) + 1);
  }
  const items = sectorCompanies().filter((c) => (!f.category || catOf(c) === f.category) && (!f.country || c.country === f.country)
    && (!f.board || boardState(c) === f.board)
    && (!q || norm(`${c.name} ${(c.aliases || []).join(" ")} ${c.city || ""} ${countryName(c.country)} ${c.parent || ""}`).includes(q)));
  const by = {
    roles: (a, b) => (count.get(b.id) || 0) - (count.get(a.id) || 0) || a.name.localeCompare(b.name),
    new: (a, b) => (fresh.get(b.id) || 0) - (fresh.get(a.id) || 0) || (count.get(b.id) || 0) - (count.get(a.id) || 0),
    name: (a, b) => a.name.localeCompare(b.name),
    founded_new: (a, b) => (b.founded || -1e9) - (a.founded || -1e9) || a.name.localeCompare(b.name),
    added: (a, b) => String(b.added_at || "").localeCompare(String(a.added_at || "")) || a.name.localeCompare(b.name),
  };
  items.sort(by[f.sort] || by.roles);
  $("companiesTitle").textContent = `${sc().label}: companies`;
  $("companiesCount").textContent = `${plural(items.length, "company", "companies")}, ${plural(items.filter((c) => count.get(c.id)).length, "hiring now", "hiring now")}`;
  const stateText = { ats: ["ok", "Roles read daily"], ats_pending: ["wait", "Board found, being checked"], page: ["", "Careers page only"], none: ["", "No careers page found yet"] };
  const unchecked = ["", "Careers page not checked yet"];
  $("companiesGrid").innerHTML = items.length ? items.map((c) => {
    const n = count.get(c.id) || 0, nf = fresh.get(c.id) || 0, cat = catInfo(catOf(c));
    const state = boardState(c);
    const [cls, label] = state === "none" && !c.careers_checked_at ? unchecked : stateText[state];
    const site = safeUrl(c.website), careers = safeUrl(c.careers_url);
    return `<article class="co" style="--c:${cat.color}">
      <h3>${esc(c.name)}${isNewCompany(c) ? `<span class="tag-new">New</span>` : ""}</h3>
      <p class="meta">${esc(cat.label)}, ${esc(where(c))}${c.founded ? `, founded ${esc(c.founded)}` : ""}</p>
      ${n ? `<div class="n">${fmt(n)}${nf ? `<small>+${nf}</small>` : ""}</div>` : ""}
      <p class="board-state ${cls}"><i></i>${label}${accepted(c).length ? `: ${esc([...new Set(accepted(c).map((b) => atsLabel(b.type)))].join(", "))}` : ""}</p>
      <footer><button data-dossier="${esc(c.id)}">Dossier</button>
        ${typeof c.lat === "number" ? `<button data-globe="${esc(c.id)}">Globe</button>` : ""}
        ${site ? `<a href="${esc(site)}" target="_blank" rel="noopener">Website</a>` : ""}
        ${careers ? `<a href="${esc(careers)}" target="_blank" rel="noopener">Careers</a>` : ""}</footer>
    </article>`;
  }).join("") : `<p class="empty">No company matches these filters.</p>`;
}

/* ================================================================== jobs view */
async function ensureRejected() {
  if (S.rejected) return;
  const list = await getJSON("data/jobs_rejected.json", []);
  S.rejected = list.filter((j) => S.byId.has(j.company_id)).map((j) => Object.assign(j, { _c: S.byId.get(j.company_id), sectors: Object.keys(S.byId.get(j.company_id).sectors) }));
}

function jobsBase() {
  const b = S.jb;
  if (b.status === "closed") return S.closedBySector[S.sector];
  if (b.status === "rejected") return (S.rejected || []).filter((j) => j.sectors.includes(S.sector));
  return S.bySector[S.sector];
}

function jobPasses(j, skipDesk = false) {
  const b = S.jb;
  if (!skipDesk && b.desk && j.family !== b.desk) return false;
  if (b.company && j.company_id !== b.company) return false;
  if (b.city && !(j.cities || []).includes(b.city)) return false;
  if (b.level && j.seniority !== b.level) return false;
  if (b.mode && j.remote !== b.mode) return false;
  if (b.onlyNew && !j._new) return false;
  if (b.core && !sc().core_families.includes(j.family)) return false;
  if (b.q && !jobText(j).includes(norm(b.q))) return false;
  return true;
}

function buildJobFilters(base) {
  $("jLevel").innerHTML = `<option value="">Any level</option>` + Object.entries(S.cfg.seniority).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
  const cities = new Map();
  for (const j of base) for (const k of j.cities || []) cities.set(k, (cities.get(k) || 0) + 1);
  const list = [...cities.entries()].sort((a, b) => b[1] - a[1]).slice(0, 120);
  if (S.jb.city && !cities.has(S.jb.city)) list.unshift([S.jb.city, 0]);
  $("jCity").innerHTML = `<option value="">Any city</option>` + list.map(([k, n]) => `<option value="${esc(k)}">${esc(cityLine(k))} (${fmt(n)})</option>`).join("");
}

async function renderJobs() {
  const b = S.jb;
  if (b.status === "rejected") await ensureRejected();
  document.querySelectorAll(".tab").forEach((t) => t.setAttribute("aria-selected", String(t.dataset.status === b.status)));
  const base = jobsBase();
  buildJobFilters(base);
  $("jLevel").value = b.level; $("jCity").value = b.city; $("jMode").value = b.mode;
  $("jNew").checked = b.onlyNew; $("jCore").checked = b.core;
  ["jLevel", "jCity", "jMode"].forEach((id) => $(id).classList.toggle("active", !!$(id).value));
  $("jNew").closest("label").hidden = b.status !== "open";
  const fams = new Map();
  for (const j of base) if (jobPasses(j, true)) fams.set(j.family, (fams.get(j.family) || 0) + 1);
  $("jDesks").innerHTML = `<button class="chip" data-desk="" aria-pressed="${!b.desk}">All desks</button>` +
    [...fams.entries()].sort((x, y) => y[1] - x[1]).map(([f, n]) => `<button class="chip" data-desk="${esc(f)}" aria-pressed="${b.desk === f}">${esc(famLabel(f))}<em>${fmt(n)}</em></button>`).join("");
  const scope = [];
  if (b.company) scope.push(`company <b>${esc(S.byId.get(b.company)?.name || b.company)}</b> <button class="link" data-clear="company">clear</button>`);
  if (b.city) scope.push(`city <b>${esc(cityLine(b.city))}</b> <button class="link" data-clear="city">clear</button>`);
  $("jScope").hidden = !scope.length;
  $("jScope").innerHTML = scope.length ? `Showing ${scope.join(" and ")}` : "";

  const key = { open: (j) => Date.parse(j.first_seen_at), closed: (j) => Date.parse(j.closed_at), rejected: (j) => Date.parse(j.rejected_at) }[b.status];
  const rows = base.filter((j) => jobPasses(j)).sort((x, y) => (b.status === "open" ? (y._new - x._new) : 0) || key(y) - key(x)
    || (x._c?.name || "").localeCompare(y._c?.name || "") || x.title.localeCompare(y.title));
  const label = { open: "open role", closed: "role closed in the last 60 days", rejected: "role rejected in the last 60 days" }[b.status];
  const labels = { open: "open roles", closed: "roles closed in the last 60 days", rejected: "roles rejected in the last 60 days" }[b.status];
  $("jobsTitle").textContent = `${sc().label}: roles`;
  $("jobsCount").textContent = rows.length === 1 ? `1 ${label}` : `${fmt(rows.length)} ${labels}`;
  $("jobsList").innerHTML = rows.length ? rows.slice(0, b.shown).map(rowHtml).join("") : `<li class="empty">${emptyJobs()}</li>`;
  $("jMore").hidden = rows.length <= b.shown;
}

function emptyJobs() {
  const b = S.jb;
  if (!S.jobs.length && b.status === "open") return "Roles appear after the first daily reading of the job boards.";
  if (b.status === "rejected") return "No rejected roles here. Roles are rejected when a diversified employer posts them outside the sector.";
  if (b.status === "closed") return "No role closed in the last 60 days matches these filters.";
  return "No role matches these filters. Remove one to see more.";
}

function rowHtml(j) {
  const c = j._c || {};
  const url = safeUrl(j.url);
  const mode = j.remote === "remote" ? "Remote" : j.remote === "hybrid" ? "Hybrid" : "";
  const place = j.cities?.length ? j.cities.map(cityName).join(", ") : j.location;
  const when = j.closed_at ? `closed ${ago(j.closed_at)}` : j.rejected_at ? `rejected ${ago(j.rejected_at)}` : `seen ${ago(j.first_seen_at)}`;
  return `<li class="row ${j.closed_at ? "closed" : ""}">
    <div><a class="title" href="${esc(url || "#")}" target="_blank" rel="noopener">${esc(j.title)}</a>${j._new ? `<span class="flag-new">New</span>` : ""}
      <div class="meta"><button class="co-link" data-dossier="${esc(c.id)}" style="--c:${c.sectors ? colorOf(c) : "#8aa9bb"}">${esc(c.name || "")}</button>
        ${place ? `<span>${esc(place)}</span>` : ""}${mode ? `<span>${mode}</span>` : ""}
        <span class="tags"><span class="fam">${esc(famLabel(j.family))}</span>${levelLabel(j.seniority) ? `<span>${esc(levelLabel(j.seniority))}</span>` : ""}</span></div>
      ${j.reason ? `<div class="reason">Rejected: ${esc(j.reason)}</div>` : ""}</div>
    <div class="when">${esc(when)}</div>
  </li>`;
}

/* ================================================================== dossier */
function openDossier(c) {
  if (!inSector(c)) setSector(Object.keys(c.sectors)[0], { push: false, fly: false });
  const jobs = jobsOf(c).sort((x, y) => (y._new - x._new) || Date.parse(y.first_seen_at) - Date.parse(x.first_seen_at));
  const closed = S.closedBySector[S.sector].filter((j) => j.company_id === c.id);
  const cat = catInfo(catOf(c));
  const other = Object.keys(c.sectors).filter((s) => s !== S.sector).map((s) => S.cfg.sectors[s].label);
  const facts = [
    ["Category", cat.label], ["Headquarters", where(c)], ["Founded", c.founded], ["Ownership", c.ownership],
    ["Employees", c.employees ? `${fmt(c.employees)}${c.employees_as_of ? ` (${c.employees_as_of})` : ""}` : null],
    ["Parent", c.parent], ["Style", c.style], ["Member of", (c.memberships || []).join(", ")], ["Also in", other.join(", ")],
  ].filter(([, v]) => v);
  const boardsHtml = [
    ...accepted(c).map((b) => `<li class="ok"><b>${esc(atsLabel(b.type))}</b> read daily<small>${esc(b.why || "")}</small></li>`),
    ...pendingBoards(c).map((b) => `<li class="wait"><b>${esc(atsLabel(b.type))}</b> being checked<small>${esc(b.pending_why || "Judged on its postings at the next run.")}</small></li>`),
    ...(c.ats_rejected || []).map((r) => `<li class="no"><b>${esc(atsLabel(r.type))} ${esc(r.token)}</b> rejected<small>${esc(r.reason || "")}</small></li>`),
  ].join("");
  const sources = (c.sources || []).map((k) => S.sources[k]).filter(Boolean);
  const links = [["Website", c.website], ["Careers page", c.careers_url], ["Wikipedia", c.wikipedia ? `https://en.wikipedia.org/wiki/${encodeURIComponent(c.wikipedia)}` : null]]
    .filter(([, u]) => safeUrl(u));
  $("profileBody").innerHTML = `
    <div class="lock"><span>Dossier</span></div>
    <h2 id="profileTitle" class="target-name">${esc(c.name)}${isNewCompany(c) ? `<span class="tag-new">New</span>` : ""}</h2>
    <div class="coords">${esc(where(c))}</div>
    <span class="badge" style="--c:${cat.color}">${esc(cat.label)}</span>
    ${c.description ? `<p class="desc">${esc(c.description[0].toUpperCase() + c.description.slice(1))}.</p>` : ""}
    <div class="actions">${links.map(([l, u]) => `<a class="ghost" href="${esc(u)}" target="_blank" rel="noopener">${l}</a>`).join("")}
      ${typeof c.lat === "number" ? `<button class="ghost" data-globe="${esc(c.id)}">Show on the globe</button>` : ""}</div>
    <div class="dossier">
      <div>
        <h3 class="sub-title">Open roles, ${fmt(jobs.length)}</h3>
        ${jobs.length ? `<ul class="mini">${jobs.slice(0, 60).map((j) => `<li><a href="${esc(safeUrl(j.url) || "#")}" target="_blank" rel="noopener">${esc(j.title)}</a>
          <em class="${j._new ? "new" : ""}">${esc(j.cities?.length ? cityName(j.cities[0]) : j.location || "")}</em></li>`).join("")}</ul>
          ${jobs.length > 60 ? `<button class="link" data-company-jobs="${esc(c.id)}">See all ${fmt(jobs.length)} roles</button>` : ""}`
          : `<p class="note">${esc(boardLine(c))}</p>`}
        ${closed.length ? `<h3 class="sub-title">Closed in the last 60 days, ${fmt(closed.length)}</h3>
          <ul class="mini">${closed.slice(0, 20).map((j) => `<li><span>${esc(j.title)}</span><em>${esc(ago(j.closed_at))}</em></li>`).join("")}</ul>` : ""}
      </div>
      <aside>
        <h3 class="sub-title">Key facts</h3>
        <dl class="facts">${facts.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>
        <h3 class="sub-title">Job boards</h3>
        ${boardsHtml ? `<ul class="boards-list">${boardsHtml}</ul>` : `<p class="note">${esc(boardLine(c))}</p>`}
        ${sources.length ? `<h3 class="sub-title">Sources</h3><ul class="mini">${sources.map((s) => `<li>${s.url ? `<a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.label)}</a>` : esc(s.label)}</li>`).join("")}</ul>` : ""}
      </aside>
    </div>`;
  const dlg = $("profile");
  if (!dlg.open) dlg.showModal();
  renderLoop();
  $("profileBody").scrollTop = 0;
  $("profileBody").focus();
}

/* ================================================================== about */
function openAbout() {
  const run = lastRun("jobs");
  const rows = Object.keys(S.cfg.sectors).map((s) => {
    const comps = S.companies.filter((c) => c.sectors[s]);
    return `<tr><td>${esc(S.cfg.sectors[s].label)}</td><td>${fmt(comps.length)}</td><td>${fmt(comps.filter((c) => accepted(c).length).length)}</td><td>${fmt(S.bySector[s].length)}</td></tr>`;
  }).join("");
  const src = Object.values(S.sources).filter((s) => s.url);
  $("aboutBody").innerHTML = `
    <h2 id="aboutTitle">How FinRadar works</h2>
    <p>Each stick on the globe is a city; its height is the number of open roles there in the selected sector. Amber rings mark cities with roles first seen in the last 72 hours, and the moving arcs link companies to the cities where they hire.</p>
    <h3>Companies</h3>
    <p>The companies come from public lists: Wikipedia's lists of investment banks and boutique banks, the Kadoa and Northwestern FinTech lists of quant firms, the FIA principal-trader associations and a directory of energy and commodity traders, plus well-known employers added by hand. The lists are read again every week and companies that are new on them are added and tagged New for 30 days.</p>
    <h3>Job boards</h3>
    <p>Every week each company's careers page is followed to the job boards it uses: Greenhouse, Lever, Ashby, Workable, Personio, Recruitee, SmartRecruiters, BambooHR, Breezy, Workday, Oracle Recruiting or Eightfold. When a careers page shows none, the Greenhouse, Ashby and Lever APIs are queried directly. However it was found, a board is accepted only if its postings name the company (full name or website domain) and are about the sector. A board that fails goes into the company's rejected boards and is never tried again.</p>
    <h3>Roles</h3>
    <p>Every morning the roles are downloaded from the accepted boards and compared with the day before: new roles are flagged for 72 hours, closed roles stay listed for 60 days. At diversified employers (global banks, oil majors, asset managers) only roles of the sector are kept; the others are listed as rejected, with the reason, for 60 days.</p>
    <table><thead><tr><th>Sector</th><th>Companies</th><th>Read daily</th><th>Open roles</th></tr></thead><tbody>${rows}</tbody></table>
    <p class="fine">${run ? `Last reading ${esc(ago(run.at))}: ${fmt(run.boards_ok)} of ${fmt(run.boards_checked)} boards published, ${fmt(run.jobs_new)} new and ${fmt(run.jobs_closed)} closed roles.` : "The job boards have not been read yet."}</p>
    <h3>Sources</h3>
    <ul>${src.map((s) => `<li><a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.label)}</a></li>`).join("")}
      <li><a href="https://www.wikidata.org" target="_blank" rel="noopener">Wikidata</a> for founding years, headquarters and sizes</li></ul>
    <p class="fine">Geocoding © <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a>. Country shapes from Natural Earth. Built after <a href="https://ettomagni.github.io/neuroradar/" target="_blank" rel="noopener">NeuroRadar</a>. Every role links to the company's own posting.</p>`;
  $("about").showModal();
  renderLoop();
  $("aboutBody").focus();
}

/* ================================================================== boot and clock */
function boot() {
  const body = document.body;
  let seen = false;
  try { seen = sessionStorage.getItem("finradar.booted") === "1"; sessionStorage.setItem("finradar.booted", "1"); } catch { /* storage blocked */ }
  if (reduceMotion || seen) { body.classList.remove("booting"); flyTo(sc().pov, reduceMotion ? 0 : 1200); resetIdle(); return; }
  const read = S.companies.filter((c) => accepted(c).length).length;
  const lines = [
    "FINRADAR // live hiring radar",
    `> companies tracked .............. ${fmt(S.companies.length)}`,
    `> job boards read daily .......... ${fmt(read)}`,
    `> open roles indexed ............. ${fmt(S.jobs.length)}`,
    `> cities located ................. ${fmt(Object.keys(S.cityTable).length)}`,
    `> sector locked: <b>${esc(sc().label.toUpperCase())}</b>`,
  ];
  const log = $("bootLog");
  let i = 0;
  const done = () => { body.classList.remove("booting"); flyTo(sc().pov, 1600); resetIdle(); };
  const next = () => {
    if (i >= lines.length) { setTimeout(done, 160); return; }
    log.innerHTML += (i ? "\n" : "") + lines[i++];
    setTimeout(next, 75);
  };
  next();
  const skip = () => { if (body.classList.contains("booting")) { i = lines.length; done(); } };
  window.addEventListener("pointerdown", skip, { once: true });
  window.addEventListener("keydown", skip, { once: true });
}

function tick() {
  const d = new Date();
  $("clock").textContent = d.toISOString().slice(11, 19);
}

/* ================================================================== events */
function bindEvents() {
  document.querySelectorAll(".sector").forEach((b) => b.addEventListener("click", () => setSector(b.dataset.sector)));
  document.querySelectorAll(".view[data-view]").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));
  $("openAbout").addEventListener("click", openAbout);
  document.querySelectorAll("dialog [data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));
  document.querySelectorAll("dialog").forEach((d) => {
    d.addEventListener("click", (e) => { if (e.target === d) d.close(); });
    d.addEventListener("close", renderLoop);
  });

  let t = null;
  $("q").addEventListener("input", (e) => {
    clearTimeout(t);
    t = setTimeout(() => { S.q = e.target.value; refresh(); }, 160);
  });
  $("desks").addEventListener("click", (e) => {
    const b = e.target.closest("[data-desk]");
    if (!b) return;
    S.desk = S.desk === b.dataset.desk ? "" : b.dataset.desk;
    refresh();
  });
  $("clearDesk").addEventListener("click", () => { S.desk = ""; refresh(); });
  $("topCities").addEventListener("click", (e) => { const b = e.target.closest("[data-city]"); if (b) targetCity(b.dataset.city, true); });
  $("toggleReadout").addEventListener("click", () => {
    const el = $("readout");
    el.classList.toggle("collapsed");
    $("toggleReadout").setAttribute("aria-expanded", String(!el.classList.contains("collapsed")));
  });

  // shared actions on buttons rendered inside panels, boards and the dossier
  document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-untarget],[data-city],[data-company],[data-dossier],[data-company-jobs],[data-city-jobs],[data-globe],[data-clear]");
    if (!el || el.closest("#topCities")) return;
    const d = el.dataset;
    if ("untarget" in d) return untarget();
    if (d.cityJobs) { Object.assign(S.jb, { city: d.cityJobs, company: "", status: "open", shown: PAGE }); return setView("jobs"); }
    if (d.companyJobs) {
      $("profile").open && $("profile").close();
      Object.assign(S.jb, { company: d.companyJobs, city: "", status: "open", shown: PAGE });
      return setView("jobs");
    }
    if (d.globe) {
      $("profile").open && $("profile").close();
      setView("globe");
      return targetCompany(S.byId.get(d.globe), true);
    }
    if (d.dossier) return openDossier(S.byId.get(d.dossier));
    if (d.company) return targetCompany(S.byId.get(d.company), true);
    if (d.city) return targetCity(d.city, true);
    if (d.clear) { S.jb[d.clear] = ""; S.jb.shown = PAGE; return renderJobs(); }
  });

  // companies
  $("cSearch").addEventListener("input", (e) => { S.comp.q = e.target.value; renderCompanies(); });
  for (const [id, k] of [["cCategory", "category"], ["cCountry", "country"], ["cBoard", "board"], ["cSort", "sort"]]) {
    $(id).addEventListener("change", (e) => { S.comp[k] = e.target.value; renderCompanies(); });
  }
  $("cReset").addEventListener("click", () => {
    Object.assign(S.comp, { q: "", category: "", country: "", board: "", sort: "roles" });
    $("cSearch").value = "";
    renderCompanies();
  });

  // jobs
  document.querySelectorAll(".tab").forEach((tb) => tb.addEventListener("click", () => {
    Object.assign(S.jb, { status: tb.dataset.status, shown: PAGE });
    renderJobs();
  }));
  let tj = null;
  $("jSearch").addEventListener("input", (e) => {
    clearTimeout(tj);
    tj = setTimeout(() => { S.jb.q = e.target.value.trim(); S.jb.shown = PAGE; renderJobs(); }, 140);
  });
  for (const [id, k] of [["jLevel", "level"], ["jCity", "city"], ["jMode", "mode"]]) {
    $(id).addEventListener("change", (e) => { S.jb[k] = e.target.value; S.jb.shown = PAGE; renderJobs(); });
  }
  for (const [id, k] of [["jNew", "onlyNew"], ["jCore", "core"]]) {
    $(id).addEventListener("change", (e) => { S.jb[k] = e.target.checked; S.jb.shown = PAGE; renderJobs(); });
  }
  $("jDesks").addEventListener("click", (e) => {
    const b = e.target.closest("[data-desk]");
    if (!b) return;
    S.jb.desk = S.jb.desk === b.dataset.desk ? "" : b.dataset.desk;
    S.jb.shown = PAGE;
    renderJobs();
  });
  $("jMore").addEventListener("click", () => { S.jb.shown += PAGE; renderJobs(); });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || document.querySelector("dialog[open]")) return;
    if (S.view !== "globe") setView("globe");
    else if (S.target) untarget();
  });
  ["pointerdown", "wheel", "keydown", "touchstart"].forEach((ev) => window.addEventListener(ev, resetIdle, { passive: true }));
  window.addEventListener("hashchange", () => route(parseHash()));
}

init().catch((err) => {
  console.error(err);
  document.body.classList.remove("booting");
  $("updated").textContent = "The data could not be loaded. Serve the folder over HTTP (python3 -m http.server), not from file://.";
});
