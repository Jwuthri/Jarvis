#!/bin/bash
# Start the built Jarvis.app three times, as the macOS app workflow does on GitHub's Mac, and keep what it
# shows and logs. The first run shows the capsule alone; the second opens the console at launch; the third,
# "session", runs a session with mouse clicks. Every run uses the test voice (backend fake: no key, no
# model, nothing leaves the Mac), counts the first-launch letter as agreed and lets the capsule and the
# console into screen captures, all as launch arguments, so the app's saved settings are not changed. Each
# run waits for the app's log lines, takes full-screen pictures, quits the app as Quit Jarvis does, and
# checks that the app and its brain exited.
#
# The session run uses the practice audio (no microphone, no speaker: a tone of 3 s, 2 s after the start,
# stands for speech, and the test voice repeats it) and clicks with app/scripts/ui-click.swift, compiled
# here once: the capsule's orb end opens the console and closes it again, the capsule's Start starts the
# session, and once Jarvis has spoken its reply, STOP in the main window stops everything. Each step waits
# for its line in the app's log and takes a picture. The click tool needs the right to use accessibility
# and to post events, which the Mac's privacy settings give or not; it says which, and the run fails
# clearly without them. The session run also needs the app's info-level lines kept, as the workflow does
# with: sudo log config --subsystem dev.jarvis.app --mode "level:info,persist:info"
#
#   app/scripts/launch-check.sh OUT_DIR
#
# OUT_DIR gets, for each run (capsule, console, session): RUN.png (the picture; the session run's pictures
# are session-console.png, session-listening.png, session-speaking.png, session-reply.png and
# session-stopped.png), RUN.log (the app's log, as text), RUN.ndjson (the same log, one JSON object per
# line, for check_launch_log.py), RUN.out (what the app printed), RUN-quit.out (what the quit request
# printed) and RUN-brain.log (the brain's log file as it is after the run: the app starts a new one each
# time it starts the brain). The session run adds session-click-N.out (what the click tool printed for its
# N-th click), and the click tool's build output is ui-click-build.out. A crash report of the app, if macOS
# wrote one, is copied there too.
# It exits 1 when a run went wrong; check_launch_log.py then judges the log.
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BUNDLE="$APP_DIR/build/Jarvis.app"
BINARY="$BUNDLE/Contents/MacOS/Jarvis"
SUBSYSTEM="dev.jarvis.app"
BRAIN_LOG="$HOME/Library/Logs/Jarvis/brain.log"
COMMON=(-JarvisAgreed YES -JarvisBackend fake -JarvisPanelsInCaptures YES)
# Seconds allowed for the panels' lines, for the brain to be ready or to give up, for the quit (the app
# gives its brain up to 15 s to stop), for the app to answer a click, and for the test voice to hear the
# tone and answer it.
SHOWN_LIMIT=60
BRAIN_LIMIT=30
QUIT_LIMIT=40
STEP_LIMIT=20
SPEECH_LIMIT=30
# Time for the panels' first frames to be drawn before the picture, and for the capsule's morph (0.35 s)
# to end before a click or a picture.
SETTLE=2
MORPH_SETTLE=1

