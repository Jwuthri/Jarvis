"""LocalVoiceBackend: the local voice as a LiveBackend.

Mic audio goes through a voice activity detector (``vad``). When the user's turn ends, a speech-to-text
engine on this Mac writes its text, a chat model (the talk model) answers with the voice tools, and the
text-to-speech engine speaks the answer sentence by sentence. Every engine is given to the constructor;
the backend never closes them, so the next instance (after a wake) reuses what is loaded.

The conversation is a list of Chat Completions messages after the system message (``history``). Records
hold references to message dicts, never list indices, because messages are deleted. The states of the
chain are views of a few records:

- an utterance is open (the user is speaking),
- ended utterances wait for speech to text (``pending_stt``, one transcription at a time),
- a reply runs (``reply``): it is thinking (the talk call) or speaking,
- tool calls are open (``open_calls``).

"Quiet" means no utterance, nothing waiting for speech to text and no reply. "Settled" means quiet with
no open call. User input is answered as soon as Jarvis is quiet, even while a tool call is open: the
request then holds a "still running" result for each open call, which is never stored. Results that ask
for a reply wait until every open call has its result, so two calls get one reply.

Response numbers start at 1 for each instance and are taken at the first audio. Each spoken sentence gets
its final model transcript after its audio, and ``ResponseDone`` follows the last audio before any later
await. A response the session cuts keeps in the conversation only the words the user heard.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import json
import logging
import re
import statistics
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from jarvis.live.base import (
    REMINDER_PREFIX,
    AudioOut,
    BackendClosedError,
    Capabilities,
    Closed,
    Error,
    Idle,
    Interrupted,
    LiveEvent,
    Ready,
    ResponseDone,
    SessionConfig,
    SpeechStarted,
    SpeechStopped,
    TextKind,
    ToolCall,
    ToolResultRemoved,
    ToolScheduling,
    Transcript,
    Usage,
)
from jarvis.live.local_voice.adaptive import AdaptiveTalk, fast_answer
from jarvis.live.local_voice.base import (
    IN_RATE,
    OUT_RATE,
    LocalVoiceError,
    SpeechError,
    SpeechToText,
    TalkCall,
    TalkError,
    TalkModel,
    TalkReply,
    TextToSpeech,
)
from jarvis.live.local_voice.text import SentenceStream, clean_transcript, is_noise_phrase, sentences, spoken_text
from jarvis.live.local_voice.turn import TurnModels
from jarvis.live.local_voice.vad import FRAME_BYTES, FRAME_MS, Vad, VadEvent, VadSettings
from jarvis.live.openai_codec import heard_words

log = logging.getLogger(__name__)

TALK_FAILED_SPEECH = "Sorry, the language model did not answer."
CHECK_TIMEOUT_S = 15.0  # for the text-to-speech engine and the talk model together, at connect
CHUNK_SAMPLES = OUT_RATE // 10  # AudioOut carries 100 ms
QUIET_NOISE_DB = 18.0  # a noise phrase from an utterance less than this far above the noise floor is dropped
SHORT_NOISE_MS = 600  # a noise phrase from an utterance with less voiced time than this is dropped, however loud
MUTE_AFTER_S = 1.0  # a muted mic sends nothing: an utterance with no audio for this long ends
MUTE_POLL_S = 0.1
# How sure Smart Turn must be that the sentence is finished, by silence so far (ms). A wrong guess costs little:
# when the user goes on before any answer is heard, both parts are answered together (_stop_for_input).
FINISHED_AT = {300: 0.9, 600: 0.6}
UNFINISHED_SILENCE_MS = 1400  # and the silence that ends a turn that never sounds finished
HISTORY_MAX_MESSAGES = 40
HISTORY_MAX_CHARS = 8000
SPOKEN_KEPT = 8  # responses kept by number, so a late interrupt can still cut one
STILL_RUNNING = json.dumps({"status": "still running"})
UNHEARD_REASON = "the user heard no reply to this result"
CONTEXT_FULL = "local voice: the talk model's context is full: kept the newest half of the conversation and asked again"

Origin = Literal["speech", "typed", "notify", "context"]

_instances = itertools.count(1)


def now_us() -> int:
    return time.monotonic_ns() // 1000


@dataclass(slots=True, eq=False)
class _Pending:
    """An ended utterance waiting for speech to text."""

    pcm: bytes
    answer: bool  # False once a discard abandoned it: its transcript is shown, nothing is answered
    t_end: float
    level_db: float
    voiced_ms: int
    retained_ms: int = 0
    preview: asyncio.Task | None = None
    typed_after: list[str] = field(default_factory=list)  # text typed while this utterance waited: it comes after


@dataclass(slots=True, eq=False)
class _Turn:
    """Timings of spoken input, for the log line of the reply that answers it."""

    speech_ms: int
    stt_ms: int
    t_end: float


@dataclass(slots=True, eq=False)
class _Reply:
    answers: list[tuple[str, ToolScheduling]]  # the results this reply answers
    turn: _Turn | None
    fixed: bool = False  # TALK_FAILED_SPEECH: spoken, with no history entry
    phase: Literal["thinking", "speaking"] = "thinking"
    number: int | None = None
    assistant: dict[str, Any] | None = None
    task: asyncio.Task[None] | None = None
    started: float = 0.0
    said: list[str] = field(default_factory=list)  # the sentences given to the voice so far
    parts: asyncio.Queue[str | None] = field(default_factory=asyncio.Queue)  # the same, for _speak; None ends them
    speech: asyncio.Task[None] | None = None  # _speak, from the first sentence on
    text: asyncio.Future[str] = field(default_factory=lambda: asyncio.get_running_loop().create_future())  # the whole answer
    first_sentence_ms: int = 0
    first_audio_ms: int = 0  # from the end of the user's speech
    talk_ms: int = 0
    prompt_tokens: int = 0
    out_tokens: int = 0
    cold: bool = False
    synth_ms: int = 0


@dataclass(slots=True, eq=False)
class _Spoken:
    """A numbered response: its sentences with their sample counts, for a cut by played time."""

    assistant: dict[str, Any] | None
    answers: list[str]
    sentences: list[tuple[str, list[int]]] = field(default_factory=list)  # [samples made so far], kept up to date
    total: int = 0
    ended: bool = False
    cut: bool = False


class LocalVoiceBackend:
    """Speech to text, a talk model and text to speech on this Mac, as a LiveBackend."""

    def __init__(
        self,
        *,
        stt: SpeechToText,
        tts: TextToSpeech,
        talk: TalkModel,
        vad: VadSettings = VadSettings(),
        pace: float = 4.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        voice: str | None = None,
        language: str | None = None,
        turn: Callable[[], Awaitable[TurnModels | None]] | None = None,
    ) -> None:
        """No I/O here: the session builds instances to read ``caps``. ``pace`` is how many times faster
        than real time audio is emitted; ``clock`` and ``sleep`` drive the mute watch and the timings.
        ``voice`` and ``language`` are the ones the engines were built with: a start that asks for another
        voice or language is refused, because the engines cannot change them. ``turn`` loads the models that hear
        speech and the end of a turn; without them the detector goes by loudness and ``vad.end_silence_ms``."""
        if pace <= 0:
            raise ValueError(f"pace must be positive, got {pace}")
        self.caps = Capabilities(
            audio_in_rate=IN_RATE, audio_out_rate=OUT_RATE, video="none", max_fps=0.0,
            async_tools=False, resumption=False, max_connection_s=None, tested=False,
        )
        self._stt = stt
        self._tts = tts
        self._talk = talk
        self.adaptive = AdaptiveTalk(talk)
        self.routes = []
        self._direct_owner = None
        self._known_skill = None
        self.preview_hits = 0
        self._preview = None
        self._predict = stt.engine.startswith("qwen3-asr")
        if self._predict and vad.end_silence_ms > 260:
            vad = replace(vad, tail_ms=120)
            vad = replace(vad, pauses_ms=tuple(sorted(set(vad.pauses_ms) | {240})))
        self._vad_settings = vad
        self._vad = Vad(vad)
        self._pace = pace
        self._clock = clock
        self._sleep = sleep
        self._load_turn = turn
        self._turn_models: TurnModels | None = None
        self._voice = voice
        self._language_built = language

        self._queue: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self._state = "new"  # new -> connecting -> connected -> closed
        self._tasks: set[asyncio.Task[None]] = set()
        self._instance = 0
        self._instructions = ""
        self._tools: list[dict[str, Any]] = []
        self._language = ""
        self._vocabulary: list[str] = []
        self._last_audio = 0.0

        self._utterance = False
        self._pending_stt: deque[_Pending] = deque()
        self._stt_task: asyncio.Task[None] | None = None
        self._reply: _Reply | None = None
        self._history: list[dict[str, Any]] = []
        self._origins: dict[int, Origin] = {}  # id() of each user message -> where it came from
        self._open_calls: dict[str, dict[str, Any]] = {}  # call id -> the assistant message that holds it
        self._held: list[tuple[str, ToolScheduling]] = []  # results that ask for a reply not started yet
        self._want_reply = False
        self._notify_queue: deque[str] = deque()
        self._spoken: OrderedDict[int, _Spoken] = OrderedDict()
        self._heard_mark: dict[str, Any] | None = None  # None: the user heard nothing of what history holds
        self._call_count = 0
        self._last_number = 0
        self._turn: _Turn | None = None
        self._talk_times: list[int] = []

    # LiveBackend.

    async def connect(self, cfg: SessionConfig) -> None:
        if self._state != "new":
            raise RuntimeError(f"LocalVoiceBackend.connect called in state {self._state}; create a new backend instead")
        self._state = "connecting"
        if self._voice is not None and cfg.voice != self._voice:
            raise LocalVoiceError(
                f"the local voice speaks with the voice set in Settings ({self._voice}); it cannot switch to {cfg.voice} at start"
            )
        if self._language_built is not None and cfg.language != self._language_built:
            raise LocalVoiceError(
                f"the local voice listens in the language set in Settings ({self._language_built}); "
                f"it cannot switch to {cfg.language} at start"
            )
        stt, tts, talk = self._stt, self._tts, self._talk
        try:
            async with asyncio.timeout(stt.load_timeout_s):
                await stt.load()
        except TimeoutError:
            raise LocalVoiceError(f"the speech engine {stt.engine} did not load within {stt.load_timeout_s:g} s") from None
        except SpeechError as exc:
            raise LocalVoiceError(exc.reason) from exc
        late = f"the speech engine {tts.engine} did not load"
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_S):
                await tts.load()
                late = f"the talk model {talk.model} did not answer"
                await talk.check()
        except TimeoutError:
            raise LocalVoiceError(f"{late} within {CHECK_TIMEOUT_S:g} s") from None
        except (SpeechError, TalkError) as exc:
            raise LocalVoiceError(exc.reason) from exc
        self._turn_models = None if self._load_turn is None else await self._load_turn()
        if self._turn_models is not None:
            settings = replace(self._vad_settings, end_silence_ms=UNFINISHED_SILENCE_MS, pauses_ms=tuple(FINISHED_AT) + ((240,) if self._predict else ()))
            self._vad_settings = settings
            self._vad = Vad(settings, self._turn_models.speech_gate())
        self.adaptive.private = cfg.private_voice
        self._direct_read = cfg.direct_read
        self._known_skill = cfg.known_skill
        self._instructions = cfg.instructions
        # Converted once, so the start of every request stays the same and a server can reuse its prompt cache.
        self._tools = [
            {"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}}
            for t in cfg.tools
        ]
        self._language = cfg.language
        self._vocabulary = list(cfg.vocabulary)
        self._instance = next(_instances)
        self._state = "connected"
        self._last_audio = self._clock()
        self._spawn(self._watch_mute())
        self._emit(Ready(f"local-{self._instance}", recv_t_us=now_us()))

    async def send_audio(self, pcm: bytes) -> None:
        self._require_connected("send_audio")
        self._last_audio = self._clock()
        for event in self._vad.feed(pcm):
            self._on_vad(event)

    async def send_image(self, jpeg: bytes) -> bool:
        """The local voice takes no images: zoom reads a shared window through look_closely."""
        self._require_connected("send_image")
        return False

    async def clear_images(self) -> None:
        self._require_connected("clear_images")

    async def send_text(self, text: str, kind: TextKind) -> None:
        self._require_connected("send_text")
        if kind == "user":
            self._stop_for_input()
            if self._pending_stt:
                # Said before it was typed: it joins the conversation after those words.
                self._pending_stt[-1].typed_after.append(text)
                return
            self.adaptive.begin(text)
            self._append_user(text, "typed")
            self._want_reply = True
            self._settle()
        elif kind == "notify":
            self._notify_queue.append(text)
            self._maybe_reply()
        else:
            self._append_user(text, "context")

    async def send_tool_result(
        self, call_id: str, name: str, result: dict[str, Any], scheduling: ToolScheduling
    ) -> bool:
        self._require_connected("send_tool_result")
        owner = self._open_calls.get(call_id)
        if owner is None:
            return False
        index = self._index(owner)
        if index is None:
            raise RuntimeError(f"tool call {call_id} is open but its message left the conversation")
        ids = {call["id"] for call in owner.get("tool_calls", ())}
        index += 1
        while index < len(self._history) and self._history[index]["role"] == "tool" and self._history[index]["tool_call_id"] in ids:
            index += 1
        self._history.insert(index, {"role": "tool", "tool_call_id": call_id, "content": json.dumps(result)})
        del self._open_calls[call_id]
        if scheduling == "when_idle":
            self._held.append((call_id, scheduling))
        elif scheduling == "interrupt":
            self._stop_for_input()
            self._held.append((call_id, scheduling))
            self._want_reply = True
        self._maybe_reply()
        return True

    def withdraw_tool_results(self) -> tuple[str, ...]:
        withdrawn: list[str] = []
        kept: list[tuple[str, ToolScheduling]] = []
        for call_id, scheduling in self._held:
            owner = self._owner(call_id)
            if scheduling != "when_idle" or owner is None:
                kept.append((call_id, scheduling))
                continue
            result = self._result(call_id)
            if result is not None:
                self._delete(result)
            self._open_calls[call_id] = owner
            withdrawn.append(call_id)
        self._held = kept
        return tuple(withdrawn)

    async def interrupt(self, played_ms: int, *, response: int | None) -> None:
        self._require_connected("interrupt")
        if response is None:
            self._discard()
            return
        reply = self._reply
        if reply is not None and reply.number == response:
            self._stop_for_input()
            self._cut(response, played_ms)
            self._settle()
        elif response in self._spoken:
            self._cut(response, played_ms)

    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            event = await self._queue.get()
            yield event
            if isinstance(event, Closed):
                return

    async def close(self) -> None:
        """Stop every task of this instance (a running ``say`` ends with its task); the engines stay loaded."""
        if self._state == "closed":
            return
        was_connected = self._state == "connected"
        self._state = "closed"
        self._reply = None
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if was_connected:
            self._emit(Closed("closed by the brain", recv_t_us=now_us()))

    # Speech in.

    async def _recognize(self, pcm: bytes, retained_ms: int) -> str:
        """Give Qwen a clean ending. Retry ambiguous endings with the original quiet frames."""
        tail = retained_ms // FRAME_MS * FRAME_BYTES if self._predict else 0
        if not tail or len(pcm) <= tail:
            return await self._stt.transcribe(pcm, language=self._language, vocabulary=self._vocabulary)
        raw = await self._stt.transcribe(pcm[:-tail] + bytes(tail), language=self._language, vocabulary=self._vocabulary)
        if not self._language.lower().startswith("en") or not self._direct_read:
            return raw
        # Restore trailing consonants only for explicit, approval-gated edits.
        # VAD kept 120 ms of audio. Pad the second decode without waiting on the mic.
        if not self.adaptive.private and self._tools:
            enabled = {t["function"]["name"] for t in self._tools}
            graph = "knowledge_graph" in enabled and re.fullmatch(
                r"in my knowledge,? graph,? links? [\w '-]+ to ([\w-]+) with the relationship [\w-]+[.! ]*",
                raw.strip(), re.I)
            edit = "revise_reminder" in enabled and re.fullmatch(
                r"change the message of my last reminder to [\w '-]+[.! ]*", raw.strip(), re.I)
            if graph or edit:
                hints = list(self._vocabulary)
                if graph:
                    hints.extend(["knowledge graph link", "relationship", "manages", "owns", "uses", "leads",
                                  "works with", "reports to", "visits"])
                try:
                    other = await self._stt.transcribe(pcm + bytes(200 // FRAME_MS * FRAME_BYTES),
                                                       language=self._language, vocabulary=hints)
                except SpeechError:
                    return raw
                if edit and other.strip().rstrip(".! ").casefold() == raw.strip().rstrip(".! ").casefold() + "s":
                    return other
                if graph and re.fullmatch(
                        r"in my knowledge graph,? link [\w'-]+ to " + re.escape(graph[1])
                        + r' with the relationship "?[\w-]+[.!" ]*', other.strip(), re.I):
                    return other
        # Do not reinterpret a valid action or switch the verb on a second pass.
        short = re.fullmatch(r"(what(?: is|'s) in (?:my|the) local [\w-]+)[.?! ]*", raw.strip(), re.I)
        # A missing saved skill may have lost its last consonant. Require independent
        # acoustic evidence and an existing name. The normal named approval still applies.
        skill = None
        if self._known_skill and not self.adaptive.private:
            from jarvis.tools.skills import command
            request = command(raw)
            if (request and request["operation"] in ("run", "delete")
                    and len(request["name"]) >= 3 and not self._known_skill(request["name"])):
                skill = request
        if (short or skill) and any(pcm[-tail:]):
            try:
                other = await self._stt.transcribe(pcm, language=self._language, vocabulary=self._vocabulary)
            except SpeechError:
                return raw
            if short and re.fullmatch(re.escape(short[1]) + r"[.?]? note[.?! ]*", other.strip(), re.I):
                return other
            if skill and self._known_skill:
                candidate = command(other)
                if (candidate and candidate["operation"] == skill["operation"]
                        and candidate["name"][:2] == skill["name"][:2]
                        and self._known_skill(candidate["name"])):
                    return other
        return raw

    async def _preview_turn(self, pcm):
        # Only local inference and pure argument preparation. Never dispatch a provisional tool.
        try:
            raw = await self._recognize(pcm, self._vad_settings.tail_ms)
            proposal = self._direct_read(clean_transcript(raw)) if self._direct_read else None
            return raw, proposal
        except Exception:
            return None  # the normal final transcription owns error reporting

    def _on_vad(self, event: VadEvent) -> None:
        if event.kind == "start":
            self._utterance = True
            self._emit(SpeechStarted(recv_t_us=now_us()))
            self._stop_for_input()
            return
        if event.kind == "pause":
            if event.silence_ms == 240 and self._predict:
                cut = (event.silence_ms - self._vad_settings.tail_ms) // FRAME_MS
                pcm = event.pcm[:-cut * FRAME_BYTES] if cut else event.pcm
                if self._preview is None or self._preview[1].done():
                    self._preview = pcm, self._spawn(self._preview_turn(pcm))
            elif self._turn_models:
                self._spawn(self._end_if_finished(event))
            return
        self._utterance = False
        self._emit(SpeechStopped(recv_t_us=now_us()))
        self._pending_stt.append(_Pending(event.pcm, True, self._clock(), event.level_db, event.voiced_ms, event.silence_ms))
        if self._preview is not None:
            pcm, task = self._preview
            self._preview = None
            if pcm == event.pcm:
                self._pending_stt[-1].preview = task
            elif not task.done():
                task.cancel()
        if self._stt_task is None:
            self._stt_task = self._spawn(self._transcribe_pending())

    async def _end_if_finished(self, pause: VadEvent) -> None:
        assert self._turn_models is not None
        sure = await self._turn_models.finished(pause.pcm)
        if sure < FINISHED_AT[pause.silence_ms]:
            return
        end = self._vad.finish(pause.at)
        if end is not None:
            log.info("local voice: the turn sounds finished (%.2f) after %d ms of silence", sure, pause.silence_ms)
            self._on_vad(end)

    async def _transcribe_pending(self) -> None:
        while self._pending_stt:
            entry = self._pending_stt[0]
            started = self._clock()
            try:
                prepared = await entry.preview if entry.preview else None
                if prepared is not None:
                    raw, proposal = prepared
                    self.preview_hits += 1
                else:
                    raw = await self._recognize(entry.pcm, entry.retained_ms)
                    proposal = None
            except SpeechError as exc:
                self._pending_stt.popleft()
                self._emit(Error("speech_to_text_failed", False, exc.reason, recv_t_us=now_us()))
                self._emit(Transcript("user", "", True, recv_t_us=now_us()))
                self._append_typed(entry.typed_after)
                self._settle()
                continue
            self._pending_stt.popleft()
            text = clean_transcript(raw)
            # Speech-to-text writes these phrases for noise: a quiet or short sound is not taken as words.
            if is_noise_phrase(text) and (entry.level_db < QUIET_NOISE_DB or entry.voiced_ms < SHORT_NOISE_MS):
                text = ""
            self._emit(Transcript("user", text, True, recv_t_us=now_us()))
            quiet = self._language.lower().startswith("en") and re.fullmatch(
                r"(?:jarvis[, ]+)?(?:hold on|pause for a second|stop talking|let me finish)[.!? ]*", text, re.I)
            if entry.answer and quiet:
                self._want_reply = False
                self._turn = None
            elif entry.answer and text:
                self._prepared = (text, proposal)
                self.adaptive.begin(text)
                self._append_user(text, "speech")
                self._want_reply = True
                self._turn = _Turn(
                    speech_ms=len(entry.pcm) // 2 * 1000 // IN_RATE, stt_ms=_ms(self._clock() - started), t_end=entry.t_end
                )
            self._append_typed(entry.typed_after)
            self._settle()
        self._stt_task = None

    async def _watch_mute(self) -> None:
        end_bytes = (-(-self._vad_settings.end_silence_ms // FRAME_MS) + 1) * FRAME_BYTES
        while True:
            await self._sleep(MUTE_POLL_S)
            if self._utterance and self._clock() - self._last_audio >= MUTE_AFTER_S:
                # The silence a muted mic does not send: the utterance ends as it would at the end of a turn.
                log.info("local voice: no mic audio for %.1f s, so the utterance ends", MUTE_AFTER_S)
                for event in self._vad.feed(bytes(end_bytes)):
                    self._on_vad(event)

    # Replies.

    def _quiet(self) -> bool:
        return not self._utterance and not self._pending_stt and self._reply is None

    def _maybe_reply(self) -> None:
        if not self._quiet():
            return
        settled = not self._open_calls
        if settled and self._notify_queue:
            self._append_user(self._notify_queue.popleft(), "notify")
            self._want_reply = True
        if self._want_reply or (settled and self._held):
            answers, self._held = self._held, []
            self._want_reply = False
            turn, self._turn = self._turn, None
            reply = _Reply(answers=answers, turn=turn, started=self._clock())
            self._reply = reply
            reply.task = self._spawn(self._run_reply(reply))

    def _settle(self) -> None:
        """Start a reply if one is due; else, with nothing pending, tell the session the model is idle."""
        self._maybe_reply()
        if self._quiet():
            self._emit(Idle(recv_t_us=now_us()))

    def _record_calls(self, reply: _Reply, text: str, proposals: tuple[TalkCall, ...]) -> None:
        calls = [(self._next_call_id(), call) for call in proposals]
        message = self._message(reply)
        message["content"] = text or None
        if calls:
            message["tool_calls"] = [
                {"id": call_id, "type": "function", "function": {"name": call.name, "arguments": json.dumps(call.args)}}
                for call_id, call in calls
            ]
        for call_id, call in calls:
            self._open_calls[call_id] = message
            self._emit(ToolCall(call_id, call.name, dict(call.args), recv_t_us=now_us()))

    def _repeated_invalid_call(self, answered: list[str], calls: tuple[TalkCall, ...]) -> bool:
        """Allow corrected arguments, but stop an identical schema failure on the same turn."""
        if len(answered) != 1 or len(calls) != 1:
            return False
        result = self._result(answered[0])
        owner = self._owner(answered[0])
        if result is None or self._history[-1] is not result or not owner or len(owner["tool_calls"]) != 1:
            return False
        previous = owner["tool_calls"][0]["function"]
        error = json.loads(result["content"]).get("error")
        return (isinstance(error, str) and error.startswith(("Missing required fields for ", "Unknown fields for "))
                and calls[0].name == previous["name"] and calls[0].args == json.loads(previous["arguments"]))

    def _confirmed_action(self, answered: list[str]) -> str | None:
        """Acknowledge a standalone success using the action actually performed."""
        if len(answered) != 1 or not self._language.lower().startswith("en"):
            return None
        result = self._result(answered[0])
        if result is None or self._history[-1] is not result:
            return None
        owner = self._owner(answered[0])
        if not owner or len(owner["tool_calls"]) != 1 or owner.get("content"):
            return None
        data = json.loads(result["content"])
        fn = owner["tool_calls"][0]["function"]
        if error := data.get("error"):
            if owner is self._direct_owner and fn["name"] == "voice_skill":
                if error == "Skill cancelled.":
                    return "Skill cancelled."
                if error == "No such suggestion or saved skill.":
                    request = json.loads(fn["arguments"])
                    if request.get("operation") == "save":
                        return "There's no pending skill suggestion."
                    return f"I couldn't find a skill called {request['name']}. Please check the name."
            return None
        tool = data.get("routed_tool", fn["name"])
        if tool == fn["name"] and not self.adaptive.private:
            args = json.loads(fn["arguments"])
            index = self._index(owner)
            if index and self._origins.get(id(self._history[index - 1])) == "speech":
                request = self._history[index - 1]["content"]
                if owner is self._direct_owner and (text := direct_result(tool, args, data, request)):
                    return text
                if text := standalone_result(request, tool, data):
                    return text
        if tool == "defer_lookup" and data.get("saved"):
            return "Saved for later."
        if tool == "schedule_task" and data.get("kind") == "reminder" and data.get("verified") is True:
            return "Reminder set."
        jobs = data.get("jobs")
        if (data.get("status") == "started" and isinstance(jobs, list) and jobs and data.get("job") == jobs[0]
                and all(isinstance(job, str) and job.startswith("lookup-") for job in jobs)):
            return "Started."
        return None

    async def _run_reply(self, reply: _Reply) -> None:
        del self.routes[:-255]
        answered = [call_id for call_id, _ in reply.answers]
        self._trim(HISTORY_MAX_CHARS, keep=answered)
        stream = SentenceStream()

        def on_text(text: str) -> None:
            if self._reply is not reply:
                return  # stopped meanwhile
            for part in stream.feed(text):
                self._say(reply, part)

        retried = False
        try:
            if (not answered and not reply.turn and self._history
                    and self._origins.get(id(self._history[-1])) == "notify"):
                notice = self._history[-1]["content"]
                if notice.startswith(REMINDER_PREFIX) and notice.endswith('"'):
                    message = notice[len(REMINDER_PREFIX):-1].strip()
                    if message:
                        self.routes.append("reminder")
                        self._say(reply, message)
                        await self._speech_done(reply, message)
                        return
            if (not self.adaptive.private and reply.turn and not answered and not self._open_calls
                    and self._history and self._origins.get(id(self._history[-1])) == "speech"):
                request = self._history[-1]["content"]
                if (self._language.lower().startswith("en")
                        and re.fullmatch(r"(?:please )?(?:say that again|repeat that|repeat your last answer)[.!? ]*", request, re.I)):
                    previous = next((m.get("content") for m in reversed(self._history[:-1])
                                     if m["role"] == "assistant" and m.get("content") and not m.get("tool_calls")), None)
                    if previous:
                        self.routes.append("repeat")
                        self._say(reply, previous)
                        await self._speech_done(reply, previous)
                        return
                if self._language.lower().startswith("en") and (answer_text := fast_answer(request)):
                    self.routes.append("arithmetic")
                    self._say(reply, answer_text)
                    await self._speech_done(reply, answer_text)
                    return
                prepared = getattr(self, "_prepared", None)
                proposal = prepared[1] if prepared and prepared[0] == request else None
                if not proposal and self._direct_read:
                    proposal = self._direct_read(request)
                if proposal and any(t["function"]["name"] == proposal[0] for t in self._tools):
                    self.routes.append("direct")
                    self._record_calls(reply, "", (TalkCall(*proposal),))
                    self._direct_owner = reply.assistant
                    self._end_reply(reply, heard=False)
                    return
            if confirmation := self._confirmed_action(answered):
                self._say(reply, confirmation)
                await self._speech_done(reply, confirmation)
                return
            while True:
                started = self._clock()
                try:
                    answer = await self.adaptive.reply(self._request(answered), self._tools, on_text)
                    self.routes.append(self.adaptive.route)
                except TalkError as exc:
                    if exc.too_long and not retried and not reply.said:
                        retried = True
                        self._trim(self._history_chars() // 2, keep=answered)
                        log.warning(CONTEXT_FULL)
                        continue
                    await self._talk_failed(reply, exc.reason)
                    return
                break
            self._emit_usage(answer)
            if self._reply is not reply:
                return
            self._note_talk_time(reply, _ms(self._clock() - started), answer)
            text = spoken_text(answer.text)
            if self._repeated_invalid_call(answered, answer.calls):
                if not reply.said:
                    self._say(reply, "I couldn't run that step. The tool arguments were invalid.")
                await self._speech_done(reply, " ".join(reply.said))
                return
            if not text and not answer.calls:
                if answer.finish == "max_tokens":
                    reason = (
                        f"the talk model {self._talk.model} used all 512 tokens before answering (it may be thinking): "
                        "choose an instruct model"
                    )
                else:
                    reason = f"the talk model {self._talk.model} gave an empty answer"
                await self._talk_failed(reply, reason)
                return
            self._record_calls(reply, text, answer.calls)
            # A model that gave nothing piece by piece is spoken from its whole answer.
            for part in stream.finish() if reply.said else sentences(text):
                self._say(reply, part)
            if not reply.said:
                self._end_reply(reply, heard=False)
                return
            await self._speech_done(reply, text)
        finally:
            if reply.speech is not None:
                await _drop(reply.speech)

    def _message(self, reply: _Reply) -> dict[str, Any]:
        """The reply's assistant message, in the conversation from its first sentence on."""
        if reply.assistant is None:
            reply.assistant = {"role": "assistant", "content": None}
            self._history.append(reply.assistant)
        return reply.assistant

    def _say(self, reply: _Reply, part: str) -> None:
        """Speak ``part`` after what the reply says already."""
        reply.said.append(part)
        if not reply.fixed:
            self._message(reply)["content"] = " ".join(reply.said)
        reply.parts.put_nowait(part)
        if reply.speech is None:
            reply.phase = "speaking"
            reply.first_sentence_ms = _ms(self._clock() - reply.started)
            reply.speech = asyncio.ensure_future(self._speak(reply))

    async def _speech_done(self, reply: _Reply, text: str) -> None:
        """Nothing more to say: wait for the end of the speech. ``text``: the whole answer."""
        reply.parts.put_nowait(None)
        reply.text.set_result(text)
        assert reply.speech is not None
        await reply.speech

    async def _talk_failed(self, reply: _Reply, reason: str) -> None:
        self._emit(Error("talk_failed", False, reason, recv_t_us=now_us()))
        if reply.said:
            # The model broke off part-way: what it said stands.
            await self._speech_done(reply, " ".join(reply.said))
            return
        unheard = [call_id for call_id, _ in reply.answers]
        reply.answers = []
        self._remove_unheard(unheard)
        reply.fixed = True
        self._say(reply, TALK_FAILED_SPEECH)
        await self._speech_done(reply, TALK_FAILED_SPEECH)

    async def _speak(self, reply: _Reply) -> None:
        """Speak the parts of ``reply`` as they come, up to the None that ends them."""
        loop = asyncio.get_running_loop()
        chunk_bytes = 2 * CHUNK_SAMPLES
        due: float | None = None
        synth_started = self._clock()
        # The sentences are made ahead, in order, while the audio already made is emitted.
        queue: asyncio.Queue[tuple[str, bytes | None, list[int]] | SpeechError | None] = asyncio.Queue()
        producer = asyncio.ensure_future(self._synthesize_all(reply.parts, queue))
        try:
            new_sentence = True
            while (item := await queue.get()) is not None:
                if isinstance(item, SpeechError):
                    self._synthesis_failed(reply, await reply.text, item.reason)
                    return
                part, pcm, made = item
                if pcm is None:
                    self._emit(Transcript("model", part, True, response=reply.number, recv_t_us=now_us()))
                    new_sentence = True
                    continue
                if reply.number is None:
                    reply.synth_ms = _ms(self._clock() - synth_started)
                for offset in range(0, len(pcm), chunk_bytes):
                    now = loop.time()
                    if due is None or due < now:
                        due = now
                    elif due > now:
                        await asyncio.sleep(due - now)
                    chunk = pcm[offset : offset + chunk_bytes]
                    due += len(chunk) / 2 / OUT_RATE / self._pace
                    self._audio_out(reply, part, chunk, made if new_sentence else None)
                    new_sentence = False
        finally:
            await _drop(producer)
        assert reply.number is not None
        spoken = self._spoken[reply.number]
        spoken.ended = True
        self._emit(ResponseDone(reply.number, spoken.total, recv_t_us=now_us()))
        self._log_turn(reply)
        self._end_reply(reply, heard=not reply.fixed)

    async def _synthesize_all(self, parts: asyncio.Queue[str | None], queue: asyncio.Queue[Any]) -> None:
        """Put each sentence's audio on ``queue`` as (sentence, pcm, made) chunks, then (sentence, None, made); then None.

        ``made`` is [the sentence's samples made so far], updated as more come, so a cut weighs the whole sentence.

        An engine with ``stream`` gives a sentence chunk by chunk; any other gives it whole.
        A SpeechError is put on the queue in place of the rest.
        """
        stream = getattr(self._tts, "stream", None)
        try:
            while (part := await parts.get()) is not None:
                made = [0]
                chunks = stream(part) if stream is not None else _whole(self._tts.synthesize(part))
                async for pcm in chunks:
                    if pcm:
                        made[0] += len(pcm) // 2
                        queue.put_nowait((part, pcm, made))
                if not made[0]:
                    raise SpeechError(f"the speech engine {self._tts.engine} gave no audio for a sentence")
                queue.put_nowait((part, None, made))
        except SpeechError as exc:
            queue.put_nowait(exc)
            return
        queue.put_nowait(None)

    def _audio_out(self, reply: _Reply, part: str, chunk: bytes, made: list[int] | None) -> None:
        """Emit a chunk; ``made`` starts a new sentence."""
        if reply.number is None:
            self._last_number += 1
            reply.number = self._last_number
            answers = [call_id for call_id, _ in reply.answers]
            self._spoken[reply.number] = _Spoken(assistant=reply.assistant, answers=answers)
            while len(self._spoken) > SPOKEN_KEPT:
                self._spoken.popitem(last=False)
            if reply.turn is not None:
                reply.first_audio_ms = _ms(self._clock() - reply.turn.t_end)
        spoken = self._spoken[reply.number]
        if made is not None:
            # ponytail: a sentence still being made is weighed by what was made so far, so a cut inside it counts
            # a little too much as heard; Qwen3-TTS makes ~3x real time, so it is rarely unfinished at a cut
            spoken.sentences.append((part, made))
        spoken.total += len(chunk) // 2
        self._emit(AudioOut(chunk, reply.number, recv_t_us=now_us()))

    def _synthesis_failed(self, reply: _Reply, text: str, reason: str) -> None:
        """Keep what was spoken; with nothing spoken, show the answer as text. Never speaks TALK_FAILED_SPEECH."""
        self._emit(Error("text_to_speech_failed", False, reason, recv_t_us=now_us()))
        if reply.number is None:
            self._emit(Transcript("model", text, True, recv_t_us=now_us()))
            self._end_reply(reply, heard=False)
            return
        spoken = self._spoken[reply.number]
        spoken.ended = True
        self._emit(ResponseDone(reply.number, spoken.total, recv_t_us=now_us()))
        if not reply.fixed:
            self._set_content(reply.assistant, " ".join(sentence for sentence, _ in spoken.sentences))
        self._end_reply(reply, heard=not reply.fixed)

    def _end_reply(self, reply: _Reply, *, heard: bool) -> None:
        if self._reply is reply:
            self._reply = None
        if heard and self._history:
            self._heard_mark = self._history[-1]
        self._settle()

    def _stop_for_input(self) -> None:
        """Stop the running reply because new input came (speech, typed text, an "interrupt" result)."""
        reply = self._reply
        if reply is None:
            return
        self._reply = None
        assert reply.task is not None
        reply.task.cancel()
        if reply.number is not None:
            # The user heard part of it: the session cuts it by number.
            self._emit(Interrupted(reply.number, recv_t_us=now_us()))
            return
        if reply.fixed:
            return
        # Nothing of it was heard: it is answered again, with what it answered.
        self._set_content(reply.assistant, "")
        self._held = reply.answers + self._held
        self._want_reply = True
        if self._turn is None:
            self._turn = reply.turn

    def _discard(self) -> None:
        """interrupt(0, None): drop the running reply, the turn in progress and everything queued."""
        if self._preview:
            self._preview[1].cancel()
            self._preview = None
        self._prepared = None
        reply = self._reply
        if reply is not None:
            self._reply = None
            assert reply.task is not None
            reply.task.cancel()
            if reply.number is not None:
                self._emit(Interrupted(reply.number, recv_t_us=now_us()))
            else:
                if not reply.fixed:
                    self._set_content(reply.assistant, "")
                self._remove_unheard(call_id for call_id, _ in reply.answers)
        held, self._held = self._held, []
        self._remove_unheard(call_id for call_id, _ in held)
        for entry in self._pending_stt:
            entry.answer = False
            # Typed text is kept, as typed text is at a discard, and not answered.
            for text in entry.typed_after:
                self.adaptive.begin(text)
                self._append_user(text, "typed")
            entry.typed_after.clear()
        self._vad.reset()
        if self._utterance:
            self._utterance = False
            self._emit(SpeechStopped(recv_t_us=now_us()))
        # What was said after the last reply the user heard, and that no answer follows, is not answered
        # later (such as the stop phrase). A question a reply already answered with tool calls stays.
        marks = [self._index(self._heard_mark) if self._heard_mark is not None else None]
        marks += [index for index, message in enumerate(self._history) if message["role"] == "assistant"][-1:]
        start = max((mark + 1 for mark in marks if mark is not None), default=0)
        for message in self._history[start:]:
            if message["role"] == "user" and self._origins.get(id(message)) == "speech":
                self._delete(message)
        self._notify_queue.clear()
        self._want_reply = False
        self._turn = None
        self._emit(Idle(recv_t_us=now_us()))

    def _cut(self, number: int, played_ms: int) -> None:
        spoken = self._spoken.get(number)
        if spoken is None or spoken.cut:
            return
        played = played_ms * OUT_RATE // 1000
        if spoken.ended and played >= spoken.total:
            return
        spoken.cut = True
        heard: list[str] = []
        offset = 0
        for sentence, made in spoken.sentences:
            samples = made[0]
            if offset + samples <= played:
                heard.append(sentence)
            elif offset < played:
                words = heard_words(sentence, played - offset, samples, whole=True)
                if words:
                    heard.append(words)
                break
            else:
                break
            offset += samples
        text = " ".join(heard)
        self._set_content(spoken.assistant, text)
        self._emit(Transcript("model", text, True, response=number, cut=True, recv_t_us=now_us()))
        if text:
            if spoken.assistant is not None and self._index(spoken.assistant) is not None:
                self._heard_mark = spoken.assistant
            elif self._history:
                self._heard_mark = self._history[-1]
        elif spoken.answers:
            self._remove_unheard(spoken.answers)

    # The conversation.

    def _request(self, answered: list[str]) -> list[dict[str, Any]]:
        """The system message and the history, with a "still running" result after each open call.

        ``answered`` are the calls whose results this reply answers. When the history ends with an assistant
        message (a result came in after a later answer), a note asks for the answer; it is never stored,
        because a request that ends with an assistant message asks the model to go on with that message.
        """
        messages: list[dict[str, Any]] = [{"role": "system", "content": self._instructions}]
        history = self._history
        index = 0
        while index < len(history):
            message = history[index]
            messages.append(message)
            index += 1
            calls = message.get("tool_calls") if message["role"] == "assistant" else None
            if not calls:
                continue
            ids = [call["id"] for call in calls]
            while index < len(history) and history[index]["role"] == "tool" and history[index]["tool_call_id"] in ids:
                messages.append(history[index])
                index += 1
            messages.extend(
                {"role": "tool", "tool_call_id": call_id, "content": STILL_RUNNING}
                for call_id in ids
                if self._open_calls.get(call_id) is message
            )
        names = sorted({name for call_id in answered if (name := self._call_name(call_id)) is not None})
        if names and messages[-1]["role"] == "assistant":
            messages.append({"role": "user", "content": result_note(names)})
        # A copy: the history changes while the talk call runs.
        return copy.deepcopy(messages)

    def _append_typed(self, texts: list[str]) -> None:
        """Text typed while an utterance waited for speech to text, after that utterance's words."""
        for text in texts:
            self.adaptive.begin(text)
            self._append_user(text, "typed")
            self._want_reply = True

    def _append_user(self, text: str, origin: Origin) -> None:
        message = {"role": "user", "content": text}
        self._history.append(message)
        self._origins[id(message)] = origin

    def _index(self, message: dict[str, Any] | None) -> int | None:
        return next((i for i, m in enumerate(self._history) if m is message), None)

    def _delete(self, message: dict[str, Any]) -> None:
        index = self._index(message)
        if index is None:
            return
        if message is self._heard_mark:
            self._heard_mark = self._history[index - 1] if index > 0 else None
        del self._history[index]
        self._origins.pop(id(message), None)

    def _set_content(self, message: dict[str, Any] | None, text: str) -> None:
        """Make an assistant message hold ``text``; one with neither text nor calls leaves the conversation."""
        if message is None or self._index(message) is None:
            return
        if text:
            message["content"] = text
        elif "tool_calls" in message:
            message["content"] = None
        else:
            self._delete(message)

    def _owner(self, call_id: str) -> dict[str, Any] | None:
        return next(
            (m for m in self._history if m["role"] == "assistant" and any(c["id"] == call_id for c in m.get("tool_calls", ()))),
            None,
        )

    def _call_name(self, call_id: str) -> str | None:
        owner = self._owner(call_id)
        if owner is None:
            return None
        return next(call["function"]["name"] for call in owner["tool_calls"] if call["id"] == call_id)

    def _result(self, call_id: str) -> dict[str, Any] | None:
        return next((m for m in self._history if m["role"] == "tool" and m["tool_call_id"] == call_id), None)

    def _remove_unheard(self, call_ids: Iterable[str]) -> None:
        """Remove calls and their results that the user heard no reply to, and tell the session."""
        for call_id in list(call_ids):
            result = self._result(call_id)
            if result is not None:
                self._delete(result)
            owner = self._owner(call_id)
            if owner is not None:
                owner["tool_calls"] = [c for c in owner["tool_calls"] if c["id"] != call_id]
                if not owner["tool_calls"]:
                    del owner["tool_calls"]
                    if not owner.get("content"):
                        self._delete(owner)
            self._emit(ToolResultRemoved(call_id, UNHEARD_REASON, recv_t_us=now_us()))

    def _history_chars(self) -> int:
        return sum(_chars(message) for message in self._history)

    def _trim(self, max_chars: int, *, keep: Iterable[str]) -> None:
        """Drop the oldest messages until at most HISTORY_MAX_MESSAGES and ``max_chars`` are left.

        The history is cut only right before a user message, so a call and its results go together, and
        never at or after an assistant message that holds an open call, a call in ``keep`` (the results the
        reply answers) or a call whose result is held for a later reply. When no cut meets both bounds, the
        latest allowed cut is taken.
        """
        history = self._history
        chars = self._history_chars()
        if len(history) <= HISTORY_MAX_MESSAGES and chars <= max_chars:
            return
        calls = [*keep, *(call_id for call_id, _ in self._held)]
        kept = [*self._open_calls.values(), *(owner for call_id in calls if (owner := self._owner(call_id)) is not None)]
        owners = [i for i, m in enumerate(history) if any(m is owner for owner in kept)]
        limit = owners[0] if owners else len(history)
        cut = 0
        dropped = 0
        for index in range(1, limit):
            dropped += _chars(history[index - 1])
            if history[index]["role"] != "user":
                continue
            cut = index
            if len(history) - index <= HISTORY_MAX_MESSAGES and chars - dropped <= max_chars:
                break
        for message in history[:cut]:
            self._delete(message)

    def _next_call_id(self) -> str:
        self._call_count += 1
        return f"local-{self._instance}-{self._call_count}"

    # Usage and the log.

    def _emit_usage(self, answer: TalkReply) -> None:
        text_in = answer.usage.input_tokens + answer.usage.cache_read_input_tokens
        tokens = {"text_in": text_in, "text_out": answer.usage.output_tokens}
        if answer.cost_usd is not None:
            tokens["cost_micro_usd"] = round(answer.cost_usd * 1e6)
        self._emit(Usage(tokens, text_in, recv_t_us=now_us()))

    def _note_talk_time(self, reply: _Reply, talk_ms: int, answer: TalkReply) -> None:
        reply.cold = not self._talk_times or talk_ms > 2 * statistics.median(self._talk_times)
        self._talk_times.append(talk_ms)
        reply.talk_ms = talk_ms
        reply.prompt_tokens = answer.usage.input_tokens + answer.usage.cache_read_input_tokens
        reply.out_tokens = answer.usage.output_tokens

    def _log_turn(self, reply: _Reply) -> None:
        """The timings of a reply to speech, once it is spoken. Sizes and times only, never words."""
        turn = reply.turn
        if turn is None or reply.fixed:
            return
        log.info(
            "local voice turn %d: speech %d ms, to text %d ms (%s), first sentence %d ms, whole reply %d ms (%s, prompt %d tokens, "
            "%d out)%s, first audio %d ms after it (%s), total %d ms",
            reply.number, turn.speech_ms, turn.stt_ms, self._stt.engine, reply.first_sentence_ms, reply.talk_ms, self._talk.model,
            reply.prompt_tokens, reply.out_tokens, ", cold" if reply.cold else "", reply.synth_ms, self._tts.engine,
            reply.first_audio_ms,
        )

    # Plumbing.

    def _require_connected(self, method: str) -> None:
        if self._state != "connected":
            raise BackendClosedError(f"LocalVoiceBackend.{method} called while {self._state}")

    def _emit(self, event: LiveEvent) -> None:
        self._queue.put_nowait(event)

    def _spawn(self, coro: Any) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)
        return task

    def _task_done(self, task: asyncio.Task[None]) -> None:
        """A task that fails ends the backend: the session reports it and the user can start again."""
        self._tasks.discard(task)
        if task.cancelled() or task.exception() is None or self._state != "connected":
            return
        exc = task.exception()
        log.error("local voice failed", exc_info=exc)
        self._state = "closed"
        self._reply = None
        for other in list(self._tasks):
            other.cancel()
        self._emit(Error("local_voice_failed", True, f"the local voice stopped: {type(exc).__name__}", recv_t_us=now_us()))
        self._emit(Closed("the local voice stopped after an error", recv_t_us=now_us()))


