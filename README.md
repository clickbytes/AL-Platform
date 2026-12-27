# AL Platform

An integration workspace for [AL’s Terminal](https://github.com/clickbytes/AL) and the tools around it. The aim is to let you follow a GitHub issue from its design notes to a running agent, inspect its tests and resume work from another device.

**Available in the lab today** — start a synthetic Ubuntu job, receive an Android notification when it fails, and tap it to see the result. The phone can also recover missed project events, preview a typed Polish test request, or send a fixed follow-up to the original Codex thread. On a physical Android 16 tablet, a failed job reached the lock screen and could also be recovered from the project inbox with alerts muted. The [paired Iroh prototype](tests/lab/iroh_transport/paired/README.md) delivered an alert while wireless debugging was disconnected and reopened the same job after a Wi-Fi interruption. The [project view](docs/REMOTE-WORK.md#open-linked-project-evidence) brings a GitHub issue, decision, workflow run and pull request together in one offline page.

<a href="docs/images/android-failed-job.png"><img src="docs/images/android-failed-job.png" width="225" alt="An Android notification opened a failed Ubuntu job, showing exit code 23, its project, machine and Git revision"></a> <a href="docs/images/android-action-preview.png"><img src="docs/images/android-action-preview.png" width="225" alt="Android preview showing the selected project, Windows test machine, repository and commit before confirmation"></a>

*On the left, tapping a notification opens the failed job. On the right, the phone resolves an editable instruction to a machine and commit before sending it.*

The Windows terminal is pinned as a Git submodule. On Linux, the [window experiment](tests/lab/linux_window/README.md) shows its terminal renderer displaying real shell output on X11.

<a href="docs/images/linux-terminal-window.png"><img src="docs/images/linux-terminal-window.png" width="560" alt="Linux lab window showing a shell's styled output in the AL terminal renderer after a resize"></a>

## How the pieces fit together

Imagine leaving home while two machines run checks. Your phone tells you that the Windows build passed and the Linux tests failed. You open the failing run and dictate "Fix the failing test, rerun it on Linux and send me the draft PR." The phone shows the project, machine and revision before you send. Back at your desk, you can inspect the changes in the terminal.

The terminal remains a complete local application. Projects, workspaces, panes, agent profiles and local session management belong to AL. Optional integrations connect work across devices. A network outage must leave local terminal work usable.

| Question | Where to look |
| --- | --- |
| What work is this, and what evidence supports it? | [Issue, documentation and test evidence](docs/ARCHITECTURE.md#follow-an-issue-to-a-test-result) |
| Which process is still running? | [Sessions and workspace views](docs/ARCHITECTURE.md#sessions-and-workspace-views) |
| Who can act on it now? | [Device handoff and recovery](docs/ARCHITECTURE.md#device-handoff-and-recovery) |
| How would a voice request become a reviewed change? | [Remote project workflows](docs/REMOTE-WORK.md) |
| Where can GUI tests run without disturbing the operator? | [Isolated test lab](docs/TEST-LAB.md) |
| Can the phone recover a job after the connection drops? | [Android and Ubuntu test](docs/TEST-LAB.md#recover-a-job-from-android) |
| Can the phone continue the same agent conversation? | [Android to Codex handoff](docs/TEST-LAB.md#hosted-runners-and-provider-conversations) |

The [research summary](https://github.com/clickbytes/AL-Platform/issues/3#issuecomment-8123613790) compares existing tools for agents, notifications and automation. The [lab epic](https://github.com/clickbytes/AL-Platform/issues/8) tracks device verification. Neither the tools nor the guest images are bundled with this checkout.

## Get started

```sh
git clone --recurse-submodules https://github.com/clickbytes/AL-Platform.git
cd AL-Platform
git submodule status --recursive
```

Already cloned without submodules? Run `git submodule update --init --recursive` from the root. A space before the commit hash means the checkout matches the recorded revision. A minus means it needs initialization. A plus means the revision differs.

For a Windows build, follow the README in `components/terminal`. If you only need the terminal, you can [use AL independently](https://github.com/clickbytes/AL#readme).

### Try a job without a VM

With Git and Python 3.12 or newer, point your temporary directory at writable lab storage outside the checkout. Run this command from the platform root.

```sh
python -B tests/lab/check_jobs.py
```

The check launches two synthetic jobs in disposable Git checkouts. One passes, one exits with code 23, and a request for the wrong revision is rejected before the process starts. To inspect real project work, [generate the project view](docs/REMOTE-WORK.md#open-linked-project-evidence) and open the resulting HTML on a desktop or phone.

## Find your way around

| Goal | Start here |
| --- | --- |
| Make a first mobile change and find its tests | [Mobile implementation map](docs/ARCHITECTURE.md#mobile-implementation-map) and [lab epic](https://github.com/clickbytes/AL-Platform/issues/8) |
| Understand the components and data ownership | [Platform architecture](docs/ARCHITECTURE.md) |
| Understand the terminal runtime | [AL architecture](https://github.com/clickbytes/AL/blob/main/docs/ARCHITECTURE.md) |
| Explore the extension model | [ModuleApps](https://github.com/clickbytes/AL/blob/main/docs/MODULEAPPS.md) |
| Track work across components | [Platform issues](https://github.com/clickbytes/AL-Platform/issues) |
| Report a terminal bug | [Terminal issues](https://github.com/clickbytes/AL/issues) |

The GitHub links show the latest terminal documentation. For the exact integrated version, open the same paths under `components/terminal`.

## Update a checkout

Check for local edits in both repositories first. Commit component work on a branch before switching the submodule revision.

```sh
git status --short
git -C components/terminal status --short
git pull --ff-only
git submodule update --init --recursive
```

## Publish a new terminal pin

Publish and verify the terminal commit in AL first. In a clean platform checkout, fetch that published revision and replace the placeholder below with its full SHA.

```sh
git -C components/terminal fetch origin main
git -C components/terminal switch --detach <published-sha>
git diff --submodule=log
git add components/terminal
git diff --cached --submodule=log
```

Run the integration checks for the linked issue, then commit the gitlink and push the platform change. A platform commit records a specific terminal revision. Advancing AL’s main branch alone leaves existing platform checkouts reproducible.
