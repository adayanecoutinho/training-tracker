"""Invólucro de transição: o código mora em src/treino_evolucao/job.py. Prefira `treino job`."""

import sys

import _src_path  # noqa: F401

from treino_evolucao import job as _module

if __name__ == "__main__":
    sys.exit(_module.main(sys.argv))
sys.modules[__name__] = _module
