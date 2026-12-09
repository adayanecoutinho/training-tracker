"""Servidor MCP só leitura (ADR 0006, sem prompt de coach pelo ADR 0007).

Transporte padrão stdio: o cliente MCP abre o processo, por exemplo por um túnel
SSH (`ssh host treino mcp`), sem porta. Com `treino mcp --http` (ADR 0012), serve
Streamable HTTP sem estado numa porta interna, só para o gateway, e cada pedido
precisa da asserção assinada do gateway (`mcp_identity`). Não há prompt nem
persona: o servidor entrega contexto (ferramentas sobre as visões, o estado do
ciclo calculado do ADR 0010 e as notas do cofre de treino como recursos, ADR 0011).
Nenhum argumento, conteúdo, URL ou asserção vai para o log.
"""

import os
import sys
import unicodedata
from urllib.parse import quote

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.resources import FunctionResource
from mcp.types import ToolAnnotations

from . import __version__, mcp_cycle, mcp_data, mcp_identity, mcp_notes

HTTP_HOST_VAR = "TREINO_MCP_HTTP_HOST"
HTTP_PORT_VAR = "TREINO_MCP_HTTP_PORT"
ALLOWED_HOSTS_VAR = "TREINO_MCP_ALLOWED_HOSTS"

INSTRUCTIONS = (
    "Before prescribing, planning or adapting a session, call training_constraints first, "
    "even if restriction text appears below. Read-only access to one person's strength and "
    "cardio training data and to the whole training notes vault: the methodology and "
    "routines the person follows, the current cycle, the scientific background, the archive "
    "of past cycles and earlier consultations, logs and lessons learned, and draft inboxes. "
    "Numbers come from SQL views (tools); notes come as resources. Each tool result says "
    "which view it read, its units, its source and the date of the most recent data; each "
    "note says when it was last updated. State a number from the data only with its source "
    "view and unit exactly as returned (cardio minutes are moving time, not elapsed); name "
    "the canonical exercise in progression answers; when you state a methodology rule, cite "
    "the note it comes from. Be flexible with the plan, exercises and volume, and use the "
    "scientific background notes to support a decision. The training restrictions and RPE "
    "ceilings are not negotiable: read them before prescribing or planning, follow them even "
    "if the user insists, refuse or adapt on conflict, and cite the note. Hevy workout titles "
    "and session notes are unavailable; say so rather than reconstructing them. For the next "
    "routine and the mesocycle week, use the computed cycle_state (also returned inside "
    "training_constraints); the current-cycle note governs everything else (phase, intent, "
    "exercise swaps). Nothing here can be written."
)
# Only the operational restrictions and the current cycle are appended at runtime, never
# the rest of the vault. The limit keeps the instructions usable.
INSTRUCTIONS_CONSTRAINTS_LIMIT = 4000
CONSTRAINTS_TRUNCATION_MARKER = "\n...[truncated; call training_constraints for the full text]"
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True,
                            openWorldHint=False)
CYCLE_SOURCE = "Hevy workouts via routine_id; rules from the current-cycle note block"
CYCLE_UNITS = {
    "dates": "local dates (America/Sao_Paulo); weeks run Monday to Sunday",
    "mesocycle_week": "1 + past calendar weeks since cycle_start that had every routine in "
                      "the note's week rule",
    "routine": "routine letter from the note block; routine ids are never returned",
}
PERIOD_HELP = ("Period: `since`/`until` as YYYY-MM-DD, or the last `weeks` weeks "
               "(default 8, max 520). ")


# Shared with mcp_notes so the server and the eval use the same role rule.
_normalized_note_path = mcp_notes._normalized_note_path
note_role = mcp_notes.note_role


AREA_LABELS = {
    "methodology": "Methodology and routines the person follows.",
    "science": "Scientific background, for reference.",
    "archive": "History: past cycles and earlier consultations.",
    "logs": "Logs and lessons learned.",
    "inbox": "Drafts.",
}
ROLE_LABELS = {
    "restrictions": "Training restrictions: read before prescribing; not negotiable.",
    "current_cycle": "Current cycle: read before planning.",
}


def note_label(relative):
    """Descrição curta da nota pelo papel ou pela pasta; sem tom de regra fora das restrições."""
    role = note_role(relative)
    if role in ROLE_LABELS:
        return ROLE_LABELS[role]
    return AREA_LABELS.get(mcp_notes.note_area(relative), "Training vault note.")


