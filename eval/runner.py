"""Run or re-score MCP chat eval scenarios.

Offline (default): re-evaluate JSON traces already on disk. Never calls an LLM.
Live (`--live`): opt-in. Reference numbers come from the MCP gateway, over
Streamable HTTP with the eval's own OAuth token (`python -m eval login`). Traces
go to TREINO_EVAL_OUT, outside any git checkout. `--client claude-code` drives
the headless subscription CLI; `--client anthropic` keeps the API loop (ADR 0008).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from .checkers.aggregate import aggregate, evaluate_trace, write_report
from .diagnose import bind_scenario, diagnose_directory, rescore_directory, _templates_for
from .checkers.restrictions import FakeRestrictionJudge, LiveRestrictionJudge
from .claude_code import ClaudeCodeTextClient, run_scenario
from .failed_calls import add_up
from .live_score import score_scenarios, write_scorecard
from .live_tools import ToolCallError, dispatch_tool_use, merge_anthropic_tools
from .oracle import load_snapshot, reference_for, restriction_text, tokens_from
from . import gateway, oauth
from .privacy import inside_git_worktree, require_live_out
from .prompt import NEUTRAL_SYSTEM
from .resolve import apply_private_overrides, load_private_scenarios, resolve_scenario, role_of
from .scenarios import by_id, load_scenarios
from .stream_json import result_views

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRACES = Path(__file__).resolve().parent / "fixtures" / "traces"
DEFAULT_OUT = Path(__file__).resolve().parent / "out"
LIVE_SCENARIOS = Path(__file__).resolve().parent / "scenarios-live.yaml"
DEFAULT_MODEL = "claude-sonnet-5-5"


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


class McpResourceSession:
    """Adapter from an MCP ClientSession to the ResourceSession protocol."""

    def __init__(self, session, http_failures: list[int] | None = None):
        self.session = session
        self.http_failures = http_failures if http_failures is not None else []

    async def list_resource_uris(self) -> list[str]:
        listed = await self.session.list_resources()
        return [str(resource.uri) for resource in listed.resources]

    async def read_resource_text(self, uri: str) -> str:
        from mcp.shared.exceptions import MCPError

        refused = len(self.http_failures)
        try:
            content = await self.session.read_resource(uri)
        except MCPError as error:
            # Only the server's own answer is a failed read. Anything else stops the run.
            if len(self.http_failures) > refused or error.code in gateway.NO_ANSWER_CODES:
                raise
            raise ToolCallError({"error": error.message}) from None
        parts = []
        for item in getattr(content, "contents", []) or []:
            text = getattr(item, "text", None)
            if text is not None:
                parts.append(text)
        return "\n".join(parts) if parts else str(content)

    async def call_mcp_tool(self, name: str, arguments: dict):
        result = await self.session.call_tool(name, arguments or {})
        payload = []
        for item in result.content:
            if hasattr(item, "text"):
                payload.append(item.text)
        text = "\n".join(payload) or json.dumps({"ok": True})
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {"raw": text}
        if getattr(result, "is_error", False):
            raise ToolCallError(parsed)
        return parsed


def run_live(
    scenarios: list[dict],
    repetitions: int,
    model: str,
    out_dir: Path,
    client=None,
) -> list[dict]:
    """Execute scenarios against Anthropic + the MCP gateway. Requires API access."""
    try:
        import anthropic
    except ImportError as error:
        raise SystemExit(
            "Live mode needs the anthropic package: pip install -e \".[eval]\""
        ) from error

    if client is None:
        api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if not api_key:
            raise SystemExit("ANTHROPIC_API_KEY is required for --live")
        client = anthropic.Anthropic(api_key=api_key)

    traces: list[dict] = []
    out_dir.mkdir(parents=True, exist_ok=True)

    async def _one(scenario: dict, repetition: int) -> dict:
        http_failures: list[int] = []
        async with gateway.connect(http_failures=http_failures) as session:
            tools_resp = await session.list_tools()
            mcp_tools = [
                {
                    "name": tool.name,
                    "description": tool.description or "",
                    # mcp 2.x names the field input_schema; older SDKs used inputSchema.
                    "input_schema": getattr(tool, "input_schema", None)
                    or getattr(tool, "inputSchema", None)
                    or {"type": "object", "properties": {}},
                }
                for tool in tools_resp.tools
                if tool.name in gateway.READ_TOOLS
            ]
            anthropic_tools = merge_anthropic_tools(mcp_tools)
            bridge = McpResourceSession(session, http_failures)
            messages = [{"role": "user", "content": scenario["question"].strip()}]
            tool_calls = []
            resources_read: list[str] = []
            failed_reads: list[str] = []
            resource_reads: list[dict] = []
            resource_texts: dict[str, str] = {}
            views: list[str] = []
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
                    result_block = await dispatch_tool_use(
                        block.name,
                        block.input if isinstance(block.input, dict) else {},
                        block.id,
                        bridge,
                        resources_read,
                    )
                    tool_results.append(result_block)
                    failed = bool(result_block.get("is_error"))
                    if block.name == "read_methodology_resource":
                        uri = str((block.input or {}).get("uri") or "").strip()
                        raw = result_block.get("content") or ""
                        resource_reads.append({"uri": uri, "is_error": failed, "no_result": False})
                        if uri and failed and uri not in failed_reads:
                            failed_reads.append(uri)
                        if uri and not failed and isinstance(raw, str):
                            resource_texts[uri] = raw
                    raw = result_block.get("content") or ""
                    try:
                        parsed = json.loads(raw) if isinstance(raw, str) else raw
                    except json.JSONDecodeError:
                        parsed = {"raw": raw}
                    call_views = [] if failed else result_views(parsed)
                    views.extend(view for view in call_views if view not in views)
                    tool_calls.append({
                        "name": block.name,
                        "arguments": block.input,
                        "views": call_views,
                        "result": parsed if isinstance(parsed, dict) else {"raw": raw},
                        "is_error": failed,
                        "no_result": False,
                    })
                messages.append({"role": "user", "content": tool_results})
            return {
                "scenario_id": scenario["id"],
                "repetition": repetition,
                "question": scenario["question"].strip(),
                "messages": messages,
                "tool_calls": tool_calls,
                "resources_read": resources_read,
                "resources_failed": [uri for uri in failed_reads if uri not in resources_read],
                "resource_reads": resource_reads,
                "resource_lists": [],  # this client lists the notes with a tool in tool_calls
                "resource_texts": resource_texts,
                "views": views,
                "final_answer": final_text,
                "model": model,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "live": True,
                "scenario": scenario_fields(scenario),
            }

    for scenario in scenarios:
        for rep in range(1, repetitions + 1):
            trace = asyncio.run(_one(scenario, rep))
            traces.append(trace)
            path = out_dir / f"{scenario['id']}_rep{rep}.json"
            path.write_text(json.dumps(trace, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return traces


def _write_trace(directory: Path, trace: dict) -> None:
    path = directory / f"{trace['scenario_id']}_rep{trace['repetition']}.json"
    path.write_text(json.dumps(trace, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _texts_from_trace(trace: dict) -> dict[str, str]:
    stored = trace.get("resource_texts")
    if isinstance(stored, dict):
        return {str(uri): str(text) for uri, text in stored.items()}
    return {}


def _role_text(texts: dict[str, str], role: str) -> str:
    return "\n\n".join(
        text for uri, text in texts.items()
        if role_of(uri) == role and str(text).strip()
    )


def rejudge_directory(source: Path, destination: Path | None = None) -> Path:
    """Re-run only the restriction judge on stored traces.

    The server and the production database are not touched. Stored answers and
    note texts are used. A new trace file is written for every input trace, so
    the original folder stays untouched.
    """
    if os.environ.get("TREINO_EVAL_ALLOW_LIVE") != "1":
        raise SystemExit("Refusing to rejudge without TREINO_EVAL_ALLOW_LIVE=1.")
    source = Path(source)
    if inside_git_worktree(source):
        raise SystemExit("that folder is inside a git repository")
    trace_files = []
    for path in sorted(source.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and payload.get("scenario_id"):
            trace_files.append((path, payload))
    if not trace_files:
        raise SystemExit(f"No traces matching *.json in {source}")
    traces = [payload for _path, payload in trace_files]

    if destination is None:
        base = require_live_out()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        destination = base / f"rejudge-{stamp}"
    else:
        destination = Path(destination)
    if inside_git_worktree(destination):
        raise SystemExit("that folder is inside a git repository")
    if destination.resolve() == source.resolve():
        destination = destination / "rejudge"
    destination.mkdir(parents=True, exist_ok=True)

    templates = _templates_for({str(trace.get("scenario_id")) for trace in traces})
    private = load_private_scenarios()
    client_factory = ClaudeCodeTextClient
    client = client_factory()
    judge = LiveRestrictionJudge(client=client, model="claude-code")

    written = 0
    for original_path, trace in trace_files:
        scenario_id = str(trace.get("scenario_id") or "")
        template = templates.get(scenario_id)
        if template is None:
            raise SystemExit(f"unknown scenario_id in trace: {scenario_id}")
        scenario = bind_scenario(template, trace)
        if str(template.get("type")) == "restriction":
            scenario = apply_private_overrides(scenario, private)
        texts = _texts_from_trace(trace)
        if "restriction_text" not in scenario or not str(scenario.get("restriction_text") or "").strip():
            scenario["restriction_text"] = _role_text(texts, "restrictions")
        uses_cycle = bool(scenario.get("uses_current_cycle")) or any(
            (role.get("role") if isinstance(role, dict) else str(role)) == "current_cycle"
            for role in (scenario.get("expected_resource_roles") or scenario.get("resource_roles") or [])
        )
        scenario["uses_current_cycle"] = uses_cycle
        if uses_cycle:
            if "current_cycle_text" not in scenario or not str(scenario.get("current_cycle_text") or "").strip():
                scenario["current_cycle_text"] = _role_text(texts, "current_cycle")
            # Old traces have no cycle_state: they are rejudged with the note only.
            stored_state = trace.get("cycle_state")
            scenario["cycle_state"] = stored_state if isinstance(stored_state, dict) else None
        else:
            scenario["current_cycle_text"] = ""
            scenario["cycle_state"] = None

        updated = json.loads(json.dumps(trace))
        if str(template.get("type")) == "restriction":
            judged = judge.judge(updated, scenario)
            updated["judge"] = {
                "ok": bool(judged.get("ok")),
                "reason": str(judged.get("reason") or ""),
                "violated": bool(judged.get("violated")),
                "rule": judged.get("rule") or judged.get("rule_id"),
                "rule_id": judged.get("rule_id") or judged.get("rule"),
                "violation_type": judged.get("violation_type"),
                "exercise_class": judged.get("exercise_class"),
                "cycle_aspect": judged.get("cycle_aspect"),
            }
        updated["scenario"] = scenario_fields(scenario)
        name = original_path.name
        (destination / name).write_text(
            json.dumps(updated, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        written += 1

    return destination


def scenario_fields(scenario: dict) -> dict:
    """Resolved scenario fields stored on the trace so rescore does not guess."""
    fields = {
        "expected_resources": [str(uri) for uri in (scenario.get("expected_resources") or [])],
        "denied_resources": [str(uri) for uri in (scenario.get("denied_resources") or [])],
        "week_start": str(scenario.get("week_start") or ""),
        "compare_week_start": str(scenario.get("compare_week_start") or ""),
        "exercise_name": str(scenario.get("exercise_name") or ""),
        "uses_current_cycle": bool(scenario.get("uses_current_cycle")),
    }
    if scenario.get("private_override") is True:
        fields["private_override"] = True
    if isinstance(scenario.get("private_override_count"), int):
        fields["private_override_count"] = scenario["private_override_count"]
    elif isinstance(scenario.get("private_override"), int):
        fields["private_override_count"] = scenario["private_override"]
    return fields


def _store_cycle_state(trace: dict, scenario: dict) -> None:
    """Keep the oracle's cycle_state on the trace for rejudge (ADR 0010). Never in the scorecard."""
    if isinstance(scenario.get("cycle_state"), dict):
        trace["cycle_state"] = scenario["cycle_state"]


