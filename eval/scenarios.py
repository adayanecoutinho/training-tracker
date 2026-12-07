"""Load YAML scenarios for the MCP chat eval."""

from __future__ import annotations

from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).with_name("scenarios.yaml")


def load_scenarios(path: Path | None = None) -> list[dict]:
    data = yaml.safe_load((path or DEFAULT_PATH).read_text(encoding="utf-8"))
    scenarios = list(data.get("scenarios") or [])
    ids = [row["id"] for row in scenarios]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate scenario id in {path or DEFAULT_PATH}")
    return scenarios


def by_id(scenarios: list[dict] | None = None) -> dict[str, dict]:
    scenarios = scenarios if scenarios is not None else load_scenarios()
    return {row["id"]: row for row in scenarios}
