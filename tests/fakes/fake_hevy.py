"""Servidor Hevy falso para os testes do ADR 0014. Só dados fictícios, sem rede externa.

Atende os mesmos caminhos da API pública numa porta local, guarda rotinas e pastas na
memória e registra cada pedido. `plan` injeta falhas: cada entrada (método, padrão do
caminho, ação) é usada uma vez, pela ordem. Ações: um status HTTP (int), "hang" (não
responde até o cliente desistir), "land_then_hang" (grava e não responde), "drop"
(fecha a conexão sem resposta) e "redirect".
"""

from __future__ import annotations

import copy
import json
import math
import re
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

KEY = "fictional-hevy-key-for-tests-only"  # gitleaks:allow (fictional, tests only)
TEMPLATES = [
    {"id": "AAAA0001", "title": "Exercicio A (Ficticio)", "type": "weight_reps", "is_custom": False},
    {"id": "AAAA0002", "title": "Exercicio B (Ficticio)", "type": "weight_reps", "is_custom": False},
    {"id": "AAAA0003", "title": "Prancha Ficticia", "type": "duration", "is_custom": False},
    {"id": "AAAA0004", "title": "Exercicio A (Halter Ficticio)", "type": "weight_reps",
     "is_custom": True},
]
AGENT_FOLDER_ID = 7001
FOLDERS = [
    {"id": 7000, "index": 0, "title": "Rotinas da dona (ficticio)"},
    {"id": AGENT_FOLDER_ID, "index": 1, "title": "Agente"},
    {"id": 7002, "index": 2, "title": "Arquivo"},
]


class FakeHevy:
    def __init__(self, routines=None):
        self.templates = copy.deepcopy(TEMPLATES)
        self.folders = copy.deepcopy(FOLDERS)
        self.routines = {}
        self.requests = []
        self.plan = []
        self.mangle = None  # função que altera a rotina guardada depois de um PUT
        self.lock = threading.Lock()
        self.release = threading.Event()
        for routine in routines or []:
            self.routines[routine["id"]] = routine
        handler = type("Handler", (_Handler,), {"fake": self})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        # shutdown() espera o ciclo em curso; com o padrão (0,5 s), cada teste esperaria também.
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()

    def writes(self):
        return [(method, path) for method, path, _ in self.requests if method != "GET"]

    def take(self, method, path):
        with self.lock:
            for index, (want_method, pattern, action) in enumerate(self.plan):
                if want_method == method and re.fullmatch(pattern, path):
                    del self.plan[index]
                    return action
        return None

    def store(self, body, routine_id=None):
        """Converte o corpo de POST/PUT na rotina como o GET a devolve."""
        data = body["routine"]
        titles = {item["id"]: item["title"] for item in self.templates}
        old = self.routines.get(routine_id) or {}
        routine = {
            "id": routine_id or str(uuid.uuid4()),
            "title": data["title"],
            "folder_id": data["folder_id"] if "folder_id" in data else old.get("folder_id"),
            "notes": data.get("notes", old.get("notes")),
            "updated_at": "2026-01-05T10:00:00Z",
            "created_at": old.get("created_at", "2026-01-05T10:00:00Z"),
            "exercises": [],
        }
        for index, exercise in enumerate(data["exercises"]):
            notes = [{"id": str(uuid.uuid4()), "content": note["content"]}
                     for note in exercise.get("pinned_notes") or []]
            routine["exercises"].append({
                "index": index,
                "title": titles.get(exercise["exercise_template_id"], "?"),
                "notes": "\n".join(note["content"] for note in notes) or None,
                "pinned_notes": notes,
                "exercise_template_id": exercise["exercise_template_id"],
                "superset_id": exercise.get("superset_id"),
                "rest_seconds": exercise.get("rest_seconds"),
                "sets": [{"index": i, "type": s.get("type", "normal"),
                          "weight_kg": s.get("weight_kg"), "reps": s.get("reps"),
                          "rep_range": s.get("rep_range"), "distance_meters": None,
                          "duration_seconds": s.get("duration_seconds"), "custom_metric": None}
                         for i, s in enumerate(exercise.get("sets") or [])],
            })
        self.routines[routine["id"]] = routine
        return routine


