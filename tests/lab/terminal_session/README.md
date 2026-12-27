# Headless terminal session probes

Use the Windows x64 package built from the pinned AL component revision. The driver requires the build machine's local delivery manifest and verifies the archive SHA-256 against it. It extracts a disposable copy, registers the test client with that copy's image manifest, and gives each invocation a fresh `AL_SESSION_INSTANCE`. This isolates the named pipes, agent storage and logs. The test client and the owner launch without a window and use synthetic Command Prompt shells.

Resolve a private build directory using the machine's build policy before compiling. Set `TEMP` and `TMP` to an existing directory under that job. Compile the two managed clients with the .NET 10 SDK using the ModuleApps checkout pinned by [AL's build guide](../../../components/terminal/docs/guides/build.md).

```powershell
rtk proxy dotnet build components/terminal/tests/Integration/Sessions/AL.SessionProbe/AL.SessionProbe.csproj -c Release --artifacts-path "$LabRoot/dotnet" "-p:ModuleAppsRoot=$ModuleAppsRoot"
rtk proxy dotnet build tests/lab/terminal_session/EventProbe.csproj -c Release --artifacts-path "$LabRoot/dotnet" "-p:ModuleAppsRoot=$ModuleAppsRoot"
rtk proxy pwsh -NoProfile -File tests/lab/terminal_session/run.ps1 -LabRoot "$LabRoot" -DeliveryManifest "$DeliveryManifest" -ProbeBuild "$LabRoot/dotnet/bin/AL.SessionProbe/release" -EventProbeBuild "$LabRoot/dotnet/bin/EventProbe/release"
```

The `ownership` and `continuity` cases are the upstream AL probes compiled from the pinned component. `ownership` checks observer enforcement, competing writer transfers and stale mutations. `continuity` checks 20 reattachments to the same shell and host generation, with a retained command counter.

The optional `event` case records a synthetic event with the private host instance, owner generation and process identity, session ID and shell birth. It reads the stored event back, observes that exact session, exercises detach and reattach, verifies writer transfer and rejects input from the old writer. It ends the authenticated owner from the private copy and checks that its replacement rejects the old session and event.

Each run keeps `delivery.json`, scenario stdout, scenario stderr and the optional synthetic event in its private report directory. A successful run removes its extracted package and profiles. A failed run leaves its work files for diagnosis. Publish sanitized outcomes and counts in the owning issue. Record the native UI and physical-host trials separately in the [test lab](../../../docs/TEST-LAB.md).
