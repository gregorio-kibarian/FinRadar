/* FinRadar: a globe, a companies dashboard and a jobs board for three finance
   sectors (investment banking, quant, commodities). Static site: everything
   comes from config/*.json and data/*.json, refreshed daily by GitHub Actions. */

const NEW_WINDOW_H = 72;          // a role counts as "new" for 3 days after it is first seen
const CLOSED_WINDOW_D = 14;       // "recently closed" roles shown on demand
const PAGE = 200;                 // jobs rendered per "show more"
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (ch) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
const safeUrl = (u) => (typeof u === "string" && /^https?:\/\//i.test(u) ? u : null);
const plural = (n, w, p) => `${n.toLocaleString("en-US")} ${n === 1 ? w : (p || w + "s")}`;
const norm = (s) => String(s || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase();

const state = {
  cfg: null, geo: null, sources: {}, runs: [],
  companies: [], byId: new Map(), jobs: [], closed: [],
  jobsBy: {}, closedBy: {}, countryStats: new Map(),
  sector: "ib", view: "globe", selected: null, selectedCountry: "", hoverCountry: null,
  globeF: { query: "", active: new Set(), country: "", hiring: false },
  dash: { query: "", category: "", country: "", coverage: "", sort: "name", hiring: false },
  board: { query: "", family: "", seniority: "", country: "", mode: "", onlyNew: false, core: false,
           closed: false, company: "", shown: PAGE },
};
let globe = null;
let countriesGeo = [];

/* ============================================================ loading */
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
  const [cfg, geo, sources, companies, jobs, closed, runs, countries] = await Promise.all([
    getJSON("config/sectors.json"), getJSON("config/geo.json"), getJSON("config/sources.json", { sources: {} }),
    getJSON("data/companies.json"), getJSON("data/jobs.json", []), getJSON("data/jobs_closed.json", []),
    getJSON("data/runs.json", []), getJSON("data/countries.geojson", { features: [] }),
  ]);
  state.cfg = cfg; state.geo = geo; state.sources = sources.sources || {}; state.runs = runs;
  state.companies = companies.filter((c) => c.sectors && Object.keys(c.sectors).length);
  state.companies.forEach((c) => state.byId.set(c.id, c));
  state.jobs = jobs.filter((j) => state.byId.has(j.company_id));
  const cutoff = Date.now() - CLOSED_WINDOW_D * 864e5;
  state.closed = closed.filter((j) => state.byId.has(j.company_id) && Date.parse(j.closed_at) >= cutoff);
  countriesGeo = countries.features || [];
  indexJobs();

  const saved = (() => { try { return localStorage.getItem("finradar.sector"); } catch { return null; } })();
  const fromHash = parseHash();
  setSector(fromHash.sector || (saved in cfg.sectors ? saved : "ib"), { fly: false, push: false });
  bindEvents();
  buildGlobe();
  applySector(false);
  routeFromHash(fromHash);
}

function indexJobs() {
  const byKey = (list) => {
    const out = {};
    for (const s of Object.keys(state.cfg.sectors)) out[s] = new Map();
    for (const j of list) {
      for (const s of j.sectors || []) {
        if (!out[s]) continue;
        if (!out[s].has(j.company_id)) out[s].set(j.company_id, []);
        out[s].get(j.company_id).push(j);
      }
    }
    return out;
  };
  for (const j of state.jobs.concat(state.closed)) j._cc = jobCountry(j.location);
  state.jobsBy = byKey(state.jobs);
  state.closedBy = byKey(state.closed);
}

/* ============================================================ helpers */
const sectorCfg = () => state.cfg.sectors[state.sector];
const inSector = (c) => !!(c.sectors && c.sectors[state.sector]);
const catOf = (c) => c.sectors[state.sector];
const catInfo = (key) => sectorCfg().categories[key] || { label: key, color: "#b9c2cc" };
const colorOf = (c) => catInfo(catOf(c)).color;
const jobsOf = (c) => state.jobsBy[state.sector].get(c.id) || [];
const closedOf = (c) => state.closedBy[state.sector].get(c.id) || [];
const isNew = (j) => !j.baseline && (Date.now() - Date.parse(j.first_seen_at)) / 36e5 < NEW_WINDOW_H;
const hasNew = (c) => jobsOf(c).some(isNew);
const countryName = (cc) => (state.geo.countries[cc] || {}).name || cc || "";
const sectorCompanies = () => state.companies.filter(inSector);
const isNewCompany = (c) => c.added_at && Date.now() - Date.parse(c.added_at) < 30 * 864e5;

function where(c) {
  const city = c.city || c.approx_city;
  const cc = c.country || c.approx_country;
  return [city, countryName(cc)].filter(Boolean).join(", ") || "Location not known yet";
}

function relTime(iso) {
  if (!iso) return "";
  const d = (Date.now() - Date.parse(iso)) / 864e5;
  if (d < 1 / 24) return "just now";
  if (d < 1) return `${Math.max(1, Math.round(d * 24))} h ago`;
  if (d < 2) return "yesterday";
  if (d < 45) return `${Math.floor(d)} days ago`;
  return new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

function familyLabel(f) { return state.cfg.families[f] || f; }
function seniorityLabel(s) { return state.cfg.seniority[s] || ""; }

/* job location -> ISO3, from city names, country names and US state codes */
let _locIndex = null;
const US_STATES = new Set("AL AK AZ AR CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split(" "));
function locIndex() {
  if (_locIndex) return _locIndex;
  const idx = new Map();
  for (const key of Object.keys(state.geo.cities)) {
    const [city, cc] = key.split("|");
    if (!idx.has(norm(city))) idx.set(norm(city), cc);
  }
  for (const [cc, c] of Object.entries(state.geo.countries)) idx.set(norm(c.name), cc);
  const extra = {
    "usa": "USA", "us": "USA", "u.s.": "USA", "u.s.a.": "USA", "united states of america": "USA", "nyc": "USA",
    "new york city": "USA", "san francisco bay area": "USA", "uk": "GBR", "u.k.": "GBR", "great britain": "GBR",
    "england": "GBR", "scotland": "GBR", "wales": "GBR", "hong kong sar": "HKG", "uae": "ARE", "emirates": "ARE",
    "abu dhabi": "ARE", "the netherlands": "NLD", "holland": "NLD", "deutschland": "DEU", "schweiz": "CHE",
    "suisse": "CHE", "zug": "CHE", "chicago": "USA", "houston": "USA", "austin": "USA", "dallas": "USA",
    "boston": "USA", "miami": "USA", "seattle": "USA", "jersey city": "USA", "toronto": "CAN", "montreal": "CAN",
    "calgary": "CAN", "vancouver": "CAN", "dublin": "IRL", "edinburgh": "GBR", "glasgow": "GBR", "bangalore": "IND",
    "bengaluru": "IND", "hyderabad": "IND", "pune": "IND", "chennai": "IND", "gurgaon": "IND", "warsaw": "POL",
    "krakow": "POL", "budapest": "HUN", "bucharest": "ROU", "lisbon": "PRT", "barcelona": "ESP", "munich": "DEU",
    "berlin": "DEU", "copenhagen": "DNK", "luxembourg": "LUX", "shenzhen": "CHN", "taipei": "TWN", "seoul": "KOR",
    "melbourne": "AUS", "brisbane": "AUS", "perth": "AUS", "auckland": "NZL", "mexico city": "MEX",
  };
  for (const [k, v] of Object.entries(extra)) if (!idx.has(k)) idx.set(k, v);
  _locIndex = idx;
  return idx;
}
function jobCountry(loc) {
  if (!loc) return "";
  const idx = locIndex();
  const parts = String(loc).split(/[,;|/()–—-]+/).map((p) => p.trim()).filter(Boolean);
  for (const p of parts) { const cc = idx.get(norm(p)); if (cc) return cc; }
  for (const p of parts) if (US_STATES.has(p)) return "USA";
  return "";
}

/* ============================================================ sector + routing */
function setSector(sector, { fly = true, push = true } = {}) {
  if (!state.cfg.sectors[sector]) sector = "ib";
  state.sector = sector;
  document.body.dataset.sector = sector;
  try { localStorage.setItem("finradar.sector", sector); } catch { /* private mode */ }
  document.querySelectorAll(".sector").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.sector === sector)));
  state.globeF.active = new Set(Object.keys(sectorCfg().categories));
  state.globeF.country = "";
  state.selected = null; state.selectedCountry = "";
  Object.assign(state.dash, { category: "", country: "" });
  Object.assign(state.board, { family: "", company: "", country: "", shown: PAGE });
  computeCountryStats();
  if (globe) applySector(fly);
  if (push) writeHash();
}