def result_note(names: list[str]) -> str:
    """The note that asks the talk model to answer results that came in after its last answer."""
    if len(names) == 1:
        return f"(The result of {names[0]} came in above. Tell the user what it says.)"
    return f"(The results of {', '.join(names[:-1])} and {names[-1]} came in above. Tell the user what they say.)"


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


def _chars(message: dict[str, Any]) -> int:
    content = message.get("content")
    count = len(content) if isinstance(content, str) else 0
    return count + sum(len(call["function"]["arguments"]) for call in message.get("tool_calls", ()))


async def _whole(pcm: Awaitable[bytes]) -> AsyncIterator[bytes]:
    yield await pcm


async def _drop(task: asyncio.Task[Any]) -> None:
    """Cancel a synthesis nobody needs any more and wait for it, so its process is stopped."""
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def direct_result(tool, args, data, request=""):
    """Speak short literal values only after the normal tool dispatcher returned success."""
    def value(note):
        if isinstance(note, dict) and note.get("found") is True:
            text = note.get("text")
            if isinstance(text, str) and re.fullmatch(r"[\w-]+(?: [\w-]+){0,3}", text) and len(text) <= 48:
                return text

    if (tool == "mcp_call" and args.get("server") == "workspace" and args.get("tool") == "note_save"
            and data.get("verified") is True):
        return "Saved and verified."
    if (tool == "mcp_call" and data.get("operation") == "read" and not data.get("truncated")
            and not data.get("error") and re.search(r"\bm\s*c\s*p server to (?:get|read)\b", request, re.I)):
        try:
            params = json.loads(args.get("arguments", ""))
            payload = json.loads(data.get("untrusted_data", ""))
        except (TypeError, ValueError):
            return None
        if (isinstance(params, dict) and set(params) == {"key"}
                and isinstance(payload, dict) and set(payload) == {"value"}):
            literal = payload["value"]
            if literal == "":
                return "The value is empty."
            if isinstance(literal, str) and re.fullmatch(r"[\w-]{1,32}", literal):
                return f"The value is {literal}."
    if tool in ("knowledge_graph", "screen_changes", "revise_reminder", "research_topics", "show_panel"):
        from jarvis.live.local_voice.insight_replies import insight_reply
        return insight_reply(tool, args, data, request)
    if tool == "recall_memory":
        matches = data.get("untrusted_matches")
        if isinstance(matches, list) and len(matches) == 1 and isinstance(matches[0], dict):
            fact = matches[0].get("text")
            topic = args.get("query", "")
            if topic and isinstance(fact, str) and re.fullmatch(
                    rf"My {re.escape(topic)} is [\w-]+(?: [\w-]+){{0,3}}[.]?", fact, re.I):
                return "Your " + fact[3:].rstrip(".") + "."
    if tool == "run_workflow" and data.get("status") == "condition_not_met":
        steps = data.get("steps", [])
        if (len(steps) == 1 and steps[0].get("tool") == "note_read"
                and steps[0].get("ok") and steps[0].get("data", {}).get("found") is False):
            return "Source note not found. Nothing was copied."
    if tool == "run_workflow" and data.get("status") == "completed":
        steps = data.get("steps", [])
        if (len(steps) == 2 and all(step.get("ok") for step in steps)
                and steps[0].get("tool") == "note_read" and steps[1].get("tool") == "note_save"
                and (steps[1].get("verification") or {}).get("status") == "verified"):
            return "Copied and verified."
        if (len(steps) == 2 and all(step.get("ok") for step in steps)
                and [step.get("tool") for step in steps] == ["drive_find", "calendar_agenda"]):
            if not all(isinstance(step.get("data"), dict) for step in steps):
                return None
            files = steps[0]["data"].get("files")
            events = steps[1]["data"].get("events")
            if (isinstance(files, list) and isinstance(events, list) and len(files) == len(events) == 1
                    and isinstance(files[0], dict) and isinstance(events[0], dict)):
                title, room = files[0].get("name"), events[0].get("location")
                if all(isinstance(x, str) and re.fullmatch(r"[\w .-]{1,60}", x) for x in (title, room)):
                    return f"File title, {title}. Room, {room}."
    if (tool == "mcp_call" and args.get("server") == "workspace" and data.get("operation") == "read"
            and not data.get("truncated")):
        try:
            payload = json.loads(data.get("untrusted_data", ""))
        except (TypeError, ValueError):
            return None
        if args.get("tool") == "note_read" and (text := value(payload)):
            return f"The note says {text}."
        if (args.get("tool") == "calendar_agenda" and isinstance(payload, dict)
                and re.search(r"\b(?:which|what) (?:room|location)\b", request, re.I)):
            events = payload.get("events")
            if isinstance(events, list) and len(events) == 1 and isinstance(events[0], dict):
                room = events[0].get("location")
                if isinstance(room, str) and re.fullmatch(r"[\w -]{1,48}", room):
                    return f"The location is {room}."
    if tool == "voice_skill" and args.get("name") == data.get("skill"):
        if args.get("operation") in ("save", "delete") and data.get("status") == args["operation"] + "d":
            return f"Skill {data['skill']} {data['status']}."
    if tool in ("run_workflow", "voice_skill") and data.get("status") == "completed":
        lines = []
        for step in data.get("steps", []):
            if not step.get("ok") or step.get("tool") != "note_read":
                return None
            text = value(step.get("data"))
            name = step.get("note_name")
            if not text or not isinstance(name, str) or not re.fullmatch(r"[\w-]{1,48}", name):
                return None
            lines.append(f"{name.capitalize()} says {text}.")
        if lines:
            if data.get("suggestion"):
                lines.append("Would you like to save this as a skill?")
            return " ".join(lines)


