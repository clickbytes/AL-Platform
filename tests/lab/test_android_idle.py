"""Run the deep-idle admission logic across a simulated hour and verify its evidence."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from check_android_push import idle_window


class IdleGuest:
    def __init__(self, transition):
        self.elapsed = 0
        self.forced = False
        self.home = False
        self.transition = transition

    def shell(self, *args):
        if args == ("cmd", "deviceidle", "get", "deep"):
            if not self.forced:
                return "ACTIVE"
            return "IDLE" if self.elapsed < 3600 else self.transition
        if args == ("dumpsys", "deviceidle", "force-idle"):
            self.forced = True
        if args == ("dumpsys", "deviceidle", "unforce"):
            self.forced = False

    def advance(self, seconds):
        self.elapsed += seconds

    def verify_home(self):
        self.home = True


class IdleAdmissionTest(unittest.TestCase):
    def exercise(self, directory, guest):
        options = SimpleNamespace(idle_seconds=3600, step_maintenance=False, avd="fixture",
                                  report=Path(directory) / "report.json")
        with patch("check_android_push.time.monotonic", side_effect=lambda: guest.elapsed), \
                patch("check_android_push.time.sleep", side_effect=guest.advance), \
                patch("check_android_push._require_identity"):
            with idle_window(guest, options) as observation:
                return observation

    def test_natural_maintenance_at_deadline_can_admit_a_job(self):
        with tempfile.TemporaryDirectory() as directory:
            guest = IdleGuest("IDLE_MAINTENANCE")
            self.assertEqual(self.exercise(directory, guest), (3600, "IDLE_MAINTENANCE"))
            rows = json.loads((Path(directory) / "report.idle.json").read_text())
            self.assertEqual(len(rows), 61)
            self.assertEqual(rows[-1], {"seconds": 3600, "state": "IDLE_MAINTENANCE"})
            self.assertTrue(guest.home)
            self.assertFalse(guest.forced)

    def test_active_guest_is_recorded_and_refused_before_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            guest = IdleGuest("ACTIVE")
            with self.assertRaisesRegex(RuntimeError, "ACTIVE"):
                self.exercise(directory, guest)
            rows = json.loads((Path(directory) / "report.idle.json").read_text())
            self.assertEqual(rows[-1], {"seconds": 3600, "state": "ACTIVE"})
            self.assertTrue(guest.home)
            self.assertFalse(guest.forced)
