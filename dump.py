"""Invólucro de transição: o código mora em src/treino_evolucao/dump.py. Prefira `treino dump`."""

import sys

import _src_path  # noqa: F401

from treino_evolucao import dump as _module

if __name__ == "__main__":
    sys.exit(_module.main())
sys.modules[__name__] = _module
