"""Unit tests for AntigravityAsarWatchdog, safe staged patching, and clean Antigravity relaunch."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import app
import switcher

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestAntigravityAsarWatchdog(unittest.TestCase):
    """Verify AntigravityAsarWatchdog fallback resolution, updater/settle guards, and stage-and-swap flow."""

    def _make_watchdog(self, tmp_path: Path, settle_delay_sec: float = 0.0):
        wd = app.AntigravityAsarWatchdog(check_interval_sec=3.0, settle_delay_sec=settle_delay_sec)
        wd.asar_path = str(tmp_path / "app.asar")
        wd.patch_script = str(tmp_path / "install" / "auto_patch_antigravity.js")
        return wd

    def test_resolve_patch_script_fallback_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = self._make_watchdog(root)

            install_script = Path(wd.patch_script)
            meipass_dir = root / "meipass"
            meipass_script = meipass_dir / "scripts" / "auto_patch_antigravity.js"
            exe_dir = root / "exe_dir"
            exe_file = exe_dir / "AntigravityControlCenter.exe"
            internal_script = exe_dir / "_internal" / "scripts" / "auto_patch_antigravity.js"
            source_app_file = root / "source" / "app.py"
            source_script = root / "source" / "scripts" / "auto_patch_antigravity.js"

            for p in (install_script, meipass_script, internal_script, source_script):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("// stub", encoding="utf-8")

            with mock.patch.object(sys, "_MEIPASS", str(meipass_dir), create=True), \
                 mock.patch.object(sys, "executable", str(exe_file)), \
                 mock.patch.object(app, "__file__", str(source_app_file)):
                self.assertEqual(wd._resolve_patch_script(), str(install_script))

                install_script.unlink()
                self.assertEqual(wd._resolve_patch_script(), str(meipass_script))

                meipass_script.unlink()
                self.assertEqual(wd._resolve_patch_script(), str(internal_script))

                internal_script.unlink()
                self.assertEqual(wd._resolve_patch_script(), str(source_script))

                source_script.unlink()
                self.assertIsNone(wd._resolve_patch_script())

    def test_missing_script_logs_once_and_resets_when_restored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = self._make_watchdog(root)
            Path(wd.asar_path).write_bytes(b"asar")

            fake_exe = root / "empty_exe" / "AntigravityControlCenter.exe"
            fake_app_file = root / "empty_src" / "app.py"

            with mock.patch.object(sys, "_MEIPASS", None, create=True), \
                 mock.patch.object(sys, "executable", str(fake_exe)), \
                 mock.patch.object(app, "__file__", str(fake_app_file)), \
                 mock.patch.object(wd, "_resolve_node_exe", return_value="node"), \
                 mock.patch.object(wd, "_is_antigravity_updater_running", return_value=False), \
                 mock.patch.object(wd, "_get_antigravity_uptime_sec", return_value=None), \
                 mock.patch.object(app, "log_msg") as mock_log, \
                 mock.patch("app.subprocess.run") as mock_run:
                wd.check_and_patch()
                wd.check_and_patch()
                wd.check_and_patch()

                missing_msg = "[AsarWatchdog] Patch script not found in install dir or bundled fallback; skipping patch."
                missing_calls = [c for c in mock_log.call_args_list if c.args[0] == missing_msg]
                self.assertEqual(len(missing_calls), 1)
                self.assertTrue(wd._missing_script_logged)
                mock_run.assert_not_called()

                # Restore script and verify flag resets and patcher runs
                install_script = Path(wd.patch_script)
                install_script.parent.mkdir(parents=True, exist_ok=True)
                install_script.write_text("// restored", encoding="utf-8")

                mock_run.return_value = mock.Mock(
                    returncode=0,
                    stdout="[AutoPatcher] Already patched. Nothing to do.\n",
                    stderr="",
                )
                wd.check_and_patch()
                self.assertFalse(wd._missing_script_logged)
                mock_run.assert_called_once()

                # Removing script again should log once more
                install_script.unlink()
                wd.check_and_patch()
                wd.check_and_patch()
                missing_calls = [c for c in mock_log.call_args_list if c.args[0] == missing_msg]
                self.assertEqual(len(missing_calls), 2)

    def test_resolve_node_exe_prefers_which_and_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = self._make_watchdog(root)
            pf_node = os.path.expandvars(r"%ProgramFiles%\nodejs\node.exe")

            with mock.patch("app.shutil.which", return_value=r"C:\custom\node.exe"):
                self.assertEqual(wd._resolve_node_exe(), r"C:\custom\node.exe")

            with mock.patch("app.shutil.which", return_value=None), \
                 mock.patch("app.os.path.isfile", side_effect=lambda p: p == pf_node):
                self.assertEqual(wd._resolve_node_exe(), pf_node)

            with mock.patch("app.shutil.which", return_value=None), \
                 mock.patch("app.os.path.isfile", return_value=False):
                self.assertIsNone(wd._resolve_node_exe())

    def test_missing_node_logs_once_and_resets_when_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = self._make_watchdog(root)
            Path(wd.asar_path).write_bytes(b"asar")
            script_file = Path(wd.patch_script)
            script_file.parent.mkdir(parents=True, exist_ok=True)
            script_file.write_text("// patcher", encoding="utf-8")

            node_path = [None]
            with mock.patch.object(wd, "_resolve_node_exe", side_effect=lambda: node_path[0]), \
                 mock.patch.object(wd, "_is_antigravity_updater_running", return_value=False), \
                 mock.patch.object(wd, "_get_antigravity_uptime_sec", return_value=None), \
                 mock.patch.object(app, "log_msg") as mock_log, \
                 mock.patch("app.subprocess.run") as mock_run:
                wd.check_and_patch()
                wd.check_and_patch()
                wd.check_and_patch()

                missing_msg = "[AsarWatchdog] Node.js executable not found on PATH or standard install locations; skipping patch."
                missing_calls = [c for c in mock_log.call_args_list if c.args[0] == missing_msg]
                self.assertEqual(len(missing_calls), 1)
                self.assertTrue(wd._missing_node_logged)
                self.assertIsNone(wd.last_asar_mtime)
                mock_run.assert_not_called()

                node_path[0] = r"C:\Program Files\nodejs\node.exe"
                mock_run.return_value = mock.Mock(
                    returncode=0,
                    stdout="[AutoPatcher] Already patched. Nothing to do.\n",
                    stderr="",
                )
                wd.check_and_patch()

                self.assertFalse(wd._missing_node_logged)
                mock_run.assert_called_once()
                self.assertEqual(
                    mock_run.call_args.args[0],
                    [r"C:\Program Files\nodejs\node.exe", str(script_file)],
                )

    def test_official_updater_running_defers_patch_and_logs_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = self._make_watchdog(root)
            Path(wd.asar_path).write_bytes(b"asar-updating")
            script_file = Path(wd.patch_script)
            script_file.parent.mkdir(parents=True, exist_ok=True)
            script_file.write_text("// patcher", encoding="utf-8")

            updater_active = [True]
            with mock.patch.object(wd, "_resolve_node_exe", return_value="node"), \
                 mock.patch.object(wd, "_is_antigravity_updater_running", side_effect=lambda: updater_active[0]), \
                 mock.patch.object(wd, "_get_antigravity_uptime_sec", return_value=None), \
                 mock.patch.object(app, "log_msg") as mock_log, \
                 mock.patch("app.subprocess.run") as mock_run:
                wd.check_and_patch()
                wd.check_and_patch()

                defer_msg = "[AsarWatchdog] Official Antigravity installer is running; deferring patch until install completes."
                defer_calls = [c for c in mock_log.call_args_list if c.args[0] == defer_msg]
                self.assertEqual(len(defer_calls), 1)
                mock_run.assert_not_called()

                # Once official installer exits, patching proceeds normally
                updater_active[0] = False
                mock_run.return_value = mock.Mock(
                    returncode=0,
                    stdout="[AutoPatcher] Successfully patched Antigravity app.asar!\n",
                    stderr="",
                )
                wd.check_and_patch()
                self.assertFalse(wd._updater_deferred_logged)
                mock_run.assert_called_once()

    def test_post_update_settle_debounce_waits_for_file_stability(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = self._make_watchdog(root, settle_delay_sec=5.0)
            asar_file = Path(wd.asar_path)
            asar_file.write_bytes(b"asar-new")
            script_file = Path(wd.patch_script)
            script_file.parent.mkdir(parents=True, exist_ok=True)
            script_file.write_text("// patcher", encoding="utf-8")

            file_mtime = os.path.getmtime(wd.asar_path)
            wd.last_asar_mtime = file_mtime - 120.0
            current_time = [file_mtime + 1.0]  # Only 1s after write (< 5s settle delay)

            with mock.patch.object(wd, "_resolve_node_exe", return_value="node"), \
                 mock.patch.object(wd, "_is_antigravity_updater_running", return_value=False), \
                 mock.patch.object(wd, "_get_antigravity_uptime_sec", return_value=None), \
                 mock.patch("app.time.time", side_effect=lambda: current_time[0]), \
                 mock.patch.object(app, "log_msg"), \
                 mock.patch("app.subprocess.run") as mock_run:
                # Tick 1 (1s old): must defer
                wd.check_and_patch()
                mock_run.assert_not_called()

                # Tick 2 (3s old): still within 5s settle delay -> defer
                current_time[0] = file_mtime + 3.0
                wd.check_and_patch()
                mock_run.assert_not_called()

                # Tick 3 (6s old): settled -> runs patcher
                current_time[0] = file_mtime + 6.0
                mock_run.return_value = mock.Mock(
                    returncode=0,
                    stdout="[AutoPatcher] Successfully patched Antigravity app.asar!\n",
                    stderr="",
                )
                wd.check_and_patch()
                mock_run.assert_called_once()

    def test_initial_stage_patch_while_running_updates_mtime_and_notifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = self._make_watchdog(root)
            asar_file = Path(wd.asar_path)
            asar_file.write_bytes(b"asar")
            script_file = Path(wd.patch_script)
            script_file.parent.mkdir(parents=True, exist_ok=True)
            script_file.write_text("// patcher", encoding="utf-8")

            expected_mtime = os.path.getmtime(wd.asar_path)
            app.set_patch_state(restart_needed=False, patched_at=0.0, auto_restarted=False, reason="", staged_pending=False)

            with mock.patch.object(wd, "_resolve_node_exe", return_value="node"), \
                 mock.patch.object(wd, "_is_antigravity_updater_running", return_value=False), \
                 mock.patch.object(wd, "_get_antigravity_uptime_sec", return_value=25.0), \
                 mock.patch.object(app, "is_ai_generating", return_value=False), \
                 mock.patch.object(app, "broadcast_status_event"), \
                 mock.patch.object(app, "log_msg") as mock_log, \
                 mock.patch.object(wd, "_notify_restart_needed") as mock_notify, \
                 mock.patch("app.subprocess.run") as mock_run:
                mock_run.return_value = mock.Mock(
                    returncode=0,
                    stdout="[AutoPatcher] Applying patch...\n[AutoPatcher] Successfully staged patched Antigravity app.asar!\n",
                    stderr="",
                )

                wd.check_and_patch()

                mock_run.assert_called_once()
                # Must pass --stage when Antigravity is running (never overwrite live app.asar)
                self.assertEqual(mock_run.call_args.args[0], ["node", str(script_file), "--stage"])
                self.assertEqual(wd.last_asar_mtime, expected_mtime)
                self.assertTrue(wd._staged_pending)
                self.assertTrue(app.get_patch_state()["staged_pending"])
                mock_notify.assert_called_once()
                self.assertTrue(
                    any("[AsarWatchdog] Initial asar check:" in c.args[0] for c in mock_log.call_args_list)
                )

                # Unchanged mtime on next tick should not invoke subprocess again while running
                wd.check_and_patch()
                mock_run.assert_called_once()

    def test_failed_patch_preserves_mtime_respects_cooldown_and_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = self._make_watchdog(root)
            asar_file = Path(wd.asar_path)
            asar_file.write_bytes(b"asar")
            script_file = Path(wd.patch_script)
            script_file.parent.mkdir(parents=True, exist_ok=True)
            script_file.write_text("// patcher", encoding="utf-8")

            expected_mtime = os.path.getmtime(wd.asar_path)
            current_time = [1000.0]

            with mock.patch.object(wd, "_resolve_node_exe", return_value="node"), \
                 mock.patch.object(wd, "_is_antigravity_updater_running", return_value=False), \
                 mock.patch.object(wd, "_get_antigravity_uptime_sec", return_value=25.0), \
                 mock.patch.object(app, "is_ai_generating", return_value=False), \
                 mock.patch.object(app, "broadcast_status_event"), \
                 mock.patch.object(app, "log_msg") as mock_log, \
                 mock.patch.object(wd, "_notify_restart_needed") as mock_notify, \
                 mock.patch("app.time.time", side_effect=lambda: current_time[0]), \
                 mock.patch("app.subprocess.run") as mock_run:
                # 1. First attempt fails (e.g., locked app.asar)
                mock_run.return_value = mock.Mock(
                    returncode=1,
                    stdout="",
                    stderr="[AutoPatcher] Patching failed: EBUSY: resource busy or locked\n",
                )
                wd.check_and_patch()

                self.assertEqual(mock_run.call_count, 1)
                self.assertIsNone(wd.last_asar_mtime)
                mock_notify.assert_not_called()
                self.assertTrue(
                    any(
                        "[AsarWatchdog] Patch script error (1): [AutoPatcher] Patching failed: EBUSY: resource busy or locked"
                        in c.args[0]
                        for c in mock_log.call_args_list
                    )
                )

                # 2. Within 15s cooldown: skipped
                current_time[0] = 1010.0
                wd.check_and_patch()
                self.assertEqual(mock_run.call_count, 1)

                # 3. After 15s cooldown: retries and succeeds
                current_time[0] = 1016.0
                mock_run.return_value = mock.Mock(
                    returncode=0,
                    stdout="[AutoPatcher] Successfully staged patched Antigravity app.asar!\n",
                    stderr="",
                )
                wd.check_and_patch()

                self.assertEqual(mock_run.call_count, 2)
                self.assertEqual(wd.last_asar_mtime, expected_mtime)
                mock_notify.assert_called_once()

    def test_post_update_auto_restarts_stages_then_swaps_while_stopped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = self._make_watchdog(root, settle_delay_sec=0.0)
            asar_file = Path(wd.asar_path)
            asar_file.write_bytes(b"asar-v2")
            script_file = Path(wd.patch_script)
            script_file.parent.mkdir(parents=True, exist_ok=True)
            script_file.write_text("// patcher", encoding="utf-8")

            wd.last_asar_mtime = os.path.getmtime(wd.asar_path) - 60.0
            app.set_patch_state(restart_needed=False, patched_at=0.0, auto_restarted=False, reason="", staged_pending=False)

            antigravity_running = [True]
            events = []

            def fake_uptime():
                return 20.0 if antigravity_running[0] else None

            def fake_run(cmd, **kwargs):
                events.append(("run", list(cmd), antigravity_running[0]))
                if "--stage" in cmd:
                    return mock.Mock(
                        returncode=0,
                        stdout="[AutoPatcher] Successfully staged patched Antigravity app.asar!\n",
                        stderr="",
                    )
                if "--apply-staged" in cmd:
                    # Must ONLY ever run while Antigravity is stopped!
                    self.assertFalse(antigravity_running[0], "--apply-staged must run while stopped")
                    return mock.Mock(
                        returncode=0,
                        stdout="[AutoPatcher] Successfully patched Antigravity app.asar!\n",
                        stderr="",
                    )
                raise AssertionError(f"Unexpected cmd: {cmd}")

            def fake_restart(before_relaunch=None):
                events.append(("stop",))
                antigravity_running[0] = False
                if before_relaunch is not None:
                    before_relaunch()
                events.append(("launch",))
                antigravity_running[0] = True
                return True

            with mock.patch.object(wd, "_resolve_node_exe", return_value="node"), \
                 mock.patch.object(wd, "_is_antigravity_updater_running", return_value=False), \
                 mock.patch.object(wd, "_get_antigravity_uptime_sec", side_effect=fake_uptime), \
                 mock.patch.object(app, "get_setting", return_value=True), \
                 mock.patch.object(app, "is_ai_generating", return_value=False), \
                 mock.patch.object(app, "restart_antigravity", side_effect=fake_restart) as mock_restart, \
                 mock.patch.object(app, "broadcast_status_event"), \
                 mock.patch.object(app, "log_msg"), \
                 mock.patch.object(wd, "_notify_restart_needed") as mock_notify, \
                 mock.patch("app.subprocess.run", side_effect=fake_run):
                wd.check_and_patch()

                mock_restart.assert_called_once()
                self.assertIsNotNone(mock_restart.call_args.kwargs.get("before_relaunch"))
                mock_notify.assert_called_once()
                state = app.get_patch_state()
                self.assertFalse(state["restart_needed"])
                self.assertFalse(state["staged_pending"])
                self.assertTrue(state["auto_restarted"])
                self.assertFalse(wd._staged_pending)

                # Verify exact sequence: --stage (while running) -> stop -> --apply-staged (while stopped) -> launch
                self.assertEqual(
                    events,
                    [
                        ("run", ["node", str(script_file), "--stage"], True),
                        ("stop",),
                        ("run", ["node", str(script_file), "--apply-staged"], False),
                        ("launch",),
                    ],
                )

    def test_post_update_skips_auto_restart_when_ai_busy_or_session_old_or_disabled(self):
        cases = [
            # (auto_enabled, uptime, ai_busy, expected_reason)
            (True, 15.0, True, "ai_busy"),
            (True, 600.0, False, "session_active"),
            (False, 15.0, False, "manual"),
        ]
        for auto_enabled, uptime, ai_busy, expected_reason in cases:
            with self.subTest(expected_reason=expected_reason):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    wd = self._make_watchdog(root, settle_delay_sec=0.0)
                    asar_file = Path(wd.asar_path)
                    asar_file.write_bytes(b"asar-v3")
                    script_file = Path(wd.patch_script)
                    script_file.parent.mkdir(parents=True, exist_ok=True)
                    script_file.write_text("// patcher", encoding="utf-8")

                    wd.last_asar_mtime = os.path.getmtime(wd.asar_path) - 60.0
                    app.set_patch_state(restart_needed=False, patched_at=0.0, auto_restarted=False, reason="", staged_pending=False)

                    with mock.patch.object(wd, "_resolve_node_exe", return_value="node"), \
                         mock.patch.object(wd, "_is_antigravity_updater_running", return_value=False), \
                         mock.patch.object(wd, "_get_antigravity_uptime_sec", return_value=uptime), \
                         mock.patch.object(app, "get_setting", return_value=auto_enabled), \
                         mock.patch.object(app, "is_ai_generating", return_value=ai_busy), \
                         mock.patch.object(app, "restart_antigravity", return_value=True) as mock_restart, \
                         mock.patch.object(app, "broadcast_status_event"), \
                         mock.patch.object(app, "log_msg"), \
                         mock.patch.object(wd, "_notify_restart_needed") as mock_notify, \
                         mock.patch("app.subprocess.run") as mock_run:
                        mock_run.return_value = mock.Mock(
                            returncode=0,
                            stdout="[AutoPatcher] Successfully staged patched Antigravity app.asar!\n",
                            stderr="",
                        )
                        wd.check_and_patch()

                        mock_restart.assert_not_called()
                        mock_notify.assert_called_once()
                        state = app.get_patch_state()
                        self.assertTrue(state["restart_needed"])
                        self.assertTrue(state["staged_pending"])
                        self.assertTrue(wd._staged_pending)
                        self.assertEqual(state["reason"], expected_reason)

    def test_pending_staged_patch_auto_applies_when_antigravity_closes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = self._make_watchdog(root, settle_delay_sec=0.0)
            asar_file = Path(wd.asar_path)
            asar_file.write_bytes(b"asar-v4")
            script_file = Path(wd.patch_script)
            script_file.parent.mkdir(parents=True, exist_ok=True)
            script_file.write_text("// patcher", encoding="utf-8")

            wd.last_asar_mtime = os.path.getmtime(wd.asar_path)
            wd._staged_pending = True
            app.set_patch_state(restart_needed=True, patched_at=1000.0, auto_restarted=False, reason="manual", staged_pending=True)

            with mock.patch.object(wd, "_resolve_node_exe", return_value="node"), \
                 mock.patch.object(wd, "_is_antigravity_updater_running", return_value=False), \
                 mock.patch.object(wd, "_get_antigravity_uptime_sec", return_value=None), \
                 mock.patch.object(app, "broadcast_status_event") as mock_broadcast, \
                 mock.patch.object(app, "log_msg"), \
                 mock.patch("app.subprocess.run") as mock_run:
                mock_run.return_value = mock.Mock(
                    returncode=0,
                    stdout="[AutoPatcher] Successfully patched Antigravity app.asar!\n",
                    stderr="",
                )
                wd.check_and_patch()

                mock_run.assert_called_once()
                self.assertEqual(mock_run.call_args.args[0], ["node", str(script_file), "--apply-staged"])
                self.assertFalse(wd._staged_pending)
                self.assertFalse(app.get_patch_state()["restart_needed"])
                self.assertFalse(app.get_patch_state()["staged_pending"])
                mock_broadcast.assert_called_once()

    def test_restart_banner_auto_clears_after_manual_antigravity_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = self._make_watchdog(root)
            asar_file = Path(wd.asar_path)
            asar_file.write_bytes(b"asar")
            script_file = Path(wd.patch_script)
            script_file.parent.mkdir(parents=True, exist_ok=True)
            script_file.write_text("// patcher", encoding="utf-8")

            wd.last_asar_mtime = os.path.getmtime(wd.asar_path)
            wd._staged_pending = False
            app.set_patch_state(restart_needed=True, patched_at=1000.0, auto_restarted=False, reason="manual", staged_pending=False)

            with mock.patch.object(wd, "_resolve_node_exe", return_value="node"), \
                 mock.patch.object(wd, "_is_antigravity_updater_running", return_value=False), \
                 mock.patch("app.time.time", return_value=1020.0), \
                 mock.patch.object(wd, "_get_antigravity_uptime_sec", return_value=5.0), \
                 mock.patch.object(app, "broadcast_status_event") as mock_broadcast:
                # Started at 1020 - 5 = 1015 > patched_at (1000) -> should clear banner
                wd.check_and_patch()
                self.assertFalse(app.get_patch_state()["restart_needed"])
                mock_broadcast.assert_called_once()

    def test_settings_persistence_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.json"
            with mock.patch.object(app, "SETTINGS_FILE", str(settings_path)), \
                 mock.patch.object(app, "_SETTINGS_CACHE", None), \
                 mock.patch.object(app, "ensure_dirs"):
                self.assertTrue(app.get_setting("auto_restart_antigravity_on_patch"))
                app.update_settings({"auto_restart_antigravity_on_patch": False})
                self.assertFalse(app.get_setting("auto_restart_antigravity_on_patch"))

                # Clear cache and reload from disk
                app._SETTINGS_CACHE = None
                self.assertFalse(app.get_setting("auto_restart_antigravity_on_patch"))


class TestSwitcherSafeRestart(unittest.TestCase):
    """Verify clean PyInstaller-free relaunch environment, safe stop order, and updater guards."""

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

    def test_restart_antigravity_strict_order_and_guards(self):
        events = []

        def fake_stop(timeout_sec=6.0):
            events.append("stop")
            return True

        def fake_clear():
            events.append("clear")
            return 1

        def fake_swap():
            events.append("swap")

        def fake_launch(exe_path=None):
            events.append(("launch", exe_path))
            return True

        with mock.patch.object(switcher, "is_antigravity_updater_running", return_value=False), \
             mock.patch.object(switcher, "find_antigravity_exe", return_value=r"C:\Programs\Antigravity\Antigravity.exe"), \
             mock.patch.object(switcher, "stop_antigravity", side_effect=fake_stop), \
             mock.patch.object(switcher, "clear_session_cache", side_effect=fake_clear), \
             mock.patch.object(switcher, "launch_antigravity", side_effect=fake_launch):
            ok = switcher.restart_antigravity(before_relaunch=fake_swap)

        self.assertTrue(ok)
        self.assertEqual(events, ["stop", "clear", "swap", ("launch", r"C:\Programs\Antigravity\Antigravity.exe")])

        # When stop_antigravity returns False (process didn't exit), before_relaunch MUST NOT run
        events.clear()
        with mock.patch.object(switcher, "is_antigravity_updater_running", return_value=False), \
             mock.patch.object(switcher, "find_antigravity_exe", return_value=r"C:\Programs\Antigravity\Antigravity.exe"), \
             mock.patch.object(switcher, "stop_antigravity", return_value=False), \
             mock.patch.object(switcher, "clear_session_cache", side_effect=fake_clear), \
             mock.patch.object(switcher, "launch_antigravity", side_effect=fake_launch):
            ok = switcher.restart_antigravity(before_relaunch=fake_swap)
        self.assertTrue(ok)
        self.assertNotIn("swap", events)

        # When official updater is running, abort immediately without stopping or launching
        with mock.patch.object(switcher, "is_antigravity_updater_running", return_value=True), \
             mock.patch.object(switcher, "stop_antigravity") as m_stop, \
             mock.patch.object(switcher, "launch_antigravity") as m_launch:
            self.assertFalse(switcher.restart_antigravity(before_relaunch=fake_swap))
            m_stop.assert_not_called()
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


class TestAutoPatcherJsGuardrails(unittest.TestCase):
    """Verify JS syntax, unpacked preservation, and safe staging/refusal behavior in temp dirs."""

    def _node_exe(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not available on PATH")
        return node

    def test_js_scripts_pass_syntax_check(self):
        node = self._node_exe()
        for rel in ("scripts/auto_patch_antigravity.js", "scripts/antigravity-drag-daemon.js"):
            res = subprocess.run(
                [node, "--check", str(REPO_ROOT / rel)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, f"{rel} failed node --check: {res.stderr}")

    def test_collect_unpacked_specs_preserves_icon_and_mcp_dir(self):
        node = self._node_exe()
        script = str(REPO_ROOT / "scripts" / "auto_patch_antigravity.js")
        js = r"""
