#!/usr/bin/env python3
"""
The standing checklist for the whole pipeline.

Two halves, both rewritten on every run:

  Run Checklist — the steps of the most recent run, ticked or not. morning.sh
  leaves each step's exit code in .run-steps, so a step that did not finish
  shows up unticked instead of failing silently.

  Open Items — everything still owed, as real Obsidian checkboxes: lectures
  with no slides, material Canvas would not hand over, syllabi not downloaded,
  notes never written. Each carries the date it was first noticed. When one
  resolves it is ticked off automatically and lingers for a few days so the fix
  is visible, then drops off.

Nothing here is written by hand. Items come from followups.scan() and from the
coverage report download_materials.py leaves behind, so the list cannot drift
from what the rest of the pipeline actually sees.

    ./checklist.py            update state and write the note
    ./checklist.py --list     print it, change nothing
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import canvas_sync as cs            # noqa: E402
import daily_note as dn             # noqa: E402
import download_materials as dm     # noqa: E402
import followups as fu              # noqa: E402
import lecture_notes as ln          # noqa: E402
import schedule_lib as sl           # noqa: E402

STATE = HERE / ".checklist.json"
STEPS_FILE = HERE / ".run-steps"
NOTE = cs.VAULT / ("%s.md" % cs.CHECKLIST_NAME)

RUN_START, RUN_END = "<!-- checklist:run:start -->", "<!-- checklist:run:end -->"
OPEN_START, OPEN_END = "<!-- checklist:open:start -->", "<!-- checklist:open:end -->"

# A cleared item stays visible this long, ticked, before it drops off.
KEEP_DONE_DAYS = 7

# The pipeline, in the order morning.sh runs it.
STEPS = [
    ("sync", "Pull Canvas — assignments, announcements, course bases"),
    ("download", "Download new material"),
    ("lectures", "Write lecture notes and link their material"),
    ("followups", "Re-check everything still outstanding"),
    ("autonotes", "Write up lectures you missed"),
    ("note", "Write today's daily note"),
    ("checklist", "Update this checklist"),
]

HEADINGS = dict(fu.HEADINGS,
                missing_file="Material Canvas would not hand over",
                unmatched="Material on disk that no lecture claims")
ORDER = ["missing_file", "unmatched"] + fu.ORDER


def identity(item: dict) -> str:
    """How an item reads on its checkbox line — the handle for a manual tick."""
    return "**%s** %s" % (item["course"], item["label"])


def ticked_by_hand(text: str) -> set[str]:
    """Items you ticked off yourself in Obsidian.

    Some things never resolve on their own: a course with no syllabus to
    download, a deck the professor will never re-export. Ticking the box is how
    you say so, and the next run honours it rather than un-ticking. Un-tick the
    box and the item comes back — the file is the only record of this.
    """
    out = set()
    for line in text.split("\n"):
        line = line.strip()
        # Everything below these headings is already ticked by the script, so
        # reading it back would silently retire anything that later regresses.
        if line.startswith("### Cleared recently"):
            break
        if line.startswith("- [x] "):
            out.add(line[6:].split(" — ")[0].strip())
    return out


def load(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError:
            pass
    return default


def unmatched_material(items: dict) -> None:
    """Downloaded decks that name neither a date nor a lecture number.

    A course whose slides are titled by chapter ("Chapter 3 part 1") can never
    be linked to a dated lecture, so its notes sit there reading "not posted
    yet" while the file is already on disk. Say which it actually is.
    """
    materials = load(ln.MATERIALS_STATE, {})
    year = dt.date.today().year
    stranded: dict[str, int] = {}
    for slug, files in materials.items():
        for rec in files.values():
            title = rec.get("title", "")
            path = rec.get("path", "")
            if not path or "/lectures/" not in path.replace("\\", "/"):
                continue
            if sl.material_date(title, year) or sl.material_number(title) is not None:
                continue
            stranded[slug] = stranded.get(slug, 0) + 1
    for slug, n in stranded.items():
        items["unmatched|%s|%s" % (slug, n)] = {
            "kind": "unmatched", "course": slug,
            "label": plural(n, "lecture file") + " not tied to any lecture",
            "detail": "titled by topic, not by date or lecture number"}


def scan() -> dict[str, dict]:
    """Open items: the follow-ups list, plus anything that would not download."""
    items = fu.scan()
    unmatched_material(items)
    # A locked file is already on the follow-ups list under its own heading;
    # the coverage report would otherwise list it a second time.
    known = {(v["course"], v["label"]) for v in items.values()}
    for slug, cov in (load(dm.COVERAGE_FILE, {}) or {}).items():
        for entry in cov.get("missing") or []:
            title, why = (entry + ["", ""])[:2]
            if (slug, title) in known:
                continue
            items["missing_file|%s|%s" % (slug, title)] = {
                "kind": "missing_file", "course": slug,
                "label": title, "detail": why}
    return items


def update(write: bool) -> tuple[dict, int, int]:
    """Merge today's scan into the standing list, ticking off what cleared."""
    today = dt.date.today()
    iso = today.isoformat()
    old = (load(STATE, {}) or {}).get("items", {})
    now = scan()
    hand = ticked_by_hand(NOTE.read_text(encoding="utf-8")) if NOTE.exists() else set()

    merged: dict[str, dict] = {}
    for key, item in now.items():
        prior = old.get(key, {})
        item["first_seen"] = prior.get("first_seen", iso)
        item["last_seen"] = iso
        item["done_on"] = None          # back open if it ever regresses
        # Read straight from the file, never remembered, so un-ticking a box
        # puts the item back on the list.
        item["dismissed"] = identity(item) in hand
        merged[key] = item

    cleared = 0
    open_identities = {identity(v) for v in now.values()}
    for key, item in old.items():
        if key in now:
            continue
        # The same thing can be seen under two keys (a locked file is both
        # "missing" and "locked"). Losing one key is not it clearing.
        if identity(item) in open_identities:
            continue
        done = item.get("done_on") or iso
        if done == iso:
            cleared += 1
        try:
            age = (today - dt.date.fromisoformat(done)).days
        except ValueError:
            age = 0
        if age <= KEEP_DONE_DAYS:
            item["done_on"] = done
            merged[key] = item

    if write:
        state = load(STATE, {}) or {}
        state["items"] = merged
        state["last_scan"] = dt.datetime.now(cs.TZ).isoformat(timespec="seconds")
        STATE.write_text(json.dumps(state, indent=1, sort_keys=True))
    still_open = sum(1 for v in now.values() if not v.get("dismissed"))
    return merged, still_open, cleared


