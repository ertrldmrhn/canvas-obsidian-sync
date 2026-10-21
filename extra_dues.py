#!/usr/bin/env python3
"""
Due items that Canvas does not know about.

Some professors never create Canvas assignments: homework is a PDF in a module
and gets handed in on Gradescope, exams live only in the syllabus. Canvas then
reports nothing due, and the daily note used to believe it — which is exactly
how a real homework deadline gets missed. This gathers those items from four
places and merges them with the Canvas list:

  1. class-schedule.json "events"      exams and the like, set by hand
  2. class-schedule.json "recurring"   rules such as "weekly quiz, due Fri"
  3. homework files posted as course material, via the "Due ..." line inside
  4. the hand-written Schedule table in each course base ("HW2 due", "EXAM 1")

When two sources describe the same item (HW1, EXAM 1) the most specific wins:

    Canvas  >  the homework PDF  >  class-schedule.json  >  course-base table

and the disagreement is kept so followups.py can surface it.

    ./extra_dues.py           print what was found, with sources and conflicts
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import canvas_sync as cs   # noqa: E402
import schedule_lib as sl  # noqa: E402

TZ = cs.TZ
PDF_CACHE = HERE / ".extra-dues-cache.json"
MATERIALS_STATE = HERE / ".materials-state.json"

# lower number wins when two sources describe the same item
PRIORITY = {"canvas": 0, "pdf": 1, "schedule": 2, "recurring": 3, "table": 4}
SOURCE_NOTE = {
    "pdf": "date from the PDF",
    "table": "from the course-base schedule, confirm",
    "recurring": "syllabus rule, confirm",
}

EXAM_RE = re.compile(r"\b(exam|midterm|final)\b(?:\s*#?\s*(\d+))?", re.I)
QUIZ_RE = re.compile(r"\bquiz(?:zes)?\b(?:\s*#?\s*(\d+(?:\.\d+)?))?", re.I)
HW_RE = re.compile(r"\b(?:hw|homework|assignment|problem\s*set|pset|project)\s*#?\s*(\d+)", re.I)
# a posted file that is homework, not its solutions
HW_FILE_RE = re.compile(r"\b(hw\s*\d|homework|assignment\s*#?\s*\d|problem\s*set|pset)", re.I)
NOT_HW_RE = re.compile(r"\b(solution|solutions|key|rubric|grades?)\b", re.I)

MONTH_NAMES = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
WEEKDAY = r"(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[a-z]*\.?,?\s+"
# "Due Thu Oct 8, 11:59 pm" · "due: October 8 by 11:59pm" · "Due 10/15"
DUE_RE = re.compile(
    r"\bdue\b[:\s]+(?:on\s+)?(?:" + WEEKDAY + r")?"
    r"(?:(?P<mon>" + MONTH_NAMES + r")\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?"
    r"|(?P<m>\d{1,2})/(?P<d>\d{1,2}))"
    r"(?:,?\s*(?P<year>20\d\d))?"
    r"(?:[,\s]+(?:by|at|@)?\s*(?P<hh>\d{1,2})(?::(?P<mm>\d\d))?\s*(?P<ap>[ap]\.?m\.?)?)?",
    re.I)
# dates in free text: "Tuesday, October 13" · "Oct 13" · "10/13"
ANY_DATE_RE = re.compile(
    r"\b(?P<mon>" + MONTH_NAMES + r")\.?\s+(?P<day>\d{1,2})\b|\b(?P<m>\d{1,2})/(?P<d>\d{1,2})\b",
    re.I)

GEN_BLOCK_RE = re.compile(r"<!--\s*[\w:-]+:start\s*-->.*?<!--\s*[\w:-]+:end\s*-->", re.S)


# ---------------------------------------------------------------- helpers

def load(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError:
            pass
    return default


def item_key(name: str) -> tuple[str, str | None]:
    """('exam', '1'), ('homework', '2'), ('quiz', '4.1'), or ('other', name)."""
    m = EXAM_RE.search(name)
    if m:
        if m.group(1).lower() == "final":
            return ("exam", "final")
        return ("exam", m.group(2))
    m = QUIZ_RE.search(name)
    if m:
        return ("quiz", m.group(1))
    m = HW_RE.search(name)
    if m:
        return ("homework", m.group(1))
    return ("other", re.sub(r"\W+", " ", name.lower()).strip())


def _month(mon: str) -> int | None:
    m = mon[:3].lower()
    return sl.MONTHS.index(m) + 1 if m in sl.MONTHS else None


def _year_for(month: int, day: int, schedule: dict, near: dt.date | None = None) -> dt.date | None:
    """Attach a year: the term's, or the one closest to `near`."""
    term_start = (schedule.get("term") or {}).get("start")
    base = near or (dt.date.fromisoformat(term_start) if term_start else dt.date.today())
    best = None
    for y in (base.year - 1, base.year, base.year + 1):
        try:
            d = dt.date(y, month, day)
        except ValueError:
            continue
        if best is None or abs((d - base).days) < abs((best - base).days):
            best = d
    return best


