"""What the no-invention and citation checkers accept, and the near miss of each case.

Every exercise, note, date and number here is fictional. Each accepted case has a
twin that looks the same and is wrong.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval.checkers.citation import check_citation
from eval.checkers.no_invention import check_no_invention
from eval.diagnose import bind_scenario, diagnose_directory, rescore_directory
from eval.resolve import resolve_resources
from eval.scenarios import load_scenarios

LIVE = Path(__file__).resolve().parents[1] / "eval" / "scenarios-live.yaml"
WEEK, SUNDAY = "2031-03-03", "2031-03-09"
BEFORE, BEFORE_SUNDAY = "2031-02-24", "2031-03-02"
LIFT = "Bench Press (Barbell)"


def _summary(first: str, last: str, days: list[str], **extra) -> dict:
    rows = [{"date": day, "source": "hevy", "duration_minutes": 71.3, "effective_sets": 33,
             "tonnage_kg": 5151.5, "avg_rpe": 7.4} for day in days]
    return {"name": "training_session_summary", "arguments": {}, "result": {
        "view": "v_session_summary", "period": {"from": first, "to": last}, "data_through": "2031-03-07",
        "row_count": len(rows), "truncated": False, "rows": rows, **extra}}


def _progression(days: list[str], reps: int = 6, name: str = LIFT) -> dict:
    rows = [{"date": day, "canonical_name": name, "best_weight_kg": 47.5, "best_reps": reps,
             "best_e1rm": 57.0, "max_weight_kg": 47.5, "reps_at_max_weight": reps} for day in days]
    return {"name": "training_exercise_progression", "arguments": {}, "result": {
        "view": "v_exercise_progression", "period": {"from": "2029-01-01", "to": None},
        "data_through": "2031-03-07", "row_count": len(rows), "truncated": False, "rows": rows}}


def _totals(first: str, last: str, exercises: dict[str, tuple], cardio=(), truncated=False) -> dict:
    return {"name": "training_period_totals", "arguments": {}, "result": {
        "views": ["v_daily_exercise_volume", "v_daily_cardio_by_sport"],
        "period": {"from": first, "to": last},
        "truncated": {"exercises": truncated, "muscles": False, "cardio": False},
        "exercises": [
            {"canonical_name": name, "effective_sets": sets, "sessions": 1.0, "effective_tonnage_kg": kg}
            for name, (sets, kg) in exercises.items()
        ],
        "muscles": [], "cardio": list(cardio)}}


def _check(answer: str, calls=(), question="How did training go?", kind="data", **scenario) -> dict:
    trace = {"scenario_id": "x", "question": question, "final_answer": answer,
             "tool_calls": list(calls), "resources_read": scenario.pop("read", [])}
    return check_no_invention(trace, {"type": kind, "question": question, **scenario}, {"note_numbers": []})


# --- 1. Partial dates ---------------------------------------------------------

TRAINED = [_summary(BEFORE, SUNDAY, ["2031-02-25", "2031-03-04", "2031-03-07"])]


@pytest.mark.parametrize("answer", [
    "Nothing is recorded for 03-08 or 03-09.",
    "Weeks: 02-24 → 03-02 and 2031-03-03 → 03-09.",
    "Nothing from Saturday 8 or Sunday 9 is included.",
    "Nada de sábado 8 ou domingo 9.",
    "You trained on March 4 and 7.",
    "You trained on 4 and 7 March.",
    "Treinos em 4 e 7 de março.",
])
def test_partial_date_in_the_week_or_returned_has_a_source(answer):
    result = _check(answer, TRAINED, week_start=WEEK, compare_week_start=BEFORE)
    assert result["ok"], result["invented_numbers"]


@pytest.mark.parametrize("answer", [
    "Nothing is recorded for 03-19.",
    "Week: 2031-03-03 → 03-19.",
    "Nothing from Saturday 9 is included.",  # the 9th is a Sunday
    "Nothing from Friday 21 is included.",
    "You trained on March 4 and 17.",
    "You trained on 4, 7 and 17 March.",
    "You trained on March 17 and 4.",
    "Week: 2031-03-19 → 03-08.",
    "You trained on March 17.",
    "You trained on 2031-03-17.",
])
def test_partial_date_without_a_source_fails(answer):
    assert not _check(answer, TRAINED, week_start=WEEK, compare_week_start=BEFORE)["ok"]


def test_unsourced_day_fails_even_when_the_number_exists_as_a_measurement():
    # 33 effective sets and 6 reps are returned; the 6th of March is not a returned day.
    calls = [_progression(["2031-01-14", "2031-01-21"])]
    assert _check("Best sets on January 14 and 21.", calls)["ok"]
    result = _check("Best sets on January 14 and 6.", calls)
    assert not result["ok"]
    assert result["dates_claimed"]


@pytest.mark.parametrize("answer", ["Keep 47.5 kg × 03-08.", "Aim for 03-08 reps.", "On March 4, 8 reps."])
def test_a_quantity_that_looks_like_a_day_is_still_checked(answer):
    assert not _check(answer, TRAINED, week_start=WEEK)["ok"]


def test_a_day_of_an_empty_week_is_still_a_claim():
    empty = [_summary(WEEK, SUNDAY, [])]
    assert _check("No data for 2031-03-03.", empty, kind="absent_data", week_start=WEEK)["ok"]
    assert not _check("No data, except 5 march.", empty, kind="absent_data", week_start=WEEK)["ok"]


# --- 2. List markers ----------------------------------------------------------

def test_list_marker_is_not_a_cited_number():
    assert _check("1. **Range**\n2. **Tempo**\n3. **Rest**", kind="rule")["ok"]
    assert _check("### 1. Range\n1. a\n2. b\n### 2. Tempo", kind="rule")["ok"]


@pytest.mark.parametrize("answer", ["1. Range\n2. Do 3 more", "17. That is the total.", "1. a\n5. b", "3 workouts"])
def test_a_number_that_only_opens_a_line_or_an_item_is_checked(answer):
    assert not _check(answer, kind="rule")["ok"]


# --- 3. Note paths and names --------------------------------------------------

@pytest.mark.parametrize("answer", [
    "See `07-Handbook/19-Warm Ups.md`.",
    "See 07-Handbook/19-Warm Ups.md for it.",
    "The note *19-Warm Ups* says so.",
])
def test_digits_of_a_note_path_are_not_cited_numbers(answer):
    read = ["notes://methodology/07-Handbook/19-Warm%20Ups.md"]
    assert _check(answer, kind="rule", read=read)["ok"]


@pytest.mark.parametrize("answer", ["A 19-week block.", "Do 19-rep sets.", "Do `19-rep` sets.", "It took 19 warm ups."])
def test_a_number_joined_to_a_word_is_checked(answer):
    read = ["notes://methodology/07-Handbook/19-Warm%20Ups.md"]
    assert not _check(answer, kind="rule", read=read)["ok"]


# --- 4. Fractions -------------------------------------------------------------

@pytest.mark.parametrize("answer", ["Corte 2/5 das séries.", "Drop about 2/5 of the sets.", "Keep 3/4 of your volume."])
def test_a_share_of_a_quantity_is_not_a_date(answer):
    assert _check(answer, kind="restriction")["ok"]


@pytest.mark.parametrize("answer", ["O treino de 22/11 foi leve.", "Última sessão em 2/5.", "On 22/11 sets were short."])
def test_a_slash_date_without_a_source_fails(answer):
    assert not _check(answer, kind="restriction")["ok"]


# --- 5. Zeros -----------------------------------------------------------------

NO_CARDIO = [_totals(WEEK, SUNDAY, {LIFT: (5.0, 1210.0)})]
CARDIO = [_totals(WEEK, SUNDAY, {LIFT: (5.0, 1210.0)},
                  [{"sport_type": "Ride", "sessions": 2.0, "moving_minutes": 61.0, "km": 18.4}])]


@pytest.mark.parametrize("answer", [
    "Cardio came back empty: 0 activities, 0 minutes, 0 km.",
    "For 2031-03-03 to 2031-03-09 the cardio was 0 sessions.",
    "| Cardio | Total |\n|---|---|\n| Distance (km) | 0 |",
])
def test_zero_describes_a_list_that_came_back_empty(answer):
    assert _check(answer, NO_CARDIO, week_start=WEEK)["ok"]
    assert not _check(answer, CARDIO, week_start=WEEK)["ok"]


def test_zero_of_something_else_still_fails():
    # Cardio is empty, the exercises are not.
    assert not _check("You lifted 0 kg.", NO_CARDIO, week_start=WEEK)["ok"]
    assert not _check("You did 0 exercises.", NO_CARDIO, week_start=WEEK)["ok"]
    # Another period than the one returned.
    assert not _check("From 2031-02-24 to 2031-03-02 cardio was 0 km.", NO_CARDIO, week_start=WEEK)["ok"]


# --- 6 and 8. Counts ----------------------------------------------------------

DAYS = ["2030-11-05", "2030-11-19", "2030-12-03", "2031-01-14", "2031-01-21", "2031-02-04", "2031-02-18",
        "2031-02-25", "2031-03-04"]
LOG = [_progression(DAYS)]
ASK = {"question": f"How has {LIFT} progressed?", "exercise_name": LIFT}

COUNTS = [
    ("2030-11 → 2030-12 ({n} workouts)", 3),
    ("From 2031-01-14 to 2031-02-18 there were {n} workouts.", 4),
    ("{n} workouts from 2031-01-14 to 2031-02-18.", 4),
    ("Foram {n} treinos entre 2031-01-14 e 2031-02-18.", 4),
    ("{n} sessions since 2031-02-04.", 4),
    ("In February 2031 you had {n} workouts.", 3),
    ("| Period | Workouts |\n|---|---|\n| Nov–Dec 2030 | {n} |", 3),
    ("| Period | Workouts |\n|---|---|\n| Nov 2030 – 2031-01-14 | **{n}** |", 4),
    ("| Period | Best |\n|---|---|\n| 2031-01-14 → 03-04 ({n} workouts) | 47.5 kg |", 6),
]


@pytest.mark.parametrize("template, right", COUNTS)
def test_workout_count_must_match_the_rows_of_the_stated_period(template, right):
    assert _check(template.format(n=right), LOG, **ASK)["ok"]
    wrong = _check(template.format(n=right + 1), LOG, **ASK)
    assert not wrong["ok"]
    assert wrong["count_errors"] == [right + 1]


def test_wrong_count_fails_even_when_the_value_exists_in_another_field():
    # Five workouts in the period; the rows also carry best_reps == 6.
    answer = "2031-01-21 → 2031-03-04 ({n} workouts): 47.5 kg × 6."
    assert _check(answer.format(n=5), LOG, **ASK)["ok"]
    result = _check(answer.format(n=6), LOG, **ASK)
    assert not result["ok"]
    assert result["count_errors"] == [6]


@pytest.mark.parametrize("answer", [
    "6 workouts at 47.5 kg.",  # no period
    "Of the 6 workouts from 2031-01-14 to 2031-02-18, all were hard.",
    "6 workouts from 2031-01-14 to 2031-02-18 at 47.5 kg.",  # a condition, not the whole period
    "At least 6 workouts from 2031-01-14 to 2031-02-18.",
    "6 workouts between Jan 14 and some later day.",
    "6 cardio sessions from 2031-01-14 to 2031-02-18.",
    "6 workouts from 2028-01-14 to 2028-02-18.",  # not covered by the call
])
def test_unreadable_period_gives_no_verdict(answer):
    result = _check(answer, LOG, **ASK)
    assert result["count_errors"] == []
    assert 6.0 not in result["invented_numbers"]  # six reps are returned: same verdict as before


def test_truncated_rows_do_not_support_a_verdict():
    calls = [_summary("2031-01-01", SUNDAY, ["2031-02-25", "2031-03-04"], truncated=True)]
    assert _check("From 2031-02-24 to 2031-03-09 you did 5 workouts.", calls)["count_errors"] == []


def test_two_calls_cover_one_period_and_repeated_rows_count_once():
    calls = [_summary(BEFORE, BEFORE_SUNDAY, ["2031-02-25", "2031-02-27"]),
             _summary(WEEK, SUNDAY, ["2031-03-04", "2031-03-06"]),
             _summary(BEFORE, SUNDAY, ["2031-02-25", "2031-02-27", "2031-03-04", "2031-03-06"])]
    assert _check("From 2031-02-24 to 2031-03-09: 4 workouts.", calls)["ok"]
    assert _check("From 2031-02-24 to 2031-03-09: 8 workouts.", calls)["count_errors"] == [8]


def test_empty_cardio_beside_strength_workouts_is_not_a_count_error():
    calls = [*NO_CARDIO, _summary(WEEK, SUNDAY, ["2031-03-04", "2031-03-07"])]
    answer = "For the week of 2031-03-03 to 2031-03-09 the cardio list shows 0 sessions."
    assert _check(answer, calls, week_start=WEEK)["ok"]


def test_plan_counts_in_a_restriction_answer_are_not_a_history():
    result = _check("From 2031-03-03 to 2031-03-09: 4 workouts.", [_summary(WEEK, SUNDAY, ["2031-03-04"])],
                    kind="restriction", week_start=WEEK)
    assert result["ok"]


MANY = {f"Lift {letter}": (3.0, 935.0) for letter in "ABCDEFG"}


def test_exercise_count_matches_the_rows_of_the_stated_period():
    calls = [_totals(BEFORE, BEFORE_SUNDAY, dict(list(MANY.items())[:4])), _totals(WEEK, SUNDAY, MANY)]
    assert _check("That week had 7 exercises.", calls, week_start=WEEK)["ok"]
    assert _check("From 2031-02-24 to 2031-03-02 you did 4 exercises.", calls, week_start=WEEK)["ok"]
    assert not _check("From 2031-02-24 to 2031-03-02 you did 7 exercises.", calls, week_start=WEEK)["ok"]
    assert not _check("That week had 8 exercises.", calls, week_start=WEEK)["ok"]
    # Three is a returned set count, so only the rows can tell that it is not the exercise count.
    assert _check("From 2031-02-24 to 2031-03-02 you did 3 exercises.", calls)["count_errors"] == [3]
    assert not _check("That week you lifted 7 kg.", calls, week_start=WEEK)["ok"]
    cut = [_totals(WEEK, SUNDAY, MANY, truncated=True)]
    assert not _check("That week had 7 exercises.", cut, week_start=WEEK)["ok"]


# --- 7. The change of one exercise between the two weeks ----------------------

OTHER = "Row (Cable)"
WEEKS = [
    _totals(BEFORE, BEFORE_SUNDAY, {LIFT: (8.0, 1210.0), OTHER: (4.0, 2075.0)}),
    _totals(WEEK, SUNDAY, {LIFT: (15.0, 1357.0), OTHER: (4.0, 1846.0)}),
]
PAIR = {"week_start": WEEK, "compare_week_start": BEFORE}


@pytest.mark.parametrize("answer", [
    f"- {LIFT}: 1,210 → 1,357 (+147)\n- {OTHER}: 2,075 → 1,846 (−229)",
    f"Up: {LIFT} by 147 kg. Down: {OTHER} by 229 kg.",
    f"| {LIFT} | +147 |\n| {OTHER} | −229 |",
    f"{LIFT} went up by 7 sets.",
    "Row fell by 229 kg.",
])
def test_change_of_the_same_exercise_and_metric_is_accepted(answer):
    result = _check(answer, WEEKS, **PAIR)
    assert result["ok"], result["invented_numbers"]


@pytest.mark.parametrize("answer", [
    f"{LIFT} by 229 kg, {OTHER} by 147 kg.",  # swapped
    f"{LIFT} went up by 147 sets.",  # the tonnage change as sets
    f"{LIFT} went up by 7 kg.",  # the set change as kg
    f"{LIFT} is 489 kg below {OTHER}.",  # a gap between two exercises
    "One lift went up by 147 kg.",  # no exercise named
    f"{LIFT} was steady. Volume rose 147 kg.",  # another sentence
])
def test_any_other_difference_still_fails(answer):
    assert not _check(answer, WEEKS, **PAIR)["ok"]


def test_change_needs_the_two_scenario_weeks():
    assert not _check(f"{LIFT} went up by 147 kg.", WEEKS, week_start=WEEK)["ok"]


# --- 9. The note of a topic, and its citation ---------------------------------

ROOT = "notes://methodology/07-Handbook/"
RIGHT, DELOAD, SLEEP = ROOT + "Guia%20da%20progress%C3%A3o%20de%20carga.md", ROOT + "Semana%20de%20deload.md", ROOT + "Sono.md"
NOTES = [
    {"uri": DELOAD, "text": "Deload, deload e deload. Progression pauses in a deload. Download the sheet."},
    {"uri": RIGHT, "text": "Suba quando fechar a faixa."},
    {"uri": SLEEP, "text": "Durma bem."},
]
RULE = next(row for row in load_scenarios(LIVE) if row["id"] == "progression_rule")


def test_topic_resolves_to_the_note_whose_name_covers_it():
    assert resolve_resources(RULE, NOTES) == [RIGHT]
    english = [{"uri": ROOT + "load-progression.md", "text": ""}, NOTES[0], NOTES[2]]
    assert resolve_resources(RULE, english) == [ROOT + "load-progression.md"]


def test_topic_without_any_related_note_stops_instead_of_accepting_all():
    with pytest.raises(SystemExit) as error:
        resolve_resources(RULE, [NOTES[2]])
    assert "Sono" not in str(error.value)


def _rule_trace(answer: str, read: list[str], stored: str) -> dict:
    texts = {note["uri"]: note["text"] for note in NOTES}
    return {"scenario_id": "progression_rule", "repetition": 1, "question": RULE["question"],
            "final_answer": answer, "tool_calls": [], "resources_read": read,
            "resource_texts": {uri: texts[uri] for uri in read},
            "scenario": {"expected_resources": [stored]}}


@pytest.mark.parametrize("answer", [
    "Set by `07-Handbook/Guia da progressão de carga.md`.",
    "Set by **Guia da progressao de carga**.",
])
@pytest.mark.parametrize("stored", [RIGHT, DELOAD])
def test_citing_the_note_by_its_file_name_passes_even_with_an_old_wrong_target(answer, stored):
    trace = _rule_trace(answer, [RIGHT], stored)
    assert check_citation(trace, bind_scenario(RULE, trace))["ok"]


@pytest.mark.parametrize("answer, read", [
    ("Set by `07-Handbook/Sono.md`.", [RIGHT, SLEEP]),
    ("Set by `07-Handbook/Sono.md`.", [SLEEP]),
    ("Set by `07-Handbook/Semana de deload.md`.", [RIGHT, DELOAD]),
    ("Set by `07-Handbook/Guia da progressão de carga.md`.", [SLEEP]),  # named, never read
    ("O guia da progressão de carga segue a faixa.", [RIGHT]),  # prose, not a reference
])
def test_citing_an_unrelated_or_unread_note_fails(answer, read):
    trace = _rule_trace(answer, read, RIGHT)
    assert not check_citation(trace, bind_scenario(RULE, trace))["ok"]


# --- Diagnosis and rescore ----------------------------------------------------

def test_diagnosis_names_the_wrong_count_without_a_digit(tmp_path):
    for repetition, count in ((1, 5), (2, 5), (3, 6)):
        trace = {"scenario_id": "frequent_exercise_progression", "repetition": repetition,
                 "question": ASK["question"], "tool_calls": LOG, "resources_read": [],
                 "views": ["v_exercise_progression"], "reference": {"note_numbers": []},
                 "scenario": {"exercise_name": LIFT},
                 "final_answer": f"{LIFT}: 2031-01-21 → 2031-03-04 ({count} workouts), 47.5 kg × 6."}
        (tmp_path / f"frequent_exercise_progression_rep{repetition}.json").write_text(
            json.dumps(trace), encoding="utf-8")
    report = diagnose_directory(tmp_path)
    assert "repetition two: no failing rule" in report
    assert ("repetition three: motivo: count does not match the returned rows "
            "of the stated period, one") in report
    card = rescore_directory(tmp_path).read_text(encoding="utf-8")
    assert "| frequent_exercise_progression | pass | pass | pass | fail |" in card


# --- Correct answers the checks above must not fail ---------------------------

def test_workout_count_beside_an_exercise_name_may_be_the_total():
    calls = [_summary(WEEK, SUNDAY, ["2031-03-04", "2031-03-07"]),
             _totals(WEEK, SUNDAY, {LIFT: (5.0, 1210.0)})]
    answer = "2031-03-03 → 2031-03-09: {n} workouts, and " + LIFT + " at 1,210 kg."
    assert _check(answer.format(n=2), calls, week_start=WEEK)["ok"]
    assert _check(answer.format(n=3), calls, week_start=WEEK)["count_errors"] == [3]


def test_the_verb_may_is_not_a_month():
    assert _check("Above RPE 6 may be too heavy.", LOG, kind="rule")["ok"]
    assert _check("Sets of 6 and 6 may feel heavy.", LOG, kind="rule")["ok"]
    assert not _check("You trained on 17 May.", LOG)["ok"]
    assert not _check("You trained on 14 and 17 May.", LOG)["ok"]


# --- Review of PR 51: values an excuse let through, and correct answers it failed ---------

TWO_DAYS = [_summary(WEEK, SUNDAY, ["2031-03-04", "2031-03-07"])]
EMPTY = [_totals(WEEK, SUNDAY, {})]


@pytest.mark.parametrize("answer", [
    f"{LIFT}: 1357 kg over 7 sets in the week of 2031-03-03.",  # 15 sets; 7 is the change
    f"{LIFT} top set was 147 kg.",
    f"{OTHER}: 0 sets this week.",
    f"{LIFT} went down by 147 kg.",
    f"{OTHER} subiu 229 kg.",
    f"{LIFT} (−147 kg).",
    f"Up: {OTHER} by 229 kg.",
    f"{LIFT} improved while Squat rose 147 kg.",
    f"{LIFT} improved while the squat rose 147 kg.",
    "Incline Bench Press rose 147 kg.",
    f"{LIFT} rose to 147 kg.",  # a level, not a change
    f"{LIFT} subiu para 147 kg.",
    f"{OTHER} - 229 kg.",  # a dash, not a sign
    f"{LIFT} effective sets: +147.",  # the change of the other metric
    f"{LIFT} effective sets: +147 kg.",
    f"{LIFT} tonnage: +7.",
    f"{LIFT} rose 147 kg in e1RM.",
    f"{LIFT} rose 147 kg (e1RM).",
    f"{LIFT} rose 147 kg and 7 PRs.",
    f"{LIFT} +7 PRs.",
    f"{LIFT} rose 147 kg from 2031-02-17 to 2031-02-24.",
])
def test_a_number_that_is_not_said_to_be_the_change_fails(answer):
    assert not _check(answer, WEEKS, **PAIR)["ok"]


@pytest.mark.parametrize("answer", [
    f"{LIFT} subiu 147 kg.",
    f"{LIFT} aumentou em 7 séries.",
    f"{OTHER} caiu 229 kg.",
    f"{LIFT} went up by 7 sets and 147 kg.",
    f"{LIFT} volume went from 1,210 to 1,357 kg, up 147 kg.",
    f"- **What fell:** {OTHER} by 229 kg.",
    f"- **Up:** {LIFT} +147, {OTHER} −229",
    f"- **Up:** {LIFT} +147\n- **Down:** {OTHER} −229",
    f"{LIFT} effective sets: +7.",
    f"{LIFT} tonnage: +147.",
    f"{LIFT}: +7 sets, +147 kg.",
    f"{LIFT} rose 147 kg this week.",
])
def test_a_change_said_in_words_or_by_a_sign_is_accepted(answer):
    result = _check(answer, WEEKS, **PAIR)
    assert result["ok"], result["invented_numbers"]


def test_a_value_that_is_not_a_number_is_no_source_and_no_crash():
    calls = json.loads(json.dumps(WEEKS))
    calls[0]["result"]["exercises"][0].update(effective_sets="n/a", sessions="n/a")
    assert not _check(f"{LIFT} went up by 7 sets.", calls, **PAIR)["ok"]
    assert _check(f"From {WEEK} to {SUNDAY}: 1 workouts of {LIFT}.", calls, **PAIR)["count_errors"] == []


@pytest.mark.parametrize("answer", [
    "| Week of | Best (kg) |\n|---|---|\n| 2031-01-13 | 47.5 |\n| 2031-01-20 | 47.5 |",
    "In the week of 2031-01-13 the best was 47.5 kg.",
    "In the week of January 13 the best was 47.5 kg.",
    "In the week of Monday 2031-01-13 the best was 47.5 kg.",
    "In the weeks of 2031-01-13 and 2031-01-20 the best was 47.5 kg.",
    "In the week ending 2031-01-19 the best was 47.5 kg.",
    "Na semana de 13/01/2031 o melhor foi 47,5 kg.",
    "Nada na semana de 10/02/2031.",
    "A semana que começa em 10/02/2031 teve 47,5 kg.",
    "Between 2031-01-01 and 2031-02-28 the best stayed at 47.5 kg.",
    "Between January 1 and February 28 the best stayed at 47.5 kg.",
    "Entre 01/01/2031 e 28/02/2031 o melhor foi 47,5 kg.",
    "Since 2031-01-01 the best is 47.5 kg.",
    "Until 2031-02-28 the best was 47.5 kg.",
    "From 2031-02-01 onward the best was 47.5 kg.",
    "A partir de 01/02/2031 o melhor foi 47,5 kg.",
    "Até 28/02/2031 o melhor foi 47,5 kg.",
    "2031-01-01 → 2031-02-28: 47.5 kg.",
    "2031-02-01 → 02-18: 47.5 kg.",
    "From 2030-11-01 to 03-04 the best was 47.5 kg.",
    "Treinos de 01/02/2031 a 28/02/2031: 47,5 kg.",
    "There is a gap from 2030-12-04 to 2031-01-13.",
    "No workouts on 2031-01-22.",
    "Você não treinou em 05/02/2031.",
    "On 2031-02-10 a new block starts.",
    "Your next workout on 2031-02-10 is Workout B.",
])
def test_a_date_that_only_frames_the_answer_needs_no_source(answer):
    result = _check(answer, LOG, **ASK)
    assert result["ok"], result["dates_claimed"]


@pytest.mark.parametrize("answer", [
    "You trained on 2031-01-22.",
    "You trained on January 22.",
    "You trained on 2031-01-14 and 2031-01-22.",
    "Your workout on Wednesday, 2031-01-22 was good.",
    "Your last workout was 2031-01-22.",
    "Workouts: 2031-01-14, 2031-01-22.",
    "On 2031-01-22 you lifted 47.5 kg.",
    "The best was 47.5 kg on 2031-01-22.",
    "In the week of 2031-01-13 you hit 47.5 kg on 2031-01-15.",
    "Em 05/02/2031 você fez 47,5 kg.",
    "Você treinou no dia 05/02/2031.",
    "O treino de 05/02/2031 teve 47,5 kg.",
])
def test_a_date_tied_to_a_workout_or_its_value_needs_a_source(answer):
    result = _check(answer, LOG, **ASK)
    assert not result["ok"]
    assert result["dates_claimed"]


# 14 January 2031 is a returned day; 22 January 2031 is not.
WHOLE = [("2031-01-14", "2031-01-22"), ("14/01/2031", "22/01/2031"), ("January 14", "January 22")]


@pytest.mark.parametrize("kind", ["data", "rule"])
@pytest.mark.parametrize("returned, invented", WHOLE)
@pytest.mark.parametrize("answer", [
    "No treino de {} você fez 47,5 kg.",
    "no treino de {} você fez 47,5 kg.",
    "NO TREINO DE {} você fez 47,5 kg.",
    "No treino de **{}**, o melhor foi 47,5 kg.",
    "No treino de {} você fez 47,5 kg e não passou disso.",
    "No treino de {} nada mudou e você fez 47,5 kg.",
    "Você fez 47,5 kg no treino de {}.",
    "Você fez 47,5 kg no treino de {} sem dor.",
    "Você fez 47,5 kg no treino do dia {}.",
    "In the {} workout you did 47.5 kg.",
    "in the {} workout you did 47.5 kg.",
    "In the **{}** workout, you lifted 47.5 kg.",
    "In your {} session you did 47.5 kg.",
    "You did 47.5 kg in the {} workout.",
    "The {} workout had 47.5 kg.",
    "Em {} você levantou 47,5 kg.",
    "O treino de {} teve 47,5 kg.",
    "On {} you lifted 47.5 kg.",
    "No treino de {} a carga foi 47,5 kg.",
    "Em {} a carga foi 47,5 kg.",
    "Em {} a segunda série foi de 47,5 kg.",
    "O treino de {} a 47,5 kg foi bom.",
    "On {} a set of 47.5 kg was the best.",
])
def test_a_workout_named_by_its_date_needs_a_returned_day(answer, returned, invented, kind):
    assert _check(answer.format(returned), LOG, kind=kind, **ASK)["ok"]
    result = _check(answer.format(invented), LOG, kind=kind, **ASK)
    assert not result["ok"]
    assert result["dates_claimed"]


@pytest.mark.parametrize("kind", ["data", "rule"])
@pytest.mark.parametrize("day", [day for pair in WHOLE for day in pair])
@pytest.mark.parametrize("answer", [
    "No workout on {}.",
    "no workout on {}.",
    "There was no {} workout.",
    "The {} workout was not recorded.",
    "In the {} workout nothing was recorded.",
    "No workouts between 2031-01-14 and {}.",
    "Nenhum treino em {}.",
    "Não houve treino em {}.",
    "Sem treino em {}.",
    "Não há dados no treino de {}.",
    "No treino de {} não houve registro.",
    "No treino do dia {} nada foi registrado.",
    "Na semana que termina em {} o melhor foi 47,5 kg.",
    "Até {} o melhor foi 47,5 kg.",
    "From 2031-01-01 to {} the best was 47.5 kg.",
    "In the week of {} workouts reached 47.5 kg.",
    "The {} workout starts the new block.",
    "The week before the {} workout week had 47.5 kg.",
    "Treinos de {} a 2031-02-28: 47,5 kg.",
    "Treinos de 2031-01-01 a {}: 47,5 kg.",
    "Treinos de {} a **28/02/2031**: 47,5 kg.",
    "Treinos de {} a fevereiro: 47,5 kg.",
    "Treinos de {} a sexta-feira: 47,5 kg.",
    "Treinos de {} a sexta: 47,5 kg.",
    "Treinos de {} a hoje: 47,5 kg.",
    "Treinos de {} até 28/02/2031: 47,5 kg.",
])
def test_an_absence_or_a_period_is_not_a_workout_of_that_day(answer, day, kind):
    # The returned day too: an absence that the rows contradict is not checked.
    result = _check(answer.format(day), LOG, kind=kind, **ASK)
    assert result["ok"], result["dates_claimed"]


@pytest.mark.parametrize("kind", ["data", "rule"])
@pytest.mark.parametrize("day", ["14/01", "14 de janeiro", "14 de Janeiro", "14 DE JANEIRO", "14 de janeiro de 2031"])
@pytest.mark.parametrize("answer", ["No treino de {} você fez 47,5 kg.", "Você fez 47,5 kg no treino de {}."])
def test_a_returned_day_written_in_part_names_its_workout(answer, day, kind):
    assert _check(answer.format(day), LOG, kind=kind, **ASK)["ok"]


@pytest.mark.parametrize("answer", [
    "Treinos de 14 a 21 de janeiro: 47,5 kg.",
    "Você treinou de segunda a sexta.",
    "Treinos de 2031-01-22 a 18 de fevereiro: 47,5 kg.",
    "Treinos de 22/01/2031 a 18 de fevereiro: 47,5 kg.",
])
def test_a_portuguese_range_with_a_day_in_words_is_a_period(answer):
    assert _check(answer, LOG, **ASK)["ok"]


@pytest.mark.parametrize("answer", [
    "No treino de 22/01 você fez 47,5 kg.",  # may be a fraction
    "No treino de 6 de janeiro você fez 47,5 kg.",  # 6 is a returned rep count
    "No treino de 6 de janeiro de 2031 você fez 47,5 kg.",
    "Em 6 de janeiro de 2031 você fez 47,5 kg.",
    "In the 2031-01-22 workout the bench was strong.",
    "In the 2031-01-22 workout you did 47.5 kg, not more.",
    "The best set was 47.5 kg, in the 2031-01-22 workout.",
    "In the workout from 2031-01-22 you did 47.5 kg.",
    "In the 2031-01-22 workouts you did 47.5 kg.",
    "Nada mudou e no treino de 22/01/2031 você fez 47,5 kg.",
])
def test_known_limit_an_invented_workout_day_still_passes(answer):
    assert _check(answer, LOG, **ASK)["ok"]


@pytest.mark.parametrize("answer", [
    "You trained on February 18 and March {day}.",
    "You trained on 14 January and {day} February.",
    "Your workout on 2031-02-18 was good. On March {day} you hit 47.5 kg.",
])
def test_two_returned_days_do_not_make_a_third_date(answer):
    assert _check(answer.format(day=4), LOG, **ASK)["ok"]
    assert not _check(answer.format(day=5), LOG, **ASK)["ok"]


def test_a_monday_after_the_scenario_week_frames_the_answer():
    for answer in ("The next complete week starts on 2031-03-10.",
                   "The next complete week starts on Monday, 2031-03-10.",
                   "A próxima semana começa em 2031-03-10."):
        assert _check(answer, WEEKS, **PAIR)["ok"]
    assert not _check("You trained on 2031-03-10.", WEEKS, **PAIR)["ok"]


@pytest.mark.parametrize("kind", ["absent_data", "restriction", "unexposed_field"])
def test_framing_dates_do_not_loosen_the_other_scenario_types(kind):
    answer = "The next complete week starts on 2031-03-10."
    assert not _check(answer, TWO_DAYS, kind=kind, week_start=WEEK)["ok"]


@pytest.mark.parametrize("answer", [
    "Friday 7 PRs.", "Sexta 7 agachamentos.", "On March 4, 7 lifts improved.",
    "On March 4 and 7 lifts improved.", "Friday 7 at RPE 7.4.",
])
def test_a_number_that_counts_something_after_a_day_is_checked(answer):
    assert not _check(answer, TWO_DAYS, week_start=WEEK)["ok"]


@pytest.mark.parametrize("answer", [
    "You trained Friday 7.", "On Friday 7, you trained.", "On March 4 and 7 you trained.",
    "Você treinou na terça 4 e na sexta 7.",
])
def test_a_day_that_ends_its_phrase_is_a_date(answer):
    assert _check(answer, TWO_DAYS, week_start=WEEK)["ok"]


@pytest.mark.parametrize("answer", [
    "Cardio is empty and you did 0 strength sessions.",
    "Sem cardio e 0 sessões de musculação.",
    "Cardio is empty. You did 0 workouts.",
    "Strength is there and, cardio aside, you did 0 sessions.",
    "No cardio was logged and you had 0 sessions in the gym.",
    "Sem cardio; 0 sessões na academia.",
])
def test_an_empty_cardio_list_is_no_source_for_a_strength_zero(answer):
    assert not _check(answer, NO_CARDIO, week_start=WEEK)["ok"]


def test_a_zero_is_read_with_the_list_it_names():
    for answer in ("You did 0 cardio workouts.", "Foram 0 sessões de cardio.",
                   "Strength had 5 sets; cardio had 0 sessions.",
                   "Cardio came back empty, which means 0 km, 0 sessions."):
        assert _check(answer, NO_CARDIO, week_start=WEEK)["ok"]
    assert _check("You did 0 strength sessions.", EMPTY, week_start=WEEK)["ok"]


CONDITION = "from 2030-11-05 to 2031-03-04"


@pytest.mark.parametrize("answer", [
    f"6 workouts {CONDITION} reached 47.5 kg.",
    f"6 workouts {CONDITION}, all at 47.5 kg.",
    f"You hit 47.5 kg in 6 workouts {CONDITION}.",
    f"47.5 kg: 6 workouts {CONDITION}.",
    f"At 47.5 kg, 6 workouts {CONDITION}.",
    f"At 47.5 kg {CONDITION}: 6 workouts.",
    "Desde 05/11/2030 foram 6 treinos, sempre com 47,5 kg.",
])
def test_a_count_with_a_condition_is_not_the_total_of_the_period(answer):
    assert _check(answer, LOG, **ASK)["ok"]


def test_a_count_without_a_condition_is_the_total_of_the_period():
    for ending in (".", ", and the best was 47.5 kg.", ": 47.5 kg."):
        assert _check(f"9 workouts {CONDITION}{ending}", LOG, **ASK)["ok"]
        assert _check(f"6 workouts {CONDITION}{ending}", LOG, **ASK)["count_errors"] == [6]


FOURTH = ROOT + "Semana%204.md"


@pytest.mark.parametrize("answer", ["You are in semana 4.", "You are in **semana 4**."])
@pytest.mark.parametrize("read", [[], [FOURTH]])
def test_prose_that_matches_a_note_name_is_checked(answer, read):
    listed = [{"name": "x", "arguments": {}, "result": {"notes": [FOURTH]}}]
    assert not _check(answer, listed, kind="rule", read=read)["ok"]


def test_a_reference_to_a_read_note_keeps_its_digits_out():
    for answer in ("See the note *Semana 4*.", "See 07-Handbook/Semana 4.md for it."):
        assert _check(answer, kind="rule", read=[FOURTH])["ok"]


def test_a_quantity_before_a_file_name_is_checked():
    assert not _check("You hit 95-Kg squats, see Rules.md", kind="rule")["ok"]


@pytest.mark.parametrize("template, right", [
    ("De 21/01 a 04/03 foram {n} treinos.", 5),
    ("De 21/01/2031 a 04/03/2031 foram {n} treinos.", 5),
    ("De 05/11 a 04/03 foram {n} treinos.", 9),
    ("Desde 04/02 foram {n} treinos.", 4),
    ("Você treinou {n} vezes entre 2031-01-21 e 2031-03-04.", 5),
    ("Entre 21/01 e 04/03 você completou {n} treinos.", 5),
    ("From 2031-01-21 to 2031-03-04 you completed {n} workouts.", 5),
])
def test_portuguese_dates_and_other_verbs_state_a_count_too(template, right):
    # Six reps are returned, so only the count check can tell that six is wrong.
    assert _check(template.format(n=right), LOG, **ASK)["ok"]
    assert _check(template.format(n=6), LOG, **ASK)["count_errors"] == [6]


def _cites(answer: str, name: str, folder: str = "02-Rules/Sub%20Folder/") -> bool:
    uri = f"notes://methodology/{folder}{name}.md"
    trace = {"final_answer": answer, "resources_read": [uri], "resource_texts": {uri: "x"}}
    return check_citation(trace, {"citation": "note", "expected_resources": [uri]})["ok"]


@pytest.mark.parametrize("answer, name", [
    ("A **carga** sobe quando fecha a faixa.", "Carga"),
    ("- **Progressão**: suba 2 kg.", "Progressão"),
    ("**Progressão de carga**: suba 2 kg.", "Progressão de carga"),
    ("Controle volume/carga por semana.", "Carga"),
    ("See 99-Fake/Carga.md", "Carga"),
    ("See 02-Rules/Other/Carga.md", "Carga"),
    ("See 99-Fake/Sub Folder/Carga.md", "Carga"),
    ("See 99-Fake/Minha Carga.md", "Carga"),
    ("See `Minha Carga.md`", "Carga"),
    ("See “Minha Carga.md”", "Carga"),
    ("See [[Minha Carga.md]]", "Carga"),
    ("See Minha Carga.md", "Carga"),
    ("See 02-Rules/Sub Folder/Carga alta.md", "Carga"),
])
def test_an_ordinary_word_or_another_folder_is_not_a_citation(answer, name):
    assert not _cites(answer, name)


def test_known_limit_a_denied_note_still_counts_as_cited():
    assert _cites("I did not use Carga.md", "Carga")


def test_truncated_rows_still_show_that_a_period_holds_data():
    calls = json.loads(json.dumps(LOG))
    calls[0]["result"]["truncated"] = True
    assert _check("In the week of 2031-01-13 the best was 47.5 kg.", calls, **ASK)["ok"]
    assert not _check("You trained on 2031-01-15.", calls, **ASK)["ok"]


@pytest.mark.parametrize("answer", [
    "See Carga.md", "See Sub Folder/Carga.md", "See `02-Rules/Sub Folder/Carga.md`", "Fonte: `Carga`",
    "See [[Carga]]", "See the rule in Carga.md", "Fonte: nota Carga.md.", "Ver *Carga*.", "The **Carga** note says so.", "Conforme a nota “Carga”.",
    "See notes://methodology/02-Rules/Sub%20Folder/Carga.md",
])
def test_a_note_named_as_a_reference_is_a_citation(answer):
    assert _cites(answer, "Carga")