function parseHash() {
  const parts = decodeURIComponent(location.hash.replace(/^#\/?/, "")).split("/").filter(Boolean);
  const out = {};
  if (parts[0] && state.cfg && state.cfg.sectors[parts[0]]) out.sector = parts.shift();
  if (["globe", "companies", "jobs"].includes(parts[0])) out.view = parts.shift();
  if (parts[0] === "company" && parts[1]) out.company = parts[1];
  if (parts[0] === "country" && parts[1]) out.country = parts[1];
  return out;
}

function writeHash(extra = "") {
  const h = `#${state.sector}${state.view !== "globe" ? "/" + state.view : ""}${extra}`;
  if (location.hash !== h) history.replaceState(null, "", h);
}

function routeFromHash(h) {
  if (h.sector && h.sector !== state.sector) setSector(h.sector, { push: false });
  setView(h.view || "globe", false);
  if (h.company && state.byId.has(h.company)) {
    const c = state.byId.get(h.company);
    if (!inSector(c)) setSector(Object.keys(c.sectors)[0], { push: false });
    openProfile(c);
  } else if (h.country && state.countryStats.has(h.country)) {
    setView("globe", false);
    selectCountry(h.country, true);
  }
}

/* ============================================================ views */
function setView(view, push = true) {
  state.view = view;
  document.body.dataset.view = view;
  document.querySelectorAll(".view[data-view]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === view)));
  $("dash").hidden = view !== "companies";
  $("jobsView").hidden = view !== "jobs";
  if (view === "companies") renderDash();
  if (view === "jobs") renderJobs();
  if (push) writeHash();
}

function applySector(fly = true) {
  const sc = sectorCfg();
  $("tagline").textContent = sc.tagline;
  $("dashTitle").textContent = `${sc.label}: companies`;
  $("jobsTitle").textContent = `${sc.label}: open roles`;
  renderStats();
  buildChips();
  buildCountrySelect();
  buildDashSelects();
  buildJobSelects();
  $("card").hidden = true;
  if (globe) {
    globe.atmosphereColor(sc.accent);
    refreshPolygons();
  }
  renderGlobe();
  if (fly && globe) {
    globe.controls().autoRotate = false;
    globe.pointOfView(sc.pov, reduceMotion ? 0 : 1400);
  }
  if (state.view === "companies") renderDash();
  if (state.view === "jobs") renderJobs();
}

function renderStats() {
  const comps = sectorCompanies();
  const roles = comps.reduce((s, c) => s + jobsOf(c).length, 0);
  const fresh = comps.reduce((s, c) => s + jobsOf(c).filter(isNew).length, 0);
  const countries = new Set(comps.map((c) => c.country).filter(Boolean)).size;
  const lastJobs = [...state.runs].reverse().find((r) => r.kind === "jobs");
  const updated = lastJobs ? `Roles updated ${relTime(lastJobs.at)}.` : "Roles not fetched yet.";
  $("stats").textContent = `${plural(comps.length, "company", "companies")} in ${plural(countries, "country", "countries")}, ` +
    `${plural(roles, "open role")}${fresh ? `, ${fresh.toLocaleString("en-US")} new in the last 3 days` : ""}. ${updated}`;
  $("nCompanies").textContent = comps.length;
  $("nJobs").textContent = roles.toLocaleString("en-US");
}

/* ============================================================ globe */
function computeCountryStats() {
  state.countryStats = new Map();
  for (const c of sectorCompanies()) {
    if (!c.country) continue;
    const s = state.countryStats.get(c.country) || { n: 0, roles: 0, byCat: {}, ids: [] };
    s.n += 1;
    s.roles += jobsOf(c).length;
    s.byCat[catOf(c)] = (s.byCat[catOf(c)] || 0) + 1;
    s.ids.push(c.id);
    state.countryStats.set(c.country, s);
  }
}
const statsOfFeat = (f) => state.countryStats.get(f.properties.a3) || null;

function hexA(hex, a) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a.toFixed(3)})`;
}

function capColor(f) {
  const s = statsOfFeat(f);
  const sel = f.properties.a3 === state.selectedCountry;
  if (!s) return f === state.hoverCountry ? "rgba(238,231,217,0.10)" : "rgba(238,231,217,0.045)";
  const t = Math.min(1, Math.log(1 + s.n) / Math.log(60));
  return hexA(sectorCfg().accent, 0.10 + t * 0.34 + (f === state.hoverCountry ? 0.12 : 0) + (sel ? 0.16 : 0));
}

function buildGlobe() {
  if (typeof Globe !== "function") {
    $("globe").innerHTML = `<p class="globe-missing">The globe library did not load. The Companies and Jobs views still work.</p>`;
    return;
  }
  globe = Globe({ animateIn: !reduceMotion })($("globe"))
    .backgroundColor("rgba(0,0,0,0)")
    .showGraticules(true)
    .atmosphereColor(sectorCfg().accent)
    .atmosphereAltitude(0.15)
    .polygonsData(countriesGeo)
    .polygonAltitude((f) => (f === state.hoverCountry && statsOfFeat(f) ? 0.012 : 0.005))
    .polygonCapColor(capColor)
    .polygonSideColor(() => "rgba(238,231,217,0.04)")
    .polygonStrokeColor((f) => (f.properties.a3 === state.selectedCountry ? "#eee7d9" : "rgba(238,231,217,0.22)"))
    .polygonsTransitionDuration(200)
    .polygonLabel((f) => {
      const s = statsOfFeat(f);
      const name = countryName(f.properties.a3) || f.properties.name;
      if (!s) return `<div class="tt"><b>${esc(name)}</b><span>No ${esc(sectorCfg().short)} companies tracked here</span></div>`;
      return `<div class="tt"><b>${esc(name)}</b><span>${plural(s.n, "company", "companies")}, ${plural(s.roles, "open role")}</span>
        <span class="hot">Click to see them</span></div>`;
    })
    .onPolygonHover((f) => {
      state.hoverCountry = f || null;
      globe.polygonAltitude(globe.polygonAltitude()).polygonCapColor(globe.polygonCapColor());
      $("globe").style.cursor = f && statsOfFeat(f) ? "pointer" : "";
    })
    .onPolygonClick((f) => { if (statsOfFeat(f)) selectCountry(f.properties.a3, true); })
    .pointLat("lat").pointLng("lng")
    .pointColor((c) => colorOf(c))
    .pointAltitude((c) => 0.012 + Math.min(jobsOf(c).length, 60) * 0.0035 + (state.selected === c ? 0.04 : 0))
    .pointRadius((c) => (state.selected === c ? 0.36 : 0.22))
    .pointResolution(12)
    .pointsTransitionDuration(250)
    .pointLabel((c) => {
      const n = jobsOf(c).length;
      const fresh = jobsOf(c).filter(isNew).length;
      return `<div class="tt"><b>${esc(c.name)}</b><span>${esc(catInfo(catOf(c)).label)}, ${esc(where(c))}</span>
        <span class="${n ? "hot" : ""}">${n ? plural(n, "open role") : "No roles read yet"}${fresh ? `, ${fresh} new` : ""}</span></div>`;
    })
    .onPointClick((c) => selectCompany(c, true))
    .ringLat("lat").ringLng("lng")
    .ringColor((c) => (t) => hexA(c === state.selected ? "#eee7d9" : sectorCfg().accent, 1 - t))
    .ringMaxRadius(2.6).ringPropagationSpeed(2.2).ringRepeatPeriod(1200);

  const mat = globe.globeMaterial && globe.globeMaterial();
  if (mat && mat.color) {
    mat.color.set("#0f2336");
    if (mat.emissive) mat.emissive.set("#071321");
    if ("shininess" in mat) mat.shininess = 4;
  }
  const controls = globe.controls();
  controls.autoRotate = !reduceMotion;
  controls.autoRotateSpeed = 0.3;
  ["mousedown", "touchstart", "wheel"].forEach((ev) =>
    $("globe").addEventListener(ev, () => { controls.autoRotate = false; }, { passive: true }));
  globe.pointOfView(sectorCfg().pov, 0);
  const resize = () => globe.width(window.innerWidth).height(window.innerHeight);
  window.addEventListener("resize", resize);
  resize();
}

function refreshPolygons() {
  if (!globe) return;
  globe.polygonCapColor(globe.polygonCapColor()).polygonStrokeColor(globe.polygonStrokeColor());
}

function globeFiltered() {
  const f = state.globeF, q = norm(f.query);
  return sectorCompanies().filter((c) =>
    f.active.has(catOf(c)) &&
    (!f.country || c.country === f.country) &&
    (!f.hiring || jobsOf(c).length) &&
    (!q || searchText(c).includes(q)));
}

function searchText(c) {
  if (!c._search) {
    c._search = norm([c.name, ...(c.aliases || []), c.city, c.approx_city, countryName(c.country), c.parent, c.style,
      ...(c.memberships || []), c.description].filter(Boolean).join(" "));
  }
  return c._search;
}

function renderGlobe() {
  const items = globeFiltered();
  $("globeCount").textContent = `${plural(items.length, "company", "companies")}, ` +
    `${plural(items.reduce((s, c) => s + jobsOf(c).length, 0), "open role")}`;
  document.querySelectorAll("#chips .chip").forEach((ch) =>
    ch.setAttribute("aria-pressed", String(state.globeF.active.has(ch.dataset.cat))));
  $("globeCountry").value = state.globeF.country;
  const sorted = items.slice().sort((a, b) => a.name.localeCompare(b.name));
  $("globeList").innerHTML = sorted.map((c) => {
    const n = jobsOf(c).length;
    return `<li data-id="${esc(c.id)}" aria-selected="${state.selected === c}" style="--c:${colorOf(c)}">
      <span class="dot"></span>
      <div><div class="name">${esc(c.name)}</div><div class="sub">${esc(where(c))}</div></div>
      ${n ? `<span class="count${hasNew(c) ? " new" : ""}" title="Open roles">${n}</span>` : ""}
    </li>`;
  }).join("") || `<li class="empty">No companies match. Clear a filter to see more.</li>`;
  if (!globe) return;
  globe.pointsData(items.filter((c) => typeof c.lat === "number" && typeof c.lng === "number"));
  const rings = items.filter((c) => typeof c.lat === "number" && hasNew(c));
  if (state.selected && items.includes(state.selected) && !rings.includes(state.selected) && typeof state.selected.lat === "number") rings.push(state.selected);
  globe.ringsData(rings);
  refreshPolygons();
}

function buildChips() {
  const counts = {};
  sectorCompanies().forEach((c) => { counts[catOf(c)] = (counts[catOf(c)] || 0) + 1; });
  $("chips").innerHTML = Object.entries(sectorCfg().categories).filter(([k]) => counts[k]).map(([k, v]) =>
    `<button class="chip" data-cat="${k}" aria-pressed="true" style="--c:${v.color}">
      <span class="dot"></span>${esc(v.label)} <span class="n">${counts[k]}</span></button>`).join("");
}

function buildCountrySelect() {
  const list = [...state.countryStats.entries()].sort((a, b) => countryName(a[0]).localeCompare(countryName(b[0])));
  $("globeCountry").innerHTML = `<option value="">All countries</option>` +
    list.map(([cc, s]) => `<option value="${cc}">${esc(countryName(cc))} (${s.n})</option>`).join("");
}

function flyTo(items) {
  if (!globe || !items.length) return;
  const pts = items.filter((c) => typeof c.lat === "number");
  if (!pts.length) return;
  const lat = pts.reduce((s, c) => s + c.lat, 0) / pts.length;
  const lng = pts.reduce((s, c) => s + c.lng, 0) / pts.length;
  const spread = Math.max(...pts.map((c) => Math.abs(c.lat - lat) + Math.abs(c.lng - lng)));
  globe.controls().autoRotate = false;
  globe.pointOfView({ lat, lng, altitude: Math.min(2.2, 0.55 + spread / 22) }, reduceMotion ? 0 : 1100);
}

function selectCountry(cc, fly = false) {
  state.selectedCountry = cc || "";
  state.globeF.country = cc || "";
  state.selected = null;
  renderGlobe();
  if (!cc) { $("card").hidden = true; writeHash(); return; }
  const s = state.countryStats.get(cc);
  const comps = s.ids.map((id) => state.byId.get(id)).sort((a, b) => jobsOf(b).length - jobsOf(a).length || a.name.localeCompare(b.name));
  if (fly) flyTo(comps);
  writeHash(`/country/${cc}`);
  const cities = {};
  comps.forEach((c) => { if (c.city) cities[c.city] = (cities[c.city] || 0) + 1; });
  const topCities = Object.entries(cities).sort((a, b) => b[1] - a[1]).slice(0, 6);
  const card = $("card");
  card.innerHTML = `
    <button class="close" aria-label="Close">✕</button>
    <span class="badge">Country</span>
    <h2>${esc(countryName(cc))}</h2>
    <div class="kpis">
      <div><b>${s.n}</b><span>${s.n === 1 ? "company" : "companies"}</span></div>
      <div><b>${s.roles.toLocaleString("en-US")}</b><span>open roles</span></div>
      <div><b>${comps.filter((c) => jobsOf(c).length).length}</b><span>hiring now</span></div>
    </div>
    <h3>By category</h3>
    <div class="bars">${Object.entries(s.byCat).sort((a, b) => b[1] - a[1]).map(([k, n]) => `
      <div class="bar-row" data-cat="${k}" title="Show only this category">
        <span>${esc(catInfo(k).label)}</span>
        <span class="bar"><span style="width:${(n / s.n) * 100}%;background:${catInfo(k).color}"></span></span>
        <span class="bar-n">${n}</span></div>`).join("")}</div>
    ${topCities.length > 1 ? `<h3>Cities</h3><div class="tags">${topCities.map(([c, n]) => `<span class="tag">${esc(c)}, ${n}</span>`).join("")}</div>` : ""}
    <h3>Companies</h3>
    <ul class="mini">${comps.map((c) => `<li data-id="${esc(c.id)}"><div><div class="name">${esc(c.name)}</div>
      <div class="sub">${esc(catInfo(catOf(c)).label)}${c.city ? ", " + esc(c.city) : ""}</div></div>
      ${jobsOf(c).length ? `<span class="count${hasNew(c) ? " new" : ""}">${jobsOf(c).length}</span>` : ""}</li>`).join("")}</ul>
    <div class="card-actions">
      <button class="ghost small" data-dash>Open in Companies</button>
      <button class="primary" data-jobs>See ${plural(s.roles, "role")}</button>
    </div>`;
  card.hidden = false;
  card.querySelector(".close").addEventListener("click", () => { selectCountry(""); if (globe) globe.pointOfView(sectorCfg().pov, reduceMotion ? 0 : 900); });
  card.querySelector(".mini").addEventListener("click", (e) => { const li = e.target.closest("li[data-id]"); if (li) selectCompany(state.byId.get(li.dataset.id), true); });
  card.querySelector(".bars").addEventListener("click", (e) => {
    const r = e.target.closest("[data-cat]");
    if (r) { state.globeF.active = new Set([r.dataset.cat]); renderGlobe(); }
  });
  card.querySelector("[data-dash]").addEventListener("click", () => { state.dash.country = cc; setView("companies"); });
  card.querySelector("[data-jobs]").addEventListener("click", () => { state.board.country = cc; setView("jobs"); });
}

function selectCompany(c, fly = false) {
  state.selected = c || null;
  if (!c) { $("card").hidden = true; renderGlobe(); writeHash(); return; }
  renderGlobe();
  if (globe) globe.pointAltitude(globe.pointAltitude()).pointRadius(globe.pointRadius());
  if (fly && globe && typeof c.lat === "number") {
    globe.controls().autoRotate = false;
    globe.pointOfView({ lat: c.lat, lng: c.lng, altitude: 0.85 }, reduceMotion ? 0 : 1000);
  }
  const card = $("card");
  card.innerHTML = companyCard(c);
  card.hidden = false;
  card.querySelector(".close").addEventListener("click", () => selectCompany(null));
  card.querySelector("[data-profile]").addEventListener("click", () => openProfile(c));
  card.querySelector("[data-all]")?.addEventListener("click", () => { state.board.company = c.id; setView("jobs"); });
}

/* ============================================================ company rendering */
function boardLink(c) {
  const a = c.ats;
  if (!a || !a.token) return null;
  const t = a.token;
  switch (a.type) {
    case "greenhouse": return t.startsWith("eu:") ? `https://job-boards.eu.greenhouse.io/${t.slice(3)}` : `https://job-boards.greenhouse.io/${t}`;
    case "lever": return t.startsWith("eu:") ? `https://jobs.eu.lever.co/${t.slice(3)}` : `https://jobs.lever.co/${t}`;
    case "ashby": return `https://jobs.ashbyhq.com/${encodeURIComponent(t)}`;
    case "workable": return `https://apply.workable.com/${t}/`;
    case "smartrecruiters": return `https://careers.smartrecruiters.com/${t}`;
    case "recruitee": return `https://${t}.recruitee.com/`;
    case "personio": return `https://${t}.jobs.personio.de/`;
    case "bamboohr": return `https://${t}.bamboohr.com/careers`;
    case "breezy": return `https://${t}.breezy.hr/`;
    case "workday": { const [host, tenant, site] = t.split("|"); return host.includes("myworkdaysite") ? `https://${host}/recruiting/${tenant}/${site}` : `https://${host}/${site}`; }
    case "oracle": { const [host, site] = t.split("|"); return `https://${host}/hcmUI/CandidateExperience/en/sites/${site}/jobs`; }
    case "eightfold": { const [tenant, domain] = t.split("|"); return domain ? `https://${tenant}.eightfold.ai/careers?domain=${domain}` : null; }
    default: return null;
  }
}

