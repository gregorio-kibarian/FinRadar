"""Company facts from Wikidata (CC0): founding year, headquarters, website,
employees, stock-exchange listing, parent company and a one-line description.

1. Wikipedia article -> Wikidata item (MediaWiki pageprops, redirects followed).
   Companies with no curated article but a known website are looked up with
   Wikipedia search, and an article is accepted only when its Wikidata
   "official website" has the same domain as the company's website.
2. Items are read with wbgetentities (50 per call); HQ cities, countries and
   parents are read in a second call for their labels, coordinates and ISO codes.

Curated values in seed/companies.json win: Wikidata only fills what is missing
(HQ, founding year, website...). Disagreements on the website domain are
reported in runs.json for a human to check. Items are refreshed every 90 days.

Usage: python3 scripts/enrich_wikidata.py [--refresh] [--only ID] [--no-search]
"""
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone

from common import append_run, fetch_json, geo, load_companies, name_key, now_iso, reg_domain, safe_url, save_companies
from places import place, save_geocode_cache

WIKI_API = "https://en.wikipedia.org/w/api.php"
WD_API = "https://www.wikidata.org/w/api.php"
REFRESH_DAYS = 90
BATCH = 50


# ------------------------------------------------------------------ parsing (offline-testable)
def resolve_titles(answer: dict, asked: list[str]) -> dict[str, str]:
    """pageprops answer (formatversion=2) -> {asked title: QID}, following normalisation and redirects."""
    q = answer.get("query", {})
    norm = {x["from"]: x["to"] for x in q.get("normalized", [])}
    redir = {x["from"]: x["to"] for x in q.get("redirects", [])}
    pages = q.get("pages", [])
    if isinstance(pages, dict):  # formatversion=1 shape
        pages = list(pages.values())
    qid_by_title = {p["title"]: p.get("pageprops", {}).get("wikibase_item") for p in pages if not p.get("missing")}
    out = {}
    for t in asked:
        cur = t.replace("_", " ")
        cur = norm.get(cur, cur)
        for _ in range(3):
            if cur in redir:
                cur = redir[cur]
        qid = qid_by_title.get(cur)
        if qid:
            out[t] = qid
    return out


def _value(stmt):
    snak = stmt.get("mainsnak", {})
    if snak.get("snaktype") != "value":
        return None
    return snak.get("datavalue", {}).get("value")


def _ended(stmt) -> bool:
    return bool(stmt.get("qualifiers", {}).get("P582"))


def _qual_time(stmt, prop):
    for q in stmt.get("qualifiers", {}).get(prop, []):
        v = q.get("datavalue", {}).get("value")
        if isinstance(v, dict) and v.get("time"):
            return v["time"]
    return ""


def best(claims: dict, prop: str):
    """Statements for a property, best first: preferred rank, then current (no end time),
    then most recent start time. Deprecated statements are dropped."""
    stmts = [s for s in claims.get(prop, []) if s.get("rank") != "deprecated" and _value(s) is not None]
    return sorted(stmts, key=lambda s: (s.get("rank") != "preferred", _ended(s),
                                        "".join(chr(255 - ord(ch)) for ch in _qual_time(s, "P580"))))


def year_of(time_value) -> int | None:
    """{'time': '+1869-00-00T00:00:00Z', 'precision': 9} -> 1869 (year precision or finer)."""
    if not isinstance(time_value, dict):
        return None
    t, prec = time_value.get("time", ""), time_value.get("precision", 0)
    if prec < 9 or len(t) < 5 or t[0] not in "+-":
        return None
    try:
        y = int(t[1:t.index("-", 1)])
    except ValueError:
        return None
    return -y if t[0] == "-" else y


def entity_id(v):
    return v.get("id") if isinstance(v, dict) else None


def parse_company(entity: dict) -> dict:
    claims = entity.get("claims", {})
    out = {"qid": entity.get("id"),
           "label": entity.get("labels", {}).get("en", {}).get("value"),
           "description": entity.get("descriptions", {}).get("en", {}).get("value"),
           "wikipedia": entity.get("sitelinks", {}).get("enwiki", {}).get("title")}
    s = best(claims, "P571")
    out["founded"] = year_of(_value(s[0])) if s else None
    s = best(claims, "P159")
    out["hq_item"] = entity_id(_value(s[0])) if s else None
    s = best(claims, "P17")
    out["country_item"] = entity_id(_value(s[0])) if s else None
    s = best(claims, "P856")
    out["website"] = _value(s[0]) if s and isinstance(_value(s[0]), str) else None
    emp = [(_qual_time(st, "P585"), _value(st)) for st in claims.get("P1128", [])
           if st.get("rank") != "deprecated" and isinstance(_value(st), dict)]
    emp.sort(key=lambda x: x[0], reverse=True)
    if emp:
        try:
            out["employees"] = int(float(emp[0][1]["amount"]))
            out["employees_as_of"] = year_of({"time": emp[0][0], "precision": 9}) if emp[0][0] else None
        except (KeyError, ValueError, TypeError):
            pass
    out["listed"] = any(not _ended(st) for st in best(claims, "P414")) or None
    s = best(claims, "P749")
    out["parent_item"] = entity_id(_value(s[0])) if s else None
    s = best(claims, "P625")
    if s and isinstance(_value(s[0]), dict):
        v = _value(s[0])
        out["coords"] = [round(v["latitude"], 4), round(v["longitude"], 4)]
    return out


