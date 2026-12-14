"""Claude reads the careers pages that have no job board FinRadar can read (optional step).

Two modes:
  --discover  for companies whose careers page was not found (careers_status
              "not_found"), Claude picks the careers link among the homepage's own
              links. Only a link that really is on the page is accepted. Each company
              is asked at most once a month.
  (default)   every custom careers page (careers_status "custom_page") is opened in
              headless Chromium when Playwright is installed (job lists are often
              drawn by JavaScript). If the page loads a job board FinRadar can read,
              the board is judged on its postings like any other (boards.assess) and,
              accepted or pending, it replaces the page: Claude is not needed again.
              Otherwise Claude lists the roles on the page - only when the page's
              words changed since the last reading (digit-insensitive fingerprint).
              Job links must be links of the page; anything else becomes the page URL.

Output: data/page_jobs.json {company_id: {hash, checked_at, page_kind, source_url, jobs: [...]}},
read by fetch_jobs.py like any other board (new / closed roles included).

Without CLAUDE_CODE_OAUTH_TOKEN or ANTHROPIC_API_KEY only the rendering and job-board
detection run.

Usage: python3 scripts/careers_llm.py [--discover] [--only ID] [--limit N] [--force]
"""
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import llm
import boards
from ats import detect_all, fetch_board, readable
from common import BROWSER_UA, DATA, append_run, fetch, load_companies, load_json, now_iso, save_companies, save_json, sectors
from pagetext import page_to_text, stable_hash
from render import Rendered, available as can_render, render_many

READ_SYSTEM = """You read one careers page of a {kind} and list the open roles it advertises.
Rules:
- List only roles that are advertised on this page. Never invent or guess roles.
- title: the exact role title as written. url: the role's own link copied exactly from the <...> written after it on the page, or "" if it has none.
- location: as written ("" if not stated). work_mode: remote, hybrid, onsite or unknown.
- A general or speculative application ("send us your CV") is not a role.
- page_kind is one of:
  job_listings: the page lists one or more specific roles;
  no_open_roles: a careers page that says nothing is open right now;
  general_application_only: only a general application is offered;
  jobs_on_external_site: the roles are listed on another page or site (a job board, a "search all jobs" page): put its link in external_jobs_url;
  roles_not_visible: roles are said to exist but the list is not in the text;
  not_a_careers_page: the page is not about jobs."""

READ_SCHEMA = {
    "type": "object",
    "properties": {
        "page_kind": {"type": "string", "enum": ["job_listings", "no_open_roles", "general_application_only",
                                                  "jobs_on_external_site", "roles_not_visible", "not_a_careers_page"]},
        "external_jobs_url": {"type": "string"},
        "jobs": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "title": {"type": "string"}, "url": {"type": "string"}, "location": {"type": "string"},
                "department": {"type": "string"}, "employment_type": {"type": "string"},
                "work_mode": {"type": "string", "enum": ["remote", "hybrid", "onsite", "unknown"]},
            },
            "required": ["title", "url", "location", "department", "employment_type", "work_mode"],
            "additionalProperties": False,
        }},
    },
    "required": ["page_kind", "external_jobs_url", "jobs"],
    "additionalProperties": False,
}

DISCOVER_SYSTEM = """You get the links found on a company's homepage.
Choose the one link that leads to the company's careers, jobs or "join us" page, if any.
Answer with that URL copied exactly from the list, or "" when no link is about jobs."""

DISCOVER_SCHEMA = {
    "type": "object",
    "properties": {"careers_url": {"type": "string"},
                   "confidence": {"type": "string", "enum": ["high", "medium", "low", "none"]}},
    "required": ["careers_url", "confidence"],
    "additionalProperties": False,
}


def kind_of(c: dict) -> str:
    labels = [sectors()["sectors"][s]["label"].lower() for s in c.get("sectors", {}) if s in sectors()["sectors"]]
    return f"finance company ({', '.join(labels)})" if labels else "finance company"


def get_page(url: str) -> Rendered:
    if can_render():
        return render_many([url])[url]
    status, final, page = fetch(url, ua=BROWSER_UA)
    return Rendered(status, final, page, [])


def board_in(text: str, c: dict):
    """Judge the readable boards referenced by the text (page HTML + the URLs it requested) on
    their postings (boards.assess); returns (ats, token, verdict) of the first one accepted or
    pending, else None. Rejected boards go into the company's ats_rejected."""
    for ats, token in detect_all(text):
        if not readable(ats, token) or f"{ats}/{token}" in boards.known_keys(c):
            continue
        try:
            jobs = fetch_board(ats, token, max_jobs=200)
        except Exception:
            continue
        verdict, why = boards.assess(c, ats, token, jobs)
        boards.record(c, ats, token, verdict, why, "render")
        print(f"  {verdict}: {c['name']}: {ats}/{token}: {why}", flush=True)
        if verdict in ("accept", "pending"):
            return ats, token, verdict
    return None


def discover(c: dict) -> dict:
    status, final, home = fetch(c["website"], ua=BROWSER_UA)
    res = {"llm_checked_at": now_iso()}
    if status != 200:
        return res
    _, links = page_to_text(home, final)
    cands = sorted(u for u in links if u.startswith("http"))[:250]
    if not cands:
        return res
    host = urlparse(final).netloc.removeprefix("www.")
    out = llm.structured(DISCOVER_SYSTEM, f"Company: {c['name']} ({host})\nLinks on the homepage:\n" + "\n".join(cands),
                         DISCOVER_SCHEMA, max_tokens=1000)
    if out and out["careers_url"] in links and out["confidence"] in ("high", "medium"):
        res.update(careers_url=out["careers_url"], careers_status="custom_page", careers_found_by="claude")
    return res


