#!/usr/bin/env python3
"""
Track things that are not wrong, just not available *yet*.

Canvas fills in slowly: slides land days after the lecture, professors set due
dates late, a course shell stays last semester's copy for a fortnight. This
keeps a standing list of those open items, re-checks them every run, and closes
them automatically when they resolve — so nothing quietly stays missing.

What it watches:
  - lectures with no slides matched yet
  - courses with no syllabus downloaded
  - assignments published with no due date
  - courses with no meeting times in class-schedule.json
  - lecture notes still empty days later
  - course bases still stubs
  - courses that look like a previous term's copy
  - slide decks in formats nothing here can read (.ppt, .doc)
  - due dates that two sources disagree on (Canvas, a homework PDF,
    class-schedule.json, the course-base schedule table)
  - homework posted as a file with no due date found in it
  - homework the course-base schedule says is out, with nothing posted
  - announcements naming a date that nothing in the schedule is on
  - Canvas fetches that failed, so a course's list may be stale

    ./followups.py            update and print
    ./followups.py --list     print without writing
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import canvas_sync as cs           # noqa: E402
import lecture_notes as ln         # noqa: E402
import schedule_lib as sl          # noqa: E402
import extra_dues as ed            # noqa: E402

STATE = HERE / ".followups.json"
ANNOUNCE_LOOKBACK_DAYS = 21
RELEASE_GRACE_DAYS = 2
# words that mean an announcement is moving something
CHANGE_RE = re.compile(r"\b(postpon\w*|moved?|reschedul\w*|chang\w*|new (?:due )?date|"
                       r"extend\w*|extension|delay\w*|pushed|instead of)\b", re.I)
DUE_WORDS_RE = re.compile(r"\b(exam|midterm|final|quiz|homework|hw\s*\d|assignment|"
                          r"project|lab|due)\b", re.I)
STALE_FORMATS = {".ppt", ".doc"}
EMPTY_NOTE_AFTER_DAYS = 3
STUB_BASE_WORDS = 60


def walk(folder: Path):
    """Every file under a course folder, ignoring dot-directories.

    Course folders pick up virtualenvs and .git checkouts from your own work;
    without this, a scan walks thousands of site-packages files.
    """
    if not folder.is_dir():
        return
    for f in folder.rglob("*"):
        if any(part.startswith(".") for part in f.relative_to(folder).parts):
            continue
        if f.is_file():
            yield f


def load(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError:
            pass
    return default


def scan() -> dict[str, dict]:
    """Everything currently open, keyed by a stable id."""
    today = dt.date.today()
    items: dict[str, dict] = {}

    cache = load(cs.CACHE_FILE, {})
    sync = load(cs.STATE_FILE, {})
    index = load(ln.INDEX_FILE, {})
    materials = load(ln.MATERIALS_STATE, {})
    schedule = sl.load_schedule()
    mat_cfg = load(HERE / "materials-config.json", {})
    root_name = mat_cfg.get("root", "Coursework")

    def add(kind: str, course: str, label: str, detail: str = "") -> None:
        items["%s|%s|%s" % (kind, course, label)] = {
            "kind": kind, "course": course, "label": label, "detail": detail}

    # --- lectures still missing their slides -------------------------
    for slug, days in index.items():
        folder, _ = cs.find_folder([slug])
        for iso, rec in days.items():
            day = dt.datetime.strptime(iso, "%Y-%m-%d").date()
            if day > today:
                continue
            if not rec.get("material"):
                add("no_slides", slug, rec["note"], "lecture was %s" % iso)
            # notes left empty a few days on
            if folder and (today - day).days >= EMPTY_NOTE_AFTER_DAYS:
                note = folder / ("%s.md" % rec["note"])
                if note.exists():
                    import summarize_lectures as smz
                    body = note.read_text(encoding="utf-8")
                    already = smz.SUM_START in body          # drafted from slides
                    if not already and smz.own_words(body) < 15:
                        add("empty_note", slug, rec["note"],
                            "no notes written, %d days on" % (today - day).days)

    # --- per-course checks -------------------------------------------
    for c in cache.get("courses", []):
        slug, cid = c["slug"], c.get("id")

        course_dir = cs.ROOT / root_name / mat_cfg.get("folders", {}).get(slug, slug)
        # Anywhere in the course folder counts — a syllabus saved by hand at the
        # top level is still a syllabus, and used to read as missing forever.
        have_syllabus = any("syllabus" in f.name.lower() for f in walk(course_dir))
        if not have_syllabus:
            add("no_syllabus", slug, "syllabus not downloaded",
                "nothing named *syllabus* under %s/" % course_dir.name)

        course_sched = schedule.get("courses", {}).get(slug) or {}
        meetings = course_sched.get("meetings") or []
        if not meetings and not course_sched.get("asynchronous"):
            add("no_meetings", slug, "no meeting times set",
                "add them to class-schedule.json")

        folder, _ = cs.find_folder([slug])
        if folder:
            base = sorted(folder.glob("*COURSE BASE*.md"))
            if base:
                import course_base as cb
                if cb.handwritten_words(base[0].read_text(encoding="utf-8")) < STUB_BASE_WORDS:
                    add("stub_base", slug, "course base is still a stub",
                        "run course_base.py --brief")

        # decks nothing here can read
        for f in sorted(walk(course_dir)):
            if f.suffix.lower() in STALE_FORMATS:
                add("unreadable", slug, f.name,
                    "legacy format — ask for a PDF or export one")

        for rec in (materials.get(slug) or {}).values():
            if rec.get("locked"):
                add("locked", slug, rec.get("title", "?"),
                    "will download automatically once unlocked")

        # a course still showing last term's dates
        assigns = (sync.get(slug) or {}).get("assignments", {})
        dated = [a for a in assigns.values() if a.get("due")]
        if dated and all((cs.local(a["due"]) or today).year != today.year for a in dated):
            add("stale_shell", slug, "course looks like a previous term's copy",
                "every due date is from another year")

        undated = [a for a in assigns.values()
                   if not a.get("due") and (a.get("points") or 0) > 0]
        if undated:
            add("undated", slug, "%d assignment(s) with no due date" % len(undated),
                "; ".join(sorted(a["name"] for a in undated)[:3]))

        failed = (sync.get(slug) or {}).get("fetch_errors") or {}
        for what, err in sorted(failed.items()):
            add("fetch_failed", slug, "couldn't fetch %s from Canvas" % what,
                "%s — showing the last list that loaded" % err)

    scan_dues(add, sync, cache, schedule, today)
    return items


def _fmt_day(d: dt.date) -> str:
    return d.strftime("%a %b %-d")


def scan_dues(add, sync: dict, cache: dict, schedule: dict, today: dt.date) -> None:
    """Due dates Canvas can't vouch for: disagreements, gaps, announcements."""
    import daily_note as dn
    res = ed.gather(dn.collect(sync, cache), schedule)

    # two sources, two dates: only worth a look while the item is still ahead
    for c in res["conflicts"]:
        if c["kept_due"].date() < today - dt.timedelta(days=1):
            continue
        add("date_conflict", c["slug"], c["name"], "%s says %s · %s says %s" % (
            ed.SOURCE_NAME[c["kept"]], _fmt_day(c["kept_due"].date()),
            ed.SOURCE_NAME[c["other"]], _fmt_day(c["other_due"].date())))

    for u in res["undated"]:
        add("hw_no_date", u["slug"], u["name"],
            "posted as a file, no due date found in it — check it")

    # "HW2 out" on the schedule, but no HW2 anywhere yet
    have = {(a["slug"], a.get("num")) for a in res["all"]
            if a.get("kind") == "homework" and a["source"] in ("canvas", "pdf")}
    have |= {(u["slug"], ed.item_key(u["name"])[1]) for u in res["undated"]}
    due_on = {(a["slug"], a.get("num")): a["due"].date() for a in res["all"]
              if a.get("kind") == "homework" and a["source"] == "table"}
    for r in res["released"]:
        key = (r["slug"], r["num"])
        due = due_on.get(key)
        if key in have or (today - r["date"]).days < RELEASE_GRACE_DAYS:
            continue
        if due and due < today:
            continue
        add("not_posted", r["slug"], "Homework %s" % r["num"],
            "schedule said it comes out %s%s — nothing posted yet" % (
                _fmt_day(r["date"]), ", due %s" % _fmt_day(due) if due else ""))

    # an announcement moving a date to somewhere nothing is scheduled
    known: dict[str, set] = {}
    for a in res["all"]:
        known.setdefault(a["slug"], set()).add(a["due"].date())
    for slug, course in sync.items():
        if not isinstance(course, dict):
            continue
        for ann in (course.get("announcements") or {}).values():
            posted = cs.local(ann.get("posted_at"))
            if not posted or (today - posted.date()).days > ANNOUNCE_LOOKBACK_DAYS:
                continue
            text = "%s. %s" % (ann.get("title", ""), ann.get("excerpt", ""))
            if not (CHANGE_RE.search(text) and DUE_WORDS_RE.search(text)):
                continue
            dates = set()
            for m in ed.ANY_DATE_RE.finditer(text):
                g = m.groupdict()
                month = ed._month(g["mon"]) if g["mon"] else int(g["m"])
                day = int(g["day"] or g["d"])
                if month:
                    d = ed._year_for(month, day, schedule, posted.date())
                    if d and d >= posted.date():
                        dates.add(d)
            unknown = sorted(d for d in dates if d not in known.get(slug, set()) and d >= today)
            if unknown:
                add("announce_date", slug, ann.get("title", "(untitled)"),
                    "mentions %s, but nothing in your schedule is on that date"
                    % " and ".join(_fmt_day(d) for d in unknown))


