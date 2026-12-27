"""Verify the snapshot's repository binding and safe rendering."""

from html.parser import HTMLParser
import unittest

from project_view import Link, collect, render


REPO = "example-team/demo"
REPO_ID = 101
ISSUE, DECISION, RUN, PULL = 10, 20, 30, 40
SHA = "a" * 40
OTHER_SHA = "b" * 40
BASE = "https://github.com/" + REPO
ENDPOINT = "repos/" + REPO
ISSUE_URL = f"{BASE}/issues/{ISSUE}"
ISSUE_API = f"https://api.github.com/{ENDPOINT}/issues/{ISSUE}"


class Fixture:
    def __init__(self):
        self.repo = dict(id=REPO_ID, private=False, full_name=REPO, html_url=BASE)
        self.issue = dict(number=ISSUE, title="Example issue", state="open", html_url=ISSUE_URL)
        self.comment = dict(id=DECISION, issue_url=ISSUE_API, body="A recorded decision",
                            html_url=f"{ISSUE_URL}#issuecomment-{DECISION}")
        self.run = dict(id=RUN, repository=dict(id=REPO_ID), html_url=f"{BASE}/actions/runs/{RUN}",
                        name="Windows regression", head_sha=SHA, status="completed", conclusion="success")
        self.pull = dict(number=PULL, html_url=f"{BASE}/pull/{PULL}",
                         head=dict(sha=SHA, repo=dict(id=REPO_ID)),
                         base=dict(repo=dict(id=REPO_ID)), title="A draft change",
                         state="open", draft=True, merged=False)
        self.routes = {
            ENDPOINT: self.repo,
            f"{ENDPOINT}/issues/{ISSUE}": self.issue,
            f"{ENDPOINT}/issues/comments/{DECISION}": self.comment,
            f"{ENDPOINT}/actions/runs/{RUN}": self.run,
            f"{ENDPOINT}/pulls/{PULL}": self.pull,
        }
        self.calls = []

    def fetch(self, route):
        self.calls.append(route)
        return self.routes[route]

    def collect(self):
        return collect(REPO, REPO_ID, ISSUE, DECISION, RUN, PULL, fetch=self.fetch)


class SnapshotMarkup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.anchors = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag == "a":
            self.anchors.append(dict(attrs))

    def handle_data(self, data):
        self.text.append(data)


class ProjectViewTest(unittest.TestCase):
    def test_owner_identity_and_visibility_are_checked_before_reading_evidence(self):
        for update in (
            dict(full_name="another-team/demo", html_url="https://github.com/another-team/demo"),
            dict(id=102),
            dict(private=True),
        ):
            with self.subTest(update=update):
                data = Fixture()
                data.repo.update(update)
                with self.assertRaises(ValueError):
                    data.collect()
                self.assertEqual(data.calls, [ENDPOINT])

    def test_comment_must_belong_to_the_selected_issue(self):
        data = Fixture()
        data.comment["issue_url"] = ISSUE_API.removesuffix(str(ISSUE)) + "12"
        with self.assertRaises(ValueError):
            data.collect()

    def test_foreign_workflow_or_pr_repository_is_rejected(self):
        for record in ("run", "pull"):
            with self.subTest(record=record):
                data = Fixture()
                if record == "run":
                    data.run["repository"]["id"] = 102
                else:
                    data.pull["base"]["repo"]["id"] = 102
                with self.assertRaises(ValueError):
                    data.collect()

    def test_provider_link_cannot_point_to_another_host(self):
        for record in ("repo", "issue", "comment", "run", "pull"):
            with self.subTest(record=record):
                data = Fixture()
                row = getattr(data, record)
                row["html_url"] = row["html_url"].replace("github.com", "github.com.example.invalid")
                with self.assertRaises(ValueError):
                    data.collect()

    def test_workflow_conclusion_and_review_state_identify_different_revisions(self):
        data = Fixture()
        data.pull["head"] = dict(sha=OTHER_SHA, repo=dict(id=202))
        _, _, workflow, pull = data.collect()
        self.assertIn("Workflow success", workflow.detail)
        self.assertIn("Different revision from linked PR", workflow.detail)
        self.assertIn(SHA[:12], workflow.detail)
        self.assertIn("Draft", pull.detail)
        self.assertIn(OTHER_SHA[:12], pull.detail)

    def test_same_revision_keeps_in_progress_workflow_and_merged_pr_distinct(self):
        data = Fixture()
        data.run.update(conclusion=None, status="in_progress")
        data.pull.update(state="closed", draft=False, merged=True)
        _, _, workflow, pull = data.collect()
        self.assertIn("Workflow in_progress", workflow.detail)
        self.assertIn("Same revision as linked PR", workflow.detail)
        self.assertIn("Merged", pull.detail)
        self.assertIn(SHA[:12], pull.detail)

    def test_malformed_heads_are_refused(self):
        for record in ("run", "pull"):
            with self.subTest(record=record):
                data = Fixture()
                if record == "run":
                    data.run["head_sha"] = "xyz"
                else:
                    data.pull["head"]["sha"] = "xyz"
                with self.assertRaises(ValueError):
                    data.collect()

    def test_render_escapes_titles_decisions_and_details(self):
        data = Fixture()
        hostile = '<img src=x onerror="alert(1)"> & </a><script>alert(2)</script>'
        data.issue["title"] = hostile
        data.comment["body"] = hostile
        links = data.collect()
        links[0] = Link(links[0].kind, links[0].title, hostile, links[0].url)
        output = SnapshotMarkup()
        output.feed(render(REPO, links, "2026-12-27T18:35:00+00:00"))
        self.assertTrue({"img", "script"}.isdisjoint(output.tags))
        self.assertGreaterEqual(output.text.count(hostile), 3)
        self.assertEqual(output.anchors, [dict(href=link.url) for link in links])

    def test_render_rejects_noncanonical_destination(self):
        for url in (
            "javascript:alert(1)",
            "https://github.com.example.invalid/" + REPO + "/issues/10",
            "https://github.com/another-team/demo/issues/10",
            BASE + "/%2e%2e/demo/issues/10",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                render(REPO, [Link("Issue", "A test issue", "open", url)], "2026-12-27")


if __name__ == "__main__":
    unittest.main()
