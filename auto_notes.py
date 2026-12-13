#!/usr/bin/env python3
"""
Hand the lecture-summary briefing to a coding agent and file what comes back.

summarize_lectures.py already does the two halves that need care: it works out
which lectures are missing notes, pulls the text out of their slides, and files
the result without ever touching a word you wrote yourself. The only manual step
left was typing "follow summaries/BRIEFING.md" into a session. This does that
step unattended, so the morning job can write up a lecture you missed.

Works with Claude Code or Codex — set auto.agent in summarize-config.json.
Either way the agent gets one non-interactive prompt and permission to write
inside this directory only. auto.command drives anything neither preset covers.

A lecture whose slides are not posted yet is skipped, never generated from
nothing. It is not forgotten either: the pending list is rebuilt from scratch on
every run, so the morning after a professor uploads a late deck, that lecture
turns up and gets written up then.

    ./auto_notes.py             brief, run Claude Code, file the result
    ./auto_notes.py --dry-run   brief only, and print the command it would run
    ./auto_notes.py --max 1     override the per-run cap

Configured under "auto" in summarize-config.json. This spends your agent's
usage every time it runs, which is why the cap is small by default.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import canvas_sync as cs             # noqa: E402
import summarize_lectures as smz     # noqa: E402

# The agent is confined to the staging tree: it reads the briefing and writes
# staged notes there, and install() is the only thing that copies into the
# vault. So a wrong turn cannot touch your notes.
AGENT_ROOT = smz.STAGE.parent
BRIEF_REL = smz.BRIEFING.relative_to(AGENT_ROOT).as_posix()
STAGED_REL = smz.STAGED.relative_to(AGENT_ROOT).as_posix()

PROMPT = ("Read %s and follow its instructions exactly. "
          "Write the files it asks for under %s/. "
          "Do not change anything else, and do not run any commands."
          % (BRIEF_REL, STAGED_REL))

# Which coding agent writes the notes. Both are driven the same way: one
# non-interactive prompt, permission to write inside this directory, nothing
# else. Pick yours with auto.agent in summarize-config.json, or set
# auto.command to drive something neither preset covers.
#
# {bin}, {prompt} and {root} are substituted. Anything in a preset can be
# overridden without touching this file.
AGENTS: dict[str, dict] = {
    "claude": {
        # Read/Write/Edit/Glob/Grep and no Bash: a wrong turn cannot reach the
        # vault, the sync state, or the network.
        "command": ["{bin}", "-p", "{prompt}",
                    "--permission-mode", "acceptEdits",
                    "--allowedTools", "Read", "Write", "Edit", "Glob", "Grep",
                    "--add-dir", "{root}"],
        "model_flag": "--model",
        "names": ["claude"],
        # Not claude-code-vm/*/claude: that is the desktop app's Linux payload
        # for its own VM. It carries the executable bit and a fresh mtime, so
        # nothing but running it reveals that it cannot run on this machine.
        "bundled": [
            Path.home() / ".claude/local/claude",
            Path.home() / ".vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude",
        ],
    },
    "codex": {
        # workspace-write keeps it inside --cd, and exec is the one-shot form.
        "command": ["{bin}", "exec", "--cd", "{root}",
                    "--sandbox", "workspace-write", "{prompt}"],
        "model_flag": "--model",
        "names": ["codex"],
        "bundled": [
            Path.home() / ".local/bin/codex",
            Path.home() / ".codex/bin/codex",
            Path("/opt/homebrew/bin/codex"),
            Path("/usr/local/bin/codex"),
        ],
    },
}


def runnable(p: Path) -> bool:
    """Does this binary actually run here? Being executable is not enough —
    a file can carry the bit and still be built for another platform."""
    try:
        return subprocess.run([str(p), "--version"], capture_output=True,
                              timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def find_binary(spec: dict, configured: str = "") -> Path | None:
    """The agent's binary: configured, then on PATH, then a known install spot."""
    if configured:
        p = Path(configured).expanduser()
        return p if p.exists() else None
    for name in spec.get("names", []):
        found = shutil.which(name)
        if found:
            return Path(found)
    hits: list[Path] = []
    for pattern in spec.get("bundled", []):
        if "*" in str(pattern):
            root = Path(str(pattern).split("*")[0]).parent
            hits += root.glob(str(pattern.relative_to(root)))
        elif pattern.exists():
            hits.append(pattern)
    # Newest by mtime, not by name: version strings sort badly once a component
    # reaches double digits (2.1.100 would lose to 2.1.99). Then prove it runs,
    # newest first, so a broken newest candidate falls through to an older one.
    hits = sorted((h for h in hits if h.exists()),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    for h in hits:
        if runnable(h):
            return h
    return None


def build_command(auto: dict) -> tuple[list[str], str] | tuple[None, str]:
    """The argv to run, or (None, why not).

    {bin} is the discovered CLI, {prompt} the one-shot instruction, {root} the
    directory the agent is allowed to write in.
    """
    name = (auto.get("agent") or "claude").lower()
    custom = auto.get("command") or []
    spec = AGENTS.get(name)
    if spec is None and not custom:
        return None, ("unknown agent %r — use one of %s, or set auto.command"
                      % (name, ", ".join(sorted(AGENTS))))
    spec = spec or {}
    template = custom or spec["command"]

    binary = ""
    if any("{bin}" in part for part in template):
        found = find_binary(spec, auto.get("bin", ""))
        if found is None:
            return None, ("%s CLI not found — install it, or set auto.bin "
                          "in summarize-config.json" % name)
        binary = str(found)

    argv = [part.format(bin=binary, prompt=PROMPT, root=str(AGENT_ROOT))
            for part in template]
    if auto.get("model") and spec.get("model_flag"):
        argv = argv[:1] + [spec["model_flag"], auto["model"]] + argv[1:]
    return argv, binary or argv[0]


def run_agent(argv: list[str], timeout: int) -> tuple[bool, str]:
    env = dict(os.environ)
    # launchd hands the job a near-empty PATH; these CLIs shell out to git,
    # node and friends.
    env["PATH"] = env.get("PATH", "") + ":/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
    try:
        proc = subprocess.run(argv, cwd=str(AGENT_ROOT), env=env, timeout=timeout,
                              capture_output=True, text=True)
    except subprocess.TimeoutExpired:
        return False, "gave up after %d seconds" % timeout
    except OSError as e:
        return False, str(e)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().split("\n")[-1][:200]
        return False, "exit %d: %s" % (proc.returncode, tail or "no output")
    return True, (proc.stdout or "").strip()


def staged_notes() -> set[str]:
    if not smz.STAGED.is_dir():
        return set()
    return {d.name for d in smz.STAGED.iterdir() if d.is_dir()}


def main() -> int:
    ap = argparse.ArgumentParser(description="Write up missed lectures unattended.")
    ap.add_argument("--dry-run", action="store_true",
                    help="write the briefing and show the command, run nothing")
    ap.add_argument("--max", type=int, help="override auto.max_per_run")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    cfg = smz.load(smz.CONFIG, {})
    auto = cfg.get("auto", {})
    if not auto.get("enabled") and not args.dry_run:
        if not args.quiet:
            print("auto note-taking is off (summarize-config.json -> auto.enabled)")
        return 0

    cap = args.max or int(auto.get("max_per_run", 3))
    items = smz.pending(cfg, with_slides=True)
    items = sorted(items, key=lambda x: x["date"])[:cap]
    if not items:
        if not args.quiet:
            print("No lecture is missing notes. Nothing to write.")
        return 0

    argv, why = build_command(auto)
    if argv is None:
        print(why, file=sys.stderr)
        cs.log_activity(["auto notes — **skipped**: %s" % why], dt.datetime.now(cs.TZ))
        return 1

    smz.write_briefing(items, cfg)
    names = [it["note"] for it in items]
    if not args.quiet:
        print("briefed %d lecture(s): %s" % (len(names), ", ".join(names)))

    if args.dry_run:
        shown = ["<prompt>" if a == PROMPT else a for a in argv]
        print("\nwould run:\n  %s" % " ".join(shlex.quote(a) for a in shown))
        return 0

    before = staged_notes()
    ok, detail = run_agent(argv, int(auto.get("timeout_seconds", 600)))
    now = dt.datetime.now(cs.TZ)
    if not ok:
        print("%s failed: %s" % (auto.get("agent") or "claude", detail),
              file=sys.stderr)
        cs.log_activity(["auto notes — **failed**: %s" % detail], now)
        return 1

    fresh = staged_notes() - before
    if not fresh:
        note = "ran, but staged nothing — check %s" % smz.BRIEFING.name
        print(note, file=sys.stderr)
        cs.log_activity(["auto notes — %s" % note], now)
        return 1

    summaries, topics, skipped = smz.install(dry=False)
    lines = ["auto notes — wrote **%s**" % n for n in sorted(fresh)]
    lines += ["auto notes — filed %d summary/summaries, %d topic note(s)"
              % (summaries, topics)]
    lines += ["auto notes — skipped: %s" % m for m in skipped]
    cs.log_activity(lines, now)
    if not args.quiet:
        print("filed %d summary/summaries and %d topic note(s)" % (summaries, topics))
        for m in skipped:
            print("  skipped: %s" % m)
    return 0


if __name__ == "__main__":
    sys.exit(main())