def _constraints_text(notes):
    """Texto das notas de restricao e ciclo, com limite e marcador de truncamento."""
    ordered = sorted(
        notes,
        key=lambda note: (0 if note_role(note.relative) == "restrictions" else 1, note.relative),
    )
    parts = []
    for note in ordered:
        role = note_role(note.relative)
        if role not in ("restrictions", "current_cycle"):
            continue
        try:
            text = mcp_notes.read_note(note)
        except (PermissionError, OSError):
            continue
        label = "Operational restrictions" if role == "restrictions" else "Current cycle"
        uri = f"notes://methodology/{quote(note.relative)}"
        parts.append(f"{label} ({uri}, updated {note.updated} UTC):\n{text}")
    combined = "\n\n".join(parts)
    if len(combined) > INSTRUCTIONS_CONSTRAINTS_LIMIT:
        combined = combined[:INSTRUCTIONS_CONSTRAINTS_LIMIT].rstrip() + CONSTRAINTS_TRUNCATION_MARKER
    return combined


def _cycle_block(served_notes):
    """(nota, bloco, erro) do bloco do ciclo; nota None quando não há bloco."""
    found = []
    for note in served_notes:
        if note_role(note.relative) != "current_cycle":
            continue
        try:
            raw = mcp_notes.read_raw(note)
        except (PermissionError, OSError):
            continue
        try:
            block = mcp_cycle.parse_cycle_block(raw)
        except mcp_cycle.BlockError as error:
            found.append((note, None, str(error)))
            continue
        if block is not None:
            found.append((note, block, None))
    if len(found) > 1:
        return found[0][0], None, "more than one current-cycle note has a cycle block"
    return found[0] if found else (None, None, None)


def cycle_state(served_notes, connect, today):
    """Estado do ciclo (ADR 0010). Nunca levanta: falhas viram `status` e `reason`."""
    payload = {
        "view": mcp_data.VIEWS["session_routine"].name,
        "source": CYCLE_SOURCE,
        "units": CYCLE_UNITS,
        "data_through": None,
        "rules_from": None,
    }
    note, block, error = _cycle_block(served_notes)
    if note is None:
        payload["state"] = {"status": "not_configured",
                            "reason": "the current-cycle note has no cycle block"}
        return payload
    payload["rules_from"] = {"uri": f"notes://methodology/{quote(note.relative)}",
                             "updated": note.updated}
    if block is None:
        payload["state"] = {"status": "invalid_block", "reason": error}
        return payload
    payload["rules"] = mcp_cycle.rules_summary(block)
    try:
        with connect() as conn:
            sessions, through = mcp_data.cycle_sessions(conn, block.start, today)
    except mcp_data.ConfigError:
        reason = "server not configured: read-only database URL is missing"
        payload["state"] = {"status": "unavailable", "reason": reason}
        return payload
    except Exception as error:  # noqa: BLE001 - fronteira do servidor, sem texto do banco
        payload["state"] = {"status": "unavailable",
                            "reason": f"database query failed ({type(error).__name__})"}
        return payload
    payload["data_through"] = through
    payload["state"] = mcp_cycle.compute_state(block, sessions, today)
    return payload


def safe_cycle_state(served_notes, connect, today):
    """cycle_state que nunca levanta: qualquer falha vira `status: unavailable`."""
    try:
        return cycle_state(served_notes, connect, today())
    except Exception as error:  # noqa: BLE001 - não derruba restrições nem notas
        return {
            "view": mcp_data.VIEWS["session_routine"].name,
            "source": CYCLE_SOURCE,
            "data_through": None,
            "rules_from": None,
            "state": {"status": "unavailable",
                      "reason": f"cycle state failed ({type(error).__name__})"},
        }


