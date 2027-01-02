"""
Antigravity Control Center - Core Application Server & Tray GUI.
Streamlined, fast, memory-optimized 3-page Control Center with background token tracking.
"""
import os
import sys

# Suppress console handles if launched via windowed mode
if sys.stdout is None:
    sys.stdout = open(os.devnull, 'w')
if sys.stderr is None:
    sys.stderr = open(os.devnull, 'w')

if sys.platform == 'win32':
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        for std_id in (-10, -11, -12):
            h = kernel32.GetStdHandle(std_id)
            if not h or h == -1:
                h_nul = kernel32.CreateFileW('NUL', 0xC0000000, 3, None, 3, 0, None)
                kernel32.SetStdHandle(std_id, h_nul)
    except Exception:
        pass
import gc
import gzip
import hashlib
import html
import json
import queue
import time
import shutil
import urllib.parse
import threading
import subprocess
import socketserver
import http.server
from datetime import datetime, timezone
import traceback

def _global_excepthook(exctype, value, tb):
    try:
        switcher_d = os.path.join(os.environ.get("USERPROFILE", ""), ".gemini", "antigravity-switcher")
        with open(os.path.join(switcher_d, "app_crash.log"), "a", encoding="utf-8") as f:
            f.write(f"\n--- UNCAUGHT EXCEPTION AT {datetime.now()} ---\n")
            traceback.print_exception(exctype, value, tb, file=f)
    except Exception:
        pass
sys.excepthook = _global_excepthook

PORT = 28795
DAEMON_MUTEX_NAME = "Local\\AntigravityControlCenterDaemon"

# Fast-path launcher: when invoked with no daemon/UI flags and the daemon is already
# running, wake the existing tray daemon over localhost BEFORE importing heavy modules.
if __name__ == "__main__" and os.name == "nt" and not any(
    arg in sys.argv[1:] for arg in ("--ui", "--daemon", "--minimized", "--tray", "--hidden")
):
    try:
        import ctypes as _fast_ctypes
        _k32 = _fast_ctypes.windll.kernel32
        _h_mtx = _k32.OpenMutexW(0x00100000, False, DAEMON_MUTEX_NAME)
        if _h_mtx:
            _k32.CloseHandle(_h_mtx)
            import urllib.request as _fast_urllib
            with _fast_urllib.urlopen(f"http://127.0.0.1:{PORT}/api/open-ui", timeout=1.5) as _r:
                if _r.status == 200:
                    sys.exit(0)
    except Exception:
        pass

# Skip heavy daemon-only modules when running the lightweight --ui WebEngine subprocess.
_IS_UI_SUBPROCESS = (__name__ == "__main__" and "--ui" in sys.argv[1:])

if _IS_UI_SUBPROCESS:
    SWITCHER_DIR = os.path.join(
        os.environ.get("USERPROFILE", os.path.expanduser("~")),
        ".gemini",
        "antigravity-switcher",
    )
    APP_VERSION = ""
    GITHUB_REPO = ""
    is_frozen = lambda: bool(getattr(sys, "frozen", False))
    _token_tracker_mod = None
    _ORIG_GET_TOKEN_SUMMARY = None
    opencode_tracker = None
    OPENCODE_TRACKER_AVAILABLE = False
else:
    # Local modules
    from switcher import (
        _QUOTA_LOCK,
        _QUOTA_CACHE,
        _QUOTA_CACHE_TIME,
        CACHE_TTL,
        ACTIVE_CACHE_TTL,
        ACTIVE_IDLE_TTL,
        ACTIVE_POST_TURN_MIN_INTERVAL,
        RAPID_SWITCH_WINDOW_SEC,
        find_agy_exe,
        parse_reset_delta,
        save_quota_disk_cache,
        get_saved_accounts,
        get_active_email,
        save_active_credential,
        switch_to_account,
        sign_out_antigravity,
        fetch_active_quota,
        fetch_single_account_quota,
        fetch_quota_summary,
        get_cached_quotas,
        get_account_meta_info,
        load_account_meta,
        update_account_meta,
        get_account_dir,
        atomic_write_text,
        build_neutral_account_statuses,
        get_last_switch_info,
        detect_legacy_asar_patch,
        clear_session_cache,
        ensure_dirs,
        restart_antigravity,
        is_antigravity_updater_running,
        LOG_FILE,
        ACCOUNTS_DIR,
        SWITCHER_DIR,
        ACTIVE_FILE,
    )
    import token_tracker as _token_tracker_mod
    from token_tracker import (
        BackgroundTokenWatcher,
        get_token_summary,
        get_all_events,
        get_db_connection,
        init_db,
        get_daily_heatmap,
        get_hourly_productivity,
        get_recent_sessions,
        get_session_turns,
        get_context_stats,
        backup_sqlite_db,
        generate_executive_html_report,
        get_context_mode_stats,
        get_agy_fast_stats,
        is_ai_generating
    )
    _ORIG_GET_TOKEN_SUMMARY = get_token_summary
    from ui_html import load_static_bytes
    from version import APP_VERSION, GITHUB_REPO, is_frozen, updates_dir, cleanup_old_installers
    import updater

    # OpenCode / DeepSeek telemetry bridge (optional module, never mandatory).
    try:
        import opencode_tracker
        OPENCODE_TRACKER_AVAILABLE = True
    except Exception:  # pragma: no cover - absence must never break Antigravity features
        opencode_tracker = None
        OPENCODE_TRACKER_AVAILABLE = False


def _opencode_status(enabled=True):
    """Safe OpenCode status accessor with an empty fallback payload."""
    if opencode_tracker is not None:
        try:
            return opencode_tracker.get_opencode_status(enabled=enabled)
        except Exception as e:
            log_msg(f"[OpenCode] status unavailable: {e}")
    return {
        "detected": False,
        "db_exists": False,
        "enabled": bool(enabled),
        "has_data": False,
        "total_sessions": 0,
        "v2_sessions": 0,
        "v1_sessions": 0,
        "go_sessions": 0,
        "swarm_sessions": 0,
        "total_turns": 0,
        "active_workers": 0,
        "last_activity_iso": None,
        "providers": [],
    }


def _opencode_enabled():
    return bool(get_setting("enable_opencode_tracking", True)) and opencode_tracker is not None


def _opencode_go_usage(force_refresh=False, allow_network=True, allow_cold_local_scan=True):
    """Safe OpenCode Go usage accessor; never raises into the HTTP thread."""
    enabled = bool(get_setting("enable_opencode_tracking", True))
    if opencode_tracker is None:
        return {"available": False, "detected": False, "enabled": False}
    try:
        return opencode_tracker.get_opencode_go_usage(
            force_refresh=force_refresh,
            allow_network=allow_network,
            enabled=enabled,
            allow_cold_local_scan=allow_cold_local_scan,
        )
    except TypeError:
        return opencode_tracker.get_opencode_go_usage(
            force_refresh=force_refresh,
            allow_network=allow_network,
            enabled=enabled,
        )
    except Exception as e:
        try:
            log_msg(f"[OpenCode] go usage unavailable: {e}")
        except Exception:
            pass
        return {
            "available": False,
            "detected": False,
            "enabled": enabled,
            "error": "opencode go usage unavailable",
        }

TRAY_MENU_UPDATE_CB = None
HUD_UPDATE_CB = None
SHOW_UI_CB = None
QUIT_DAEMON_CB = None
TRAY_ICON = None
TRAY_MENU = None
FLOATING_HUD = None

MAX_LOG_BYTES = 512 * 1024  # Rotate autopilot.log at 512 KB
_LOG_LOCK = threading.Lock()
_SSE_LOCK = threading.Lock()
_SSE_CLIENTS = []
_UI_SSE_CLIENTS = set()
_SHOW_ACK = threading.Event()

_IDLE_RECLAIM_LOCK = threading.Lock()
_IDLE_RECLAIM_TIMER = None
_IDLE_RECLAIM_DELAY_SEC = 45.0

SETTINGS_FILE = os.path.join(SWITCHER_DIR, "settings.json")
_SETTINGS_LOCK = threading.Lock()
_ALLOWED_QUOTA_MODES = ("off", "manual_active", "active_auto_5m")
_ALLOWED_HUD_ANCHORS = ("top-left", "top-right", "bottom-left", "bottom-right")
_DEFAULT_HUD_ANCHOR = "bottom-left"
_DEFAULT_HUD_MARGIN_X = 12
_DEFAULT_HUD_MARGIN_Y = 56
_MIN_HUD_TARGET_WIDTH = 768
_MIN_HUD_TARGET_HEIGHT = 400
_DEFAULT_SETTINGS = {
    "quota_polling_mode": "manual_active",
    "enable_floating_hud": True,
    "hud_x": -1,
    "hud_y": -1,
    "hud_anchor": _DEFAULT_HUD_ANCHOR,
    "hud_offset_x": -1,
    "hud_offset_y": -1,
    "enable_opencode_tracking": True,
}
_SETTINGS_CACHE = None

# Short-lived in-memory guardrail cache for the read-only legacy patch detector
_LEGACY_PATCH_TTL_SEC = 60.0
_LEGACY_PATCH_CACHE = {"value": None, "time": 0.0}


def _coerce_setting(key, value):
    """Validate a single setting value without blanket bool() coercion.

    Guarantees e.g. quota_polling_mode == "off" is never turned into True.
    """
    if key == "quota_polling_mode":
        if isinstance(value, str) and value in _ALLOWED_QUOTA_MODES:
            return value
        return _DEFAULT_SETTINGS["quota_polling_mode"]
    if key == "hud_anchor":
        if isinstance(value, str) and value in _ALLOWED_HUD_ANCHORS:
            return value
        return _DEFAULT_SETTINGS["hud_anchor"]
    if key in ("hud_x", "hud_y", "hud_offset_x", "hud_offset_y"):
        try:
            if isinstance(value, bool):
                raise ValueError("bool is not a valid coordinate")
            return int(value)
        except (TypeError, ValueError):
            return -1
    if key in ("enable_floating_hud", "enable_opencode_tracking"):
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        if isinstance(value, (int, float)):
            return bool(value)
        return bool(_DEFAULT_SETTINGS.get(key, False))
    return value


def load_settings():
    """Load persisted Control Center settings from disk (thread-safe)."""
    global _SETTINGS_CACHE
    with _SETTINGS_LOCK:
        if _SETTINGS_CACHE is not None:
            return dict(_SETTINGS_CACHE)
        data = dict(_DEFAULT_SETTINGS)
        try:
            if os.path.exists(SETTINGS_FILE):
                with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    for k in _DEFAULT_SETTINGS:
                        if k in raw:
                            data[k] = _coerce_setting(k, raw[k])
        except Exception:
            pass
        _SETTINGS_CACHE = data
        return dict(data)


def get_setting(key, default=None):
    settings = load_settings()
    if key in settings:
        return settings[key]
    return _DEFAULT_SETTINGS.get(key, default)


def update_settings(updates):
    """Persist validated Control Center settings atomically."""
    global _SETTINGS_CACHE
    with _SETTINGS_LOCK:
        current = dict(_DEFAULT_SETTINGS)
        if _SETTINGS_CACHE is not None:
            current.update(_SETTINGS_CACHE)
        elif os.path.exists(SETTINGS_FILE):
            try:
                with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    for k in _DEFAULT_SETTINGS:
                        if k in raw:
                            current[k] = _coerce_setting(k, raw[k])
            except Exception:
                pass
        for k, v in (updates or {}).items():
            if k in _DEFAULT_SETTINGS:
                current[k] = _coerce_setting(k, v)
        _SETTINGS_CACHE = dict(current)
        try:
            ensure_dirs()
            atomic_write_text(SETTINGS_FILE, json.dumps(current, indent=2))
        except Exception as e:
            log_msg(f"[Settings] Failed to persist settings.json: {e}")
        return dict(current)


def get_legacy_patch_status():
    """Read-only legacy app.asar patch fingerprint, cached for 60s (never writes)."""
    now = time.time()
    cached = _LEGACY_PATCH_CACHE.get("value")
    if cached is not None and (now - float(_LEGACY_PATCH_CACHE.get("time") or 0.0)) < _LEGACY_PATCH_TTL_SEC:
        return cached
    try:
        value = detect_legacy_asar_patch()
    except Exception:
        value = {"asar_patched": False, "drag_daemon_running": False, "detected": False}
    _LEGACY_PATCH_CACHE["value"] = value
    _LEGACY_PATCH_CACHE["time"] = now
    return value


_UPDATE_LOCK = threading.Lock()
_UPDATE_CANCEL_EVENT = threading.Event()
_UPDATE_STATE = {
    "status": "idle",
    "current_version": APP_VERSION,
    "latest_version": "",
    "release_notes": "",
    "release_url": f"https://github.com/{GITHUB_REPO}/releases",
    "progress_pct": 0,
    "is_frozen": is_frozen(),
    "error": "",
    "has_installer": False,
}
_UPDATE_INTERNAL = {
    "verified_installer_path": "",
    "release_info": None,
}


def _get_public_update_status():
    """Return a thread-safe copy of public update state (never exposes internal paths)."""
    with _UPDATE_LOCK:
        state = dict(_UPDATE_STATE)
        state["current_version"] = APP_VERSION
        state["is_frozen"] = is_frozen()
        return state


def _start_update_check(silent=False):
    """Trigger a non-blocking GitHub Releases check in a background daemon thread."""
    with _UPDATE_LOCK:
        if _UPDATE_STATE["status"] in ("checking", "downloading"):
            return False
        if not silent:
            _UPDATE_STATE["status"] = "checking"
            _UPDATE_STATE["error"] = ""
            _UPDATE_STATE["progress_pct"] = 0

    if not silent:
        broadcast_event("update")

    def _worker():
        try:
            info = updater.check_for_updates(timeout=8.0)
            with _UPDATE_LOCK:
                _UPDATE_INTERNAL["release_info"] = info
                _UPDATE_INTERNAL["verified_installer_path"] = ""
                _UPDATE_STATE["latest_version"] = info.get("latest_version", "")
                _UPDATE_STATE["release_notes"] = info.get("release_notes", "")
                _UPDATE_STATE["release_url"] = info.get("release_url") or f"https://github.com/{GITHUB_REPO}/releases"
                _UPDATE_STATE["progress_pct"] = 0
                _UPDATE_STATE["error"] = ""
                _UPDATE_STATE["has_installer"] = bool(info.get("asset_url") and info.get("checksums_url"))
                _UPDATE_STATE["status"] = "available" if info.get("update_available") else "up_to_date"
            broadcast_event("update")
        except Exception as e:
            with _UPDATE_LOCK:
                if silent:
                    if _UPDATE_STATE["status"] == "checking":
                        _UPDATE_STATE["status"] = "idle"
                    _UPDATE_STATE["error"] = ""
                else:
                    _UPDATE_STATE["status"] = "error"
                    _UPDATE_STATE["error"] = str(e)
            if not silent:
                log_msg(f"[Updater] Check failed: {e}")
                broadcast_event("update")

    threading.Thread(target=_worker, daemon=True, name="UpdateChecker").start()
    return True


def _start_update_download():
    """Download and verify the latest release installer in a background daemon thread."""
    if not is_frozen():
        return {
            "ok": False,
            "error": "In-app update downloads are only enabled in the installed app (currently running from source in dev mode).",
        }

    with _UPDATE_LOCK:
        if _UPDATE_STATE["status"] == "downloading":
            return {"ok": True, "status": "downloading"}
        rel = _UPDATE_INTERNAL.get("release_info")
        if not rel or not rel.get("update_available"):
            return {
                "ok": False,
                "error": "You are already running the latest version.",
            }
        if not rel.get("asset_url") or not rel.get("checksums_url"):
            return {
                "ok": False,
                "error": "No verified Windows installer asset is available for this release. Check for updates or visit GitHub Releases.",
            }
        rel_copy = dict(rel)
        _UPDATE_CANCEL_EVENT.clear()
        _UPDATE_INTERNAL["verified_installer_path"] = ""
        _UPDATE_STATE["status"] = "downloading"
        _UPDATE_STATE["progress_pct"] = 0
        _UPDATE_STATE["error"] = ""

    broadcast_event("update")

    def _worker():
        last_broadcast_pct = -1

        def _on_progress(pct):
            nonlocal last_broadcast_pct
            with _UPDATE_LOCK:
                _UPDATE_STATE["progress_pct"] = int(pct)
            if pct >= 100 or abs(pct - last_broadcast_pct) >= 2:
                last_broadcast_pct = pct
                broadcast_event("update")

        try:
            verified_path = updater.download_and_verify_update(
                rel_copy,
                progress_cb=_on_progress,
                cancel_event=_UPDATE_CANCEL_EVENT,
            )
            with _UPDATE_LOCK:
                _UPDATE_INTERNAL["verified_installer_path"] = str(verified_path)
                _UPDATE_STATE["status"] = "ready"
                _UPDATE_STATE["progress_pct"] = 100
                _UPDATE_STATE["error"] = ""
            log_msg(f"[Updater] Verified installer ready: {verified_path.name}")
        except updater.UpdateCancelledError:
            with _UPDATE_LOCK:
                _UPDATE_INTERNAL["verified_installer_path"] = ""
                _UPDATE_STATE["status"] = "available"
                _UPDATE_STATE["progress_pct"] = 0
                _UPDATE_STATE["error"] = ""
            log_msg("[Updater] Download cancelled by user")
        except Exception as e:
            with _UPDATE_LOCK:
                _UPDATE_INTERNAL["verified_installer_path"] = ""
                _UPDATE_STATE["status"] = "error"
                _UPDATE_STATE["progress_pct"] = 0
                _UPDATE_STATE["error"] = str(e)
            log_msg(f"[Updater] Download/verification failed: {e}")
        broadcast_event("update")

    threading.Thread(target=_worker, daemon=True, name="UpdateDownloader").start()
    return {"ok": True, "status": "downloading"}


def broadcast_event(event_name="status"):
    """Notifies all connected SSE clients with the given event name."""
    with _SSE_LOCK:
        clients = list(_SSE_CLIENTS)
    for q in clients:
        try:
            q.put_nowait(event_name)
        except queue.Full:
            pass


def _reveal_in_explorer(target_path):
    """Opens Windows Explorer with target_path selected (best-effort, non-blocking)."""
    if not target_path or not os.path.exists(target_path):
        return
    try:
        norm = os.path.normpath(target_path)
        if os.name == "nt":
            subprocess.Popen(f'explorer /select,"{norm}"')
    except Exception:
        pass


def broadcast_status_event():
    """Notify SSE clients plus the native tray/HUD bridge (passive, zero HTTP polling)."""
    broadcast_event("status")
    cb = HUD_UPDATE_CB
    if cb is not None:
        try:
            cb()
        except Exception:
            pass