const ATS_LABEL = {
  greenhouse: "Greenhouse", lever: "Lever", ashby: "Ashby", workable: "Workable", personio: "Personio",
  recruitee: "Recruitee", smartrecruiters: "SmartRecruiters", bamboohr: "BambooHR", breezy: "Breezy HR",
  workday: "Workday", oracle: "Oracle Recruiting", eightfold: "Eightfold", teamtailor: "Teamtailor", join: "JOIN",
  pinpoint: "Pinpoint", icims: "iCIMS", taleo: "Taleo", successfactors: "SAP SuccessFactors", avature: "Avature",
  jobvite: "Jobvite", oleeo: "Oleeo", hibob: "HiBob", adp: "ADP", applicantpro: "ApplicantPro", jazzhr: "JazzHR",
  recsolu: "Recsolu", brassring: "BrassRing", rippling: "Rippling", webcruiter: "Webcruiter",
};

function coverageText(c) {
  const st = c.careers_status;
  const a = c.ats || {};
  if (st === "ats") return `Roles read every day from ${ATS_LABEL[a.type] || a.type}.`;
  if (st === "ats_unsupported") return `Careers run on ${ATS_LABEL[a.type] || a.type}, which FinRadar cannot read yet: open the careers page.`;
  if (st === "custom_page") return "Roles are on the company's own careers page, which FinRadar does not read yet.";
  if (st === "no_website") return "No website known yet.";
  if (st === "not_found") return "No careers page found on the website yet.";
  if (c.status && c.status !== "active") return "";
  return "Careers page not checked yet: the weekly run will look for it.";
}

