"""The provider-neutral helpers of the chat adapters: the computer toolset as plain functions, the system
text, the parts of tool results, and function-call arguments."""

import json
import unittest

from jarvis.control.loop import COMPUTER_TOOLSET, FIELDS, MEMBERS, TOOLSET_NAME, TOOLSET_TYPE
from jarvis.providers import neutral
from jarvis.providers.neutral import COMPUTER_FUNCTIONS, Function, Image, ToolOutput

PNG = "iVBORw0KGgo="


class ComputerFunctionsTest(unittest.TestCase):
    def test_one_function_per_member_in_order_with_exactly_its_fields(self) -> None:
        self.assertEqual([function.name for function in COMPUTER_FUNCTIONS], list(MEMBERS))
        self.assertEqual(len(COMPUTER_FUNCTIONS), 10)
        for function in COMPUTER_FUNCTIONS:
            with self.subTest(function.name):
                self.assertEqual(function.parameters["type"], "object")
                self.assertEqual(set(function.parameters["properties"]), set(FIELDS[function.name]))
                self.assertLessEqual(set(function.parameters["required"]), set(FIELDS[function.name]))
                self.assertTrue(function.description)

    def test_the_required_fields(self) -> None:
        required = {function.name: function.parameters["required"] for function in COMPUTER_FUNCTIONS}
        self.assertEqual(required, {
            "screenshot": [], "wait": ["duration"], "mouse_move": ["coordinate"], "left_click": [], "right_click": [],
            "double_click": [], "left_click_drag": ["start_coordinate", "coordinate"],
            "scroll": ["scroll_direction", "scroll_amount"], "type": ["text"], "key": ["text"],
        })

    def test_coordinates_are_pixels_of_the_latest_screenshot(self) -> None:
        click = next(function for function in COMPUTER_FUNCTIONS if function.name == "left_click")
        self.assertIn(neutral.POINT_TEXT, click.description)
        self.assertEqual(click.parameters["properties"]["coordinate"]["items"], {"type": "integer"})
        key = next(function for function in COMPUTER_FUNCTIONS if function.name == "key")
        self.assertIn("ctrl+s", key.parameters["properties"]["text"]["description"])


class FunctionsTest(unittest.TestCase):
    def test_plain_tools_pass_and_the_toolset_expands(self) -> None:
        plain = {"name": "read_file", "description": "Read a file.", "input_schema": {"type": "object", "properties": {}}}
        functions = neutral.functions([plain, COMPUTER_TOOLSET])
        self.assertEqual(functions[0], Function("read_file", "Read a file.", plain["input_schema"]))
        self.assertEqual(functions[1:], list(COMPUTER_FUNCTIONS))

    def test_a_tool_with_no_function_form_is_refused(self) -> None:
        for tool in ({"type": "web_search_20260101", "name": "web_search"}, {"name": "x"}, {}):
            with self.subTest(tool=tool), self.assertRaises(ValueError):
                neutral.functions([tool])

    def test_the_system_blocks_become_one_text(self) -> None:
        system = [
            {"type": "text", "text": "First.", "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": "Second."},
        ]
        self.assertEqual(neutral.system_text(system), "First.\n\nSecond.")


class ToolOutputsTest(unittest.TestCase):
    def test_text_list_image_screenshot_and_error(self) -> None:
        content = [
            {"type": "tool_result", "tool_use_id": "t1", "content": "found 3 files"},
            {"type": "tool_result", "tool_use_id": "t2", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}], "is_error": True},
            {
                "type": "tool_result", "tool_use_id": "t3", "toolset_name": TOOLSET_NAME,
                "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}}],
            },
        ]
        self.assertEqual(neutral.tool_outputs(content), [
            ToolOutput("t1", "found 3 files", (), False),
            ToolOutput("t2", "a\nb", (), True),
            ToolOutput("t3", "", (Image("image/png", PNG),), False),  # the screenshot result: no text
        ])
        self.assertEqual(Image("image/png", PNG).data_url(), f"data:image/png;base64,{PNG}")

    def test_other_content_is_not_a_tool_result_list(self) -> None:
        self.assertIsNone(neutral.tool_outputs("Start the job now."))
        self.assertIsNone(neutral.tool_outputs([]))
        self.assertIsNone(neutral.tool_outputs([{"type": "text", "text": "x"}]))
        with self.assertRaises(ValueError):
            neutral.tool_outputs([{"type": "tool_result", "tool_use_id": "t", "content": [{"type": "document"}]}])

    def test_arguments(self) -> None:
        self.assertEqual(neutral.parse_arguments({"a": 1, "b": None}), {"a": 1})
        self.assertEqual(neutral.parse_arguments(json.dumps({"coordinate": [1, 2], "text": None})), {"coordinate": [1, 2]})
        self.assertEqual(neutral.parse_arguments("{not json"), "{not json")
        self.assertEqual(neutral.parse_arguments("[1, 2]"), [1, 2])
        self.assertEqual(TOOLSET_TYPE, COMPUTER_TOOLSET["type"])


if __name__ == "__main__":
    unittest.main()
