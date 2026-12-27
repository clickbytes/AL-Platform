"""Run the lab inbox protocol over newline-delimited local JSON."""

import argparse
from inspect import signature
import json
from pathlib import Path
import sys

from . import Conflict, Denied, Gap, Inbox


def _reply(line, commands):
    try:
        request = json.loads(line)
        if not isinstance(request, dict) or set(request) != {"op", "args"}:
            raise ValueError("Invalid request")
        operation, arguments = request["op"], request["args"]
        if not isinstance(operation, str) or operation not in commands or not isinstance(arguments, dict):
            raise ValueError("Invalid operation or arguments")
        command = commands[operation]
        try:
            signature(command).bind(**arguments)
        except TypeError:
            raise ValueError("Invalid operation arguments") from None
        return {"result": command(**arguments)}
    except Denied:
        return {"error": "denied"}
    except Gap as error:
        return {"error": "cursor_gap", "after": error.after, "floor": error.floor}
    except Conflict as error:
        return {"error": "conflict", "message": str(error)}
    except ValueError as error:
        return {"error": "invalid_request", "message": str(error)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    inbox = Inbox(parser.parse_args().db)
    commands = {"append": inbox.append, "grant": inbox.grant, "revoke": inbox.revoke,
                "page": inbox.page, "replay": inbox.replay, "view": inbox.view, "prune": inbox.prune}
    for line in sys.stdin:
        print(json.dumps(_reply(line, commands)), flush=True)


if __name__ == "__main__":
    main()