[ $# -eq 1 ] || { echo "usage: $0 OUT_DIR" >&2; exit 2; }
OUT="$1"
[ -x "$BINARY" ] || { echo "no app at $BUNDLE: build it first with app/scripts/build-app.sh" >&2; exit 1; }
mkdir -p "$OUT"
CLICK_TOOL="$OUT/ui-click"
FAILED=0
# The run under way: its name, the app's process id, when it started (for log show) and the file its exit
# code goes to.
RUN="" PID="" START="" EXIT_FILE=""
# Set by wait_for_line: the matching line, and its time as the log prints it (YYYY-MM-DD HH:MM:SS.mmm).
SEEN_LINE="" SEEN=""
# The number of clicks so far, and the time just before the last one.
CLICKS=0 CLICKED=""

problem() {
  echo "::error::$1"
  FAILED=1
}

# The app's log since $2 for process $1, every category, with info lines; more arguments go to log show.
app_log() {
  local pid="$1" start="$2"
  shift 2
  log show --start "$start" --info --predicate "subsystem == \"$SUBSYSTEM\" AND processIdentifier == $pid" "$@"
}

# The lines of a compact log on stdin logged after the time $1 (all of them when $1 is empty). Times
# compare as text, since the log prints them with a fixed width.
lines_after() {
  awk -v after="$1" '/^[0-9][0-9][0-9][0-9]-/ && substr($0, 1, 23) > after'
}

# Now, as the log prints times, for lines_after.
now() {
  python3 -I -c 'import datetime; print(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:23])'
}

# Waits until a line of the app's log matches the pattern $3 (grep -E), for at most $4 seconds; with $6,
# only lines logged after that time count. Sets SEEN_LINE and SEEN. Returns 1 when the time is up or the app
# exited first.
wait_for_line() {
  local pid="$1" start="$2" pattern="$3" limit="$4" exit_file="$5" after="${6:-}"
  local deadline=$((SECONDS + limit)) line
  while true; do
    line="$(app_log "$pid" "$start" --style compact | lines_after "$after" | grep -E -m 1 -- "$pattern" || true)"
    [ -z "$line" ] || break
    if [ -f "$exit_file" ]; then
      echo "the app exited (code $(cat "$exit_file")) before its log had a line matching: $pattern"
      return 1
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      echo "no line matching \"$pattern\"${after:+ after $after} within $limit s"
      return 1
    fi
    sleep 1
  done
  SEEN_LINE="$line"
  SEEN="${line:0:23}"
  echo "seen after $((SECONDS - deadline + limit)) s: $pattern"
}

# wait_for_line for the run under way: pattern, limit and, optionally, the time after which lines count.
wait_line() {
  wait_for_line "$PID" "$START" "$1" "$2" "$EXIT_FILE" "${3:-}"
}

# A full-screen picture named $1.png.
picture() {
  screencapture -x "$OUT/$1.png" && echo "picture $1.png" || problem "run $RUN: screencapture failed for $1.png"
}

# The capsule's panel as the click tool takes a rectangle, X,Y,W,H with the origin at the top-left corner
# of the main display, from the last "capsule placed" line (the panel is placed again when its content
# changes). That line gives the panel's frame and its screen's frame in AppKit's points, whose origin is
# the bottom-left corner of the main screen.
capsule_rect() {
  local line
  line="$(app_log "$PID" "$START" --style compact | grep -E "capsule placed at" | tail -n 1 || true)"
  [ -n "$line" ] || { echo "no \"capsule placed\" line in the log"; return 1; }
  local n='([-+0-9.e]+)'
  echo "$line" \
    | sed -E -n "s/.*capsule placed at \\($n, $n, $n x $n\\) on frame \\($n, $n, $n x $n\\).*/\\1 \\2 \\3 \\4 \\5 \\6 \\7 \\8/p" \
    | awk 'NF == 8 && $3 > 0 && $4 > 0 { printf "%g,%g,%g,%g\n", $1, ($6 + $8) - ($2 + $4), $3, $4; found = 1 } END { exit !found }' \
    || { echo "the last \"capsule placed\" line has no frame: $line"; return 1; }
}

# One click with the click tool in the app under way; the arguments go to the tool. Sets CLICKED, the time
# just before the click, for the lines it causes. Its output goes to session-click-N.out and is printed.
# Returns 1 when the tool did not click.
click() {
  CLICKS=$((CLICKS + 1))
  local file="$OUT/session-click-$CLICKS.out" code=0
  echo "click $CLICKS: ui-click --pid $PID $*"
  CLICKED="$(now)"
  "$CLICK_TOOL" --pid "$PID" "$@" > "$file" 2>&1 || code=$?
  cat "$file"
  [ "$code" = 0 ] || { problem "run $RUN: click $CLICKS did not happen: the click tool exited with code $code (session-click-$CLICKS.out)"; return 1; }
}

# The steps of the runs "capsule" and "console": the panels' lines, the brain, then one picture. The
# capsule's words depend on the brain; a brain that does not start is reported, not failed on here.
wait_capsule() {
  wait_line "capsule (not )?shown" "$SHOWN_LIMIT" || problem "run $RUN: the capsule's log never said whether it was shown"
}

wait_brain_and_picture() {
  wait_line "brain (ready on|exited|was killed|printed no address)" "$BRAIN_LIMIT" \
    || echo "::warning::run $RUN: the brain was neither ready nor stopped within $BRAIN_LIMIT s; the picture shows the capsule while it waits"
  sleep "$SETTLE"
  screencapture -x "$OUT/$RUN.png" || problem "run $RUN: screencapture failed"
}

capsule_steps() {
  wait_capsule
  wait_brain_and_picture
}

console_steps() {
  wait_capsule
  wait_line "console (on screen|not placed)" "$SHOWN_LIMIT" || problem "run $RUN: the console's log never said whether it is on screen"
  wait_brain_and_picture
}

# The steps of the run "session". A step that fails ends the steps, since the later ones build on it; the
# app is quit after them in any case.
session_steps() {
  local capsule
  wait_line "capsule (not )?shown" "$SHOWN_LIMIT" || { problem "run session: the capsule's log never said whether it was shown"; return 0; }
  # Nothing of a session works without the brain.
  wait_line "brain (ready on|exited|was killed|printed no address)" "$BRAIN_LIMIT" || { problem "run session: the brain was neither ready nor stopped within $BRAIN_LIMIT s"; return 0; }
  case "$SEEN_LINE" in
    *"brain ready on"*) ;;
    *) problem "run session: the brain is not ready, so no session can start: ${SEEN_LINE:24}"; return 0 ;;
  esac
  # The capsule now reads "Not listening." with Start, and takes the size of that.
  wait_line "capsule content size" "$STEP_LIMIT" "$SEEN" || problem "run session: the capsule took no new size after the brain was ready"
  wait_line "capsule shows: paused" "$STEP_LIMIT" || { problem "run session: the capsule never showed its paused kind"; return 0; }
  sleep "$MORPH_SETTLE"

  echo "-- step: a click on the capsule's orb end opens the console"
  # The capsule's label is what VoiceOver announces, "Jarvis: " and its words; the orb is at its left end,
  # away from the button at its right end.
  capsule="$(capsule_rect)" || { problem "run session: $capsule"; return 0; }
  click --label "Jarvis: " --prefix --edge left --inside "$capsule" || return 0
  wait_line "console on screen: visible true" "$STEP_LIMIT" "$CLICKED" || { problem "run session: the console did not come on screen after the click on the capsule"; return 0; }
  sleep "$MORPH_SETTLE"
  picture session-console

  echo "-- step: a second click on the same place closes it"
  capsule="$(capsule_rect)" || { problem "run session: $capsule"; return 0; }
  click --label "Jarvis: " --prefix --edge left --inside "$capsule" || return 0
  wait_line "console closed:" "$STEP_LIMIT" "$CLICKED" || { problem "run session: the console did not close after the second click on the capsule"; return 0; }
  sleep "$MORPH_SETTLE"

  echo "-- step: the capsule's Start starts a session with the practice audio"
  capsule="$(capsule_rect)" || { problem "run session: $capsule"; return 0; }
  click --label Start --inside "$capsule" || return 0
  wait_line "practice audio: " "$STEP_LIMIT" "$CLICKED" || { problem "run session: the practice audio did not start after the click on Start"; return 0; }
  wait_line "capsule shows: listening" "$STEP_LIMIT" "$CLICKED" || { problem "run session: the capsule did not show listening after the click on Start"; return 0; }
  sleep "$MORPH_SETTLE"
  picture session-listening

  echo "-- step: the test voice hears the tone and repeats it"
  wait_line "capsule shows: speaking" "$SPEECH_LIMIT" "$SEEN" || { problem "run session: the capsule did not show speaking: the test voice did not answer the tone"; return 0; }
  # The reply lasts about 3 s; the log, not this picture, shows that it was spoken.
  picture session-speaking
  wait_line "capsule shows: listening" "$SPEECH_LIMIT" "$SEEN" || { problem "run session: the capsule did not go back to listening after the reply"; return 0; }
  sleep "$MORPH_SETTLE"
  picture session-reply

  echo "-- step: STOP in the main window stops everything"
  # A click in a window of an app that is not in front only brings it forward, so Jarvis comes to the front
  # first, as when the user clicks its Dock icon.
  osascript -e "tell application \"$BUNDLE\" to activate" || { problem "run session: Jarvis could not be brought to the front"; return 0; }
  sleep "$MORPH_SETTLE"
  click --label "Stop everything" || return 0
  wait_line "capsule shows: paused" "$STEP_LIMIT" "$CLICKED" || { problem "run session: the capsule did not show paused after the click on STOP"; return 0; }
  sleep "$MORPH_SETTLE"
  picture session-stopped
}

