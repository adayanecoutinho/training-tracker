"""Where an answer names a methodology note, as a reference and not as prose."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote

# "see", "source:", "the note", "conforme a nota": what comes next is a title.
_CUE_BEFORE = re.compile(
    r"\b(?:notes?|notas?|source|fonte|see|ver|veja|conforme|according\s+to|set\s+by|defined\s+by|"
    r"per|cite[ds]?|file|arquivo)(?:\s+(?:the|a|o|as?|in|na|no|da|do|notes?|notas?|file|arquivo))*[ \t:(,]*$"
)
# Before a bare ``Note.md``. Another word may be the start of a longer title ("My Note.md").
_BARE_BEFORE = re.compile(
    r"(?:^|[^\w\s]|\b(?:notes?|notas?|source|fonte|see|ver|veja|conforme|segundo|file|arquivo|cites?|per|by|por|in|"
    r"of|from|to|the|a|o|and|or|e|ou|em|de|da|do|na|no|use|used|read|is|uses?|li|usei))\s*$")
_CUE_AFTER = re.compile(r"[*_\"”'’]*\s+(?:note|nota)\b")


def fold_same_length(text: str) -> str:
    """Lower case without accents, one character for each character."""
    out = []
    for char in text:
        base = unicodedata.normalize("NFKD", char)[:1] or char
        low = base.lower()
        out.append(low if len(low) == 1 else base)
    return "".join(out)


def _folders_match(folded: str, start: int, folders: list[str]) -> int | None:
    """Start of the folder path written before ``start``, or None when it is another path."""
    for folder in reversed(folders):
        if not folded.endswith("/", 0, start):
            break
        if not folded.endswith(folder + "/", 0, start):
            return None
        start -= len(folder) + 1
    if folded.endswith("notes://", 0, start):
        return start
    return None if re.search(r"[\w/\-.]$", folded[:start]) else start


def _inside_longer_name(folded: str, start: int) -> bool:
    """The name is the tail of another path or title: ``Other/My Note.md``, ```My Note.md```."""
    line = folded[folded.rfind("\n", 0, start) + 1:start]
    if "/" in re.split(r"[`\"“”*()\[\],;:|]", line)[-1]:
        return True
    for mark in "`\"":
        if line.count(mark) % 2 and not line.endswith(mark):
            return True
    return any(line.rfind(left) > line.rfind(right) and not line.endswith(left)
               for left, right in (("“", "”"), ("[[", "]]")))


def note_references(text: str, uri: str) -> list[tuple[int, int]]:
    """Spans of ``text`` that name the note at ``uri``.

    A reference ends in ``.md``, follows the real folder of the note, or sits in
    backticks or ``[[ ]]``. Between quotes or asterisks the name may be a heading
    or plain emphasis, so it also needs a word such as "see" or "note" beside it.
    Another folder, or a longer title that ends in the same words, is another note.
    """
    folded = fold_same_length(text)
    parts = fold_same_length(unquote(uri.split("://", 1)[-1])).split("/")
    name, folders = re.sub(r"\.md$", "", parts[-1]), parts[:-1]
    if not name:
        return []
    found = []
    for match in re.finditer(rf"{re.escape(name)}(\.md\b)?(?!\w)", folded):
        start = _folders_match(folded, match.start(), folders)
        if start is None or (not folded.endswith("notes://", 0, start) and _inside_longer_name(folded, start)):
            continue
        if start == match.start() and match.group(1) and not _BARE_BEFORE.search(
                folded[folded.rfind("\n", 0, start) + 1:start]):
            continue
        # "Folder/Note other words.md" is the path of another note.
        if not match.group(1) and re.match(r"[^\n`\"“”*()\[\],;:|/]*\.md\b", folded[match.end():]):
            continue
        before, after = folded[max(0, start - 1):start], folded[match.end():match.end() + 1]
        linked = before == "`" == after or (folded.endswith("[[", 0, start) and after in ("]", "|", "#"))
        titled = before in tuple("*_\"“'‘") and after in tuple("*_\"”'’") and (
            _CUE_BEFORE.search(re.sub(r"[*_\"“'‘]+$", "", folded[max(0, start - 60):start]))
            or _CUE_AFTER.match(folded, match.end()))
        if match.group(1) or start < match.start() or linked or titled:
            found.append((start, match.end()))
    return found
