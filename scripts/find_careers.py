"""Follow each company's careers page to its job boards.

Every week, for every active company: fetch the homepage, follow up to four careers links
(and from those, "search jobs / open positions" links one level further; /careers, /jobs...
when the homepage links nothing), and detect every job board referenced on those pages:
Greenhouse, Lever, Ashby, Workable, Personio, Recruitee, SmartRecruiters, BambooHR, Breezy,
Workday, Oracle Recruiting, Eightfold. Careers pages that hide Greenhouse behind the company's
domain (?gh_jid=<id> links) are resolved through the job id. With --render (Playwright
installed), pages still without a board are opened in headless Chromium and the URLs they
request are scanned too.

A board found this way is not taken on trust: its postings are read and judged by
boards.assess() - they must name the company (full name or domain) and be about its sector.
Accepted boards are read every day, rejected ones go into the company's ats_rejected with the
reason, pending ones (nothing to judge yet) are judged again on later runs. Boards already
known are not judged twice, and a working board is never dropped because a page failed to
load. Known systems without a reader (iCIMS, Taleo, Avature...) are recorded as
ats_unsupported when the company has no readable board.

Companies with no board at all after this go to probe_ats.py.

Usage: python3 scripts/find_careers.py [--only ID] [--render]
"""
import html
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

import boards
from ats import FETCHERS, detect_all, fetch_board, readable
from common import BROWSER_UA, append_run, fetch, load_companies, now_iso, reg_domain, save_companies
from render import available as can_render, render_many

KEYWORDS = ["career", "jobs", "job-openings", "join-us", "join us", "joinus", "join the team", "join our team",
            "work-with-us", "work with us", "work at", "working at", "hiring", "open positions", "open roles",
            "opportunities", "vacanc", "students", "graduates", "early-careers", "early careers", "life at",
            "karriere", "stellen", "emplois", "carrières", "carrieres", "lavora con noi", "trabaja", "werken bij",
            "vacatures", "recrutement"]
SECOND_HOP = re.compile(r"search (all )?jobs|job search|all jobs|view (all )?(jobs|roles|positions|openings)|"
                        r"open (positions|roles)|current (openings|vacancies|opportunities)|vacancies|see (all )?"
                        r"(jobs|roles|openings)|experienced|professionals|explore (jobs|roles|opportunities)|"
                        r"apply now|find (a|your) (job|role)", re.I)
SKIP_LINK = re.compile(r"\.(pdf|jpg|jpeg|png|gif|zip|docx?)(\?|$)|linkedin\.com|facebook\.com|twitter\.com|x\.com/|"
                       r"instagram\.com|youtube\.com|glassdoor\.|indeed\.com", re.I)
JUDGE_MAX = 200          # postings read to judge a newly found board
FALLBACK_PATHS = ["/careers", "/careers/", "/jobs", "/join-us", "/about/careers", "/company/careers", "/career",
                  "/en/careers", "/work-with-us", "/join"]
GH_JID = re.compile(r"[?&]gh_jid=(\d+)")


def anchors(page: str, base: str):
    for m in re.finditer(r"<a\b[^>]*href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", page, re.S | re.I):
        href = html.unescape(m.group(1).strip())
        if href.startswith(("mailto:", "tel:", "javascript:")):
            continue
        text = html.unescape(re.sub(r"<[^>]+>", " ", m.group(2)))
        yield urljoin(base, href), re.sub(r"\s+", " ", text).strip().lower()


def careers_links(page: str, base: str, limit: int = 4) -> list[str]:
    home = reg_domain(base)
    scored = []
    for url, text in anchors(page, base):
        if SKIP_LINK.search(url) or not url.startswith("http"):
            continue
        u = url.lower()
        if not (any(k in u for k in KEYWORDS) or any(k in text for k in KEYWORDS)):
            continue
        same = reg_domain(url) == home
        scored.append((0 if same else 1, 0 if "career" in u or "career" in text else 1, len(url), url))
    out = []
    for *_, url in sorted(scored):
        if url not in out:
            out.append(url)
    return out[:limit]


def second_hop_links(page: str, base: str, limit: int = 3) -> list[str]:
    out = []
    for url, text in anchors(page, base):
        if url.startswith("http") and not SKIP_LINK.search(url) and SECOND_HOP.search(text) and url not in out:
            out.append(url)
    return out[:limit]


def greenhouse_from_jid(pages: list[str]) -> str | None:
    """Greenhouse board behind a custom careers page, from one of its ?gh_jid=<id> job links:
    the board whose postings include that job id."""
    jids = Counter(j for p in pages for j in GH_JID.findall(p))
    for jid, _ in jids.most_common(2):
        for host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
            s, _, page = fetch(f"https://{host}/embed/job_app?token={jid}", ua=BROWSER_UA)
            if s != 200:
                continue
            for ats, token in detect_all(page):
                if ats != "greenhouse":
                    continue
                try:
                    jobs = FETCHERS["greenhouse"](token)
                except Exception:
                    continue
                if any(j["external_id"] == jid for j in jobs):
                    return token
    return None


