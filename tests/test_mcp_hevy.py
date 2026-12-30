"""Rotinas do Hevy pelo agente (ADR 0014), contra um servidor Hevy falso e local.

Nunca a API real, nunca uma chave real: a chave, as rotinas, os templates, as cargas e as
notas são fictícios ("ZZ teste MCP").
"""

import asyncio
import io
import json
import logging
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.fakes import fake_hevy
from tests.fakes.fake_hevy import AGENT_FOLDER_ID, FakeHevy, routine
from treino_evolucao import mcp_hevy, mcp_identity
from treino_evolucao.mcp_hevy import Client, Hevy, HevyError, Snapshots

try:
    from mcp.client import Client as MCPClient
    from mcp.server.mcpserver import MCPServer

    from treino_evolucao import cli, mcp_server
except ImportError:  # sem o extra [mcp]
    MCPClient = None
try:
    from starlette.testclient import TestClient
except ImportError:  # sem httpx
    TestClient = None

NOTES = Path(__file__).resolve().parents[1] / "examples" / "notes"
GATEWAY_KEY = b"fictional-test-key-for-adr-0012!"
NOW = 1_800_000_000
ACCEPT = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
HEVY_TOOLS = {"hevy_list_routines", "hevy_get_routine", "hevy_find_exercise_templates",
              "hevy_preview_routine", "hevy_save_routine"}
READ = ("training:read", "training:hevy:read")
ALL = ("training:read", "training:hevy:read", "training:hevy:write")
SECRET_TITLE = "ZZ teste MCP sentinela"
SECRET_NOTE = "nota-ficticia-sentinela"
SECRET_WEIGHT = 37.5


def proposal(title=SECRET_TITLE, rest=120, weight=SECRET_WEIGHT, note=SECRET_NOTE,
             superset=None):
    return {"title": title, "exercises": [
        {"template_id": "AAAA0001", "rest_seconds": rest, "superset": superset,
         "notes": [note] if note is not None else None,
         "sets": [{"type": "warmup", "weight_kg": 10, "reps": 12},
                  {"type": "normal", "weight_kg": weight, "rep_range": {"start": 8, "end": 10}}]},
        {"template_id": "AAAA0003", "rest_seconds": 60, "superset": superset, "notes": [],
         "sets": [{"type": "normal", "duration_seconds": 30}]},
    ]}