def _clock(hh: str | None, mm: str | None, ap: str | None) -> tuple[int, int] | None:
    """Turn '11', '59', None into (23, 59). Bare times guess the usual deadline."""
    if not hh:
        return None
    h, m = int(hh), int(mm or 0)
    if h > 23 or m > 59:
        return None
    if ap:
        pm = ap.lower().startswith("p")
        if pm and h < 12:
            h += 12
        if not pm and h == 12:
            h = 0
    elif h == 11 and m == 59:
        h = 23                       # "11:59" with the am/pm on another line
    elif 1 <= h <= 7:
        h += 12                      # nothing is due at 3 am
    return h, m


def meeting_start(schedule: dict, slug: str, day: dt.date) -> str | None:
    course = (schedule.get("courses") or {}).get(slug) or {}
    for m in course.get("meetings") or []:
        if sl.wants_note(m) and sl.meets_on(schedule, slug, m, day) and m.get("start"):
            return m["start"]
    return None


def make(slug: str, name: str, day: dt.date, hhmm: str | None, source: str,
         **extra) -> dict:
    h, m = (int(x) for x in (hhmm or "23:59").split(":"))
    kind, num = item_key(name)
    item = {
        "id": "%s:%s:%s" % (source, slug, extra.pop("uid", "%s|%s" % (name, day))),
        "slug": slug, "name": name, "url": "", "points": None,
        "due": dt.datetime(day.year, day.month, day.day, h, m, tzinfo=TZ),
        "time_known": hhmm is not None,
        "first_seen": None, "baseline": None, "base": None,
        "kind": kind, "num": num, "source": source,
    }
    item.update(extra)
    return item


# ---------------------------------------------------------------- sources

def from_events(schedule: dict) -> list[dict]:
    out = []
    for slug, c in (schedule.get("courses") or {}).items():
        for e in c.get("events") or []:
            try:
                day = dt.date.fromisoformat(e["date"])
            except (KeyError, ValueError):
                continue
            label = e.get("label", "event")
            start = e.get("start")
            if not start and "take-home" not in label.lower():
                start = meeting_start(schedule, slug, day)
            out.append(make(slug, label, day, start, "schedule"))
    return out


def from_recurring(schedule: dict, exam_days: dict[str, set]) -> list[dict]:
    """Expand rules like {"label": "Weekly quiz", "weekday": "Fri", ...}."""
    out = []
    closed = set(schedule.get("no_class") or [])
    for slug, c in (schedule.get("courses") or {}).items():
        for r in c.get("recurring") or []:
            try:
                start = dt.date.fromisoformat(r["start"])
                end = dt.date.fromisoformat(r["end"])
            except (KeyError, ValueError):
                continue
            want = r.get("weekday", "Fri")[:3].title()
            day = start
            while day <= end:
                iso = day.isoformat()
                if day.strftime("%a") == want and iso not in closed and \
                        (day - dt.timedelta(days=1)).isoformat() not in closed:
                    week = day.isocalendar()[:2]
                    exam_week = any(d.isocalendar()[:2] == week
                                    for d in exam_days.get(slug, ()))
                    if not (r.get("skip_exam_weeks") and exam_week):
                        out.append(make(slug, r.get("label", "Quiz"), day,
                                        r.get("time", "23:59"), "recurring",
                                        uid="%s|%s" % (r.get("label"), iso)))
                day += dt.timedelta(days=1)
    return out


def _pdftotext() -> str | None:
    # launchd runs with a bare PATH, so look in the Homebrew prefixes too
    for p in (shutil.which("pdftotext"), "/opt/homebrew/bin/pdftotext",
              "/usr/local/bin/pdftotext"):
        if p and Path(p).exists():
            return p
    return None


def pdf_first_pages(path: Path) -> str:
    tool = _pdftotext()
    if tool:
        r = subprocess.run([tool, "-l", "2", str(path), "-"],
                           capture_output=True, text=True, timeout=60)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout
    try:                                    # same fallback chain as the notes
        import summarize_lectures as smz
        return smz.extract(path, 4000)
    except Exception:                       # noqa: BLE001
        return ""


