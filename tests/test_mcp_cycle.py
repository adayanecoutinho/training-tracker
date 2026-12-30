"""Estado do ciclo calculado (ADR 0010): bloco, fila, semanas, fuso e remoção do bloco.

Só dados fictícios: ids `rot-ficticia-*`, datas de 2026-11 e regras de exemplo.
"""

import itertools
import json
import os
import tempfile
import time
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from treino_evolucao import mcp_cycle, mcp_notes

IDS = {"A": "rot-ficticia-a", "B": "rot-ficticia-b", "C": "rot-ficticia-c", "D": "rot-ficticia-d"}
BLOCK = """---
description: Ciclo fictício para testes.
ciclo_inicio: 2026-11-02
ciclo_semanas: 6
fila_alternada: [A, B]
extras_na_semana: [D, C]
semana_conta_com: [A, B]
rotina_A: rot-ficticia-a
rotina_B: rot-ficticia-b
rotina_C: rot-ficticia-c
rotina_D: rot-ficticia-d
---
# Current cycle (fictional)

- Block: hypertrophy.
- Next session: B.
"""


def block():
    return mcp_cycle.parse_cycle_block(BLOCK)


def sessions(*items):
    """(dia de 2026-11, letra ou id cru) em ordem; seq conta treinos do mesmo dia."""
    rows, per_day = [], {}
    for day, label in items:
        per_day[day] = per_day.get(day, 0) + 1
        rows.append((date(2026, 11, day), per_day[day], IDS.get(label, label)))
    return rows


def state(items, today_day):
    return mcp_cycle.compute_state(block(), sessions(*items), date(2026, 11, today_day))


