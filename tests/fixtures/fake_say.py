#!/usr/bin/env python3
"""A stand-in for the macOS ``say`` program, as the local voice runs it.

It takes the command line of one sentence:

    say [-v VOICE] [-r RATE] -o OUT.wav --file-format=WAVE --data-format=LEI16@24000 -f IN.txt

and writes 200 ms of a tone to OUT.wav as a 24 kHz mono 16-bit WAVE file. ``say -v ?`` prints voice
lines in the format of the real program ("<name>  <locale>  # <sample sentence>").

It reads its behaviour from "fake_say.json" in its own folder, because the brain gives it no variables
of the test's environment. The default is {"mode": null, "voices": null}:

- "fail": exit 1 with "Voice `x' not found" on standard error (also for ``-v ?``).
- "hang": sleep 60 s (also for ``-v ?``).
- "wrong_rate": write a 16 kHz file.
- "print_env": write the names of its environment variables to standard error and exit 1.
- "voices": a list of lines that ``-v ?`` prints instead of the default three.

Every run is recorded in "fake_say.log" next to it: its process id, its arguments and the names of its
environment.
"""

from __future__ import annotations

import json
import math
import os
import struct
import sys
import time
import wave

HERE = os.path.dirname(os.path.realpath(__file__))
CONFIG = os.path.join(HERE, "fake_say.json")
LOG = os.path.join(HERE, "fake_say.log")
VOICES = [
    "Albert              en_US    # Hello! My name is Albert.",
    "Bad News            en_US    # Hello! My name is Bad News.",
    "Eddy (English (UK))  en_GB    # Hello! My name is Eddy.",
]
VALUE_OPTIONS = ("-v", "-r", "-o", "-f")
FLAG_OPTIONS = ("--file-format=WAVE", "--data-format=LEI16@24000")


def settings() -> dict:
    values = {"mode": None, "voices": None}
    if os.path.exists(CONFIG):
        with open(CONFIG, encoding="utf-8") as file:
            values.update(json.load(file))
    return values


def fail(text: str, code: int = 1) -> None:
    sys.stderr.write(text + "\n")
    sys.exit(code)


def write_tone(path: str, rate: int, ms: int = 200) -> None:
    count = rate * ms // 1000
    frames = b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 300 * n / rate))) for n in range(count))
    with wave.open(path, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(frames)


def main() -> None:
    argv = sys.argv[1:]
    values = settings()
    with open(LOG, "a", encoding="utf-8") as file:
        file.write(json.dumps({"pid": os.getpid(), "argv": argv, "env": sorted(os.environ)}) + "\n")
    mode = values["mode"]
    if mode == "hang":
        time.sleep(60)
    if mode == "fail":
        fail("Voice `x' not found")
    if argv == ["-v", "?"]:
        for line in values["voices"] if values["voices"] is not None else VOICES:
            print(line)
        return
    options: dict[str, str] = {}
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in VALUE_OPTIONS and index + 1 < len(argv):
            options[arg] = argv[index + 1]
            index += 2
        elif arg in FLAG_OPTIONS:
            index += 1
        else:
            fail(f"unknown option {arg}", 2)
    if "-o" not in options or "-f" not in options:
        fail("-o and -f are needed", 2)
    with open(options["-f"], encoding="utf-8") as file:
        file.read()
    if mode == "print_env":
        fail("env: " + " ".join(sorted(os.environ)))
    write_tone(options["-o"], 16000 if mode == "wrong_rate" else 24000)


if __name__ == "__main__":
    main()