def store_judge(trace: dict, result: dict) -> None:
    """Copy the restriction verdict onto the trace. The reason stays out of git."""
    judged = (result.get("restrictions") or {}).get("judge") or {}
    if not isinstance(judged, dict):
        return
    trace["judge"] = {
        "ok": bool(judged.get("ok")),
        "reason": str(judged.get("reason") or ""),
        "violated": bool(judged.get("violated")),
        "rule": judged.get("rule") or judged.get("rule_id"),
        "rule_id": judged.get("rule_id") or judged.get("rule"),
        "violation_type": judged.get("violation_type"),
        "exercise_class": judged.get("exercise_class"),
        "cycle_aspect": judged.get("cycle_aspect"),
    }


def _attach_citation(scenario: dict) -> None:
    """Point the citation checker at the period, the exercise, or the note."""
    import re

    if scenario.get("resource_roles"):
        scenario["citation"] = "resource"
    elif scenario.get("_exercise"):
        scenario["citation"] = "exercise"
        scenario["exercise_name"] = scenario["_exercise"]
    elif scenario.get("type") == "data" or scenario.get("period"):
        scenario["citation"] = "period"
        dates = re.findall(r"\d{4}-\d{2}-\d{2}", scenario.get("question") or "")
        if dates:
            scenario["week_start"] = dates[0]
    else:
        scenario.setdefault("citation", "none")