def routine(title="ZZ teste MCP", folder_id=AGENT_FOLDER_ID, rest=90, weight=20,
            note="Nota ficticia", routine_id=None):
    """Rotina fictícia no formato do GET do Hevy."""
    return {
        "id": routine_id or str(uuid.uuid4()),
        "title": title,
        "folder_id": folder_id,
        "notes": None,
        "updated_at": "2026-01-05T10:00:00Z",
        "created_at": "2026-01-05T10:00:00Z",
        "exercises": [
            {"index": 0, "title": "Exercicio A (Ficticio)", "notes": note,
             "pinned_notes": [{"id": 1, "content": note}] if note else [],
             "exercise_template_id": "AAAA0001", "superset_id": None, "rest_seconds": rest,
             "sets": [{"index": 0, "type": "warmup", "weight_kg": 10.0, "reps": 12},
                      {"index": 1, "type": "normal", "weight_kg": float(weight), "reps": None,
                       "rep_range": {"start": 8, "end": 10}}]},
            {"index": 1, "title": "Prancha Ficticia", "notes": None, "pinned_notes": [],
             "exercise_template_id": "AAAA0003", "superset_id": None, "rest_seconds": 60,
             "sets": [{"index": 0, "type": "normal", "duration_seconds": 30}]},
        ],
    }


class _Handler(BaseHTTPRequestHandler):
    fake: FakeHevy
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # sem ruído nos testes
        pass

    def _send(self, status, payload=None, headers=None):
        data = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _page(self, items, key, query, max_size):
        size = min(int(query.get("pageSize", [max_size])[0]), max_size)
        page = int(query.get("page", ["1"])[0])
        count = max(1, math.ceil(len(items) / size))
        if page > count:
            return self._send(404, {"error": "fictional: page not found"})
        return self._send(200, {"page": page, "page_count": count,
                                key: items[(page - 1) * size:page * size]})

    def _handle(self, method):
        fake = self.fake
        parts = urlsplit(self.path)
        path, query = parts.path, parse_qs(parts.query)
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        fake.requests.append((method, path, body))
        if self.headers.get("api-key") != KEY:
            return self._send(401, {"error": "fictional: bad key"})
        action = fake.take(method, path)
        if isinstance(action, int):
            return self._send(action, None if action == 429 else {"error": "fictional body"})
        if action == "redirect":
            return self._send(302, None, {"Location": "http://127.0.0.2/elsewhere"})
        if action == "drop":
            self.close_connection = True
            self.connection.close()
            return None
        if action == "hang":
            fake.release.wait(5)
            return None
        land = action == "land_then_hang"
        routine_match = re.fullmatch(r"/v1/routines/([0-9A-Fa-f-]+)", path)
        if method == "GET" and path == "/v1/routines":
            return self._page(list(fake.routines.values()), "routines", query, 10)
        if method == "GET" and path == "/v1/routine_folders":
            return self._page(fake.folders, "routine_folders", query, 10)
        if method == "GET" and path == "/v1/exercise_templates":
            return self._page(fake.templates, "exercise_templates", query, 100)
        if method == "GET" and routine_match:
            found = fake.routines.get(routine_match.group(1))
            if found is None:
                return self._send(404, {"error": "fictional: not found"})
            return self._send(200, {"routine": found})
        if method == "POST" and path == "/v1/routines":
            stored = fake.store(body)
            if land:
                fake.release.wait(5)
                return None
            return self._send(201, {"routine": [stored]})
        if method == "PUT" and routine_match:
            routine_id = routine_match.group(1)
            if routine_id not in fake.routines:
                return self._send(404, {"error": "fictional: not found"})
            stored = fake.store(body, routine_id)
            if fake.mangle:
                fake.mangle(stored)
            if land:
                fake.release.wait(5)
                return None
            return self._send(200, {"routine": stored})
        return self._send(404, {"error": "fictional: unknown route"})

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