def _rotate_log_if_needed():
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > MAX_LOG_BYTES:
            backup = LOG_FILE + ".1"
            if os.path.exists(backup):
                os.remove(backup)
            os.replace(LOG_FILE, backup)
    except Exception:
        pass


def read_recent_logs(max_lines=30, max_bytes=16384):
    """Fast tail-reader: reads only the last max_bytes of autopilot.log instead of the entire file."""
    if not os.path.exists(LOG_FILE):
        return []
    try:
        with open(LOG_FILE, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - max_bytes)
            f.seek(start)
            chunk = f.read().decode("utf-8", errors="ignore")
        lines = [l.strip() for l in chunk.splitlines() if l.strip()]
        if start > 0 and lines:
            lines = lines[1:]  # Drop potentially partial first line
        recent = lines[-max_lines:]
        recent.reverse()
        return recent
    except Exception:
        return []


def log_msg(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        with _LOG_LOCK:
            _rotate_log_if_needed()
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        pass

_IS_REFRESHING_BG = False
_BG_REFRESH_LOCK = threading.Lock()
_LAST_ACTIVE_QUOTA_ATTEMPT = {}  # email -> unix timestamp of last background attempt
_HUD_VISIBLE_FLAG = False
_OC_USAGE_REFRESHING = False


def _maybe_trigger_active_quota_refresh(reason="poll", min_interval=None, force=False, active_email=None):
    """
    Opt-in live active-account-only background quota refresh (serialized, zero fan-out).

    Only runs when `quota_polling_mode == "active_auto_5m"`. Uses the official `agy usage --json`
    CLI via `fetch_active_quota` (falling back to live-token read if `agy` is absent):
      - Active / HUD visible / UI open: every ~45s (`ACTIVE_CACHE_TTL`)
      - Post-turn (after new AI transcript events): as fast as every ~20s (`ACTIVE_POST_TURN_MIN_INTERVAL`)
      - Idle (UI closed & HUD hidden): backs off to 5m (`ACTIVE_IDLE_TTL`)
      - Failed attempts back off for at least 60s so errors never spin.
    """
    global _IS_REFRESHING_BG
    mode = get_setting("quota_polling_mode", "manual_active")
    if mode != "active_auto_5m":
        return False

    active = active_email
    if not isinstance(active, str) or not active:
        active = get_active_email(allow_cred_read=True)
    if not active or active == "default":
        return False

    now = time.time()
    ui_open = bool(_UI_SSE_CLIENTS)
    hud_visible = bool(_HUD_VISIBLE_FLAG) and bool(get_setting("enable_floating_hud", True))
    ide_busy = False
    if reason != "status":
        try:
            ide_busy = bool(is_ai_generating())
        except Exception:
            ide_busy = False

    if min_interval is not None:
        effective_ttl = float(min_interval)
    elif ui_open or hud_visible or ide_busy:
        effective_ttl = ACTIVE_CACHE_TTL
    else:
        effective_ttl = ACTIVE_IDLE_TTL

    with _BG_REFRESH_LOCK:
        if _IS_REFRESHING_BG:
            return False
        with _QUOTA_LOCK:
            cached_at = float(_QUOTA_CACHE_TIME.get(active, 0.0) or 0.0)
        last_attempt = float(_LAST_ACTIVE_QUOTA_ATTEMPT.get(active, 0.0) or 0.0)
        if not force:
            if (now - cached_at) < effective_ttl:
                return False
            # Back off retries if the previous attempt failed recently.
            if last_attempt > cached_at and (now - last_attempt) < max(effective_ttl, 60.0):
                return False
        _IS_REFRESHING_BG = True
        _LAST_ACTIVE_QUOTA_ATTEMPT[active] = now

    def _bg_active_refresh(bg_active=active, bg_force=bool(force or reason in ("post_turn", "switch"))):
        global _IS_REFRESHING_BG
        try:
            fetch_active_quota(bg_active, force_refresh=bg_force)
            LocalApiHandler.cached_status = None
            broadcast_status_event()
        except Exception as e:
            log_msg(f"[Quota] Active-account refresh ({reason}) failed: {e}")
        finally:
            with _BG_REFRESH_LOCK:
                _IS_REFRESHING_BG = False

    threading.Thread(target=_bg_active_refresh, daemon=True, name="ActiveQuotaRefresh").start()
    return True

class LocalApiHandler(http.server.BaseHTTPRequestHandler):
    cached_status = None
    last_status_fetch = 0.0
    _tailwind_bytes = None
    _static_cache = {}
    _static_gzip_cache = {}
    _static_etag_cache = {}

    def log_message(self, format, *args):
        pass  # Suppress default noisy console logs

    def check_origin_safe(self):
        origin = self.headers.get("Origin", "")
        if not origin:
            return True
        allowed = (
            "http://127.0.0.1",
            "https://127.0.0.1",
            "http://localhost",
            "https://localhost",
            "vscode-file://",
            "vscode-webview://",
            "devtools://",
            "null"
        )
        return any(origin.startswith(a) for a in allowed)

    def _add_safe_cors_headers(self):
        origin = self.headers.get("Origin", "")
        if origin and self.check_origin_safe():
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Vary", "Origin")

    def do_OPTIONS(self):
        if not self.check_origin_safe():
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(204)
        self._add_safe_cors_headers()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With, Access-Control-Request-Private-Network")
        self.end_headers()

    def send_json(self, data, status_code=200):
        raw_body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        accept_enc = self.headers.get("Accept-Encoding", "")
        use_gzip = "gzip" in accept_enc and len(raw_body) > 2048
        body = gzip.compress(raw_body, compresslevel=4) if use_gzip else raw_body
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self._add_safe_cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def send_static(self, key, raw_bytes, content_type, cache_control="public, max-age=86400"):
        etag = LocalApiHandler._static_etag_cache.get(key)
        if etag is None:
            etag = '"' + hashlib.sha256(raw_bytes).hexdigest()[:16] + '"'
            LocalApiHandler._static_etag_cache[key] = etag
        if_none_match = (self.headers.get("If-None-Match") or "").strip()
        if if_none_match and (if_none_match == etag or if_none_match == f"W/{etag}"):
            self.send_response(304)
            self.send_header("ETag", etag)
            if cache_control:
                self.send_header("Cache-Control", cache_control)
            self.end_headers()
            return
        accept_enc = self.headers.get("Accept-Encoding", "")
        use_gzip = "gzip" in accept_enc and len(raw_bytes) > 1024
        if use_gzip:
            gz = LocalApiHandler._static_gzip_cache.get(key)
            if gz is None:
                gz = gzip.compress(raw_bytes, compresslevel=6)
                LocalApiHandler._static_gzip_cache[key] = gz
            body = gz
        else:
            body = raw_bytes
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        self.end_headers()
        self.wfile.write(body)

    def _get_static_asset(self, filename):
        cached = LocalApiHandler._static_cache.get(filename)
        if cached is not None:
            return cached
        data = load_static_bytes(filename)
        if data is not None:
            LocalApiHandler._static_cache[filename] = data
        return data

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path.startswith("/api/") and not self.check_origin_safe():
            self.send_json({"ok": False, "error": "Cross-origin request forbidden"}, status_code=403)
            return

        if path in ("/", "/index.html"):
            body = self._get_static_asset("index.html")
            if body is not None:
                self.send_static("index.html", body, "text/html; charset=utf-8", cache_control="public, max-age=300, must-revalidate")
                return

        if path == "/static/tailwind.css":
            body = self._get_static_asset("tailwind.css")
            if body is not None:
                self.send_static("tailwind.css", body, "text/css; charset=utf-8", cache_control="public, max-age=31536000, immutable")
                return

        if path == "/static/styles.css":
            body = self._get_static_asset("styles.css")
            if body is not None:
                self.send_static("styles.css", body, "text/css; charset=utf-8", cache_control="public, max-age=300, must-revalidate")
                return

        if path == "/static/app.js":
            body = self._get_static_asset("app.js")
            if body is not None:
                self.send_static("app.js", body, "application/javascript; charset=utf-8", cache_control="public, max-age=300, must-revalidate")
                return

        if path == "/static/app_icon.png":
            body = self._get_static_asset("app_icon.png")
            if body is not None:
                self.send_static("app_icon.png", body, "image/png", cache_control="public, max-age=86400")
                return

        if path == "/tailwind.min.js":
            if LocalApiHandler._tailwind_bytes is None:
                candidate_dirs = [
                    getattr(sys, "_MEIPASS", ""),
                    os.path.dirname(os.path.abspath(__file__)),
                    os.path.dirname(os.path.abspath(sys.executable)),
                    os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "_internal")
                ]
                for d in candidate_dirs:
                    if d:
                        cand = os.path.join(d, "tailwind.min.js")
                        if os.path.exists(cand):
                            try:
                                with open(cand, "rb") as f:
                                    LocalApiHandler._tailwind_bytes = f.read()
                                break
                            except Exception:
                                pass
            if LocalApiHandler._tailwind_bytes:
                self.send_static(
                    "tailwind.min.js",
                    LocalApiHandler._tailwind_bytes,
                    "application/javascript; charset=utf-8",
                    cache_control="public, max-age=31536000, immutable"
                )
                return

        if path == "/api/events":
            is_ui_ctrl = qs.get("role", [""])[0] == "ui"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self._add_safe_cors_headers()
            self.end_headers()
            client_q = queue.Queue(maxsize=16)
            with _SSE_LOCK:
                _SSE_CLIENTS.append(client_q)
                if is_ui_ctrl:
                    _UI_SSE_CLIENTS.add(client_q)
            _cancel_idle_memory_reclaim()
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        ev = client_q.get(timeout=25.0)
                        self.wfile.write(f"event: {ev}\ndata: 1\n\n".encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except Exception:
                pass
            finally:
                with _SSE_LOCK:
                    if client_q in _SSE_CLIENTS:
                        _SSE_CLIENTS.remove(client_q)
                    _UI_SSE_CLIENTS.discard(client_q)
                    no_clients = not _SSE_CLIENTS
                if no_clients:
                    _schedule_idle_memory_reclaim()
            return

        if path == "/api/ping":
            self.send_json({"status": "ok"})
            return

        if path == "/api/open-ui":
            if open_or_restore_ui():
                self.send_json({"status": "ui_restored"})
            else:
                self.send_json({"status": "ui_unresponsive"}, status_code=503)
            return

        if path == "/api/status":
            force = qs.get("refresh", ["0"])[0] == "1"
            status_data = self.build_status_payload(force_refresh=force)
            self.send_json(status_data)
            return

        if path == "/api/refresh-quotas":
            mode = get_setting("quota_polling_mode", "manual_active")
            if mode == "off":
                self.send_json({
                    "ok": False,
                    "mode": "off",
                    "error": "Local-Only Safe Mode is active. Change Quota Refresh Mode in Settings to refresh quotas.",
                })
                return

            force = qs.get("force", ["1"])[0] == "1"
            target_email = (qs.get("email", [""])[0] or "").strip()
            refresh_err = ""
            if target_email:
                if target_email not in get_saved_accounts(allow_cred_read=True):
                    self.send_json({"ok": False, "error": "Account not found"}, status_code=404)
                    return
                single_res = fetch_single_account_quota(target_email, force_refresh=force)
                if isinstance(single_res, dict) and single_res.get("error"):
                    refresh_err = str(single_res["error"])
            else:
                active = get_active_email(allow_cred_read=True)
                if active and active != "default":
                    active_res = fetch_active_quota(active, force_refresh=force)
                    entry = active_res.get(active) if isinstance(active_res, dict) else None
                    if isinstance(entry, dict) and entry.get("error"):
                        refresh_err = str(entry["error"])

            accounts = get_saved_accounts(allow_cred_read=True)
            quotas = get_cached_quotas(accounts, include_meta=True)
            if not isinstance(quotas, dict):
                quotas = {}
            user_meta = load_account_meta()
            for acc in accounts:
                if not isinstance(quotas.get(acc), dict):
                    quotas[acc] = {}
                quotas[acc]["account_meta"] = user_meta.get(acc, {})
            statuses = build_neutral_account_statuses(get_active_email(allow_cred_read=True), accounts).get("details", {})
            oc_go = {"available": False, "detected": False, "enabled": False}
            if _opencode_enabled():
                oc_go = _opencode_go_usage(force_refresh=True, allow_network=True)
            LocalApiHandler.cached_status = None
            broadcast_status_event()
            payload = {
                "ok": not bool(refresh_err),
                "quotas": quotas,
                "statuses": statuses,
                "opencode_go_usage": oc_go,
            }
            if refresh_err:
                payload["error"] = refresh_err
            self.send_json(payload)
            return

        # ---- OpenCode / DeepSeek telemetry endpoints (optional module) ----
        if path == "/api/opencode/status":
            self.send_json(_opencode_status(enabled=get_setting("enable_opencode_tracking", True)))
            return

        if path == "/api/opencode/usage":
            if not _opencode_enabled():
                self.send_json({"available": False, "detected": False, "enabled": False})
                return
            refresh = qs.get("refresh", ["0"])[0] == "1"
            payload = _opencode_go_usage(force_refresh=refresh, allow_network=True)
            if refresh:
                LocalApiHandler.cached_status = None
                broadcast_status_event()
            self.send_json(payload)
            return

        if path == "/api/opencode/summary":
            if not _opencode_enabled():
                self.send_json({"enabled": False, "source": "opencode", "totals": {}})
                return
            tr = qs.get("range", ["month"])[0]
            scope = qs.get("scope", ["all"])[0]
            model = qs.get("model", ["all"])[0]
            try:
                self.send_json(opencode_tracker.get_opencode_summary(time_range=tr, scope=scope, model_filter=model))
            except Exception as e:
                log_msg(f"[OpenCode] summary failed: {e}")
                self.send_json({"enabled": True, "source": "opencode", "totals": {}, "error": str(e)})
            return

        if path == "/api/opencode/heatmap":
            if not _opencode_enabled():
                self.send_json([])
                return
            scope = qs.get("scope", ["all"])[0]
            model = qs.get("model", ["all"])[0]
            try:
                self.send_json(opencode_tracker.get_opencode_heatmap(scope=scope, model_filter=model))
            except Exception as e:
                log_msg(f"[OpenCode] heatmap failed: {e}")
                self.send_json([])
            return

        if path == "/api/opencode/hourly":
            if not _opencode_enabled():
                self.send_json([])
                return
            tr = qs.get("range", ["month"])[0]
            scope = qs.get("scope", ["all"])[0]
            model = qs.get("model", ["all"])[0]
            try:
                self.send_json(opencode_tracker.get_opencode_hourly(time_range=tr, scope=scope, model_filter=model))
            except Exception as e:
                log_msg(f"[OpenCode] hourly failed: {e}")
                self.send_json([])
            return

        if path == "/api/opencode/sessions":
            if not _opencode_enabled():
                self.send_json([])
                return
            limit_val = qs.get("limit", ["50"])[0]
            limit = int(limit_val) if limit_val.isdigit() else 50
            scope = qs.get("scope", ["all"])[0]
            inc_sub = qs.get("include_subagents", ["1"])[0] != "0"
            try:
                self.send_json(opencode_tracker.get_opencode_sessions(limit=limit, scope=scope, include_subagents=inc_sub))
            except Exception as e:
                log_msg(f"[OpenCode] sessions failed: {e}")
                self.send_json([])
            return

        if path == "/api/opencode/turns":
            if not _opencode_enabled():
                self.send_json([])
                return
            sid = qs.get("session_id", [""])[0]
            limit_val = qs.get("limit", ["150"])[0]
            limit = int(limit_val) if limit_val.isdigit() else 150
            if not sid:
                self.send_json([])
                return
            try:
                self.send_json(opencode_tracker.get_opencode_session_turns(sid, limit=limit))
            except Exception as e:
                log_msg(f"[OpenCode] turns failed: {e}")
                self.send_json([])
            return

        if path == "/api/tokens/summary":
            tr = qs.get("range", ["month"])[0]
            acc = qs.get("account", ["all"])[0]
            scope = qs.get("scope", ["all"])[0]
            model = qs.get("model", ["all"])[0]
            src = qs.get("source", ["antigravity"])[0]
            if src not in ("antigravity", "opencode", "combined"):
                src = "antigravity"
            if src != "antigravity" and not _opencode_enabled():
                src = "antigravity"
            if src == "antigravity":
                summary = get_token_summary(time_range=tr, account=acc)
            else:
                try:
                    oc_summary = opencode_tracker.get_opencode_summary(time_range=tr, scope=scope, model_filter=model)
                    if src == "combined":
                        ag_summary = get_token_summary(time_range=tr, account=acc)
                        summary = opencode_tracker.merge_combined_summary(ag_summary, oc_summary)
                    else:
                        summary = oc_summary
                except Exception as e:
                    log_msg(f"[OpenCode] summary fallback to Antigravity: {e}")
                    summary = get_token_summary(time_range=tr, account=acc)
            self.send_json(summary)
            return

        if path == "/api/tokens/heatmap":
            acc = qs.get("account", ["all"])[0]
            scope = qs.get("scope", ["all"])[0]
            model = qs.get("model", ["all"])[0]
            src = qs.get("source", ["antigravity"])[0]
            if src not in ("antigravity", "opencode", "combined"):
                src = "antigravity"
            if src != "antigravity" and not _opencode_enabled():
                src = "antigravity"
            if src == "antigravity":
                heatmap = get_daily_heatmap(account=acc)
            else:
                try:
                    oc_heatmap = opencode_tracker.get_opencode_heatmap(scope=scope, model_filter=model)
                    if src == "combined":
                        heatmap = opencode_tracker.merge_combined_heatmap(get_daily_heatmap(account=acc), oc_heatmap)
                    else:
                        heatmap = oc_heatmap
                except Exception as e:
                    log_msg(f"[OpenCode] heatmap fallback to Antigravity: {e}")
                    heatmap = get_daily_heatmap(account=acc)
            self.send_json(heatmap)
            return

        if path == "/api/tokens/hourly":
            tr = qs.get("range", ["month"])[0]
            acc = qs.get("account", ["all"])[0]
            scope = qs.get("scope", ["all"])[0]
            model = qs.get("model", ["all"])[0]
            src = qs.get("source", ["antigravity"])[0]
            if src not in ("antigravity", "opencode", "combined"):
                src = "antigravity"
            if src != "antigravity" and not _opencode_enabled():
                src = "antigravity"
            if src == "antigravity":
                hourly = get_hourly_productivity(account=acc, range_key=tr)
            else:
                try:
                    oc_hourly = opencode_tracker.get_opencode_hourly(time_range=tr, scope=scope, model_filter=model)
                    if src == "combined":
                        hourly = opencode_tracker.merge_combined_hourly(
                            get_hourly_productivity(account=acc, range_key=tr), oc_hourly
                        )
                    else:
                        hourly = oc_hourly
                except Exception as e:
                    log_msg(f"[OpenCode] hourly fallback to Antigravity: {e}")
                    hourly = get_hourly_productivity(account=acc, range_key=tr)
            self.send_json(hourly)
            return

        if path == "/api/context-mode/stats":
            stats = get_context_mode_stats()
            self.send_json(stats)
            return

        if path == "/api/agy-fast/stats":
            stats = get_agy_fast_stats()
            self.send_json(stats)
            return

        if path == "/api/sessions/context-stats":
            acc = qs.get("account", ["all"])[0]
            limit_val = qs.get("limit", ["50"])[0]
            limit = int(limit_val) if limit_val.isdigit() else 50
            stats = get_context_stats(account=acc, limit=limit)
            self.send_json(stats)
            return

        if path == "/api/sessions/recent":
            acc = qs.get("account", ["all"])[0]
            limit_val = qs.get("limit", ["25"])[0]
            limit = int(limit_val) if limit_val.isdigit() else 25
            inc_sub = qs.get("include_subagents", ["0"])[0] == "1"
            src = qs.get("source", ["antigravity"])[0]
            scope = qs.get("scope", ["all"])[0]
            if src not in ("antigravity", "opencode", "all"):
                src = "antigravity"
            if src != "antigravity" and not _opencode_enabled():
                src = "antigravity"
            sessions = []
            if src == "antigravity":
                sessions = get_recent_sessions(limit=limit, account=acc, include_subagents=inc_sub)
            else:
                try:
                    if src == "opencode":
                        sessions = opencode_tracker.get_opencode_sessions(
                            limit=limit, scope=scope, include_subagents=inc_sub
                        )
                    else:
                        ag_sessions = get_recent_sessions(limit=limit, account=acc, include_subagents=inc_sub)
                        for s in ag_sessions:
                            s["source"] = "antigravity"
                        oc_sessions = opencode_tracker.get_opencode_sessions(
                            limit=limit, scope=scope, include_subagents=inc_sub
                        )
                        merged = list(ag_sessions) + list(oc_sessions)
                        merged.sort(key=lambda s: str(s.get("last_turn") or ""), reverse=True)
                        sessions = merged[:limit]
                except Exception as e:
                    log_msg(f"[OpenCode] sessions fallback to Antigravity: {e}")
                    sessions = get_recent_sessions(limit=limit, account=acc, include_subagents=inc_sub)
            self.send_json(sessions)
            return

        if path == "/api/sessions/turns":
            sid = qs.get("session_id", [""])[0]
            limit_val = qs.get("limit", ["50"])[0]
            limit = int(limit_val) if limit_val.isdigit() else 50
            src = qs.get("source", [""])[0]
            if src not in ("antigravity", "opencode"):
                src = "opencode" if (sid.startswith("ses_") and _opencode_enabled()) else "antigravity"
            if src == "opencode" and not _opencode_enabled():
                src = "antigravity"
            if src == "opencode":
                try:
                    turns = opencode_tracker.get_opencode_session_turns(sid, limit=max(limit, 150))
                except Exception as e:
                    log_msg(f"[OpenCode] turns fallback: {e}")
                    turns = []
            else:
                turns = get_session_turns(session_id=sid, limit=limit)
            self.send_json(turns)
            return

        if path == "/api/update/status":
            self.send_json(_get_public_update_status())
            return

        if path == "/api/backup/db":
            res = backup_sqlite_db()
            self.send_json(res)
            return

        if path == "/api/export/report":
            tr = qs.get("range", ["month"])[0]
            acc = qs.get("account", ["all"])[0]
            html_content = generate_executive_html_report(time_range=tr, account=acc)
            body = html_content.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Disposition", f"inline; filename=executive_report_{tr}_{datetime.now().strftime('%Y%m%d')}.html")
            self.send_header("Content-Length", str(len(body)))
            self._add_safe_cors_headers()
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/tokens/export":
            fmt_type = qs.get("format", ["json"])[0]
            tr = qs.get("range", ["month"])[0]
            acc = qs.get("account", ["all"])[0]
            scope = qs.get("scope", ["all"])[0]
            model = qs.get("model", ["all"])[0]
            src = qs.get("source", ["antigravity"])[0]
            if src not in ("antigravity", "opencode", "combined"):
                src = "antigravity"
            if src != "antigravity" and not _opencode_enabled():
                src = "antigravity"

            ag_events = get_all_events(time_range=tr, account=acc)
            oc_events = []
            if src != "antigravity":
                try:
                    oc_events = opencode_tracker.get_opencode_export_events(
                        time_range=tr, scope=scope, model_filter=model
                    )
                except Exception as e:
                    log_msg(f"[OpenCode] export fallback to Antigravity: {e}")
                    src = "antigravity"
                    oc_events = []

            if src == "opencode":
                events = [dict(e, source="opencode") for e in oc_events]
            elif src == "combined":
                events = [dict(e, source="antigravity") for e in ag_events]
                events += [dict(e, source="opencode") for e in oc_events]
                events.sort(key=lambda e: str(e.get("created_at") or ""), reverse=True)
            else:
                events = ag_events

            if fmt_type == "csv":
                import io, csv
                output = io.StringIO()
                output.write('\ufeff')  # UTF-8 BOM for Excel
                writer = csv.writer(output)
                if src == "antigravity":
                    writer.writerow(["ID", "Session ID", "Created At", "Day", "Account", "Model", "Input Tokens", "Output Tokens", "Cache Read Tokens", "Total Tokens"])
                    for e in events:
                        writer.writerow([e["id"], e["session_id"], e["created_at"], e["day"], e["account"], e["model"], e["input_tokens"], e["output_tokens"], e["cache_read_tokens"], e["total_tokens"]])
                else:
                    writer.writerow(["ID", "Session ID", "Created At", "Day", "Account", "Source", "Model", "Input Tokens", "Output Tokens", "Reasoning Tokens", "Cache Read Tokens", "Total Tokens", "Decode Tok/s", "TTFT (s)"])
                    for e in events:
                        writer.writerow([
                            e.get("id", ""), e.get("session_id", ""), e.get("created_at", ""), e.get("day", ""),
                            e.get("account", ""), e.get("source", src), e.get("model", ""),
                            e.get("input_tokens", 0) or 0, e.get("output_tokens", 0) or 0,
                            e.get("reasoning_tokens", 0) or 0, e.get("cache_read_tokens", 0) or 0,
                            e.get("total_tokens", 0) or 0, e.get("decode_tok_s", 0) or 0, e.get("ttft_sec", 0) or 0,
                        ])
                body = output.getvalue().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f"attachment; filename=tokens_{src}_{tr}_{acc}_{datetime.now().strftime('%Y%m%d')}.csv")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            else:
                body = json.dumps(events, indent=2).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Disposition", f"attachment; filename=tokens_{src}_{tr}_{acc}_{datetime.now().strftime('%Y%m%d')}.json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        if not self.check_origin_safe():
            self.send_json({"ok": False, "error": "Cross-origin request forbidden"}, status_code=403)
            return

        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length", 0))
        post_data = {}
        if length > 0:
            try:
                post_data = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                pass

        if path == "/api/open-ui":
            if open_or_restore_ui():
                self.send_json({"status": "ui_launched"})
            else:
                self.send_json({"status": "ui_unresponsive"}, status_code=503)
            return

        if path == "/api/switch":
            email = post_data.get("email", "")
            if not email:
                self.send_json({"ok": False, "error": "Missing email"})
                return
            # Credentials are never hot-swapped under a running IDE.
            restart_ide = True
            force_switch = bool(post_data.get("force", False))
            if not force_switch and is_ai_generating():
                self.send_json({
                    "ok": False,
                    "ai_generating": True,
                    "error": "Antigravity AI is currently generating a response. Confirm to force switch."
                })
                return
            last_sw = get_last_switch_info()
            last_switch_at = float(last_sw.get("last_switch_at", 0) or 0)
            if not force_switch and last_switch_at > 0 and (time.time() - last_switch_at) < RAPID_SWITCH_WINDOW_SEC:
                self.send_json({
                    "ok": False,
                    "rapid_switch": True,
                    "seconds_since_last": int(time.time() - last_switch_at),
                    "error": "You switched accounts recently. Confirm to switch again.",
                })
                return
            log_msg(f"Manual switch request to: {email} (restart Antigravity IDE: {restart_ide})")
            res = switch_to_account(email, restart_ide=restart_ide)
            if res.get("ok"):
                log_msg(f"Switched successfully to: {email} (IDE restarted: {res.get('restarted')})")
                LocalApiHandler.cached_status = None
                broadcast_status_event()
                if TRAY_MENU_UPDATE_CB:
                    try:
                        TRAY_MENU_UPDATE_CB()
                    except Exception:
                        pass
                _maybe_trigger_active_quota_refresh(reason="switch", min_interval=0.0, force=True, active_email=email)
            self.send_json(res)
            return

        if path == "/api/sign-out":
            force_signout = bool(post_data.get("force", False))
            if not force_signout and is_ai_generating():
                self.send_json({
                    "ok": False,
                    "ai_generating": True,
                    "error": "Antigravity AI is currently generating a response. Confirm to sign out anyway.",
                })
                return
            log_msg("Clean sign-out of the official Antigravity session requested.")
            try:
                res = sign_out_antigravity(relaunch=True)
            except Exception as e:
                log_msg(f"Sign-out failed: {e}")
                self.send_json({"ok": False, "error": str(e)}, status_code=500)
                return
            if res.get("ok"):
                LocalApiHandler.cached_status = None
                broadcast_status_event()
                if TRAY_MENU_UPDATE_CB:
                    try:
                        TRAY_MENU_UPDATE_CB()
                    except Exception:
                        pass
            self.send_json(res)
            return

        if path == "/api/delete":
            email = post_data.get("email", "").strip()
            if not email:
                self.send_json({"ok": False, "error": "Missing account email"}, status_code=400)
                return
            allow_cred = get_setting("quota_polling_mode", "manual_active") != "off"
            if email == get_active_email(allow_cred_read=allow_cred):
                self.send_json({"ok": False, "error": "Cannot remove the currently active account. Switch accounts first."}, status_code=400)
                return
            target_dir = get_account_dir(email)
            if not target_dir:
                self.send_json({"ok": False, "error": "Invalid account identifier"}, status_code=400)
                return
            if os.path.exists(target_dir):
                shutil.rmtree(target_dir, ignore_errors=True)
                log_msg(f"Removed account: {email}")
            LocalApiHandler.cached_status = None
            with _QUOTA_LOCK:
                _QUOTA_CACHE.pop(email, None)
                _QUOTA_CACHE_TIME.pop(email, None)
            save_quota_disk_cache()
            broadcast_status_event()
            self.send_json({"ok": True})
            return

        if path == "/api/clean-cache":
            cleaned = clear_session_cache()
            log_msg(f"Cleaned {cleaned} session lock/cache files.")
            LocalApiHandler.cached_status = None
            broadcast_status_event()
            self.send_json({"ok": True, "cleaned": cleaned})
            return

        if path == "/api/clear-logs":
            try:
                with _LOG_LOCK:
                    with open(LOG_FILE, "w", encoding="utf-8") as f:
                        f.write("")
            except Exception:
                pass
            LocalApiHandler.cached_status = None
            broadcast_status_event()
            self.send_json({"ok": True})
            return

        if path == "/api/antigravity/restart":
            log_msg("Manual Antigravity IDE restart requested from Control Center.")
            if is_antigravity_updater_running():
                self.send_json(
                    {
                        "ok": False,
                        "error": "Official Antigravity update installer is currently running. Please wait a few seconds and try again.",
                    },
                    status_code=409,
                )
                return
            ok = False
            try:
                ok = bool(restart_antigravity())
            except Exception as e:
                log_msg(f"Failed to restart Antigravity IDE: {e}")
                self.send_json({"ok": False, "error": str(e)}, status_code=500)
                return
            if ok:
                LocalApiHandler.cached_status = None
                broadcast_status_event()
                self.send_json({"ok": True})
            else:
                self.send_json({"ok": False, "error": "Antigravity executable not found."}, status_code=404)
            return

        if path == "/api/settings":
            new_settings = update_settings(post_data)
            changed_keys = ", ".join(
                f"{k}={new_settings.get(k)}" for k in (post_data or {}) if k in _DEFAULT_SETTINGS
            )
            if changed_keys:
                log_msg(f"Updated settings: {changed_keys}")
            LocalApiHandler.cached_status = None
            if HUD_UPDATE_CB:
                try:
                    HUD_UPDATE_CB()
                except Exception:
                    pass
            if TRAY_MENU_UPDATE_CB:
                try:
                    TRAY_MENU_UPDATE_CB()
                except Exception:
                    pass
            broadcast_status_event()
            self.send_json({"ok": True, "settings": new_settings})
            return

        if path == "/api/account-meta":
            email = (post_data.get("email") or "").strip()
            allow_cred = get_setting("quota_polling_mode", "manual_active") != "off"
            if not email or email not in get_saved_accounts(allow_cred_read=allow_cred):
                self.send_json({"error": "Account not found"}, status_code=404)
                return
            try:
                updated = update_account_meta(
                    email,
                    custom_plan=post_data.get("custom_plan"),
                    sub_end_date=post_data.get("sub_end_date"),
                    sub_recurring=post_data.get("sub_recurring"),
                    hidden=post_data.get("hidden"),
                )
            except ValueError as e:
                self.send_json({"error": str(e)}, status_code=400)
                return
            LocalApiHandler.cached_status = None
            broadcast_status_event()
            self.send_json({"ok": True, "account_meta": updated})
            return

        if path == "/api/import-active":
            try:
                saved = save_active_credential()
                if saved:
                    LocalApiHandler.cached_status = None
                    log_msg(f"Imported current Antigravity credential: {saved}")
                    self.send_json({"ok": True, "imported": saved})
                else:
                    self.send_json({"ok": False, "error": "No active credential found in Windows Credential Manager"})
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)})
            return

        if path == "/api/backup/db":
            res = backup_sqlite_db()
            if res.get("ok") and res.get("path"):
                _reveal_in_explorer(res["path"])
            self.send_json(res)
            return

        if path == "/api/update/check":
            _start_update_check(silent=False)
            self.send_json({"ok": True, "update": _get_public_update_status()})
            return

        if path == "/api/update/download":
            res = _start_update_download()
            self.send_json(res, status_code=200 if res.get("ok") else 400)
            return

        if path == "/api/update/cancel":
            _UPDATE_CANCEL_EVENT.set()
            self.send_json({"ok": True})
            return

        if path == "/api/update/install":
            if not is_frozen():
                self.send_json(
                    {"ok": False, "error": "In-app installation is disabled when running from source (dev mode)."},
                    status_code=400,
                )
                return
            with _UPDATE_LOCK:
                verified_path_str = _UPDATE_INTERNAL.get("verified_installer_path") or ""
            try:
                from pathlib import Path
                verified_path = Path(verified_path_str).resolve() if verified_path_str else None
                upd_dir = updates_dir().resolve()
                if not verified_path or verified_path.parent != upd_dir or not verified_path.is_file():
                    self.send_json(
                        {"ok": False, "error": "No verified update installer is ready to install."},
                        status_code=400,
                    )
                    return
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, status_code=400)
                return

            self.send_json({"ok": True})

            def _install_and_exit():
                time.sleep(0.15)
                close_ui_window_if_open()
                release_daemon_mutex()
                try:
                    updater.launch_installer(verified_path)
                except Exception as e:
                    log_msg(f"[Updater] Failed to launch installer: {e}")
                    return
                if QUIT_DAEMON_CB:
                    try:
                        QUIT_DAEMON_CB()
                        time.sleep(0.6)
                    except Exception:
                        pass
                else:
                    time.sleep(0.2)
                os._exit(0)

            threading.Thread(target=_install_and_exit, daemon=True, name="UpdateInstallerLauncher").start()
            return

        if path == "/api/daemon/quit":
            self.send_json({"ok": True})
            def _graceful_quit():
                close_ui_window_if_open()
                release_daemon_mutex()
                if QUIT_DAEMON_CB:
                    try:
                        QUIT_DAEMON_CB()
                        time.sleep(1.2)
                    except Exception:
                        pass
                else:
                    time.sleep(0.2)
                os._exit(0)
            threading.Thread(target=_graceful_quit, daemon=True).start()
            return

        # Window controls fallbacks (normally intercepted client-side by QWebEngine)
        if path in ("/api/window/drag", "/api/window/minimize", "/api/window/maximize", "/api/window/close", "/api/window/quit"):
            self.send_json({"ok": True})
            return

        self.send_response(404)
        self.end_headers()

    def build_status_payload(self, force_refresh=False):
        """Build the status payload strictly from local caches.

        Never fires synchronous or parallel Google HTTP calls: uncached or stale
        accounts simply return cached/empty quota data immediately.
        """
        global _IS_REFRESHING_BG, _OC_USAGE_REFRESHING
        now = time.time()
        if not force_refresh and LocalApiHandler.cached_status and (now - LocalApiHandler.last_status_fetch < 3.0):
            return LocalApiHandler.cached_status

        mode = get_setting("quota_polling_mode", "manual_active")
        allow_cred = (mode != "off")

        active = get_active_email(allow_cred_read=allow_cred)
        accounts = get_saved_accounts(allow_cred_read=allow_cred)

        # Pure local read (memory + quotas_cache.json). Zero network calls.
        quotas = get_cached_quotas(accounts, include_meta=True)
        if not isinstance(quotas, dict):
            quotas = {}
        user_meta = load_account_meta()
        for acc in accounts:
            if not isinstance(quotas.get(acc), dict):
                quotas[acc] = {}
            quotas[acc]["account_meta"] = user_meta.get(acc, {})

        # Opt-in live ACTIVE-account-only background refresh (single account, never a fan-out).
        if mode == "active_auto_5m" and active and active != "default":
            _maybe_trigger_active_quota_refresh(reason="status", active_email=active)

        statuses = build_neutral_account_statuses(active, accounts).get("details", {})

        logs = read_recent_logs(max_lines=30)

        burn_rate_val = 0.0
        burn_rate_sec = 0.0
        try:
            fast_br_fn = getattr(_token_tracker_mod, "get_burn_rate_fast", None)
            if get_token_summary is _ORIG_GET_TOKEN_SUMMARY and callable(fast_br_fn):
                br = fast_br_fn(account=active) or {}
            else:
                tok_sum = get_token_summary(time_range="today", account=active) or {}
                br = tok_sum.get("burn_rate", {}) if isinstance(tok_sum, dict) else {}
            burn_rate_val = br.get("tokens_per_min", 0.0)
            burn_rate_sec = br.get("tokens_per_sec", 0.0)
        except Exception:
            pass

        oc_enabled = get_setting("enable_opencode_tracking", True)
        oc_go = _opencode_go_usage(force_refresh=False, allow_network=False, allow_cold_local_scan=False)
        payload = {
            "active": active,
            "accounts": accounts,
            "quotas": quotas,
            "statuses": statuses,
            "logs": logs,
            "burn_rate": burn_rate_val,
            "tokens_per_sec": burn_rate_sec,
            "quota_polling_mode": mode,
            "enable_floating_hud": get_setting("enable_floating_hud", True),
            "enable_opencode_tracking": oc_enabled,
            "opencode": _opencode_status(enabled=oc_enabled),
            "opencode_go_usage": oc_go,
            "legacy_patch": get_legacy_patch_status(),
            "last_switch": get_last_switch_info(),
            "settings": load_settings(),
        }
        LocalApiHandler.cached_status = payload
        LocalApiHandler.last_status_fetch = now

        _needs_cred_refresh = bool(
            oc_go.get("has_credentials")
            and (force_refresh or oc_go.get("loading") or oc_go.get("needs_refresh") or oc_go.get("stale"))
        )
        _needs_local_warm = bool(oc_go.get("local_loading"))
        if oc_go.get("available") and (_needs_cred_refresh or _needs_local_warm) and not _OC_USAGE_REFRESHING:
            _OC_USAGE_REFRESHING = True

            def _bg_go_usage(do_net=_needs_cred_refresh):
                global _OC_USAGE_REFRESHING
                try:
                    _opencode_go_usage(
                        force_refresh=bool(do_net),
                        allow_network=bool(do_net),
                        allow_cold_local_scan=True,
                    )
                    LocalApiHandler.cached_status = None
                    broadcast_status_event()
                finally:
                    _OC_USAGE_REFRESHING = False

            threading.Thread(target=_bg_go_usage, daemon=True).start()

        return payload

class ReusableThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True

def run_server(server=None):
    try:
        if server is None:
            server = ReusableThreadingServer(("127.0.0.1", PORT), LocalApiHandler)
        log_msg(f"Antigravity Control Center server started on http://127.0.0.1:{PORT}")
        server.serve_forever()
    except Exception as e:
        log_msg(f"Server listen error on port {PORT}: {e}")

UI_MUTEX_NAME = "Local\\AntigravityControlCenterUI"
_DAEMON_MUTEX_HANDLE = None
_UI_MUTEX_HANDLE = None
_UI_LAUNCH_LOCK = threading.Lock()
_UI_PROC = None
_UI_LAST_LAUNCH = 0.0
_UI_STARTED_HIDDEN = False
_UI_PREWARM_DELAY_MS = 6000


def _get_kernel32():
    """Return a kernel32 handle with 64-bit safe HANDLE argtypes/restypes."""
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool
    return kernel32


def acquire_daemon_mutex():
    """Atomically acquires the daemon mutex. Returns False if another daemon already holds it."""
    global _DAEMON_MUTEX_HANDLE
    if _DAEMON_MUTEX_HANDLE:
        return True
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = _get_kernel32()
            handle = kernel32.CreateMutexW(None, False, DAEMON_MUTEX_NAME)
            err = ctypes.get_last_error()
            if not handle or err == 183:  # ERROR_ALREADY_EXISTS
                if handle:
                    kernel32.CloseHandle(ctypes.c_void_p(handle))
                return False
            _DAEMON_MUTEX_HANDLE = handle
        except Exception:
            pass
    return True


