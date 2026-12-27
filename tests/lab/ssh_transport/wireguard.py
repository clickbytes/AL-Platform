"""Use the stock WireGuard userspace tool and kernel device in two private network namespaces."""

import json
import subprocess


class Tunnel:
    interface = "wg-lab"
    server_address = "10.72.0.1"
    client_address = "10.72.0.2"
    port = 38172

    def __init__(self, root, underlay, run):
        self.tool = str(root / "packages/usr/bin/wg")
        self.underlay = underlay
        self.version = self.command((), "--version")
        for peer, local, remote in (
            (underlay.server, self.server_address, self.client_address),
            (underlay.client, self.client_address, self.server_address),
        ):
            ip = (*peer, "/usr/sbin/ip")
            run(*ip, "link", "add", "dev", self.interface, "type", "wireguard")
            # Each key exists on disk only while wg installs it into this namespace.
            key = root / "ephemeral-wg-key"
            try:
                key.write_bytes(self.command((), "genkey", binary=True))
                self.command(peer, "set", self.interface, "private-key", str(key), "listen-port", str(self.port))
            finally:
                key.unlink(missing_ok=True)
            run(*ip, "address", "add", local + "/32", "dev", self.interface)
            run(*ip, "link", "set", "dev", self.interface, "up")
            run(*ip, "route", "add", remote + "/32", "dev", self.interface, "src", local)
            route, = json.loads(run(*ip, "-j", "route", "get", remote))
            if route["dev"] != self.interface or run(*ip, "-4", "route", "show", "default").strip():
                raise RuntimeError("Private overlay route is inconsistent")
        self.server_public = self.command(underlay.server, "show", self.interface, "public-key")
        self.client_public = self.command(underlay.client, "show", self.interface, "public-key")
        self._client_peer()

    def command(self, namespace, *args, binary=False):
        result = subprocess.run([*namespace, self.tool, *args], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=5)
        if result.returncode:
            # wg may include a key in its diagnostics. Keep those bytes local to this process.
            raise RuntimeError("WireGuard command failed")
        return result.stdout if binary else result.stdout.decode("ascii").strip()

    def _client_peer(self):
        self.command(self.underlay.client, "set", self.interface, "peer", self.server_public,
                     "allowed-ips", self.server_address + "/32",
                     "endpoint", f"{self.underlay.address}:{self.port}")

    def admit(self):
        self.command(self.underlay.server, "set", self.interface, "peer", self.client_public,
                     "allowed-ips", self.client_address + "/32",
                     "endpoint", f"{self.underlay.peer}:{self.port}")
        # Forget pending attempts from the deliberately ungranted phase before reconnecting.
        self.command(self.underlay.client, "set", self.interface, "peer", self.server_public, "remove")
        self._client_peer()

    def revoke(self):
        self.command(self.underlay.server, "set", self.interface, "peer", self.client_public, "remove")

    def denied(self, connect):
        if self.command(self.underlay.server, "show", self.interface, "peers"):
            raise RuntimeError("Expected the server's peer grant to be absent")
        result, elapsed = connect()
        if result.returncode != 255 or result.stdout or b"timed out" not in result.stderr.lower():
            raise RuntimeError("Ungranting the overlay peer did not block the valid SSH reader")
        return elapsed

    def sample(self):
        peer = self.underlay.server
        key, stamp = self.command(peer, "show", self.interface, "latest-handshakes").split()
        counter_key, rx, tx = self.command(peer, "show", self.interface, "transfer").split()
        if key != self.client_public or counter_key != self.client_public:
            raise RuntimeError("Observed a different WireGuard peer")
        return {"lastHandshake": int(stamp), "rxBytes": int(rx), "txBytes": int(tx)}
