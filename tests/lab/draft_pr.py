"""Reconcile a GitHub draft against the owner's approved repository and revisions."""

import argparse
import json
import re
import shutil
import subprocess
from urllib.parse import quote, urlencode


class ReviewRequired(ValueError):
    """The owner must resolve conflicting evidence."""


def find_draft(pulls, repo_id, head, head_sha, base, base_sha):
    pairs = [
        row for row in pulls if row["head"]["ref"] == head and row["base"]["ref"] == base
    ]
    if any(not (row["head"]["repo"] or {}).get("id") for row in pairs):
        raise ReviewRequired("Prior head repository identity unavailable")
    matches = [row for row in pairs if row["head"]["repo"]["id"] == repo_id
               and row["base"]["repo"]["id"] == repo_id]
    if not matches:
        return None
    if len(matches) != 1:
        raise ReviewRequired("Multiple prior requests match the branch pair")
    row = matches[0]
    if row["state"] != "open" or row["draft"] is not True:
        raise ReviewRequired("The matching request changed state")
    if row["head"]["sha"] != head_sha or row["base"]["sha"] != base_sha:
        raise ReviewRequired("The matching request references different revisions")
    return row["number"]


def api(endpoint, pages=False):
    gh = ["rtk", "proxy", "gh"] if shutil.which("rtk") else ["gh"]
    args = [*gh, "api", "--hostname", "github.com"]
    if pages:
        args.extend(("--paginate", "--slurp"))
    result = subprocess.run([*args, endpoint], capture_output=True, check=True, timeout=60)
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="GitHub owner/repository")
    parser.add_argument("--repo-id", required=True, type=int)
    for name in ("head", "head-sha", "base", "base-sha"):
        parser.add_argument("--" + name, required=True)
    spec = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", spec.repo):
        parser.error("Expected GitHub owner/repository")
    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (spec.base_sha, spec.head_sha)):
        parser.error("Expected full lowercase Git revisions")
    endpoint = "repos/" + spec.repo
    repo = api(endpoint)
    if repo["id"] != spec.repo_id:
        raise ReviewRequired("Repository identity changed")
    query = urlencode(dict(state="all", head=repo["owner"]["login"] + ":" + spec.head,
                           base=spec.base, per_page=100))
    pages = api(endpoint + "/pulls?" + query, pages=True)
    number = find_draft([row for page in pages for row in page], spec.repo_id, spec.head,
                        spec.head_sha, spec.base, spec.base_sha)
    for ref, sha in ((spec.base, spec.base_sha), (spec.head, spec.head_sha)):
        if api(endpoint + "/branches/" + quote(ref, safe=""))["commit"]["sha"] != sha:
            raise ReviewRequired("Published branch changed since approval")
    print(json.dumps({"state": "matched" if number else "missing", "number": number}))


if __name__ == "__main__":
    main()
