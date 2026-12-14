"""ATS detection and job fetchers.

Readable ATS (public JSON/XML job-board endpoints): Greenhouse (US and EU),
Lever (US and EU), Ashby, Workable, Personio, Recruitee, SmartRecruiters,
BambooHR, Breezy, plus the enterprise systems most banks and commodity houses
use: Workday, Oracle Recruiting Cloud and Eightfold.

Each fetcher takes the board "token" and returns a list of normalised jobs, or
raises RuntimeError (HTTP error or an answer that does not look like the
expected format). Raising matters: fetch_jobs.py keeps yesterday's roles for a
company whose board errored, so a broken call never marks roles as closed.

Token formats:
  greenhouse       "acme" | "eu:acme"            (EU-hosted boards)
  lever            "acme" | "eu:acme"
  workday          "host|tenant|site"           e.g. "citi.wd5.myworkdayjobs.com|citi|2"
  oracle           "host|siteNumber"            e.g. "jpmc.fa.oraclecloud.com|CX_1001"
  eightfold        "tenant|domain"              e.g. "mlp|mlp.com"
  everything else  the board slug
"""
import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote

from common import BROWSER_UA, fetch, fetch_json, post_json

# --------------------------------------------------------------- detection
# (ats, regex) checked in order; the first readable match wins. Groups are
# turned into a token by _token().
SUPPORTED = [
    ("greenhouse", r"(?:boards|job-boards)(\.eu)?\.greenhouse\.io/embed/job_board(?:/js)?\?(?:[^\"'\s<>]*&)?for=([\w-]+)"),
    ("greenhouse", r"boards-api(\.eu)?\.greenhouse\.io/v1/boards/([\w-]+)"),
    ("greenhouse", r"(?:boards|job-boards)(\.eu)?\.greenhouse\.io/(?!embed\b)([\w-]+)"),
    ("lever", r"api\.(eu\.)?lever\.co/v0/postings/([\w.-]+)"),
    ("lever", r"jobs\.(eu\.)?lever\.co/([\w.-]+)"),
    ("ashby", r"api\.ashbyhq\.com/posting-api/job-board/([\w.%-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([\w.%-]+)"),
    ("workable", r"apply\.workable\.com/api/v\d/widget/accounts/([\w-]+)"),
    ("workable", r"apply\.workable\.com/(?!j/|api/)([\w-]+)"),
    ("workable", r"//([\w-]+)\.workable\.com"),
    ("personio", r"//([\w-]+)\.jobs\.personio\.(?:de|com)"),
    ("recruitee", r"//([\w-]+)\.recruitee\.com"),
    ("smartrecruiters", r"api\.smartrecruiters\.com/v1/companies/([\w-]+)"),
    ("smartrecruiters", r"(?:careers|jobs)\.smartrecruiters\.com/([\w-]+)"),
    ("bamboohr", r"//([\w-]+)\.bamboohr\.com"),
    ("breezy", r"//([\w-]+)\.breezy\.hr"),
    ("workday", r"//([\w-]+\.wd\d+\.myworkdayjobs\.com)/wday/cxs/([\w-]+)/([\w-]+)"),
    ("workday", r"//(([\w-]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)"),
    ("workday", r"//(wd\d+\.myworkdaysite\.com)/(?:[a-z]{2}-[A-Z]{2}/)?recruiting/([\w-]+)/([\w-]+)"),
    ("oracle", r"//([\w-]+\.fa(?:\.[\w-]+)?\.oraclecloud\.com)/hcmUI/CandidateExperience/[\w-]+/sites/([\w-]+)"),
    ("oracle", r"//([\w-]+\.fa(?:\.[\w-]+)?\.oraclecloud\.com)/hcmRestApi/resources/[\w.]+/recruitingCEJobRequisitions[^\"'\s<>]*?siteNumber=([\w-]+)"),
    ("eightfold", r"//([\w-]+)\.eightfold\.ai/(?:careers|api/apply/v2/jobs)[^\"'\s<>]*?[?&]domain=([\w.-]+)"),
]

