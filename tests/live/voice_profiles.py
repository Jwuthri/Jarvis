"""Matched real microphone backends for the workspace voice replay."""
from functools import lru_cache
import os

from jarvis.config import LOCAL_VOICE_PRICE
from jarvis.live.local_voice.backend import LocalVoiceBackend
from jarvis.live.local_voice.engines import DEFAULT_VOICE, SpeechSetup, speech_engines
from jarvis.live.local_voice.vad import VadSettings
from jarvis.providers.registry import talk_model

# Optional offline recognizer comparison. Both profiles keep the same synthesizer.
ASR = os.environ.get("JARVIS_REPLAY_ASR", "qwen3-asr-0.6b")
if ASR not in ("qwen3-asr-0.6b", "whisper-large-v3-turbo"):
    raise ValueError("Unsupported offline replay recognizer")
VOICE = DEFAULT_VOICE
TALK = {"hybrid":("openai","gpt-6-luna"), "local":("local","qwen3.5-4b-selfjev")}


def to_mic(data, rate):
    if rate == 24000:
        return data
    import numpy as np
    from scipy.signal import resample_poly
    assert rate == 16000
    samples = np.frombuffer(data, dtype="<i2").astype(np.float32)
    return resample_poly(samples, 2, 3).round().clip(-32768,32767).astype("<i2").tobytes()


@lru_cache
def components(profile, silence_ms=260):
    setup = SpeechSetup(ASR, "", "", "", "en-US", VOICE, 0)
    stt, tts = speech_engines(setup)
    return dict(stt=stt, tts=tts, talk=talk_model(*TALK[profile]), vad=VadSettings(end_silence_ms=silence_ms),
                voice=VOICE, language="en-US")
