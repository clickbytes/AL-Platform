"""Build a read-only HTML snapshot from explicitly linked public GitHub evidence."""

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from draft_pr import api


@dataclass(frozen=True)
class Link:
    kind: str
    title: str
    detail: str
    url: str


def collect(repo, repo_id, issue, decision, run, pull, fetch=api):
    if (not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", repo)
            or any(type(n) is not int or n < 1 for n in (repo_id, issue, decision, run, pull))):
        raise ValueError("Invalid repository or record identifier")
    endpoint = "repos/" + repo
    url = "https://github.com/" + repo
    api_url = "https://api.github.com/" + endpoint
    identity = fetch(endpoint)
    if (identity["id"] != repo_id or identity["private"] is not False
            or identity["full_name"] != repo or identity["html_url"] != url):
        raise ValueError("Repository identity or visibility changed")
    work = fetch(f"{endpoint}/issues/{issue}")
    decision_row = fetch(f"{endpoint}/issues/comments/{decision}")
    workflow = fetch(f"{endpoint}/actions/runs/{run}")
    request = fetch(f"{endpoint}/pulls/{pull}")
    issue_url = f"{url}/issues/{issue}"
    if (work["number"] != issue or work["html_url"] != issue_url or "pull_request" in work
            or decision_row["id"] != decision or decision_row["issue_url"] != f"{api_url}/issues/{issue}"
            or decision_row["html_url"] != f"{issue_url}#issuecomment-{decision}"):
        raise ValueError("Decision or issue identity changed")
    if (workflow["id"] != run or workflow["repository"]["id"] != repo_id
            or workflow["html_url"] != f"{url}/actions/runs/{run}"):
        raise ValueError("Workflow belongs to another run or repository")
    if (request["number"] != pull or request["base"]["repo"]["id"] != repo_id
            or request["html_url"] != f"{url}/pull/{pull}"):
        raise ValueError("Pull request belongs to another project")
    # The run conclusion reports a workflow outcome. No child exit code is inferred.
    outcome = workflow["conclusion"] or workflow["status"]
    run_sha = workflow["head_sha"]
    pull_sha = request["head"]["sha"]
    if not all(isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{40}", sha)
               for sha in (run_sha, pull_sha)):
        raise ValueError("Incomplete revision identity")
    revision_note = ("Same revision as linked PR" if run_sha == pull_sha
                     else "Different revision from linked PR")
    state = "Merged" if request["merged"] else ("Closed" if request["state"] == "closed"
                                                else ("Draft" if request["draft"] else "Open"))
    return [
        Link("Issue", work["title"], f"#{issue} · {work['state']}", issue_url),
        Link("Decision", decision_row["body"], f"Comment on #{issue}", decision_row["html_url"]),
        Link("Workflow run", workflow.get("display_title") or workflow["name"],
             f"Workflow {outcome} · {run_sha[:12]} · {revision_note}", workflow["html_url"]),
        Link("Pull request", request["title"], f"#{pull} · {state} · {pull_sha[:12]}", request["html_url"]),
    ]


def render(repo, links, refreshed):
    cards = []
    for item in links:
        target = urlsplit(item.url)
        prefix = "/" + repo + "/"
        suffix = target.path.removeprefix(prefix)
        if (target.scheme != "https" or target.netloc != "github.com"
                or not target.path.startswith(prefix) or target.query
                or not re.fullmatch(r"(?:issues|actions/runs|pull)/[1-9][0-9]*", suffix)
                or (target.fragment and not (suffix.startswith("issues/")
                        and re.fullmatch(r"issuecomment-[1-9][0-9]*", target.fragment)))):
            raise ValueError("Unexpected project link")
        cards.append(f"<article><p>{escape(item.kind)}</p><h2><a href=\"{escape(item.url, quote=True)}\">"
                     f"{escape(item.title)}</a></h2><small>{escape(item.detail)}</small></article>")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>{escape(repo)} · Project evidence</title><style>
*{{box-sizing:border-box}} body{{margin:0;background:#f4f6f7;color:#142532;font:1rem/1.5 system-ui,sans-serif}}
main{{margin:auto;max-width:62rem;padding:clamp(1rem,5vw,4rem)}} h1{{font-size:clamp(1.6rem,6vw,3rem);margin:.1em 0}}
header{{margin-bottom:2rem}} header p,article p{{color:#38556b;margin:0}}
section{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,20rem),1fr));gap:1rem}}
article{{background:white;border:1px solid #c9d4db;border-radius:.6rem;padding:1.2rem;overflow-wrap:anywhere}}
h2{{font-size:1.12rem;margin:.5rem 0}} a{{color:#164c74;text-underline-offset:.18em}}
a:focus-visible{{outline:3px solid #925900}} small{{color:#405663}}
</style></head><body><main><header><p>Project evidence</p><h1>{escape(repo)}</h1>
<p>Snapshot refreshed <time>{escape(refreshed)}</time></p></header>
<section aria-label="Linked records">{''.join(cards)}</section></main></body></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    for name in ("repo-id", "issue", "decision", "run", "pull"):
        parser.add_argument("--" + name, type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    links = collect(args.repo, args.repo_id, args.issue, args.decision, args.run, args.pull)
    data = render(args.repo, links, datetime.now(timezone.utc).isoformat(timespec="seconds"))
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent, delete=False) as file:
        staging = Path(file.name)
        try:
            file.write(data)
            file.close()
            staging.replace(args.output)
        finally:
            staging.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
