"""Weekly: re-read the public company lists and add the companies that are new on them.

For every live source in config/sources.json (Wikipedia lists for investment
banking, the Kadoa and Northwestern FinTech lists for quant firms, the
TradingInterview directory for commodity traders):

  - an entry that matches a tracked company (same Wikipedia article, website
    domain, name or alias) records the source on that company, and fills its
    website when the list shows it and it is still missing;
  - job links in a list (Kadoa, Northwestern) point at job boards: each board not seen
    before is judged on its postings like any other (boards.assess: they must name the
    company and be about its sector) - accepted, rejected into ats_rejected, or pending;
  - an entry that matches nothing is added as a new company, tagged "New" on the
    site for 30 days. Its HQ, founding year and website come from the next steps
    (enrich_wikidata.py), its careers page and ATS from find_careers.py / probe_ats.py;
  - names listed in config/ignore.json are never added (deliberate exclusions);
  - companies that disappear from a list are only reported, never deleted.

A list that suddenly parses to far fewer entries than last time (layout change,
partial page) is skipped for this run.

Usage: python3 scripts/discover_companies.py [--dry-run] [--only SOURCE]
"""
import sys

import boards
from ats import fetch_board, readable
from common import (CONFIG, DATA, append_run, host_of, load_companies, load_json, name_key, now_iso,
                    reg_domain, safe_url, save_companies, save_json, sectors, slugify, today)
from places import approx_from_text, place
from sources import read_source, source_config

MIN_SHARE = 0.6  # a list that shrinks below 60% of its last size is treated as a parse failure


class Index:
    def __init__(self, companies):
        self.by_wiki, self.by_domain, self.by_name = {}, {}, {}
        for c in companies:
            self.add(c)

    def add(self, c):
        if c.get("wikipedia"):
            self.by_wiki.setdefault(c["wikipedia"].replace(" ", "_").lower(), c)
        for w in c.get("website_aliases", []) + ([c["website"]] if c.get("website") else []):
            d = reg_domain(w)
            if d:
                self.by_domain.setdefault(d, c)
        for n in [c["name"]] + c.get("aliases", []):
            k = name_key(n)
            if len(k) >= 2:
                self.by_name.setdefault(k, c)

    def match(self, e):
        if e.get("wikipedia"):
            c = self.by_wiki.get(e["wikipedia"].replace(" ", "_").lower())
            if c:
                return c
        if e.get("website"):
            c = self.by_domain.get(reg_domain(e["website"]))
            if c:
                return c
        for n in [e["name"]] + e.get("aliases", []):
            c = self.by_name.get(name_key(n))
            if c:
                return c
        return None


def unique_id(base: str, ids: set) -> str:
    cid = base or "company"
    n = 2
    while cid in ids:
        cid = f"{base}-{n}"
        n += 1
    ids.add(cid)
    return cid


def judge_evidence(c: dict, evidence, key: str, dry: bool) -> list[str]:
    """Judge the boards a list links to for this company; returns the accepted ones."""
    added = []
    for ats, token in evidence or []:
        if dry or not readable(ats, token) or "private" in token.lower() or f"{ats}/{token}" in boards.known_keys(c):
            continue
        try:
            jobs = fetch_board(ats, token, max_jobs=200)
        except Exception:
            continue
        verdict, why = boards.assess(c, ats, token, jobs)
        boards.record(c, ats, token, verdict, why, f"source:{key}")
        print(f"    {verdict}: {ats}/{token}: {why}", flush=True)
        if verdict == "accept":
            added.append(f"{c['name']}: {ats}/{token}")
    return added


def main():
    dry = "--dry-run" in sys.argv
    only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else None
    companies = load_companies()
    ids = {c["id"] for c in companies}
    index = Index(companies)
    ignore = load_json(CONFIG / "ignore.json", {})
    state = load_json(DATA / "sources_state.json", {})
    stats = {"sources_ok": 0, "sources_failed": {}, "new": [], "gone": {}, "boards_added": []}

    for key, cfg in source_config().items():
        if not cfg.get("live") or (only and key != only):
            continue
        try:
            entries = read_source(key)
        except Exception as e:  # network, layout: never fatal
            stats["sources_failed"][key] = f"{type(e).__name__}: {e}"[:200]
            print(f"! {key}: {e}", flush=True)
            continue
        last = state.get(key, {}).get("count", 0)
        if not entries or (last and len(entries) < MIN_SHARE * last):
            stats["sources_failed"][key] = f"parsed {len(entries)} entries vs {last} last time: skipped"
            print(f"! {key}: parsed {len(entries)} entries vs {last} last time, skipping", flush=True)
            continue
        stats["sources_ok"] += 1
        sector = cfg["sector"]
        skip = {name_key(n) for n in ignore.get(key, {})}
        seen_ids = set()
        print(f"{key}: {len(entries)} entries", flush=True)
        for e in entries:
            if name_key(e["name"]) in skip:
                continue
            e["website"], e["careers_url"] = safe_url(e.get("website")), safe_url(e.get("careers_url"))
            c = index.match(e)
            if c is None:
                cid = unique_id(slugify(e["name"]), ids)
                # big diversified employers (banks, oil majors, asset managers...) only show the roles
                # relevant to the sector; specialists show all their roles
                diversified = e.get("diversified") or e["category"] in sectors()["sectors"][sector].get(
                    "diversified_categories", [])
                c = {"id": cid, "name": e["name"], "sectors": {sector: e["category"]},
                     "role_filter": "sector" if diversified else "all",
                     "status": "active", "website": e.get("website"), "wikipedia": e.get("wikipedia"),
                     "aliases": sorted({a for a in e.get("aliases", []) if a and a != e["name"]}),
                     "sources": [], "added_at": today(), "city": None, "country": None,
                     "careers_url": e.get("careers_url"), "ats": None, "careers_status": None}
                stats["boards_added"] += judge_evidence(c, e.get("evidence"), key, dry)
                if e.get("location"):
                    approx_from_text(c, [e["location"]])
                place(c)
                companies.append(c)
                index.add(c)
                stats["new"].append(f"{c['name']} ({sector}/{e['category']})")
                print(f"  + NEW {c['name']} ({sector}/{e['category']})", flush=True)
            else:
                if sector not in c.setdefault("sectors", {}):
                    # listed in a new sector: keep it, but only show relevant roles there
                    c["sectors"][sector] = e["category"]
                if not c.get("website") and e.get("website"):
                    c["website"] = e["website"]
                if not c.get("careers_url") and e.get("careers_url") and host_of(e["careers_url"]) != host_of(c.get("website")):
                    c["careers_url"] = e["careers_url"]
                if e.get("evidence"):
                    stats["boards_added"] += judge_evidence(c, e["evidence"], key, dry)
                if not (c.get("city") or c.get("country")) and e.get("location"):
                    approx_from_text(c, [e["location"]])
            if key not in c.setdefault("sources", []):
                c["sources"].append(key)
            seen_ids.add(c["id"])

        gone = sorted(c["name"] for c in companies if key in c.get("sources", []) and c["id"] not in seen_ids)
        if gone:
            stats["gone"][key] = gone
            print(f"  no longer listed: {', '.join(gone)}", flush=True)
        state[key] = {"count": len(entries), "checked_at": now_iso()}

    print(f"Done: {stats['sources_ok']} sources read, {len(stats['new'])} new companies, "
          f"{len(stats['boards_added'])} boards from source evidence")
    if dry:
        return
    save_companies(companies)
    save_json(DATA / "sources_state.json", state)
    append_run({"at": now_iso(), "kind": "discover", **stats})


if __name__ == "__main__":
    main()
