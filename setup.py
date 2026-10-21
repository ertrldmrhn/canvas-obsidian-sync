#!/usr/bin/env python3
"""
One-time setup for the Canvas -> Obsidian sync.

Asks a handful of questions, verifies your Canvas token, discovers your
courses, creates the vault folders, writes every config file, and installs
the twice-daily scheduled job.

    ./setup.py

Safe to re-run: it shows current values as defaults and never touches the
notes you have written.
"""

from __future__ import annotations

import getpass
import json
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

SETTINGS = HERE / "settings.json"
TOKEN_FILE = Path.home() / ".canvas-token"


def ask(prompt: str, default: str = "") -> str:
    suffix = " [%s]" % default if default else ""
    val = input("%s%s: " % (prompt, suffix)).strip()
    return val or default


def yes(prompt: str, default: bool = True) -> bool:
    d = "Y/n" if default else "y/N"
    val = input("%s [%s]: " % (prompt, d)).strip().lower()
    return default if not val else val.startswith("y")


def load(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError:
            pass
    return default


def main() -> int:
    print("\n=== Canvas -> Obsidian sync setup ===\n")
    cur = load(SETTINGS, {})

    # ---- 1. Canvas host -----------------------------------------------
    print("1. Your Canvas address — the domain you see when you open Canvas,")
    print("   e.g. https://canvas.yourschool.edu or https://yourschool.instructure.com")
    host = ask("   Canvas URL", cur.get("canvas_host", "https://canvas.instructure.com"))
    host = host.rstrip("/")
    if not host.startswith("http"):
        host = "https://" + host

    # ---- 2. Token ------------------------------------------------------
    print("\n2. Canvas API token.")
    print("   In Canvas: Account -> Settings -> '+ New Access Token'.")
    print("   Set an expiry date. The token is saved to ~/.canvas-token,")
    print("   readable only by you, and is never sent anywhere but Canvas.")
    if TOKEN_FILE.exists() and yes("   A token file already exists. Keep it?", True):
        token = TOKEN_FILE.read_text().strip().splitlines()[0]
    else:
        token = getpass.getpass("   Paste token (hidden): ").strip()
        TOKEN_FILE.write_text(token + "\n")
        os.chmod(TOKEN_FILE, 0o600)
        print("   saved to %s (permissions 600)" % TOKEN_FILE)

    # verify before going further
    os.environ["CANVAS_TOKEN"] = token
    settings = {"canvas_host": host}
    SETTINGS.write_text(json.dumps(settings, indent=2))
    import canvas_sync as cs
    cs.TOKEN = token
    cs.HOST, cs.API = host, host + "/api/v1"
    try:
        me = cs.api("/users/self")[0]
    except Exception as e:
        print("\n   Could not reach Canvas: %s" % e)
        print("   Check the URL and the token, then run ./setup.py again.")
        return 1
    print("   OK — signed in as %s" % me.get("name", "?"))

    # ---- 3. Which term -------------------------------------------------
    print("\n3. Which courses to sync.")
    courses = cs.api("/courses", enrollment_state="active", include=["term"])
    codes = [c.get("course_code", "") for c in courses]
    print("   Your active courses:")
    for c in courses:
        print("     - %s" % c.get("course_code"))
    guess = ""
    for pat in re.findall(r"(?:FA|SP|SU|WI)\d{2}", " ".join(codes)):
        guess = pat
        break
    print("   Enter text common to this term's course codes so old courses are skipped.")
    term = ask("   Term filter (blank = all)", cur.get("term", guess))

    selected = [c for c in courses
                if not term or term.upper() in (c.get("course_code") or "").upper()]
    print("   -> %d course(s) selected." % len(selected))

    # ---- 4. Paths ------------------------------------------------------
    print("\n4. Where things live.")
    print("   Vault: your Obsidian vault folder (course folders are created inside).")
    vault = Path(ask("   Obsidian vault path",
                     cur.get("vault", str(Path.home() / "Documents" / "Obsidian Vault")))
                 ).expanduser()
    print("   Files root: where downloaded Canvas files go (lectures/, assignments/, ...).")
    root = Path(ask("   Downloads root", cur.get("root", str(vault.parent / "Coursework")))
                ).expanduser()
    daily = ask("   Daily-notes folder name (inside the vault)",
                cur.get("daily_notes_folder", "Daily Notes"))
    tz = ask("   Timezone", cur.get("timezone", "America/New_York"))
    dash = ask("   Dashboard note name", cur.get("dashboard_name", "Course Dashboard"))
    chk = ask("   Checklist note name", cur.get("checklist_name", "Sync Checklist"))
    label = ask("   Term heading for those notes (blank for none)",
                cur.get("term_label", ""))

    settings.update({
        "root": str(root), "vault": str(vault), "daily_notes_folder": daily,
        "timezone": tz, "term": term, "token_files": [str(TOKEN_FILE)],
        "dashboard_name": dash, "checklist_name": chk, "term_label": label,
    })
    SETTINGS.write_text(json.dumps(settings, indent=2))
    was_new = not (vault / ".obsidian").is_dir()
    vault.mkdir(parents=True, exist_ok=True)
    (vault / daily).mkdir(parents=True, exist_ok=True)
    root.mkdir(parents=True, exist_ok=True)
    if was_new:
        print("\n   NOTE: %s is not an Obsidian vault yet." % vault)
        print("   That is fine - the notes are plain Markdown and will be written anyway.")
        print("   To see them: install Obsidian (https://obsidian.md), choose")
        print("   'Open folder as vault', and pick that folder.")
        print("   Then in Settings -> Daily notes, set 'New file location' to '%s'" % daily)
        print("   and the date format to YYYY-MM-DD, so Obsidian opens these notes")
        print("   instead of creating its own alongside them.")

    # ---- 5. Course folders + configs ------------------------------------
    print("\n5. Creating course folders and configs...")
    import importlib
    importlib.reload(cs)
    cs.TOKEN = token

    folders, mat_folders, sched = {}, {}, {}
    for c in selected:
        slugs = cs.slugs_for(c)
        slug = slugs[0]
        name = re.sub(r"\s*\(\d+\)\s*", " ", c.get("name") or slug)
        name = re.sub(r"\b(FA|SP|SU|WI)\d{2}\b", "", name).strip()
        # Course titles contain slashes and colons ("P-Intro/C Programming"),
        # which would silently create nested folders.
        name = re.sub(r"[/\\:]", "-", name)
        name = re.sub(r"\s+", " ", name).strip(" .-")
        folder = vault / name if name else vault / slug
        folder.mkdir(parents=True, exist_ok=True)
        base = folder / ("%s COURSE BASE.md" % slug)
        if not base.exists():
            base.write_text("#%s #coursebase\n\n### Lecture Links\n\n### Links\n[Canvas](%s/courses/%d)\n\n### Logistics\n\n### Red Flags\n\n### Assignments\n\n### Grading\n"
                            % (slug.lower(), host, c["id"]))
        folders[slug] = folder.name
        mat_folders[slug] = slug
        (root / slug).mkdir(parents=True, exist_ok=True)
        sched[slug] = {"title": name, "meetings": [], "no_class": [], "events": []}
        print("   + %s -> %s" % (slug, folder.name))

    (HERE / "canvas-sync-config.json").write_text(json.dumps(
        {"folders": folders, "ignore": []}, indent=2))

    mat = load(HERE / "materials-config.json", {})
    mat.update({
        "root": os.path.relpath(root, root.parent) if root.parent != root else str(root),
        "folders": mat_folders, "name_from": "title", "max_file_mb": 300,
        "order": ["syllabus", "lectures", "exams", "assignments", "readings", "resources"],
        "categories": {
            "syllabus": ["syllabus", "course policy", "course policies", "course calendar", "office hours"],
            "lectures": ["lecture", "slide", "slides", "powerpoint", "power point", "handout", "chapter", "notes"],
            "exams": ["exam", "midterm", "final exam", "practice test", "review sheet", "study guide"],
            "assignments": ["assignment", "homework", "hw", "lab", "labs", "project", "deliverable",
                            "deliverables", "rubric", "expectations", "peer review", "revision", "survey"],
            "readings": ["reading", "readings", "article", "textbook", "paper"],
            "resources": [],
        },
    })
    # materials-config "root" is resolved relative to settings["root"]'s parent
    mat["root"] = root.name
    (HERE / "materials-config.json").write_text(json.dumps(mat, indent=2))

    schedule_path = HERE / "class-schedule.json"
    existing = load(schedule_path, {})
    start = ask("\n   First day of classes (YYYY-MM-DD)", (existing.get("term") or {}).get("start", ""))
    end = ask("   Last day of classes (YYYY-MM-DD)", (existing.get("term") or {}).get("end", ""))
    schedule_path.write_text(json.dumps({
        "_comment": "Fill in meetings from your registrar's class schedule. days: Mon Tue Wed Thu Fri.",
        "term": {"start": start, "end": end},
        "no_class": [], "day_override": {},
        "courses": existing.get("courses") or sched,
    }, indent=2))
    print("\n   NOTE: class-schedule.json has empty 'meetings' for each course.")
    print("   Add days/times/locations there or the daily note cannot list your classes.")

    # ---- 5b. Lecture summarizer ----
    summ_path = HERE / "summarize-config.json"
    if not summ_path.exists():
        summ_path.write_text(json.dumps({
            "_comment": "Courses the lecture summarizer may read slides for. "
                        "Check each course's AI policy before enabling it.",
            "enabled": {slug: False for slug in folders},
            "style_examples": [],
            "min_age_days": 2, "min_words_to_skip": 40, "max_chars_per_deck": 60000,
            "auto": {
                "_comment": "auto_notes.py hands the briefing to a coding agent "
                            "unattended and spends that agent's usage every run.",
                "enabled": False, "agent": "claude", "max_per_run": 3,
                "bin": "", "model": "", "command": [], "timeout_seconds": 600,
            },
        }, indent=2))
        print("\n   Wrote summarize-config.json with every course DISABLED,")
        print("   and unattended note-writing (auto) off.")
        print("   Enable a course only after checking its AI policy (see README).")

    cb_path = HERE / "coursebase-config.json"
    if not cb_path.exists():
        cb_path.write_text(json.dumps({
            "_comment": "Course-base drafting from syllabi. style_examples are "
                        "vault-relative paths to bases whose format to copy.",
            "style_examples": [],
            "min_words_to_skip": 60,
        }, indent=2))

    # ---- 6. Schedule ----------------------------------------------------
    print("\n6. Scheduling.")
    if yes("   Install the twice-daily job (LaunchAgent)?", True):
        hour1 = int(ask("   Morning hour (0-23)", "5"))
        hour2 = int(ask("   Evening hour (0-23)", "17"))
        label = "com.%s.canvas-sync" % getpass.getuser().lower().replace(" ", "")
        plist = Path.home() / "Library/LaunchAgents" / ("%s.plist" % label)
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_bytes(plistlib.dumps({
            "Label": label,
            "ProgramArguments": ["/bin/zsh", str(HERE / "morning.sh")],
            "WorkingDirectory": str(HERE),
            "StartCalendarInterval": [{"Hour": hour1, "Minute": 0}, {"Hour": hour2, "Minute": 0}],
            # a closed laptop is asleep at the scheduled hour; these ticks let
            # morning.sh catch up at the first wake instead of skipping the day
            "StartInterval": 300,
            "EnvironmentVariables": {"CANVAS_MORNING_HOUR": str(hour1),
                                     "CANVAS_EVENING_HOUR": str(hour2)},
            "RunAtLoad": True,
            "StandardOutPath": str(HERE / "canvas-sync.out.log"),
            "StandardErrorPath": str(HERE / "canvas-sync.err.log"),
        }))
        subprocess.run(["launchctl", "unload", str(plist)],
                       capture_output=True)
        r = subprocess.run(["launchctl", "load", str(plist)], capture_output=True, text=True)
        print("   installed %s (%02d:00 and %02d:00)" % (label, hour1, hour2)
              if r.returncode == 0 else "   launchctl said: %s" % r.stderr.strip())
        print("   Stop it anytime:  launchctl unload %s" % plist)

    # ---- 7. First run ---------------------------------------------------
    print("\n7. First sync.")
    if yes("   Run it now?", True):
        subprocess.run(["/bin/zsh", str(HERE / "morning.sh")])
        print("   done — open your vault and look for the course bases and daily note.")

    print("\nSetup complete. Next: fill in meeting times in class-schedule.json.\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ncancelled")
        sys.exit(1)