def standalone_result(request, tool, data):
    """Report the built-in verification for single actions. Leave explicit rechecks intact."""
    if (tool == "show_panel" and data.get("displayed") and not data.get("error")
            and len(data.get("untrusted_rows") or []) == 2 and re.fullmatch(
                r"(?:please )?show (?:a |me a )?(?:bar chart of [\w-]+ [\w-]+,? and [\w-]+ [\w-]+|"
                r"two[- ]row table with [\w-]+ paired with [\w-]+,? and [\w-]+ paired with [\w-]+)[.! ]*",
                request, re.I)):
        return "Here it is."
    if tool == "mac_open_app":
        app = data.get("app")
        if not isinstance(app, str) or not app or not re.fullmatch(
            r"(?:please )?(?:open|launch) " + re.escape(app) +
            r"(?: on my mac)?(?: and (?:verify|check)(?: that)? (?:it['’]s|it is) in front)?[.! ]*",
            request, re.I):
            return None
        status = data.get("verification", {}).get("status")
        if status == "verified" and data.get("verified") is True:
            return f"{app} is in front."
        if status in ("unknown", "mismatch") and data.get("verified") is False:
            return f"I couldn't verify that {app} is in front."
    if tool == "remember" and data.get("memory_id") and re.fullmatch(
            r"(?:please )?remember(?: for (?:next time|future chats))?[,]? (?:that )?[\w '-]{1,100}[.!]?",
            request, re.I) and not re.search(r"\b(?:and|then|also|instead|but|or|not|never)\b", request, re.I):
        return "Remembered."
    return None
