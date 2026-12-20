"""The control self-test: its report of installed deny-list applications, on fake application folders,
and of the control modes each permission state allows, on a stand-in probe."""

import plistlib
import tempfile
import unittest
from pathlib import Path

from tests.live.control_selftest import installed_bundle_ids, mode_statuses
from tests.unit.test_control_preflight import FakeProbe


def fake_app(folder: Path, file_name: str, info: dict[str, str]) -> None:
    contents = folder / f"{file_name}.app" / "Contents"
    contents.mkdir(parents=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))


class InstalledBundleIdsTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def test_an_app_whose_file_name_differs_from_the_list_is_found_by_its_bundle_name(self) -> None:
        fake_app(self.folder, "iTerm", {"CFBundleIdentifier": "com.example.wrong-iterm-id", "CFBundleName": "iTerm2"})
        self.assertEqual(installed_bundle_ids((self.folder,)), {"iTerm2": "com.example.wrong-iterm-id"})

    def test_an_app_is_found_by_its_bundle_id_whatever_its_names(self) -> None:
        fake_app(self.folder, "Renamed", {"CFBundleIdentifier": "com.googlecode.iterm2", "CFBundleName": "Something"})
        self.assertEqual(installed_bundle_ids((self.folder,)), {"iTerm2": "com.googlecode.iterm2"})

    def test_other_apps_and_folders_without_an_info_plist_are_left_out(self) -> None:
        fake_app(self.folder, "Notes", {"CFBundleIdentifier": "com.apple.Notes", "CFBundleName": "Notes"})
        (self.folder / "Broken.app").mkdir()
        self.assertEqual(installed_bundle_ids((self.folder,)), {})


class ModeStatusesTest(unittest.TestCase):
    def test_a_dry_run_needs_screen_recording_only_and_drive_and_background_also_accessibility(self) -> None:
        cases = [
            ((True, True), (True, True)),
            ((True, False), (True, False)),
            ((False, True), (False, False)),
            ((False, False), (False, False)),
        ]
        for (capture, accessibility), (dry_run_on, drive_on) in cases:
            with self.subTest(screen_recording=capture, accessibility=accessibility):
                statuses = mode_statuses(FakeProbe(capture=capture, accessibility=accessibility))
                self.assertEqual(list(statuses), ["dry-run", "drive", "background"])
                self.assertEqual((statuses["dry-run"].on, statuses["drive"].on), (dry_run_on, drive_on))
                self.assertEqual(statuses["background"].on, drive_on)
        line = mode_statuses(FakeProbe(accessibility=False))["drive"].log_line()
        self.assertTrue(line.startswith("control OFF: Accessibility is not granted"), line)


if __name__ == "__main__":
    unittest.main()
