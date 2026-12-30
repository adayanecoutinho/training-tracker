"""Ids das rotinas escondidos no texto servido (ADR 0010). Só notas e ids fictícios.

O esperado é escrito aqui, a partir das partes de cada nota, sem usar `hide_ids` nem a
expressão dela: assim o teste não repete um engano do código.
"""

import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from treino_evolucao import mcp_notes

MARK = "[hidden id]"
ID = "f1c71c1a-0b2d-4e5f-8a9b-0123456789ab"
OTHER = "a9719a00-1111-4222-8333-abcdefabcdef"
COMPACT = ID.replace("-", "")
DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2043\u2212\ufe58\ufe63\uff0d"
FORMS = {"hífens": ID, "maiúsculas": ID.upper(), "sem hífens": COMPACT,
         "sem hífens, maiúsculas": COMPACT.upper(),
         **{f"traço U+{ord(dash):04X}": ID.replace("-", dash) for dash in DASHES},
         "traços misturados": "f1c71c1a\u20130b2d-4e5f\u20148a9b\u22120123456789ab"}


class ServedCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def read(self, data, relative="nota.md"):
        """(linha de atualização, texto) de uma nota com estes bytes ou este texto."""
        path = self.root / relative
        path.parent.mkdir(exist_ok=True)
        path.touch()
        data = data if isinstance(data, bytes) else data.encode("utf-8")
        with patch.object(mcp_notes, "read_bytes", return_value=data):
            header, text = mcp_notes.read_note(mcp_notes.Note(relative, path),
                                               self.root).split("\n\n", 1)
        return header, text

    def assert_served(self, text, expected):
        self.assertEqual(self.read(text)[1], expected)


# Cada nota é uma lista de partes: texto comum, ou uma tupla com um id fictício.
A, B, C, D = (ID,), (OTHER,), (ID.upper(),), (COMPACT,)
RULES = "ciclo_inicio: 2026-11-02\nciclo_semanas: 6\nfila_alternada: [A, B]\nsemana_conta_com: [A, B]\n"
NOTES = {
    "bloco válido": ["---\ndescription: fictícia\n" + RULES + "rotina_A: ", A, "\nrotina_B: ", B,
                     "\n---\n# Ciclo\n\nFase: base.\n"],
    "listas": ["---\n" + RULES + "rotina_A: [", A, ", '", C, "']\nrotina_B:\n  - ", B, "\n- \"", D,
               "\"\n---\nFase.\n"],
    "sem o --- final": ["---\n" + RULES + "rotina_A: ", A, "\n- Sem stiff.\n\nFase ", B, ".\n---\nFim.\n"],
    "nunca fecha": ["---\nrotina_A:\n\n  - ", A, "\n# Nota\n- ", B, "\n- Max RPE 8.\n"],
    "chave malformada": ["---\n  rotina_A: ", A, "\n\"rotina_B\": ", B, "\nrotina-C: ", C,
                         "\n- rotina_D: ", D, "\nRotina E ", A, ": x\n---\nFase.\n"],
    "fluxo e âncora": ["---\nmeta: {a: 1, rotina_A: ", A, "}\nb: &x ", B, "\n? rotina_C\n: ", C,
                       "\n---\nFase.\n"],
    "abertura fora da regra": [" ---\u00a0\nrotina_A: ", A, "\n---\nFase.\n"],
    "traços na abertura": ["----\nrotina_A: ", A, "\n—\nFase.\n"],
    "--- recuado": ["---\nnota: |\n  um\n ---\n  ", A, "\n---\nFase.\n"],
    "chave comentada": ["---\n# rotina_A: ", A, "\ntags: [a]\n---\nFase.\n"],
    "separadores estranhos": ["---\x0crotina_A: ", A, "\u2028\x85---\x1cFase ", B, "\x0b.\n"],
    "colado em símbolos": ["---\nrotina_", A, ": (", D, ")_", D, "_\n---\n**", B, "**`", A, "`\n"],
    "linhas em branco no começo": ["\n\n  \n---\nrotina_A: ", A, "\n---\nFase.\n"],
    "sem cabeçalho": ["# Nota\n\nFicha A é ", A, " e B é ", B, ".\n"],
    "id no começo e no fim": [A, "\ntexto\n", B],
    "ids colados": ["x", A, A, "\n"],
}


def expected_of(part):
    """O que se espera de uma parte inteira ou cortada no fim do arquivo."""
    if isinstance(part, str):
        return part
    cut, whole = part
    if len(cut) == len(whole) or (whole[8] == "-" and len(cut) >= len("12345678-1234-")):
        return MARK
    return cut


def cuts_of(parts, newline):
    """(texto cortado, esperado) em cada caractere, do vazio à nota inteira."""
    parts = [part.replace("\n", newline) if isinstance(part, str) else part for part in parts]
    text = expected = ""
    yield text, expected
    for part in parts:
        whole = part if isinstance(part, str) else part[0]
        for size in range(1, len(whole) + 1):
            cut = whole[:size]
            yield text + cut, expected + expected_of(cut if isinstance(part, str) else (cut, whole))
        text += whole
        expected += expected_of(part if isinstance(part, str) else (whole, whole))


