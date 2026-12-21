#!/usr/bin/env python3
"""A stand-in for the Apple speech helper, and the reference for its protocol.

The brain starts the helper as

    <path> --rate 16000 --language <BCP-47 tag, for example en-US>

with only PATH, HOME, TMPDIR and LANG in its environment, and talks to it over standard input and
standard output. The real helper must answer every exchange below exactly as this script does.

Brain to helper (standard input). Each message is one UTF-8 JSON object on one line ending in "\\n".
An "audio" line is followed at once by exactly "bytes" raw bytes of PCM16 LE mono audio at --rate:

    {"type":"audio","id":"u-7","bytes":32000}\\n<32000 bytes>
    {"type":"end","id":"u-7"}\\n
    {"type":"cancel","id":"u-7"}\\n

Helper to brain (standard output). One JSON object per line:

    {"type":"ready","engine":"speech-analyzer","locale":"en-US","on_device":true}
    {"type":"final","id":"u-7","text":"what time is it"}
    {"type":"error","id":"u-7","code":"failed","message":"recognition failed"}
    {"type":"error","id":null,"code":"no_on_device","message":"on-device recognition is not available for en-US"}

Rules:

- "ready" comes once, as the first line, within 10 s of the start. "engine" is "speech-analyzer" or
  "sf-speech". "on_device" must be true, or the brain refuses the helper.
- An utterance is one or more "audio" messages with the same id, then "end". Each "end" gets exactly one
  "final" (text "" when nothing was heard) or one "error" with that id, within 15 s.
- "cancel" drops the audio of that id; the helper answers nothing.
- Error codes: not_authorized, no_on_device, locale_unsupported, assets_missing, bad_input, failed.
  An error with "id": null is fatal: the helper then exits with a non-zero code.
- Limits: "bytes" is at most 1,048,576 per audio message; one utterance is at most 30 s of audio; one
  line is at most 64 KiB.
- Standard error is for diagnostics only: never recognised text, never audio.
- When standard input closes, the helper exits with code 0 within 1 s.
- The helper never uses the network: it refuses to run without on-device recognition.

This stand-in reads its behaviour from "fake_helper.json" in its own folder, because the brain gives it
no variables of the test's environment. The default is {"text": "hello there", "mode": null}:

- mode null: answer every "end" with "final" and "text".
- "no_ready": never write "ready"; wait for standard input to close.
- "exit_now": write "ready", then exit with code 3 at the first "end", without an answer.
- "error": answer every "end" with an error of "code" (default "failed") and "message". With
  "fatal": true it writes that error with "id": null instead of "ready" and exits with code 1.
- "slow": write "ready", then never answer.
- "print_env": write the names of its environment variables to standard error before "ready".

It writes one diagnostic line to standard error before "ready" and one per "end", and records every
start (with its process id) and every message it reads (never the audio) in "fake_helper.log" next to it,
one JSON object a line.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
CONFIG = os.path.join(HERE, "fake_helper.json")
LOG = os.path.join(HERE, "fake_helper.log")
ENGINE = "speech-analyzer"
MAX_AUDIO_BYTES = 1_048_576
MAX_LINE = 64 * 1024
MAX_UTTERANCE_S = 30
STDERR_HEAD_START_S = 0.1  # lets the diagnostics written before "ready" reach the brain first


def settings() -> dict:
    values = {"text": "hello there", "mode": None, "code": "failed", "message": "recognition failed", "fatal": False}
    if os.path.exists(CONFIG):
        with open(CONFIG, encoding="utf-8") as file:
            values.update(json.load(file))
    return values


def record(message: dict) -> None:
    with open(LOG, "a", encoding="utf-8") as file:
        file.write(json.dumps(message) + "\n")


def send(message: dict) -> None:
    sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def note(text: str) -> None:
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def fatal(code: str, message: str) -> None:
    send({"type": "error", "id": None, "code": code, "message": message})
    sys.exit(1)


def read_exactly(stream, count: int) -> bytes | None:
    data = b""
    while len(data) < count:
        block = stream.read(count - len(data))
        if not block:
            return None
        data += block
    return data


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rate", type=int, required=True)
    parser.add_argument("--language", required=True)
    args = parser.parse_args()
    values = settings()
    mode = values["mode"]
    record({"type": "start", "pid": os.getpid(), "argv": sys.argv[1:]})
    note("fake helper: starting")
    if mode == "print_env":
        note("env: " + " ".join(sorted(os.environ)))
    stdin = sys.stdin.buffer
    if mode == "error" and values["fatal"]:
        fatal(values["code"], values["message"])
    if mode == "no_ready":
        while stdin.read(65536):
            pass
        sys.exit(0)
    time.sleep(STDERR_HEAD_START_S)
    send({"type": "ready", "engine": ENGINE, "locale": args.language, "on_device": True})
    audio: dict[str, bytes] = {}
    while True:
        line = stdin.readline(MAX_LINE + 1)
        if not line:
            sys.exit(0)
        if len(line) > MAX_LINE or not line.endswith(b"\n"):
            fatal("bad_input", "a line is longer than 64 KiB")
        try:
            message = json.loads(line)
        except ValueError:
            fatal("bad_input", "a line is not JSON")
        if not isinstance(message, dict) or not isinstance(message.get("id"), str):
            fatal("bad_input", "a message has no id")
        kind, uid = message.get("type"), message["id"]
        record(message)
        if kind == "audio":
            count = message.get("bytes")
            if not isinstance(count, int) or not 0 <= count <= MAX_AUDIO_BYTES:
                fatal("bad_input", "an audio message has a bad size")
            data = read_exactly(stdin, count)
            if data is None:
                sys.exit(0)
            audio[uid] = audio.get(uid, b"") + data
        elif kind == "end":
            data = audio.pop(uid, b"")
            if mode == "exit_now":
                sys.exit(3)
            note(f"fake helper: end of {uid}")
            if mode == "slow":
                continue
            if len(data) % 2 or len(data) > MAX_UTTERANCE_S * args.rate * 2:
                send({"type": "error", "id": uid, "code": "bad_input", "message": "the audio is not PCM16 of at most 30 s"})
            elif mode == "error":
                send({"type": "error", "id": uid, "code": values["code"], "message": values["message"]})
            else:
                send({"type": "final", "id": uid, "text": values["text"]})
        elif kind == "cancel":
            audio.pop(uid, None)
        else:
            send({"type": "error", "id": uid, "code": "bad_input", "message": "an unknown message type"})


if __name__ == "__main__":
    main()