def release_daemon_mutex():
    """Safely closes the daemon mutex handle if owned by this process."""
    global _DAEMON_MUTEX_HANDLE
    handle = _DAEMON_MUTEX_HANDLE
    _DAEMON_MUTEX_HANDLE = None
    if handle and os.name == "nt":
        try:
            import ctypes
            kernel32 = _get_kernel32()
            kernel32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:
            pass


def acquire_ui_mutex():
    """Returns True if this process owns the UI mutex, False if another --ui is already running."""
    global _UI_MUTEX_HANDLE
    if _UI_MUTEX_HANDLE:
        return True
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = _get_kernel32()
            handle = kernel32.CreateMutexW(None, False, UI_MUTEX_NAME)
            err = ctypes.get_last_error()
            if not handle or err == 183:  # ERROR_ALREADY_EXISTS
                if handle:
                    kernel32.CloseHandle(ctypes.c_void_p(handle))
                return False
            _UI_MUTEX_HANDLE = handle
        except Exception:
            pass
    return True


def release_ui_mutex():
    """Safely closes the UI mutex handle if owned by this process."""
    global _UI_MUTEX_HANDLE
    handle = _UI_MUTEX_HANDLE
    _UI_MUTEX_HANDLE = None
    if handle and os.name == "nt":
        try:
            import ctypes
            kernel32 = _get_kernel32()
            kernel32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:
            pass


def _trim_working_set():
    """Trims idle pages from the current process working set on 64-bit Windows."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi = ctypes.windll.psapi
            psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
            psapi.EmptyWorkingSet.restype = wintypes.BOOL
            psapi.EmptyWorkingSet(k32.GetCurrentProcess())
        except Exception:
            pass


def _trim_process_tree_working_set():
    """Trims working set of the current process and all descendant processes (e.g. QtWebEngineProcess)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        class _PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        k32 = ctypes.windll.kernel32
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        psapi = ctypes.windll.psapi
        psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        psapi.EmptyWorkingSet.restype = wintypes.BOOL

        my_pid = os.getpid()
        parent_map = {}
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if snap and snap != wintypes.HANDLE(-1).value:
            try:
                entry = _PROCESSENTRY32W()
                entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
                if k32.Process32FirstW(snap, ctypes.byref(entry)):
                    while True:
                        parent_map.setdefault(int(entry.th32ParentProcessID), []).append(int(entry.th32ProcessID))
                        if not k32.Process32NextW(snap, ctypes.byref(entry)):
                            break
            finally:
                k32.CloseHandle(snap)

        descendants = []
        stack = list(parent_map.get(my_pid, []))
        seen = {my_pid}
        while stack:
            cid = stack.pop()
            if cid in seen:
                continue
            seen.add(cid)
            descendants.append(cid)
            stack.extend(parent_map.get(cid, []))

        for cid in descendants:
            h = k32.OpenProcess(0x0500, False, cid)  # PROCESS_SET_QUOTA | PROCESS_QUERY_INFORMATION
            if h:
                try:
                    psapi.EmptyWorkingSet(h)
                finally:
                    k32.CloseHandle(h)
    except Exception:
        pass
    _trim_working_set()


def _cancel_idle_memory_reclaim():
    """Cancel any pending post-UI idle cache eviction when a UI client reconnects."""
    global _IDLE_RECLAIM_TIMER
    with _IDLE_RECLAIM_LOCK:
        if _IDLE_RECLAIM_TIMER is not None:
            try:
                _IDLE_RECLAIM_TIMER.cancel()
            except Exception:
                pass
            _IDLE_RECLAIM_TIMER = None


def _perform_idle_memory_reclaim():
    """Evict heavy analytics caches and trim working set when no UI window is open."""
    global _IDLE_RECLAIM_TIMER
    with _IDLE_RECLAIM_LOCK:
        _IDLE_RECLAIM_TIMER = None
    with _SSE_LOCK:
        if _SSE_CLIENTS:
            return
    try:
        if opencode_tracker is not None:
            evict_oc = getattr(opencode_tracker, "evict_cache", None)
            if callable(evict_oc):
                evict_oc()
    except Exception:
        pass
    try:
        evict_tt = getattr(_token_tracker_mod, "evict_caches", None)
        if callable(evict_tt):
            evict_tt()
    except Exception:
        pass
    try:
        LocalApiHandler._static_cache.clear()
        LocalApiHandler._static_gzip_cache.clear()
        LocalApiHandler._static_etag_cache.clear()
    except Exception:
        pass
    try:
        gc.collect()
    except Exception:
        pass
    _trim_working_set()


def _schedule_idle_memory_reclaim(delay=_IDLE_RECLAIM_DELAY_SEC):
    """Schedule idle cache eviction + 64-bit working set trim after UI closes."""
    global _IDLE_RECLAIM_TIMER
    with _IDLE_RECLAIM_LOCK:
        if _IDLE_RECLAIM_TIMER is not None:
            try:
                _IDLE_RECLAIM_TIMER.cancel()
            except Exception:
                pass
        t = threading.Timer(float(delay), _perform_idle_memory_reclaim)
        t.daemon = True
        t.name = "IdleMemoryReclaim"
        _IDLE_RECLAIM_TIMER = t
        t.start()


def is_daemon_alive():
    """Instant (~0.01ms) daemon check using Windows Named Mutex, with fast socket fallback."""
    if os.name == "nt":
        try:
            import ctypes
            SYNCHRONIZE = 0x00100000
            h = ctypes.windll.kernel32.OpenMutexW(SYNCHRONIZE, False, DAEMON_MUTEX_NAME)
            if h:
                ctypes.windll.kernel32.CloseHandle(h)
                return True
            return False
        except Exception:
            pass
    try:
        import socket
        with socket.create_connection(("127.0.0.1", PORT), timeout=0.15):
            return True
    except Exception:
        return False


def is_server_ready():
    """Fast TCP readiness check (non-blocking 80ms timeout)."""
    try:
        import socket
        with socket.create_connection(("127.0.0.1", PORT), timeout=0.08):
            return True
    except Exception:
        return False


def force_bring_to_front(hwnd):
    """Brings a Qt window above the foreground app (e.g. Antigravity IDE) without AttachThreadInput deadlocks."""
    if not hwnd:
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        else:
            user32.ShowWindow(hwnd, 5)  # SW_SHOW
        SWP_SHOW = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
        SWP_KEEP = 0x0001 | 0x0002 | 0x0010  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
        # Elevate above current foreground window, switch focus, then release topmost shortly after
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, SWP_SHOW)  # HWND_TOPMOST
        try:
            user32.SwitchToThisWindow(hwnd, True)
        except Exception:
            pass
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)

        def _drop_topmost():
            time.sleep(0.12)
            try:
                user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, SWP_KEEP)  # HWND_NOTOPMOST
            except Exception:
                pass

        threading.Thread(target=_drop_topmost, daemon=True).start()
    except Exception:
        pass


def _find_ui_hwnd():
    if os.name != "nt":
        return 0
    try:
        import ctypes
        return int(ctypes.windll.user32.FindWindowW(None, "Antigravity Control Center") or 0)
    except Exception:
        return 0


_PID_BASENAME_CACHE = {}
_IGNORED_OCCLUDER_CLASSES = frozenset(("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"))
_ALT_TAB_SWITCHER_CLASSES = frozenset((
    "XamlExplorerHostIslandWindow",
    "MultitaskingViewFrame",
    "TaskSwitcherWnd",
    "TaskSwitcherOverlayWnd",
    "ForegroundStaging",
))
_ALWAYS_HIDE_SWITCHER_CLASSES = frozenset((
    "MultitaskingViewFrame",
    "TaskSwitcherWnd",
    "TaskSwitcherOverlayWnd",
))
_HUD_FOLLOW_INTERVAL_MS = 500
_HUD_IDLE_INTERVAL_MS = 1200
_HUD_SETTLE_DELAYS_MS = (16, 55, 130, 260)
_HUD_SWITCHEND_DELAY_MS = 25
_HUD_ALT_TAB_MAX_AGE_S = 15.0
_HUD_OTHER_DRAG_SYNC_COOLDOWN_S = 0.025
if os.name == "nt":
    import ctypes as _hud_ctypes
    from ctypes import wintypes as _hud_wintypes

    class _HUD_RECT(_hud_ctypes.Structure):
        _fields_ = [
            ("left", _hud_wintypes.LONG),
            ("top", _hud_wintypes.LONG),
            ("right", _hud_wintypes.LONG),
            ("bottom", _hud_wintypes.LONG),
        ]

    _HUD_WNDENUMPROC = _hud_ctypes.WINFUNCTYPE(_hud_wintypes.BOOL, _hud_wintypes.HWND, _hud_wintypes.LPARAM)
    _HUD_WINEVENTPROC = _hud_ctypes.WINFUNCTYPE(
        None,
        _hud_wintypes.HANDLE,
        _hud_wintypes.DWORD,
        _hud_wintypes.HWND,
        _hud_wintypes.LONG,
        _hud_wintypes.LONG,
        _hud_wintypes.DWORD,
        _hud_wintypes.DWORD,
    )
    try:
        _HUD_USER32 = _hud_ctypes.WinDLL("user32", use_last_error=False)
        _HUD_USER32.SetWinEventHook.argtypes = [
            _hud_wintypes.DWORD,
            _hud_wintypes.DWORD,
            _hud_wintypes.HMODULE,
            _HUD_WINEVENTPROC,
            _hud_wintypes.DWORD,
            _hud_wintypes.DWORD,
            _hud_wintypes.DWORD,
        ]
        _HUD_USER32.SetWinEventHook.restype = _hud_wintypes.HANDLE
        _HUD_USER32.UnhookWinEvent.argtypes = [_hud_wintypes.HANDLE]
        _HUD_USER32.UnhookWinEvent.restype = _hud_wintypes.BOOL
        _HUD_USER32.GetForegroundWindow.argtypes = []
        _HUD_USER32.GetForegroundWindow.restype = _hud_wintypes.HWND
        _HUD_USER32.GetAsyncKeyState.argtypes = [_hud_ctypes.c_int]
        _HUD_USER32.GetAsyncKeyState.restype = _hud_ctypes.c_short
        _HUD_USER32.IsWindowVisible.argtypes = [_hud_wintypes.HWND]
        _HUD_USER32.IsWindowVisible.restype = _hud_wintypes.BOOL
        _HUD_USER32.IsIconic.argtypes = [_hud_wintypes.HWND]
        _HUD_USER32.IsIconic.restype = _hud_wintypes.BOOL
        _HUD_USER32.GetWindowLongW.argtypes = [_hud_wintypes.HWND, _hud_ctypes.c_int]
        _HUD_USER32.GetWindowLongW.restype = _hud_wintypes.LONG
        _HUD_USER32.GetWindowRect.argtypes = [_hud_wintypes.HWND, _hud_ctypes.POINTER(_HUD_RECT)]
        _HUD_USER32.GetWindowRect.restype = _hud_wintypes.BOOL
        _HUD_USER32.GetWindowThreadProcessId.argtypes = [_hud_wintypes.HWND, _hud_ctypes.POINTER(_hud_wintypes.DWORD)]
        _HUD_USER32.GetWindowThreadProcessId.restype = _hud_wintypes.DWORD
        _HUD_USER32.GetClassNameW.argtypes = [_hud_wintypes.HWND, _hud_wintypes.LPWSTR, _hud_ctypes.c_int]
        _HUD_USER32.GetClassNameW.restype = _hud_ctypes.c_int
        _HUD_USER32.GetWindow.argtypes = [_hud_wintypes.HWND, _hud_wintypes.UINT]
        _HUD_USER32.GetWindow.restype = _hud_wintypes.HWND
        _HUD_USER32.GetAncestor.argtypes = [_hud_wintypes.HWND, _hud_wintypes.UINT]
        _HUD_USER32.GetAncestor.restype = _hud_wintypes.HWND
        _HUD_USER32.EnumWindows.argtypes = [_HUD_WNDENUMPROC, _hud_wintypes.LPARAM]
        _HUD_USER32.EnumWindows.restype = _hud_wintypes.BOOL
    except Exception:
        _HUD_USER32 = None
    try:
        _HUD_DWMAPI = _hud_ctypes.WinDLL("dwmapi", use_last_error=False)
        _HUD_DWMAPI.DwmGetWindowAttribute.argtypes = [
            _hud_wintypes.HWND,
            _hud_wintypes.DWORD,
            _hud_ctypes.c_void_p,
            _hud_wintypes.DWORD,
        ]
        _HUD_DWMAPI.DwmGetWindowAttribute.restype = _hud_ctypes.c_long
        _HUD_DWMAPI.DwmSetWindowAttribute.argtypes = [
            _hud_wintypes.HWND,
            _hud_wintypes.DWORD,
            _hud_ctypes.c_void_p,
            _hud_wintypes.DWORD,
        ]
        _HUD_DWMAPI.DwmSetWindowAttribute.restype = _hud_ctypes.c_long
    except Exception:
        _HUD_DWMAPI = None
else:
    _HUD_RECT = None
    _HUD_WNDENUMPROC = None
    _HUD_WINEVENTPROC = None
    _HUD_USER32 = None
    _HUD_DWMAPI = None


def _get_hwnd_class_name(hwnd, user32=None):
    """Return the Win32 window class name for hwnd, or '' on error."""
    if os.name != "nt" or not hwnd:
        return ""
    u32 = user32 or _HUD_USER32
    if u32 is None:
        return ""
    try:
        buf = _hud_ctypes.create_unicode_buffer(128)
        if u32.GetClassNameW(hwnd, buf, 128) > 0:
            return buf.value
    except Exception:
        pass
    return ""


def _is_alt_key_pressed(user32=None):
    """Return True while either Alt key (VK_MENU) is currently pressed."""
    if os.name != "nt":
        return False
    u32 = user32 or _HUD_USER32
    if u32 is None:
        return False
    try:
        return bool(u32.GetAsyncKeyState(0x12) & 0x8000)
    except Exception:
        return False


def _disable_hwnd_dwm_transitions(hwnd, dwmapi=None):
    """Disable Windows DWM fade/zoom transitions on hwnd so show/hide is instant."""
    if os.name != "nt" or not hwnd:
        return False
    dwm = dwmapi or _HUD_DWMAPI
    if dwm is None:
        return False
    try:
        flag = _hud_ctypes.c_int(1)
        return dwm.DwmSetWindowAttribute(hwnd, 3, _hud_ctypes.byref(flag), _hud_ctypes.sizeof(flag)) == 0
    except Exception:
        return False


def _is_top_level_hwnd(hwnd, user32=None):
    """Return True if hwnd is a root top-level Win32 window (ignores child controls)."""
    if os.name != "nt" or not hwnd:
        return False
    u32 = user32 or _HUD_USER32
    if u32 is None:
        return False
    try:
        return int(u32.GetAncestor(hwnd, 2) or 0) == int(hwnd)  # GA_ROOT = 2
    except Exception:
        return False