def update(write: bool) -> tuple[dict, list[str], list[str]]:
    today = dt.date.today().isoformat()
    old = load(STATE, {})
    now = scan()

    opened, closed = [], []
    for key, item in now.items():
        if key in old:
            item["first_seen"] = old[key].get("first_seen", today)
        else:
            item["first_seen"] = today
            opened.append(key)
        item["last_seen"] = today
    for key in old:
        if key not in now:
            closed.append(key)

    if write:
        STATE.write_text(json.dumps(now, indent=1, sort_keys=True))
    return now, opened, closed


HEADINGS = {
    "no_slides": "Slides not posted yet",
    "empty_note": "Lectures with no notes written",
    "no_syllabus": "Syllabus not downloaded",
    "no_meetings": "Meeting times missing",
    "stub_base": "Course base still a stub",
    "unreadable": "Files in a format nothing can read",
    "locked": "Files locked by the instructor",
    "stale_shell": "Course still showing a previous term",
    "undated": "Assignments with no due date",
    "date_conflict": "Due dates that disagree",
    "announce_date": "Announcements that may move a date",
    "hw_no_date": "Homework posted as a file, no due date found",
    "not_posted": "Homework the schedule says is out, not posted",
    "fetch_failed": "Canvas fetch failed",
}
ORDER = ["fetch_failed", "date_conflict", "announce_date", "hw_no_date", "not_posted",
         "no_meetings", "stale_shell", "no_slides", "empty_note",
         "undated", "no_syllabus", "stub_base", "locked", "unreadable"]


