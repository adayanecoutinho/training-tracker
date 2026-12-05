"""Invólucro de transição: o código mora em src/treino_evolucao/apply_aliases.py. Prefira `treino aliases apply`."""

import sys

import _src_path  # noqa: F401

from treino_evolucao import apply_aliases as _module

if __name__ == "__main__":
    sys.exit(_module.main())
sys.modules[__name__] = _module