# One run: $1 names it and $2 is the function of its steps; the other arguments go to the app after the
# common ones. After the steps the app is quit, its exit and its brain's are checked, and its log is kept.
run() {
  RUN="$1"
  local steps="$2"
  shift 2
  local brain_pids asker code
  EXIT_FILE="$OUT/$RUN.exit"
  local pid_file="$OUT/$RUN.pid"
  # Pictures and click outputs of an earlier run into the same folder would be taken for this run's.
  rm -f "$EXIT_FILE" "$pid_file" "$OUT/$RUN.png" "$OUT/$RUN"-*.png "$OUT/$RUN"-click-*.out
  echo "== run \"$RUN\": Jarvis ${COMMON[*]} $*"
  START="$(date '+%Y-%m-%d %H:%M:%S')"
  # The app runs in a subshell that waits for it, so its exit code is kept and its end is seen at once.
  (
    "$BINARY" "${COMMON[@]}" "$@" > "$OUT/$RUN.out" 2>&1 &
    echo $! > "$pid_file"
    status=0
    wait $! || status=$?
    echo "$status" > "$EXIT_FILE"
  ) &
  while [ ! -s "$pid_file" ]; do sleep 0.1; done
  PID="$(cat "$pid_file")"
  echo "process $PID, started $START"

  "$steps"

  # Quit as Quit Jarvis does: the app ends the run, stops its brain and exits. The brain is the app's child.
  brain_pids="$(pgrep -P "$PID" || true)"
  echo "the app's child processes: ${brain_pids:-none}"
  if [ -f "$EXIT_FILE" ]; then
    problem "run $RUN: the app exited before it was asked to quit"
  else
    osascript -e "tell application \"$BUNDLE\" to quit" > "$OUT/$RUN-quit.out" 2>&1 &
    asker=$!
    local deadline=$((SECONDS + QUIT_LIMIT))
    while [ ! -f "$EXIT_FILE" ] && [ "$SECONDS" -lt "$deadline" ]; do sleep 0.5; done
    if kill -0 "$asker" 2> /dev/null; then
      kill "$asker" 2> /dev/null || true
      echo "the quit request was still waiting after $QUIT_LIMIT s; it was stopped"
    fi
    wait "$asker" && echo "the quit request returned" || echo "the quit request failed (code $?)"
    cat "$OUT/$RUN-quit.out"
  fi
  if [ -f "$EXIT_FILE" ]; then
    code="$(cat "$EXIT_FILE")"
    echo "the app exited with code $code"
    [ "$code" = 0 ] || problem "run $RUN: the app exited with code $code"
  else
    problem "run $RUN: the app did not quit within $QUIT_LIMIT s of the quit request; it is killed"
    kill -KILL "$PID" 2> /dev/null || true
    while [ ! -f "$EXIT_FILE" ]; do sleep 0.2; done
  fi
  for child in $brain_pids; do
    if kill -0 "$child" 2> /dev/null; then
      problem "run $RUN: the app's child process $child (the brain) still runs after the app exited; it is killed"
      kill -KILL "$child" 2> /dev/null || true
    fi
  done

  app_log "$PID" "$START" --style ndjson > "$OUT/$RUN.ndjson"
  app_log "$PID" "$START" > "$OUT/$RUN.log"
  echo "-- the app's log (subsystem $SUBSYSTEM, process $PID, since $START)"
  cat "$OUT/$RUN.log"
  if [ -s "$OUT/$RUN.out" ]; then
    echo "-- what the app printed"
    cat "$OUT/$RUN.out"
  fi
  if [ -f "$BRAIN_LOG" ]; then
    cp "$BRAIN_LOG" "$OUT/$RUN-brain.log"
  else
    echo "no brain log at $BRAIN_LOG"
  fi
}

# Its time is when the first run started.
STARTED="$(mktemp)"
run capsule capsule_steps
run console console_steps -JarvisConsoleAtLaunch YES
echo "== the click tool: swiftc -O app/scripts/ui-click.swift"
if swiftc -O "$APP_DIR/scripts/ui-click.swift" -o "$CLICK_TOOL" > "$OUT/ui-click-build.out" 2>&1; then
  cat "$OUT/ui-click-build.out"
  run session session_steps -JarvisPracticeAudio YES
else
  cat "$OUT/ui-click-build.out"
  problem "run session: the click tool did not compile (ui-click-build.out), so the session run did not happen"
fi

# macOS writes a crash report a few seconds after a crash, so the reports are looked for once all runs
# are over. Each report of the app since the first run is kept and its first lines printed.
while IFS= read -r report; do
  cp "$report" "$OUT/"
  problem "the app crashed: its report is $(basename "$report") in the artifact"
  head -n 80 "$report"
done < <(find "$HOME/Library/Logs/DiagnosticReports" -name 'Jarvis*.ips' -newer "$STARTED" 2> /dev/null)
exit "$FAILED"