def parse_place(entity: dict) -> dict:
    claims = entity.get("claims", {})
    out = {"label": entity.get("labels", {}).get("en", {}).get("value")}
    s = best(claims, "P625")
    if s and isinstance(_value(s[0]), dict):
        v = _value(s[0])
        out["coords"] = [round(v["latitude"], 4), round(v["longitude"], 4)]
    s = best(claims, "P298")  # ISO 3166-1 alpha-3 (on country items)
    out["iso3"] = _value(s[0]) if s and isinstance(_value(s[0]), str) else None
    s = best(claims, "P17")   # country of a city
    out["country_item"] = entity_id(_value(s[0])) if s else None
    return out


# ------------------------------------------------------------------ network
def _qs(params: dict) -> str:
    return urllib.parse.urlencode(params, safe="|")


def qids_for_titles(titles: list[str]) -> dict[str, str]:
    out = {}
    for i in range(0, len(titles), BATCH):
        chunk = titles[i:i + BATCH]
        params = {"action": "query", "format": "json", "formatversion": "2", "prop": "pageprops",
                  "ppprop": "wikibase_item", "redirects": "1", "titles": "|".join(t.replace("_", " ") for t in chunk)}
        s, d = fetch_json(f"{WIKI_API}?{_qs(params)}")
        if s == 200 and d:
            out.update(resolve_titles(d, chunk))
    return out


def get_entities(ids: list[str], props: str) -> dict:
    out = {}
    ids = [i for i in dict.fromkeys(ids) if i]
    for i in range(0, len(ids), BATCH):
        params = {"action": "wbgetentities", "format": "json", "ids": "|".join(ids[i:i + BATCH]),
                  "props": props, "languages": "en", "sitefilter": "enwiki"}
        s, d = fetch_json(f"{WD_API}?{_qs(params)}")
        if s == 200 and d and "entities" in d:
            out.update({k: v for k, v in d["entities"].items() if "missing" not in v})
    return out


def search_titles(name: str, limit: int = 3) -> list[str]:
    params = {"action": "query", "format": "json", "formatversion": "2", "list": "search",
              "srsearch": name, "srlimit": str(limit), "srnamespace": "0"}
    s, d = fetch_json(f"{WIKI_API}?{_qs(params)}")
    if s != 200 or not d:
        return []
    return [r["title"] for r in d.get("query", {}).get("search", [])]


