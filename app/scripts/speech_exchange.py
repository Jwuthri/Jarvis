#!/usr/bin/env python3
"""Run the speech helper exchanges through a helper program and record what it answers.

    python3 app/scripts/speech_exchange.py --helper tests/fixtures/fake_speech_helper.py --out DIR

For each exchange it writes DIR/<name>.bin (the bytes the brain sends on stdin) and DIR/<name>.json
({"lines": [every stdout line after "ready", parsed], "exit": <exit code>}). The app's tests replay the
same bytes through its own protocol code and must produce the same lines and exit code, with the
helper's recognised text standing in for "hello there".

A helper written in Python is copied to a temporary folder first, so the log it keeps next to itself
stays out of the repository.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

RATE = 16000
LANGUAGE = "en-US"


def message(obj: dict) -> bytes:
    return (json.dumps(obj, separators=(",", ":")) + "\n").encode()


def audio(uid: str, data: bytes) -> bytes:
    return message({"type": "audio", "id": uid, "bytes": len(data)}) + data


def end(uid: str) -> bytes:
    return message({"type": "end", "id": uid})


def pcm(count: int) -> bytes:
    return bytes((index * 37) % 256 for index in range(count))


EXCHANGES: dict[str, bytes] = {
    "one-utterance": audio("u-1", pcm(3200)) + end("u-1"),
    "two-pieces": audio("u-2", pcm(1000)) + audio("u-2", pcm(600)) + end("u-2"),
    "end-without-audio": end("u-3"),
    "cancel-then-end": audio("u-4", pcm(400)) + message({"type": "cancel", "id": "u-4"}) + end("u-4"),
    "odd-byte-count": audio("u-5", pcm(3)) + end("u-5"),
    "longer-than-30-s": audio("u-6", pcm(RATE * 2 * 30 + 2)) + end("u-6"),
    "unknown-type": message({"type": "stop", "id": "u-7"}),
    "no-type": message({"id": "u-8"}),
    "two-utterances": audio("u-9", pcm(800)) + end("u-9") + audio("u-10", pcm(800)) + end("u-10"),
    "bytes-true": message({"type": "audio", "id": "u-11", "bytes": True}) + b"\x01" + audio("u-11", pcm(1)) + end("u-11"),
    "empty-id": audio("", pcm(2)) + end(""),
    "not-json": b"not json\n" + end("u-12"),
    "empty-line": b"\n",
    "no-id": message({"type": "end"}),
    "too-many-bytes": message({"type": "audio", "id": "u-13", "bytes": 1_048_577}),
    "fraction-bytes": b'{"type":"audio","id":"u-14","bytes":2.0}\n\x00\x00',
    "line-too-long": b"A" * 65_536 + b"\n",
    "line-cut-at-end": audio("u-15", pcm(2)) + b'{"type":"end","id":"u-15"}',
    "audio-cut-at-end": message({"type": "audio", "id": "u-16", "bytes": 8}) + b"\x01\x02",
    "longest-line": b" " * 65_535 + b"\n",
}


def run(command: list[str], data: bytes) -> dict:
    done = subprocess.run(
        [*command, "--rate", str(RATE), "--language", LANGUAGE], input=data, capture_output=True, timeout=30,
        env={"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp"), "TMPDIR": tempfile.gettempdir(), "LANG": "en_US.UTF-8"},
    )
    lines = [json.loads(line) for line in done.stdout.decode().splitlines() if line.strip()]
    if lines and lines[0].get("type") == "ready":
        lines = lines[1:]
    return {"lines": lines, "exit": done.returncode}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--helper", required=True, help="the helper program (a .py file runs with this Python)")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    os.makedirs(args.out, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        if args.helper.endswith(".py"):
            copy = os.path.join(folder, os.path.basename(args.helper))
            shutil.copy(args.helper, copy)
            command = [sys.executable, "-I", copy]
        else:
            command = [args.helper]
        for name, data in EXCHANGES.items():
            result = run(command, data)
            with open(os.path.join(args.out, name + ".bin"), "wb") as file:
                file.write(data)
            with open(os.path.join(args.out, name + ".json"), "w", encoding="utf-8") as file:
                json.dump(result, file)
            print(f"{name}: exit {result['exit']}, {json.dumps(result['lines'])[:160]}")


if __name__ == "__main__":
    main()