const fs = require('fs');
const os = require('os');
const path = require('path');
const patcher = require(process.argv[1]);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'ag_spec_'));
try {
  const unpackedDir = path.join(tmp, 'app.asar.unpacked');
  fs.mkdirSync(path.join(unpackedDir, 'node_modules', 'chrome-devtools-mcp'), { recursive: true });
  fs.writeFileSync(path.join(unpackedDir, 'icon.ico'), 'ico');
  fs.writeFileSync(path.join(unpackedDir, 'node_modules', 'chrome-devtools-mcp', 'a.js'), 'x');
  const header = {
    files: {
      'icon.ico': { size: 3, offset: '0' }, // lost unpacked flag in earlier patch
      'dist': { files: { 'preload.js': { size: 10, offset: '3' } } },
      'node_modules': {
        files: {
          'chrome-devtools-mcp': {
            files: { 'a.js': { size: 1, unpacked: true } }
          },
          'other-pkg': {
            files: { 'b.js': { size: 1, offset: '13' } }
          }
        }
      }
    }
  };
  const specs = patcher.collectUnpackedSpecs(header, { unpackedPath: unpackedDir });
  console.log(JSON.stringify(specs));
} finally {
  fs.rmSync(tmp, { recursive: true, force: true });
}
"""
        res = subprocess.run([node, "-e", js, script], capture_output=True, text=True, timeout=15)
        self.assertEqual(res.returncode, 0, res.stderr)
        specs = json.loads(res.stdout.strip())
        self.assertIn("node_modules/chrome-devtools-mcp", specs["dirs"])
        self.assertIn("icon.ico", specs["standaloneFiles"])
        self.assertNotIn("node_modules", specs["dirs"])

    def test_apply_staged_refuses_stale_stage_and_cleans_it(self):
        node = self._node_exe()
        script = str(REPO_ROOT / "scripts" / "auto_patch_antigravity.js")
        js = r"""
