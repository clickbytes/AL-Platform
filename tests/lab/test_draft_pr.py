"""Exercise draft reconciliation with synthetic GitHub response fields."""

from copy import deepcopy
import unittest

from draft_pr import find_draft, ReviewRequired


class DraftTest(unittest.TestCase):
    def setUp(self):
        self.row = dict(number=41, state="open", draft=True,
                        head=dict(repo=dict(id=7), ref="task", sha="a"*40),
                        base=dict(repo=dict(id=7), ref="main", sha="b"*40))

    def resolve(self, *rows):
        return find_draft(rows, 7, "task", "a"*40, "main", "b"*40)

    def test_exact_or_missing(self):
        self.assertIsNone(self.resolve())
        self.assertEqual(self.resolve(self.row), 41)

    def test_fork_with_same_branch_is_a_different_target(self):
        self.row["head"]["repo"]["id"] = 9
        self.assertIsNone(self.resolve(self.row))

    def test_changed_or_duplicate_request_requires_review(self):
        for key, value in (("draft", False), ("state", "closed")):
            with self.subTest(key=key), self.assertRaises(ReviewRequired):
                self.resolve(dict(self.row, **{key: value}))
        with self.assertRaises(ReviewRequired):
            self.resolve(self.row, self.row)
        for ref in ("head", "base"):
            changed = deepcopy(self.row)
            changed[ref]["sha"] = "c"*40
            with self.subTest(ref=ref), self.assertRaises(ReviewRequired):
                self.resolve(changed)

    def test_inaccessible_previous_head_is_ambiguous(self):
        self.row["head"]["repo"] = None
        with self.assertRaises(ReviewRequired):
            self.resolve(self.row)


if __name__ == "__main__":
    unittest.main()
