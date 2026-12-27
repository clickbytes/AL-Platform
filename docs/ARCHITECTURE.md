# AL Platform architecture

## Repository boundary

AL-Platform owns the integration revision and cross-component documentation. The only component currently included is [AL](https://github.com/clickbytes/AL), a Git submodule at `components/terminal`. Its source, build, release and terminal-specific issues stay in AL. The terminal must build from its own repository without the parent checkout.

## Existing execution model

AL.Desktop draws the workspace through Avalonia and Skia. AL.SessionHost owns the Windows shells, screen state, history and writer leases. They communicate through authenticated local named pipes. A running host can retain sessions after the UI disconnects. Host failure, sign-out or reboot can end the processes. Restoring a layout cannot recover a terminated process.

## Proposed user experience

A developer opens an issue, reads the relevant architecture decision and attaches to an agent working on it. From a phone they can check a test result, inspect a change and send another prompt to that same agent. The host continues running the process while clients come and go.

```mermaid
flowchart LR
    Project --> Workspace --> Window --> Pane
    Machine --> Session
    Pane -->|views| Session
    Pane -->|displays| ModuleApp
    Issue --> Run --> Session
    Issue --> Document
    Run --> Commit --> Check
```

A lab groups trusted machines and projects. A project can span machines. A workspace describes views, while a session belongs to one host. Multiple panes may observe a session. Only the current writer may send input. Detaching a view and terminating a process are distinct actions.

## Proposed DevOps and knowledge views

| View | Authoritative data | Integration boundary |
| --- | --- | --- |
| Boards | GitHub Issues, parent links, assignments and comments | GitHub Projects provides filtered views and scheduling fields |
| Knowledge | Markdown and architecture decisions in Git | A rebuildable local index links documents, issues and symbols |
| Agents | Host session state and agent run records | Link a run to its issue, repository, branch and machine |
| Pipelines and experiments | Workflow runs, test reports and artifacts | Link evidence and decisions from the issue that requested the work |
| Machines and inbox | Host capabilities and agent events | Show availability and requests for attention within the device’s permissions |

Use repository-qualified issue references and immutable commit IDs across components. Record the source revision and last refresh time for cached results. Keep private terminal output, credentials and local paths out of public issues and search indexes. Scope local caches to the authorized user and repository.

Candidate building blocks include GitHub APIs for work items and workflow runs, Markdig for Markdown, AvaloniaEdit for editing and SQLite FTS5 for search. Evaluate licensing, Native AOT compatibility, deployment size and memory before adopting dependencies. ModuleApps registration in AL is static. A new desktop view needs an explicit composition point in the application that ships it.

## Proposed remote access

```mermaid
flowchart LR
    Desktop --> Gateway
    Android --> Gateway
    Web --> Gateway
    Gateway --> Policy --> Host
    Host --> Windows[Windows ConPTY]
    Host --> Linux[Linux PTY]
```

The gateway is a logical boundary on each host. Local use remains independent of remote services. Iroh is a candidate for encrypted direct connections and relay fallback. A separate Rust process could isolate transport failures from the session host. Browser connectivity and relay requirements need independent validation.

* Remote access starts disabled. Pair devices with an expiring single-use invitation and verify both identities. Authorize each operation on the host and disconnect revoked devices.
* Expose a narrow remote protocol. Keep local IPC private. Separate observation, agent prompts, terminal input, file access and administration. An agent prompt may cause command execution.
* Resume from a known event position or refresh the screen after a gap. Never blindly replay unacknowledged input. A mobile client should show the target machine and writer before sending.
* A Linux host needs PTY, local IPC, process supervision and secret storage appropriate to Linux. Headless execution and desktop rendering have separate dependencies.
* Full graphical desktop control requires separate consent. Distributed jobs need an isolated runner, a pinned source revision and explicit artifact permissions.

## Work ownership

Use a platform epic for outcomes spanning repositories. Attach component issues as native sub-issues and keep implementation discussion in the owning issue. GitHub Issues holds plans, acceptance criteria, experiment results and decisions about further work. Keep durable operating instructions and accepted architecture in Git.
