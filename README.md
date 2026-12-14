# FinRadar

A live map of the employers in three corners of finance, and of the roles they have open today:

- **Investment banking**: bulge brackets, elite boutiques, global and regional banks, advisory firms (trading, structuring, sales, M&A, capital markets).
- **Quant finance**: prop trading firms and market makers, systematic hedge funds, quant asset managers, crypto trading firms (quant traders, researchers, developers).
- **Commodities trading**: trading houses, energy and power traders, agri merchants, oil majors' trading arms, bank and broker desks (traders, analysts, schedulers, risk).

Three views for each sector:

- **Globe**: a 3D Earth with accurate country shapes and one stick per city, as tall as its number of open roles. Countries are tinted by their open roles, amber rings mark cities with roles first seen in the last 72 hours, arcs link companies to the cities where they hire, and a radar sweep circles the globe. Drag to turn it, scroll or pinch to zoom, click a stick to lock on a city (its desks, the companies hiring there, the latest roles), or pick a company to see its hiring footprint. The readout on the left filters by role, company or city and by desk; a live feed of the newest roles runs along the bottom.
- **Companies**: a sortable directory with each company's job-board status.
- **Jobs**: every open role, plus the roles closed and the roles rejected in the last 60 days.

Links like `#quant/jobs`, `#commodities/company/vitol` or `#ib/city/London|GBR` open a view directly.

