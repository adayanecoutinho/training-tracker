"""Roda `treino <args>` com Hevy e Strava falsos, sem rede. Só dados fictícios.

Uso: python run_with_fake_sources.py <fontes.json> <args do treino>

O arquivo tem `hevy_events` (do mais novo ao mais antigo, como a API), `strava` (o
resumo das atividades) e `strava_details` (id -> atividade completa). Opcionais:
`hevy_templates` é o catálogo de exercícios (sem ele, fora do ar) e `hevy_templates_fail`,
{"page", "kind"}, derruba uma página: "http", "timeout", "json" (JSON incompleto) ou "cut"
(conexão cortada no meio do corpo). `hevy_templates_body` troca o corpo da resposta do
catálogo. `during_catalogue`, {"url", "statement"}, roda um SQL enquanto o sync o consulta.
Cada página pedida do catálogo vira uma linha em `<fontes.json>.catalogo`. Todo pedido HTTP
do processo passa por aqui. Endereço, chave ou token fora do previsto derruba o
comando; isso inclui a renovação do token do Strava.
"""

import http.client
import io
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HEVY_KEY = "fictional-hevy-key-for-tests-only"  # gitleaks:allow (fictional, tests only)
STRAVA_TOKEN = "fictional-strava-token-for-tests-only"  # gitleaks:allow (fictional, tests only)


class Response(io.BytesIO):
    headers = {}


class CutResponse(Response):
    def read(self, *args):
        raise http.client.IncompleteRead(b"{", 100)


def catalogue_page(sources, request, query, log):
    page, size = int(query["page"][0]), int(query["pageSize"][0])
    with log.open("a", encoding="utf-8") as file:
        file.write(f"{page} {size}\n")
    assert size <= 100, "a API aceita no máximo 100 por página"
    items = sources.get("hevy_templates")
    fail = sources.get("hevy_templates_fail") or {}
    kind = fail.get("kind") if fail.get("page") == page else None
    if items is None and "hevy_templates_body" not in sources:
        kind = "http"
    if kind == "http":
        raise urllib.error.HTTPError(request.full_url, 503, "fictional", {}, None)
    if kind == "timeout":
        raise TimeoutError("fictional")
    if kind == "cut":
        return CutResponse()
    if during := sources.get("during_catalogue"):
        import psycopg

        with psycopg.connect(during["url"]) as conn:
            conn.execute(during["statement"])
    if "hevy_templates_body" in sources:
        return Response(json.dumps(sources["hevy_templates_body"]).encode("utf-8"))
    body = json.dumps({"page": page, "page_count": max(1, -(-len(items) // size)),
                       "exercise_templates": items[(page - 1) * size:page * size]}).encode("utf-8")
    return Response(body[:-5] if kind == "json" else body)


def fake_urlopen(sources, log):
    def urlopen(request, timeout=None):
        url = urlsplit(request.full_url)
        query = parse_qs(url.query)
        where = f"{url.scheme}://{url.netloc}{url.path}"
        if where == "https://api.hevyapp.com/v1/workouts/events":
            assert request.get_header("Api-key") == HEVY_KEY, "chave do Hevy inesperada"
            assert query["since"], "o sync precisa mandar o cursor"
            body = {"page": 1, "page_count": 1, "events": sources["hevy_events"]}
        elif where == "https://api.hevyapp.com/v1/exercise_templates":
            assert request.get_header("Api-key") == HEVY_KEY, "chave do Hevy inesperada"
            return catalogue_page(sources, request, query, log)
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


def install(path):
    """Troca a rede deste processo pelas fontes falsas do arquivo."""
    urllib.request.urlopen = fake_urlopen(json.loads(Path(path).read_text(encoding="utf-8")),
                                          Path(f"{path}.catalogo"))
    time.sleep = lambda seconds: None  # a pausa entre atividades não importa aqui


if __name__ == "__main__":
    install(sys.argv[1])
    from treino_evolucao import cli

    sys.exit(cli.main(["--debug", *sys.argv[2:]]))