class QueueTests(unittest.TestCase):
    def test_new_cycle_starts_with_first_alternating_routine(self):
        result = state([], 2)
        self.assertEqual((result["next_routine"], result["mesocycle_week"]), ("A", 1))
        self.assertIsNone(result["last_session"])

    def test_alternation_continues_across_weeks(self):
        # Semana 1: A, B, D. Semana 2 começa pela devida da fila (A) e depois B.
        result = state([(2, "A"), (4, "B"), (6, "D")], 9)
        self.assertEqual(result["next_routine"], "A")
        self.assertEqual(result["next_routine_rule"], "queue")
        self.assertEqual((result["mesocycle_week"], result["counted_weeks"]), (2, 1))
        result = state([(2, "A"), (4, "B"), (6, "D"), (9, "A")], 10)
        self.assertEqual(result["next_routine"], "B")
        self.assertEqual(result["last_session"], {"date": "2026-11-09", "routine": "A"})

    def test_last_alternating_routine_decides_next_week(self):
        # Último A/B da semana foi A: a semana nova começa por B.
        result = state([(2, "A"), (4, "B"), (6, "A")], 9)
        self.assertEqual(result["next_routine"], "B")

    def test_week_with_only_a_does_not_count_and_queue_continues(self):
        result = state([(6, "A")], 9)
        self.assertEqual(result["next_routine"], "B")
        self.assertEqual((result["mesocycle_week"], result["counted_weeks"]), (1, 0))
        # B cai na semana seguinte: a fila segue (próximo é A) e a semana 1 não contou.
        result = state([(6, "A"), (9, "B")], 10)
        self.assertEqual(result["next_routine"], "A")
        self.assertEqual((result["mesocycle_week"], result["counted_weeks"]), (1, 0))
        self.assertEqual(result["current_week"]["done"], ["B"])
        self.assertFalse(result["current_week"]["counts"])
        # Com A na mesma semana do B, a semana conta, mas o número só muda na próxima.
        result = state([(6, "A"), (9, "B"), (11, "A")], 12)
        self.assertEqual(result["next_routine"], "D")
        self.assertEqual((result["mesocycle_week"], result["counted_weeks"]), (1, 1))
        self.assertTrue(result["current_week"]["counts"])
        self.assertEqual(state([(6, "A"), (9, "B"), (11, "A")], 16)["mesocycle_week"], 2)

    def test_third_session_is_first_extra_and_fourth_is_second(self):
        result = state([(2, "A"), (3, "B")], 4)
        self.assertEqual((result["next_routine"], result["next_routine_rule"]), ("D", "weekly_extra"))
        result = state([(2, "A"), (3, "B"), (4, "D")], 5)
        self.assertEqual(result["next_routine"], "C")
        result = state([(2, "A"), (3, "B"), (4, "D"), (5, "C")], 6)
        self.assertTrue(result["current_week"]["complete"])
        self.assertEqual((result["next_routine"], result["next_routine_rule"]), ("A", "queue"))
        self.assertEqual(result["current_week"]["done"], ["A", "B", "D", "C"])

    def test_next_extra_is_the_first_not_done_this_week(self):
        # C antes de D: o próximo extra é o primeiro de extras_na_semana que falta.
        result = state([(2, "A"), (3, "B"), (4, "C")], 5)
        self.assertEqual((result["next_routine"], result["next_routine_rule"]), ("D", "weekly_extra"))
        # Repetição fora da vez não conta como extra: A, B, A dá D.
        self.assertEqual(state([(2, "A"), (3, "B"), (4, "A")], 5)["next_routine"], "D")
        # Semana com A, B, D e C: na semana seguinte vem a ficha A/B devida.
        result = state([(2, "A"), (3, "B"), (4, "D"), (5, "C")], 9)
        self.assertEqual((result["next_routine"], result["next_routine_rule"]), ("A", "queue"))
        self.assertEqual(result["current_week"]["done"], [])

    def test_week_boundary_uses_sao_paulo_local_dates(self):
        # Domingo 23:30 em São Paulo (segunda 02:30 UTC) e segunda 07:00 em São Paulo.
        sunday_night = datetime(2026, 11, 9, 2, 30, tzinfo=timezone.utc)
        monday_morning = datetime(2026, 11, 9, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(mcp_cycle.local_date(sunday_night), date(2026, 11, 8))
        self.assertEqual(mcp_cycle.local_date(monday_morning), date(2026, 11, 9))
        rows = [(mcp_cycle.local_date(sunday_night), 1, IDS["A"]),
                (mcp_cycle.local_date(monday_morning), 1, IDS["B"])]
        result = mcp_cycle.compute_state(block(), rows, date(2026, 11, 9))
        # A ficou na semana 1 e B na semana 2: a semana 1 não conta e a fila segue (A).
        self.assertEqual((result["mesocycle_week"], result["counted_weeks"]), (1, 0))
        self.assertEqual(result["current_week"]["done"], ["B"])
        self.assertEqual(result["next_routine"], "A")

    def test_extras_do_not_carry_to_next_week(self):
        result = state([(2, "A"), (3, "B"), (4, "D")], 9)
        self.assertEqual(result["next_routine"], "A")
        self.assertEqual(result["current_week"]["done"], [])

    def test_out_of_turn_repetition_does_not_move_the_queue(self):
        result = state([(2, "A"), (3, "A")], 4)
        self.assertEqual((result["next_routine"], result["queue_due"]), ("B", "B"))
        # Extras repetidos ou fora da vez também não mexem na fila A/B.
        result = state([(2, "A"), (3, "C"), (4, "C"), (5, "D")], 6)
        self.assertEqual(result["queue_due"], "B")
        self.assertEqual(result["next_routine"], "B")

    def test_cycle_starting_with_b_is_accepted(self):
        self.assertEqual(state([(3, "B")], 4)["next_routine"], "A")

    def test_unmapped_or_missing_routine_is_unclassified(self):
        result = state([(2, "A"), (3, None), (4, "rot-ficticia-fora-do-mapa")], 5)
        self.assertEqual(result["unclassified_sessions"], 2)
        self.assertEqual(result["current_week"]["done"], ["A"])
        self.assertEqual(result["last_session"], {"date": "2026-11-02", "routine": "A"})
        self.assertNotIn("rot-ficticia", json.dumps(result))

    def test_sessions_before_start_or_after_today_are_ignored(self):
        rows = [(date(2026, 10, 30), 1, IDS["A"]), (date(2026, 11, 20), 1, IDS["A"])]
        result = mcp_cycle.compute_state(block(), rows, date(2026, 11, 3))
        self.assertIsNone(result["last_session"])
        self.assertEqual(result["unclassified_sessions"], 0)

    def test_same_day_order_uses_seq(self):
        rows = [(date(2026, 11, 2), 2, IDS["B"]), (date(2026, 11, 2), 1, IDS["A"])]
        result = mcp_cycle.compute_state(block(), rows, date(2026, 11, 2))
        self.assertEqual(result["last_session"]["routine"], "B")
        self.assertEqual(result["next_routine"], "D")

    def test_beyond_planned_weeks(self):
        short = mcp_cycle.parse_cycle_block(BLOCK.replace("ciclo_semanas: 6", "ciclo_semanas: 1"))
        rows = sessions((2, "A"), (3, "B"))
        result = mcp_cycle.compute_state(short, rows, date(2026, 11, 9))
        self.assertTrue(result["beyond_planned_weeks"])
        self.assertEqual(result["mesocycle_week"], 2)


class BlockTests(unittest.TestCase):
    def test_rules_come_from_the_block(self):
        parsed = block()
        self.assertEqual(parsed.alternating, ("A", "B"))
        self.assertEqual(parsed.weekly_extras, ("D", "C"))
        self.assertEqual(parsed.week_counts_with, ("A", "B"))
        self.assertEqual(mcp_cycle.rules_summary(parsed)["weekly_extras"], ["D", "C"])
        self.assertNotIn("rot-ficticia", json.dumps(mcp_cycle.rules_summary(parsed)))

    def test_other_rules_change_the_result_without_code(self):
        text = BLOCK.replace("extras_na_semana: [D, C]", "extras_na_semana: [C, D]")
        rows = sessions((2, "A"), (3, "B"))
        result = mcp_cycle.compute_state(mcp_cycle.parse_cycle_block(text), rows, date(2026, 11, 4))
        self.assertEqual(result["next_routine"], "C")

    def test_obsidian_block_lists_and_quotes_are_accepted(self):
        text = BLOCK.replace("fila_alternada: [A, B]", "fila_alternada:\n  - A\n  - B").replace(
            "rotina_A: rot-ficticia-a", 'rotina_A: "rot-ficticia-a"')
        parsed = mcp_cycle.parse_cycle_block(text)
        self.assertEqual(parsed.alternating, ("A", "B"))
        self.assertEqual(parsed.routines["rot-ficticia-a"], "A")

    def test_unrelated_properties_are_ignored(self):
        text = BLOCK.replace("description:", "tags:\n  - ficticio\naliases: [x]\ndescription:")
        self.assertEqual(mcp_cycle.parse_cycle_block(text).planned_weeks, 6)

    def test_note_without_block_is_none(self):
        self.assertIsNone(mcp_cycle.parse_cycle_block("# Current cycle (fictional)\n"))
        self.assertIsNone(mcp_cycle.parse_cycle_block("---\ndescription: x\n---\n# Nota\n"))

    def test_invalid_blocks_name_the_key_and_never_the_value(self):
        cases = {
            "missing": (BLOCK.replace("ciclo_semanas: 6\n", ""), "ciclo_semanas"),
            "date": (BLOCK.replace("2026-11-02", "segunda"), "ciclo_inicio"),
            "weeks": (BLOCK.replace("ciclo_semanas: 6", "ciclo_semanas: 0"), "ciclo_semanas"),
            "routine": (BLOCK.replace("rotina_D: rot-ficticia-d\n", ""), "rotina_D"),
            "duplicate id": (BLOCK.replace("rotina_D: rot-ficticia-d", "rotina_D: rot-ficticia-c"),
                             "rotina_D"),
            "both lists": (BLOCK.replace("extras_na_semana: [D, C]", "extras_na_semana: [D, C, A]"),
                           "fila_alternada"),
            "week rule": (BLOCK.replace("semana_conta_com: [A, B]", "semana_conta_com: [A, E]"),
                          "semana_conta_com"),
            "orphan routine": (BLOCK.replace("---\n# Current", "rotina_E: rot-ficticia-e\n---\n# Current"),
                               "rotina_E"),
            "not a list": (BLOCK.replace("fila_alternada: [A, B]", "fila_alternada: A B"),
                           "fila_alternada"),
            "repeated key": (BLOCK.replace("ciclo_semanas: 6", "ciclo_semanas: 6\nciclo_semanas: 5"),
                             "ciclo_semanas"),
        }
        for name, (text, key) in cases.items():
            with self.subTest(name), self.assertRaises(mcp_cycle.BlockError) as raised:
                mcp_cycle.parse_cycle_block(text)
            self.assertIn(key, str(raised.exception))
            self.assertNotIn("rot-ficticia", str(raised.exception))


ALT_A = "rot-ficticia-a-min"
LEFT_OUT = ("> [Part of this note was left out: its front matter is cut or malformed, and it may "
            "hold routine ids.]\n")
# Quebram linha para `str.splitlines`, mas não para o front matter.
SEPARATORS = ("\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029", "\r")
INLINE_LIST = BLOCK.replace("rotina_A: rot-ficticia-a", f"rotina_A: [rot-ficticia-a, {ALT_A}]")
BLOCK_LIST = BLOCK.replace("rotina_A: rot-ficticia-a",
                           f"rotina_A:\n  - rot-ficticia-a\n  - \"{ALT_A}\"")


class MultipleRoutineTests(unittest.TestCase):
    """Uma ficha com mais de uma rotina do Hevy (versões alternativas da mesma ficha)."""

    def test_scalar_inline_and_block_lists_map_ids_to_the_letter(self):
        self.assertEqual(block().routines["rot-ficticia-a"], "A")
        for name, text in {"inline": INLINE_LIST, "block": BLOCK_LIST}.items():
            with self.subTest(name):
                parsed = mcp_cycle.parse_cycle_block(text)
                self.assertEqual(parsed.routines["rot-ficticia-a"], "A")
                self.assertEqual(parsed.routines[ALT_A], "A")
                self.assertEqual(parsed.routines["rot-ficticia-b"], "B")
                self.assertEqual(len(parsed.routines), 5)

    def test_same_id_in_two_letters_is_invalid_without_the_id(self):
        cases = {
            "inline": BLOCK.replace("rotina_B: rot-ficticia-b", "rotina_B: [rot-ficticia-b, rot-ficticia-a]"),
            "block": BLOCK.replace("rotina_C: rot-ficticia-c",
                                   "rotina_C:\n  - rot-ficticia-c\n  - rot-ficticia-d"),
        }
        for name, text in cases.items():
            with self.subTest(name), self.assertRaises(mcp_cycle.BlockError) as raised:
                mcp_cycle.parse_cycle_block(text)
            self.assertIn("share the same routine id", str(raised.exception))
            self.assertNotIn("rot-ficticia", str(raised.exception))

    def test_empty_or_broken_list_is_invalid(self):
        cases = {
            "empty": BLOCK.replace("rotina_A: rot-ficticia-a", "rotina_A: []"),
            "unclosed": BLOCK.replace("rotina_A: rot-ficticia-a", "rotina_A: [rot-ficticia-a"),
        }
        for name, text in cases.items():
            with self.subTest(name), self.assertRaises(mcp_cycle.BlockError) as raised:
                mcp_cycle.parse_cycle_block(text)
            self.assertIn("rotina_A", str(raised.exception))
            self.assertNotIn("rot-ficticia", str(raised.exception))

    def test_secondary_routine_counts_in_the_queue_and_the_week(self):
        for name, text in {"inline": INLINE_LIST, "block": BLOCK_LIST}.items():
            with self.subTest(name):
                parsed = mcp_cycle.parse_cycle_block(text)
                # Semana 1: A pela versão mínima, depois B. A semana conta e a fila volta para A.
                rows = sessions((2, ALT_A), (3, "B"))
                result = mcp_cycle.compute_state(parsed, rows, date(2026, 11, 4))
                self.assertEqual(result["last_session"], {"date": "2026-11-03", "routine": "B"})
                self.assertEqual(result["current_week"]["done"], ["A", "B"])
                self.assertTrue(result["current_week"]["counts"])
                self.assertEqual(result["queue_due"], "A")
                self.assertEqual(result["next_routine"], "D")
                self.assertEqual(result["unclassified_sessions"], 0)
                # Na semana 2, a versão mínima de A é a devida e passa a fila para B.
                rows = sessions((2, ALT_A), (3, "B"), (9, ALT_A))
                result = mcp_cycle.compute_state(parsed, rows, date(2026, 11, 10))
                self.assertEqual((result["queue_due"], result["mesocycle_week"]), ("B", 2))
                self.assertEqual(result["counted_weeks"], 1)

    def test_strip_and_state_never_show_any_id(self):
        for name, text in {"inline": INLINE_LIST, "block": BLOCK_LIST}.items():
            with self.subTest(name):
                stripped = mcp_cycle.strip_cycle_block(text)
                self.assertTrue(stripped.startswith("# Current cycle (fictional)"))
                self.assertNotIn("rot-ficticia", stripped)
                result = mcp_cycle.compute_state(mcp_cycle.parse_cycle_block(text),
                                                 sessions((2, ALT_A)), date(2026, 11, 4))
                rules = mcp_cycle.rules_summary(mcp_cycle.parse_cycle_block(text))
                self.assertNotIn("rot-ficticia", json.dumps([result, rules]))

    def test_unclosed_front_matter_drops_block_list_ids(self):
        text = f"---\nrotina_A:\n  - rot-ficticia-a\n  - {ALT_A}\n# Nota\n\n- item real\n"
        stripped = mcp_cycle.strip_cycle_block(text)
        self.assertNotIn("rot-ficticia", stripped)
        # `# Nota` pode ser um comentário do YAML, e o item depois dele, um id (ADR 0010).
        self.assertNotIn("- item real", stripped)
        self.assertIn(LEFT_OUT, stripped)
        self.assertEqual(mcp_cycle.withhold_cycle_block(text)[1], "cut")  # gera o `warning`
        with self.assertRaises(mcp_cycle.BlockError):
            mcp_cycle.parse_cycle_block(text)


class StripTests(unittest.TestCase):
    def test_strip_removes_the_whole_front_matter_of_the_block(self):
        stripped = mcp_cycle.strip_cycle_block(BLOCK)
        self.assertNotIn("rot-ficticia", stripped)
        self.assertNotIn("fila_alternada", stripped)
        self.assertNotIn("description:", stripped)
        self.assertTrue(stripped.startswith("# Current cycle (fictional)"))
        self.assertIn("- Block: hypertrophy.", stripped)

    def test_malformed_routine_keys_never_leak_and_are_invalid(self):
        variants = {
            "indented": BLOCK.replace("rotina_A: rot-ficticia-a", "  rotina_A: rot-ficticia-a"),
            "quoted": BLOCK.replace("rotina_A: rot-ficticia-a", '"rotina_A": rot-ficticia-a'),
            "hyphen": BLOCK.replace("rotina_A: rot-ficticia-a", "rotina-A: rot-ficticia-a"),
            "list item": BLOCK.replace("rotina_A: rot-ficticia-a", "- rotina_A: rot-ficticia-a"),
            "only bad key": "---\ndescription: x\n  rotina_A: rot-ficticia-a\n---\n# Nota\n",
            "not closed": "---\nrotina_A: rot-ficticia-a\n# Nota\n",
        }
        for name, text in variants.items():
            with self.subTest(name):
                self.assertNotIn("rot-ficticia", mcp_cycle.strip_cycle_block(text))
                with self.assertRaises(mcp_cycle.BlockError) as raised:
                    mcp_cycle.parse_cycle_block(text)
                self.assertNotIn("rot-ficticia", str(raised.exception))

    def test_strip_drops_empty_front_matter_and_block_lists(self):
        text = BLOCK.replace("description: Ciclo fictício para testes.\n", "").replace(
            "fila_alternada: [A, B]", "fila_alternada:\n  - A\n  - B")
        stripped = mcp_cycle.strip_cycle_block(text)
        self.assertTrue(stripped.startswith("# Current cycle (fictional)"))
        self.assertNotIn("  - A", stripped)

    def test_note_without_block_is_unchanged(self):
        text = "---\ndescription: x\ntags: [a]\n---\n# Nota\n"
        self.assertEqual(mcp_cycle.strip_cycle_block(text), text)
        self.assertEqual(mcp_cycle.strip_cycle_block("# Nota\n"), "# Nota\n")

    def test_read_note_strips_the_block_from_every_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "rules").mkdir()
            (root / "current-cycle.md").write_text(BLOCK, encoding="utf-8")
            (root / "rules" / "other.md").write_text(BLOCK, encoding="utf-8")
            cycle = mcp_notes.Note("current-cycle.md", root / "current-cycle.md")
            other = mcp_notes.Note("rules/other.md", root / "rules" / "other.md")
            self.assertNotIn("rot-ficticia", mcp_notes.read_note(cycle, root))
            self.assertIn("rot-ficticia", mcp_notes.read_raw(cycle, root))
            # ADR 0011: um ciclo arquivado com o bloco também não leva os ids ao cliente.
            self.assertNotIn("rot-ficticia", mcp_notes.read_note(other, root))

    def test_bom_does_not_hide_the_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "current-cycle.md").write_text("﻿" + BLOCK, encoding="utf-8")
            cycle = mcp_notes.Note("current-cycle.md", root / "current-cycle.md")
            self.assertNotIn("rot-ficticia", mcp_notes.read_note(cycle, root))
            self.assertIsNotNone(mcp_cycle.parse_cycle_block(mcp_notes.read_raw(cycle, root)))


