"""Find each company's careers page and ATS, starting from its website.

For every company not resolved yet: fetch the homepage, look for an ATS
reference or a careers link, follow up to four careers links (and, from those,
"search jobs / open positions" links one level further), and detect the ATS
on every page. /careers, /jobs... are tried when the homepage links nothing.

A detected ATS is kept only if its public API answers. Pages that use
Greenhouse behind the company's own domain (job links with ?gh_jid=<id>) are
resolved through Greenhouse's job-application embed, and the board is accepted
only if that job id is on it. Known systems without a reader (iCIMS, Taleo,
Avature...) are recorded as ats_unsupported.

With --render (Playwright installed), careers pages still unresolved are
opened in headless Chromium and the URLs they request are scanned for an ATS.

Writes careers_url, ats {type, token, found_by} and careers_status into
data/companies.json. Statuses ats / ats_unsupported / no_website are final;
custom_page, not_found and site errors are retried on the next run.

Usage: python3 scripts/find_careers.py [--refresh] [--only ID] [--render]
"""
import html
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

from ats import FETCHERS, detect_all, readable, verify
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
FINAL = {"ats", "ats_unsupported", "no_website"}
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


def greenhouse_from_jid(pages: list[str]):
    """Greenhouse board behind a custom careers page, from one of its ?gh_jid=<id> job links."""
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
                    return token, len(jobs)
    return None


def judge(found, careers_url, memo: dict):
    """Turn a detection into a result dict, or None if nothing usable."""
    if not found:
        return None
    ats, token = found
    if readable(ats, token):
        if found not in memo:
            memo[found] = verify(ats, token)
        n = memo[found]
        if n is not None:
            return {"careers_url": careers_url, "ats": {"type": ats, "token": token, "found_by": "careers_page"},
                    "careers_status": "ats", "open_jobs_at_detection": n}
        return None
    return {"careers_url": careers_url, "ats": {"type": ats, "token": token, "found_by": "careers_page"},
            "careers_status": "ats_unsupported"}


def rejected_boards(c: dict) -> set[str]:
    """Boards checked by hand and rejected for this company (namesakes): never accepted again."""
    return {f"{r.get('type')}/{r.get('token')}" for r in c.get("ats_rejected", [])}


def resolve(c: dict) -> dict:
    site = c.get("website")
    if not site:
        return {"careers_status": "no_website"} if not c.get("careers_url") else resolve_from(c["careers_url"], c)
    status, final, home = fetch(site, ua=BROWSER_UA)
    if status != 200:
        if c.get("careers_url"):
            return resolve_from(c["careers_url"], c)
        return {"careers_status": f"site_http_{status}"}
    pages = [(final, home)]
    links = ([c["careers_url"]] if c.get("careers_url") else []) + careers_links(home, final)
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
    return conclude(pages, links, rejected_boards(c))


def resolve_from(careers_url: str, c: dict) -> dict:
    s, f, p = fetch(careers_url, ua=BROWSER_UA)
    if s != 200:
        return {"careers_status": f"site_http_{s}", "careers_url": careers_url}
    pages = [(f, p)]
    for url2 in second_hop_links(p, f):
        s2, f2, p2 = fetch(url2, ua=BROWSER_UA)
        if s2 == 200:
            pages.append((f2, p2))
    return conclude(pages, [careers_url], rejected_boards(c))


def conclude(pages, links, rejected=frozenset()) -> dict:
    careers_url = links[0] if links else None
    unsupported, memo = None, {}
    # every link is a candidate too: a "Careers" link can point straight at an ATS board
    texts = [u + "\n" + p for u, p in pages] + links
    found = [f for f in dict.fromkeys(f for text in texts for f in detect_all(text)) if f"{f[0]}/{f[1]}" not in rejected]
    for f in found:
        res = judge(f, careers_url or (pages[-1][0] if len(pages) > 1 else None), memo)
        if res and res["careers_status"] == "ats":
            return res
        if res and not unsupported:
            unsupported = res
    gh = greenhouse_from_jid([u + "\n" + p for u, p in pages])
    if gh and f"greenhouse/{gh[0]}" not in rejected:
        return {"careers_url": careers_url, "ats": {"type": "greenhouse", "token": gh[0], "found_by": "gh_jid"},
                "careers_status": "ats", "open_jobs_at_detection": gh[1]}
    if unsupported:
        return unsupported
    if careers_url:
        return {"careers_url": careers_url, "ats": None, "careers_status": "custom_page"}
    return {"careers_status": "not_found"}


def render_pass(companies: list[dict]) -> int:
    """Open unresolved careers pages in Chromium and look at the requests they make."""
    todo = [c for c in companies if c.get("careers_status") == "custom_page" and c.get("careers_url")]
    if not todo or not can_render():
        return 0
    print(f"Rendering {len(todo)} careers pages…", flush=True)
    rendered = render_many([c["careers_url"] for c in todo])
    switched = 0
    for c in todo:
        r = rendered.get(c["careers_url"])
        if not r or r.status != 200:
            continue
        text = "\n".join(r.requests) + "\n" + r.html
        rejected = rejected_boards(c)
        for ats, token in detect_all(text):
            if readable(ats, token) and f"{ats}/{token}" not in rejected:
                n = verify(ats, token)
                if n is not None:
                    c.update(ats={"type": ats, "token": token, "found_by": "render"}, careers_status="ats",
                             open_jobs_at_detection=n)
                    switched += 1
                    print(f"  ~ {c['name']}: page loads {ats}/{token} ({n} roles)", flush=True)
                    break
        else:
            gh = greenhouse_from_jid([text])
            if gh and f"greenhouse/{gh[0]}" not in rejected:
                c.update(ats={"type": "greenhouse", "token": gh[0], "found_by": "gh_jid"}, careers_status="ats",
                         open_jobs_at_detection=gh[1])
                switched += 1
    return switched


def main():
    args = sys.argv[1:]
    refresh = "--refresh" in args
    only = args[args.index("--only") + 1] if "--only" in args else None
    companies = load_companies()
    todo = [c for c in companies if (only in (None, c["id"]))
            and (refresh or only or c.get("careers_status") not in FINAL)
            and c.get("status", "active") == "active"]
    print(f"Resolving {len(todo)} companies…", flush=True)

    def work(c):
        try:
            return c, resolve(c)
        except Exception as e:  # one broken site never stops the run
            return c, {"careers_status": f"error: {type(e).__name__}"}

    with ThreadPoolExecutor(max_workers=8) as pool:
        for n, (c, res) in enumerate(pool.map(work, todo), 1):
            if c.get("ats") and c.get("careers_status") == "ats" and res.get("careers_status") != "ats" and not refresh:
                continue  # never downgrade a working board
            keep_url = c.get("careers_url")
            for k in ("ats", "open_jobs_at_detection"):
                c.pop(k, None)
            c.update(res)
            if not c.get("careers_url") and keep_url:
                c["careers_url"] = keep_url
            c["careers_checked_at"] = now_iso()
            if n % 25 == 0:
                print(f"  {n}/{len(todo)}", flush=True)
                save_companies(companies)

    switched = render_pass(todo) if "--render" in args else 0
    save_companies(companies)
    by_status = Counter(c.get("careers_status") or "unchecked" for c in companies)
    by_ats = Counter((c.get("ats") or {}).get("type") for c in companies if c.get("careers_status") == "ats")
    append_run({"at": now_iso(), "kind": "careers_pages", "checked": len(todo), "rendered_switches": switched,
                "status": dict(by_status), "ats": dict(by_ats)})
    print(dict(by_status))
    print(dict(by_ats))


if __name__ == "__main__":
    main()
