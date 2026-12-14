"""Build or update data/companies.json from the curated seed (seed/companies.json).

The seed holds what a human decided: name, sectors and categories, HQ, website,
Wikipedia article, aliases, sources, and ATS boards seen in public job links.
data/companies.json is the living database the pipeline writes to (careers
status, discovered boards, Wikidata facts, coordinates...).

Running this again is safe: seed fields overwrite, pipeline fields are kept,
and companies added by discover_companies.py (not in the seed) stay.

Usage: python3 scripts/build_seed.py
"""
from ats import readable
from common import SEED, load_companies, load_json, save_companies, today
from places import place

SEED_FIELDS = ("name", "sectors", "city", "country", "website", "wikipedia", "aliases", "role_filter", "status",
               "parent", "careers_url", "style", "memberships", "ownership", "note")


def main():
    seed = load_json(SEED / "companies.json", [])
    companies = {c["id"]: c for c in load_companies()}
    first_build = not companies
    for s in seed:
        is_new = s["id"] not in companies
        c = companies.setdefault(s["id"], {"id": s["id"]})
        for k in SEED_FIELDS:
            if k in s:
                c[k] = s[k]
            elif k in ("city", "country", "website", "wikipedia", "careers_url", "parent", "style", "ownership", "note"):
                c.setdefault(k, None)
        c.setdefault("aliases", [])
        c.setdefault("role_filter", "all")
        c.setdefault("status", "active")
        c["sources"] = sorted(set(c.get("sources", [])) | set(s.get("sources", [])))
        if is_new and not first_build:      # added to the seed later: tagged New on the site
            c["added_at"] = today()
        # A board from the seed is applied when it is new or was changed by hand in the seed; the
        # pipeline may later retire it (a board that stopped existing), and that is not undone here.
        if s.get("ats") and s["ats"] != c.get("seed_ats"):
            c["ats"] = s["ats"]
            c["careers_status"] = "ats" if readable(s["ats"]["type"], s["ats"]["token"]) else "ats_unsupported"
            c["seed_ats"] = s["ats"]
        if s.get("ats_extra") and s["ats_extra"] != c.get("seed_ats_extra"):
            c["ats_extra"] = s["ats_extra"]
            c["seed_ats_extra"] = s["ats_extra"]
        if s.get("ats_rejected"):
            c["ats_rejected"] = s["ats_rejected"]
        # a board rejected by hand (a namesake found by the probe) is dropped at once
        rejected = {(r.get("type"), r.get("token")) for r in c.get("ats_rejected", [])}
        if c.get("ats") and (c["ats"].get("type"), c["ats"].get("token")) in rejected:
            c["ats"], c["careers_status"] = None, None
        if c.get("ats_extra"):
            c["ats_extra"] = [b for b in c["ats_extra"] if (b.get("type"), b.get("token")) not in rejected]
        c.setdefault("careers_status", None)
        place(c)
    out = list(companies.values())
    save_companies(out)
    on_map = sum(c.get("lat") is not None for c in out)
    print(f"{len(out)} companies ({len(seed)} in the seed), {on_map} placed on the globe")


if __name__ == "__main__":
    main()
