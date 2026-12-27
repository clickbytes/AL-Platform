# Read project results over Iroh

## Fetch a completed result with sendme

This headless fixture uses the stock `sendme` binary to retrieve one synthetic job result. The publisher and receiver run under separate Unix identities in two Linux network namespaces connected only by a virtual Ethernet pair. The receiver has no filesystem access to the source file. Each endpoint disables relays and the sender issues a direct-address ticket. Neither namespace has a default route.

On Windows, choose an existing private directory outside the checkout for `LAB_OUT`. The launcher requires Python 3.12+, GitHub CLI and the dedicated Ubuntu x86_64 WSL distribution `AL-Platform-Lab` with `iproute2` and `util-linux`. Run from the platform root.

```powershell
gh release download v0.37.3 --repo n0-computer/sendme --pattern sendme-v0.37.3-linux-x86_64.tar.gz --dir $env:LAB_OUT
python -B tests/lab/iroh_transport/probe.py --archive (Join-Path $env:LAB_OUT sendme-v0.37.3-linux-x86_64.tar.gz) --report (Join-Path $env:LAB_OUT iroh-result.json)
```

The launcher verifies the Linux archive against the SHA-256 digest published for [sendme v0.37.3](https://github.com/n0-computer/sendme/releases/tag/v0.37.3). The guest verifies the executable version. Each run creates fresh endpoint keys. Its JSON report contains the artifact digest, byte count and observed outcomes. Keep the report path unique for each trial.

The receiver fetches the 54-byte file and compares every byte with the expected result. The fixture then disconnects the link, starts another receiver with an empty directory and checks that it cannot obtain a result. After the link returns, a fresh process uses the same ticket to fetch and verify the file. The sender stays online throughout the trial.

The experiment covers direct retrieval and reconnection on a private link. Internet routing, relay fallback, NAT traversal, Android background behavior, project authorization and ticket revocation require separate trials.

## Read live project state with dumbpipe

For a physical device outside the lab network, use the [paired Android route](paired/README.md). Stock dumbpipe v0.40.4 forwards incoming streams after logging the remote peer ID. Its isolated namespace experiment below relies on the service's own grant. [Upstream TCP handler](https://github.com/n0-computer/dumbpipe/blob/v0.40.4/src/main.rs#L584-L608)

The stream trial uses the stock `listen-tcp` and `connect-tcp` commands to connect one loopback-only status service to one loopback-only client. Use the same WSL lab and private output directory as above.

```powershell
gh release download v0.40.4 --repo n0-computer/dumbpipe --pattern dumbpipe-v0.40.4-linux-x86_64.tar.gz --dir $env:LAB_OUT
python -B tests/lab/iroh_transport/probe.py --tool dumbpipe --archive (Join-Path $env:LAB_OUT dumbpipe-v0.40.4-linux-x86_64.tar.gz) --report (Join-Path $env:LAB_OUT iroh-stream.json)
```

The pinned [dumbpipe v0.40.4](https://github.com/n0-computer/dumbpipe/releases/tag/v0.40.4) CLI uses its default relay configuration. The peer namespaces have only loopback and their isolated Ethernet connection, with no route to a public discovery or relay service.

The responder accepts one connection and evaluates three reads on that stream. A request for a different revision receives a generic denial. An ephemeral application grant for the exact synthetic project, run and revision returns the completed state and exit code. The coordinator then revokes the grant on the server. Repeating the formerly valid request on the same connection receives the same generic denial, with no project details. The application grant and the transport identity are independent. The responder exposes one fixed read and accepts no commands.

This trial covers authorization on each read and revocation on an established connection. Production identity enrollment, grant distribution, Internet reachability and mobile integration remain separate integration work.
