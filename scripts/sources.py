"""Readers for the public company lists in config/sources.json.

Every reader returns a list of entries:
    {"name": str, "category": str, "source": key,
     "wikipedia": title or None, "website": url or None, "aliases": [...],
     "evidence": [(ats, token), ...]   # boards seen in the list's own job links
     "location": free text or None, "diversified": bool}

Parsing is separated from fetching so the parsers can be tested offline.
"""
import html as H
import json
import os
import re
from collections import Counter
from urllib.parse import urljoin, urlparse

from ats import detect_all
from common import CONFIG, fetch, fetch_json, geo, host_of, load_json, name_key

# ------------------------------------------------------------------ Wikipedia
LINK = re.compile(r"\[\[([^\[\]|#]+)(?:#[^\[\]|]*)?(?:\|((?:[^\[\]]|\[(?!\[))*))?\]\]")
HEADING = re.compile(r"^(={2,6})\s*(.*?)\s*\1\s*$")
REF = re.compile(r"<ref\b[^>/]*/>|<ref\b[^>]*>.*?</ref>", re.S | re.I)
COMMENT = re.compile(r"<!--.*?-->", re.S)
NON_ARTICLE = re.compile(r"^:?((file|image|category|wikipedia|wp|template|help|portal|special|talk|user|wikt|"
                         r"wiktionary|media|commons|w|s|q|d|n|b|v|voy|species|meta|mw)\s*:|list of\s)", re.I)


def _plain(s: str) -> str:
    s = re.sub(r"'{2,}", "", s)
    s = LINK.sub(lambda m: m.group(2) or m.group(1), s)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", H.unescape(s)).strip()


def _places() -> set[str]:
    g = geo()
    names = {v["name"].lower() for v in g["countries"].values()}
    names |= {k.split("|")[0].lower() for k in g["cities"]}
    names |= {"united states", "united states of america", "new york city", "england", "europe", "asia"}
    return names


# Links to finance concepts rather than firms (a "services" list on a page about banks).
CONCEPT = re.compile(r"^(investment bank(ing)?|mergers?( and acquisitions)?|m&a|underwriting|initial public offering|"
                     r"ipo|private equity|venture capital|hedge funds?|asset management|wealth management|banks?|"
                     r"financial services|stocks?|bonds?|securit(y|ies)|corporate finance|capital markets?|equity|"
                     r"debt|derivatives?|commercial bank(ing)?|universal bank|bulge bracket|boutique investment bank|"
                     r"middle[- ]market|league tables?|restructuring|leveraged buyout|fairness opinion|"
                     r"capital raising|private placement|sales and trading|financial advisor)$", re.I)


# A row or a table about firms that no longer exist ("Fate" column, "acquired by ...").
DEFUNCT = re.compile(r"\b(defunct|bankrupt\w*|liquidat\w*|dissolved|collapsed|ceased (operations|trading)|"
                     r"acquired by|merged (with|into)|absorbed (by|into)|wound down|went out of business)\b", re.I)
FATE_HEADER = re.compile(r"\b(fate|successor|defunct|acquired by|merged into)\b", re.I)