# ------------------------------------------------------------------ main
def main():
    args = sys.argv[1:]
    refresh = "--refresh" in args
    only = args[args.index("--only") + 1] if "--only" in args else None
    companies = load_companies()
    stale = (datetime.now(timezone.utc) - timedelta(days=REFRESH_DAYS)).isoformat()
    todo = [c for c in companies if (only in (None, c["id"]))
            and (refresh or only or (c.get("wikidata") or {}).get("fetched_at", "") < stale)]
    stats = {"items": 0, "linked_by_search": [], "website_mismatch": [], "untrusted": [], "no_article": 0}

    # 1) find articles for companies that have none, by name, validated by website domain
    if "--no-search" not in args:
        for c in todo:
            if c.get("wikipedia") or not c.get("website") or (c.get("wikidata") or {}).get("searched_at", "") >= stale:
                continue
            c.setdefault("wikidata", {})["searched_at"] = now_iso()
            titles = search_titles(c["name"])
            if not titles:
                continue
            qids = qids_for_titles(titles)
            ents = get_entities(list(qids.values()), "claims|sitelinks")
            want = reg_domain(c["website"])
            for t in titles:
                e = ents.get(qids.get(t))
                if e and reg_domain(parse_company(e).get("website") or "") == want:
                    c["wikipedia"] = t.replace(" ", "_")
                    c["wikipedia_found_by"] = "search+domain"
                    stats["linked_by_search"].append(f"{c['name']} -> {t}")
                    print(f"  ~ {c['name']}: Wikipedia '{t}' (website domain matches)", flush=True)
                    break

    # 2) read the items
    with_article = [c for c in todo if c.get("wikipedia")]
    stats["no_article"] = len(todo) - len(with_article)
    qids = qids_for_titles([c["wikipedia"] for c in with_article])
    items = {k: parse_company(v) for k, v in get_entities(list(qids.values()), "labels|descriptions|claims|sitelinks").items()}
    places = get_entities([x for it in items.values() for x in (it["hq_item"], it["country_item"], it["parent_item"])],
                          "labels|claims")
    places = {k: parse_place(v) for k, v in places.items()}
    # countries of HQ cities, for their ISO codes
    more = [p["country_item"] for p in places.values() if p.get("country_item") and p["country_item"] not in places]
    places.update({k: parse_place(v) for k, v in get_entities(more, "labels|claims").items()})

    for c in with_article:
        qid = qids.get(c["wikipedia"])
        it = items.get(qid)
        if not it:
            continue
        stats["items"] += 1
        hq = places.get(it["hq_item"]) or {}
        country = places.get(it["country_item"]) or places.get(hq.get("country_item")) or {}
        hq_country = places.get(hq.get("country_item")) or country
        if hq_country.get("iso3") not in geo()["countries"]:   # only countries the site can name and draw
            hq_country = {}
        wd = {"qid": qid, "label": it["label"], "description": it["description"], "founded": it["founded"],
              "hq": hq.get("label"), "hq_country": hq_country.get("iso3"), "hq_coords": hq.get("coords"),
              "website": it["website"], "employees": it.get("employees"), "employees_as_of": it.get("employees_as_of"),
              "listed": it["listed"], "parent": (places.get(it["parent_item"]) or {}).get("label"),
              "fetched_at": now_iso(), "searched_at": (c.get("wikidata") or {}).get("searched_at")}
        c["wikidata"] = {k: v for k, v in wd.items() if v is not None}

        # An item whose website differs from the curated one is only trusted if its label is the
        # company's name (e.g. gs.com vs goldmansachs.com); otherwise the article may describe a
        # parent or a namesake, so nothing is filled from it and it is reported for review.
        mismatch = bool(c.get("website") and it["website"] and reg_domain(c["website"]) != reg_domain(it["website"]))
        if mismatch:
            stats["website_mismatch"].append(f"{c['name']}: {c['website']} vs Wikidata {it['website']}")
            names = {name_key(n) for n in [c["name"]] + c.get("aliases", []) if n}
            label = name_key(it.get("label") or "")
            if not label or not any(label == n or (len(n) >= 6 and n in label) for n in names):
                c["wikidata"]["untrusted"] = True
                stats["untrusted"].append(c["name"])
                continue

        # fill what the curated record leaves empty
        if not c.get("founded") and it["founded"]:
            c["founded"] = it["founded"]
        if not c.get("website") and safe_url(it["website"]):
            c["website"] = it["website"]
        hq_is_city = bool(hq.get("label")) and len(hq["label"]) <= 40 and not any(ch.isdigit() for ch in hq["label"])
        if not c.get("city") and not c.get("country") and hq_country.get("iso3"):
            # an HQ that is a building or street address ("200 West Street") gives coordinates, not a city name
            c["country"] = hq_country["iso3"]
            if hq_is_city:
                c["city"] = hq["label"]
            if hq.get("coords"):
                c["hq_coords"] = hq["coords"]
        elif not c.get("country") and hq_country.get("iso3"):
            c["country"] = hq_country["iso3"]
        if c.get("city") and not c.get("hq_coords") and hq.get("coords") and hq.get("label") == c["city"]:
            c["hq_coords"] = hq["coords"]
        if not c.get("employees") and it.get("employees"):
            c["employees"], c["employees_as_of"] = it["employees"], it.get("employees_as_of")
        if c.get("ownership") is None and it["listed"]:
            c["ownership"] = "Public"
        if not c.get("description") and it["description"]:
            c["description"] = it["description"]
        place(c, allow_network=True)

    for c in todo:
        if c.get("lat") is None:
            place(c, allow_network=True)
    save_geocode_cache()
    save_companies(companies)
    append_run({"at": now_iso(), "kind": "wikidata", **stats})
    print(f"Wikidata: {stats['items']} items read, {len(stats['linked_by_search'])} articles found by search, "
          f"{len(stats['website_mismatch'])} website mismatches, {len(stats['untrusted'])} items not trusted")
    for m in stats["website_mismatch"][:30]:
        print("  ? " + m)


if __name__ == "__main__":
    main()
