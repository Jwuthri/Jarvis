# Gemini Live synthetic fixtures

Written from the Gemini Live API documentation (BidiGenerateContent message reference, capabilities, tools and
session-management guides) on 2026-12-19. They were never recorded from the real service: field names, message
order and the voiceActivity, transcription and turnComplete behaviour are the documented or assumed shapes listed
in brain/jarvis/live/gemini_codec.py (assumptions A1-A10). Replace them with recordings from tests/live/gemini_smoke.py.

Audio is PCM16 LE mono at 24 kHz (a quiet ramp). Each file holds {source, description, messages}.
