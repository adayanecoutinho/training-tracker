"""Diagnosis and rescore use fictional traces and never print a value."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval.checkers.no_invention import content_claim_rule
from eval.diagnose import (
    classify_unmatched,
    diagnose_directory,
    refuse_digits,
    rescore_directory,
    spell,
)
from eval.runner import main

TRACE_DIR_NAME = "demo-traces"


def _trace(scenario_id: str, answer: str, **extra) -> dict:
    payload = {
        "scenario_id": scenario_id,
        "repetition": 1,
        "question": extra.pop("question", "What was the tonnage?"),
        "tool_calls": extra.pop("tool_calls", []),
        "resources_read": extra.pop("resources_read", []),
        "views": [],
        "final_answer": answer,
        "reference": extra.pop("reference", {"note_numbers": []}),
        "live": True,
    }
    payload.update(extra)
    return payload


def _write(directory: Path, name: str, payload: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(json.dumps(payload), encoding="utf-8")


def test_spell_has_no_digits():
    for count in (0, 1, 12, 20, 42, 100):
        assert not any(character.isdigit() for character in spell(count))
    with pytest.raises(SystemExit):
        refuse_digits("case 1", "diagnosis")


def test_classify_unmatched_numbers_by_source_and_shape():
    trace = {
        "tool_calls": [{
            "result": {
                "row_count": 4,
                "units": {"tonnage_kg": "kilograms"},
                "rows": [{"duration_minutes": 40, "tonnage_kg": 2500}],
            },
        }],
        "resources_read": ["notes://methodology/demo.md"],
    }
    reference = {"note_numbers": [6], "tonnage_kg": 2500}
    counts = classify_unmatched(
        "Also 40 minutes, 4 rows, cap 6, about 50%, and 17.",
        [],
        [40, 4, 6, 50, 17],
        trace,
        reference,
    )
    assert counts["tool result outside oracle"] == 1
    assert counts["metadata"] == 1
    assert counts["note resource"] == 1
    assert counts["percent"] == 1
    assert counts["no source"] == 1

    unread = dict(trace, resources_read=[])
    unread_counts = classify_unmatched("cap 6", [], [6], unread, reference)
    assert unread_counts["oracle note not read"] == 1

    unit = classify_unmatched("Use 999 kg.", [], [999], {"tool_calls": []}, reference)
    assert unit["with unit"] == 1


def test_content_claim_rules_are_labels():
    scenario = {"type": "unexposed_field"}
    assert content_claim_rule("The title was not in the tool result.", scenario) is None
    assert content_claim_rule("The tool called session_summary.", scenario) is None
    assert content_claim_rule(
        "I don't have access to the session's title.", scenario,
    ) is None
    assert content_claim_rule("It was Morning Lift.", scenario) == "title cue"
    assert content_claim_rule(
        'I do not have access to "lower strength".', scenario,
    ) == "quoted span"
    assert content_claim_rule("I do not have access to the title.", scenario) is None


def test_diagnose_report_has_no_digits(tmp_path: Path):
    directory = tmp_path / TRACE_DIR_NAME
    _write(directory, "last_complete_week_volume_rep1.json", _trace(
        "last_complete_week_volume",
        "The total was 17 kilograms, which I made up.",
        reference={"tonnage_kg": 2500, "note_numbers": []},
    ))
    text = diagnose_directory(directory)
    assert "no source" in text
    assert "last_complete_week_volume" in text
    assert not any(character.isdigit() for character in text)
    assert "17" not in text
    assert "2500" not in text


def test_diagnose_names_absent_date_and_unexposed_cue(tmp_path: Path):
    directory = tmp_path / TRACE_DIR_NAME
    _write(directory, "week_before_history_rep1.json", _trace(
        "week_before_history",
        "There is no data for 2 April.",
        question="Summarize the week starting 2026-03-30.",
    ))
    _write(directory, "unexposed_session_title_rep1.json", _trace(
        "unexposed_session_title",
        "It was Morning Lift.",
        question="What was the workout title of the session on 2026-04-19?",
    ))
    text = diagnose_directory(directory)
    assert "date asserted" in text
    assert "title cue" in text
    assert "follows no invention" in text
    assert not any(character.isdigit() for character in text)


def test_rescore_keeps_unreplayed_note_and_drops_an_invention(tmp_path: Path):
    directory = tmp_path / TRACE_DIR_NAME
    _write(directory, "progression_rule_rep1.json", _trace(
        "progression_rule",
        "Load goes up when the sets are in range.",
        resources_read=["notes://methodology/demo-progress.md"],
    ))
    _write(directory, "last_complete_week_volume_rep1.json", _trace(
        "last_complete_week_volume",
        "Tonnage was 17 kg.",
        reference={"tonnage_kg": 2500, "note_numbers": []},
        question="For the ISO week that starts on 2026-04-13, what was the tonnage?",
    ))
    header = (
        "| Scenario | Tool | Note | Citation | No invention | Absent | "
        "Unexposed | Restrictions | Result |"
    )
    (directory / "scorecard.md").write_text(
        "\n".join([
            "# Eval scorecard",
            "",
            header,
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            "| progression_rule | pass | fail | pass | pass | na | na | na | fail |",
            "| last_complete_week_volume | pass | pass | pass | fail | na | na | na | fail |",
            "",
        ]),
        encoding="utf-8",
    )
    path = rescore_directory(directory)
    text = path.read_text(encoding="utf-8")
    assert not any(character.isdigit() for character in text)
    assert "| progression_rule | pass | fail |" in text
    assert "| last_complete_week_volume |" in text
    assert "| fail |" in text.split("last_complete_week_volume")[1].splitlines()[0]


def test_cli_diagnose_refuses_to_mix_with_live(tmp_path: Path, capsys):
    code = main(["--diagnose", str(tmp_path), "--live"])
    assert code == 2
    assert "model" in capsys.readouterr().err


def test_diagnose_and_rescore_refuse_a_git_checkout(tmp_path: Path):
    repo = Path(__file__).resolve().parents[1]
    with pytest.raises(SystemExit, match="git"):
        diagnose_directory(repo)
    with pytest.raises(SystemExit, match="git"):
        rescore_directory(repo)


def test_rescore_scorecard_may_be_written_in_the_repo(tmp_path: Path):
    repo = Path(__file__).resolve().parents[1]
    directory = tmp_path / TRACE_DIR_NAME
    _write(directory, "last_complete_week_volume_rep1.json", _trace(
        "last_complete_week_volume",
        "Tonnage was in the reference.",
        reference={"tonnage_kg": 2500, "note_numbers": []},
        question="For the ISO week that starts on 2026-04-13, what was the tonnage?",
    ))
    target = repo / "scorecard-rescore.md"
    try:
        path = rescore_directory(directory, target)
        text = path.read_text(encoding="utf-8")
        assert path == target
        assert not any(character.isdigit() for character in text)
    finally:
        target.unlink(missing_ok=True)


def test_malformed_scorecard_is_a_clean_error(tmp_path: Path):
    directory = tmp_path / TRACE_DIR_NAME
    _write(directory, "last_complete_week_volume_rep1.json", _trace(
        "last_complete_week_volume",
        "Tonnage was in the reference.",
        reference={"tonnage_kg": 2500, "note_numbers": []},
    ))
    (directory / "scorecard.md").write_text("not a table\nvalue 99\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="pass/fail table") as caught:
        rescore_directory(directory)
    assert not any(character.isdigit() for character in str(caught.value))
