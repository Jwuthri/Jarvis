#!/usr/bin/env python3
"""Judge the panels' log of the two runs launch-check.sh made, and summarise where the panels were.

    python3 -I app/scripts/check_launch_log.py OUT_DIR

OUT_DIR is launch-check.sh's folder. For both runs the capsule must have been shown with visible true and
a frame that is not empty and lies on the screen, the log must say that the panels may appear in screen
captures, and the panels' category must have no error or fault line. When the brain was ready, the capsule
must have taken a new size after that and its panel a frame at least as wide. In the console run the console must
also have been on screen the same way, and stayed open until the app quit. The frames, the screen, the
brain's state and the app's exit code go to the job summary (GITHUB_STEP_SUMMARY) when it is set.
Exits 1 with one line per failed check.
"""

from __future__ import annotations

import json
import os
import re
import struct
import sys
from pathlib import Path

RUNS = ("capsule", "console")
NUMBER = r"-?[0-9.]+(?:e[-+]?[0-9]+)?"
RECT = rf"\(({NUMBER}), ({NUMBER}), ({NUMBER}) x ({NUMBER})\)"
SCREEN = rf"screen (?:frame (?P<screen>{RECT}) visible (?P<visible>{RECT})|none)"
CAPSULE_SHOWN = re.compile(rf"^capsule shown: visible (?P<shown>\w+), frame (?P<frame>{RECT}), {SCREEN}")
CONSOLE_SHOWN = re.compile(rf"^console on screen: visible (?P<shown>\w+), key \w+, frame (?P<frame>{RECT}), {SCREEN}")
CAPSULE_PLACED = re.compile(rf"^capsule placed at (?P<frame>{RECT}) ")
CAPSULE_SIZE = re.compile(rf"^capsule content size (?P<w>{NUMBER}) x (?P<h>{NUMBER}) from (?P<source>.+)$")
IN_CAPTURES = "the capsule and the console may appear in screen captures"
QUIT_CLOSE = "console closed: the panels hide"


def rect(text: str | None) -> tuple[float, float, float, float] | None:
    if text is None:
        return None
    match = re.fullmatch(RECT, text)
    return tuple(float(part) for part in match.groups()) if match else None


def show(r: tuple[float, float, float, float] | None) -> str:
    return "none" if r is None else f"{r[0]:g}, {r[1]:g}, {r[2]:g} x {r[3]:g}"


def inside(inner: tuple[float, float, float, float], outer: tuple[float, float, float, float]) -> bool:
    """True when `inner` lies on `outer`, to half a point."""
    x, y, w, h = inner
    ox, oy, ow, oh = outer
    return x >= ox - 0.5 and y >= oy - 0.5 and x + w <= ox + ow + 0.5 and y + h <= oy + oh + 0.5


def lines(path: Path) -> list[dict]:
    """The log's entries; log show adds lines that are not entries (a header, a count), which are left out."""
    entries = []
    for raw in path.read_text().splitlines():
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict) and "eventMessage" in entry:
            entries.append(entry)
    return entries


def picture(path: Path) -> str:
    if not path.is_file():
        return "missing"
    head = path.read_bytes()[:24]
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return "not a PNG"
    width, height = struct.unpack(">II", head[16:24])
    return f"{width} x {height} px"


