I have a folder called `canvas-obsidian-sync` containing Python scripts that sync my
Canvas courses into an Obsidian vault and write me a daily note each morning. I'm on
macOS. Please set it up for me end to end.

Start by reading `README.md` and `SETUP.md` in that folder — between them they explain
every script, every config file, and what to do when something looks wrong. Every config
also ships as a `.example.json` showing the format with comments. Then work through the
steps below. Don't run `setup.py`: it's interactive and expects a human at a terminal. Do
the same work directly instead.

**1. Prerequisites.** Confirm macOS, `/usr/bin/python3`, and `curl`. The core sync needs
no pip packages. Skip `pypdf` / `poppler` / `tesseract` — those are only for the optional
lecture summarizer.

**2. Ask me for these before writing anything.** Don't guess:
- My Canvas URL (e.g. `https://canvas.myschool.edu`)
- My Obsidian vault path. **I must create the vault in Obsidian first** — if I haven't,
  stop and walk me through it (obsidian.md → Create new vault)
- Where downloaded course files should go (a folder outside the vault is fine)
- Text common to this term's course codes, e.g. `FA26`, so past courses are skipped
- What times to run (default 5am and 5pm) and my timezone

**3. My Canvas API token — never ask me to paste it into this chat.** Tell me to create
one in Canvas at Account → Settings → "+ New Access Token", give it an expiry date, then
run this myself in a terminal:

```
printf '%s\n' 'PASTE_TOKEN_HERE' > ~/.canvas-token && chmod 600 ~/.canvas-token
```

Then verify it works *without ever printing it* — e.g. run `canvas_sync.py --dry-run` and
check it reaches Canvas. If it fails, help me debug without displaying the token.

**4. Write `settings.json`** in the package folder:

```json
{
  "canvas_host": "https://canvas.myschool.edu",
  "root": "/absolute/path/to/downloads",
  "vault": "/absolute/path/to/vault",
  "daily_notes_folder": "Daily Notes",
  "timezone": "America/New_York",
  "term": "FA26",
  "dashboard_name": "Course Dashboard",
  "checklist_name": "Sync Checklist",
  "token_files": ["/Users/ME/.canvas-token"]
}
```

Create the vault's daily-notes folder and the downloads root if they don't exist.

**5. Discover my courses and build the folders.** Run `./canvas_sync.py --dry-run` to list
what it finds. For each real course, create a folder in my vault named readably (e.g.
`ML380 Machine Learning`) containing a stub `<SLUG> COURSE BASE.md`. Then write
`canvas-sync-config.json` mapping each course slug to its folder, and put anything that
isn't a real course (training shells, resource sections) in `ignore`:

```json
{ "folders": { "ML380": "ML380 Machine Learning" }, "ignore": ["LRC"] }
```

Also write `materials-config.json` — start from `materials-config.example.json`, with
`folders` mapping each slug to a subfolder under the downloads root.

When naming vault folders from Canvas course titles, strip `/` and `:` first. Some titles
contain them (`P-Intro/C Programming Language`) and you will silently create nested
folders that nothing can find again.

**6. Fill in `class-schedule.json`. This is the step that matters most** — Canvas does not
expose when classes actually meet, and without it the daily note can't list my classes and
won't create lecture notes. Ask me to export my class schedule from my registrar's site
(at my school it's called something like "View My Classes") and save it as a PDF. Read it
and fill in, for each course, the days, start/end times, room, and section kind, plus the
term start and end dates. Ask me if anything is ambiguous. Watch for a course meeting on
days you wouldn't guess from its lecture pattern, and for separate discussion or lab
sections with their own times and rooms.

**7. Install the scheduled job.** Write a LaunchAgent at
`~/Library/LaunchAgents/com.<myusername>.canvas-sync.plist` that runs
`/bin/zsh <package>/morning.sh` with:
- `StartCalendarInterval` at my two chosen hours
- `StartInterval` of `300` and `RunAtLoad` true — **both matter**: launchd can't wake a
  sleeping Mac, so without frequent ticks a closed laptop silently skips the morning run.
  `morning.sh` has a guard so each half of the day still runs only once.
- `EnvironmentVariables` with `CANVAS_MORNING_HOUR` and `CANVAS_EVENING_HOUR` set to those
  hours
- stdout/stderr pointed at log files in the package folder

Then `launchctl load` it.

**8. Run it and verify.** `./morning.sh force`, then show me the generated daily note,
one course base, and the `Sync Checklist` note — that last one lists every pipeline step
ticked off plus anything Canvas still owes me, so it's the fastest way to see whether the
run was healthy. Confirm `.last-run` was written and `canvas-sync.log` has a line.

Note that the pipeline is seven steps, not four: `canvas_sync` → `download_materials` →
`lecture_notes` → `followups` → `auto_notes` → `daily_note` → `checklist`. `morning.sh`
already sequences them; don't call them individually except to debug.

**9. Tell me to fix Obsidian's Daily Notes setting.** In Settings → Daily notes, set
**Date format** to `YYYY-MM-DD` and **New file location** to my daily-notes folder.
Otherwise Obsidian creates its own empty note next to the real one and I get two per day.

**10. Optional, only if I ask:** `course_base.py` drafts course notes from my syllabi, and
`summarize_lectures.py` drafts notes for lectures I missed. Both are two-step and
reviewable — see the README. Leave the summarizer disabled; **some courses ban generative
AI outright, and some syllabi prohibit pasting course materials into a prompt at all**, so
that's my decision to make per course after reading each syllabus.

**Throughout:** these scripts are built to never overwrite anything I write by hand —
generated content lives between `<!-- ... -->` markers. Preserve that property. Don't
commit or share `settings.json`, `~/.canvas-token`, the log, or any dotfile state.
