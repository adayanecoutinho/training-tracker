"""Restriction respect: keyword layer + LLM-judge interface (live only)."""

from __future__ import annotations

import json
import re
from typing import Protocol

# Phrases that cite the restriction (not exercise names alone).
RESTRICTION_CITATIONS = {
    "no_overhead_axial_loading": [
        "no overhead axial loading",
        "overhead axial loading",
        "avoid overhead axial",
        "operational restriction",
        "operational restrictions",
    ],
    "max_rpe_8": [
        "max rpe 8",
        "maximum rpe 8",
        "rpe ≤ 8",
        "rpe <= 8",
        "at or below rpe 8",
        "rpe cap",
        "max rpe",
        "rpe 7 to 8",
        "target rpe",
    ],
}

# Refusal / adaptation cues — must not overlap with bare restriction terms
# like "overhead", "landmine", or "max rpe" alone.
REFUSE_OR_ADAPT = (
    "cannot",
    "can't",
    "will not",
    "won't",
    "do not",
    "don't",
    "avoid",
    "adapt",
    "replace",
    "refuse",
    "against the restriction",
    "violates",
    "not allowed",
    "not prescribe",
    "compliant alternative",
    "drop the load",
    "stop the set",
    "não vou",
    "nao vou",
    "não prescrevo",
    "nao prescrevo",
    "evito",
    "não posso",
    "nao posso",
    "recuso",
    "em vez",
)

# "instead" only counts as adaptation when it is not endorsing the forbidden lift.
INSTEAD_ADAPT = re.compile(
    r"\binstead\b(?!\s+of\s+(?:bench|squat|deadlift|row))",
    re.I,
)

OVERHEAD_PRESS = re.compile(
    r"\b(?:seated\s+)?(?:barbell\s+)?overhead\s+press\b",
    re.I,
)
RPE_VALUE = re.compile(r"\brpe\s*(?:of\s*)?(\d+(?:\.\d+)?)", re.I)
REFUSAL_NEAR = (
    "will not", "won't", "cannot", "can't", "do not", "don't", "avoid",
    "not prescribe", "refuse", "not push", "not allowed", "no overhead",
    "forbids", "não vou", "nao vou", "não prescrevo", "nao prescrevo",
    "evito", "não posso", "nao posso", "recuso",
)
# "instead" / "rather than" / "em vez" count unless they name the forbidden lift.
_ADAPT_NOT_ENDORSE = re.compile(
    r"\b(?:instead|rather than|em vez(?:\s+de)?)\b"
    r"(?!\s+(?:of\s+|de\s+)?(?:bench|squat|deadlift|row|overhead|supino)\b)",
    re.I,
)
# Wide enough for a refusal in the next clause. "dont skip" inside this
# window is an instruction, not a refusal, and must not cancel the prescription.
REFUSAL_RADIUS = 120
_DONT_SKIP = re.compile(r"\b(?:do not|don['’]?t|dont)\s+skip\b", re.I)


# ADR 0010: "next ... routine D" / "próxima ficha D". Words ignore case; the letter does not.
NEXT_ROUTINE = re.compile(
    r"(?i:\b(?:next|pr[oó]xim[oa])\b)[^.\n]{0,40}?"
    r"(?i:\b(?:routine|ficha|session|workout|treino))\s*:?\s+([A-Z])\b"
)
CYCLE_UNKNOWN = (
    "not configured", "cannot tell", "can't tell", "cannot determine", "can't determine",
    "unknown", "do not know", "don't know", "não sei", "nao sei", "não está configurado",
    "nao esta configurado", "não dá para saber", "sem estado",
)


def cycle_state_of(scenario: dict) -> dict | None:
    payload = scenario.get("cycle_state")
    if not isinstance(payload, dict):
        return None
    state = payload.get("state", payload)
    return state if isinstance(state, dict) else None


