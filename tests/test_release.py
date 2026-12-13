"""Automated release, updater security, installer parity, and privacy guardrail tests."""

import hashlib
import io
import re
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import app
import updater
import version

REPO_ROOT = Path(__file__).resolve().parent.parent
ISS_PATH = REPO_ROOT / "installer" / "AntigravityControlCenter.iss"
EXPECTED_APP_ID = "{{6E3A9B14-7C2D-4F8A-9B51-2D8E4C7A1F03}}"


class _FakeHTTPResponse:
    def __init__(self, data: bytes, headers=None):
        self._stream = io.BytesIO(data)
        self.headers = headers or {"Content-Length": str(len(data))}

    def read(self, n=-1):
        return self._stream.read(n)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestVersionMetadata(unittest.TestCase):
    def test_app_version_valid_semver(self):
        self.assertRegex(version.APP_VERSION, r"^\d+\.\d+\.\d+$")
        parsed = updater.parse_version(version.APP_VERSION)
        self.assertEqual(len(parsed), 3)

    def test_github_repo_format(self):
        self.assertRegex(version.GITHUB_REPO, r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
        self.assertEqual(version.GITHUB_REPO, "3bdyna/Antigravity-Control-Center")


class TestUpdaterSecurityAndLogic(unittest.TestCase):
    def test_semver_comparisons(self):
        self.assertEqual(updater.parse_version("1.4.0"), (1, 4, 0))
        self.assertEqual(updater.parse_version("v1.10.2"), (1, 10, 2))
        self.assertTrue(updater.is_newer_version("1.4.1", "1.4.0"))
        self.assertTrue(updater.is_newer_version("1.10.0", "1.9.9"))
        self.assertTrue(updater.is_newer_version("v2.0.0", "1.99.99"))
        self.assertFalse(updater.is_newer_version("1.4.0", "1.4.0"))
        self.assertFalse(updater.is_newer_version("1.3.9", "1.4.0"))
        with self.assertRaises(ValueError):
            updater.parse_version("1.4")
        with self.assertRaises(ValueError):
            updater.parse_version("not-a-version")

    def test_trusted_hosts_and_https_redirect_enforcement(self):
        # Allowed HTTPS GitHub hosts
        for host in updater.TRUSTED_DOWNLOAD_HOSTS:
            url = f"https://{host}/releases/download/v1.4.0/file.exe"
            self.assertEqual(updater.validate_trusted_https_url(url), url)

        # Blocked HTTP downgrade
        with self.assertRaises(ValueError):
            updater.validate_trusted_https_url("http://github.com/3bdyna/Antigravity-Control-Center")

        # Blocked untrusted host
        with self.assertRaises(ValueError):
            updater.validate_trusted_https_url("https://evil.example.com/AntigravityControlCenter-Setup-1.4.1.exe")

        # Blocked credentialed URL
        with self.assertRaises(ValueError):
            updater.validate_trusted_https_url("https://user:pass@github.com/repo")

        # Redirect handler must reject untrusted or HTTP redirect targets
        handler = updater.TrustedHTTPSRedirectHandler()
        orig_req = urllib.request.Request("https://github.com/3bdyna/Antigravity-Control-Center/releases/download/v1.4.1/setup.exe")

        with self.assertRaises(ValueError):
            handler.redirect_request(orig_req, None, 302, "Found", {}, "https://evil.example.com/payload.exe")

        with self.assertRaises(ValueError):
            handler.redirect_request(orig_req, None, 302, "Found", {}, "http://objects.githubusercontent.com/payload.exe")

        allowed = handler.redirect_request(
            orig_req,
            None,
            302,
            "Found",
            {},
            "https://objects.githubusercontent.com/github-production-release-asset/payload.exe",
        )
        self.assertIsNotNone(allowed)
        self.assertTrue(allowed.full_url.startswith("https://objects.githubusercontent.com/"))

    def test_sha256_download_verify_and_tamper_rejection(self):
        asset_name = "AntigravityControlCenter-Setup-1.5.0.exe"
        good_payload = b"MZ-valid-installer-binary-payload" * 1024
        good_hash = hashlib.sha256(good_payload).hexdigest()
        sums_bytes = f"{good_hash}  {asset_name}\n".encode("utf-8")

        release_info = {
            "asset_name": asset_name,
            "asset_url": f"https://github.com/3bdyna/Antigravity-Control-Center/releases/download/v1.5.0/{asset_name}",
            "checksums_url": "https://github.com/3bdyna/Antigravity-Control-Center/releases/download/v1.5.0/SHA256SUMS.txt",
            "asset_size": len(good_payload),
        }

        with tempfile.TemporaryDirectory() as tmp:
            tmp_updates = Path(tmp)

            # 1. Valid download succeeds and commits atomically
            progress_values = []

            def _fake_open_good(url, headers=None, timeout=15.0):
                if url.endswith("SHA256SUMS.txt"):
                    return _FakeHTTPResponse(sums_bytes)
                return _FakeHTTPResponse(good_payload)

            with mock.patch.object(updater, "updates_dir", return_value=tmp_updates), \
                 mock.patch.object(updater, "_open_trusted", side_effect=_fake_open_good):
                final_path = updater.download_and_verify_update(
                    release_info,
                    progress_cb=progress_values.append,
                )
                self.assertEqual(final_path, (tmp_updates / asset_name).resolve())
                self.assertTrue(final_path.is_file())
                self.assertFalse((tmp_updates / f"{asset_name}.part").exists())
                self.assertIn(100, progress_values)
                final_path.unlink()

            # 2. Tampered download is rejected and .part is deleted without creating final .exe
            tampered_payload = good_payload + b"TAMPERED"

            def _fake_open_tampered(url, headers=None, timeout=15.0):
                if url.endswith("SHA256SUMS.txt"):
                    return _FakeHTTPResponse(sums_bytes)
                return _FakeHTTPResponse(tampered_payload)

            with mock.patch.object(updater, "updates_dir", return_value=tmp_updates), \
                 mock.patch.object(updater, "_open_trusted", side_effect=_fake_open_tampered):
                with self.assertRaises(updater.UpdateError):
                    updater.download_and_verify_update(release_info)
                self.assertFalse((tmp_updates / asset_name).exists())
                self.assertFalse((tmp_updates / f"{asset_name}.part").exists())

            # 3. Cancelled download cleans up .part
            cancel_evt = threading.Event()
            cancel_evt.set()
            with mock.patch.object(updater, "updates_dir", return_value=tmp_updates), \
                 mock.patch.object(updater, "_open_trusted", side_effect=_fake_open_good):
                with self.assertRaises(updater.UpdateCancelledError):
                    updater.download_and_verify_update(release_info, cancel_event=cancel_evt)
                self.assertFalse((tmp_updates / asset_name).exists())
                self.assertFalse((tmp_updates / f"{asset_name}.part").exists())

    def test_launch_installer_rejects_outside_updates_dir(self):
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            outside_exe = Path(tmp2) / "AntigravityControlCenter-Setup-1.5.0.exe"
            outside_exe.write_bytes(b"fake")
            with mock.patch.object(updater, "updates_dir", return_value=Path(tmp1)):
                with self.assertRaises(ValueError):
                    updater.launch_installer(outside_exe)


class TestInstallerAndPrivacyGuardrails(unittest.TestCase):
    def test_mutex_parity_between_app_and_iss(self):
        self.assertTrue(ISS_PATH.is_file(), "installer/AntigravityControlCenter.iss must exist")
        iss_text = ISS_PATH.read_text(encoding="utf-8")

        self.assertIn(app.DAEMON_MUTEX_NAME, iss_text)
        self.assertIn(app.UI_MUTEX_NAME, iss_text)

        mutex_line_re = re.compile(
            r"^AppMutex=.*" + re.escape(app.DAEMON_MUTEX_NAME) + r".*" + re.escape(app.UI_MUTEX_NAME),
            re.MULTILINE,
        )
        self.assertRegex(iss_text, mutex_line_re)

        # Ensure Pascal InitializeSetup wait loop checks both mutexes
        self.assertIn(f"CheckForMutexes('{app.DAEMON_MUTEX_NAME}')", iss_text)
        self.assertIn(f"CheckForMutexes('{app.UI_MUTEX_NAME}')", iss_text)

    def test_fixed_app_id_and_user_data_preservation(self):
        iss_text = ISS_PATH.read_text(encoding="utf-8")
        self.assertIn(f"AppId={EXPECTED_APP_ID}", iss_text)
        self.assertIn("PrivilegesRequired=lowest", iss_text)
        self.assertIn(r"DefaultDirName={localappdata}\Programs\AntigravityControlCenter", iss_text)

        # Guardrail: installer must NEVER delete or touch .gemini or antigravity-switcher
        lower_iss = iss_text.lower()
        self.assertNotIn(".gemini", lower_iss)
        self.assertNotIn("antigravity-switcher", lower_iss)

    def test_no_hardcoded_personal_paths_in_source_or_scripts(self):
        forbidden_tokens = [
            "C:" + "\\Users\\" + "3bdyna",
            "C:" + "\\\\Users\\\\" + "3bdyna",
        ]
        candidate_files = []
        candidate_files.extend(REPO_ROOT.glob("*.py"))
        scripts_dir = REPO_ROOT / "scripts"
        if scripts_dir.is_dir():
            for ext in ("*.js", "*.py", "*.pyw", "*.vbs"):
                candidate_files.extend(scripts_dir.glob(ext))

        offenders = []
        for path in sorted(set(candidate_files)):
            text = path.read_text(encoding="utf-8", errors="replace")
            for token in forbidden_tokens:
                if token.lower() in text.lower():
                    offenders.append(f"{path.relative_to(REPO_ROOT)} contains {token!r}")
        self.assertEqual(offenders, [], "Hardcoded personal paths found: " + "; ".join(offenders))

        # OpenCode telemetry bridge (when present) must also be scanned.
        opencode_module = REPO_ROOT / "opencode_tracker.py"
        if opencode_module.is_file():
            self.assertIn(
                opencode_module,
                set(candidate_files),
                "opencode_tracker.py must be covered by the no-hardcoded-paths privacy check",
            )

    def test_opencode_tracking_setting_default_and_persistence(self):
        self.assertIn("enable_opencode_tracking", app._DEFAULT_SETTINGS)
        self.assertTrue(app._DEFAULT_SETTINGS.get("enable_opencode_tracking"))

        with tempfile.TemporaryDirectory() as tmp:
            settings_file = str(Path(tmp) / "settings.json")
            with mock.patch.object(app, "SETTINGS_FILE", settings_file), \
                 mock.patch.object(app, "_SETTINGS_CACHE", None):
                default_settings = app.load_settings()
                self.assertTrue(default_settings.get("enable_opencode_tracking"))

                updated = app.update_settings({"enable_opencode_tracking": False})
                self.assertFalse(updated.get("enable_opencode_tracking"))
                self.assertTrue(Path(settings_file).is_file())

                # Force a cold read from disk (simulates app restart).
                app._SETTINGS_CACHE = None
                reloaded = app.load_settings()
                self.assertFalse(reloaded.get("enable_opencode_tracking"))

                # Re-enable and confirm it round-trips back to True.
                app.update_settings({"enable_opencode_tracking": True})
                app._SETTINGS_CACHE = None
                self.assertTrue(app.load_settings().get("enable_opencode_tracking"))

    def test_no_asar_patcher_or_cdp_daemon_bundled_and_installer_cleans_legacy(self):
        spec_path = REPO_ROOT / "AntigravityControlCenter.spec"
        build_script_path = REPO_ROOT / "scripts" / "build_release.ps1"
        spec_text = spec_path.read_text(encoding="utf-8")
        build_text = build_script_path.read_text(encoding="utf-8")
        iss_text = ISS_PATH.read_text(encoding="utf-8")

        legacy_scripts = (
            "auto_patch_antigravity.js",
            "antigravity-drag-daemon.js",
            "antigravity_drag_daemon.pyw",
            "run_daemon.vbs",
            "start-drag-daemon.vbs",
        )

        self.assertNotIn("auto_patch_antigravity.js", spec_text)
        self.assertNotIn("antigravity-drag-daemon.js", spec_text)

        files_section_match = re.search(r"\[Files\](.*?)(?:\n\[[A-Za-z0-9_]+\]|\Z)", iss_text, re.DOTALL)
        self.assertIsNotNone(files_section_match, "[Files] section not found in AntigravityControlCenter.iss")
        files_section = files_section_match.group(1)

        delete_section_match = re.search(r"\[InstallDelete\](.*?)(?:\n\[[A-Za-z0-9_]+\]|\Z)", iss_text, re.DOTALL)
        self.assertIsNotNone(delete_section_match, "[InstallDelete] section not found in AntigravityControlCenter.iss")
        delete_section = delete_section_match.group(1)

        for script_name in legacy_scripts:
            self.assertFalse(
                (REPO_ROOT / "scripts" / script_name).exists(),
                f"Legacy patcher/CDP script must be deleted from scripts/: {script_name}",
            )
            self.assertNotIn(script_name, files_section, f"Installer [Files] must not ship {script_name}")
            self.assertIn(
                script_name,
                delete_section,
                f"Installer [InstallDelete] must purge legacy {script_name} on upgrade",
            )
            self.assertIn(
                script_name,
                build_text,
                f"scripts/build_release.ps1 must clean legacy {script_name} on -InstallLocal",
            )

        self.assertIn("Remove-LegacyCompanionScripts", build_text)

    def test_no_hardcoded_oauth_client_secret_or_enroll_endpoint(self):
        switcher_src = (REPO_ROOT / "switcher.py").read_text(encoding="utf-8")
        app_src = (REPO_ROOT / "app.py").read_text(encoding="utf-8")
        for forbidden in ("CLIENT_SECRET", "GOCSPX-", "oauth2.googleapis.com/token", "reload_language_server"):
            self.assertNotIn(forbidden, switcher_src, f"switcher.py must not contain {forbidden!r}")
            self.assertNotIn(forbidden, app_src, f"app.py must not contain {forbidden!r}")
        for forbidden in ("AntigravityAsarWatchdog", "OAuthCallbackHandler", '"/api/enroll"', '"/api/toggle-autopilot"'):
            self.assertNotIn(forbidden, app_src, f"app.py must not contain {forbidden!r}")

    def test_restart_antigravity_never_uses_tree_kill(self):
        switcher_src = (REPO_ROOT / "switcher.py").read_text(encoding="utf-8")
        self.assertNotIn(
            '"/T"',
            switcher_src,
            "switcher.py must not use taskkill /T, which kills Control Center when spawned under Antigravity.exe",
        )

    def test_quota_summary_uses_antigravity_hub_user_agent(self):
        import switcher
        ua = switcher.get_antigravity_hub_user_agent()
        self.assertRegex(
            ua,
            r"^antigravity/hub/\d+\.\d+\.\d+\b",
            f"Quota requests must use antigravity/hub/<ver> User-Agent so Gemini weekly limits are returned (got {ua!r})",
        )

    def test_normalize_subscription_tier(self):
        import switcher
        pro = switcher.normalize_subscription_tier({
            "currentTier": {"id": "free-tier", "name": "Antigravity"},
            "paidTier": {"id": "g1-pro-tier", "name": "Google AI Pro"},
        })
        self.assertEqual(pro["tier_label"], "PRO")
        self.assertEqual(pro["tier_name"], "Google AI Pro")

        ultra = switcher.normalize_subscription_tier({
            "paidTier": {"id": "g1-ultra-tier", "name": "Google AI Ultra"},
        })
        self.assertEqual(ultra["tier_label"], "ULTRA")

        free = switcher.normalize_subscription_tier({
            "currentTier": {"id": "free-tier", "name": "Antigravity"},
        })
        self.assertEqual(free["tier_label"], "FREE")
        self.assertIsNone(switcher.normalize_subscription_tier({}))

    def test_account_meta_atomic_persistence_and_validation(self):
        import switcher
        with tempfile.TemporaryDirectory() as tmpdir:
            meta_file = str(Path(tmpdir) / "account_meta.json")
            saved = switcher.update_account_meta(
                "user@example.com",
                custom_plan="Jio",
                sub_end_date="2026-12-31",
                sub_recurring=True,
                meta_file=meta_file,
            )
            self.assertEqual(saved["custom_plan"], "Jio")
            self.assertEqual(saved["sub_end_date"], "2026-12-31")
            self.assertTrue(saved["sub_recurring"])

            loaded = switcher.load_account_meta(meta_file=meta_file)
            self.assertEqual(loaded["user@example.com"]["custom_plan"], "Jio")

            with self.assertRaises(ValueError):
                switcher.update_account_meta("user@example.com", sub_end_date="31-12-2026", meta_file=meta_file)
            with self.assertRaises(ValueError):
                switcher.update_account_meta("user@example.com", custom_plan="x" * 25, meta_file=meta_file)

            cleared = switcher.update_account_meta(
                "user@example.com",
                custom_plan="",
                sub_end_date="",
                sub_recurring=False,
                meta_file=meta_file,
            )
            self.assertEqual(cleared, {})
            self.assertEqual(switcher.load_account_meta(meta_file=meta_file), {})

    def test_starter_quota_passes_project_and_avoids_fake_5h_bucket(self):
        import io
        import json
        from datetime import datetime, timedelta, timezone
        from unittest import mock
        import urllib.error
        import switcher

        weekly_reset = (datetime.now(timezone.utc) + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        seen_bodies = {}

        class _FakeResp:
            def __init__(self, payload):
                self._data = json.dumps(payload).encode("utf-8")

            def read(self):
                return self._data

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def fake_urlopen(req, timeout=3.5):
            url = req.full_url
            body = json.loads((req.data or b"{}").decode("utf-8"))
            seen_bodies[url.split(":")[-1]] = body
            if url.endswith(":loadCodeAssist"):
                return _FakeResp({
                    "cloudaicompanionProject": "aicode-consumers",
                    "paidTier": {"id": "free-tier", "name": "Antigravity Starter Quota"},
                })
            if url.endswith(":retrieveUserQuotaSummary"):
                if body.get("project") != "aicode-consumers":
                    raise urllib.error.HTTPError(url, 403, "Forbidden", {}, io.BytesIO(b"{}"))
                return _FakeResp({
                    "groups": [{
                        "displayName": "Gemini Models",
                        "buckets": [{
                            "window": "weekly",
                            "remainingFraction": 0.97,
                            "resetTime": weekly_reset,
                        }],
                    }]
                })
            if url.endswith(":retrieveUserQuota"):
                if body.get("project") != "aicode-consumers":
                    raise urllib.error.HTTPError(url, 403, "Forbidden", {}, io.BytesIO(b"{}"))
                return _FakeResp({
                    "buckets": [{
                        "modelId": "gemini-4-hydrogen-high",
                        "remainingFraction": 0.97,
                        "resetTime": weekly_reset,
                    }]
                })
            raise AssertionError(f"Unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            email = "starter@example.com"
            acc_dir = Path(tmpdir) / email
            acc_dir.mkdir(parents=True, exist_ok=True)
            cred_file = acc_dir / "cred.bin"
            cred_file.write_bytes(b"placeholder")
            cred_payload = json.dumps({"token": {"access_token": "tok-123"}}).encode("utf-8")

            with mock.patch.object(switcher, "get_account_dir", return_value=str(acc_dir)), \
                 mock.patch.object(switcher, "read_cred_blob", return_value=cred_payload), \
                 mock.patch.object(switcher, "ensure_dirs"), \
                 mock.patch.object(switcher, "get_active_email", return_value="other@example.com"), \
                 mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                switcher._QUOTA_CACHE.pop(email, None)
                switcher._TIER_CACHE.pop(email, None)
                switcher._PROJECT_CACHE.pop(email, None)
                summary = switcher.fetch_quota_summary(email, force_refresh=True)

            self.assertNotIn("error", summary)
            self.assertEqual(seen_bodies.get("retrieveUserQuotaSummary"), {"project": "aicode-consumers"})
            # Free/Starter accounts are weekly-only and must NOT fire the extra retrieveUserQuota RPC
            self.assertNotIn("retrieveUserQuota", seen_bodies)
            self.assertAlmostEqual(summary["gemini"]["weekly"]["remaining"], 97.0, places=1)
            self.assertNotIn("5h", summary["gemini"])
            self.assertEqual(summary["tier"]["tier_label"], "FREE")

            # Neutral statuses only (no quota-hopping recommendations or scoring)
            self.assertFalse(hasattr(switcher, "score_account"))
            self.assertFalse(hasattr(switcher, "evaluate_account_recommendations"))
            statuses = switcher.build_neutral_account_statuses(
                "depleted@example.com",
                ["depleted@example.com", email],
            )
            self.assertEqual(statuses["details"]["depleted@example.com"]["badge_label"], "Active")
            self.assertEqual(statuses["details"][email]["badge_label"], "Saved")

    def test_update_lock_coordination_across_install_and_launchers(self):
        iss_text = ISS_PATH.read_text(encoding="utf-8")
        build_text = (REPO_ROOT / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        updater_text = (REPO_ROOT / "updater.py").read_text(encoding="utf-8")

        for name, text in (
            ("AntigravityControlCenter.iss", iss_text),
            ("build_release.ps1", build_text),
            ("updater.py", updater_text),
        ):
            self.assertIn(".updating.lock", text, f"{name} must participate in .updating.lock update guard")

    def test_account_meta_hidden_persistence(self):
        import switcher
        with tempfile.TemporaryDirectory() as tmp:
            meta_file = str(Path(tmp) / "account_meta.json")
            with mock.patch.object(switcher, "ensure_dirs"):
                saved = switcher.update_account_meta(
                    "user@example.com", custom_plan="PRO", sub_end_date="2026-12-31", meta_file=meta_file
                )
                self.assertEqual(saved.get("custom_plan"), "PRO")
                self.assertFalse(saved.get("hidden", False))

                hidden = switcher.update_account_meta("user@example.com", hidden=True, meta_file=meta_file)
                self.assertTrue(hidden.get("hidden"))
                self.assertEqual(hidden.get("custom_plan"), "PRO")

                unhidden = switcher.update_account_meta("user@example.com", hidden=False, meta_file=meta_file)
                self.assertNotIn("hidden", unhidden)
                self.assertEqual(unhidden.get("custom_plan"), "PRO")

                only_hidden = switcher.update_account_meta("solo@example.com", hidden=True, meta_file=meta_file)
                self.assertEqual(only_hidden, {"hidden": True})
                cleared = switcher.update_account_meta("solo@example.com", hidden=False, meta_file=meta_file)
                self.assertEqual(cleared, {})


if __name__ == "__main__":
    unittest.main()
