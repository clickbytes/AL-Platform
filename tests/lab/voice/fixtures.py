"""Synthetic project aliases and two independent checkouts named demo."""


ALIASES = (
    ("Łącznik API", "lacznik"),
    ("Build Tools", "build-tools"),
    ("API", "lacznik"),
    ("API", "build-tools"),
)


def targets():
    return [
        dict(project="lacznik", role="tests", machine="ubuntu-lab", online=True,
             repo="https://example.invalid/lacznik.git", path="/lab/lacznik/demo", sha="a" * 40),
        dict(project="build-tools", role="tests", machine="windows-lab", online=True,
             repo="https://example.invalid/build-tools.git", path=r"C:\lab\build-tools\demo", sha="b" * 40),
    ]
