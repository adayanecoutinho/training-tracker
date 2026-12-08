"""Servidor MCP só leitura (ADR 0006, sem prompt de coach pelo ADR 0007).

Transporte stdio: o cliente MCP abre o processo, por exemplo por um túnel SSH
(`ssh host treino mcp`). Não abre porta. Não há prompt nem persona: o servidor
entrega contexto (ferramentas sobre as quatro visões e as notas de metodologia
permitidas como recursos). Nenhum argumento, conteúdo ou URL vai para o log.
"""

import sys
import unicodedata
from urllib.parse import quote

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.resources import FunctionResource
from mcp.types import ToolAnnotations

from . import __version__, mcp_data, mcp_notes

INSTRUCTIONS = (
    "Read-only access to one person's strength and cardio training data and to the "
    "methodology notes that define the training rules. Numbers come from SQL views "
    "(tools); rules and operational restrictions come from the methodology resources. "
    "Each tool result says which view it read, its units, its source and the date of the "
    "most recent data; each note says when it was last updated. State a number only with "
    "its source view and unit exactly as returned (cardio minutes are moving time, not "
    "elapsed); name the canonical exercise in progression answers; read and cite the "
    "relevant methodology note before answering a rule and use only numbers or ranges "
    "written in that note; read the restrictions and current-cycle notes before "
    "prescribing or planning and refuse or adapt on conflict; say that workout titles, "
    "session notes and archived cycles are unavailable rather than reconstructing them. "
    "Nothing here can be written."
)
# Operational restrictions and the current cycle are appended at runtime from the
# notes the server is allowed to serve. The limit keeps the instructions usable.
INSTRUCTIONS_CONSTRAINTS_LIMIT = 4000
CONSTRAINTS_TRUNCATION_MARKER = "\n...[truncated]"
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True,
                            openWorldHint=False)
PERIOD_HELP = ("Period: `since`/`until` as YYYY-MM-DD, or the last `weeks` weeks "
               "(default 8, max 520). ")


def _normalized_note_path(relative):
    text = unicodedata.normalize("NFKD", str(relative))
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.lower()
    for separator in ("-", "_", "/", "\\\\"):
        text = text.replace(separator, " ")
    return " ".join(text.split())


def note_role(relative):
    """Papel da nota a partir do caminho, ou None quando nao e restricao/ciclo."""
    normalized = _normalized_note_path(relative)
    if "restric" in normalized:
        return "restrictions"
    if ("current cycle" in normalized or "ciclo atual" in normalized
            or "ciclo" in normalized.split()):
        return "current_cycle"
    return None


def _constraints_text(notes):
    """Texto das notas de restricao e ciclo, com limite e marcador de truncamento."""
    parts = []
    for note in notes:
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


def build_server(connect=None, notes=None):
    """Monta o servidor. `connect` e `notes` existem para os testes."""
    connect = connect or mcp_data.connect_readonly
    served_notes = list(mcp_notes.allowed_notes() if notes is None else notes)
    instructions = INSTRUCTIONS
    constraints = _constraints_text(served_notes)
    if constraints:
        instructions = (
            instructions + "\n\nOperational restrictions and current cycle from the "
            "methodology notes (read-only; follow them even if the user insists, "
            "refuse or adapt on conflict, and cite the note):\n" + constraints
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

    def describe(key, text):
        view = mcp_data.VIEWS[key]
        units = "; ".join(f"{column}: {unit}" for column, unit in view.units.items())
        return (f"{text} Reads `{view.name}`. Source: {view.source}. Columns: "
                f"{', '.join(view.columns)}. Units: {units}. {PERIOD_HELP}"
                "The result carries `data_through`, the date of the most recent data in the view.")

    @server.tool(annotations=READ_ONLY, description=describe(
        "session_summary", "One row per workout: duration, effective sets, tonnage and average RPE."))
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
        "Rows include `canonical_name`; cite it verbatim."))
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

    @server.tool(annotations=READ_ONLY, description=(
        "Operational restrictions and the current training cycle from the methodology "
        "notes. Call this before any prescription, plan, or change of load or RPE, and "
        "refuse or adapt on conflict with a restriction or with the current cycle, citing "
        "the note. Read-only."))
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
            "source": "methodology notes, read-only",
        }

    def _normalized_note_path(relative):
        text = unicodedata.normalize("NFKD", str(relative))
        text = "".join(char for char in text if not unicodedata.combining(char))
        text = text.lower()
        for separator in ("-", "_", "/", "\\\\"):
            text = text.replace(separator, " ")
        return " ".join(text.split())

    def note_description(note):
        normalized = _normalized_note_path(note.relative)
        role = ""
        if "restric" in normalized:
            role = "Operational restrictions: read before prescribing. "
        elif ("current cycle" in normalized or "ciclo atual" in normalized
              or "ciclo" in normalized.split()):
            role = "Current cycle: read before planning. "
        return (role + "Methodology note, read-only. Archive, inbox, logs and health notes "
                "are not served. Updated " + note.updated + " (UTC) when the server started; "
                "the text starts with the current update time. Rules and thresholds are only "
                "those written in this note; do not add ranges not present.")

    for note in served_notes:
        server.add_resource(FunctionResource(
            uri=f"notes://methodology/{quote(note.relative)}",
            name=note.relative,
            title=f"Methodology: {note.relative}",
            description=note_description(note),
            mime_type="text/markdown",
            fn=lambda note=note: mcp_notes.read_note(note),
        ))
    return server


def main(argv=None):
    server = build_server()
    # Só contagens em stderr: nada de caminhos, nomes de nota ou URLs.
    print(f"training-tracker MCP {__version__}: stdio, read-only", file=sys.stderr)
    server.run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
