"""Daily tracker: senior (10+ years) analytics roles at Hyderabad GCCs.

Run with: python -m tracker.gcc
Config: the `gcc` section of config.yaml. State: data/gcc_seen.json, data/gcc_jobs.csv.
"""
import concurrent.futures as cf
import csv
import datetime as dt
import json
import os
import re
import sys
import time
from zoneinfo import ZoneInfo

import yaml

from . import fetchers as F
from .notify import send_email

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
TODAY = dt.datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()


def load_json(name, default):
    path = os.path.join(DATA, name)
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(name, obj):
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, sort_keys=True, ensure_ascii=False)

# --- experience parsing ---------------------------------------------------
NUM = r"(\d{1,2})"
DASH = r"\s*(?:-|–|—|to)\s*"
YEARS = r"\+?\s*(?:years?|yrs?)\b"
EXP_RANGE = re.compile(NUM + r"\s*\+?" + DASH + NUM + r"\s*" + YEARS, re.I)
EXP_PLUS = re.compile(NUM + r"\s*\+\s*(?:years?|yrs?)\b", re.I)
EXP_MIN = re.compile(r"(?:minimum|at least|min\.)\s*(?:of\s*)?" + NUM + r"\s*" + YEARS, re.I)
EXP_PLAIN = re.compile(NUM + r"\s*(?:years?|yrs?)\b(?=[^.;]{0,60}(?:experience|computer science|related field))",
                       re.I)
NOT_REQUIREMENT_BEFORE = re.compile(r"(diploma|past|after|over the|in business|founded|celebrat)\W*(\w+\W+){0,4}$",
                                    re.I)
NOT_REQUIREMENT_AFTER = re.compile(r"^\W*(ago|in business|of (history|heritage|service|innovation))", re.I)


def experience(text):
    """Return (lowest_required, highest_mentioned) years for the main requirement, or None.

    The main requirement is the mention with the largest lower bound, so "8+ years overall,
    3+ years of Spark" reads as 8. Company-history numbers ("40 years ago") and diploma-only
    tracks are ignored.
    """
    text = text or ""
    found = []
    spans = []

    def add(m, lo, hi):
        if any(s <= m.start() < e for s, e in spans):
            return
        before, after = text[max(0, m.start() - 40):m.start()], text[m.end():m.end() + 25]
        if NOT_REQUIREMENT_BEFORE.search(before) or NOT_REQUIREMENT_AFTER.search(after):
            return
        if not 1 <= lo <= 25 or (hi is not None and not lo <= hi <= 30):
            return
        spans.append((m.start(), m.end()))
        found.append((lo, hi))

    for m in EXP_RANGE.finditer(text):
        add(m, int(m.group(1)), int(m.group(2)))
    for pattern in (EXP_PLUS, EXP_MIN, EXP_PLAIN):
        for m in pattern.finditer(text):
            add(m, int(m.group(1)), None)
    if not found:
        return None
    lo, hi = max(found, key=lambda f: (f[0], f[1] or 0))
    return lo, hi


def seniority(years, cfg):
    """'senior' (asks 10+, or a range from 8+ reaching 10, e.g. 8-12), 'near' (8+ or 9+), or None."""
    if not years:
        return None
    lo, hi = years
    if lo >= cfg["min_years"]:
        return "senior"
    if lo >= cfg["near_years"]:
        return "senior" if hi and hi >= cfg["min_years"] else "near"
    return None


def years_label(years):
    if not years:
        return "not stated"
    lo, hi = years
    return f"{lo}-{hi} yrs" if hi else f"{lo}+ yrs"


# --- fetching -------------------------------------------------------------
MULTI_LOCATION = re.compile(r"^\s*\d+\s+locations\s*$", re.I)


def title_ok(title, g):
    return (any(re.search(p, title, re.I) for p in g["title_include"])
            and not any(re.search(p, title, re.I) for p in g["title_exclude"]))


START = time.monotonic()
PAUSE = time.sleep  # replaced in tests


def log(msg):
    elapsed = int(time.monotonic() - START)
    print(f"[{elapsed // 60:02d}:{elapsed % 60:02d}] {msg}", flush=True)


def out_of_time(g):
    return time.monotonic() - START > 60 * g.get("time_budget_minutes", 40)


def list_jobs(c, g):
    src = c["source"]
    if src == "workday":
        # searches are already limited to India via Workday's country facet
        return F.workday(c["name"], c["tenant"], c["wd"], c["site"], g["workday_queries"],
                         max_results_per_query=300)
    if src == "greenhouse":
        return F.greenhouse(c["name"], c["id"])
    if src == "smartrecruiters":
        return F.smartrecruiters(c["name"], c["id"], g["title_include"], g["title_exclude"])
    if src == "talentbrew":
        return F.talentbrew(c["name"], c["base"], c["org"],
                            ["data", "analytics", "business intelligence", "reporting"], g["location"].title())
    if src == "workable":
        return F.workable(c["name"], c["id"])
    if src == "recruitee":
        return F.recruitee(c["name"], c["id"])
    raise ValueError(f"unsupported source {src}")


