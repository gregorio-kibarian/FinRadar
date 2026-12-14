"""Daily: download the roles of every company's job boards, judge new boards, classify the
roles, place them on the globe and diff them against yesterday.

Outputs (all in data/):
  jobs.json           open roles shown by the site (one role per line)
  jobs_closed.json    roles that disappeared, kept 60 days (closed_at)
  jobs_rejected.json  roles read on a company's board but not about its sector, kept 60 days
                      from the day they were rejected (rejected_at, with the reason)
  cities.json         the cities named by the roles, with coordinates (sticks on the globe)
  tracked.json        boards read and published at least once
  board_health.json   boards answering "not found", and for how many runs in a row
  runs.json           one line of statistics per run (errors included)

Rules:
  - A board is published only once accepted (boards.assess: its postings name the company and
    are about its sector). Boards not judged yet - from the seed, or pending - are judged here
    on the postings just read: accepted boards are published from today, rejected ones move to
    the company's ats_rejected, pending ones are judged again tomorrow.
  - A board whose call fails keeps yesterday's roles: nothing is marked closed on an error.
  - The very first run is a baseline: its roles are not flagged new. A board published for the
    first time is a baseline for that board, so newly covered companies do not flood the board
    with "new" roles. After that, "new" means first seen in the last 72 hours (site).
  - Every role is classified (family, seniority, commodity) and assigned to the sector views it
    belongs to (roles.job_sectors). A role that belongs to none is rejected and kept 60 days in
    jobs_rejected.json with the reason.
  - A board that answers "not found" (HTTP 404/410) on 5 runs in a row is retired: its roles
    are closed and the company goes back to the weekly careers-page search, which finds the
    board it moved to. Other errors (timeouts, 5xx, bot walls) never retire a board.

Companies with a custom careers page read by careers_llm.py come from data/page_jobs.json.

Usage: python3 scripts/fetch_jobs.py [--only ID]
"""
import hashlib
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import boards
from ats import fetch_board
from common import DATA, append_run, load_companies, load_json, save_companies, save_json, sectors
from jobgeo import Locator
from places import approx_from_text, save_geocode_cache
from roles import classify, job_sectors

KEEP_DAYS = 60             # closed and rejected roles stay listed this long
GONE_AFTER_RUNS = 5        # consecutive "not found" answers before a board is retired
FIELDS = ("ats", "external_id", "title", "url", "location", "department", "employment_type", "posted_at")


