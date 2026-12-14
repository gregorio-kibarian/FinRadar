"""A company's job boards: is a board really the company's, and is it about the sector?

Boards are found by following the company's careers page (find_careers.py), from job links
in the source lists (discover_companies.py), by hand in the seed, or by querying the
Greenhouse, Ashby and Lever APIs directly when the careers page shows no board
(probe_ats.py). Wherever it comes from, a board is accepted only on the evidence of its own
postings - never because it exists or answers:

  identity   the company's full name (or an alias) or its website domain appears in the
             postings: titles, departments, descriptions, the hiring organisation and links
             outside the job board's own site. When the list gives titles only (Workday,
             Oracle...), a few full postings are opened. For boards found by guessing a token
             (the probe) a name needs 6+ letters, else the domain; a shorter name counts as a
             whole word ("UBS") for boards linked from the company's own pages.
  relevance  the postings are about Quant finance, Commodities trading or Investment banking
             (the company's sectors). Specialists (prop firms, hedge funds, trading houses,
             boutiques) and every probed board: at least half of the postings. Diversified
             employers (global banks, oil majors, large asset managers): at least one role that
             FinRadar keeps for the sector.

Verdicts:
  accept   the board is read every day (accepted_at, and why, are stored on the board)
  reject   the board goes into the company's ats_rejected with the reason; never tried again.
           Only on evidence: postings with text that do not name the company, or enough
           readable postings that are not about the sector
  pending  nothing to judge yet (no postings; titles only and the full postings could not be
           opened; one or two postings on a board the company links to; no sector role open
           today at a diversified employer): judged again on every run, roles not shown meanwhile
"""
import re

import roles
from ats import LABELS, detail_text, readable
from common import norm, now_iso, reg_domain, sectors

ATS_DOMAINS = {"greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "personio.de", "personio.com",
               "recruitee.com", "smartrecruiters.com", "bamboohr.com", "breezy.hr", "myworkdayjobs.com",
               "myworkdaysite.com", "oraclecloud.com", "eightfold.ai"}
SAMPLE = 60            # postings looked at
DETAILS = 3            # full postings opened when the list has no descriptions
SPECIALIST_SHARE = 0.5
THIN = 3               # fewer postings than this never lead to a rejection of a board linked by the company
TEXT_MIN = 100         # characters of description that make a posting readable


# ------------------------------------------------------------------ bookkeeping
def bkey(b: dict) -> str:
    return f"{b.get('type')}/{b.get('token')}"


def boards(c: dict) -> list[dict]:
    """Readable boards of the company, accepted first (the main board is the first)."""
    out = [b for b in [c.get("ats")] + list(c.get("ats_extra") or []) if b and readable(b.get("type", ""), b.get("token", ""))]
    return sorted(out, key=lambda b: 0 if b.get("accepted_at") else 1)


def accepted(c: dict) -> list[dict]:
    return [b for b in boards(c) if b.get("accepted_at")]


def rejected_keys(c: dict) -> set[str]:
    return {bkey(r) for r in c.get("ats_rejected") or []}


def known_keys(c: dict) -> set[str]:
    return {bkey(b) for b in boards(c)} | rejected_keys(c)


def set_boards(c: dict, items: list[dict]) -> None:
    """Store readable boards as ats (main) + ats_extra and refresh careers_status."""
    items = sorted(items, key=lambda b: 0 if b.get("accepted_at") else 1)
    unsupported = c.get("ats") if c.get("ats") and not readable(c["ats"].get("type", ""), c["ats"].get("token", "")) else None
    c["ats"] = items[0] if items else unsupported
    c["ats_extra"] = items[1:]
    if not c["ats_extra"]:
        c.pop("ats_extra", None)
    refresh_status(c)


def refresh_status(c: dict) -> None:
    if accepted(c):
        c["careers_status"] = "ats"
    elif boards(c):
        c["careers_status"] = "ats_pending"
    elif c.get("ats") and c.get("careers_status") in ("ats", "ats_pending"):
        c["careers_status"] = "ats_unsupported"
    elif c.get("careers_status") in ("ats", "ats_pending"):
        c["careers_status"] = "custom_page" if c.get("careers_url") else None


def record(c: dict, ats: str, token: str, verdict: str, why: str, found_by: str) -> None:
    """Apply a verdict to the company's boards."""
    key = f"{ats}/{token}"
    current = [b for b in boards(c) if bkey(b) != key]
    old = next((b for b in boards(c) if bkey(b) == key), {})
    if verdict == "reject":
        c["ats_rejected"] = [r for r in c.get("ats_rejected") or [] if bkey(r) != key] + [
            {"type": ats, "token": token, "reason": why, "at": now_iso(), "by": found_by}]
        set_boards(c, current)
        return
    board = {"type": ats, "token": token, "found_by": old.get("found_by") or found_by}
    if verdict == "accept":
        board.update(accepted_at=old.get("accepted_at") or now_iso(), why=why)
    else:
        board.update(pending_since=old.get("pending_since") or now_iso(), pending_why=why)
    set_boards(c, current + [board])


# ------------------------------------------------------------------ the check
def _names(c: dict) -> list[str]:
    out = []
    for n in [c.get("name", "")] + list(c.get("aliases") or []):
        n = re.sub(r"\(.*?\)", "", n or "").strip()
        if n and n not in out:
            out.append(n)
    return out


