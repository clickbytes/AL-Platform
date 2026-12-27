# AL Platform architecture

## Repository boundary

AL-Platform owns the integration revision and cross-component documentation. The only component currently included is [AL](https://github.com/clickbytes/AL), a Git submodule at `components/terminal`. Its source, build, release and terminal-specific issues stay in AL. The terminal must build from its own repository without the parent checkout.

## Existing execution model

AL.Desktop draws the workspace through Avalonia and Skia. AL.SessionHost owns the Windows shells, screen state, history and writer leases. They communicate through authenticated local named pipes. A running host can retain sessions after the UI disconnects. Host failure, sign-out or reboot can end the processes. Restoring a layout cannot recover a terminated process.

## Proposed platform

The following scenarios describe design requirements. Only the local Windows runtime described above ships in the pinned component. A useful first view can assemble links to issues, documents and checks without running a remote service. Remote input is a separate capability.

### Sessions and workspace views

A developer opens an issue, reads the relevant architecture decision and attaches to an agent working on it. From a phone they can check a test result, inspect a change and send another prompt to that same agent. The host continues running the process while clients come and go.

```mermaid
flowchart LR
    Project --> Workspace
    Workspace --> Window
    Window --> Pane
    Machine --> Host
    Host --> Session
    Pane -->|views| Session
    Pane -->|displays| ModuleApp
    Issue --> Run
    Run -->|may use| Session
    Issue --> Document
    Run --> Commit
    Commit --> Check
```

A lab groups trusted machines and projects. A project can span machines. A workspace describes views, while a session belongs to one host. Multiple panes may observe a session. Only the current writer may send input. Detaching a view and terminating a process are distinct actions.

A phone can show one session as a full-screen view while a laptop shows it beside two logs. Neither layout controls the lifetime of the process. A phone observing the session scales or scrolls locally so that opening the phone cannot resize a running terminal.

| Object | Identity and lifetime |
| --- | --- |
| Project | A stable project ID groups repository references. A local checkout path belongs to one machine. |
| Workspace | A saved arrangement of windows and panes for a project. A pane stores a reference to its target. |
| Live session | Machine ID, host generation and session ID together identify a live target. A PID or title alone can be reused. |
| Agent run | A run ID links evidence to work. A completed run can remain visible after its session ends. |

### Follow an issue to a test result

Consider two repositories that both have issue 12. A search result shows the owner, repository and issue number. The underlying link retains the GitHub instance and issue ID. The project groups these records without merging them.

1. **Open the issue.** Show the parent epic, assignee and linked documents. A document link records the repository, path and revision. Offer the current branch version separately when it has moved.
2. **Inspect a run.** Show the machine, agent and recorded source commit for each component. Flag uncommitted changes when known. A branch name alone cannot identify the tested code.
3. **Check the evidence.** Link the exact workflow run and attempt, result and available artifacts. If an artifact expired, keep the reference and mark it unavailable. A later successful build cannot replace the original result.
4. **Return to work.** Offer observation only when the host confirms the session is live and accessible. The issue and its evidence remain useful after the host goes offline.

### Data ownership and offline behavior

| View | Authoritative data | Integration boundary |
| --- | --- | --- |
| Boards | GitHub Issues, parent links, assignments and comments | GitHub Projects provides filtered views and scheduling fields |
| Knowledge | Markdown and architecture decisions in Git | A rebuildable local index links documents, issues and symbols |
| Agents | Host session state and agent run records | Link a run to its issue, repository, branch and machine |
| Pipelines and experiments | Workflow runs, test reports and artifacts | Link evidence and decisions from the issue that requested the work |
| Machines and inbox | Host capabilities and agent events | Show availability and requests for attention within the device’s permissions |

Use repository-qualified issue references and immutable commit IDs across components. Record the source revision and last refresh time for cached results. Keep private terminal output, credentials and local paths out of public issues and search indexes. Scope local caches to the authorized user and repository.

Candidate building blocks include GitHub APIs for work items and workflow runs, Markdig for Markdown, AvaloniaEdit for editing and SQLite FTS5 for search. Evaluate licensing, Native AOT compatibility, deployment size and memory before adopting dependencies. ModuleApps registration in AL is static. A new desktop view needs an explicit composition point in the application that ships it.

GitHub Issues owns issue state, comments and assignees. Projects owns its custom fields, such as iteration. Moving a card between iterations leaves the issue open. A passing test alone never closes an issue.

| Situation | Expected behavior |
| --- | --- |
| GitHub is unreachable | Label cached results with their last successful refresh. Allow reading eligible local documents. Disable remote edits and keep local terminals usable. |
| A save conflicts or fails | Keep the unsent draft separate. Refresh the server value when possible and let the user review before retrying. |
| A refresh succeeds | Replace stale fields from their owning source. Show the index revision when search results lag behind the checkout. |
| Access is denied or the account changes | Hide affected cards, snippets and backlinks. Invalidate the affected cache before serving further queries. Never fall back to another account's data. |

Only index content eligible for local storage. Private remote results require a fresh access check before display. Treat retrieved documents and issue text as reference material. Opening a document cannot start a process, grant an agent permission or send a prompt.

### Remote access boundary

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

### Device handoff and recovery

Assume the laptop is typing and a paired phone opens the same session. Pairing establishes a device identity. The host checks that device's permission for the chosen session and operation. A writer lease arbitrates among authorized clients.

| Event | Host decision | What the user sees |
| --- | --- | --- |
| Phone opens the session | Grant observation if allowed. Leave the writer unchanged. | Machine name, session and current writer. Input is disabled. |
| Phone requests control | On approval, advance the writer epoch. Reject input and resize requests carrying an older epoch. | The phone can type after confirmation. The laptop switches to observation when it receives the change. |
| Connection drops after Send | Keep the process running. Never resend input on reconnect. | Show **Delivery unknown**. Inspect the live output before deciding whether to send again. Receipt of input alone does not establish that a command completed. |
| Phone resumes on another network | Reauthorize and check the target identity. Resume from its event position if retained. Otherwise supply a fresh snapshot with a gap notice. | Refresh the screen and confirm writer ownership before enabling input. |
| Host is unreachable | Preserve the target reference. Do not start a replacement. | Show **Offline** and offer reconnect. |
| Host confirms a new generation or ended session | Reject the old target even if a PID matches. | Restore the layout with **Session ended**. Starting a new process requires explicit consent. |
| Owner revokes the phone | Invalidate its lease, close its streams and reject pending unauthorized actions on direct and relay paths. | Lock the remote view on disconnect. Show **Access revoked** when confirmed. Fresh pairing is required. Work already started can continue. |

An agent-specific prompt or approval needs an adapter that binds the action to the intended run and request. Without that support, expose only the permitted terminal view. An approval for one request must never authorize the next request.

## Work ownership

Use a platform epic for outcomes spanning repositories. Attach component issues as native sub-issues and keep implementation discussion in the owning issue. GitHub Issues holds plans, acceptance criteria, experiment results and decisions about further work. Keep durable operating instructions and accepted architecture in Git.