# Known systems without a reader: recorded so the site can say where the roles live.
UNSUPPORTED = [
    ("eightfold", r"//([\w-]+)\.eightfold\.ai/careers"),
    ("teamtailor", r"//([\w-]+)\.teamtailor\.com"),
    ("join", r"join\.com/companies/([\w-]+)"),
    ("pinpoint", r"//([\w-]+)\.pinpointhq\.com"),
    ("icims", r"//(careers-[\w-]+)\.icims\.com"),
    ("taleo", r"//([\w-]+)\.taleo\.net"),
    ("successfactors", r"//(career\d*\.successfactors\.(?:com|eu))"),
    ("successfactors", r"//(jobs\.sap\.com)"),
    ("avature", r"//([\w-]+)\.avature\.net"),
    ("jobvite", r"jobs\.jobvite\.com/([\w-]+)"),
    ("oleeo", r"//([\w-]+)\.tal\.net"),
    ("hibob", r"//([\w-]+)\.careers\.hibob\.com"),
    ("adp", r"//(workforcenow\.adp\.com)"),
    ("applicantpro", r"//([\w-]+)\.applicantpro\.com"),
    ("jazzhr", r"//([\w-]+)\.applytojob\.com"),
    ("recsolu", r"//([\w-]+)\.recsolu\.com"),
    ("brassring", r"//(sjobs\.brassring\.com)"),
    ("rippling", r"ats\.rippling\.com/([\w-]+)"),
    ("webcruiter", r"//([\w.-]*webcruiter\.no)"),
]

BAD_TOKENS = {"embed", "api", "j", "www", "app", "apply", "careers", "career", "jobs", "job", "static",
              "assets", "cdn", "js", "v0", "v1", "widget", "boards", "job-boards", "wday", "details",
              "search", "login", "en", "posting-api", "job-board", "companies", "o", "p", "s"}


def _token(ats: str, groups: tuple) -> str | None:
    if ats in ("greenhouse", "lever"):
        region, slug = groups
        slug = slug.lower()
        if slug in BAD_TOKENS:
            return None
        return f"eu:{slug}" if region else slug
    if ats == "workday":
        host, tenant, site = groups
        if site.lower() in BAD_TOKENS or tenant.lower() in BAD_TOKENS:
            return None
        return f"{host.lower()}|{tenant}|{site}"
    if ats == "oracle":
        host, site = groups
        return f"{host.lower()}|{site}"
    if ats == "eightfold":
        if len(groups) == 2:
            return f"{groups[0].lower()}|{groups[1].lower()}"
        return groups[0].lower()
    slug = unquote(groups[0])
    if slug.lower() in BAD_TOKENS:
        return None
    # SmartRecruiters company identifiers are case-sensitive; others are lower-case slugs.
    return slug if ats in ("smartrecruiters",) else slug.lower()


def detect_all(text: str) -> list[tuple[str, str]]:
    """Every ATS reference in a page (HTML, a URL, or a list of request URLs)."""
    text = (text or "").replace("\\/", "/").replace("&amp;", "&")
    out = []
    for table in (SUPPORTED, UNSUPPORTED):
        for ats, rx in table:
            for m in re.finditer(rx, text, re.I):
                tok = _token(ats, m.groups())
                if tok and (ats, tok) not in out:
                    out.append((ats, tok))
    return out


def readable(ats: str, token: str) -> bool:
    """True when we have a reader for this board (Eightfold also needs the company domain)."""
    return ats in FETCHERS and not (ats == "eightfold" and "|" not in token)


def detect(text: str) -> tuple[str, str] | None:
    """The first readable ATS referenced in the text, else the first known unreadable one."""
    found = detect_all(text)
    for ats, tok in found:
        if readable(ats, tok):
            return ats, tok
    return found[0] if found else None


