"""Map a scenario role to one methodology resource URI."""

from __future__ import annotations

# Hints are matched against the URI, not the note body. Archive and inbox
# paths are never chosen, even when the hint also appears there.
ROLE_HINTS = {
    "methodology": ("progression",),
    "restrictions": ("restriction",),
    "current_cycle": ("current-cycle", "current_cycle"),
}


def _skipped(uri: str) -> bool:
    """Skip archive, inbox and log folders. Match path segments, not substrings.

    ``methodology`` contains the letters of ``log`` and must still be allowed.
    """
    segments = [segment for segment in uri.lower().replace("\\", "/").split("/") if segment]
    blocked = ("archive", "arquivo", "inbox", "log", "logs")
    return any(segment == token or segment.startswith(token + ".") for segment in segments for token in blocked)


def resolve_role(role: str, uris: list[str]) -> str:
    """Return the single URI for ``role``. Raises ValueError with no URI text."""
    hints = ROLE_HINTS.get(role)
    if hints is None:
        raise ValueError(f"unknown resource role: {role}")
    matches = [
        uri for uri in uris
        if not _skipped(uri) and any(hint in uri.lower() for hint in hints)
    ]
    if len(matches) != 1:
        raise ValueError(f"resource role could not be resolved: {role}")
    return matches[0]


def denied_uris(uris: list[str]) -> list[str]:
    """Resources the server listed that a scenario must not open."""
    return [uri for uri in uris if _skipped(uri)]
