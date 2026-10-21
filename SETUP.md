# Setup guide

Start to finish, about ten minutes. If you'd rather have an AI do it with you, paste [SETUP-PROMPT.md](SETUP-PROMPT.md) into Claude Code, Codex, or any assistant that can see your folders.

---

## Before you start

- **macOS**, with Python 3.9 or newer. Check: `python3 --version`
- **A Canvas account** at a school running Canvas (the URL looks like `canvas.yourschool.edu` or `yourschool.instructure.com`).
- **Somewhere for your notes.** An existing Obsidian vault, or just an empty folder — you can install Obsidian afterwards and point it at the folder.

Nothing to `pip install`. The only outside tool is `curl`, which macOS already has.

Two optional extras, only if you want slide summaries:

```bash
brew install poppler tesseract   # PDF text + OCR for scanned decks
pip3 install pypdf python-pptx   # better PDF and PowerPoint reading
```

---

## Step 1 — Get the code

```bash
git clone https://github.com/ertrldmrhn/canvas-obsidian-sync.git
cd canvas-obsidian-sync
```

Put it anywhere you like. It keeps its own state next to the scripts and doesn't need to live near your vault.

## Step 2 — Get a Canvas API token

1. Open Canvas and go to **Account → Settings**.
2. Scroll to **Approved Integrations** and click **+ New Access Token**.
3. Purpose: anything (`obsidian sync`). **Set an expiry date** — a semester's length is sensible.
4. Click **Generate Token** and copy it. **Canvas shows it exactly once.**

If you lose it, delete that token in Canvas and make a new one.

> **About the token.** It's a password to your Canvas account. `setup.py` writes it to `~/.canvas-token` with `600` permissions, so only your user can read it. It's in `.gitignore`, never printed, never logged, and only ever sent to your own school's Canvas over HTTPS. Don't paste it into a chat, an issue, or a screenshot.

## Step 3 — Run setup

```bash
./setup.py
```

It walks through:

1. **Canvas URL** — the domain you see when Canvas is open.
2. **Token** — pasted hidden, then immediately verified against Canvas. If it can't sign in, you'll know now rather than in a week.
3. **Which courses** — it lists everything you're enrolled in and asks for text common to this term's course codes (`FA26`, `2026FA`, whatever your school uses) so last semester's courses are skipped. Blank takes everything active.
4. **Paths** — your vault, and where downloaded files should go.
5. **Folders and configs** — creates a folder and a starter `COURSE BASE` note per course, and writes every config file.
6. **Scheduling** — installs the LaunchAgent. Default 5am and 5pm; pick your own hours.
7. **First run** — offers to run the whole thing immediately.

Safe to re-run any time. Your previous answers come back as defaults and your notes are never touched.

## Step 4 — Fill in your class schedule

**This is the one step setup can't do for you.** Canvas doesn't publish meeting times, so they have to be typed in once. Open `class-schedule.json`:

```json
"courses": {
  "NET210": {
    "title": "A Networked World",
    "meetings": [
      {
        "kind": "Lecture",
        "days": ["Tue", "Thu"],
        "start": "11:30",
        "end": "12:45",
        "location": "Science Hall 304"
      }
    ],
    "no_class": [],
    "events": [
      { "date": "2026-10-13", "label": "EXAM 1 (in class)" }
    ]
  }
}
```

Copy the days, times, and rooms from your registrar (SPIRE, Student Center, whatever yours is called). Times are 24-hour. Days are `Mon Tue Wed Thu Fri`.

While you're in there:

- **`term`** — first and last day of classes.
- **`no_class`** at the top level — university-wide closures, from the academic calendar.
- **`day_override`** — days your campus runs a different weekday's schedule (`{"2026-11-24": "Wed"}`).
- **`events`** per course — exams and anything else with a fixed date.
- **`recurring`** per course — a due item Canvas never creates, like a weekly quiz handed in elsewhere. Needs `start`, `end`, `weekday`, `time`.
- **`asynchronous: true`** for a course with no meetings, so it stops asking you for meeting times.

See [class-schedule.example.json](class-schedule.example.json) for every field with comments.

## Step 5 — Check it worked

```bash
./morning.sh force
```

Then open your vault. You should have:

- `Course Dashboard.md` — everything due in the next three weeks
- `Sync Checklist.md` — the run, ticked off, plus everything still owed
- `Daily Notes/<today>.md` — today's note
- One folder per course, each with a `COURSE BASE` note
- Your downloads root filling up with `lectures/`, `assignments/`, and the rest

