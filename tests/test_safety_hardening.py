"""Unit tests for safety hardening: zero-polling Safe Mode, circuit breakers, graceful switching, and legacy patch detection."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import app
import switcher

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestSwitcherSafeRestartAndLifecycle(unittest.TestCase):
    """Verify clean PyInstaller-free relaunch environment, graceful-first stop, and safe switch/sign-out ordering."""

    def test_build_clean_launch_env_scrubs_pyinstaller_and_qt_pollution(self):
        fake_cc = r"C:\Users\tester\AppData\Local\Programs\AntigravityControlCenter"
        fake_meipass = os.path.join(fake_cc, "_internal")
        polluted = {
            "PATH": os.pathsep.join([
                r"C:\Users\tester\AppData\Roaming\Antigravity\bin",
                os.path.join(fake_meipass, "PyQt5", "Qt5", "bin"),
                fake_meipass,
                r"C:\Windows\System32",
            ]),
            "QT_PLUGIN_PATH": os.path.join(fake_meipass, "PyQt5", "Qt5", "plugins"),
            "QML2_IMPORT_PATH": os.path.join(fake_meipass, "PyQt5", "Qt5", "qml"),
            "_PYI_ARCHIVE_FILE": os.path.join(fake_cc, "AntigravityControlCenter.exe"),
            "_MEIPASS": fake_meipass,
            "PYTHONHOME": fake_meipass,
            "PYTHONPATH": fake_cc,
            "PYTHONUTF8": "1",
            "SSL_CERT_FILE": os.path.join(fake_meipass, "cacert.pem"),
            "USERPROFILE": r"C:\Users\tester",
        }

        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "_MEIPASS", fake_meipass, create=True), \
             mock.patch.object(sys, "executable", os.path.join(fake_cc, "AntigravityControlCenter.exe")):
            clean = switcher.build_clean_launch_env(polluted)

        for key in (
            "QT_PLUGIN_PATH",
            "QML2_IMPORT_PATH",
            "_PYI_ARCHIVE_FILE",
            "_MEIPASS",
            "PYTHONHOME",
            "PYTHONPATH",
            "PYTHONUTF8",
            "SSL_CERT_FILE",
        ):
            self.assertNotIn(key, clean, f"{key} should be stripped from Antigravity launch env")

        self.assertEqual(clean["USERPROFILE"], r"C:\Users\tester")
        path_entries = clean["PATH"].split(os.pathsep)
        self.assertIn(r"C:\Users\tester\AppData\Roaming\Antigravity\bin", path_entries)
        self.assertIn(r"C:\Windows\System32", path_entries)
        for seg in path_entries:
            self.assertNotIn("antigravitycontrolcenter", seg.lower())

    def test_collect_descendant_pids_excludes_control_center(self):
        procs = [
            {"pid": 100, "ppid": 1, "name": "Antigravity.exe"},
            {"pid": 200, "ppid": 100, "name": "language_server.exe"},
            {"pid": 201, "ppid": 200, "name": "node.exe"},
            {"pid": 202, "ppid": 201, "name": "node.exe"},
            {"pid": 203, "ppid": 200, "name": "cmd.exe"},
            {"pid": 204, "ppid": 203, "name": "Antigravity.exe"},
            {"pid": 999, "ppid": 200, "name": "AntigravityControlCenter.exe"},
        ]
        desc = switcher._collect_descendant_pids(procs, {200}, {999})
        self.assertEqual(set(desc), {201, 202, 203, 204})
        self.assertNotIn(999, desc)
        self.assertNotIn(100, desc)

    def test_stop_antigravity_attempts_graceful_close_before_force(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            return mock.Mock(returncode=0)

        with mock.patch.object(switcher.os, "name", "nt"), \
             mock.patch.object(switcher.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(switcher, "_list_windows_processes", return_value=[]), \
             mock.patch.object(switcher.time, "sleep"):
            ok = switcher.stop_antigravity(timeout_sec=1.0, graceful_sec=1.0)

        self.assertTrue(ok)
        self.assertEqual(calls, [["taskkill", "/IM", "Antigravity.exe"]])

    def test_switch_to_account_stops_and_verifies_exit_before_cred_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            acc_dir = Path(tmp) / "target@example.com"
            acc_dir.mkdir(parents=True, exist_ok=True)
            (acc_dir / "cred.bin").write_bytes(b"encrypted")
            (acc_dir / "meta.json").write_text(
                json.dumps({
                    "email": "target@example.com",
                    "user_name": "orig-user",
                    "comment": "Original OS Comment",
                    "persist": 3,
                }),
                encoding="utf-8",
            )
            active_file = str(Path(tmp) / "active_email.txt")
            history_file = str(Path(tmp) / "switch_history.json")
            events = []

            def fake_stop():
                events.append("stop")
                return True

            def fake_write(target, blob, user_name="", comment="", persist=2):
                events.append(("write", target, user_name, comment, persist))
                return True

            def fake_launch():
                events.append("launch")
                return True

            with mock.patch.object(switcher, "ensure_dirs"), \
                 mock.patch.object(switcher, "is_antigravity_updater_running", return_value=False), \
                 mock.patch.object(switcher, "get_account_dir", return_value=str(acc_dir)), \
                 mock.patch.object(switcher, "read_cred_blob", return_value=b'{"token":{"access_token":"t"}}'), \
                 mock.patch.object(switcher, "stop_antigravity", side_effect=fake_stop), \
                 mock.patch.object(switcher, "write_windows_credential", side_effect=fake_write), \
                 mock.patch.object(switcher, "clear_session_cache", side_effect=lambda: events.append("clear")), \
                 mock.patch.object(switcher, "launch_antigravity", side_effect=fake_launch), \
                 mock.patch.object(switcher, "ACTIVE_FILE", active_file), \
                 mock.patch.object(switcher, "SWITCH_HISTORY_FILE", history_file):
                res = switcher.switch_to_account("target@example.com", restart_ide=True)

            self.assertTrue(res["ok"])
            self.assertEqual(events[0], "stop")
            self.assertEqual(events[1], ("write", switcher.CRED_TARGET, "orig-user", "Original OS Comment", 3))
            self.assertEqual(events[2], "clear")
            self.assertEqual(events[3], "launch")

            # If Antigravity refuses to exit, credentials MUST NOT be modified.
            with mock.patch.object(switcher, "ensure_dirs"), \
                 mock.patch.object(switcher, "is_antigravity_updater_running", return_value=False), \
                 mock.patch.object(switcher, "get_account_dir", return_value=str(acc_dir)), \
                 mock.patch.object(switcher, "read_cred_blob", return_value=b'{"token":{"access_token":"t"}}'), \
                 mock.patch.object(switcher, "stop_antigravity", return_value=False), \
                 mock.patch.object(switcher, "write_windows_credential") as m_write, \
                 mock.patch.object(switcher, "launch_antigravity") as m_launch:
                aborted = switcher.switch_to_account("target@example.com", restart_ide=True)

            self.assertFalse(aborted["ok"])
            m_write.assert_not_called()
            m_launch.assert_not_called()

    def test_sign_out_antigravity_stops_before_delete_and_relaunches(self):
        with tempfile.TemporaryDirectory() as tmp:
            active_file = Path(tmp) / "active_email.txt"
            active_file.write_text("user@example.com", encoding="utf-8")
            events = []

            with mock.patch.object(switcher, "is_antigravity_updater_running", return_value=False), \
                 mock.patch.object(switcher, "stop_antigravity", side_effect=lambda: (events.append("stop"), True)[1]), \
                 mock.patch.object(switcher, "delete_windows_credential", side_effect=lambda t: (events.append("delete"), True)[1]), \
                 mock.patch.object(switcher, "clear_session_cache", side_effect=lambda: events.append("clear")), \
                 mock.patch.object(switcher, "launch_antigravity", side_effect=lambda: (events.append("launch"), True)[1]), \
                 mock.patch.object(switcher, "ACTIVE_FILE", str(active_file)):
                res = switcher.sign_out_antigravity(relaunch=True)

            self.assertTrue(res["ok"])
            self.assertTrue(res["restarted"])
            self.assertEqual(events, ["stop", "delete", "clear", "launch"])
            self.assertFalse(active_file.exists())

            # Abort cleanly if IDE did not exit
            with mock.patch.object(switcher, "is_antigravity_updater_running", return_value=False), \
                 mock.patch.object(switcher, "stop_antigravity", return_value=False), \
                 mock.patch.object(switcher, "delete_windows_credential") as m_del, \
                 mock.patch.object(switcher, "launch_antigravity") as m_launch:
                aborted = switcher.sign_out_antigravity(relaunch=True)
            self.assertFalse(aborted["ok"])
            m_del.assert_not_called()
            m_launch.assert_not_called()

    def test_launch_antigravity_uses_exe_dir_cwd_and_clean_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe_dir = Path(tmp) / "Antigravity"
            exe_dir.mkdir(parents=True, exist_ok=True)
            exe_file = exe_dir / "Antigravity.exe"
            exe_file.write_bytes(b"stub")

            fake_env = {"PATH": r"C:\Windows\System32"}
            with mock.patch.object(switcher, "build_clean_launch_env", return_value=fake_env), \
                 mock.patch.object(switcher.subprocess, "Popen") as mock_popen:
                ok = switcher.launch_antigravity(str(exe_file))

            self.assertTrue(ok)
            mock_popen.assert_called_once()
            self.assertEqual(mock_popen.call_args.args[0], [str(exe_file)])
            self.assertEqual(mock_popen.call_args.kwargs["cwd"], str(exe_dir))
            self.assertEqual(mock_popen.call_args.kwargs["env"], fake_env)


class TestQuotaSafetyAndCircuitBreakers(unittest.TestCase):
    """Verify Safe Mode zero-network/zero-cred guarantees, 403/429 circuit breakers, typed settings, and legacy detection."""

    def test_typed_settings_persistence_never_coerces_off_to_true(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_file = str(Path(tmp) / "settings.json")
            with mock.patch.object(app, "SETTINGS_FILE", settings_file), \
                 mock.patch.object(app, "_SETTINGS_CACHE", None), \
                 mock.patch.object(app, "ensure_dirs"):
                defaults = app.load_settings()
                self.assertEqual(defaults["quota_polling_mode"], "manual_active")
                self.assertTrue(defaults["enable_floating_hud"])

                updated = app.update_settings({
                    "quota_polling_mode": "off",
                    "enable_floating_hud": False,
                    "hud_x": 140,
                    "hud_y": 32,
                })
                self.assertEqual(updated["quota_polling_mode"], "off")
                self.assertIs(updated["enable_floating_hud"], False)
                self.assertEqual(updated["hud_x"], 140)
                self.assertEqual(updated["hud_y"], 32)

                # Cold reload from disk must preserve exact string enum and ints
                app._SETTINGS_CACHE = None
                reloaded = app.load_settings()
                self.assertEqual(reloaded["quota_polling_mode"], "off")
                self.assertIs(reloaded["enable_floating_hud"], False)
                self.assertEqual(reloaded["hud_x"], 140)
                self.assertEqual(reloaded["hud_y"], 32)

                # Invalid values safely fall back to defaults
                invalid = app.update_settings({"quota_polling_mode": "bogus_mode", "hud_x": True})
                self.assertEqual(invalid["quota_polling_mode"], "manual_active")
                self.assertEqual(invalid["hud_x"], -1)

    def test_local_only_safe_mode_zero_network_and_zero_cred_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            active_file = str(Path(tmp) / "missing_active.txt")
            accounts_dir = str(Path(tmp) / "accounts")
            os.makedirs(accounts_dir, exist_ok=True)
            settings_file = str(Path(tmp) / "settings.json")

            handler = object.__new__(app.LocalApiHandler)
            with mock.patch.object(app, "SETTINGS_FILE", settings_file), \
                 mock.patch.object(app, "_SETTINGS_CACHE", {"quota_polling_mode": "off", "enable_floating_hud": False, "hud_x": -1, "hud_y": -1, "enable_opencode_tracking": False}), \
                 mock.patch.object(app.LocalApiHandler, "cached_status", None), \
                 mock.patch.object(switcher, "ACTIVE_FILE", active_file), \
                 mock.patch.object(switcher, "ACCOUNTS_DIR", accounts_dir), \
                 mock.patch.object(switcher, "read_windows_credential") as m_cred, \
                 mock.patch("urllib.request.urlopen") as m_http, \
                 mock.patch.object(app, "get_legacy_patch_status", return_value={"asar_patched": False, "drag_daemon_running": False, "detected": False}), \
                 mock.patch.object(app, "get_token_summary", return_value={"burn_rate": {"tokens_per_min": 0.0, "tokens_per_sec": 0.0}}):
                payload = handler.build_status_payload(force_refresh=True)

            self.assertEqual(payload["quota_polling_mode"], "off")
            m_cred.assert_not_called()
            m_http.assert_not_called()

    def test_manual_active_status_never_polls_google_even_when_uncached(self):
        handler = object.__new__(app.LocalApiHandler)
        with mock.patch.object(app, "_SETTINGS_CACHE", {"quota_polling_mode": "manual_active", "enable_floating_hud": True, "hud_x": -1, "hud_y": -1, "enable_opencode_tracking": False}), \
             mock.patch.object(app.LocalApiHandler, "cached_status", None), \
             mock.patch.object(app, "get_active_email", return_value="active@example.com"), \
             mock.patch.object(app, "get_saved_accounts", return_value=["active@example.com", "standby@example.com"]), \
             mock.patch.object(switcher, "_QUOTA_CACHE", {}), \
             mock.patch.object(app, "get_cached_quotas", return_value={"active@example.com": {}, "standby@example.com": {}}), \
             mock.patch.object(app, "load_account_meta", return_value={}), \
             mock.patch.object(app, "get_legacy_patch_status", return_value={"asar_patched": False, "drag_daemon_running": False, "detected": False}), \
             mock.patch.object(app, "get_token_summary", return_value={"burn_rate": {"tokens_per_min": 0.0, "tokens_per_sec": 0.0}}), \
             mock.patch("urllib.request.urlopen") as m_http:
            payload = handler.build_status_payload(force_refresh=True)

        self.assertEqual(payload["quota_polling_mode"], "manual_active")
        self.assertEqual(payload["statuses"]["active@example.com"]["badge_label"], "Active")
        self.assertEqual(payload["statuses"]["standby@example.com"]["badge_label"], "Saved")
        m_http.assert_not_called()

    def test_forbidden_403_trips_30m_circuit_breaker_without_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            email = "restricted@example.com"
            acc_dir = Path(tmp) / email
            acc_dir.mkdir(parents=True, exist_ok=True)
            (acc_dir / "cred.bin").write_bytes(b"placeholder")
            cred_payload = json.dumps({"token": {"access_token": "tok-403"}}).encode("utf-8")

            calls = []

            def fake_urlopen(req, timeout=3.5):
                calls.append(req.full_url)
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b"{}"))

            switcher._FORBIDDEN_COOLDOWN.pop(email, None)
            switcher._QUOTA_CACHE.pop(email, None)
            switcher._PROJECT_CACHE[email] = "proj-1"
            switcher._TIER_CACHE[email] = {"tier_label": "PRO", "tier_name": "Pro"}
            switcher._TIER_CACHE_TIME[email] = time.time()
            switcher._RATE_LIMIT_COOLDOWN = 0.0
            switcher._RATE_LIMIT_STREAK = 0

            with mock.patch.object(switcher, "get_account_dir", return_value=str(acc_dir)), \
                 mock.patch.object(switcher, "read_cred_blob", return_value=cred_payload), \
                 mock.patch.object(switcher, "ensure_dirs"), \
                 mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                first = switcher.fetch_quota_summary(email, force_refresh=True, allow_live_cred=False)
                second = switcher.fetch_quota_summary(email, force_refresh=True, allow_live_cred=False)

            self.assertEqual(len(calls), 1, "HTTP 403 must never retry loadCodeAssist or quota endpoints")
            self.assertIn("403", first.get("error", ""))
            self.assertIn("403", second.get("error", ""))
            switcher._FORBIDDEN_COOLDOWN.pop(email, None)

    def test_rate_limit_429_exponential_backoff_applies_to_uncached_accounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            email = "limited@example.com"
            acc_dir = Path(tmp) / email
            acc_dir.mkdir(parents=True, exist_ok=True)
            (acc_dir / "cred.bin").write_bytes(b"placeholder")
            cred_payload = json.dumps({"token": {"access_token": "tok-429"}}).encode("utf-8")

            calls = []

            def fake_urlopen(req, timeout=3.5):
                calls.append(req.full_url)
                raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b"{}"))

            switcher._FORBIDDEN_COOLDOWN.pop(email, None)
            switcher._QUOTA_CACHE.pop(email, None)
            switcher._PROJECT_CACHE[email] = "proj-1"
            switcher._TIER_CACHE[email] = {"tier_label": "PRO", "tier_name": "Pro"}
            switcher._TIER_CACHE_TIME[email] = time.time()
            switcher._RATE_LIMIT_COOLDOWN = 0.0
            switcher._RATE_LIMIT_STREAK = 0

            with mock.patch.object(switcher, "get_account_dir", return_value=str(acc_dir)), \
                 mock.patch.object(switcher, "read_cred_blob", return_value=cred_payload), \
                 mock.patch.object(switcher, "ensure_dirs"), \
                 mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                first = switcher.fetch_quota_summary(email, force_refresh=True, allow_live_cred=False)
                # Immediate second call for an uncached account must be blocked without HTTP traffic
                second = switcher.fetch_quota_summary("other_uncached@example.com", force_refresh=True, allow_live_cred=False)

            self.assertEqual(len(calls), 1)
            self.assertIn("429", first.get("error", ""))
            self.assertIn("429", second.get("error", ""))
            self.assertEqual(switcher._RATE_LIMIT_STREAK, 1)
            switcher._RATE_LIMIT_COOLDOWN = 0.0
            switcher._RATE_LIMIT_STREAK = 0

    def test_expired_token_returns_clear_error_without_oauth_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            email = "expired@example.com"
            acc_dir = Path(tmp) / email
            acc_dir.mkdir(parents=True, exist_ok=True)
            (acc_dir / "cred.bin").write_bytes(b"placeholder")
            cred_payload = json.dumps({
                "token": {
                    "access_token": "tok-old",
                    "expires_at": int(time.time()) - 3600,
                }
            }).encode("utf-8")

            switcher._FORBIDDEN_COOLDOWN.pop(email, None)
            switcher._RATE_LIMIT_COOLDOWN = 0.0

            with mock.patch.object(switcher, "get_account_dir", return_value=str(acc_dir)), \
                 mock.patch.object(switcher, "read_cred_blob", return_value=cred_payload), \
                 mock.patch.object(switcher, "ensure_dirs"), \
                 mock.patch("urllib.request.urlopen") as m_http:
                res = switcher.fetch_quota_summary(email, force_refresh=True, allow_live_cred=False)

            self.assertIn("expired", res.get("error", "").lower())
            m_http.assert_not_called()

    def test_read_only_legacy_asar_patch_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            clean_asar = Path(tmp) / "clean.asar"
            clean_bytes = b"ELECTRON_STOCK_ARCHIVE_CONTENT"
            clean_asar.write_bytes(clean_bytes)

            patched_asar = Path(tmp) / "patched.asar"
            patched_bytes = b"HEADER" + b"initAntigravityQuotaIndicator" + b"TAIL"
            patched_asar.write_bytes(patched_bytes)

            with mock.patch.object(switcher, "_list_windows_processes", return_value=[]):
                clean_res = switcher.detect_legacy_asar_patch(str(clean_asar))
                patched_res = switcher.detect_legacy_asar_patch(str(patched_asar))

            self.assertFalse(clean_res["detected"])
            self.assertFalse(clean_res["asar_patched"])
            self.assertTrue(patched_res["detected"])
            self.assertTrue(patched_res["asar_patched"])
            # Strictly read-only: file bytes must remain untouched
            self.assertEqual(clean_asar.read_bytes(), clean_bytes)
            self.assertEqual(patched_asar.read_bytes(), patched_bytes)

    def test_frontend_js_syntax_and_chromium83_guardrails(self):
        js_path = REPO_ROOT / "static" / "app.js"
        js_src = js_path.read_text(encoding="utf-8")
        for forbidden in ("replaceAll(", "structuredClone(", "Object.hasOwn(", "/api/enroll", "/api/toggle-autopilot", "fetchStatus(true)"):
            self.assertNotIn(forbidden, js_src, f"static/app.js must not contain {forbidden!r}")

        node = shutil.which("node")
        if node:
            res = subprocess.run([node, "--check", str(js_path)], capture_output=True, text=True, timeout=15)
            self.assertEqual(res.returncode, 0, f"static/app.js failed node --check: {res.stderr}")

    def test_hud_window_follower_geometry_multi_monitor_and_occlusion(self):
        # Negative multi-monitor bounds (e.g. vertical left monitor) -> defaults to bottom-left above Settings
        win_rect = (-1080, -349, 0, 1571)
        x, y = app._compute_hud_position(win_rect, 220, 20)
        self.assertEqual(x, -1080 + app._DEFAULT_HUD_MARGIN_X)
        self.assertEqual(y, 1571 - 20 - app._DEFAULT_HUD_MARGIN_Y)

        # Dragged to top-right of the IDE window -> preserves top-right anchor across resize
        anchor, ox, oy = app._compute_hud_anchor_offsets(win_rect, -390, -340, 220, 20)
        self.assertEqual(anchor, "top-right")
        self.assertEqual(ox, 170)
        self.assertEqual(oy, 9)
        resized = (100, 50, 1300, 850)
        rx, ry = app._compute_hud_position(resized, 220, 20, anchor=anchor, offset_x=ox, offset_y=oy)
        self.assertEqual((rx, ry), (1300 - 220 - 170, 50 + 9))

        # Minimum window size gate: hide when window is too narrow/short for sidebar & Settings
        self.assertTrue(app._is_hud_target_large_enough(win_rect))
        self.assertFalse(app._is_hud_target_large_enough((0, 0, 700, 900)))
        self.assertFalse(app._is_hud_target_large_enough((0, 0, 1200, 350)))
        self.assertFalse(app._is_hud_target_large_enough(None))

        # Weekly cap formatter checks
        q_both = {
            "gemini": {"5h": {"remaining": 74}, "weekly": {"remaining": 83, "resetDelta": "6d 11h"}},
            "claude": {"5h": {"remaining": 100}, "weekly": {"remaining": 100, "resetDelta": "--"}},
        }
        wk_text, wk_val, wk_tip = app._format_weekly_cap(q_both)
        self.assertEqual(wk_text, "Wk 83%/100%")
        self.assertEqual(wk_val, 83)
        self.assertIn("6d 11h", wk_tip)

        wk_eq_text, wk_eq_val, _ = app._format_weekly_cap({
            "gemini": {"weekly": {"remaining": 90}},
            "claude": {"weekly": {"remaining": 90}},
        })
        self.assertEqual(wk_eq_text, "Wk 90%")
        self.assertEqual(wk_eq_val, 90)
        self.assertEqual(app._format_weekly_cap(None)[:2], ("Wk --%", None))

        # HUD pill bucket formatter: Gemini 5h & weekly show % + reset time (no Claude %)
        q_hud = {
            "gemini": {
                "5h": {"remaining": 97, "resetDelta": "4h 37m", "resetLocalTime": "Today, 8:30 PM"},
                "weekly": {"remaining": 63, "resetDelta": "6d 11h", "resetLocalTime": "Jan 07, 3:00 AM"},
            },
            "claude": {"5h": {"remaining": 100}, "weekly": {"remaining": 100, "resetDelta": "--"}},
        }
        gem_html, gem_plain, gem_tip, gem_pct, gem_delta = app._format_hud_bucket("G", q_hud, "gemini", "5h")
        self.assertEqual(gem_pct, 97)
        self.assertEqual(gem_delta, "4h 37m")
        self.assertEqual(gem_plain, "97% (4h 37m)")
        self.assertIn("97%", gem_html)
        self.assertIn("4h 37m", gem_html)
        self.assertIn("Today, 8:30 PM", gem_tip)

        wk_html, wk_plain, wk_tip2, wk_pct2, wk_delta2 = app._format_hud_bucket("Wk", q_hud, "gemini", "weekly", healthy_color="#b4b8c0")
        self.assertEqual(wk_pct2, 63)
        self.assertEqual(wk_delta2, "6d 11h")
        self.assertEqual(wk_plain, "63% (6d 11h)")
        self.assertIn("63%", wk_html)
        self.assertIn("6d 11h", wk_html)
        self.assertNotIn("100%", wk_html)
        self.assertIn("Jan 07, 3:00 AM", wk_tip2)

        ready_html, ready_plain, ready_tip, _, ready_delta = app._format_hud_bucket(
            "G", {"gemini": {"5h": {"remaining": 100, "resetDelta": "Ready"}}}, "gemini", "5h"
        )
        self.assertEqual(ready_delta, "Ready")
        self.assertEqual(ready_plain, "100% (Ready)")
        self.assertIn("Ready", ready_html)
        self.assertEqual(ready_tip, "Gemini 5h: 100% — Ready")

        # Occlusion checks: another window on primary monitor must NOT occlude pill on left monitor
        pill_rect = (-1072, 1477, -852, 1497)
        self.assertFalse(app._is_rect_occluded(pill_rect, [(0, 0, 2560, 1400)]))
        self.assertTrue(app._is_rect_occluded(pill_rect, [(-1080, 1200, 0, 1571)]))

    def test_hud_alt_tab_occluder_filtering_and_fast_timings(self):
        occluders = [
            (0, (0, 0, 2560, 1400), "XamlExplorerHostIslandWindow"),
            (1, (0, 0, 2560, 1400), "MultitaskingViewFrame"),
            (2, (100, 100, 500, 500), "Chrome_WidgetWin_1"),
            (5, (0, 0, 2560, 1400), "Qt6121QWindowIcon"),
        ]
        # When Antigravity is NOT foreground (e.g. Alt+Tab active), switcher windows DO occlude
        when_bg = app._filter_hud_occluders(occluders, target_z=3, target_is_foreground=False)
        self.assertEqual(len(when_bg), 3)
        self.assertIn((0, 0, 2560, 1400), when_bg)

        # Once Antigravity IS foreground, fading Alt+Tab overlays must NOT delay HUD reappearing,
        # while genuine higher-Z always-on-top windows (Chrome) still occlude.
        when_fg = app._filter_hud_occluders(occluders, target_z=3, target_is_foreground=True)
        self.assertEqual(when_fg, [(100, 100, 500, 500)])

        # Guardrail: responsive timers & settle bursts remain fast
        self.assertLessEqual(app._HUD_FOLLOW_INTERVAL_MS, 600)
        self.assertLessEqual(app._HUD_SWITCHEND_DELAY_MS, 40)
        self.assertTrue(all(0 < d <= 300 for d in app._HUD_SETTLE_DELAYS_MS))

        # Occluding HWND lookup tracks which covering window to watch during drag/hide
        entries = app._filter_hud_occluder_entries(
            [(0, (0, 0, 500, 500), "Chrome_WidgetWin_1", 9001), (1, (600, 600, 900, 900), "Notepad", 9002)],
            target_z=3,
            target_is_foreground=False,
        )
        self.assertEqual(app._find_occluding_hwnd((10, 10, 240, 60), entries), 9001)
        self.assertIsNone(app._find_occluding_hwnd((1000, 1000, 1230, 1050), entries))
        if os.name == "nt":
            self.assertIsNotNone(app._HUD_USER32)
            self.assertIsNotNone(app._HUD_DWMAPI)

    def test_hud_anchor_and_offset_settings_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_file = str(Path(tmp) / "settings.json")
            with mock.patch.object(app, "SETTINGS_FILE", settings_file), \
                 mock.patch.object(app, "_SETTINGS_CACHE", None), \
                 mock.patch.object(app, "ensure_dirs"):
                updated = app.update_settings({
                    "hud_anchor": "bottom-left",
                    "hud_offset_x": 42,
                    "hud_offset_y": 18,
                })
                self.assertEqual(updated["hud_anchor"], "bottom-left")
                self.assertEqual(updated["hud_offset_x"], 42)
                self.assertEqual(updated["hud_offset_y"], 18)

                invalid = app.update_settings({"hud_anchor": "center-middle", "hud_offset_x": False})
                self.assertEqual(invalid["hud_anchor"], app._DEFAULT_HUD_ANCHOR)
                self.assertEqual(invalid["hud_offset_x"], -1)

    def test_first_page_exposes_all_three_safety_modes(self):
        html = (REPO_ROOT / "static" / "index.html").read_text(encoding="utf-8")
        start = html.index('id="page-accounts"')
        end = html.index('id="page-analytics"')
        page1 = html[start:end]
        for marker in (
            'id="safety-mode-compact-pill"',
            'id="accounts-safety-bar"',
            'id="safety-mode-btn-off"',
            'id="safety-mode-btn-manual_active"',
            'id="safety-mode-btn-active_auto_5m"',
            "selectSafetyModeFromCard('off')",
            "selectSafetyModeFromCard('manual_active')",
            "selectSafetyModeFromCard('active_auto_5m')",
            "toggleSafetyModePicker()",
            "dismissSafetyModePicker()",
            "Risk ~0.5/10",
            "Risk ~1.0/10",
            "Risk ~1.5/10",
        ):
            self.assertIn(marker, page1, f"Page 1 (#page-accounts) must expose {marker}")

    def test_fetch_email_from_blob_supports_id_token_email(self):
        blob = json.dumps({
            "token": {"access_token": "ya29.opaque-token"},
            "auth_method": "consumer",
            "id_token_email": "modern@example.com",
        }).encode("utf-8")
        self.assertEqual(switcher.fetch_email_from_blob(blob), "modern@example.com")

    def test_official_agy_cli_usage_parsing_and_account_mismatch_guard(self):
        sample_json = json.dumps({
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.6712, "reset_time": "2026-12-20T01:13:00Z"},
                                {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.1045, "reset_time": "2026-12-13T17:54:00Z"},
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1.0},
                                {"id": "3p-5h", "window": "5h", "remaining_fraction": 1.0},
                            ],
                        },
                    ]
                },
            },
        })

        seen_envs = []

        def fake_run_match(cmd, **kwargs):
            seen_envs.append(kwargs.get("env") or {})
            if "login" in cmd:
                return mock.Mock(returncode=0, stdout="Signed in as active@example.com (Google OAuth).\n", stderr="")
            return mock.Mock(returncode=0, stdout=sample_json, stderr="")

        with mock.patch.object(switcher, "find_agy_exe", return_value=r"C:\agy\agy.exe"), \
             mock.patch.object(switcher.subprocess, "run", side_effect=fake_run_match):
            parsed = switcher.fetch_quota_via_agy_cli(expected_email="active@example.com")

        self.assertTrue(seen_envs and all(e.get("AGY_CLI_DISABLE_AUTO_UPDATE") == "true" for e in seen_envs))
        self.assertEqual(parsed["source"], "agy_cli")
        self.assertEqual(parsed["gemini"]["5h"]["remaining"], 10.45)
        self.assertEqual(parsed["gemini"]["weekly"]["remaining"], 67.12)
        self.assertEqual(parsed["claude"]["5h"]["remaining"], 100.0)

        # Account mismatch MUST be rejected so quota is never attributed to the wrong profile.
        with mock.patch.object(switcher, "find_agy_exe", return_value=r"C:\agy\agy.exe"), \
             mock.patch.object(switcher.subprocess, "run", side_effect=fake_run_match):
            mismatch = switcher.fetch_quota_via_agy_cli(expected_email="other@example.com")

        self.assertIn("error", mismatch)
        self.assertEqual(mismatch.get("cli_email"), "active@example.com")

    def test_failed_refresh_records_error_without_overwriting_disk_cache(self):
        email = "stale@example.com"
        prev_cache = switcher._QUOTA_CACHE.get(email)
        prev_err = switcher._QUOTA_ERRORS.get(email)
        try:
            switcher._QUOTA_CACHE[email] = {
                "gemini": {"5h": {"remaining": 74.0}},
                "cached_at": 1700000000.0,
            }
            switcher._QUOTA_ERRORS.pop(email, None)
            with mock.patch.object(switcher, "get_account_dir", return_value=r"C:\fake\stale"), \
                 mock.patch.object(switcher, "fetch_quota_summary", return_value={"error": "Session token expired"}), \
                 mock.patch.object(switcher, "save_quota_disk_cache") as m_save:
                res = switcher.fetch_active_quota(email, force_refresh=True)

            self.assertIn("expired", res[email]["error"].lower())
            m_save.assert_not_called()
            cached = switcher.get_cached_quotas([email], include_meta=False)
            self.assertEqual(cached[email]["gemini"]["5h"]["remaining"], 74.0)
            self.assertIn("expired", cached[email].get("refresh_error", "").lower())
        finally:
            if prev_cache is None:
                switcher._QUOTA_CACHE.pop(email, None)
            else:
                switcher._QUOTA_CACHE[email] = prev_cache
            if prev_err is None:
                switcher._QUOTA_ERRORS.pop(email, None)
            else:
                switcher._QUOTA_ERRORS[email] = prev_err

    def test_live_active_daemon_refresh_triggers_when_hud_visible_and_respects_safe_modes(self):
        with mock.patch.object(app, "_SETTINGS_CACHE", {"quota_polling_mode": "off", "enable_floating_hud": True}), \
             mock.patch.object(app, "get_active_email") as m_email:
            self.assertFalse(app._maybe_trigger_active_quota_refresh(reason="tick"))
            m_email.assert_not_called()

        with mock.patch.object(app, "_SETTINGS_CACHE", {"quota_polling_mode": "manual_active", "enable_floating_hud": True}), \
             mock.patch.object(app, "get_active_email") as m_email:
            self.assertFalse(app._maybe_trigger_active_quota_refresh(reason="tick"))
            m_email.assert_not_called()

        started = []

        class DummyThread:
            def __init__(self, target=None, daemon=None, name=None):
                self._target = target

            def start(self):
                started.append(self._target)

        email = "hud_live@example.com"
        app._LAST_ACTIVE_QUOTA_ATTEMPT.pop(email, None)
        switcher._QUOTA_CACHE_TIME[email] = time.time() - 120.0
        try:
            with mock.patch.object(app, "_SETTINGS_CACHE", {"quota_polling_mode": "active_auto_5m", "enable_floating_hud": True}), \
                 mock.patch.object(app, "_UI_SSE_CLIENTS", set()), \
                 mock.patch.object(app, "_HUD_VISIBLE_FLAG", True), \
                 mock.patch.object(app, "_IS_REFRESHING_BG", False), \
                 mock.patch.object(app, "get_active_email", return_value=email), \
                 mock.patch.object(app, "is_ai_generating", return_value=False), \
                 mock.patch.object(app.threading, "Thread", DummyThread):
                triggered = app._maybe_trigger_active_quota_refresh(reason="tick")
            self.assertTrue(triggered)
            self.assertEqual(len(started), 1)
        finally:
            app._IS_REFRESHING_BG = False
            app._LAST_ACTIVE_QUOTA_ATTEMPT.pop(email, None)
            switcher._QUOTA_CACHE_TIME.pop(email, None)

    def test_recompute_cached_reset_deltas_auto_resets_elapsed_5h_and_weekly_cycles(self):
        from datetime import datetime, timedelta, timezone

        now_utc = datetime.now(timezone.utc)
        past_ts = (now_utc - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
        future_ts = (now_utc + timedelta(days=3, hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")

        payload = {
            "standby_5h@example.com": {
                "gemini": {
                    "5h": {"remaining": 1.58, "resetTime": past_ts, "resetDelta": "2m", "resetLocalTime": "Today, 10:00 AM"},
                    "weekly": {"remaining": 35.32, "resetTime": future_ts, "resetDelta": "old", "resetLocalTime": "old"},
                },
                "claude": {
                    "5h": {"remaining": 20.0, "resetTime": future_ts, "resetDelta": "old", "resetLocalTime": "old"},
                    "weekly": {"remaining": 10.0, "resetTime": past_ts, "resetDelta": "1m", "resetLocalTime": "Today, 10:00 AM"},
                },
            }
        }

        res = switcher.recompute_cached_reset_deltas(payload)
        gem = res["standby_5h@example.com"]["gemini"]
        cla = res["standby_5h@example.com"]["claude"]

        # Elapsed 5h cycle auto-resets to 100% Ready while future weekly stays intact.
        self.assertEqual(gem["5h"]["remaining"], 100.0)
        self.assertEqual(gem["5h"]["resetDelta"], "Ready")
        self.assertEqual(gem["5h"]["resetLocalTime"], "")
        self.assertTrue(gem["5h"]["autoReset"])
        self.assertEqual(gem["weekly"]["remaining"], 35.32)
        self.assertNotEqual(gem["weekly"]["resetDelta"], "Ready")

        # Elapsed weekly cycle auto-resets both weekly and its 5h window to 100% Ready.
        self.assertEqual(cla["weekly"]["remaining"], 100.0)
        self.assertEqual(cla["weekly"]["resetDelta"], "Ready")
        self.assertEqual(cla["weekly"]["resetLocalTime"], "")
        self.assertTrue(cla["weekly"]["autoReset"])
        self.assertEqual(cla["5h"]["remaining"], 100.0)
        self.assertEqual(cla["5h"]["resetDelta"], "Ready")
        self.assertEqual(cla["5h"]["resetLocalTime"], "")
        self.assertTrue(cla["5h"]["autoReset"])

    def test_opencode_usage_refresh_invalidates_cached_status_and_sets_no_store(self):
        import io
        handler = object.__new__(app.LocalApiHandler)
        handler.path = "/api/opencode/usage?refresh=1"
        handler.headers = {"Origin": "http://127.0.0.1:28795"}
        handler.wfile = io.BytesIO()
        sent_headers = []
        handler.send_response = mock.MagicMock()
        handler.send_header = lambda k, v: sent_headers.append((k, v))
        handler.end_headers = mock.MagicMock()

        with mock.patch.object(app, "_opencode_enabled", return_value=True), \
             mock.patch.object(app, "_opencode_go_usage", return_value={"available": True, "fetched_at": "2026-12-16T19:50:00"}) as m_usage, \
             mock.patch.object(app, "broadcast_status_event") as m_bcast, \
             mock.patch.object(app.LocalApiHandler, "cached_status", {"stale": True}):
            handler.do_GET()
            self.assertIsNone(app.LocalApiHandler.cached_status)

        m_usage.assert_called_once_with(force_refresh=True, allow_network=True)
        m_bcast.assert_called_once()
        self.assertIn(("Cache-Control", "no-store"), sent_headers)


if __name__ == "__main__":
    unittest.main()
