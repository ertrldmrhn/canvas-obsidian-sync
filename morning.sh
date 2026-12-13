#!/bin/zsh
# Canvas -> Obsidian, twice a day: sync, download material, build lecture notes,
# write up missed lectures, write the daily note, update the checklist.
#
# The LaunchAgent fires on a calendar schedule AND every few minutes, because a
# closed laptop is asleep at the scheduled hour and launchd will not wake it.
# The guard below makes each half of the day run exactly once, at the first
# opportunity after its target hour.
#
#   ./morning.sh          respect the guard
#   ./morning.sh force    run regardless (manual use)
set -u
HERE="${0:A:h}"
cd "$HERE" || exit 1
PY=/usr/bin/python3
STAMP="$HERE/.last-run"
STEPS="$HERE/.run-steps"

MORNING_HOUR=${CANVAS_MORNING_HOUR:-5}
EVENING_HOUR=${CANVAS_EVENING_HOUR:-17}

if [ "${1:-}" != "force" ]; then
  TODAY=$(date +%Y-%m-%d)
  HOUR=$(date +%H)
  if [ "$HOUR" -ge "$EVENING_HOUR" ]; then SLOT=evening
  elif [ "$HOUR" -ge "$MORNING_HOUR" ]; then SLOT=morning
  else exit 0; fi                                  # too early: nothing due yet
  grep -qx "$TODAY $SLOT" "$STAMP" 2>/dev/null && exit 0   # already done
fi

# A run triggered just after wake often beats WiFi to the punch. Wait briefly
# for DNS rather than burning this slot on a resolver error.
CANVAS_HOST=$($PY -c "import json,sys;from urllib.parse import urlparse;\
print(urlparse(json.load(open('settings.json')).get('canvas_host','')).hostname or '')" 2>/dev/null)
if [ -n "$CANVAS_HOST" ]; then
  for i in 1 2 3 4 5 6; do
    /usr/bin/dscacheutil -q host -a name "$CANVAS_HOST" 2>/dev/null | grep -q ip_address && break
    sleep 10
  done
fi

# One run at a time. The ticks fire every few minutes, and a catch-up run after
# an outage downloads for far longer than that, so without this a second
# pipeline starts on top of the first: two downloaders race and the same new
# file lands twice, the second copy renamed .v1 as if it had been revised.
# "force" does not claim the slot, which made a manual run collide too.
LOCK="$HERE/.run-lock"
if ! mkdir "$LOCK" 2>/dev/null; then
  if [ -n "$(find "$LOCK" -maxdepth 0 -mmin +60 2>/dev/null)" ]; then
    rmdir "$LOCK" 2>/dev/null || true          # abandoned by a killed run
    mkdir "$LOCK" 2>/dev/null || exit 0
  else
    exit 0                                     # a run is already going
  fi
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT INT TERM

: > "$STEPS"            # checklist.py reads this back as the run checklist
step() { echo "$1 $2" >> "$STEPS"; }

$PY canvas_sync.py --quiet;        sync_status=$?
step sync $sync_status

# exit 2 means Canvas was unreachable: stay offline, leave the slot unclaimed,
# and let the next tick retry instead of logging a scary failure
if [ $sync_status -eq 2 ]; then
  echo "$(date '+%Y-%m-%d %H:%M')  offline, will retry" >> canvas-sync.log
  $PY checklist.py --quiet
  exit 0
fi

$PY download_materials.py --quiet; dl_status=$?
step download $dl_status
$PY lecture_notes.py --quiet;      lec_status=$?
step lectures $lec_status
$PY followups.py --quiet;          fu_status=$?
step followups $fu_status
# writes up lectures you missed, but only those whose slides have landed.
# never fatal: a bad morning for this should not cost you the daily note.
$PY auto_notes.py --quiet;         auto_status=$?
step autonotes $auto_status
$PY daily_note.py --quiet;         note_status=$?
step note $note_status
# last, so it can tick off every step above it
$PY checklist.py --quiet;          chk_status=$?

if [ $sync_status -ne 0 ] || [ $dl_status -ne 0 ] || [ $lec_status -ne 0 ] \
   || [ $note_status -ne 0 ] || [ $fu_status -ne 0 ] || [ $chk_status -ne 0 ]; then
  echo "$(date '+%Y-%m-%d %H:%M')  FAILED sync=$sync_status dl=$dl_status lec=$lec_status note=$note_status fu=$fu_status chk=$chk_status auto=$auto_status" \
    >> canvas-sync.log
  exit 1
fi

if [ "${1:-}" != "force" ]; then
  echo "$TODAY $SLOT" >> "$STAMP"
  tail -40 "$STAMP" > "$STAMP.tmp" && mv "$STAMP.tmp" "$STAMP"
fi
exit 0