def _blanker(c: dict) -> re.Pattern | None:
    names = sorted(_names(c), key=len, reverse=True)
    return re.compile("|".join(re.escape(n) for n in names), re.I) if names else None


def vocab_for(c: dict) -> re.Pattern:
    cfg = sectors()["sectors"]
    return re.compile("|".join(f"(?:{cfg[s]['vocab']})" for s in c.get("sectors", {}) if s in cfg), re.I)


def _outside_links(job: dict) -> str:
    """The posting's links, except those on the job board's own site (they carry the token)."""
    url = job.get("url") or ""
    return url if url.startswith("http") and reg_domain(url) not in ATS_DOMAINS else ""


def identity(c: dict, texts: list[str], strict: bool) -> str | None:
    """What in the postings names the company, or None."""
    blob = "\n".join(texts)
    low, flat = blob.lower(), norm(blob)
    dom = reg_domain(c.get("website") or "")
    if dom and dom in low:
        return f"its domain {dom}"
    for n in _names(c):
        k = norm(n)
        if len(k) >= 6 and k in flat:
            return f'its name "{n}"'
        if not strict and 2 <= len(k) < 6 and re.search(rf"(?<![a-z0-9]){re.escape(n.lower())}(?![a-z0-9])", low):
            return f'its name "{n}"'
    return None


def about_sector(c: dict, job: dict, vocab: re.Pattern, blank: re.Pattern | None) -> tuple[bool, bool, bool]:
    """(about the sector, kept by the role classifier for the sector, has text to judge)."""
    cls = roles.classify(job.get("title") or "", job.get("department") or "")
    kept = any(roles.relevant(s, cls, c) for s in c.get("sectors", {}))
    title = job.get("title") or ""
    desc = job.get("description") or ""
    rest = f"{job.get('department') or ''} {desc[:2000]}"
    if blank:
        title, rest = blank.sub(" ", title), blank.sub(" ", rest)
    words = {m.group(0).lower() for m in vocab.finditer(rest)}
    return kept or bool(vocab.search(title)) or len(words) >= 2, kept, len(desc) >= TEXT_MIN


def _sample(jobs: list[dict]) -> list[dict]:
    step = max(1, len(jobs) // SAMPLE)
    return jobs[::step][:SAMPLE]


def assess(c: dict, ats: str, token: str, jobs: list[dict], strict: bool = False) -> tuple[str, str]:
    """('accept' | 'reject' | 'pending', why). strict: the board was found by guessing a token.

    A rejection needs evidence: postings with text that do not name the company, or enough
    readable postings that are not about the sector. Postings that carry titles only (and
    whose full text could not be opened) never lead to a rejection, only to "pending"."""
    label = LABELS.get(ats, ats)
    if not jobs:
        return "pending", f"no postings on the {label} board yet"
    sample = [dict(j) for j in _sample(jobs)]
    if sum(len(j.get("description") or "") for j in sample) < 300:
        step = max(1, len(sample) // DETAILS)
        for j in sample[::step][:DETAILS]:
            try:
                j["description"] = detail_text(ats, token, j)
            except Exception:
                pass
    texts = [" ".join(x for x in (j.get("title"), j.get("department"), j.get("org"), _outside_links(j),
                                    (j.get("description") or "")[:4000]) if x) for j in sample]
    readable_n = sum(1 for j in sample if len(j.get("description") or "") >= TEXT_MIN or j.get("org"))
    thin = len(jobs) < THIN      # one or two postings are too little evidence for a final "no"
    who = identity(c, texts, strict)
    if not who:
        if readable_n == 0:
            return "pending", f"the {label} postings carry no text to check whose board it is (titles only)"
        if thin and not strict:
            return "pending", f"{len(jobs)} posting(s) on the {label} board, too few to tell whose board it is"
        dom = reg_domain(c.get("website") or "")
        return "reject", f"its postings name neither {c['name']}{f' nor {dom}' if dom else ''}"
    vocab, blank = vocab_for(c), _blanker(c)
    flags = [about_sector(c, j, vocab, blank) for j in sample]
    kept = sum(k for _, k, _ in flags)
    judged = [a for a, _, has_text in flags if has_text or a]       # titles alone only ever count in favour
    share = sum(judged) / len(judged) if judged else 0.0
    field = " / ".join(sectors()["sectors"][s]["label"].lower() for s in c.get("sectors", {}))
    if c.get("role_filter", "all") == "sector" and not strict:      # diversified employer: every title counts
        kept = sum(1 for j in jobs if any(roles.relevant(s, roles.classify(j.get("title") or "", j.get("department") or ""), c)
                                          for s in c.get("sectors", {})))
        if kept:
            return "accept", f"postings carry {who}; {kept} of its {len(jobs)} roles are {field} roles"
        return "pending", f"postings carry {who}, but none of its {len(jobs)} roles is a {field} role today"
    if judged and share >= SPECIALIST_SHARE:
        return "accept", (f"postings carry {who}; {round(share * 100)}% of {len(judged)} readable roles "
                          f"are about {field}")
    if thin or len(judged) < THIN:
        return "pending", f"too few readable postings to tell whether the board is about {field}"
    return "reject", f"only {round(share * 100)}% of its postings are about {field}"