def find_due(text: str, schedule: dict) -> tuple[dt.date, str | None] | None:
    for m in DUE_RE.finditer(text):
        g = m.groupdict()
        if g["mon"]:
            month, day = _month(g["mon"]), int(g["day"])
        else:
            month, day = int(g["m"]), int(g["d"])
        if not month:
            continue
        if g["year"]:
            try:
                date = dt.date(int(g["year"]), month, day)
            except ValueError:
                continue
        else:
            date = _year_for(month, day, schedule)
        if not date:
            continue
        clock = _clock(g["hh"], g["mm"], g["ap"])
        return date, ("%02d:%02d" % clock if clock else None)
    return None


def from_homework_files(schedule: dict, write_cache: bool = True) -> tuple[list[dict], list[dict]]:
    """Homework posted as a file: read its due date. Returns (items, undated)."""
    materials = load(MATERIALS_STATE, {})
    cache = load(PDF_CACHE, {})
    items, undated = [], []
    dirty = False
    for slug, recs in materials.items():
        if not isinstance(recs, dict):
            continue
        for fid, rec in recs.items():
            title = rec.get("title") or ""
            rel = rec.get("path") or ""
            label = "%s %s" % (title, Path(rel).name)
            if not rel.lower().endswith(".pdf") or not HW_FILE_RE.search(label) \
                    or NOT_HW_RE.search(label):
                continue
            path = cs.ROOT / rel
            if not path.exists():
                continue
            st = path.stat()
            stamp = "%d|%d" % (st.st_size, int(st.st_mtime))
            hit = cache.get(rel)
            if not hit or hit.get("stamp") != stamp:
                found = find_due(pdf_first_pages(path), schedule)
                hit = {"stamp": stamp,
                       "date": found[0].isoformat() if found else None,
                       "time": found[1] if found else None}
                cache[rel] = hit
                dirty = True
            name = re.sub(r"\.pdf$", "", title, flags=re.I) or path.stem
            seen = (cs.local(rec.get("updated_at")) or dt.datetime.now(TZ)).strftime("%Y-%m-%d")
            if hit["date"]:
                items.append(make(slug, name, dt.date.fromisoformat(hit["date"]),
                                  hit["time"], "pdf", uid=fid,
                                  url=path.as_uri(), first_seen=seen))
            else:
                undated.append({"slug": slug, "name": name, "path": rel})
    if dirty and write_cache:
        PDF_CACHE.write_text(json.dumps(cache, indent=1, sort_keys=True))
    return items, undated


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _table_date(cell: str, schedule: dict) -> dt.date | None:
    cell = re.sub(r"[*_~]", "", cell)
    m = re.search(r"\b(\d{1,2})/(\d{1,2})\b", cell)
    if m:
        return _year_for(int(m.group(1)), int(m.group(2)), schedule)
    m = re.search(r"\b" + MONTH_NAMES + r"\.?\s+(\d{1,2})\b", cell, re.I)
    if m:
        mon = _month(m.group(1))
        return _year_for(mon, int(m.group(2)), schedule) if mon else None
    return None


ROW_ITEM_RE = re.compile(
    r"(?P<hw>\b(?:hw|homework|assignment|project|problem\s*set|pset)\s*#?\s*\d+\s+(?P<hwverb>due|out|released|assigned)\b)"
    r"|(?P<exam>\b(?:final\s+exam|exam|midterm|final)\b(?:\s*#?\s*\d+)?(?:\s*\([^)]*\))?)"
    r"|(?P<quiz>\bquiz\b(?:\s*#?\s*\d+(?:\.\d+)?)?)",
    re.I)


def from_course_base_tables(schedule: dict) -> tuple[list[dict], list[dict]]:
    """Rows of hand-written schedule tables. Returns (due items, 'out' rows).

    Generated blocks are skipped, and so is any row linking to a Canvas
    assignment: those already come from Canvas.
    """
    items, released = [], []
    for slug in (schedule.get("courses") or {}):
        folder, _ = cs.find_folder([slug])
        if not folder:
            continue
        bases = sorted(folder.glob("*COURSE BASE*.md"))
        if not bases:
            continue
        text = GEN_BLOCK_RE.sub("", bases[0].read_text(encoding="utf-8"))
        lines = text.splitlines()
        i = 0
        while i < len(lines):
            if not lines[i].lstrip().startswith("|"):
                i += 1
                continue
            header = [h.lower() for h in _cells(lines[i])]
            date_col = next((k for k, h in enumerate(header)
                             if h in ("date", "day", "when", "due", "due date")), None)
            i += 1
            if i < len(lines) and re.match(r"^\s*\|?[\s:|-]+\|?\s*$", lines[i]):
                i += 1                                   # the |---| separator
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                row = lines[i]
                i += 1
                if date_col is None or "instructure.com" in row:
                    continue
                cells = _cells(row)
                if date_col >= len(cells):
                    continue
                day = _table_date(cells[date_col], schedule)
                if not day:
                    continue
                rest = re.sub(r"[*_]", "", " ".join(c for k, c in enumerate(cells) if k != date_col))
                if re.search(r"\bno class\b", rest, re.I):
                    continue
                for m in ROW_ITEM_RE.finditer(rest):
                    if m.group("hw"):
                        num = HW_RE.search(m.group("hw")).group(1)
                        if m.group("hwverb").lower() == "due":
                            items.append(make(slug, "Homework %s" % num, day, None, "table"))
                        else:
                            released.append({"slug": slug, "num": num, "date": day})
                    else:
                        name = (m.group("exam") or m.group("quiz")).strip()
                        start = None
                        if m.group("exam") and "take-home" not in name.lower():
                            start = meeting_start(schedule, slug, day)
                        items.append(make(slug, name, day, start, "table"))
    return items, released