def gather(c: dict) -> dict:
    """Pages of the company's careers site: {careers_url, pages [(url, html)], links, status}."""
    site = c.get("website")
    start = site or c.get("careers_url")
    if not start:
        return {"status": "no_website", "pages": [], "links": []}
    status, final, home = fetch(start, ua=BROWSER_UA)
    if status != 200 and site and c.get("careers_url"):
        status, final, home = fetch(c["careers_url"], ua=BROWSER_UA)
    if status != 200:
        return {"status": f"site_http_{status}", "pages": [], "links": []}
    pages = [(final, home)]
    links = ([c["careers_url"]] if c.get("careers_url") and c["careers_url"] != final else []) + careers_links(home, final)
    links = list(dict.fromkeys(links))[:5]
    for url in links:
        s, f, p = fetch(url, ua=BROWSER_UA)
        if s == 200:
            pages.append((f, p))
            for url2 in second_hop_links(p, f):
                if url2 not in links and all(url2 != u for u, _ in pages):
                    s2, f2, p2 = fetch(url2, ua=BROWSER_UA)
                    if s2 == 200:
                        pages.append((f2, p2))
    if not links:
        for path in FALLBACK_PATHS:
            s, f, p = fetch(urljoin(final, path), ua=BROWSER_UA)
            if s == 200 and urlparse(f).path.rstrip("/") not in ("", "/") and len(p) > 500:
                pages.append((f, p))
                links = [f]
                break
    careers_url = links[0] if links else (c.get("careers_url") if not site else None)
    return {"status": "ok", "pages": pages, "links": links, "careers_url": careers_url}


def detections(texts: list[str], c: dict) -> list[tuple[str, str]]:
    """Every board referenced in the texts (readable ones first), minus rejected ones."""
    rejected = boards.rejected_keys(c)
    found = [f for f in dict.fromkeys(f for t in texts for f in detect_all(t)) if f"{f[0]}/{f[1]}" not in rejected]
    gh = greenhouse_from_jid(texts) if not any(a == "greenhouse" for a, _ in found) else None
    if gh and f"greenhouse/{gh}" not in rejected and ("greenhouse", gh) not in found:
        found.append(("greenhouse", gh))
    return sorted(found, key=lambda f: 0 if readable(*f) else 1)


def judge_boards(c: dict, found: list[tuple[str, str]], found_by: str) -> dict:
    """Judge every readable board not seen before; returns counts of verdicts."""
    tally = Counter()
    known = boards.known_keys(c)
    for ats, token in found:
        if not readable(ats, token) or f"{ats}/{token}" in known:
            continue
        try:
            jobs = fetch_board(ats, token, max_jobs=JUDGE_MAX)
        except Exception as e:      # the board did not answer: try again next week
            tally["unreachable"] += 1
            print(f"  ? {c['name']}: {ats}/{token} did not answer ({str(e)[:60]})", flush=True)
            continue
        verdict, why = boards.assess(c, ats, token, jobs)
        boards.record(c, ats, token, verdict, why, found_by)
        tally[verdict] += 1
        mark = {"accept": "+", "reject": "x", "pending": "~"}[verdict]
        print(f"  {mark} {c['name']}: {ats}/{token}: {why}", flush=True)
    return tally


def resolve(c: dict) -> Counter:
    g = gather(c)
    if g["status"] != "ok":
        if not boards.boards(c):
            c["careers_status"] = g["status"] if not (c.get("ats") and c.get("careers_status") == "ats_unsupported") \
                else "ats_unsupported"
        return Counter()
    if g.get("careers_url"):
        c["careers_url"] = g["careers_url"]
    texts = [u + "\n" + p for u, p in g["pages"]] + g["links"]
    found = detections(texts, c)
    tally = judge_boards(c, found, "careers_page")
    if not boards.boards(c):
        unsupported = next(((a, t) for a, t in found if not readable(a, t)), None)
        if unsupported:
            c["ats"] = {"type": unsupported[0], "token": unsupported[1], "found_by": "careers_page"}
            c["careers_status"] = "ats_unsupported"
        elif c.get("careers_url"):
            c["careers_status"] = "custom_page"
        else:
            c["careers_status"] = "not_found"
    return tally


def render_pass(companies: list[dict]) -> Counter:
    """Open careers pages that showed no readable board in Chromium; scan the URLs they request."""
    todo = [c for c in companies if not boards.boards(c) and c.get("careers_url")
            and c.get("careers_status") in ("custom_page", "ats_unsupported")]
    tally = Counter()
    if not todo or not can_render():
        return tally
    print(f"Rendering {len(todo)} careers pages…", flush=True)
    rendered = render_many([c["careers_url"] for c in todo])
    for c in todo:
        r = rendered.get(c["careers_url"])
        if not r or r.status != 200:
            continue
        found = detections(["\n".join(r.requests) + "\n" + r.html], c)
        tally.update(judge_boards(c, found, "render"))
    return tally


def main():
    args = sys.argv[1:]
    only = args[args.index("--only") + 1] if "--only" in args else None
    companies = load_companies()
    todo = [c for c in companies if only in (None, c["id"]) and c.get("status", "active") == "active"]
    print(f"Following the careers pages of {len(todo)} companies…", flush=True)

    def work(c):
        try:
            return resolve(c)
        except Exception as e:  # one broken site never stops the run
            print(f"  ! {c['name']}: {type(e).__name__}: {str(e)[:80]}", flush=True)
            return Counter({"error": 1})

    tally = Counter()
    with ThreadPoolExecutor(max_workers=8) as pool:
        for n, t in enumerate(pool.map(work, todo), 1):
            tally.update(t)
            if n % 25 == 0:
                print(f"  {n}/{len(todo)}", flush=True)
    for c in todo:
        c["careers_checked_at"] = now_iso()
    save_companies(companies)
    if "--render" in args:
        tally.update(render_pass(todo))
    for c in todo:
        boards.refresh_status(c)
    save_companies(companies)
    by_status = Counter(c.get("careers_status") or "unchecked" for c in companies)
    by_ats = Counter(b["type"] for c in companies for b in boards.accepted(c))
    append_run({"at": now_iso(), "kind": "careers_pages", "checked": len(todo), "boards": dict(tally),
                "status": dict(by_status), "accepted_boards": dict(by_ats)})
    print("Boards judged:", dict(tally))
    print(dict(by_status))
    print(dict(by_ats))


if __name__ == "__main__":
    main()