# --------------------------------------------------------------- helpers
def clean_html(htmltext: str | None, limit: int = 20000) -> str:
    """HTML (possibly entity-escaped twice, as Greenhouse sends it) -> plain text."""
    if not htmltext:
        return ""
    t = html.unescape(htmltext)
    t = re.sub(r"<(script|style)\b.*?</\1>", " ", t, flags=re.S | re.I)
    t = re.sub(r"<(br|/p|/li|/h\d|/div|/tr)[^>]*>", "\n", t, flags=re.I)
    t = re.sub(r"<li[^>]*>", "• ", t, flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", "", t))
    t = re.sub(r"[ \t\xa0]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n\n", t).strip()
    return t[:limit]


def _job(ats, ext_id, title, url, location="", department="", remote=None,
         employment_type="", posted_at=None, description="", org="", ref=None):
    """One posting. `org` is the hiring organisation as the board publishes it (when it does);
    `ref` is what detail_text() needs to open the full posting. Neither is published on the site."""
    return {
        "ats": ats, "external_id": str(ext_id), "title": re.sub(r"\s+", " ", (title or "")).strip(),
        "url": url or "", "location": re.sub(r"\s+", " ", (location or "")).strip(),
        "department": (department or "").strip(), "remote": remote,
        "employment_type": (employment_type or "").strip(), "posted_at": posted_at,
        "description": description or "", "org": (org or "").strip(), "ref": ref,
    }


def _need(status, data, what):
    if status != 200 or data is None:
        raise RuntimeError(f"{what}: HTTP {status}")
    return data


def _ms_to_iso(ms):
    if not ms:
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).replace(microsecond=0).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _s_to_iso(s):
    if not s:
        return None
    try:
        return datetime.fromtimestamp(int(s), tz=timezone.utc).replace(microsecond=0).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _mode(value) -> str | None:
    """Map assorted workplace fields to 'remote' / 'hybrid' / None."""
    if value is True:
        return "remote"
    if not isinstance(value, str):
        return None
    v = value.lower()
    if "hybrid" in v:
        return "hybrid"
    if "remote" in v:
        return "remote"
    return None


# --------------------------------------------------------------- fetchers
def greenhouse(token):
    # EU-hosted boards (pages on job-boards.eu.greenhouse.io) are served by the same Job Board API:
    # there is no boards-api.eu.greenhouse.io
    slug = token[3:] if token.startswith("eu:") else token
    s, d = fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
    d = _need(s, d, "greenhouse")
    if not isinstance(d.get("jobs"), list):
        raise RuntimeError("greenhouse: unexpected answer")
    out = []
    for j in d["jobs"]:
        offices = ", ".join(o.get("name", "") for o in j.get("offices") or [] if o.get("name"))
        out.append(_job("greenhouse", j["id"], j.get("title"), j.get("absolute_url"),
                        (j.get("location") or {}).get("name") or offices,
                        ", ".join(x.get("name", "") for x in j.get("departments") or [] if x.get("name")),
                        posted_at=j.get("first_published") or j.get("updated_at"),
                        description=clean_html(j.get("content"))))
    return out


def lever(token):
    host = "api.lever.co"
    if token.startswith("eu:"):
        host, token = "api.eu.lever.co", token[3:]
    s, d = fetch_json(f"https://{host}/v0/postings/{token}?mode=json")
    d = _need(s, d, "lever")
    if not isinstance(d, list):
        raise RuntimeError("lever: unexpected answer")
    out = []
    for j in d:
        cat = j.get("categories") or {}
        lists = "\n\n".join(f"{l.get('text', '')}\n{clean_html(l.get('content'))}" for l in j.get("lists") or [])
        desc = "\n\n".join(x for x in [j.get("descriptionPlain"), lists, j.get("additionalPlain")] if x)
        out.append(_job("lever", j["id"], j.get("text"), j.get("hostedUrl"),
                        cat.get("location") or ", ".join(cat.get("allLocations") or []),
                        cat.get("team") or cat.get("department") or "",
                        remote=_mode(j.get("workplaceType")), employment_type=cat.get("commitment", ""),
                        posted_at=_ms_to_iso(j.get("createdAt")), description=desc[:20000]))
    return out


def ashby(token):
    s, d = fetch_json(f"https://api.ashbyhq.com/posting-api/job-board/{quote(token, safe='')}?includeCompensation=true")
    d = _need(s, d, "ashby")
    if not isinstance(d.get("jobs"), list):
        raise RuntimeError("ashby: unexpected answer")
    out = []
    for j in d["jobs"]:
        if not j.get("isListed", True):
            continue
        remote = "remote" if j.get("isRemote") else _mode(j.get("workplaceType"))
        out.append(_job("ashby", j["id"], j.get("title"), j.get("jobUrl"), j.get("location", ""),
                        j.get("department") or j.get("team") or "", remote=remote,
                        employment_type=j.get("employmentType", ""), posted_at=j.get("publishedAt"),
                        description=(j.get("descriptionPlain") or "")[:20000]))
    return out