class Case(unittest.TestCase):
    keep = 10

    def setUp(self):
        self.fake = FakeHevy()
        self.addCleanup(self.fake.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.snapshot_dir = Path(self.tmp.name) / "snapshots"
        self.snapshot_dir.mkdir()
        self.history = [("Exercicio A canonico ficticio", "AAAA0004")]
        self.hevy = self.make_hevy()

    def make_hevy(self, **kwargs):
        client = Client(fake_hevy.KEY, base_url=self.fake.url, request_timeout=0.5, budget=5)
        return Hevy(client, Snapshots(self.snapshot_dir, self.keep), "Agente",
                    history=lambda: self.history, **kwargs)

    def add_routine(self, **kwargs):
        item = routine(**kwargs)
        self.fake.routines[item["id"]] = item
        return item["id"]

    def code(self, fn, *args, **kwargs):
        with self.assertRaises(HevyError) as caught:
            fn(*args, **kwargs)
        return caught.exception.code

    def update(self, routine_id, body, base=None):
        base = base if base is not None else self.hevy.get_routine(routine_id)["version"]
        preview = self.hevy.preview(body, routine_id, base)
        return self.hevy.save(body, routine_id, base, preview["proposal_hash"]), preview

    def snapshots(self):
        return sorted(path.name for path in self.snapshot_dir.glob("*.json"))


class ClientTests(Case):
    def test_only_the_six_routes_are_allowed(self):
        session = self.hevy.client.session()
        routine_id = "11111111-2222-3333-4444-555555555555"
        for method, path in (("DELETE", f"/v1/routines/{routine_id}"),
                             ("GET", "/v1/workouts"), ("POST", "/v1/routine_folders"),
                             ("PUT", "/v1/routine_folders/1"), ("GET", "/v1/routines/../workouts"),
                             ("POST", "/v1/workouts"), ("GET", "/v1/user/info"),
                             ("PUT", "/v1/routines/not-a-uuid")):
            with self.subTest(method=method, path=path), self.assertRaises(PermissionError):
                session.request(method, path)
        with self.assertRaises(PermissionError):
            session.request("GET", "/v1/routines", {"since": 1})
        self.assertEqual(self.fake.requests, [])
        for pair in (("GET", "/v1/routines"), ("GET", f"/v1/routines/{routine_id}"),
                     ("GET", "/v1/routine_folders"), ("GET", "/v1/exercise_templates"),
                     ("POST", "/v1/routines"), ("PUT", f"/v1/routines/{routine_id}")):
            self.assertTrue(mcp_hevy.route_allowed(*pair), pair)

    def test_redirect_is_not_followed(self):
        self.fake.plan.append(("GET", "/v1/routines", "redirect"))
        self.assertEqual(self.code(self.hevy.list_routines), "hevy_unavailable")
        self.assertEqual(len(self.fake.requests), 2)  # pastas, depois a lista redirecionada

    def test_status_codes_are_fixed_and_carry_no_body(self):
        routine_id = self.add_routine()
        for status, code in ((400, "hevy_rejected"), (404, "hevy_rejected"), (401, "hevy_auth"),
                             (403, "hevy_auth"), (429, "rate_limited"), (500, "hevy_unavailable"),
                             (503, "hevy_unavailable")):
            self.fake.plan.append(("GET", f"/v1/routines/{routine_id}", status))
            with self.assertRaises(HevyError) as caught:
                self.hevy.get_routine(routine_id)
            self.assertEqual(caught.exception.code, code)
            self.assertNotIn("fictional body", str(caught.exception))

    def test_read_timeout_is_unavailable(self):
        routine_id = self.add_routine()
        self.fake.plan.append(("GET", f"/v1/routines/{routine_id}", "hang"))
        self.assertEqual(self.code(self.hevy.get_routine, routine_id), "hevy_unavailable")

    def test_call_budget_stops_further_requests(self):
        ticks = iter([0, 0, 50, 50, 50])
        client = Client(fake_hevy.KEY, base_url=self.fake.url, clock=lambda: next(ticks))
        session = client.session()
        session.request("GET", "/v1/routine_folders", {"page": 1, "pageSize": 10})
        with self.assertRaises(HevyError):
            session.request("GET", "/v1/routine_folders", {"page": 1, "pageSize": 10})
        self.assertEqual(len(self.fake.requests), 1)
        self.assertEqual((mcp_hevy.REQUEST_TIMEOUT, mcp_hevy.CALL_BUDGET), (10.0, 40.0))

    def test_a_write_never_starts_without_a_full_request_of_time_left(self):
        ticks = iter([0, 35])
        client = Client(fake_hevy.KEY, base_url=self.fake.url, clock=lambda: next(ticks))
        with self.assertRaises(HevyError) as caught:
            client.session().request("POST", "/v1/routines", body={"routine": {}})
        self.assertEqual(caught.exception.code, "hevy_unavailable")
        self.assertEqual(self.fake.requests, [])


class ReadTests(Case):
    def test_list_and_get_agree_on_the_version(self):
        routine_id = self.add_routine()
        listed = self.hevy.list_routines()["routines"]
        got = self.hevy.get_routine(routine_id)
        self.assertEqual(listed[0]["version"], got["version"])
        self.assertEqual(listed[0]["folder_title"], "Agente")
        self.assertEqual(listed[0]["exercise_count"], 2)
        first = got["routine"]["exercises"][0]
        self.assertEqual(first["title"], "Exercicio A (Ficticio)")
        self.assertEqual(first["notes"], ["Nota ficticia"])
        self.assertEqual(first["sets"][1], {"type": "normal", "weight_kg": 20,
                                            "rep_range": {"start": 8, "end": 10}})

    def test_uppercase_routine_id_is_accepted_to_read_and_to_update(self):
        routine_id = "F1C71C1A-0B2D-4E5F-8A9B-0123456789AB"
        self.add_routine(routine_id=routine_id)
        self.assertEqual(self.hevy.get_routine(routine_id)["routine_id"], routine_id)
        result, _ = self.update(routine_id, proposal(rest=120))
        self.assertEqual((result["result"], result["routine_id"]), ("updated", routine_id))
        self.assertEqual(self.fake.writes(), [("PUT", f"/v1/routines/{routine_id}")])

    def test_templates_come_from_history_first_then_the_cached_catalog(self):
        found = self.hevy.find_templates("exercicio a")
        self.assertEqual([(item["template_id"], item["source"]) for item in found["templates"]],
                         [("AAAA0004", "history"), ("AAAA0001", "catalog")])
        self.hevy.find_templates("prancha")
        catalog_reads = [path for _, path, _ in self.fake.requests if "templates" in path]
        self.assertEqual(len(catalog_reads), 1)  # cache de 24 h

    def test_catalog_cache_expires_after_24_hours(self):
        now = [0.0]
        hevy = self.make_hevy(clock=lambda: now[0])
        hevy.find_templates("prancha")
        now[0] = 24 * 3600 - 1
        hevy.find_templates("prancha")
        now[0] = 24 * 3600 + 1
        hevy.find_templates("prancha")
        catalog_reads = [path for _, path, _ in self.fake.requests if "templates" in path]
        self.assertEqual(len(catalog_reads), 2)

    def test_history_failure_falls_back_to_the_catalog(self):
        def broken():
            raise RuntimeError("fictional database failure")
        hevy = self.make_hevy()
        hevy.history = broken
        found = hevy.find_templates("exercicio a")
        self.assertFalse(found["history_available"])
        self.assertEqual({item["source"] for item in found["templates"]}, {"catalog"})


class UpdateTests(Case):
    def test_update_snapshots_then_puts_and_verifies(self):
        routine_id = self.add_routine()
        result, preview = self.update(routine_id, proposal(rest=120))
        self.assertEqual(result["result"], "updated")
        self.assertIn("~ 1. Exercicio A (Ficticio) [AAAA0001], rest 120 s (was: Exercicio A "
                      "(Ficticio) [AAAA0001], rest 90 s)", preview["text"])
        self.assertEqual(self.fake.writes(), [("PUT", f"/v1/routines/{routine_id}")])
        stored = self.fake.routines[routine_id]
        self.assertEqual(stored["folder_id"], AGENT_FOLDER_ID)  # o PUT não move a rotina
        self.assertEqual(stored["exercises"][0]["rest_seconds"], 120)
        self.assertEqual(self.snapshots(), [result["snapshot_id"] + ".json"])
        self.assertEqual(result["version"], self.hevy.get_routine(routine_id)["version"])

    def test_omitted_notes_keep_the_current_ones(self):
        routine_id = self.add_routine(note="Nota ficticia que fica")
        body = proposal(note=None)
        result, preview = self.update(routine_id, body)
        self.assertEqual(result["result"], "updated")
        self.assertIn("exercise 1: notes kept from the current routine", preview["warnings"])
        notes = self.fake.routines[routine_id]["exercises"][0]["pinned_notes"]
        self.assertEqual([note["content"] for note in notes], ["Nota ficticia que fica"])
        put = [body for method, _, body in self.fake.requests if method == "PUT"][0]
        self.assertNotIn("notes", put["routine"]["exercises"][0])
        self.assertEqual(put["routine"]["exercises"][0]["pinned_notes"],
                         [{"content": "Nota ficticia que fica"}])

    def test_proposal_changed_sends_nothing(self):
        routine_id = self.add_routine()
        base = self.hevy.get_routine(routine_id)["version"]
        preview = self.hevy.preview(proposal(rest=120), routine_id, base)
        self.assertEqual(self.code(self.hevy.save, proposal(rest=150), routine_id, base,
                                   preview["proposal_hash"]), "proposal_changed")
        self.assertEqual(self.code(self.hevy.save, proposal(rest=120), routine_id, base, ""),
                         "proposal_changed")
        self.assertEqual(self.fake.writes(), [])
        self.assertEqual(self.snapshots(), [])

    def test_already_applied_comes_before_stale_version(self):
        routine_id = self.add_routine()
        old_base = self.hevy.get_routine(routine_id)["version"]
        first, _ = self.update(routine_id, proposal(rest=120), base=old_base)
        self.assertEqual(first["result"], "updated")
        again, _ = self.update(routine_id, proposal(rest=120), base=old_base)
        self.assertEqual(again["result"], "already_applied")
        self.assertIsNone(again["snapshot_id"])
        self.assertEqual(len(self.fake.writes()), 1)

    def test_stale_version(self):
        routine_id = self.add_routine()
        old_base = self.hevy.get_routine(routine_id)["version"]
        self.update(routine_id, proposal(rest=120))
        preview = self.hevy.preview(proposal(rest=150), routine_id, old_base)
        self.assertTrue(any(w.startswith("stale_version") for w in preview["warnings"]))
        self.assertEqual(self.code(self.hevy.save, proposal(rest=150), routine_id, old_base,
                                   preview["proposal_hash"]), "stale_version")
        self.assertEqual(len(self.fake.writes()), 1)

    def test_rate_limited_never_retries(self):
        routine_id = self.add_routine()
        self.fake.plan.append(("PUT", f"/v1/routines/{routine_id}", 429))
        base = self.hevy.get_routine(routine_id)["version"]
        preview = self.hevy.preview(proposal(), routine_id, base)
        self.assertEqual(self.code(self.hevy.save, proposal(), routine_id, base,
                                   preview["proposal_hash"]), "rate_limited")
        self.assertEqual(len(self.fake.writes()), 1)

    def test_timeout_after_the_put_is_indeterminate_then_already_applied(self):
        routine_id = self.add_routine()
        self.fake.plan.append(("PUT", f"/v1/routines/{routine_id}", "land_then_hang"))
        base = self.hevy.get_routine(routine_id)["version"]
        preview = self.hevy.preview(proposal(), routine_id, base)
        first = self.hevy.save(proposal(), routine_id, base, preview["proposal_hash"])
        self.assertEqual(first["result"], "indeterminate")
        self.assertIn("hevy_get_routine", first["message"])
        again = self.hevy.save(proposal(), routine_id, base, preview["proposal_hash"])
        self.assertEqual(again["result"], "already_applied")
        self.assertEqual(len(self.fake.writes()), 1)

    def test_server_error_after_a_write_is_indeterminate(self):
        routine_id = self.add_routine()
        self.fake.plan.append(("PUT", f"/v1/routines/{routine_id}", 502))
        result, _ = self.update(routine_id, proposal())
        self.assertEqual(result["result"], "indeterminate")

    def test_unchanged_round_trip_of_edge_values_is_already_applied(self):
        item = routine(note="Nota A")
        item["notes"] = "Nota ficticia da rotina"
        item["exercises"][0]["superset_id"] = 5
        item["exercises"][1]["superset_id"] = 5
        item["exercises"][0]["sets"].append({"index": 2, "type": "dropset", "weight_kg": 0,
                                             "reps": 8, "rep_range": {"start": 6, "end": 8}})
        item["exercises"][1]["sets"][0].update({"duration_seconds": 0, "distance_meters": 0})
        self.fake.routines[item["id"]] = item
        got = self.hevy.get_routine(item["id"])
        result, preview = self.update(item["id"], got["routine"], base=got["version"])
        self.assertEqual(result["result"], "already_applied")
        self.assertIn("No change", preview["text"])
        self.assertEqual(self.fake.writes(), [])

    def test_reorder_keeps_the_notes_of_each_template(self):
        routine_id = self.add_routine(note="Nota do exercicio A")
        body = proposal(note=None)
        body["exercises"].reverse()
        result, _ = self.update(routine_id, body)
        self.assertEqual(result["result"], "updated")
        stored = self.fake.routines[routine_id]["exercises"]
        self.assertEqual(stored[1]["exercise_template_id"], "AAAA0001")
        self.assertEqual([note["content"] for note in stored[1]["pinned_notes"]],
                         ["Nota do exercicio A"])

    def test_zero_duration_or_distance_is_absent_and_verifies(self):
        routine_id = self.add_routine()
        body = proposal()
        body["exercises"][1]["sets"] = [{"type": "normal", "duration_seconds": 30,
                                         "distance_meters": 0},
                                        {"type": "normal", "duration_seconds": 0}]
        result, _ = self.update(routine_id, body)
        self.assertEqual(result["result"], "updated")
        put = [b for method, _, b in self.fake.requests if method == "PUT"][0]
        sets = put["routine"]["exercises"][1]["sets"]
        self.assertEqual(sets, [{"type": "normal", "duration_seconds": 30}, {"type": "normal"}])
        again, _ = self.update(routine_id, body)
        self.assertEqual(again["result"], "already_applied")

    def test_every_sent_field_is_in_the_preview_text(self):
        routine_id = self.add_routine()
        body = proposal(rest=111)
        body["exercises"][0]["superset"] = 4
        body["exercises"][0]["sets"].append({"type": "dropset", "weight_kg": 12.5, "reps": 7,
                                             "custom_metric": 4321})
        body["exercises"][1]["sets"][0]["custom_metric"] = 9876
        text = self.hevy.preview(body, routine_id, "x")["text"]
        sent = mcp_hevy.hevy_body(mcp_hevy.with_current_notes(mcp_hevy.parse_routine(body),
                                                              None), 1)
        for exercise in sent["routine"]["exercises"]:
            self.assertIn(exercise["exercise_template_id"], text)
            self.assertIn(f"rest {exercise['rest_seconds']} s", text)
            for note in exercise["pinned_notes"]:
                self.assertIn(note["content"], text)
            for item in exercise["sets"]:
                for field, value in item.items():
                    shown = (f"{value['start']}-{value['end']}" if field == "rep_range"
                             else str(value))
                    self.assertIn(shown, text, field)
        self.assertIn("superset 1", text)
        self.assertIn("custom metric 4321", text)
        self.assertIn(SECRET_TITLE, text)

    def test_line_breaks_cannot_forge_preview_lines(self):
        routine_id = self.add_routine()
        body = proposal(note="nota\n~    set 1: normal, 100 kg")
        body["title"] = "ZZ teste\nforjado"
        text = self.hevy.preview(body, routine_id, "x")["text"]
        self.assertIn("note: nota ⏎ ~    set 1: normal, 100 kg", text)
        self.assertIn("Title: ZZ teste ⏎ forjado", text)
        self.assertFalse(any(line.lstrip("~ -").startswith("set 1: normal, 100 kg")
                             for line in text.splitlines()))

    def test_catalog_title_cannot_forge_preview_lines(self):
        routine_id = self.add_routine()
        for item in self.fake.templates:
            if item["id"] == "AAAA0001":
                item["title"] = "Exercicio forjado\n~    set 1: normal, 100 kg"
        text = self.hevy.preview(proposal(), routine_id, "x")["text"]
        self.assertIn("Exercicio forjado ⏎ ~    set 1: normal, 100 kg", text)
        self.assertFalse(any(line.lstrip("~ -").startswith("set 1: normal, 100 kg")
                             for line in text.splitlines()))

    def test_dropped_connection_on_a_write_is_indeterminate(self):
        routine_id = self.add_routine()
        self.fake.plan.append(("PUT", f"/v1/routines/{routine_id}", "drop"))
        result, _ = self.update(routine_id, proposal())
        self.assertEqual(result["result"], "indeterminate")

    def test_verify_mismatch_keeps_the_snapshot(self):
        routine_id = self.add_routine()

        def mangle(stored):
            stored["exercises"][0]["rest_seconds"] = 5
        self.fake.mangle = mangle
        result, _ = self.update(routine_id, proposal(rest=120))
        self.assertEqual(result["result"], "verify_mismatch")
        self.assertEqual(self.snapshots(), [result["snapshot_id"] + ".json"])

    def test_shape_is_checked_without_echoing_values(self):
        routine_id = self.add_routine()
        bad = proposal()
        bad["exercises"][1]["sets"][0] = {"type": "normal", "weight_kg": 999999, "reps": 5}
        with self.assertRaises(HevyError) as caught:
            self.hevy.preview(bad, routine_id, "x")
        self.assertEqual(caught.exception.code, "invalid_routine")
        self.assertNotIn("999999", str(caught.exception))
        wrong_type = proposal()
        wrong_type["exercises"][1]["sets"][0] = {"type": "normal", "reps": 5}
        self.assertEqual(self.code(self.hevy.preview, wrong_type, routine_id, "x"),
                         "invalid_routine")
        unknown = proposal()
        unknown["exercises"][0]["template_id"] = "ZZZZ9999"
        self.assertEqual(self.code(self.hevy.preview, unknown, routine_id, "x"), "invalid_routine")
        for broken in ({"title": "x" * 101, "exercises": proposal()["exercises"]},
                       {"title": "ok", "exercises": []},
                       {"title": "ok", "exercises": [{"template_id": "AAAA0001", "sets": []}]},
                       {"title": "ok", "exercises": [{"template_id": "AAAA0001", "sets": [
                           {"reps": 5}] * 21}]},
                       {"title": "ok", "extra": 1, "exercises": proposal()["exercises"]}):
            self.assertEqual(self.code(self.hevy.preview, broken), "invalid_routine")
        self.assertEqual(self.fake.writes(), [])


class CreateTests(Case):
    def create(self, body):
        preview = self.hevy.preview(body)
        return self.hevy.save(body, "", "", preview["proposal_hash"]), preview

    def test_create_only_in_the_agent_folder(self):
        result, preview = self.create(proposal())
        self.assertEqual(result["result"], "created")
        self.assertIn("Create in the agent folder `Agente`", preview["text"])
        stored = self.fake.routines[result["routine_id"]]
        self.assertEqual(stored["folder_id"], AGENT_FOLDER_ID)
        self.assertEqual(self.fake.writes(), [("POST", "/v1/routines")])
        self.assertIn("routine_id", result["message"])

    def test_missing_agent_folder_is_never_created(self):
        self.fake.folders = [folder for folder in self.fake.folders if folder["title"] != "Agente"]
        self.assertEqual(self.code(self.hevy.preview, proposal()), "folder_missing")
        self.assertEqual(self.fake.writes(), [])

    def test_title_exists_and_already_applied(self):
        first, _ = self.create(proposal())
        again, _ = self.create(proposal())
        self.assertEqual((again["result"], again["routine_id"]),
                         ("already_applied", first["routine_id"]))
        changed = proposal(rest=150)
        preview = self.hevy.preview(changed)
        self.assertTrue(any(w.startswith("title_exists") for w in preview["warnings"]))
        self.assertEqual(self.code(self.hevy.save, changed, "", "", preview["proposal_hash"]),
                         "title_exists")
        self.assertEqual(len(self.fake.writes()), 1)

    def test_same_title_in_another_folder_is_not_a_conflict(self):
        self.add_routine(title=SECRET_TITLE, folder_id=7000)
        result, _ = self.create(proposal())
        self.assertEqual(result["result"], "created")

    def test_superset_goes_in_a_second_step(self):
        result, preview = self.create(proposal(superset=3))
        self.assertEqual(result["result"], "created")
        self.assertIn("supersets are sent in a second step after the create", preview["warnings"])
        posts = [body for method, _, body in self.fake.requests if method == "POST"]
        self.assertEqual({e["superset_id"] for e in posts[0]["routine"]["exercises"]}, {None})
        stored = self.fake.routines[result["routine_id"]]
        self.assertEqual({e["superset_id"] for e in stored["exercises"]}, {0})

    def test_partial_when_the_superset_put_fails_then_finish_as_update(self):
        self.fake.plan.append(("PUT", r"/v1/routines/.*", 429))
        result, _ = self.create(proposal(superset=1))
        self.assertEqual(result["result"], "partial")
        routine_id = result["routine_id"]
        self.assertIn(routine_id, self.fake.routines)
        finished, _ = self.update(routine_id, proposal(superset=1))
        self.assertEqual(finished["result"], "updated")

    def test_lost_post_with_superset_retries_as_partial_then_update(self):
        self.fake.plan.append(("POST", "/v1/routines", "land_then_hang"))
        body = proposal(superset=0)
        preview = self.hevy.preview(body)
        first = self.hevy.save(body, "", "", preview["proposal_hash"])
        self.assertEqual(first["result"], "indeterminate")
        again = self.hevy.save(body, "", "", preview["proposal_hash"])
        self.assertEqual(again["result"], "partial")
        routine_id = again["routine_id"]
        self.assertEqual(list(self.fake.routines), [routine_id])
        finished, _ = self.update(routine_id, body)
        self.assertEqual(finished["result"], "updated")
        done = self.hevy.save(body, "", "", preview["proposal_hash"])
        self.assertEqual(done["result"], "already_applied")
        self.assertEqual(len(self.fake.routines), 1)

    def test_timeout_after_the_post_is_indeterminate_then_already_applied(self):
        self.fake.plan.append(("POST", "/v1/routines", "land_then_hang"))
        preview = self.hevy.preview(proposal())
        first = self.hevy.save(proposal(), "", "", preview["proposal_hash"])
        self.assertEqual((first["result"], first["routine_id"]), ("indeterminate", None))
        again = self.hevy.save(proposal(), "", "", preview["proposal_hash"])
        self.assertEqual(again["result"], "already_applied")
        self.assertEqual(len(self.fake.routines), 1)


class SnapshotTests(Case):
    keep = 3

    def test_retention_keeps_the_last_snapshots_per_routine(self):
        routine_id = self.add_routine()
        other_id = self.add_routine(title="Outra rotina ficticia")
        self.update(other_id, proposal(title="Outra rotina ficticia", rest=100))
        ids = []
        for rest in (100, 110, 120, 130, 140):
            result, _ = self.update(routine_id, proposal(rest=rest))
            ids.append(result["snapshot_id"])
        key = Snapshots.routine_key(routine_id)
        mine = [name for name in self.snapshots() if name.startswith(key)]
        self.assertEqual(mine, sorted(f"{item}.json" for item in ids[-3:]))
        self.assertEqual(len(self.snapshots()), 4)  # a cópia da outra rotina fica
        if os.name == "posix":
            for path in self.snapshot_dir.glob("*.json"):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(self.code(self.hevy.preview, None, "", "", ids[0]), "snapshot_not_found")

    def test_revert_through_the_same_flow(self):
        routine_id = self.add_routine(rest=90)
        result, _ = self.update(routine_id, proposal(rest=120))
        current = self.hevy.get_routine(routine_id)["version"]
        preview = self.hevy.preview(None, "", current, result["snapshot_id"])
        self.assertEqual(preview["action"], "revert")
        self.assertIn("rest 90 s (was:", preview["text"])
        self.assertEqual(self.code(self.hevy.save, None, "", current, "wrong-hash",
                                   result["snapshot_id"]), "proposal_changed")
        reverted = self.hevy.save(None, "", current, preview["proposal_hash"],
                                  result["snapshot_id"])
        self.assertEqual(reverted["result"], "reverted")
        stored = self.fake.routines[routine_id]["exercises"][0]
        self.assertEqual(stored["rest_seconds"], 90)
        self.assertEqual([note["content"] for note in stored["pinned_notes"]], ["Nota ficticia"])
        self.assertIsNotNone(reverted["snapshot_id"])  # o revert também guarda a cópia

    def test_snapshot_ids_are_checked_strictly(self):
        for bad in ("../x", "a" * 16, "", "0123456789abcdef-20260105T100000000000Z-zzzzzzzz"):
            self.assertEqual(self.code(self.hevy.snapshots.load, bad), "snapshot_not_found")

    def test_missing_snapshot_folder_is_not_configured_and_never_created(self):
        self.snapshot_dir.rmdir()
        routine_id = self.add_routine()
        self.assertEqual(self.code(self.hevy.save, proposal(), routine_id, "x", "y"),
                         "not_configured")
        self.assertFalse(self.snapshot_dir.exists())
        self.assertEqual(self.fake.requests, [])

    def test_refusal_before_the_put_writes_no_snapshot(self):
        routine_id = self.add_routine()
        now = [0.0]
        client = Client(fake_hevy.KEY, base_url=self.fake.url, request_timeout=0.5, budget=5,
                        clock=lambda: now[0])
        self.hevy = Hevy(client, Snapshots(self.snapshot_dir, self.keep), "Agente",
                         history=lambda: self.history)
        base = self.hevy.get_routine(routine_id)["version"]
        preview = self.hevy.preview(proposal(), routine_id, base)
        real_fetch, calls = self.hevy.fetch, []

        def fetch(session, target):
            found = real_fetch(session, target)
            calls.append(target)
            if len(calls) == 2:
                now[0] += 4.8  # a segunda leitura gasta o prazo: sobra menos de um pedido
            return found
        with patch.object(self.hevy, "fetch", side_effect=fetch):
            self.assertEqual(self.code(self.hevy.save, proposal(), routine_id, base,
                                       preview["proposal_hash"]), "hevy_unavailable")
        self.assertEqual(self.fake.writes(), [])
        self.assertEqual(self.snapshots(), [])

    def test_refused_put_discards_its_snapshot_and_keeps_the_oldest(self):
        routine_id = self.add_routine()
        ids = [self.update(routine_id, proposal(rest=rest))[0]["snapshot_id"]
               for rest in (100, 110, 120)]
        self.fake.plan.append(("PUT", f"/v1/routines/{routine_id}", 429))
        base = self.hevy.get_routine(routine_id)["version"]
        preview = self.hevy.preview(proposal(rest=130), routine_id, base)
        self.assertEqual(self.code(self.hevy.save, proposal(rest=130), routine_id, base,
                                   preview["proposal_hash"]), "rate_limited")
        self.assertEqual(self.snapshots(), sorted(f"{item}.json" for item in ids))

    def test_keep_comes_from_the_environment(self):
        self.assertEqual(mcp_hevy.snapshot_keep({}), 10)
        self.assertEqual(mcp_hevy.snapshot_keep({"TREINO_HEVY_SNAPSHOT_KEEP": "4"}), 4)
        with self.assertLogs("treino_evolucao.hevy", level=logging.WARNING):
            self.assertEqual(mcp_hevy.snapshot_keep({"TREINO_HEVY_SNAPSHOT_KEEP": "x"}), 10)


class ConfigTests(unittest.TestCase):
    def test_no_key_means_no_service_and_one_event(self):
        with self.assertLogs("treino_evolucao.hevy", level=logging.WARNING) as logs:
            self.assertIsNone(Hevy.from_env({}))
        self.assertEqual(logs.output, ["WARNING:treino_evolucao.hevy:hevy_event code=not_configured"])
        hevy = Hevy.from_env({"TREINO_HEVY_WRITE_KEY": "fictional", "TREINO_HEVY_FOLDER": "Pasta X"})
        self.assertEqual(hevy.folder_title, "Pasta X")
        self.assertEqual(hevy.client.base_url, mcp_hevy.BASE_URL)

    def test_identity_map_matches_the_module(self):
        for tool, scope in mcp_hevy.TOOL_SCOPES.items():
            self.assertEqual(mcp_identity.TOOL_SCOPES[tool], scope)
        self.assertEqual(mcp_identity.TOOL_SCOPES["write_agent_note"], "training:write")
        self.assertEqual(mcp_identity.TOOL_SCOPES["append_agent_note"], "training:write")


def assertion(method, name=None, jti="jti-1", scopes=("training:read",)):
    payload = {"v": 1, "iss": "mcp-gateway", "aud": "training", "sub": "example-client",
               "scopes": list(scopes), "iat": NOW, "exp": NOW + 60, "jti": jti, "method": method}
    if name is not None:
        payload["name"] = name
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return mcp_identity.sign(GATEWAY_KEY, raw)


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        raise RuntimeError("no database in these tests")


@unittest.skipIf(MCPClient is None, "SDK mcp não instalado (pip install -e .[mcp])")
class RegistrationTests(Case):
    def build(self, **kwargs):
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(NOTES)}):
            return mcp_server.build_server(connect=FakeConn, **kwargs)

    def registered(self, server):
        return {tool.name for tool in server._tool_manager.list_tools()}

    def test_tools_only_on_http_with_the_key(self):
        self.assertFalse(HEVY_TOOLS & self.registered(self.build()))
        self.assertFalse(HEVY_TOOLS & self.registered(self.build(hevy=self.hevy)))
        self.assertFalse(HEVY_TOOLS & self.registered(self.build(writable=True)))
        server = self.build(writable=True, hevy=self.hevy)
        self.assertTrue(HEVY_TOOLS <= self.registered(server))
        self.assertIn("Hevy routines are the exception", server.instructions)
        self.assertNotIn("Hevy routines are the exception", self.build().instructions)
        self.assertIn("Hevy workout titles and session notes are unavailable",
                      self.build().instructions)

    def test_stdio_cli_never_has_them_even_with_the_key(self):
        from mcp.server.mcpserver import MCPServer

        env = {"TREINO_NOTES_DIR": str(NOTES), "TREINO_HEVY_WRITE_KEY": "fictional"}
        with patch.dict(os.environ, env), \
                patch.object(MCPServer, "run", autospec=True) as run:
            self.assertEqual(cli.main(["mcp"]), 0)
        server = run.call_args.args[0]
        self.assertFalse(HEVY_TOOLS & self.registered(server))

    def test_http_startup_without_the_key_logs_not_configured(self):
        env = {"TREINO_NOTES_DIR": str(NOTES),
               "TREINO_GATEWAY_HMAC_KEY": mcp_identity.b64encode(GATEWAY_KEY),
               "TREINO_HEVY_WRITE_KEY": ""}
        with patch.dict(os.environ, env), patch("uvicorn.run"), \
                patch.object(mcp_server, "build_server",
                             wraps=mcp_server.build_server) as build, \
                self.assertLogs("treino_evolucao.hevy", level=logging.WARNING) as logs:
            self.assertEqual(cli.main(["mcp", "--http"]), 0)
        self.assertIsNone(build.call_args.kwargs["hevy"])
        self.assertIn("hevy_event code=not_configured", "\n".join(logs.output))

    def test_in_memory_calls_without_an_assertion_are_refused(self):
        server = self.build(writable=True, hevy=self.hevy)

        async def run():
            async with MCPClient(server) as client:
                listed = {tool.name for tool in (await client.list_tools()).tools}
                called = await client.call_tool("hevy_list_routines", {})
                return listed, called
        listed, called = asyncio.run(run())
        self.assertFalse(HEVY_TOOLS & listed)
        self.assertTrue(called.is_error)
        self.assertIn("insufficient_scope", called.content[0].text)
        self.assertEqual(self.fake.requests, [])


