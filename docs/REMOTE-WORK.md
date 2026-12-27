# Supervising a project away from the desk

This is the proposed user experience for [AL Platform](../README.md). The checkout includes the standalone Windows terminal and a [headless integration lab](TEST-LAB.md). In the lab a physical Android tablet can open a failed Ubuntu job from a notification, recover a muted project event and retrieve the original host-owned Codex conversation. The [mobile implementation map](ARCHITECTURE.md#mobile-implementation-map) links each action to its client, host and first test. The scenarios below also describe capabilities under design, including physical-phone dictation and scheduled actions across machines.

## Start with the project

A person leaving the desk should be able to answer three questions from a phone. What finished? Which decision is waiting? Where will the next action run?

| Project type | Example | Sharing rule |
| --- | --- | --- |
| Scratch | A local shell and an experiment | Keep it local until the owner chooses files, a remote and visibility. |
| Repository | A service with one canonical remote | Resolve issues and revisions against that repository. Publish the chosen commit before using a different machine. |
| Multi-repository project | AL-Platform and its components | Group related repositories. Use a Git submodule only when the parent must reproduce a particular child revision. |

A shared project definition contains repository references, issue source, allowed machine roles, expected checks and notification preferences. Each host maps those roles to authorized environments and checkouts. Store local paths, credentials and device keys outside the shared definition. Keep window arrangements, keyboard shortcuts and display preferences on the client.

For example, one project can select a Windows workstation for implementation, an Ubuntu laptop for Linux checks and an isolated Windows VM for visible UI tests. The owner can work from a fourth device. A reply targets the original run by default. A request to delegate creates new work on the chosen machine.

### What the phone shows

On a locked screen, show only a generic event such as **A project needs attention**. After unlocking and checking access, show the project, issue, machine, environment, branch, revision, attempt and last update. A short illustration follows.

```text
Terminal  /  Reconnect  /  Review requested
Windows tests       Passed      revision A
Linux tests         Running     revision A
Agent               Waiting for input

[Inspect results]   [View changes]   [Dictate next step]
```

A tap opens the specific event. The intake screen should keep **Needs a decision**, **Failed**, **Ready for review** and **Recently completed** separate. Group repeated failures of the same attempt, allow project mute and offer a digest of routine successes. A one-off request to be notified when a check finishes is scoped to the selected run. Explain when the underlying client can suppress notifications while the desktop is active.

## Dictate a follow-up

> When the Linux tests pass, ask a second agent to review this revision. Send me the draft pull request and leave it unmerged.

1. Transcribe into an editable draft. Identify whether the phone, a local service or a cloud provider receives the audio. Let the user type instead.
2. Resolve names against the project's allowed targets. Show the selected issue, host, checkout, revision, action and expected effect. Ask for clarification when two machines share an alias or the speech recognizer changes a repository name.
3. Separate a chat reply, a terminal keystroke, an approval and a scheduled action. A chat adapter binds a reply to the conversation and run. Raw input requires the current terminal writer lease. An approval binds to one current request. A transcript alone cannot satisfy it.
4. Save an explicitly scheduled action with its conditions, expiry and operation ID. At execution time recheck access, target and evidence. In this example the required Linux attempt must have passed for revision A. A new revision, missing report or failed check blocks automatic dispatch.
5. Link the review run, diff and draft PR back to the issue. If delivery becomes uncertain, reconcile against the recorded operation before resending. Show the owner which step actually finished.

The [offline acoustic probe](../tests/lab/voice/README.md) runs synthetic Polish speech with mixed-language project names through a local recognizer and the same preview logic. The owner can edit the transcript before approving a target. Recognition quality on a physical phone is tracked in [the dictation issue](https://github.com/clickbytes/AL-Platform/issues/14).

The inbox holds facts. The action queue holds the owner's pending instructions. Reading an event cannot execute a queued instruction. After a restart, keep ambiguous or expired instructions on hold. Show the reason, with options to inspect, edit, cancel or approve a fresh request.

### Recover after a lost reply

If a phone loses its connection just after **Run tests**, show **Checking whether the job started**. Look up the original operation on the assigned host. Opening the app again or tapping the same notification should take the user to that attempt.

The host must reserve the operation ID durably before launch. For an authorized repeat with the same actor, target, revision and parameters, return the recorded attempt. Reject a reused ID with different inputs. If the host stopped between reserving the operation and recording the process, reconcile with the executor. Keep the outcome unknown until there is evidence. A single row in a job list cannot establish how many processes ran.

An explicit **Run again** creates a fresh operation and attempt after checking the target. During a network outage, never dispatch a copy to a different machine just because it appears online.

## Decide what finished

| Signal | Evidence to display | Safe interpretation |
| --- | --- | --- |
| Agent ready | Provider turn or input event | A reply is possible. Background jobs may still be running. |
| Approval or question | Live request ID and requested scope | Check that it remains open before answering. |
| Process ended | Exit status of this job attempt | A zero exit applies to that command. Check any required reports separately. |
| Tests passed | Test report and source revision | A skipped or missing required suite leaves verification incomplete. |
| Ready for review | Required checks for the same revision and a reviewable diff | Link the evidence. Keep issue closure and merge separate. |
| Task accepted | Explicit acceptance against the issue criteria | Reflect the authoritative GitHub issue state. |
| Host unavailable | Last successful contact | The outcome is unknown. Reconnect before acting on the live session. |

Keep a durable event record at its source. Use source, run, attempt and event ID to deduplicate delivery. Push carries an opaque reference. On tap, refresh the event and permissions. If a laptop already answered the question, show the resolution. After a network gap, retrieve missed entries before relying on the badge count. See [device recovery](ARCHITECTURE.md#device-handoff-and-recovery).

If access changes while a phone is waiting for a result, check it again before returning the result. A previously delivered alert cannot grant access. If the owner disables notifications, the result must remain available when they reopen the project. The [Android lab cases](TEST-LAB.md#recover-a-job-from-android) exercise these rules with a temporary local ticket.

## Open linked project evidence

The [project evidence view](../tests/lab/project_view.py) generates an offline HTML snapshot of a public GitHub project. Pass the canonical repository slug and numeric ID, an issue number, a decision comment ID on that issue, a workflow run ID, a pull-request number and a private output file. For example:

```powershell
# Set LAB_OUT to an existing private directory outside the checkout.
python -B tests/lab/project_view.py --repo clickbytes/AL-Platform --repo-id 1513872592 --issue 8 --decision 8125735710 --run 52141918191 --pull 20 --output (Join-Path $env:LAB_OUT project.html)
```

Open the file on desktop or mobile. Each record links to its authoritative source. The refresh time applies to the whole snapshot. The workflow card shows its observed conclusion and whether its commit matches the pull request. Regenerate the file to refresh it. The generator validates every requested record before replacing the previous snapshot.

## Create a remote and add a submodule

> Add a notifications component to this project and have Linux verify the checkout.

Present three distinct operations: create a repository, add an existing remote, or advance an existing pin. Resolve the intended operation before writing anything.

| Preview field | What the owner verifies |
| --- | --- |
| Destination | Provider, owner, repository name, visibility and either approved initial files or the existing child's selected SHA |
| Parent | Repository ID, base branch and SHA, relative submodule path and task branch |
| Execution | Machine, environment, checkout, validation host and draft PR target |

1. Validate Git transport and GitHub identity on the selected host. Use a clean independent clone for the parent. Reject ambiguous paths, symlink escapes, collisions and unexpected base changes. Canceling the preview leaves the repositories untouched.
2. Record the operation ID and approved parameters. For an existing remote, verify its stable ID and chosen SHA. For a new remote, record the returned ID, publish an approved first commit and verify it is fetchable. An empty repository has no revision to pin.
3. Add the credential-free URL and the exact child SHA. Inspect the staged diff. A new submodule adds an entry in `.gitmodules` and a gitlink with mode `160000`. If the expected pin already exists, return that result. A different pin needs a separate update.
4. Publish the task branch. Check a fresh recursive clone with the intended reader or CI credentials. A public parent reveals the child URL. Flag private children before publishing and require a compatible access policy.
5. Open a draft PR with explicit head and base, attach the evidence to the issue and return links to the phone. The operation grants no permission to merge or delete.

Record every completed step. If a response is lost, reconcile the external state before retrying.

| Last operation | How to resume |
| --- | --- |
| Repository creation | Compare the recorded ID with the remote. A name match alone, a missing ID or an inaccessible repository requires review. |
| Branch push | Compare the remote branch head to the recorded commit. Continue on an exact match and stop on unexpected divergence. |
| Draft PR creation | Find the draft for the same repository, head branch, head SHA and base. Reuse an exact match. Hold conflicting or ambiguous results for review. |

The [creation and adoption fixture](../tests/lab/remote_creation/__init__.py) stores approval and the returned repository ID in SQLite. An interruption between repository creation and recording its ID leaves the result uncertain. To adopt a child, supply its independently verified ID and an existing approved revision. The tests use a local provider that creates real bare repositories, including fresh recursive clones. They do not require GitHub write permissions.

Before publishing a ref, the [publication journal](../tests/lab/remote_creation/journal.py) binds the parent identity and base, task ref, submodule path, child identity and approved pin to the operation. It retains the candidate commit and its incremental Git bundle. A fresh clone can therefore restore the exact commit after losing the original clone or the push acknowledgement. A different task ref or replacement parent repository stops the retry.

The file-based fixture also verifies the physical identity of the child repository before resuming. Use an independent parent clone on its approved base or detached at the intended revision. The fixture materializes the candidate in detached HEAD and preserves local named branches. Linked worktrees and unrelated checked-out branches require review.

If verification fails, keep the parent change available for inspection and report the last successful step. Resetting a VM cannot undo an external write.

Run `python -B tests/lab/test_git_publication.py` from the platform root to exercise the Git publication steps with two private, file-only remotes. The test publishes a seeded child and a parent task branch, opens a fresh recursive clone and retries using the approved commit. It also checks that a conflicting remote revision stops the retry. Set the temporary directory to an existing lab directory outside the checkout.

Use the [draft reconciliation command](../tests/lab/draft_pr.py) with `--repo`, `--repo-id`, `--head`, `--head-sha`, `--base` and `--base-sha` after a lost response. It reads the repository, both current branch heads and the pull requests for that branch pair from GitHub. A unique open draft at both approved revisions returns its number. A changed revision or conflicting prior state requires review.

[Git operation evidence and recovery cases](https://github.com/clickbytes/AL-Platform/issues/6#issuecomment-8123540440) · [Git submodule model](https://git-scm.com/docs/gitsubmodules)

## Integration choices

Use one controller per run. Avoid connecting several tools that can independently send input or approve the same request. The following are candidates, with no installation or dependency implied.

| Need | Existing options | What to verify |
| --- | --- | --- |
| Continue a provider conversation | [Claude Remote Control](https://code.claude.com/docs/en/remote-control), [Codex Remote](https://learn.chatgpt.com/docs/remote-connections) | Whether the actual local run is accessible, which account is used and when push is suppressed |
| Choose a machine and dictate | [HAPI](https://hapi.run/docs/guide/native-apps) | Runner ownership, allowed roots, audio destination and Android delivery by event type |
| Queue project follow-ups | [Yep Anywhere](https://yepanywhere.com/docs/project-queue) | Detection of external work, restart behavior and the breadth of peer grants |
| Delegate an issue through review | [Orchestrator](https://docs.orchestrator.inc/configuration/projects/), [GitHub Mobile](https://docs.github.com/en/get-started/using-github/github-mobile) | GitHub write ownership, worktree isolation, actual submodule behavior and tunnel trust |
| Inspect builds and trigger checks | [GitHub Actions](https://docs.github.com/en/rest/actions/workflow-runs) and local job runners | Exact attempt, SHA, exit status, test report and artifact access |
| Reach private services | [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) or a provider channel | Network access, host authorization and which service can read the content |
| Bridge missing local alerts | [ntfy](https://docs.ntfy.sh/subscribe/phone/) or [Gotify](https://github.com/gotify/android) | Authenticated topics, retention, idle delivery and recovery |
| Inspect a remote machine | [Termix](https://github.com/Termix-SSH/Termix), SSH, a multiplexer or an authorized remote desktop | Which process owns the session and how much of the desktop is exposed |

The [mobile comparison](https://github.com/clickbytes/AL-Platform/issues/4#issuecomment-8123569720) and [network review](https://github.com/clickbytes/AL-Platform/issues/5#issuecomment-8123587562) contain version-specific evidence and alternatives. Use the [isolated lab](TEST-LAB.md) to verify a candidate before relying on it.
