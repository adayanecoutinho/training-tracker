"""Invólucro de transição: o código mora em src/treino_evolucao/strava_auth.py. Prefira `treino setup strava`."""

import sys

import _src_path  # noqa: F401

from treino_evolucao import strava_auth as _module

if __name__ == "__main__":
    sys.exit(_module.main())
sys.modules[__name__] = _module
