"""Unit tests for the OpenCode telemetry engine.

All databases are created inside temporary directories; the user's real
OpenCode database is never touched.
"""
import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import opencode_tracker as ot


def _ms(dt):
    return int(dt.timestamp() * 1000)


def _iso(ms):
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat()


def _assistant_v1(mid, sid, created, *, provider="openrouter", model="deepseek/deepseek-v4-flash-0731",
                  agent="build", cost=0.0, input_tokens=0, output_tokens=0,
                  reasoning_tokens=0, cache_read=0, cache_write=0,
                  completed=None, finish="stop", error=None):
    data = {
        "role": "assistant",
        "providerID": provider,
        "modelID": model,
        "agent": agent,
        "cost": cost,
        "tokens": {
            "total": input_tokens + output_tokens + reasoning_tokens + cache_read + cache_write,
            "input": input_tokens,
            "output": output_tokens,
            "reasoning": reasoning_tokens,
            "cache": {"read": cache_read, "write": cache_write},
        },
        "time": {"created": created, "completed": completed if completed is not None else created + 5000},
        "finish": finish,
    }
    if error is not None:
        data["error"] = error
    return mid, sid, created, data.get("time", {}).get("completed", created), data


def _assistant_v2(mid, sid, created, *, provider="opencode-go", model="deepseek-v4.1-flash",
                  agent="build", cost=0.0, input_tokens=0, output_tokens=0,
                  reasoning_tokens=0, cache_read=0, cache_write=0,
                  first_token=None, streamed=None, completed=None,
                  finish="stop", error=None, seq=0):
    time_obj = {"created": created}
    if first_token is not None:
        time_obj["firstToken"] = first_token
    if streamed is not None:
        time_obj["streamed"] = streamed
    if completed is not None:
        time_obj["completed"] = completed
    data = {
        "time": time_obj,
        "agent": agent,
        "model": {"id": model, "providerID": provider},
        "cost": cost,
        "tokens": {
            "input": input_tokens,
            "output": output_tokens,
            "reasoning": reasoning_tokens,
            "cache": {"read": cache_read, "write": cache_write},
        },
        "finish": finish,
    }
    if error is not None:
        data["error"] = error
    return mid, sid, created, completed if completed is not None else created, data, seq


