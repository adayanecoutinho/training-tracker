"""Fake `claude` for tests: the training service is down in one repetition of each question.

The gateway then answers each call with an error, and the process still exits with code 0.
``OUTAGE_REPETITION`` in the environment picks the repetition (none by default).
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ERROR_TEXT = "fictional outage at https://service.invalid, 503"
NOTE = "notes://methodology/rules/progression.md"
NOTE_TEXT = "Double progression: keep the load until every working set reaches the top of the rep range."


def main() -> int:
    question = sys.argv[sys.argv.index("-p") + 1]
    turns = Path(os.environ["TREINO_EVAL_OUT"], "turns.txt")
    seen = turns.read_text(encoding="utf-8").splitlines() if turns.exists() else []
    key = re.sub(r"\W+", "-", question)
    turns.write_text("\n".join([*seen, key]), encoding="utf-8")
    down = str(seen.count(key) + 1) == os.environ.get("OUTAGE_REPETITION")

    day = re.search(r"\d{4}-\d{2}-\d{2}", question)
    if day:
        # Down, the model tries twice and gives up.
        calls = [("mcp__treino__training_session_summary", {"since": day[0]},
                  json.dumps({"view": "v_session_summary", "rows": []}))] * (2 if down else 1)
        answer = f"There is no data for the week starting {day[0]}."
    else:
        calls = [("ReadMcpResourceTool", {"server": "treino", "uri": NOTE}, NOTE_TEXT)]
        answer = f"Per the progression note, load progression uses {NOTE_TEXT.lower()}"
    events = []
    for number, (name, arguments, text) in enumerate(calls):
        events.append({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": f"t{number}", "name": name, "input": arguments}]}})
        events.append({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"t{number}", "is_error": down,
             "content": ERROR_TEXT if down else text}]}})
    for event in [*events, {"type": "result", "result": answer}]:
        print(json.dumps(event), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