def fill_details(job):
    """Fetch description (and real locations for multi-location Workday rows)."""
    if "myworkdayjobs.com" in job["url"]:
        details = F.workday_details(job["url"])
        if details:
            job["location"], job["description"] = details[0] or job["location"], details[1]
    elif "/search-jobs" not in job["url"] and job["id"].startswith("tb-"):
        job["description"] = F.talentbrew_description(job["url"])
    return job


def scan_company(c, g, known):
    loc = re.compile(rf"\b{re.escape(g['location'])}\b", re.I)
    jobs = [j for j in list_jobs(c, g) if title_ok(j["title"], g)]
    candidates = [j for j in jobs if loc.search(j["location"] or "") or MULTI_LOCATION.match(j["location"] or "")]
    todo = []
    for j in candidates:
        cached = known.get(j["id"])
        if cached and "years" in cached:
            j["location"] = cached.get("location", j["location"])
            j["years"] = tuple(cached["years"]) if cached["years"] else None
        else:
            todo.append(j)
    with cf.ThreadPoolExecutor(3) as ex:
        list(ex.map(lambda job: _safe_fill(job, g), todo))
    for j in todo:
        j["years"] = experience(j.get("description"))
    return [j for j in candidates if loc.search(j["location"] or "")], len(jobs)


def _safe_fill(job, g):
    if out_of_time(g):
        job.setdefault("description", "")
        job["detail_failed"] = True
        return job
    try:
        fill_details(job)
    except Exception:
        job.setdefault("description", "")
        job["detail_failed"] = True  # don't cache; retry on the next run
    return job


# --- report ---------------------------------------------------------------
def run(cfg, scan=scan_company):
    g = cfg["gcc"]
    known = load_json("gcc_seen.json", {})
    open_jobs, errors, manual, summary = [], [], [], []

    def one(c):
        if c["source"] == "manual":
            return c, None, None
        if out_of_time(g):
            return c, None, "skipped: daily time limit reached (checked again next run)"
        try:
            res = scan(c, g, known)
            log(f"{c['name']}: {res[1]} analytics titles, {len(res[0])} in Hyderabad")
            return c, res, None
        except Exception as e:
            log(f"{c['name']}: FAILED {str(e)[:150]}")
            return c, None, str(e)[:200]

    log(f"Checking {len(g['companies'])} companies")
    # Workday companies run one at a time (Workday rate-limits bursts); other boards in parallel.
    # A company Workday refuses (HTTP 429) is tried once more at the end. After 3 refusals in a
    # row the run pauses to let the limit reset; after too many pauses it stops asking Workday.
    cooldown = 60 * g.get("workday_cooldown_minutes", 10)
    max_pauses = g.get("workday_max_pauses", 3)
    with cf.ThreadPoolExecutor(4) as ex:
        others = {c["name"]: ex.submit(one, c) for c in g["companies"] if c["source"] != "workday"}
        workday, streak, pauses = {}, 0, 0
        queue = [(c, 1) for c in g["companies"] if c["source"] == "workday"]
        while queue:
            c, attempt = queue.pop(0)
            if pauses > max_pauses:
                workday.setdefault(c["name"], (c, None, "skipped: Workday kept refusing this computer today"))
                continue
            if attempt == 2:
                log(f"{c['name']}: trying Workday again")
            workday[c["name"]] = one(c)
            if "429" not in (workday[c["name"]][2] or ""):
                streak = 0
                continue
            streak += 1
            if attempt == 1:
                queue.append((c, 2))
            if streak >= 3:
                streak, pauses = 0, pauses + 1
                if pauses <= max_pauses and queue and not out_of_time(g):
                    log(f"Workday refused 3 times in a row; pausing {cooldown // 60} min "
                        f"({pauses}/{max_pauses})")
                    PAUSE(cooldown)
        results = [workday[c["name"]] if c["name"] in workday else others[c["name"]].result()
                   for c in g["companies"]]
    for c, res, err in results:
        if c["source"] == "manual":
            manual.append(c["name"])
            continue
        if err:
            errors.append(f"{c['name']} ({c['source']}): {err}")
            continue
        jobs, analytics_total = res
        qualifying = 0
        for j in jobs:
            j["level"] = seniority(j.get("years"), g)
            entry = known.setdefault(j["id"], {"first_seen": TODAY})
            entry.update(location=j["location"], title=j["title"], company=j["company"], url=j["url"],
                         last_seen=TODAY)
            if j.get("detail_failed"):
                entry.pop("years", None)
            else:
                entry["years"] = list(j["years"]) if j.get("years") else None
            j["first_seen"] = entry["first_seen"]
            if j["level"]:
                qualifying += 1
                open_jobs.append(j)
        summary.append((c["name"], analytics_total, len(jobs), qualifying))
        unread = sum(1 for j in jobs if j.get("detail_failed"))
        if unread:
            errors.append(f"{c['name']}: {unread} job descriptions couldn't be read (retried next run)")
    # forget jobs not seen for 30 days so the state file stays small
    for jid in [k for k, v in known.items() if v.get("last_seen", TODAY) < _days_ago(30)]:
        del known[jid]
    open_jobs.sort(key=lambda j: (j["first_seen"] != TODAY, -(j["years"] or (0,))[0], j["company"], j["title"]))
    return open_jobs, errors, manual, summary, known


