"""Measure disconnected lab inbox replay across real child process restarts."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


PHONE = "phone"
SLOW = "slow-phone"
ALPHA = "alpha"
BETA = "beta"
PRIVATE = "beta-retired-scope-marker"


def _require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def _call(op, **args):
    return {"op": op, "args": args}


def _event(project, number, message=None):
    return dict(project=project, source="synthetic-source", attempt=f"attempt-{number // 2}",
                event=f"event-{number}", kind="completion", message=message or f"Test result {number}")


def _run(db, requests):
    script = "".join((item if isinstance(item, str) else json.dumps(item)) + "\n" for item in requests)
    command = [sys.executable, "-B", "-X", "utf8", "-m", "inbox", "--db", str(db)]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, encoding="utf-8") as child:
        try:
            stdout, stderr = child.communicate(script, timeout=30)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            raise
    return child.pid, child.returncode, stdout, stderr


def _phase(db, requests):
    pid, code, stdout, stderr = _run(db, requests)
    _require(code == 0 and not stderr, f"Protocol process exited unexpectedly ({code}): {stderr}")
    replies = [json.loads(line) for line in stdout.splitlines()]
    _require(len(replies) == len(requests), "Incomplete protocol responses")
    return pid, replies


def _measure(db):
    phone_alpha = dict(client=PHONE, project=ALPHA)
    phone_beta = dict(client=PHONE, project=BETA)
    slow_alpha = dict(client=SLOW, project=ALPHA)
    p1, initial = _phase(db, [
        _call("grant", **phone_alpha), _call("grant", **phone_beta), _call("grant", **slow_alpha),
        *[_call("append", item=_event(project, number))
          for number in range(2) for project in (ALPHA, BETA)],
        _call("replay", **phone_alpha), _call("replay", **phone_beta),
    ])
    _require(all("result" in reply for reply in initial), "Initial protocol command failed")
    for project, reply in zip((ALPHA, BETA), initial[-2:]):
        result = reply["result"]
        _require(result["cursor"] == 2 and [entry["project"] for entry in result["newEntries"]] == [project] * 2,
                 "Incorrect initial receipts")

    p2, offline = _phase(db, [
        _call("revoke", **phone_beta),
        *[_call("append", item=_event(project, number, PRIVATE if project == BETA else None))
          for number in range(2, 26) for project in (ALPHA, BETA)],
        _call("append", item=_event(ALPHA, 10)),
    ])
    _require(offline[0] == {"result": None}, "Beta revocation failed")
    _require(all(reply["result"]["created"] for reply in offline[1:-1]), "Offline event was not appended")
    _require(offline[-1] == {"result": {"sequence": 11, "created": False}}, "Duplicate source event appended")

    p3, recovery = _phase(db, [
        _call("replay", **phone_alpha, limit=5),
        _call("replay", **phone_alpha, after=2, limit=5),
        _call("replay", **phone_alpha, limit=40),
        _call("view", **phone_alpha),
        _call("replay", **phone_beta), _call("view", **phone_beta),
        _call("replay", **phone_alpha, after=27),
        "not valid JSON", _call("view", client=PHONE), _call("view", **phone_alpha),
    ])
    _require(len(recovery[0]["result"]["newEntries"]) == 5
             and recovery[1] == {"result": {"cursor": 7, "receivedCount": 5, "newEntries": []}}
             and len(recovery[2]["result"]["newEntries"]) == 19, "Wrong replay or duplicate delivery count")
    receipts = recovery[3]["result"]["entries"]
    _require(all(entry["project"] == ALPHA for entry in receipts)
             and [entry["event"] for entry in receipts] == [f"event-{number}" for number in range(26)]
             and [entry["sequence"] for entry in receipts] == list(range(1, 27)), "Receipts missing or out of order")
    _require(recovery[4:6] == [{"error": "denied"}] * 2 and PRIVATE not in json.dumps(recovery),
             "Revoked project leaked to client")
    _require(recovery[6]["error"] == "conflict" and [reply["error"] for reply in recovery[7:9]]
             == ["invalid_request"] * 2 and recovery[9] == recovery[3], "Protocol errors changed receipts")

    p4, retention = _phase(db, [
        _call("prune", project=ALPHA, keep_latest=8),
        _call("replay", **slow_alpha), _call("view", **slow_alpha),
        _call("replay", **phone_alpha, after=2), _call("view", **phone_alpha),
        _call("append", item=_event(ALPHA, 0)), _call("append", item=_event(ALPHA, 0, "Changed")),
        _call("append", item=_event(ALPHA, 26)), _call("replay", **phone_alpha),
        _call("grant", **phone_beta), _call("replay", **phone_beta, after=2), _call("view", **phone_beta),
    ])
    _require(retention[0] == {"result": {"floor": 18, "retained": 8}}, "Wrong retention floor")
    _require(retention[1:4] == [{"error": "cursor_gap", "after": 0, "floor": 18},
                               {"result": {"cursor": 0, "entries": []}},
                               {"error": "cursor_gap", "after": 2, "floor": 18}]
             and retention[4] == recovery[3], "A retention gap changed receipts or cursor")
    _require(retention[5] == {"result": {"sequence": 1, "created": False}}
             and retention[6]["error"] == "conflict", "Pruning removed immutable identities")
    _require(retention[7] == {"result": {"sequence": 27, "created": True}}
             and retention[8]["result"]["cursor"] == 27 and len(retention[8]["result"]["newEntries"]) == 1,
             "Client failed to continue after pruning")
    _require(retention[9] == {"result": None} and retention[10]["error"] == "conflict"
             and retention[11] == {"result": {"cursor": 26, "entries": []}}
             and PRIVATE not in json.dumps(retention), "Regrant exposed earlier history")

    p5, code, stdout, stderr = _run(db.parent, [_call("view", **phone_alpha)])
    _require(code != 0 and not stdout and "sqlite3.OperationalError" in stderr,
             "Unavailable database did not fail clearly")
    return {
        "outcome": "passed", "transport": "local JSON lines", "projects": 2,
        "processes": dict(firstClient=p1, offlineProducer=p2, restartedClient=p3, retentionCheck=p4,
                          unavailableDatabase=p5),
        "offlineEvents": dict(total=48, recoveredForAlpha=24, deliveredForRevokedBeta=0),
        "repeatedPage": dict(eventsRead=5, newReceipts=0), "recoveredAlphaReceipts": len(receipts),
        "retention": dict(payloadsKept=8, floor=18, staleCursors=[0, 2], finalAlphaCursor=27),
        "regrantBeforeCursorDenied": True, "duplicateSourceAfterPruning": True,
        "unhandledDatabaseErrorExit": code,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    report = parser.parse_args().report.resolve()
    if report.exists():
        parser.error("choose a new report path")
    temporary = Path(tempfile.mkdtemp(prefix="inbox-data-", dir=report.parent))
    try:
        results = _measure(temporary / "inbox.sqlite3")
        with report.open("x", encoding="utf-8") as output:
            output.write(json.dumps(results, indent=2) + "\n")
    except BaseException:
        print(f"Private diagnostic files retained at {temporary}", file=sys.stderr)
        raise
    shutil.rmtree(temporary)
    print(report)


if __name__ == "__main__":
    main()