def render(items: dict, today: dt.date) -> list[str]:
    if not items:
        return ["## Needs Attention", "", "*Nothing outstanding.*"]
    L = ["## Needs Attention"]
    by_kind: dict[str, list[dict]] = {}
    for it in items.values():
        by_kind.setdefault(it["kind"], []).append(it)
    for kind in ORDER:
        rows = by_kind.get(kind)
        if not rows:
            continue
        L.append("")
        L.append("**%s**" % HEADINGS.get(kind, kind))
        for it in sorted(rows, key=lambda r: (r["course"], r["label"]))[:8]:
            try:
                age = (today - dt.date.fromisoformat(it["first_seen"])).days
            except ValueError:
                age = 0
            since = "" if age < 1 else " · open %d day%s" % (age, "" if age == 1 else "s")
            detail = " — %s" % it["detail"] if it.get("detail") else ""
            L.append("- **%s** %s%s%s" % (it["course"], it["label"], detail, since))
        if len(rows) > 8:
            L.append("- *…and %d more*" % (len(rows) - 8))
    return L


def main() -> int:
    ap = argparse.ArgumentParser(description="Track items waiting on Canvas.")
    ap.add_argument("--list", action="store_true", help="print without writing state")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    items, opened, closed = update(write=not args.list)

    if not args.list and (opened or closed):
        lines = []
        for key in closed:
            kind, course, label = key.split("|", 2)
            lines.append("**%s** — resolved: %s" % (course, label))
        cs.log_activity(lines, dt.datetime.now(cs.TZ))

    if not args.quiet:
        print("\n".join(render(items, dt.date.today())))
        if closed:
            print("\nresolved since last run: %d" % len(closed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
