# xAI realtime events: synthetic fixtures

Written by hand on 2026-12-19 from the xAI documentation (https://docs.grok.com/voice-realtime.ws.json
and https://docs.grok.com/developers/model-capabilities/audio/voice-agent). They were never recorded
from the real service: event order, ids and optional fields follow the documented examples and
schemas, not observed traffic. Replace them with recordings once the adapter has run against xAI.

Audio is stored as `{"_audio_bytes": N}` (N zero bytes), as in `tests/fixtures/openai_synthetic`.
