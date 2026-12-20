"""The control preflight with a stand-in probe: every check fails closed, in order, with one log line; a
dry run needs Screen Recording only, drive also Accessibility."""

import unittest

from jarvis.control.macos import LSAPPINFO, SCREENCAPTURE, SIPS
from jarvis.control.preflight import ControlStatus, preflight


class FakeProbe:
    def __init__(self, **overrides: object) -> None:
        self.os = overrides.get("os", "Darwin")
        self.missing = set(overrides.get("missing", ()))  # type: ignore[arg-type]
        self.capture = overrides.get("capture", True)
        self.accessibility = overrides.get("accessibility", True)
        self.error = overrides.get("error")
        self.asked: list[str] = []

    def system(self) -> str:
        return str(self.os)

    def tool_exists(self, path: str) -> bool:
        self.asked.append(path)
        return path not in self.missing

    def screen_capture_granted(self) -> bool:
        self.asked.append("screen")
        if self.error is not None:
            raise self.error  # type: ignore[misc]
        return bool(self.capture)

    def accessibility_granted(self) -> bool:
        self.asked.append("accessibility")
        return bool(self.accessibility)


class PreflightTest(unittest.TestCase):
    def test_all_checks_pass_in_drive_mode(self) -> None:
        probe = FakeProbe()
        status = preflight(enabled=True, mode="drive", probe=probe)
        self.assertTrue(status.on)
        self.assertEqual(
            status.log_line(),
            "control ON (drive): Screen Recording and Accessibility granted; screencapture, sips and lsappinfo found",
        )
        self.assertEqual(probe.asked, [SCREENCAPTURE, SIPS, LSAPPINFO, "screen", "accessibility"])

    def test_a_dry_run_is_the_default_and_does_not_need_accessibility(self) -> None:
        for accessibility in (True, False):
            with self.subTest(accessibility=accessibility):
                probe = FakeProbe(accessibility=accessibility)
                status = preflight(enabled=True, probe=probe)
                self.assertEqual(status, preflight(enabled=True, mode="dry-run", probe=FakeProbe(accessibility=accessibility)))
                self.assertTrue(status.on)
                self.assertEqual(
                    status.log_line(),
                    "control ON (dry run): Screen Recording granted (a dry run does not need Accessibility); "
                    "screencapture, sips and lsappinfo found",
                )
                self.assertEqual(probe.asked, [SCREENCAPTURE, SIPS, LSAPPINFO, "screen"])

    def test_a_dry_run_still_needs_screen_recording_and_the_tools(self) -> None:
        cases = [
            (FakeProbe(os="Linux"), "control jobs need macOS, this is Linux"),
            (FakeProbe(missing={SCREENCAPTURE}), f"missing {SCREENCAPTURE}"),
            (FakeProbe(capture=False, accessibility=False), "Screen Recording is not granted to this process"),
        ]
        for probe, reason in cases:
            with self.subTest(reason=reason):
                status = preflight(enabled=True, mode="dry-run", probe=probe)
                self.assertFalse(status.on)
                self.assertEqual(status.mode, "dry-run")
                self.assertTrue(status.log_line().startswith("control OFF: "))
                self.assertIn(reason, status.log_line())

    def test_off_without_the_flag_and_nothing_is_probed(self) -> None:
        probe = FakeProbe()
        status = preflight(enabled=False, probe=probe)
        self.assertEqual(status, ControlStatus(False, "not enabled (start the brain with --allow-control)", "dry-run"))
        self.assertEqual(status.log_line(), "control OFF: not enabled (start the brain with --allow-control)")
        self.assertEqual(probe.asked, [])

    def test_each_failure_turns_control_off(self) -> None:
        cases = [
            (FakeProbe(os="Linux"), "control jobs need macOS, this is Linux"),
            (FakeProbe(missing={SIPS}), f"missing {SIPS}"),
            (FakeProbe(capture=False), "Screen Recording is not granted to this process"),
            (FakeProbe(accessibility=False), "Accessibility is not granted to this process"),
        ]
        for probe, reason in cases:
            with self.subTest(reason=reason):
                status = preflight(enabled=True, mode="drive", probe=probe)
                self.assertFalse(status.on)
                self.assertIn(reason, status.log_line())
                self.assertTrue(status.log_line().startswith("control OFF: "))

    def test_permissions_are_not_read_when_a_tool_is_missing(self) -> None:
        probe = FakeProbe(missing={LSAPPINFO})
        preflight(enabled=True, probe=probe)
        self.assertNotIn("screen", probe.asked)

    def test_a_framework_that_cannot_load_turns_control_off(self) -> None:
        with self.assertLogs("jarvis.control.preflight", level="ERROR"):
            status = preflight(enabled=True, probe=FakeProbe(error=OSError("dlopen failed")))
        self.assertEqual(status, ControlStatus(False, "the macOS checks could not run (OSError)"))


if __name__ == "__main__":
    unittest.main()
