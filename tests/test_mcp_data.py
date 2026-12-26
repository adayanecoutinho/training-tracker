"""Consultas do MCP sem banco: colunas permitidas, recorte de datas e formato da resposta."""

import unittest
from datetime import date
from decimal import Decimal

from treino_evolucao import mcp_data


class FakeConn:
    def __init__(self, rows, through=date(2026, 3, 30)):
        self.rows, self.through, self.sql = rows, through, []

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        conn = self

        class Result:
            def fetchall(self):
                return conn.rows

            def fetchone(self):
                return (conn.through,)

        return Result()


class ColumnTests(unittest.TestCase):
    def test_no_free_text_column_is_ever_selected(self):
        self.assertEqual(len(mcp_data.VIEWS), 5)
        for view in mcp_data.VIEWS.values():
            self.assertFalse(set(view.columns) & mcp_data.FORBIDDEN_COLUMNS, view.name)
            self.assertNotIn("title", view.columns)

    def test_query_selects_only_listed_columns_and_passes_values_as_parameters(self):
        conn = FakeConn([(date(2026, 3, 2), "Supino reto", Decimal("60"), 8, Decimal("76.00"),
                          Decimal("62.5"), 6)])
        result = mcp_data.query_view(conn, "exercise_progression", date(2026, 1, 1),
                                     exercise="supino reto'; drop table sets; --")
        sql, params = conn.sql[0]
        self.assertTrue(sql.startswith("SELECT date, canonical_name, best_weight_kg"))
        self.assertNotIn("drop table", sql)
        self.assertIn("supino reto'; drop table sets; --", params)
        self.assertEqual(result["rows"][0]["best_e1rm"], 76.0)
        self.assertEqual(result["rows"][0]["date"], "2026-03-02")
        self.assertEqual(result["data_through"], "2026-03-30")
        self.assertEqual(set(result["rows"][0]), set(mcp_data.VIEWS["exercise_progression"].columns))
        for key in ("view", "source", "units", "period"):
            self.assertIn(key, result)

    def test_limit_and_truncation(self):
        # O banco devolve do mais novo para o mais antigo; a resposta sai crescente.
        conn = FakeConn([(date(2026, 3, d), 1, 1, 30.0, 5.0) for d in (16, 9, 2)])
        result = mcp_data.query_view(conn, "weekly_cardio", date(2026, 1, 1), limit=2)
        self.assertEqual((result["row_count"], result["truncated"]), (2, True))
        self.assertEqual(conn.sql[0][1][-1], 3)
        self.assertEqual([row["week_start"] for row in result["rows"]],
                         ["2026-03-09", "2026-03-16"])

    def test_order_is_descending_in_every_column_only_for_the_cut(self):
        for key, order in (("session_summary", "date DESC"),
                           ("weekly_volume_by_muscle", "week_start DESC, muscle DESC"),
                           ("exercise_progression", "date DESC, canonical_name DESC"),
                           ("weekly_cardio", "week_start DESC")):
            conn = FakeConn([])
            mcp_data.query_view(conn, key, date(2026, 1, 1))
            self.assertIn(f" ORDER BY {order} LIMIT %s", conn.sql[0][0])
        conn = FakeConn([])
        mcp_data.cycle_sessions(conn, date(2026, 1, 1), date(2026, 2, 1))
        self.assertIn(" ORDER BY date, seq LIMIT %s", conn.sql[0][0])

    def test_order_uses_only_listed_columns(self):
        # O papel do banco só lê View.columns: outra coluna no ORDER BY falharia em produção.
        for view in mcp_data.VIEWS.values():
            self.assertLessEqual(set(view.order), set(view.columns), view.name)

    def test_list_exercises_respects_limit_and_truncation(self):
        conn = FakeConn([("Agachamento livre", i, date(2026, 1, 1), date(2026, 3, i))
                         for i in range(1, 4)])
        result = mcp_data.list_exercises(conn, limit=2)
        self.assertEqual((result["row_count"], result["truncated"]), (2, True))
        self.assertEqual(conn.sql[0][1], [3])
        self.assertEqual(len(result["rows"]), 2)


class PeriodTotalsTests(unittest.TestCase):
    def test_totals_read_the_three_daily_views_with_parameters_only(self):
        conn = FakeConn([("Exercicio A", Decimal(18), 6, Decimal(1200))])
        result = mcp_data.period_totals(conn, date(2026, 3, 1), date(2026, 3, 30), limit=5)
        selects = [sql for sql, _ in conn.sql if "GROUP BY" in sql]
        self.assertEqual(len(selects), 3)
        for view, sql in zip(mcp_data.DAILY_VIEWS.values(), selects):
            self.assertIn(f"FROM {view} WHERE date >= %s AND date <= %s", sql)
        for sql, params in conn.sql:
            lowered = sql.lower()
            for column in mcp_data.FORBIDDEN_COLUMNS:
                self.assertNotRegex(lowered, rf"\b{column}\b", sql)
            if params:
                self.assertEqual(params, [date(2026, 3, 1), date(2026, 3, 30), 6])
        self.assertEqual(result["exercises"][0], {"canonical_name": "Exercicio A",
                                                  "effective_sets": 18.0, "sessions": 6,
                                                  "effective_tonnage_kg": 1200.0})
        self.assertEqual(result["data_through"]["v_daily_cardio_by_sport"], "2026-03-30")
        self.assertEqual(result["period"], {"from": "2026-03-01", "to": "2026-03-30"})

    def test_totals_truncate_each_list(self):
        conn = FakeConn([("Musculo B", Decimal(2))] * 3)
        result = mcp_data.period_totals(conn, date(2026, 3, 1), limit=2)
        self.assertEqual(result["truncated"], {"exercises": True, "muscles": True, "cardio": True})
        self.assertEqual(len(result["muscles"]), 2)
        self.assertEqual(conn.sql[0][1], [date(2026, 3, 1), 3])


class PeriodTests(unittest.TestCase):
    def test_default_and_explicit_periods(self):
        today = date(2026, 3, 30)
        self.assertEqual(mcp_data.period(today=today), (date(2026, 2, 2), None))
        self.assertEqual(mcp_data.period(weeks=1, today=today), (date(2026, 3, 23), None))
        self.assertEqual(mcp_data.period(since="2026-01-05", until="2026-02-01"),
                         (date(2026, 1, 5), date(2026, 2, 1)))

    def test_invalid_input_does_not_echo_the_value(self):
        for kwargs in ({"weeks": 0}, {"weeks": 9999}, {"since": "texto-qualquer"},
                       {"since": "2026-02-01", "until": "2026-01-01"}):
            with self.assertRaises(ValueError) as raised:
                mcp_data.period(**kwargs)
            self.assertNotIn("texto-qualquer", str(raised.exception))

    def test_missing_url_is_a_config_error_without_secrets(self):
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, {"TREINO_MCP_DATABASE_URL": ""}), \
                patch.object(mcp_data, "load_env"):
            with self.assertRaises(mcp_data.ConfigError):
                mcp_data.connect_readonly()


if __name__ == "__main__":
    unittest.main()
