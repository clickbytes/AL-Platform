# Pair an Android device for the two lab services

The [paired route](src/main.rs) links a physical device to the lab through Iroh's default relays. Both processes make outbound connections. The host checks the tablet's authenticated endpoint ID before accepting a stream or connecting to a backend. The wire protocol selects either the job API or ntfy. Only the operator supplies the two destination ports, both on host loopback. Keep the synthetic job grant and ntfy topic permissions active throughout the trial.

1. Build on Windows or Linux with `cargo build --locked` from `tests/lab/iroh_transport/paired`. Run `cargo test --locked` for the isolated loopback trials. Set `CARGO_TARGET_DIR` externally. For the tablet install Rust target `aarch64-linux-android` and use the Android NDK toolchain, for example `cargo ndk -t arm64-v8a -p 35 build --locked`. Stage the resulting ELF binary in a private executable directory on the test tablet.
2. On each device run `al-paired-route keygen KEY_FILE` with a new filename in a private directory. It writes the disposable secret key and prints the public endpoint ID. Exchange the two public IDs through the existing trusted device-management connection.
3. On the host run `al-paired-route serve HOST_KEY TABLET_ID JOB_PORT NTFY_PORT TICKET_FILE`. The two ports are the actual host listener ports for this trial. Wait for the new ticket file and transfer it to the tablet. Treat it as private routing metadata.
4. Release any test ADB reverse mappings on device ports 38765 and 38766. On the device run `al-paired-route connect TABLET_KEY HOST_ID TICKET_FILE`. The client checks the host ID from pairing before contacting the service. It exposes the job API on device loopback port 38765 and ntfy on device loopback port 38766. Use the default APK with its existing synthetic grant and subscription. Launch the helper independently of the ADB shell to test a debugging disconnect.
5. Verify the authorized job, disconnect debugging, switch to a different network, and verify both a new push and the same job. Record each observation separately. Stop both helpers, revoke the job grant, and remove disposable keys and tickets. The helper is an operator-run prototype. A phone background service and automatic tunnel restart require separate implementation.

The device loopback ports are reachable by other local apps. Keep application authorization enabled on both services. The host pins port numbers, so keep the selected backend processes alive for the trial and stop the route before reusing those ports. When a connection drops, the application or subscription reconnects. The helper does not replay job submissions.

### Cross-build on Windows with the Android NDK

The following build uses the NDK directly. Set `CARGO_TARGET_DIR`, `TEMP` and `TMP` to an external build directory. Set `ANDROID_NDK_HOME` to the installed NDK and run from this crate. Use an API 35 toolchain for the Android 16 trial.

```powershell
rustup target add aarch64-linux-android
$bin = Join-Path $env:ANDROID_NDK_HOME 'toolchains/llvm/prebuilt/windows-x86_64/bin'
$env:CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER = Join-Path $bin 'aarch64-linux-android35-clang.cmd'
$env:CC_aarch64_linux_android = Join-Path $bin 'clang.exe'
$env:CFLAGS_aarch64_linux_android = '--target=aarch64-linux-android35'
$env:AR_aarch64_linux_android = Join-Path $bin 'llvm-ar.exe'
cargo build --locked --target aarch64-linux-android
```

The executable is `$env:CARGO_TARGET_DIR/aarch64-linux-android/debug/al-paired-route`. Use a private, per-trial directory and user-only permissions for key files, tickets and diagnostic logs. Publishing the endpoint ticket reveals the host ID and relay routing metadata.

### Android network changes

The standalone shell binary has no Java application context. On Android, the pinned DNS and network-interface libraries probe that context and catch an unwind when it is missing. The standard panic hook can still emit an `android context was not initialized` diagnostic. System DNS discovery through Android's active network can fail, causing the default resolver to use fallback nameservers. Java-based interface enumeration can also be unavailable. A live process or this diagnostic alone cannot establish whether the two services survived a network switch. Test each service again from the new network and record the result. A foreground-service integration should supply a real Java VM and application context. [DNS dependency implementation](https://docs.rs/crate/n0-dns-resolver/0.1.2/source/src/system_config/android.rs) · [Interface dependency implementation](https://docs.rs/crate/netdev/0.48.1/source/src/os/android/api.rs)
