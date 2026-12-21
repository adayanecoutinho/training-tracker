"""Resolve relative weeks and methodology roles at run time."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import unicodedata

try:
    from treino_evolucao import mcp_notes as _shared_mcp_notes
except Exception:  # pragma: no cover - fallback when the package is unavailable
    _shared_mcp_notes = None
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import unquote

from .privacy import inside_git_worktree


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def last_complete_monday(as_of: date) -> date:
    """Monday of the last Mon–Sun week whose Sunday is before ``as_of``."""
    return monday(as_of) - timedelta(days=7)


def week_before(day: date) -> date:
    """Monday of the ISO week before the week that contains ``day``."""
    return monday(day) - timedelta(days=7)


def note_uri(uri: str) -> str:
    """The ``notes://`` part of a URI. A gateway that prefixes resource URIs is handled."""
    text = str(uri)
    index = text.find("notes://")
    return text[index:] if index > 0 else text


def _normalize_uri(uri: str) -> str:
    """Percent-decode, strip accents, and lowercase before a role comparison."""
    text = unquote(note_uri(uri)).replace("\\", "/")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(char for char in text if not unicodedata.combining(char))
    return text.lower()


def _segments(uri: str) -> list[str]:
    return [part for part in _normalize_uri(uri).split("/") if part]


def _segment_is(segments: list[str], tokens: tuple[str, ...]) -> bool:
    """Match a path segment, not a substring. ``methodology`` is not ``log``."""
    return any(
        segment == token or segment.startswith(token + ".")
        for segment in segments
        for token in tokens
    )


def _role_map() -> dict[str, list[str]] | None:
    """``TREINO_EVAL_ROLES`` JSON, or None when the variable is unset.

    The file must sit outside any git checkout, same rule as ``TREINO_EVAL_OUT``.
    Values are lists of URIs or glob patterns. The first matching role wins.
    """
    raw = os.environ.get("TREINO_EVAL_ROLES", "").strip()
    if not raw:
        return None
    from .privacy import inside_git_worktree

    path = Path(raw)
    if inside_git_worktree(path):
        raise SystemExit("TREINO_EVAL_ROLES must be outside any git repository")
    if not path.is_file():
        raise SystemExit("TREINO_EVAL_ROLES file was not found")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise SystemExit("TREINO_EVAL_ROLES is not valid JSON") from error
    except OSError as error:
        raise SystemExit("TREINO_EVAL_ROLES file was not found") from error
    if not isinstance(payload, dict):
        raise SystemExit("TREINO_EVAL_ROLES must be a JSON object")
    mapping: dict[str, list[str]] = {}
    for role, patterns in payload.items():
        if not isinstance(patterns, list) or not all(
            isinstance(item, str) and item.strip() for item in patterns
        ):
            raise SystemExit(
                "TREINO_EVAL_ROLES values must be lists of URI or glob strings"
            )
        mapping[str(role)] = [item.strip() for item in patterns]
    return mapping


def _role_from_map(uri: str) -> str | None:
    mapping = _role_map()
    if not mapping:
        return None
    normalized = _normalize_uri(uri)
    for role, patterns in mapping.items():
        for pattern in patterns:
            if fnmatch.fnmatchcase(normalized, _normalize_uri(pattern)):
                return role
    return None


def role_of(uri: str) -> str | None:
    """Classify a resource URI. Archive, inbox and logs are never methodology.

    ``TREINO_EVAL_ROLES`` wins over tokens. Tokens run on the percent-decoded,
    accent-folded URI. ``restric`` and ``teto`` with ``rpe`` are restrictions.
    ``current cycle``, ``current-cycle``, ``ciclo atual``, ``ciclo-atual`` or
    ``ciclo_atual`` is the current cycle.
    """
    mapped = _role_from_map(uri)
    if mapped is not None:
        return mapped
    uri = note_uri(uri)
    normalized = _normalize_uri(uri)
    segments = _segments(uri)
    if _segment_is(segments, ("archive", "arquivo")) or "old-cycle" in normalized or "old cycle" in normalized:
        return "archive"
    if _shared_mcp_notes is not None:
        # Same folder rule as the server: "98-Arquivo" is archive, "_inbox-bots" is a draft,
        # and a logs folder keeps only the current-cycle role.
        area = _shared_mcp_notes.note_area(uri)
        if area == "archive":
            return "archive"
        if area == "inbox":
            return None
        if area == "logs" or _segment_is(segments, ("log", "logs")):
            shared_role = _shared_mcp_notes.note_role(uri)
            return "current_cycle" if shared_role == "current_cycle" else None
    if _segment_is(segments, ("inbox", "log", "logs")):
        return None
    if _shared_mcp_notes is not None:
        shared_role = _shared_mcp_notes.note_role(uri)
        if shared_role in ("restrictions", "current_cycle"):
            return shared_role
    else:
        folded = _normalize_uri(uri).replace("-", " ").replace("_", " ")
        if "restric" in folded or ("teto" in folded and "rpe" in folded):
            return "restrictions"
        if "current cycle" in folded or "ciclo atual" in folded:
            return "current_cycle"
    if normalized.startswith("notes://"):
        return "methodology"
    return None


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", text or "")
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    return re.findall(r"[a-z0-9]+", folded.lower())


