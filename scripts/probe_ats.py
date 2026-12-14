"""Last resort for companies whose careers page, once followed (find_careers.py), showed no
job board FinRadar can read: query the Greenhouse (US and EU), Ashby and Lever (US and EU)
public APIs directly, with likely board tokens built from the company's name, aliases, id
and website.

Nothing is accepted because a board exists under that name. The postings are read and the
board is judged by boards.assess() in strict mode:
  - the postings must carry the company's full name (6+ letters) or its website domain, and
  - at least half of them must be about the company's sector (quant finance, commodities
    trading or investment banking; the company's own name is blanked first, so that
    "Flow Traders" does not count as "trader").
A board that fails goes into the company's ats_rejected list with the reason and is never
queried again; boards rejected by hand in the seed are skipped too. An empty board, or one
or two postings that are not about the sector, prove nothing either way and are not recorded.

Each company is probed at most every 28 days (probed_at), unless --force.

Usage: python3 scripts/probe_ats.py [--force] [--only ID]
"""
import re
import sys
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import boards
from ats import FETCHERS
from common import append_run, load_companies, norm, now_iso, save_companies

GENERIC = {"capital", "trading", "group", "bank", "global", "international", "partners", "management", "asset",
           "investment", "investments", "securities", "financial", "energy", "markets", "the", "first", "national",
           "general", "commodities", "advisors", "research", "technologies", "fund", "holdings", "china", "royal"}
REPROBE_DAYS = 28


def tokens_for(c: dict) -> list[str]:
    names = [re.sub(r"\(.*?\)", "", n).strip() for n in [c["name"]] + c.get("aliases", [])]
    cands = [c["id"], c["id"].replace("-", "")]
    for n in names:
        words = [w for w in re.split(r"[^A-Za-z0-9]+", unicodedata.normalize("NFKD", n)) if w]
        cands.append(norm(n))
        if words and len(words[0]) >= 4 and words[0].lower() not in GENERIC:
            cands.append(words[0].lower())
        if len(words) >= 2:
            cands.append("-".join(w.lower() for w in words))
    host = urlparse(c.get("website") or "").netloc.lower().removeprefix("www.")
    if host:
        stem = host.split(".")[0]
        cands += [stem, stem.replace("-", "")]
    out = []
    for t in cands:
        if len(t) >= 3 and t not in out and t not in GENERIC:
            out.append(t)
    return out[:10]


def candidates(c: dict) -> list[tuple[str, str]]:
    # one Greenhouse call covers US and EU boards (the API is the same); Lever has an EU API of its own
    out = []
    for token in tokens_for(c):
        out += [("greenhouse", token), ("ashby", token), ("lever", token), ("lever", f"eu:{token}")]
    return out


def eu_greenhouse(tok: str, jobs: list) -> str:
    """A Greenhouse board whose postings live on job-boards.eu.greenhouse.io is recorded as eu:token."""
    if any("://job-boards.eu.greenhouse.io/" in (j.get("url") or "") for j in jobs):
        return f"eu:{tok}"
    return tok


def probe(c: dict) -> Counter:
    """Judge every candidate board that has postings; stop at the first accepted one."""
    tally = Counter()
    for ats, tok in candidates(c):
        known = boards.known_keys(c)
        if f"{ats}/{tok}" in known or (ats == "greenhouse" and f"greenhouse/eu:{tok}" in known):
            continue
        try:
            jobs = FETCHERS[ats](tok)
        except Exception:          # no board under this token (404) or no answer
            continue
        if not jobs:
            continue
        if ats == "greenhouse":
            tok = eu_greenhouse(tok, jobs)
        verdict, why = boards.assess(c, ats, tok, jobs, strict=True)
        if verdict == "pending":
            continue
        boards.record(c, ats, tok, verdict, why, "probe")
        tally[verdict] += 1
        mark = "+" if verdict == "accept" else "x"
        print(f"  {mark} {c['name']}: {ats}/{tok}: {why}", flush=True)
        if verdict == "accept":
            break
    return tally


def main():
    args = sys.argv[1:]
    force = "--force" in args
    only = args[args.index("--only") + 1] if "--only" in args else None
    since = (datetime.now(timezone.utc) - timedelta(days=REPROBE_DAYS)).isoformat()
    companies = load_companies()
    todo = [c for c in companies if not boards.boards(c) and c.get("status", "active") == "active"
            and (only in (None, c["id"])) and (force or only or c.get("probed_at", "") < since)]
    print(f"Probing {len(todo)} companies with no job board on their careers pages…", flush=True)

    def work(c):
        try:
            return probe(c)
        except Exception as e:
            print(f"  ! {c['name']}: {type(e).__name__}: {e}", flush=True)
            return Counter()

    tally = Counter()
    with ThreadPoolExecutor(max_workers=8) as pool:
        for c, t in zip(todo, pool.map(work, todo)):
            c["probed_at"] = now_iso()
            tally.update(t)
    save_companies(companies)
    found = [f"{c['name']}: {b['type']}/{b['token']}" for c in todo for b in boards.accepted(c) if b.get("found_by") == "probe"]
    append_run({"at": now_iso(), "kind": "probe", "probed": len(todo), "accepted": tally["accept"],
                "rejected": tally["reject"], "found": found})
    print(f"Accepted {tally['accept']} boards, rejected {tally['reject']} namesakes.")


if __name__ == "__main__":
    main()