def parse_wikitext(wikitext: str, cfg: dict, source: str = "") -> list[dict]:
    """Companies listed as bullet items or table rows; the first article link of an item (of a
    row's first linked cell) is the company, later links of the same item are kept as aliases
    (e.g. the bank's investment-banking arm).

    Skipped: sections matching cfg["skip_sections"], tables with a "Fate" column and rows saying
    a firm was acquired, merged or liquidated, links to places and to finance concepts.
    cfg["start_after"] (regex) starts reading only after the line that matches it, for pages
    without headings where a list of firms follows other lists (e.g. a list of services);
    after that marker, links on plain lines count too (one firm per link). cfg["stop_at"]
    (regex) ends the reading."""
    skip = re.compile(cfg.get("skip_sections") or r"$^", re.I)
    rules = [(re.compile(r["match"], re.I) if r["match"] else None, r["category"]) for r in cfg["sections"]]
    start = re.compile(cfg["start_after"], re.I) if cfg.get("start_after") else None
    stop = re.compile(cfg["stop_at"], re.I) if cfg.get("stop_at") else None
    started = start is None
    places = _places()
    text = COMMENT.sub("", REF.sub("", wikitext))
    section = ""
    tables: list[dict] = []          # open tables: {"skip": bool, "row": [cells]}
    out, seen = [], set()

    def links_of(item: str) -> list[tuple[str, str]]:
        found = []
        for target, label in LINK.findall(item):
            target = target.strip()
            if not target or NON_ARTICLE.match(target) or target.lower() in places or CONCEPT.match(target):
                continue
            found.append((target, _plain(label or target)))
        return found

    def add(links):
        title, label = links[0]
        title = title[0].upper() + title[1:]
        key = title.replace(" ", "_")
        if key in seen:
            return
        seen.add(key)
        category = next(cat for rx, cat in rules if rx is None or rx.search(section))
        out.append({"name": label, "wikipedia": key, "aliases": [l for _, l in links[1:]] + [t for t, _ in links[1:]],
                    "category": category, "section": section, "source": source, "website": None,
                    "evidence": [], "location": None, "diversified": False})

    def flush_row(tbl):
        cells, tbl["row"] = tbl["row"], []
        if not cells or tbl["skip"] or skip.search(section) or DEFUNCT.search(_plain(" ".join(cells))):
            return
        for cell in cells:
            links = links_of(cell)
            if links:
                add(links)
                return

    for raw in text.splitlines():
        line = raw.strip()
        if not started:
            started = bool(start.search(_plain(line)))
            continue
        h = HEADING.match(line)
        if stop and stop.search(_plain(h.group(2)) if h else _plain(line)):
            break
        if h:
            section = _plain(h.group(2))
            continue
        if line.startswith("{|"):
            tables.append({"skip": False, "row": []})
            continue
        if tables:
            tbl = tables[-1]
            if line.startswith("|}"):
                flush_row(tbl)
                tables.pop()
            elif line.startswith("|-"):
                flush_row(tbl)
            elif line.startswith("|+"):
                tbl["skip"] = tbl["skip"] or bool(DEFUNCT.search(_plain(line[2:])))
            elif line.startswith("!"):
                tbl["skip"] = tbl["skip"] or bool(FATE_HEADER.search(_plain(line)))
            elif line.startswith("|"):
                tbl["row"].extend(c for c in line[1:].split("||"))
            elif tbl["row"]:
                tbl["row"][-1] += " " + line       # a cell that continues on the next line
            continue
        if skip.search(section):
            continue
        if line.startswith(("*", "#")):
            links = links_of(line.lstrip("*#:; "))
            if links and not DEFUNCT.search(_plain(line)):
                add(links)
        elif start is not None and not line.startswith(("{", "|", "!")):
            for link in links_of(line):        # run-together links after the marker
                add([link])
    return out


def read_wikipedia(key: str, cfg: dict) -> list[dict]:
    url = ("https://en.wikipedia.org/w/api.php?action=parse&format=json&formatversion=2"
           f"&prop=wikitext&redirects=1&page={cfg['page']}")
    s, d = fetch_json(url)
    if s != 200 or not d or "parse" not in d:
        raise RuntimeError(f"wikipedia {cfg['page']}: HTTP {s}")
    wt = d["parse"].get("wikitext")
    if isinstance(wt, dict):  # formatversion=1 shape
        wt = wt.get("*", "")
    return parse_wikitext(wt or "", cfg, key)


# ------------------------------------------------------------------ Kadoa quant jobs (JSON on GitHub)
# Hosts of job platforms / sites that are not the employer's own website.
JOB_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "myworkdayjobs.com", "myworkdaysite.com",
             "eightfold.ai", "smartrecruiters.com", "icims.com", "avature.net", "oraclecloud.com", "pinpointhq.com",
             "applicantpro.com", "applytojob.com", "my.site.com", "webcruiter.no", "tal.net", "recsolu.com",
             "squarespace.com", "grnh.se", "adp.com", "successfactors.com", "taleo.net", "hibob.com")
