#!/usr/bin/env python3
"""
Build the morning daily note: yyyy-mm-dd.md in the vault's daily-notes folder.

Wake up, open today's note, and see: which classes you have and when, what is
due today, what got posted since yesterday (each linked to the daily note of
the day it is due), and a running list of everything due in the next 7 days.

Reads the state that canvas_sync.py maintains, so run it after a sync.
Meeting times come from class-schedule.json. Items Canvas does not know about
(homework posted as a PDF, exams, syllabus quiz rules) come from extra_dues.py.

Two managed blocks are rewritten in place. Anything you type between them is
left alone, so you can keep writing in the note all day.

Usage:
    ./daily_note.py                  # today
    ./daily_note.py --date 2026-09-14
    ./daily_note.py --dry-run
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import canvas_sync as cs   # noqa: E402  (shared config, paths, formatting)
import schedule_lib as sl  # noqa: E402
import followups as fu     # noqa: E402
import extra_dues as ed    # noqa: E402

TZ = cs.TZ
DAILY_DIR = cs.VAULT / cs.DAILY_DIRNAME
SCHEDULE_FILE = Path(__file__).resolve().parent / "class-schedule.json"

TOP_START, TOP_END = "<!-- daily:top:start -->", "<!-- daily:top:end -->"
WEEK_START, WEEK_END = "<!-- daily:week:start -->", "<!-- daily:week:end -->"
RUN_START, RUN_END = "<!-- daily:runlog:start -->", "<!-- daily:runlog:end -->"

WEEK_AHEAD = 7
NEW_WINDOW_DAYS = 1      # "posted since yesterday"
ANNOUNCE_DAYS = 3        # how far back the Announcements section looks


# ---------------------------------------------------------------- data

def load_json(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError:
            pass
    return default


def collect(state: dict, cache: dict) -> list[dict]:
    """Flatten every known assignment into one list."""
    bases = {c["slug"]: c.get("base") for c in cache.get("courses", [])}
    out = []
    for slug, course in state.items():
        if not isinstance(course, dict):
            continue
        for aid, a in course.get("assignments", {}).items():
            due = cs.local(a.get("due"))
            out.append({
                "id": aid,
                "slug": slug,
                "name": a.get("name", ""),
                "url": a.get("url", ""),
                "points": a.get("points"),
                "due": due,
                "first_seen": a.get("first_seen"),
                "baseline": course.get("baseline"),
                "base": bases.get(slug),
            })
    return out


def collect_announcements(state: dict, cache: dict) -> list[dict]:
    bases = {c["slug"]: c.get("base") for c in cache.get("courses", [])}
    out = []
    for slug, course in state.items():
        if not isinstance(course, dict):
            continue
        for aid, a in (course.get("announcements") or {}).items():
            out.append({
                "slug": slug, "base": bases.get(slug),
                "title": a.get("title", "(untitled)"),
                "posted": cs.local(a.get("posted_at")),
                "url": a.get("url", ""),
                "excerpt": a.get("excerpt", ""),
            })
    return out


def course_link(a: dict) -> str:
    return "[[%s]]" % a["base"] if a.get("base") else a["slug"]


def daylink(d: dt.datetime | dt.date) -> str:
    if isinstance(d, dt.datetime):
        d = d.date()
    return "[[%s]]" % d.strftime("%Y-%m-%d")


KIND_ICON = {"exam": "🚩", "quiz": "📝"}


def due_line(a: dict, bold: bool = False) -> str:
    """One checklist row: icon, name, time, course, points or source."""
    name = "[%s](%s)" % (a["name"], a["url"]) if a.get("source") == "pdf" and a.get("url") \
        else a["name"]
    if bold:
        name = "**%s**" % name
    icon = KIND_ICON.get(a.get("kind", ""))
    if icon and a["name"][:1].isalnum():          # leave course-supplied emoji alone
        name = "%s %s" % (icon, name)
    when = a["due"].strftime("%-I:%M %p") if a.get("time_known", True) else "time TBD"
    if a.get("source", "canvas") == "canvas":
        tail = cs.points({"points_possible": a["points"]})
    else:
        tail = a.get("kind", "") if a.get("kind") != "other" else ""
        note = ed.SOURCE_NOTE.get(a["source"])
        if note:
            tail = "%s · *%s*" % (tail, note) if tail else "*%s*" % note
    return "- [ ] %s — %s · %s%s" % (name, when, course_link(a), " · %s" % tail if tail else "")


# ---------------------------------------------------------------- render

def todays_classes(schedule: dict, day: dt.date) -> list[str]:
    iso = day.strftime("%Y-%m-%d")
    term = schedule.get("term") or {}
    in_term = True
    if term.get("start") and iso < term["start"]:
        in_term = False
    if term.get("end") and iso > term["end"]:
        in_term = False

    # campus closures, and days that run a different weekday's schedule
    if iso in (schedule.get("no_class") or []):
        return ["*University closed — no classes.*"]
    override = (schedule.get("day_override") or {}).get(iso)
    wd = override or day.strftime("%a")

    rows = []
    if override:
        rows.append(("00:00", "> [!info] Campus runs a **%s** schedule today." % wd))
    for slug, c in schedule.get("courses", {}).items():
        if iso in (c.get("no_class") or []):
            rows.append((("99:99"), "- ~~%s~~ — **no class today**" % slug))
            continue
        for m in (c.get("meetings") or []) if in_term else []:
            if wd not in (m.get("days") or []):
                continue
            if iso in (m.get("no_class") or []):
                rows.append(("99:97", "- ~~%s %s~~ — **not meeting today**"
                             % (slug, m.get("kind", ""))))
                continue
            start, end = m.get("start", ""), m.get("end", "")
            when = "**%s–%s**" % (start, end) if start and end else "**time TBD**"
            note = " · *%s*" % m["note"] if m.get("note") else ""
            link = ""
            if sl.wants_note(m):
                n = sl.occurrence_number(schedule, slug, m, day)
                link = " · [[%s]]" % sl.note_name(slug, m, n)
            rows.append((start or "99:98", "- %s · %s %s · %s%s%s" % (
                when, slug, m.get("kind", ""), m.get("location", ""), link, note)))
        for e in c.get("events") or []:
            if e.get("date") == iso:
                rows.append((e.get("start") or "00:00",
                             "- 🚩 **%s — %s**" % (slug, e.get("label", "event"))))
    rows.sort(key=lambda r: r[0])
    out = [r[1] for r in rows]
    if not in_term and not out:
        return ["*Outside the semester (%s – %s).*"
                % (term.get("start", "?"), term.get("end", "?"))]
    return out


def render_top(day: dt.date, assigns: list[dict], schedule: dict,
               now: dt.datetime, announcements: list[dict] | None = None) -> str:
    announcements = announcements or []
    L = [TOP_START,
         "<!-- Generated by daily_note.py. Edits inside this block are overwritten. -->",
         "#daily",
         "# %s" % day.strftime("%A, %B %-d, %Y"),
         "← %s · %s →" % (daylink(day - dt.timedelta(days=1)),
                           daylink(day + dt.timedelta(days=1))),
         ""]

    L.append("## Today's Classes")
    rows = todays_classes(schedule, day)
    L.extend(rows if rows else ["*No classes scheduled.*"])
    unset = [slug for slug, c in schedule.get("courses", {}).items()
             if not (c.get("meetings") or []) and not c.get("asynchronous")]
    if unset:
        L.append("")
        L.append("> [!note] Meeting times missing for **%s** — add them to `class-schedule.json`."
                 % ", ".join(sorted(unset)))
    L.append("")

    L.append("## Announcements")
    recent = [x for x in announcements
              if x["posted"] and 0 <= (day - x["posted"].date()).days <= ANNOUNCE_DAYS]
    if recent:
        for x in sorted(recent, key=lambda x: x["posted"], reverse=True):
            fresh = " **NEW**" if x["posted"].date() == day else ""
            when = x["posted"].strftime("%a %b %-d, %-I:%M %p")
            head = "[%s](%s)" % (x["title"], x["url"]) if x["url"] else x["title"]
            L.append("- **%s**%s · %s · %s" % (head, fresh, course_link(x), when))
            if x["excerpt"]:
                L.append("  %s" % x["excerpt"][:240])
    else:
        L.append("*Nothing in the last %d days.*" % ANNOUNCE_DAYS)
    L.append("")

    today_due = sorted([a for a in assigns if a["due"] and a["due"].date() == day],
                       key=lambda a: a["due"])
    L.append("## Due Today")
    if today_due:
        for a in today_due:
            L.append(due_line(a, bold=True))
    else:
        L.append("*Nothing due today.*")
    L.append("")

    # posted since yesterday, each pointing at the day it is due
    cutoff = (day - dt.timedelta(days=NEW_WINDOW_DAYS)).strftime("%Y-%m-%d")
    fresh = [a for a in assigns
             if a["first_seen"] and a["first_seen"] > cutoff
             and a["first_seen"] != a.get("baseline")]
    if fresh:
        L.append("## Newly Posted")
        for a in sorted(fresh, key=lambda a: (a["due"] or dt.datetime.max.replace(tzinfo=TZ))):
            if a["due"]:
                L.append("- **%s** · %s → due %s, %s" % (
                    a["name"], course_link(a), daylink(a["due"]),
                    a["due"].strftime("%a %-I:%M %p")))
            else:
                L.append("- **%s** · %s → *no due date yet*" % (a["name"], course_link(a)))
        L.append("")

    L.append(TOP_END)
    return "\n".join(L)


def render_week(day: dt.date, assigns: list[dict]) -> str:
    L = [WEEK_START,
         "<!-- Generated by daily_note.py. Edits inside this block are overwritten. -->",
         "",
         "---",
         "## Due Over the Next %d Days" % WEEK_AHEAD]
    end = day + dt.timedelta(days=WEEK_AHEAD)
    window = sorted([a for a in assigns
                     if a["due"] and day < a["due"].date() <= end],
                    key=lambda a: a["due"])
    if not window:
        L.append("*Nothing due in the next %d days.*" % WEEK_AHEAD)
    else:
        current = None
        for a in window:
            d = a["due"].date()
            if d != current:
                current = d
                n = (d - day).days
                when = "tomorrow" if n == 1 else "in %d days" % n
                L.append("")
                L.append("**%s** — %s · %s" % (d.strftime("%A, %b %-d"), when, daylink(d)))
            L.append(due_line(a))
    L.append("")
    L.append(WEEK_END)
    return "\n".join(L)


def render_runlog(day: dt.date) -> str:
    """What the automation actually did today, newest run last."""
    L = [RUN_START,
         "<!-- Generated by daily_note.py. Edits inside this block are overwritten. -->",
         "",
         "---"]
    L += fu.render(load_json(fu.STATE, {}), day)
    L += ["", "*Full list, with what cleared: [[%s]]*" % cs.CHECKLIST_NAME]
    L += ["", "## What the Sync Did"]
    activity = load_json(cs.ACTIVITY_FILE, {}).get(day.strftime("%Y-%m-%d"), [])
    if not activity:
        L.append("*No runs recorded today yet.*")
    else:
        for run in activity:
            L.append("")
            L.append("**%s**" % run.get("time", "?"))
            for line in run.get("lines", []):
                L.append("- %s" % line)
    L.append("")
    L.append(RUN_END)
    return "\n".join(L)


# ---------------------------------------------------------------- write

def splice(text: str, start: str, end: str, block: str, where: str) -> str:
    if start in text and end in text:
        pre, rest = text.split(start, 1)
        _, post = rest.split(end, 1)
        return pre + block + post
    if where == "top":
        return block + "\n\n" + text.lstrip("\n")
    return text.rstrip("\n") + "\n\n" + block + "\n"


SKELETON = "\n## Notes\n\n\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Write today's daily note.")
    ap.add_argument("--date", help="YYYY-MM-DD (default: today)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    now = dt.datetime.now(TZ)
    if args.date:
        try:
            day = dt.datetime.strptime(args.date, "%Y-%m-%d").date()
        except ValueError:
            print("--date must be YYYY-MM-DD", file=sys.stderr)
            return 1
    else:
        day = now.date()

    state = load_json(cs.STATE_FILE, {})
    cache = load_json(cs.CACHE_FILE, {})
    schedule = load_json(SCHEDULE_FILE, {"courses": {}})
    if not state:
        print("No sync state yet — run canvas_sync.py first.", file=sys.stderr)
        return 2

    assigns = ed.gather(collect(state, cache), schedule)["items"]
    bases = {c["slug"]: c.get("base") for c in cache.get("courses", [])}
    for a in assigns:
        a["base"] = a.get("base") or bases.get(a["slug"])
        a["baseline"] = a.get("baseline") or (state.get(a["slug"]) or {}).get("baseline")
    path = DAILY_DIR / ("%s.md" % day.strftime("%Y-%m-%d"))
    existed = path.exists()
    text = path.read_text(encoding="utf-8") if existed else SKELETON

    text = splice(text, TOP_START, TOP_END,
                  render_top(day, assigns, schedule, now,
                             collect_announcements(state, cache)), "top")
    text = splice(text, WEEK_START, WEEK_END, render_week(day, assigns), "bottom")
    text = splice(text, RUN_START, RUN_END, render_runlog(day), "bottom")

    changed = (not existed) or text != path.read_text(encoding="utf-8")
    if changed and not args.dry_run:
        DAILY_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    if not args.quiet:
        verb = "created" if not existed else ("updated" if changed else "unchanged")
        print("%s %s%s" % (verb, path.name, "  (dry run)" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
