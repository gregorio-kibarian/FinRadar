"""Daily: download the open roles of every company from its ATS board(s), classify
them, and diff them against yesterday.

Outputs (all in data/):
  jobs.json         open roles shown by the site
  jobs_closed.json  roles that disappeared, kept 60 days (with closed_at)
  tracked.json      boards read successfully at least once
  runs.json         one line of stats per run (errors included)

Rules (same as NeuroRadar):
  - A board whose call fails keeps yesterday's roles: nothing is marked closed on an error.
  - The very first run is a baseline: its roles are not flagged new. A board read for the
    first time is a baseline for that board, so newly covered companies do not flood the
    board with "new" roles. After that, "new" means first seen in the last 72 hours (site).
  - Every role is classified (family, seniority, commodity) and assigned to the sector
    views it belongs to (roles.job_sectors). Diversified employers (role_filter "sector")
    only keep relevant roles; a role that becomes irrelevant after a rule change is simply
    dropped, never reported as closed.

  - A board that answers "not found" (HTTP 404/410) on 5 runs in a row is retired: its roles
    are closed and the company goes back to the weekly careers-page search (find_careers.py),
    which finds the board it moved to. Other errors (timeouts, 5xx, bot walls) never retire a board.

Companies with a custom careers page read by careers_llm.py come from data/page_jobs.json.

Usage: python3 scripts/fetch_jobs.py [--only ID]
"""
import hashlib
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from ats import fetch_board, readable
from common import DATA, append_run, load_companies, load_json, save_companies, save_json
from places import approx_from_text
from roles import classify, job_sectors

CLOSED_KEEP_DAYS = 60
GONE_AFTER_RUNS = 5        # consecutive "not found" answers before a board is retired
FIELDS = ("ats", "external_id", "title", "url", "location", "department", "employment_type", "posted_at")


def boards_of(c: dict) -> list[tuple[str, str]]:
    rejected = {(r.get("type"), r.get("token")) for r in c.get("ats_rejected", [])}
    out = []
    for b in [c.get("ats")] + list(c.get("ats_extra") or []):
        if (b and c.get("careers_status") == "ats" and readable(b.get("type", ""), b.get("token", ""))
                and (b.get("type"), b.get("token")) not in rejected):
            pair = (b["type"], b["token"])
            if pair not in out:
                out.append(pair)
    return out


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
    board = {"type": ats, "token": token}
    if c.get("ats") and (c["ats"].get("type"), c["ats"].get("token")) == (ats, token):
        c["ats_retired"] = (c.get("ats_retired") or []) + [board]
        extra = [b for b in c.get("ats_extra") or [] if readable(b.get("type", ""), b.get("token", ""))]
        if extra:                      # promote the next board (e.g. the campus board) to main board
            c["ats"], c["ats_extra"] = extra[0], extra[1:]
        else:
            c["ats"], c["careers_status"] = None, None
    else:
        c["ats_extra"] = [b for b in c.get("ats_extra") or [] if (b.get("type"), b.get("token")) != (ats, token)]
        c["ats_retired"] = (c.get("ats_retired") or []) + [board]


