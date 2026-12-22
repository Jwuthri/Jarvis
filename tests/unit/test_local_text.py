import unittest

from jarvis.live.local_voice.text import CODE_LEFT_OUT, SentenceStream, clean_transcript, is_noise_phrase, sentences, spoken_text


class SpokenTextTest(unittest.TestCase):
    def test_markdown_becomes_plain_sentences(self) -> None:
        text = "# Plan\n- **First**, open the _file_.\n* Then run `make`.\n1. See [the docs](https://example.com)."
        self.assertEqual(spoken_text(text), "Plan\nFirst, open the file.\nThen run make.\nSee the docs.")

    def test_code_blocks_are_left_out(self) -> None:
        text = "Here it is:\n```python\nprint('hi')\n```\nDone."
        self.assertEqual(spoken_text(text), f"Here it is:\n{CODE_LEFT_OUT}\nDone.")

    def test_say_commands_are_stripped(self) -> None:
        self.assertEqual(spoken_text("Hello [[volm 0]]there."), "Hello there.")
        self.assertEqual(spoken_text("A [[ broken one"), "A broken one")
        self.assertNotIn("[[", spoken_text("x ]] y [[ z"))

    def test_emoji_and_extra_spaces_go(self) -> None:
        self.assertEqual(spoken_text("Done \U0001F389  and   sunny \u2600!"), "Done and sunny !")

    def test_words_with_underscores_and_arithmetic_stay(self) -> None:
        self.assertEqual(spoken_text("call fetch_invoice and 2 * 3 * 4"), "call fetch_invoice and 2 * 3 * 4")


class SentenceStreamTest(unittest.TestCase):
    def test_pieces_come_when_complete_whatever_the_cuts(self) -> None:
        text = (
            "<think>Hm. What now? Let me see. </think>Sure. Here is **the plan. It is** short!\n1. Buy some oat milk.\n2. Call Dana at 3.5.\n"
            "```sh\nls. -a. now it is long enough\n```\nThat is all I have. <tool_call>\n<function=x>. Never spoken, never at all. </function></tool_call>"
        )
        whole = " ".join(sentences(spoken_text(text.split("</think>")[1].split("<tool_call>")[0])))
        for size in (1, 3, 7, 1000):
            with self.subTest(size=size):
                stream = SentenceStream()
                parts = [part for at in range(0, len(text), size) for part in stream.feed(text[at : at + size])]
                self.assertIn("Sure. Here is the plan.", parts)  # before the end of the answer
                self.assertEqual(" ".join([*parts, *stream.finish()]), whole)


class SentencesTest(unittest.TestCase):
    def test_split_after_end_marks_and_at_line_breaks(self) -> None:
        text = "It is three o'clock now. Shall I set a timer? Tell me!\nThe weather is mild today."
        self.assertEqual(
            sentences(text),
            ["It is three o'clock now.", "Shall I set a timer?", "Tell me! The weather is mild today."],
        )

    def test_a_decimal_number_is_not_split(self) -> None:
        self.assertEqual(sentences("The version is 3.5 and it works well."), ["The version is 3.5 and it works well."])

    def test_short_pieces_merge_into_the_next_and_the_last_into_the_one_before(self) -> None:
        self.assertEqual(sentences("Yes. No. That is the whole answer here."), ["Yes. No. That is the whole answer here."])
        self.assertEqual(sentences("That is the whole answer here. Okay."), ["That is the whole answer here. Okay."])
        self.assertEqual(sentences("Hi."), ["Hi."])

    def test_a_long_piece_is_cut_at_a_comma_after_200_characters(self) -> None:
        head = "word " * 44  # 220 characters
        text = f"{head.strip()}, and then {'more ' * 20}words."
        pieces = sentences(text)
        self.assertEqual(pieces[0], f"{head.strip()},")
        self.assertEqual(" ".join(pieces), text)

    def test_a_long_piece_without_a_comma_is_cut_at_a_space_before_300(self) -> None:
        text = ("abcdefghi " * 40).strip() + "."
        pieces = sentences(text)
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(len(p) <= 300 for p in pieces))
        self.assertEqual(" ".join(pieces), text)

    def test_empty_text_has_no_sentences(self) -> None:
        self.assertEqual(sentences(""), [])


class TranscriptTest(unittest.TestCase):
    def test_sound_tags_are_dropped(self) -> None:
        self.assertEqual(clean_transcript(" [BLANK_AUDIO] "), "")
        self.assertEqual(clean_transcript("(coughs) What time is it? [music] ♪"), "What time is it?")
        self.assertEqual(clean_transcript("[blank_audio]  hello   there"), "hello there")

    def test_long_brackets_are_kept(self) -> None:
        text = "Remember (the one with four words) please"
        self.assertEqual(clean_transcript(text), text)

    def test_noise_phrases(self) -> None:
        for text in ("Thank you.", "thanks for watching!", " Thank you for watching ", "You", ".", ""):
            with self.subTest(text=text):
                self.assertTrue(is_noise_phrase(text))
        for text in ("Thank you, Jarvis.", "you there?", "what time is it"):
            with self.subTest(text=text):
                self.assertFalse(is_noise_phrase(text))


if __name__ == "__main__":
    unittest.main()
