# OpenSSH read-only transport lab

Run the probe from the platform root on Windows with the disposable `AL-Platform-Lab` WSL guest. Prepare a private directory on the lab build drive with these four files. The probe passes them to WSL over standard input.

| File in the private directory | Source |
| --- | --- |
| `InRelease` | Ubuntu `noble-security` signed release metadata |
| `Packages.xz` | `main/binary-amd64/Packages.xz` from that release |
| `openssh-server.deb` | The `openssh-server` amd64 archive named by that package index |
| `libwrap0.deb` | The archive named by `apt-get --print-uris download libwrap0` in the guest |

The probe verifies the release signature against the guest Ubuntu archive keyring, then checks the index and archives before unpacking. Ubuntu documents the trust chain in its [APT archive authentication manual](https://manpages.ubuntu.com/manpages/noble/man8/apt-secure.8.html).

```powershell
rtk proxy python -B tests/lab/ssh_transport/probe.py --topology loopback --archive-dir $LAB_OUT --report "$LAB_OUT/loopback.json"
rtk proxy python -B tests/lab/ssh_transport/probe.py --topology veth --archive-dir $LAB_OUT --report "$LAB_OUT/veth.json"
```

Each run uses its own network, mount and PID namespaces. The veth case uses two peers with no default routes. It drops the client link and opens a new connection after restoring it. Both cases read one fixed JSON document, test a wrong key and remove the approved grant before a final connection. The timings measure complete local SSH requests on one WSL kernel.

## WireGuard over the private link

Obtain the Ubuntu noble amd64 `wireguard-tools` archive listed by `apt-get --print-uris download wireguard-tools` in the guest. Keep the downloaded file on the build drive. The probe verifies the cached noble release signature and package index, matches the archive size and digest, and extracts `wg` into its temporary directory.

```powershell
rtk proxy python -B tests/lab/ssh_transport/probe.py --topology wireguard --archive-dir $LAB_OUT --wireguard-deb $WG_DEB --report "$LAB_OUT/wireguard.json"
```

The client and server each get a kernel WireGuard interface, an ephemeral key and a route to the other peer's tunnel address. SSH listens only on that address. The probe records a handshake, byte counters and the outcome of an authorized read before and after the private underlying link goes down. It removes the VPN peer, then repeats the read over a restored tunnel after separate project and SSH grants are removed. A denied project read ends the authenticated SSH session with exit code 77. The host network, physical network transitions and Android VPN behavior are outside this fixture. [WireGuard command reference](https://www.wireguard.com/quickstart/)
