"""Sincroniza eventos atualizados/removidos do Hevy; reexecução segura."""

import sys
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import hevy
from .db import connect
from .env import ROOT
from .import_hevy import fill_muscles, import_backup, upsert_workout, without_muscle

STATE_KEY = "hevy_events_since"


def backup_timestamp():
    path = ROOT / "data" / "raw" / "_dumped_at.txt"
    if not path.exists():
        return "1970-01-01T00:00:00Z"
    value = datetime.fromisoformat(path.read_text(encoding="utf-8").strip())
    if value.tzinfo is None:
        try:
            value = value.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
        except ZoneInfoNotFoundError:
            value = value.replace(tzinfo=timezone(timedelta(hours=-3)))
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def sync():
    started_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT value FROM sync_state WHERE key=%s", (STATE_KEY,))
            row = cur.fetchone()
        if row is None:
            import_backup(conn)
            since = backup_timestamp()
        else:
            since = row[0]

        events = list(hevy.paginate("/v1/workouts/events", "events", since=since))
        updated = deleted = 0
        with conn.transaction():
            with conn.cursor() as cur:
                # A API lista do mais recente ao mais antigo; processar na ordem inversa.
                for event in reversed(events):
                    kind = event.get("type")
                    if kind == "updated":
                        workout = event.get("workout")
                        if not isinstance(workout, dict):
                            raise ValueError("Evento updated sem objeto workout")
                        upsert_workout(cur, workout)
                        updated += 1
                    elif kind == "deleted":
                        hevy_id = event.get("id")
                        if not hevy_id or not event.get("deleted_at"):
                            raise ValueError("Evento deleted sem id/deleted_at")
                        cur.execute(
                            "UPDATE workouts SET deleted_at=%s WHERE hevy_id=%s",
                            (event["deleted_at"], str(hevy_id)),
                        )
                        deleted += 1
                    else:
                        raise ValueError(f"Evento não reconhecido: {kind!r}")
                # Watermark anterior ao download: edições concorrentes reaparecem na próxima rodada.
                cur.execute(
                    "INSERT INTO sync_state(key,value) VALUES (%s,%s) "
                    "ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",
                    (STATE_KEY, started_at),
                )
    print(f"Sync: {len(events)} eventos ({updated} atualizados, {deleted} removidos)")


def read_catalogue():
    """Itens de todas as páginas do catálogo; ValueError se a resposta não tiver a forma dele.

    Não usa hevy.paginate, que confia na forma. Os itens são conferidos em fill_muscles.
    """
    templates, page = [], 1
    while True:
        data = hevy.get("/v1/exercise_templates", page=page, pageSize=100)
        items = data.get("exercise_templates") if isinstance(data, dict) else None
        count = data.get("page_count", 1) if isinstance(data, dict) else None
        if not isinstance(items, list) or type(count) not in (int, str):
            raise ValueError("resposta sem forma de catálogo")
        templates += items
        if page >= int(count):
            return templates
        page += 1


def sync_muscles():
    """Completa pelo catálogo do Hevy os exercícios usados que estão sem músculo.

    Roda depois de sync(), em outra conexão: os treinos e o cursor já estão gravados, e uma
    falha do catálogo só avisa. A lista sai do banco, não dos eventos, então a próxima
    rodada tenta de novo. Sem pendência, não consulta o catálogo.
    """
    with connect() as conn:
        missing = without_muscle(conn)
    if not missing:
        return
    try:
        templates = read_catalogue()
    except (OSError, HTTPException, ValueError) as error:  # rede, corpo cortado, forma
        print(f"aviso: catálogo do Hevy indisponível ({type(error).__name__}); "
              f"exercícios sem músculo: {len(missing)}", file=sys.stderr)
        return
    with connect() as conn:
        filled = fill_muscles(conn, missing, templates)
    print(f"Músculos do catálogo: {filled} exercícios preenchidos, {len(missing) - filled} seguem sem músculo")


def main(argv=None):
    sync()
    sync_muscles()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