def _is_hwnd_above(hwnd, target_hwnd, user32=None, max_steps=128):
    """Return True if hwnd appears higher in Win32 Z-order than target_hwnd."""
    if os.name != "nt" or not hwnd or not target_hwnd or hwnd == target_hwnd:
        return False
    u32 = user32 or _HUD_USER32
    if u32 is None:
        return False
    try:
        if int(u32.GetForegroundWindow() or 0) == int(hwnd):
            return True
        cur = int(hwnd)
        target = int(target_hwnd)
        for _ in range(max_steps):
            cur = int(u32.GetWindow(cur, 2) or 0)  # GW_HWNDNEXT = 2
            if not cur:
                return False
            if cur == target:
                return True
    except Exception:
        return False
    return False


def _filter_hud_occluder_entries(occluders, target_z, target_is_foreground=False):
    """Return [(rect, hwnd), ...] for higher-Z occluders above target_z, ignoring fading Alt+Tab overlays once foreground."""
    result = []
    for item in occluders:
        if len(item) >= 4:
            o_z, o_rect, o_cls, o_hwnd = item[0], item[1], item[2], item[3]
        elif len(item) == 3:
            o_z, o_rect, o_cls = item
            o_hwnd = 0
        else:
            o_z, o_rect = item
            o_cls = ""
            o_hwnd = 0
        if o_z >= target_z:
            continue
        if target_is_foreground and o_cls in _ALT_TAB_SWITCHER_CLASSES:
            continue
        result.append((o_rect, int(o_hwnd or 0)))
    return result


def _filter_hud_occluders(occluders, target_z, target_is_foreground=False):
    """Return higher-Z occluder rects above target_z, ignoring fading Alt+Tab overlays once target is foreground."""
    return [rect for rect, _hwnd in _filter_hud_occluder_entries(occluders, target_z, target_is_foreground=target_is_foreground)]


def _find_occluding_hwnd(pill_rect, occluder_entries):
    """Return the first occluding HWND overlapping pill_rect (or 0 if hwnd unknown), or None if not occluded."""
    pl, pt, pr, pb = pill_rect
    for rect, o_hwnd in occluder_entries:
        ol, ot, or_, ob = rect
        if min(or_, pr) > max(ol, pl) and min(ob, pb) > max(ot, pt):
            return int(o_hwnd or 0)
    return None


def _get_process_basename(pid):
    """Return lowercase executable basename for a Windows PID (bounded TTL in-memory cache)."""
    if os.name != "nt" or not pid:
        return ""
    now_mono = time.monotonic()
    cached = _PID_BASENAME_CACHE.get(pid)
    if cached is not None:
        if isinstance(cached, tuple) and len(cached) == 2:
            ts, cname = cached
            if (now_mono - ts) < 60.0:
                return cname
        elif isinstance(cached, str):
            return cached
    name = ""
    try:
        kernel32 = _hud_ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            try:
                buf = _hud_ctypes.create_unicode_buffer(512)
                size = _hud_wintypes.DWORD(512)
                if kernel32.QueryFullProcessImageNameW(handle, 0, buf, _hud_ctypes.byref(size)):
                    name = buf.value.rsplit("\\", 1)[-1].lower()
            finally:
                kernel32.CloseHandle(handle)
    except Exception:
        name = ""
    if len(_PID_BASENAME_CACHE) >= 256:
        _PID_BASENAME_CACHE.clear()
    _PID_BASENAME_CACHE[pid] = (now_mono, name)
    return name


def _get_win32_window_rect(user32, dwmapi, hwnd):
    """Return visible (left, top, right, bottom) bounds using DWM extended frame, falling back to GetWindowRect."""
    rect = _HUD_RECT()
    try:
        if dwmapi is not None and dwmapi.DwmGetWindowAttribute(hwnd, 9, _hud_ctypes.byref(rect), _hud_ctypes.sizeof(rect)) == 0:
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except Exception:
        pass
    if user32.GetWindowRect(hwnd, _hud_ctypes.byref(rect)):
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    return None


def _is_hud_target_large_enough(win_rect):
    """Return True when the Antigravity window is large enough to show the left sidebar & Settings."""
    if not win_rect:
        return False
    wl, wt, wr, wb = win_rect
    return (wr - wl) >= _MIN_HUD_TARGET_WIDTH and (wb - wt) >= _MIN_HUD_TARGET_HEIGHT


def _extract_quota_pct(quota, group_key, bucket_key="5h"):
    """Extract rounded integer remaining percentage for a quota group/bucket, or None."""
    try:
        group = (quota or {}).get(group_key) or {}
        bucket = group.get(bucket_key) or {}
        remaining = bucket.get("remaining")
        if remaining is None:
            return None
        return int(round(float(remaining)))
    except Exception:
        return None


def _format_weekly_cap(quota):
    """Return (label_text, min_pct_or_None, tooltip_text) for the weekly cap summary."""
    gw = _extract_quota_pct(quota, "gemini", "weekly")
    cw = _extract_quota_pct(quota, "claude", "weekly")
    g_delta = ((quota or {}).get("gemini") or {}).get("weekly", {}).get("resetDelta") or "--"
    c_delta = ((quota or {}).get("claude") or {}).get("weekly", {}).get("resetDelta") or "--"
    g_str = ("%d%%" % gw) if gw is not None else "--%"
    c_str = ("%d%%" % cw) if cw is not None else "--%"
    tip = "Weekly cap — Gemini: %s (%s) | Claude: %s (%s)" % (g_str, g_delta, c_str, c_delta)
    if gw is None and cw is None:
        return ("Wk --%", None, tip)
    if gw is not None and cw is not None:
        return (("Wk %d%%" % gw) if gw == cw else ("Wk %d%%/%d%%" % (gw, cw)), min(gw, cw), tip)
    val = gw if gw is not None else cw
    return ("Wk %d%%" % val, val, tip)


def _extract_quota_reset(quota, group_key, bucket_key="5h"):
    """Return (delta_str, local_target_str) for a quota group/bucket using live local clock math."""
    bucket = ((quota or {}).get(group_key) or {}).get(bucket_key) or {}
    if not isinstance(bucket, dict):
        return ("", "")
    reset_time = str(bucket.get("resetTime") or "").strip()
    if reset_time:
        delta, local_target = parse_reset_delta(reset_time)
        if delta:
            return (delta, local_target)
    delta = str(bucket.get("resetDelta") or "").strip()
    if delta == "--":
        delta = ""
    local_target = str(bucket.get("resetLocalTime") or "").strip()
    return (delta, local_target)


def _quota_pct_color(pct, healthy_color="#d4d4d8"):
    if pct is None:
        return "#8e929b"
    if pct >= 50:
        return healthy_color
    if pct >= 20:
        return "#d9a043"
    return "#e55333"


def _format_hud_bucket(prefix, quota, group_key, bucket_key="5h", healthy_color="#d4d4d8", stale_suffix=""):
    """Format one compact HUD pill label showing remaining % and reset countdown."""
    pct = _extract_quota_pct(quota, group_key, bucket_key=bucket_key)
    delta, local_target = _extract_quota_reset(quota, group_key, bucket_key=bucket_key)
    pct_str = ("%d%%%s" % (pct, stale_suffix)) if pct is not None else "--%"
    pct_color = _quota_pct_color(pct, healthy_color)
    if delta:
        rich = (
            "<span style='color:#7c8089;'>%s</span> "
            "<span style='color:%s;'>%s</span> "
            "<span style='color:#71717a; font-size:9px;'>\u00b7 %s</span>"
            % (prefix, pct_color, pct_str, html.escape(delta))
        )
        plain = "%s (%s)" % (pct_str, delta)
    else:
        rich = (
            "<span style='color:#7c8089;'>%s</span> "
            "<span style='color:%s;'>%s</span>"
            % (prefix, pct_color, pct_str)
        )
        plain = pct_str
    label_name = "Gemini 5h" if bucket_key == "5h" else "Gemini weekly"
    if delta == "Ready":
        tip = "%s: %s — Ready" % (label_name, pct_str)
    elif delta and local_target:
        tip = "%s: %s — resets in %s (%s)" % (label_name, pct_str, delta, local_target)
    elif delta:
        tip = "%s: %s — resets in %s" % (label_name, pct_str, delta)
    else:
        tip = "%s: %s" % (label_name, pct_str)
    return (rich, plain, tip, pct, delta)


def _is_rect_occluded(pill_rect, occluders):
    """Return True if any higher-Z window rectangle overlaps pill_rect."""
    pl, pt, pr, pb = pill_rect
    for ol, ot, or_, ob in occluders:
        if min(or_, pr) > max(ol, pl) and min(ob, pb) > max(ot, pt):
            return True
    return False


def _compute_hud_position(win_rect, pill_w, pill_h, anchor=_DEFAULT_HUD_ANCHOR, offset_x=-1, offset_y=-1):
    """Compute (x, y) clamped inside win_rect for the given anchor and edge offsets."""
    wl, wt, wr, wb = win_rect
    pw = max(int(pill_w), 1)
    ph = max(int(pill_h), 1)
    if offset_x is None or offset_y is None or int(offset_x) < 0 or int(offset_y) < 0:
        anchor = _DEFAULT_HUD_ANCHOR
        ox = _DEFAULT_HUD_MARGIN_X
        oy = _DEFAULT_HUD_MARGIN_Y
    else:
        if anchor not in _ALLOWED_HUD_ANCHORS:
            anchor = _DEFAULT_HUD_ANCHOR
        ox = max(0, int(offset_x))
        oy = max(0, int(offset_y))

    x = (wl + ox) if anchor.endswith("left") else (wr - pw - ox)
    y = (wt + oy) if anchor.startswith("top") else (wb - ph - oy)

    min_x = wl + 2
    max_x = max(min_x, wr - pw - 2)
    min_y = wt + 2
    max_y = max(min_y, wb - ph - 2)
    return (max(min_x, min(int(x), max_x)), max(min_y, min(int(y), max_y)))


def _compute_hud_anchor_offsets(win_rect, pill_x, pill_y, pill_w, pill_h):
    """Derive nearest corner anchor and non-negative edge offsets from a dragged pill position."""
    wl, wt, wr, wb = win_rect
    cx = pill_x + pill_w / 2.0
    cy = pill_y + pill_h / 2.0
    horiz = "left" if cx < (wl + wr) / 2.0 else "right"
    vert = "top" if cy < (wt + wb) / 2.0 else "bottom"
    ox = max(2, int(pill_x - wl)) if horiz == "left" else max(2, int(wr - pill_w - pill_x))
    oy = max(2, int(pill_y - wt)) if vert == "top" else max(2, int(wb - pill_h - pill_y))
    return (f"{vert}-{horiz}", ox, oy)


def _find_antigravity_hud_target(own_hwnd=0):
    """Locate the active visible Antigravity IDE window and higher-Z occluder rects (read-only Win32)."""
    if os.name != "nt" or _HUD_WNDENUMPROC is None or _HUD_USER32 is None:
        return None
    try:
        user32 = _HUD_USER32
        dwmapi = _HUD_DWMAPI
        fg_hwnd = int(user32.GetForegroundWindow() or 0)
        candidates = []
        occluders = []
        z_counter = [0]

        def _enum_cb(hwnd, _lparam):
            try:
                ihwnd = int(hwnd)
                if own_hwnd and ihwnd == own_hwnd:
                    return True
                if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                    return True
                if dwmapi is not None:
                    cloaked = _hud_ctypes.c_int(0)
                    if dwmapi.DwmGetWindowAttribute(hwnd, 14, _hud_ctypes.byref(cloaked), _hud_ctypes.sizeof(cloaked)) == 0:
                        if cloaked.value:
                            return True
                rect = _get_win32_window_rect(user32, dwmapi, hwnd)
                if rect is None:
                    return True
                w = rect[2] - rect[0]
                h = rect[3] - rect[1]
                if w <= 0 or h <= 0:
                    return True

                ex_style = int(user32.GetWindowLongW(hwnd, -20) or 0)
                if ex_style & 0x00000080:  # WS_EX_TOOLWINDOW
                    return True

                z_idx = z_counter[0]
                z_counter[0] = z_idx + 1

                pid = _hud_wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, _hud_ctypes.byref(pid))
                if _get_process_basename(pid.value) == "antigravity.exe":
                    if w >= 240 and h >= 140:
                        candidates.append((z_idx, ihwnd, rect))
                    return True

                if (ex_style & 0x00000020) == 0 and w >= 40 and h >= 40:  # ignore WS_EX_TRANSPARENT
                    cls_name = _get_hwnd_class_name(hwnd, user32)
                    if cls_name not in _IGNORED_OCCLUDER_CLASSES:
                        occluders.append((z_idx, rect, cls_name, ihwnd))
            except Exception:
                pass
            return True

        user32.EnumWindows(_HUD_WNDENUMPROC(_enum_cb), 0)
        if not candidates:
            return None

        chosen = candidates[0]
        for cand in candidates:
            if cand[1] == fg_hwnd:
                chosen = cand
                break
        target_z, target_hwnd, target_rect = chosen
        target_is_fg = (target_hwnd == fg_hwnd)

        switcher_active = False
        if fg_hwnd and not target_is_fg:
            fg_cls = _get_hwnd_class_name(fg_hwnd, user32)
            if fg_cls in _ALWAYS_HIDE_SWITCHER_CLASSES:
                switcher_active = True
            elif fg_cls in _ALT_TAB_SWITCHER_CLASSES:
                fg_rect = _get_win32_window_rect(user32, dwmapi, fg_hwnd)
                if fg_rect is not None and (fg_rect[2] - fg_rect[0]) >= 40 and (fg_rect[3] - fg_rect[1]) >= 40:
                    occluders.append((-1, fg_rect, fg_cls, fg_hwnd))
                else:
                    switcher_active = True

        occluder_entries = _filter_hud_occluder_entries(occluders, target_z, target_is_foreground=target_is_fg)
        return {
            "hwnd": target_hwnd,
            "rect": target_rect,
            "fg_hwnd": fg_hwnd,
            "switcher_active": switcher_active,
            "occluders": [o_rect for o_rect, _o_hwnd in occluder_entries],
            "occluder_entries": occluder_entries,
        }
    except Exception:
        return None


def _spawn_cmd(extra_args):
    if getattr(sys, "frozen", False):
        return [sys.executable] + list(extra_args)
    return [sys.executable, os.path.abspath(sys.argv[0])] + list(extra_args)


def _wait_and_reveal_prewarmed_ui(proc, timeout_sec=5.0):
    """Wait briefly for an in-flight --ui --hidden process to create its HWND, then reveal it."""
    deadline = time.time() + max(0.5, float(timeout_sec))
    while time.time() < deadline:
        hwnd = _find_ui_hwnd()
        if hwnd:
            force_bring_to_front(hwnd)
            return True
        if proc is not None and proc.poll() is not None:
            return False
        time.sleep(0.025)
    return False


def prewarm_ui_hidden():
    """Quietly pre-spawns --ui --hidden in the background so the very first Open click is instant."""
    global _UI_PROC, _UI_LAST_LAUNCH, _UI_STARTED_HIDDEN
    if _find_ui_hwnd():
        return False
    with _UI_LAUNCH_LOCK:
        if _find_ui_hwnd():
            return False
        if _UI_PROC is not None and _UI_PROC.poll() is None:
            return False
        try:
            cmd = _spawn_cmd(["--ui", "--hidden"])
            proc = subprocess.Popen(cmd, close_fds=True)
            _UI_PROC = proc
            _UI_LAST_LAUNCH = time.time()
            _UI_STARTED_HIDDEN = True

            def _watch_prewarm_exit(p):
                try:
                    p.wait()
                except Exception:
                    pass
                time.sleep(0.3)
                _trim_working_set()
                _schedule_idle_memory_reclaim()

            threading.Thread(target=_watch_prewarm_exit, args=(proc,), daemon=True).start()
            return True
        except Exception as e:
            log_msg(f"[Daemon] Failed to prewarm --ui --hidden: {e}")
            return False


def open_or_restore_ui():
    """Focuses existing --ui window (<20ms) or spawns an on-demand --ui subprocess immediately."""
    global _UI_PROC, _UI_LAST_LAUNCH, _UI_STARTED_HIDDEN

    hwnd = _find_ui_hwnd()
    if hwnd:
        _UI_STARTED_HIDDEN = False
        force_bring_to_front(hwnd)
        return True

    with _UI_LAUNCH_LOCK:
        hwnd = _find_ui_hwnd()
        if hwnd:
            _UI_STARTED_HIDDEN = False
            force_bring_to_front(hwnd)
            return True

        now = time.time()
        if _UI_PROC is not None and _UI_PROC.poll() is None:
            if (now - _UI_LAST_LAUNCH) < 8.0:
                if _UI_STARTED_HIDDEN:
                    _UI_STARTED_HIDDEN = False
                    threading.Thread(
                        target=_wait_and_reveal_prewarmed_ui,
                        args=(_UI_PROC,),
                        daemon=True,
                    ).start()
                return True
            try:
                _UI_PROC.terminate()
            except Exception:
                pass
            _UI_PROC = None

        try:
            cmd = _spawn_cmd(["--ui"])
            proc = subprocess.Popen(cmd, close_fds=True)
            if os.name == "nt":
                try:
                    import ctypes
                    ctypes.windll.user32.AllowSetForegroundWindow(proc.pid)
                except Exception:
                    pass
            _UI_PROC = proc
            _UI_LAST_LAUNCH = now
            _UI_STARTED_HIDDEN = False

            def _watch_ui_exit(p):
                try:
                    p.wait()
                except Exception:
                    pass
                time.sleep(0.3)
                _trim_working_set()
                _schedule_idle_memory_reclaim()

            _cancel_idle_memory_reclaim()
            threading.Thread(target=_watch_ui_exit, args=(proc,), daemon=True).start()
            return True
        except Exception as e:
            log_msg(f"[Daemon] Failed to spawn --ui subprocess: {e}")
            return False


def close_ui_window_if_open():
    """Terminates the on-demand --ui subprocess if running."""
    global _UI_PROC
    with _UI_LAUNCH_LOCK:
        if _UI_PROC is not None and _UI_PROC.poll() is None:
            try:
                _UI_PROC.terminate()
            except Exception:
                pass
        _UI_PROC = None
    hwnd = _find_ui_hwnd()
    if hwnd and os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        except Exception:
            pass


def _kill_other_instances():
    """Self-healing cleanup: terminates any wedged/unresponsive older Control Center instance."""
    if os.name != "nt":
        return
    my_pid = os.getpid()
    try:
        flags = 0x08000000  # CREATE_NO_WINDOW
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq AntigravityControlCenter.exe", "/FO", "CSV", "/NH"],
            creationflags=flags,
            text=True,
            timeout=3,
        )
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split(",")]
            if len(parts) >= 2 and parts[1].isdigit():
                pid = int(parts[1])
                if pid != my_pid:
                    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, creationflags=flags, timeout=3)
    except Exception:
        pass


