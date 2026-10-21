#!/usr/bin/env python3
"""
Draft a COURSE BASE from a course's syllabus.

Same two-step shape as summarize_lectures.py, so nothing reaches the vault
unreviewed:

  ./course_base.py --brief
      Finds courses whose COURSE BASE is still a stub, locates each syllabus,
      extracts its text, and writes coursebases/BRIEFING.md.

      Then, in a Claude Code session:  "follow coursebases/BRIEFING.md"

  ./course_base.py --file
      Installs the drafts, replacing only the hand-written region of each base.
      The canvas-sync block and the lecture-links block are preserved.

Where syllabi are looked for, in order:
  1. <root>/<COURSE>/syllabus/   - whatever download_materials.py filed there
  2. the Canvas "Syllabus" tab   - course.syllabus_body
  3. Canvas Pages with "syllabus" in the title
  4. any file in the course folder whose name contains "syllabus"
If none turn up, drop a PDF into <root>/<COURSE>/syllabus/ yourself and re-run.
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
import canvas_sync as cs                 # noqa: E402
import summarize_lectures as sl          # noqa: E402  (reuses the extractors)

CONFIG = HERE / "coursebase-config.json"
# Beside the scripts, not in your coursework folder: staged output is
# scratch, and install() is what puts anything into the vault.
STAGE = HERE / "coursebases"
STAGED = STAGE / "staged"
BRIEFING = STAGE / "BRIEFING.md"

SYNC_START = "<!-- canvas-sync:start -->"
LECT_START, LECT_END = "<!-- lectures:start -->", "<!-- lectures:end -->"


def show(p: Path) -> str:
    """A path to print: relative to the coursework root when it sits inside it,
    absolute when it does not. The vault and the scripts can live anywhere."""
    try:
        return str(p.relative_to(cs.ROOT))
    except ValueError:
        return str(p)


def load(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError:
            pass
    return default


def base_file(folder: Path) -> Path | None:
    hits = sorted(folder.glob("*COURSE BASE*.md"))
    return hits[0] if hits else None


def handwritten(text: str) -> str:
    """Everything above the canvas-sync block: the part a human wrote."""
    return text.split(SYNC_START, 1)[0] if SYNC_START in text else text


def handwritten_words(text: str) -> int:
    body = handwritten(text)
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    body = re.sub(r"^#\w+.*$", "", body, flags=re.M)          # tag line
    body = re.sub(r"^#{1,6}\s.*$", "", body, flags=re.M)      # bare headings
    body = re.sub(r"^\s*\[\[[^\]]+\]\].*$", "", body, flags=re.M)
    return len(body.split())


def find_syllabus(slug: str, folder: Path, course_id: int | None) -> list[tuple[str, str]]:
    """Returns (label, extracted text) pairs."""
    cfg = load(sl.CONFIG, {})
    cap = cfg.get("max_chars_per_deck", 60000)
    out: list[tuple[str, str]] = []

    mat_cfg = load(HERE / "materials-config.json", {})
    root_name = mat_cfg.get("root", "Coursework")
    course_dir = cs.ROOT / root_name / (mat_cfg.get("folders", {}).get(slug, slug))

    for d in (course_dir / "syllabus", course_dir):
        if not d.is_dir():
            continue
        for f in sorted(d.iterdir()):
            if f.is_file() and (d.name == "syllabus" or "syllabus" in f.name.lower()):
                out.append(("file: %s" % f.name, sl.extract(f, cap)))
        if out:
            break

    if course_id:
        try:
            c = cs.api("/courses/%d" % course_id, include=["syllabus_body"])[0]
            body = cs.strip_html(c.get("syllabus_body"))
            if len(body) > 200:
                out.append(("Canvas Syllabus tab", body[:cap]))
        except Exception:                                     # noqa: BLE001
            pass
        try:
            for pg in cs.try_api("/courses/%d/pages" % course_id):
                if "syllabus" in (pg.get("title") or "").lower():
                    full = cs.api("/courses/%d/pages/%s" % (course_id, pg["url"]))[0]
                    body = cs.strip_html(full.get("body"))
                    if len(body) > 200:
                        out.append(("Canvas page: %s" % pg["title"], body[:cap]))
        except Exception:                                     # noqa: BLE001
            pass

        # Instructors often disable the Pages tab, so the listing above 404s even
        # when a syllabus page exists. Modules still expose it.
        if not out:
            seen = set()
            for mod in cs.try_api("/courses/%d/modules" % course_id):
                for it in cs.try_api("/courses/%d/modules/%d/items"
                                     % (course_id, mod["id"])):
                    title = cs.clean(it.get("title"))
                    if "syllabus" not in title.lower() or title in seen:
                        continue
                    seen.add(title)
                    if it.get("type") == "Page" and it.get("page_url"):
                        try:
                            full = cs.api("/courses/%d/pages/%s"
                                          % (course_id, it["page_url"]))[0]
                            body = cs.strip_html(full.get("body"))
                            if len(body) > 200:
                                out.append(("Canvas page (via Modules): %s" % title,
                                            body[:cap]))
                        except Exception:                     # noqa: BLE001
                            pass
                    elif it.get("type") == "ExternalUrl":
                        out.append(("link in Modules: %s" % title,
                                    "[external link] %s" % it.get("external_url", "")))
    return out


def pending(cfg: dict, include: list[str] | None) -> list[dict]:
    include = [x.upper() for x in (include or [])]
    cache = load(cs.CACHE_FILE, {})
    threshold = cfg.get("min_words_to_skip", 60)
    out = []
    for c in cache.get("courses", []):
        slug = c["slug"]
        if cfg.get("enabled") and not cfg["enabled"].get(slug, True):
            continue
        folder, _ = cs.find_folder([slug])
        if folder is None:
            continue
        bf = base_file(folder)
        if bf is None:
            continue
        text = bf.read_text(encoding="utf-8")
        if slug.upper() not in include and handwritten_words(text) >= threshold:
            continue
        out.append({"slug": slug, "name": c.get("name", ""), "id": c.get("id"),
                    "folder": folder, "base": bf, "existing": handwritten(text).strip(),
                    "syllabus": find_syllabus(slug, folder, c.get("id"))})
    return out


def write_briefing(items: list[dict], cfg: dict) -> None:
    STAGE.mkdir(parents=True, exist_ok=True)
    STAGED.mkdir(parents=True, exist_ok=True)
    L = ["# Course base briefing", "",
         "Generated %s. %d course(s) need a COURSE BASE."
         % (dt.datetime.now(cs.TZ).strftime("%Y-%m-%d %H:%M"), len(items)), "",
         "## What to do", "",
         "For each course below, write `coursebases/staged/<SLUG>.md` — just the",
         "hand-written part of the base. Do **not** include the",
         "`<!-- canvas-sync:start -->` block; that is maintained automatically and",
         "will be preserved. Keep the `### Lecture Links` heading: the list under it",
         "is also maintained automatically.", "",
         "Then run: `./course_base.py --file`", "",
         "### What a COURSE BASE is for", "",
         "It is the page you check before doing anything in a course: how you are",
         "graded, what will sink you, where to submit, who to email. Pull it out of",
         "the syllabus. Do not invent policies, and do not pad. If the syllabus is",
         "silent on something, leave the heading with nothing under it rather than",
         "guessing.", "",
         "**Red Flags is the most valuable section.** It is for the things that",
         "cause real damage: automatic-failure conditions, attendance limits,",
         "unusual deadlines (an assignment due at class time rather than midnight),",
         "no-late-work rules, AI and collaboration bans, regrade windows. Quote",
         "specific numbers and times.", "",
         "Use the structure shown in the example. Include only sections the",
         "syllabus actually supports.", ""]

    for rel in cfg.get("style_examples", []):
        p = cs.VAULT / rel
        if p.exists():
            body = p.read_text(encoding="utf-8").split(SYNC_START, 1)[0]
            L += ["### Example of the house style: `%s`" % Path(rel).name, "",
                  "```markdown", body.strip(), "```", ""]

    L += ["---", "", "## Courses", ""]
    for it in items:
        L += ["### %s — %s" % (it["slug"], it["name"]), "",
              "- Base file: `%s`" % show(it["base"]),
              "- Staging file: `coursebases/staged/%s.md`" % it["slug"],
              "- Canvas: %s/courses/%s" % (cs.HOST, it["id"]), ""]
        if it["existing"]:
            L += ["Already in the base (keep anything correct, it is the student's):",
                  "", "```markdown", it["existing"], "```", ""]
        if not it["syllabus"]:
            L += ["**No syllabus found.** Looked in the course's `syllabus/` folder,",
                  "the Canvas Syllabus tab, and Canvas Pages. Download the syllabus",
                  "into that folder and re-run `--brief`. Skip this course for now.",
                  ""]
            continue
        for label, text in it["syllabus"]:
            L += ["#### Syllabus source — %s" % label, "", "```", text, "```", ""]
    BRIEFING.write_text("\n".join(L), encoding="utf-8")


def install(dry: bool) -> tuple[int, list[str]]:
    cache = load(cs.CACHE_FILE, {})
    slugs = {c["slug"]: c for c in cache.get("courses", [])}
    done, skipped = 0, []
    if not STAGED.exists():
        return 0, []
    for f in sorted(STAGED.glob("*.md")):
        slug = f.stem
        if slug not in slugs:
            skipped.append("%s (unknown course)" % slug)
            continue
        folder, _ = cs.find_folder([slug])
        bf = base_file(folder) if folder else None
        if bf is None:
            skipped.append("%s (no base file)" % slug)
            continue
        old = bf.read_text(encoding="utf-8")
        new_hand = f.read_text(encoding="utf-8").rstrip("\n")

        # carry the auto-maintained lecture list across
        if LECT_START in old and LECT_END in old:
            block = old[old.index(LECT_START):old.index(LECT_END) + len(LECT_END)]
            if "### Lecture Links" in new_hand and LECT_START not in new_hand:
                new_hand = new_hand.replace("### Lecture Links",
                                            "### Lecture Links\n" + block, 1)
        tail = old[old.index(SYNC_START):] if SYNC_START in old else ""
        merged = new_hand + "\n\n" + tail
        if not dry:
            bf.write_text(merged, encoding="utf-8")
        done += 1
    return done, skipped


def main() -> int:
    ap = argparse.ArgumentParser(description="Draft COURSE BASE files from syllabi.")
    ap.add_argument("--brief", action="store_true")
    ap.add_argument("--file", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--include", action="append", metavar="SLUG",
                    help="force a course in even if its base is already written")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = load(CONFIG, {})
    sl.STYLE_EXAMPLES = []                       # this tool has its own examples
    if args.file:
        n, skipped = install(args.dry_run)
        print("wrote %d course base(s)%s" % (n, "  (dry run)" if args.dry_run else ""))
        for m in skipped:
            print("  skipped: %s" % m)
        return 0

    items = pending(cfg, args.include)
    if not items:
        print("Every course base already has content. Nothing to do.")
        return 0
    print("%d course(s) needing a base:" % len(items))
    for it in items:
        print("  %-10s %s" % (it["slug"],
                              ", ".join(l for l, _ in it["syllabus"]) or "NO SYLLABUS FOUND"))
    if args.list:
        return 0
    if args.brief and not args.dry_run:
        write_briefing(items, cfg)
        print("\nwrote %s" % show(BRIEFING))
        print("next: in Claude Code, say  \"follow coursebases/BRIEFING.md\"")
    return 0


if __name__ == "__main__":
    sys.exit(main())
