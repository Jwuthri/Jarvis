"""The spoken stop phrase: only a whole utterance that equals a phrase counts."""

import unittest

from jarvis.lifecycle.stop_phrase import STOP_PHRASES, is_stop_phrase, normalise


class StopPhraseTest(unittest.TestCase):
    def test_the_phrases(self) -> None:
        self.assertEqual(STOP_PHRASES, {"jarvis stop", "stop stop", "cancel everything"})

    def test_punctuation_case_and_spaces_do_not_matter(self) -> None:
        for text in (
            "Jarvis, stop.",
            "jarvis stop",
            "  JARVIS   STOP!  ",
            "Jarvis… stop?",
            "Stop, stop!",
            "Cancel everything.",
            "cancel\teverything",
            "ＪＡＲＶＩＳ ＳＴＯＰ",  # fullwidth forms fold to plain letters (NFKC)
            "«Jarvis, stop»",
        ):
            with self.subTest(text=text):
                self.assertTrue(is_stop_phrase(text))

    def test_a_longer_request_or_a_bare_stop_is_not_the_phrase(self) -> None:
        for text in (
            "jarvis stop the music",
            "stop",
            "Jarvis",
            "please jarvis stop",
            "stop stop stop",
            "cancel",
            "jarvis, don't stop",
            "",
            "   ",
        ):
            with self.subTest(text=text):
                self.assertFalse(is_stop_phrase(text))

    def test_punctuation_is_removed_not_replaced(self) -> None:
        self.assertEqual(normalise("Jar-vis, STOP."), "jarvis stop")
        self.assertEqual(normalise("Stra\u00dfe  Stop"), "strasse stop")  # casefold, not lower


if __name__ == "__main__":
    unittest.main()
