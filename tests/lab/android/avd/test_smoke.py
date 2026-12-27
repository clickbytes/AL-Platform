"""Validate the launcher without running ADB, Java or Emulator binaries."""

from contextlib import closing
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from job import Job
from smoke import IMAGE, _delete_profile, _run_guest, output_path, ports, preflight, require_free


@unittest.skipUnless(os.name == "nt", "Windows launcher")
class PreflightTest(unittest.TestCase):
    def test_bad_ports_never_invoke_sdk(self):
        for adb, console in ((5037, 5586), (5586, 5586), (5587, 5586), (1023, 5586),
                             (5136, 5585), (5136, 5684), (65536, 5586)):
            with self.subTest(adb=adb, console=console), self.assertRaises(ValueError):
                ports(adb, console)
        self.assertEqual(ports(5136, 5586), (5136, 5586, 5587))

    def test_occupied_test_socket_is_rejected(self):
        with socket.socket() as witness:
            witness.bind(("127.0.0.1", 0))
            witness.listen(1)
            with self.assertRaisesRegex(ValueError, "unavailable"):
                require_free((witness.getsockname()[1],))

    def test_profile_and_installed_image_validation(self):
        with tempfile.TemporaryDirectory(prefix="avd-preflight-") as temporary:
            root = Path(temporary).resolve()
            self.assertEqual(output_path(root / "new-run"), root / "new-run")
            sdk, java = root / "SDK with spaces", root / "JDK with spaces"
            image = sdk.joinpath(*IMAGE.split(";"), "source.properties")
            for path in (sdk / "platform-tools/adb.exe", sdk / "emulator/emulator.exe",
                         sdk / "cmdline-tools/latest/lib/avdmanager-classpath.jar", java / "bin/java.exe", image):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            args = SimpleNamespace(sdk=sdk, java_home=java, output=root / "new-run", adb_port=5136,
                                   console_port=5586, boot_timeout=180)
            with patch("smoke.require_free") as available:
                with self.assertRaisesRegex(ValueError, "metadata"):
                    preflight(args)
                self.assertFalse(available.called)
                image.write_text("AndroidVersion.ApiLevel=36\nSystemImage.TagId=google_apis\n"
                                 "SystemImage.Abi=x86_64\nPkg.Revision=7\n", encoding="utf-8")
                self.assertEqual(preflight(args)["image_revision"], "7")
                available.assert_called_once_with((5136, 5586, 5587))
            self.assertFalse(args.output.exists())
            args.output.mkdir()
            with self.assertRaisesRegex(ValueError, "new private run"):
                output_path(args.output)
            with self.assertRaisesRegex(ValueError, "build drive"):
                output_path(Path(__file__).parent / "forbidden-run")
            checkout = root / "linked-checkout"
            checkout.mkdir()
            (checkout / ".git").write_text("gitdir: elsewhere\n")
            with self.assertRaisesRegex(ValueError, "build drive"):
                output_path(checkout / "forbidden-run")

    def test_remove_owned_profile_and_keep_report_files(self):
        with tempfile.TemporaryDirectory(prefix="avd-cleanup-") as temporary:
            run = Path(temporary).resolve()
            (run / "profile/tmp").mkdir(parents=True)
            (run / "profile/tmp/owned").touch()
            (run / "report.json").touch()
            _delete_profile(run)
            self.assertFalse((run / "profile").exists())
            self.assertTrue((run / "report.json").is_file())

    def test_windows_job_stops_only_its_owned_process(self):
        name = f"Local\\AL-Android-Preflight-{secrets.token_hex(8)}"
        with closing(Job(name, owner=True)) as job, subprocess.Popen(
                [sys.executable, "-B", "-c", "import sys; sys.stdin.read()"],
                stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as child:
            job.assign(child.pid)
            with closing(Job(name)) as observer:
                self.assertTrue(observer.owns(child.pid))
                self.assertFalse(observer.owns(os.getpid()))
            job.stop()
            self.assertEqual(child.wait(timeout=5), 1)

    def test_boot_sequence_with_stub_tools_uses_only_bound_profile_and_ports(self):
        plan = dict(sdk="fixture-sdk", java_home="fixture-jdk", ports=(5136, 5586, 5587), timeout=20,
                    image_revision="7", adb="fixture-adb", java="fixture-java", emulator="fixture-emulator",
                    avdmanager="fixture-sdk/cmdline-tools/latest/lib/avdmanager-classpath.jar",
                    name="AL_Test_1234567890", job="fixture-job")
        calls = []

        def fake_run(arguments, **kwargs):
            calls.append(arguments)
            executable, *words = arguments
            response = ""
            if executable == plan["java"]:
                self.assertIn(f"-Dcom.android.sdkmanager.toolsdir={Path(plan['avdmanager']).parent.parent}", words)
                avd = Path(kwargs["env"]["ANDROID_AVD_HOME"]) / (plan["name"] + ".avd")
                avd.mkdir()
                (avd / "config.ini").write_text("disk.dataPartition.size=9999999999\n")
            elif "keygen" in words:
                key = Path(words[-1])
                key.touch()
                key.with_suffix(".pub").touch()
            elif words[-1] == "devices":
                response = "List of devices attached\nemulator-5586\tdevice\n"
            elif words[-3:] == ["emu", "avd", "name"]:
                response = plan["name"] + "\nOK\n"
            elif words[-1] == "sys.boot_completed":
                response = "1\n"
            elif words[-1] == "ro.build.version.sdk":
                response = "36\n"
            else:
                self.fail(f"Unexpected fixture call {words}")
            return SimpleNamespace(stdout=response.encode())

        with tempfile.TemporaryDirectory(prefix="avd-stub-run-") as temporary:
            plan["output"] = temporary
            with patch("smoke._prefix", return_value=[]), patch("smoke.subprocess.run", side_effect=fake_run), \
                    patch("smoke.subprocess.Popen", return_value=SimpleNamespace(poll=lambda: None)) as launch, \
                    patch("smoke.require_free"), patch("smoke._owned_listeners", side_effect=lambda _, ports: set(ports)):
                self.assertEqual(_run_guest(plan)["serial"], "emulator-5586")
            start_adb, start_emu = launch.call_args_list
            self.assertEqual(start_adb.args[0], ["fixture-adb", "-L", "tcp:5136", "nodaemon", "server"])
            self.assertEqual(start_adb.kwargs["env"]["ADB_USB"], "0")
            self.assertTrue({"-no-window", "-no-audio", "-no-snapshot"} <= set(start_emu.args[0]))
            self.assertTrue(all(call[1:5] == ["-H", "127.0.0.1", "-P", "5136"]
                                for call in calls if call[0] == plan["adb"]))


if __name__ == "__main__":
    unittest.main()