def _days_ago(n):
    return (dt.date.fromisoformat(TODAY) - dt.timedelta(days=n)).isoformat()


def report(open_jobs, errors, manual, summary, g):
    senior = [j for j in open_jobs if j["level"] == "senior"]
    near = [j for j in open_jobs if j["level"] == "near"]
    new = [j for j in senior if j["first_seen"] == TODAY]
    lines = [f"Hyderabad GCC analytics roles ({g['min_years']}+ years) - {TODAY}",
             f"{len(senior)} open, {len(new)} new today. {len(near)} near matches ({g['near_years']}+ years).", ""]

    def block(title, jobs):
        if not jobs:
            return
        lines.extend([title, "-" * len(title)])
        for i, j in enumerate(jobs, 1):
            tag = "NEW " if j["first_seen"] == TODAY else ""
            lines.extend([f"{i}. {tag}{j['title']} - {j['company']}",
                          f"   {years_label(j['years'])} | {j['location']} | first seen {j['first_seen']}",
                          f"   {j['url']}", ""])

    # The complete list every day; roles first seen today come first and are tagged NEW.
    order = lambda j: (j["first_seen"] != TODAY, j["company"].lower(), j["title"].lower())
    block(f"ALL OPEN ROLES ({g['min_years']}+ years) - complete list, NEW = first seen today",
          sorted(senior, key=order))
    block(f"NEAR MATCHES ({g['near_years']}-{g['min_years'] - 1}+ years)", sorted(near, key=order))
    if manual:
        lines += ["Not auto-covered (check their careers page / LinkedIn):", ", ".join(manual), ""]
    lines += ["Per company (analytics titles anywhere / in Hyderabad / qualifying):"]
    lines += [f" - {n}: {a} / {h} / {q}" for n, a, h, q in summary]
    if errors:
        lines += ["", "Fetch problems:"] + [f" - {e}" for e in errors]
    return "\n".join(lines), len(senior), len(new)


def save_csv(open_jobs):
    with open(os.path.join(DATA, "gcc_jobs.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["first_seen", "company", "title", "experience", "level", "location", "url"])
        for j in open_jobs:
            w.writerow([j["first_seen"], j["company"], j["title"], years_label(j["years"]), j["level"],
                        j["location"], j["url"]])


def main():
    cfg = yaml.safe_load(open(os.path.join(ROOT, "config.yaml"), encoding="utf-8"))
    try:  # which internet address job boards see (helps explain Workday rate limits)
        log("Public IP: " + F.requests.get("https://api.ipify.org", timeout=10).text.strip())
    except Exception as e:
        log(f"Public IP: unknown ({type(e).__name__})")
    open_jobs, errors, manual, summary, known = run(cfg)
    text, total, new = report(open_jobs, errors, manual, summary, cfg["gcc"])
    print(text)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8").write("```\n" + text + "\n```\n")
    if os.getenv("NO_EMAIL") != "1":
        try:
            send_email(f"Hyderabad GCC analytics {TODAY}: {new} new, {total} open (10+ yrs)", text)
        except Exception as e:
            # State is not saved, so tomorrow's email still marks today's roles as NEW.
            print(f"\nEMAIL FAILED: {type(e).__name__}: {e}\n"
                  "Check the EMAIL_USER / EMAIL_APP_PASSWORD / EMAIL_TO repository secrets.", flush=True)
            return 1
    save_json("gcc_seen.json", known)
    save_csv(open_jobs)
    print("\nEmail sent." if os.getenv("NO_EMAIL") != "1" else "\nEmail skipped (NO_EMAIL=1).")
    return 0


class _Tee:
    """Copy console output to a file as well (GCC_LOG_FILE), for runs whose
    console output is not kept, such as a self-hosted runner's."""

    def __init__(self, stream, file):
        self.stream, self.file = stream, file

    def write(self, s):
        self.stream.write(s)
        self.file.write(s)
        self.file.flush()

    def flush(self):
        self.stream.flush()


def _main_logged():
    path = os.getenv("GCC_LOG_FILE")
    if not path:
        return main()
    out, err = sys.stdout, sys.stderr
    with open(path, "w", encoding="utf-8") as f:
        sys.stdout, sys.stderr = _Tee(out, f), _Tee(err, f)
        try:
            code = main()
            print(f"\nexit code {code}")
            return code
        except BaseException:
            import traceback
            traceback.print_exc(file=f)
            raise
        finally:
            sys.stdout, sys.stderr = out, err


if __name__ == "__main__":
    sys.exit(_main_logged())