class CutOrMalformedBlockTests(unittest.TestCase):
    """O bloco cortado ou malformado não sai, e o que falta é dito (ADR 0010)."""

    HEADER, BODY = BLOCK[:BLOCK.index("# Current")], BLOCK[BLOCK.index("# Current"):]

    def assert_served(self, text, served):
        self.assertEqual(mcp_cycle.strip_cycle_block(text), served)

    def with_lines(self, lines, before="ciclo_inicio"):
        """O bloco válido com linhas a mais antes de uma chave."""
        return BLOCK.replace(f"{before}:", f"{lines}\n{before}:", 1)

    def test_only_three_hyphens_at_the_start_of_the_line_close(self):
        open_header = self.HEADER.removesuffix("---\n")
        for closing in ("---\n", "---  \n", "---\t\n", "---\r\n", "--- \r\n"):
            for start in ("", "\ufeff"):
                with self.subTest(closing, start=start):
                    text = start + open_header + closing + self.BODY
                    self.assert_served(text, self.BODY)
                    self.assertEqual(mcp_cycle.parse_cycle_block(text), block())
        self.assert_served(open_header + "---", "")
        for line in (" ---", "\t---", "----", "--- x", "- --", "--", "---\u00a0", "---\x0c",
                     "x\u2028---", "x\x85---", "x\x0c---", "x\x0b---"):
            with self.subTest(line):
                self.assert_served(f"---\nnota: a\n{line}\nrotina_A: id-x\n",
                                   f"---\nnota: a\n{line}\n\n{LEFT_OUT}")
                # Se outro `---` fecha depois, sai o cabeçalho inteiro, com a marca.
                self.assert_served(f"---\nnota: a\n{line}\nrotina_A: id-x\n---\nFase.\n",
                                   f"{LEFT_OUT}\nFase.\n")

    def test_opening_out_of_the_rule_hides_the_keys_as_an_open_block(self):
        for opening in (" ---", "\t---", "---\u00a0", "\ufeff ---", "----", "--", "-", "—", "\u200b---",
                        "--\u200b-", "\ufeff\u2060----", "- - -", " –– ", "\u2011\u2011\u2011"):
            with self.subTest(opening):
                self.assert_served(f"{opening}\nrotina_A: id-x\n---\nFase.\n",
                                   f"{opening}\n\n{LEFT_OUT}")
                with self.assertRaises(mcp_cycle.BlockError):
                    mcp_cycle.parse_cycle_block(f"{opening}\nrotina_A: id-x\n---\nFase.\n")
                self.assert_served(f"{opening}\ntags: a\n---\nFase.\n",
                                   f"{opening}\ntags: a\n---\nFase.\n")
        for mark in SEPARATORS:
            for opening in (f"{mark}---", f"---{mark}", f"{mark}---{mark}", f"\ufeff{mark}{mark}---"):
                if opening == "---\r":
                    continue  # com o `\n`, é a abertura certa em CRLF
                with self.subTest(opening):
                    self.assert_served(f"{opening}\nfoco: x\nrotina_A: id-x\n---\nFase.\n",
                                       f"{opening}\nfoco: x\n\n{LEFT_OUT}")
                    self.assert_served(f"{opening}\nfoco: x\n", f"{opening}\nfoco: x\n")
                    # Sem `\n` depois, a chave está na primeira linha, que sai inteira.
                    self.assert_served(f"{opening}{mark}rotina_A: id-x\nFase.\n", f"\n{LEFT_OUT}")
        for first in ("", "\u200b", "\x0c", "\x0ctexto", "- x", "--- x", "***", "===", "texto"):
            with self.subTest(first):  # não é traço: o que vem depois é o corpo
                self.assert_served(f"{first}\nrotina_A: no corpo\n", f"{first}\nrotina_A: no corpo\n")
        # Só conta a primeira linha, e nela a primeira parte visível.
        for text in ("\n---\nrotina_A: no corpo\n", "texto\x0c---\nrotina_A: no corpo\n"):
            with self.subTest(text):
                self.assert_served(text, text)

    def test_open_block_is_served_only_up_to_the_first_key(self):
        for key in ("rotina_A: id-x", "rotina_A:\n\n- id-x", "# rotina_A: id-x",
                    "#rotina_A: id-x", "# Rotina A: id-x", "rotina_A: [id-w,\nid-x]",
                    "rotina_A:\n- id-w\n# c\n- id-x", "  rotina_A: id-x", '"rotina_A": id-x',
                    "'rotina_A' : id-x", "rotina-A: id-x", "- rotina_A: id-x", "Rotina A: id-x",
                    "- - rotina_A: id-x", "{a: b, rotina_A: id-x}", "? rotina_A\n: id-x",
                    "rotina_A\n  id-x", "rotina_A id-x", "ciclo_inicio: 2026-11-02\nid-x",
                    "fila-alternada: [A]\nid-x", " ---\nrotina_A: id-x"):
            for newline in ("\n", "\r\n"):
                text = f"---\ndescription: x\n{key}\n# Nota\n\nid-x\n".replace("\n", newline)
                with self.subTest(text):
                    served = mcp_cycle.strip_cycle_block(text)
                    self.assertNotIn("id-", served)
                    self.assertTrue(served.startswith(f"---{newline}description: x{newline}"))
                    self.assertTrue(served.endswith("\n" + LEFT_OUT))
                    with self.assertRaises(mcp_cycle.BlockError) as raised:
                        mcp_cycle.parse_cycle_block(text)
                    self.assertNotIn("id-", str(raised.exception))

    def test_block_cut_at_any_character_never_shows_an_id(self):
        whole = ("---\ndescription: fictícia\nnota: |\n  um\n ---\n  dois\nciclo_inicio: 2026-11-02\n"
                 "ciclo_semanas: 6\nfila_alternada: [A, B]\nsemana_conta_com:\n  - A\n  - B\n"
                 "rotina_A: id-a\nrotina_B: [id-b, 'id-c']\nrotina_C:\n  - id-d\n- \"id-e\"\n"
                 "rotina_D:\n\n  - id-f\n# rotina_E: id-g\nrotina_F: [id-h,\nid-i]\n"
                 "rotina_G:\n  - id-j\n# comentário\n  - id-k\nCorpo id-z.\n")
        for newline in ("\n", "\r\n"):
            for start in ("", "\ufeff"):
                text = start + whole.replace("\n", newline)
                key = text.index("ciclo_inicio")
                for size in range(len(text) + 1):
                    cut = text[:size]
                    complete = size >= key + len("ciclo_inicio")  # antes, ainda não há chave
                    with self.subTest(cut):
                        self.assert_served(cut, f"{text[:key]}\n{LEFT_OUT}" if complete else cut)

    def test_malformed_closed_block_is_left_out_and_said(self):
        for lines in ("nota: |\n  um\n ---\n  rotina_A: id-x", '"rotina_A": id-x',
                      "rotina-A: id-x", "  rotina_A: id-x", "- rotina_A: id-x",
                      "{rotina_A: id-x}", "meta: {a: b, rotina_A: id-x}", "? rotina_A\n: id-x",
                      "rotina_A id-x", "rotina_A\n  - id-x", "rotina_A: id-x\n  Max RPE 8",
                      "rotina_A: id-x\n  Max RPE 8\n ---", "rotina_A: id-x\n ---",
                      "rotina_A: id-x\nMax RPE 8", "rotina_A: id-x\ntags: a\n\n- Max RPE 8",
                      "rotina_A: id-x\nnota: x\n ---\nMax RPE: 8",
                      "rotina_A: [id-w,\nid-x]", "rotina_A: [id-w,\n  id-x]",
                      "rotina_A:\n- id-w\n# c\n- id-x", "rotina_A:\n\n- id-x",
                      'meta: {"a": 1, rotina_A: id-x}', "meta: {a: 'b', rotina_A: id-x}",
                      "meta: {a: {b: 1}, rotina_A: id-x}", "texto solto\n# rotina_A: id-x",
                      "  rotina_A id-x", "- rotina_A id-x", "  rotina_A\n  : id-x",
                      "nota: x rotina_A: id-x", "tags: [a]rotina_A: id-x", "meta: [rotina_A: id-x]",
                      "**rotina_A**: id-x", "“rotina_A”: id-x", "&a rotina_A: id-x",
                      "!!str rotina_A: id-x", "ROTINA_A: id-x", "Rotina semanal: id-x"):
            for newline in ("\n", "\r\n"):
                text = f"---\n{lines}\n---\nCorpo.\n".replace("\n", newline)
                with self.subTest(text):
                    self.assert_served(text, f"{LEFT_OUT}\nCorpo.{newline}")
                    with self.assertRaises(mcp_cycle.BlockError) as raised:
                        mcp_cycle.parse_cycle_block(text)
                    self.assertNotIn("id-", str(raised.exception))

    def test_no_combination_of_symbols_around_a_key_shows_the_id(self):
        befores = ("", "  ", "\t", "\u00a0", "- ", "- - ", "? ", "> ", "* ", "**", "'", '"', "“", "`",
                   "{", "[", "[[", "&a ", "*a ", "!!str ", "!x ", "%", "@", "| ", "nota: ", "nota: x ",
                   "nota: &a {b: ", 'm: {"a": 1, ', "m: {a: {b: 1}, ", "m: [a, ", "t: [a]", "a, b ")
        keys = ("rotina_A", "Rotina_a", "ROTINA_A1", "rotina\\_A", "fila_alternada", "ciclo_inicio")
        openings = ("---", "----", "--", "—", "\u200b---", " ---\u00a0")
        afters = (": ", " : ", ":", " ", "' : ", '": ', "**: ", "\n  : ", ":\n  - ", ": &a ", ": [a, ",
                  ": {b: ")
        around = (("", ""), ("solto\n", ""), ("tags: [a]\n", ""), ("", "\n ---"), ("# c\n", "\n# c"),
                  ("a: |\n  b\n", "\nsolto"))
        leaks = []
        for opening, before, key, after, (above, below) in itertools.product(
                openings, befores, keys, afters, around):
            header = f"{opening}\n{above}{before}{key}{after}id-x{below}\n"
            for text in (header, header + "---\nCorpo.\n"):
                served = mcp_cycle.strip_cycle_block(text)
                if "id-x" in served or LEFT_OUT not in served:
                    leaks.append(text)
        self.assertEqual(leaks[:5], [])

    def test_error_names_the_key_and_never_its_value(self):
        for line in ("rotina_A id-x nota: y", "- rotina_A id-x: y", "rotina id-x: y"):
            with self.subTest(line), self.assertRaises(mcp_cycle.BlockError) as raised:
                mcp_cycle.parse_cycle_block(f"---\n{line}\n---\n")
            self.assertIn("rotina", str(raised.exception))
            self.assertNotRegex(str(raised.exception), "id[-_]x")
        # Até 8 letras ou números é o tamanho de um rótulo; mais que isso pode ser um id.
        for lines, message in {
                "rotina_E: x": "routine keys without a queue entry: rotina_E",
                "rotina_abcd1234: x": "routine keys without a queue entry: rotina_abcd1234",
                "rotina_abcd12345: x": "routine keys without a queue entry: rotina",
                "rotina_ab_cd: x\nrotina_ef_gh: x": "routine keys without a queue entry: rotina",
                "rotina_A: x": "rotina_A appears more than once",
                "rotina_abcd12345: x\nrotina_abcd12345: y": "rotina appears more than once"}.items():
            with self.subTest(lines), self.assertRaises(mcp_cycle.BlockError) as raised:
                mcp_cycle.parse_cycle_block(self.with_lines(lines))
            self.assertEqual(str(raised.exception), message)

    def test_valid_block_in_a_simple_header_leaves_without_the_mark(self):
        for name, text in {
                "simples": BLOCK, "listas": BLOCK_LIST,
                "comentário entre itens": BLOCK_LIST.replace("\n  - \"", "\n  # curta\n  - \""),
                "comentário antes dos itens": BLOCK_LIST.replace("rotina_A:", "rotina_A:\n  # duas"),
                "linha só com espaços": BLOCK_LIST.replace("\n  - \"", "\n  \n  - \""),
                "comentário na fila": BLOCK.replace("[A, B]\nextras", "\n  # c\n- A\n  # c\n- B\nextras"),
                "outras chaves": self.with_lines(
                    "# c\n\nlista: # b\n- c\ntags:\n\n  - a\n'com aspas': 1\nnota: |\n  um\n\n  dois\n"
                    "tags: !!seq\n- a\nt: &t\n- a\n\"a \\\" b\": x\na:b: c\nvazia:"),
                "emoji e símbolos": self.with_lines(
                    "🏋️ foco: x\n📅: 2026-01-01\nnota:\tx\n$x: 1\n(a): x\n→ meta: x\nvazia:\t"),
                "lista de várias linhas": self.with_lines("aliases: [\n  b,\n]\nmapa: {\n  a: 1\n}"),
                "chave comentada": self.with_lines("# rotina_Z: antiga")}.items():
            for newline in ("\n", "\r\n"):
                with self.subTest(name, newline=newline):
                    note = text.replace("\n", newline)
                    self.assert_served(note, self.BODY.replace("\n", newline))
                    self.assertIsNotNone(mcp_cycle.parse_cycle_block(note))

    def test_valid_block_next_to_loose_text_is_used_and_the_mark_stays(self):
        # O texto solto pode ser parte da nota: sai com o cabeçalho, mas é dito.
        for lines in ("Max RPE 8", "nota: |\n  um\n ---\n  dois", " ---\nMax RPE: 8", "a:b",
                      "🏋️ Max RPE 8", "b]", "]]",
                      *(f"{symbol}Max RPE: 8" for symbol in (*">*[]{}!|`+-~=&%@", "> ", "* ", "**"))):
            with self.subTest(lines):
                text = self.with_lines(lines)
                self.assertEqual(mcp_cycle.parse_cycle_block(text), block())
                self.assert_served(text, f"{LEFT_OUT}\n{self.BODY}")

    def test_notes_without_a_key_are_served_as_before(self):
        body = "# Nota\n\nrotina_A: no corpo\n\n---\n\n ---\nfim\n"
        for name, header in {
                "sem front matter": "", "sem bloco": "---\ntags: [a]\n---\n",
                "multilinha": "---\nnota: |\n  um\n ---\n  dois\n---\n",
                "solto": "---\ntexto solto\n---\n",
                "chave comentada": "---\n# rotina_A: id-ficticio\n  # Rotina B: x\ntags: [a]\n---\n",
                "espaço no fim": "--- \ntags: [a]\n---  \n"}.items():
            with self.subTest(name):
                self.assert_served(header + body, header + body)
                self.assertIsNone(mcp_cycle.parse_cycle_block(header + body))
        for text in ("", "\n---\na: 1\n", "texto\n---\n", "----\na: 1\n", "---\na: 1\nTexto.\n"):
            with self.subTest(text):
                self.assert_served(text, text)

    def test_any_note_with_a_block_name_loses_the_header_with_the_mark(self):
        for line in ("tags: [rotina_treino]", "description: trocar rotina_A e rotina_B"):
            with self.subTest(line):
                self.assert_served(f"---\n{line}\n---\nCorpo.\n", f"{LEFT_OUT}\nCorpo.\n")

    def test_long_lines_are_served_in_linear_time(self):
        size = mcp_notes.MAX_BYTES - 100
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "current-cycle.md").touch()
            note = mcp_notes.Note("current-cycle.md", root / "current-cycle.md")
            for name, text in {
                    "rotina-": "---\n" + "rotina-" * (size // 7) + "!",
                    "{,": "---\nx: " + "{," * (size // 2) + "\n---\nFase.\n",
                    "{": "---\nx: " + "{" * size + "\n---\nFase.\n",
                    "espaços": "---\nrotina_A: i\nabc" + " " * size + "x\n---\nFase.\n"}.items():
                with self.subTest(name):
                    (root / "current-cycle.md").write_text(text, encoding="utf-8")
                    started = time.perf_counter()
                    mcp_notes.read_note(note, root, doubts=[])
                    self.assertLess(time.perf_counter() - started, 1)


class TimezoneTests(unittest.TestCase):
    def test_today_is_sao_paulo_date(self):
        late_night = datetime(2026, 11, 10, 1, 30, tzinfo=timezone.utc)
        self.assertEqual(mcp_cycle.today_sao_paulo(late_night), date(2026, 11, 9))
        self.assertEqual(mcp_cycle.today_sao_paulo(datetime(2026, 11, 10, 3, 0, tzinfo=timezone.utc)),
                         date(2026, 11, 10))

    def test_fixed_offset_fallback_without_tz_database(self):
        import zoneinfo

        late_night = datetime(2026, 11, 10, 1, 30, tzinfo=timezone.utc)
        with patch.object(zoneinfo, "ZoneInfo", side_effect=zoneinfo.ZoneInfoNotFoundError("x")):
            self.assertEqual(mcp_cycle.today_sao_paulo(late_night), date(2026, 11, 9))

    def test_period_default_uses_sao_paulo_today(self):
        from treino_evolucao import mcp_data

        with patch.object(mcp_data, "today_sao_paulo", return_value=date(2026, 11, 9)):
            self.assertEqual(mcp_data.period(weeks=1), (date(2026, 11, 2), None))


try:
    from mcp.client import Client

    from treino_evolucao import mcp_server
except ImportError:  # pacote instalado sem o extra [mcp]
    Client = None


class CycleConn:
    """Conexão falsa da visão v_session_routine; guarda o SQL e os parâmetros."""

    calls = []

    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        CycleConn.calls.append((sql, params))
        rows = self.rows

        class Result:
            def fetchall(self):
                return rows

            def fetchone(self):
                return (max(row[0] for row in rows) if rows else None,)

        return Result()


@unittest.skipIf(Client is None, "SDK mcp não instalado (pip install -e .[mcp])")
class CycleServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "rules").mkdir()
        (self.root / "rules" / "operational-restrictions.md").write_text(
            "# Operational restrictions (fictional)\n- Max RPE 8.\n", encoding="utf-8")
        CycleConn.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def server(self, note_text, rows=(), connect=None):
        (self.root / "current-cycle.md").write_text(note_text, encoding="utf-8")
        connect = connect or (lambda: CycleConn(list(rows)))
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(self.root)}):
            return mcp_server.build_server(connect=connect, today=lambda: date(2026, 11, 4))

    def run_client(self, server, fn):
        import asyncio

        async def run():
            async with Client(server) as client:
                return await fn(client)
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(self.root)}):
            return asyncio.run(run())

    def vault_with_cycle_in_logs(self):
        """Cofre fictício: ciclo vigente numa pasta de logs e uma cópia arquivada dentro de Logs."""
        logs = self.root / "04-Logs e Aprendizados"
        archived = self.root / "98-Arquivo" / "Logs"
        for folder in (logs, archived, self.root / "Pasta ficticia"):
            folder.mkdir(parents=True)
        (logs / "00-Ciclo Atual.md").write_text(BLOCK, encoding="utf-8")
        (logs / "2026-04 registro ficticio.md").write_text("# Registro fictício\n", encoding="utf-8")
        (archived / "Ciclo Atual (até 2026-01-04).md").write_text(
            BLOCK.replace("rot-ficticia", "rot-antiga"), encoding="utf-8")
        (self.root / "Pasta ficticia" / "nota.md").write_text("# Nota fictícia\n", encoding="utf-8")

    def test_current_cycle_note_inside_a_logs_folder_is_the_current_cycle(self):
        self.vault_with_cycle_in_logs()
        notes = mcp_notes.allowed_notes(self.root)
        roles = {note.relative: mcp_notes.note_role(note.relative) for note in notes}
        self.assertEqual(roles["04-Logs e Aprendizados/00-Ciclo Atual.md"], "current_cycle")
        self.assertIsNone(roles["98-Arquivo/Logs/Ciclo Atual (até 2026-01-04).md"])
        self.assertIsNone(roles["04-Logs e Aprendizados/2026-04 registro ficticio.md"])
        line = mcp_server.startup_line(notes)
        self.assertIn("(1 restrictions, 1 current cycle)", line)
        self.assertNotIn("Ciclo", line)
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(self.root)}):
            server = mcp_server.build_server(
                connect=lambda: CycleConn(sessions((2, "A"), (3, "B"))),
                today=lambda: date(2026, 11, 4))

        async def fn(client):
            state = await client.call_tool("cycle_state", {})
            constraints = await client.call_tool("training_constraints", {})
            return state, constraints
        state, constraints = self.run_client(server, fn)
        payload = json.loads(state.content[0].text)
        self.assertEqual(payload["state"]["status"], "ok")
        self.assertEqual(payload["state"]["next_routine"], "D")
        self.assertEqual(payload["rules_from"]["uri"],
                         "notes://methodology/04-Logs%20e%20Aprendizados/00-Ciclo%20Atual.md")
        constraints_payload = json.loads(constraints.content[0].text)
        self.assertEqual(len(constraints_payload["current_cycle"]), 1)
        for text in (state.content[0].text, constraints.content[0].text):
            self.assertNotIn("rot-ficticia", text)
            self.assertNotIn("rot-antiga", text)

    def test_two_current_cycle_notes_outside_the_archive_stay_an_error(self):
        self.vault_with_cycle_in_logs()
        (self.root / "current-cycle.md").write_text(BLOCK, encoding="utf-8")
        notes = mcp_notes.allowed_notes(self.root)
        self.assertIn("(1 restrictions, 2 current cycle)", mcp_server.startup_line(notes))
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(self.root)}):
            payload = mcp_server.cycle_state(notes, lambda: CycleConn([]), date(2026, 11, 4))
        self.assertEqual(payload["state"]["status"], "invalid_block")
        self.assertIn("more than one current-cycle note", payload["state"]["reason"])

    def test_archived_cycle_copy_does_not_compete_with_the_current_one(self):
        # ADR 0011: o arquivo é servido, mas uma cópia antiga do ciclo com bloco não vira
        # "mais de uma nota do ciclo" e não leva ids ao cliente.
        (self.root / "98-Arquivo").mkdir()
        (self.root / "98-Arquivo" / "ciclo atual antigo.md").write_text(
            BLOCK.replace("rot-ficticia", "rot-antiga"), encoding="utf-8")
        server = self.server(BLOCK, sessions((2, "A"), (3, "B")))

        async def fn(client):
            state = await client.call_tool("cycle_state", {})
            constraints = await client.call_tool("training_constraints", {})
            resources = (await client.list_resources()).resources
            texts = [(await client.read_resource(r.uri)).contents[0].text for r in resources]
            return state, constraints, [r.name for r in resources], texts
        state, constraints, names, texts = self.run_client(server, fn)
        payload = json.loads(state.content[0].text)
        self.assertEqual(payload["state"]["status"], "ok")
        self.assertEqual(payload["rules_from"]["uri"], "notes://methodology/current-cycle.md")
        self.assertEqual(len(json.loads(constraints.content[0].text)["current_cycle"]), 1)
        self.assertIn("98-Arquivo/ciclo atual antigo.md", names)
        for text in texts:
            self.assertNotIn("rot-antiga", text)
            self.assertNotIn("rot-ficticia", text)

    def test_cycle_state_ok_and_ids_never_leave(self):
        server = self.server(BLOCK, sessions((2, "A"), (3, "B")))

        async def fn(client):
            state = await client.call_tool("cycle_state", {})
            constraints = await client.call_tool("training_constraints", {})
            resources = (await client.list_resources()).resources
            texts = [(await client.read_resource(r.uri)).contents[0].text for r in resources]
            return state, constraints, texts, client.instructions
        state, constraints, texts, instructions = self.run_client(server, fn)
        payload = json.loads(state.content[0].text)
        self.assertEqual(payload["view"], "v_session_routine")
        self.assertEqual(payload["data_through"], "2026-11-03")
        self.assertEqual(payload["rules_from"]["uri"], "notes://methodology/current-cycle.md")
        self.assertEqual(payload["state"]["status"], "ok")
        self.assertEqual(payload["state"]["next_routine"], "D")
        self.assertEqual(payload["state"]["computed_on"], "2026-11-04")
        sql, params = CycleConn.calls[0]
        self.assertIn("FROM v_session_routine", sql)
        self.assertEqual(params[:2], [date(2026, 11, 2), date(2026, 11, 4)])
        constraints_payload = json.loads(constraints.content[0].text)
        self.assertEqual(constraints_payload["cycle_state"]["state"]["next_routine"], "D")
        self.assertIn("hypertrophy", constraints_payload["current_cycle"][0]["text"])
        for text in [state.content[0].text, constraints.content[0].text, *texts, instructions or ""]:
            self.assertNotIn("rot-ficticia", text)
            self.assertNotIn("rotina_", text)
        self.assertIn("use the computed cycle_state", instructions)

    def test_routine_lists_never_leave_the_server(self):
        for name, text in {"inline": INLINE_LIST, "block": BLOCK_LIST}.items():
            with self.subTest(name):
                server = self.server(text, sessions((2, ALT_A), (3, "B")))

                async def fn(client):
                    state = await client.call_tool("cycle_state", {})
                    constraints = await client.call_tool("training_constraints", {})
                    resources = (await client.list_resources()).resources
                    texts = [(await client.read_resource(r.uri)).contents[0].text for r in resources]
                    return state, constraints, texts, client.instructions
                state, constraints, texts, instructions = self.run_client(server, fn)
                payload = json.loads(state.content[0].text)
                self.assertEqual(payload["state"]["status"], "ok")
                self.assertEqual(payload["state"]["current_week"]["done"], ["A", "B"])
                self.assertEqual(payload["state"]["next_routine"], "D")
                for served in [state.content[0].text, constraints.content[0].text, *texts,
                               instructions or ""]:
                    self.assertNotIn("rot-ficticia", served)
                    self.assertNotIn("rotina_", served)

    def test_not_configured_does_not_open_the_database(self):
        def connect():
            raise AssertionError("database must not be opened")
        server = self.server("# Current cycle (fictional)\n- Block: hypertrophy.\n", connect=connect)

        async def fn(client):
            return await client.call_tool("cycle_state", {})
        payload = json.loads(self.run_client(server, fn).content[0].text)
        self.assertEqual(payload["state"]["status"], "not_configured")
        self.assertIsNone(payload["rules_from"])

    def test_invalid_block_names_the_key(self):
        server = self.server(BLOCK.replace("rotina_C: rot-ficticia-c\n", ""))

        async def fn(client):
            return await client.call_tool("training_constraints", {})
        payload = json.loads(self.run_client(server, fn).content[0].text)
        state = payload["cycle_state"]["state"]
        self.assertEqual(state["status"], "invalid_block")
        self.assertIn("rotina_C", state["reason"])
        self.assertEqual(CycleConn.calls, [])

    def test_invalid_routine_key_in_server_is_invalid_block_and_never_served(self):
        server = self.server(BLOCK.replace("rotina_A: rot-ficticia-a", "  rotina_A: rot-ficticia-a"))

        async def fn(client):
            constraints = await client.call_tool("training_constraints", {})
            resources = (await client.list_resources()).resources
            texts = [(await client.read_resource(r.uri)).contents[0].text for r in resources]
            return constraints, texts, client.instructions
        constraints, texts, instructions = self.run_client(server, fn)
        payload = json.loads(constraints.content[0].text)
        self.assertEqual(payload["cycle_state"]["state"]["status"], "invalid_block")
        for text in [constraints.content[0].text, *texts, instructions or ""]:
            self.assertNotIn("rot-ficticia", text)

    def test_unexpected_failure_keeps_training_constraints_working(self):
        server = self.server(BLOCK, sessions((2, "A")))

        async def fn(client):
            return (await client.call_tool("training_constraints", {}),
                    await client.call_tool("cycle_state", {}))
        with patch.object(mcp_cycle, "compute_state", side_effect=RuntimeError("boom")):
            constraints, state = self.run_client(server, fn)
        self.assertFalse(constraints.is_error)
        payload = json.loads(constraints.content[0].text)
        self.assertEqual(payload["cycle_state"]["state"],
                         {"status": "unavailable", "reason": "cycle state failed (RuntimeError)"})
        self.assertIn("Max RPE 8", payload["restrictions"][0]["text"])
        self.assertIn("hypertrophy", payload["current_cycle"][0]["text"])
        self.assertFalse(state.is_error)
        self.assertNotIn("boom", constraints.content[0].text + state.content[0].text)

    def test_database_failure_keeps_training_constraints_working(self):
        def broken():
            raise RuntimeError("postgresql://usuario:senha-secreta@host/db")
        server = self.server(BLOCK, connect=broken)

        async def fn(client):
            return await client.call_tool("training_constraints", {})
        result = self.run_client(server, fn)
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertEqual(payload["cycle_state"]["state"],
                         {"status": "unavailable", "reason": "database query failed (RuntimeError)"})
        self.assertIn("Max RPE 8", payload["restrictions"][0]["text"])
        self.assertNotIn("senha-secreta", result.content[0].text)


if __name__ == "__main__":
    unittest.main()
