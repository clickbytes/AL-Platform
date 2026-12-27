# AL Platform architecture

## Repository boundary

AL-Platform owns the integration revision and cross-component documentation. The only component currently included is [AL](https://github.com/clickbytes/AL), a Git submodule at `components/terminal`. Its source, build, release and terminal-specific issues stay in AL. The terminal must build from its own repository without the parent checkout.

## Existing execution model

AL.Desktop draws the workspace through Avalonia and Skia. AL.SessionHost owns the Windows shells, screen state, history and writer leases. They communicate through authenticated local named pipes. A running host can retain sessions after the UI disconnects. Host failure, sign-out or reboot can end the processes. Restoring a layout cannot recover a terminated process.

## Proposed platform

The following scenarios describe design requirements. Only the local Windows runtime described above ships in the pinned component. A useful first view can assemble links to issues, documents and checks without running a remote service. Remote input is a separate capability.

### Product boundaries

| Boundary | Responsibility | Behavior when unavailable |
| --- | --- | --- |
| AL Terminal | Own local shells, rendering, input, tabs, splits, layouts, local projects, agent profiles, shortcuts, accessibility and localization. | No platform account, Git remote or remote daemon is required to open a local shell. Individual online tools can still require their own accounts. |
| AL Platform | Connect an issue to a project, execution target, run, evidence and next action. Present these capabilities through optional views in the existing desktop. | Hide or disable unavailable actions. Keep the local workspace and processes alive. |
| Personal lab | Group trusted devices, execution machines and allowed environments for one owner. A lab is a configuration of the platform. | A disconnected machine retains its local state. Other machines can run independent work. |
| Integrations | Use the provider's own Git, CI, agent or notification service. Expose its actual capabilities and authorization scope. | Mark missing evidence as unknown and preserve links to the source. Never fall back to a broader permission. |

The standalone AL repository must have no build dependency on AL-Platform. The parent can pin the terminal and compose optional integrations. A shared desktop is the design goal. Static registration means that copying a module directory into this checkout cannot add a runtime view. The distribution and isolation mechanism for additional views remains open.

### Project and execution model

An owner enrolls devices for access and assigns machines to projects for execution. One computer can play both roles. Device pairing alone grants no project operation. A project may use many machines, and a machine may serve several projects. A role such as "Linux tests" resolves to an approved target for a particular action.

```mermaid
flowchart LR
    Project -->|groups| Repository
    Project -->|allows| Target
    Machine -->|provides| Environment
    Target -->|selects| Environment
    Target -->|selects| Checkout
    Checkout -->|materializes| Repository
    Issue -->|requests| Action
    Action -->|bound to| Target
    Action -->|starts| Run
    Run -->|produces| Evidence
    Evidence -->|references| Revision
    Event -->|references| Run
    Inbox -->|summarizes| Event
```

| Term | Scope and lifetime |
| --- | --- |
| Repository | A provider instance and stable repository ID. The canonical remote URL is used for fetching. A project can start locally with no remote. |
| Environment | A specific execution context on a machine, such as native Windows, WSL, a VM or a container. Its OS user, tools and permissions matter. |
| Checkout | One local copy or worktree with a machine-local path, HEAD and dirty state. Several checkouts can reference one repository. |
| Target | An approved machine, environment and checkout for repository work. Revalidate it at dispatch. A scratch session can instead use an approved local folder. |
| Job | A bounded command with an attempt ID, exit status and optional report. A retry creates a distinct attempt. |
| Service | A long-lived process with health and explicit start/stop policy. A healthy service can outlive an agent run. |
| Agent run | One invocation of a provider with a profile, permissions and optional conversation reference. An agent may start several jobs. |
| Action | A requested operation with an ID, actor, target, parameters and validity conditions. The execution record survives a lost response. |

A new target can fetch a published revision. Moving work that exists only on disk requires a separate, reviewed transfer. An existing process stays on its owning machine. See [remote project workflows](REMOTE-WORK.md) for dispatch, notification and Git behavior.

### Sessions and workspace views

A developer opens an issue, reads the relevant architecture decision and attaches to an agent working on it. From a phone they can check a test result, inspect a change and send another prompt to that same agent. The host continues running the process while clients come and go.

```mermaid
flowchart LR
    Project --> Workspace
    Workspace --> Window
    Window --> Tab
    Tab --> Pane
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
| Workspace | A saved arrangement of windows, tabs and panes for a project. Each device owns its layout. A pane stores a reference to its target. |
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

The first remote workflow has three different owners. The host records a job's project, machine, revision, operation ID and final result. A notification service delivers a generic alert containing an opaque link. Opening that link asks the host for the current result with the device's current grant. This keeps the outcome available when a notification is late or suppressed. The [Android integration lab](TEST-LAB.md#recover-a-job-from-android) exercises that sequence.

A follow-up needs a separate user action. The host adapter binds the prompt to the selected checkout and the provider's original thread. The phone retains the submitted operation ID so that reopening the screen after a lost response retrieves the outcome without sending the prompt again. The terminal's input lease applies separately to keystrokes in a native terminal session.

```mermaid
flowchart LR
    Desktop --> Gateway
    Android --> Gateway
    Web --> Gateway
    Gateway --> Policy --> Host
    Host --> Windows[Windows ConPTY]
    Host --> Linux[Linux PTY]
```

The gateway is a proposed boundary for native AL session access. A provider client can already have its own agent channel outside this diagram. A private network can route traffic to an existing HTTPS service. It cannot grant an AL writer lease. Iroh is a candidate for encrypted direct connections and relay fallback if a custom transport is justified. A separate Rust process could isolate transport failures from the session host. Browser connectivity and relay requirements need independent validation.

The lab has two working ways to carry a synthetic read across separate network namespaces. [WireGuard and OpenSSH](../tests/lab/ssh_transport/README.md) use a private network and an SSH account. [Iroh](../tests/lab/iroh_transport/README.md) carries a fixed project-status protocol over an established peer stream. In both cases the project service checks its own grant. The [paired Android adapter](../tests/lab/iroh_transport/paired/README.md) connects a hardware tablet to the job and notification services using outbound relay connections. The host admits one configured device identity and routes only to its two assigned loopback ports. Choosing the phone transport still depends on enrollment, background behavior, reconnect over cellular and the operational cost of running a relay.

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

## Mobile implementation map

A job operation identifies one requested run. A provider thread identifies a conversation that can span several operations. A transport peer identifies a device. Each identifier has a different owner.

| User action | Start reading here | Contract to preserve | First check |
| --- | --- | --- | --- |
| Start or recover a job | [Android job screen](../tests/lab/android/MainActivity.java), [bridge](../tests/lab/mobile_bridge.py), [operation store](../tests/lab/operations.py) | Reserve the operation before launch. Recover a lost reply by reading the same attempt. Count actual starts. | [Job HTTP tests](../tests/lab/test_mobile_bridge.py) |
| Open an alert or a missed event | [Notification outbox](../tests/lab/ntfy/outbox.py), [job link](../tests/lab/android/JobLinkActivity.java), [inbox](../tests/lab/inbox/__init__.py) | The alert contains an opaque reference. Verify access before showing a result. Inbox access can be revoked independently of job access. | [Inbox HTTP tests](../tests/lab/test_inbox_http.py), [Android push scenario](../tests/lab/check_android_push.py) |
| Edit or cancel an instruction | [Voice screen](../tests/lab/android/VoiceActivity.java), [preview and confirmation](../tests/lab/voice_http.py) | An edit invalidates approval. An ambiguous target or cancellation starts zero workers. Explicit confirmation dispatches the action. | [Voice HTTP tests](../tests/lab/test_voice_http.py) |
| Reply to a conversation | [Handoff screen](../tests/lab/android/HandoffActivity.java), [provider bridge](../tests/lab/provider_handoff/server.py) | Bind the action to the original host, checkout, revision and thread. Refresh a saved result after a lost reply. Keep provider credentials on the host. | [Handoff tests](../tests/lab/provider_handoff/test_handoff.py) |
| Connect the tablet | [Paired route](../tests/lab/iroh_transport/paired/README.md), [Android HTTP client](../tests/lab/android/LabApi.java) | Check the paired peer before connecting to either loopback service. The job API still checks its own grant. A reconnect must preserve the operation ID. | Run `cargo test --locked` in the paired-route crate with an external target directory. |

The default Android client uses device loopback for the job API. The paired route carries that API and ntfy separately. The optional HTTPS build binds the client to a configured origin. The [field procedure](TEST-LAB.md#physical-android-field-trial) identifies the steps that need a person and real hardware. Remote terminal input belongs to the [session handoff design](#device-handoff-and-recovery) and has a separate writer lease.

## Work ownership

Use the [isolated lab guide](TEST-LAB.md) for repeatable comparisons. A candidate application, network route or terminal bridge needs evidence for the capability it claims. An agent chat working from a phone proves neither native terminal attachment nor reliable background delivery.

Use a platform epic for outcomes spanning repositories. Attach component issues as native sub-issues and keep implementation discussion in the owning issue. GitHub Issues holds plans, acceptance criteria, experiment results and decisions about further work. Keep durable operating instructions and accepted architecture in Git.