def main():
    only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else None
    now = datetime.now(timezone.utc).replace(microsecond=0)
    now_s = now.isoformat()
    companies = load_companies()
    by_id = {c["id"]: c for c in companies}
    page_jobs = load_json(DATA / "page_jobs.json", {})
    prev_jobs = load_json(DATA / "jobs.json", None)
    baseline_run = prev_jobs is None
    prev = {j["key"]: j for j in (prev_jobs or [])}
    closed = load_json(DATA / "jobs_closed.json", [])
    tracked = set(load_json(DATA / "tracked.json", []))

    # one task per board (a company can have several: experienced hires, campus, a second region)
    tasks = []
    for c in companies:
        if only and c["id"] != only:
            continue
        if c.get("status", "active") != "active":
            continue
        for ats, token in boards_of(c):
            tasks.append((c, ats, token))
        if c.get("careers_status") == "custom_page" and c["id"] in page_jobs:
            tasks.append((c, "page", "page"))

    def work(task):
        c, ats, token = task
        try:
            jobs = page_jobs_of(c, page_jobs) if ats == "page" else fetch_board(ats, token)
            return task, jobs, None
        except Exception as e:
            return task, None, f"{type(e).__name__}: {e}"[:200]

    health = load_json(DATA / "board_health.json", {})
    jobs_out, errors = [], {}
    ok_boards, fetched_keys, gone_boards = set(), set(), set()
    filtered = Counter()
    with ThreadPoolExecutor(max_workers=8) as pool:
        for (c, ats, token), fetched, err in pool.map(work, tasks):
            bkey = board_key(c["id"], ats, token)
            if err:
                errors[bkey] = err
                if ats != "page" and ("HTTP 404" in err or "HTTP 410" in err):
                    h = health.setdefault(bkey, {"not_found_runs": 0, "since": now_s})
                    h["not_found_runs"] += 1
                    h["last_error"] = err
                    if h["not_found_runs"] >= GONE_AFTER_RUNS:
                        gone_boards.add(bkey)
                        retire_board(c, ats, token)
                        health.pop(bkey, None)
                else:
                    health.pop(bkey, None)
                continue
            health.pop(bkey, None)
            ok_boards.add(bkey)
            first_time = baseline_run or bkey not in tracked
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
                    filtered[c["id"]] += 1
                    continue
                old = prev.get(key)
                jobs_out.append({
                    "key": key, "company_id": c["id"], "board": bkey,
                    **{f: j.get(f) for f in FIELDS},
                    "remote": remote_of(j),
                    "family": cls["family"], "seniority": cls["seniority"], "commodity": cls["commodity"],
                    "sectors": secs,
                    "first_seen_at": old["first_seen_at"] if old else now_s,
                    "last_seen_at": now_s,
                    "baseline": old.get("baseline", False) if old else first_time,
                })

    current = {j["key"] for j in jobs_out}
    newly_closed = []
    for k, j in prev.items():
        if k in current:
            continue
        b = j.get("board")
        if b in gone_boards or (b in ok_boards and k not in fetched_keys):
            newly_closed.append(dict(j, closed_at=now_s))
        elif (only and j["company_id"] != only) or b in errors:
            jobs_out.append(j)          # not read today, or the board errored: keep yesterday's role
            current.add(k)
        # else: still open but no longer relevant after a rule change, or its board is no longer
        # tracked (removed from the company by hand): dropped quietly, not reported as closed
    cutoff = (now - timedelta(days=CLOSED_KEEP_DAYS)).isoformat()
    latest = {}
    for j in closed + newly_closed:   # a role that closed, reopened and closed again keeps its last closure
        if j["closed_at"] >= cutoff and j["key"] not in current:
            if j["key"] not in latest or j["closed_at"] > latest[j["key"]]["closed_at"]:
                latest[j["key"]] = j
    closed = sorted(latest.values(), key=lambda j: j["closed_at"], reverse=True)

    jobs_out.sort(key=lambda j: (j["first_seen_at"], j["company_id"], j["title"]), reverse=True)
    new_today = [j for j in jobs_out if j["first_seen_at"] == now_s and not j["baseline"]]

    # companies with no known HQ: an approximate pin from the cities their roles name
    placed = 0
    locs = {}
    for j in jobs_out:
        locs.setdefault(j["company_id"], []).append(j.get("location") or "")
    for cid, l in locs.items():
        c = by_id.get(cid)
        if c and not (c.get("city") or c.get("country")) and approx_from_text(c, l):
            placed += 1
    if placed or gone_boards:
        save_companies(companies)

    save_json(DATA / "jobs.json", jobs_out)
    save_json(DATA / "jobs_closed.json", closed)
    save_json(DATA / "tracked.json", sorted((tracked | ok_boards) - gone_boards))
    save_json(DATA / "board_health.json", dict(sorted(health.items())))
    per_sector = Counter(s for j in jobs_out for s in j["sectors"])
    append_run({
        "at": now_s, "kind": "jobs", "baseline": baseline_run, "boards_checked": len(tasks),
        "boards_ok": len(ok_boards), "errors": errors, "jobs_open": len(jobs_out), "jobs_new": len(new_today),
        "jobs_closed": len(newly_closed), "per_sector": dict(per_sector),
        "filtered_out": sum(filtered.values()), "boards_retired": sorted(gone_boards),
    })
    names = {c["id"]: c["name"] for c in companies}
    print(f"{'BASELINE ' if baseline_run else ''}run {now_s}: {len(ok_boards)}/{len(tasks)} boards ok, "
          f"{len(jobs_out)} open roles ({dict(per_sector)}), {len(new_today)} new, {len(newly_closed)} closed, "
          f"{len(errors)} errors, {sum(filtered.values())} roles filtered as not relevant")
    for j in new_today[:40]:
        print(f"  NEW  {names.get(j['company_id'])}: {j['title']} ({j['location']})")
    for b, e in list(errors.items())[:30]:
        print(f"  ERR  {b}: {e}")


if __name__ == "__main__":
    main()
