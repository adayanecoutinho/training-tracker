"""Cardio incremental, sem persistir mapas, coordenadas ou JSON bruto.

Uma atividade que não dá para ler ou gravar é pulada e contada. O sync sai com código 1 se
alguma delas não está no banco; se todas já estavam, só avisa, porque nada falta.
Falha geral (rede, token, banco, página da lista) para o sync, sem mover o marcador (ADR 0002).
"""
import math
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import psycopg

from .db import connect
from .strava_client import Client, NotFound

FIELDS = ('strava_id', 'start_time', 'local_date', 'name', 'sport_type', 'distance_m',
          'moving_time_s', 'elapsed_time_s', 'elevation_gain_m', 'avg_speed_mps',
          'max_speed_mps', 'avg_heartrate', 'max_heartrate', 'relative_effort',
          'calories', 'is_commute', 'is_trainer')
SOURCE = ('id', 'start_date', 'start_date_local', 'name', 'sport_type', 'distance',
          'moving_time', 'elapsed_time', 'total_elevation_gain', 'average_speed',
          'max_speed', 'average_heartrate', 'max_heartrate', 'suffer_score',
          'calories', 'commute', 'trainer')
NUMBERS = SOURCE[5:15]
FLAGS = SOURCE[15:]
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
# O que ler um dado sem a forma esperada levanta. Só vale em volta de leitura pura, sem rede nem banco.
BAD_SHAPE = (AttributeError, KeyError, OverflowError, TypeError, ValueError)

# Cada sync relê esta folga antes do marcador: uma atividade pode ser enviada depois de outra
# mais recente. O que chegar com atraso maior não entra (ADR 0002).
OVERLAP_SECONDS = 30 * 24 * 3600


def read_after(cursor, now):
    """Valor do `after`, em segundos. Marcador no futuro conta como agora.

    Supõe que o Strava filtra pela hora de início; a documentação não diz qual hora usa.
    """
    if not cursor:
        return None
    last = datetime.fromisoformat(cursor.replace('Z', '+00:00')).timestamp()
    return int(min(last, now)) - OVERLAP_SECONDS


def is_hevy(activity):
    return (activity.get('sport_type', activity.get('type')) == 'WeightTraining' or
            (activity.get('description') or '').startswith('Registrado com hevyapp.com'))


class Skipped(Exception):
    """Falha de uma atividade só. `kind` é um texto fixo, sem dado dela.

    `stored`: já estava no banco? None quando não deu para saber.
    """

    def __init__(self, kind, stored):
        super().__init__(kind)
        self.kind, self.stored = kind, stored


def read_start(activity):
    """Início da atividade, em segundos inteiros."""
    start = datetime.fromisoformat(activity['start_date'].replace('Z', '+00:00'))
    if start.tzinfo is None:
        raise ValueError('sem fuso')
    return (start - EPOCH) // timedelta(seconds=1)


def read_id(activity):
    if type(activity['id']) is not int:
        raise TypeError('id')
    return activity['id']


def read_values(activity):
    """Valores na ordem de FIELDS. Campo opcional ausente vira None."""
    values = {key: activity.get(key) for key in SOURCE}
    read_id(activity)
    read_start(activity)
    values['start_date_local'] = date.fromisoformat(activity['start_date_local'][:10]).isoformat()
    values['sport_type'] = activity.get('sport_type') or activity['type']
    for key in ('sport_type', 'name'):
        if values[key] is not None:
            values[key].encode('utf-8')
    for key in NUMBERS:
        if values[key] is not None and (isinstance(values[key], bool) or not math.isfinite(values[key])):
            raise TypeError(key)
    for key in FLAGS:
        if values[key] is not None and not isinstance(values[key], bool):
            raise TypeError(key)
    return list(values.values())


def shaped(read, activity, stored):
    try:
        return read(activity)
    except BAD_SHAPE:
        raise Skipped('dado fora do formato', stored) from None