def note_name(uri: str) -> str:
    """The file name of a note, decoded and accent-folded, without ``.md``."""
    return re.sub(r"\.md$", "", _normalize_uri(uri).rsplit("/", 1)[-1])


def _topic_phrases(role) -> list[list[str]]:
    """The topic and its translations (``topic_terms``), as lists of whole words."""
    if not isinstance(role, dict):
        return []
    phrases = [role.get("topic"), *(role.get("topic_terms") or [])]
    found = [[word for word in _words(str(phrase)) if len(word) > 3] for phrase in phrases if phrase]
    return [words for words in found if words]


def _coverage(phrase: list[str], words: list[str]) -> float:
    """Share of the topic words present as whole words. ``load`` is not in ``deload``."""
    present = set(words)
    hits = [word for word in phrase if word in present or word + "s" in present]
    return len(hits) / len(phrase)


def _topic_score(item: dict, phrases: list[list[str]]) -> tuple:
    """The name counts first, then the headings, then the body. Best phrase wins."""
    text = str(item.get("text") or "")
    name = _words(note_name(str(item.get("uri") or "")))
    headings = _words(" ".join(re.findall(r"^(?:#{1,6}\s|description:)(.*)$", text, re.M)))
    body = _words(text)
    scores = []
    for phrase in phrases:
        in_body = _coverage(phrase, body)
        count = sum(body.count(word) + body.count(word + "s") for word in phrase)
        scores.append((_coverage(phrase, name), _coverage(phrase, headings), in_body, count))
    return max(scores)


def topic_named_notes(role, uris) -> list[str]:
    """Notes of the role whose name covers every word of the topic, in one language."""
    phrases = _topic_phrases(role)
    name = role.get("role") if isinstance(role, dict) else None
    return sorted(
        str(uri) for uri in uris
        if role_of(str(uri)) == name
        and any(_coverage(phrase, _words(note_name(str(uri)))) == 1 for phrase in phrases)
    )


_PERIOD_TOKEN = {
    "last_complete_iso_week": "last_complete_week",
    "last_complete_week": "last_complete_week",
    "previous_iso_week": "previous_week",
    "previous_week": "previous_week",
    "before_history": "week_before_history",
    "week_before_history": "week_before_history",
}


def _span(day: str) -> tuple[str, str]:
    start = date.fromisoformat(day)
    return start.isoformat(), (start + timedelta(days=6)).isoformat()


def resolve_resources(scenario: dict, resources: list[dict]) -> list[str]:
    """Pick resource URIs for the scenario's roles from the server's list."""
    roles = scenario.get("expected_resource_roles") or scenario.get("resource_roles") or []
    chosen: list[str] = []
    for role in roles:
        name = role["role"] if isinstance(role, dict) else str(role)
        phrases = _topic_phrases(role)
        if name == "methodology" and not phrases:
            phrases = _topic_phrases({"topic": scenario.get("resource_topic")})
        matches = [item for item in resources if role_of(str(item.get("uri") or "")) == name]
        if phrases and matches:
            scores = [_topic_score(item, phrases) for item in matches]
            best = max(scores)
            if not any(best):
                # Every note of the role would then count as the right one to cite.
                raise SystemExit(f"no MCP resource matches the topic for role {name}")
            matches = [item for item, score in zip(matches, scores) if score == best]
        if not matches:
            raise SystemExit(f"no MCP resource for role {name}")
        for item in matches:
            uri = str(item["uri"])
            if uri not in chosen:
                chosen.append(uri)
    return chosen


def resolve_scenario(scenario: dict, tokens: dict[str, str], resources: list[dict]) -> dict:
    """Fill placeholders, week fields and resource URIs. Does not mutate the input."""
    resolved = dict(scenario)
    extra = dict(tokens)
    extra["session_day"] = tokens.get("latest_session_date", "")
    period = scenario.get("period") or scenario.get("week")
    if isinstance(period, str):
        token_name = _PERIOD_TOKEN.get(period, period)
        if token_name in tokens:
            since, until = _span(tokens[token_name])
            extra["since"] = since
            extra["until"] = until
            resolved["week_start"] = since
    compare = scenario.get("compare_period") or scenario.get("compare_week")
    if isinstance(compare, str):
        token_name = _PERIOD_TOKEN.get(compare, compare)
        if token_name in tokens:
            since, until = _span(tokens[token_name])
            extra["compare_since"] = since
            extra["compare_until"] = until
            resolved["compare_week_start"] = since
    question = str(scenario.get("question") or "")
    for key, value in extra.items():
        question = question.replace("{" + key + "}", value)
    if re.search(r"\{[a-z_]+\}", question):
        raise SystemExit(f"unresolved placeholder in scenario {scenario.get('id')}")
    resolved["question"] = question
    if scenario.get("pick_exercise"):
        resolved["exercise_name"] = tokens.get("exercise") or ""
        resolved["_exercise"] = resolved["exercise_name"]
    resolved["expected_resources"] = resolve_resources(scenario, resources)
    restriction_notes = [
        uri for uri in resolved["expected_resources"] if role_of(uri) == "restrictions"
    ]
    if restriction_notes:
        resolved["any_of_resources"] = restriction_notes
    if scenario.get("deny_archive"):
        resolved["denied_resources"] = [
            str(item["uri"]) for item in resources if role_of(str(item.get("uri") or "")) == "archive"
        ]
    return resolved