def workable(token):
    s, d = fetch_json(f"https://apply.workable.com/api/v1/widget/accounts/{token}?details=true")
    d = _need(s, d, "workable")
    if not isinstance(d.get("jobs"), list):
        raise RuntimeError("workable: unexpected answer")
    return [_job("workable", j.get("shortcode"), j.get("title"), j.get("url") or j.get("shortlink"),
                 ", ".join(x for x in [j.get("city"), j.get("country")] if x), j.get("department", ""),
                 remote="remote" if j.get("telecommuting") else None,
                 employment_type=j.get("employment_type", ""), posted_at=j.get("published_on"),
                 description=clean_html(j.get("description")))
            for j in d["jobs"]]


def personio(token):
    s, text, tld = 0, "", "de"
    for tld in ("de", "com"):
        s, _, text = fetch(f"https://{token}.jobs.personio.{tld}/xml")
        if s == 200 and ("<workzag-jobs" in text or "<position" in text):
            break
    else:
        raise RuntimeError(f"personio: HTTP {s}")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise RuntimeError(f"personio: bad XML ({e})")
    out = []
    for p in root.findall("position"):
        def g(k, p=p):
            return (p.findtext(k) or "").strip()
        desc = "\n\n".join(f"{d.findtext('name') or ''}\n{clean_html(d.findtext('value'))}"
                           for d in p.findall("jobDescriptions/jobDescription"))
        out.append(_job("personio", g("id"), g("name"), f"https://{token}.jobs.personio.{tld}/job/{g('id')}",
                        g("office"), g("department"), employment_type=g("employmentType"),
                        posted_at=g("createdAt") or None, description=desc[:20000], org=g("subcompany")))
    return out


def recruitee(token):
    s, d = fetch_json(f"https://{token}.recruitee.com/api/offers/")
    d = _need(s, d, "recruitee")
    if not isinstance(d.get("offers"), list):
        raise RuntimeError("recruitee: unexpected answer")
    return [_job("recruitee", j["id"], j.get("title"), j.get("careers_url"), j.get("location", ""),
                 j.get("department", ""), remote="remote" if j.get("remote") else None,
                 employment_type=j.get("employment_type_code", ""), posted_at=j.get("published_at"),
                 description=clean_html((j.get("description") or "") + (j.get("requirements") or "")))
            for j in d["offers"]]


def smartrecruiters(token, max_jobs=None):
    out, offset, total = [], 0, None
    while True:
        s, d = fetch_json(f"https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=100&offset={offset}")
        d = _need(s, d, "smartrecruiters")
        content = d.get("content")
        if not isinstance(content, list):
            raise RuntimeError("smartrecruiters: unexpected answer")
        if total is None:
            total = int(d.get("totalFound") or 0)
        before = len(out)
        for j in content:
            loc = j.get("location") or {}
            remote = "remote" if loc.get("remote") else ("hybrid" if loc.get("hybrid") else None)
            out.append(_job("smartrecruiters", j["id"], j.get("name"),
                            f"https://jobs.smartrecruiters.com/{token}/{j['id']}",
                            ", ".join(x for x in [loc.get("city"), (loc.get("country") or "").upper()] if x),
                            (j.get("department") or {}).get("label", ""), remote=remote,
                            employment_type=(j.get("typeOfEmployment") or {}).get("label", ""),
                            posted_at=j.get("releasedDate"), org=(j.get("company") or {}).get("name", ""),
                            ref=j["id"]))
        offset += len(content)
        if (not content or len(out) == before or offset >= total or offset >= 2000
                or (max_jobs and len(out) >= max_jobs)):
            return out


def bamboohr(token):
    s, d = fetch_json(f"https://{token}.bamboohr.com/careers/list")
    d = _need(s, d, "bamboohr")
    if not isinstance(d.get("result"), list):
        raise RuntimeError("bamboohr: unexpected answer")
    out = []
    for j in d["result"]:
        loc = j.get("location") or {}
        remote = None
        if j.get("isRemote") is not None:
            remote = "remote" if j.get("isRemote") in (True, 1, "1", "true", "Yes") else None
        out.append(_job("bamboohr", j["id"], j.get("jobOpeningName"),
                        f"https://{token}.bamboohr.com/careers/{j['id']}",
                        ", ".join(x for x in [loc.get("city"), loc.get("state")] if x),
                        j.get("departmentLabel", ""), remote=remote,
                        employment_type=j.get("employmentStatusLabel", ""), ref=j["id"]))
    return out


