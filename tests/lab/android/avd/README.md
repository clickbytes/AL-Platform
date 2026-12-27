# Headless Android boot smoke test

Run from the platform root on Windows with Python 3.12+, PowerShell 7, JDK 21, hardware emulation, and an Android SDK containing Emulator, Platform-Tools, `cmdline-tools/latest`, and the Android 36 Google APIs x86_64 image. Use `build-env.ps1` to choose a private build-drive job, then set `$LAB_OUT` to its existing output directory. Set `$ANDROID_SDK`, `$JDK` and the example port numbers to match the lab.

The ADB server port must be distinct from the emulator's even console port and its adjacent transport port. Use a new run directory. `--preflight` checks the tools, image metadata and whether the ports can be bound. It starts no SDK executables and creates no profile.

```powershell
$options = @('--sdk', $ANDROID_SDK, '--java-home', $JDK,
             '--output', "$LAB_OUT/avd-smoke-01", '--adb-port', '5136', '--console-port', '5586')
rtk proxy python -B tests/lab/android/avd/smoke.py @options --preflight
rtk proxy python -B tests/lab/android/avd/smoke.py @options
```

The smoke test creates an `AL_Test_` profile and private ADB key, starts a loopback ADB server, then runs the emulator with `-no-window -no-audio -no-snapshot`. It checks listener ownership, the console's AVD name, Android boot completion and API 36. It uses no default-port ADB commands. The supervisor stops only the Windows job it created for the SDK process tree and checks that the ports are clear. A passed run removes the profile and keeps the report and SDK logs. A failed run keeps the directory private for diagnosis. [Android emulator command-line reference](https://developer.android.com/studio/run/emulator-commandline) · [Windows job objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)

This command owns one boot and teardown. It installs no APK and finishes as soon as the boot checks pass. Use the existing device drivers separately on a provisioned AVD for app scenarios.

Run the unit checks with `TEMP` and `TMP` set to the private build-drive temporary directory. They use stub SDK files, a local test socket and an owned Python process.

```powershell
rtk proxy python -B -m unittest discover -s tests/lab/android/avd -v
```
