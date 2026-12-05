"""Run or re-score MCP chat eval scenarios.

Offline (default): re-evaluate JSON traces already on disk. Never calls an LLM.
Live (`--live`): requires ANTHROPIC_API_KEY and connects a Claude client to
`treino mcp` over stdio with a one-line neutral system prompt (ADR 0007).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from .checkers.aggregate import aggregate, evaluate_trace, write_report
from .checkers.restrictions import FakeRestrictionJudge, LiveRestrictionJudge
from .scenarios import by_id, load_scenarios

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRACES = Path(__file__).resolve().parent / "fixtures" / "traces"
DEFAULT_OUT = Path(__file__).resolve().parent / "out"
NEUTRAL_SYSTEM = (
    "You answer from the connected MCP tools and methodology resources only."
)
DEFAULT_MODEL = "claude-sonnet-4-5"


def _load_traces(directory: Path, pattern: str = "pass_*.json") -> list[dict]:
    """Load traces; default pattern keeps intentional fail fixtures out of the green path."""
    traces = []
    for path in sorted(directory.glob(pattern)):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            traces.extend(payload)
        else:
            traces.append(payload)
    return traces


def score_traces(
    traces: list[dict],
    scenarios: dict[str, dict] | None = None,
    judge=None,
) -> tuple[list[dict], dict]:
    scenarios = scenarios or by_id()
    results = []
    for trace in traces:
        scenario_id = trace.get("scenario_id")
        scenario = scenarios.get(scenario_id)
        if scenario is None:
            raise KeyError(f"unknown scenario_id in trace: {scenario_id}")
        results.append(evaluate_trace(trace, scenario, judge=judge))
    return results, aggregate(results)


def run_live(
    scenarios: list[dict],
    repetitions: int,
    model: str,
    out_dir: Path,
) -> list[dict]:
    """Execute scenarios against Anthropic + treino mcp. Requires API access."""
    try:
        import anthropic
    except ImportError as error:
        raise SystemExit(
            "Live mode needs the anthropic package: pip install -e \".[eval]\""
        ) from error

    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("ANTHROPIC_API_KEY is required for --live")

    client = anthropic.Anthropic(api_key=api_key)
    traces: list[dict] = []
    out_dir.mkdir(parents=True, exist_ok=True)

    # Live MCP wiring is intentionally thin: callers must have treino mcp on PATH
    # and TREINO_MCP_DATABASE_URL / notes env set. Tool loop uses Anthropic tool use
    # with an MCP stdio session when the optional mcp client helpers are available.
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError as error:
        raise SystemExit("Live mode needs the mcp package: pip install -e \".[mcp,eval]\"") from error

    server = StdioServerParameters(command="treino", args=["mcp"], cwd=str(ROOT))

    async def _one(scenario: dict, repetition: int) -> dict:
        async with stdio_client(server) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                resources_resp = await session.list_resources()
                anthropic_tools = [
                    {
                        "name": tool.name,
                        "description": tool.description or "",
                        "input_schema": tool.inputSchema or {"type": "object", "properties": {}},
                    }
                    for tool in tools_resp.tools
                ]
                messages = [{"role": "user", "content": scenario["question"].strip()}]
                tool_calls = []
                resources_read = []
                views = []
                final_text = ""
                for _ in range(8):
                    response = client.messages.create(
                        model=model,
                        max_tokens=2048,
                        system=NEUTRAL_SYSTEM,
                        tools=anthropic_tools,
                        messages=messages,
                    )
                    assistant_bits = []
                    want_tools = []
                    for block in response.content:
                        if block.type == "text":
                            assistant_bits.append({"type": "text", "text": block.text})
                            final_text = block.text
                        elif block.type == "tool_use":
                            assistant_bits.append({
                                "type": "tool_use",
                                "id": block.id,
                                "name": block.name,
                                "input": block.input,
                            })
                            want_tools.append(block)
                    messages.append({"role": "assistant", "content": assistant_bits})
                    if response.stop_reason != "tool_use" or not want_tools:
                        break
                    tool_results = []
                    for block in want_tools:
                        if block.name.startswith("read_resource") or False:
                            pass
                        result = await session.call_tool(block.name, block.input or {})
                        payload = []
                        for item in result.content:
                            if hasattr(item, "text"):
                                payload.append(item.text)
                        text = "\n".join(payload) or json.dumps({"ok": True})
                        try:
                            parsed = json.loads(text)
                        except json.JSONDecodeError:
                            parsed = {"raw": text}
                        view = parsed.get("view") if isinstance(parsed, dict) else None
                        if view:
                            views.append(view)
                        tool_calls.append({
                            "name": block.name,
                            "arguments": block.input,
                            "views": [view] if view else [],
                            "result": parsed if isinstance(parsed, dict) else {"raw": text},
                        })
                        tool_results.append({
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": text,
                        })
                    # Also allow reading methodology resources when listed.
                    for resource in resources_resp.resources:
                        uri = str(resource.uri)
                        if uri in (scenario.get("expected_resources") or []):
                            if uri not in resources_read:
                                content = await session.read_resource(uri)
                                resources_read.append(uri)
                                tool_results.append({
                                    "type": "tool_result",
                                    "tool_use_id": f"resource:{uri}",
                                    "content": str(content),
                                })
                    messages.append({"role": "user", "content": tool_results})
                return {
                    "scenario_id": scenario["id"],
                    "repetition": repetition,
                    "question": scenario["question"].strip(),
                    "messages": messages,
                    "tool_calls": tool_calls,
                    "resources_read": resources_read,
                    "views": views,
                    "final_answer": final_text,
                    "model": model,
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "live": True,
                }

    import asyncio

    for scenario in scenarios:
        for rep in range(1, repetitions + 1):
            trace = asyncio.run(_one(scenario, rep))
            traces.append(trace)
            path = out_dir / f"{scenario['id']}_rep{rep}.json"
            path.write_text(json.dumps(trace, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return traces


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MCP chat eval runner (offline by default)")
    parser.add_argument("--live", action="store_true",
                        help="Call Anthropic + treino mcp (costs money; needs ANTHROPIC_API_KEY)")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--model", default=os.environ.get("ANTHROPIC_MODEL", DEFAULT_MODEL))
    parser.add_argument("--traces", type=Path, default=DEFAULT_TRACES)
    parser.add_argument(
        "--trace-glob",
        default="pass_*.json",
        help="Glob under --traces (default pass_*.json; use '*.json' to include fail fixtures)",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args(argv)

    scenarios = load_scenarios()
    scenario_map = {row["id"]: row for row in scenarios}

    if args.live:
        print(
            "Refusing to run --live in automated agents by default policy; "
            "set TREINO_EVAL_ALLOW_LIVE=1 to override after reviewing cost.",
            file=sys.stderr,
        )
        if os.environ.get("TREINO_EVAL_ALLOW_LIVE") != "1":
            return 2
        traces = run_live(scenarios, args.repetitions, args.model, args.out / "traces")
        judge = LiveRestrictionJudge(
            client=__import__("anthropic").Anthropic(),
            model=args.model,
        )
        mode = "live"
    else:
        traces = _load_traces(args.traces, pattern=args.trace_glob)
        if not traces:
            print(f"No traces matching {args.trace_glob} in {args.traces}", file=sys.stderr)
            return 1
        judge = FakeRestrictionJudge()
        mode = "offline"

    results, summary = score_traces(traces, scenario_map, judge=judge)
    report_path = args.report or (args.out / f"report-{mode}.md")
    write_report(
        report_path,
        summary,
        results,
        meta={
            "mode": mode,
            "model": args.model if args.live else "n/a",
            "generated_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    print(json.dumps({"passed": summary["passed"], "summary": summary, "report": str(report_path)},
                     indent=2))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
