# Linux X11 terminal window lab

This probe creates a mapped Avalonia window in the disposable `AL-Platform-Lab` WSL guest. A fixed `/bin/sh` command writes to a Linux PTY. The probe feeds those bytes to the pinned AL `TerminalScreen` and draws its frame with AL `TerminalPainter` through Avalonia's X11 software renderer. The verifier reads pixels from the X server, resizes the native window and checks the updated terminal grid.

## Reproduce the probe

Run from the platform root on Windows with Python, the .NET 10 SDK and the disposable Ubuntu 24.04 x64 WSL2 distribution named `AL-Platform-Lab`. The guest uses its stock Linux PTY, `/bin/sh`, `libX11`, `xauth` and DejaVu Sans Mono. The probe unpacks the distro's signed Xvfb packages to a private directory. The tested Ubuntu Xvfb version was `2:21.1.12-1ubuntu1.9`.

Use the [CPU render fixture](../linux_pty/render) bundle for the verified .NET `10.0.16` Linux x64 runtime. Set `RENDER_BUNDLE` to that ZIP, `AL_CORE` to its `Devolutions.Terminal.Core.dll`, and `AL_COMMANDS` to `AL.Commands.dll` built from the pinned AL component. The window fixture uses Avalonia X11 and Skia `11.3.8` with SkiaSharp `2.88.9`. The tested publish had byte-identical Avalonia Base, managed and native SkiaSharp, and terminal core binaries to the CPU fixture.

Set `LAB_OUT` to an existing private directory on the lab build drive. Use new evidence directory names on repeat runs.

```powershell
$env:TEMP = "$LAB_OUT/tmp"
$env:TMP = $env:TEMP
$env:DOTNET_CLI_HOME = "$LAB_OUT/cli-home"
$env:NUGET_PACKAGES = "$LAB_OUT/nuget"
$env:DOTNET_GENERATE_ASPNET_CERTIFICATE = "false"
New-Item -ItemType Directory -Force -Path $env:TEMP, $env:DOTNET_CLI_HOME, $env:NUGET_PACKAGES | Out-Null
rtk proxy dotnet publish tests/lab/linux_window/LinuxWindowProbe.csproj -c Release -r linux-x64 --self-contained false --artifacts-path "$LAB_OUT/dotnet" -o "$LAB_OUT/publish" "-p:CorePath=$AL_CORE" "-p:CommandsPath=$AL_COMMANDS"
rtk proxy python -B tests/lab/linux_window/archive.py --directory "$LAB_OUT/x11-archives"
rtk proxy python -B tests/lab/linux_window/probe.py --publish "$LAB_OUT/publish" --render-bundle "$RENDER_BUNDLE" --archive-dir "$LAB_OUT/x11-archives" --output "$LAB_OUT/window-evidence"
rtk proxy python -B tests/lab/linux_window/probe.py --publish "$LAB_OUT/publish" --render-bundle "$RENDER_BUNDLE" --archive-dir "$LAB_OUT/x11-archives" --output "$LAB_OUT/window-benchmark" --benchmark-trials 12
```

The host fetches Ubuntu archives. The guest verifies the signed release and package digests using its Ubuntu archive keyring before unpacking them. Xvfb and the app run in private network, mount and PID namespaces. Xvfb uses a Unix socket in private `/tmp` with a disposable Xauthority cookie. The app runs as the guest's `lab` user on this display, with a cleared inherited environment and a private runtime directory. The probe produces a JSON report and PNGs captured from the mapped X11 window.

## Benchmark scope

The benchmark launches 12 fresh app processes per profile, alternating default affinity and one allowed logical CPU with a 96 MiB .NET GC heap limit. All runs share a single Xvfb instance and unpacked files in the guest's private `tmpfs`. The probe does not flush filesystem caches. It times Xvfb setup separately, then measures process launch to the mapped window and to the first color- and cursor-verified frame. The first-frame timing includes X11 polling and pixel readback. The report includes minimum, median, interpolated p95 and maximum. App RSS is Linux `VmHWM` sampled after the second capture, excludes Xvfb and includes native memory. The GC limit applies to managed heap memory.

Resize exercises the native X11 window and AL terminal grid. The synthetic shell command finishes before the window opens. The measurements cover this isolated renderer on one WSL2 host. Full `AL.Desktop` startup, live keyboard input and physical Linux hardware fall outside the probe.

## Dependency advisory

The original WSL benchmark used Avalonia's transitive `Tmds.DBus.Protocol` `0.21.2`. NuGet reported `NU1903` with high severity for `CVE-2026-39959`. The current lab project and offline bundle pin the advisory's backport `0.21.3`. Treat the original benchmark and bundle results as separate builds. [GitHub Advisory Database](https://github.com/advisories/GHSA-xrw6-gwf8-vvr9)

The fixture disables Avalonia's D-Bus menu, file picker and session management. It inherits no session bus address and uses private `/run`, `/tmp` and `XDG_RUNTIME_DIR`.

## Prepare the offline bundle

Reuse the current lab publish, CPU render bundle and downloaded Ubuntu archives. Supply the publish's NuGet cache and the pinned Devolutions.Terminal.Control 2027.1.0 package so the kit can retain the supplied notices. Set `CORE_PACKAGE` to that NUPKG. Keep the ZIP on the build drive and transfer it privately with its SHA-256.

```powershell
rtk proxy python -B tests/lab/linux_window/probe.py --publish "$LAB_OUT/publish" --render-bundle "$RENDER_BUNDLE" --archive-dir "$LAB_OUT/x11-archives" --nuget-packages "$env:NUGET_PACKAGES" --core-package "$CORE_PACKAGE" --bundle-out "$LAB_OUT/al-linux-window-v2.zip"
```

Follow the [offline run instructions](OFFLINE.md) on the second machine. They are included in the ZIP.
