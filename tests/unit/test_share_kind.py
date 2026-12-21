"""Sharing the entire screen: the app's copy of the deny list, and the words the voice gets."""

import re
import unittest
from pathlib import Path

from jarvis import schema
from jarvis.config import voice_instructions
from jarvis.control.guards import DENIED_APPS

SWIFT_DENIED = Path(__file__).resolve().parents[2] / "app/Sources/JarvisCore/Model/DeniedApps.swift"


class ShareKindTest(unittest.TestCase):
    def test_the_app_leaves_out_the_same_apps_as_the_control_deny_list(self) -> None:
        swift = dict(re.findall(r'"([^"]+)": "([^"]+)"', SWIFT_DENIED.read_text()))
        self.assertEqual(swift, dict(DENIED_APPS))

    def test_the_voice_knows_it_may_see_a_window_or_the_entire_screen(self) -> None:
        text = voice_instructions(look_closely=True)
        self.assertIn("When the user shares a window or their entire screen", text)
        self.assertNotIn("never your whole screen", text)
        blind = voice_instructions(look_closely=True, sees_screen=False)
        self.assertIn("a window or screen they share, call look_closely", blind)

    def test_media_state_carries_the_share_kind(self) -> None:
        base = {"type": "media.state", "mic": "on", "screen": "on", "camera": "off"}
        for share in ("window", "screen"):
            schema.validate("client", {**base, "share": share})
        with self.assertRaises(schema.SchemaError):
            schema.validate("client", {**base, "share": "display"})