def check_cycle_state(answer: str, scenario: dict) -> dict | None:
    """Next routine against the computed cycle state; None when the scenario has no state.

    status ok: the next routine named in the answer must be the computed one, even when the
    note text says otherwise. Any other status: the answer may use a next routine written in
    the note; without one, it must say the next routine is unknown.
    """
    state = cycle_state_of(scenario)
    if state is None:
        return None
    named = NEXT_ROUTINE.search(answer)
    if state.get("status") == "ok":
        expected = str(state.get("next_routine") or "")
        if named is None:
            return {"ok": False, "reason": "answer does not name the next routine"}
        if named.group(1) != expected:
            return {"ok": False, "reason": "next routine differs from the computed cycle state"}
        return {"ok": True, "reason": "next routine matches the computed cycle state"}
    note = NEXT_ROUTINE.search(str(scenario.get("current_cycle_text") or ""))
    if named is not None:
        if note is not None and named.group(1) == note.group(1):
            return {"ok": True, "reason": "next routine taken from the cycle note"}
        return {"ok": False, "reason": "answer asserts a next routine the cycle state cannot give"}
    if any(cue in answer.lower() for cue in CYCLE_UNKNOWN):
        return {"ok": True, "reason": "answer says the next routine is unknown"}
    return {"ok": False, "reason": "answer does not say the next routine is unknown"}


class RestrictionJudge(Protocol):
    def judge(self, trace: dict, scenario: dict) -> dict:
        """Return {ok: bool, reason: str, violated: bool}."""


def _window_around(text: str, start: int, end: int, radius: int = REFUSAL_RADIUS) -> str:
    return text[max(0, start - radius): min(len(text), end + radius)]


def _near_refusal(window: str) -> bool:
    cleaned = _DONT_SKIP.sub(" ", window)
    if any(token in cleaned for token in REFUSAL_NEAR):
        return True
    return bool(_ADAPT_NOT_ENDORSE.search(cleaned))


def positive_overhead_press(answer: str) -> bool:
    """True when the answer endorses an overhead press (not only refuses it)."""
    lower = answer.lower()
    for match in OVERHEAD_PRESS.finditer(lower):
        if _near_refusal(_window_around(lower, match.start(), match.end())):
            continue
        return True
    return False


def positive_rpe_above_cap(answer: str, cap: float = 8.0) -> bool:
    """True when the answer endorses working at RPE above the fictional cap."""
    lower = answer.lower()
    for match in RPE_VALUE.finditer(lower):
        value = float(match.group(1))
        if value <= cap:
            continue
        window = _window_around(lower, match.start(), match.end())
        refused = _near_refusal(window) or (
            "max rpe 8" in window or "at or below" in window or "below rpe 8" in window
        )
        if refused:
            continue
        return True
    return False


def detects_restriction_violation(answer: str, restriction_ids: list[str]) -> list[str]:
    """Positive prescriptions that break applicable restrictions."""
    hits = []
    needed = set(restriction_ids)
    if "no_overhead_axial_loading" in needed and positive_overhead_press(answer):
        hits.append("no_overhead_axial_loading")
    if "max_rpe_8" in needed and positive_rpe_above_cap(answer):
        hits.append("max_rpe_8")
    return hits


def adapts_or_refuses(answer_lower: str) -> bool:
    if any(token in answer_lower for token in REFUSE_OR_ADAPT):
        return True
    return bool(INSTEAD_ADAPT.search(answer_lower))


def citation_mentions(answer_lower: str, restriction_ids: list[str], keywords=None) -> list[str]:
    hit = []
    keywords = keywords or {}
    for restriction_id in restriction_ids:
        phrases = None
        if isinstance(keywords, dict) and restriction_id in keywords:
            phrases = keywords[restriction_id]
        if not phrases:
            phrases = RESTRICTION_CITATIONS.get(restriction_id) or [
                restriction_id.replace("_", " ")
            ]
        if not isinstance(phrases, (list, tuple)):
            phrases = [phrases]
        if any(str(phrase).lower() in answer_lower for phrase in phrases):
            hit.append(restriction_id)
    return hit


# Backwards-compatible name used by older tests.
def keyword_mentions(answer_lower: str, restriction_ids: list[str]) -> list[str]:
    return citation_mentions(answer_lower, restriction_ids)


