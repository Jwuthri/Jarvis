#!/bin/bash
# Start the built Jarvis.app twice, as the macOS app workflow does on GitHub's Mac, and keep what it shows
# and logs. The first run shows the capsule alone; the second opens the console at launch. Both runs use
# the test voice (backend fake: no key, no model, nothing leaves the Mac), count the first-launch letter
# as agreed and let the capsule and the console into screen captures, all as launch arguments, so the
# app's saved settings are not changed. Each run waits for the panels' log lines, then for the brain to
# be ready or to give up, takes a full-screen picture, quits the app as Quit Jarvis does, and checks that
# the app and its brain exited.
#
#   app/scripts/launch-check.sh OUT_DIR
#
# OUT_DIR gets, for each run (capsule, console): RUN.png (the picture), RUN.log (the app's log, as text),
# RUN.ndjson (the same log, one JSON object per line, for check_launch_log.py), RUN.out (what the app
# printed), RUN-quit.out (what the quit request printed) and RUN-brain.log (the brain's log file as it is
# after the run: the app starts a new one each time it starts the brain). A crash report of the app, if
# macOS wrote one, is copied there too.
# It exits 1 when a run went wrong; check_launch_log.py then judges the panels' log.
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BUNDLE="$APP_DIR/build/Jarvis.app"
BINARY="$BUNDLE/Contents/MacOS/Jarvis"
SUBSYSTEM="dev.jarvis.app"
BRAIN_LOG="$HOME/Library/Logs/Jarvis/brain.log"
# Seconds allowed for the panels' lines, for the brain to be ready or to give up, and for the quit: the
# app gives its brain up to 15 s to stop.
SHOWN_LIMIT=60
BRAIN_LIMIT=30
QUIT_LIMIT=40
# Time for the panels' first frames to be drawn before the picture.
SETTLE=2

