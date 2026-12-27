"""Emit a process marker only after checking the actual worker checkout."""

import json
import os
from pathlib import Path
import sys
import time

from gate import checkout_matches


def main(role, expected_checkout, sha, repository, output, exit_code, release=None):
    checkout = Path.cwd().resolve()
    if checkout != Path(expected_checkout) or not checkout_matches(checkout, sha, Path(repository)):
        return 125
    marker = json.dumps(dict(role=role, pid=os.getpid(), path=str(checkout), sha=sha))
    with open(output, "a", encoding="utf-8") as ledger:
        ledger.write(marker + "\n")
    if release is not None:
        deadline = time.monotonic() + 12
        while not Path(release).is_file():
            if time.monotonic() >= deadline:
                return 124
            time.sleep(0.025)
    return int(exit_code)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