def read_steps() -> list[tuple[str, int]]:
    """What morning.sh recorded for this run: one 'name status' line per step."""
    out = []
    if STEPS_FILE.exists():
        for line in STEPS_FILE.read_text().split("\n"):
            parts = line.split()
            if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                out.append((parts[0], int(parts[1])))
    return out


def run_counts() -> dict[str, int]:
    """Totals for the newest activity entry, to annotate the ticked steps."""
    data = load(cs.ACTIVITY_FILE, {})
    days = sorted(data)
    lines = data[days[-1]][-1]["lines"] if days and data[days[-1]] else []
    n = {"downloaded": 0, "assignment": 0, "announcement": 0,
         "note": 0, "linked": 0, "resolved": 0, "written": 0}
    for line in lines:
        low = line.lower()
        if low.startswith("auto notes — wrote"):
            n["written"] += 1
        elif "— downloaded" in low:
            n["downloaded"] += 1
        elif "new assignment" in low:
            n["assignment"] += 1
        elif "announcement" in low:
            n["announcement"] += 1
        elif "lecture note created" in low:
            n["note"] += 1
        elif "material linked in" in low:
            n["linked"] += 1
        elif "resolved:" in low:
            n["resolved"] += 1
    return n


def plural(n: int, one: str, many: str = "") -> str:
    return "%d %s" % (n, one if n == 1 else (many or one + "s"))


def step_detail(name: str, n: dict, open_now: int, cleared: int) -> str:
    if name == "sync":
        bits = [plural(n["assignment"], "new assignment")] if n["assignment"] else []
        if n["announcement"]:
            bits.append(plural(n["announcement"], "announcement"))
        return ", ".join(bits) or "no changes"
    if name == "download":
        return plural(n["downloaded"], "file") if n["downloaded"] else "nothing new"
    if name == "lectures":
        bits = []
        if n["note"]:
            bits.append(plural(n["note"], "note") + " created")
        if n["linked"]:
            bits.append(plural(n["linked"], "note") + " got material")
        return ", ".join(bits) or "nothing to write"
    if name == "followups":
        return plural(cleared, "item") + " cleared today" if cleared else "nothing cleared"
    if name == "checklist":
        return plural(open_now, "item") + " still open"
    if name == "autonotes":
        if n["written"]:
            return plural(n["written"], "lecture") + " written up"
        return "nothing to write up"
    if name == "note":
        return dt.date.today().isoformat()
    return ""