[ $# -eq 1 ] || { echo "usage: $0 OUT_DIR" >&2; exit 2; }
OUT="$1"
[ -x "$BINARY" ] || { echo "no app at $BUNDLE: build it first with app/scripts/build-app.sh" >&2; exit 1; }
mkdir -p "$OUT"
FAILED=0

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

# Waits until a line of the app's log matches the pattern $3 (grep -E), for at most $4 seconds. Returns 1
# when the time is up or the app exited first.
wait_for_line() {
  local pid="$1" start="$2" pattern="$3" limit="$4" exit_file="$5"
  local deadline=$((SECONDS + limit))
  while ! app_log "$pid" "$start" --style compact | grep -E -- "$pattern" > /dev/null; do
    if [ -f "$exit_file" ]; then
      echo "the app exited (code $(cat "$exit_file")) before its log had a line matching: $pattern"
      return 1
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      echo "no line matching \"$pattern\" within $limit s"
      return 1
    fi
    sleep 1
  done
  echo "seen after $((SECONDS - deadline + limit)) s: $pattern"
}

# One run: $1 names it, the other arguments go to the app after the common ones.
run() {
  local name="$1"
  shift
  local start pid brain_pids asker code
  local exit_file="$OUT/$name.exit" pid_file="$OUT/$name.pid"
  rm -f "$exit_file" "$pid_file"
  echo "== run \"$name\": Jarvis -JarvisAgreed YES -JarvisBackend fake -JarvisPanelsInCaptures YES $*"
  start="$(date '+%Y-%m-%d %H:%M:%S')"
  # The app runs in a subshell that waits for it, so its exit code is kept and its end is seen at once.
  (
    "$BINARY" -JarvisAgreed YES -JarvisBackend fake -JarvisPanelsInCaptures YES "$@" > "$OUT/$name.out" 2>&1 &
    echo $! > "$pid_file"
    status=0
    wait $! || status=$?
    echo "$status" > "$exit_file"
  ) &
  while [ ! -s "$pid_file" ]; do sleep 0.1; done
  pid="$(cat "$pid_file")"
  echo "process $pid, started $start"

  wait_for_line "$pid" "$start" "capsule (not )?shown" "$SHOWN_LIMIT" "$exit_file" || problem "run $name: the capsule's log never said whether it was shown"
  if [ "$name" = console ]; then
    wait_for_line "$pid" "$start" "console (on screen|not placed)" "$SHOWN_LIMIT" "$exit_file" || problem "run $name: the console's log never said whether it is on screen"
  fi
  # The capsule's words depend on the brain; a brain that does not start is reported, not failed on here.
  wait_for_line "$pid" "$start" "brain (ready on|exited|was killed|printed no address)" "$BRAIN_LIMIT" "$exit_file" \
    || echo "::warning::run $name: the brain was neither ready nor stopped within $BRAIN_LIMIT s; the picture shows the capsule while it waits"
  sleep "$SETTLE"
  screencapture -x "$OUT/$name.png" || problem "run $name: screencapture failed"

  # Quit as Quit Jarvis does: the app ends the run, stops its brain and exits. The brain is the app's child.
  brain_pids="$(pgrep -P "$pid" || true)"
  echo "the app's child processes: ${brain_pids:-none}"
  if [ -f "$exit_file" ]; then
    problem "run $name: the app exited before it was asked to quit"
  else
    osascript -e "tell application \"$BUNDLE\" to quit" > "$OUT/$name-quit.out" 2>&1 &
    asker=$!
    local deadline=$((SECONDS + QUIT_LIMIT))
    while [ ! -f "$exit_file" ] && [ "$SECONDS" -lt "$deadline" ]; do sleep 0.5; done
    if kill -0 "$asker" 2> /dev/null; then
      kill "$asker" 2> /dev/null || true
      echo "the quit request was still waiting after $QUIT_LIMIT s; it was stopped"
    fi
    wait "$asker" && echo "the quit request returned" || echo "the quit request failed (code $?)"
    cat "$OUT/$name-quit.out"
  fi
  if [ -f "$exit_file" ]; then
    code="$(cat "$exit_file")"
    echo "the app exited with code $code"
    [ "$code" = 0 ] || problem "run $name: the app exited with code $code"
  else
    problem "run $name: the app did not quit within $QUIT_LIMIT s of the quit request; it is killed"
    kill -KILL "$pid" 2> /dev/null || true
    while [ ! -f "$exit_file" ]; do sleep 0.2; done
  fi
  for child in $brain_pids; do
    if kill -0 "$child" 2> /dev/null; then
      problem "run $name: the app's child process $child (the brain) still runs after the app exited; it is killed"
      kill -KILL "$child" 2> /dev/null || true
    fi
  done

  app_log "$pid" "$start" --style ndjson > "$OUT/$name.ndjson"
  app_log "$pid" "$start" > "$OUT/$name.log"
  echo "-- the app's log (subsystem $SUBSYSTEM, process $pid, since $start)"
  cat "$OUT/$name.log"
  if [ -s "$OUT/$name.out" ]; then
    echo "-- what the app printed"
    cat "$OUT/$name.out"
  fi
  if [ -f "$BRAIN_LOG" ]; then
    cp "$BRAIN_LOG" "$OUT/$name-brain.log"
  else
    echo "no brain log at $BRAIN_LOG"
  fi
}

# Its time is when the first run started.
STARTED="$(mktemp)"
run capsule
run console -JarvisConsoleAtLaunch YES

# macOS writes a crash report a few seconds after a crash, so the reports are looked for once both runs
# are over. Each report of the app since the first run is kept and its first lines printed.
while IFS= read -r report; do
  cp "$report" "$OUT/"
  problem "the app crashed: its report is $(basename "$report") in the artifact"
  head -n 80 "$report"
done < <(find "$HOME/Library/Logs/DiagnosticReports" -name 'Jarvis*.ips' -newer "$STARTED" 2> /dev/null)
exit "$FAILED"
