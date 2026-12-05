"""Invólucro de transição: o código mora em src/treino_evolucao/load_steps.py. Prefira `treino load-steps`."""

import sys

import _src_path  # noqa: F401

from treino_evolucao import load_steps as _module

if __name__ == "__main__":
    sys.exit(_module.main())
sys.modules[__name__] = _module