@unittest.skipIf(MCPClient is None or TestClient is None,
                 "SDK mcp ou httpx ausente (pip install -e .[mcp,eval])")
class HttpTests(Case):
    def setUp(self):
        super().setUp()
        with patch.dict(os.environ, {"TREINO_NOTES_DIR": str(NOTES)}):
            server = mcp_server.build_server(connect=FakeConn, writable=True, hevy=self.hevy)
        app = mcp_server.build_http_app(server, [GATEWAY_KEY], ["testserver"], clock=lambda: NOW)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.count = 0

    def post(self, method, params=None, name=None, scopes=("training:read",)):
        self.count += 1
        message = {"jsonrpc": "2.0", "id": self.count, "method": method}
        if params is not None:
            message["params"] = params
        header = assertion(method, name, jti=f"jti-{self.count}", scopes=scopes)
        return self.client.post("/mcp", content=json.dumps(message),
                                headers={**ACCEPT, "X-Gateway-Assertion": header})

    def call(self, name, arguments, scopes=ALL):
        response = self.post("tools/call", {"name": name, "arguments": arguments}, name, scopes)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        if result.get("isError"):
            return result["content"][0]["text"], response.text
        return json.loads(result["content"][0]["text"]), response.text

    def listed(self, scopes):
        tools = self.post("tools/list", scopes=scopes).json()["result"]["tools"]
        return {tool["name"]: tool for tool in tools}

    def test_listing_follows_the_scopes_and_annotations(self):
        self.assertFalse(HEVY_TOOLS & set(self.listed(("training:read",))))
        self.assertFalse(HEVY_TOOLS & set(self.listed(("training:read", "training:write"))))
        read = self.listed(READ)
        self.assertEqual(HEVY_TOOLS & set(read), HEVY_TOOLS - {"hevy_save_routine"})
        every = self.listed(ALL)
        self.assertTrue(HEVY_TOOLS <= set(every))
        for name in HEVY_TOOLS - {"hevy_save_routine"}:
            hints = every[name]["annotations"]
            self.assertEqual((hints["readOnlyHint"], hints["destructiveHint"]), (True, False))
        save = every["hevy_save_routine"]["annotations"]
        self.assertEqual((save["readOnlyHint"], save["destructiveHint"], save["idempotentHint"]),
                         (False, True, False))
        description = every["hevy_save_routine"]["description"]
        self.assertIn("explicit yes", description)
        self.assertIn("never counts as a yes", description)

    def test_missing_scope_is_403_before_any_hevy_call(self):
        routine_id = self.add_routine()
        cases = (("hevy_save_routine", {"routine_id": routine_id}, READ),
                 ("hevy_preview_routine", {"routine_id": routine_id},
                  ("training:read", "training:hevy:write")),
                 ("hevy_list_routines", {}, ("training:read", "training:write")),
                 ("hevy_list_routines", {}, ("training:hevy:read",)))
        for name, arguments, scopes in cases:
            with self.subTest(name=name, scopes=scopes):
                response = self.post("tools/call", {"name": name, "arguments": arguments}, name,
                                     scopes)
                self.assertEqual((response.status_code, response.json()),
                                 (403, {"error": "identity.insufficient_scope"}))
        self.assertEqual(self.fake.requests, [])
        # A escrita de notas continua exigindo só training:write.
        response = self.post("tools/call", {"name": "append_agent_note", "arguments": {}},
                             "append_agent_note", ("training:read", "training:hevy:write"))
        self.assertEqual(response.status_code, 403)

    def test_end_to_end_with_logs_that_carry_no_content(self):
        routine_id = self.add_routine(title=SECRET_TITLE, note=SECRET_NOTE)
        with self.assertLogs(level=logging.DEBUG) as everything, \
                self.assertLogs("treino_evolucao.hevy", level=logging.INFO) as logs:
            logging.getLogger("treino-test").debug("start")
            got, _ = self.call("hevy_get_routine", {"routine_id": routine_id}, READ)
            body = proposal(rest=150)
            preview, _ = self.call("hevy_preview_routine", {
                "routine": body, "routine_id": routine_id, "base_version": got["version"]}, READ)
            saved, saved_text = self.call("hevy_save_routine", {
                "routine": body, "routine_id": routine_id, "base_version": got["version"],
                "proposal_hash": preview["proposal_hash"]})
            stale, stale_text = self.call("hevy_save_routine", {
                "routine": proposal(rest=160), "routine_id": routine_id,
                "base_version": got["version"], "proposal_hash": preview["proposal_hash"]})
            self.fake.plan.append(("GET", "/v1/routines", 500))
            failed, _ = self.call("hevy_list_routines", {}, READ)
        self.assertEqual(saved["result"], "updated")
        self.assertIn(SECRET_TITLE, preview["text"])  # a prévia mostra tudo à dona
        self.assertIn("proposal_changed", stale)
        self.assertIn("hevy_unavailable", failed)
        lines = logs.output
        self.assertEqual(len(lines), 3)
        self.assertIn("hevy_write time=", lines[0])
        self.assertIn("tool=hevy_save_routine action=update result=updated "
                      f"routine_id={routine_id} proposal_hash={preview['proposal_hash']} ",
                      lines[0])
        self.assertIn("tool=hevy_save_routine action=update result=proposal_changed "
                      f"routine_id={routine_id} proposal_hash={preview['proposal_hash']} ",
                      lines[1])
        self.assertNotIn("routine_id=", lines[2])
        self.assertIn("hevy_read time=", lines[2])
        self.assertIn("tool=hevy_list_routines result=hevy_unavailable", lines[2])
        for line in lines:
            self.assertIn("sub='example-client'", line)
            self.assertIn("jti='jti-", line)
        every_line = "\n".join(everything.output)
        for secret in (SECRET_TITLE, SECRET_NOTE, str(SECRET_WEIGHT), saved["snapshot_id"], "AAAA0001", "Exercicio A", fake_hevy.KEY,
                       "fictional body"):
            self.assertNotIn(secret, every_line)
        self.assertNotIn(fake_hevy.KEY, saved_text + stale_text)

    def test_invalid_arguments_carry_no_value(self):
        text, raw = self.call("hevy_preview_routine", {"routine": {"title": SECRET_TITLE,
                                                                   "exercises": "x"}}, READ)
        self.assertIn("invalid_routine", text)
        self.assertNotIn(SECRET_TITLE, raw)
        text, raw = self.call("hevy_get_routine", {"routine_id": f"../{SECRET_NOTE}"}, READ)
        self.assertIn("invalid_routine", text)
        self.assertNotIn(SECRET_NOTE, raw)
        self.assertEqual(self.fake.requests, [])


