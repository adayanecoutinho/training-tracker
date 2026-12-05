"""Põe src/ no sys.path para os invólucros da raiz rodarem sem instalar o pacote."""

import sys
from pathlib import Path

SRC = str(Path(__file__).resolve().parent / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)
