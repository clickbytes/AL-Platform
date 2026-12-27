# Windows 11 guest desktop probe

Run this fixture **inside the disposable guest**. It supports a Windows 11 x64 Hyper-V workstation with a dedicated local `ALProbe` account signed in at the active guest console. A controller can queue the commands through an already-provisioned interactive task in that account. Close the VM viewer on the operator computer, keep the guest console unlocked, and disable drive, clipboard and credential sharing. WinRM and service session 0 cannot stand in for the interactive console. A guest process cannot verify that an operator closed an external viewer.

The default mode only inspects the local operating system, Hyper-V manufacturer and model, SMBIOS VM UUID, account and active console session. It also checks an existing guest permit when the machine qualifies. A refused preflight exits 2 and reports `desktopStarted: false`. There is no command-line option to supply synthetic hardware information to the live runner.

```powershell
python -B tests/lab/windows_vm/probe.py
python -B tests/lab/windows_vm/preflight_checks.py -v
```

The second command uses synthetic inventory and two independent groups of console-only test processes. It exercises timeout cleanup and checks that shutting down the owned process tree leaves the unrelated process running.

## Prepare a guest-only permit

Use a fresh guest checkpoint, Python 3.11+ and a private, fixed scratch volume outside the system drive. Use the build-environment helper for project `AL-Platform`, toolchain `other`, job `windows-vm` to create the directory `<build drive>:\Build\AL-Platform\windows-vm\other`. Restrict access to the guest administrator and lab account. Stage the reviewed package from [the pinned terminal component](../../../components/terminal) on guest-local storage. The runner verifies the exact archive SHA-256 from the tested delivery.

Provision the dedicated guest permit directory `%ProgramData%\AL-Platform-Lab\windows-vm\permits` so the lab account can claim its single-run permits. The guest owner creates one new `<run>.json` there once the console and isolation conditions are satisfied. Supply these values:

| Field | Guest value |
| --- | --- |
| `run` | A fresh GUID rendered as 32 lowercase hexadecimal characters without separators |
| `probe` | `desktop` |
| `commit` | `23d64a6a8f639f35eb7702becba25c8db8062afb` |
| `archiveSha256` | `571c978499ce43d582e4cdd5965d0cbc8949043e74541cfc9bbd8842a8432d22` |
| `vmUUID` | The guest’s `(Get-CimInstance Win32_ComputerSystemProduct).UUID` |
| `sid` | The SID of the dedicated guest-local `ALProbe` account |
| `offlineGuestConsole` | JSON boolean `true`, attesting that the external viewer is closed |
| `expiresUtc` | An ISO 8601 UTC timestamp at most 15 minutes ahead |

Run preflight with the new permit. In the same guest account, run the probe against the pinned archive before the permit expires.

```powershell
python -B tests/lab/windows_vm/probe.py --run-id $RunId
python -B tests/lab/windows_vm/probe.py --run-id $RunId --archive $Archive --job-root $GuestJobRoot --run
```

The runner claims the permit once and extracts the verified package into a new per-run directory. A Windows Job Object owns a small gated controller, the native program and its descendants. Admission happens before launching the program. Closing the job handle terminates only this run’s remaining descendants, including after a timeout. The native command is `AL.Desktop.exe --probe <private-report-path>` with a 70-second limit. AL selects its own private session instance. It renders a frame from each of the two synthetic shells in the guest. The fixture accepts exit 0, a passing native report, one host generation and two distinct shell sessions.

On success, `run-<run>/result.json` contains the component commit, lab run identifier, synthetic shell names, host generation and session IDs. The raw report and extracted package are removed. A failure leaves diagnostic staging private to the guest. Return only the sanitized result before restoring its checkpoint. The workflow does not claim reconnection, viewer isolation, checkpoint restoration or native rendering until the corresponding live guest observations are recorded in [the Windows lab issue](https://github.com/clickbytes/AL-Platform/issues/9).
