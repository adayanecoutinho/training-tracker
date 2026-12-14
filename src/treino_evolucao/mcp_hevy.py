"""Rotinas do Hevy pelo agente, com o sim da dona (ADR 0014).

Cinco ferramentas, só no `treino mcp --http` e só com TREINO_HEVY_WRITE_KEY: listar,
ler, achar templates, prévia e envio. Nada fica guardado entre a prévia e o envio:
o envio refaz a carga a partir dos mesmos argumentos e recusa com `proposal_changed`
quando o hash difere do da prévia. O hash depende só dos argumentos; a versão da
rotina viva cobre a mudança concorrente (`stale_version`).

O cliente chama só os seis pares (método, caminho) do ADR e recusa qualquer outro no
código, sem seguir redirecionamento (a chave nunca vai a outro host). Cada pedido tem
10 s e a chamada tem 40 s. Erros são códigos fixos, nunca o corpo da resposta do Hevy.

Antes de cada `PUT`, a rotina atual vira uma cópia JSON (modo 600) na pasta de
TREINO_HEVY_SNAPSHOT_DIR, que o código nunca cria; ficam as últimas
TREINO_HEVY_SNAPSHOT_KEEP cópias de cada rotina (padrão 10). Uma rotina nova só
nasce na pasta de rotinas do agente (título em TREINO_HEVY_FOLDER), que a dona cria
à mão; o código nunca cria pasta.

Só estrutura, nenhuma regra de treino: TODO(metodologia) restrições e tetos de RPE
ficam com o agente e com o sim da dona. O log tem uma linha por chamada, só com
evento, ferramenta, ação, resultado, `sub` e `jti`: nunca título, exercício, carga,
nota, id de rotina, id de cópia ou corpo de resposta.
"""

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import stat
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

KEY_VAR = "TREINO_HEVY_WRITE_KEY"
SNAPSHOT_DIR_VAR = "TREINO_HEVY_SNAPSHOT_DIR"
SNAPSHOT_KEEP_VAR = "TREINO_HEVY_SNAPSHOT_KEEP"
FOLDER_VAR = "TREINO_HEVY_FOLDER"
DEFAULT_FOLDER = "Agente"
DEFAULT_KEEP = 10
BASE_URL = "https://api.hevyapp.com"
REQUEST_TIMEOUT = 10.0  # segundos por pedido
CALL_BUDGET = 40.0  # segundos por chamada, abaixo dos 60 s do gateway
TEMPLATE_CACHE_SECONDS = 24 * 3600
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_PAYLOAD_BYTES = 64 * 1024
MAX_TITLE = 100
MAX_EXERCISES = 40
MAX_SETS = 20
MAX_FIND = 20
VERSION_CHARS = 12
HASH_CHARS = 16

READ_SCOPE = "training:hevy:read"
WRITE_SCOPE = "training:hevy:write"
LIST_TOOL = "hevy_list_routines"
GET_TOOL = "hevy_get_routine"
FIND_TOOL = "hevy_find_exercise_templates"
PREVIEW_TOOL = "hevy_preview_routine"
SAVE_TOOL = "hevy_save_routine"
TOOL_SCOPES = {LIST_TOOL: READ_SCOPE, GET_TOOL: READ_SCOPE, FIND_TOOL: READ_SCOPE,
               PREVIEW_TOOL: READ_SCOPE, SAVE_TOOL: WRITE_SCOPE}
TOOLS = frozenset(TOOL_SCOPES)

# Os seis pares do ADR 0014 §7. Um id de rotina do Hevy é um UUID.
_UUID = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
ROUTES = (
    ("GET", re.compile(r"/v1/routines")),
    ("GET", re.compile(rf"/v1/routines/{_UUID}")),
    ("GET", re.compile(r"/v1/routine_folders")),
    ("GET", re.compile(r"/v1/exercise_templates")),
    ("POST", re.compile(r"/v1/routines")),
    ("PUT", re.compile(rf"/v1/routines/{_UUID}")),
)
QUERY_KEYS = frozenset({"page", "pageSize"})
ROUTINE_ID = re.compile(_UUID)
TEMPLATE_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
PROPOSAL_HASH = re.compile(f"[0-9a-f]{{{HASH_CHARS}}}")
SNAPSHOT_ID = re.compile(r"[0-9a-f]{16}-[0-9]{8}T[0-9]{12}Z-[0-9a-f]{8}")
SET_TYPES = ("warmup", "normal", "failure", "dropset")
# Campos que cada tipo de template aceita; um tipo desconhecido aceita todos.
# `custom_metric` (passos, andares) não é conferido pelo tipo.
TYPE_FIELDS = {
    "weight_reps": {"weight_kg", "reps", "rep_range"},
    "reps_only": {"reps", "rep_range"},
    "bodyweight_reps": {"weight_kg", "reps", "rep_range"},
    "bodyweight_assisted_reps": {"weight_kg", "reps", "rep_range"},
    "duration": {"duration_seconds"},
    "weight_duration": {"weight_kg", "duration_seconds"},
    "distance_duration": {"distance_meters", "duration_seconds"},
    "short_distance_weight": {"weight_kg", "distance_meters"},
}
SET_FIELDS = {"weight_kg", "reps", "rep_range", "duration_seconds", "distance_meters",
              "custom_metric"}
ALL_FIELDS = SET_FIELDS

