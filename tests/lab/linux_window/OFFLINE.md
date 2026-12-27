# Offline Linux terminal window probe

Transfer the ZIP to the second machine and extract it. Verify the ZIP SHA-256 against the checksum received from the lab. This bundle targets Ubuntu 24.04 x86_64 with Python 3.12+, `sudo`, kernel support for mount, PID and network namespaces and OverlayFS, and the stock tools `gpgv`, `dpkg-deb`, `iproute2` and `xauth`. Prepare the standard Ubuntu desktop libraries, including `libX11`, `libXext`, `libXi`, `libXrandr`, `libXrender`, `libGL`, `libfontconfig` and `libfreetype`, and the DejaVu Sans Mono font before taking the machine offline. A disposable Ubuntu desktop VM on the second laptop is preferred for the privileged namespace setup.

From the extracted folder, run this single command as a regular user with sudo access. Pick a fresh destination outside the extracted folder.

```bash
python3 -B run-linux.py --output "$HOME/al-window-evidence"
```

The runner requests local sudo authorization to create private mount, network and PID namespaces. It starts Xvfb on a private Unix socket, then runs the shell and Avalonia application as the invoking user. The fixture starts no service and uses no existing display. The namespaces have only loopback, and all runtime, Xvfb and program files are supplied by the bundle. The guest verifies the Ubuntu archive signatures and package hashes. Windows, WSL, a .NET installation and a repository checkout are unnecessary on the target machine.

The output contains `report.json` and two PNG captures from the real private X11 window. The probe checks the PTY output, Unicode, ANSI colors and cursor pixels, then changes the native window size and checks the new terminal grid. It shuts down its app and display and removes its private runtime directories. This is the pinned AL terminal renderer in a small fixture window. It measures the selected Linux environment and hardware, with the full desktop application and interactive keyboard outside the experiment.

The bundle carries .NET 10.0.16, Avalonia 11.3.8, SkiaSharp 2.88.9 and `Tmds.DBus.Protocol` 0.21.3. The application disables D-Bus menu and file picker integration and session management. [Dependency advisory](https://github.com/advisories/GHSA-xrw6-gwf8-vvr9)

Keep this laboratory kit private. It preserves the original runtime tarball and Ubuntu packages and includes the supplied NuGet license files, notices and package metadata under `licenses/nuget`. Public redistribution would require its own license and attribution review.
