"""Conexão ao Postgres. DATABASE_URL (ambiente ou .env) define o banco."""

import os

import psycopg

from .env import load_env

DEFAULT_DATABASE_URL = "postgresql://postgres:postgres@127.0.0.1:58322/postgres"


def connect():
    load_env()
    url = os.environ.get("DATABASE_URL", "")
    # Vazia (como no .env.example) é igual a ausente: com "" o libpq escolheria o
    # banco sozinho, por PGHOST ou pela porta 5432.
    return psycopg.connect(url if url.strip() else DEFAULT_DATABASE_URL)