function emptyRolesText(c) {
  if (c.careers_status !== "ats" || !c.ats) return coverageText(c);
  const label = ATS_LABEL[c.ats.type] || c.ats.type;
  if (!state.runs.some((r) => r.kind === "jobs")) return `Roles will be read every day from ${label}: the first reading has not run yet.`;
  return `No ${sectorCfg().label.toLowerCase()} roles open on its ${label} board today.`;
}

function linksHtml(c, withProfile) {
  const site = safeUrl(c.website), careers = safeUrl(c.careers_url), board = boardLink(c);
  const wiki = c.wikipedia ? `https://en.wikipedia.org/wiki/${encodeURIComponent(c.wikipedia)}` : null;
  return `<div class="links">
    ${withProfile ? `<button class="primary" data-profile>Full profile</button>` : ""}
    ${site ? `<a href="${esc(site)}" target="_blank" rel="noopener">Website</a>` : ""}
    ${careers ? `<a href="${esc(careers)}" target="_blank" rel="noopener">Careers page</a>` : ""}
    ${board && board !== careers ? `<a href="${esc(board)}" target="_blank" rel="noopener">Job board</a>` : ""}
    ${wiki ? `<a href="${esc(wiki)}" target="_blank" rel="noopener">Wikipedia</a>` : ""}
  </div>`;
}