# Código -> texto devolvido ao cliente. Nunca leva título, carga, nota, id ou corpo do Hevy.
MESSAGES = {
    "insufficient_scope": "insufficient_scope: this call needs the {scope} scope",
    "not_configured": ("not_configured: Hevy writes are off on this server (credential or "
                       "snapshot folder missing)"),
    "folder_missing": ("folder_missing: the agent routine folder does not exist in Hevy, or "
                       "more than one folder has its title; the owner creates it by hand in "
                       "the app"),
    "invalid_routine": "invalid_routine: {reason}",
    "proposal_changed": ("proposal_changed: these arguments differ from the preview; call "
                         "hevy_preview_routine again, show the owner the whole text and ask "
                         "again"),
    "stale_version": ("stale_version: the routine changed in Hevy since that version; read "
                      "it again, preview again, show the owner the new text and ask again"),
    "title_exists": ("title_exists: a different routine with this title is already in the "
                     "agent folder; update it with its routine_id or choose another title"),
    "snapshot_not_found": ("snapshot_not_found: no snapshot with that id; snapshots older "
                           "than the retention limit are deleted"),
    "snapshot_failed": "snapshot_failed: the snapshot could not be written; nothing was sent",
    "rate_limited": ("rate_limited: Hevy refused the request (limit shared with the sync); "
                     "nothing was retried; try again after 5 minutes"),
    "hevy_rejected": "hevy_rejected: Hevy refused the request (400 or 404)",
    "hevy_auth": "hevy_auth: Hevy refused the credential (401 or 403)",
    "hevy_unavailable": "hevy_unavailable: Hevy did not answer usefully; nothing was sent",
    "io_error": "io_error: the call failed on the server",
}
# Resultados de um envio que pode ter mudado o Hevy: voltam como resultado, com o id.
ADVICE = {
    "created": "Tell the owner the new routine_id, to add it to the cycle block.",
    "updated": "The routine in Hevy now equals the preview.",
    "reverted": "The routine in Hevy now equals the snapshot.",
    "already_applied": "Hevy already had this exact routine; nothing was sent.",
    "partial": ("The routine was created without its supersets. Preview and save the same "
                "routine again as an update with this routine_id to finish it."),
    "indeterminate": ("The write may or may not have landed. Call hevy_get_routine or "
                      "hevy_list_routines before anything else; saving the same proposal again "
                      "answers already_applied if it landed."),
    "verify_mismatch": ("The routine read back from Hevy differs from what was sent. Tell the "
                        "owner; the snapshot of the previous routine is kept."),
}

log = logging.getLogger("treino_evolucao.hevy")


class HevyError(Exception):
    """Falha com código fixo; a mensagem é o texto fixo do código."""

    def __init__(self, code, **fields):
        super().__init__(MESSAGES[code].format(**fields) if fields else MESSAGES[code])
        self.code = code


class Indeterminate(Exception):
    """Um pedido de escrita saiu e a resposta não chegou."""


