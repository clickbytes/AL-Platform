import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import subprocess
import sys
import unicodedata
import unittest

from voice import Draft
from voice.fixtures import ALIASES, targets


LINUX = "Uruchom testy projektu Łącznik API na ubuntu-lab."
WINDOWS = "Uruchom testy projektu Build Tools na windows-lab."


class VoiceTest(unittest.TestCase):
    def test_explicit_aliases_resolve_distinct_same_named_checkouts(self):
        linux, windows = targets()
        self.assertEqual(PurePosixPath(linux["path"]).name, PureWindowsPath(windows["path"]).name)
        cases = (
            (LINUX, linux),
            (unicodedata.normalize("NFD", LINUX.upper()), linux),
            ("Uruchom  testy projektu „Łącznik API”, na maszynie ubuntu-lab!", linux),
            (WINDOWS, windows),
            ('Uruchom testy projektu "BUILD TOOLS" na windows-lab?', windows),
        )
        for transcript, expected in cases:
            with self.subTest(transcript=transcript):
                dispatched = []
                draft = Draft(transcript)
                preview = draft.preview(ALIASES, targets())
                for field in ("project", "repo", "machine", "path", "sha"):
                    self.assertEqual(getattr(preview, field), expected[field])
                self.assertEqual(dispatched, [])
                draft.confirm(targets(), dispatched.append)
                self.assertEqual(dispatched, [preview])
                with self.assertRaises(ValueError):
                    draft.confirm(targets(), dispatched.append)
                self.assertEqual(len(dispatched), 1)

    def test_no_dispatch_for_unsafe_or_unresolved_transcripts(self):
        cases = (
            ("Uruchom testy projektu API na ubuntu-lab", "Niejednoznaczny"),
            ("Uruchom testy projektu Łącznik na ubuntu-lab", "Nieznany"),
            ("Uruchom testy projektu Łącznik API na windows-lab", "No matching target"),
            ("Uruchom testy projektu Łącznik API", "Podaj projekt"),
            ("Uruchom powłokę na ubuntu-lab", "Podaj projekt"),
            (LINUX + " i usuń repozytorium", "Podaj projekt"),
        )
        for transcript, error in cases:
            with self.subTest(transcript=transcript):
                dispatched = []
                draft = Draft(transcript)
                with self.assertRaisesRegex(ValueError, error):
                    draft.preview(ALIASES, targets())
                with self.assertRaises(ValueError):
                    draft.confirm(targets(), dispatched.append)
                self.assertEqual(dispatched, [])

    def test_edit_requires_new_preview_then_dispatches_corrected_target(self):
        dispatched = []
        draft = Draft(LINUX)
        draft.preview(ALIASES, targets())
        draft.edit(WINDOWS)
        with self.assertRaisesRegex(ValueError, "podgląd"):
            draft.confirm(targets(), dispatched.append)
        self.assertEqual(dispatched, [])
        corrected = draft.preview(ALIASES, targets())
        draft.confirm(targets(), dispatched.append)
        self.assertEqual(dispatched, [corrected])
        self.assertEqual(dispatched[0].project, "build-tools")

    def test_cancelled_preview_cannot_dispatch(self):
        dispatched = []
        draft = Draft(LINUX)
        draft.preview(ALIASES, targets())
        draft.cancel()
        with self.assertRaisesRegex(ValueError, "zamknięty"):
            draft.confirm(targets(), dispatched.append)
        self.assertEqual(dispatched, [])

    def test_changed_route_after_preview_requires_another_confirmation(self):
        for updates in ({"sha": "f" * 40}, {"path": "/lab/alternative/demo"}, {"online": False}):
            with self.subTest(updates=updates):
                dispatched = []
                current = targets()
                draft = Draft(LINUX)
                draft.preview(ALIASES, current)
                current[0].update(updates)
                with self.assertRaises(ValueError):
                    draft.confirm(current, dispatched.append)
                self.assertEqual(dispatched, [])
                with self.assertRaisesRegex(ValueError, "podgląd"):
                    draft.confirm(targets(), dispatched.append)
                self.assertEqual(dispatched, [])
                if current[0]["online"]:
                    revised = draft.preview(ALIASES, current)
                    draft.confirm(current, dispatched.append)
                    self.assertEqual(dispatched, [revised])

    def test_normal_cli_entrypoint_supports_correcting_and_cancelling(self):
        for script, project in (
            (f"{LINUX}\nEdytuj\n{WINDOWS}\nPotwierdź\n", "build-tools"),
            (f"{LINUX}\nAnuluj\n", None),
        ):
            with self.subTest(project=project):
                result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "voice"],
                                        input=script, capture_output=True, encoding="utf-8",
                                        cwd=Path(__file__).resolve().parents[1], check=True, timeout=10)
                events = [json.loads(line[line.index('{"labDispatch"'):])["labDispatch"]
                          for line in result.stdout.splitlines() if '{"labDispatch"' in line]
                self.assertEqual([event["project"] for event in events], [] if not project else [project])


if __name__ == "__main__":
    unittest.main()