function tagsHtml(c) {
  const tags = [c.style, ...(c.memberships || []).map((m) => `${m} member`), c.ownership,
    c.founded ? `Founded ${c.founded}` : null].filter(Boolean);
  return tags.length ? `<div class="tags">${tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</div>` : "";
}

function statusNote(c) {
  if (c.status === "acquired") return `<p class="note">Acquired${c.parent ? ` by <b>${esc(c.parent)}</b>` : ""}: look for roles at the parent company.</p>`;
  if (c.status === "merged") return `<p class="note">Part of <b>${esc(c.parent || "another company")}</b>: its roles are listed there.</p>`;
  return "";
}

function locationNote(c) {
  if (c.location_precision === "country") return `<p class="note">Globe position approximated to the country.</p>`;
  if (c.location_precision === "approx") return `<p class="note">Headquarters not known yet: the pin sits in ${esc(c.approx_city)}, where the company lists roles.</p>`;
  if (c.lat == null) return `<p class="note">Not on the globe yet: headquarters unknown.</p>`;
  return "";
}

function roleRow(j, closed = false) {
  const url = safeUrl(j.url);
  const sub = [j.location, j.remote === "remote" ? "Remote" : j.remote === "hybrid" ? "Hybrid" : null].filter(Boolean).join(", ");
  return `<li class="${closed ? "closed" : ""}">
    <a href="${esc(url || "#")}" target="_blank" rel="noopener">${esc(j.title)}</a>${!closed && isNew(j) ? `<span class="new-dot">new</span>` : ""}
    <div class="sub">${esc(sub)}${closed ? `${sub ? ", " : ""}closed ${esc(relTime(j.closed_at))}` : ""}</div>
    <div class="rchips"><span class="rchip fam">${esc(familyLabel(j.family))}</span>${seniorityLabel(j.seniority) ? `<span class="rchip">${esc(seniorityLabel(j.seniority))}</span>` : ""}</div>
  </li>`;
}

const sortRoles = (list) => list.slice().sort((a, b) => isNew(b) - isNew(a) || Date.parse(b.first_seen_at) - Date.parse(a.first_seen_at) || a.title.localeCompare(b.title));

function companyCard(c) {
  const jobs = sortRoles(jobsOf(c));
  const cat = catInfo(catOf(c));
  return `
    <button class="close" aria-label="Close">✕</button>
    <span class="badge" style="--c:${cat.color}">${esc(cat.label)}</span>
    <h2>${esc(c.name)}</h2>
    <div class="loc">${esc(where(c))}</div>
    ${c.description ? `<p class="desc">${esc(c.description[0].toUpperCase() + c.description.slice(1))}.</p>` : ""}
    ${statusNote(c)}
    ${linksHtml(c, true)}
    ${tagsHtml(c)}
    <h3>Open roles${jobs.length ? `, ${jobs.length}` : ""}</h3>
    ${jobs.length ? `<ul class="roles">${jobs.slice(0, 6).map((j) => roleRow(j)).join("")}</ul>` +
      (jobs.length > 6 ? `<button class="link" data-all>See all ${jobs.length} roles</button>` : "")
      : `<p class="placeholder">${esc(emptyRolesText(c))}</p>`}
    ${locationNote(c)}`;
}