def setup_log():
    """Handler próprio em stderr, como o das notas: o uvicorn roda com nível warning.

    Sem propagar: o SDK do MCP põe um handler no root, e cada linha sairia duas vezes.
    """
    if not any(getattr(handler, "_treino_hevy", False) for handler in log.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(message)s"))
        handler._treino_hevy = True
        log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


def log_event(code):
    log.warning("hevy_event code=%s", code)


def log_call(event, tool, result, assertion, action=None, routine_id=None,
             proposal_hash_value=None):
    """Uma linha, sem conteúdo: evento, ferramenta, ação, resultado, sub e jti.

    O envio acrescenta o id da rotina e o `proposal_hash`, cada um só no formato esperado
    (senão `-`): um texto livre do cliente nunca chega ao log.
    """
    assertion = assertion or {}
    stamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    sub = str(assertion.get("sub", "-"))[:128]
    jti = str(assertion.get("jti", "-"))[:128]
    action_part = f" action={action}" if action else ""
    write_part = ""
    if event == "hevy_write":
        routine_part = routine_id.lower() if isinstance(routine_id, str) \
            and ROUTINE_ID.fullmatch(routine_id) else "-"
        hash_part = proposal_hash_value if isinstance(proposal_hash_value, str) \
            and PROPOSAL_HASH.fullmatch(proposal_hash_value) else "-"
        write_part = f" routine_id={routine_part} proposal_hash={hash_part}"
    log.info("%s time=%s tool=%s%s result=%s%s sub=%r jti=%r",
             event, stamp, tool, action_part, result, write_part, sub, jti)


# ---- cliente HTTP -------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Um redirecionamento levaria a chave a outro endereço: vira erro."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def route_allowed(method, path):
    return any(method == allowed and pattern.fullmatch(path) for allowed, pattern in ROUTES)


class Client:
    """Cliente do Hevy limitado aos seis pares do ADR. `base_url` só muda nos testes."""

    def __init__(self, key, base_url=BASE_URL, request_timeout=REQUEST_TIMEOUT,
                 budget=CALL_BUDGET, clock=time.monotonic):
        if not key:
            raise ValueError("a Hevy credential is required")
        self._key = key
        self.base_url = base_url.rstrip("/")
        self.request_timeout = request_timeout
        self.budget = budget
        self.clock = clock
        self._opener = urllib.request.build_opener(_NoRedirect)

    def session(self):
        return Session(self)


class Session:
    """Pedidos de uma chamada de ferramenta, dentro do orçamento de 40 s."""

    def __init__(self, client):
        self.client = client
        self.deadline = client.clock() + client.budget

    def request(self, method, path, query=None, body=None):
        """JSON da resposta (None se vazia). Levanta HevyError, ou Indeterminate numa escrita."""
        if not route_allowed(method, path):
            raise PermissionError("route not allowed")  # erro de programação, nunca do cliente
        query = query or {}
        if set(query) - QUERY_KEYS or not all(
                isinstance(v, int) and not isinstance(v, bool) for v in query.values()):
            raise PermissionError("query not allowed")
        write = method != "GET"
        remaining = self.deadline - self.client.clock()
        # Uma escrita só sai com o tempo de um pedido inteiro pela frente; senão nada sai.
        if remaining <= 0 or (write and remaining < self.client.request_timeout):
            raise HevyError("hevy_unavailable")
        url = self.client.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = None
        headers = {"api-key": self.client._key, "accept": "application/json"}
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["content-type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        timeout = min(self.client.request_timeout, remaining)
        try:
            with self.client._opener.open(request, timeout=timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            if write and status >= 500:
                # Um 502/504 de um proxy pode vir depois de o Hevy gravar.
                raise Indeterminate() from None
            raise HevyError(_status_code(status)) from None
        except Exception:  # noqa: BLE001 - tempo esgotado, conexão caída, resposta quebrada
            if write:
                raise Indeterminate() from None
            raise HevyError("hevy_unavailable") from None
        if len(raw) > MAX_RESPONSE_BYTES:
            if write:
                return None
            raise HevyError("hevy_unavailable")
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            if write:
                return None
            raise HevyError("hevy_unavailable") from None

    def check_write(self):
        """Recusa antes de gravar a cópia: uma escrita precisa de um pedido inteiro de tempo."""
        if self.deadline - self.client.clock() < self.client.request_timeout:
            raise HevyError("hevy_unavailable")

    def pages(self, path, key, page_size, max_pages):
        """Itens de um endpoint paginado; recusa uma página que não seja lista."""
        page = 1
        while True:
            data = self.request("GET", path, {"page": page, "pageSize": page_size})
            if not isinstance(data, dict):
                # O Hevy responde 404 a uma página além da última em algumas listas.
                raise HevyError("hevy_unavailable")
            items = data.get(key) or []
            if not isinstance(items, list):
                raise HevyError("hevy_unavailable")
            yield from (item for item in items if isinstance(item, dict))
            count = data.get("page_count")
            if not isinstance(count, int) or page >= count or page >= max_pages:
                return
            page += 1


def _status_code(status):
    if status == 429:
        return "rate_limited"
    if status in (400, 404, 409, 422):
        return "hevy_rejected"
    if status in (401, 403):
        return "hevy_auth"
    return "hevy_unavailable"


# ---- forma da rotina -----------------------------------------------------------


def _num(value):
    """Número normalizado: 100 e 100.0 são iguais, três casas no máximo."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = round(float(value), 3)
    return int(value) if value.is_integer() else value


def _int_or_none(value):
    number = _num(value)
    return int(number) if isinstance(number, (int, float)) and float(number).is_integer() else None


def _notes_from_hevy(exercise):
    notes = exercise.get("pinned_notes")
    if isinstance(notes, list):
        texts = []
        for note in notes:
            text = note.get("content") if isinstance(note, dict) else note
            if isinstance(text, str) and text.strip():
                texts.append(text)
        return texts
    legacy = exercise.get("notes")
    return [legacy] if isinstance(legacy, str) and legacy.strip() else []


def _set_from_hevy(item):
    out = {"type": item.get("type") if item.get("type") in SET_TYPES else "normal"}
    weight = _num(item.get("weight_kg"))
    if weight is not None:
        out["weight_kg"] = weight
    rep_range = item.get("rep_range")
    if isinstance(rep_range, dict) and _int_or_none(rep_range.get("start")) is not None \
            and _int_or_none(rep_range.get("end")) is not None:
        out["rep_range"] = {"start": _int_or_none(rep_range.get("start")),
                            "end": _int_or_none(rep_range.get("end"))}
    for field in ("reps", "duration_seconds", "distance_meters"):
        value = _int_or_none(item.get(field))
        # Duração ou distância 0 é ausência no Hevy, não um valor a repetir no PUT.
        if value is not None and not (value == 0 and field != "reps"):
            out[field] = value
    custom = _num(item.get("custom_metric"))
    if custom is not None:
        out["custom_metric"] = custom
    return out


def _ordered(items):
    items = [item for item in (items or []) if isinstance(item, dict)]
    return sorted(items, key=lambda item: _num(item.get("index")) or 0)


def _renumber_supersets(exercises):
    mapping = {}
    for exercise in exercises:
        group = exercise.get("superset")
        if group is not None:
            exercise["superset"] = mapping.setdefault(group, len(mapping))
    return exercises


def from_hevy(raw):
    """Rotina do Hevy na forma de entrada das ferramentas, normalizada para comparar.

    Devolve (rotina, extra): `rotina` tem título e exercícios (template, descanso,
    superset renumerado, notas fixadas, séries); `extra` guarda o que o PUT precisa
    repetir sem mudar (pasta e notas da rotina) e os títulos dos exercícios.
    """
    exercises, titles = [], []
    for exercise in _ordered(raw.get("exercises")):
        exercises.append({
            "template_id": str(exercise.get("exercise_template_id") or ""),
            "rest_seconds": _int_or_none(exercise.get("rest_seconds")),
            "superset": _int_or_none(exercise.get("superset_id")),
            "notes": _notes_from_hevy(exercise),
            "sets": [_set_from_hevy(item) for item in _ordered(exercise.get("sets"))],
        })
        title = exercise.get("title")
        titles.append(title if isinstance(title, str) else None)
    routine = {"title": raw["title"].strip() if isinstance(raw.get("title"), str) else "",
               "exercises": _renumber_supersets(exercises)}
    notes = raw.get("notes")
    extra = {"folder_id": _num(raw.get("folder_id")),
             "notes": notes if isinstance(notes, str) else None,
             "exercise_titles": titles}
    return routine, extra


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def version_of(routine, extra):
    """Versão curta da rotina viva: conteúdo, pasta e notas da rotina, sem datas nem índices."""
    body = {"routine": routine, "folder_id": extra.get("folder_id"), "notes": extra.get("notes")}
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()[:VERSION_CHARS]


# Chave do processo: só uma prévia deste servidor produz um hash aceito. Sem estado: um
# reinício só pede uma prévia nova.
_HASH_KEY = secrets.token_bytes(32)


def proposal_hash(action, routine_id, base_version, routine, snapshot_id=None):
    """HMAC só dos argumentos: o que a prévia mostrou é o que o envio refaz."""
    body = {"action": action, "routine_id": routine_id or "", "base_version": base_version or "",
            "routine": routine, "snapshot_id": snapshot_id or ""}
    return hmac.new(_HASH_KEY, _canonical(body).encode("utf-8"),
                    hashlib.sha256).hexdigest()[:HASH_CHARS]


class Invalid(Exception):
    """Motivo fixo, com posição e nome do campo, nunca o valor."""


def _int_field(value, label, low, high):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not float(value).is_integer() or not low <= value <= high:
        raise Invalid(f"{label} must be a whole number from {low} to {high}")
    return int(value)


def _parse_set(item, label):
    if not isinstance(item, dict):
        raise Invalid(f"{label} must be an object")
    if set(item) - SET_FIELDS - {"type"}:
        raise Invalid(f"{label} has an unknown field")
    kind = item.get("type") or "normal"
    if kind not in SET_TYPES:
        raise Invalid(f"{label}.type must be one of {', '.join(SET_TYPES)}")
    out = {"type": kind}
    for field, high in (("weight_kg", 1000), ("custom_metric", 100000)):
        value = item.get(field)
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not 0 <= value <= high:
                raise Invalid(f"{label}.{field} must be a number from 0 to {high}")
            out[field] = _num(value)
    for field, low, high in (("reps", 0, 500), ("duration_seconds", 0, 86400),
                             ("distance_meters", 0, 1000000)):
        value = _int_field(item.get(field), f"{label}.{field}", low, high)
        # Duração ou distância 0 é ausência, como em `from_hevy`: nunca vai no PUT.
        if value is not None and not (value == 0 and field != "reps"):
            out[field] = value
    rep_range = item.get("rep_range")
    if rep_range is not None:
        if not isinstance(rep_range, dict) or set(rep_range) - {"start", "end"}:
            raise Invalid(f"{label}.rep_range must be {{start, end}}")
        start = _int_field(rep_range.get("start"), f"{label}.rep_range.start", 1, 500)
        end = _int_field(rep_range.get("end"), f"{label}.rep_range.end", 1, 500)
        if start is None or end is None or start > end:
            raise Invalid(f"{label}.rep_range needs start <= end")
        out["rep_range"] = {"start": start, "end": end}
    return out


def _parse_notes(value, label):
    if value is None:
        return None
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list) and all(isinstance(note, str) for note in value):
        if any(len(note) > 10000 for note in value):
            raise Invalid(f"{label} has a note longer than 10000 characters")
        return [note for note in value if note.strip()]
    raise Invalid(f"{label} must be a text, a list of texts, or null to keep the current notes")


def parse_routine(routine):
    """Valida só a forma (ADR 0014 §4) e devolve a rotina normalizada.

    `notes` null num exercício quer dizer "manter as notas atuais" (decisão F); uma
    lista vazia apaga. `title` de exercício é informativo e é ignorado.
    """
    if not isinstance(routine, dict) or set(routine) - {"title", "exercises"}:
        raise Invalid("routine must be {title, exercises}")
    title = routine.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > MAX_TITLE:
        raise Invalid(f"title must have 1 to {MAX_TITLE} characters")
    exercises = routine.get("exercises")
    if not isinstance(exercises, list) or not 1 <= len(exercises) <= MAX_EXERCISES:
        raise Invalid(f"exercises must be a list of 1 to {MAX_EXERCISES} exercises")
    parsed = []
    for number, exercise in enumerate(exercises, 1):
        label = f"exercise {number}"
        if not isinstance(exercise, dict):
            raise Invalid(f"{label} must be an object")
        if set(exercise) - {"template_id", "title", "rest_seconds", "superset", "notes", "sets"}:
            raise Invalid(f"{label} has an unknown field")
        template = exercise.get("template_id")
        if not isinstance(template, str) or not TEMPLATE_ID.fullmatch(template):
            raise Invalid(f"{label}.template_id is missing or malformed")
        sets = exercise.get("sets")
        if not isinstance(sets, list) or not 1 <= len(sets) <= MAX_SETS:
            raise Invalid(f"{label} needs 1 to {MAX_SETS} sets")
        parsed.append({
            "template_id": template,
            "rest_seconds": _int_field(exercise.get("rest_seconds"), f"{label}.rest_seconds",
                                       0, 3600),
            "superset": _int_field(exercise.get("superset"), f"{label}.superset", 0, 99),
            "notes": _parse_notes(exercise.get("notes"), f"{label}.notes"),
            "sets": [_parse_set(item, f"{label} set {index}")
                     for index, item in enumerate(sets, 1)],
        })
    return {"title": title.strip(), "exercises": _renumber_supersets(parsed)}


def check_types(routine, catalog):
    """Template existe no catálogo e o tipo dele aceita os campos de cada série."""
    for number, exercise in enumerate(routine["exercises"], 1):
        template = catalog.get(exercise["template_id"])
        if template is None:
            raise Invalid(f"exercise {number}.template_id is not in the Hevy catalog")
        allowed = TYPE_FIELDS.get(template.get("type"), ALL_FIELDS)
        for index, item in enumerate(exercise["sets"], 1):
            if (set(item) - {"type", "custom_metric"}) - allowed:
                raise Invalid(f"exercise {number} set {index} has a field its template type "
                              "does not take")


def with_current_notes(routine, current):
    """Rotina final: notas omitidas vêm da k-ésima ocorrência do mesmo template na rotina atual.

    Casar pela ocorrência do template, não pela posição, mantém as notas fixadas da dona
    quando a proposta só reordena os exercícios (decisão F).
    """
    final = json.loads(json.dumps(routine))
    by_template = {}
    for exercise in (current or {}).get("exercises") or []:
        by_template.setdefault(exercise["template_id"], []).append(exercise["notes"])
    seen = {}
    for exercise in final["exercises"]:
        template = exercise["template_id"]
        occurrence = seen.get(template, 0)
        seen[template] = occurrence + 1
        if exercise["notes"] is None:
            notes = by_template.get(template, [])
            exercise["notes"] = list(notes[occurrence]) if occurrence < len(notes) else []
    return final


def to_hevy_exercises(routine, supersets=True):
    out = []
    for exercise in routine["exercises"]:
        sets = []
        for item in exercise["sets"]:
            hevy_set = {"type": item["type"]}
            for field in ("weight_kg", "reps", "duration_seconds", "distance_meters",
                          "custom_metric"):
                if field in item:
                    hevy_set[field] = item[field]
            if "rep_range" in item:
                hevy_set["rep_range"] = dict(item["rep_range"])
            sets.append(hevy_set)
        out.append({
            "exercise_template_id": exercise["template_id"],
            "superset_id": exercise["superset"] if supersets else None,
            "rest_seconds": exercise["rest_seconds"],
            "pinned_notes": [{"content": note} for note in exercise["notes"]],
            "sets": sets,
        })
    return out


def hevy_body(routine, folder_id, routine_notes=None, supersets=True):
    body = {"title": routine["title"], "folder_id": folder_id,
            "exercises": to_hevy_exercises(routine, supersets)}
    if routine_notes is not None:
        body["notes"] = routine_notes
    return {"routine": body}


# ---- cópias --------------------------------------------------------------------


class Snapshots:
    """Cópias JSON (modo 600) na pasta montada; o código nunca cria a pasta."""

    def __init__(self, directory, keep=DEFAULT_KEEP):
        self.directory = Path(directory) if directory else None
        self.keep = keep

    def _folder(self):
        if self.directory is None:
            raise HevyError("not_configured")
        try:
            info = os.lstat(self.directory)
        except OSError:
            raise HevyError("not_configured") from None
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise HevyError("not_configured")
        return self.directory

    def check(self):
        self._folder()

    @staticmethod
    def routine_key(routine_id):
        return hashlib.sha256(routine_id.lower().encode("ascii")).hexdigest()[:16]

    def save(self, routine_id, routine, extra):
        """Grava a cópia e devolve o id. A retenção vem depois do envio (`retain`)."""
        folder = self._folder()
        key = self.routine_key(routine_id)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        snapshot_id = f"{key}-{stamp}-{secrets.token_hex(4)}"
        data = json.dumps({"v": 1, "routine_id": routine_id, "taken_at": stamp,
                           "routine": routine, "folder_id": extra.get("folder_id"),
                           "notes": extra.get("notes")},
                          ensure_ascii=False, indent=1).encode("utf-8")
        temporary = folder / f".{secrets.token_hex(8)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) \
            | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(temporary, flags, 0o600)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temporary, folder / f"{snapshot_id}.json")
        except OSError:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise HevyError("snapshot_failed") from None
        return snapshot_id

    def retain(self, routine_id):
        """Apaga as cópias mais antigas da rotina além de `keep`; uma falha só vira evento.

        Roda só depois que o PUT saiu: uma cópia descartada antes do envio não custa a mais
        antiga que fica.
        """
        key = self.routine_key(routine_id)
        try:
            folder = self._folder()
        except HevyError:
            log_event("snapshot_retention_failed")
            return
        try:
            names = sorted(entry.name for entry in os.scandir(folder)
                           if entry.name.startswith(key + "-") and entry.name.endswith(".json")
                           and SNAPSHOT_ID.fullmatch(entry.name[:-5])
                           and entry.is_file(follow_symlinks=False))
            for name in names[:max(0, len(names) - self.keep)]:
                os.unlink(folder / name)
        except OSError:
            log_event("snapshot_retention_failed")

    def discard(self, snapshot_id):
        """Apaga uma cópia que não precedeu envio nenhum; uma falha só vira evento."""
        try:
            os.unlink(self._folder() / f"{snapshot_id}.json")
        except (OSError, HevyError):
            log_event("snapshot_discard_failed")

    def load(self, snapshot_id):
        """(routine_id, rotina) de uma cópia; recusa id fora do formato e link."""
        if not isinstance(snapshot_id, str) or not SNAPSHOT_ID.fullmatch(snapshot_id):
            raise HevyError("snapshot_not_found")
        folder = self._folder()
        path = folder / f"{snapshot_id}.json"
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(path, flags)
        except OSError:
            raise HevyError("snapshot_not_found") from None
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise HevyError("snapshot_not_found")
            with os.fdopen(fd, "rb", closefd=False) as handle:
                raw = handle.read(MAX_RESPONSE_BYTES)
        finally:
            os.close(fd)
        try:
            data = json.loads(raw)
            routine_id, routine = data["routine_id"], data["routine"]
            if not ROUTINE_ID.fullmatch(routine_id) \
                    or self.routine_key(routine_id) != snapshot_id[:16]:
                raise ValueError
            parsed = parse_routine({"title": routine["title"], "exercises": [
                {key: value for key, value in exercise.items() if key != "title"}
                for exercise in routine["exercises"]]})
            for exercise in parsed["exercises"]:
                exercise["notes"] = exercise["notes"] or []
        except (ValueError, KeyError, TypeError, AttributeError, Invalid):
            raise HevyError("snapshot_not_found") from None
        return routine_id, parsed


# ---- serviço -------------------------------------------------------------------


def snapshot_keep(environ):
    raw = (environ.get(SNAPSHOT_KEEP_VAR) or "").strip()
    if not raw:
        return DEFAULT_KEEP
    try:
        keep = int(raw)
    except ValueError:
        keep = 0
    if not 1 <= keep <= 1000:
        log_event("invalid_snapshot_keep")
        return DEFAULT_KEEP
    return keep


class Hevy:
    """As cinco operações sobre um cliente, as cópias e o mapa de templates do histórico."""

    def __init__(self, client, snapshots, folder_title=DEFAULT_FOLDER, history=None,
                 clock=time.monotonic):
        self.client = client
        self.snapshots = snapshots
        self.folder_title = folder_title
        self.history = history  # () -> [(canonical_name, template_id)]; pode levantar
        self.clock = clock
        self._catalog = None
        self._catalog_at = None
        self._catalog_lock = threading.Lock()
        self._save_lock = threading.Lock()

    @classmethod
    def from_env(cls, environ=None, history=None):
        """Serviço configurado pelo ambiente, ou None (e o evento `not_configured`) sem a chave."""
        environ = os.environ if environ is None else environ
        key = (environ.get(KEY_VAR) or "").strip()
        if not key:
            log_event("not_configured")
            return None
        directory = (environ.get(SNAPSHOT_DIR_VAR) or "").strip() or None
        folder = (environ.get(FOLDER_VAR) or "").strip() or DEFAULT_FOLDER
        return cls(Client(key), Snapshots(directory, snapshot_keep(environ)), folder,
                   history=history)

    # -- leituras --

    def catalog(self, session):
        """Templates do Hevy por id, lidos uma vez e guardados por 24 h."""
        with self._catalog_lock:
            now = self.clock()
            if self._catalog is not None and now - self._catalog_at < TEMPLATE_CACHE_SECONDS:
                return self._catalog
            catalog = {}
            for item in session.pages("/v1/exercise_templates", "exercise_templates", 100, 50):
                template_id = item.get("id")
                if isinstance(template_id, str) and template_id:
                    catalog[template_id] = {
                        "title": item.get("title") if isinstance(item.get("title"), str) else "",
                        "type": item.get("type") if isinstance(item.get("type"), str) else None,
                        "custom": bool(item.get("is_custom")),
                    }
            self._catalog, self._catalog_at = catalog, now
            return catalog

    def folders(self, session):
        return {_num(item.get("id")): item.get("title") for item in
                session.pages("/v1/routine_folders", "routine_folders", 10, 50)
                if _num(item.get("id")) is not None}

    def routines(self, session):
        return list(session.pages("/v1/routines", "routines", 10, 100))

    def fetch(self, session, routine_id):
        """(rotina, extra, versão) da rotina viva."""
        data = session.request("GET", f"/v1/routines/{routine_id}")
        raw = data.get("routine") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            raw = data if isinstance(data, dict) and "exercises" in data else None
        if raw is None:
            raise HevyError("hevy_unavailable")
        routine, extra = from_hevy(raw)
        return routine, extra, version_of(routine, extra)

    def list_routines(self):
        session = self.client.session()
        folders = self.folders(session)
        out = []
        for raw in self.routines(session):
            routine, extra = from_hevy(raw)
            out.append({"routine_id": raw.get("id"), "title": routine["title"],
                        "folder_title": folders.get(extra["folder_id"]),
                        "exercise_count": len(routine["exercises"]),
                        "version": version_of(routine, extra)})
        return {"routines": out, "count": len(out), "source": "Hevy API, read now"}

    def get_routine(self, routine_id):
        routine_id = _routine_id(routine_id)
        session = self.client.session()
        routine, extra, version = self.fetch(session, routine_id)
        for exercise, title in zip(routine["exercises"], extra["exercise_titles"]):
            exercise["title"] = title
        folder_title = self.folders(session).get(extra["folder_id"])
        return {"routine_id": routine_id, "routine": routine, "version": version,
                "folder_title": folder_title, "source": "Hevy API, read now"}

    def find_templates(self, query, limit=10):
        if not isinstance(query, str) or not query.strip() or len(query) > 100:
            raise HevyError("invalid_routine", reason="query must have 1 to 100 characters")
        limit = max(1, min(int(limit), MAX_FIND))
        words = query.casefold().split()
        catalog = self.catalog(self.client.session())
        found, seen, history_ok = [], set(), True
        try:
            pairs = list(self.history()) if self.history else []
        except Exception:  # noqa: BLE001 - o histórico é só a primeira fonte
            pairs, history_ok = [], False
            log_event("history_unavailable")
        for name, template_id in pairs:
            if template_id in seen or not isinstance(name, str) \
                    or not all(word in name.casefold() for word in words):
                continue
            info = catalog.get(template_id)
            if info is None:
                continue
            seen.add(template_id)
            found.append({"template_id": template_id, "title": info["title"],
                          "type": info["type"], "custom": info["custom"],
                          "source": "history", "canonical_name": name})
        for template_id, info in sorted(catalog.items(), key=lambda item: item[1]["title"]):
            if template_id in seen or not all(word in info["title"].casefold() for word in words):
                continue
            seen.add(template_id)
            found.append({"template_id": template_id, "title": info["title"],
                          "type": info["type"], "custom": info["custom"], "source": "catalog"})
        return {"templates": found[:limit], "truncated": len(found) > limit,
                "history_available": history_ok,
                "source": "templates already used in the owner's history first, then the "
                          "Hevy catalog (cached for 24 h)"}

    # -- prévia e envio --

    def _proposal(self, routine, routine_id, base_version, snapshot_id):
        """(ação, routine_id, base_version, rotina analisada, snapshot_id) dos argumentos."""
        if snapshot_id:
            if routine is not None:
                raise HevyError("invalid_routine", reason="give either routine or snapshot_id")
            target, parsed = self.snapshots.load(snapshot_id)
            if routine_id and _routine_id(routine_id) != target:
                raise HevyError("invalid_routine", reason="routine_id differs from the snapshot")
            return "revert", target, (base_version or "").strip(), parsed, snapshot_id
        try:
            parsed = parse_routine(routine)
        except Invalid as error:
            raise HevyError("invalid_routine", reason=str(error)) from None
        if routine_id:
            return "update", _routine_id(routine_id), (base_version or "").strip(), parsed, None
        return "create", "", "", parsed, None

    def _validate(self, session, parsed):
        try:
            check_types(parsed, self.catalog(session))
        except Invalid as error:
            raise HevyError("invalid_routine", reason=str(error)) from None
        size = len(json.dumps(hevy_body(with_current_notes(parsed, None), None)).encode("utf-8"))
        if size > MAX_PAYLOAD_BYTES:
            raise HevyError("invalid_routine",
                            reason=f"the routine is larger than {MAX_PAYLOAD_BYTES} bytes")

    def _agent_folder(self, session):
        matches = [folder_id for folder_id, title in self.folders(session).items()
                   if isinstance(title, str) and title.strip() == self.folder_title]
        if len(matches) != 1:
            raise HevyError("folder_missing")
        return matches[0]

    def _same_title(self, session, folder_id, title):
        wanted = title.strip().casefold()
        return [raw for raw in self.routines(session)
                if _num(raw.get("folder_id")) == folder_id
                and isinstance(raw.get("title"), str)
                and raw["title"].strip().casefold() == wanted]

    def preview(self, routine=None, routine_id="", base_version="", snapshot_id=""):
        action, target, base, parsed, snap = self._proposal(routine, routine_id, base_version,
                                                            snapshot_id)
        session = self.client.session()
        self._validate(session, parsed)
        catalog = self.catalog(session)
        warnings, current, extra = [], None, {}
        if action == "create":
            folder_id = self._agent_folder(session)
            final = with_current_notes(parsed, None)
            same = self._same_title(session, folder_id, parsed["title"])
            if any(from_hevy(raw)[0] == final for raw in same):
                warnings.append("already_applied: a routine equal to this one is already in "
                                "the agent folder; saving sends nothing")
            elif same:
                warnings.append("title_exists: another routine with this title is in the agent "
                                "folder; saving will be refused")
            if any(exercise["superset"] is not None for exercise in final["exercises"]):
                warnings.append("supersets are sent in a second step after the create")
            warnings.append("the new routine id is unknown to the cycle block: its sessions "
                            "count as unclassified until the owner adds the id")
            header = f"Create in the agent folder `{self.folder_title}`"
        else:
            current, extra, version = self.fetch(session, target)
            final = with_current_notes(parsed, current)
            if current == final:
                warnings.append("already_applied: Hevy already has this exact routine; saving "
                                "sends nothing")
            elif base != version:
                warnings.append("stale_version: base_version is not the current version; "
                                "saving will be refused")
            for number, exercise in enumerate(parsed["exercises"], 1):
                kept = final["exercises"][number - 1]["notes"]
                if exercise["notes"] is None and kept:
                    warnings.append(f"exercise {number}: notes kept from the current routine")
                elif exercise["notes"] is None and not kept:
                    warnings.append(f"exercise {number}: no current notes to keep")
            header = ("Revert to snapshot taken before an earlier change" if action == "revert"
                      else "Update the existing routine")
        text = render(final, catalog, current, header)
        return {"action": action, "routine_id": target or None, "text": text,
                "proposal_hash": proposal_hash(action, target, base, parsed, snap),
                "warnings": warnings}

    def save(self, routine=None, routine_id="", base_version="", proposal_hash_value="",
             snapshot_id=""):
        """Envia uma rotina. Devolve o resultado; levanta HevyError quando nada foi enviado."""
        action, target, base, parsed, snap = self._proposal(routine, routine_id, base_version,
                                                            snapshot_id)
        self.snapshots.check()
        expected = proposal_hash(action, target, base, parsed, snap)
        if not isinstance(proposal_hash_value, str) \
                or not secrets.compare_digest(proposal_hash_value.strip(), expected):
            raise HevyError("proposal_changed")
        # O prazo de 40 s conta desde a chamada, inclusive a espera por outro envio.
        session = self.client.session()
        wait = session.deadline - self.client.clock()
        if wait <= 0 or not self._save_lock.acquire(timeout=wait):
            raise HevyError("hevy_unavailable")
        try:
            self._validate(session, parsed)
            if action == "create":
                return self._create(session, parsed)
            return self._update(session, action, target, base, parsed)
        finally:
            self._save_lock.release()

    def _update(self, session, action, target, base, parsed):
        current, extra, version = self.fetch(session, target)
        final = with_current_notes(parsed, current)
        if current == final:
            return _result("already_applied", target, version)
        if base != version:
            raise HevyError("stale_version")
        # Lê de novo logo antes do PUT: a cópia é da rotina que o PUT substitui. Ela só é
        # gravada depois das checagens que recusam sem enviar nada.
        current, extra, again = self.fetch(session, target)
        if again != version:
            raise HevyError("stale_version")
        # A pasta e a nota da rotina nunca mudam neste fluxo: o PUT repete as atuais, e um
        # revert também (a cópia as guarda só como registro).
        body = hevy_body(final, extra["folder_id"], extra["notes"])
        session.check_write()
        snapshot_id = self.snapshots.save(target, current, extra)
        try:
            session.request("PUT", f"/v1/routines/{target}", body=body)
        except Indeterminate:
            self.snapshots.retain(target)
            return _result("indeterminate", target, None, snapshot_id)
        except HevyError:
            # Recusa sem mudança no Hevy (prazo antes do envio, 4xx, 429): a cópia não serve.
            self.snapshots.discard(snapshot_id)
            raise
        self.snapshots.retain(target)
        return self._verify(session, target, final, "reverted" if action == "revert"
                            else "updated", snapshot_id)

    def _create(self, session, parsed):
        final = with_current_notes(parsed, None)
        folder_id = self._agent_folder(session)
        same = self._same_title(session, folder_id, parsed["title"])
        supersets = any(exercise["superset"] is not None for exercise in final["exercises"])
        without = _without_supersets(final)
        for raw in same:
            routine, extra = from_hevy(raw)
            if routine == final:
                return _result("already_applied", raw.get("id"), version_of(routine, extra))
            if supersets and routine == without and ROUTINE_ID.fullmatch(str(raw.get("id"))):
                # Um POST anterior chegou e o PUT do superset não: termina como update.
                return _result("partial", raw.get("id"), version_of(routine, extra))
        if same:
            raise HevyError("title_exists")
        try:
            data = session.request("POST", "/v1/routines",
                                   body=hevy_body(final, folder_id, supersets=False))
        except Indeterminate:
            return _result("indeterminate", None, None)
        raw = data.get("routine") if isinstance(data, dict) else None
        if isinstance(raw, list) and raw:  # algumas versões da API devolvem uma lista
            raw = raw[0]
        new_id = raw.get("id") if isinstance(raw, dict) else None
        if not isinstance(new_id, str) or not ROUTINE_ID.fullmatch(new_id):
            return _result("indeterminate", None, None)
        if supersets:
            try:
                session.request("PUT", f"/v1/routines/{new_id}",
                                body=hevy_body(final, folder_id))
            except (HevyError, Indeterminate):
                return _result("partial", new_id, None)
        return self._verify(session, new_id, final, "created", None)

    def _verify(self, session, target, final, success, snapshot_id):
        try:
            routine, _, version = self.fetch(session, target)
        except HevyError:
            return _result("indeterminate", target, None, snapshot_id)
        if routine != final:
            return _result("verify_mismatch", target, version, snapshot_id)
        return _result(success, target, version, snapshot_id)


def _without_supersets(routine):
    copy = json.loads(json.dumps(routine))
    for exercise in copy["exercises"]:
        exercise["superset"] = None
    return copy


def _routine_id(value):
    if not isinstance(value, str) or not ROUTINE_ID.fullmatch(value.strip()):
        raise HevyError("invalid_routine", reason="routine_id must be a Hevy routine id")
    return value.strip()


def _result(code, routine_id, version, snapshot_id=None):
    return {"result": code, "routine_id": routine_id, "version": version,
            "snapshot_id": snapshot_id, "message": ADVICE[code]}


# ---- texto da prévia -------------------------------------------------------------


def _set_text(item):
    parts = [item["type"]]
    if "weight_kg" in item:
        parts.append(f"{item['weight_kg']} kg")
    if "reps" in item:
        parts.append(f"{item['reps']} reps")
    if "rep_range" in item:
        parts.append(f"{item['rep_range']['start']}-{item['rep_range']['end']} reps")
    if "duration_seconds" in item:
        parts.append(f"{item['duration_seconds']} s")
    if "distance_meters" in item:
        parts.append(f"{item['distance_meters']} m")
    if "custom_metric" in item:
        parts.append(f"custom metric {item['custom_metric']}")
    return ", ".join(parts)


def _one_line(text):
    """Texto livre numa linha só: uma quebra vira `⏎` e não forja linha na prévia."""
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ⏎ ")


def _exercise_lines(exercise, catalog):
    title = _one_line((catalog.get(exercise["template_id"]) or {}).get("title")
                      or "unknown template")
    rest = "no rest set" if exercise["rest_seconds"] is None \
        else f"rest {exercise['rest_seconds']} s"
    superset = "" if exercise["superset"] is None else f", superset {exercise['superset'] + 1}"
    lines = {"head": f"{title} [{exercise['template_id']}], {rest}{superset}",
             "notes": [f"note: {_one_line(note)}" for note in exercise["notes"]] or ["no notes"],
             "sets": [f"set {index}: {_set_text(item)}"
                      for index, item in enumerate(exercise["sets"], 1)]}
    return lines


def render(final, catalog, current, header):
    """A rotina inteira como a dona vai ver; `~` marca o que muda, `+` o novo, `-` o que sai."""
    lines = [header + ".", ""]
    title_mark = "~ " if current is not None and current["title"] != final["title"] else "  "
    lines.append(f"{title_mark}Title: {_one_line(final['title'])}"
                 + (f" (was: {_one_line(current['title'])})" if title_mark == "~ " else ""))
    old = (current or {}).get("exercises") or []
    for number, exercise in enumerate(final["exercises"], 1):
        new = _exercise_lines(exercise, catalog)
        before = _exercise_lines(old[number - 1], catalog) if number <= len(old) else None
        if current is None:
            mark = "  "
        elif before is None:
            mark = "+ "
        else:
            mark = "~ " if old[number - 1] != exercise else "  "
        lines.append("")
        lines.append(f"{mark}{number}. {new['head']}"
                     + (f" (was: {before['head']})" if before and before["head"] != new["head"]
                        else ""))
        for kind in ("notes", "sets"):
            previous = before[kind] if before else []
            for index, line in enumerate(new[kind]):
                changed = before is not None and (index >= len(previous)
                                                  or previous[index] != line)
                lines.append(f"{'~ ' if changed else '  '}   {line}")
            for line in previous[len(new[kind]):]:
                lines.append(f"-    {line}")
    for number in range(len(final["exercises"]) + 1, len(old) + 1):
        lines.append("")
        lines.append(f"- {number}. removed: {_exercise_lines(old[number - 1], catalog)['head']}")
    if current is not None and current == final:
        lines.append("")
        lines.append("No change: Hevy already has this routine.")
    return "\n".join(lines)