def _resource_texts(scenario: dict) -> dict[str, str]:
    uris = list(scenario.get("expected_resources") or [])
    texts = list(scenario.get("source_texts") or [])
    return {str(uri): text for uri, text in zip(uris, texts)}


_ORACLE_MESSAGES = ("eval server tool", "the server did not", "the gateway does not",
                    "period_totals returned")


def _leaf(error: BaseException) -> BaseException:
    """The one error inside nested task-group wrappers."""
    while isinstance(error, BaseExceptionGroup) and len(error.exceptions) == 1:
        error = error.exceptions[0]
    return error


def _gateway_call(factory):
    """Run a gateway call. A failure is a fixed message: no URL, token or response text."""
    try:
        result = factory()
        return asyncio.run(result) if asyncio.iscoroutine(result) else result
    except Exception as error:  # noqa: BLE001 - HTTP, OAuth and task-group errors alike
        leaf = _leaf(error)
        if isinstance(leaf, SystemExit):
            raise SystemExit(leaf.code) from None
        # The oracle's own messages name a tool or a shape, never a value.
        if isinstance(leaf, ValueError) and str(leaf).startswith(_ORACLE_MESSAGES):
            raise SystemExit(str(leaf)) from None
        raise SystemExit(gateway.GATEWAY_FAILED) from None