class OpenCodeTrackerTestBase(unittest.TestCase):
    def setUp(self):
        ot.clear_cache()
        self.tmp = tempfile.TemporaryDirectory(prefix="oc_tracker_test_")
        self.root = Path(self.tmp.name)
        self.db_path = str(self.root / "opencode.db")
        self.models_path = str(self.root / "models.json")
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.now_ms = _ms(self.now)

    def tearDown(self):
        ot.clear_cache()
        self.tmp.cleanup()

    # -- database builders -------------------------------------------------

    def create_v1_db(self):
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            """
            CREATE TABLE session (
                id TEXT PRIMARY KEY, project_id TEXT, parent_id TEXT, title TEXT,
                directory TEXT, model TEXT, agent TEXT, cost REAL,
                tokens_input INTEGER, tokens_output INTEGER, tokens_reasoning INTEGER,
                tokens_cache_read INTEGER, tokens_cache_write INTEGER,
                summary_additions INTEGER, summary_deletions INTEGER, summary_files INTEGER,
                time_created INTEGER, time_updated INTEGER, time_archived INTEGER
            );
            CREATE TABLE message (
                id TEXT PRIMARY KEY, session_id TEXT,
                time_created INTEGER, time_updated INTEGER, data TEXT
            );
            CREATE TABLE part (
                id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT,
                time_created INTEGER, time_updated INTEGER, data TEXT
            );
            """
        )
        conn.commit()
        return conn

    def create_v2_db(self):
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            """
            CREATE TABLE session_v2 (
                id TEXT PRIMARY KEY, project_id TEXT, parent_id TEXT, title TEXT,
                directory TEXT, model TEXT, agent TEXT, cost REAL,
                tokens_input INTEGER, tokens_output INTEGER, tokens_reasoning INTEGER,
                tokens_cache_read INTEGER, tokens_cache_write INTEGER,
                summary_additions INTEGER, summary_deletions INTEGER, summary_files INTEGER,
                time_created INTEGER, time_updated INTEGER, time_archived INTEGER,
                time_busy INTEGER, idle_outcome TEXT
            );
            CREATE TABLE session_message (
                id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER,
                time_created INTEGER, time_updated INTEGER, data TEXT
            );
            CREATE TABLE session_part (
                message_id TEXT, session_id TEXT, ordinal INTEGER, type TEXT,
                call_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT
            );
            """
        )
        conn.commit()
        return conn

    def add_v1_session(self, conn, sid, *, title="Session", provider="openrouter",
                       model="deepseek/deepseek-v4-flash-0731", created=None,
                       updated=None, parent_id=None, agent="build"):
        created = created if created is not None else self.now_ms
        updated = updated if updated is not None else created
        model_json = json.dumps({"id": model, "providerID": provider})
        conn.execute(
            "INSERT INTO session (id, project_id, parent_id, title, directory, model, agent, cost,"
            " tokens_input, tokens_output, tokens_reasoning, tokens_cache_read, tokens_cache_write,"
            " summary_additions, summary_deletions, summary_files, time_created, time_updated, time_archived)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, "proj", parent_id, title, "C:/work/project", model_json, agent, 0.0,
             0, 0, 0, 0, 0, 0, 0, 0, created, updated, 0),
        )
        conn.commit()

    def add_v2_session(self, conn, sid, *, title="Session", provider="opencode-go",
                       model="deepseek-v4.1-flash", created=None, updated=None,
                       parent_id=None, agent="build", idle_outcome=None,
                       time_busy=None, time_archived=None):
        created = created if created is not None else self.now_ms
        updated = updated if updated is not None else created
        time_busy = time_busy if time_busy is not None else created
        model_json = json.dumps({"id": model, "providerID": provider})
        conn.execute(
            "INSERT INTO session_v2 (id, project_id, parent_id, title, directory, model, agent, cost,"
            " tokens_input, tokens_output, tokens_reasoning, tokens_cache_read, tokens_cache_write,"
            " summary_additions, summary_deletions, summary_files, time_created, time_updated,"
            " time_archived, time_busy, idle_outcome)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, "proj", parent_id, title, "C:/work/project", model_json, agent, 0.0,
             0, 0, 0, 0, 0, 0, 0, 0, created, updated, time_archived, time_busy, idle_outcome),
        )
        conn.commit()

    def add_v1_message(self, conn, mid, sid, created, data, *, updated=None):
        conn.execute(
            "INSERT INTO message (id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?)",
            (mid, sid, created, updated if updated is not None else created, json.dumps(data)),
        )
        conn.commit()

    def add_v2_message(self, conn, mid, sid, mtype, seq, data, created, updated=None):
        conn.execute(
            "INSERT INTO session_message (id, session_id, type, seq, time_created, time_updated, data)"
            " VALUES (?,?,?,?,?,?,?)",
            (mid, sid, mtype, seq, created, updated if updated is not None else created, json.dumps(data)),
        )
        conn.commit()

    def add_v1_tool(self, conn, part_id, mid, sid, created, tool, status, start=None, end=None):
        start = created if start is None else start
        data = {
            "type": "tool",
            "tool": tool,
            "state": {"status": status, "time": {"start": start, "end": end}},
        }
        conn.execute(
            "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data)"
            " VALUES (?,?,?,?,?,?)",
            (part_id, mid, sid, created, end if end is not None else created, json.dumps(data)),
        )
        conn.commit()

    def add_v2_tool(self, conn, mid, sid, ordinal, call_id, created, tool, status,
                    ran=None, completed=None):
        ran = created if ran is None else ran
        data = {
            "type": "tool",
            "name": tool,
            "state": {"status": status},
            "time": {"created": created, "ran": ran, "completed": completed},
        }
        conn.execute(
            "INSERT INTO session_part (message_id, session_id, ordinal, type, call_id,"
            " time_created, time_updated, data) VALUES (?,?,?,?,?,?,?,?)",
            (mid, sid, ordinal, "tool", call_id, created,
             completed if completed is not None else created, json.dumps(data)),
        )
        conn.commit()

    def write_models(self, data=None):
        data = data or {
            "opencode-go": {
                "models": {
                    "deepseek-v4.1-flash": {
                        "limit": {"context": 1000000, "output": 384000},
                        "cost": {"input": 0.15, "output": 0.6, "cache_read": 0.003,
                                 "cache_write": 0.0},
                    }
                }
            },
            "openrouter": {
                "models": {
                    "xiaomi/mimo-v2.6-flash": {
                        "limit": {"context": 131072},
                        "cost": {"input": 0.1, "output": 0.5, "cache_read": 0.01,
                                 "cache_write": 0.02},
                    }
                }
            },
        }
        with open(self.models_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return self.models_path

    def status(self, **kwargs):
        kwargs.setdefault("db_path", self.db_path)
        kwargs.setdefault("models_path", self.models_path)
        return ot.get_opencode_status(**kwargs)

    def summary(self, time_range="all", scope="all", model_filter="all"):
        return ot.get_opencode_summary(
            time_range=time_range, scope=scope, model_filter=model_filter,
            db_path=self.db_path, models_path=self.models_path,
        )

    def build_v2_fixture(self):
        conn = self.create_v2_db()
        base = self.now_ms - 10 * 60 * 1000
        self.add_v2_session(conn, "S1", title="Normal session", created=base,
                            updated=base + 60_000, idle_outcome="succeeded",
                            time_busy=base + 60_000)
        self.add_v2_session(conn, "S2", title="swarm:worker", created=base,
                            updated=base + 60_000, idle_outcome="succeeded",
                            time_busy=base + 60_000)
        self.add_v2_session(conn, "S3", title="Marker session", provider="openrouter",
                            model="xiaomi/mimo-v2.6-flash", created=base,
                            updated=base + 60_000, idle_outcome="succeeded",
                            time_busy=base + 60_000)

        # S1 T1: ttft 2s, stream 6s, generated 500 -> 83.33 tok/s
        m1 = _assistant_v2("M1", "S1", base, input_tokens=2000, output_tokens=200,
                          reasoning_tokens=300, cache_read=10000, cache_write=500,
                          first_token=base + 2000, streamed=base + 8000,
                          completed=base + 10000, cost=0.01, seq=1)
        self.add_v2_message(conn, m1[0], m1[1], "assistant", m1[5], m1[4], m1[2], m1[3])
        self.add_v2_tool(conn, "M1", "S1", 0, "c1", base, "read", "completed",
                         ran=base + 100, completed=base + 400)
        self.add_v2_tool(conn, "M1", "S1", 1, "c2", base, "bash", "error",
                         ran=base + 100, completed=base + 600)

        # S1 T2: ttft 4s, stream 5s, generated 100 -> 20 tok/s
        m2 = _assistant_v2("M2", "S1", base + 20_000, input_tokens=1000,
                          output_tokens=100, first_token=base + 24_000,
                          streamed=base + 29_000, completed=base + 32_000,
                          cache_read=5000, seq=2)
        self.add_v2_message(conn, m2[0], m2[1], "assistant", m2[5], m2[4], m2[2], m2[3])

        # S1 T3: provider error, zero tokens
        m3 = _assistant_v2("M3", "S1", base + 40_000, completed=base + 41_000,
                          finish="error", seq=3,
                          error={"type": "provider.invalid-request", "message": "bad model",
                                 "status": 400})
        self.add_v2_message(conn, m3[0], m3[1], "assistant", m3[5], m3[4], m3[2], m3[3])

        # S2 T4: swarm title, ttft 1s, stream 1s, generated 100 -> 100 tok/s
        m4 = _assistant_v2("M4", "S2", base, input_tokens=500, output_tokens=50,
                          reasoning_tokens=50, first_token=base + 1000,
                          streamed=base + 2000, completed=base + 2500, seq=1)
        self.add_v2_message(conn, m4[0], m4[1], "assistant", m4[5], m4[4], m4[2], m4[3])
        self.add_v2_tool(conn, "M4", "S2", 0, "c4", base, "write", "completed",
                         ran=base + 10, completed=base + 110)

        # S3 T5: swarm marker in user message, no firstToken -> stream from completed
        m5 = _assistant_v2("M5", "S3", base, provider="openrouter",
                          model="xiaomi/mimo-v2.6-flash", input_tokens=100,
                          output_tokens=10, reasoning_tokens=10, cache_read=50,
                          completed=base + 3000, seq=1)
        self.add_v2_message(conn, m5[0], m5[1], "assistant", m5[5], m5[4], m5[2], m5[3])
        self.add_v2_message(conn, "U1", "S3", "user", 0,
                            {"time": {"created": base}, "text": "[SWARM WORKER MODE] do work"},
                            base)
        conn.close()
        self.write_models()

    def build_v1_fixture(self):
        conn = self.create_v1_db()
        base = self.now_ms - 10 * 60 * 1000
        self.add_v1_session(conn, "V1", title="Legacy session", created=base,
                            updated=base + 30_000)
        msg = _assistant_v1("VM1", "V1", base, input_tokens=1000, output_tokens=100,
                            reasoning_tokens=50, cache_read=5000, cache_write=200,
                            completed=base + 10_000, cost=0.002)
        self.add_v1_message(conn, msg[0], msg[1], msg[2], msg[4])
        self.add_v1_tool(conn, "P1", "VM1", "V1", base, "read", "completed",
                         start=base, end=base + 800)
        self.add_v1_tool(conn, "P2", "VM1", "V1", base, "bash", "error",
                         start=base, end=base + 200)

        err = _assistant_v1("VM2", "V1", base + 20_000, input_tokens=0, output_tokens=0,
                            reasoning_tokens=0, cache_read=0, cache_write=0,
                            completed=base + 21_000, finish="error",
                            error={"name": "APIError", "data": {"message": "boom",
                                                                 "statusCode": 402}})
        self.add_v1_message(conn, err[0], err[1], err[2], err[4])
        conn.close()


class TestMissingAndEmpty(OpenCodeTrackerTestBase):
    def test_missing_database(self):
        status = self.status()
        self.assertFalse(status["detected"])
        self.assertFalse(status["db_exists"])
        self.assertFalse(status["has_data"])
        self.assertEqual(status["total_sessions"], 0)
        self.assertEqual(status["providers"], [])

        summary = self.summary()
        self.assertEqual(summary["totals"]["total_tokens"], 0)
        self.assertEqual(summary["totals"]["total_sessions"], 0)
        self.assertEqual(summary["recent_events"], [])
        self.assertEqual(len(ot.get_opencode_heatmap(
            db_path=self.db_path, models_path=self.models_path)), 365)
        self.assertEqual(len(ot.get_opencode_hourly(
            db_path=self.db_path, models_path=self.models_path)), 24)
        self.assertEqual(ot.get_opencode_sessions(
            db_path=self.db_path, models_path=self.models_path), [])

    def test_empty_database(self):
        sqlite3.connect(self.db_path).close()
        status = self.status()
        self.assertTrue(status["db_exists"])
        self.assertFalse(status["has_data"])
        self.assertEqual(status["total_turns"], 0)
        self.assertEqual(self.summary()["totals"]["total_steps"], 0)

    def test_disabled_never_opens_sqlite(self):
        conn = self.create_v2_db()
        self.add_v2_session(conn, "S1")
        conn.close()
        with mock.patch.object(ot.sqlite3, "connect", side_effect=AssertionError("must not connect")):
            status = ot.get_opencode_status(
                enabled=False, db_path=self.db_path, models_path=self.models_path
            )
        self.assertFalse(status["enabled"])
        self.assertTrue(status["db_exists"])
        self.assertFalse(status["has_data"])
        self.assertEqual(status["total_sessions"], 0)
        self.assertEqual(status["providers"], [])


class TestV2Analytics(OpenCodeTrackerTestBase):
    def setUp(self):
        super().setUp()
        self.build_v2_fixture()

    def test_totals_and_formulas(self):
        summary = self.summary()
        totals = summary["totals"]
        self.assertEqual(totals["total_in"], 3600)
        self.assertEqual(totals["total_out"], 360)
        self.assertEqual(totals["total_reasoning"], 360)
        self.assertEqual(totals["total_generated"], 720)
        self.assertEqual(totals["total_cache"], 15050)
        self.assertEqual(totals["total_cache_write"], 500)
        self.assertEqual(totals["total_tokens"], 4820)
        self.assertEqual(totals["gross_tokens"], 19870)
        self.assertEqual(totals["total_sessions"], 3)
        self.assertEqual(totals["total_steps"], 5)
        self.assertEqual(totals["swarm_sessions"], 2)
        self.assertAlmostEqual(totals["cache_hit_rate"], 78.59, places=2)
        self.assertAlmostEqual(totals["reasoning_pct"], 50.0, places=2)
        self.assertEqual(totals["avg_context_per_turn"], round((12500 + 6000 + 500 + 150) / 5))
        self.assertEqual(totals["avg_context_per_session"],
                         round((12500 + 6000 + 500 + 150) / 3))
        self.assertEqual(totals["peak_context_tokens"], 12500)

    def test_ttft_and_decode_speed(self):
        speed = self.summary()["speed"]
        self.assertEqual(speed["ttft_samples"], 3)
        self.assertAlmostEqual(speed["ttft_avg_sec"], (2 + 4 + 1) / 3, places=3)
        self.assertAlmostEqual(speed["ttft_p50_sec"], 2.0, places=3)
        self.assertAlmostEqual(speed["ttft_p95_sec"], 3.8, places=3)
        self.assertAlmostEqual(speed["decode_tok_s"], 720 / 15, places=2)
        self.assertAlmostEqual(speed["median_tok_s"], (20 + 500 / 6) / 2, places=2)
        self.assertAlmostEqual(speed["peak_tok_s"], 100.0, places=2)

    def test_reliability(self):
        reliability = self.summary()["reliability"]
        self.assertEqual(reliability["total_turns"], 5)
        self.assertEqual(reliability["error_turns"], 1)
        self.assertAlmostEqual(reliability["error_rate_pct"], 20.0, places=2)
        self.assertAlmostEqual(reliability["success_rate_pct"], 80.0, places=2)
        self.assertEqual(reliability["finish_reasons"]["error"], 1)
        self.assertEqual(reliability["finish_reasons"]["stop"], 4)

    def test_scope_and_model_filters(self):
        all_totals = self.summary()["totals"]
        go_totals = self.summary(scope="opencode-go")["totals"]
        swarm_totals = self.summary(scope="swarm")["totals"]
        model_totals = self.summary(model_filter="deepseek-v4.1-flash")["totals"]
        other_totals = self.summary(model_filter="xiaomi/mimo-v2.6-flash")["totals"]

        self.assertEqual(go_totals["total_tokens"], 4700)
        self.assertEqual(go_totals["total_sessions"], 2)
        self.assertEqual(swarm_totals["total_tokens"], 720)
        self.assertEqual(swarm_totals["total_sessions"], 2)
        self.assertEqual(swarm_totals["swarm_sessions"], 2)
        self.assertEqual(model_totals["total_tokens"], 4700)
        self.assertEqual(other_totals["total_tokens"], 120)
        self.assertEqual(all_totals["total_tokens"], 4820)
        self.assertIn("deepseek-v4.1-flash", self.summary()["available_models"])
        self.assertIn("xiaomi/mimo-v2.6-flash", self.summary()["available_models"])

    def test_tool_aggregation_and_per_turn_tools(self):
        tools = self.summary()["tools"]
        self.assertEqual(tools["total_calls"], 3)
        self.assertEqual(tools["error_calls"], 1)
        self.assertAlmostEqual(tools["avg_ms"], (300 + 500 + 100) / 3, places=1)
        by_name = {row["tool"]: row for row in tools["by_tool"]}
        self.assertEqual(by_name["read"]["calls"], 1)
        self.assertAlmostEqual(by_name["read"]["avg_ms"], 300.0, places=1)
        self.assertEqual(by_name["bash"]["errors"], 1)
        self.assertAlmostEqual(by_name["bash"]["avg_ms"], 500.0, places=1)

        turns = ot.get_opencode_session_turns(
            "S1", db_path=self.db_path, models_path=self.models_path
        )
        self.assertEqual([turn["step_index"] for turn in turns], [0, 1, 2])
        self.assertEqual(len(turns[0]["tools"]), 2)
        self.assertEqual(turns[0]["tools"][0]["tool"], "read")
        self.assertAlmostEqual(turns[0]["tools"][0]["duration_ms"], 300.0)
        self.assertEqual(turns[0]["decode_tok_s"], 83.33)
        self.assertEqual(turns[0]["ttft_sec"], 2.0)
        self.assertEqual(turns[1]["ttft_sec"], 4.0)
        self.assertEqual(turns[2]["error_name"], "provider.invalid-request")
        self.assertEqual(turns[2]["error_message"], "bad model")

    def test_sessions_status_and_context_limit(self):
        sessions = ot.get_opencode_sessions(
            limit=10, db_path=self.db_path, models_path=self.models_path
        )
        by_id = {session["session_id"]: session for session in sessions}
        self.assertEqual(set(by_id), {"S1", "S2", "S3"})
        self.assertEqual(by_id["S1"]["total_turns"], 3)
        self.assertEqual(by_id["S1"]["total_tokens"], 4100)
        self.assertEqual(by_id["S1"]["context_limit"], 1000000)
        self.assertEqual(by_id["S1"]["status"], "error")
        self.assertFalse(by_id["S1"]["is_swarm"])
        self.assertTrue(by_id["S2"]["is_swarm"])
        self.assertTrue(by_id["S3"]["is_swarm"])
        self.assertEqual(by_id["S3"]["context_limit"], 131072)
        self.assertAlmostEqual(by_id["S1"]["cache_hit_rate"], 15000 / 18500 * 100, places=2)

        swarm_only = ot.get_opencode_sessions(
            scope="swarm", db_path=self.db_path, models_path=self.models_path
        )
        self.assertEqual({s["session_id"] for s in swarm_only}, {"S2", "S3"})
        go_only = ot.get_opencode_sessions(
            scope="opencode-go", db_path=self.db_path, models_path=self.models_path
        )
        self.assertEqual({s["session_id"] for s in go_only}, {"S1", "S2"})

    def test_heatmap_hourly_and_timeline_totals(self):
        summary = self.summary()
        heatmap = ot.get_opencode_heatmap(
            db_path=self.db_path, models_path=self.models_path
        )
        self.assertEqual(len(heatmap), 365)
        self.assertEqual(sum(row["total_tokens"] for row in heatmap), 4820)
        self.assertEqual(sum(row["gross_tokens"] for row in heatmap), 19870)
        self.assertEqual(heatmap[-1]["date"], self.now.strftime("%Y-%m-%d"))

        hourly = ot.get_opencode_hourly(
            time_range="all", db_path=self.db_path, models_path=self.models_path
        )
        self.assertEqual(len(hourly), 24)
        self.assertEqual(sum(row["total_tokens"] for row in hourly), 4820)
        self.assertEqual(sum(row["gross_tokens"] for row in hourly), 19870)

        self.assertEqual(sum(row["total_tokens"] for row in summary["timeline"]), 4820)
        self.assertEqual(sum(row["turns"] for row in summary["timeline"]), 5)

    def test_recent_events_and_export(self):
        summary = self.summary()
        events = summary["recent_events"]
        self.assertEqual(len(events), 5)
        self.assertEqual(events[0]["id"], "M3")
        self.assertEqual(events[-1]["id"], "M5")
        self.assertTrue(all(event["source"] == "opencode" for event in events))
        exported = ot.get_opencode_export_events(
            time_range="all", db_path=self.db_path, models_path=self.models_path
        )
        self.assertEqual(len(exported), 5)
        self.assertEqual(exported[0]["id"], "M1")

    def test_cached_summary_does_not_reopen_database(self):
        first = self.summary()
        self.assertEqual(first["totals"]["total_steps"], 5)
        with mock.patch.object(ot.sqlite3, "connect", side_effect=AssertionError("cached")):
            second = self.summary()
        self.assertEqual(second["totals"]["total_tokens"], 4820)

    def test_time_range_filters(self):
        # Add an old turn (40 days ago) to the same DB.
        conn = sqlite3.connect(self.db_path)
        old = self.now_ms - 40 * 86400 * 1000
        self.add_v2_session(conn, "OLD", title="Old", created=old, updated=old,
                            idle_outcome="succeeded", time_busy=old)
        msg = _assistant_v2("OLD1", "OLD", old, input_tokens=10, output_tokens=1,
                            completed=old + 5000, seq=1)
        self.add_v2_message(conn, msg[0], msg[1], "assistant", msg[5], msg[4], msg[2], msg[3])
        conn.close()

        self.assertEqual(self.summary("today")["totals"]["total_steps"], 5)
        self.assertEqual(self.summary("7d")["totals"]["total_steps"], 5)
        self.assertEqual(self.summary("month")["totals"]["total_steps"], 5)
        old_year = datetime.fromtimestamp(old / 1000.0).year
        now_year = datetime.fromtimestamp(self.now_ms / 1000.0).year
        expected_year_steps = 6 if old_year == now_year else 5
        self.assertEqual(self.summary("year")["totals"]["total_steps"], expected_year_steps)
        self.assertEqual(self.summary("all")["totals"]["total_steps"], 6)


class TestV1Analytics(OpenCodeTrackerTestBase):
    def setUp(self):
        super().setUp()
        self.build_v1_fixture()

    def test_v1_totals_and_tools(self):
        summary = self.summary()
        totals = summary["totals"]
        self.assertEqual(totals["total_in"], 1000)
        self.assertEqual(totals["total_out"], 100)
        self.assertEqual(totals["total_reasoning"], 50)
        self.assertEqual(totals["total_generated"], 150)
        self.assertEqual(totals["total_cache"], 5000)
        self.assertEqual(totals["total_cache_write"], 200)
        self.assertEqual(totals["total_tokens"], 1350)
        self.assertEqual(totals["gross_tokens"], 6350)
        self.assertEqual(totals["total_steps"], 2)
        self.assertEqual(totals["cache_hit_rate"], round(5000 / 6200 * 100, 2))
        self.assertEqual(summary["reliability"]["error_turns"], 1)

        tools = summary["tools"]
        self.assertEqual(tools["total_calls"], 2)
        self.assertEqual(tools["error_calls"], 1)
        self.assertAlmostEqual(tools["avg_ms"], 500.0, places=1)
        by_name = {row["tool"]: row for row in tools["by_tool"]}
        self.assertAlmostEqual(by_name["read"]["avg_ms"], 800.0, places=1)
        self.assertAlmostEqual(by_name["bash"]["avg_ms"], 200.0, places=1)

    def test_v1_speed_and_stream(self):
        summary = self.summary()
        # VM1: 10s stream, generated 150 -> 15 tok/s.  VM2: zero generated.
        self.assertAlmostEqual(summary["speed"]["decode_tok_s"], 15.0, places=2)
        self.assertEqual(summary["speed"]["ttft_samples"], 0)
        self.assertEqual(summary["speed"]["ttft_avg_sec"], 0.0)

        turns = ot.get_opencode_session_turns(
            "V1", db_path=self.db_path, models_path=self.models_path
        )
        self.assertEqual(turns[0]["stream_sec"], 10.0)
        self.assertEqual(turns[0]["total_duration_sec"], 10.0)
        self.assertEqual(turns[0]["tools"][0]["tool"], "read")

    def test_v1_status_counts(self):
        status = self.status()
        self.assertEqual(status["v1_sessions"], 1)
        self.assertEqual(status["v2_sessions"], 0)
        self.assertEqual(status["total_sessions"], 1)
        self.assertEqual(status["total_turns"], 2)


class TestCombinedSchema(OpenCodeTrackerTestBase):
    def test_v1_plus_v2_without_double_counting(self):
        conn = self.create_v2_db()
        conn.executescript(
            """
            CREATE TABLE session (
                id TEXT PRIMARY KEY, project_id TEXT, parent_id TEXT, title TEXT,
                directory TEXT, model TEXT, agent TEXT, cost REAL,
                tokens_input INTEGER, tokens_output INTEGER, tokens_reasoning INTEGER,
                tokens_cache_read INTEGER, tokens_cache_write INTEGER,
                summary_additions INTEGER, summary_deletions INTEGER, summary_files INTEGER,
                time_created INTEGER, time_updated INTEGER, time_archived INTEGER
            );
            CREATE TABLE message (
                id TEXT PRIMARY KEY, session_id TEXT,
                time_created INTEGER, time_updated INTEGER, data TEXT
            );
            CREATE TABLE part (
                id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT,
                time_created INTEGER, time_updated INTEGER, data TEXT
            );
            """
        )
        base = self.now_ms - 60_000
        # v2: sessions S1 and S2
        self.add_v2_session(conn, "S1", title="v2 one", created=base, updated=base,
                            idle_outcome="succeeded", time_busy=base)
        self.add_v2_session(conn, "S2", title="v2 two", created=base, updated=base,
                            idle_outcome="succeeded", time_busy=base)
        for mid, sid, inp, out in (("M1", "S1", 100, 10), ("M2", "S2", 200, 20)):
            msg = _assistant_v2(mid, sid, base, input_tokens=inp, output_tokens=out,
                                completed=base + 5000, seq=1)
            self.add_v2_message(conn, msg[0], msg[1], "assistant", msg[5], msg[4], msg[2], msg[3])

        # v1: one distinct session V1 plus a migrated copy of S1 (must be ignored).
        self.add_v1_session(conn, "V1", title="v1 only", created=base, updated=base)
        msg = _assistant_v1("VM1", "V1", base, input_tokens=300, output_tokens=30,
                            completed=base + 5000)
        self.add_v1_message(conn, msg[0], msg[1], msg[2], msg[4])

        self.add_v1_session(conn, "S1", title="v2 one", created=base, updated=base)
        msg = _assistant_v1("VM2", "S1", base, input_tokens=9999, output_tokens=999,
                            completed=base + 5000)
        self.add_v1_message(conn, msg[0], msg[1], msg[2], msg[4])
        conn.close()

        summary = self.summary()
        totals = summary["totals"]
        self.assertEqual(totals["total_sessions"], 3)
        self.assertEqual(totals["total_steps"], 3)
        self.assertEqual(totals["total_in"], 600)
        self.assertEqual(totals["total_out"], 60)
        status = self.status()
        self.assertEqual(status["total_sessions"], 3)
        self.assertEqual(status["v2_sessions"], 2)
        self.assertEqual(status["v1_sessions"], 1)


class TestPricingAndModels(OpenCodeTrackerTestBase):
    def test_pricing_api_equiv_cache_saved_and_1m_context(self):
        conn = self.create_v2_db()
        base = self.now_ms - 60_000
        self.add_v2_session(conn, "P1", title="pricing", created=base, updated=base,
                            idle_outcome="succeeded", time_busy=base)
        msg = _assistant_v2("PM1", "P1", base, input_tokens=1_000_000,
                           output_tokens=500_000, reasoning_tokens=500_000,
                           cache_read=1_000_000, cache_write=1_000_000,
                           completed=base + 10_000, seq=1)
        self.add_v2_message(conn, msg[0], msg[1], "assistant", msg[5], msg[4], msg[2], msg[3])
        conn.close()
        self.write_models()

        summary = self.summary()
        totals = summary["totals"]
        # (1M * 0.15 + 1M * 0.6 + 1M * 0.003 + 1M * 0) / 1M
        self.assertAlmostEqual(totals["api_equiv_usd"], 0.753, places=4)
        self.assertAlmostEqual(totals["cache_saved_usd"], 0.147, places=4)
        self.assertAlmostEqual(totals["estimated_cost_usd"], 0.753, places=4)
        by_model = summary["by_model"][0]
        self.assertAlmostEqual(by_model["api_equiv_usd"], 0.753, places=4)
        self.assertEqual(by_model["source"], "opencode")

        sessions = ot.get_opencode_sessions(
            db_path=self.db_path, models_path=self.models_path
        )
        self.assertEqual(sessions[0]["context_limit"], 1000000)

    def test_unknown_model_defaults_to_128k(self):
        conn = self.create_v2_db()
        base = self.now_ms - 60_000
        self.add_v2_session(conn, "U1", title="unknown", provider="unknown",
                            model="mystery-model", created=base, updated=base,
                            idle_outcome="succeeded", time_busy=base)
        msg = _assistant_v2("UM1", "U1", base, provider="unknown", model="mystery-model",
                           input_tokens=10, output_tokens=1, completed=base + 1000, seq=1)
        self.add_v2_message(conn, msg[0], msg[1], "assistant", msg[5], msg[4], msg[2], msg[3])
        conn.close()
        self.write_models()
        sessions = ot.get_opencode_sessions(
            db_path=self.db_path, models_path=self.models_path
        )
        self.assertEqual(sessions[0]["context_limit"], 128000)


class TestIncrementalUpdates(OpenCodeTrackerTestBase):
    def test_wal_signature_and_incremental_totals(self):
        conn = self.create_v2_db()
        conn.execute("PRAGMA journal_mode=WAL;")
        base = self.now_ms - 60_000
        self.add_v2_session(conn, "S1", title="live", created=base, updated=base,
                            idle_outcome=None, time_busy=base)
        msg = _assistant_v2("M1", "S1", base, input_tokens=100, output_tokens=10,
                           completed=base + 5000, seq=1)
        self.add_v2_message(conn, msg[0], msg[1], "assistant", msg[5], msg[4], msg[2], msg[3])
        conn.commit()
        self.write_models()

        summary = self.summary()
        self.assertEqual(summary["totals"]["total_steps"], 1)
        self.assertEqual(summary["totals"]["total_tokens"], 110)
        self.assertFalse(ot.check_opencode_changed(db_path=self.db_path))

        # Keep the writer connection open so the WAL file remains present.
        new = _assistant_v2("M2", "S1", base + 10_000, input_tokens=200,
                           output_tokens=20, completed=base + 20_000, seq=2)
        self.add_v2_message(conn, new[0], new[1], "assistant", new[5], new[4], new[2], new[3])
        self.add_v2_tool(conn, "M2", "S1", 0, "c9", base + 10_000, "read",
                         "completed", ran=base + 10_000, completed=base + 10_250)

        self.assertTrue(ot.check_opencode_changed(db_path=self.db_path))
        updated = self.summary()
        self.assertEqual(updated["totals"]["total_steps"], 2)
        self.assertEqual(updated["totals"]["total_tokens"], 330)
        self.assertEqual(updated["tools"]["total_calls"], 1)
        conn.close()

    def test_unfinished_turn_is_reread_until_completed(self):
        conn = self.create_v2_db()
        base = self.now_ms - 30_000
        self.add_v2_session(conn, "S1", title="streaming", created=base, updated=base,
                            idle_outcome=None, time_busy=base)
        # Incomplete assistant row: no tokens/completion yet.
        self.add_v2_message(conn, "M1", "S1", "assistant", 1,
                            {"time": {"created": base}, "agent": "build",
                             "model": {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"}},
                            base)
        self.write_models()
        status = self.status()
        self.assertEqual(status["active_workers"], 1)
        self.assertEqual(self.summary()["totals"]["total_tokens"], 0)

        data = {
            "time": {"created": base, "completed": base + 6000},
            "agent": "build",
            "model": {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"},
            "tokens": {"input": 500, "output": 50, "reasoning": 50,
                       "cache": {"read": 0, "write": 0}},
            "finish": "stop",
        }
        conn.execute(
            "UPDATE session_message SET data=?, time_updated=? WHERE id='M1'",
            (json.dumps(data), base + 6000),
        )
        conn.commit()
        self.assertTrue(ot.check_opencode_changed(db_path=self.db_path))
        updated = self.summary()
        self.assertEqual(updated["totals"]["total_tokens"], 600)
        self.assertGreaterEqual(updated["totals"]["total_generated"], 100)
        conn.close()

    def test_incremental_user_message_refresh(self):
        conn = self.create_v2_db()
        t0 = self.now_ms - 10_000
        self.add_v2_session(conn, "S1", title="worker", created=t0, updated=t0)
        msg1 = _assistant_v2("M1", "S1", t0, input_tokens=100, output_tokens=20, completed=t0 + 1000, seq=1)
        self.add_v2_message(conn, msg1[0], msg1[1], "assistant", msg1[5], msg1[4], msg1[2], msg1[3])
        conn.commit()

        st1 = ot.get_opencode_status(enabled=True, db_path=self.db_path, models_path=self.models_path)
        self.assertTrue(st1["has_data"])
        self.assertEqual(st1["swarm_sessions"], 0)

        # Appending a new user message after cold load must succeed via _incremental_load (selecting time_updated)
        t1 = self.now_ms - 1_000
        self.add_v2_session(conn, "S2", title="follow-up", created=t1, updated=t1)
        self.add_v2_message(
            conn, "U2", "S2", "user", 1,
            {"time": {"created": t1}, "text": "[SWARM WORKER MODE] run task"},
            t1, t1 + 50,
        )
        msg2 = _assistant_v2("M2", "S2", t1 + 100, input_tokens=200, output_tokens=40, completed=t1 + 900, seq=2)
        self.add_v2_message(conn, msg2[0], msg2[1], "assistant", msg2[5], msg2[4], msg2[2], msg2[3])
        conn.commit()

        st2 = ot.get_opencode_status(enabled=True, db_path=self.db_path, models_path=self.models_path)
        self.assertTrue(st2["has_data"])
        self.assertEqual(st2["total_sessions"], 2)
        self.assertEqual(st2["swarm_sessions"], 1)
        conn.close()


class TestActiveWorkers(OpenCodeTrackerTestBase):
    def test_active_worker_detection(self):
        conn = self.create_v2_db()
        live = self.now_ms - 5_000
        idle = self.now_ms - 5 * 60_000
        self.add_v2_session(conn, "LIVE", title="live", created=live, updated=live,
                            idle_outcome=None, time_busy=live)
        self.add_v2_session(conn, "IDLE", title="idle", created=idle, updated=idle,
                            idle_outcome="succeeded", time_busy=idle)
        msg = _assistant_v2("LM1", "LIVE", live, input_tokens=10, output_tokens=1,
                           completed=live + 1000, seq=1)
        self.add_v2_message(conn, msg[0], msg[1], "assistant", msg[5], msg[4], msg[2], msg[3])
        self.add_v2_message(conn, "IM1", "IDLE", "assistant", 1,
                            {"time": {"created": idle, "completed": idle + 1000},
                             "model": {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"},
                             "tokens": {"input": 5, "output": 1, "reasoning": 0,
                                        "cache": {"read": 0, "write": 0}},
                             "finish": "stop"},
                            idle)
        conn.close()
        self.write_models()
        self.assertEqual(self.status()["active_workers"], 1)
        self.assertEqual(self.summary()["totals"]["active_workers"], 1)


class TestCombinedMerges(OpenCodeTrackerTestBase):
    def _ag_summary(self):
        return {
            "source": "antigravity",
            "time_range": "month",
            "totals": {
                "total_in": 1000, "total_out": 100, "total_cache": 2000,
                "total_tokens": 1100, "total_sessions": 2, "total_steps": 3,
                "cache_hit_rate": 66.67, "peak_context_tokens": 500,
                "avg_context_per_turn": 1000, "estimated_cost_usd": 1.5,
            },
            "burn_rate": {
                "tokens_last_hour": 600, "output_tokens_last_hour": 60,
                "gen_sec_last_hour": 2.0, "gen_speed_tok_s": 30.0,
            },
            "timeline": [
                {"period": "2026-12-01", "input_tokens": 1000, "output_tokens": 100,
                 "total_tokens": 1100, "turns": 3},
            ],
            "by_model": [
                {"model": "Gemini", "provider": "google", "input_tokens": 1000,
                 "output_tokens": 100, "cache_read_tokens": 2000,
                 "total_tokens": 1100, "turns": 3},
            ],
            "recent_events": [
                {"id": "ag1", "created_at": "2026-12-01T10:00:00+00:00",
                 "model": "Gemini", "total_tokens": 1100},
            ],
            "estimated_cost_usd": 1.5,
            "cost_equivalency": {"cache_savings_usd": 0.3},
        }

    def _oc_summary(self):
        return {
            "source": "opencode",
            "time_range": "month",
            "scope": "all",
            "model_filter": "all",
            "totals": {
                "total_in": 2000, "total_out": 200, "total_reasoning": 300,
                "total_generated": 500, "total_cache": 4000, "total_cache_write": 100,
                "total_tokens": 2600, "gross_tokens": 6600, "total_sessions": 1,
                "total_steps": 2, "cache_hit_rate": 64.52,
                "avg_context_per_turn": 3000, "peak_context_tokens": 800,
                "actual_cost_usd": 0.02, "api_equiv_usd": 0.5,
                "cache_saved_usd": 0.08, "estimated_cost_usd": 0.5,
            },
            "speed": {"decode_tok_s": 50.0, "ttft_p50_sec": 1.2},
            "burn_rate": {
                "tokens_last_hour": 1000, "output_tokens_last_hour": 200,
                "gen_sec_last_hour": 4.0, "gen_speed_tok_s": 50.0,
            },
            "timeline": [
                {"period": "2026-12-01", "input_tokens": 2000, "output_tokens": 200,
                 "reasoning_tokens": 300, "cache_read_tokens": 4000,
                 "total_tokens": 2600, "gross_tokens": 6600, "turns": 2,
                 "decode_tok_s": 50.0},
            ],
            "by_model": [
                {"model": "deepseek-v4.1-flash", "provider": "opencode-go",
                 "input_tokens": 2000, "output_tokens": 200,
                 "reasoning_tokens": 300, "cache_read_tokens": 4000,
                 "total_tokens": 2600, "turns": 2},
            ],
            "recent_events": [
                {"id": "oc1", "created_at": "2026-12-01T11:00:00+00:00",
                 "model": "deepseek-v4.1-flash", "total_tokens": 2600},
            ],
        }

    def test_merge_combined_summary(self):
        merged = ot.merge_combined_summary(self._ag_summary(), self._oc_summary())
        totals = merged["totals"]
        self.assertEqual(merged["source"], "combined")
        self.assertEqual(totals["total_in"], 3000)
        self.assertEqual(totals["total_out"], 300)
        self.assertEqual(totals["total_reasoning"], 300)
        self.assertEqual(totals["total_generated"], 600)
        self.assertEqual(totals["total_cache"], 6000)
        self.assertEqual(totals["total_cache_write"], 100)
        self.assertEqual(totals["total_tokens"], 3700)
        self.assertEqual(totals["gross_tokens"], 3100 + 6600)
        self.assertEqual(totals["total_sessions"], 3)
        self.assertEqual(totals["total_steps"], 5)
        self.assertAlmostEqual(totals["cache_hit_rate"],
                               round(6000 / 9100 * 100, 2), places=2)
        self.assertAlmostEqual(totals["estimated_cost_usd"], 2.0, places=4)
        self.assertAlmostEqual(totals["api_equiv_usd"], 2.0, places=4)
        self.assertAlmostEqual(totals["cache_saved_usd"], 0.38, places=4)

        split = merged["offload_split"]
        self.assertEqual(split["ag_tokens"], 1100)
        self.assertEqual(split["oc_tokens"], 2600)
        self.assertAlmostEqual(split["ag_share_pct"], round(1100 / 3700 * 100, 2), places=2)
        self.assertAlmostEqual(split["oc_share_pct"], round(2600 / 3700 * 100, 2), places=2)
        self.assertEqual(split["ag_turns"], 3)
        self.assertEqual(split["oc_turns"], 2)
        self.assertEqual(split["oc_reasoning_tokens"], 300)
        self.assertAlmostEqual(split["oc_api_equiv_usd"], 0.5, places=4)
        self.assertAlmostEqual(split["ag_tok_s"], 30.0, places=2)
        self.assertAlmostEqual(split["oc_tok_s"], 50.0, places=2)

        self.assertAlmostEqual(merged["burn_rate"]["gen_speed_tok_s"], 260 / 6, places=2)
        timeline = {row["period"]: row for row in merged["timeline"]}
        self.assertEqual(timeline["2026-12-01"]["total_tokens"], 3700)
        self.assertEqual(timeline["2026-12-01"]["turns"], 5)
        self.assertEqual({row["source"] for row in merged["by_model"]},
                         {"antigravity", "opencode"})
        self.assertEqual({row["source"] for row in merged["recent_events"]},
                         {"antigravity", "opencode"})

    def test_merge_heatmap_and_hourly(self):
        ag_hm = [{
            "date": "2026-12-01", "total_tokens": 100, "input_tokens": 80,
            "output_tokens": 20, "cache_tokens": 40, "turns": 1,
            "top_model": "Gemini", "decode_tok_s": 10.0,
        }, {
            "date": "2026-11-30", "total_tokens": 50, "input_tokens": 40,
            "output_tokens": 10, "cache_tokens": 20, "turns": 1,
            "top_model": "Gemini", "decode_tok_s": 5.0,
        }]
        oc_hm = [{
            "date": "2026-12-01", "total_tokens": 200, "gross_tokens": 300,
            "input_tokens": 150, "output_tokens": 30, "reasoning_tokens": 20,
            "cache_tokens": 100, "turns": 2, "top_model": "deepseek-v4.1-flash",
            "cache_hit_rate": 40.0, "decode_tok_s": 40.0,
        }]
        merged = {row["date"]: row for row in ot.merge_combined_heatmap(ag_hm, oc_hm)}
        self.assertEqual(merged["2026-12-01"]["total_tokens"], 300)
        self.assertEqual(merged["2026-12-01"]["input_tokens"], 230)
        self.assertEqual(merged["2026-12-01"]["reasoning_tokens"], 20)
        self.assertEqual(merged["2026-12-01"]["cache_tokens"], 140)
        self.assertEqual(merged["2026-12-01"]["top_model"], "deepseek-v4.1-flash")
        self.assertEqual(merged["2026-12-01"]["turns"], 3)
        self.assertEqual(merged["2026-11-30"]["total_tokens"], 50)

        ag_hr = [{"hour": 10, "total_tokens": 100, "turns": 1,
                  "primary_model": "Gemini"}]
        oc_hr = [{"hour": 10, "total_tokens": 200, "gross_tokens": 250,
                  "turns": 2, "primary_model": "deepseek-v4.1-flash"},
                 {"hour": 11, "total_tokens": 50, "gross_tokens": 60,
                  "turns": 1, "primary_model": "deepseek-v4.1-flash"}]
        hourly = {row["hour"]: row for row in ot.merge_combined_hourly(ag_hr, oc_hr)}
        self.assertEqual(hourly[10]["total_tokens"], 300)
        self.assertEqual(hourly[10]["turns"], 3)
        self.assertEqual(hourly[10]["primary_model"], "deepseek-v4.1-flash")
        self.assertEqual(hourly[11]["total_tokens"], 50)


class GoUsageFixtureMixin:
    """Shared OpenCode Go credential/usage fixtures for usage + pace tests."""

    TOKEN = "sk-test-secret-token-1234567890"

    class FakeResponse:
        def __init__(self, payload):
            self._raw = json.dumps(payload).encode("utf-8")

        def read(self):
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

    def setUp(self):
        super().setUp()
        self.auth_path = str(self.root / "auth.json")

    # -- fixtures ----------------------------------------------------------

    def add_credential_table(self, conn, token=None, *, integration_id="opencode-go",
                             label="Acme Workspace", active=1):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS credential ("
            " integration_id TEXT, label TEXT, value TEXT, active INTEGER,"
            " time_updated INTEGER)"
        )
        value = {
            "access": "Bearer " + (token or self.TOKEN),
            "expires": 1765000000000,
            "metadata": {
                "email": "dev@example.com",
                "orgName": "Acme",
                "orgID": "org_42",
                "server": "https://opencode.ai/console",
            },
        }
        conn.execute(
            "INSERT INTO credential (integration_id, label, value, active, time_updated)"
            " VALUES (?,?,?,?,?)",
            (integration_id, label, json.dumps(value), active, int(time.time() * 1000)),
        )
        conn.commit()

    def add_go_turn(self, conn, created_ms=None, token_count=1000):
        base = self.now_ms - 60_000 if created_ms is None else int(created_ms)
        self.add_v2_session(conn, "G1", title="Go session", provider="opencode-go",
                            model="deepseek-v4.1-flash", created=base, updated=base,
                            idle_outcome="succeeded", time_busy=base)
        msg = _assistant_v2("GM1", "G1", base, input_tokens=token_count,
                            output_tokens=100, reasoning_tokens=100, cache_read=500,
                            first_token=base + 1000, streamed=base + 3000,
                            completed=base + 4000, seq=1)
        self.add_v2_message(conn, msg[0], msg[1], "assistant", msg[5], msg[4],
                            msg[2], msg[3])

    def usage_payload(self):
        now = datetime.now(timezone.utc)
        return {
            "usage": {
                "rolling": {
                    "percent": 42.5,
                    "status": "ok",
                    "resetsAt": (now + timedelta(hours=3, minutes=15))
                    .isoformat().replace("+00:00", "Z"),
                },
                "weekly": {
                    "usagePercent": 80,
                    "status": "warning",
                    "resetsAt": (now + timedelta(days=2, hours=4)).isoformat(),
                },
                "monthly": {
                    "percent": 10,
                    "resetsAt": (now + timedelta(days=20)).isoformat(),
                },
            }
        }

    def usage(self, **kwargs):
        kwargs.setdefault("db_path", self.db_path)
        kwargs.setdefault("auth_path", self.auth_path)
        kwargs.setdefault("models_path", self.models_path)
        return ot.get_opencode_go_usage(**kwargs)


class TestOpenCodeGoUsage(GoUsageFixtureMixin, OpenCodeTrackerTestBase):
    # -- tests -------------------------------------------------------------

    def test_disabled_makes_no_sqlite_or_network_calls(self):
        conn = self.create_v2_db()
        self.add_go_turn(conn)
        self.add_credential_table(conn)
        conn.close()
        with mock.patch.object(ot.sqlite3, "connect",
                               side_effect=AssertionError("must not open sqlite")):
            with mock.patch.object(ot.urllib.request, "urlopen",
                                   side_effect=AssertionError("must not use network")):
                res = self.usage(enabled=False)
        self.assertEqual(res, {"available": False, "detected": False, "enabled": False})

    def test_missing_database_and_auth(self):
        res = self.usage()
        self.assertEqual(res, {"available": False, "detected": False, "enabled": True})

    def test_v2_credential_and_http_success(self):
        conn = self.create_v2_db()
        self.add_go_turn(conn)
        self.add_credential_table(conn)
        conn.close()
        self.write_models()

        fake = self.FakeResponse(self.usage_payload())
        with mock.patch.object(ot.urllib.request, "urlopen",
                               return_value=fake) as mocked:
            res = self.usage(force_refresh=True)

        self.assertTrue(res["available"])
        self.assertTrue(res["detected"])
        self.assertTrue(res["enabled"])
        self.assertTrue(res["has_credentials"])
        self.assertEqual(res["email"], "dev@example.com")
        self.assertEqual(res["org_name"], "Acme")
        self.assertEqual(res["console_url"], "https://opencode.ai/console/org_42")
        self.assertEqual(set(res["windows"]), {"rolling", "weekly", "monthly"})

        rolling = res["windows"]["rolling"]
        self.assertEqual(rolling["percent_used"], 42.5)
        self.assertEqual(rolling["percent_remaining"], 57.5)
        self.assertEqual(rolling["status"], "ok")
        self.assertRegex(rolling["reset_delta"], r"^3h 1[345]m$")
        self.assertRegex(rolling["reset_local"],
                         r"^(Tomorrow )?(1[0-2]|[1-9]):[0-5]\d (AM|PM)$")

        weekly = res["windows"]["weekly"]
        self.assertEqual(weekly["percent_used"], 80.0)
        self.assertEqual(weekly["status"], "warning")
        self.assertRegex(weekly["reset_local"], r"^\w{3}, \w{3} \d{1,2}$")

        monthly = res["windows"]["monthly"]
        self.assertEqual(monthly["percent_used"], 10.0)
        self.assertRegex(monthly["reset_local"], r"^\w{3} \d{1,2}, \d{4}$")

        local = res["local"]
        self.assertEqual(local["month_turns"], 1)
        self.assertEqual(local["month_tokens"], 1200)
        self.assertEqual(local["month_gross_tokens"], 1700)
        self.assertEqual(local["month_sessions"], 1)
        self.assertEqual(local["top_model"], "deepseek-v4.1-flash")
        self.assertEqual(local["top_model_pct"], 100.0)
        self.assertEqual(local["decode_tok_s"], 100.0)
        self.assertEqual(local["active_workers"], 0)
        self.assertGreater(local["api_equiv_usd"], 0.0)
        self.assertRegex(res["fetched_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")

        request = mocked.call_args[0][0]
        self.assertEqual(request.get_header("Authorization"), "Bearer " + self.TOKEN)
        dumped = json.dumps(res)
        self.assertNotIn(self.TOKEN, dumped)
        self.assertNotIn("Bearer", dumped)

    def test_v1_falls_back_to_auth_json(self):
        conn = self.create_v1_db()
        conn.close()
        with open(self.auth_path, "w", encoding="utf-8") as fh:
            json.dump({"opencode-go": {"type": "api", "key": self.TOKEN}}, fh)

        fake = self.FakeResponse(self.usage_payload())
        with mock.patch.object(ot.urllib.request, "urlopen", return_value=fake):
            res = self.usage(force_refresh=True)

        self.assertTrue(res["available"])
        self.assertTrue(res["has_credentials"])
        self.assertEqual(set(res["windows"]), {"rolling", "weekly", "monthly"})
        self.assertEqual(res["console_url"], "https://opencode.ai/console")
        self.assertNotIn(self.TOKEN, json.dumps(res))

    def test_http_401_sets_auth_error(self):
        conn = self.create_v2_db()
        self.add_credential_table(conn)
        conn.close()

        err = ot.urllib.error.HTTPError(
            ot.OPENCODE_GO_USAGE_URL, 401, "Unauthorized", {}, None
        )
        with mock.patch.object(ot.urllib.request, "urlopen", side_effect=err):
            res = self.usage(force_refresh=True)

        self.assertTrue(res["available"])
        self.assertTrue(res["has_credentials"])
        self.assertIn("session expired", res["auth_error"])
        self.assertEqual(res["windows"], {})
        self.assertIn("local", res)
        dumped = json.dumps(res)
        self.assertNotIn(self.TOKEN, dumped)

    def test_network_failure_falls_back_to_stale_cache(self):
        conn = self.create_v2_db()
        self.add_credential_table(conn)
        conn.close()

        fake = self.FakeResponse(self.usage_payload())
        with mock.patch.object(ot.urllib.request, "urlopen", return_value=fake):
            first = self.usage(force_refresh=True)
        self.assertEqual(set(first["windows"]), {"rolling", "weekly", "monthly"})
        self.assertFalse(first["stale"])

        err = ot.urllib.error.URLError("connection refused")
        with mock.patch.object(ot.urllib.request, "urlopen", side_effect=err):
            second = self.usage(force_refresh=True)

        self.assertTrue(second["stale"])
        self.assertEqual(set(second["windows"]), set(first["windows"]))
        self.assertEqual(second["windows"]["rolling"]["percent_used"], 42.5)
        self.assertIn("connection refused", second["error"])
        self.assertNotIn(self.TOKEN, json.dumps(second))

    def test_allow_network_false_is_non_blocking(self):
        conn = self.create_v2_db()
        self.add_go_turn(conn)
        self.add_credential_table(conn)
        conn.close()
        self.write_models()

        with mock.patch.object(ot.urllib.request, "urlopen",
                               side_effect=AssertionError("must not use network")):
            res = self.usage(allow_network=False)
            again = self.usage(allow_network=False)

        for payload in (res, again):
            self.assertTrue(payload["available"])
            self.assertTrue(payload["has_credentials"])
            self.assertEqual(payload["windows"], {})
            self.assertTrue(payload["loading"])
            self.assertTrue(payload["needs_refresh"])
            self.assertFalse(payload["stale"])
            self.assertIn("local", payload)
            self.assertEqual(payload["local"]["month_turns"], 1)

        # Follow-up allow_network=True (without force_refresh) must NOT be stuck on the loading stub
        fake = self.FakeResponse(self.usage_payload())
        with mock.patch.object(ot.urllib.request, "urlopen", return_value=fake):
            live = self.usage(allow_network=True, force_refresh=False)
        self.assertFalse(live["loading"])
        self.assertEqual(set(live["windows"]), {"rolling", "weekly", "monthly"})

    def test_format_usage_window_clamps_and_formats(self):
        now = datetime(2026, 12, 8, 5, 55, tzinfo=timezone.utc)

        rolled = ot._format_usage_window(
            {"percent": 150, "resetsAt": (now - timedelta(seconds=5)).isoformat()},
            "rolling", now,
        )
        self.assertEqual(rolled["percent_used"], 100.0)
        self.assertEqual(rolled["percent_remaining"], 0.0)
        self.assertEqual(rolled["reset_delta"], "Ready")

        clamped = ot._format_usage_window(
            {"usagePercent": -4, "resetsAt": (now + timedelta(days=10)).isoformat()},
            "monthly", now,
        )
        self.assertEqual(clamped["percent_used"], 0.0)
        self.assertEqual(clamped["percent_remaining"], 100.0)
        self.assertEqual(clamped["reset_delta"], "10d")
        self.assertRegex(clamped["reset_local"], r"^\w{3} \d{1,2}, \d{4}$")

        minutes = ot._format_usage_window(
            {"percent": 5, "resets_at": (now + timedelta(minutes=45)).isoformat()},
            "rolling", now,
        )
        self.assertEqual(minutes["reset_delta"], "45m")

        hours = ot._format_usage_window(
            {"percent": 5, "resetsAt": (now + timedelta(hours=3, minutes=15)).isoformat()},
            "rolling", now,
        )
        self.assertEqual(hours["reset_delta"], "3h 15m")

        exact_hours = ot._format_usage_window(
            {"percent": 5, "resetsAt": (now + timedelta(hours=5)).isoformat()},
            "rolling", now,
        )
        self.assertEqual(exact_hours["reset_delta"], "5h")

        days = ot._format_usage_window(
            {"percent": 5, "resetsAt": (now + timedelta(days=2, hours=5)).isoformat()},
            "weekly", now,
        )
        self.assertEqual(days["reset_delta"], "2d 5h")
        self.assertRegex(days["reset_local"], r"^\w{3}, \w{3} \d{1,2}$")

        exact_days = ot._format_usage_window(
            {"percent": 5, "resetsAt": (now + timedelta(days=2)).isoformat()},
            "weekly", now,
        )
        self.assertEqual(exact_days["reset_delta"], "2d")

    def test_credential_reader_uses_db_before_auth_file(self):
        conn = self.create_v2_db()
        self.add_credential_table(conn)
        conn.close()
        with open(self.auth_path, "w", encoding="utf-8") as fh:
            json.dump({"opencode-go": {"access": "auth-file-token"}}, fh)

        credential = ot._read_opencode_go_credential(
            db_path=self.db_path, auth_path=self.auth_path
        )
        self.assertEqual(credential["token"], self.TOKEN)
        self.assertEqual(credential["source"], "db")


class TestOpenCodeMonthlyPace(GoUsageFixtureMixin, OpenCodeTrackerTestBase):
    """Monthly usage/pace series derived from the live cycle + local turns."""

    # -- helpers -----------------------------------------------------------

    def _local_date(self, ms):
        local_tz = datetime.now(timezone.utc).astimezone().tzinfo
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).astimezone(local_tz).date()

    def _cycle(self, days_remaining=10):
        """Return (resets_at, cycle_start) anchored to a UTC-midday clock."""
        now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
        resets = now + timedelta(days=days_remaining)
        return resets, ot._subtract_one_month(resets)

    def _monthly_payload(self, percent, resets):
        now = datetime.now(timezone.utc)
        return {
            "usage": {
                "rolling": {
                    "percent": 5,
                    "resetsAt": (now + timedelta(hours=2)).isoformat(),
                },
                "weekly": {
                    "percent": 20,
                    "resetsAt": (now + timedelta(days=3)).isoformat(),
                },
                "monthly": {
                    "percent": percent,
                    "resetsAt": resets.isoformat(),
                },
            }
        }

    def _add_go_turns(self, conn, stamps):
        """Insert one opencode-go turn per timestamp, returning their message ids."""
        sessions = {}
        ids = []
        for index, created in enumerate(stamps):
            sid = sessions.get(created)
            if sid is None:
                sid = "P%d" % len(sessions)
                sessions[created] = sid
                self.add_v2_session(
                    conn, sid, title="Go pace %d" % index, provider="opencode-go",
                    model="deepseek-v4.1-flash", created=created, updated=created,
                    idle_outcome="succeeded", time_busy=created,
                )
            mid = "PM%d" % index
            msg = _assistant_v2(
                mid, sid, created, input_tokens=1000, output_tokens=100,
                reasoning_tokens=100, cache_read=500,
                first_token=created + 1000, streamed=created + 3000,
                completed=created + 4000, seq=index + 1,
            )
            self.add_v2_message(conn, msg[0], msg[1], "assistant", msg[5], msg[4],
                                msg[2], msg[3])
            ids.append(mid)
        return ids

    def _fetch(self, percent, resets, **kwargs):
        fake = self.FakeResponse(self._monthly_payload(percent, resets))
        with mock.patch.object(ot.urllib.request, "urlopen", return_value=fake):
            return self.usage(force_refresh=True, **kwargs)

    # -- tests -------------------------------------------------------------

    def test_subtract_one_month_edge_cases(self):
        jan5 = datetime(2027, 1, 5, 12, 30, 45, tzinfo=timezone.utc)
        self.assertEqual(
            ot._subtract_one_month(jan5),
            datetime(2026, 12, 5, 12, 30, 45, tzinfo=timezone.utc),
        )
        mar31 = datetime(2026, 3, 31, 8, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            ot._subtract_one_month(mar31),
            datetime(2026, 2, 28, 8, 0, 0, tzinfo=timezone.utc),
        )
        leap = datetime(2024, 3, 31, 8, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            ot._subtract_one_month(leap),
            datetime(2024, 2, 29, 8, 0, 0, tzinfo=timezone.utc),
        )

    def test_multi_day_local_turns_drive_the_curve(self):
        resets, cycle_start = self._cycle()
        day2 = int((cycle_start + timedelta(days=2)).timestamp() * 1000)
        day4 = int((cycle_start + timedelta(days=4)).timestamp() * 1000)

        conn = self.create_v2_db()
        self.add_credential_table(conn)
        self._add_go_turns(conn, [day2, day2 + 60_000, day4])
        conn.close()
        self.write_models()

        pace = self._fetch(10.0, resets)["monthly_pace"]
        self.assertIsNotNone(pace)
        self.assertTrue(pace["has_local_daily"])
        self.assertEqual(pace["percent_used"], 10.0)
        self.assertEqual(pace["points"][-1]["used_pct"], 10.0)

        # Points cover every day from cycle start through today inclusive.
        self.assertEqual(len(pace["points"]), pace["today_index"] + 1)
        self.assertEqual(pace["points"][0]["date"], pace["cycle_start_date"])
        self.assertEqual(pace["points"][-1]["date"], pace["today_date"])

        by_day = {p["date"]: p for p in pace["points"]}
        self.assertEqual(by_day[self._local_date(day2).isoformat()]["requests"], 2)
        self.assertEqual(by_day[self._local_date(day4).isoformat()]["requests"], 1)
        self.assertEqual(pace["total_requests"], 3)

        # Daily deltas telescope exactly to the live cumulative total.
        self.assertAlmostEqual(
            sum(p["day_pct"] for p in pace["points"]), 10.0, places=3
        )
        for earlier, later in zip(pace["points"], pace["points"][1:]):
            self.assertGreaterEqual(later["used_pct"], earlier["used_pct"])

        # Projection stays anchored to the live percentage and completed cycle days.
        start = datetime.fromisoformat(pace["cycle_start"])
        now = datetime.now(timezone.utc)
        completed_days = max(1, int((now - start).total_seconds() // 86400.0))
        expected = round(
            min(999.0, 10.0 * (pace["total_days"] / completed_days)), 1
        )
        self.assertAlmostEqual(pace["projected_pct"], expected, delta=0.2)

    def test_turns_before_cycle_start_are_excluded(self):
        resets, cycle_start = self._cycle()
        before = int((cycle_start - timedelta(days=2)).timestamp() * 1000)
        inside = int((cycle_start + timedelta(days=1)).timestamp() * 1000)

        conn = self.create_v2_db()
        self.add_credential_table(conn)
        self._add_go_turns(conn, [before, inside])
        conn.close()
        self.write_models()

        pace = self._fetch(12.0, resets)["monthly_pace"]
        self.assertIsNotNone(pace)
        self.assertEqual(pace["total_requests"], 1)
        self.assertEqual(
            sum(p["requests"] for p in pace["points"]
                if p["date"] == self._local_date(before).isoformat()),
            0,
        )

    def test_zero_local_turns_uses_baseline_ramp(self):
        resets, _cycle_start = self._cycle()
        conn = self.create_v2_db()
        self.add_credential_table(conn)
        conn.close()

        pace = self._fetch(9.5, resets)["monthly_pace"]
        self.assertIsNotNone(pace)
        self.assertFalse(pace["has_local_daily"])
        self.assertEqual(pace["weight_source"], "none")
        self.assertEqual(pace["points"][-1]["used_pct"], 9.5)
        self.assertEqual(pace["total_requests"], 0)
        self.assertGreater(pace["projected_pct"], 0.0)
        self.assertAlmostEqual(
            sum(p["day_pct"] for p in pace["points"]), 9.5, places=3
        )

    def test_zero_monthly_usage_has_zero_series(self):
        resets, _cycle_start = self._cycle()
        conn = self.create_v2_db()
        self.add_credential_table(conn)
        conn.close()

        pace = self._fetch(0, resets)["monthly_pace"]
        self.assertIsNotNone(pace)
        self.assertEqual(pace["percent_used"], 0.0)
        self.assertEqual(pace["projected_pct"], 0.0)
        self.assertTrue(all(p["used_pct"] == 0.0 for p in pace["points"]))
        self.assertTrue(all(p["day_pct"] == 0.0 for p in pace["points"]))

    def test_over_100_projection_on_short_elapsed_cycle(self):
        now = datetime(2026, 6, 9, 12, 0, 0, tzinfo=timezone.utc)
        window = {
            "percent_used": 40.0,
            "resets_at": datetime(2026, 7, 5, 12, 0, 0, tzinfo=timezone.utc).isoformat(),
        }
        pace = ot._build_monthly_pace(
            window, db_path=str(self.root / "missing.db"),
            models_path=self.models_path, now_dt=now,
        )
        self.assertIsNotNone(pace)
        self.assertEqual(pace["cycle_start_date"], "2026-06-05")
        self.assertEqual(pace["cycle_end_date"], "2026-07-05")
        self.assertEqual(pace["total_days"], 30)
        self.assertEqual(pace["elapsed_days"], 4.0)
        self.assertEqual(pace["projected_pct"], 300.0)
        self.assertEqual(pace["points"][-1]["used_pct"], 40.0)

    def test_missing_monthly_window_returns_none(self):
        self.assertIsNone(ot._build_monthly_pace(None))
        self.assertIsNone(ot._build_monthly_pace({"percent_used": 10.0}))
        self.assertIsNone(ot._build_monthly_pace({"resets_at": "not-a-date"}))

    def test_disabled_and_auth_error_skip_pace(self):
        conn = self.create_v2_db()
        self.add_credential_table(conn)
        conn.close()

        with mock.patch.object(ot.sqlite3, "connect",
                               side_effect=AssertionError("must not open sqlite")):
            with mock.patch.object(ot.urllib.request, "urlopen",
                                   side_effect=AssertionError("must not use network")):
                disabled = self.usage(enabled=False)
        self.assertEqual(disabled, {"available": False, "detected": False, "enabled": False})

        err = ot.urllib.error.HTTPError(
            ot.OPENCODE_GO_USAGE_URL, 401, "Unauthorized", {}, None
        )
        with mock.patch.object(ot.urllib.request, "urlopen", side_effect=err):
            res = self.usage(force_refresh=True)
        self.assertTrue(res["auth_error"])
        self.assertIsNone(res["monthly_pace"])

    def test_allow_network_false_recomputes_pace_from_local_db(self):
        resets, cycle_start = self._cycle()
        inside = int((cycle_start + timedelta(days=1)).timestamp() * 1000)
        conn = self.create_v2_db()
        self.add_credential_table(conn)
        self._add_go_turns(conn, [inside])
        conn.close()
        self.write_models()

        first = self._fetch(7.0, resets)
        self.assertIsNotNone(first["monthly_pace"])

        # Force the cached snapshot past its TTL so the non-blocking branch runs.
        key = ot._go_usage_key(self.db_path, self.auth_path)
        with ot._GO_USAGE_LOCK:
            ot._GO_USAGE_CACHE_AT[key] = time.time() - 10_000

        with mock.patch.object(ot.urllib.request, "urlopen",
                               side_effect=AssertionError("must not use network")):
            again = self.usage(allow_network=False)

        self.assertTrue(again["stale"])
        pace = again["monthly_pace"]
        self.assertIsNotNone(pace)
        self.assertTrue(pace["has_local_daily"])
        self.assertEqual(pace["total_requests"], 1)
        dumped = json.dumps(pace)
        self.assertNotIn(self.TOKEN, dumped)
        self.assertNotIn("Bearer", dumped)

    def test_force_refresh_bypasses_local_go_summary_cache(self):
        conn = self.create_v2_db()
        self.add_credential_table(conn)
        conn.close()
        self.write_models()

        with mock.patch.object(
            ot, "_compute_local_go_summary",
            side_effect=[{"month_turns": 1}, {"month_turns": 2}],
        ) as m_compute:
            first = ot._build_local_go_summary(
                db_path=self.db_path, models_path=self.models_path, force_refresh=False
            )
            cached = ot._build_local_go_summary(
                db_path=self.db_path, models_path=self.models_path, force_refresh=False
            )
            forced = ot._build_local_go_summary(
                db_path=self.db_path, models_path=self.models_path, force_refresh=True
            )
        self.assertEqual(first["month_turns"], 1)
        self.assertEqual(cached["month_turns"], 1)
        self.assertEqual(forced["month_turns"], 2)
        self.assertEqual(m_compute.call_count, 2)


if __name__ == "__main__":
    unittest.main()
