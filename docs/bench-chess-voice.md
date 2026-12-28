# Jarvis Chess voice trials

The last full pass completed **7/8 scenarios**. The generic browser baseline completed **0/8**. Median time from the end of speech to the verified position was **2.155 s** on successful trials. No baseline move completed, so the comparison cannot establish a board speedup.

[All 32 trials](chess-voice-trials.csv) include the recording fingerprints, input transcripts, square clicks, replies, timings, final positions when available and estimated costs.

| Run tag | Change | Correct | Tool calls | Median first audio | Median correct position | Median reply generated |
|---|---|---:|---:|---:|---:|---:|
| baseline | Browser controls | 0/8 | 38 | 1.419 s | — | 6.548 s |
| improved | Position-based moves | 5/8 | 8 | 1.107 s | 1.557 s | 2.756 s |
| final | Notation and unique mate handling | 6/8 | 9 | 1.488 s | 1.847 s | 2.704 s |
| release | Confirmation and promotion fixes | 7/8 | 7 | 1.187 s | 2.155 s | 3.006 s |

Reply times include unsuccessful replies. The intermediate run tagged `final` still missed a capture and a promotion. The last run is `release`.

| Scenario | Expected line | Baseline reply | Last pass moves | Last pass board | Last pass reply |
|---|---|---:|---|---:|---:|
| King’s pawn | e2e4 | 8.727 s | e2e4 | 1.559 s | 1.969 s |
| Knight development | g1f3 | 22.597 s | g1f3 | 2.155 s | 3.200 s |
| Black perspective | c7c5 | 1.900 s | c7c5 | 2.356 s | 3.544 s |
| Pawn capture | e4d5 | 4.178 s | e4d5 | 1.451 s | 2.260 s |
| Castling | e1g1 | 8.372 s | e1g1 | 1.533 s | 3.049 s |
| En passant | e5d6 | 5.615 s | e5d6 | 2.243 s | 2.824 s |
| Underpromotion | a7a8n | 4.248 s | a7a8n | 2.341 s | 2.963 s |
| Checkmate sequence | f2f3 e7e5 g2g4 d8h4 | 7.481 s | Incomplete | — | 4.101 s |

## Checkmate follow-up

The last full pass missed scenario 8. Jarvis asked for a queen destination without calling a tool. I added an optional `mate_with` argument so the voice model can name a piece and leave the destination to the legal move generator. The game only plays the move if there is exactly one match and the user approves the line.

In [three separate live retests](chess-voice-mate.csv), the same recording produced one call per run with `moves="f3 e5 g4"` and `mate_with="queen"`. All three completed the four moves through Qh4#. Board times were 2.332, 2.546 and 4.622 seconds. The median was **2.546 s**. The last full score remains **7/8**. The other seven scenarios have not been rerun since the additional argument was introduced.

## What failed

The initial browser controller often understood the spoken request and still missed the target. In the opening test it clicked e2 twice and deselected the pawn. It then clicked e4 with no source selected. In the knight and capture tests it claimed success even though the board had recorded no move. During castling, overlapping click requests hit a busy tool. In the promotion test the model requested another tab, which the harness refused. It would have opened the starting position instead of the promotion exercise.

The first chess tool revision completed five scenarios. It rejected the coordinate pair `c7 c5` and the annotated capture `e5xd6 e.p.`. In the four-move line the model guessed `Qg4#`. The rules engine rejected that last move before any click. The spoken explanation also incorrectly questioned the legal move e5.

The next revision resolved those three misses, but asked for spoken confirmation on the capture and rejected the promotion spelling `a8=knight`. It took 16.520 seconds to complete the mating sequence. There was a 12.773-second gap between returning the first three moves and the next tool call. The last full run accepts full promotion names and tells Jarvis that the tool already requests approval on screen. The normal approval card remains mandatory.

## How the fix works

Jarvis now uses `chess_move` in the bundled game. It reads the current position, asks chess.js for legal moves and validates the entire line on a separate position. The user sees the exact proposed line on one approval card. The tool presses the same square and promotion buttons as a human, then compares each new position with the predicted one before proceeding. A changed or locked board stops the sequence. The tool never reads the benchmark prompts, target lines or score. A regression test deliberately plays a legal but incorrect move and requires the scorer to fail it.

The second revision accepts separated square names when the first token cannot stand alone as a legal move. It also checks en passant annotations and supports a unique mate by a specified piece. For example, `Q#` only resolves if exactly one legal queen move gives checkmate. Explicit illegal destinations are rejected. These changes apply to the bundled chess board. They do not establish an improvement on arbitrary websites.

## Method and limits

- The last run paused after the first two trials when a regression test caught a JavaScript naming collision in the full promotion name parser. The fix only changed the lookup variable name. The first two moves used no promotion. The run resumed at scenario 3 and retained both initial trials. Some regression tests ran concurrently, so system load varied.
- Each run used eight fresh Jarvis sessions with OpenAI `gpt-realtime-2.1-mini` and voice `marin`. The client sent 24 kHz mono PCM through the normal binary microphone handler in 20 ms chunks at real-time speed. macOS Samantha spoke each prompt with the prefix “In the open Jarvis Chess tab”. The same trimmed audio was reused across builds. The report checks the audio hashes.
- Each trial opened an isolated headless Chromium tab at the requested position before connecting voice. The model received speech and Jarvis browser tools. Screen sharing, unrelated workers and memory were off. The harness simulated immediate approval for board actions only. It refused navigation and unrelated controls. Production sessions still require approval.
- The board's own record had to match the scenario and entire requested move sequence. The report independently replayed the expected line to verify the initial and final FEN strings. An unfinished command counts as a miss. No successful move time is assigned to a miss.
- Timing starts after the last speech chunk. First audio can be a preamble. Board time ends at the scorecard update. Reply time ends at the last generated response, including errors and clarification questions. It excludes playback, setup and human approval time. The 42-second timeout applies after speech. Two early pilot trials were discarded because the observer initially treated a pause before the last tool result as completion.
- There is one scored trial per scenario per build, in fixed order, on a shared machine. This measures the supplied recordings and positions. It does not estimate microphone performance in a noisy room, reliability across repetitions, or general chess strength. A model’s audio interpretation can differ from the logged transcript. The final voice trials used the same scenarios that guided the fixes.

## Repeating the test

Use the project environment on macOS with the browser extra, Chromium, Node and an OpenAI API key. Each run calls the paid Realtime API. Use a fresh tag for each build. The tags label the code currently checked out. They do not load a historical version.

```sh
PYTHONPATH=brain:. .venv/bin/python -m tests.live.chess_voice trial1
.venv/bin/python scripts/report_chess_voice.py trial1 > /tmp/chess-trial1.csv
```

For a focused comparison, use `--scenario 8` with the report script. The runner keeps recordings and per-command JSON in `tests/live/results/chess/`, which Git ignores. To compare builds, pass their tags to the report script together. The runner refuses to overwrite a submitted trial. Additional positional arguments after the tag restrict a live run to specific scenario numbers.