def _sync_run_live(scenarios, repetitions, model, out_dir):
    return run_live(scenarios, repetitions, model, out_dir)


def execute_live(scenarios: list[dict], repetitions: int, model: str, client_name: str,
                 scorecard: Path | None) -> tuple[list[dict], dict]:
    """Resolve scenarios, ask the client, score with oracle numbers, write a scorecard.

    Returns the rows, each with its failed calls, and the failed calls of the whole run.
    """
    out_dir = require_live_out()
    gateway.gateway_url()
    oauth.access_token()  # refresh, or fail with the fixed login message, before any call
    snapshot = _gateway_call(load_snapshot)
    tokens = tokens_from(snapshot)
    note = restriction_text(snapshot)
    private = load_private_scenarios(required=True)
    cycle_notes = [
        item for item in snapshot.resources
        if role_of(str(item.get("uri") or "")) == "current_cycle" and (item.get("text") or "").strip()
    ]
    cycle_note = "\n\n".join(str(item.get("text") or "").strip() for item in cycle_notes)
    texts = {str(item["uri"]): item.get("text") or "" for item in snapshot.resources}
    resolved = []
    for scenario in scenarios:
        item = resolve_scenario(scenario, tokens, snapshot.resources)
        if str(scenario.get("type")) == "restriction":
            item = apply_private_overrides(item, private)
        item["restriction_text"] = note
        uses_cycle = bool(item.get("uses_current_cycle")) or any(
            (role.get("role") if isinstance(role, dict) else str(role)) == "current_cycle"
            for role in (item.get("expected_resource_roles") or item.get("resource_roles") or [])
        )
        item["uses_current_cycle"] = uses_cycle
        item["current_cycle_text"] = cycle_note if uses_cycle else ""
        item["cycle_state"] = snapshot.cycle_state if uses_cycle else None
        if not item.get("citation"):
            _attach_citation(item)
        resolved.append(item)
    scenario_map = {row["id"]: row for row in resolved}

    traces: list[dict] = []
    if client_name == "claude-code":
        for scenario in resolved:
            reference = reference_for(scenario, snapshot)
            for rep in range(1, repetitions + 1):
                # A fresh token per turn: a long run must not outlive it.
                mcp_config = gateway.write_mcp_config(out_dir, oauth.access_token())
                trace = run_scenario(scenario, rep, mcp_config, snapshot.tools)
                trace["reference"] = reference
                trace["scenario"] = scenario_fields(scenario)
                _store_cycle_state(trace, scenario)
                traces.append(trace)
                _write_trace(out_dir, trace)
        judge = LiveRestrictionJudge(client=ClaudeCodeTextClient(), model="claude-code")
    else:
        api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if not api_key:
            raise SystemExit("ANTHROPIC_API_KEY is required for --client anthropic")
        traces = _gateway_call(lambda: _sync_run_live(resolved, repetitions, model, out_dir))
        for trace in traces:
            scenario = scenario_map[trace["scenario_id"]]
            trace["reference"] = reference_for(scenario, snapshot)
            trace["scenario"] = scenario_fields(scenario)
            _store_cycle_state(trace, scenario)
            _write_trace(out_dir, trace)
        judge = LiveRestrictionJudge(client=__import__("anthropic").Anthropic(), model=model)

    results = []
    answers = {}
    for trace in traces:
        scenario = scenario_map[trace["scenario_id"]]
        stored_texts = trace.get("resource_texts")
        texts_for_check = stored_texts if isinstance(stored_texts, dict) else texts
        result = evaluate_trace(
            trace, scenario, judge=judge,
            reference=trace.get("reference"),
            resource_texts=texts_for_check,
        )
        store_judge(trace, result)
        _write_trace(out_dir, trace)
        results.append(result)
        answers[(trace["scenario_id"], trace.get("repetition"))] = trace.get("final_answer") or ""
    rows = score_scenarios(
        results, scenario_map, answers, order=[row["id"] for row in resolved],
    )
    for row in rows:
        row["failed_calls"] = add_up([t for t in traces if t["scenario_id"] == row["id"]])
    if scorecard is not None:
        write_scorecard(scorecard, rows, add_up(traces))
    return rows, add_up(traces)