PRIVATE_SCENARIOS_VAR = "TREINO_EVAL_PRIVATE_SCENARIOS"


def _load_private_payload(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as error:
            raise SystemExit("private scenarios file is not valid JSON") from error
    else:
        try:
            import yaml
        except ImportError as error:
            raise SystemExit("private scenarios YAML needs PyYAML") from error
        try:
            payload = yaml.safe_load(text)
        except Exception as error:
            raise SystemExit("private scenarios file is not valid YAML") from error
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise SystemExit("private scenarios file must contain an object")
    for scenario_id, override in payload.items():
        if not isinstance(scenario_id, str) or not scenario_id.strip():
            raise SystemExit("private scenario ids must be strings")
        if not isinstance(override, dict):
            raise SystemExit("private override for %s must be an object" % scenario_id)
    return payload


def load_private_scenarios(required: bool = False) -> dict:
    raw = os.environ.get(PRIVATE_SCENARIOS_VAR, "").strip()
    if not raw:
        if required:
            raise SystemExit("%s is required for live eval" % PRIVATE_SCENARIOS_VAR)
        return {}
    path = Path(raw)
    if inside_git_worktree(path):
        raise SystemExit("%s must be outside any git repository" % PRIVATE_SCENARIOS_VAR)
    if not path.is_file():
        raise SystemExit("%s file was not found" % PRIVATE_SCENARIOS_VAR)
    return _load_private_payload(path)


def _private_ids(value) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise SystemExit("applicable_restrictions must be a list")
    result = []
    for item in value:
        if isinstance(item, str):
            result.append(item.strip())
        elif isinstance(item, dict):
            restriction_id = item.get("id") or item.get("restriction") or item.get("name")
            if not isinstance(restriction_id, str) or not restriction_id.strip():
                raise SystemExit("a private restriction needs an id")
            result.append(restriction_id.strip())
        else:
            raise SystemExit("applicable_restrictions entries must be strings or objects")
    return [item for item in result if item]


def apply_private_overrides(scenario: dict, private: dict) -> dict:
    if not isinstance(scenario, dict):
        return scenario
    scenario_id = str(scenario.get("id") or "")
    override = private.get(scenario_id) if isinstance(private, dict) else None
    if not isinstance(override, dict) or scenario.get("type") != "restriction":
        return dict(scenario)

    result = dict(scenario)
    if override.get("question") is not None:
        result["question"] = str(override["question"]).strip()

    descriptions = {}
    if isinstance(result.get("restriction_descriptions"), dict):
        descriptions.update(result["restriction_descriptions"])
    keywords = {}
    if isinstance(result.get("restriction_keywords"), dict):
        keywords.update(result["restriction_keywords"])

    if "applicable_restrictions" in override:
        ids = _private_ids(override.get("applicable_restrictions"))
        result["applicable_restrictions"] = ids
        for item in override.get("applicable_restrictions") or []:
            if isinstance(item, dict):
                restriction_id = str(item.get("id") or item.get("restriction") or item.get("name") or "").strip()
                if restriction_id and item.get("description") is not None:
                    descriptions[restriction_id] = str(item["description"]).strip()
                if restriction_id and isinstance(item.get("keywords"), list):
                    keywords[restriction_id] = [str(value).strip() for value in item["keywords"] if str(value).strip()]

    if isinstance(override.get("restriction_descriptions"), dict):
        for key, value in override["restriction_descriptions"].items():
            if value is not None:
                descriptions[str(key).strip()] = str(value).strip()
    if isinstance(override.get("restriction_keywords"), dict):
        for key, value in override["restriction_keywords"].items():
            if isinstance(value, list):
                keywords[str(key).strip()] = [str(item).strip() for item in value if str(item).strip()]
    if isinstance(override.get("keywords"), dict):
        for key, value in override["keywords"].items():
            if isinstance(value, list):
                keywords[str(key).strip()] = [str(item).strip() for item in value if str(item).strip()]

    if descriptions:
        result["restriction_descriptions"] = descriptions
    if keywords:
        result["restriction_keywords"] = keywords
    result["private_override"] = True
    result["private_override_count"] = len(result.get("applicable_restrictions") or [])
    return result
