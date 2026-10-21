# canvas-obsidian-sync

Wake up, open one note, and know your whole day.

This pulls your Canvas courses into an [Obsidian](https://obsidian.md) vault twice a day: what's due, what got posted, what was announced, and what you're missing. It downloads every lecture slide and handout into tidy folders, makes a note for each lecture with its slides linked, and keeps a checklist of everything still owed so nothing quietly goes missing.

It's plain Python 3 and `curl`. **No pip installs, no server, no account** — your Canvas token stays on your machine and is only ever sent to your own school's Canvas.

---

## What you get

**A daily note, every morning** — `2026-10-20.md`:

```markdown
# Tuesday, October 20, 2026
← [[2026-10-19]] · [[2026-10-21]] →

## Today's Classes
- **11:30–12:45** · NET210 Lecture · Science Hall 304 · [[NET210 Lecture 14]]
- **14:30–15:45** · STAT150 Lecture · Marks Building 131 · [[STAT150 Lecture 14]]

## Announcements
- **Midterm 2 moved to Nov 12** NEW · [[NET210 COURSE BASE]] · Mon Oct 19, 4:12 PM

## Due Today
- [ ] 📝 **Weekly quiz** — 11:59 PM · [[NET210 COURSE BASE]] · quiz · *syllabus rule, confirm*

## Newly Posted
- **Homework 4 - Regression** · [[STAT150 COURSE BASE]] → due [[2026-10-27]], Tue 11:59 PM

## Needs Attention
- **ETH100** ETH100 Lecture 12 — slides not posted yet · open 3 days

## Next 7 Days
...
```

**A note for every lecture**, with its slides linked and a place for your own notes. Linked from the daily note and from the course base, so you can reach it from either direction.

**Your course files, sorted** — downloads land in `lectures/`, `assignments/`, `exams/`, `readings/`, `syllabus/`, `resources/`. A handout the professor re-uploads is fetched again and the old copy kept as `.v1`, so a revision never silently overwrites the one you annotated.

**A checklist that closes its own loops** — lectures with no slides yet, material Canvas wouldn't hand over, syllabi not downloaded, notes never written. Every item is re-checked each run and **ticks itself off the moment it lands**, staying visible for a week so you can see it got done.

**Due dates Canvas doesn't know about.** Plenty of professors never create a Canvas assignment: homework is a PDF in a module, the exam is only in the syllabus, the quiz is handed in on Gradescope. Those get picked up from the PDFs, from your schedule file, and from your own course-base tables — so a real deadline doesn't go missing just because Canvas never heard about it.

**Optional: notes written for you.** For lectures you missed, it can read the slides and draft notes in your own style, with each concept getting its own small linked note. Off by default, per course, and it hands the work to **Claude Code or Codex** — your choice.

---

## Install

You need macOS, Python 3.9+, and an Obsidian vault (or just an empty folder — Obsidian can come later).

```bash
git clone https://github.com/ertrldmrhn/canvas-obsidian-sync.git
cd canvas-obsidian-sync
./setup.py
```

`setup.py` asks about ten questions, verifies your Canvas token, finds your courses, creates the folders, writes every config file, installs the twice-daily job, and offers to run it once. It's safe to re-run — it shows your current answers as defaults and never touches notes you've written.

**[→ Full setup guide, with what to do when something looks wrong](SETUP.md)**

Prefer to have an AI set it up with you? Paste [SETUP-PROMPT.md](SETUP-PROMPT.md) into Claude Code, Codex, or any assistant with access to your folders.

### Getting a Canvas token

In Canvas: **Account → Settings → + New Access Token**. Give it a purpose and an expiry date. Copy it once — Canvas won't show it again.

`setup.py` saves it to `~/.canvas-token` with `600` permissions (readable only by you). It is never committed, never logged, and never sent anywhere except your school's Canvas.

---

## How it runs

A macOS LaunchAgent runs `morning.sh` at **5am and 5pm** by default, and every 5 minutes in between. That sounds excessive but isn't: a closed laptop is asleep at 5am and **launchd cannot wake it**, so the frequent ticks let the job catch up at your first wake instead of skipping the day. A guard file makes each half-day run exactly once.

Each run does this, in order:

| Step | What it does |
|---|---|
| `canvas_sync.py` | Assignments, due dates, announcements → course bases + dashboard |
| `download_materials.py` | New files → sorted course folders |
| `lecture_notes.py` | A note per lecture, with its material linked |
| `followups.py` | Re-check everything outstanding, close what resolved |
| `auto_notes.py` | Draft notes for missed lectures *(off by default)* |
| `daily_note.py` | Today's note |
| `checklist.py` | Tick off the run, update the open-items list |

Run it by hand any time:

```bash
./morning.sh force
```

Nothing is fatal. If Canvas is unreachable the run exits quietly and the next tick retries, instead of burning the slot or writing a scary failure into your vault.

---

## Your writing is never touched

Everything generated lives between HTML comment markers:

```markdown
<!-- canvas-sync:start -->
...regenerated on every run...
<!-- canvas-sync:end -->

## Notes
Everything you write out here is yours. It is never read, moved, or rewritten.
```

That's enforced in code, not left to good intentions:

- A topic note that already exists is **linked, never overwritten**.
- Renaming a lecture note is fine — `ML380 Lecture 3` keeps tracking after you rename it to `ML380 Lecture 3 – Heuristic Search` (and won't confuse it with `Lecture 30`).
- Generated text is labelled as generated, inside a callout you can see.
- A downloaded file is never clobbered; revisions become `.v1`, `.v2`.

---

## Configuration

`setup.py` writes all of these. Edit them later by hand whenever you like — each ships as a `.example.json` you can read for the format.

| File | What it holds |
|---|---|
| `settings.json` | Canvas URL, vault path, downloads path, timezone, term filter |
| `class-schedule.json` | Meeting days/times/rooms, closures, exams, recurring due items |
| `canvas-sync-config.json` | Course slug → vault folder name; courses to ignore |
| `materials-config.json` | Where downloads go and how filenames are sorted into categories |
| `summarize-config.json` | Which courses may be summarized, and the unattended-agent settings |
| `coursebase-config.json` | Drafting course bases from syllabi |

**`class-schedule.json` is the one you have to fill in yourself.** Canvas does not expose meeting times, so copy them from your registrar. Without it everything else still works — the daily note just can't list your classes.

---

## Optional: notes for lectures you missed

Two pieces, both off until you turn them on.

**`summarize_lectures.py`** finds lectures whose notes are still empty, extracts the text from their slides (including OCR for scanned decks), and writes a briefing. You hand that to a coding agent, review what comes back, and it files the summary into the lecture note plus one small note per concept.

```bash
./summarize_lectures.py --brief      # find gaps, write summaries/BRIEFING.md
# ...point your agent at it...
./summarize_lectures.py --file       # install what was staged
```

**`auto_notes.py`** does that whole loop unattended, so the morning job can write up a lecture you missed. Set your agent in `summarize-config.json`:

```json
"auto": {
  "enabled": true,
  "agent": "claude",
  "max_per_run": 3,
  "timeout_seconds": 600
}
```

`agent` takes **`"claude"`** (Claude Code), **`"codex"`** (Codex CLI), or **`"custom"`** with your own command:

```json
"agent": "custom",
"command": ["my-agent", "--run", "{prompt}", "--dir", "{root}"]
```

`{bin}`, `{prompt}` and `{root}` are substituted. The CLI is found on your `PATH` automatically, or set `"bin"` to its path.

The agent is confined to this directory — it reads the briefing, writes staged files, and `--file` is the only thing that copies anything into your vault. It gets no shell. A lecture whose slides aren't posted is **skipped, never written from nothing**; the pending list is rebuilt from scratch every run, so the morning after a late deck lands, that lecture gets written up.

> [!IMPORTANT]
> **Check your course's AI policy before enabling it.** Some syllabi prohibit putting course materials into a generative AI prompt, and that is exactly what this does. Every course ships disabled so the decision is yours, per course. It also spends your agent's usage on every run, which is why the cap is small.

---

## Troubleshooting

**"No Canvas token found"** — run `./setup.py`, or put the token in `~/.canvas-token`.

**"no vault folder found" for a course** — map it in `canvas-sync-config.json` under `folders`, e.g. `"ML380": "ML380 Machine Learning"`.

**The daily note says no classes** — fill in `meetings` in `class-schedule.json`. Canvas doesn't publish meeting times.

**Slides aren't downloading** — material gets collected from three places: module File items, files embedded in a Page's body, and files attached to an assignment description. If something's still missing it's usually locked by the instructor, which shows on the checklist and retries automatically. Check with `./download_materials.py --dry-run`.

**It didn't run this morning** — `tail canvas-sync.log`. If your Mac was off (not asleep) nothing can help; if it was asleep the next tick after wake catches up.

**Obsidian creates its own daily note instead of using these** — in Obsidian: Settings → Daily notes, set *New file location* to your daily-notes folder and the date format to `YYYY-MM-DD`.

**Everything looked "new" on the first run** — that's the baseline being established. The second run onward only reports real changes.

---

## What this is not

It doesn't submit anything, doesn't change anything in Canvas, and only ever reads. It's macOS-only as written (the scheduling is a LaunchAgent) — the Python runs anywhere, so swapping in cron or systemd is a small job.

## License

MIT — see [LICENSE](LICENSE).
