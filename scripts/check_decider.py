"""Ask the decision model one question of each kind, live: does the API still take what brain/jarvis/decide sends?

    PYTHONPATH=brain OPENAI_API_KEY=... python scripts/check_decider.py

The unit tests use fakes, so a wrong request shape shows only here. Costs well under a cent. Exits 1 on a failure.
"""

import asyncio
import os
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
    decider = decide.OpenAIDecider(os.environ["OPENAI_API_KEY"])
    for name, question, text in CASES:
        started = time.monotonic()
        answer = (await decider.decide([question], text=text))[0]
        print(f"{name}: {answer} in {(time.monotonic() - started) * 1000:.0f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
