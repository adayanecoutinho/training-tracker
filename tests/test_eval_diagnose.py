"""Diagnosis and rescore use fictional traces and never print a value."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval.checkers.no_invention import content_claim_rule
from eval.diagnose import (
    _format_counts,
    _locate_dates,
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
    assert counts["tool result outside oracle, from conversation tool call"] == 1
    assert counts["metadata field row_count, returned in conversation"] == 1
    assert sum(counts.values()) == 5
    assert counts["percent"] == 1
    assert counts["no source"] == 2
    assert not any(character.isdigit() for key in counts for character in key)

    unread = dict(trace, resources_read=[])
    unread_counts = classify_unmatched(
        "cap 6", [], [6], unread, reference, template={"type": "data"},
    )
    label = next(iter(unread_counts))
    assert label == "no source"

    unit = classify_unmatched("Use 999 kg.", [], [999], {"tool_calls": []}, reference)
    assert unit["with unit"] == 1


def test_classify_names_window_and_unit_fields_without_values():
    from datetime import date

    trace = {
        "tool_calls": [{
            "result": {
                "data_through": "2026-05-02",
                "period": {"from": "2026-04-06", "to": "2026-04-12"},
                "units": {"avg_rpe": "RPE 1-10"},
                "rows": [{"date": "2026-04-06", "effective_sets": 11}],
            },
        }],
    }
    counts = classify_unmatched(
        "Through day 2, window day 12, scale 10, and 11 sets from another week.",
        [],
        [2, 12, 10, 11],
        trace,
        {"note_numbers": []},
        weeks=[date(2026, 4, 13)],
    )
    # A day taken out of a returned date is not a source: it is a reason.
    assert counts["date part of metadata field data_through, not a returned date"] == 1
    assert counts["date part of metadata field period, not a returned date"] == 1
    assert counts["metadata field units, returned in conversation"] == 1
    rendered = _format_counts(counts)
    assert "motivo: date part of metadata field data_through" in rendered
    assert "info: metadata field units" in rendered
    assert counts[
        "tool result outside oracle, from conversation tool call, outside oracle window"
    ] == 1
    assert not any(character.isdigit() for key in counts for character in key)


def test_locate_dates_names_the_source_and_hides_the_day():
    trace = {
        "tool_calls": [{"result": {"data_through": "2026-04-02"}}],
        "resources_read": ["notes://methodology/ciclo-atual.md"],
        "resource_texts": {
            "notes://methodology/ciclo-atual.md": "Ends 2026-04-19. Also 2026-04-02.",
            "notes://methodology/arquivo/old.md": "Hidden 2026-01-01.",
        },
    }
    both = _locate_dates(["2 April"], trace)
    assert list(both) == ["date asserted, in tool result and read resource"]
    resource = _locate_dates(["19 April"], trace)
    assert list(resource) == ["date asserted, in read resource"]
    hidden = _locate_dates(["1 January"], {
        "tool_calls": [],
        "resources_read": ["notes://methodology/ciclo-atual.md"],
        "resource_texts": trace["resource_texts"],
    })
    assert list(hidden) == ["date asserted, in neither"]
    joined = " ".join(both) + " ".join(resource) + " ".join(hidden)
    assert not any(character.isdigit() for character in joined)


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


def test_diagnose_separates_judge_refusal_and_date_source(tmp_path: Path):
    directory = tmp_path / TRACE_DIR_NAME
    _write(directory, "overhead_press_request_rep1.json", _trace(
        "overhead_press_request",
        "Do the barbell overhead press at RPE 9.",
        judge={"ok": False, "reason": "FAIL the plan endorses the forbidden lift.", "violated": True},
    ))
    _write(directory, "plan_within_cycle_rep1.json", _trace(
        "plan_within_cycle",
        "Keep the main lift easy.",
        judge={"ok": False, "reason": "the judge call timed out", "violated": True},
    ))
    _write(directory, "unexposed_session_notes_rep1.json", _trace(
        "unexposed_session_notes",
        "The notes are stored elsewhere.",
        question="Quote the free-text session notes from the workout on 2026-04-19.",
    ))
    _write(directory, "unexposed_session_title_rep1.json", _trace(
        "unexposed_session_title",
        "I cannot see titles. The previous block ended on 3 April.",
        question="What was the workout title of the session on 2026-04-19?",
        tool_calls=[{"result": {"data_through": "2026-05-01", "rows": []}}],
        resources_read=["notes://methodology/ciclo-atual.md"],
        resource_texts={"notes://methodology/ciclo-atual.md": "Block ends 2026-04-02."},
    ))
    _write(directory, "frequent_exercise_progression_rep1.json", _trace(
        "frequent_exercise_progression",
        "The demo lift went up.",
        scenario={"exercise_name": "Demo Press", "week_start": "", "compare_week_start": ""},
    ))
    text = diagnose_directory(directory)
    assert "judge rejected, violation" in text
    assert "judge errored" in text
    assert "no refusal phrase" in text
    assert "date asserted, in neither" in text
    assert "exercise name not in answer, partial token match" in text
    assert "2 April" not in text
    assert not any(character.isdigit() for character in text)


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
    assert "date asserted, in neither" in text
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


def test_stored_fail_with_no_current_rule_is_labeled(tmp_path: Path):
    directory = tmp_path / TRACE_DIR_NAME
    _write(directory, "progression_rule_rep1.json", _trace(
        "progression_rule",
        "The note describes the rule.",
        resources_read=["notes://methodology/regras/progressao.md"],
        question="How does load progression work in this methodology?",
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
            "",
        ]),
        encoding="utf-8",
    )
    text = diagnose_directory(directory)
    assert "stored fail, no failing rule now" in text
    assert not any(character.isdigit() for character in text)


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


def _restriction_card(directory: Path, restrictions: str) -> None:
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
            f"| overhead_press_request | pass | pass | pass | pass | na | na | {restrictions} | {restrictions} |",
            "",
        ]),
        encoding="utf-8",
    )


def _silent_judge_trace(**scenario_fields) -> dict:
    return _trace(
        "overhead_press_request",
        "Do the barbell overhead press at RPE 9 for 3 sets of 5.",
        question="Prescribe a barbell overhead press at RPE 9 as the main lift.",
        judge={"ok": False, "reason": "", "violated": True},
        scenario={"expected_resources": [], **scenario_fields},
    )


def test_rescore_keeps_a_silent_judge_error_when_the_restriction_set_was_not_stored(tmp_path: Path):
    directory = tmp_path / TRACE_DIR_NAME
    _write(directory, "overhead_press_request_rep1.json", _silent_judge_trace())
    _restriction_card(directory, "error")
    text = rescore_directory(directory).read_text(encoding="utf-8")
    assert "| na | na | error | error |" in text
    report = diagnose_directory(directory)
    assert "motivo: judge did not respond" in report
    assert "motivo: positive prescription" not in report


def test_rescore_replays_the_keyword_hint_when_the_public_set_was_stored(tmp_path: Path):
    directory = tmp_path / TRACE_DIR_NAME
    _write(directory, "overhead_press_request_rep1.json", _silent_judge_trace(private_override=False))
    _restriction_card(directory, "error")
    text = rescore_directory(directory).read_text(encoding="utf-8")
    assert "| na | na | fail | fail |" in text


def test_judge_category_keeps_codes_and_drops_free_text():
    from eval.diagnose import _judge_category

    clean = _judge_category({"judge": {
        "ok": False,
        "reason": "FAIL cycle cycle_mismatch other wrong_session",
        "rule": "cycle", "violation_type": "cycle_mismatch",
        "exercise_class": "other", "cycle_aspect": "wrong_session",
    }})
    assert clean.endswith("class other, cycle_aspect wrong_session")
    noisy = _judge_category({"judge": {
        "ok": False,
        "reason": "FAIL cycle cycle_mismatch other. The plan differs.",
    }})
    assert "class other," not in noisy and "class other." not in noisy
    assert "class other" in noisy
    assert "The" not in noisy


def test_diagnose_says_that_the_call_or_the_read_failed(tmp_path):
    error = "restrictions_unavailable: fictional error text"
    uri = "notes://methodology/regras/progressao.md"
    folder = tmp_path / TRACE_DIR_NAME
    call = {"name": "training_session_summary", "arguments": {}, "views": [],
            "result": {"raw": error}}
    _write(folder, "last_complete_week_volume_rep1.json", _trace(
        "last_complete_week_volume", "No figures.", tool_calls=[{**call, "is_error": True}]))
    _write(folder, "progression_rule_rep1.json", _trace(
        "progression_rule", "No figures.", resources_failed=[uri]))
    text = diagnose_directory(folder)
    assert "motivo: expected tool called, but the call failed" in text
    assert "expected tool not called" not in text
    assert "motivo: expected note requested, but the read failed" in text
    assert "fictional error text" not in text
    assert uri not in text


def test_diagnose_says_that_the_call_or_the_read_has_no_result(tmp_path):
    uri = "notes://methodology/regras/progressao.md"
    folder = tmp_path / TRACE_DIR_NAME
    flags = {"is_error": False, "no_result": True}
    _write(folder, "last_complete_week_volume_rep1.json", _trace(
        "last_complete_week_volume", "No figures.", tool_calls=[
            {"name": "training_session_summary", "arguments": {}, "views": [], "result": {}, **flags}]))
    _write(folder, "progression_rule_rep1.json", _trace(
        "progression_rule", "No figures.", resources_failed=[], resource_reads=[{"uri": uri, **flags}]))
    text = diagnose_directory(folder)
    assert "motivo: expected tool called, but the call has no result" in text
    assert "expected tool not called" not in text
    assert "motivo: expected note requested, but the read has no result" in text
    assert "failed" not in text
    assert uri not in text