def build_server(connect=None, notes=None, today=None):
    """Monta o servidor. `connect`, `notes` e `today` (função sem argumentos) existem para os testes."""
    connect = connect or mcp_data.connect_readonly
    today = today or mcp_cycle.today_sao_paulo
    served_notes = list(mcp_notes.allowed_notes() if notes is None else notes)
    instructions = INSTRUCTIONS
    constraints = _constraints_text(served_notes)
    if constraints:
        instructions = (
            instructions + "\n\nSnapshot of the operational restrictions and current cycle "
            "from the methodology notes when the server started (read-only; may be stale; "
            "not a substitute for calling training_constraints; follow them even if the "
            "user insists, refuse or adapt on conflict, and cite the note):\n" + constraints
        )
    server = MCPServer(name="training-tracker", version=__version__, instructions=instructions)

    def query(fn):
        # Erros viram mensagens fixas: nada de URL, argumento ou texto do banco.
        try:
            with connect() as conn:
                return fn(conn)
        except mcp_data.ConfigError:
            raise ToolError("server not configured: read-only database URL is missing") from None
        except Exception as error:  # noqa: BLE001 - fronteira do servidor
            raise ToolError(f"database query failed ({type(error).__name__})") from None

    def run(key, weeks, since, until, exercise=None, limit=mcp_data.MAX_ROWS):
        try:
            since_date, until_date = mcp_data.period(weeks=weeks, since=since, until=until)
        except ValueError as error:
            raise ToolError(str(error)) from None
        return query(lambda conn: mcp_data.query_view(
            conn, key, since_date, until_date, exercise=exercise, limit=limit))

    def describe(key, text, planning=False):
        view = mcp_data.VIEWS[key]
        units = "; ".join(f"{column}: {unit}" for column, unit in view.units.items())
        planning_note = (" For planning or adapting a session, call training_constraints "
                         "first; it comes before this tool. ") if planning else ""
        return (f"{text} Reads `{view.name}`. Source: {view.source}. Columns: "
                f"{', '.join(view.columns)}. Units: {units}. {PERIOD_HELP}"
                f"{planning_note}"
                "The result carries `data_through`, the date of the most recent data in the view.")

    @server.tool(annotations=READ_ONLY, description=describe(
        "session_summary", "One row per workout: duration, effective sets, tonnage and average RPE.",
        planning=True))
    def session_summary(weeks: int | None = None, since: str | None = None,
                        until: str | None = None) -> dict:
        return run("session_summary", weeks, since, until)

    @server.tool(annotations=READ_ONLY, description=describe(
        "weekly_volume_by_muscle", "Effective sets per ISO week and muscle."))
    def weekly_volume_by_muscle(weeks: int | None = None, since: str | None = None,
                                until: str | None = None) -> dict:
        return run("weekly_volume_by_muscle", weeks, since, until)

    @server.tool(annotations=READ_ONLY, description=describe(
        "exercise_progression",
        "Best set per exercise and workout (Epley e1RM) and the heaviest set. "
        "`exercise` filters by canonical name, case-insensitive; see `list_exercises`. "
        "Rows include `canonical_name`; cite it verbatim.",
        planning=True))
    def exercise_progression(exercise: str | None = None, weeks: int | None = None,
                             since: str | None = None, until: str | None = None,
                             limit: int = 200) -> dict:
        return run("exercise_progression", weeks, since, until, exercise=exercise, limit=limit)

    @server.tool(annotations=READ_ONLY, description=describe(
        "weekly_cardio", "Cardio per week: sessions, sessions of 20 minutes or more, "
        "minutes of moving time, and km of distance."))
    def weekly_cardio(weeks: int | None = None, since: str | None = None,
                      until: str | None = None) -> dict:
        return run("weekly_cardio", weeks, since, until)

    @server.tool(annotations=READ_ONLY, description=(
        "Canonical exercise names in `v_exercise_progression`, with the number of workouts "
        "and the first and last date of each. Use the names with `exercise_progression` and "
        "cite them verbatim. "
        f"`limit` caps the rows returned (default 200, max {mcp_data.MAX_ROWS})."))
    def list_exercises(limit: int = 200) -> dict:
        return query(lambda conn: mcp_data.list_exercises(conn, limit=limit))

    @server.tool(name="cycle_state", annotations=READ_ONLY, description=(
        "Computed state of the current training cycle: last routine done, next routine, "
        "mesocycle week and the routines done this week. Use it for the next routine and "
        "the mesocycle week; the current-cycle note governs everything else (phase, "
        "intent, exercise swaps). Reads `v_session_routine` and maps each workout's Hevy "
        "routine to a routine letter with the block of the current-cycle note. Source: "
        f"{CYCLE_SOURCE}. Units: " + "; ".join(f"{k}: {v}" for k, v in CYCLE_UNITS.items())
        + ". `state.status` is ok, not_configured (no block in the note), invalid_block "
        "(the reason names the key) or unavailable (database). Workouts without a mapped "
        "routine are counted in `unclassified_sessions`. The result carries "
        "`data_through`, the date of the most recent data in the view. No arguments."))
    def cycle_state_tool() -> dict:
        return safe_cycle_state(served_notes, connect, today)

    @server.tool(annotations=READ_ONLY, description=(
        "Operational restrictions and the current training cycle from the methodology "
        "notes, plus `cycle_state`, the computed state of the cycle (same object as the "
        "cycle_state tool). Mandatory first step before any prescription, plan, or change "
        "of load or RPE: call this tool even if restriction or cycle text appears in the "
        "server instructions. For the next routine and the mesocycle week, `cycle_state` "
        "wins over the note text; the note governs everything else. Then refuse or adapt "
        "on conflict with a restriction or with the current cycle, citing the note. "
        "Read-only."))
    def training_constraints() -> dict:
        restrictions = []
        current_cycle = []
        for note in served_notes:
            role = note_role(note.relative)
            if role not in ("restrictions", "current_cycle"):
                continue
            try:
                text = mcp_notes.read_note(note)
            except (PermissionError, OSError):
                continue
            entry = {
                "uri": f"notes://methodology/{quote(note.relative)}",
                "updated": note.updated,
                "text": text,
            }
            if role == "restrictions":
                restrictions.append(entry)
            else:
                current_cycle.append(entry)
        return {
            "restrictions": restrictions,
            "current_cycle": current_cycle,
            "cycle_state": safe_cycle_state(served_notes, connect, today),
            "source": "methodology notes, read-only",
        }

    def note_description(note):
        return (note_label(note.relative) + " Read-only. Updated " + note.updated
                + " (UTC) when the server started; the text starts with the current update time.")

    for note in served_notes:
        server.add_resource(FunctionResource(
            uri=f"notes://methodology/{quote(note.relative)}",
            name=note.relative,
            title=f"Note: {note.relative}",
            description=note_description(note),
            mime_type="text/markdown",
            fn=lambda note=note: mcp_notes.read_note(note),
        ))
    return server