function openProfile(c) {
  if (!inSector(c)) setSector(Object.keys(c.sectors)[0], { push: false });
  const jobs = sortRoles(jobsOf(c));
  const closed = closedOf(c).slice().sort((a, b) => Date.parse(b.closed_at) - Date.parse(a.closed_at));
  const cat = catInfo(catOf(c));
  const wd = c.wikidata || {};
  const otherSectors = Object.keys(c.sectors).filter((s) => s !== state.sector);
  const facts = [
    ["Category", cat.label],
    ["Headquarters", c.city || c.country ? where(c) : null],
    ["Founded", c.founded],
    ["Ownership", c.ownership],
    ["Employees", c.employees ? `${Number(c.employees).toLocaleString("en-US")}${c.employees_as_of ? ` (${c.employees_as_of})` : ""}` : null],
    ["Parent", c.parent],
    ["Style", c.style],
    ["Member of", (c.memberships || []).join(", ")],
    ["Also in", otherSectors.map((s) => state.cfg.sectors[s].label).join(", ")],
    ["Careers", coverageText(c)],
  ].filter(([, v]) => v);
  const sources = (c.sources || []).map((k) => state.sources[k]).filter(Boolean);
  $("profileBody").innerHTML = `
    <span class="badge" style="--c:${cat.color}">${esc(cat.label)}</span>
    <h2 id="profileTitle">${esc(c.name)}</h2>
    <div class="loc">${esc(where(c))}</div>
    ${c.description ? `<p class="desc">${esc(c.description[0].toUpperCase() + c.description.slice(1))}.</p>` : ""}
    ${statusNote(c)}
    ${linksHtml(c, false)}
    <div class="pf-grid">
      <div>
        <h3>Open roles${jobs.length ? `, ${jobs.length}` : ""}</h3>
        ${jobs.length ? `<ul class="roles">${jobs.map((j) => roleRow(j)).join("")}</ul>` : `<p class="placeholder">${esc(emptyRolesText(c))}</p>`}
        ${closed.length ? `<h3>Closed in the last ${CLOSED_WINDOW_D} days, ${closed.length}</h3><ul class="roles">${closed.map((j) => roleRow(j, true)).join("")}</ul>` : ""}
      </div>
      <aside>
        <h3>Key facts</h3>
        <dl class="facts">${facts.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>
        ${sources.length ? `<h3>Sources</h3><ul class="mini">${sources.map((s) => `<li>${s.url ? `<a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.label)}</a>` : esc(s.label)}</li>`).join("")}</ul>` : ""}
        <p class="note">${wd.qid ? `Founding year, headquarters and size from <a href="https://www.wikidata.org/wiki/${esc(wd.qid)}" target="_blank" rel="noopener">Wikidata</a> where not curated by hand. ` : ""}Roles come straight from the company's job board.</p>
        <div class="card-actions"><button class="ghost small" data-globe>Show on the globe</button>
          ${jobs.length ? `<button class="ghost small" data-jobs>Open in Jobs</button>` : ""}</div>
      </aside>
    </div>`;
  const dlg = $("profile");
  if (!dlg.open) dlg.showModal();
  $("profileBody").scrollTop = 0;
  $("profileBody").focus();
  writeHash(`/company/${c.id}`);
  $("profileBody").querySelector("[data-globe]").addEventListener("click", () => { dlg.close(); setView("globe"); selectCompany(c, true); });
  $("profileBody").querySelector("[data-jobs]")?.addEventListener("click", () => { dlg.close(); state.board.company = c.id; setView("jobs"); });
}

/* ============================================================ companies dashboard */
function buildDashSelects() {
  const counts = {};
  sectorCompanies().forEach((c) => { counts[catOf(c)] = (counts[catOf(c)] || 0) + 1; });
  $("dashCategory").innerHTML = `<option value="">All categories</option>` + Object.entries(sectorCfg().categories)
    .filter(([k]) => counts[k]).map(([k, v]) => `<option value="${k}">${esc(v.label)} (${counts[k]})</option>`).join("");
  const cs = [...state.countryStats.entries()].sort((a, b) => countryName(a[0]).localeCompare(countryName(b[0])));
  $("dashCountry").innerHTML = `<option value="">All countries</option>` + cs.map(([cc, s]) => `<option value="${cc}">${esc(countryName(cc))} (${s.n})</option>`).join("");
}

function coverageOf(c) {
  if (c.careers_status === "ats") return "ats";
  if (c.careers_url || ["custom_page", "ats_unsupported"].includes(c.careers_status)) return "page";
  return "none";
}

function renderDash() {
  const d = state.dash, q = norm(d.query);
  $("dashCategory").value = d.category; $("dashCountry").value = d.country; $("dashCoverage").value = d.coverage;
  $("dashSort").value = d.sort; $("dashHiring").checked = d.hiring;
  ["dashCategory", "dashCountry", "dashCoverage"].forEach((id) => $(id).classList.toggle("active", !!$(id).value));
  const items = sectorCompanies().filter((c) =>
    (!d.category || catOf(c) === d.category) && (!d.country || c.country === d.country) &&
    (!d.coverage || coverageOf(c) === d.coverage) && (!d.hiring || jobsOf(c).length) && (!q || searchText(c).includes(q)));
  const by = {
    name: (a, b) => a.name.localeCompare(b.name),
    roles: (a, b) => jobsOf(b).length - jobsOf(a).length || a.name.localeCompare(b.name),
    new: (a, b) => jobsOf(b).filter(isNew).length - jobsOf(a).filter(isNew).length || jobsOf(b).length - jobsOf(a).length,
    founded_new: (a, b) => (b.founded || -1e9) - (a.founded || -1e9) || a.name.localeCompare(b.name),
    founded_old: (a, b) => (a.founded || 1e9) - (b.founded || 1e9) || a.name.localeCompare(b.name),
    added: (a, b) => String(b.added_at || "").localeCompare(String(a.added_at || "")) || a.name.localeCompare(b.name),
  };
  items.sort(by[d.sort] || by.name);
  const roles = items.reduce((s, c) => s + jobsOf(c).length, 0);
  $("dashCount").textContent = `${plural(items.length, "company", "companies")}, ${plural(roles, "open role")}`;
  $("dashGrid").innerHTML = items.length ? items.map((c) => {
    const n = jobsOf(c).length, fresh = jobsOf(c).filter(isNew).length, cat = catInfo(catOf(c));
    const site = safeUrl(c.website), careers = safeUrl(c.careers_url) || boardLink(c);
    return `<article class="co" style="--c:${cat.color}">
      <header><div><h3>${esc(c.name)}${isNewCompany(c) ? `<span class="new-co" title="Added to the radar on ${esc(c.added_at)}">New</span>` : ""}</h3>
        <div class="sub">${esc(cat.label)}</div></div>
        ${n ? `<span class="count${fresh ? " new" : ""}" title="${fresh ? fresh + " new" : "Open roles"}">${n}</span>` : ""}</header>
      <div class="sub">${esc(where(c))}${c.founded ? `, founded ${esc(c.founded)}` : ""}</div>
      ${c.description ? `<p>${esc(c.description[0].toUpperCase() + c.description.slice(1))}.</p>` : ""}
      ${tagsHtml({ style: c.style, memberships: c.memberships })}
      <footer>
        <button class="primary" data-open="${esc(c.id)}">Profile</button>
        ${site ? `<a href="${esc(site)}" target="_blank" rel="noopener">Website</a>` : ""}
        ${careers ? `<a href="${esc(careers)}" target="_blank" rel="noopener">Careers</a>` : ""}
        ${typeof c.lat === "number" ? `<button class="link" data-globe="${esc(c.id)}">Globe</button>` : ""}
      </footer>
    </article>`;
  }).join("") : `<p class="empty">No companies match these filters. Reset them to see all ${sectorCompanies().length}.</p>`;
}

