"""Two small models that hear better than loudness: Silero says whether a sound is speech, Smart Turn whether a
sentence sounds finished.

Silero is called 31 times a second inside the event loop, so it runs here in numpy (about 0.3 ms a call): MLX on the
GPU would wait for the other models, and ``mx.stream(mx.cpu)`` changes the device of every other thread too, which
breaks the models that run there. Smart Turn runs with MLX on the GPU, once or twice a turn (about 10 ms).

They come with the speech-to-text models of Settings (33 MB together). Without their files or the mlx-audio
package, ``turn_models`` gives None and the detector goes by loudness and a fixed silence, as before.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import MappingProxyType
from typing import Any

from jarvis.live.local_voice.base import IN_RATE, SpeechError
from jarvis.live.local_voice.stt_mlx import _audio, _import_package, check_downloads_off, hub_cache, turn_downloads_off

log = logging.getLogger(__name__)

SILERO = "mlx-community/silero-vad-v6"
SMART_TURN = "mlx-community/smart-turn-v3"
REVISIONS: Mapping[str, str] = MappingProxyType({  # repo -> the revision Jarvis was tested with
    SILERO: "2ebf4a5e10726a2e78ddd4d70eedfb6f1c33eb06",
    SMART_TURN: "74af1538ebace37b0fcc667a6a8a3d902d73eee0",
})
SPEECH_PROBABILITY = 0.5  # Silero's own threshold
CHUNK_BYTES = 2 * 512  # what Silero takes at 16 kHz: 32 ms
HEARD_BYTES = 2 * 8 * IN_RATE  # Smart Turn listens to the last 8 s


class Silero:
    """Silero VAD v6 at 16 kHz, from the MLX weights: a spectrum, four convolutions and an LSTM."""

    def __init__(self, folder: Path) -> None:
        from safetensors.numpy import load_file

        weights = load_file(str(folder / "model.safetensors"))
        self._w = {name.removeprefix("vad_16k."): value for name, value in weights.items() if name.startswith("vad_16k.")}

    def stream(self) -> Callable[[bytes], float]:
        """The probability of speech in each CHUNK_BYTES of one stream of audio."""
        import numpy as np

        w = self._w
        size = w["lstm.Wh"].shape[1]
        context, hidden, cell = np.zeros(64, np.float32), np.zeros(size, np.float32), np.zeros(size, np.float32)

        def conv(x: Any, name: str, stride: int = 1, pad: int = 1) -> Any:
            kernel = w[f"{name}.weight"]  # (out, width, in)
            x = np.pad(x, ((pad, pad), (0, 0)))
            windows = np.lib.stride_tricks.sliding_window_view(x, kernel.shape[1], axis=0)[::stride]  # (time, in, width)
            out = windows.transpose(0, 2, 1).reshape(len(windows), -1) @ kernel.reshape(len(kernel), -1).T
            return out + w[f"{name}.bias"] if f"{name}.bias" in w else out

        def sigmoid(x: Any) -> Any:
            return 1.0 / (1.0 + np.exp(-x))

        def hear(pcm: bytes) -> float:
            nonlocal context, hidden, cell
            chunk = _audio(pcm)
            x = np.concatenate([context, chunk])
            context = chunk[-64:]
            x = conv(np.pad(x, (0, 64), mode="reflect")[:, None], "stft_conv", stride=128, pad=0)
            half = x.shape[1] // 2
            x = np.sqrt(x[:, :half] ** 2 + x[:, half:] ** 2)
            for name, stride in (("conv1", 1), ("conv2", 2), ("conv3", 2), ("conv4", 1)):
                x = np.maximum(conv(x, name, stride), 0)
            out = []
            for step in x:
                i, f, g, o = np.split(w["lstm.Wx"] @ step + w["lstm.Wh"] @ hidden + w["lstm.bias"], 4)
                cell = sigmoid(f) * cell + sigmoid(i) * np.tanh(g)
                hidden = sigmoid(o) * np.tanh(cell)
                out.append(hidden)
            return float(sigmoid(conv(np.maximum(np.stack(out), 0), "final_conv", pad=0)).mean())

        return hear


class TurnModels:
    def __init__(self, silero: Silero, smart_turn: Any, pool: ThreadPoolExecutor) -> None:
        self._silero = silero
        self._smart_turn = smart_turn
        self._pool = pool

    def speech_gate(self) -> Callable[[bytes], bool]:
        """A listener for one stream of mic audio: called with each frame, it says whether that is speech."""
        probability = self._silero.stream()
        held = bytearray()
        speech = False

        def hear(frame: bytes) -> bool:
            nonlocal speech
            held.extend(frame)
            while len(held) >= CHUNK_BYTES:
                speech = probability(bytes(held[:CHUNK_BYTES])) >= SPEECH_PROBABILITY
                del held[:CHUNK_BYTES]
            return speech

        return hear

    async def finished(self, pcm: bytes) -> float:
        """How sure Smart Turn is, from 0 to 1, that the speaker is done. ``pcm`` ends with the silence so far."""
        return await asyncio.get_running_loop().run_in_executor(self._pool, self._finished, pcm[-HEARD_BYTES:])

    def _finished(self, pcm: bytes) -> float:
        return float(self._smart_turn.predict_endpoint(_audio(pcm), sample_rate=IN_RATE).probability)


_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="turn-model")
_loaded: TurnModels | None = None


def _load() -> TurnModels | None:
    global _loaded
    if _loaded is not None:
        return _loaded
    folders = {repo: hub_cache() / ("models--" + repo.replace("/", "--")) / "snapshots" / name for repo, name in REVISIONS.items()}
    missing = [repo for repo, folder in folders.items() if not (folder / "model.safetensors").exists()]
    if missing:
        log.info("local voice: %s not on this Mac: the end of a turn goes by silence alone", " and ".join(missing))
        return None
    try:
        turn_downloads_off()
        _import_package("mlx-audio")
        check_downloads_off("mlx-audio")
        from mlx_audio.vad import load

        models = TurnModels(Silero(folders[SILERO]), load(str(folders[SMART_TURN])), _pool)
        # One call each, so the first sentence does not wait for the weights.
        models._finished(bytes(IN_RATE))
        models.speech_gate()(bytes(CHUNK_BYTES))
    except SpeechError as exc:
        log.info("local voice: %s: the end of a turn goes by silence alone", exc.reason)
        return None
    except Exception:
        log.warning("local voice: the turn models could not be loaded: the end of a turn goes by silence alone", exc_info=True)
        return None
    _loaded = models
    return models


async def turn_models() -> TurnModels | None:
    """The models, loaded once for the process, or None when they cannot run here."""
    return await asyncio.get_running_loop().run_in_executor(_pool, _load)