# ---------------------------------------------------------------- merge

def same_item(a: dict, b: dict) -> bool:
    if a["slug"] != b["slug"] or a["kind"] != b["kind"]:
        return False
    if a["kind"] == "other":
        return a["num"] == b["num"]
    if a["num"] and b["num"]:
        return a["num"] == b["num"]
    # "MIDTERM (in class)" vs "In-Class Midterm": unnumbered, same day
    return a["due"].date() == b["due"].date()


def gather(canvas_items: list[dict], schedule: dict | None = None,
           write_cache: bool = True) -> dict:
    """Merge Canvas with everything else.

    Returns {"items", "conflicts", "undated", "released", "all"} where `all`
    keeps every source's version (used to tell a known date from a new one).
    """
    schedule = schedule if schedule is not None else sl.load_schedule()
    for a in canvas_items:
        a.setdefault("source", "canvas")
        a.setdefault("time_known", True)
        k, n = item_key(a.get("name", ""))
        a.setdefault("kind", k)
        a.setdefault("num", n)

    events = from_events(schedule)
    pdfs, undated = from_homework_files(schedule, write_cache)
    table, released = from_course_base_tables(schedule)

    exam_days: dict[str, set] = {}
    for it in events + table + [a for a in canvas_items if a.get("due")]:
        if it["kind"] == "exam":
            exam_days.setdefault(it["slug"], set()).add(it["due"].date())
    recurring = from_recurring(schedule, exam_days)

    candidates = [a for a in canvas_items if a.get("due")] + pdfs + events + recurring + table
    candidates.sort(key=lambda a: PRIORITY.get(a["source"], 9))
    kept, conflicts = [], []
    for it in candidates:
        twin = next((k for k in kept if k["source"] != it["source"] and same_item(k, it)), None)
        if twin is None:
            kept.append(it)
        elif twin["due"].date() != it["due"].date():
            conflicts.append({"slug": it["slug"], "name": twin["name"],
                              "kept": twin["source"], "kept_due": twin["due"],
                              "other": it["source"], "other_due": it["due"]})
    # undated Canvas items still belong in the list (Newly Posted shows them)
    kept += [a for a in canvas_items if not a.get("due")]
    return {"items": kept, "conflicts": conflicts, "undated": undated,
            "released": released, "all": candidates}


SOURCE_NAME = {"canvas": "Canvas", "pdf": "the PDF", "schedule": "class-schedule.json",
               "recurring": "the recurring rule", "table": "the course-base table"}


def main() -> int:
    import daily_note as dn
    state = load(cs.STATE_FILE, {})
    cache = load(cs.CACHE_FILE, {})
    res = gather(dn.collect(state, cache))
    today = dt.date.today()
    print("Non-Canvas items from today on:")
    for it in sorted(res["items"], key=lambda a: a["due"] or dt.datetime.max.replace(tzinfo=TZ)):
        if it["source"] == "canvas" or not it["due"] or it["due"].date() < today:
            continue
        when = it["due"].strftime("%a %b %-d %-I:%M %p") if it["time_known"] \
            else it["due"].strftime("%a %b %-d") + " (time TBD)"
        print("  %-12s %-34s %-24s %s" % (it["slug"], it["name"][:34], when, it["source"]))
    if res["conflicts"]:
        print("\nSources that disagree:")
        for c in res["conflicts"]:
            print("  %s %s: %s says %s, %s says %s" % (
                c["slug"], c["name"], SOURCE_NAME[c["kept"]], c["kept_due"].strftime("%b %-d"),
                SOURCE_NAME[c["other"]], c["other_due"].strftime("%b %-d")))
    if res["undated"]:
        print("\nHomework files with no due date found:")
        for u in res["undated"]:
            print("  %s %s" % (u["slug"], u["name"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
