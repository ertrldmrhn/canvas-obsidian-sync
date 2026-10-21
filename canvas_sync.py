#!/usr/bin/env python3
"""
Sync Canvas -> Obsidian COURSE BASE files.

Writes only inside a managed block:
    <!-- canvas-sync:start -->  ...  <!-- canvas-sync:end -->
Everything you write by hand outside that block is never touched.

Pulls: assignments + due dates, quizzes, exams, module contents (lecture
slides/handouts/readings), and announcements. Also writes a semester
dashboard and reports what is new since the last run.

Usage:
    ./canvas_sync.py                 # sync everything
    ./canvas_sync.py --dry-run       # show what would change
    ./canvas_sync.py --course ML380  # one course
    ./canvas_sync.py --quiet         # only print if something is new
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------- config

_HERE = Path(__file__).resolve().parent
SETTINGS_FILE = _HERE / "settings.json"


def _settings() -> dict:
    if SETTINGS_FILE.exists():
        try:
            return json.loads(SETTINGS_FILE.read_text())
        except json.JSONDecodeError:
            pass
    return {}


_S = _settings()

HOST = _S.get("canvas_host", "https://canvas.instructure.com").rstrip("/")
API = HOST + "/api/v1"
TZ = ZoneInfo(_S.get("timezone", "America/New_York"))

# `root` holds the downloaded course files; `vault` is the Obsidian vault.
ROOT = Path(_S["root"]).expanduser() if _S.get("root") \
    else Path(__file__).resolve().parent.parent
VAULT = Path(_S["vault"]).expanduser() if _S.get("vault") else ROOT / "Notes Vault"
DAILY_DIRNAME = _S.get("daily_notes_folder", "Daily Notes")
TERM_DEFAULT = _S.get("term", "")
DASHBOARD_NAME = _S.get("dashboard_name", "Course Dashboard")
CHECKLIST_NAME = _S.get("checklist_name", "Sync Checklist")
# Heading shown on the dashboard and the checklist, e.g. "Fall 2026".
TERM_LABEL = _S.get("term_label", "")
STATE_FILE = Path(__file__).resolve().parent / ".canvas-sync-state.json"
LOG_FILE = Path(__file__).resolve().parent / "canvas-sync.log"
CACHE_FILE = Path(__file__).resolve().parent / ".canvas-cache.json"
ACTIVITY_FILE = Path(__file__).resolve().parent / ".activity.json"
CONFIG_FILE = Path(__file__).resolve().parent / "canvas-sync-config.json"

TOKEN_PATHS = [Path(p).expanduser() for p in _S.get("token_files", [])] + [
    Path.home() / ".canvas-token",
]

START = "<!-- canvas-sync:start -->"
END = "<!-- canvas-sync:end -->"

# How far ahead "Upcoming" looks.
UPCOMING_DAYS = 21

# Canvas subject codes -> the short form used in folder names.
ALIASES = {
    "COMPSCI": "CS", "STATISTC": "STAT", "MATH": "MATH",
    "INFO": "INFO", "CICS": "CICS", "ENGLWRIT": "ENGL",
}

EXAM_RE = re.compile(r"\b(exam|midterm|final|test)\b", re.I)
QUIZ_RE = re.compile(r"\b(quiz|quizzes)\b", re.I)
SLIDE_RE = re.compile(r"\b(lecture|slide|handout|chapter|week|notes?|powerpoint)\b", re.I)


# ---------------------------------------------------------------- token

def load_token() -> str:
    tok = os.environ.get("CANVAS_TOKEN", "").strip()
    if tok:
        return tok
    for p in TOKEN_PATHS:
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"API Token:\s*(\S+)", text)
        if m:
            return m.group(1).strip()
        first = text.strip().splitlines()[0].strip() if text.strip() else ""
        if first and " " not in first:
            return first
    sys.exit(
        "No Canvas token found.\n"
        "Put it in ~/.canvas-token, set the CANVAS_TOKEN environment variable,\n"
        "or add a path to \"token_files\" in settings.json.\n"
        "Run ./setup.py to do this interactively."
    )


TOKEN = ""  # filled in main()


# ---------------------------------------------------------------- http
# curl is used instead of urllib so the script has zero pip dependencies
# and uses the system trust store. The token goes through a curl config on
# stdin so it never appears in the process list.

class ApiError(Exception):
    pass


def _curl(url: str) -> tuple[int, str, str]:
    cfg = 'header = "Authorization: Bearer %s"\n' % TOKEN
    with tempfile.TemporaryDirectory() as td:
        hdr, body = Path(td) / "h", Path(td) / "b"
        proc = subprocess.run(
            ["curl", "-sS", "--max-time", "45", "--retry", "2", "--retry-delay", "2",
             "-D", str(hdr), "-o", str(body), "-K", "-", url],
            input=cfg, text=True, capture_output=True,
        )
        if proc.returncode != 0:
            raise ApiError("curl failed: %s" % proc.stderr.strip())
        head = hdr.read_text(errors="replace")
        status = 0
        for line in head.splitlines():
            if line.startswith("HTTP/"):
                parts = line.split()
                if len(parts) > 1 and parts[1].isdigit():
                    status = int(parts[1])
        link = ""
        for line in head.splitlines():
            if line.lower().startswith("link:"):
                link = line.split(":", 1)[1].strip()
        return status, body.read_text(errors="replace"), link


def api(path: str, **params) -> list:
    """GET a Canvas endpoint, following pagination. Returns a list."""
    params.setdefault("per_page", 100)
    pairs = []
    for k, v in params.items():
        if isinstance(v, (list, tuple)):
            for item in v:
                pairs.append("%s=%s" % (k, item))
        else:
            pairs.append("%s=%s" % (k, v))
    url = API + path + "?" + "&".join(pairs)
    out: list = []
    while url:
        status, body, link = _curl(url)
        if status == 403:
            raise ApiError("403 Forbidden (tab disabled by instructor)")
        if status == 404:
            raise ApiError("404 Not Found")
        if status >= 400:
            raise ApiError("HTTP %d" % status)
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            raise ApiError("bad JSON from %s" % url)
        if isinstance(data, list):
            out.extend(data)
        else:
            out.append(data)
        url = None
        for part in link.split(","):
            if 'rel="next"' in part:
                url = part.split(";")[0].strip().strip("<>")
    return out


def try_api(path: str, **params) -> list:
    try:
        return api(path, **params)
    except ApiError:
        return []


# ---------------------------------------------------------------- helpers

def parse_utc(z: str | None) -> dt.datetime | None:
    if not z:
        return None
    try:
        return dt.datetime.strptime(z, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def local(z: str | None) -> dt.datetime | None:
    d = parse_utc(z)
    return d.astimezone(TZ) if d else None


def _year_suffix(d: dt.datetime) -> str:
    """Show the year only when it is not the current one, so a stale date
    copied from a previous semester cannot read as an upcoming one."""
    return "" if d.year == dt.datetime.now(TZ).year else " %d" % d.year


def fmt(d: dt.datetime | None) -> str:
    if not d:
        return "—"
    return d.strftime("%a %b %-d") + _year_suffix(d) + d.strftime(", %-I:%M %p")


def fmt_short(d: dt.datetime | None) -> str:
    return (d.strftime("%a %b %-d") + _year_suffix(d)) if d else "—"


def days_out(d: dt.datetime | None, now: dt.datetime) -> str:
    if not d:
        return ""
    n = (d.date() - now.date()).days
    if n < 0:
        return "overdue"
    if n == 0:
        return "**TODAY**"
    if n == 1:
        return "**tomorrow**"
    return "in %d days" % n


def points(x) -> str:
    p = x.get("points_possible")
    return "%g pts" % p if isinstance(p, (int, float)) else "—"


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def strip_html(h: str | None) -> str:
    t = re.sub(r"<[^>]+>", " ", h or "")
    return clean(t.replace("&nbsp;", " ").replace("&amp;", "&")
                  .replace("&lt;", "<").replace("&gt;", ">").replace("&#39;", "'"))


# ---------------------------------------------------------------- courses

def slugs_for(course: dict) -> list[str]:
    """'COMPSCI 380 (112233) FA26' -> ['CS380', 'COMPSCI380'] (preferred first)."""
    code = course.get("course_code") or ""
    m = re.match(r"\s*([A-Za-z]+)\s*(\d+[A-Za-z]*)", code)
    if not m:
        return [re.sub(r"[^A-Za-z0-9]", "", code)[:12].upper()]
    subject, number = m.group(1).upper(), m.group(2).upper()
    out = []
    if subject in ALIASES:
        out.append(ALIASES[subject] + number)
    out.append(subject + number)
    return list(dict.fromkeys(out))


def find_folder(slugs: list[str]) -> tuple[Path | None, str | None]:
    if not VAULT.is_dir():
        return None, None
    dirs = sorted(d for d in VAULT.iterdir() if d.is_dir())
    for slug in slugs:
        for d in dirs:
            if d.name.upper().replace(" ", "").startswith(slug):
                return d, slug
    return None, None


def discover(term_filter: str) -> list[dict]:
    courses = api("/courses", enrollment_state="active", include=["term"])
    overrides, ignore = {}, []
    if CONFIG_FILE.exists():
        try:
            cfg = json.loads(CONFIG_FILE.read_text())
            overrides = cfg.get("folders", {})
            ignore = [str(x).upper() for x in cfg.get("ignore", [])]
        except json.JSONDecodeError:
            pass

    out = []
    for c in courses:
        code = c.get("course_code") or ""
        name = clean(c.get("name"))
        if term_filter and term_filter.upper() not in code.upper():
            continue
        if any(pat in code.upper() or pat in name.upper() for pat in ignore):
            continue
        cands = slugs_for(c)
        slug, folder = cands[0], None
        for key in cands:
            if key in overrides:
                cand = VAULT / overrides[key]
                if cand.is_dir():
                    slug, folder = key, cand
                break
        if folder is None:
            folder, hit = find_folder(cands)
            if hit:
                slug = hit
        out.append({
            "id": c["id"],
            "name": name,
            "code": code,
            "slug": slug,
            "folder": folder,
        })
    return sorted(out, key=lambda c: c["slug"])


# ---------------------------------------------------------------- fetch

def fetch(cid: int) -> dict:
    """Pull one course. `errors` names what failed to load this time.

    A failed call used to come back as an empty list and overwrite the last
    good one, which silently wiped a course's assignments for a run. Callers
    now carry the previous list forward for anything in `errors`.
    """
    data: dict = {"errors": {}}

    try:
        data["assignments"] = api("/courses/%d/assignments" % cid)
    except ApiError as e:
        data["assignments"] = []
        if "403" not in str(e) and "404" not in str(e):   # tab off ≠ outage
            data["errors"]["assignments"] = str(e)

    quizzes = try_api("/courses/%d/quizzes" % cid)
    data["quizzes"] = quizzes

    mods = []
    try:
        module_list = api("/courses/%d/modules" % cid)
    except ApiError as e:
        module_list = []
        if "403" not in str(e) and "404" not in str(e):
            data["errors"]["modules"] = str(e)
    for m in module_list:
        try:
            items = api("/courses/%d/modules/%d/items" % (cid, m["id"]))
        except ApiError as e:
            items = []
            data["errors"]["modules"] = str(e)
        mods.append({"name": clean(m.get("name")), "items": items})
    data["modules"] = mods

    data["announcements"] = try_api(
        "/announcements", **{"context_codes[]": "course_%d" % cid}
    )
    return data


# ---------------------------------------------------------------- render

def is_exam(a: dict) -> bool:
    return bool(EXAM_RE.search(a.get("name") or a.get("title") or ""))


def is_quiz(a: dict) -> bool:
    return bool(QUIZ_RE.search(a.get("name") or a.get("title") or ""))


def _link_text(title: str) -> str:
    """Escape brackets so a title can sit inside [ ... ](url).

    Canvas titles like "[07] One Minute Paper" otherwise render as
    "[[07] One Minute Paper](url)", and Obsidian reads the leading "[[" as a
    wikilink to a note called "07".
    """
    return title.replace("[", "\\[").replace("]", "\\]")


def item_link(it: dict) -> str:
    title = clean(it.get("title"))
    url = it.get("external_url") or it.get("html_url") or ""
    return "[%s](%s)" % (_link_text(title), url) if url else title


def render_course(course: dict, data: dict, now: dt.datetime) -> str:
    L: list[str] = []
    add = L.append

    add(START)
    add("<!-- Generated by canvas_sync.py. Edits inside this block are overwritten. -->")
    add("## Canvas Sync")
    add("*Last synced: %s*" % now.strftime("%a %b %-d, %Y at %-I:%M %p"))
    add("")

    assigns = data["assignments"]
    dated = [a for a in assigns if a.get("due_at")]
    undated = [a for a in assigns if not a.get("due_at")]
    dated.sort(key=lambda a: a["due_at"])

    # --- Upcoming -------------------------------------------------
    horizon = now + dt.timedelta(days=UPCOMING_DAYS)
    upcoming = [a for a in dated if now <= local(a["due_at"]) <= horizon]
    add("### Upcoming (next %d days)" % UPCOMING_DAYS)
    if upcoming:
        for a in upcoming:
            d = local(a["due_at"])
            add("- [ ] **%s** — %s · %s · %s" % (
                clean(a["name"]), fmt(d), days_out(d, now), points(a)))
    else:
        add("*Nothing due in the next %d days.*" % UPCOMING_DAYS)
    add("")

    # --- Exams & quizzes ------------------------------------------
    exams = [a for a in assigns if is_exam(a)]
    quizzish = [a for a in assigns if is_quiz(a) and not is_exam(a)]
    for q in data["quizzes"]:
        name = clean(q.get("title"))
        if any(clean(a.get("name")) == name for a in assigns):
            continue
        entry = {"name": name, "due_at": q.get("due_at"),
                 "points_possible": q.get("points_possible")}
        (exams if is_exam(q) else quizzish).append(entry)

    if exams or quizzish:
        add("### Exams & Quizzes")
        for a in sorted(exams, key=lambda x: x.get("due_at") or "zzz"):
            add("- **%s** — %s · %s" % (clean(a["name"]), fmt(local(a.get("due_at"))), points(a)))
        for a in sorted(quizzish, key=lambda x: x.get("due_at") or "zzz"):
            add("- %s — %s · %s" % (clean(a["name"]), fmt(local(a.get("due_at"))), points(a)))
        add("")

    # --- All dated assignments ------------------------------------
    if dated:
        add("### All Scheduled Work")
        add("| Due | Assignment | Points | Submit via |")
        add("|---|---|---|---|")
        for a in dated:
            types = ", ".join(a.get("submission_types") or []) or "—"
            add("| %s | [%s](%s) | %s | %s |" % (
                fmt_short(local(a["due_at"])), clean(a["name"]),
                a.get("html_url", ""), points(a), types.replace("_", " ")))
        add("")

    # --- Undated --------------------------------------------------
    if undated:
        add("### Posted, No Due Date Yet (%d)" % len(undated))
        add("> Canvas has these built out but the professor hasn't set dates.")
        graded = [a for a in undated if (a.get("points_possible") or 0) > 0]
        for a in sorted(graded, key=lambda x: -(x.get("points_possible") or 0))[:40]:
            add("- %s — %s" % (clean(a["name"]), points(a)))
        add("")

    # --- Course material ------------------------------------------
    mods = [m for m in data["modules"] if m["items"]]
    if mods:
        add("### Course Material")
        for m in mods:
            add("**%s**" % m["name"])
            for it in m["items"]:
                t = it.get("type")
                title = clean(it.get("title"))
                marker = "📄" if t == "File" else ("🔗" if t == "ExternalUrl" else "•")
                if t in ("Assignment", "Discussion", "Quiz"):
                    marker = "✏️"
                flag = " ← *slides/notes*" if (t == "File" and SLIDE_RE.search(title)) else ""
                add("- %s %s%s" % (marker, item_link(it), flag))
            add("")

    # --- Announcements --------------------------------------------
    anns = sorted(data["announcements"],
                  key=lambda a: a.get("posted_at") or "", reverse=True)[:5]
    if anns:
        add("### Recent Announcements")
        for a in anns:
            body = re.sub(r"<[^>]+>", " ", a.get("message") or "")
            body = clean(body.replace("&nbsp;", " "))
            add("- **%s** (%s) — %s" % (
                clean(a.get("title")), fmt_short(local(a.get("posted_at"))), body[:220]))
        add("")

    add(END)
    return "\n".join(L)


# ---------------------------------------------------------------- write

def base_file(folder: Path, slug: str | None = None) -> Path:
    """The course's base note. Falls back to an existing '<X> BASE.md' before
    inventing a new name, so a hand-named base is adopted rather than doubled."""
    hits = sorted(folder.glob("*COURSE BASE*.md"))
    if hits:
        return hits[0]
    legacy = sorted(f for f in folder.glob("*BASE*.md") if "COURSE BASE" not in f.name)
    if legacy:
        return legacy[0]
    stem = slug or folder.name.replace(" ", "")
    return folder / ("%s COURSE BASE.md" % stem)


def _ignoring_timestamp(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not l.startswith("*Last synced:"))


def write_block(path: Path, block: str, dry: bool) -> bool:
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    if START in old and END in old:
        pre, rest = old.split(START, 1)
        _, post = rest.split(END, 1)
        new = pre + block + post
    else:
        new = (old.rstrip() + "\n\n" + block + "\n").lstrip("\n")
    if _ignoring_timestamp(new) == _ignoring_timestamp(old):
        return False   # only the clock moved; leave the file (and its mtime) alone
    if not dry:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new, encoding="utf-8")
    return True


def render_dashboard(rows: list[dict], courses: list[dict], now: dt.datetime) -> str:
    L = [
        START,
        "<!-- Generated by canvas_sync.py. Do not edit inside this block. -->",
        "#coursebase #dashboard",
        "# %sEverything Due" % (TERM_LABEL + " — " if TERM_LABEL else ""),
        "",
        "*Last synced: %s*" % now.strftime("%a %b %-d, %Y at %-I:%M %p"),
        "",
    ]
    rows = sorted(rows, key=lambda r: r["due"])
    soon = [r for r in rows if r["due"] <= now + dt.timedelta(days=UPCOMING_DAYS)]
    L.append("## Next %d Days" % UPCOMING_DAYS)
    if soon:
        L.append("| Due | | Course | Assignment |")
        L.append("|---|---|---|---|")
        for r in soon:
            L.append("| %s | %s | [[%s]] | [%s](%s) |" % (
                fmt(r["due"]), days_out(r["due"], now), r["base"], r["name"], r["url"]))
    else:
        L.append("*Nothing due in the next %d days.*" % UPCOMING_DAYS)
    L.append("")

    later = [r for r in rows if r["due"] > now + dt.timedelta(days=UPCOMING_DAYS)]
    if later:
        L.append("## Later This Semester")
        for r in later:
            L.append("- %s — **%s** · [[%s]]" % (fmt_short(r["due"]), r["name"], r["base"]))
        L.append("")

    L.append("## Courses")
    for c in courses:
        where = "[[%s]]" % base_file(c["folder"], c["slug"]).stem if c["folder"] else "*no vault folder*"
        L.append("- **%s** — %s · %s · [Canvas](%s/courses/%d)" % (
            c["slug"], c["name"], where, HOST, c["id"]))
    L.append("")
    L.append(END)
    return "\n".join(L)


# ---------------------------------------------------------------- state

ACTIVITY_KEEP_DAYS = 30


def log_activity(lines: list[str], now: dt.datetime) -> None:
    """Append what this run did, so the daily note can report it."""
    if not lines:
        return
    data = {}
    if ACTIVITY_FILE.exists():
        try:
            data = json.loads(ACTIVITY_FILE.read_text())
        except json.JSONDecodeError:
            data = {}
    day = data.setdefault(now.strftime("%Y-%m-%d"), [])
    slot = now.strftime("%-I:%M %p")
    for entry in day:
        if entry.get("time") == slot:      # same run, same minute
            existing = set(entry["lines"])
            entry["lines"].extend(l for l in lines if l not in existing)
            break
    else:
        day.append({"time": slot, "lines": lines})
    for old in sorted(data)[:-ACTIVITY_KEEP_DAYS]:
        del data[old]
    ACTIVITY_FILE.write_text(json.dumps(data, indent=1, sort_keys=True))


def prettify(msg: str) -> str:
    """'[ML380] NEW assignment: X' -> '**ML380** — new assignment: X'"""
    m = re.match(r"^\[([^\]]+)\]\s*(.*)$", msg)
    if not m:
        return msg
    slug, rest = m.group(1), m.group(2)
    rest = rest.replace("NEW assignment:", "new assignment:")
    rest = rest.replace("NEW material:", "new material posted:")
    rest = rest.replace("DUE DATE changed:", "**due date changed** —")
    rest = rest.replace("assignment REMOVED from Canvas:", "**assignment removed from Canvas** —")
    rest = re.sub(r"^couldn't fetch (\w+)", r"**couldn't fetch \1**", rest)
    return "**%s** — %s" % (slug, rest)


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except json.JSONDecodeError:
            pass
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=1, sort_keys=True))


def fingerprint(data: dict, prior: dict | None, today: str) -> dict:
    """What we compare run-to-run to spot new/changed things.

    Carries `first_seen` forward so the daily note can say what was posted
    recently rather than re-announcing the whole course every morning.
    """
    old_assigns = (prior or {}).get("assignments", {})
    fp = {"assignments": {}, "materials": {},
          "baseline": (prior or {}).get("baseline") or today}
    for a in data["assignments"]:
        key = str(a["id"])
        fp["assignments"][key] = {
            "name": clean(a.get("name")),
            "due": a.get("due_at"),
            "url": a.get("html_url", ""),
            "points": a.get("points_possible"),
            "first_seen": old_assigns.get(key, {}).get("first_seen", today),
        }
    for m in data["modules"]:
        for it in m["items"]:
            fp["materials"][str(it.get("id"))] = clean(it.get("title"))
    # a failed fetch keeps the last good list instead of reading as "all gone"
    errors = data.get("errors") or {}
    if "assignments" in errors:
        fp["assignments"] = dict(old_assigns)
    if "modules" in errors:
        fp["materials"] = dict((prior or {}).get("materials", {}))
    if errors:
        fp["fetch_errors"] = dict(errors)
    fp["announcements"] = {}
    for a in data.get("announcements") or []:
        fp["announcements"][str(a.get("id"))] = {
            "title": clean(a.get("title")),
            "posted_at": a.get("posted_at"),
            "url": a.get("html_url", ""),
            "excerpt": strip_html(a.get("message"))[:400],
        }
    return fp


def diff(old: dict, new: dict, slug: str) -> list[str]:
    msgs = []
    oa, na = old.get("assignments", {}), new["assignments"]
    for k, v in na.items():
        if k not in oa:
            when = fmt(local(v["due"])) if v["due"] else "no due date"
            msgs.append("[%s] NEW assignment: %s (%s)" % (slug, v["name"], when))
        elif oa[k].get("due") != v["due"]:
            msgs.append("[%s] DUE DATE changed: %s -> %s" % (
                slug, v["name"], fmt(local(v["due"])) if v["due"] else "cleared"))
    for k, v in oa.items():
        if k not in na:
            msgs.append("[%s] assignment REMOVED from Canvas: %s" % (slug, v.get("name", "?")))
    for what, err in (new.get("fetch_errors") or {}).items():
        msgs.append("[%s] couldn't fetch %s (%s) — kept the last list" % (slug, what, err))
    om, nm = old.get("materials", {}), new["materials"]
    for k, v in nm.items():
        if k not in om:
            msgs.append("[%s] NEW material: %s" % (slug, v))
    oan, nan = old.get("announcements", {}), new.get("announcements", {})
    for k, v in nan.items():
        if k not in oan:
            msgs.append("[%s] NEW announcement: %s" % (slug, v.get("title", "")))
    return msgs


# ---------------------------------------------------------------- main

def main() -> int:
    global TOKEN
    ap = argparse.ArgumentParser(description="Sync Canvas into the Obsidian vault.")
    ap.add_argument("--dry-run", action="store_true", help="report without writing")
    ap.add_argument("--course", help="limit to one course slug, e.g. ML380")
    ap.add_argument("--term", default="FA26", help="course-code filter (default FA26)")
    ap.add_argument("--quiet", action="store_true", help="print only when something is new")
    args = ap.parse_args()

    TOKEN = load_token()
    now = dt.datetime.now(TZ)
    state = load_state()
    news: list[str] = []
    dash_rows: list[dict] = []
    touched: list[str] = []

    try:
        courses = discover(args.term)
    except ApiError as e:
        print("Canvas unreachable: %s" % e, file=sys.stderr)
        return 2

    if args.course:
        courses = [c for c in courses if c["slug"].upper() == args.course.upper()]
    if not courses:
        print("No matching courses.", file=sys.stderr)
        return 1

    for c in courses:
        if not c["folder"]:
            news.append("[%s] no vault folder found — create one or map it in %s"
                        % (c["slug"], CONFIG_FILE.name))
            continue
        try:
            data = fetch(c["id"])
        except ApiError as e:
            news.append("[%s] fetch failed: %s" % (c["slug"], e))
            continue

        prior = state.get(c["slug"])
        fp = fingerprint(data, prior, now.strftime("%Y-%m-%d"))
        if prior is None:
            news.append("[%s] baseline recorded (%d assignments, %d materials)"
                        % (c["slug"], len(fp["assignments"]), len(fp["materials"])))
        else:
            news.extend(diff(prior, fp, c["slug"]))
        state[c["slug"]] = fp

        path = base_file(c["folder"], c["slug"])
        if not path.exists():
            path.write_text("#%s #coursebase\n" % c["slug"].lower(), encoding="utf-8")
        # a partial fetch would render as "nothing due": keep the last good block
        if not data.get("errors") and write_block(path, render_course(c, data, now), args.dry_run):
            touched.append(path.name)

        for a in data["assignments"]:
            d = local(a.get("due_at"))
            if d and d >= now - dt.timedelta(days=1):
                dash_rows.append({
                    "due": d, "name": clean(a["name"]), "url": a.get("html_url", ""),
                    "base": path.stem, "slug": c["slug"]})

    cache = {
        "generated": now.isoformat(),
        "courses": [{"slug": c["slug"], "name": c["name"], "id": c["id"],
                     "base": base_file(c["folder"], c["slug"]).stem if c["folder"] else None}
                    for c in courses],
    }
    if not args.dry_run:
        CACHE_FILE.write_text(json.dumps(cache, indent=1))

    dash = VAULT / ("%s.md" % DASHBOARD_NAME)
    if write_block(dash, render_dashboard(dash_rows, courses, now), args.dry_run):
        touched.append(dash.name)

    if not args.dry_run:
        save_state(state)
        stamp = now.strftime("%Y-%m-%d %H:%M")
        with LOG_FILE.open("a") as fh:
            fh.write("%s  courses=%d updated=%d new=%d\n"
                     % (stamp, len(courses), len(touched), len(news)))
            for m in news:
                fh.write("%s    %s\n" % (stamp, m))

    if not args.dry_run:
        entries = [prettify(m) for m in news if "baseline recorded" not in m]
        log_activity(entries or ["Canvas checked — no changes."], now)

    if news:
        print("Canvas changes:")
        for m in news:
            print("  " + m)
    elif not args.quiet:
        print("No changes.")
    if touched and not args.quiet:
        print("Updated: %s" % ", ".join(sorted(set(touched))))
    if args.dry_run:
        print("(dry run — nothing written)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
