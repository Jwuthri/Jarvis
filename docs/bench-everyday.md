# Visual project watches and semantic recall

December 27, 2026. The benchmark used macOS ScreenCaptureKit, Accessibility and Apple Vision OCR,
OpenAI gpt-6-luna for decisions, text-embedding-3-small for the revised search path and
gpt-realtime-2.1-mini for spoken replies. See the [trial records](everyday-trials.json).

## Results

| Workflows | Correct alert category or silence | Exact recall after restart |
|---|---:|---:|
| Safari and Chrome, initial completed run | 20/20 | 14/20 |
| Same browser scenarios after changes | 20/20 | 17/20 |
| New TextEdit and Chrome scenarios | 10/10 | 8/10 |

The two latest completed suites had 17 expected suggestions and 13 quiet cases.
There were 29 real decisions. The local filter suppressed one instruction embedded
in the page before storage or inference. The table measures the watch after approval.
These are small, controlled samples. Only the ten TextEdit workflows were held out
from the retrieval changes. The browser replay is a regression test.

| From issuing the visual update | Median | p95 |
|---|---:|---:|
| Visible suggestion | 680 ms | 834 ms |
| First voice frame | 1,155 ms | 1,287 ms |
| Provider response complete | 1,652 ms | 2,244 ms |
| Separate semantic search request to tool result | 414 ms | 726 ms |

The previous title-only benchmark measured 394 ms to visible and 841 ms to audio.
The visual workflows involve more work and different inputs. This comparison does
not isolate the overhead. On new native cases alone the median was 691 ms to visible,
1,159 ms to audio and 594 ms to search. Percentiles use nearest rank.

The initial local shortlist excluded five correct records. OpenAI embedding ranking
and a six-event shortlist improved exact recall on the replay. The remaining browser
errors were a wrong result for “document delivered”, one dropped terminal period in
OCR and no result for “hypothetical notice”. The new native cases returned no match for
“music admission” and “new venue”. These all count as misses. The search test includes
one expected empty result for content that should never be saved.

## Boundaries

The [20 browser cases](../tests/live/fixtures/everyday.json) and
[10 native cases](../tests/live/fixtures/everyday_native.json) use invented personal
plans, reminders and updates. Both suites use real applications with temporary data.
Chrome shows the update on a local canvas. The plan is rendered on a Safari canvas or
in a temporary TextEdit rich text document. Browser titles stay constant. The watcher
must read the content. No live calendar, inbox or external booking system was involved.

Each case starts an independent watch via the registered tool and answers its approval
card programmatically. Scoring requires a live watcher and the expected category, an
exact count of alerts, and real model inference with a voice frame for positive cases.
It does not grade the topic or every spoken word. The cases exclude microphone input,
window setup, approval latency and playback hardware. Quiet cases wait 720 ms after the
decision or 3.32 seconds if filtered locally. This does not measure long-session fatigue,
background resource cost or recall at the 500-record retention limit. Search uses a new
session on the same temporary state directory and checks the returned update verbatim.

The initial launch exposed concurrent PyObjC initialization. Another run stopped on
case four when window bounds could not be verified. Those partial rows are retained
under `interrupted`. The first four cases were repeated. Initial reads now run
sequentially and missing bounds are rechecked twice. One later browser setup and
one conversational launch hit cold capture timeouts. The retry revalidates window
identity and now allows 1.5 seconds on the second attempt. Bulk timings precede
that last timeout adjustment.

## Conversational probe

Five development attempts used a typed natural-language request through the real
voice model, followed by a locksmith pickup update and a question in a new session.
Three completed the full flow. One failed at capture and another never reached
the approval card within 12 seconds. The first success included a confusing spoken
disclaimer. After updating the setup instructions, both final attempts completed.
The cards appeared in 1,214 and 673 ms. The last two recall answers correctly identified
the front desk in 2,621 and 2,538 ms, including the voice response. Approval clicks
were simulated only for the two test windows. Two repeats are insufficient to infer
a reliable setup rate.

## Reproduction

Use an unlocked Mac with permission for Accessibility and Screen Recording. Start
Safari, Chrome and TextEdit without any windows. Configure OpenAI for decision and
voice, with an API key available in the environment. Provider charges apply.
Leave the test windows alone during each run.

```bash
export PYTHONPATH=brain:.
caffeinate -di .venv/bin/python -m tests.live.everyday /tmp/browser.json
caffeinate -di .venv/bin/python -m tests.live.everyday /tmp/native.json --native
caffeinate -di .venv/bin/python -m tests.live.everyday /tmp/conversation.json --conversation
```