def save_lines(path, rows: list[dict]) -> None:
    """A JSON array with one object per line: small files, readable diffs."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows)
                   + ("\n" if rows else "") + "]\n", encoding="utf-8")
    tmp.replace(path)


def board_key(cid: str, ats: str, token: str) -> str:
    return f"{cid}|{ats}|{token}"


def page_jobs_of(c: dict, page_jobs: dict) -> list[dict]:
    out = []
    for j in (page_jobs.get(c["id"]) or {}).get("jobs", []):
        ext = hashlib.sha1(f"{j['title']}|{j.get('location', '')}".lower().encode()).hexdigest()[:12]
        mode = j.get("work_mode")
        out.append({"ats": "page", "external_id": ext, "title": j["title"], "url": j.get("url", ""),
                    "location": j.get("location", ""), "department": j.get("department", ""),
                    "remote": mode if mode in ("remote", "hybrid") else None,
                    "employment_type": j.get("employment_type", ""), "posted_at": None, "description": ""})
    return out


def remote_of(job: dict) -> str | None:
    r = job.get("remote")
    if r in ("remote", "hybrid"):
        return r
    if r is True:
        return "remote"
    text = f"{job.get('location', '')} {job.get('title', '')}".lower()
    if "remote" in text:
        return "remote"
    if "hybrid" in text:
        return "hybrid"
    return None


def retire_board(c: dict, ats: str, token: str) -> None:
    """Forget a board that no longer exists; the weekly careers-page search looks again."""
    rest = [b for b in boards.boards(c) if (b.get("type"), b.get("token")) != (ats, token)]
    c["ats_retired"] = (c.get("ats_retired") or []) + [{"type": ats, "token": token}]
    if not rest:
        c["ats"] = None
    boards.set_boards(c, rest)
    if not rest:
        c["careers_status"] = None


def why_rejected(c: dict, cls: dict) -> str:
    labels = " / ".join(sectors()["sectors"][s]["label"].lower() for s in c.get("sectors", {}))
    family = sectors()["families"].get(cls["family"], cls["family"])
    return f"{family} role, not a {labels} role"


def main():
    only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else None
    now = datetime.now(timezone.utc).replace(microsecond=0)
    now_s = now.isoformat()
    cutoff = (now - timedelta(days=KEEP_DAYS)).isoformat()
    companies = load_companies()
    by_id = {c["id"]: c for c in companies}
    page_jobs = load_json(DATA / "page_jobs.json", {})
    prev_jobs = load_json(DATA / "jobs.json", None)
    baseline_run = prev_jobs is None
    prev = {j["key"]: j for j in (prev_jobs or [])}
    closed = load_json(DATA / "jobs_closed.json", [])
    rejected_prev = {j["key"]: j for j in load_json(DATA / "jobs_rejected.json", [])}
    rejected_expired = set(load_json(DATA / "rejected_expired.json", []))
    tracked = set(load_json(DATA / "tracked.json", []))
    health = load_json(DATA / "board_health.json", {})

    # one task per board (a company can have several: experienced hires, campus, a second region)
    tasks = []
    for c in companies:
        if (only and c["id"] != only) or c.get("status", "active") != "active":
            continue
        rejected = boards.rejected_keys(c)
        for b in boards.boards(c):
            if boards.bkey(b) not in rejected:
                tasks.append((c, b["type"], b["token"], bool(b.get("accepted_at"))))
        if c.get("careers_status") == "custom_page" and c["id"] in page_jobs:
            tasks.append((c, "page", "page", True))

    def work(task):
        c, ats, token, ok = task
        try:
            jobs = page_jobs_of(c, page_jobs) if ats == "page" else fetch_board(ats, token)
        except Exception as e:
            return task, None, f"{type(e).__name__}: {e}"[:200], None
        verdict = None if ok else boards.assess(c, ats, token, jobs)   # judged on today's postings
        return task, jobs, None, verdict

    locator = Locator(allow_network=True)
    jobs_out, errors, verdicts = [], {}, Counter()
    rejected_now, still_rejected = {}, set()
    ok_boards, fetched_keys, gone_boards = set(), set(), set()
    with ThreadPoolExecutor(max_workers=8) as pool:
        for (c, ats, token, _), fetched, err, verdict in pool.map(work, tasks):
            bk = board_key(c["id"], ats, token)
            if err:
                errors[bk] = err
                if ats != "page" and ("HTTP 404" in err or "HTTP 410" in err):
                    h = health.setdefault(bk, {"not_found_runs": 0, "since": now_s})
                    h["not_found_runs"] += 1
                    h["last_error"] = err
                    if h["not_found_runs"] >= GONE_AFTER_RUNS:
                        gone_boards.add(bk)
                        retire_board(c, ats, token)
                        health.pop(bk, None)
                else:
                    health.pop(bk, None)
                continue
            health.pop(bk, None)
            if verdict:
                boards.record(c, ats, token, verdict[0], verdict[1], "pipeline")
                verdicts[verdict[0]] += 1
                print(f"  {verdict[0].upper():7} {c['name']}: {ats}/{token}: {verdict[1]}", flush=True)
                if verdict[0] != "accept":
                    continue
            ok_boards.add(bk)
            first_time = baseline_run or bk not in tracked
            seen = set()
            for j in fetched:
                if not j.get("title"):
                    continue
                key = f"{c['id']}:{j['ats']}:{j['external_id']}"
                if key in seen:
                    continue
                seen.add(key)
                fetched_keys.add(key)
                cls = classify(j["title"], j.get("department", ""))
                secs = job_sectors(c, cls)
                if not secs:
                    still_rejected.add(key)
                    if key in rejected_prev or key in rejected_expired:
                        continue
                    rejected_now[key] = {
                        "key": key, "company_id": c["id"], "title": j["title"], "url": j.get("url"),
                        "location": j.get("location"), "family": cls["family"], "seniority": cls["seniority"],
                        "reason": why_rejected(c, cls), "rejected_at": now_s}
                    continue
                old = prev.get(key)
                jobs_out.append({
                    "key": key, "company_id": c["id"], "board": bk,
                    **{f: j.get(f) for f in FIELDS},
                    "remote": remote_of(j),
                    "family": cls["family"], "seniority": cls["seniority"], "commodity": cls["commodity"],
                    "sectors": secs,
                    "cities": locator.locate(j.get("location") or ""),
                    "first_seen_at": old["first_seen_at"] if old else now_s,
                    "baseline": old.get("baseline", False) if old else first_time,
                })

    current = {j["key"] for j in jobs_out}
    newly_closed = []
    for k, j in prev.items():
        if k in current:
            continue
        b = j.get("board")
        if k in still_rejected:
            continue                     # still open, now rejected (rule change): listed with the rejected roles
        if b in gone_boards or (b in ok_boards and k not in fetched_keys):
            newly_closed.append(dict(j, closed_at=now_s))
        elif (only and j["company_id"] != only) or b in errors:
            jobs_out.append(j)           # not read today, or the board errored: keep yesterday's role
            current.add(k)
        # else: its board is no longer read (rejected or removed by hand): dropped quietly
    latest = {}
    for j in closed + newly_closed:      # a role that closed, reopened and closed again keeps its last closure
        if j["closed_at"] >= cutoff and j["key"] not in current:
            if j["key"] not in latest or j["closed_at"] > latest[j["key"]]["closed_at"]:
                latest[j["key"]] = j
    closed = sorted(latest.values(), key=lambda j: (j["closed_at"], j["key"]), reverse=True)

    # rejected roles: kept 60 days from their rejection, then remembered only by key while still open
    rejected = {**rejected_prev, **rejected_now}
    for k, j in list(rejected.items()):
        if j["rejected_at"] < cutoff:
            del rejected[k]
            if k in still_rejected:
                rejected_expired.add(k)
    unread = {b.split("|")[0] for b in errors} | ({c["id"] for c in companies if c["id"] != only} if only else set())
    rejected_expired = {k for k in rejected_expired if k in still_rejected or k.split(":")[0] in unread}
    rejected_list = sorted(rejected.values(), key=lambda j: (j["rejected_at"], j["key"]), reverse=True)

    jobs_out.sort(key=lambda j: (j["first_seen_at"], j["company_id"], j["title"], j["key"]), reverse=True)
    new_today = [j for j in jobs_out if j["first_seen_at"] == now_s and not j["baseline"]]

    # cities named by open and recently closed roles (coordinates for the sticks on the globe)
    for j in closed:
        if "cities" not in j:
            j["cities"] = locator.locate(j.get("location") or "")
    used = {k for j in jobs_out + closed for k in j.get("cities", [])}
    prev_cities = load_json(DATA / "cities.json", {})
    city_table = {k: locator.places.get(k) or prev_cities.get(k) for k in sorted(used)}
    city_table = {k: v for k, v in city_table.items() if v}

    # companies with no known HQ: an approximate pin from the cities their roles name
    placed = 0
    locs = {}
    for j in jobs_out:
        locs.setdefault(j["company_id"], []).append(j.get("location") or "")
    for cid, texts in locs.items():
        c = by_id.get(cid)
        if c and not (c.get("city") or c.get("country")) and approx_from_text(c, texts):
            placed += 1
    save_companies(companies)

    save_lines(DATA / "jobs.json", jobs_out)
    save_lines(DATA / "jobs_closed.json", closed)
    save_lines(DATA / "jobs_rejected.json", rejected_list)
    save_json(DATA / "rejected_expired.json", sorted(rejected_expired))
    save_json(DATA / "cities.json", city_table)
    save_json(DATA / "tracked.json", sorted((tracked | ok_boards) - gone_boards))
    save_json(DATA / "board_health.json", dict(sorted(health.items())))
    save_geocode_cache()
    per_sector = Counter(s for j in jobs_out for s in j["sectors"])
    located = sum(1 for j in jobs_out if j["cities"])
    append_run({
        "at": now_s, "kind": "jobs", "baseline": baseline_run, "boards_checked": len(tasks),
        "boards_ok": len(ok_boards), "errors": errors, "jobs_open": len(jobs_out), "jobs_new": len(new_today),
        "jobs_closed": len(newly_closed), "jobs_rejected": len(rejected_now), "per_sector": dict(per_sector),
        "boards_judged": dict(verdicts), "boards_retired": sorted(gone_boards), "cities": len(city_table),
        "located_share": round(located / len(jobs_out), 3) if jobs_out else None, "geocoded": locator.lookups,
    })
    names = {c["id"]: c["name"] for c in companies}
    print(f"{'BASELINE ' if baseline_run else ''}run {now_s}: {len(ok_boards)}/{len(tasks)} boards published, "
          f"{len(jobs_out)} open roles ({dict(per_sector)}), {len(new_today)} new, {len(newly_closed)} closed, "
          f"{len(rejected_now)} newly rejected, {len(errors)} errors, boards judged {dict(verdicts)}, "
          f"{len(city_table)} cities ({locator.lookups} geocoded)")
    for j in new_today[:40]:
        print(f"  NEW  {names.get(j['company_id'])}: {j['title']} ({j['location']})")
    for b, e in list(errors.items())[:30]:
        print(f"  ERR  {b}: {e}")


if __name__ == "__main__":
    main()
