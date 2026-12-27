"""Exercise an explicitly selected Codex login with two synthetic read-only turns."""

import argparse
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import time

from check_jobs import expect_start, job_command, make_checkout, require, retry_readonly
from inbox import Inbox


def turn(directory, arguments):
    cli = shutil.which("codex.cmd") or shutil.which("codex")
    if not cli:
        raise RuntimeError("Codex CLI is required")
    command = ["rtk", "proxy", cli] if shutil.which("rtk") else [cli]
    result = subprocess.run([*command, "exec", "--ignore-user-config", *arguments],
                            cwd=directory, input=b"", capture_output=True, timeout=90)
    require(result.returncode == 0, "Provider process did not complete successfully")
    events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    require(sum(event.get("type") == "turn.completed" for event in events) == 1,
            "Provider did not report a completed turn")
    items = [event["item"] for event in events if event.get("type") == "item.completed"]
    require(all(item.get("type") in ("agent_message", "reasoning") for item in items),
            "Provider produced unexpected activity")
    replies = [item["text"] for item in items if item.get("type") == "agent_message"]
    require(len(replies) == 1, "Expected exactly one message")
    threads = [event["thread_id"] for event in events if event.get("type") == "thread.started"]
    require(len(threads) == 1, "Expected exactly one thread")
    return threads[0], replies[0]


def exercise(directory):
    checkout, sha = make_checkout(directory, "provider")
    client = directory / "client"
    client.mkdir()
    token = secrets.token_hex(8)
    attempt = secrets.token_hex(16)
    inbox = Inbox(directory / "inbox.sqlite")
    inbox.grant("phone", "demo")
    started = time.monotonic()
    with subprocess.Popen(job_command(attempt, sha, 23, 100) + ["--wait-for-release"],
                          cwd=checkout, stdout=subprocess.PIPE, text=True) as child:
        try:
            expect_start(child, attempt, sha)
            thread, reply = turn(client, [
                "--no-read-memories", "--no-subagents", "--web-search", "disabled",
                "--sandbox", "read-only", "--skip-git-repo-check", "--json",
                "Remember the synthetic label " + token + ". Reply exactly RECORDED. Do not use tools.",
            ])
            require(reply == "RECORDED" and child.poll() is None, "Turn or pending child mismatch")
            ready_ms = round((time.monotonic() - started) * 1000)
            source = dict(project="demo", source="lab", attempt=attempt)
            inbox.append(dict(source, event="agent-idle", kind="agent", message="Agent replied"))
            (checkout / ".al-lab-release").touch()
            output, _ = child.communicate(timeout=10)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    finished_ms = round((time.monotonic() - started) * 1000)
    require(child.returncode == 23 and json.loads(output) == {
        "phase": "finished", "runId": attempt, "sha": sha, "exitCode": 23,
    }, "Actual job exit did not match its event")
    completion = dict(source, event="job-exit", kind="failed", message="Job exited with code 23")
    require(inbox.append(completion)["created"] and not inbox.append(completion)["created"],
            "Expected one authoritative job event")
    resumed, recovered = turn(client, [
        "resume", "--skip-git-repo-check", "--json", thread,
        "Return only the synthetic label from the earlier message. Do not use tools.",
    ])
    require(resumed == thread and recovered == token, "Resumed conversation did not recover its label")
    events = inbox.page("phone", "demo", 0, 8)["entries"]
    require([e["event"] for e in events] == ["agent-idle", "job-exit"], "Wrong inbox chronology")
    return dict(provider="Codex CLI", turns=2, resumed=True, toolCalls=0, childStarts=1,
                exitCode=child.returncode, agentIdleMs=ready_ms, childExitMs=finished_ms,
                entries=len(events), receiptTransport="host-side read", revision=sha)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True, help="New report on the private build drive")
    args = parser.parse_args()
    root = args.report.resolve().parent
    if not root.is_dir() or args.report.exists():
        parser.error("Choose a new report in an existing private directory")
    trial = Path(tempfile.mkdtemp(prefix="provider-session-", dir=root))
    try:
        summary = exercise(trial)
        with args.report.open("x", encoding="utf-8") as file:
            file.write(json.dumps(summary, indent=2) + "\n")
    except BaseException:
        print("Retained private trial directory:", trial)
        raise
    else:
        if trial.parent != root or not trial.name.startswith("provider-session-"):
            raise RuntimeError("Unexpected trial location")
        shutil.rmtree(trial, onexc=retry_readonly)
    print(args.report)


if __name__ == "__main__":
    main()
