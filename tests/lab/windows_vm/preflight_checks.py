"""Use synthetic inventory fixtures and console-only processes to verify the VM runner."""

import ctypes
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

import owned_job
import probe


class PreflightChecks(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.run_id = uuid.uuid4().hex
        self.facts = dict(workStation=True, win11=True, x64=True, build=26100, maker="Microsoft Corporation",
                          model="Virtual Machine", vmUUID=str(uuid.uuid4()), labAccount=True,
                          sid="fixture-user", interactive=True, session=1, consoleSession=1)
        self.permit = dict(run=self.run_id, probe="desktop", commit=probe.PIN, archiveSha256=probe.ARCHIVE_SHA256,
                           vmUUID=self.facts["vmUUID"], sid=self.facts["sid"], offlineGuestConsole=True,
                           expiresUtc=(self.now + timedelta(minutes=5)).isoformat())

    def test_synthetic_inventory(self):
        self.assertIsNone(probe.guest_denial(self.facts))
        for change in (dict(workStation=False), dict(win11=False), dict(build=19044), dict(maker="Workstation"),
                       dict(model="Workstation"), dict(vmUUID=""), dict(labAccount=False),
                       dict(interactive=False), dict(consoleSession=0), dict(session=0)):
            with self.subTest(change=change):
                self.assertIsNotNone(probe.guest_denial(dict(self.facts, **change)))

    def test_synthetic_permit(self):
        self.assertIsNone(probe.permit_denial(self.facts, self.permit, self.run_id, self.now))
        for change in (dict(sid="other-user"), dict(vmUUID=str(uuid.uuid4())), dict(commit="0"*40),
                       dict(run=uuid.uuid4().hex), dict(archiveSha256="0"*64), dict(offlineGuestConsole=False),
                       dict(expiresUtc=(self.now - timedelta(seconds=1)).isoformat()),
                       dict(expiresUtc=(self.now + timedelta(hours=1)).isoformat())):
            with self.subTest(fields=list(change)):
                self.assertIsNotNone(probe.permit_denial(self.facts, dict(self.permit, **change), self.run_id, self.now))

    def test_component_report_requires_two_distinct_shells_in_one_generation(self):
        generation = str(uuid.uuid4())
        rows = [dict(Shell=shell, Generation=generation, Session=str(uuid.uuid4())) for shell in ("cmd", "powershell")]
        self.assertEqual(len(probe.shell_summary(dict(Passed=True, Error=None, Shells=rows))["sessionIds"]), 2)
        rows[0]["Session"] = rows[1]["Session"]
        with self.assertRaises(ValueError):
            probe.shell_summary(dict(Passed=True, Error=None, Shells=rows))

    @unittest.skipUnless(os.name == "nt", "Windows kernel job required")
    def test_controller_returns_child_exit_code(self):
        with tempfile.TemporaryDirectory(prefix="al-vm-exit-check-") as directory:
            self.assertEqual(owned_job.run([sys.executable, "-I", "-B", "-c", "raise SystemExit(23)"],
                                           Path(directory), os.environ.copy(), timeout=5), 23)

    @unittest.skipUnless(os.name == "nt", "Windows kernel job required")
    def test_timeout_ends_owned_descendants_and_keeps_unrelated_process(self):
        with tempfile.TemporaryDirectory(prefix="al-vm-job-check-") as directory:
            root = Path(directory)
            marker = root / "descendant"
            # Every process here is a Python console sleeper. No desktop program runs.
            child = "import os,sys,time;from pathlib import Path;Path(sys.argv[1]).write_text(str(os.getpid()));time.sleep(30)"
            parent = "import subprocess,sys,time;subprocess.Popen(sys.argv[1:]);time.sleep(30)"
            sleeper = subprocess.Popen([sys.executable, "-I", "-B", "-c", "import time;time.sleep(30)"],
                                       creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    owned_job.run([sys.executable, "-I", "-B", "-c", parent, sys.executable, "-I", "-B", "-c",
                                   child, str(marker)], root, os.environ.copy(), timeout=2)
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
                kernel.OpenProcess.restype = ctypes.c_void_p
                handle = kernel.OpenProcess(0x00100000, False, int(marker.read_text()))
                if handle:
                    try:
                        self.assertEqual(kernel.WaitForSingleObject(ctypes.c_void_p(handle), 3000), 0)
                    finally:
                        kernel.CloseHandle(ctypes.c_void_p(handle))
                else:
                    self.assertEqual(ctypes.get_last_error(), 87)  # PID no longer exists
                self.assertIsNone(sleeper.poll())
            finally:
                sleeper.terminate()
                sleeper.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
