"""The control self-test's report of installed deny-list applications, on fake application folders."""

import plistlib
import tempfile
import unittest
from pathlib import Path

from tests.live.control_selftest import installed_bundle_ids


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


if __name__ == "__main__":
    unittest.main()
