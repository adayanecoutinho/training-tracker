"""Invólucro de transição: o código mora em src/treino_evolucao/db.py."""

import sys

import _src_path  # noqa: F401

from treino_evolucao import db as _module

sys.modules[__name__] = _module