def breezy(token):
    s, d = fetch_json(f"https://{token}.breezy.hr/json")
    d = _need(s, d, "breezy")
    if not isinstance(d, list):
        raise RuntimeError("breezy: unexpected answer")
    out = []
    for j in d:
        loc = j.get("location") or {}
        dept = j.get("department")
        out.append(_job("breezy", j["id"], j.get("name"), j.get("url"), loc.get("name", ""),
                        dept.get("name", "") if isinstance(dept, dict) else (dept or ""),
                        remote="remote" if loc.get("is_remote") else None,
                        employment_type=(j.get("type") or {}).get("name", ""),
                        posted_at=j.get("published_date")))
    return out


# ---- Workday (public CXS endpoint behind every *.myworkdayjobs.com career site)
WORKDAY_PAGE = 20          # the CXS endpoint serves at most 20 postings per call
WORKDAY_MAX = 4000         # hard cap per site (a few huge employers list more)
_POSTED = re.compile(r"posted\s+(today|yesterday|(\d+)\+?\s+days?\s+ago)", re.I)


def workday_posted(text: str | None, now: datetime | None = None) -> str | None:
    """'Posted 3 Days Ago' -> ISO date three days back; '30+ Days Ago' -> None (too vague)."""
    if not text:
        return None
    m = _POSTED.search(text)
    if not m or "+" in text:
        return None
    now = now or datetime.now(timezone.utc)
    word = m.group(1).lower()
    days = 0 if word == "today" else 1 if word == "yesterday" else int(m.group(2))
    return (now - timedelta(days=days)).date().isoformat()


def workday_job_id(external_path: str, bullets) -> str:
    """Stable id: the requisition id at the end of the path ('..._R1332-1'), else the
    first bullet field, else the path itself."""
    m = re.search(r"_([A-Za-z-]*\d[\w-]*)$", external_path or "")
    if m and len(m.group(1)) <= 40:
        return m.group(1)
    for b in bullets or []:
        if isinstance(b, str) and re.fullmatch(r"[A-Za-z-]*\d[\w-]*", b.strip()) and len(b.strip()) <= 40:
            return b.strip()
    return external_path


def workday(token, max_jobs=None):
    host, tenant, site = token.split("|")
    api = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    public = f"https://{host}/recruiting/{tenant}/{site}" if "myworkdaysite.com" in host else f"https://{host}/{site}"
    headers = {"Origin": f"https://{host}", "Referer": public + "/"}
    out, seen, offset, total = [], set(), 0, None
    while True:
        s, d = post_json(api, {"appliedFacets": {}, "limit": WORKDAY_PAGE, "offset": offset, "searchText": ""},
                         headers=headers, ua=BROWSER_UA)
        d = _need(s, d, "workday")
        posts = d.get("jobPostings")
        if not isinstance(posts, list):
            raise RuntimeError("workday: unexpected answer")
        if total is None:  # Workday reports the total reliably only on the first page
            total = int(d.get("total") or 0)
        before = len(seen)
        for p in posts:
            path = p.get("externalPath") or ""
            if not path or not p.get("title"):
                continue
            jid = workday_job_id(path, p.get("bulletFields"))
            if jid in seen:
                continue
            seen.add(jid)
            out.append(_job("workday", f"{tenant}:{jid}", p.get("title"), public + path,
                            p.get("locationsText") or "", remote=_mode(p.get("remoteType")),
                            posted_at=workday_posted(p.get("postedOn")), ref=path))
        offset += len(posts)
        if (not posts or len(seen) == before or offset >= total or offset >= WORKDAY_MAX
                or (max_jobs and len(out) >= max_jobs)):
            return out


# ---- Oracle Recruiting Cloud (Candidate Experience REST resource)
ORACLE_PAGE = 25