const fs = require('fs');
const os = require('os');
const path = require('path');
const patcher = require(process.argv[1]);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'ag_stale_'));
try {
  const asarPath = path.join(tmp, 'app.asar');
  const stageDir = path.join(tmp, 'stage');
  fs.mkdirSync(stageDir, { recursive: true });
  fs.writeFileSync(asarPath, Buffer.alloc(2048, 0x41));
  fs.writeFileSync(path.join(stageDir, 'app.asar.staged'), Buffer.alloc(2048, 0x42));
  // Deliberately mismatched sourceSize so stage is stale
  fs.writeFileSync(path.join(stageDir, 'stage_meta.json'), JSON.stringify({
    sourceMtimeMs: 12345,
    sourceSize: 999999,
    createdAt: Date.now()
  }));
  // On Windows Antigravity.exe may be running, so either refusal reason must leave app.asar untouched
  const before = fs.readFileSync(asarPath);
  const ok = patcher.applyStagedPatch({ asarPath, stageDir, lockPath: path.join(tmp, 'lock') });
  const after = fs.readFileSync(asarPath);
  console.log(JSON.stringify({ ok, untouched: before.equals(after) }));
} finally {
  fs.rmSync(tmp, { recursive: true, force: true });
}
"""
        res = subprocess.run([node, "-e", js, script], capture_output=True, text=True, timeout=15)
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertFalse(data["ok"])
        self.assertTrue(data["untouched"])


if __name__ == "__main__":
    unittest.main()