def save(values, stored):
    # A releitura vem do resumo da lista: campo ausente ali não apaga o valor gravado.
    changes = ','.join(f'{f}=COALESCE(EXCLUDED.{f},cardio_sessions.{f})' for f in FIELDS[1:])
    changes += ',synced_at=now()'
    try:
        with connect() as conn:
            conn.execute(f"INSERT INTO cardio_sessions ({','.join(FIELDS)}) VALUES "
                         f"({','.join(['%s'] * len(FIELDS))}) ON CONFLICT (strava_id) "
                         f"DO UPDATE SET {changes}", values)
    except (psycopg.DataError, psycopg.IntegrityError) as exc:
        # Só o tipo: a mensagem do banco pode trazer o valor.
        raise Skipped(f'recusada pelo banco, {type(exc).__name__}', stored) from None


def sync_activity(client, activity):
    """Grava uma atividade da lista: 'nova', 'atualizada' ou 'copia'. Levanta Skipped se só ela falhar."""
    if shaped(is_hevy, activity, None):
        return 'copia'
    strava_id = shaped(read_id, activity, None)
    with connect() as conn:
        stored = conn.execute('SELECT 1 FROM cardio_sessions WHERE strava_id=%s',
                              (strava_id,)).fetchone() is not None
    if not stored:
        shaped(read_start, activity, stored)
        time.sleep(1)
        try:
            activity = client.get(f'/activities/{strava_id}')
        except NotFound:
            raise Skipped('detalhe com HTTP 404', stored) from None
        if shaped(is_hevy, activity, stored):
            return 'copia'
    save(shaped(read_values, activity, stored), stored)
    return 'atualizada' if stored else 'nova'


def main(argv=None):
    client = Client()
    done, missing, outdated = Counter(), Counter(), Counter()
    with connect() as conn:
        row = conn.execute("SELECT value FROM sync_state WHERE key='strava_last_start'").fetchone()
    after = read_after(row[0] if row else None, time.time())
    latest = None   # início da atividade mais recente da lista
    limits = []     # até onde o marcador pode ir sem perder uma atividade nova que falhou
    stuck = False   # falhou uma que não dá para situar na janela
    page = 1
    while True:
        params = dict(per_page=100, page=page)
        if after is not None:
            params['after'] = after
        activities = client.get('/athlete/activities', **params)
        if not isinstance(activities, list):
            raise RuntimeError('Resposta inesperada do Strava: a página de atividades não é uma lista.')
        if not activities:
            break
        for activity in activities:
            try:
                start = read_start(activity)
            except BAD_SHAPE:
                start = None
            if start is not None:
                latest = start if latest is None else max(latest, start)
            try:
                done[sync_activity(client, activity)] += 1
            except Skipped as failure:
                if failure.stored:
                    outdated[failure.kind] += 1
                    continue
                missing[failure.kind] += 1
                if failure.stored is None or start is None:
                    stuck = True
                else:
                    limits.append(start + OVERLAP_SECONDS - 1)
        page += 1
    # O marcador só anda depois de todas as páginas; uma falha geral é retomável por upsert.
    with connect() as conn:
        if latest is not None and not stuck:
            marker = EPOCH + timedelta(seconds=min([latest, *limits]))
            # Compara com o banco de agora: outro sync pode ter gravado um marcador mais novo.
            # O formato é fixo (UTC, com Z), então a ordem do texto, byte a byte, é a do tempo.
            conn.execute("INSERT INTO sync_state(key,value) VALUES ('strava_last_start',%s) "
                         "ON CONFLICT(key) DO UPDATE SET value="
                         'GREATEST(sync_state.value COLLATE "C",EXCLUDED.value COLLATE "C")',
                         (marker.isoformat().replace('+00:00', 'Z'),))
        total = conn.execute('SELECT count(*) FROM cardio_sessions').fetchone()[0]
    print(f"Importadas: {done['nova']}; atualizadas: {done['atualizada']}; ignoradas por serem "
          f"cópias do Hevy: {done['copia']}; total no banco: {total}", flush=True)
    for label, failures in (('aviso: atividades do Strava não atualizadas', outdated),
                            ('erro: atividades do Strava que não entraram', missing)):
        if failures:
            kinds = '; '.join(f'{kind}: {count}' for kind, count in sorted(failures.items()))
            print(f'{label}: {failures.total()} ({kinds})', file=sys.stderr)
    return 1 if missing else 0


if __name__ == '__main__':
    raise SystemExit(main())