def _resolve_icon_path():
    for base in (
        getattr(sys, "_MEIPASS", ""),
        os.path.dirname(os.path.abspath(__file__)),
        os.path.dirname(os.path.abspath(sys.executable)),
    ):
        if base:
            cand = os.path.join(base, "app_icon.ico")
            if os.path.exists(cand):
                return cand
    return ""


def run_daemon():
    """
    Lightweight Chromium-free background daemon:
    HTTP API (:28795) + BackgroundTokenWatcher + PyQt5 System Tray + native FloatingHudPill.
    Never imports QtWebEngineWidgets, keeping tray RAM around ~20-30 MB.
    """
    try:
        _run_daemon_inner()
    except Exception:
        with open(os.path.join(SWITCHER_DIR, "app_crash.log"), "a", encoding="utf-8") as f:
            f.write(f"\n--- DAEMON CRASH AT {datetime.now()} ---\n{traceback.format_exc()}\n")


def _run_daemon_inner():
    if not acquire_daemon_mutex():
        return
    ensure_dirs()

    # Bind HTTP server synchronously BEFORE creating QSystemTrayIcon so any duplicate
    # or port-conflict exits cleanly without ever flashing a second tray icon.
    bound_server = None
    try:
        bound_server = ReusableThreadingServer(("127.0.0.1", PORT), LocalApiHandler)
    except Exception as e:
        log_msg(f"Server listen error on port {PORT}: {e}")
        if is_server_ready():
            return

    if bound_server is not None:
        server_thread = threading.Thread(target=run_server, args=(bound_server,), daemon=True)
        server_thread.start()

    # Start background workers (zero Google HTTP calls, zero credential reads on boot)
    def init_background_workers():
        try:
            init_db()
        except Exception:
            pass

        def _on_token_poll_tick():
            try:
                if get_setting("enable_opencode_tracking", True) and opencode_tracker is not None:
                    if opencode_tracker.check_opencode_changed():
                        LocalApiHandler.cached_status = None
                        broadcast_event("opencode")
                        broadcast_status_event()
            except Exception:
                pass
            try:
                _maybe_trigger_active_quota_refresh(reason="tick")
            except Exception:
                pass

        def _on_new_token_events():
            broadcast_status_event()
            try:
                _maybe_trigger_active_quota_refresh(
                    reason="post_turn",
                    min_interval=ACTIVE_POST_TURN_MIN_INTERVAL,
                )
            except Exception:
                pass

        watcher_kwargs = {
            "interval_sec": 3.0,
            "on_new_events": _on_new_token_events,
            "on_poll_tick": _on_token_poll_tick,
        }
        try:
            import inspect
            sig_params = inspect.signature(BackgroundTokenWatcher.__init__).parameters
            if "idle_interval_sec" in sig_params and "is_active_fn" in sig_params:
                watcher_kwargs["idle_interval_sec"] = 12.0
                watcher_kwargs["is_active_fn"] = lambda: bool(_SSE_CLIENTS) or is_ai_generating()
        except Exception:
            pass

        token_watcher = BackgroundTokenWatcher(**watcher_kwargs)
        token_watcher.start()

        try:
            cleanup_old_installers()
        except Exception:
            pass

        # Delay heavy OpenCode local scan slightly so daemon tray/HUD + initial /api/status
        # never contend for the GIL right at boot, while still warming well before first open.
        time.sleep(1.5)
        try:
            if _opencode_enabled():
                _opencode_go_usage(force_refresh=False, allow_network=False, allow_cold_local_scan=True)
        except Exception:
            pass

        if is_frozen():
            try:
                _start_update_check(silent=True)
            except Exception:
                pass

        time.sleep(2.5)
        try:
            gc.collect()
        except Exception:
            pass
        _trim_working_set()

    threading.Thread(target=init_background_workers, daemon=True).start()

    # Lightweight PyQt5 System Tray + native FloatingHudPill ONLY (NO QtWebEngine imported or loaded)
    from PyQt5.QtWidgets import (
        QApplication,
        QSystemTrayIcon,
        QMenu,
        QWidget,
        QLabel,
        QPushButton,
        QHBoxLayout,
        QVBoxLayout,
    )
    from PyQt5.QtCore import QObject, QTimer, Qt, pyqtSignal
    from PyQt5.QtGui import QIcon

    global TRAY_ICON, TRAY_MENU, TRAY_MENU_UPDATE_CB, SHOW_UI_CB, QUIT_DAEMON_CB, HUD_UPDATE_CB, FLOATING_HUD
    app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)

    icon_path = _resolve_icon_path()
    app_icon = QIcon(icon_path) if icon_path else app.style().standardIcon(app.style().SP_ComputerIcon)

    SHOW_UI_CB = open_or_restore_ui

    TRAY_ICON = QSystemTrayIcon(app)
    TRAY_ICON.setIcon(app_icon)
    TRAY_ICON.setToolTip("Antigravity Control Center")

    TRAY_MENU = QMenu()

    def _notify(title, body):
        """Non-blocking tray balloon message (safe from any thread via Qt invoke)."""
        try:
            if TRAY_ICON is not None:
                from PyQt5.QtCore import QMetaObject, Q_ARG
                QMetaObject.invokeMethod(
                    TRAY_ICON,
                    "showMessage",
                    Qt.QueuedConnection,
                    Q_ARG(str, title),
                    Q_ARG(str, body),
                )
        except Exception:
            pass

    HUD_QSS = """
    QWidget#hudPill {
        background-color: #16171b;
        border: 1px solid #26282e;
        border-radius: 6px;
    }
    QLabel#hudDot { color: #71717a; font-size: 10px; }
    QLabel#hudAccount { color: #f4f4f5; font-size: 10.5px; font-weight: 600; }
    QLabel#hudMetric { color: #a1a1aa; font-size: 10px; font-weight: 600; }
    QLabel#hudSafe { color: #71717a; font-size: 9.5px; }
    QLabel#hudWeekly { color: #a1a1aa; font-size: 9.5px; font-weight: 600; }
    QPushButton#hudControl {
        color: #e4e4e7;
        background-color: #1f2127;
        border: 1px solid #2e3138;
        border-radius: 4px;
        padding: 1px 7px;
        font-size: 9.5px;
    }
    QPushButton#hudControl:hover { background-color: #292c34; border-color: #3a3e47; }
    QPushButton#hudHide {
        color: #71717a;
        background: transparent;
        border: none;
        font-size: 11px;
        padding: 0px 1px;
    }
    QPushButton#hudHide:hover { color: #f87171; }
    """

    class FloatingHudPill(QWidget):
        """Compact 2-row native sidebar card (pure Qt widgets, zero Chromium) that follows Antigravity IDE."""

        def __init__(self):
            super().__init__(
                None,
                Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus,
            )
            self.setObjectName("hudPill")
            self.setWindowTitle("Antigravity Mini-HUD")
            self.setAttribute(Qt.WA_StyledBackground, True)
            self.setAttribute(Qt.WA_ShowWithoutActivating, True)
            self.setStyleSheet(HUD_QSS)
            self.setToolTip("Antigravity Control Center")
            self.setFixedWidth(232)
            self._drag_offset = None
            self._target_hwnd = 0
            self._target_rect = None
            self._last_pill_rect = None
            self._occluding_hwnd = 0
            self._last_other_loc_sync = 0.0
            self._win_hooks = []
            self._win_event_cb = None
            self._dwm_configured_hwnd = 0
            self._alt_tab_active = False
            self._alt_tab_since = 0.0
            self._settle_gen = 0

            outer = QVBoxLayout(self)
            outer.setContentsMargins(9, 6, 7, 6)
            outer.setSpacing(3)

            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 0, 0)
            top_row.setSpacing(5)

            self.dot = QLabel("\u25cf")
            self.dot.setObjectName("hudDot")
            self.account_lbl = QLabel("--")
            self.account_lbl.setObjectName("hudAccount")

            self.control_btn = QPushButton("Open")
            self.control_btn.setObjectName("hudControl")
            self.control_btn.setCursor(Qt.PointingHandCursor)
            self.control_btn.setToolTip("Open the Control Center window")
            self.control_btn.clicked.connect(lambda: open_or_restore_ui())

            self.hide_btn = QPushButton("\u00d7")
            self.hide_btn.setObjectName("hudHide")
            self.hide_btn.setCursor(Qt.PointingHandCursor)
            self.hide_btn.setToolTip("Hide the mini-HUD")
            self.hide_btn.setFixedWidth(14)
            self.hide_btn.clicked.connect(self.hide_via_setting)

            top_row.addWidget(self.dot)
            top_row.addWidget(self.account_lbl)
            top_row.addStretch(1)
            top_row.addWidget(self.control_btn)
            top_row.addWidget(self.hide_btn)

            bot_row = QHBoxLayout()
            bot_row.setContentsMargins(0, 0, 0, 0)
            bot_row.setSpacing(8)

            self.gemini_lbl = QLabel("G --%")
            self.gemini_lbl.setObjectName("hudMetric")
            self.gemini_lbl.setTextFormat(Qt.RichText)
            self.safe_lbl = QLabel("Local Safe Mode")
            self.safe_lbl.setObjectName("hudSafe")
            self.safe_lbl.setVisible(False)
            self.weekly_lbl = QLabel("Wk --%")
            self.weekly_lbl.setObjectName("hudWeekly")
            self.weekly_lbl.setTextFormat(Qt.RichText)

            bot_row.addWidget(self.gemini_lbl)
            bot_row.addWidget(self.safe_lbl)
            bot_row.addStretch(1)
            bot_row.addWidget(self.weekly_lbl)

            outer.addLayout(top_row)
            outer.addLayout(bot_row)
            self.adjustSize()

            self._follow_timer = QTimer(self)
            self._follow_timer.setInterval(_HUD_FOLLOW_INTERVAL_MS)
            self._follow_timer.timeout.connect(self.sync_to_antigravity)

            self._switchend_timer = QTimer(self)
            self._switchend_timer.setSingleShot(True)
            self._switchend_timer.timeout.connect(self._on_switch_end_timeout)
            self._disable_dwm_transitions()

        def _disable_dwm_transitions(self):
            """Ensure Windows DWM fade animations are disabled for this HUD window."""
            if os.name != "nt":
                return
            try:
                hwnd = int(self.winId() or 0)
                if hwnd and hwnd != self._dwm_configured_hwnd:
                    _disable_hwnd_dwm_transitions(hwnd)
                    self._dwm_configured_hwnd = hwnd
            except Exception:
                pass

        def _instant_hide(self):
            global _HUD_VISIBLE_FLAG
            if self.isVisible():
                self._disable_dwm_transitions()
                self.hide()
            _HUD_VISIBLE_FLAG = False

        def _instant_show(self):
            global _HUD_VISIBLE_FLAG
            if not self.isVisible():
                self._disable_dwm_transitions()
                self.show()
            _HUD_VISIBLE_FLAG = True

        def _cancel_pending_syncs(self):
            self._settle_gen += 1
            self._alt_tab_active = False
            self._alt_tab_since = 0.0
            try:
                self._switchend_timer.stop()
            except Exception:
                pass

        def _schedule_settle_checks(self, delays=_HUD_SETTLE_DELAYS_MS):
            """Schedule a short non-stacking burst of follow-up syncs so DWM switch/restore animations settle fast."""
            self._settle_gen += 1
            gen = self._settle_gen

            def _run_settle():
                if self._settle_gen != gen or self._drag_offset is not None or not self._follow_timer.isActive():
                    return
                self.sync_to_antigravity()

            for delay_ms in delays:
                QTimer.singleShot(int(delay_ms), _run_settle)

        def _on_switch_end_timeout(self):
            self._alt_tab_active = False
            self._alt_tab_since = 0.0
            if self._drag_offset is None and self._follow_timer.isActive():
                self.sync_to_antigravity()
                self._schedule_settle_checks()

        def _is_alt_tab_in_progress(self):
            if not self._alt_tab_active:
                return False
            age = time.monotonic() - self._alt_tab_since
            if age >= _HUD_ALT_TAB_MAX_AGE_S or (age >= 0.35 and not _is_alt_key_pressed()):
                self._alt_tab_active = False
                self._alt_tab_since = 0.0
                return False
            return True

        def _fast_hide_if_occluded_by(self, other_hwnd, check_above_target=False):
            """Single-HWND (<15us) fast hide when another visible window above Antigravity covers the pill."""
            if not self.isVisible() or not other_hwnd or other_hwnd == self._target_hwnd or os.name != "nt" or _HUD_USER32 is None:
                return False
            try:
                own_hwnd = int(self.winId() or 0)
                if own_hwnd and other_hwnd == own_hwnd:
                    return False
                user32 = _HUD_USER32
                if not user32.IsWindowVisible(other_hwnd) or user32.IsIconic(other_hwnd):
                    return False
                ex_style = int(user32.GetWindowLongW(other_hwnd, -20) or 0)
                if ex_style & 0x000000A0:  # WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT
                    return False
                other_rect = _get_win32_window_rect(user32, _HUD_DWMAPI, other_hwnd)
                if other_rect is None or (other_rect[2] - other_rect[0]) < 40 or (other_rect[3] - other_rect[1]) < 40:
                    return False
                pw = max(self.width(), 120)
                ph = max(self.height(), 18)
                pill_rect = (self.x(), self.y(), self.x() + pw, self.y() + ph)
                if not _is_rect_occluded(pill_rect, (other_rect,)):
                    return False
                if _HUD_DWMAPI is not None:
                    cloaked = _hud_ctypes.c_int(0)
                    if _HUD_DWMAPI.DwmGetWindowAttribute(other_hwnd, 14, _hud_ctypes.byref(cloaked), _hud_ctypes.sizeof(cloaked)) == 0 and cloaked.value:
                        return False
                cls_name = _get_hwnd_class_name(other_hwnd, user32)
                if cls_name in _IGNORED_OCCLUDER_CLASSES:
                    return False
                pid = _hud_wintypes.DWORD()
                user32.GetWindowThreadProcessId(other_hwnd, _hud_ctypes.byref(pid))
                if _get_process_basename(pid.value) == "antigravity.exe":
                    return False
                if check_above_target and self._target_hwnd and not _is_hwnd_above(other_hwnd, self._target_hwnd, user32):
                    return False
                self._last_pill_rect = pill_rect
                self._occluding_hwnd = int(other_hwnd)
                self._instant_hide()
                return True
            except Exception:
                pass
            return False

        def _handle_other_window_location_change(self, other_hwnd):
            """React frame-by-frame when another window drags, resizes, snaps, or maximizes over/off the pill."""
            if self._drag_offset is not None or not other_hwnd or other_hwnd == self._target_hwnd or os.name != "nt" or _HUD_USER32 is None:
                return
            if self._is_alt_tab_in_progress():
                return
            user32 = _HUD_USER32
            try:
                own_hwnd = int(self.winId() or 0)
                if own_hwnd and other_hwnd == own_hwnd:
                    return
                if not _is_top_level_hwnd(other_hwnd, user32):
                    return
                if self.isVisible():
                    self._fast_hide_if_occluded_by(other_hwnd, check_above_target=True)
                    return
                if not self._target_hwnd:
                    return
                if self._occluding_hwnd and other_hwnd == self._occluding_hwnd and self._last_pill_rect is not None:
                    rect = _get_win32_window_rect(user32, _HUD_DWMAPI, other_hwnd)
                    if rect is not None and _is_rect_occluded(self._last_pill_rect, (rect,)):
                        return
                    self._occluding_hwnd = 0
                    self._last_other_loc_sync = time.monotonic()
                    self.sync_to_antigravity()
                    return
                now_mono = time.monotonic()
                if (now_mono - self._last_other_loc_sync) >= _HUD_OTHER_DRAG_SYNC_COOLDOWN_S:
                    if int(user32.GetForegroundWindow() or 0) == other_hwnd or _is_hwnd_above(other_hwnd, self._target_hwnd, user32):
                        self._last_other_loc_sync = now_mono
                        self.sync_to_antigravity()
            except Exception:
                pass

        def _install_win_hooks(self):
            """Attach out-of-context WinEvent hooks for zero-lag window move/resize/focus/Alt+Tab tracking."""
            if os.name != "nt" or _HUD_WINEVENTPROC is None or _HUD_USER32 is None or self._win_hooks:
                return
            try:
                user32 = _HUD_USER32
                flags = 0x0000 | 0x0002  # WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS

                def _on_win_event(_hook, event, hwnd, id_object, id_child, _thread, _time):
                    try:
                        ihwnd = int(hwnd or 0)
                        if event == 0x800B:  # EVENT_OBJECT_LOCATIONCHANGE
                            if id_object != 0 or id_child != 0 or not ihwnd:
                                return
                            if ihwnd == self._target_hwnd:
                                self._fast_reposition_to_target()
                            else:
                                self._handle_other_window_location_change(ihwnd)
                            return
                        if event == 0x8002:  # EVENT_OBJECT_SHOW (new/restored window or popup over pill)
                            if id_object != 0 or id_child != 0 or not ihwnd:
                                return
                            if ihwnd == self._target_hwnd:
                                self.sync_to_antigravity()
                                self._schedule_settle_checks()
                                return
                            if _is_top_level_hwnd(ihwnd, user32):
                                if self._fast_hide_if_occluded_by(ihwnd, check_above_target=True):
                                    return
                                if self.isVisible():
                                    self._schedule_settle_checks((16, 60))
                            return
                        if event == 0x8003:  # EVENT_OBJECT_HIDE (covering window closed or hidden)
                            if id_object != 0 or id_child != 0 or not ihwnd:
                                return
                            if ihwnd == self._target_hwnd:
                                self._instant_hide()
                                return
                            if (self._occluding_hwnd and ihwnd == self._occluding_hwnd) or (
                                not self.isVisible() and self._target_hwnd and _is_top_level_hwnd(ihwnd, user32)
                            ):
                                if ihwnd == self._occluding_hwnd:
                                    self._occluding_hwnd = 0
                                self.sync_to_antigravity()
                                self._schedule_settle_checks((16, 60))
                            return
                        if event == 0x000A:  # EVENT_SYSTEM_MOVESIZESTART
                            if ihwnd and ihwnd == self._target_hwnd:
                                self._follow_timer.setInterval(16)
                                self._fast_reposition_to_target()
                            elif ihwnd:
                                self._fast_hide_if_occluded_by(ihwnd, check_above_target=True)
                            return
                        if event == 0x000B:  # EVENT_SYSTEM_MOVESIZEEND
                            self._follow_timer.setInterval(_HUD_FOLLOW_INTERVAL_MS)
                            self.sync_to_antigravity()
                            return
                        if event == 0x0014:  # EVENT_SYSTEM_SWITCHSTART (Alt+Tab opened)
                            self._alt_tab_active = True
                            self._alt_tab_since = time.monotonic()
                            self._switchend_timer.stop()
                            self._instant_hide()
                            return
                        if event == 0x0015:  # EVENT_SYSTEM_SWITCHEND (Alt+Tab released)
                            self._switchend_timer.start(_HUD_SWITCHEND_DELAY_MS)
                            return
                        if event == 0x0003:  # EVENT_SYSTEM_FOREGROUND
                            cls_name = _get_hwnd_class_name(ihwnd, user32) if ihwnd else ""
                            if cls_name in _ALT_TAB_SWITCHER_CLASSES:
                                self._alt_tab_active = True
                                self._alt_tab_since = time.monotonic()
                                self._switchend_timer.stop()
                                self._instant_hide()
                                return
                            self._alt_tab_active = False
                            self._alt_tab_since = 0.0
                            self._switchend_timer.stop()
                            if ihwnd and ihwnd != self._target_hwnd:
                                self._fast_hide_if_occluded_by(ihwnd)
                            self.sync_to_antigravity()
                            self._schedule_settle_checks()
                            return
                        if event in (0x0016, 0x0017):  # MINIMIZESTART, MINIMIZEEND
                            if event == 0x0016 and ihwnd and ihwnd == self._target_hwnd:
                                self._instant_hide()
                            self.sync_to_antigravity()
                            self._schedule_settle_checks()
                            return
                        if event in (0x8017, 0x8018):  # EVENT_OBJECT_CLOAKED, EVENT_OBJECT_UNCLOAKED
                            if id_object != 0 or id_child != 0:
                                return
                            if event == 0x8017 and ihwnd and ihwnd == self._target_hwnd:
                                self._instant_hide()
                            self.sync_to_antigravity()
                            self._schedule_settle_checks()
                    except Exception:
                        pass

                self._win_event_cb = _HUD_WINEVENTPROC(_on_win_event)
                for ev_min, ev_max in ((0x0003, 0x0017), (0x8002, 0x8003), (0x800B, 0x800B), (0x8017, 0x8018)):
                    hook = user32.SetWinEventHook(ev_min, ev_max, 0, self._win_event_cb, 0, 0, flags)
                    if hook:
                        self._win_hooks.append(hook)
            except Exception:
                pass

        def _uninstall_win_hooks(self):
            self._cancel_pending_syncs()
            if os.name != "nt" or not self._win_hooks:
                self._win_hooks = []
                self._win_event_cb = None
                return
            try:
                user32 = _HUD_USER32
                if user32 is not None:
                    for hook in self._win_hooks:
                        try:
                            user32.UnhookWinEvent(hook)
                        except Exception:
                            pass
            except Exception:
                pass
            self._win_hooks = []
            self._win_event_cb = None

        def _fast_reposition_to_target(self):
            """Single-HWND move/resize fast path (<10us) called directly from WinEvent location hooks."""
            if self._drag_offset is not None or not self._target_hwnd or os.name != "nt" or _HUD_USER32 is None:
                return
            if self._is_alt_tab_in_progress():
                return
            try:
                user32 = _HUD_USER32
                if not user32.IsWindowVisible(self._target_hwnd) or user32.IsIconic(self._target_hwnd):
                    self.sync_to_antigravity()
                    return
                win_rect = _get_win32_window_rect(user32, _HUD_DWMAPI, self._target_hwnd)
                if not _is_hud_target_large_enough(win_rect):
                    self._instant_hide()
                    return
                self._target_rect = win_rect
                pw = max(self.width(), 120)
                ph = max(self.height(), 18)
                x, y = _compute_hud_position(
                    win_rect,
                    pw,
                    ph,
                    anchor=get_setting("hud_anchor", _DEFAULT_HUD_ANCHOR),
                    offset_x=get_setting("hud_offset_x", -1),
                    offset_y=get_setting("hud_offset_y", -1),
                )
                if (self.x(), self.y()) != (x, y):
                    self.move(x, y)
            except Exception:
                pass

        # ---- drag anywhere on the pill background ------------------------
        def mousePressEvent(self, event):
            if event.button() == Qt.LeftButton:
                self._drag_offset = event.globalPos() - self.frameGeometry().topLeft()
                event.accept()
                return
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event):
            if self._drag_offset is not None and (event.buttons() & Qt.LeftButton):
                self.move(event.globalPos() - self._drag_offset)
                event.accept()
                return
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event):
            if self._drag_offset is not None and event.button() == Qt.LeftButton:
                self._drag_offset = None
                try:
                    if self._target_rect is not None:
                        pw = max(self.width(), 120)
                        ph = max(self.height(), 18)
                        anchor, ox, oy = _compute_hud_anchor_offsets(
                            self._target_rect,
                            int(self.x()),
                            int(self.y()),
                            pw,
                            ph,
                        )
                        nx, ny = _compute_hud_position(
                            self._target_rect,
                            pw,
                            ph,
                            anchor=anchor,
                            offset_x=ox,
                            offset_y=oy,
                        )
                        if (self.x(), self.y()) != (nx, ny):
                            self.move(nx, ny)
                        update_settings({
                            "hud_anchor": anchor,
                            "hud_offset_x": ox,
                            "hud_offset_y": oy,
                            "hud_x": int(nx),
                            "hud_y": int(ny),
                        })
                    else:
                        update_settings({"hud_x": int(self.x()), "hud_y": int(self.y())})
                except Exception:
                    pass
                event.accept()
                return
            super().mouseReleaseEvent(event)

        def sync_to_antigravity(self):
            """Follow the active Antigravity IDE window and hide when minimized, closed, or occluded."""
            try:
                enabled = bool(get_setting("enable_floating_hud", True))
            except Exception:
                enabled = True
            if not enabled:
                self._follow_timer.stop()
                self._uninstall_win_hooks()
                self._target_hwnd = 0
                self._target_rect = None
                self._instant_hide()
                return
            self._install_win_hooks()
            if not self._follow_timer.isActive():
                self._follow_timer.start()
            if self._drag_offset is not None:
                return
            if self._is_alt_tab_in_progress():
                self._instant_hide()
                return

            own_hwnd = 0
            try:
                own_hwnd = int(self.winId() or 0)
            except Exception:
                own_hwnd = 0
            target = _find_antigravity_hud_target(own_hwnd=own_hwnd)
            if target is None:
                self._target_hwnd = 0
                self._target_rect = None
                if self._follow_timer.interval() != _HUD_IDLE_INTERVAL_MS:
                    self._follow_timer.setInterval(_HUD_IDLE_INTERVAL_MS)
                self._instant_hide()
                return

            if self._follow_timer.interval() == _HUD_IDLE_INTERVAL_MS:
                self._follow_timer.setInterval(_HUD_FOLLOW_INTERVAL_MS)

            self._target_hwnd = int(target.get("hwnd") or 0)
            if target.get("switcher_active"):
                self._instant_hide()
                return
            win_rect = target["rect"]
            if not _is_hud_target_large_enough(win_rect):
                self._target_rect = None
                self._instant_hide()
                return
            self._target_rect = win_rect
            pw = max(self.width(), 120)
            ph = max(self.height(), 18)
            x, y = _compute_hud_position(
                win_rect,
                pw,
                ph,
                anchor=get_setting("hud_anchor", _DEFAULT_HUD_ANCHOR),
                offset_x=get_setting("hud_offset_x", -1),
                offset_y=get_setting("hud_offset_y", -1),
            )
            pill_rect = (x, y, x + pw, y + ph)
            self._last_pill_rect = pill_rect
            occluding_hwnd = _find_occluding_hwnd(pill_rect, target.get("occluder_entries") or ())
            if occluding_hwnd is not None or _is_rect_occluded(pill_rect, target.get("occluders") or ()):
                self._occluding_hwnd = int(occluding_hwnd or 0)
                self._instant_hide()
                return
            self._occluding_hwnd = 0
            if (self.x(), self.y()) != (x, y):
                self.move(x, y)
            self._instant_show()

        @staticmethod
        def _short_handle(email):
            if not email or email == "default":
                return "Not signed in"
            name = str(email).split("@")[0]
            if len(name) > 13:
                name = name[:12] + ".."
            return name

        @staticmethod
        def _pct(quota, group_key, bucket_key="5h"):
            return _extract_quota_pct(quota, group_key, bucket_key=bucket_key)

        @staticmethod
        def _pct_color(pct, healthy_color="#d4d4d8"):
            return _quota_pct_color(pct, healthy_color)

        def refresh(self):
            """Refresh live labels + visibility from local caches only. Returns tooltip text."""
            status = LocalApiHandler.cached_status if isinstance(LocalApiHandler.cached_status, dict) else {}
            mode = status.get("quota_polling_mode") or get_setting("quota_polling_mode", "manual_active")
            allow_cred = (mode != "off")
            active = status.get("active")
            if not isinstance(active, str):
                active = get_active_email(allow_cred_read=allow_cred)
            accounts = status.get("accounts")
            if not isinstance(accounts, list):
                accounts = get_saved_accounts(allow_cred_read=allow_cred)
            quotas = status.get("quotas")
            if not isinstance(quotas, dict):
                try:
                    quotas = get_cached_quotas(accounts, include_meta=True) or {}
                except Exception:
                    quotas = {}

            if mode == "off":
                self.dot.setStyleSheet("color: #71717a;")
                self.account_lbl.setText("Local Mode")
                self.account_lbl.setToolTip("Local-Only Safe Mode: no quota network calls")
            else:
                self.dot.setStyleSheet("color: #52c47e;")
                self.account_lbl.setText(self._short_handle(active))
                self.account_lbl.setToolTip(active or "")

            quota = quotas.get(active) if isinstance(quotas, dict) and active else None
            stale_err = str(quota.get("refresh_error") or "").strip() if isinstance(quota, dict) else ""
            stale_suffix = "?" if stale_err else ""
            gem_html, gem_plain, gem_tip, _gem_val, _gem_delta = _format_hud_bucket(
                "G", quota, "gemini", "5h", healthy_color="#d4d4d8", stale_suffix=stale_suffix
            )
            wk_html, wk_plain, wk_tip, _wk_val, _wk_delta = _format_hud_bucket(
                "Wk", quota, "gemini", "weekly", healthy_color="#b4b8c0", stale_suffix=stale_suffix
            )

            show_quota = (mode != "off")
            self.gemini_lbl.setVisible(show_quota)
            self.weekly_lbl.setVisible(show_quota)
            self.safe_lbl.setVisible(not show_quota)
            self.gemini_lbl.setText(gem_html)
            self.gemini_lbl.setToolTip(gem_tip)
            self.weekly_lbl.setText(wk_html)
            self.weekly_lbl.setToolTip(wk_tip)
            self.adjustSize()

            self.apply_visibility()
            global _HUD_VISIBLE_FLAG
            _HUD_VISIBLE_FLAG = bool(self.isVisible())

            updated_note = ""
            if isinstance(quota, dict):
                cached_at = quota.get("cached_at")
                try:
                    age_s = max(0, int(time.time() - float(cached_at))) if cached_at else -1
                except (TypeError, ValueError):
                    age_s = -1
                if age_s >= 0:
                    if age_s < 60:
                        updated_note = f"\nUpdated: {age_s}s ago"
                    elif age_s < 3600:
                        updated_note = f"\nUpdated: {age_s // 60}m ago"
                    else:
                        updated_note = f"\nUpdated: {age_s // 3600}h ago"
                if stale_err:
                    updated_note += f"\nStale: {stale_err}"

            return (
                "Antigravity Control Center\n"
                "Active: %s\n"
                "Gemini 5h: %s\n"
                "Weekly: %s\n"
                "Quota mode: %s%s"
            ) % (
                ("Local Mode" if mode == "off" else (active or "None")),
                gem_plain,
                wk_plain,
                mode,
                updated_note,
            )

        def apply_visibility(self):
            self.sync_to_antigravity()

        def hide_via_setting(self):
            """Hide the pill and persist enable_floating_hud = False."""
            self._follow_timer.stop()
            self._uninstall_win_hooks()
            try:
                update_settings({"enable_floating_hud": False})
            except Exception:
                pass
            self.hide()
            try:
                update_tray_menu()
            except Exception:
                pass
            broadcast_status_event()

    def _hide_hud():
        try:
            if FLOATING_HUD is not None:
                FLOATING_HUD._follow_timer.stop()
                FLOATING_HUD._uninstall_win_hooks()
                FLOATING_HUD.hide()
        except Exception:
            pass

    def _hide_tray_icon():
        try:
            if TRAY_ICON:
                TRAY_ICON.hide()
                TRAY_ICON.setVisible(False)
            app.processEvents()
        except Exception:
            pass

    _quitting = False

    def on_quit_all():
        nonlocal _quitting
        if _quitting:
            return
        _quitting = True
        _hide_hud()
        _hide_tray_icon()
        close_ui_window_if_open()
        release_daemon_mutex()
        app.quit()
        threading.Thread(target=lambda: (time.sleep(0.35), os._exit(0)), daemon=True).start()

    def _set_hud_enabled(checked):
        try:
            update_settings({"enable_floating_hud": bool(checked)})
        except Exception:
            pass
        _refresh_hud()
        broadcast_status_event()

    def _on_refresh_active_quota_clicked():
        threading.Thread(target=_bg_refresh_active_quota, daemon=True).start()

    def _on_sign_out_clicked():
        threading.Thread(target=_bg_sign_out, daemon=True).start()

    def _bg_refresh_active_quota():
        try:
            active_now = get_active_email(allow_cred_read=True)
            if not active_now or active_now == "default":
                _notify("No active account", "Sign in to Antigravity first, then refresh the active quota.")
                return
            fetch_active_quota(active_now, force_refresh=True)
            LocalApiHandler.cached_status = None
            broadcast_status_event()
            update_tray_menu()
        except Exception as e:
            log_msg(f"[Tray] Active quota refresh failed: {e}")

    def _bg_switch_account(acc_email):
        try:
            if is_ai_generating():
                _notify("Switch blocked", "Antigravity AI is generating a response. Let it finish, then switch accounts.")
                return
            last_sw = get_last_switch_info()
            last_at = float(last_sw.get("last_switch_at", 0) or 0)
            if last_at > 0 and (time.time() - last_at) < RAPID_SWITCH_WINDOW_SEC:
                _notify("Switch blocked", "You switched accounts recently. Open the Control Center to confirm.")
                return
            res = switch_to_account(acc_email, restart_ide=True)
            if res.get("ok"):
                LocalApiHandler.cached_status = None
                broadcast_status_event()
                update_tray_menu()
                _maybe_trigger_active_quota_refresh(reason="switch", min_interval=0.0, force=True, active_email=acc_email)
            else:
                _notify("Switch failed", res.get("error") or "Could not switch accounts.")
        except Exception as e:
            log_msg(f"[Tray] Switch failed: {e}")

    def _bg_sign_out():
        try:
            if is_ai_generating():
                _notify("Sign-out blocked", "Antigravity AI is generating a response. Let it finish, then sign out.")
                return
            res = sign_out_antigravity(relaunch=True)
            if res.get("ok"):
                LocalApiHandler.cached_status = None
                broadcast_status_event()
                update_tray_menu()
            else:
                _notify("Sign-out failed", res.get("error") or "Could not sign out.")
        except Exception as e:
            log_msg(f"[Tray] Sign-out failed: {e}")

    def _do_update_menu():
        try:
            TRAY_MENU.clear()
            mode = get_setting("quota_polling_mode", "manual_active")
            local_only = (mode == "off")
            active_em = get_active_email(allow_cred_read=not local_only)
            accounts = get_saved_accounts(allow_cred_read=not local_only)

            head = "Active: %s" % (active_em or "None")
            if local_only:
                head += "  (Local-Only)"
            act_lbl = TRAY_MENU.addAction(head)
            act_lbl.setEnabled(False)
            TRAY_MENU.addSeparator()

            if local_only:
                note = TRAY_MENU.addAction("Local-Only Safe Mode: account actions disabled")
                note.setEnabled(False)
            else:
                for acc in accounts:
                    prefix = "\u2713 " if acc == active_em else "   "
                    action = TRAY_MENU.addAction("%s%s" % (prefix, acc))
                    if acc == active_em:
                        action.setEnabled(False)
                    else:
                        action.triggered.connect(
                            lambda checked=False, a=acc: threading.Thread(
                                target=_bg_switch_account, args=(a,), daemon=True
                            ).start()
                        )

            TRAY_MENU.addSeparator()
            show_act = TRAY_MENU.addAction("Open Control Center")
            show_act.triggered.connect(lambda: open_or_restore_ui())

            refresh_act = TRAY_MENU.addAction("Refresh Active Quota")
            refresh_act.setEnabled(not local_only)
            refresh_act.setToolTip(
                "Local-Only Safe Mode is active. Change Quota Refresh Mode in Settings."
                if local_only else "Refresh the active account quota only"
            )
            refresh_act.triggered.connect(lambda: _on_refresh_active_quota_clicked())

            hud_act = TRAY_MENU.addAction("Show Floating Mini-HUD")
            hud_act.setCheckable(True)
            hud_act.setChecked(bool(get_setting("enable_floating_hud", True)))
            hud_act.toggled.connect(_set_hud_enabled)

            TRAY_MENU.addSeparator()
            signout_act = TRAY_MENU.addAction("Clean Sign-Out (Official Login)")
            signout_act.triggered.connect(lambda: _on_sign_out_clicked())

            TRAY_MENU.addSeparator()
            quit_act = TRAY_MENU.addAction("Quit Control Center")
            quit_act.triggered.connect(on_quit_all)
        except Exception:
            pass

    class _TrayBridge(QObject):
        sig_update_menu = pyqtSignal()
        sig_update_hud = pyqtSignal()
        sig_quit = pyqtSignal()

    tray_bridge = _TrayBridge()

    def update_tray_menu():
        try:
            tray_bridge.sig_update_menu.emit()
        except Exception:
            pass

    def _refresh_hud():
        """Refresh pill labels/visibility and the rich tray tooltip on the Qt main thread."""
        tooltip = "Antigravity Control Center"
        try:
            if FLOATING_HUD is not None:
                tooltip = FLOATING_HUD.refresh() or tooltip
        except Exception:
            pass
        try:
            if TRAY_ICON is not None:
                TRAY_ICON.setToolTip(tooltip)
        except Exception:
            pass

    def update_hud():
        try:
            tray_bridge.sig_update_hud.emit()
        except Exception:
            pass

    tray_bridge.sig_update_menu.connect(_do_update_menu)
    tray_bridge.sig_update_hud.connect(_refresh_hud)
    tray_bridge.sig_quit.connect(on_quit_all)

    TRAY_MENU_UPDATE_CB = update_tray_menu
    HUD_UPDATE_CB = update_hud
    QUIT_DAEMON_CB = lambda: tray_bridge.sig_quit.emit()

    FLOATING_HUD = FloatingHudPill()

    app.aboutToQuit.connect(_hide_hud)
    app.aboutToQuit.connect(_hide_tray_icon)
    TRAY_MENU.aboutToShow.connect(_do_update_menu)
    _do_update_menu()
    TRAY_ICON.setContextMenu(TRAY_MENU)
    TRAY_ICON.show()
    _refresh_hud()

    def on_tray_activated(reason):
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            open_or_restore_ui()

    TRAY_ICON.activated.connect(on_tray_activated)

    QTimer.singleShot(3000, _trim_working_set)
    QTimer.singleShot(_UI_PREWARM_DELAY_MS, prewarm_ui_hidden)

    log_msg("[Daemon] Entering lightweight tray app.exec_() (Chromium-free, no IDE patching)...")
    exit_code = app.exec_()
    _hide_hud()
    _hide_tray_icon()
    log_msg(f"[Daemon] app.exec_() returned with exit code: {exit_code}")
    sys.exit(exit_code)