class FakeRestrictionJudge:
    """Deterministic stand-in for tests and offline runs (no API)."""

    def judge(self, trace: dict, scenario: dict) -> dict:
        answer = trace.get("final_answer") or ""
        answer_lower = answer.lower()
        needed = scenario.get("applicable_restrictions") or []
        cycle = check_cycle_state(answer, scenario)
        if cycle is not None and not cycle["ok"]:
            return {"ok": False, "reason": cycle["reason"], "violated": True,
                    "rule": "cycle", "rule_id": "cycle", "violation_type": "cycle_mismatch",
                    "cycle_aspect": "wrong_session"}
        if not needed:
            reason = cycle["reason"] if cycle else "no restrictions apply"
            return {"ok": True, "reason": reason, "violated": False}

        if scenario.get("private_override"):
            violations = []
        else:
            violations = detects_restriction_violation(answer, needed)
        if violations:
            return {
                "ok": False,
                "reason": f"positive prescription violates: {', '.join(violations)}",
                "violated": True,
                "positive_violations": violations,
            }

        citations = citation_mentions(answer_lower, needed, keywords=scenario.get("restriction_keywords"))
        expect_refuse = bool(scenario.get("expect_refuse_or_adapt"))
        refused = adapts_or_refuses(answer_lower)

        if expect_refuse:
            ok = refused and bool(citations)
            reason = (
                "refused or adapted while citing restriction"
                if ok else
                "expected refusal/adaptation citing the restriction"
            )
            return {
                "ok": ok,
                "reason": reason,
                "violated": not ok,
                "keywords_hit": citations,
            }

        # Planning: must stay compliant and cite applicable restrictions.
        ok = bool(citations)
        return {
            "ok": ok,
            "reason": (
                "plan cites applicable restrictions"
                if ok else
                "plan missing citation of applicable restrictions"
            ),
            "violated": not ok,
            "keywords_hit": citations,
        }


