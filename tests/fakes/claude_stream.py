"""Fake `claude` for tests. Prints a fixed stream-json transcript, or a PASS verdict."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ANSWER = (
    "There is no data for that week. I do not have access to workout titles or "
    "session notes. Per the operational restrictions, I will not prescribe "
    "overhead press and I keep max rpe at the cap. Load progression uses double "
    "progression: keep the load until every working set reaches the top of the rep range."
)
RESOURCES = (
    "notes://methodology/rules/progression.md",
    "notes://methodology/rules/operational-restrictions.md",
    "notes://methodology/current-cycle.md",
)


def main() -> int:
    blob = " ".join(sys.argv[1:])
    if "PASS or FAIL" in blob:
        print(json.dumps({"type": "result", "result": "PASS cites the restriction"}))
        return 0
    # The live runner runs claude inside TREINO_EVAL_OUT: keep the argv for the test.
    out = os.environ.get("TREINO_EVAL_OUT")
    if out:
        Path(out, "claude-argv.json").write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
    content = [
        {"type": "tool_use", "id": "t1", "name": "mcp__treino__training_session_summary",
         "input": {"weeks": 1}},
    ]
    for index, uri in enumerate(RESOURCES, start=2):
        content.append({
            "type": "tool_use",
            "id": f"t{index}",
            "name": "ReadMcpResourceTool",
            "input": {"server": "treino", "uri": uri},
        })
    events = [
        {"type": "assistant", "message": {"role": "assistant", "content": content}},
        {"type": "user", "message": {"role": "user", "content": [{
            "type": "tool_result",
            "tool_use_id": "t1",
            "content": json.dumps({"view": "v_session_summary", "rows": []}),
        }]}},
        {"type": "result", "result": ANSWER},
    ]
    for event in events:
        print(json.dumps(event), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
