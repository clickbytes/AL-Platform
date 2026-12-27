# Linux PTY host restart lab

Run the probe as a non-root user on Linux with Python 3.11 or newer. From Windows, supply a new report path inside an existing private build-drive directory. The WSL launcher uses the `lab` user in `AL-Platform-Lab` with a fresh PID and loopback-only network namespace.

```powershell
rtk proxy python -B tests/lab/linux_pty/restart/wsl.py --report "$env:LAB_OUT/pty-restart.json"
```

On Linux, use the direct entry point from the platform root.

```bash
python3 -B tests/lab/linux_pty/restart/probe.py
```

Two distinct client processes use a private Unix socket to attach to one PTY host. The test removes the first client, records output from the child while there are zero attached clients, and checks replay and input delivery with the same generation, PID and Linux start ticks. Killing the exact host with `SIGKILL` closes the attached client's connection. The old PTY child receives `SIGHUP` and the probe reaps it.

The probe then explicitly starts a replacement at the same socket path and with the same logical session label. It checks refusal of the old attachment and exit request, the old generation with current PIDs and start ticks, and the current generation with mismatched child start ticks. Stale requests exit with `65`. The replacement's independent PTY input file stays empty until the probe sends a valid exit. Temporary files, process handles and the socket are removed on teardown.

This fixture covers local PTY lifetime, a short memory-only output buffer and reference validation. The old-generation test uses the replacement's live PID and birth fields to exercise the guard. Actual PID reuse, machine reboot, saved desktop layouts and production host behavior fall outside the probe.
