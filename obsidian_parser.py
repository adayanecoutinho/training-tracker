"""Invólucro de transição: o código mora em src/treino_evolucao/obsidian_parser.py."""

import sys

import _src_path  # noqa: F401

from treino_evolucao import obsidian_parser as _module

sys.modules[__name__] = _module