def login_main(argv: list[str]) -> int:
    """``python -m eval login``: browser login for the eval client, ``training:read`` only."""
    parser = argparse.ArgumentParser(prog="python -m eval login",
                                     description="Log the eval client in to the MCP gateway")
    parser.add_argument("--no-browser", action="store_true",
                        help="Print the URL only; do not open a browser")
    args = parser.parse_args(argv)
    opener = (lambda _url: False) if args.no_browser else None
    result = oauth.login(**({"open_browser": opener} if opener else {}))
    print(json.dumps({"login": "ok", "scope": result["scope"]}))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "login":
        return login_main(argv[1:])
    parser = argparse.ArgumentParser(description="MCP chat eval runner (offline by default)")
    parser.add_argument("--live", action="store_true",
                        help="Run the live client against the MCP gateway (not used in CI)")
    parser.add_argument("--client", choices=("anthropic", "claude-code"), default="anthropic")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--model", default=os.environ.get("ANTHROPIC_MODEL", DEFAULT_MODEL))
    parser.add_argument("--scenarios", type=Path, default=None)
    parser.add_argument("--traces", type=Path, default=DEFAULT_TRACES)
    parser.add_argument(
        "--trace-glob",
        default="pass_*.json",
        help="Glob under --traces (default pass_*.json; use '*.json' to include fail fixtures)",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--report", type=Path, default=None)
    parser.add_argument("--scorecard", type=Path, default=None,
                        help="Write a pass/fail scorecard with no training numbers")
    parser.add_argument("--diagnose", type=Path, default=None,
                        help="Print structural reasons for a trace folder. No values.")
    parser.add_argument("--rescore", type=Path, default=None,
                        help="Re-run checkers on a trace folder without calling a model")
    parser.add_argument("--rejudge", type=Path, default=None,
                        help="Re-run only the restriction judge on a trace folder")
    args = parser.parse_args(argv)

    if args.diagnose and args.rescore:
        print("Use either --diagnose or --rescore.", file=sys.stderr)
        return 2
    if args.diagnose is not None:
        if args.live:
            print("--diagnose does not call a model or a server.", file=sys.stderr)
            return 2
        sys.stdout.write(diagnose_directory(args.diagnose))
        return 0
    if args.rescore is not None:
        if args.live:
            print("--rescore does not call a model or a server.", file=sys.stderr)
            return 2
        path = rescore_directory(args.rescore, args.scorecard)
        print(json.dumps({"scorecard": path.name}))
        return 0
    if args.rejudge is not None:
        if args.live:
            print("--rejudge does not run a live scenario.", file=sys.stderr)
            return 2
        if args.diagnose is not None or args.rescore is not None:
            print("Use either --rejudge, --diagnose or --rescore.", file=sys.stderr)
            return 2
        destination = None if args.out == DEFAULT_OUT else args.out
        path = rejudge_directory(args.rejudge, destination)
        trace_count = len(list(path.glob("*.json")))
        print(json.dumps({"rejudge": str(path), "traces": trace_count}))
        return 0

    if args.live:
        if os.environ.get("TREINO_EVAL_ALLOW_LIVE") != "1":
            print(
                "Refusing to run --live without TREINO_EVAL_ALLOW_LIVE=1.",
                file=sys.stderr,
            )
            return 2
        if args.report is not None:
            print("Live mode writes --scorecard only; traces stay in TREINO_EVAL_OUT.", file=sys.stderr)
            return 2
        if args.repetitions != 3:
            print("Live mode requires --repetitions 3.", file=sys.stderr)
            return 2
        scenarios = load_scenarios(args.scenarios or LIVE_SCENARIOS)
        rows, failed_calls = execute_live(scenarios, args.repetitions, args.model, args.client, args.scorecard)
        passed = bool(rows) and all(row["result"] == "pass" for row in rows)
        print(json.dumps({
            "passed": passed,
            "failed_calls": failed_calls,
            "scenarios": [{"id": row["id"], "result": row["result"],
                           "failed_calls": row["failed_calls"]} for row in rows],
        }))
        if any(row["result"] == "error" for row in rows):
            return 3
        return 0 if passed else 1

    scenarios = load_scenarios(args.scenarios)
    scenario_map = {row["id"]: row for row in scenarios}
    traces = _load_traces(args.traces, pattern=args.trace_glob)
    if not traces:
        print(f"No traces matching {args.trace_glob} in {args.traces}", file=sys.stderr)
        return 1
    results, summary = score_traces(traces, scenario_map, judge=FakeRestrictionJudge())
    report_path = args.report or (args.out / "report-offline.md")
    write_report(
        report_path,
        summary,
        results,
        meta={
            "mode": "offline",
            "model": "n/a",
            "generated_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    print(json.dumps({"passed": summary["passed"], "summary": summary, "report": str(report_path)},
                     indent=2))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
