"""Turn a typed Polish test request into an explicitly approved lab action."""

from dataclasses import dataclass
import re
import unicodedata

from project_target import resolve_target


INTENT = re.compile(r"uruchom testy projektu (.+) na (?:maszynie )?([^ ]+)")
QUOTES = {('"', '"'), ("„", "”"), ("„", "“"), ("«", "»"), ("“", "”")}


def _normalize(text):
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


@dataclass(frozen=True)
class Action:
    project: str
    role: str
    machine: str
    repo: str
    path: str
    sha: str

    @classmethod
    def resolve(cls, targets, project, role, machine):
        target = resolve_target(targets, project, role, machine)
        return cls(project, role, machine, target["repo"], target["path"], target["sha"])


class Draft:
    def __init__(self, transcript):
        self._closed = False
        self.edit(transcript)

    def _require_open(self):
        if self._closed:
            raise ValueError("Szkic został zamknięty.")

    def edit(self, transcript):
        self._require_open()
        self._transcript = transcript
        self._preview = None

    def preview(self, aliases, targets):
        self._require_open()
        self._preview = None
        match = INTENT.fullmatch(_normalize(self._transcript).rstrip(".!?"))
        if not match:
            raise ValueError("Podaj projekt i identyfikator maszyny w poleceniu uruchomienia testów.")
        spoken_alias, machine = match.groups()
        spoken_alias = spoken_alias.removesuffix(",").strip()
        if spoken_alias and (spoken_alias[0], spoken_alias[-1]) in QUOTES:
            spoken_alias = spoken_alias[1:-1].strip()
        projects = {project for alias, project in aliases if _normalize(alias) == spoken_alias}
        if len(projects) != 1:
            raise ValueError("Niejednoznaczny alias projektu." if projects else "Nieznany alias projektu.")
        self._preview = Action.resolve(targets, projects.pop(), "tests", machine)
        return self._preview

    def confirm(self, targets, dispatch):
        self._require_open()
        approved = self._preview
        if approved is None:
            raise ValueError("Najpierw wyświetl podgląd aktualnego szkicu.")
        self._preview = None
        current = Action.resolve(targets, approved.project, approved.role, approved.machine)
        if current != approved:
            raise ValueError("Cel zmienił się od podglądu. Sprawdź aktualny cel przed wysłaniem.")
        self._closed = True
        dispatch(current)

    def cancel(self):
        self._require_open()
        self._closed = True
        self._preview = None
