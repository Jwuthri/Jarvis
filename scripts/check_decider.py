"""Ask the decision model one question of each kind, live: does the API still take what brain/jarvis/decide sends?

    PYTHONPATH=brain python scripts/check_decider.py [openai:gpt-6-luna | openrouter:typesafe/jev-1.14 | gemini:gemini-decision-2 | local]

The key comes from the environment, as for the brain. With a JPEG as second argument, every question gets it too.

The unit tests use fakes, so a wrong request shape shows only here. Costs well under a cent. Exits 1 on a failure.
"""

import asyncio
import pathlib
import sys
import time

from jarvis import decide

CASES = (
    ("risk", decide.risk(), "App: Finder. Action: press cmd+space."),
    ("route", decide.route(), "Open my calendar and look at my meetings for tomorrow"),
    ("addressed", decide.addressed_to_agent(), "Jarvis, open my calendar"),
    ("target", decide.target(['#1 button "Send"', '#2 button "Attach"']), "the Send button"),
)


async def main() -> int:
    decider = decide.make_decider(sys.argv[1] if len(sys.argv) > 1 else decide.DEFAULT_SPEC)
    if not isinstance(decider, decide.Guarded):
        print("cannot run:", getattr(decider, "fallback", decider.name))
        return 1
    images = [pathlib.Path(sys.argv[2]).read_bytes()] if len(sys.argv) > 2 else []
    for name, question, text in CASES:
        started = time.monotonic()
        answer = (await decider.inner.decide([question], text=text, images=images))[0]
        print(f"{name}: {answer} in {(time.monotonic() - started) * 1000:.0f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
