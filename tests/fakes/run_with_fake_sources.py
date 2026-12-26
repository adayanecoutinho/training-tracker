"""Roda `treino <args>` com Hevy e Strava falsos, sem rede. Só dados fictícios.

Uso: python run_with_fake_sources.py <fontes.json> <args do treino>

O arquivo tem `hevy_events` (do mais novo ao mais antigo, como a API), `strava` (o
resumo das atividades) e `strava_details` (id -> atividade completa). Todo pedido HTTP
do processo passa por aqui. Endereço, chave ou token fora do previsto derruba o
comando; isso inclui a renovação do token do Strava.
"""

import io
import json
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HEVY_KEY = "fictional-hevy-key-for-tests-only"  # gitleaks:allow (fictional, tests only)
STRAVA_TOKEN = "fictional-strava-token-for-tests-only"  # gitleaks:allow (fictional, tests only)


class Response(io.BytesIO):
    headers = {}


def fake_urlopen(sources):
    def urlopen(request, timeout=None):
        url = urlsplit(request.full_url)
        query = parse_qs(url.query)
        where = f"{url.scheme}://{url.netloc}{url.path}"
        if where == "https://api.hevyapp.com/v1/workouts/events":
            assert request.get_header("Api-key") == HEVY_KEY, "chave do Hevy inesperada"
            assert query["since"], "o sync precisa mandar o cursor"
            body = {"page": 1, "page_count": 1, "events": sources["hevy_events"]}
        elif where.startswith("https://www.strava.com/api/v3/"):
            assert request.get_header("Authorization") == f"Bearer {STRAVA_TOKEN}", "token inesperado"
            if url.path.endswith("/athlete/activities"):
                body = sources["strava"] if query["page"] == ["1"] else []
            else:
                body = sources["strava_details"][url.path.rsplit("/", 1)[1]]
        else:
            raise AssertionError(f"pedido fora do previsto: {where}")
        return Response(json.dumps(body).encode("utf-8"))
    return urlopen


if __name__ == "__main__":
    urllib.request.urlopen = fake_urlopen(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    time.sleep = lambda seconds: None  # a pausa entre atividades não importa aqui
    from treino_evolucao import cli

    sys.exit(cli.main(["--debug", *sys.argv[2:]]))
