"""Resolve a configured lab checkout without contacting its machine."""

import re


TEXT_FIELDS = ("project", "role", "machine", "repo", "path")
FULL_SHA = re.compile(r"[0-9a-f]{40}")


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def resolve_target(targets, project, role, machine=None):
    """Return a copy of the sole matching online target, or raise ValueError."""
    if not _is_text(project) or not _is_text(role):
        raise ValueError("Project and role must be nonempty strings")
    if machine is not None and not _is_text(machine):
        raise ValueError("Machine must be a nonempty string")
    if not isinstance(targets, list):
        raise ValueError("Targets must be a list")

    matches = []
    for row in targets:
        if not isinstance(row, dict) or any(not _is_text(row.get(key)) for key in TEXT_FIELDS):
            raise ValueError("Invalid target fields")
        sha = row.get("sha")
        if not isinstance(sha, str) or not FULL_SHA.fullmatch(sha):
            raise ValueError("Target SHA must be 40 lowercase hexadecimal digits")
        if not isinstance(row.get("online"), bool):
            raise ValueError("Target online status must be a boolean")
        if row["project"] == project and row["role"] == role:
            if machine is None or row["machine"] == machine:
                matches.append(row)

    if not matches:
        raise ValueError("No matching target")
    if len(matches) > 1:
        raise ValueError("Ambiguous target")
    target = matches[0]
    if not target["online"]:
        raise ValueError("Target is offline")
    return target.copy()