def parse_kadoa(jobs: list, cfg: dict, source: str = "") -> list[dict]:
    types, diversified = cfg.get("types", {}), set(cfg.get("diversified_types", []))
    firms: dict[str, dict] = {}
    for j in jobs:
        name = (j.get("firmName") or "").strip()
        if not name:
            continue
        f = firms.setdefault(j.get("firmSlug") or name_key(name), {"name": name, "type": j.get("firmType"),
                                                                  "boards": Counter(), "hosts": Counter()})
        url = j.get("url") or ""
        found = detect_all(url)
        for a in found:
            f["boards"][a] += 1
        host = urlparse(url).netloc.lower()
        if host and not found and not host_of(url).endswith(JOB_HOSTS):
            f["hosts"][host] += 1
    out = []
    for slug, f in firms.items():
        host = f["hosts"].most_common(1)[0][0] if f["hosts"] else None
        website = f"https://{host}" if host and not host.startswith(("careers.", "jobs.", "careers-", "apply.")) else None
        out.append({"name": f["name"], "ref": slug, "category": types.get(f["type"], "other"),
                    "diversified": f["type"] in diversified, "wikipedia": None, "website": website, "aliases": [],
                    "evidence": [a for a, _ in f["boards"].most_common()], "location": None, "source": source})
    return out


def read_kadoa(key: str, cfg: dict) -> list[dict]:
    s, d = fetch_json(cfg["data_url"], timeout=60)
    if s != 200 or not isinstance(d, list):
        raise RuntimeError(f"kadoa: HTTP {s}")
    return parse_kadoa(d, cfg, key)


# ------------------------------------------------------------------ a GitHub folder of small YAML files
def _yaml_scalar(text: str, key: str) -> str | None:
    m = re.search(rf'^{key}:\s*(.*?)\s*$', text, re.M)
    if not m:
        return None
    v = m.group(1).strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return v or None


def parse_company_yaml(text: str, cfg: dict, source: str = "") -> dict | None:
    name = _yaml_scalar(text, "name")
    if not name:
        return None
    website = _yaml_scalar(text, "website")
    if website and not re.match(r"^https?://", website, re.I):
        website = "https://" + website.lstrip("/")
    urls = re.findall(r'url:\s*"?(https?://[^"\s]+)"?', text)
    boards = Counter(a for u in urls + ([website] if website else []) for a in detect_all(u))
    host = host_of(website)
    ats_hosts = ("greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "myworkdayjobs.com",
                 "myworkdaysite.com", "eightfold.ai", "smartrecruiters.com", "adp.com", "icims.com")
    site = None if (not website or any(host.endswith(h) for h in ats_hosts)) else f"https://{urlparse(website).netloc}"
    return {"name": name, "website": site, "careers_url": website, "location": _yaml_scalar(text, "locations"),
            "category": cfg.get("default_category", "other"), "evidence": [a for a, _ in boards.most_common()],
            "wikipedia": None, "aliases": [], "diversified": False, "source": source}


def newest_repo(repos: list, pattern: str) -> str | None:
    """The repository of the most recent year, e.g. 2027QuantInternships over 2026QuantInternships."""
    best = None
    for r in repos if isinstance(repos, list) else []:
        m = re.match(pattern, str(r.get("name", "")))
        if m and not r.get("archived") and (best is None or int(m.group(1)) > best[0]):
            best = (int(m.group(1)), r["name"])
    return best[1] if best else None


