import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app
import opencode_tracker
import token_tracker


class PerformanceOptimizationsTest(unittest.TestCase):
    def test_token_tracker_indexes_day_normalization_and_burn_rate_fast(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "tokens_history.db")
            with mock.patch.object(token_tracker, "SWITCHER_DIR", tmp), \
                 mock.patch.object(token_tracker, "DB_PATH", db_path):
                token_tracker.evict_caches()
                token_tracker.init_db()

                conn = token_tracker.get_db_connection()
                indexes = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
                }
                self.assertIn("idx_session_created", indexes)
                self.assertIn("idx_account_created", indexes)

                now_iso = token_tracker.datetime.now(token_tracker.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                today = now_iso[:10]
                month = now_iso[:7]
                year = now_iso[:4]
                with conn:
                    conn.execute(
                        """
                        INSERT INTO token_events
                        (session_id, step_index, created_at, day, month, year, hour, account, model,
                         input_tokens, output_tokens, cache_read_tokens, total_tokens, duration_sec)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        ("sess-1", 1, now_iso, today, month, year, 12, "a@test.com", "Gemini", 100, 200, 50, 350, 2.0),
                    )
                    conn.execute(
                        """
                        INSERT INTO token_events
                        (session_id, step_index, created_at, day, month, year, hour, account, model,
                         input_tokens, output_tokens, cache_read_tokens, total_tokens, duration_sec)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        ("sess-old", 1, "2020-01-01T00:00:00Z", "2020-01-01", "2020-01", "2020", 0, "a@test.com", "Gemini", 1000, 500, 0, 1500, 5.0),
                    )
                conn.close()
                token_tracker.evict_caches()

                day_sum = token_tracker.get_token_summary(time_range="day", account="a@test.com")
                today_sum = token_tracker.get_token_summary(time_range="today", account="a@test.com")
                self.assertEqual(day_sum["totals"]["total_tokens"], 350)
                self.assertEqual(day_sum["totals"]["total_tokens"], today_sum["totals"]["total_tokens"])

                fast_br = token_tracker.get_burn_rate_fast(account="a@test.com")
                self.assertEqual(fast_br["tokens_last_hour"], today_sum["burn_rate"]["tokens_last_hour"])
                self.assertEqual(fast_br["tokens_per_min"], today_sum["burn_rate"]["tokens_per_min"])
                self.assertEqual(fast_br["tokens_per_sec"], today_sum["burn_rate"]["tokens_per_sec"])

                token_tracker.evict_caches()

    def test_compaction_cache_invalidation_and_evict_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            sid = "conv-cache-test"
            log_dir = os.path.join(tmp, sid, ".system_generated", "logs")
            os.makedirs(log_dir, exist_ok=True)
            tp = os.path.join(log_dir, "transcript.jsonl")
            with open(tp, "w", encoding="utf-8") as f:
                f.write(json.dumps({"type": "USER_INPUT", "content": "hi"}) + "\n")
                f.write(json.dumps({"type": "CHECKPOINT", "step_index": 2, "content": "compaction summary"}) + "\n")

            with mock.patch.object(token_tracker, "BRAIN_DIR", tmp):
                token_tracker.evict_caches()
                self.assertEqual(token_tracker.count_session_compactions(sid), 1)
                self.assertIn(2, token_tracker.get_session_compaction_steps(sid))

                # Append a second compaction event; size/mtime change must invalidate cache
                with open(tp, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"type": "CHECKPOINT", "step_index": 9, "content": "resuming from compaction"}) + "\n")

                self.assertEqual(token_tracker.count_session_compactions(sid), 2)
                self.assertEqual(token_tracker.get_session_compaction_steps(sid), {2, 9})

                token_tracker.evict_caches()
                self.assertEqual(len(token_tracker._COMPACTION_COUNT_CACHE), 0)

    def test_opencode_compact_models_and_dual_pricing_format(self):
        raw = {
            "opencode-go": {
                "models": {
                    "deepseek-v4.1-flash": {
                        "limit": {"context": 163840},
                        "cost": {"input": 0.25, "output": 0.75, "cache_read": 0.05, "cache_write": 0.1},
                    },
                    "no-cost-model": {
                        "limit": {"context": 65536},
                    },
                }
            }
        }
        compact = opencode_tracker._compact_models(raw)
        self.assertTrue(compact.get("__compact__"))

        p_compact = opencode_tracker._model_pricing("opencode-go", "deepseek-v4.1-flash", compact)
        p_raw = opencode_tracker._model_pricing("opencode-go", "deepseek-v4.1-flash", raw)
        self.assertEqual(p_compact, p_raw)
        self.assertTrue(p_compact["found"])
        self.assertEqual(p_compact["context_limit"], 163840)

        p_nocost_c = opencode_tracker._model_pricing("opencode-go", "no-cost-model", compact)
        p_nocost_r = opencode_tracker._model_pricing("opencode-go", "no-cost-model", raw)
        self.assertEqual(p_nocost_c, p_nocost_r)
        self.assertFalse(p_nocost_c["found"])
        self.assertEqual(p_nocost_c["context_limit"], 65536)

    def test_opencode_status_sql_fast_path_skips_full_load_and_evict_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "opencode.db")
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE session_v2 (
                    id TEXT PRIMARY KEY, project_id TEXT, parent_id TEXT, title TEXT,
                    directory TEXT, model TEXT, agent TEXT, cost REAL,
                    tokens_input INT, tokens_output INT, tokens_reasoning INT,
                    tokens_cache_read INT, tokens_cache_write INT,
                    summary_additions INT, summary_deletions INT, summary_files INT,
                    time_created INT, time_updated INT, time_archived INT,
                    time_busy INT, idle_outcome TEXT
                );
                CREATE TABLE session_message (
                    id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INT,
                    time_created INT, time_updated INT, data TEXT
                );
                INSERT INTO session_v2 VALUES
                    ('ses_1', 'p1', '', 'Test', '/tmp', 'opencode-go/deepseek-v4.1-flash', 'build', 0.0,
                     10, 20, 0, 5, 0, 0, 0, 0, 1700000000000, 1700000001000, 0, 0, 'succeeded');
                INSERT INTO session_message VALUES
                    ('msg_1', 'ses_1', 'assistant', 1, 1700000000000, 1700000001000,
                     '{"providerID":"opencode-go","modelID":"deepseek-v4.1-flash","tokens":{"input":10,"output":20}}');
                """
            )
            conn.close()

            opencode_tracker.clear_cache()
            st = opencode_tracker.get_opencode_status(enabled=True, db_path=db_path)
            self.assertTrue(st["detected"])
            self.assertTrue(st["has_data"])
            self.assertEqual(st["total_sessions"], 1)
            self.assertEqual(st["total_turns"], 1)
            # Crucial RAM guarantee: status probe must NOT trigger _full_load() into _CACHE
            self.assertEqual(len(opencode_tracker._CACHE), 0)

            # Now trigger full load via summary, then verify evict_cache clears heavy structures
            opencode_tracker.get_opencode_summary(time_range="all", db_path=db_path)
            self.assertGreater(len(opencode_tracker._CACHE), 0)
            opencode_tracker.evict_cache()
            self.assertEqual(len(opencode_tracker._CACHE), 0)
            self.assertEqual(len(opencode_tracker._SUMMARY_CACHE), 0)
            self.assertEqual(len(opencode_tracker._MODELS_CACHE), 0)

    def test_static_etag_304_and_trim_working_set_safe(self):
        # 64-bit working set trim must never raise
        app._trim_working_set()

        # Verify LocalApiHandler.send_static returns ETag on 200 and 304 on matching If-None-Match
        handler = app.LocalApiHandler.__new__(app.LocalApiHandler)
        handler.headers = {"Accept-Encoding": ""}
        sent = {"status": None, "headers": {}, "body": b""}
        handler.send_response = lambda code: sent.__setitem__("status", code)
        handler.send_header = lambda k, v: sent["headers"].__setitem__(k, v)
        handler.end_headers = lambda: None
        buf = io.BytesIO()
        handler.wfile = buf

        app.LocalApiHandler._static_etag_cache.clear()
        app.LocalApiHandler._static_gzip_cache.clear()
        payload = b"body { color: #fff; }"
        handler.send_static("unit_test_css", payload, "text/css; charset=utf-8")
        self.assertEqual(sent["status"], 200)
        etag = sent["headers"].get("ETag")
        self.assertTrue(etag)
        self.assertEqual(buf.getvalue(), payload)

        # Second request with matching If-None-Match must return 304 and 0 bytes
        sent2 = {"status": None, "headers": {}}
        buf2 = io.BytesIO()
        handler.headers = {"If-None-Match": etag}
        handler.send_response = lambda code: sent2.__setitem__("status", code)
        handler.send_header = lambda k, v: sent2["headers"].__setitem__(k, v)
        handler.wfile = buf2
        handler.send_static("unit_test_css", payload, "text/css; charset=utf-8")
        self.assertEqual(sent2["status"], 304)
        self.assertEqual(buf2.getvalue(), b"")

    def test_spec_strips_unused_locales_and_qml_while_keeping_en_us(self):
        spec_text = (Path(__file__).resolve().parent.parent / "AntigravityControlCenter.spec").read_text(encoding="utf-8")
        self.assertIn("en-us.pak", spec_text)
        self.assertIn("/qt5/qml/", spec_text)
        self.assertIn("PyQt5.QtQuick3D", spec_text)
        self.assertNotIn("PyQt5.QtPrintSupport", spec_text)

    def test_warm_hide_to_tray_and_fast_launcher_guardrails(self):
        root = Path(__file__).resolve().parent.parent
        app_text = (root / "app.py").read_text(encoding="utf-8")
        js_text = (root / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("def _hide_to_tray(self):", app_text)
        self.assertIn("def _restore_from_tray(self):", app_text)
        self.assertIn("WM_SHOWWINDOW", app_text)
        self.assertIn("LifecycleState.Frozen", app_text)
        self.assertIn("LifecycleState.Active", app_text)
        self.assertIn("release_ui_mutex()", app_text)
        self.assertIn("if __name__ == \"__main__\" and os.name == \"nt\"", app_text)
        self.assertIn("window.__accOnHidden", js_text)
        self.assertIn("window.__accOnShown", js_text)

    def test_ag_speed_respects_time_range_and_filters_synthetic_235_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "tokens_history.db")
            with mock.patch.object(token_tracker, "SWITCHER_DIR", tmp), \
                 mock.patch.object(token_tracker, "DB_PATH", db_path):
                token_tracker.evict_caches()
                token_tracker.init_db()
                conn = token_tracker.get_db_connection()
                now_iso = token_tracker.datetime.now(token_tracker.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                today = now_iso[:10]
                month = now_iso[:7]
                year = now_iso[:4]
                with conn:
                    # Today: real 100 tok / 2.0s = 50 tok/s
                    conn.execute(
                        """INSERT INTO token_events
                        (session_id, step_index, created_at, day, month, year, hour, account, model,
                         input_tokens, output_tokens, cache_read_tokens, total_tokens, duration_sec)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        ("s1", 1, now_iso, today, month, year, 12, "a@test.com", "Gemini", 10, 100, 0, 110, 2.0),
                    )
                    # Today: legacy fabricated 235 tok/s placeholder (470 / 2.0 = 235.0) -> must be excluded
                    conn.execute(
                        """INSERT INTO token_events
                        (session_id, step_index, created_at, day, month, year, hour, account, model,
                         input_tokens, output_tokens, cache_read_tokens, total_tokens, duration_sec)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        ("s1", 2, now_iso, today, month, year, 12, "a@test.com", "Gemini", 10, 470, 0, 480, 2.0),
                    )
                    # Older turn (this year, not today): real 600 tok / 3.0s = 200 tok/s
                    old_day = f"{year}-01-02" if today != f"{year}-01-02" else f"{year}-01-03"
                    conn.execute(
                        """INSERT INTO token_events
                        (session_id, step_index, created_at, day, month, year, hour, account, model,
                         input_tokens, output_tokens, cache_read_tokens, total_tokens, duration_sec)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        ("s2", 1, f"{old_day}T12:00:00Z", old_day, f"{year}-01", year, 12, "a@test.com", "Gemini", 10, 600, 0, 610, 3.0),
                    )
                conn.close()
                token_tracker.evict_caches()
                today_sp = token_tracker.get_token_summary(time_range="today", account="a@test.com")["ag_speed"]
                year_sp = token_tracker.get_token_summary(time_range="year", account="a@test.com")["ag_speed"]
                self.assertEqual(today_sp["samples"], 1)
                self.assertAlmostEqual(today_sp["decode_tok_s"], 50.0, places=1)
                self.assertEqual(year_sp["samples"], 2)
                self.assertAlmostEqual(year_sp["decode_tok_s"], 140.0, places=1)
                token_tracker.evict_caches()

    def test_opencode_go_usage_non_blocking_cold_local_scan(self):
        """allow_cold_local_scan=False must skip cold SQLite/models scans and mark local_loading."""
        import opencode_tracker

        with tempfile.TemporaryDirectory() as tmp:
            fake_db = os.path.join(tmp, "opencode.db")
            with open(fake_db, "wb") as f:
                f.write(b"")
            fake_auth = os.path.join(tmp, "auth.json")
            fake_models = os.path.join(tmp, "models.json")
            opencode_tracker._LOCAL_GO_CACHE.clear()
            opencode_tracker._GO_USAGE_CACHE.clear()
            opencode_tracker._GO_USAGE_CACHE_AT.clear()

            with mock.patch.object(opencode_tracker, "_read_opencode_go_credential", return_value={"token": ""}), \
                 mock.patch.object(opencode_tracker, "_compute_local_go_summary", return_value={"active_workers": 2}) as mock_scan:
                cold = opencode_tracker.get_opencode_go_usage(
                    force_refresh=False,
                    db_path=fake_db,
                    auth_path=fake_auth,
                    models_path=fake_models,
                    enabled=True,
                    allow_network=False,
                    allow_cold_local_scan=False,
                )
                self.assertEqual(mock_scan.call_count, 0)
                self.assertTrue(cold["local_loading"])
                self.assertTrue(cold["loading"])
                self.assertEqual(cold["local"], {})

                warm_build = opencode_tracker.get_opencode_go_usage(
                    force_refresh=False,
                    db_path=fake_db,
                    auth_path=fake_auth,
                    models_path=fake_models,
                    enabled=True,
                    allow_network=False,
                    allow_cold_local_scan=True,
                )
                self.assertEqual(mock_scan.call_count, 1)
                self.assertFalse(warm_build.get("local_loading", False))
                self.assertEqual(warm_build["local"]["active_workers"], 2)

                fast_hit = opencode_tracker.get_opencode_go_usage(
                    force_refresh=False,
                    db_path=fake_db,
                    auth_path=fake_auth,
                    models_path=fake_models,
                    enabled=True,
                    allow_network=False,
                    allow_cold_local_scan=False,
                )
                self.assertEqual(mock_scan.call_count, 1)
                self.assertFalse(fast_hit.get("local_loading", False))
                self.assertEqual(fast_hit["local"]["active_workers"], 2)

    def test_first_launch_no_proxy_and_ui_prewarm_guards(self):
        """UI launch must disable proxy discovery, skip daemon imports on --ui, and support hidden prewarm."""
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo_root, "app.py"), "r", encoding="utf-8") as f:
            src = f.read()
        self.assertIn('"--no-proxy-server"', src)
        self.assertIn("_IS_UI_SUBPROCESS", src)
        self.assertIn('["--ui", "--hidden"]', src)
        self.assertIn("def prewarm_ui_hidden():", src)

        # If UI window already exists, prewarm_ui_hidden must be a no-op
        with mock.patch.object(app, "_find_ui_hwnd", return_value=12345), \
             mock.patch.object(app.subprocess, "Popen") as mock_popen:
            self.assertFalse(app.prewarm_ui_hidden())
            mock_popen.assert_not_called()

        # If a prewarmed hidden UI process is still booting, open_or_restore_ui must arm reveal waiter
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None
        with mock.patch.object(app, "_find_ui_hwnd", return_value=0), \
             mock.patch.object(app, "_UI_PROC", fake_proc), \
             mock.patch.object(app, "_UI_LAST_LAUNCH", app.time.time()), \
             mock.patch.object(app, "_UI_STARTED_HIDDEN", True), \
             mock.patch.object(app, "_wait_and_reveal_prewarmed_ui") as mock_wait:
            self.assertTrue(app.open_or_restore_ui())
            app.time.sleep(0.05)
            mock_wait.assert_called_once_with(fake_proc)


if __name__ == "__main__":
    unittest.main()