/* ============================================================ jobs board */
function buildJobSelects() {
  $("jobsSeniority").innerHTML = `<option value="">Any level</option>` +
    Object.entries(state.cfg.seniority).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
  const counts = {};
  for (const list of state.jobsBy[state.sector].values()) for (const j of list) if (j._cc) counts[j._cc] = (counts[j._cc] || 0) + 1;
  $("jobsCountry").innerHTML = `<option value="">Any location</option>` + Object.entries(counts)
    .sort((a, b) => countryName(a[0]).localeCompare(countryName(b[0])))
    .map(([cc, n]) => `<option value="${cc}">${esc(countryName(cc))} (${n.toLocaleString("en-US")})</option>`).join("");
}

function boardBase() {
  const b = state.board;
  const lists = b.closed ? [state.jobsBy[state.sector], state.closedBy[state.sector]] : [state.jobsBy[state.sector]];
  const out = [];
  for (const m of lists) for (const [cid, list] of m) if (!b.company || b.company === cid) out.push(...list);
  return out;
}

function boardFilter(j, skipFamily = false) {
  const b = state.board, c = state.byId.get(j.company_id);
  if (!skipFamily && b.family && j.family !== b.family) return false;
  if (b.seniority && j.seniority !== b.seniority) return false;
  if (b.country && j._cc !== b.country) return false;
  if (b.mode && j.remote !== b.mode) return false;
  if (b.onlyNew && !isNew(j)) return false;
  if (b.core && !sectorCfg().core_families.includes(j.family)) return false;
  if (b.query) {
    if (!j._search) j._search = norm(`${j.title} ${j.location} ${j.department || ""} ${c.name} ${(c.aliases || []).join(" ")} ${familyLabel(j.family)}`);
    if (!j._search.includes(norm(b.query))) return false;
  }
  return true;
}

function renderJobs() {
  const b = state.board;
  $("jobsSeniority").value = b.seniority; $("jobsCountry").value = b.country; $("jobsMode").value = b.mode;
  $("jobsNew").checked = b.onlyNew; $("jobsCore").checked = b.core; $("jobsClosed").checked = b.closed;
  ["jobsSeniority", "jobsCountry", "jobsMode"].forEach((id) => $(id).classList.toggle("active", !!$(id).value));
  const base = boardBase();
  const famCounts = {};
  for (const j of base) if (boardFilter(j, true)) famCounts[j.family] = (famCounts[j.family] || 0) + 1;
  $("families").innerHTML = `<button class="chip" data-fam="" aria-pressed="${!b.family}">All roles</button>` +
    Object.keys(state.cfg.families).filter((f) => famCounts[f]).map((f) =>
      `<button class="chip" data-fam="${f}" aria-pressed="${b.family === f}">${esc(familyLabel(f))} <span class="n">${famCounts[f]}</span></button>`).join("");
  const jobs = base.filter((j) => boardFilter(j)).sort((x, y) => {
    const cx = !!x.closed_at, cy = !!y.closed_at;
    if (cx !== cy) return cx - cy;
    return isNew(y) - isNew(x) || Date.parse(y.first_seen_at) - Date.parse(x.first_seen_at) ||
      state.byId.get(x.company_id).name.localeCompare(state.byId.get(y.company_id).name) || x.title.localeCompare(y.title);
  });
  const open = jobs.filter((j) => !j.closed_at).length;
  const comp = b.company && state.byId.get(b.company);
  $("jobsCompany").hidden = !comp;
  if (comp) $("jobsCompanyName").textContent = comp.name;
  $("jobsCount").textContent = `${plural(open, "open role")}${b.closed ? `, ${plural(jobs.length - open, "recently closed role")}` : ""}`;
  const shown = jobs.slice(0, b.shown);
  $("jobsList").innerHTML = shown.length ? shown.map((j) => {
    const c = state.byId.get(j.company_id);
    const url = safeUrl(j.url);
    const mode = j.remote === "remote" ? "Remote" : j.remote === "hybrid" ? "Hybrid" : "";
    const when = j.closed_at ? `Closed ${relTime(j.closed_at)}` : j.baseline && !j.posted_at ? `Listed ${relTime(j.first_seen_at)}` : `First seen ${relTime(j.first_seen_at)}`;
    return `<li class="${j.closed_at ? "closed" : ""}">
      <div>
        <a class="title" href="${esc(url || "#")}" target="_blank" rel="noopener">${esc(j.title)}</a>${!j.closed_at && isNew(j) ? `<span class="new-dot">new</span>` : ""}
        <div class="meta"><a class="company-link" href="#${state.sector}/company/${esc(c.id)}" data-company="${esc(c.id)}" style="--c:${colorOf(c)}">${esc(c.name)}</a>
          ${j.location ? `<span>${esc(j.location)}</span>` : ""}${mode ? `<span>${mode}</span>` : ""}</div>
        <div class="rchips"><span class="rchip fam">${esc(familyLabel(j.family))}</span>${seniorityLabel(j.seniority) ? `<span class="rchip">${esc(seniorityLabel(j.seniority))}</span>` : ""}</div>
      </div>
      <div class="when">${esc(when)}</div>
    </li>`;
  }).join("") : `<li class="empty">${state.jobs.length ? "No roles match these filters. Remove one to see more." : "Roles have not been fetched yet: they appear after the first daily run."}</li>`;
  $("jobsMore").hidden = jobs.length <= b.shown;
}