def read_github_yaml_dir(key: str, cfg: dict) -> list[dict]:
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    api_url = cfg["api_url"]
    if cfg.get("github_org") and cfg.get("repo_pattern"):   # the list moves to a new repo every season
        s, repos = fetch_json(f"https://api.github.com/orgs/{cfg['github_org']}/repos?per_page=100&sort=created",
                              headers=headers)
        name = newest_repo(repos, cfg["repo_pattern"]) if s == 200 else None
        if name:
            api_url = f"https://api.github.com/repos/{cfg['github_org']}/{name}/contents/{cfg.get('path', 'data')}"
    s, listing = fetch_json(api_url, headers=headers)
    if s != 200 or not isinstance(listing, list):
        raise RuntimeError(f"github listing: HTTP {s}")
    out = []
    for f in listing:
        if not str(f.get("name", "")).endswith((".yaml", ".yml")) or not f.get("download_url"):
            continue
        s, _, text = fetch(f["download_url"])
        if s == 200:
            e = parse_company_yaml(text, cfg, key)
            if e:
                out.append(e)
    return out


# ------------------------------------------------------------------ an HTML directory of firm links
ANCHOR = re.compile(r"<a\b[^>]*href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", re.S | re.I)
SOCIAL = ("facebook.com", "twitter.com", "x.com", "linkedin.com", "instagram.com", "youtube.com", "tiktok.com",
          "google.com", "apple.com", "wa.me", "t.me", "pinterest.com", "reddit.com")
GENERIC = re.compile(r"^(read more|more|visit|website|visit website|apply|apply now|learn more|click here|home|"
                     r"login|log in|sign up|sign in|register|contact|about|privacy|terms|cookies?|next|previous|"
                     r"menu|search|blog|courses?|pricing|faq|careers?|jobs?|all firms|view all|see all)$", re.I)


def parse_directory(page: str, cfg: dict, base_url: str, source: str = "") -> list[dict]:
    text = page
    start = cfg.get("start_marker")
    if start and start in text:
        text = text[text.index(start):]
    end = cfg.get("end_marker")
    if end and end in text:
        text = text[:text.index(end)]
    base_host = host_of(base_url)
    internal = cfg.get("internal_company_path")
    out, seen = [], set()
    for href, inner in ANCHOR.findall(text):
        name = re.sub(r"\s+", " ", H.unescape(re.sub(r"<[^>]+>", " ", inner))).strip()
        if not name or len(name) > 70 or GENERIC.match(name) or not re.search(r"[A-Za-z]", name):
            continue
        url = urljoin(base_url, H.unescape(href.strip()))
        if not url.startswith("http"):
            continue
        host = host_of(url)
        website = None
        if host == base_host:
            if not internal or internal not in urlparse(url).path:
                continue
        elif any(host == s or host.endswith("." + s) for s in SOCIAL):
            continue
        else:
            website = f"https://{urlparse(url).netloc}"
        key = name_key(name)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({"name": name, "website": website, "category": cfg.get("default_category", "other"),
                    "wikipedia": None, "aliases": [], "evidence": [], "location": None, "diversified": False,
                    "source": source})
    return out


def read_directory(key: str, cfg: dict) -> list[dict]:
    s, final, page = fetch(cfg["url"])
    if s != 200:
        raise RuntimeError(f"directory: HTTP {s}")
    return parse_directory(page, cfg, final, key)


READERS = {"wikipedia": read_wikipedia, "kadoa": read_kadoa, "github_yaml_dir": read_github_yaml_dir,
           "directory_links": read_directory}


def source_config() -> dict:
    return load_json(CONFIG / "sources.json")["sources"]


def read_source(key: str) -> list[dict]:
    cfg = source_config()[key]
    if cfg["kind"] not in READERS:
        raise RuntimeError(f"{key}: no reader for kind {cfg['kind']}")
    return READERS[cfg["kind"]](key, cfg)


if __name__ == "__main__":  # quick manual check: python3 scripts/sources.py <source-key>
    import sys
    for k in sys.argv[1:] or [k for k, v in source_config().items() if v.get("live")]:
        entries = read_source(k)
        print(f"{k}: {len(entries)} entries")
        print(json.dumps(entries[:5], indent=1, ensure_ascii=False))