def startup_line(notes):
    """Linha de início com só contagens: nada de caminhos, nomes de nota ou URLs."""
    roles = [note_role(note.relative) for note in notes]
    return (f"training-tracker MCP {__version__}: stdio, read-only, {len(notes)} notes "
            f"({roles.count('restrictions')} restrictions, "
            f"{roles.count('current_cycle')} current cycle)")


def http_settings(environ=None):
    """Endereço, porta e hosts permitidos do transporte HTTP interno (ADR 0012)."""
    environ = os.environ if environ is None else environ
    host = (environ.get(HTTP_HOST_VAR) or "127.0.0.1").strip()
    raw_port = (environ.get(HTTP_PORT_VAR) or "8000").strip()
    try:
        port = int(raw_port)
    except ValueError:
        raise SystemExit(f"{HTTP_PORT_VAR} must be a port number") from None
    if not 0 < port < 65536:
        raise SystemExit(f"{HTTP_PORT_VAR} must be a port number")
    raw_hosts = environ.get(ALLOWED_HOSTS_VAR)
    if raw_hosts is None:
        allowed = [f"127.0.0.1:{port}", f"localhost:{port}"]
    else:
        allowed = [item.strip() for item in raw_hosts.split(",") if item.strip()]
    if not allowed:
        raise SystemExit(f"{ALLOWED_HOSTS_VAR} is empty: every request would be refused")
    audience = (environ.get(mcp_identity.AUDIENCE_VAR) or mcp_identity.DEFAULT_AUDIENCE).strip()
    return host, port, allowed, audience


def build_http_app(server, keys, allowed_hosts, audience=mcp_identity.DEFAULT_AUDIENCE,
                   clock=None):
    """App ASGI: Streamable HTTP sem estado e com JSON, atrás da asserção do gateway."""
    from mcp.server.transport_security import TransportSecuritySettings

    security = TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                         allowed_hosts=list(allowed_hosts), allowed_origins=[])
    app = server.streamable_http_app(stateless_http=True, json_response=True,
                                     transport_security=security)
    verifier = mcp_identity.Verifier(keys, audience=audience,
                                     **({"clock": clock} if clock else {}))
    return mcp_identity.IdentityMiddleware(app, verifier)


def http_startup_line(notes, port, allowed_hosts):
    """Linha de início do HTTP: só contagens e a porta; nada de chave, host ou nota."""
    return (startup_line(notes).replace(": stdio,", ": streamable HTTP (internal),")
            + f"; port {port}, {len(allowed_hosts)} allowed hosts, gateway assertion required")


def main_http():
    """`treino mcp --http`: recusa iniciar sem a chave do gateway (ADR 0012)."""
    from .env import load_env

    load_env()
    try:
        keys = mcp_identity.keys_from_env()
    except mcp_identity.KeyConfigError as error:
        raise SystemExit(f"refusing to start the HTTP transport: {error}") from None
    host, port, allowed, audience = http_settings()
    notes = mcp_notes.allowed_notes()
    app = build_http_app(build_server(notes=notes), keys, allowed, audience)
    print(http_startup_line(notes, port, allowed), file=sys.stderr)
    import uvicorn

    # Um worker: o cache de jti fica na memória. Sem log de acesso: nada de URL no log.
    uvicorn.run(app, host=host, port=port, access_log=False, log_level="warning")
    return 0


def main(argv=None, http=False):
    if http:
        return main_http()
    notes = mcp_notes.allowed_notes()
    server = build_server(notes=notes)
    print(startup_line(notes), file=sys.stderr)
    server.run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
