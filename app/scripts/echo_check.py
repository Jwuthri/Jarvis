"""Numbers for a run of echo-check.swift: echo left in the mic, and what the brain's echo guard does with it.

    python3 app/scripts/echo_check.py <out-dir> [<baseline-out-dir>] [--aec]

--aec runs the mic through the brain's echo canceller (WebRTC AEC3, needs livekit) first, paired with the played
audio 20 ms at a time as the app sends them: use it on a run recorded with --vp off.

Phases: floor (quiet room), jarvis (Jarvis's clip alone: all echo), user (the user clip alone), both (the
user talks over Jarvis). The mic audio is fed through the brain's EchoGuard (mode auto) with the played audio as
its reference, as `jarvis serve` does; "gate openings" while Jarvis talks alone must be 0, while both talk > 0.
With a baseline run (voice processing off), echo reduction is the drop of the mic level in the jarvis phase.
"""

import json
import math
import sys
import wave
from array import array
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "brain"))
from jarvis.lifecycle import aec  # noqa: E402
from jarvis.lifecycle.echo_guard import EchoGuard, pcm16_dbfs  # noqa: E402

RATE = 24000
FRAME = 480  # 20 ms at 24 kHz


def read(path: Path) -> tuple[array, int]:
    with wave.open(str(path)) as w:
        samples = array("h", w.readframes(w.getnframes()))
        return samples, w.getframerate()


def run(out: Path, cancel: bool = False) -> dict:
    timing = json.loads((out / "timing.json").read_text())
    mic, mic_rate = read(out / "mic.wav")
    ref, _ = read(out / "ref.wav")
    step = round(mic_rate / RATE)
    start = int(timing["mic_offset"])
    # Mic on the timeline, at 24 kHz: average each `step` samples (enough for levels and the guard).
    mic24 = array("h", (int(sum(mic[i : i + step]) / step) for i in range(start, len(mic) - step + 1, step)))
    frames = min(len(mic24), len(ref)) // FRAME
    if cancel:
        canceller = aec.EchoCanceller(in_rate=RATE, out_rate=RATE)
        cancelled = array("h")
        for i in range(frames):
            canceller.played(ref[i * FRAME : (i + 1) * FRAME].tobytes())
            cancelled.frombytes(canceller.mic(mic24[i * FRAME : (i + 1) * FRAME].tobytes()))
        mic24 = cancelled

    def level(samples: array, i: int) -> float:
        return pcm16_dbfs(samples[i * FRAME : (i + 1) * FRAME].tobytes())

    t_a, t_b, t_ab = timing["t_a"], timing["t_b"], timing["t_ab"]
    js, us = timing["jarvis_s"], timing["user_s"]
    phases = {
        "floor": (0.2, t_a - 0.2),
        "jarvis": (t_a, t_a + js + 0.3),
        "user": (t_b, t_b + us),
        "both": (t_ab, t_ab + max(js, us)),
    }
    now = 0.0
    guard = EchoGuard("auto", rate=RATE, clock=lambda: now)
    replies = [(1, t_a), (2, t_ab)]
    begun: set[int] = set()
    ended: set[int] = set()
    rows = []
    for i in range(frames):
        now = (i + 1) * FRAME / RATE
        for number, t in replies:
            if number not in begun and now >= t:
                guard.playback_begin(number, t)
                guard.playback_audio(number, ref[int(t * RATE) : int((t + js) * RATE)].tobytes())
                begun.add(number)
            if number in begun and number not in ended and now >= t + js:
                guard.playback_end(number)
                ended.add(number)
        passed = guard.passes(mic24[i * FRAME : (i + 1) * FRAME].tobytes())
        rows.append((now, level(mic24, i), level(ref, i), passed))

    result = {"vp": timing["vp"], "aec": cancel, "echo_level_db": round(guard.stats.echo_level_db, 1)}
    for name, (lo, hi) in phases.items():
        sel = [r for r in rows if lo <= r[0] < hi]
        levels = sorted(r[1] for r in sel)
        openings, previous = 0, True
        for r in sel:
            openings += r[3] and not previous
            previous = r[3]
        passed = [r[1] for r in sel if r[3]]
        result[name] = {
            "median_dbfs": round(levels[len(levels) // 2], 1),
            "p95_dbfs": round(levels[int(0.95 * (len(levels) - 1))], 1),
            "max_dbfs": round(levels[-1], 1),
            "frames": len(sel),
            "passed": len(passed),
            "gate_openings": openings,
            "loudest_passed_dbfs": round(max(passed), 1) if passed else None,
        }
    # Echo relative to the reference, as the guard sees it: mic minus played level, frames where Jarvis is loud.
    lo, hi = phases["jarvis"]
    excess = sorted(r[1] - r[2] for r in rows if lo <= r[0] < hi and r[2] > -40)
    if excess:
        result["jarvis"]["echo_vs_reference_p95_db"] = round(excess[int(0.95 * (len(excess) - 1))], 1)
    return result


def main() -> None:
    cancel = "--aec" in sys.argv
    paths = [Path(a) for a in sys.argv[1:] if a != "--aec"]
    result = run(paths[0], cancel)
    if len(paths) > 1:
        base = run(paths[1])
        result["echo_reduction_db"] = {
            k: round(base["jarvis"][k] - result["jarvis"][k], 1) for k in ("median_dbfs", "p95_dbfs", "max_dbfs")
        }
        result["user_kept_db"] = round(result["user"]["median_dbfs"] - base["user"]["median_dbfs"], 1)
    print(json.dumps(result, indent=2))
    if not math.isfinite(result["jarvis"]["max_dbfs"]):
        sys.exit("the mic recorded nothing")


if __name__ == "__main__":
    main()
