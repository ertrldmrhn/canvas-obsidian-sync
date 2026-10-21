#!/usr/bin/env python3
"""
Download newly posted Canvas files into your course folders.

Files are sorted by what they are: lectures/, assignments/, exams/, readings/,
syllabus/, resources/. Sorting is driven by materials-config.json, matched
against the Canvas module-item title first and the module name second.

Material is collected from three places, because professors use all three:
module File items, files embedded in the body of a module Page, and files
attached to an assignment's description.

Already-downloaded files are skipped. A file the professor re-uploads is
fetched again and the old copy is kept alongside it as .v1, .v2, ... so a
revised handout never silently overwrites the one you annotated.

Usage:
    ./download_materials.py --dry-run     # list what would download, with sizes
    ./download_materials.py               # download
    ./download_materials.py --course ML380
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import canvas_sync as cs   # noqa: E402
import datetime as dt   # noqa: E402

CONFIG_FILE = Path(__file__).resolve().parent / "materials-config.json"
STATE_FILE = Path(__file__).resolve().parent / ".materials-state.json"
COVERAGE_FILE = Path(__file__).resolve().parent / ".coverage.json"

BAD_CHARS = re.compile(r'[/\\:\x00-\x1f]')
SPACES = re.compile(r"\s+")


def load(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError:
            pass
    return default


_WORD_CACHE: dict[str, re.Pattern] = {}


def _word(needle: str) -> re.Pattern:
    if needle not in _WORD_CACHE:
        _WORD_CACHE[needle] = re.compile(r"\b%s\b" % re.escape(needle), re.I)
    return _WORD_CACHE[needle]


def categorise(title: str, module: str, cfg: dict) -> str:
    """Whole-word match on the item title first, then the module name.

    Order in the config decides ties, so "Lecture 21: Final Project" is a
    lecture rather than an exam or an assignment.
    """
    cats = cfg.get("categories", {})
    for haystack in (title, module):
        for name in cfg.get("order", []):
            for n in cats.get(name) or []:
                if _word(n).search(haystack):
                    return name
    return "resources"


def safe_name(base: str, ext: str) -> str:
    # Canvas titles often already carry the extension ("Unit 1 Lessons.pdf")
    if ext and base.lower().endswith(ext.lower()):
        base = base[: -len(ext)]
    base = BAD_CHARS.sub("-", base)
    base = SPACES.sub(" ", base).strip(" .-")
    base = base[:120].rstrip(" .-")
    return (base or "untitled") + ext


def versioned(path: Path) -> Path:
    """Never clobber: foo.pdf -> foo.v1.pdf -> foo.v2.pdf"""
    if not path.exists():
        return path
    n = 1
    while True:
        cand = path.with_name("%s.v%d%s" % (path.stem, n, path.suffix))
        if not cand.exists():
            return cand
        n += 1


def download(url: str, dest: Path) -> tuple[bool, str]:
    if not url:
        # Canvas returns an empty url for files the instructor has locked.
        return False, "locked by the instructor (no download URL)"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(delete=False, dir=str(dest.parent)) as tmp:
        tmp_path = Path(tmp.name)
    proc = subprocess.run(
        ["curl", "-sSL", "--max-time", "300", "--retry", "2",
         "-o", str(tmp_path), url],
        capture_output=True, text=True,
    )
    if proc.returncode != 0 or tmp_path.stat().st_size == 0:
        tmp_path.unlink(missing_ok=True)
        return False, proc.stderr.strip() or "empty download"
    tmp_path.replace(dest)
    return True, ""


FILE_LINK = re.compile(r"/files/(\d+)")
# Page bodies are full of decorative icons and screenshots. Anything small in
# one of these formats that came out of a body (never a module item) is chrome.
DECORATION = {".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp"}
DECORATION_UNDER_KB = 200


def harvest(cid: int) -> list[tuple[str, str, str, bool]]:
    """Every file id reachable in a course: (file_id, title, context, embedded).

    Module File items are the obvious source, and for a while the only one
    here. But professors also embed handouts inside a Page and attach them to
    an assignment's description, and neither shows up as a module item — that
    material stayed invisible no matter how many times this ran.

    First sighting wins, so a file that is both a module item and embedded in
    a page keeps the module item's title and is not treated as embedded.
    """
    found: dict[str, tuple[str, str, bool]] = {}

    def note(fid, title: str, context: str, embedded: bool = True) -> None:
        found.setdefault(str(fid), (title, context, embedded))

    for m in cs.try_api("/courses/%d/modules" % cid):
        mod = cs.clean(m.get("name"))
        for it in cs.try_api("/courses/%d/modules/%d/items" % (cid, m["id"])):
            title = cs.clean(it.get("title"))
            if it.get("type") == "File":
                note(it.get("content_id"), title, mod, embedded=False)
            elif it.get("type") == "Page" and it.get("page_url"):
                try:
                    page = cs.api("/courses/%d/pages/%s" % (cid, it["page_url"]))[0]
                except cs.ApiError:
                    continue
                for fid in FILE_LINK.findall(page.get("body") or ""):
                    note(fid, "", "%s %s" % (mod, title))

    for a in cs.try_api("/courses/%d/assignments?per_page=100" % cid):
        name = cs.clean(a.get("name"))
        for fid in FILE_LINK.findall(a.get("description") or ""):
            note(fid, "", name)

    return [(fid, title, ctx, emb) for fid, (title, ctx, emb) in found.items()]


def main() -> int:
    ap = argparse.ArgumentParser(description="Download new Canvas files.")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--course", help="limit to one slug, e.g. ML380")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--term", default=cs.TERM_DEFAULT)
    ap.add_argument("--refile", action="store_true",
                    help="re-sort already-downloaded files after changing the config")
    args = ap.parse_args()

    cfg = load(CONFIG_FILE, {})
    if not cfg:
        print("Missing materials-config.json", file=sys.stderr)
        return 2
    state = load(STATE_FILE, {})
    cs.TOKEN = cs.load_token()

    root = cs.ROOT / cfg.get("root", "Coursework")
    cap = float(cfg.get("max_file_mb", 300)) * 1024 * 1024
    use_title = cfg.get("name_from", "title") == "title"

    try:
        courses = cs.discover(args.term)
    except cs.ApiError as e:
        print("Canvas unreachable: %s" % e, file=sys.stderr)
        return 2
    if args.course:
        courses = [c for c in courses if c["slug"].upper() == args.course.upper()]

    if args.refile:
        moved = 0
        for slug, files in state.items():
            folder = cfg.get("folders", {}).get(slug, slug)
            for fid, rec in files.items():
                old = cs.ROOT / rec.get("path", "")
                if not old.exists():
                    continue
                cat = categorise(rec.get("title", ""), rec.get("module", ""), cfg)
                new = root / folder / cat / old.name
                if new == old:
                    continue
                new.parent.mkdir(parents=True, exist_ok=True)
                new = versioned(new)
                old.replace(new)
                rec["path"] = str(new.relative_to(cs.ROOT))
                print("  moved [%s] %s -> %s/" % (slug, old.name, cat))
                moved += 1
        if not args.dry_run:
            STATE_FILE.write_text(json.dumps(state, indent=1, sort_keys=True))
        print("Refiled %d file(s)." % moved)
        return 0

    got, skipped_big, failed, locked, total = [], [], [], [], 0
    # Per-course tally of what Canvas offers versus what is actually on disk.
    # checklist.py reads this instead of walking the API a second time; without
    # it, material that never downloads just stays quietly absent.
    coverage: dict[str, dict] = {}

    for c in courses:
        slug = c["slug"]
        folder = cfg.get("folders", {}).get(slug, slug)
        seen = state.setdefault(slug, {})

        cover = coverage.setdefault(slug, {"have": 0, "missing": []})

        for fid, title, mod_name, embedded in harvest(c["id"]):
            try:
                meta = cs.api("/courses/%d/files/%s" % (c["id"], fid))[0]
            except cs.ApiError:
                continue

            display = meta.get("display_name") or meta.get("filename") or title
            # Files lifted out of a page or an assignment have no item
            # title of their own; fall back to what Canvas calls them.
            title = title or cs.clean(Path(display).stem)
            ext = Path(display).suffix or ""
            # modified_at is the content timestamp. updated_at also moves when
            # Canvas merely touches the record (including on download), which
            # made this re-download the same file forever.
            stamp = meta.get("modified_at") or meta.get("updated_at") or ""
            size = int(meta.get("size") or 0)

            if embedded and ext.lower() in DECORATION \
                    and size < DECORATION_UNDER_KB * 1024:
                continue

            prior = seen.get(fid)
            if prior and prior.get("updated_at") == stamp \
                    and prior.get("size") == size \
                    and (cs.ROOT / prior.get("path", "")).exists():
                cover["have"] += 1
                continue    # already have this exact version

            if size > cap:
                skipped_big.append((slug, title, size))
                cover["missing"].append([title, "over the %.0f MB size cap" % (cap / 1e6)])
                continue

            cat = categorise(title, mod_name, cfg)
            name = safe_name(title if use_title else Path(display).stem, ext)
            dest = versioned(root / folder / cat / name)

            if args.dry_run:
                got.append((slug, cat, dest.name, size))
                total += size
                continue

            if not meta.get("url"):
                # Locked by the instructor: expected, not a failure. Recorded
                # so followups.py re-checks it once it opens up.
                seen[fid] = {"title": title, "module": mod_name, "locked": True}
                locked.append((slug, title))
                cover["missing"].append([title, "locked by the instructor"])
                continue
            ok, err = download(meta.get("url", ""), dest)
            if not ok:
                failed.append((slug, title, err))
                cover["missing"].append([title, "download failed"])
                continue
            seen[fid] = {
                "path": str(dest.relative_to(cs.ROOT)),
                "updated_at": stamp,
                "size": size,
                "title": title,
                "module": mod_name,
            }
            got.append((slug, cat, dest.name, size))
            cover["have"] += 1
            total += size

    if not args.dry_run:
        COVERAGE_FILE.write_text(json.dumps(coverage, indent=1, sort_keys=True))
        STATE_FILE.write_text(json.dumps(state, indent=1, sort_keys=True))
        lines = ["**%s** — downloaded `%s/%s` (%.1f MB)" % (slug, cat, name, size / 1e6)
                 for slug, cat, name, size in got]
        lines += ["**%s** — SKIPPED %s (%.0f MB, over the size cap)" % (slug, title, size / 1e6)
                  for slug, title, size in skipped_big]
        lines += ["**%s** — download FAILED: %s" % (slug, title) for slug, title, _ in failed]
        lines += ["**%s** — locked by instructor, will retry: %s" % (slug, title)
                  for slug, title in locked]
        cs.log_activity(lines, dt.datetime.now(cs.TZ))

    if got:
        print("%s %d file(s), %.1f MB:" % (
            "Would download" if args.dry_run else "Downloaded", len(got), total / 1e6))
        for slug, cat, name, size in got:
            print("  [%s] %s/%s  (%.1f MB)" % (slug, cat, name, size / 1e6))
    elif not args.quiet:
        print("No new material.")

    for slug, title, size in skipped_big:
        print("  SKIPPED (over %.0f MB cap): [%s] %s (%.0f MB)"
              % (cap / 1e6, slug, title, size / 1e6))
    for slug, title, err in failed:
        print("  FAILED: [%s] %s — %s" % (slug, title, err))
    for slug, title in locked:
        print("  locked by instructor (will retry): [%s] %s" % (slug, title))

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