If a course says *"no vault folder found"*, map it in `canvas-sync-config.json`:

```json
"folders": { "ML380": "ML380 Machine Learning" }
```

## Step 6 — Point Obsidian at it

If the vault folder is new, install [Obsidian](https://obsidian.md), choose **Open folder as vault**, and pick it.

Then **Settings → Daily notes**:

- *New file location* → your daily-notes folder (`Daily Notes`)
- *Date format* → `YYYY-MM-DD`

Without this, Obsidian's own daily-note button creates a second, empty note beside the real one.

---

## Optional — notes for lectures you missed

Off until you turn it on, one course at a time.

> **Read your syllabus first.** Some courses prohibit putting course materials into a generative AI prompt, and that is literally what this does. Every course ships disabled so the decision stays yours.

In `summarize-config.json`:

```json
"enabled": { "ML380": true, "STAT150": false },
"style_examples": ["AI340 Artificial Intelligence/A*.md"],
"auto": {
  "enabled": true,
  "agent": "claude",
  "max_per_run": 3
}
```

- **`enabled`** — per course, your call.
- **`style_examples`** — two of your own notes, vault-relative. The agent is shown these and told to copy their shape, not their subject. Leave empty and it follows a written description instead.
- **`auto.agent`** — `"claude"` for Claude Code, `"codex"` for Codex CLI, or `"custom"` with your own `command`.

Try it once by hand before trusting it to the morning job:

```bash
./auto_notes.py --dry-run     # shows the exact command it would run
./auto_notes.py --max 1       # actually do one lecture
```

The agent only ever sees this directory. It reads `summaries/BRIEFING.md`, writes into `summaries/staged/`, and `--file` is the only thing that copies into your vault. It gets no shell.

---

## When something looks wrong

**Where to look first:** `canvas-sync.log` next to the scripts, and `Sync Checklist.md` in your vault. Between them they say what ran, what changed, and what's still owed.

| Symptom | Cause and fix |
|---|---|
| `No Canvas token found` | Re-run `./setup.py`, or write the token to `~/.canvas-token`. |
| `401` or `Invalid access token` | The token expired or was deleted. Make a new one in Canvas and re-run setup. |
| `Canvas unreachable` | Usually no network yet. The run exits quietly and the next tick retries. |
| `no vault folder found` | Map the slug in `canvas-sync-config.json` → `folders`. |
| Daily note lists no classes | `meetings` is still empty in `class-schedule.json`. |
| A course keeps asking for meeting times | Add `"asynchronous": true` to it. |
| Slides not downloading | `./download_materials.py --dry-run`. If a file is locked by the instructor it appears on the checklist and retries by itself. |
| Files landing in the wrong folder | Adjust `materials-config.json` → `categories`, then `./download_materials.py --refile`. |
| Everything reported "new" on run one | Expected — that run sets the baseline. |
| It didn't run this morning | `tail canvas-sync.log`. Asleep is fine (the next tick catches up); powered off can't be helped. |
| A `.ppt` or `.doc` won't summarize | Those legacy formats can't be read. The checklist flags them; ask for a PDF. |
| An item will never resolve | Tick its checkbox in `Sync Checklist.md` by hand and it retires. Un-tick to bring it back. |

**Turning the schedule off:**

```bash
launchctl unload ~/Library/LaunchAgents/com.<you>.canvas-sync.plist
```

**Starting over without losing notes:** delete the dotfiles next to the scripts (`.canvas-sync-state.json`, `.materials-state.json`, `.lectures-index.json`, `.checklist.json`, `.followups.json`). The next run rebuilds its baseline. Your notes are untouched — everything handwritten lives outside the managed blocks.

---

## What's safe to edit

| | |
|---|---|
| **Yours, always** | Anything outside the `<!-- ... -->` marker pairs. Your `## Notes` sections, your own topic notes, anything you add to a course base. |
| **Rewritten every run** | Anything between a `<!-- name:start -->` and `<!-- name:end -->` pair. Edits there get overwritten — move them outside the markers to keep them. |
| **Safe to rename** | Lecture notes. `ML380 Lecture 3` keeps being tracked as `ML380 Lecture 3 – Heuristic Search`. |
| **Don't hand-edit** | The dotfiles. They're state, not configuration. |
