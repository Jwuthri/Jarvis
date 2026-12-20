"""ReadPolicy: roots, symlinks, "..", absolute paths, every hard-deny rule in every case variant, and file types."""

import os
import tempfile
import unittest
from pathlib import Path

from jarvis.worker.policy import (
    CREDENTIAL_STORE,
    DENIED_COMPONENTS,
    EMPTY_PATH,
    HOME_HIDDEN,
    INVALID_PATH,
    NOT_REGULAR,
    OUTSIDE_ROOTS,
    SECRET_FILE,
    SYSTEM_PATH,
    ReadPolicy,
    denial_reason,
)


def case_variants(name: str) -> list[str]:
    return sorted({name, name.upper(), name.title(), name.swapcase()})


class PolicyFixture(unittest.TestCase):
    """A home folder with a project root inside it, a hidden credential folder and an outside folder."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        top = Path(os.path.realpath(self._tmp.name))
        self.home = top / "home"
        self.root = self.home / "project"
        self.outside = top / "outside"
        for folder in (self.root / "sub", self.home / ".ssh", self.outside):
            folder.mkdir(parents=True)
        (self.root / "a.py").write_text("print('a')\n")
        (self.root / "sub" / "b.txt").write_text("b\n")
        (self.home / ".ssh" / "id_rsa").write_text("not a real key\n")
        (self.outside / "notes.txt").write_text("outside\n")
        self.policy = ReadPolicy([self.root], self.home)

    def check(self, path: str):
        return self.policy.check(path, base=self.policy.base)


class RootsTest(PolicyFixture):
    def test_relative_paths_start_at_the_first_root(self) -> None:
        verdict = self.check("sub/b.txt")
        self.assertTrue(verdict.allowed)
        self.assertEqual(verdict.path, self.root / "sub" / "b.txt")
        self.assertEqual(verdict.reason, "allowed")
        self.assertTrue(self.check(".").allowed)

    def test_absolute_paths_inside_a_root_are_allowed(self) -> None:
        self.assertTrue(self.check(str(self.root / "a.py")).allowed)

    def test_dot_dot_out_of_the_root_is_denied(self) -> None:
        for path in ("..", "../project/../../outside/notes.txt", "sub/../../outside", "../.."):
            with self.subTest(path):
                verdict = self.check(path)
                self.assertFalse(verdict.allowed)
                self.assertIsNone(verdict.path)
        self.assertEqual(self.check("../../outside/notes.txt").reason, OUTSIDE_ROOTS)
        self.assertTrue(self.check("sub/../a.py").allowed)

    def test_absolute_paths_outside_are_denied(self) -> None:
        for path in (str(self.outside / "notes.txt"), "/etc/hosts", str(self.home)):
            with self.subTest(path):
                self.assertEqual(self.check(path).reason, OUTSIDE_ROOTS)

    def test_a_prefix_of_a_root_name_is_not_inside_it(self) -> None:
        sibling = self.home / "project-other"
        sibling.mkdir()
        self.assertEqual(self.check(str(sibling)).reason, OUTSIDE_ROOTS)

    def test_symlinks_are_followed_before_every_rule(self) -> None:
        (self.root / "out").symlink_to(self.outside / "notes.txt")
        (self.root / "outdir").symlink_to(self.outside)
        (self.root / "key").symlink_to(self.home / ".ssh" / "id_rsa")
        (self.root / "innocent.txt").symlink_to(self.home / ".ssh")
        (self.root / "inside").symlink_to(self.root / "a.py")
        self.assertEqual(self.check("out").reason, OUTSIDE_ROOTS)
        self.assertEqual(self.check("outdir/notes.txt").reason, OUTSIDE_ROOTS)
        self.assertEqual(self.check("key").reason, HOME_HIDDEN)
        self.assertEqual(self.check("innocent.txt/id_rsa").reason, HOME_HIDDEN)
        inside = self.check("inside")
        self.assertTrue(inside.allowed)
        self.assertEqual(inside.path, self.root / "a.py")

    def test_a_symlink_loop_is_not_an_error(self) -> None:
        (self.root / "loop").symlink_to(self.root / "loop")
        verdict = self.check("loop")
        self.assertIsInstance(verdict.allowed, bool)

    def test_several_roots_and_an_explicit_base(self) -> None:
        policy = ReadPolicy([self.root, self.outside], self.home)
        self.assertTrue(policy.check(str(self.outside / "notes.txt"), base=policy.base).allowed)
        self.assertTrue(policy.check("notes.txt", base=self.outside).allowed)
        self.assertEqual(policy.check("notes.txt", base=policy.base).path, self.root / "notes.txt")
        self.assertEqual(policy.roots, [self.root, self.outside])

    def test_a_root_given_through_a_symlink_is_resolved(self) -> None:
        link = self.home / "proj-link"
        link.symlink_to(self.root)
        policy = ReadPolicy([link], self.home)
        self.assertEqual(policy.roots, [self.root])
        self.assertTrue(policy.check(str(link / "a.py"), base=policy.base).allowed)

    def test_bad_roots_are_rejected(self) -> None:
        cases = {
            "file system root": [Path("/")],
            "denied": [self.home / ".ssh"],
            "denied by name": [self.root / "secrets"],
            "missing": [self.root / "missing"],
            "a file": [self.root / "a.py"],
            "device tree": [Path("/dev")],
            "none": [],
        }
        (self.root / "secrets").mkdir()
        for name, roots in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                ReadPolicy(roots, self.home)

    def test_the_home_folder_itself_may_be_a_root(self) -> None:
        policy = ReadPolicy([self.home], self.home)
        self.assertTrue(policy.check("project/a.py", base=policy.base).allowed)
        self.assertEqual(policy.check(".ssh/id_rsa", base=policy.base).reason, HOME_HIDDEN)

    def test_empty_and_invalid_paths(self) -> None:
        self.assertEqual(self.check("").reason, EMPTY_PATH)
        self.assertEqual(self.check("   ").reason, EMPTY_PATH)
        self.assertEqual(self.check("a\x00.py").reason, INVALID_PATH)
        self.assertEqual(self.policy.check(None, base=self.policy.base).reason, EMPTY_PATH)  # type: ignore[arg-type]
        # A lone surrogate is valid JSON but no file name (report job-3): a refusal, not an exception.
        self.assertEqual(self.check("\ud800").reason, INVALID_PATH)
        self.assertEqual(self.check("sub/\udfff.py").reason, INVALID_PATH)

    def test_display_is_relative_to_the_first_root(self) -> None:
        self.assertEqual(self.policy.display(self.root / "sub" / "b.txt"), "sub/b.txt")
        self.assertEqual(self.policy.display(self.root), ".")
        self.assertEqual(self.policy.display(self.outside / "x"), str(self.outside / "x"))


class HardDenyTest(PolicyFixture):
    def setUp(self) -> None:
        super().setUp()
        self.home_policy = ReadPolicy([self.home], self.home)

    def check_home(self, path: str):
        return self.home_policy.check(path, base=self.home_policy.base)

    def test_hidden_names_directly_under_home(self) -> None:
        for name in (".ssh/id_rsa", ".config/gcloud/x", ".anthropic/credentials.env", ".jarvis/audit", ".zshenv", ".netrc", ".bash_history", ".SSH/id_rsa"):
            with self.subTest(name):
                self.assertFalse(self.check_home(name).allowed)
        self.assertEqual(self.check_home(".zshenv").reason, HOME_HIDDEN)
        self.assertEqual(self.check_home("~/.config/x").reason, HOME_HIDDEN)
        self.assertEqual(self.check("~/.ssh/id_rsa").reason, HOME_HIDDEN)

    def test_tilde_means_the_configured_home(self) -> None:
        verdict = self.check("~/project/a.py")
        self.assertTrue(verdict.allowed)
        self.assertEqual(verdict.path, self.root / "a.py")

    def test_hidden_names_deeper_than_home_are_allowed_unless_listed(self) -> None:
        (self.root / ".github").mkdir()
        (self.root / ".github" / "ci.yml").write_text("on: push\n")
        self.assertTrue(self.check(".github/ci.yml").allowed)

    def test_credential_folders_in_every_case(self) -> None:
        for name in sorted(DENIED_COMPONENTS):
            for variant in case_variants(name):
                with self.subTest(variant):
                    self.assertEqual(self.check(f"sub/{variant}/config").reason, CREDENTIAL_STORE)
                    self.assertEqual(self.check(f"sub/{variant}").reason, CREDENTIAL_STORE)
        for name in (".env.local", ".ENV.Production", ".Env.test"):
            with self.subTest(name):
                self.assertEqual(self.check(f"sub/{name}").reason, CREDENTIAL_STORE)

    def test_secret_file_names_in_every_case(self) -> None:
        names = [
            "prod.env", "server.pem", "tls.key", "cert.p12", "cert.pfx", "release.keystore", "app.jks",
            "id_rsa", "id_rsa.pub", "id_ed25519", "id_ecdsa_sk", "id_dsa", "aws_credentials.json", "credentials",
            "my_secret.txt", "secrets.yaml", "gh.token", "token.json", "github_token", "slack-token", "vault.kdbx",
            ".htpasswd", "shadow",
        ]
        for name in names:
            for variant in case_variants(name):
                with self.subTest(variant):
                    self.assertEqual(self.check(f"sub/{variant}").reason, SECRET_FILE)

    def test_unicode_variants_that_a_case_insensitive_file_system_folds_are_denied(self) -> None:
        # Report sec-2: on APFS ".\u017fsh" (long s) opens ".ssh", "\u00df" (sharp s) folds to "ss" and a
        # ligature or an accent can name the same file. realpath keeps the name as asked, so the rules
        # must fold it themselves.
        cases = {
            "sub/.\u017fsh/config": CREDENTIAL_STORE,
            "sub/.\u00dfh/config": CREDENTIAL_STORE,
            "sub/.\uff53\uff53\uff48": CREDENTIAL_STORE,  # fullwidth
            "sub/.e\u0301nv": CREDENTIAL_STORE,  # an accent
            "sub/id_r\u017fa": SECRET_FILE,
            "sub/\u0130d_rsa": SECRET_FILE,  # dotted capital I
            "sub/my_\u017fecret.txt": SECRET_FILE,
            "sub/release.key\ufb06ore": SECRET_FILE,  # the "st" ligature
            "sub/.ht\u0440asswd": None,  # a Cyrillic letter is another name on every file system
        }
        for path, reason in cases.items():
            with self.subTest(path.encode("unicode_escape").decode()):
                verdict = self.check(path)
                if reason is None:
                    self.assertTrue(verdict.allowed)
                else:
                    self.assertEqual(verdict.reason, reason)
        self.assertEqual(denial_reason("/\uff30roc/1/environ", str(self.home)), SYSTEM_PATH)

    def test_a_folder_named_like_a_secret_hides_everything_below_it(self) -> None:
        self.assertEqual(self.check("secrets/readme.md").reason, SECRET_FILE)
        self.assertEqual(self.check("Credentials/x.json").reason, SECRET_FILE)

    def test_ordinary_names_are_allowed(self) -> None:
        for name in ("tokenizer.py", "keyboard.txt", "monkey.py", "shadowing.py", "environment.py", "env.py", "key_test.py", "tokens.md", "pemfile.txt"):
            with self.subTest(name):
                self.assertTrue(self.check(f"sub/{name}").allowed, name)

    def test_system_trees_in_every_case(self) -> None:
        home = str(self.home)
        for path in ("/proc/self/environ", "/proc", "/sys/kernel", "/dev/null", "/run/user/1000", "/var/run/docker.sock", "/PROC/1/environ", "/Dev/null"):
            with self.subTest(path):
                self.assertEqual(denial_reason(path, home), SYSTEM_PATH)
        for path in ("/running/x", "/devices", "/var/runner", "/usr/share/proc"):
            with self.subTest(path):
                self.assertIsNone(denial_reason(path, home))

    def test_reasons_never_name_the_denied_path(self) -> None:
        for path in ("sub/.aws/credentials", "sub/id_rsa", "~/.ssh/id_rsa"):
            verdict = self.check(path)
            self.assertNotIn("aws", verdict.reason)
            self.assertNotIn("id_rsa", verdict.reason)
            self.assertNotIn("ssh", verdict.reason)


class FileTypeTest(PolicyFixture):
    def test_a_fifo_is_denied(self) -> None:
        os.mkfifo(self.root / "pipe")
        self.assertEqual(self.check("pipe").reason, NOT_REGULAR)

    def test_a_missing_path_is_left_to_the_tool(self) -> None:
        verdict = self.check("missing.txt")
        self.assertTrue(verdict.allowed)
        self.assertEqual(verdict.path, self.root / "missing.txt")

    def test_files_and_folders_are_allowed(self) -> None:
        self.assertTrue(self.check("a.py").allowed)
        self.assertTrue(self.check("sub").allowed)


if __name__ == "__main__":
    unittest.main()