Built after [NeuroRadar](https://ettomagni.github.io/neuroradar/) by ettomagni, with the same method applied to finance. The code here is written from scratch.

## How the data is made

Everything runs in GitHub Actions (`.github/workflows/daily.yml`) and is committed to `data/`; the site is static.

**Every Monday** (and on every push that changes the code, the seed or the config):

1. `discover_companies.py` reads the public lists in `config/sources.json` and adds the companies that are new on them (tagged New for 30 days):
   - investment banking: Wikipedia's [List of investment banks](https://en.wikipedia.org/wiki/List_of_investment_banks) and [Boutique investment bank](https://en.wikipedia.org/wiki/Boutique_investment_bank);
   - quant: [Kadoa quant-jobs](https://github.com/kadoa-org/quant-jobs) and the Northwestern FinTech [quant internships list](https://github.com/northwesternfintech) (the newest season's repository is picked automatically);
   - commodities: the TradingInterview [directory of energy and commodity trading firms](https://www.tradinginterview.com/overview-of-energy-commodity-trading-firms/);
   - plus the FIA PTG / FIA EPTA member lists and well-known employers curated by hand in `seed/companies.json`.
   A list that suddenly parses to far fewer entries than last time is skipped for that run, and companies that leave a list are reported, never deleted.
2. `enrich_wikidata.py` fills founding year, headquarters (city, country, coordinates), website, employees, listing status and a one-line description from Wikidata. Values curated in the seed always win.
3. `find_careers.py --render` follows every company's careers page to the job boards it uses: Greenhouse (US and EU), Lever (US and EU), Ashby, Workable, Personio, Recruitee, SmartRecruiters, BambooHR, Breezy, plus Workday, Oracle Recruiting and Eightfold, which most banks and commodity houses use. Every board referenced is listed (a company often has one for experienced hires and one for campus). Pages that hide Greenhouse behind their own domain (`?gh_jid=` links) are resolved through the job id, and pages built in JavaScript are opened in headless Chromium to see which job API they call.
4. `probe_ats.py` handles companies whose careers page showed no board: it queries the Greenhouse, Ashby and Lever APIs directly with likely board names.
5. `careers_llm.py --discover` (optional, see below) asks Claude to pick the careers link on homepages where none was found.

**No board is accepted because it exists or answers.** Wherever it comes from (the careers page, a job link in a source list, the seed or the probe), its postings are read and judged by `scripts/boards.py`:

- the company's full name (or an alias) or its website domain must appear in the postings: titles, departments, descriptions, the hiring organisation, links outside the job board's own site (the board's token does not count). When a board lists titles only (Workday, Oracle...), a few full postings are opened. For boards found by the probe a name needs 6+ letters, else the domain;
- the postings must be about the company's sector: quant finance, commodities trading or investment banking. Specialists and probed boards need at least half of their readable postings on the sector (sector vocabulary from `config/sectors.json`, with the company's own name blanked so that "Flow Traders" does not count as "trader"); diversified employers need at least one role FinRadar keeps for the sector.

A board that fails goes into the company's `ats_rejected` list with the reason and is never tried again. A board with nothing to judge yet (no postings, titles only and the full postings could not be opened, one or two postings) stays pending: it is judged again on every run and its roles are not shown meanwhile.

**Every day** at 05:17 UTC:

1. `careers_llm.py` opens the custom careers pages (no readable board) in headless Chromium. If a page loads a readable board, the company switches to it. Otherwise, when a Claude credential is set, Claude lists the roles on the pages whose text changed.
2. `fetch_jobs.py` downloads the roles of every board, classifies each title (role family, seniority, commodity desk) with `roles.py`, and compares them with yesterday:
   - the very first run is a baseline, and so is the first reading of a newly found board, so nothing floods the site as "new";
   - a role counts as new for 72 hours after it is first seen; roles that disappear are kept 60 days in `jobs_closed.json` with their closing date;
   - a board that fails keeps yesterday's roles (an error never closes roles); a board that answers "not found" five runs in a row is retired and the company goes back to the careers-page search;
   - at diversified employers (global banks, oil majors, agri groups, large asset managers) only the roles of the sector are kept; the others are rejected and kept 60 days in `jobs_rejected.json` with the reason. A role can appear in two sectors, for example a commodities sales role at a bulge-bracket bank;
   - each role is placed in the cities its location names (`scripts/jobgeo.py`): curated finance hubs in `config/geo.json`, then OpenStreetMap Nominatim for the others (cached, at most 300 new places a run, only when the country is known). A suburb within 25 km of a hub counts as the hub. `data/cities.json` holds the coordinates of the sticks.

`data/runs.json` keeps one line of statistics per step (boards judged, errors, new, closed and rejected roles).

## Set up (once)

1. Settings > Pages: deploy from the `main` branch, folder `/ (root)`. The site is then live at `https://gregorio-kibarian.github.io/FinRadar/`.
2. If a run cannot push its data commit: Settings > Actions > General > Workflow permissions > "Read and write permissions".
3. Optional, for careers pages without a readable job board: add a repository secret `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`, runs on a Claude subscription) or `ANTHROPIC_API_KEY` (API, billed per token). Without either, those steps are skipped and everything else runs.

The workflow runs on its own every day. To run it now: Actions > FinRadar daily update > Run workflow.

## Editing the companies

- **Add or correct a company**: edit `seed/companies.json` (id, name, `sectors` with a category from `config/sectors.json`, city, ISO3 country, website, Wikipedia title, aliases, `role_filter`: `all` for specialists, `sector` for diversified employers). The next run applies it.
- **Pin a job board**: `"ats": {"type": "workday", "token": "host|tenant|site"}` (token formats are documented at the top of `scripts/ats.py`). Extra boards, such as a campus board, go in `ats_extra`.
- **Reject a board by hand**: add it to the company's `ats_rejected` in the seed, for example `{"type": "ashby", "token": "acme", "reason": "namesake, checked by hand"}`. It is dropped at the next run and never accepted again. Boards rejected by the pipeline are listed in `data/companies.json` with their reason, and in each company's dossier on the site.
- **Never add a company from a list**: put its name under the source in `config/ignore.json`.

## The globe

`globe.js` draws the globe with [three.js](https://threejs.org) in about ten draw calls, whatever the number of cities: the land is one mesh, coastlines and borders are one set of lines, the sticks are instanced. Country shapes are Natural Earth's 1:50m countries with the large lakes cut out, in `data/world.json` (190 KB compressed). They do not change; to rebuild the file:

```sh
git clone --depth 1 --filter=blob:none --sparse https://github.com/nvkelso/natural-earth-vector ne
git -C ne sparse-checkout set --no-cone /geojson/ne_50m_admin_0_countries_lakes.geojson
python3 scripts/make_world.py ne/geojson/ne_50m_admin_0_countries_lakes.geojson
```

The globe stops drawing while the Companies or Jobs board or a dialog covers it, and when the browser asks for reduced motion it holds still (no sweep, pulses or flights). If WebGL is not available the boards still work.

## Run locally

```sh
python3 -m unittest discover -s tests     # offline tests, no network
python3 scripts/build_seed.py             # seed -> data/companies.json
python3 scripts/fetch_jobs.py --only jane-street
python3 -m http.server                    # then open http://localhost:8000
```

The scripts use only the Python standard library; Playwright is optional (`pip install playwright && python -m playwright install chromium`).

## Credits and licences

- Company lists: Wikipedia (names and links only), Kadoa quant-jobs (MIT), Northwestern FinTech, FIA, TradingInterview, quantt.co.uk.
- Facts: [Wikidata](https://www.wikidata.org) (CC0). Geocoding: [Nominatim](https://nominatim.openstreetmap.org), © OpenStreetMap contributors (ODbL).
- Country shapes: [Natural Earth](https://www.naturalearthdata.com) 1:50m (public domain). Globe rendering: [three.js](https://threejs.org) (MIT). Type: Chakra Petch and JetBrains Mono (SIL Open Font Licence), served by [Fontsource](https://fontsource.org).
- Roles belong to the companies that post them; every role links to the original posting.
