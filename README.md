# FinRadar

A live map of the employers in three corners of finance, and of the roles they have open today:

- **Investment banking**: bulge brackets, elite boutiques, global and regional banks, advisory firms (trading, structuring, sales, M&A, capital markets).
- **Quant finance**: prop trading firms and market makers, systematic hedge funds, quant asset managers, crypto trading firms (quant traders, researchers, developers).
- **Commodities trading**: trading houses, energy and power traders, agri merchants, oil majors' trading arms, bank and broker desks (traders, analysts, schedulers, risk).

Three views for each sector: **Globe** (companies on a globe, filter by category and country), **Companies** (a sortable directory) and **Jobs** (every open role, with new and recently closed roles flagged). Links like `#quant/jobs`, `#commodities/company/vitol` or `#ib/country/GBR` open a view directly.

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
3. `find_careers.py --render` finds each company's careers page from its website and detects the job board behind it: Greenhouse (US and EU), Lever (US and EU), Ashby, Workable, Personio, Recruitee, SmartRecruiters, BambooHR, Breezy, plus Workday, Oracle Recruiting and Eightfold, which most banks and commodity houses use. A board is kept only if its public API answers. Pages that hide Greenhouse behind their own domain (`?gh_jid=` links) are resolved through the job id, and pages built in JavaScript are opened in headless Chromium to see which job API they call.
4. `probe_ats.py` handles companies with no visible board: it queries the Greenhouse, Ashby and Lever APIs directly with likely board names. A board is accepted only if the company's full name or website domain appears in its postings **and** the postings are about the sector (the sector vocabulary in `config/sectors.json`, with the company's own name blanked first). Short names such as "IMC" only count through the domain.
5. `careers_llm.py --discover` (optional, see below) asks Claude to pick the careers link on homepages where none was found.

**Every day** at 05:17 UTC:

1. `careers_llm.py` opens the custom careers pages (no readable board) in headless Chromium. If a page loads a readable board, the company switches to it. Otherwise, when a Claude credential is set, Claude lists the roles on the pages whose text changed.
2. `fetch_jobs.py` downloads the roles of every board, classifies each title (role family, seniority, commodity desk) with `roles.py`, and compares them with yesterday:
   - the very first run is a baseline, and so is the first reading of a newly found board, so nothing floods the site as "new";
   - a role counts as new for 72 hours after it is first seen; roles that disappear are kept 60 days in `jobs_closed.json` with their closing date;
   - a board that fails keeps yesterday's roles (an error never closes roles); a board that answers "not found" five runs in a row is retired and the company goes back to the careers-page search;
   - at diversified employers (global banks, oil majors, agri groups, large asset managers) only the roles relevant to the sector are kept. A role can appear in two sectors, for example a commodities sales role at a bulge-bracket bank.

`data/runs.json` keeps one line of statistics per step (boards read, errors, new and closed roles).

## Set up (once)

1. Settings > Pages: deploy from the `main` branch, folder `/ (root)`. The site is then live at `https://<user>.github.io/finradar/`.
2. If a run cannot push its data commit: Settings > Actions > General > Workflow permissions > "Read and write permissions".
3. Optional, for careers pages without a readable job board: add a repository secret `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`, runs on a Claude subscription) or `ANTHROPIC_API_KEY` (API, billed per token). Without either, those steps are skipped and everything else runs.

The workflow runs on its own every day. To run it now: Actions > FinRadar daily update > Run workflow.

## Editing the companies

- **Add or correct a company**: edit `seed/companies.json` (id, name, `sectors` with a category from `config/sectors.json`, city, ISO3 country, website, Wikipedia title, aliases, `role_filter`: `all` for specialists, `sector` for diversified employers). The next run applies it.
- **Pin a job board**: `"ats": {"type": "workday", "token": "host|tenant|site"}` (token formats are documented at the top of `scripts/ats.py`). Extra boards, such as a campus board, go in `ats_extra`.
- **Reject a namesake board** found by the probe: add it to the company's `ats_rejected` in the seed, for example `{"type": "ashby", "token": "acme", "reason": "namesake, checked by hand"}`. It is dropped at the next run and never accepted again.
- **Never add a company from a list**: put its name under the source in `config/ignore.json`.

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
- Country shapes: [Natural Earth](https://www.naturalearthdata.com) (public domain). Globe: [globe.gl](https://github.com/vasturiano/globe.gl) (MIT). Type: Archivo (SIL Open Font Licence).
- Roles belong to the companies that post them; every role links to the original posting.
