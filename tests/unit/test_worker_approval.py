"""ApprovalPolicy: the settings, what a permission covers, and how it ends."""

import unittest

from jarvis.control.target import ControlTarget
from jarvis.worker.agent import WriteScope
from jarvis.worker.approval import DRIVE_ALWAYS_ASKS, NEVER_ONLY_DRY_RUN, ApprovalPolicy, control_scope, write_scope

NOTES = ControlTarget("com.apple.Notes", "Notes", 501)
MAIL = ControlTarget("com.apple.mail", "Mail", 502)


class PolicyTest(unittest.TestCase):
    def test_each_job_asks_by_default(self) -> None:
        policy = ApprovalPolicy()
        self.assertIsNone(policy.decide(write_scope(WriteScope(("/w",), False))))
        self.assertIsNone(policy.decide(control_scope("drive", None)))
        self.assertFalse(policy.offers_session("control"))
        with self.assertRaisesRegex(ValueError, "do not offer"):
            policy.grant(control_scope("drive", None))
        self.assertEqual(policy.active(), [])

    def test_a_session_permission_covers_its_scope_only(self) -> None:
        policy = ApprovalPolicy(write="session", control="session", control_mode="background")
        notes = control_scope("background", NOTES)
        policy.grant(notes)
        self.assertEqual(policy.decide(notes), "session")
        self.assertEqual(policy.decide(control_scope("background", ControlTarget("com.apple.Notes", "Notes", 999))), "session")
        self.assertIsNone(policy.decide(control_scope("background", MAIL)))
        roots = write_scope(WriteScope(("/w",), False))
        self.assertIsNone(policy.decide(roots))
        policy.grant(roots)
        self.assertEqual(policy.decide(roots), "session")
        self.assertIsNone(policy.decide(write_scope(WriteScope(("/w",), True))))  # network is part of the scope
        self.assertIsNone(policy.decide(write_scope(WriteScope(("/w", "/x"), False))))
        self.assertEqual([entry["access"] for entry in policy.active()], ["write", "control"])
        self.assertEqual(policy.active()[1]["app"], "Notes")

    def test_stop_ends_the_session_permissions_and_keeps_the_settings(self) -> None:
        policy = ApprovalPolicy(write="never", control="session")
        policy.grant(control_scope("dry-run", None))
        self.assertTrue(policy.end_session_grants())
        self.assertFalse(policy.end_session_grants())
        self.assertIsNone(policy.decide(control_scope("dry-run", None)))
        self.assertEqual(policy.decide(write_scope(WriteScope(("/w",), False))), "setting")

    def test_revoke_makes_every_job_ask_until_the_brain_stops(self) -> None:
        policy = ApprovalPolicy(write="never", control="session")
        policy.grant(control_scope("dry-run", None))
        self.assertTrue(policy.revoke("control"))
        self.assertEqual((policy.setting("control"), policy.setting("write")), ("each", "never"))
        self.assertTrue(policy.revoke())
        self.assertFalse(policy.revoke())
        self.assertEqual(policy.active(), [])
        self.assertIsNone(policy.decide(write_scope(WriteScope(("/w",), False))))

    def test_a_policy_of_the_same_brain_run_keeps_what_was_taken_back(self) -> None:
        policy = ApprovalPolicy(write="never", control="session")
        self.assertEqual(policy.revoked, frozenset())
        policy.revoke("write")
        self.assertEqual(policy.revoked, {"write"})
        renewed = ApprovalPolicy(write="never", control="session", revoked=policy.revoked)
        self.assertEqual((renewed.setting("write"), renewed.setting("control")), ("each", "session"))
        self.assertEqual(renewed.revoked, {"write"})
        self.assertEqual(renewed.active(), [])

    def test_control_in_drive_mode_always_asks_and_never_is_for_dry_runs_only(self) -> None:
        with self.assertRaisesRegex(ValueError, DRIVE_ALWAYS_ASKS):
            ApprovalPolicy(control="never", control_mode="drive")
        ApprovalPolicy(control="session", control_mode="drive")
        with self.assertRaisesRegex(ValueError, NEVER_ONLY_DRY_RUN):
            ApprovalPolicy(control="never", control_mode="background")
        ApprovalPolicy(control="session", control_mode="background")
        ApprovalPolicy(control="never", control_mode="dry-run")
        ApprovalPolicy(write="never", control_mode="drive")
        with self.assertRaisesRegex(ValueError, "must be one of"):
            ApprovalPolicy(write="always")

    def test_a_background_scope_needs_its_target_and_only_there(self) -> None:
        with self.assertRaisesRegex(ValueError, "background mode, and only there"):
            control_scope("background", None)
        with self.assertRaisesRegex(ValueError, "background mode, and only there"):
            control_scope("drive", NOTES)


if __name__ == "__main__":
    unittest.main()