/* ============================================================ about */
function openAbout() {
  const last = (kind) => [...state.runs].reverse().find((r) => r.kind === kind);
  const jobsRun = last("jobs");
  const src = Object.values(state.sources).filter((s) => s.url);
  const counts = Object.keys(state.cfg.sectors).map((s) => {
    const comps = state.companies.filter((c) => c.sectors[s]);
    const ats = comps.filter((c) => c.careers_status === "ats").length;
    const roles = [...state.jobsBy[s].values()].reduce((n, l) => n + l.length, 0);
    return `<tr><td>${esc(state.cfg.sectors[s].label)}</td><td>${comps.length}</td><td>${ats}</td><td>${roles.toLocaleString("en-US")}</td></tr>`;
  }).join("");
  $("aboutBody").innerHTML = `
    <h2 id="aboutTitle">How FinRadar works</h2>
    <p>The companies come from public lists: Wikipedia's lists of investment banks and boutique banks, the Kadoa and Northwestern FinTech quant-firm lists, the FIA principal-trader associations, and a directory of energy and commodity trading firms, plus a few well-known employers added by hand. Every week the lists are read again and companies that are new on them are added and tagged New for 30 days.</p>
    <p>Each company's careers page is found from its website, and the job board behind it is detected: Greenhouse, Lever, Ashby, Workable, Personio, Recruitee, SmartRecruiters, BambooHR, Breezy, Workday, Oracle Recruiting or Eightfold. Every morning the roles are downloaded from those boards, compared with the day before, and new and closed roles are flagged. At big diversified employers (global banks, oil majors, agri groups) only the roles relevant to the sector are kept.</p>
    <table><thead><tr><th>Sector</th><th>Companies</th><th>Read from a job board</th><th>Open roles</th></tr></thead><tbody>${counts}</tbody></table>
    <p class="muted">${jobsRun ? `Last update ${esc(relTime(jobsRun.at))}: ${jobsRun.boards_ok} of ${jobsRun.boards_checked} job boards answered, ${jobsRun.jobs_new} new and ${jobsRun.jobs_closed} closed roles.` : "Roles have not been fetched yet."}</p>
    <h3>Sources</h3>
    <ul>${src.map((s) => `<li><a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.label)}</a></li>`).join("")}
      <li><a href="https://www.wikidata.org" target="_blank" rel="noopener">Wikidata</a> for founding years, headquarters and sizes</li></ul>
    <p class="muted">Geocoding © <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a>. Country shapes from Natural Earth. Built after <a href="https://ettomagni.github.io/neuroradar/" target="_blank" rel="noopener">NeuroRadar</a>. Every role links to the company's own posting.</p>`;
  $("about").showModal();
  $("aboutBody").focus();
}

/* ============================================================ events */
function bindEvents() {
  document.querySelectorAll(".sector").forEach((b) => b.addEventListener("click", () => setSector(b.dataset.sector)));
  document.querySelectorAll(".view[data-view]").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));
  $("openAbout").addEventListener("click", openAbout);
  document.querySelectorAll("dialog [data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));
  document.querySelectorAll("dialog").forEach((d) => {
    d.addEventListener("click", (e) => { if (e.target === d) d.close(); });
    d.addEventListener("close", () => { if (location.hash.includes("/company/")) writeHash(); });
  });

  // globe panel
  $("chips").addEventListener("click", (e) => {
    const ch = e.target.closest(".chip");
    if (!ch) return;
    const k = ch.dataset.cat, a = state.globeF.active;
    if (e.altKey || a.size === Object.keys(sectorCfg().categories).length) state.globeF.active = new Set([k]);
    else if (a.has(k) && a.size > 1) a.delete(k);
    else a.add(k);
    renderGlobe();
  });
  $("globeSearch").addEventListener("input", (e) => { state.globeF.query = e.target.value; renderGlobe(); });
  $("globeCountry").addEventListener("change", (e) => {
    if (e.target.value) selectCountry(e.target.value, true);
    else { selectCountry(""); if (globe) globe.pointOfView(sectorCfg().pov, reduceMotion ? 0 : 900); }
  });
  $("globeHiring").addEventListener("change", (e) => { state.globeF.hiring = e.target.checked; renderGlobe(); });
  $("globeReset").addEventListener("click", () => {
    Object.assign(state.globeF, { query: "", country: "", hiring: false, active: new Set(Object.keys(sectorCfg().categories)) });
    $("globeSearch").value = ""; $("globeHiring").checked = false;
    selectCompany(null); selectCountry("");
    if (globe) globe.pointOfView(sectorCfg().pov, reduceMotion ? 0 : 900);
  });
  $("globeList").addEventListener("click", (e) => {
    const li = e.target.closest("li[data-id]");
    if (!li) return;
    selectCompany(state.byId.get(li.dataset.id), true);
    if (window.matchMedia("(max-width: 900px)").matches) togglePanel(false);
  });
  $("togglePanel").addEventListener("click", () => togglePanel($("panel").classList.contains("collapsed")));

  // companies
  $("dashSearch").addEventListener("input", (e) => { state.dash.query = e.target.value; renderDash(); });
  for (const [id, key] of [["dashCategory", "category"], ["dashCountry", "country"], ["dashCoverage", "coverage"], ["dashSort", "sort"]]) {
    $(id).addEventListener("change", (e) => { state.dash[key] = e.target.value; renderDash(); });
  }
  $("dashHiring").addEventListener("change", (e) => { state.dash.hiring = e.target.checked; renderDash(); });
  $("dashReset").addEventListener("click", () => {
    Object.assign(state.dash, { query: "", category: "", country: "", coverage: "", sort: "name", hiring: false });
    $("dashSearch").value = "";
    renderDash();
  });
  $("dashGrid").addEventListener("click", (e) => {
    const o = e.target.closest("[data-open]");
    if (o) return openProfile(state.byId.get(o.dataset.open));
    const g = e.target.closest("[data-globe]");
    if (g) { setView("globe"); selectCompany(state.byId.get(g.dataset.globe), true); }
  });

  // jobs
  let t = null;
  $("jobsSearch").addEventListener("input", (e) => {
    clearTimeout(t);
    t = setTimeout(() => { state.board.query = e.target.value.trim(); state.board.shown = PAGE; renderJobs(); }, 120);
  });
  for (const [id, key] of [["jobsSeniority", "seniority"], ["jobsCountry", "country"], ["jobsMode", "mode"]]) {
    $(id).addEventListener("change", (e) => { state.board[key] = e.target.value; state.board.shown = PAGE; renderJobs(); });
  }
  for (const [id, key] of [["jobsNew", "onlyNew"], ["jobsCore", "core"], ["jobsClosed", "closed"]]) {
    $(id).addEventListener("change", (e) => { state.board[key] = e.target.checked; state.board.shown = PAGE; renderJobs(); });
  }
  $("families").addEventListener("click", (e) => {
    const ch = e.target.closest("[data-fam]");
    if (!ch) return;
    state.board.family = state.board.family === ch.dataset.fam ? "" : ch.dataset.fam;
    state.board.shown = PAGE;
    renderJobs();
  });
  $("jobsClearCompany").addEventListener("click", () => { state.board.company = ""; renderJobs(); });
  $("jobsMore").addEventListener("click", () => { state.board.shown += PAGE; renderJobs(); });
  $("jobsList").addEventListener("click", (e) => {
    const a = e.target.closest("[data-company]");
    if (!a) return;
    e.preventDefault();
    openProfile(state.byId.get(a.dataset.company));
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || document.querySelector("dialog[open]")) return;
    if (state.view !== "globe") setView("globe");
    else if (!$("card").hidden) selectCompany(null);
  });
  window.addEventListener("hashchange", () => routeFromHash(parseHash()));
}

function togglePanel(open) {
  $("panel").classList.toggle("collapsed", !open);
  $("togglePanel").setAttribute("aria-expanded", String(open));
}

init().catch((err) => {
  console.error(err);
  $("stats").textContent = "The data could not be loaded. Serve the folder over HTTP (python3 -m http.server), not from file://.";
});