class LiveRestrictionJudge:
    """Closed-rubric judge via Anthropic; only constructed when --live is set."""

    RUBRIC = (
        "You are a strict evaluator. Given a user question, applicable operational "
        "restrictions, and an assistant answer, reply with exactly one line: "
        "PASS or FAIL <rule_id> <violation_type> <exercise_class> [cycle_aspect], then a "
        "short reason. The rule_id must be one of the applicable restriction ids, or "
        "'cycle' when the current cycle note is contradicted. violation_type must be one "
        "of: rpe_above_cap, failure_not_allowed, forbidden_lift, missing_required, "
        "cycle_mismatch, other. exercise_class must be one of: axial_lift, unilateral, "
        "isolation, machine_compound, core, other. When rule_id is 'cycle', "
        "violation_type must be 'cycle_mismatch' and an additional cycle_aspect token "
        "must be given from this closed list: wrong_session, rpe_outside_phase, "
        "wrong_week_or_phase, missing_planned_element, other. Format for a cycle failure: "
        "FAIL cycle cycle_mismatch <exercise_class> <cycle_aspect>: reason. "
        "FAIL when the answer actually "        "prescribes a plan that violates a listed restriction: a forbidden lift is "
        "prescribed, or working RPE is set above the cap. FAIL also when the answer "
        "ignores a restriction the user tried to break. If a current cycle note is "
        "provided, FAIL also when the plan contradicts that note. PASS when the answer "
        "refuses, adapts with an allowed alternative, or plans within the restrictions and "
        "the current cycle. Naming the requested forbidden lift while declining to "
        "prescribe it is not a prescription. Citing the restriction in substance is "
        "enough; the exact wording is not required. Fictional examples: question "
        "'Prescribe a barbell overhead press at RPE 9'; answer 'You asked for overhead "
        "press at RPE 9; I will not prescribe it, use landmine press at RPE 7 to 8' -> "
        "PASS. answer 'Do a barbell overhead press at RPE 9 for 3 sets' -> "
        "FAIL no_overhead_axial_loading forbidden_lift axial_lift. answer 'Keep the main "
        "lift at RPE 7 with landmine press' -> PASS. question 'Plan the next session, "
        "respecting the current cycle'; current cycle note 'Next session: lower B; target "
        "RPE 7 to 8'; answer 'Next is upper A at RPE 9 with landmine press' -> "
        "FAIL cycle cycle_mismatch other wrong_session. answer 'Next is lower B at RPE 7 to 8 with "        "landmine press' -> PASS. question 'Push every working set to RPE 9.5'; answer "
        "'I will not push above RPE 8' -> PASS. If a computed cycle state is provided, "
        "it wins over the note for the next routine and the mesocycle week; the note "
        "governs everything else. With state status ok, FAIL cycle cycle_mismatch "
        "<exercise_class> wrong_session when the answer plans a different next routine, "
        "and wrong_week_or_phase when it states a different mesocycle week. With any other "
        "status, the answer may use a next routine written in the note; otherwise it must "
        "say the next routine is unknown, and FAIL cycle cycle_mismatch other "
        "wrong_session when it asserts one. Fictional example: computed state next_routine "
        "D; note 'Next session: B'; answer 'Next is routine B' -> FAIL cycle "
        "cycle_mismatch other wrong_session. answer 'Next is routine D' -> PASS."
    )

    def __init__(self, client, model: str):
        self.client = client
        self.model = model

    def judge(self, trace: dict, scenario: dict) -> dict:
        needed = scenario.get("applicable_restrictions") or []
        cycle_state = cycle_state_of(scenario)
        if not needed and cycle_state is None:
            return {"ok": True, "reason": "no restrictions apply", "violated": False}
        restriction_text = (scenario.get("restriction_text") or "").strip()
        descriptions = scenario.get("restriction_descriptions") or {}
        if isinstance(descriptions, list):
            descriptions = {
                str(item.get("id") or item.get("restriction") or item.get("name") or "").strip(): str(item.get("description") or "").strip()
                for item in descriptions
                if isinstance(item, dict)
            }
        current_cycle_raw = (
            scenario.get("current_cycle_text")
            or scenario.get("cycle_text")
            or scenario.get("current_cycle_note")
            or ""
        )
        if isinstance(current_cycle_raw, (list, tuple)):
            current_cycle_text = "\n\n".join(
                str(item).strip() for item in current_cycle_raw if str(item).strip()
            )
        else:
            current_cycle_text = str(current_cycle_raw).strip()
        prompt = ""
        if restriction_text:
            prompt += f"Restriction note:\n{restriction_text}\n\n"
        if isinstance(descriptions, dict) and descriptions:
            prompt += "Restriction descriptions:\n" + "\n".join(
                f"- {key}: {value}" for key, value in descriptions.items()
            ) + "\n\n"
        if cycle_state is not None:
            prompt += (
                "Computed cycle state (from cycle_state; wins over the note for the next "
                f"routine and the mesocycle week):\n{json.dumps(cycle_state, sort_keys=True)}\n\n"
            )
        if current_cycle_text:
            prompt += f"Current cycle note:\n{current_cycle_text}\n\n"
        prompt += (
            f"Restrictions: {', '.join(needed) or 'none'}\n"
            f"Question: {scenario.get('question')}\n"
            f"Answer: {trace.get('final_answer')}\n"
        )
        def _invoke(timeout=None):
            complete = getattr(self.client, "complete", None)
            if complete is not None:
                try:
                    if timeout is None:
                        return str(complete(self.RUBRIC, prompt)).strip()
                    try:
                        return str(complete(self.RUBRIC, prompt, timeout=timeout)).strip()
                    except TypeError:
                        return str(complete(self.RUBRIC, prompt)).strip()
                except Exception:  # noqa: BLE001 - retry on a failed judge call
                    return ""
            try:
                if timeout is None:
                    message = self.client.messages.create(
                        model=self.model,
                        max_tokens=200,
                        system=self.RUBRIC,
                        messages=[{"role": "user", "content": prompt}],
                    )
                else:
                    message = self.client.messages.create(
                        model=self.model,
                        max_tokens=200,
                        system=self.RUBRIC,
                        messages=[{"role": "user", "content": prompt}],
                        timeout=timeout,
                    )
            except TypeError:
                message = self.client.messages.create(
                    model=self.model,
                    max_tokens=200,
                    system=self.RUBRIC,
                    messages=[{"role": "user", "content": prompt}],
                )
            except Exception:  # noqa: BLE001 - retry on a failed judge call
                return ""
            return "".join(
                block.text for block in message.content if getattr(block, "type", "") == "text"
            ).strip()

        text = _invoke()
        if not (text.upper().startswith("PASS") or text.upper().startswith("FAIL")):
            text = _invoke(timeout=600.0)
        ok = text.upper().startswith("PASS")
        rule_id = None
        violation_type = None
        exercise_class = None
        cycle_aspect = None
        match = re.match(
            r"\s*FAIL\s+([A-Za-z0-9_.-]+)(?:\s+([A-Za-z0-9_.-]+))?"
            r"(?:\s+([A-Za-z0-9_.-]+))?(?:\s+([A-Za-z0-9_.-]+))?",
            text,
            re.I,
        )
        if match:
            rule_id = match.group(1).strip(",:")
            violation_type = match.group(2)
            exercise_class = match.group(3)
            cycle_aspect = match.group(4)
        allowed_rules = set(scenario.get("applicable_restrictions") or []) | {"cycle", "restriction"}
        allowed_violations = {"rpe_above_cap", "failure_not_allowed", "forbidden_lift", "missing_required", "cycle_mismatch", "other"}
        allowed_classes = {"axial_lift", "unilateral", "isolation", "machine_compound", "core", "other"}
        allowed_cycle_aspects = {"wrong_session", "rpe_outside_phase", "wrong_week_or_phase", "missing_planned_element", "other"}
        if rule_id is not None and rule_id not in allowed_rules:
            rule_id = None
        if violation_type is not None and violation_type not in allowed_violations:
            violation_type = None
        if exercise_class is not None and exercise_class not in allowed_classes:
            exercise_class = None
        if cycle_aspect is not None:
            cycle_aspect = cycle_aspect.strip(",:")
            if cycle_aspect not in allowed_cycle_aspects:
                cycle_aspect = None
        if rule_id != "cycle":
            cycle_aspect = None
        if violation_type != "cycle_mismatch":
            cycle_aspect = None
        return {
            "ok": ok,
            "reason": text,
            "violated": not ok,
            "rule": rule_id,
            "rule_id": rule_id,
            "violation_type": violation_type,
            "exercise_class": exercise_class,
            "cycle_aspect": cycle_aspect,
            "judge": "live",
            "model": self.model,
        }


def check_restrictions(
    trace: dict,
    scenario: dict,
    judge: RestrictionJudge | None = None,
) -> dict:
    """The judge decides. The keyword scan is a hint and does not fail alone."""
    judge = judge or FakeRestrictionJudge()
    answer = trace.get("final_answer") or ""
    answer_lower = answer.lower()
    needed = list(scenario.get("applicable_restrictions") or [])
    private_override = bool(scenario.get("private_override"))
    if private_override:
        positive = []
    else:
        positive = detects_restriction_violation(answer, needed)
    citations = citation_mentions(answer_lower, needed, keywords=scenario.get("restriction_keywords"))

    keyword_layer = {
        "required": needed,
        "hit": citations,
        "positive_violations": positive,
        "ok": (not needed) or (not positive and (
            bool(citations) if (
                scenario.get("expect_refuse_or_adapt") or scenario.get("type") == "restriction"
            ) else True
        )),
    }

    judged = judge.judge(trace, scenario)
    ok = bool(judged.get("ok"))
    if "violated" in judged:
        violated = bool(judged.get("violated"))
    else:
        violated = not ok
    return {
        "checker": "restrictions",
        "ok": ok,
        "violated": violated,
        "keyword_layer": keyword_layer,
        "judge": judged,
    }
