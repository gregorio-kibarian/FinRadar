"""Build or update data/companies.json from the curated seed (seed/companies.json).

The seed holds what a human decided: name, sectors and categories, HQ, website,
Wikipedia article, aliases, sources, and ATS boards seen in public job links.
data/companies.json is the living database the pipeline writes to (careers
status, discovered boards, Wikidata facts, coordinates...).

Running this again is safe: seed fields overwrite, pipeline fields are kept,
and companies added by discover_companies.py (not in the seed) stay.

Usage: python3 scripts/build_seed.py
"""
import boards
from ats import readable
from common import SEED, load_companies, load_json, save_companies, today
from places import place

SEED_FIELDS = ("name", "sectors", "city", "country", "website", "wikipedia", "aliases", "role_filter", "status",
               "parent", "careers_url", "style", "memberships", "ownership", "note")


def add_seed_board(c: dict, b: dict) -> None:
    key = boards.bkey(b)
    if key in boards.known_keys(c):
        return
    board = {"type": b["type"], "token": b["token"], "found_by": "seed"}
    if readable(b["type"], b["token"]):
        boards.set_boards(c, boards.boards(c) + [board])
    elif not boards.boards(c):          # a system FinRadar cannot read (iCIMS, Taleo...): shown as such
        c["ats"] = board
        c["careers_status"] = "ats_unsupported"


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
        # Boards from the seed join the company's boards when they are new or were changed by hand
        # in the seed; like any board they are published only once their postings pass the check
        # (boards.assess, in fetch_jobs.py). What the pipeline did since (a board retired, rejected
        # or accepted) is not undone here.
        seed_boards = [b for b in [s.get("ats")] + list(s.get("ats_extra") or []) if b]
        if seed_boards != c.get("seed_boards"):
            for b in seed_boards:
                add_seed_board(c, b)
            c["seed_boards"] = seed_boards
        # boards rejected by hand in the seed (namesakes) join the automatic rejections and are dropped
        if s.get("ats_rejected"):
            hand = {boards.bkey(r): dict(r, by="hand") for r in s["ats_rejected"]}
            auto = [r for r in c.get("ats_rejected") or [] if boards.bkey(r) not in hand]
            c["ats_rejected"] = auto + list(hand.values())
            boards.set_boards(c, [b for b in boards.boards(c) if boards.bkey(b) not in hand])
            if c.get("ats") and boards.bkey(c["ats"]) in hand:
                c["ats"] = None
        boards.refresh_status(c)
        c.setdefault("careers_status", None)
        place(c)
    out = list(companies.values())
    save_companies(out)
    on_map = sum(c.get("lat") is not None for c in out)
    print(f"{len(out)} companies ({len(seed)} in the seed), {on_map} placed on the globe")


if __name__ == "__main__":
    main()
