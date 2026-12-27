"""Exercise acknowledgement loss against a real private ntfy instance."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from threading import Lock

from .isolated import Server
from .outbox import Outbox


def probe(server, directory):
    database = directory / "outbox.sqlite"
    operation = "a" * 32
    request = server.request
    posts = []
    mutex = Lock()

    def lose_first_reply(path, *, data=None, headers=None):
        response = request(path, data=data, headers=headers)
        if data is not None:
            with mutex:
                posts.append(True)
                if len(posts) == 1:
                    raise ConnectionError("Synthetic lost publication acknowledgement")
        return response

    server.request = lose_first_reply
    try:
        # A long-lived topic can exceed a single HTTP response buffer before the wanted receipt.
        filler_count = 22
        for _ in range(filler_count):
            request("/" + server.topic, data=b"x" * 3200,
                    headers={"Authorization": "Bearer " + server.token})
        try:
            Outbox(database).deliver(server, "job-exit", operation)
        except ConnectionError:
            pass
        else:
            raise RuntimeError("The missing acknowledgement was not injected")
        with ThreadPoolExecutor(max_workers=8) as clients:
            recovered = list(clients.map(lambda _: Outbox(database).deliver(server, "job-exit", operation),
                                         range(8)))
        if len(posts) != 1 or any(row != recovered[0] or row["status"] != "sent" for row in recovered):
            raise RuntimeError("Expected one publication across independent retrying clients")
        cached = list(server.cached_messages())
        receipts = [item["id"] for item in cached if item.get("sequence_id") == recovered[0]["sequence"]]
        if len(cached) != filler_count + 1 or receipts != [recovered[0]["remoteId"]]:
            raise RuntimeError("The durable receipt did not match the sole cached event")
        topic = server.topic
        try:
            server.topic = topic + "-other"
            try:
                Outbox(database).deliver(server, "job-exit", operation)
            except ValueError:
                pass
            else:
                raise RuntimeError("A changed destination should require review")
        finally:
            server.topic = topic
        # Reserve a different event, then simulate process loss before the HTTP request.
        previous = Outbox(database)
        previous._reserve(server.url + "/" + topic, "followup", operation)
        uncertain = Outbox(database).deliver(server, "followup", operation)
        if uncertain["status"] != "unknown" or len(posts) != 1:
            raise RuntimeError("An uncertain remote write was sent automatically")
    finally:
        server.request = request
    headers = {"Authorization": "Bearer " + server.token, "X-Sequence-ID": "retry-control"}
    for _ in range(2):
        request("/" + server.topic, data=b"Control", headers=headers)
    control = [row for row in server.cached_messages() if row.get("sequence_id") == "retry-control"]
    if len({row["id"] for row in control}) != 2:
        raise RuntimeError("The pinned server no longer exhibits the sequence-control behavior")
    return dict(rawRepeatedPosts=2, rawCachedEvents=2, durableRetries=8, priorMessages=filler_count,
                actualAlertPosts=len(posts), missingReceipt="unknown", changedDestination="refused")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    args.report = args.report.resolve()
    if args.report.exists() or not args.report.parent.is_dir():
        parser.error("Choose a new private report file")
    with tempfile.TemporaryDirectory(prefix="notify-outbox-", dir=args.report.parent,
                                     delete=False) as temporary:
        directory = Path(temporary)
        try:
            with Server(args.exe, directory) as server:
                result = probe(server, directory)
            with args.report.open("x", encoding="utf-8") as file:
                file.write(json.dumps(result, indent=2) + "\n")
        except BaseException:
            print("Private diagnostic directory retained at", directory)
            raise
    (directory / "outbox.sqlite").unlink()
    directory.rmdir()
    print(args.report)


if __name__ == "__main__":
    main()