if __name__ == "__main__":
    unittest.main()


def stderr_lines(module, emit):
    """Linhas no stderr com o handler que o SDK do MCP põe no root, como na partida HTTP.

    Não usa assertLogs: ele troca os handlers do logger e desliga a propagação, e a linha
    dobrada não apareceria.
    """
    logger, root = module.log, logging.getLogger()
    saved = (list(logger.handlers), logger.propagate, logger.level, list(root.handlers),
             root.level)
    buffer = io.StringIO()
    try:
        logger.handlers, logger.propagate, root.handlers = [], True, []
        with patch("sys.stderr", buffer):
            MCPServer("teste")  # basicConfig: handler no root
            module.setup_log()
            emit()
    finally:
        logger.handlers, logger.propagate = saved[0], saved[1]
        logger.setLevel(saved[2])
        root.handlers = saved[3]
        root.setLevel(saved[4])
    return buffer.getvalue().splitlines()


@unittest.skipIf(MCPClient is None, "needs the [mcp] extra")
class LogLineTests(unittest.TestCase):
    def test_one_line_per_event_even_with_a_root_handler(self):
        routine_id = "0f0e0d0c-0b0a-4000-8000-000000000001"
        lines = stderr_lines(mcp_hevy, lambda: (
            mcp_hevy.log_call("hevy_write", "hevy_save_routine", "updated",
                              {"sub": "example-client", "jti": "jti-1"}, "update",
                              routine_id, "0123456789abcdef"),
            mcp_hevy.log_event("not_configured")))
        writes = [line for line in lines if "hevy_write" in line]
        self.assertEqual(len(writes), 1)
        self.assertEqual(len([line for line in lines if "hevy_event" in line]), 1)
        self.assertRegex(writes[0], r"^hevy_write time=\S+ tool=hevy_save_routine "
                         r"action=update result=updated "
                         f"routine_id={routine_id} proposal_hash=0123456789abcdef "
                         r"sub='example-client' jti='jti-1'$")

    def test_free_text_never_reaches_the_write_line(self):
        lines = stderr_lines(mcp_hevy, lambda: mcp_hevy.log_call(
            "hevy_write", "hevy_save_routine", "invalid_routine", {}, "update",
            SECRET_TITLE + "\nforjado", "nao-e-hash " + SECRET_NOTE))
        self.assertEqual(len(lines), 1)
        self.assertIn("routine_id=- proposal_hash=- ", lines[0])
        self.assertNotIn(SECRET_TITLE, lines[0])
        self.assertNotIn(SECRET_NOTE, lines[0])