def render_run(open_now: int, cleared: int, now: dt.datetime) -> list[str]:
    steps = dict(read_steps())
    n = run_counts()
    # Timestamp the pipeline run, not this script — they differ when the
    # checklist is rebuilt by hand hours later.
    if STEPS_FILE.exists():
        now = dt.datetime.fromtimestamp(STEPS_FILE.stat().st_mtime, cs.TZ)
    L = [RUN_START,
         "<!-- Generated by checklist.py. Edits inside this block are overwritten. -->",
         "#checklist",
         "# %s%s" % (cs.TERM_LABEL + " — " if cs.TERM_LABEL else "",
                     cs.CHECKLIST_NAME),
         "",
         "*Last run: %s*" % now.strftime("%a %b %-d, %Y at %-I:%M %p"),
         "",
         "## Run Checklist"]
    if not steps:
        L.append("*No run recorded yet — this was a manual `checklist.py`.*")
    for name, label in STEPS:
        # This script runs last, so it never finds its own exit code on file.
        status = 0 if name == "checklist" else steps.get(name)
        if status is None:
            continue
        detail = step_detail(name, n, open_now, cleared)
        if status == 0:
            L.append("- [x] %s%s" % (label, " — %s" % detail if detail else ""))
        elif status == 2 and name == "sync":
            L.append("- [ ] %s — **Canvas unreachable**, will retry" % label)
        else:
            L.append("- [ ] %s — **failed** (exit %d)" % (label, status))
    L.append(RUN_END)
    return L


def render_open(items: dict, today: dt.date) -> list[str]:
    live = {k: v for k, v in items.items()
            if not v.get("done_on") and not v.get("dismissed")}
    done = {k: v for k, v in items.items() if v.get("done_on")}
    dismissed = {k: v for k, v in items.items()
                 if v.get("dismissed") and not v.get("done_on")}

    L = [OPEN_START,
         "<!-- Generated by checklist.py. Edits inside this block are overwritten. -->",
         "",
         "## Open Items",
         ""]
    if not live:
        L.append("*Nothing outstanding — everything Canvas has is in the vault.*")
    else:
        L.append("*%s open. Each is re-checked every run and ticks itself off "
                 "once it lands. Tick a box yourself to retire one for good.*"
                 % plural(len(live), "item"))
        by_kind: dict[str, list[dict]] = {}
        for it in live.values():
            by_kind.setdefault(it["kind"], []).append(it)
        for kind in ORDER:
            rows = by_kind.get(kind)
            if not rows:
                continue
            L.append("")
            L.append("### %s" % HEADINGS.get(kind, kind))
            for it in sorted(rows, key=lambda r: (r["course"], r["label"])):
                try:
                    age = (today - dt.date.fromisoformat(it["first_seen"])).days
                except ValueError:
                    age = 0
                since = "" if age < 1 else " · open %s" % plural(age, "day")
                detail = " — %s" % it["detail"] if it.get("detail") else ""
                L.append("- [ ] **%s** %s%s%s"
                         % (it["course"], it["label"], detail, since))

    if done:
        L.append("")
        L.append("### Cleared recently")
        for it in sorted(done.values(),
                         key=lambda r: (r["done_on"], r["course"]), reverse=True):
            when = dt.date.fromisoformat(it["done_on"]).strftime("%b %-d")
            L.append("- [x] **%s** %s — cleared %s" % (it["course"], it["label"], when))

    if dismissed:
        L.append("")
        L.append("### Retired by hand")
        for it in sorted(dismissed.values(), key=lambda r: (r["course"], r["label"])):
            L.append("- [x] **%s** %s" % (it["course"], it["label"]))
    L.append("")
    L.append(OPEN_END)
    return L


def main() -> int:
    ap = argparse.ArgumentParser(description="Update the standing checklist.")
    ap.add_argument("--list", action="store_true", help="print without writing")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    now = dt.datetime.now(cs.TZ)
    items, open_now, cleared = update(write=not args.list)
    run = "\n".join(render_run(open_now, cleared, now))
    opens = "\n".join(render_open(items, now.date()))

    if args.list:
        print(run + "\n\n" + opens)
        return 0

    text = NOTE.read_text(encoding="utf-8") if NOTE.exists() else ""
    text = dn.splice(text, RUN_START, RUN_END, run, "top")
    text = dn.splice(text, OPEN_START, OPEN_END, opens, "bottom")
    NOTE.parent.mkdir(parents=True, exist_ok=True)
    NOTE.write_text(text, encoding="utf-8")

    if cleared:
        cs.log_activity(["checklist — %s ticked off" % plural(cleared, "item")], now)
    if not args.quiet:
        print("Checklist: %s open, %s cleared -> %s"
              % (open_now, cleared, NOTE.name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
