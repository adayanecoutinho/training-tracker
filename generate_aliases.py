"""Invólucro de transição: o código mora em src/treino_evolucao/generate_aliases.py. Prefira `treino aliases generate`."""

import sys

import _src_path  # noqa: F401

from treino_evolucao import generate_aliases as _module

if __name__ == "__main__":
    sys.exit(_module.main())
sys.modules[__name__] = _module