class WholeTextTests(ServedCase):
    def test_whole_text_is_served_with_only_the_ids_replaced_at_every_cut(self):
        for name, parts in NOTES.items():
            for newline in ("\n", "\r\n"):
                for start in ("", "\ufeff"):
                    with self.subTest(name, newline=newline, bom=bool(start)):
                        path = self.root / "nota.md"
                        path.touch()
                        note = mcp_notes.Note("nota.md", path)
                        wrong = []
                        with patch.object(mcp_notes, "read_bytes") as read:
                            for text, expected in cuts_of(parts, newline):
                                read.return_value = (start + text).encode("utf-8")
                                served = mcp_notes.read_note(note, self.root).split("\n\n", 1)[1]
                                if served != expected:
                                    wrong.append((text, served, expected))
                        self.assertEqual(wrong[:1], [])

    def test_every_form_of_an_id_becomes_the_mark(self):
        for name, value in FORMS.items():
            for before, after in (("", ""), ("rotina_A: ", "\n"), ("---\nrotina_", ": x\n---\nFase.\n"),
                                  ("(", ")"), ("_", "_"), ("- '", "'\n"), ("é ", ", é")):
                with self.subTest(name, before=before):
                    self.assert_served(before + value + after, before + MARK + after)

    def test_id_glued_to_other_letters(self):
        # Com traços, o id é trocado em qualquer lugar. Os 32 seguidos precisam estar sozinhos.
        self.assert_served(f"x{ID}y\n", f"x{MARK}y\n")
        self.assert_served(f"{'0' * 24}{ID}\n", f"{'0' * 24}{MARK}\n")
        for text in (f"x{COMPACT}\n", f"{COMPACT}é\n", f"{COMPACT}0\n", f"{COMPACT[:-1]}\n"):
            with self.subTest(text):
                self.assert_served(text, text)

    def test_id_cut_at_the_end_of_the_file(self):
        for dash in ("-", "\u2013"):
            whole = ID.replace("-", dash)
            for size in range(len(whole) + 1):
                cut = whole[:size]
                with self.subTest(cut):
                    self.assert_served(f"rotina_A: {cut}", f"rotina_A: {MARK if size >= 14 else cut}")
        # Texto comum com a mesma forma, como data e telefone, também vira a marca (ADR 0010).
        for plain in ("20261230-0915-1030", "55619999-1234-5678"):
            with self.subTest(plain):
                self.assert_served(f"Fim {plain}", f"Fim {MARK}")
                self.assert_served(f"Fim {plain}\n", f"Fim {plain}\n")
        # Fora do fim do arquivo, um começo de id não é um id.
        self.assert_served(f"{ID[:20]}\n", f"{ID[:20]}\n")

    def test_similar_text_stays_the_same(self):
        body = ("Datas 2026-12-30, 20261230-0915 e 2026-12-30T09:15:00-03:00. Cargas 12-10-8-6, 30-35 kg.\n"
                "Telefone 12345678-1234-5678. Código fe1c93611589, deadbeef, cafe-babe-0000.\n"
                "https://exemplo.test/a1b2c3d4-e5f6/nota [[Plano 2026-01]] notes://methodology/x%20y.md\n"
                "rot-ficticia-a, f1c71c1a-0b2d-4e5f-8a9b, g1c71c1a-0b2d-4e5f-8a9b-0123456789ab\n")
        self.assert_served(body, body)
        for end in ("20261230-0915", "12345678-90", "99998888-1234", "deadbeef", "2026-12-30", "8-4-"):
            with self.subTest(end):
                self.assert_served(body + end, body + end)

    def test_update_line_keeps_the_address_and_the_version(self):
        data = f"rotina_A: {ID}\n".encode()
        header, text = self.read(data, f"{OTHER}.md")
        self.assertIn(f"> Note `{OTHER}.md`, last updated ", header)
        self.assertIn(f"version `{hashlib.sha256(data).hexdigest()[:12]}`", header)
        self.assertEqual(text, f"rotina_A: {MARK}\n")

    def test_largest_note_is_served_in_less_than_a_second(self):
        size = mcp_notes.MAX_BYTES - 100
        for name, piece in {"começo de id": "f1c71c1a-0b2d-", "quase um id": ID[:-1] + " ",
                            "só hexadecimais": "a", "quase 32": COMPACT[:-1] + " ", "traços": "-",
                            "ids": ID + " ", "grupos de quatro": "abcd-", "espaços": " ",
                            "grupos de oito": "abcdef01"}.items():
            for start in ("", "---\nx"):
                with self.subTest(name, start=start):
                    data = (start + piece * (size // len(piece)) + "\n---\n").encode("utf-8")
                    path = self.root / "nota.md"
                    path.write_bytes(data)
                    started = time.perf_counter()
                    try:
                        mcp_notes.read_note(mcp_notes.Note("nota.md", path), self.root, doubts=[])
                    except mcp_notes.EmptyNoteError:  # só traços ou espaços
                        pass
                    self.assertLess(time.perf_counter() - started, 1)


if __name__ == "__main__":
    unittest.main()