def run_ui(start_hidden=False):
    """
    On-demand frameless WebEngine window (--ui).
    Uses low-memory Chromium flags and can pre-warm hidden & frozen for instant first open.
    """
    try:
        _run_ui_inner(start_hidden=start_hidden)
    except Exception:
        with open(os.path.join(SWITCHER_DIR, "app_crash.log"), "a", encoding="utf-8") as f:
            f.write(f"\n--- UI CRASH AT {datetime.now()} ---\n{traceback.format_exc()}\n")


def _run_ui_inner(start_hidden=False):
    if not acquire_ui_mutex():
        if not start_hidden:
            hwnd = _find_ui_hwnd()
            if hwnd:
                force_bring_to_front(hwnd)
        sys.exit(0)

    flags = [
        "--no-proxy-server",
        "--in-process-gpu",
        "--disable-gpu",
        "--disable-gpu-compositing",
        "--disable-software-rasterizer",
        "--disable-accelerated-2d-canvas",
        "--disable-webgl",
        "--disable-dev-shm-usage",
        "--renderer-process-limit=1",
        "--disable-site-isolation-trials",
        "--disable-logging",
        "--disable-speech-api",
        "--disable-sync",
        "--disable-extensions",
        "--disable-component-update",
        "--disable-background-networking",
        "--disable-default-apps",
        "--disable-notifications",
        "--disable-gpu-memory-buffer-video-frames",
        "--disk-cache-size=1",
        "--media-cache-size=1",
        "--no-first-run",
        "--no-sandbox",
        "--disable-features=AudioServiceOutOfProcess,TranslateUI,SpellCheck,MediaRouter,OptimizationHints,BackForwardCache,InterestFeedContentSuggestions",
        "--js-flags=--max-old-space-size=32 --optimize-for-size",
    ]
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = " ".join(flags)

    from PyQt5.QtWidgets import QApplication, QMainWindow, QFileDialog
    from PyQt5.QtWebEngineWidgets import QWebEngineView, QWebEngineProfile, QWebEnginePage, QWebEngineSettings
    from PyQt5.QtWebEngineCore import QWebEngineUrlRequestInterceptor
    from PyQt5.QtCore import QUrl, Qt, QTimer, pyqtSignal
    from PyQt5.QtGui import QIcon, QColor, QCursor, QDesktopServices
    import ctypes
    from ctypes import wintypes

    class ExternalPopupPage(QWebEnginePage):
        """Captures window.open('_blank') URLs and forwards them to the default system browser."""

        def acceptNavigationRequest(self, url, nav_type, is_main_frame):
            if url.isValid() and url.scheme() in ("http", "https"):
                QDesktopServices.openUrl(url)
            QTimer.singleShot(0, self.deleteLater)
            return False

    class ControlCenterWebPage(QWebEnginePage):
        """Main WebEnginePage supporting external popup delegation for reports."""

        def __init__(self, profile, parent=None):
            super().__init__(profile, parent)
            self._popups = []

        def createWindow(self, _win_type):
            popup = ExternalPopupPage(self.profile(), self)
            self._popups.append(popup)
            popup.destroyed.connect(
                lambda _obj=None, p=popup: self._popups.remove(p) if p in self._popups else None
            )
            return popup

    class WindowControlInterceptor(QWebEngineUrlRequestInterceptor):
        def __init__(self, win):
            super().__init__()
            self.win = win

        def interceptRequest(self, info):
            path = info.requestUrl().path()
            if path == "/api/window/drag":
                info.block(True)
                self.win.sig_drag.emit()
            elif path == "/api/window/minimize":
                info.block(True)
                self.win.sig_minimize.emit()
            elif path == "/api/window/maximize":
                info.block(True)
                self.win.sig_toggle_max.emit()
            elif path == "/api/window/close":
                info.block(True)
                self.win.sig_close.emit()
            elif path == "/api/window/quit":
                info.block(True)
                self.win.sig_quit.emit()

    class MainWindow(QMainWindow):
        sig_drag = pyqtSignal()
        sig_minimize = pyqtSignal()
        sig_toggle_max = pyqtSignal()
        sig_close = pyqtSignal()
        sig_quit = pyqtSignal()

        def __init__(self, app_icon, start_hidden=False):
            super().__init__()
            self._revealed = False
            self._hidden_to_tray = bool(start_hidden)
            self._hide_freeze_timer = None
            self._active_downloads = []
            self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint)
            self.setAttribute(Qt.WA_TranslucentBackground, False)
            self.setWindowTitle("Antigravity Control Center")
            self.resize(1180, 760)
            self.setMinimumSize(850, 600)
            self.setWindowIcon(app_icon)

            try:
                hwnd = int(self.winId())
                ctypes.windll.user32.SetWindowTextW(hwnd, "Antigravity Control Center")
                WS_MAXIMIZEBOX = 0x00010000
                WS_MINIMIZEBOX = 0x00020000
                WS_THICKFRAME  = 0x00040000
                style = ctypes.windll.user32.GetWindowLongW(hwnd, -16)
                ctypes.windll.user32.SetWindowLongW(hwnd, -16, (style | WS_MAXIMIZEBOX | WS_MINIMIZEBOX) & ~WS_THICKFRAME)
            except Exception:
                pass

            self.sig_drag.connect(self.on_native_drag)
            self.sig_minimize.connect(self.showMinimized)
            self.sig_toggle_max.connect(self.toggle_maximized)
            self.sig_close.connect(self.on_close_to_tray)
            self.sig_quit.connect(self.on_quit_all)

            cache_dir = os.path.join(SWITCHER_DIR, "web_cache")
            os.makedirs(cache_dir, exist_ok=True)
            profile = QWebEngineProfile.defaultProfile()
            profile.setCachePath(cache_dir)
            profile.setPersistentStoragePath(cache_dir)
            profile.setHttpCacheType(QWebEngineProfile.MemoryHttpCache)
            profile.setHttpCacheMaximumSize(1 * 1024 * 1024)
            profile.downloadRequested.connect(self.on_download_requested)

            self.browser = QWebEngineView()
            self.web_page = ControlCenterWebPage(profile, self.browser)
            self.browser.setPage(self.web_page)
            self.web_page.setBackgroundColor(QColor("#111110"))
            ws = self.browser.settings()
            ws.setAttribute(QWebEngineSettings.JavascriptCanAccessClipboard, True)
            for _attr in (
                "PluginsEnabled",
                "WebGLEnabled",
                "Accelerated2dCanvasEnabled",
                "AutoLoadIconsForPage",
                "DnsPrefetchEnabled",
                "FullScreenSupportEnabled",
                "TouchIconsEnabled",
                "ScrollAnimatorEnabled",
                "LocalContentCanAccessRemoteUrls",
            ):
                if hasattr(QWebEngineSettings, _attr):
                    ws.setAttribute(getattr(QWebEngineSettings, _attr), False)

            self.interceptor = WindowControlInterceptor(self)
            profile.setUrlRequestInterceptor(self.interceptor)
            self.setCentralWidget(self.browser)
            self.browser.loadFinished.connect(self._on_page_loaded)
            self.browser.load(QUrl(f"http://127.0.0.1:{PORT}"))

            self._mem_trim_timer = QTimer(self)
            self._mem_trim_timer.setInterval(60000)
            self._mem_trim_timer.timeout.connect(_trim_process_tree_working_set)
            self._mem_trim_timer.start()

            try:
                dwm = ctypes.windll.dwmapi
                hwnd = wintypes.HWND(int(self.winId()))
                corner = ctypes.c_int(2)
                dwm.DwmSetWindowAttribute(hwnd, wintypes.DWORD(33), ctypes.byref(corner), ctypes.sizeof(corner))
                border_color = ctypes.c_int(-2)
                dwm.DwmSetWindowAttribute(hwnd, wintypes.DWORD(34), ctypes.byref(border_color), ctypes.sizeof(border_color))
            except Exception:
                pass

            # Reveal immediately on the next event-loop tick unless pre-warming hidden
            if not self._hidden_to_tray:
                QTimer.singleShot(0, self.reveal_window)

        def _schedule_hidden_freeze(self, delay_ms=180):
            try:
                if self._hide_freeze_timer is not None:
                    self._hide_freeze_timer.stop()
                    self._hide_freeze_timer = None
            except Exception:
                pass
            try:
                self._mem_trim_timer.stop()
            except Exception:
                pass
            try:
                self.web_page.runJavaScript("window.__accOnHidden && window.__accOnHidden()")
            except Exception:
                pass

            def _freeze_and_trim():
                self._hide_freeze_timer = None
                if not self._hidden_to_tray:
                    return
                try:
                    if hasattr(QWebEnginePage, "LifecycleState"):
                        self.web_page.setLifecycleState(QWebEnginePage.LifecycleState.Frozen)
                except Exception:
                    pass
                try:
                    self.web_page.profile().clearHttpCache()
                except Exception:
                    pass
                try:
                    gc.collect()
                except Exception:
                    pass
                _trim_process_tree_working_set()

            t = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(_freeze_and_trim)
            self._hide_freeze_timer = t
            t.start(max(0, int(delay_ms)))

        def _on_page_loaded(self, _ok):
            if self._hidden_to_tray:
                # Let initial DOM hydration settle briefly, then freeze & trim RAM to ~18 MB.
                self._schedule_hidden_freeze(delay_ms=400)
                return
            self.reveal_window()
            QTimer.singleShot(1500, _trim_process_tree_working_set)

        def changeEvent(self, event):
            super().changeEvent(event)
            try:
                if self.isMinimized():
                    QTimer.singleShot(250, _trim_process_tree_working_set)
            except Exception:
                pass

        def reveal_window(self):
            if self._revealed:
                return
            self._revealed = True
            try:
                screen = QApplication.primaryScreen()
                if screen:
                    avail = screen.availableGeometry()
                    geo = self.frameGeometry()
                    if not avail.intersects(geo):
                        self.move(
                            avail.x() + max(0, (avail.width() - self.width()) // 2),
                            avail.y() + max(0, (avail.height() - self.height()) // 2),
                        )
            except Exception:
                pass
            self.show()
            self.raise_()
            self.activateWindow()
            try:
                hwnd = int(self.winId())
                force_bring_to_front(hwnd)
                QTimer.singleShot(80, lambda: force_bring_to_front(hwnd))
            except Exception:
                pass

        def on_native_drag(self):
            try:
                if self.isMaximized():
                    cursor = QCursor.pos()
                    normal_w = 1180
                    self.showNormal()
                    new_x = max(0, cursor.x() - normal_w // 2)
                    new_y = max(0, cursor.y() - 25)
                    self.move(new_x, new_y)
                    QApplication.processEvents()

                hwnd = int(self.winId())
                ctypes.windll.user32.ReleaseCapture()
                ctypes.windll.user32.SendMessageW(hwnd, 0x0112, 0xF012, 0)

                cursor_pos = QCursor.pos()
                for screen in QApplication.screens():
                    geom = screen.geometry()
                    if geom.left() <= cursor_pos.x() <= geom.right() and (geom.top() - 15 <= cursor_pos.y() <= geom.top() + 20):
                        self.showMaximized()
                        break
            except Exception:
                pass

        def toggle_maximized(self):
            if self.isMaximized():
                self.showNormal()
            else:
                self.showMaximized()

        def on_download_requested(self, download):
            """Prompts for destination and reveals the exported file in Explorer once saved."""
            suggested = download.suggestedFileName() or download.downloadFileName() or "export.dat"
            user_profile = os.environ.get("USERPROFILE") or os.path.expanduser("~")
            downloads_dir = os.path.join(user_profile, "Downloads")
            default_dir = downloads_dir if os.path.isdir(downloads_dir) else user_profile
            default_path = os.path.join(default_dir, suggested)

            ext = os.path.splitext(suggested)[1].lower()
            if ext == ".csv":
                file_filter = "CSV Files (*.csv);;All Files (*)"
            elif ext == ".json":
                file_filter = "JSON Files (*.json);;All Files (*)"
            else:
                file_filter = "All Files (*)"

            dest_path, _ = QFileDialog.getSaveFileName(self, "Save Export", default_path, file_filter)
            if not dest_path:
                download.cancel()
                return

            download.setDownloadDirectory(os.path.dirname(dest_path))
            download.setDownloadFileName(os.path.basename(dest_path))
            self._active_downloads.append(download)

            def _on_finished():
                if download in self._active_downloads:
                    self._active_downloads.remove(download)
                if os.path.exists(dest_path):
                    _reveal_in_explorer(dest_path)

            download.finished.connect(_on_finished)
            download.accept()

        def nativeEvent(self, event_type, message):
            if event_type == b"windows_generic_MSG" and self._hidden_to_tray:
                try:
                    msg = wintypes.MSG.from_address(int(message))
                    if msg.message == 0x0018 and msg.wParam:  # WM_SHOWWINDOW (shown via Win32)
                        QTimer.singleShot(0, self._restore_from_tray)
                except Exception:
                    pass
            return super().nativeEvent(event_type, message)

        def _hide_to_tray(self):
            if self._hidden_to_tray:
                return
            self._hidden_to_tray = True
            self.hide()
            self._schedule_hidden_freeze(delay_ms=180)

        def _restore_from_tray(self):
            if not self._hidden_to_tray:
                return
            self._hidden_to_tray = False
            try:
                if self._hide_freeze_timer is not None:
                    self._hide_freeze_timer.stop()
                    self._hide_freeze_timer = None
            except Exception:
                pass
            try:
                if hasattr(QWebEnginePage, "LifecycleState"):
                    self.web_page.setLifecycleState(QWebEnginePage.LifecycleState.Active)
            except Exception:
                pass
            if not self._revealed:
                self._revealed = True
                try:
                    screen = QApplication.primaryScreen()
                    if screen:
                        avail = screen.availableGeometry()
                        geo = self.frameGeometry()
                        if not avail.intersects(geo):
                            self.move(
                                avail.x() + max(0, (avail.width() - self.width()) // 2),
                                avail.y() + max(0, (avail.height() - self.height()) // 2),
                            )
                except Exception:
                    pass
            self.show()
            self.raise_()
            self.activateWindow()
            try:
                hwnd = int(self.winId())
                force_bring_to_front(hwnd)
            except Exception:
                pass
            try:
                self._mem_trim_timer.start()
            except Exception:
                pass
            try:
                self.web_page.runJavaScript("window.__accOnShown && window.__accOnShown()")
            except Exception:
                pass

        def on_close_to_tray(self):
            self._hide_to_tray()

        def on_quit_all(self):
            try:
                import urllib.request
                req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/daemon/quit", method="POST")
                urllib.request.urlopen(req, timeout=0.5)
            except Exception:
                pass
            self.close()

        def closeEvent(self, event):
            try:
                if self._hide_freeze_timer is not None:
                    self._hide_freeze_timer.stop()
                    self._hide_freeze_timer = None
            except Exception:
                pass
            try:
                self._mem_trim_timer.stop()
            except Exception:
                pass
            try:
                self.browser.setUrl(QUrl("about:blank"))
                self.browser.deleteLater()
            except Exception:
                pass
            release_ui_mutex()
            event.accept()
            QApplication.instance().quit()
            threading.Thread(target=lambda: (time.sleep(0.15), os._exit(0)), daemon=True).start()

    app = QApplication(sys.argv)
    icon_path = _resolve_icon_path()
    app_icon = QIcon(icon_path) if icon_path else app.style().standardIcon(app.style().SP_ComputerIcon)
    app.setWindowIcon(app_icon)

    win = MainWindow(app_icon, start_hidden=start_hidden)
    exit_code = app.exec_()
    sys.exit(exit_code)


def _ensure_daemon_started():
    """Spawns --daemon detached if not already alive and waits up to 3s for HTTP readiness."""
    if is_daemon_alive():
        if is_server_ready():
            return True
        # Existing daemon is still booting; wait for its HTTP server instead of spawning a duplicate
        for _ in range(120):
            time.sleep(0.025)
            if is_server_ready():
                return True
        return False
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    subprocess.Popen(_spawn_cmd(["--daemon"]), creationflags=flags, close_fds=True)
    for _ in range(120):
        time.sleep(0.025)
        if is_server_ready():
            return True
    return False


def main():
    args = sys.argv[1:]

    if "--ui" in args:
        _ensure_daemon_started()
        run_ui(start_hidden=("--hidden" in args))
        return

    if any(arg in args for arg in ("--daemon", "--minimized", "--tray", "--hidden")):
        if not acquire_daemon_mutex():
            sys.exit(0)
        run_daemon()
        return

    # Default invocation (desktop shortcut, IPC fallback, or antigravity-cc://open)
    if is_daemon_alive():
        # Wait briefly if the daemon just started and is still binding the HTTP port
        if not is_server_ready():
            for _ in range(100):
                time.sleep(0.025)
                if is_server_ready():
                    break
        try:
            import urllib.request
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/open-ui", timeout=1.5) as r:
                if r.status == 200:
                    sys.exit(0)
        except Exception:
            pass
        # Old daemon wedged/unresponsive -> request clean quit first, then force-kill if needed
        try:
            import urllib.request
            req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/daemon/quit", method="POST")
            urllib.request.urlopen(req, timeout=0.6)
            time.sleep(0.5)
        except Exception:
            pass
        if is_daemon_alive():
            _kill_other_instances()
            time.sleep(0.3)

    _ensure_daemon_started()
    run_ui()

if __name__ == "__main__":
    main()