def read_page(c: dict, r: Rendered, hop: int = 0):
    """(page_jobs entry or None, company updates)."""
    text, links = page_to_text(r.html, r.final_url)
    h = stable_hash(text)
    if len(text) < 200:
        return {"hash": h, "checked_at": now_iso(), "page_kind": "empty_page", "jobs": [], "source_url": r.final_url}, {}
    out = llm.structured(READ_SYSTEM.format(kind=kind_of(c)),
                         f"Company: {c['name']}\nPage URL: {r.final_url}\n\nPage text:\n{text}", READ_SCHEMA,
                         max_tokens=12000)
    if out is None:
        return {"hash": h, "checked_at": now_iso(), "page_kind": "refused", "jobs": [], "source_url": r.final_url}, {}
    ext = out["external_jobs_url"].strip()
    if out["page_kind"] == "jobs_on_external_site" and ext in links and hop == 0:
        r2 = get_page(ext)
        if r2.status == 200:
            hit = board_in(ext + "\n" + "\n".join(r2.requests) + "\n" + r2.html, c)
            if hit:
                return None, {"board": hit}
            entry, upd = read_page(c, r2, hop=1)
            if entry is not None:
                entry["hash"] = h          # keep watching the company's own page for changes
            return entry, upd
    jobs, seen = [], set()
    for j in out["jobs"]:
        title = " ".join(j["title"].split())
        if not title or title.lower() in seen:
            continue
        seen.add(title.lower())
        url = j["url"].strip()
        jobs.append({**j, "title": title, "url": url if url in links else r.final_url})
    return {"hash": h, "checked_at": now_iso(), "page_kind": out["page_kind"], "jobs": jobs,
            "source_url": r.final_url}, {}


def safe(fn, *args):
    try:
        return fn(*args)
    except llm.BudgetExceeded as e:
        print(f"  ! stopped: {e}", flush=True)
        return None
    except Exception as e:
        name = next((a["name"] for a in args if isinstance(a, dict) and "name" in a), "")
        print(f"  ! {name}: {type(e).__name__}: {str(e)[:160]}", flush=True)
        return None


def main():
    args = sys.argv[1:]
    only = args[args.index("--only") + 1] if "--only" in args else None
    limit = int(args[args.index("--limit") + 1]) if "--limit" in args else None
    force = "--force" in args
    enabled = llm.backend() is not None
    if not enabled:
        print("No Claude credentials: only rendering and job-board detection run.")
    companies = load_companies()
    page_jobs = load_json(DATA / "page_jobs.json", {})

    if "--discover" in args:
        if not enabled:
            return
        month_ago = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        todo = [c for c in companies if c.get("careers_status") == "not_found" and c.get("website")
                and only in (None, c["id"]) and c.get("llm_checked_at", "") < month_ago][:limit]
        print(f"Claude looks for the careers link of {len(todo)} companies", flush=True)
        found = 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            for c, upd in zip(todo, pool.map(lambda c: safe(discover, c), todo)):
                c.update(upd or {})
                if (upd or {}).get("careers_url"):
                    found += 1
                    print(f"  + {c['name']}: {upd['careers_url']}", flush=True)
        save_companies(companies)
        append_run({"at": now_iso(), "kind": "careers_discover", "asked": len(todo), "found": found,
                    "usage": llm.USAGE.summary()})
        return

    todo = [c for c in companies if c.get("careers_status") == "custom_page" and c.get("careers_url")
            and c.get("status", "active") == "active" and only in (None, c["id"])][:limit]
    print(f"Opening {len(todo)} careers pages{'' if can_render() else ' (plain download: Playwright not installed)'}",
          flush=True)
    urls = list(dict.fromkeys(c["careers_url"] for c in todo))
    rendered = render_many(urls) if can_render() else {u: Rendered(*fetch(u, ua=BROWSER_UA), []) for u in urls}

    stats = {"pages": len(todo), "read": 0, "unchanged": 0, "errors": 0, "switched_to_board": 0, "roles": 0}
    to_read = []
    for c in todo:
        r = rendered.get(c["careers_url"])
        if not r or r.status != 200:
            stats["errors"] += 1
            continue
        hit = board_in("\n".join(r.requests) + "\n" + r.html, c)
        if hit:
            page_jobs.pop(c["id"], None)
            stats["switched_to_board"] += 1
            continue
        prev = page_jobs.get(c["id"])
        if prev and not force and stable_hash(page_to_text(r.html, r.final_url)[0]) == prev.get("hash"):
            stats["unchanged"] += 1
            continue
        to_read.append((c, r))

    if enabled and to_read:
        print(f"Claude reads {len(to_read)} new or changed pages", flush=True)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda cr: (cr[0], safe(read_page, cr[0], cr[1])), to_read))
        for c, res in results:
            if res is None:
                stats["errors"] += 1
                continue
            entry, upd = res
            stats["read"] += 1
            if upd:
                page_jobs.pop(c["id"], None)
                stats["switched_to_board"] += 1
            elif entry is not None:
                page_jobs[c["id"]] = entry
                stats["roles"] += len(entry["jobs"])
                print(f"  - {c['name']}: {entry['page_kind']}, {len(entry['jobs'])} roles", flush=True)

    save_companies(companies)
    save_json(DATA / "page_jobs.json", dict(sorted(page_jobs.items())))
    append_run({"at": now_iso(), "kind": "careers_llm", **stats, "usage": llm.USAGE.summary()})
    print(f"Done: {stats}")


if __name__ == "__main__":
    main()