def judge(name: str, out: Path, failures: list[str]) -> dict:
    row = {"run": name, "capsule": None, "console": None, "screen": None, "visible": None,
           "brain": "no line", "followed": "brain not ready", "exit": "unknown", "picture": picture(out / f"{name}.png")}
    exit_file = out / f"{name}.exit"
    if exit_file.is_file():
        row["exit"] = exit_file.read_text().strip()
    log = out / f"{name}.ndjson"
    if not log.is_file():
        failures.append(f"run {name}: no log ({log.name} is missing: the launch step did not get that far)")
        return row
    entries = lines(log)
    panels = [e for e in entries if e.get("category") == "panels"]
    messages = [e["eventMessage"] for e in panels]
    print(f"-- run {name}: {len(panels)} lines from the panels")
    for entry in panels:
        print(f"{entry.get('messageType', '?'):>7}  {entry['eventMessage']}")

    for entry in entries:
        if entry.get("category") != "brain":
            continue
        message = entry["eventMessage"]
        if message.startswith("brain ready on"):
            row["brain"] = "ready"
        elif entry.get("messageType") in ("Error", "Fault"):
            row["brain"] = message.replace("|", "/")

    errors = [e["eventMessage"] for e in panels if e.get("messageType") in ("Error", "Fault")]
    for message in errors:
        failures.append(f"run {name}: the panels logged an error: {message}")
    if IN_CAPTURES not in " ".join(messages):
        failures.append(f"run {name}: the log does not say that the panels may appear in screen captures, so the picture cannot show them")

    capsule = next((m for m in map(CAPSULE_SHOWN.match, messages) if m), None)
    if capsule is None:
        failures.append(f"run {name}: no \"capsule shown\" line")
    else:
        frame, screen = rect(capsule["frame"]), rect(capsule["screen"])
        row.update(capsule=frame, screen=screen, visible=rect(capsule["visible"]))
        if capsule["shown"] != "true":
            failures.append(f"run {name}: the capsule was shown with visible {capsule['shown']}")
        if frame is None or frame[2] <= 0 or frame[3] <= 0:
            failures.append(f"run {name}: the capsule was shown with an empty frame ({show(frame)})")
        elif screen is None:
            failures.append(f"run {name}: the capsule was shown on no screen")
        elif not inside(frame, screen):
            failures.append(f"run {name}: the capsule's frame ({show(frame)}) is not on the screen ({show(screen)})")

    # Once the brain is ready the capsule says something longer than while it starts, so the capsule must
    # have taken a new size after that, and its panel a frame at least as wide: a panel that keeps its
    # first frame cuts the capsule off.
    ready = next((i for i, e in enumerate(entries) if e.get("category") == "brain" and e["eventMessage"].startswith("brain ready on")), None)
    if ready is not None:
        later = [e["eventMessage"] for e in entries[ready:] if e.get("category") == "panels"]
        sizes = [m for m in map(CAPSULE_SIZE.match, later) if m]
        placed = [m for m in map(CAPSULE_PLACED.match, later) if m]
        row["followed"] = ", ".join(sorted({m["source"] for m in sizes})) or "no"
        if not sizes:
            failures.append(f"run {name}: the capsule took no new size after the brain was ready, so its panel still has the frame of \"Starting…\" and cuts it off")
        elif not placed:
            failures.append(f"run {name}: the capsule took a new size after the brain was ready but its panel was not placed again")
        else:
            width, frame = float(sizes[-1]["w"]), rect(placed[-1]["frame"])
            if frame is None or frame[2] < width:
                failures.append(f"run {name}: the capsule's panel ({show(frame)}) is narrower than its content ({width:g} pt wide)")

    if name == "console":
        console = next((m for m in map(CONSOLE_SHOWN.match, messages) if m), None)
        if console is None:
            failures.append(f"run {name}: no \"console on screen\" line")
        else:
            frame, screen = rect(console["frame"]), rect(console["screen"])
            row["console"] = frame
            if console["shown"] != "true":
                failures.append(f"run {name}: the console was on screen with visible {console['shown']}")
            if frame is None or frame[2] <= 0 or frame[3] <= 0:
                failures.append(f"run {name}: the console was on screen with an empty frame ({show(frame)})")
            elif screen is None:
                failures.append(f"run {name}: the console was on no screen")
            elif not inside(frame, screen):
                failures.append(f"run {name}: the console's frame ({show(frame)}) is not on the screen ({show(screen)})")
            # The console stays open until the quit hides the panels; any other close came before the picture.
            for message in messages:
                if message.startswith("console closed:") and message != QUIT_CLOSE:
                    failures.append(f"run {name}: the console was closed before the quit ({message})")
    return row


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    out = Path(sys.argv[1])
    failures: list[str] = []
    rows = [judge(name, out, failures) for name in RUNS]

    summary = [
        "### Launch check",
        "",
        "Frames in points: x, y, width x height, origin at the bottom-left corner of the screen.",
        "",
        "| Run | Capsule | Console | Screen | Visible part | Picture | Brain | Capsule's new size came from | App exit |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        console = show(row["console"]) if row["run"] == "console" else "not opened"
        summary.append(
            f"| {row['run']} | {show(row['capsule'])} | {console} | {show(row['screen'])} | {show(row['visible'])} "
            f"| {row['picture']} | {row['brain']} | {row['followed']} | {row['exit']} |"
        )
    summary += ["", "All checks passed." if not failures else "**Failed:**", *[f"- {failure}" for failure in failures]]
    text = "\n".join(summary) + "\n"
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as handle:
            handle.write(text)
    for failure in failures:
        print(f"::error::{failure}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
