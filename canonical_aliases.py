"""Invólucro de transição: o código mora em src/treino_evolucao/canonical_aliases.py."""

import sys

import _src_path  # noqa: F401

from treino_evolucao import canonical_aliases as _module

sys.modules[__name__] = _module
