"""Invólucro de transição: o código mora em src/treino_evolucao/strava_client.py."""

import sys

import _src_path  # noqa: F401

from treino_evolucao import strava_client as _module

sys.modules[__name__] = _module
