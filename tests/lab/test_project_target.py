"""Verify that project routing uses explicit target identity."""

import unittest

from project_target import resolve_target


def target(**changes):
    return {
        "project": "demo",
        "role": "verify",
        "machine": "ubuntu-lab",
        "repo": "example.invalid/team/component-a",
        "sha": "a" * 40,
        "path": "/srv/lab/first/demo",
        "online": True,
        **changes,
    }


class ProjectTargetTest(unittest.TestCase):
    def setUp(self):
        self.ubuntu = target()
        self.windows = target(
            machine="windows-lab",
            repo="example.invalid/team/component-b",
            sha="b" * 40,
            path="D:/lab/second/demo",
        )

    def test_selects_checkout_by_explicit_machine_for_two_same_name_roots(self):
        for expected in (self.ubuntu, self.windows):
            with self.subTest(machine=expected["machine"]):
                result = resolve_target([self.windows, self.ubuntu], "demo", "verify", expected["machine"])
                self.assertEqual(result, expected)
                self.assertIsNot(result, expected)
                result["sha"] = "0" * 40
                self.assertNotEqual(result["sha"], expected["sha"])

    def test_one_match_for_project_and_role_can_omit_machine(self):
        targets = [
            dict(self.ubuntu, project="other"),
            dict(self.ubuntu, role="build"),
            self.windows,
        ]
        self.assertEqual(resolve_target(targets, "demo", "verify"), self.windows)

    def test_offline_pin_does_not_redirect_to_an_online_machine(self):
        offline = dict(self.ubuntu, online=False)
        with self.assertRaises(ValueError):
            resolve_target([self.windows, offline], "demo", "verify", "ubuntu-lab")

    def test_offline_rows_do_not_disambiguate_a_project_role(self):
        with self.assertRaises(ValueError):
            resolve_target([dict(self.ubuntu, online=False), self.windows], "demo", "verify")

    def test_duplicate_machine_bindings_are_ambiguous(self):
        duplicate = dict(self.windows, machine=self.ubuntu["machine"])
        with self.assertRaises(ValueError):
            resolve_target([self.ubuntu, duplicate], "demo", "verify", "ubuntu-lab")

    def test_missing_targets_are_refused(self):
        for project, role, machine in (
            ("other", "verify", None),
            ("demo", "other", None),
            ("demo", "verify", "unregistered-lab"),
        ):
            with self.subTest(project=project, role=role, machine=machine), self.assertRaises(ValueError):
                resolve_target([self.ubuntu], project, role, machine)

    def test_invalid_target_rows_are_refused(self):
        missing_repo = {key: value for key, value in self.ubuntu.items() if key != "repo"}
        invalid_targets = [
            missing_repo,
            dict(self.ubuntu, online=1),
            dict(self.ubuntu, path=""),
            dict(self.ubuntu, repo=None),
            dict(self.ubuntu, sha="a" * 39),
            dict(self.ubuntu, sha="A" * 40),
        ]
        for invalid in invalid_targets:
            with self.subTest(target=invalid), self.assertRaises(ValueError):
                resolve_target([invalid], "demo", "verify", "ubuntu-lab")


if __name__ == "__main__":
    unittest.main()
