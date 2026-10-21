"""
Shared class-schedule logic: which classes meet on a day, what number each
lecture is, and what its note is called.

Kept separate so canvas_sync, lecture_notes and daily_note all derive the
same lecture numbering without importing each other.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

SCHEDULE_FILE = Path(__file__).resolve().parent / "class-schedule.json"

MONTHS = ("jan feb mar apr may jun jul aug sep oct nov dec".split())


def load_schedule() -> dict:
    if SCHEDULE_FILE.exists():
        try:
            return json.loads(SCHEDULE_FILE.read_text())
        except json.JSONDecodeError:
            pass
    return {"courses": {}}


def weekday_for(schedule: dict, day: dt.date) -> str | None:
    """The weekday whose schedule campus runs, or None if closed / out of term."""
    iso = day.strftime("%Y-%m-%d")
    if iso in (schedule.get("no_class") or []):
        return None
    term = schedule.get("term") or {}
    if term.get("start") and iso < term["start"]:
        return None
    if term.get("end") and iso > term["end"]:
        return None
    return (schedule.get("day_override") or {}).get(iso) or day.strftime("%a")


def meets_on(schedule: dict, slug: str, meeting: dict, day: dt.date) -> bool:
    wd = weekday_for(schedule, day)
    if wd is None or wd not in (meeting.get("days") or []):
        return False
    iso = day.strftime("%Y-%m-%d")
    course = (schedule.get("courses") or {}).get(slug, {})
    if iso in (course.get("no_class") or []):
        return False
    if iso in (meeting.get("no_class") or []):
        return False
    return True


def meetings_on(schedule: dict, day: dt.date) -> list[tuple[str, dict]]:
    out = []
    for slug, course in (schedule.get("courses") or {}).items():
        for m in course.get("meetings") or []:
            if meets_on(schedule, slug, m, day):
                out.append((slug, m))
    out.sort(key=lambda p: p[1].get("start") or "99:99")
    return out


def occurrence_number(schedule: dict, slug: str, meeting: dict, day: dt.date) -> int:
    """1-based count of this meeting from the start of term through `day`."""
    term = schedule.get("term") or {}
    try:
        start = dt.datetime.strptime(term["start"], "%Y-%m-%d").date()
    except (KeyError, ValueError):
        start = day
    n, cur = 0, start
    while cur <= day:
        if meets_on(schedule, slug, meeting, cur):
            n += 1
        cur += dt.timedelta(days=1)
    return n


def wants_note(meeting: dict) -> bool:
    """Lectures get notes. Anything else opts in with make_note: true."""
    if "make_note" in meeting:
        return bool(meeting["make_note"])
    return str(meeting.get("kind", "")).lower().startswith("lecture")


def note_name(slug: str, meeting: dict, n: int) -> str:
    kind = str(meeting.get("kind", "Lecture")).strip()
    label = "Lecture" if kind.lower().startswith("lecture") else kind
    return "%s %s %d" % (slug, label, n)


# ------------------------------------------------------------------ material

_DATE_PATTERNS = [
    re.compile(r"\((?P<mon>[A-Za-z]{3,9})\.?\s+(?P<day>\d{1,2}),?\s*(?P<year>\d{4})\)"),
    re.compile(r"\b(?P<mon>[A-Za-z]{3,9})\.?\s+(?P<day>\d{1,2})\b"),
    re.compile(r"\b(?P<m>\d{1,2})/(?P<d>\d{1,2})\b"),
]
_NUM_PATTERN = re.compile(r"\blect(?:ure)?\s*#?\s*(\d{1,2})\b", re.I)


def material_date(title: str, year: int) -> dt.date | None:
    """Pull a date out of a Canvas item title, e.g. '(Sept 8, 2026) Lecture #1'."""
    for pat in _DATE_PATTERNS:
        m = pat.search(title)
        if not m:
            continue
        g = m.groupdict()
        try:
            if "mon" in g and g.get("mon"):
                mon = g["mon"][:3].lower()
                if mon not in MONTHS:
                    continue
                return dt.date(int(g.get("year") or year), MONTHS.index(mon) + 1,
                               int(g["day"]))
            return dt.date(year, int(g["m"]), int(g["d"]))
        except (ValueError, TypeError):
            continue
    return None


def material_number(title: str) -> int | None:
    m = _NUM_PATTERN.search(title)
    return int(m.group(1)) if m else None
