"""Esconde os ids das rotinas do Hevy no texto de uma nota (ADR 0010).

`hide_ids` troca cada id por HIDDEN_ID e deixa todo o resto como está: não depende de linha,
cabeçalho nem papel da nota. A forma do id é a de um UUID, a mesma que o `mcp_hevy` exige.
"""

import re

HIDDEN_ID = "[hidden id]"
UUID = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"

_HEX = "[0-9A-Fa-f]"
# O hífen e os traços que um editor põe no lugar dele: U+2010 a U+2015, U+2043, U+2212,
# U+FE58, U+FE63 e U+FF0D.
_DASH = "[-\u2010-\u2015\u2043\u2212\ufe58\ufe63\uff0d]"
_START = f"{_HEX}{{8}}{_DASH}{_HEX}{{4}}{_DASH}"
# Um UUID inteiro ou, só no fim do texto, um começo dele com os dois primeiros grupos e o traço.
_DASHED = re.compile(
    f"{_START}(?:{_HEX}{{4}}{_DASH}{_HEX}{{4}}{_DASH}{_HEX}{{12}}"
    f"|(?:{_HEX}{{0,4}}|{_HEX}{{4}}{_DASH}{_HEX}{{0,4}}"
    f"|{_HEX}{{4}}{_DASH}{_HEX}{{4}}{_DASH}{_HEX}{{0,11}})\\Z)")
# `[^\W_]` é letra ou número: um `_` colado não impede a troca.
_COMPACT = re.compile(rf"(?<![^\W_]){_HEX}{{32}}(?![^\W_])")


def hide_ids(text):
    """O texto com cada id trocado por HIDDEN_ID.

    Primeiro os que têm traço: assim, os 32 caracteres seguidos nunca levam só o começo de um.
    """
    return _COMPACT.sub(HIDDEN_ID, _DASHED.sub(HIDDEN_ID, text))