def oracle(token, max_jobs=None):
    host, site = token.split("|")
    out, seen, offset, total = [], set(), 0, None
    version = "latest"
    while True:
        url = (f"https://{host}/hcmRestApi/resources/{version}/recruitingCEJobRequisitions"
               f"?onlyData=true&expand=requisitionList.secondaryLocations"
               f"&finder=findReqs;siteNumber={site},limit={ORACLE_PAGE},offset={offset},sortBy=POSTING_DATES_DESC")
        s, d = fetch_json(url, ua=BROWSER_UA)   # the endpoint behind the careers site, as a browser calls it
        if s == 404 and version == "latest" and offset == 0:
            version = "11.13.18.05"   # older pods do not alias "latest"
            continue
        d = _need(s, d, "oracle")
        items = d.get("items")
        if not isinstance(items, list) or not items:
            raise RuntimeError("oracle: unexpected answer")
        block = items[0]
        reqs = block.get("requisitionList")
        if not isinstance(reqs, list):
            raise RuntimeError("oracle: unexpected answer")
        if total is None:
            total = int(block.get("TotalJobsCount") or 0)
        before = len(seen)
        for r in reqs:
            rid = str(r.get("Id") or "")
            if not rid or rid in seen:
                continue
            seen.add(rid)
            locs = [r.get("PrimaryLocation") or ""]
            locs += [x.get("Name", "") for x in r.get("secondaryLocations") or [] if isinstance(x, dict)]
            loc = "; ".join(dict.fromkeys(l for l in locs if l))
            out.append(_job("oracle", rid, r.get("Title"),
                            f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{rid}",
                            loc, r.get("Department") or r.get("JobFamily") or "",
                            remote=_mode(r.get("WorkplaceType") or r.get("WorkplaceTypeCode")),
                            employment_type=r.get("JobSchedule") or r.get("JobType") or "",
                            posted_at=r.get("PostedDate"),
                            description=(r.get("ShortDescriptionStr") or "")[:4000], ref=rid))
        offset += len(reqs)
        if (not reqs or len(seen) == before or offset >= total or offset >= 4000
                or (max_jobs and len(out) >= max_jobs)):
            return out


# ---- Eightfold (public endpoint behind <tenant>.eightfold.ai/careers)
def eightfold(token, max_jobs=None):
    if "|" not in token:
        raise RuntimeError("eightfold: the company domain is unknown")
    tenant, domain = token.split("|")
    out, seen, start = [], set(), 0
    while True:
        s, d = fetch_json(f"https://{tenant}.eightfold.ai/api/apply/v2/jobs?domain={domain}&start={start}&num=10",
                          ua=BROWSER_UA)
        d = _need(s, d, "eightfold")
        positions = d.get("positions")
        if not isinstance(positions, list):
            raise RuntimeError("eightfold: unexpected answer")
        count = d.get("count")
        before = len(seen)
        for p in positions:
            pid = str(p.get("id") or "")
            if not pid or pid in seen:
                continue
            seen.add(pid)
            loc = p.get("location") or "; ".join(p.get("locations") or [])
            out.append(_job("eightfold", pid, p.get("name"),
                            p.get("canonicalPositionUrl") or f"https://{tenant}.eightfold.ai/careers/job/{pid}",
                            loc, p.get("department") or "",
                            remote=_mode(p.get("work_location_option") or p.get("location_flexibility")),
                            posted_at=_s_to_iso(p.get("t_create")), ref=pid))
        start += len(positions)
        if (not positions or len(seen) == before or (isinstance(count, int) and start >= count) or start >= 3000
                or (max_jobs and len(out) >= max_jobs)):
            return out


FETCHERS = {
    "greenhouse": greenhouse, "lever": lever, "ashby": ashby, "workable": workable,
    "personio": personio, "recruitee": recruitee, "smartrecruiters": smartrecruiters,
    "bamboohr": bamboohr, "breezy": breezy, "workday": workday, "oracle": oracle,
    "eightfold": eightfold,
}

LABELS = {
    "greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "workable": "Workable",
    "personio": "Personio", "recruitee": "Recruitee", "smartrecruiters": "SmartRecruiters",
    "bamboohr": "BambooHR", "breezy": "Breezy HR", "workday": "Workday", "oracle": "Oracle Recruiting",
    "eightfold": "Eightfold", "teamtailor": "Teamtailor", "join": "JOIN", "pinpoint": "Pinpoint",
    "icims": "iCIMS", "taleo": "Taleo", "successfactors": "SAP SuccessFactors", "avature": "Avature",
    "jobvite": "Jobvite", "oleeo": "Oleeo", "hibob": "HiBob", "adp": "ADP", "applicantpro": "ApplicantPro",
    "jazzhr": "JazzHR", "recsolu": "Recsolu", "brassring": "BrassRing", "rippling": "Rippling",
    "webcruiter": "Webcruiter",
}


