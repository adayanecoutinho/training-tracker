"""Invólucro de transição: o código mora em src/treino_evolucao/history_config.py."""

import sys

import _src_path  # noqa: F401

from treino_evolucao import history_config as _module

sys.modules[__name__] = _module
