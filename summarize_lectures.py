#!/usr/bin/env python3
"""
Turn lecture slides into notes for the lectures you did not write up yourself.

Two steps, so nothing reaches your vault unreviewed:

  ./summarize_lectures.py --brief
      Finds lectures whose "## Notes" section is still empty, pulls the text
      out of their slide PDFs, and writes summaries/BRIEFING.md with the
      instructions and style examples an assistant needs.

      Then, in a Claude Code session:  "follow summaries/BRIEFING.md"

  ./summarize_lectures.py --file
      Installs whatever was staged: the summary goes into a marked block in
      the lecture note, and each topic becomes its own file.

Rules that are enforced in code, not left to the prompt:
  - your own writing is never touched
  - a topic note that already exists is never overwritten, only linked
  - generated text is clearly labelled as generated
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
import canvas_sync as cs          # noqa: E402
import lecture_notes as ln        # noqa: E402
import schedule_lib as sl         # noqa: E402

CONFIG = HERE / "summarize-config.json"
# Beside the scripts, not in your coursework folder: staged output is
# scratch, and install() is what puts anything into the vault.
STAGE = HERE / "summaries"
STAGED = STAGE / "staged"
BRIEFING = STAGE / "BRIEFING.md"

SUM_START = "<!-- summary:start -->"
SUM_END = "<!-- summary:end -->"

# Vault-relative notes whose format the generated topic notes should copy.
# Set these in summarize-config.json -> style_examples; with none set, the
# briefing describes the house style in words instead of showing it.
STYLE_EXAMPLES: list[str] = []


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


def strip_blocks(text: str) -> str:
    return re.sub(r"<!--\s*[\w:]+:start\s*-->.*?<!--\s*[\w:]+:end\s*-->", "",
                  text, flags=re.S)


def own_words(text: str) -> int:
    """How much of this note the student actually wrote."""
    body = strip_blocks(text)
    m = re.search(r"^##\s+Notes\s*$", body, flags=re.M)
    if m:
        body = body[m.end():]
    else:                                   # no Notes heading: judge the whole body
        body = re.sub(r"^#\w+.*$", "", body, flags=re.M)
        body = re.sub(r"^(prev|next|date|course):.*$", "", body, flags=re.M | re.I)
    body = re.sub(r"^\s*\[\[[^\]]+\]\]\s*$", "", body, flags=re.M)
    return len(body.split())


MIN_TEXT_CHARS = 200      # below this a PDF is effectively image-only
OCR_CACHE = HERE / ".ocr-cache"
OCR_DPI = 150
OCR_MAX_PAGES = 80


def doc_text(path: Path, cap: int) -> str:
    """textutil ships with macOS and handles Word/RTF."""
    import subprocess
    try:
        r = subprocess.run(["textutil", "-convert", "txt", "-stdout", str(path)],
                           capture_output=True, text=True, timeout=60)
        return r.stdout[:cap] if r.returncode == 0 and r.stdout.strip() else \
            "[textutil could not read %s]" % path.name
    except Exception as e:                  # noqa: BLE001
        return "[textutil failed on %s: %s]" % (path.name, e)


def pptx_text(path: Path, cap: int) -> str:
    try:
        from pptx import Presentation
    except ImportError:
        return ("[.pptx needs python-pptx — run: pip3 install --user python-pptx]")
    try:
        prs = Presentation(str(path))
    except Exception as e:                  # noqa: BLE001
        return "[could not read %s: %s]" % (path.name, e)
    out = []
    for i, slide in enumerate(prs.slides, 1):
        bits = [sh.text.strip() for sh in slide.shapes
                if getattr(sh, "has_text_frame", False) and sh.text.strip()]
        if bits:
            out.append("--- slide %d ---\n%s" % (i, "\n".join(bits)))
        if sum(len(x) for x in out) > cap:
            out.append("[truncated]")
            break
    return "\n\n".join(out)


def extract(path: Path, cap: int) -> str:
    """Pull text out of whatever the professor posted."""
    if not path.exists():
        return "[missing file: %s]" % path.name
    ext = path.suffix.lower()
    if ext == ".pdf":
        t = pdf_text(path, cap)
        # measure real content, not the "--- slide N ---" scaffolding
        body = re.sub(r"^---\s*slide\s+\d+\s*---$", "", t, flags=re.M)
        if len(body.strip()) < MIN_TEXT_CHARS:
            ocr = ocr_pdf(path, cap)          # image-only deck: read it with OCR
            if ocr.startswith("["):
                return ocr
            return ("[No text layer in this PDF — the following was read with OCR, "
                    "so expect occasional garbled words.]\n\n" + ocr)
        return t
    if ext in (".docx", ".doc", ".rtf"):
        return doc_text(path, cap)
    if ext == ".pptx":
        return pptx_text(path, cap)
    if ext == ".ppt":
        return ("[LEGACY .ppt — %s cannot be read directly. Ask for a PDF, or open "
                "it once and export to PDF into the same folder.]" % path.name)
    return "[unsupported format: %s]" % path.name


def ocr_pdf(path: Path, cap: int) -> str:
    """Rasterise an image-only PDF and read it with tesseract.

    Slow (seconds per page), so results are cached against the file's size and
    mtime and reused until the deck actually changes.
    """
    import hashlib
    import shutil
    import subprocess
    import tempfile

    for tool in ("pdftoppm", "tesseract"):
        if not shutil.which(tool):
            return ("[%s not installed — run: brew install poppler tesseract]" % tool)

    st = path.stat()
    key = hashlib.sha1(("%s|%d|%d" % (path, st.st_size, int(st.st_mtime)))
                       .encode()).hexdigest()[:16]
    OCR_CACHE.mkdir(exist_ok=True)
    cached = OCR_CACHE / ("%s.txt" % key)
    if cached.exists():
        return cached.read_text(encoding="utf-8")[:cap]

    out = []
    with tempfile.TemporaryDirectory() as td:
        stem = Path(td) / "pg"
        r = subprocess.run(
            ["pdftoppm", "-r", str(OCR_DPI), "-png", "-l", str(OCR_MAX_PAGES),
             str(path), str(stem)],
            capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            return "[pdftoppm failed on %s: %s]" % (path.name, r.stderr.strip()[:200])
        pages = sorted(Path(td).glob("pg*.png"))
        for i, img in enumerate(pages, 1):
            t = subprocess.run(["tesseract", str(img), "stdout", "--psm", "6"],
                               capture_output=True, text=True, timeout=180)
            body = re.sub(r"\n{3,}", "\n\n", (t.stdout or "").strip())
            if len(body) > 15:                       # skip near-blank slides
                out.append("--- slide %d (OCR) ---\n%s" % (i, body))
            if sum(len(x) for x in out) > cap:
                out.append("[truncated]")
                break
    text = "\n\n".join(out) or "[OCR produced no usable text]"
    cached.write_text(text, encoding="utf-8")
    return text[:cap]


def pdf_text(path: Path, cap: int) -> str:
    try:
        import logging
        logging.getLogger("pypdf").setLevel(logging.ERROR)   # silence object warnings
        from pypdf import PdfReader
    except ImportError:
        return "[pypdf not installed — run: pip3 install --user pypdf]"
    try:
        r = PdfReader(str(path))
    except Exception as e:                  # noqa: BLE001
        return "[could not read %s: %s]" % (path.name, e)
    out = []
    for i, page in enumerate(r.pages, 1):
        try:
            t = (page.extract_text() or "").strip()
        except Exception:                   # noqa: BLE001
            t = ""
        if t:
            out.append("--- slide %d ---\n%s" % (i, re.sub(r"\n{3,}", "\n\n", t)))
        if sum(len(x) for x in out) > cap:
            out.append("[truncated]")
            break
    return "\n\n".join(out) or "[no extractable text — likely a scanned or image-only deck]"


_MONTHDAY = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})\b")


def module_covers(module: str, day: dt.date) -> bool:
    """True if a module name like 'Week 1 - Sept 8 - Sept 13' spans this date."""
    found = []
    for mon, dd in _MONTHDAY.findall(module or ""):
        m = mon[:3].lower()
        if m in sl.MONTHS:
            try:
                found.append(dt.date(day.year, sl.MONTHS.index(m) + 1, int(dd)))
            except ValueError:
                pass
    if len(found) < 2:
        return False
    return min(found) <= day <= max(found)


_WEEKISH = re.compile(r"\b(week|unit|lecture|class)\b", re.I)
_SLIDEISH = re.compile(r"\b(lecture|slide|slides|chapter|handout|notes|deck)\b", re.I)


def material_fallback(slug: str, day: dt.date, materials: dict) -> list[tuple[str, str]]:
    """For courses that name decks by chapter rather than by lecture number.

    Deliberately conservative: the module must look like a weekly module AND
    span this date, and the file itself must look like teaching material.
    Without both, a course-admin PDF (a WileyPLUS signup guide, say) gets
    picked up and summarised as though it were a lecture.
    """
    out = []
    for rec in (materials.get(slug) or {}).values():
        module = rec.get("module", "")
        if not _WEEKISH.search(module) or not module_covers(module, day):
            continue
        if not _SLIDEISH.search(rec.get("title", "")):
            continue
        out.append((rec.get("title", ""), rec.get("path", "")))
    return sorted(out)


def pending(cfg: dict, include: list[str] | None = None,
            with_slides: bool = False) -> list[dict]:
    """Lectures needing notes. `include` forces specific notes in regardless of
    how much is already written — for lectures you started but could not finish.

    `with_slides` drops the ones whose decks have not been posted yet. They are
    not lost: nothing here is remembered, so the run after the slides land the
    lecture turns up again on its own and gets written up then.
    """
    include = [x.lower() for x in (include or [])]
    index = load(ln.INDEX_FILE, {})
    materials = load(ln.MATERIALS_STATE, {})
    today = dt.date.today()
    out = []
    for slug, days in index.items():
        if not cfg.get("enabled", {}).get(slug, False):
            continue
        folder, _ = cs.find_folder([slug])
        if folder is None:
            continue
        for iso, rec in days.items():
            day = dt.datetime.strptime(iso, "%Y-%m-%d").date()
            if (today - day).days < cfg.get("min_age_days", 2):
                continue
            note = folder / ("%s.md" % rec["note"])
            if not note.exists():
                continue
            text = note.read_text(encoding="utf-8")
            forced = rec["note"].lower() in include
            if not forced:
                if own_words(text) >= cfg.get("min_words_to_skip", 40):
                    continue
                if SUM_START in text:
                    continue                 # already summarised
            mats = ln.material_for(slug, day, rec["n"], materials)
            if not mats:
                mats = material_fallback(slug, day, materials)
            if with_slides and not mats:
                continue
            out.append({"slug": slug, "date": iso, "n": rec["n"], "note": rec["note"],
                        "path": note, "folder": folder, "materials": mats,
                        "existing": strip_blocks(text).strip()})
    return sorted(out, key=lambda x: (x["slug"], x["date"]))


def write_briefing(items: list[dict], cfg: dict) -> None:
    STAGE.mkdir(parents=True, exist_ok=True)
    STAGED.mkdir(parents=True, exist_ok=True)
    L = ["# Lecture summary briefing",
         "",
         "Generated %s. %d lecture(s) need notes." % (
             dt.datetime.now(cs.TZ).strftime("%Y-%m-%d %H:%M"), len(items)),
         "",
         "## What to do",
         "",
         "For each lecture below, create a directory under `summaries/staged/`",
         "named exactly as the lecture note, and put inside it:",
         "",
         "- `_summary.md` — the lecture write-up. Narrative, following the flow of",
         "  the slides. Link concepts as `[[Topic Name]]` inline. Cite slide numbers",
         "  for anything worth verifying, e.g. *(slides 12-14)*. Do not invent",
         "  material that is not in the slides; if the deck is thin on something,",
         "  say so rather than filling the gap.",
         "- One file per concept, named `<Topic Name>.md`, matching the style shown",
         "  below. Only create a topic if the slides actually support a standalone",
         "  note — three or four per lecture is usually right, not twelve.",
         "",
         "Existing topic notes are never overwritten. If a topic already exists in",
         "the vault it will simply be linked, so still reference it as `[[Name]]`.",
         "",
         "## One concept, one file — across every course",
         "",
         "Before naming a new topic, search the whole vault for it, not just this",
         "course's folder. The same idea turns up in several courses under different",
         "names, and the vault must hold exactly one note for it.",
         "",
         "- **Already there under any name?** Do not create a file. Reference it as",
         "  `[[Existing Name]]`, and if this lecture adds something, put the addition",
         "  in a `### Cross-course` section appended to that existing note.",
         "- **Related but genuinely distinct?** Create it, and link *both ways* — the",
         "  new note points at the old one, and the old one gets a `### Cross-course`",
         "  line pointing back. A one-way link is not enough.",
         "- Say plainly how the two framings line up, e.g. a statistics *response",
         "  variable* is a machine-learning *label*. That mapping is the useful part.",
         "",
         "Then run: `./summarize_lectures.py --file`",
         "",
         "## House style for topic notes",
         ""]
    examples = [p for p in (cs.VAULT / rel for rel in
                            (cfg.get("style_examples") or STYLE_EXAMPLES))
                if p.exists()]
    if examples:
        L += ["Match these notes — copy their shape, their density of",
              "cross-linking, and their tone, not their subject matter.", ""]
        for p in examples:
            L += ["### Example: `%s`" % p.name, "", "```markdown",
                  p.read_text(encoding="utf-8").strip(), "```", ""]
    else:
        L += ["No example notes are configured, so aim for this shape: tags on the",
              "first line, a one-line definition that relates the concept to a",
              "neighbouring one, a `### Core rule` holding the formula or the",
              "decisive detail, then Strengths and Weaknesses, then a",
              "`### Contrast with [[Other]]` section. Link related concepts as",
              "`[[Name]]` throughout. Keep it terse.",
              "",
              "Point `style_examples` in summarize-config.json at two of your own",
              "notes and they will be shown here instead.", ""]

    L += ["---", "", "## Lectures needing notes", ""]
    for it in items:
        L += ["### %s — %s" % (it["note"], it["date"]),
              "",
              "- Course: **%s**" % it["slug"],
              "- Note file: `%s`" % show(it["path"]),
              "- Staging directory: `summaries/staged/%s/`" % it["note"],
              ""]
        if it["existing"]:
            L += ["What the student already wrote (do not repeat or contradict it):",
                  "", "```markdown", it["existing"], "```", ""]
        if not it["materials"]:
            L += ["**No slides matched this lecture.** Skip it — do not write a",
                  "summary from nothing.", ""]
            continue
        for title, rel in it["materials"]:
            L += ["#### Slides: %s" % title, "", "```",
                  extract(cs.ROOT / rel, cfg.get("max_chars_per_deck", 60000)),
                  "```", ""]
    BRIEFING.write_text("\n".join(L), encoding="utf-8")


def install(dry: bool) -> tuple[int, int, list[str]]:
    index = load(ln.INDEX_FILE, {})
    note_to_slug = {r["note"]: s for s, days in index.items() for r in days.values()}
    summaries, topics, skipped = 0, 0, []
    if not STAGED.exists():
        return 0, 0, []
    for d in sorted(STAGED.iterdir()):
        if not d.is_dir():
            continue
        slug = note_to_slug.get(d.name)
        if slug is None:
            skipped.append("%s (no matching lecture note)" % d.name)
            continue
        folder, _ = cs.find_folder([slug])
        note = folder / ("%s.md" % d.name)
        if not note.exists():
            skipped.append("%s (note file missing)" % d.name)
            continue

        summary = d / "_summary.md"
        if summary.exists():
            block = "\n".join([
                SUM_START,
                "> [!abstract] Generated from the lecture slides",
                "> Written by an assistant because this lecture had no notes."
                " Verify against the deck before relying on it.",
                "",
                summary.read_text(encoding="utf-8").strip(),
                SUM_END])
            text = note.read_text(encoding="utf-8")
            if SUM_START in text and SUM_END in text:
                pre, rest = text.split(SUM_START, 1)
                _, post = rest.split(SUM_END, 1)
                new = pre + block + post
            else:
                new = text.rstrip("\n") + "\n\n" + block + "\n"
            if not dry:
                note.write_text(new, encoding="utf-8")
            summaries += 1

        for topic in sorted(d.glob("*.md")):
            if topic.name == "_summary.md":
                continue
            dest = folder / topic.name
            if dest.exists():
                skipped.append("%s (topic already exists — kept yours)" % topic.stem)
                continue
            if not dry:
                dest.write_text(topic.read_text(encoding="utf-8"), encoding="utf-8")
            topics += 1
    return summaries, topics, skipped


def main() -> int:
    ap = argparse.ArgumentParser(description="Summarise lectures you did not take notes for.")
    ap.add_argument("--brief", action="store_true", help="find gaps and write the briefing")
    ap.add_argument("--file", action="store_true", help="install what was staged")
    ap.add_argument("--list", action="store_true", help="just show what is missing notes")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--include", action="append", metavar="NOTE",
                    help="force a lecture in even if it already has notes, "
                         "e.g. --include 'ML380 Lecture 1'")
    ap.add_argument("--with-slides", action="store_true",
                    help="skip lectures whose slides are not posted yet")
    ap.add_argument("--max", type=int, metavar="N",
                    help="brief at most N lectures, oldest first")
    args = ap.parse_args()

    cfg = load(CONFIG, {})
    if args.file:
        s, t, skipped = install(args.dry_run)
        print("filed %d summary/summaries and %d topic note(s)%s"
              % (s, t, "  (dry run)" if args.dry_run else ""))
        for m in skipped:
            print("  skipped: %s" % m)
        return 0

    items = pending(cfg, args.include, with_slides=args.with_slides)
    if args.max:
        items = sorted(items, key=lambda x: x["date"])[:args.max]
    if not items:
        print("Every eligible lecture already has notes. Nothing to do.")
        return 0
    print("%d lecture(s) without notes:" % len(items))
    for it in items:
        print("  %-22s %s  %s" % (it["note"], it["date"],
                                  "%d deck(s)" % len(it["materials"])
                                  if it["materials"] else "NO SLIDES"))
    if args.list:
        return 0
    if args.brief and not args.dry_run:
        write_briefing(items, cfg)
        print("\nwrote %s" % show(BRIEFING))
        print("next: in Claude Code, say  \"follow summaries/BRIEFING.md\"")
    return 0


if __name__ == "__main__":
    sys.exit(main())