def board_url(ats: str, token: str) -> str | None:
    """Public URL of a board, for links on the site."""
    if ats == "greenhouse":
        return (f"https://job-boards.eu.greenhouse.io/{token[3:]}" if token.startswith("eu:")
                else f"https://job-boards.greenhouse.io/{token}")
    if ats == "lever":
        return f"https://jobs.eu.lever.co/{token[3:]}" if token.startswith("eu:") else f"https://jobs.lever.co/{token}"
    if ats == "ashby":
        return f"https://jobs.ashbyhq.com/{token}"
    if ats == "workable":
        return f"https://apply.workable.com/{token}/"
    if ats == "personio":
        return f"https://{token}.jobs.personio.de/"
    if ats == "recruitee":
        return f"https://{token}.recruitee.com/"
    if ats == "smartrecruiters":
        return f"https://careers.smartrecruiters.com/{token}"
    if ats == "bamboohr":
        return f"https://{token}.bamboohr.com/careers"
    if ats == "breezy":
        return f"https://{token}.breezy.hr/"
    if ats == "workday":
        host, tenant, site = token.split("|")
        return f"https://{host}/recruiting/{tenant}/{site}" if "myworkdaysite.com" in host else f"https://{host}/{site}"
    if ats == "oracle":
        host, site = token.split("|")
        return f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/jobs"
    if ats == "eightfold" and "|" in token:
        tenant, domain = token.split("|")
        return f"https://{tenant}.eightfold.ai/careers?domain={domain}"
    return None


PAGINATED = {"workday", "oracle", "smartrecruiters", "eightfold"}


def fetch_board(ats: str, token: str, max_jobs: int | None = None) -> list[dict]:
    """Postings of a board. max_jobs stops the paginated readers early (enough to judge a board)."""
    if ats not in FETCHERS:
        raise RuntimeError(f"{ats}: no reader")
    if max_jobs and ats in PAGINATED:
        return FETCHERS[ats](token, max_jobs=max_jobs)
    return FETCHERS[ats](token)


# --------------------------------------------------------------- full postings (for the board check)
def _strings(obj, limit: int = 12000) -> str:
    """Every text value of a JSON answer, in order (robust to the shapes of detail endpoints)."""
    out, n, stack = [], 0, [obj]
    while stack and n < limit:
        x = stack.pop()
        if isinstance(x, str):
            if len(x) > 2 and not x.startswith("http"):
                out.append(x)
                n += len(x)
        elif isinstance(x, dict):
            stack.extend(reversed([v for k, v in x.items() if k not in ("similarJobs", "links", "facets")]))
        elif isinstance(x, list):
            stack.extend(reversed(x))
    return clean_html("\n".join(out))[:limit]


def detail_text(ats: str, token: str, job: dict) -> str:
    """Full text of one posting (description, hiring organisation), for boards whose list
    gives titles only (Workday, Oracle, SmartRecruiters, Eightfold, BambooHR, Breezy...)."""
    ref = job.get("ref")
    if ats == "workday" and ref:
        host, tenant, site = token.split("|")
        s, d = fetch_json(f"https://{host}/wday/cxs/{tenant}/{site}{ref}", ua=BROWSER_UA)
        if s == 200 and isinstance(d, dict):
            return _strings({"org": d.get("hiringOrganization"), "job": d.get("jobPostingInfo")})
    elif ats == "oracle" and ref:
        host, site = token.split("|")
        s, d = fetch_json(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
                          f"?expand=all&onlyData=true&finder=ById;Id=%22{ref}%22,siteNumber={site}", ua=BROWSER_UA)
        if s == 200 and isinstance(d, dict):
            return _strings((d.get("items") or [{}])[0])
    elif ats == "smartrecruiters" and ref:
        s, d = fetch_json(f"https://api.smartrecruiters.com/v1/companies/{token}/postings/{ref}")
        if s == 200 and isinstance(d, dict):
            return _strings({"company": d.get("company"), "ad": d.get("jobAd")})
    elif ats == "eightfold" and ref and "|" in token:
        tenant, domain = token.split("|")
        s, d = fetch_json(f"https://{tenant}.eightfold.ai/api/apply/v2/jobs/{ref}?domain={domain}", ua=BROWSER_UA)
        if s == 200 and isinstance(d, dict):
            return _strings(d)
    elif ats == "bamboohr" and ref:
        s, d = fetch_json(f"https://{token}.bamboohr.com/careers/{ref}/detail")
        if s == 200 and isinstance(d, dict):
            return _strings(d.get("result") or d)
    if job.get("url", "").startswith("http"):
        s, _, page = fetch(job["url"], ua=BROWSER_UA)
        if s == 200:
            return clean_html(page)[:12000]
    return ""
