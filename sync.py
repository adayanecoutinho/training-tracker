"""Invólucro de transição: o código mora em src/treino_evolucao/sync.py. Prefira `treino sync-hevy`."""

import sys

import _src_path  # noqa: F401

from treino_evolucao import sync as _module

if __name__ == "__main__":
    sys.exit(_module.main())
sys.modules[__name__] = _module
