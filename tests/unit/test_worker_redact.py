"""redact(): every credential pattern, key names kept, ordinary text untouched, and linear time on hostile input.

Every secret below is fake and made for this test.
"""

import time
import unittest

from jarvis.worker.redact import REDACTED, LineRedactor, redact

FAKE_SK = "sk-FAKEFAKEFAKEFAKEFAKEFAKE0000"
FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmYWtlIn0.ZmFrZXNpZ25hdHVyZWZha2U"
FAKE_PEM = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    "MIIBOgIBAAJBAKjFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE1\n"
    "-----END RSA PRIVATE KEY-----"
)


class RedactTest(unittest.TestCase):
    def assertRedacted(self, text: str, secret: str) -> str:
        result = redact(text)
        self.assertNotIn(secret, result)
        self.assertIn(REDACTED, result)
        return result

    def test_token_formats(self) -> None:
        cases = {
            "openai": FAKE_SK,
            "project key": "sk-proj-FAKEfake1234FAKEfake5678",
            "anthropic": "sk-ant-api03-FAKEFAKEFAKEFAKE_fake-0000",
            "google": "AIzaFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE000",
            "github classic": "ghp_FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE0000",
            "github oauth": "gho_FAKEFAKEFAKEFAKEFAKEFAKE0000",
            "github server": "ghs_FAKEFAKEFAKEFAKEFAKEFAKE0000",
            "github fine-grained": "github_pat_11FAKEFAKE0000_FAKEFAKEFAKEFAKEFAKE",
            "slack bot": "xoxb-0000-FAKEFAKE-fakefake",
            "slack user": "xoxp-0000-FAKEFAKE-fakefake",
            "slack app": "xoxa-0000-FAKEFAKE-fakefake",
            "slack refresh": "xoxr-0000-FAKEFAKE-fakefake",
            "slack legacy": "xoxs-0000-FAKEFAKE-fakefake",
            "aws access key": "AKIAFAKEFAKEFAKE0000",
            "aws session key": "ASIAFAKEFAKEFAKE0000",
            "jwt": FAKE_JWT,
        }
        for name, secret in cases.items():
            with self.subTest(name):
                result = self.assertRedacted(f"the value is {secret} here", secret)
                self.assertTrue(result.startswith("the value is "))
                self.assertTrue(result.endswith(" here"))

    def test_a_pem_private_key_block(self) -> None:
        result = self.assertRedacted(f"before\n{FAKE_PEM}\nafter", "MIIBOgIBAAJBAKj")
        self.assertEqual(result, f"before\n{REDACTED}\nafter")
        for kind in ("PRIVATE KEY", "EC PRIVATE KEY", "OPENSSH PRIVATE KEY", "ENCRYPTED PRIVATE KEY"):
            with self.subTest(kind):
                block = f"-----BEGIN {kind}-----\nAAAAfake\n-----END {kind}-----"
                self.assertEqual(redact(block), REDACTED)

    def test_a_pem_block_cut_short_is_redacted_to_the_end(self) -> None:
        cut = "line 1\n-----BEGIN PRIVATE KEY-----\nMIIfakefakefake\nmore"
        self.assertEqual(redact(cut), f"line 1\n{REDACTED}")

    def test_a_public_key_or_certificate_is_kept(self) -> None:
        text = "-----BEGIN PUBLIC KEY-----\nabc\n-----END PUBLIC KEY-----"
        self.assertEqual(redact(text), text)

    def test_assignments_keep_the_key_name(self) -> None:
        cases = {
            "api_key=abc123def": "api_key=[redacted]",
            "API_KEY = 'abc 123'": "API_KEY = [redacted]",
            'apiKey: "abc"': "apiKey: [redacted]",
            "secret: hunter2": "secret: [redacted]",
            "client_secret=zzz;": "client_secret=[redacted];",
            "token=abc, next": "token=[redacted], next",
            "GITHUB_TOKEN=abcdef": "GITHUB_TOKEN=[redacted]",
            "password=hunter2": "password=[redacted]",
            "db.password: hunter2": "db.password: [redacted]",
            '"access_token": "abc.def"': '"access_token": [redacted]',
            "export AWS_SECRET_ACCESS_KEY=abc/def+ghi": "export AWS_SECRET_ACCESS_KEY=[redacted]",
            "pwd = x": "pwd = [redacted]",
        }
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(redact(text), expected)

    def test_a_token_inside_an_assignment_is_redacted_once(self) -> None:
        self.assertEqual(redact(f"OPENAI_API_KEY={FAKE_SK}"), "OPENAI_API_KEY=[redacted]")
        self.assertEqual(redact(f'api_key = "{FAKE_SK}"'), 'api_key = "[redacted]"')

    def test_forms_found_in_project_files(self) -> None:
        # Each of these came back unredacted from read_file.
        cases = {
            "DATABASE_URL=postgres://admin:Hunter2Pass@db.prod:5432/app": "Hunter2Pass",
            "see https://user:Sup3rS3cret@example.com/x": "Sup3rS3cret",
            "login('hf_AbCdEfGhIjKlMnOpQrStUvWxYz01234567')": "hf_AbCdEfGh",
            "stripe.api = 'sk_live_51HabcdEFGH1234567890ab'": "sk_live_51H",
            "key = 'rk_test_51HabcdEFGH1234567890ab'": "rk_test_51H",
            "gitlab('glpat-AbCdEfGhIjKlMnOpQrSt')": "glpat-AbCd",
            "npm('npm_AbCdEfGhIjKlMnOpQrStUvWxYz0123456789')": "npm_AbCd",
            "SOME_SERVICE_PRODUCTION_ENVIRONMENT_DEPLOY_TOKEN=plainvalue12345": "plainvalue12345",
            "Authorization: Basic YWRtaW46SHVudGVyMlBhc3M=": "YWRtaW46",
            '{"password": "abcd\\"SECRETTAIL"}': "SECRETTAIL",
            "password: |\n  Hunter2MultiLine\n  more": "Hunter2MultiLine",
            "db:\n  api_key: >-\n    folded\n    Hunter2Folded\n  host: x": "Hunter2Folded",
            "secrets:\n  github: plain_value_here\nnext: 1": "plain_value_here",
        }
        for text, secret in cases.items():
            with self.subTest(text):
                self.assertRedacted(text, secret)
        self.assertEqual(redact("password: |\n  Hunter2\n\n  more\nhost: db"), "password: [redacted]\n  [redacted]\n\n  [redacted]\nhost: db")
        self.assertEqual(redact("https://user:pw1@example.com"), "https://user:[redacted]@example.com")
        self.assertEqual(redact("Basic usage and basic configuration"), "Basic usage and basic configuration")
        self.assertEqual(redact("http://example.com:8080/path"), "http://example.com:8080/path")

    def test_line_redactor_keeps_state_across_lines_it_does_not_show(self) -> None:
        lines = LineRedactor()
        lines.skip("-----BEGIN OPENSSH PRIVATE KEY-----")
        self.assertEqual(lines.line("b3BlbnNzaC1rZXktdjEAAAAABG5vbmU/short/a1"), REDACTED)
        self.assertEqual(lines.line("-----END OPENSSH PRIVATE KEY-----"), REDACTED)
        self.assertEqual(lines.line("plain"), "plain")
        lines.skip("token: |")
        self.assertEqual(lines.line("    hidden value"), f"    {REDACTED}")
        self.assertEqual(lines.line("other: 1"), "other: 1")
        self.assertEqual(LineRedactor().line(f"x {FAKE_PEM.replace(chr(10), ' ')} y"), f"x {REDACTED} y")

    def test_bearer_headers(self) -> None:
        self.assertEqual(redact("Authorization: Bearer abcdefghijklmnop1234"), "Authorization: Bearer [redacted]")

    def test_long_mixed_base64_runs(self) -> None:
        run = "QmFzZTY0RmFrZUZha2VGYWtlRmFrZUZha2VGYWtlRmFrZTEyMzQ1Njc4OTA"
        self.assertEqual(redact(f"x {run} y"), f"x {REDACTED} y")

    def test_ordinary_text_is_kept(self) -> None:
        texts = [
            "def tokenize(text):\n    return text.split()",
            "if password == expected:",
            "if token:\n    return refresh()",
            "commit 3f2a9c1e5b7d4f6a8c0e2b4d6f8a1c3e5b7d9f0a",
            "src/main/java/com/example/project/MyApplication2Tests",
            "The frame pacing is decided in brain/jarvis/lifecycle/frames.py.",
            "skeleton sk-short",
            "ask-for-help",
            "",
        ]
        for text in texts:
            with self.subTest(text):
                self.assertEqual(redact(text), text)

    def test_redaction_is_idempotent(self) -> None:
        text = f"key={FAKE_SK}\n{FAKE_PEM}\nAuthorization: Bearer abcdefghijklmnop1234 {FAKE_JWT}"
        once = redact(text)
        self.assertEqual(redact(once), once)

    def test_overlapping_prefixes_keep_non_tokens_and_redact_the_next_token(self) -> None:
        self.assertEqual(redact("eyJeyJ.short." + FAKE_JWT), "eyJeyJ.short.[redacted]")
        self.assertEqual(redact("log-" + "eyJ" * 200 + FAKE_JWT), "log-[redacted]")

    def test_hostile_input_takes_linear_time(self) -> None:
        hostile = [
            "a-" * 20_000,
            "token" * 8_000,
            "x" * 40_000 + "=",
            "A1b" * 13_000,
            "-----BEGIN PRIVATE KEY-----" * 1_500,
            "api_key" + " " * 40_000 + "=",
            "eyJ" * 13_000,
            "a" * 39 + "token" + "b" * 39 + "=",
            "pwd=\"" * 8_000,
            "x://" * 10_000,
            "https://" + "u" * 40_000 + ":",
            "basic " * 7_000,
            '"password": "' + "\\x" * 20_000,
            "password: |\n" + " " * 40_000,
            ("token:\n" + " " * 1000 + "\n") * 40,
        ]
        for text in hostile:
            start = time.perf_counter()
            redact(text)
            self.assertLess(time.perf_counter() - start, 1.0, text[:20])


if __name__ == "__main__":
    unittest.main()
