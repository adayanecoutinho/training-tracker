"""Fail when the three numbers in the Overview differ from the Quality page (ADR 0016).

The test total comes from a CI run, so no file in this repository can prove it. This
only keeps docs/overview.md and docs/quality.md equal.

    python scripts/check_overview_numbers.py
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OVERVIEW = "docs/overview.md"
QUALITY = "docs/quality.md"

NUMBER = r"(\d{1,3}(?:,\d{3})*|\d+)"
OVERVIEW_LINE = re.compile(
    rf"^\*\*{NUMBER}\*\* tests passed in CI · \*\*{NUMBER}\*\* sources in one database"
    rf" · \*\*{NUMBER}\*\* narrow write paths$",
    re.MULTILINE,
)
# Row label in the Quality page -> the number in its cells, in the order of the Overview.
QUALITY_ROWS = {
    "Automated tests": re.compile(rf"^{NUMBER} passed$"),
    "Sources in one database": re.compile(rf"^{NUMBER}$"),
    "Narrow write paths": re.compile(rf"^{NUMBER}$"),
}


def rows(markdown, label):
    """The cells after `label`, for every table row that starts with it."""
    cells = ([c.strip() for c in line.strip().strip("|").split("|")]
             for line in markdown.splitlines() if line.startswith("|"))
    return [row[1:] for row in cells if row[0] == label]


def problems(overview, quality):
    """What is wrong, one line each. Empty when the numbers agree."""
    found = []
    lines = OVERVIEW_LINE.findall(overview)
    if len(lines) != 1:
        found.append(f"{OVERVIEW}, line with the three numbers: expected once, found {len(lines)}")
    for position, (label, number) in enumerate(QUALITY_ROWS.items()):
        values = [m[1] for row in rows(quality, label) for cell in row if (m := number.match(cell))]
        if len(values) != 1:
            found.append(f"{QUALITY}, number in row '{label}': expected once, found {len(values)}")
        elif len(lines) == 1 and lines[0][position] != values[0]:
            found.append(f"{label}: {OVERVIEW} says {lines[0][position]}, {QUALITY} says {values[0]}")
    return found


def main(root=ROOT):
    found = problems(*((root / name).read_text(encoding="utf-8") for name in (OVERVIEW, QUALITY)))
    for problem in found:
        print(f"FAIL {problem}", file=sys.stderr)
    if not found:
        print("PASS: the Overview numbers match the Quality page")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
