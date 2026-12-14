"""Second pass for companies whose careers page did not reveal a readable ATS
(job lists rendered by JavaScript, careers pages on another domain, no link...):
query the Greenhouse (US and EU), Ashby and Lever (US and EU) public APIs
directly with likely board tokens built from the company name, aliases,
id and website.

A board is accepted only if it clearly belongs to the company:
  - its postings contain the company's full name (or an alias) or its website
    domain - short names (under 6 letters, e.g. "IMC", "DRW") only count
    through the domain, and
  - its postings are about the company's sector(s): at least half of the sampled
    postings have a sector word (config/sectors.json "vocab") in the title, or
    two different sector words in the department and opening of the description.
    The company's own name is blanked first ("Flow Traders" must not count as
    "trader"), so a namesake in another industry is rejected.
A board with no open postings is never accepted (there is nothing to check).
Namesakes rejected by hand go in the company's `ats_rejected` list
([{"type": "greenhouse", "token": "...", "reason": "..."}]) and are never probed again.

Each company is probed at most every 28 days (probed_at), unless --force.

Usage: python3 scripts/probe_ats.py [--force] [--only ID]
"""
import re
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from ats import FETCHERS, greenhouse_board
from common import append_run, load_companies, norm, now_iso, reg_domain, save_companies, sectors

SKIP_STATUS = {"ats"}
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


def strong_keys(c: dict) -> list[str]:
    """Identifiers that are hard to collide on: full names (6+ letters) and the website domain."""
    keys = {norm(re.sub(r"\(.*?\)", "", n)) for n in [c["name"]] + c.get("aliases", [])}
    keys = {k for k in keys if len(k) >= 6}
    if c.get("website"):
        keys.add(reg_domain(c["website"]))
    return [k for k in keys if k]


def vocab_for(c: dict) -> re.Pattern:
    secs = sectors()["sectors"]
    parts = [secs[s]["vocab"] for s in (c.get("sectors") or {}) if s in secs] or [secs["ib"]["vocab"]]
    return re.compile("|".join(parts), re.I)


def _name_blanker(c: dict) -> re.Pattern | None:
    names = sorted({re.sub(r"\(.*?\)", "", n).strip() for n in [c["name"]] + c.get("aliases", [])}, key=len, reverse=True)
    names = [n for n in names if len(n) >= 2]
    return re.compile("|".join(re.escape(n) for n in names), re.I) if names else None


def about_sector(c: dict, job: dict, vocab: re.Pattern, blank: re.Pattern | None) -> bool:
    title = job.get("title") or ""
    rest = f"{job.get('department') or ''} {(job.get('description') or '')[:1500]}"
    if blank:
        title, rest = blank.sub(" ", title), blank.sub(" ", rest)
    if vocab.search(title):
        return True
    return len({m.group(0).lower() for m in vocab.finditer(rest)}) >= 2


def belongs(c: dict, jobs: list[dict]) -> bool:
    """The postings name the company (full name or domain) and are about its sector."""
    if not jobs:
        return False
    sample = jobs[:15]
    blob = " ".join(f"{j.get('url') or ''} {j.get('title') or ''} {(j.get('description') or '')[:4000]}" for j in sample)
    flat, low = norm(blob), blob.lower()
    strong = any((k in low) if "." in k else (k in flat) for k in strong_keys(c))
    if not strong:
        return False
    vocab, blank = vocab_for(c), _name_blanker(c)
    share = sum(about_sector(c, j, vocab, blank) for j in sample) / len(sample)
    return share >= 0.5


def probe(c: dict):
    rejected = {f"{r['type']}/{r['token']}" for r in c.get("ats_rejected", [])}
    for token in tokens_for(c):
        for gh in (token, f"eu:{token}"):
            if f"greenhouse/{gh}" in rejected:
                continue
            if not greenhouse_board(gh):      # cheap existence check before reading the postings
                continue
            try:
                jobs = FETCHERS["greenhouse"](gh)
            except Exception:
                continue
            if belongs(c, jobs):
                return {"type": "greenhouse", "token": gh, "found_by": "probe"}, len(jobs)
        for ats, tok in (("ashby", token), ("lever", token), ("lever", f"eu:{token}")):
            if f"{ats}/{tok}" in rejected:
                continue
            try:
                jobs = FETCHERS[ats](tok)
            except Exception:
                continue
            if belongs(c, jobs):
                return {"type": ats, "token": tok, "found_by": "probe"}, len(jobs)
    return None, 0


def main():
    args = sys.argv[1:]
    force = "--force" in args
    only = args[args.index("--only") + 1] if "--only" in args else None
    since = (datetime.now(timezone.utc) - timedelta(days=REPROBE_DAYS)).isoformat()
    companies = load_companies()
    todo = [c for c in companies if c.get("careers_status") not in SKIP_STATUS and c.get("status", "active") == "active"
            and (only in (None, c["id"])) and (force or only or c.get("probed_at", "") < since)]
    print(f"Probing {len(todo)} companies…", flush=True)
    found = []

    def work(c):
        try:
            return probe(c)
        except Exception as e:
            print(f"  ! {c['name']}: {type(e).__name__}: {e}", flush=True)
            return None, 0

    with ThreadPoolExecutor(max_workers=8) as pool:
        for c, (hit, n) in zip(todo, pool.map(work, todo)):
            c["probed_at"] = now_iso()
            if hit:
                c.update(ats=hit, careers_status="ats", open_jobs_at_detection=n)
                found.append(f"{c['name']}: {hit['type']}/{hit['token']} ({n} roles)")
                print(f"  + {c['name']}: {hit['type']}/{hit['token']} ({n} roles)", flush=True)
    save_companies(companies)
    append_run({"at": now_iso(), "kind": "probe", "probed": len(todo), "found": found})
    print(f"Found {len(found)} more boards.")


if __name__ == "__main__":
    main()
