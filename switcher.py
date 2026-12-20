"""
Quota Engine and Account Switcher for Antigravity Control Center.
Handles Windows DPAPI credential management, sequential quota polling with
circuit breakers, safe account switching, and reset clock calculations.
"""
import os
import re
import sys
import json
import copy
import time
import shutil
import subprocess
import tempfile
import threading
import ctypes
import ctypes.wintypes
import urllib.request
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

USERPROFILE = os.environ.get("USERPROFILE", "")
APPDATA = os.environ.get("APPDATA", "")
LOCALAPPDATA = os.environ.get("LOCALAPPDATA", "")

CRED_TARGET = "gemini:antigravity"
SWITCHER_DIR = os.path.join(USERPROFILE, ".gemini", "antigravity-switcher")
ACCOUNTS_DIR = os.path.join(SWITCHER_DIR, "accounts")
ACTIVE_FILE = os.path.join(SWITCHER_DIR, "active_email.txt")
AUTOPILOT_PID = os.path.join(SWITCHER_DIR, "autopilot.pid")
LOG_FILE = os.path.join(SWITCHER_DIR, "autopilot.log")
SWITCH_HISTORY_FILE = os.path.join(SWITCHER_DIR, "switch_history.json")

DPAPI_MAGIC = b"AGDPAPI1"

# In-memory and on-disk quota cache for instant app load (0ms cold-start)
_QUOTA_LOCK = threading.Lock()
_QUOTA_CACHE = {}
_QUOTA_CACHE_TIME = {}
_QUOTA_ERRORS = {}  # email -> {"error": str, "at": float}
_AGY_CLI_LOCK = threading.Lock()
_AGY_EXE_CACHE = {"path": None, "checked_at": 0.0}
CACHE_TTL = 300.0  # seconds fallback
ACTIVE_CACHE_TTL = 45.0  # Active account live TTL (~45s via official agy CLI)
ACTIVE_IDLE_TTL = 300.0  # Backoff TTL (5 mins) when idle / unobserved
ACTIVE_POST_TURN_MIN_INTERVAL = 20.0  # Min gap between instant post-turn refreshes
_RATE_LIMIT_COOLDOWN = 0.0  # Exponential backoff cooldown timestamp
_RATE_LIMIT_STREAK = 0  # Consecutive HTTP 429 counter (resets on HTTP 200)
_FORBIDDEN_COOLDOWN_SEC = 1800.0  # Per-account HTTP 403 cooldown (30 mins)
_FORBIDDEN_COOLDOWN = {}  # email -> unix timestamp when the 403 pause expires
RAPID_SWITCH_WINDOW_SEC = 1800.0  # Recent-switch guard window for the UI (30 mins)
QUOTA_CACHE_FILE = os.path.join(SWITCHER_DIR, "quotas_cache.json")


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def atomic_write_bytes(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".tmp_")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.remove(tmp_path)
        except Exception:
            pass
        raise


def atomic_write_text(path, text):
    atomic_write_bytes(path, text.encode("utf-8"))


def get_account_dir(email):
    """Safely resolves an account directory strictly inside ACCOUNTS_DIR."""
    if not email or not isinstance(email, str):
        return None
    cleaned = email.strip()
    if not cleaned or cleaned in (".", "..") or any(c in cleaned for c in ("/", "\\", "\x00")):
        return None
    base = os.path.abspath(ACCOUNTS_DIR)
    target = os.path.abspath(os.path.join(base, cleaned))
    try:
        if os.path.commonpath([base, target]) != base or target == base:
            return None
    except ValueError:
        return None
    return target


def dpapi_encrypt(plaintext_bytes):
    """Encrypts bytes using Windows DPAPI (current user scope). Returns original bytes if non-Windows."""
    if os.name != "nt" or not plaintext_bytes:
        return plaintext_bytes
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(plaintext_bytes, len(plaintext_bytes))
        blob_in = _DATA_BLOB(len(plaintext_bytes), buf)
        blob_out = _DATA_BLOB()
        # CRYPTPROTECT_UI_FORBIDDEN = 0x1
        if crypt32.CryptProtectData(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)):
            try:
                encrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
                return DPAPI_MAGIC + encrypted
            finally:
                kernel32.LocalFree(blob_out.pbData)
    except Exception:
        pass
    return plaintext_bytes


def dpapi_decrypt(blob_bytes):
    """Decrypts DPAPI-protected bytes if prefixed with DPAPI_MAGIC; otherwise returns legacy plaintext."""
    if not blob_bytes or not blob_bytes.startswith(DPAPI_MAGIC):
        return blob_bytes
    if os.name != "nt":
        return blob_bytes
    raw = blob_bytes[len(DPAPI_MAGIC):]
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DATA_BLOB(len(raw), buf)
    blob_out = _DATA_BLOB()
    if crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)):
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)
    raise ValueError("DPAPI decryption failed for credential blob")


def write_cred_blob(cred_file, plaintext_bytes):
    """Encrypts credential blob with DPAPI and writes it atomically."""
    protected = dpapi_encrypt(plaintext_bytes)
    atomic_write_bytes(cred_file, protected)


def read_cred_blob(cred_file):
    """Reads credential blob, decrypting DPAPI or auto-migrating legacy plaintext on read."""
    with open(cred_file, "rb") as f:
        raw = f.read()
    if raw.startswith(DPAPI_MAGIC):
        return dpapi_decrypt(raw)
    # Legacy plaintext JSON: migrate transparently to DPAPI at rest
    if os.name == "nt" and raw.lstrip().startswith(b"{"):
        try:
            write_cred_blob(cred_file, raw)
        except Exception:
            pass
    return raw


def load_quota_disk_cache():
    if os.path.exists(QUOTA_CACHE_FILE):
        try:
            with open(QUOTA_CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            quotas = data.get("quotas", {})
            with _QUOTA_LOCK:
                _QUOTA_CACHE.clear()
                _QUOTA_CACHE.update(quotas)
                _QUOTA_CACHE_TIME.clear()
                for acc, acc_data in quotas.items():
                    cached_at = 0.0
                    if isinstance(acc_data, dict):
                        try:
                            val = float(acc_data.get("cached_at") or 0.0)
                            if val > 0:
                                cached_at = val
                        except (TypeError, ValueError):
                            cached_at = 0.0
                    _QUOTA_CACHE_TIME[acc] = cached_at
        except Exception:
            pass


def save_quota_disk_cache():
    try:
        ensure_dirs()
        with _QUOTA_LOCK:
            snapshot = dict(_QUOTA_CACHE)
        atomic_write_text(QUOTA_CACHE_FILE, json.dumps({"quotas": snapshot, "time": time.time()}))
    except Exception:
        pass

load_quota_disk_cache()

class CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.wintypes.DWORD),
        ("Type", ctypes.wintypes.DWORD),
        ("TargetName", ctypes.wintypes.LPWSTR),
        ("Comment", ctypes.wintypes.LPWSTR),
        ("LastWritten", ctypes.wintypes.FILETIME),
        ("CredentialBlobSize", ctypes.wintypes.DWORD),
        ("CredentialBlob", ctypes.c_void_p),
        ("Persist", ctypes.wintypes.DWORD),
        ("AttributeCount", ctypes.wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", ctypes.wintypes.LPWSTR),
        ("UserName", ctypes.wintypes.LPWSTR),
    ]

PCREDENTIALW = ctypes.POINTER(CREDENTIALW)
advapi32 = ctypes.windll.advapi32

def ensure_dirs():
    os.makedirs(SWITCHER_DIR, exist_ok=True)
    os.makedirs(ACCOUNTS_DIR, exist_ok=True)

def read_windows_credential(target_name=CRED_TARGET):
    pcred = PCREDENTIALW()
    if not advapi32.CredReadW(target_name, 1, 0, ctypes.byref(pcred)):
        return None
    try:
        cred = pcred.contents
        blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        return {
            "target": cred.TargetName,
            "user_name": cred.UserName or "",
            "comment": cred.Comment or "",
            "persist": cred.Persist,
            "blob": blob
        }
    finally:
        advapi32.CredFree(pcred)

def write_windows_credential(target_name, blob, user_name="", comment="", persist=2):
    blob_bytes = blob if isinstance(blob, bytes) else blob.encode("utf-8")
    cred = CREDENTIALW()
    cred.Flags = 0
    cred.Type = 1  # CRED_TYPE_GENERIC
    cred.TargetName = target_name
    cred.Comment = comment if comment else None
    cred.CredentialBlobSize = len(blob_bytes)
    cred.CredentialBlob = ctypes.cast(ctypes.c_char_p(blob_bytes), ctypes.c_void_p)
    cred.Persist = int(persist) if persist else 2  # CRED_PERSIST_LOCAL_MACHINE by default
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = None
    cred.UserName = user_name or None
    return bool(advapi32.CredWriteW(ctypes.byref(cred), 0))

def delete_windows_credential(target_name=CRED_TARGET):
    return bool(advapi32.CredDeleteW(target_name, 1, 0))

def fetch_email_from_blob(blob):
    try:
        data = json.loads(blob.decode("utf-8", errors="ignore"))
        email = (
            data.get("id_token_email")
            or data.get("email")
            or data.get("user")
            or data.get("account")
        )
        if email:
            return email
        token_info = data.get("token")
        token_str = ""
        if isinstance(token_info, dict):
            token_str = token_info.get("access_token") or token_info.get("id_token") or ""
        elif isinstance(token_info, str):
            token_str = token_info
        id_token = data.get("id_token") or token_str
        if id_token and "." in id_token:
            parts = id_token.split(".")
            if len(parts) >= 2:
                import base64
                pad = len(parts[1]) % 4
                padded = parts[1] + ("=" * (4 - pad) if pad else "")
                payload = json.loads(base64.urlsafe_b64decode(padded.encode()).decode("utf-8", errors="ignore"))
                return payload.get("email")
    except Exception:
        pass
    return None

def _read_live_active_token(email):
    """
    Reads the live Windows Credential Manager session produced by the official Antigravity IDE.

    Returns a dict with "access_token" plus any expiry metadata, or None when the credential is
    missing, unreadable, or belongs to a different Google account. Read-only: never mints tokens.
    """
    if not email or not isinstance(email, str) or os.name != "nt":
        return None
    try:
        win = read_windows_credential(CRED_TARGET)
    except Exception:
        return None
    if not win or not win.get("blob"):
        return None
    blob = win["blob"]
    try:
        owner = fetch_email_from_blob(blob)
    except Exception:
        owner = None
    if not owner or str(owner).strip().lower() != email.strip().lower():
        return None
    try:
        data = json.loads(blob.decode("utf-8", errors="ignore"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    tok_obj = data.get("token")
    result = {}
    if isinstance(tok_obj, dict):
        result["access_token"] = tok_obj.get("access_token", "") or ""
        for key in ("expiry", "expiry_date", "expires_at"):
            if key in tok_obj:
                result[key] = tok_obj[key]
    elif isinstance(tok_obj, str):
        result["access_token"] = tok_obj
    else:
        result["access_token"] = data.get("access_token", "") or ""
    if not result.get("access_token"):
        return None
    return result


def _is_token_expired(tok_obj):
    """
    True only when an expiry field is present and the token is expired (30s safety margin).

    Understands "expiry" ISO-8601 strings and "expiry_date" / "expires_at" epoch seconds or
    milliseconds. Unknown/absent fields are treated as NOT expired — the API decides instead.
    """
    if not isinstance(tok_obj, dict):
        return False
    now = time.time()
    margin = 30.0

    def _from_epoch(value):
        try:
            num = float(value)
        except (TypeError, ValueError):
            return None
        if num <= 0:
            return None
        if num >= 1e12:  # milliseconds
            num /= 1000.0
        return num

    def _from_iso(value):
        text = str(value).strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except Exception:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        try:
            return dt.timestamp()
        except Exception:
            return None

    def _coerce(value):
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return _from_epoch(value)
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            if text.replace(".", "", 1).isdigit():
                epoch = _from_epoch(text)
                if epoch is not None:
                    return epoch
            return _from_iso(text)
        return None

    for key in ("expiry_date", "expires_at", "expiry"):
        if key not in tok_obj:
            continue
        ts = _coerce(tok_obj.get(key))
        if ts is None:
            continue
        return (now + margin) >= ts
    return False

def parse_reset_delta(reset_time_str):
    """
    Returns (human_delta, local_target_str)
    e.g. ('4h 37m', 'Today, 6:18 PM')
    """
    if not reset_time_str:
        return ("", "")
    try:
        ts_clean = reset_time_str.replace("Z", "+00:00")
        dt_utc = datetime.fromisoformat(ts_clean)
        dt_local = dt_utc.astimezone()
        now_local = datetime.now().astimezone()

        diff = dt_local - now_local
        total_seconds = int(diff.total_seconds())

        is_today = dt_local.date() == now_local.date()
        time_part = dt_local.strftime("%I:%M %p").lstrip("0")
        if is_today:
            local_target = f"Today, {time_part}"
        elif (dt_local.date() - now_local.date()).days == 1:
            local_target = f"Tmrw, {time_part}"
        else:
            local_target = f"{dt_local.strftime('%b %d')}, {time_part}"

        if total_seconds <= 0:
            return ("Ready", local_target)

        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60

        if hours >= 24:
            days = hours // 24
            rem_h = hours % 24
            delta_str = f"{days}d {rem_h}h"
        elif hours > 0:
            delta_str = f"{hours}h {minutes}m"
        else:
            delta_str = f"{minutes}m"

        return (delta_str, local_target)
    except Exception:
        return ("", "")

_ANTIGRAVITY_UA_CACHE = ("", 0.0)
_ANTIGRAVITY_UA_FALLBACK_VERSION = "2.37.0"
ACCOUNT_META_FILE = os.path.join(SWITCHER_DIR, "account_meta.json")
_ACCOUNT_META_LOCK = threading.Lock()
_TIER_CACHE = {}
_PROJECT_CACHE = {}
_TIER_CACHE_TIME = {}
_TIER_CACHE_TTL = 24 * 3600.0


def normalize_subscription_tier(lca_res):
    """Normalizes Google loadCodeAssist response into a short badge label & full tier name."""
    if not isinstance(lca_res, dict):
        return None
    paid = lca_res.get("paidTier") if isinstance(lca_res.get("paidTier"), dict) else None
    cur = lca_res.get("currentTier") if isinstance(lca_res.get("currentTier"), dict) else None
    g1_raw = lca_res.get("g1Tier") if isinstance(lca_res.get("g1Tier"), str) else ""

    source = paid or cur
    if not source and not g1_raw:
        return None

    tier_id = (source.get("id") if source else "") or g1_raw or ""
    tier_name = (source.get("name") if source else "") or tier_id or ""
    combined = f"{tier_id} {tier_name} {g1_raw}".lower()

    if "ultra" in combined:
        label = "ULTRA"
    elif "pro" in combined:
        label = "PRO"
    elif "plus" in combined:
        label = "PLUS"
    elif "enterprise" in combined:
        label = "ENT"
    elif "standard" in combined:
        label = "STD"
    elif "free" in combined or tier_id:
        label = "FREE"
    else:
        return None

    return {
        "tier_id": tier_id,
        "tier_label": label,
        "tier_name": tier_name or label,
    }


def fetch_account_code_assist_info(email, access_token, ua, force_refresh=False, raise_on_401=False):
    """Fetches and caches an account's Google subscription tier & cloudaicompanionProject via loadCodeAssist."""
    now = time.time()
    with _QUOTA_LOCK:
        cached_tier = _TIER_CACHE.get(email)
        cached_project = _PROJECT_CACHE.get(email, "")
        cached_at = _TIER_CACHE_TIME.get(email, 0.0)
        if not force_refresh and (cached_tier or cached_project) and (now - cached_at) < _TIER_CACHE_TTL:
            return (dict(cached_tier) if cached_tier else None, cached_project)

    if not access_token:
        return (dict(cached_tier) if cached_tier else None, cached_project)

    try:
        req = urllib.request.Request(
            "https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist",
            data=b'{"metadata":{"ideType":"ANTIGRAVITY"}}',
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
                "User-Agent": ua,
            },
        )
        with urllib.request.urlopen(req, timeout=3.5) as r:
            res = json.loads(r.read().decode("utf-8"))
        tier = normalize_subscription_tier(res)
        raw_project = res.get("cloudaicompanionProject")
        project = raw_project.strip() if isinstance(raw_project, str) else ""
        if tier or project:
            with _QUOTA_LOCK:
                if tier:
                    _TIER_CACHE[email] = tier
                if project:
                    _PROJECT_CACHE[email] = project
                _TIER_CACHE_TIME[email] = now
            return (
                dict(tier) if tier else (dict(cached_tier) if cached_tier else None),
                project or cached_project,
            )
    except urllib.error.HTTPError as e:
        if raise_on_401 and e.code == 401:
            raise
    except Exception:
        pass
    return (dict(cached_tier) if cached_tier else None, cached_project)


def fetch_account_tier(email, access_token, ua, force_refresh=False):
    """Fetches and caches an account's Google subscription tier via loadCodeAssist."""
    tier, _ = fetch_account_code_assist_info(email, access_token, ua, force_refresh=force_refresh)
    return tier


def load_account_meta(meta_file=None):
    """Loads user-defined per-account plan tags and subscription end dates."""
    target = meta_file or ACCOUNT_META_FILE
    with _ACCOUNT_META_LOCK:
        if not os.path.exists(target):
            return {}
        try:
            with open(target, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                return {k: dict(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)}
        except Exception:
            pass
        return {}


def update_account_meta(email, custom_plan=None, sub_end_date=None, sub_recurring=None, hidden=None, meta_file=None):
    """Validates and atomically persists custom plan tag, renewal date, and hidden flag for an account."""
    if not isinstance(email, str) or not email.strip():
        raise ValueError("Account email is required")
    clean_email = email.strip()

    clean_plan = ""
    if custom_plan is not None:
        clean_plan = str(custom_plan).strip()
        if len(clean_plan) > 16:
            raise ValueError("Custom plan tag must be 16 characters or fewer")

    clean_date = ""
    if sub_end_date is not None:
        clean_date = str(sub_end_date).strip()
        if clean_date:
            try:
                datetime.strptime(clean_date, "%Y-%m-%d")
            except ValueError:
                raise ValueError("Subscription date must use YYYY-MM-DD format")

    clean_recurring = bool(sub_recurring) if sub_recurring is not None else False

    target = meta_file or ACCOUNT_META_FILE
    ensure_dirs()
    with _ACCOUNT_META_LOCK:
        data = {}
        if os.path.exists(target):
            try:
                with open(target, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    data = raw
            except Exception:
                data = {}

        entry = dict(data.get(clean_email, {})) if isinstance(data.get(clean_email), dict) else {}
        if custom_plan is not None:
            entry["custom_plan"] = clean_plan
        if sub_end_date is not None:
            entry["sub_end_date"] = clean_date
        if sub_recurring is not None:
            entry["sub_recurring"] = clean_recurring
        if hidden is not None:
            if bool(hidden):
                entry["hidden"] = True
            else:
                entry.pop("hidden", None)

        if not entry.get("custom_plan") and not entry.get("sub_end_date") and not entry.get("hidden"):
            data.pop(clean_email, None)
            result = {}
        else:
            data[clean_email] = entry
            result = dict(entry)

        atomic_write_text(target, json.dumps(data, indent=2))
        return result


class _VS_FIXEDFILEINFO(ctypes.Structure):
    _fields_ = [
        ("dwSignature", ctypes.c_uint32),
        ("dwStrucVersion", ctypes.c_uint32),
        ("dwFileVersionMS", ctypes.c_uint32),
        ("dwFileVersionLS", ctypes.c_uint32),
        ("dwProductVersionMS", ctypes.c_uint32),
        ("dwProductVersionLS", ctypes.c_uint32),
        ("dwFileFlagsMask", ctypes.c_uint32),
        ("dwFileFlags", ctypes.c_uint32),
        ("dwFileOS", ctypes.c_uint32),
        ("dwFileType", ctypes.c_uint32),
        ("dwFileSubtype", ctypes.c_uint32),
        ("dwFileDateMS", ctypes.c_uint32),
        ("dwFileDateLS", ctypes.c_uint32),
    ]


def _read_exe_file_version(exe_path):
    """Reads Major.Minor.Build from a Windows PE file's VS_FIXEDFILEINFO."""
    try:
        if not exe_path or not os.path.isfile(exe_path):
            return None
        ver_dll = ctypes.windll.version
        dummy = ctypes.c_uint32(0)
        size = ver_dll.GetFileVersionInfoSizeW(ctypes.c_wchar_p(exe_path), ctypes.byref(dummy))
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ver_dll.GetFileVersionInfoW(ctypes.c_wchar_p(exe_path), 0, size, buf):
            return None
        lp_buf = ctypes.c_void_p()
        u_len = ctypes.c_uint(0)
        if not ver_dll.VerQueryValueW(buf, ctypes.c_wchar_p("\\"), ctypes.byref(lp_buf), ctypes.byref(u_len)):
            return None
        if not lp_buf.value or u_len.value < ctypes.sizeof(_VS_FIXEDFILEINFO):
            return None
        info = _VS_FIXEDFILEINFO.from_address(lp_buf.value)
        if info.dwSignature != 0xFEEF04BD:
            return None
        major = (info.dwFileVersionMS >> 16) & 0xFFFF
        minor = info.dwFileVersionMS & 0xFFFF
        build = (info.dwFileVersionLS >> 16) & 0xFFFF
        if major > 0:
            return f"{major}.{minor}.{build}"
    except Exception:
        pass
    return None


def get_antigravity_hub_user_agent():
    """Returns Antigravity Hub's User-Agent matching the installed Antigravity.exe version."""
    global _ANTIGRAVITY_UA_CACHE
    now = time.time()
    cached_ua, cached_at = _ANTIGRAVITY_UA_CACHE
    if cached_ua and (now - cached_at) < 300.0:
        return cached_ua

    ver = None
    candidates = [
        os.path.join(LOCALAPPDATA, "Programs", "Antigravity", "Antigravity.exe"),
        os.path.join(LOCALAPPDATA, "Programs", "antigravity", "Antigravity.exe"),
        os.path.join(os.environ.get("ProgramFiles", "C:\\Program Files"), "Antigravity", "Antigravity.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)"), "Antigravity", "Antigravity.exe"),
    ]
    for path in candidates:
        ver = _read_exe_file_version(path)
        if ver:
            break
    if not ver:
        found = shutil.which("antigravity") or shutil.which("Antigravity.exe")
        if found:
            ver = _read_exe_file_version(found)

    ua = f"antigravity/hub/{ver or _ANTIGRAVITY_UA_FALLBACK_VERSION} windows/amd64"
    _ANTIGRAVITY_UA_CACHE = (ua, now)
    return ua


def recompute_cached_reset_deltas(quotas_dict):
    """
    Recomputes human-readable reset deltas and locally auto-resets elapsed cycles
    for already-cached quota payloads.

    Purely local clock math (zero network calls, zero credential reads):
      - Keeps future countdowns fresh ("resets in ...").
      - Once a 5h or weekly bucket's `resetTime` has passed (`delta == "Ready"`),
        automatically restores `remaining` to 100.0% and clears the stale past
        timestamp so standby accounts reflect their refilled cycle immediately.
      - If a group's weekly cycle has reset, its 5h window is also restored to 100.0%.
    """
    if not isinstance(quotas_dict, dict):
        return quotas_dict
    for _acc, acc_data in quotas_dict.items():
        if not isinstance(acc_data, dict):
            continue
        for group_key in ("gemini", "claude"):
            group = acc_data.get(group_key)
            if not isinstance(group, dict):
                continue
            weekly_auto_reset = False
            for bucket_key in ("5h", "weekly"):
                bucket = group.get(bucket_key)
                if not isinstance(bucket, dict):
                    continue
                reset_time = bucket.get("resetTime")
                if not reset_time:
                    continue
                delta, local_target = parse_reset_delta(reset_time)
                if delta == "Ready":
                    bucket["remaining"] = 100.0
                    bucket["resetDelta"] = "Ready"
                    bucket["resetLocalTime"] = ""
                    bucket["autoReset"] = True
                    if bucket_key == "weekly":
                        weekly_auto_reset = True
                else:
                    bucket["resetDelta"] = delta
                    bucket["resetLocalTime"] = local_target
            if weekly_auto_reset:
                b5h = group.get("5h")
                if isinstance(b5h, dict) and (b5h.get("remaining") is None or b5h.get("remaining", 100.0) < 100.0):
                    b5h["remaining"] = 100.0
                    b5h["resetDelta"] = "Ready"
                    b5h["resetLocalTime"] = ""
                    b5h["autoReset"] = True
    return quotas_dict


def find_agy_exe(force_refresh=False):
    """Locate the official installed Antigravity CLI (`agy.exe`) binary, if present."""
    now = time.time()
    if not force_refresh and (now - _AGY_EXE_CACHE["checked_at"]) < 60.0:
        cached = _AGY_EXE_CACHE["path"]
        if not cached or os.path.exists(cached):
            return cached

    found = None
    candidates = [
        shutil.which("agy"),
        shutil.which("agy.exe"),
        os.path.join(LOCALAPPDATA, "agy", "bin", "agy.exe") if LOCALAPPDATA else "",
        os.path.join(USERPROFILE, "AppData", "Local", "agy", "bin", "agy.exe") if USERPROFILE else "",
        os.path.join(LOCALAPPDATA, "Programs", "agy", "agy.exe") if LOCALAPPDATA else "",
    ]
    for cand in candidates:
        if cand and os.path.exists(cand):
            try:
                found = str(Path(cand).resolve())
            except Exception:
                found = cand
            break

    _AGY_EXE_CACHE["path"] = found
    _AGY_EXE_CACHE["checked_at"] = now
    return found


def _parse_agy_usage_json(raw_stdout):
    """Parse JSON returned by `agy usage --json` into Control Center's quota summary shape."""
    if not raw_stdout or not isinstance(raw_stdout, str):
        return None
    text = raw_stdout.strip()
    if not text:
        return None
    # Tolerate any leading non-JSON lines if the CLI prints notices before the JSON object.
    brace = text.find("{")
    if brace > 0:
        text = text[brace:]
    try:
        data = json.loads(text)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("status") and str(data.get("status")).upper() != "SUCCESS":
        return None
    cmd = data.get("command")
    cmd_data = cmd.get("data") if isinstance(cmd, dict) else None
    groups = cmd_data.get("groups") if isinstance(cmd_data, dict) else None
    if not isinstance(groups, list) or not groups:
        return None

    summary = {}
    for g in groups:
        if not isinstance(g, dict):
            continue
        g_name = str(g.get("name") or g.get("displayName") or "")
        buckets = {}
        for b in g.get("buckets") or []:
            if not isinstance(b, dict):
                continue
            w = str(b.get("window") or "").strip().lower()
            if not w:
                bid = str(b.get("id") or "").lower()
                if "weekly" in bid:
                    w = "weekly"
                elif "5h" in bid:
                    w = "5h"
            if not w:
                continue
            raw_frac = b.get("remaining_fraction")
            if raw_frac is None:
                raw_frac = b.get("remainingFraction", 1.0)
            try:
                rem = float(raw_frac) * 100.0
            except (TypeError, ValueError):
                continue
            rt = str(b.get("reset_time") or b.get("resetTime") or "")
            delta, local_target = parse_reset_delta(rt)
            buckets[w] = {
                "remaining": round(rem, 2),
                "resetTime": rt,
                "resetDelta": delta,
                "resetLocalTime": local_target,
            }
        if not buckets:
            continue
        g_lower = g_name.lower()
        if "gemini" in g_lower:
            summary["gemini"] = buckets
        elif "claude" in g_lower or "gpt" in g_lower:
            summary["claude"] = buckets

    return summary if summary else None


def _hidden_startupinfo():
    """Return a Windows STARTUPINFO that hides any inherited/child console windows."""
    if os.name != "nt":
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    return si


def _get_agy_cli_signed_in_email(agy_exe, clean_env, creationflags, timeout_sec=8.0, startupinfo=None):
    """Return the email reported by `agy login --status`, or None if unavailable."""
    try:
        proc = subprocess.run(
            [agy_exe, "login", "--status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            env=clean_env,
            creationflags=creationflags,
            startupinfo=startupinfo,
            timeout=timeout_sec,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    m = re.search(r"Signed in as\s+([^\s(]+)", out, re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return None


def fetch_quota_via_agy_cli(expected_email=None, timeout_sec=15.0):
    """
    Fetch live quota for the active account using the official unmodified `agy usage --json` CLI.

    Returns:
      - None when the `agy` CLI binary is not installed (caller may fall back).
      - {"error": "..."} on account mismatch or CLI execution error.
      - Parsed quota summary dict (with `source="agy_cli"`) on success.
    """
    agy_exe = find_agy_exe()
    if not agy_exe:
        return None

    clean_env = build_clean_launch_env()
    # Prevent agy.exe from spawning detached `--bg-updater` -> `agy.exe --version`
    # every ~15 minutes, which flashes a visible Windows console window on screen.
    # agy.exe checks for the literal string "true" (not "1").
    clean_env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    startupinfo = _hidden_startupinfo()

    with _AGY_CLI_LOCK:
        if expected_email:
            cli_email = _get_agy_cli_signed_in_email(
                agy_exe, clean_env, creationflags, timeout_sec=8.0, startupinfo=startupinfo
            )
            if cli_email and cli_email.strip().lower() != expected_email.strip().lower():
                return {
                    "error": f"Antigravity CLI is signed in as {cli_email}, not {expected_email}",
                    "cli_email": cli_email,
                }
        try:
            proc = subprocess.run(
                [agy_exe, "usage", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                env=clean_env,
                creationflags=creationflags,
                startupinfo=startupinfo,
                timeout=timeout_sec,
            )
        except subprocess.TimeoutExpired:
            return {"error": "Official agy usage timed out"}
        except Exception as e:
            return {"error": f"Official agy usage failed: {e}"}

    if proc.returncode != 0:
        err_line = (proc.stderr or proc.stdout or "").strip().splitlines()
        msg = err_line[-1][:140] if err_line else f"exit code {proc.returncode}"
        return {"error": f"Official agy usage error: {msg}"}

    parsed = _parse_agy_usage_json(proc.stdout)
    if not parsed:
        return {"error": "Could not parse official agy usage output"}
    parsed["source"] = "agy_cli"
    return parsed


def fetch_quota_summary(email, force_refresh=False, allow_live_cred=True):
    """
    Fetches quota for one account with a quiet RPC budget.

    Circuit breakers (zero network calls while active):
      * per-account HTTP 403 pause -> _FORBIDDEN_COOLDOWN (30 mins)
      * global HTTP 429 backoff    -> _RATE_LIMIT_COOLDOWN (exponential, capped 30 mins)

    The active account's live Windows Credential session is preferred when available. Tokens are
    never minted or refreshed from here: this app holds no OAuth client secret.
    """
    global _RATE_LIMIT_COOLDOWN, _RATE_LIMIT_STREAK
    now = time.time()

    def _cached_copy():
        with _QUOTA_LOCK:
            cached = _QUOTA_CACHE.get(email)
        if not isinstance(cached, dict):
            return None
        snapshot = copy.deepcopy(cached)
        recompute_cached_reset_deltas({email: snapshot})
        return snapshot

    # 1. Per-account HTTP 403 pause — never hit the network again while it lasts.
    forbidden_until = _FORBIDDEN_COOLDOWN.get(email, 0)
    if forbidden_until > now:
        return {"error": "HTTP 403: Access restricted (paused 30m)", "forbidden_until": forbidden_until}

    # 2. Global HTTP 429 backoff — prefer the last known good payload.
    if _RATE_LIMIT_COOLDOWN > now:
        cached = _cached_copy()
        if cached is not None:
            return cached
        return {"error": "HTTP 429: Rate limited by Google (backing off)", "rate_limited_until": _RATE_LIMIT_COOLDOWN}

    # 3. Fresh cache hit.
    if not force_refresh:
        with _QUOTA_LOCK:
            cached = _QUOTA_CACHE.get(email)
            cached_at = _QUOTA_CACHE_TIME.get(email, 0.0)
        if isinstance(cached, dict) and (now - cached_at) < ACTIVE_CACHE_TTL:
            fresh = copy.deepcopy(cached)
            recompute_cached_reset_deltas({email: fresh})
            return fresh

    ensure_dirs()
    acc_dir = get_account_dir(email)
    if not acc_dir:
        return {"error": "Invalid account identifier"}
    cred_file = os.path.join(acc_dir, "cred.bin")

    # Resolve active status & try the official unmodified `agy usage --json` CLI first for the
    # active account: zero OAuth client secret, zero third-party private API calls, and native
    # token renewal handled by Google's own binary.
    tok_obj = None
    access_token = ""
    cli_error = ""
    is_live_active = False
    if allow_live_cred:
        try:
            live_email = get_active_email(allow_cred_read=True)
        except Exception:
            live_email = "default"
        if live_email and str(live_email).strip().lower() == email.strip().lower():
            is_live_active = True
            cli_res = fetch_quota_via_agy_cli(expected_email=email)
            if isinstance(cli_res, dict):
                if "error" not in cli_res and (cli_res.get("gemini") or cli_res.get("claude")):
                    _RATE_LIMIT_STREAK = 0
                    _FORBIDDEN_COOLDOWN.pop(email, None)
                    with _QUOTA_LOCK:
                        prev = _QUOTA_CACHE.get(email, {})
                        if isinstance(prev, dict) and isinstance(prev.get("tier"), dict) and "tier" not in cli_res:
                            cli_res["tier"] = copy.deepcopy(prev["tier"])
                        cli_res["cached_at"] = now
                        _QUOTA_CACHE[email] = copy.deepcopy(cli_res)
                        _QUOTA_CACHE_TIME[email] = now
                        _QUOTA_ERRORS.pop(email, None)
                    return copy.deepcopy(cli_res)
                if cli_res.get("error"):
                    cli_error = str(cli_res["error"])

            live_tok = _read_live_active_token(email)
            if live_tok and live_tok.get("access_token"):
                tok_obj = live_tok
                access_token = live_tok["access_token"]

    if not access_token:
        if not os.path.exists(cred_file):
            return {"error": cli_error or "No credential file found"}
        try:
            blob = read_cred_blob(cred_file)
            cred_data = json.loads(blob.decode("utf-8", errors="ignore"))
        except Exception as e:
            return {"error": cli_error or f"Failed to load credentials: {e}"}
        saved_tok = cred_data.get("token") if isinstance(cred_data, dict) else None
        if isinstance(saved_tok, dict):
            tok_obj = saved_tok
            access_token = saved_tok.get("access_token", "") or ""
        elif isinstance(saved_tok, str):
            tok_obj = {"access_token": saved_tok}
            access_token = saved_tok

    if not access_token or _is_token_expired(tok_obj):
        if is_live_active and cli_error:
            return {"error": cli_error}
        if not is_live_active:
            return {"error": "Saved session expired — switch to this account to refresh"}
        return {"error": "Session token expired — open Antigravity to refresh"}

    ua = get_antigravity_hub_user_agent()
    url = "https://daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary"

    # Tier & cloudaicompanionProject come from loadCodeAssist through the 24h cache — never forced.
    try:
        tier_info, project = fetch_account_code_assist_info(
            email, access_token, ua, force_refresh=False, raise_on_401=True
        )
    except urllib.error.HTTPError as e:
        if e.code == 401:
            if not is_live_active:
                return {"error": "Saved session expired — switch to this account to refresh"}
            return {"error": "Session token expired — open Antigravity to refresh"}
        tier_info, project = (None, "")
    except Exception:
        tier_info, project = (None, "")

    def _build_body(proj):
        return json.dumps({"project": proj}).encode("utf-8") if proj else b"{}"

    def do_call(tok, proj=""):
        req = urllib.request.Request(
            url,
            data=_build_body(proj),
            headers={
                "Authorization": f"Bearer {tok}",
                "Content-Type": "application/json",
                "User-Agent": ua
            }
        )
        with urllib.request.urlopen(req, timeout=3.5) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        try:
            res = do_call(access_token, project)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                # Never loop with a refresh: the official IDE owns token renewal.
                if not is_live_active:
                    return {"error": "Saved session expired — switch to this account to refresh"}
                return {"error": "Session token expired — open Antigravity to refresh"}
            if e.code == 403:
                until = time.time() + _FORBIDDEN_COOLDOWN_SEC
                _FORBIDDEN_COOLDOWN[email] = until
                return {"error": "HTTP 403: Access restricted (paused 30m)", "forbidden_until": until}
            if e.code == 429:
                _RATE_LIMIT_STREAK += 1
                delay = min(1800.0, 120.0 * (2 ** (_RATE_LIMIT_STREAK - 1)))
                _RATE_LIMIT_COOLDOWN = time.time() + delay
                cached = _cached_copy()
                if cached is not None:
                    return cached
                return {
                    "error": "HTTP 429: Rate limited by Google (backing off)",
                    "rate_limited_until": _RATE_LIMIT_COOLDOWN,
                }
            return {"error": f"HTTP {e.code}"}

        # HTTP 200 — clear the breakers for this account.
        _RATE_LIMIT_STREAK = 0
        _FORBIDDEN_COOLDOWN.pop(email, None)

        summary = {}
        for g in res.get("groups", []):
            g_name = g.get("displayName", "")
            buckets = {}
            for b in g.get("buckets", []):
                w = b.get("window", "")
                rem = float(b.get("remainingFraction", 1.0)) * 100.0
                rt = b.get("resetTime", "")
                delta, local_target = parse_reset_delta(rt)
                buckets[w] = {
                    "remaining": round(rem, 2),
                    "resetTime": rt,
                    "resetDelta": delta,
                    "resetLocalTime": local_target
                }

            if "Gemini" in g_name:
                summary["gemini"] = buckets
            elif "Claude" in g_name:
                summary["claude"] = buckets

        # Fallback: some accounts on newer model rollouts omit the Gemini (or Claude)
        # group in retrieveUserQuotaSummary; fill missing 5h buckets via retrieveUserQuota.
        # Guard: Starter/Free accounts only have a weekly bucket (reset >12h away / matching
        # weekly.resetTime), so never mislabel a weekly bucket as a 5h cycle — and skip the extra
        # RPC entirely for them, keeping Free plan checks at exactly one call.
        tier_label = tier_info.get("tier_label", "") if isinstance(tier_info, dict) else ""
        need_gemini_5h = not summary.get("gemini", {}).get("5h")
        need_claude_5h = not summary.get("claude", {}).get("5h")
        if tier_label == "FREE":
            need_gemini_5h = False
            need_claude_5h = False
        if need_gemini_5h or need_claude_5h:
            try:
                fb_req = urllib.request.Request(
                    "https://daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuota",
                    data=_build_body(project),
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "application/json",
                        "User-Agent": ua
                    }
                )
                with urllib.request.urlopen(fb_req, timeout=3.5) as fb_r:
                    fb_res = json.loads(fb_r.read().decode("utf-8"))

                gemini_weekly_rt = summary.get("gemini", {}).get("weekly", {}).get("resetTime", "")
                claude_weekly_rt = summary.get("claude", {}).get("weekly", {}).get("resetTime", "")
                g_best = None
                c_best = None
                for b in fb_res.get("buckets", []):
                    mid = (b.get("modelId") or "").lower()
                    if not mid or mid.startswith("tab_") or "remainingFraction" not in b:
                        continue
                    try:
                        rem = float(b["remainingFraction"]) * 100.0
                    except (TypeError, ValueError):
                        continue
                    rt = b.get("resetTime", "")
                    is_short_window = (not rt) or (get_seconds_until_reset(rt) <= 12 * 3600)
                    if need_gemini_5h and "gemini" in mid:
                        if is_short_window and (not gemini_weekly_rt or rt != gemini_weekly_rt):
                            if g_best is None or rem < g_best[0]:
                                g_best = (rem, rt)
                    elif need_claude_5h and ("claude" in mid or "gpt" in mid):
                        if is_short_window and (not claude_weekly_rt or rt != claude_weekly_rt):
                            if c_best is None or rem < c_best[0]:
                                c_best = (rem, rt)

                if g_best is not None:
                    delta, local_target = parse_reset_delta(g_best[1])
                    summary.setdefault("gemini", {})["5h"] = {
                        "remaining": round(g_best[0], 2),
                        "resetTime": g_best[1],
                        "resetDelta": delta,
                        "resetLocalTime": local_target
                    }
                if c_best is not None:
                    delta, local_target = parse_reset_delta(c_best[1])
                    summary.setdefault("claude", {})["5h"] = {
                        "remaining": round(c_best[0], 2),
                        "resetTime": c_best[1],
                        "resetDelta": delta,
                        "resetLocalTime": local_target
                    }
            except Exception:
                pass

        if not tier_info:
            with _QUOTA_LOCK:
                prev = _QUOTA_CACHE.get(email, {})
                if isinstance(prev, dict) and isinstance(prev.get("tier"), dict):
                    tier_info = copy.deepcopy(prev["tier"])
        if tier_info:
            summary["tier"] = tier_info

        summary["cached_at"] = now
        with _QUOTA_LOCK:
            _QUOTA_CACHE[email] = copy.deepcopy(summary)
            _QUOTA_CACHE_TIME[email] = now
            _QUOTA_ERRORS.pop(email, None)
        return copy.deepcopy(summary)
    except Exception as e:
        return {"error": str(e)}

def get_account_meta_info(accounts):
    """
    Inspects credentials for all accounts to identify actual Google account ownership
    and detect duplicate tokens across account profiles.
    """
    token_map = {}
    info_map = {}

    for acc in accounts:
        acc_dir = get_account_dir(acc)
        if not acc_dir:
            continue
        cred_file = os.path.join(acc_dir, "cred.bin")
        meta_file = os.path.join(acc_dir, "meta.json")
        google_account = acc
        rf_token = None

        if os.path.exists(cred_file):
            try:
                blob = read_cred_blob(cred_file)
                data = json.loads(blob.decode("utf-8", errors="ignore"))
                tok_obj = data.get("token", {})
                if isinstance(tok_obj, dict):
                    rf_token = tok_obj.get("refresh_token")
                extracted = fetch_email_from_blob(blob)
                if extracted:
                    google_account = extracted
            except Exception:
                pass

        if os.path.exists(meta_file):
            try:
                with open(meta_file, "r", encoding="utf-8") as f:
                    meta_d = json.load(f)
                    if "google_account" in meta_d:
                        google_account = meta_d["google_account"]
            except Exception:
                pass

        info_map[acc] = {
            "google_account": google_account,
            "refresh_token": rf_token,
            "is_duplicate": False,
            "duplicate_of": None
        }
        if rf_token:
            token_map.setdefault(rf_token, []).append(acc)

    for rf_token, acc_list in token_map.items():
        if len(acc_list) > 1:
            canonical = acc_list[0]
            for a in acc_list:
                if info_map[a]["google_account"] == a:
                    canonical = a
                    break
            for a in acc_list:
                if a != canonical:
                    info_map[a]["is_duplicate"] = True
                    info_map[a]["duplicate_of"] = canonical
                    if info_map[a]["google_account"] == a:
                        info_map[a]["google_account"] = info_map[canonical]["google_account"]

    return info_map

def _attach_account_meta(res, email):
    """Attaches google_account / duplicate metadata to a single quota payload (local only)."""
    if not isinstance(res, dict):
        return res
    try:
        meta = get_account_meta_info([email]).get(email, {})
    except Exception:
        meta = {}
    res["google_account"] = meta.get("google_account", email)
    res["is_duplicate"] = meta.get("is_duplicate", False)
    res["duplicate_of"] = meta.get("duplicate_of", None)
    return res


def fetch_active_quota(active_email, force_refresh=False):
    """
    Sequential quota check for the ACTIVE account only (one network path, never a parallel blast).

    Returns {} when there is no usable active account.
    """
    if not active_email or not isinstance(active_email, str):
        return {}
    email = active_email.strip()
    if not email or email == "default" or not get_account_dir(email):
        return {}

    res = fetch_quota_summary(email, force_refresh=force_refresh, allow_live_cred=True)
    _attach_account_meta(res, email)
    if isinstance(res, dict) and res.get("error"):
        with _QUOTA_LOCK:
            _QUOTA_ERRORS[email] = {"error": str(res["error"]), "at": time.time()}
    else:
        with _QUOTA_LOCK:
            _QUOTA_ERRORS.pop(email, None)
        save_quota_disk_cache()
    return {email: res}


def fetch_single_account_quota(email, force_refresh=True):
    """Sequential quota check for one explicitly requested account."""
    if not email or not isinstance(email, str):
        return {"error": "Invalid account identifier"}
    target = email.strip()
    if not target or not get_account_dir(target):
        return {"error": "Invalid account identifier"}
    try:
        active_email = get_active_email(allow_cred_read=True)
    except Exception:
        active_email = "default"

    res = fetch_quota_summary(
        target, force_refresh=force_refresh, allow_live_cred=(target == active_email)
    )
    _attach_account_meta(res, target)
    if isinstance(res, dict) and res.get("error"):
        with _QUOTA_LOCK:
            _QUOTA_ERRORS[target] = {"error": str(res["error"]), "at": time.time()}
    else:
        with _QUOTA_LOCK:
            _QUOTA_ERRORS.pop(target, None)
        save_quota_disk_cache()
    return res


def get_cached_quotas(accounts, include_meta=True):
    """
    Builds a quota payload strictly from the in-memory cache.

    Zero network calls and zero CredReadW: refresh deltas are recomputed locally only.
    """
    result = {}
    accs = [a for a in (accounts or []) if isinstance(a, str) and a.strip()]
    with _QUOTA_LOCK:
        for acc in accs:
            cached = _QUOTA_CACHE.get(acc)
            entry = copy.deepcopy(cached) if isinstance(cached, dict) else {}
            err_info = _QUOTA_ERRORS.get(acc)
            if isinstance(err_info, dict) and err_info.get("error"):
                entry["refresh_error"] = err_info["error"]
                entry["refresh_error_at"] = err_info.get("at", 0.0)
            result[acc] = entry
    recompute_cached_reset_deltas(result)
    if include_meta and accs:
        try:
            meta_info = get_account_meta_info(accs)
        except Exception:
            meta_info = {}
        for acc, res in result.items():
            if not res:
                continue  # never fabricate a payload for an account with no cached quota
            m = meta_info.get(acc, {})
            res["google_account"] = m.get("google_account", acc)
            res["is_duplicate"] = m.get("is_duplicate", False)
            res["duplicate_of"] = m.get("duplicate_of", None)
    return result

def get_saved_accounts(allow_cred_read=True):
    ensure_dirs()
    accs = []
    if os.path.exists(ACCOUNTS_DIR):
        for name in os.listdir(ACCOUNTS_DIR):
            p = os.path.join(ACCOUNTS_DIR, name)
            if os.path.isdir(p) and os.path.exists(os.path.join(p, "cred.bin")):
                accs.append(name)
    active = get_active_email(allow_cred_read=allow_cred_read)
    if active and active != "default" and active not in accs:
        accs.append(active)
    return sorted(list(set(accs)))

def get_active_email(allow_cred_read=True):
    if os.path.exists(ACTIVE_FILE):
        try:
            with open(ACTIVE_FILE, "r", encoding="utf-8") as f:
                em = f.read().strip()
                if em:
                    return em
        except Exception:
            pass
    if not allow_cred_read:
        return "default"
    win = read_windows_credential()
    if win and win.get("blob"):
        em = fetch_email_from_blob(win["blob"])
        if em:
            atomic_write_text(ACTIVE_FILE, em)
            return em
    return "default"

def save_active_credential():
    ensure_dirs()
    cred = read_windows_credential()
    if not cred:
        return None
    email = fetch_email_from_blob(cred["blob"])
    if not email:
        email = get_active_email()
    if not email:
        email = "default"

    acc_dir = get_account_dir(email)
    if not acc_dir:
        return None
    os.makedirs(acc_dir, exist_ok=True)
    write_cred_blob(os.path.join(acc_dir, "cred.bin"), cred["blob"])
    atomic_write_text(
        os.path.join(acc_dir, "meta.json"),
        json.dumps({
            "email": email,
            "user_name": cred.get("user_name", ""),
            "comment": cred.get("comment", ""),
            "persist": cred.get("persist", 2),
            "updated": datetime.now().isoformat(),
        }, indent=2)
    )
    atomic_write_text(ACTIVE_FILE, email)
    return email

def clear_session_cache():
    cleaned = 0
    patterns = [
        os.path.join(APPDATA, "Antigravity", "DevToolsActivePort"),
        os.path.join(APPDATA, "Antigravity", "SingletonLock"),
        os.path.join(APPDATA, "Antigravity", "SingletonSocket"),
        os.path.join(APPDATA, "Antigravity", "SingletonCookie"),
    ]
    for p in patterns:
        if os.path.exists(p):
            try:
                os.remove(p)
                cleaned += 1
            except Exception:
                pass
    return cleaned

def find_antigravity_exe():
    """Locate the installed Antigravity IDE executable, preferring the canonical per-user install."""
    candidates = [
        os.path.join(LOCALAPPDATA, "Programs", "Antigravity", "Antigravity.exe"),
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Antigravity", "Antigravity.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Antigravity", "Antigravity.exe"),
    ]
    for cand in candidates:
        if cand and os.path.exists(cand):
            if os.name == "nt":
                try:
                    return str(Path(cand).resolve())
                except Exception:
                    return cand
            return cand
    which = shutil.which("antigravity") or shutil.which("Antigravity.exe")
    if which and os.path.exists(which):
        if os.name == "nt":
            try:
                return str(Path(which).resolve())
            except Exception:
                return which
        return which
    return None


_LAUNCH_ENV_KEYS_TO_STRIP = frozenset({
    "_PYI_ARCHIVE_FILE",
    "_PYI_APPLICATION_HOME_DIR",
    "_PYI_PARENT_PROCESS_LEVEL",
    "_PYI_SPLASH_IPC",
    "_MEIPASS",
    "_MEIPASS2",
    "QT_PLUGIN_PATH",
    "QML2_IMPORT_PATH",
    "QML_IMPORT_PATH",
    "QT_QPA_PLATFORM_PLUGIN_PATH",
    "QTWEBENGINE_RESOURCES_PATH",
    "QTWEBENGINE_LOCALES_PATH",
    "QTWEBENGINEPROCESS_PATH",
    "PYTHONHOME",
    "PYTHONPATH",
    "TCL_LIBRARY",
    "TK_LIBRARY",
})

_CERT_ENV_KEYS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")


def build_clean_launch_env(base_env=None):
    """Return a scrubbed environment for relaunching Antigravity outside Control Center's runtime."""
    env = dict(os.environ if base_env is None else base_env)
    frozen = bool(getattr(sys, "frozen", False))

    scrub_dirs = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        scrub_dirs.append(meipass)
    if frozen:
        try:
            scrub_dirs.append(os.path.dirname(sys.executable))
        except Exception:
            pass
    for value in list(env.values()):
        if not isinstance(value, str) or not value:
            continue
        if "antigravitycontrolcenter" not in value.lower():
            continue
        for segment in value.split(os.pathsep):
            if segment and "antigravitycontrolcenter" in segment.lower():
                scrub_dirs.append(segment)

    normalized_scrub = []
    for candidate_dir in scrub_dirs:
        if not candidate_dir:
            continue
        try:
            normalized = os.path.normpath(os.path.abspath(candidate_dir))
        except Exception:
            continue
        if normalized and normalized not in normalized_scrub:
            normalized_scrub.append(normalized)

    sep = os.sep

    def _inside_scrubbed(path_value):
        if not isinstance(path_value, str) or not path_value:
            return False
        try:
            normalized = os.path.normpath(os.path.abspath(path_value))
        except Exception:
            return False
        lower = normalized.lower()
        if "antigravitycontrolcenter" in lower:
            return True
        for scrubbed in normalized_scrub:
            scrubbed_lower = scrubbed.lower()
            if lower == scrubbed_lower or lower.startswith(scrubbed_lower + sep):
                return True
        return False

    # Remove PyInstaller/Qt/Python runtime keys outright (case-insensitive on Windows).
    remove_keys = set(_LAUNCH_ENV_KEYS_TO_STRIP)
    if frozen:
        remove_keys.add("PYTHONUTF8")
    for key in list(env.keys()):
        if key.upper() in remove_keys:
            env.pop(key, None)

    # Drop CA bundles only when they point inside Control Center's own runtime.
    for key in list(env.keys()):
        if key.upper() in _CERT_ENV_KEYS and _inside_scrubbed(env.get(key)):
            env.pop(key, None)

    # Scrub PATH while preserving the original key casing (e.g. "PATH" vs "Path").
    for key in list(env.keys()):
        if key.upper() != "PATH":
            continue
        raw = env.get(key) or ""
        kept = []
        for segment in raw.split(os.pathsep):
            if not segment:
                continue
            if _inside_scrubbed(segment):
                continue
            kept.append(segment)
        env[key] = os.pathsep.join(kept)

    return env


def _list_windows_processes():
    """Fast Win32 process snapshot (name/parent path) with image paths only for relevant candidates."""
    if os.name != "nt":
        return []
    procs = []
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        TH32CS_SNAPPROCESS = 0x00000002
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", ctypes.c_uint32),
                ("cntUsage", ctypes.c_uint32),
                ("th32ProcessID", ctypes.c_uint32),
                ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", ctypes.c_uint32),
                ("cntThreads", ctypes.c_uint32),
                ("th32ParentProcessID", ctypes.c_uint32),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", ctypes.c_uint32),
                ("szExeFile", ctypes.c_wchar * 260),
            ]

        kernel32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32FirstW.restype = ctypes.c_int
        kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.restype = ctypes.c_int
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        kernel32.QueryFullProcessImageNameW.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        path_names = {
            "antigravity.exe",
            "installer.exe",
            "uninstall antigravity.exe",
            "language_server.exe",
            "language_server_windows_x64.exe",
            "antigravity-x64.exe",
            "antigravity-arm64.exe",
            "antigravity-ia32.exe",
        }

        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID_HANDLE_VALUE:
            return []

        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                name = entry.szExeFile or ""
                pid = int(entry.th32ProcessID)
                ppid = int(entry.th32ParentProcessID)
                image_path = ""
                if name.lower() in path_names:
                    h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                    if h_proc:
                        try:
                            buf = ctypes.create_unicode_buffer(32768)
                            size = ctypes.c_uint32(len(buf))
                            if kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(size)):
                                image_path = buf.value or ""
                        finally:
                            kernel32.CloseHandle(h_proc)
                procs.append({"pid": pid, "ppid": ppid, "name": name, "path": image_path})
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        return []
    return procs


def is_antigravity_updater_running():
    """True when the official Antigravity installer/updater is actively rewriting app.asar."""
    if os.name != "nt":
        return False
    try:
        installer_names = {
            "antigravity-x64.exe",
            "antigravity-arm64.exe",
            "antigravity-ia32.exe",
            "uninstall antigravity.exe",
        }
        for proc in _list_windows_processes():
            name = (proc.get("name") or "").lower()
            image_path = (proc.get("path") or "").lower()
            if name in installer_names:
                return True
            if "\\antigravity-updater\\" in image_path:
                return True
        return False
    except Exception:
        return False


def is_antigravity_running():
    """True when any Antigravity.exe process is currently alive."""
    if os.name != "nt":
        return False
    try:
        return any((p.get("name") or "").lower() == "antigravity.exe" for p in _list_windows_processes())
    except Exception:
        return False


def _collect_descendant_pids(procs, root_pids, exclude_pids):
    """BFS over the process tree returning descendants of root_pids, never including exclude_pids."""
    children = {}
    for proc in procs or []:
        try:
            children.setdefault(int(proc.get("ppid", 0)), []).append(int(proc.get("pid", 0)))
        except Exception:
            continue
    excluded = set(int(p) for p in (exclude_pids or set()))
    seen = set(int(p) for p in (root_pids or set()))
    result = []
    queue = list(seen)
    while queue:
        parent = queue.pop(0)
        for child in children.get(parent, []):
            if child in seen or child in excluded:
                continue
            seen.add(child)
            result.append(child)
            queue.append(child)
    return result


def stop_antigravity(timeout_sec=6.0, graceful_sec=5.0):
    """
    Stop Antigravity.exe and its language-server sidecars without ever killing Control Center.

    Phase 1 is a graceful close (taskkill WITHOUT /F and WITHOUT /T) so the IDE can flush its
    profile. Phase 2 is a targeted force-kill fallback used ONLY for processes still alive after
    the graceful window. A tree-kill (/T) is never used: when Control Center was launched from the
    IDE it lives inside Antigravity.exe's process tree.

    Returns True only when zero target processes remain alive.
    """
    if os.name != "nt":
        return True
    flags = 0x08000000  # CREATE_NO_WINDOW

    def _run_taskkill(args):
        try:
            subprocess.run(
                ["taskkill"] + list(args),
                capture_output=True,
                creationflags=flags,
                timeout=8,
            )
        except Exception:
            pass

    target_names = {"antigravity.exe", "language_server.exe", "language_server_windows_x64.exe"}

    def _alive_targets():
        try:
            return [p for p in _list_windows_processes() if (p.get("name") or "").lower() in target_names]
        except Exception:
            return []

    # Phase 1 — graceful request, no /F and no /T.
    _run_taskkill(["/IM", "Antigravity.exe"])

    graceful_deadline = time.time() + max(0.0, float(graceful_sec))
    while True:
        if not _alive_targets():
            # Brief settle for OS file-handle & socket release before relaunch.
            time.sleep(0.3)
            return True
        if time.time() >= graceful_deadline:
            break
        time.sleep(0.25)

    # Phase 2 — targeted force-kill fallback for whatever ignored the graceful request.
    try:
        procs = _list_windows_processes()
    except Exception:
        procs = []

    protected = {os.getpid()}
    for proc in procs:
        if (proc.get("name") or "").lower() == "antigravitycontrolcenter.exe":
            protected.add(int(proc.get("pid", 0)))

    ls_names = ("language_server.exe", "language_server_windows_x64.exe")
    ls_pids = set(int(p.get("pid", 0)) for p in procs if (p.get("name") or "").lower() in ls_names)
    ls_descendants = _collect_descendant_pids(procs, ls_pids, protected)

    # 1. Antigravity.exe FIRST (no tree flag) so it cannot respawn language_server.exe.
    _run_taskkill(["/F", "/IM", "Antigravity.exe"])
    # 2. Language servers next (no tree flag).
    for img in ("language_server_windows_x64.exe", "language_server.exe"):
        _run_taskkill(["/F", "/IM", img])
    # 3. Remaining language-server descendants (MCP node.exe / cmd.exe sidecars), batched by PID.
    remaining = [pid for pid in ls_descendants if pid not in protected]
    if remaining:
        args = ["/F"]
        for pid in remaining:
            args.extend(["/PID", str(pid)])
        _run_taskkill(args)

    deadline = time.time() + max(0.0, float(timeout_sec))
    alive = []
    while True:
        alive = _alive_targets()
        if not alive or time.time() >= deadline:
            break
        time.sleep(0.25)

    all_exited = not alive
    # Brief settle for OS file-handle & socket release before relaunch.
    time.sleep(0.4)
    return all_exited


def launch_antigravity(exe_path=None):
    """Launch Antigravity with a clean environment so Control Center's runtime never leaks in."""
    exe_path = exe_path or find_antigravity_exe()
    if not exe_path or not os.path.exists(exe_path):
        return False
    clean_env = build_clean_launch_env()
    launch_flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
    try:
        subprocess.Popen(
            [exe_path],
            cwd=os.path.dirname(exe_path),
            env=clean_env,
            creationflags=launch_flags,
            close_fds=True,
        )
        return True
    except Exception:
        return False


def restart_antigravity(before_relaunch=None):
    """
    Restart Antigravity IDE safely:
      1. Abort if the official Antigravity updater is running.
      2. Abort before killing anything if the executable cannot be found.
      3. Stop Antigravity.exe + language servers (never a tree-kill, so Control Center survives).
      4. Optionally apply a staged patch callback ONLY once Antigravity has fully exited.
      5. Relaunch with a clean environment.

    IMPORTANT: Never use taskkill's tree-kill flag on Antigravity.exe. When Control Center is
    launched from Antigravity's top bar or drag daemon, Control Center is inside Antigravity.exe's
    Windows process tree, so a tree-kill would kill Control Center itself mid-switch.
    """
    if is_antigravity_updater_running():
        return False

    exe_path = find_antigravity_exe()
    if not exe_path:
        return False

    stopped = stop_antigravity(timeout_sec=6.0)
    clear_session_cache()

    if before_relaunch is not None and stopped:
        # Only swap app.asar after Antigravity.exe has fully exited; failures must not block relaunch.
        try:
            before_relaunch()
        except Exception:
            pass

    return launch_antigravity(exe_path)

def build_neutral_account_statuses(active_email, accounts):
    """
    Neutral, opinion-free status badges for the account list.

    No scoring, no "recommended account" nudging and no auto-hop hints: Control Center only
    reports which profile is active and which are saved.
    """
    details = {}
    active = active_email if isinstance(active_email, str) else ""
    for acc in accounts or []:
        if not isinstance(acc, str) or not acc:
            continue
        is_active = bool(active) and acc == active
        details[acc] = {
            "status": "active" if is_active else "saved",
            "badge_label": "Active" if is_active else "Saved",
            "badge_color": "emerald" if is_active else "gray",
            "reason": "Active Profile" if is_active else "Saved Profile",
        }
    return {"details": details}


def record_switch_timestamp(target_email):
    """Atomically records the most recent profile switch (local file only)."""
    payload = {"last_switch_at": time.time(), "last_email": target_email or ""}
    try:
        ensure_dirs()
        atomic_write_text(SWITCH_HISTORY_FILE, json.dumps(payload))
    except Exception:
        pass
    return payload


def get_last_switch_info():
    """Reads the last recorded switch; safe defaults when the history file is absent/corrupt."""
    default = {"last_switch_at": 0.0, "last_email": ""}
    try:
        if not os.path.exists(SWITCH_HISTORY_FILE):
            return default
        with open(SWITCH_HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return default
    if not isinstance(data, dict):
        return default
    try:
        last_switch_at = float(data.get("last_switch_at", 0.0) or 0.0)
    except (TypeError, ValueError):
        last_switch_at = 0.0
    last_email = data.get("last_email", "")
    return {
        "last_switch_at": last_switch_at,
        "last_email": last_email if isinstance(last_email, str) else "",
    }


def switch_to_account(target_email, restart_ide=True):
    """
    Graceful full-restart profile switch.

    Order matters for data safety: validate everything first, close the IDE and verify a 100%
    exit, and only then touch the Windows credential. If the IDE refuses to exit, credentials are
    left untouched so the user is never half-switched.
    """
    ensure_dirs()
    if not target_email or not isinstance(target_email, str):
        return {"ok": False, "error": "Invalid target account identifier"}
    if is_antigravity_updater_running():
        return {"ok": False, "error": "Official Antigravity updater is running. Please wait before switching."}

    acc_dir = get_account_dir(target_email)
    if not acc_dir:
        return {"ok": False, "error": "Invalid target account identifier"}

    cred_file = os.path.join(acc_dir, "cred.bin")
    if not os.path.exists(cred_file):
        return {"ok": False, "error": f"Credential for {target_email} not found"}

    try:
        blob = read_cred_blob(cred_file)
    except Exception as e:
        return {"ok": False, "error": f"Could not read credential blob: {e}"}

    # Read the saved Credential Manager metadata BEFORE stopping the IDE.
    saved_user = ""
    saved_comment = ""
    saved_persist = 2
    meta_file = os.path.join(acc_dir, "meta.json")
    if os.path.exists(meta_file):
        try:
            with open(meta_file, "r", encoding="utf-8") as f:
                saved_meta = json.load(f)
            if isinstance(saved_meta, dict):
                saved_user = saved_meta.get("user_name", "") or ""
                saved_comment = saved_meta.get("comment", "") or ""
                try:
                    saved_persist = int(saved_meta.get("persist", 2) or 2)
                except (TypeError, ValueError):
                    saved_persist = 2
        except Exception:
            pass
    if not saved_user:
        saved_user = target_email

    stopped = stop_antigravity()
    if not stopped:
        return {"ok": False, "error": "Antigravity did not exit cleanly; aborted before modifying credentials."}

    # Verified full exit — the only point where the credential is swapped.
    if not write_windows_credential(
        CRED_TARGET, blob, user_name=saved_user, comment=saved_comment, persist=saved_persist
    ):
        return {"ok": False, "error": "Win32 CredWriteW failed"}

    atomic_write_text(ACTIVE_FILE, target_email)
    clear_session_cache()
    record_switch_timestamp(target_email)

    restarted = launch_antigravity() if restart_ide else False
    return {"ok": True, "active": target_email, "restarted": restarted}


def sign_out_antigravity(relaunch=True):
    """
    Official-login sign-out: close the IDE, remove the Windows credential, forget the active
    profile, then (optionally) relaunch so the user can log in with another account.
    """
    if is_antigravity_updater_running():
        return {"ok": False, "error": "Official Antigravity updater is running. Please wait."}

    stopped = stop_antigravity()
    if not stopped:
        return {"ok": False, "error": "Antigravity did not exit cleanly; sign-out aborted."}

    delete_windows_credential(CRED_TARGET)
    try:
        if os.path.exists(ACTIVE_FILE):
            os.remove(ACTIVE_FILE)
    except Exception:
        pass
    clear_session_cache()

    restarted = launch_antigravity() if relaunch else False
    return {"ok": True, "restarted": restarted}


def detect_legacy_asar_patch(asar_path=None):
    """
    Strictly read-only legacy-remnant fingerprint (never writes, patches or launches anything).

    Reports whether an old quota-indicator injection marker is still present in app.asar and
    whether a legacy drag-daemon process is running, so the UI can recommend a clean reinstall.
    """
    path = asar_path or os.path.join(
        LOCALAPPDATA, "Programs", "Antigravity", "resources", "app.asar"
    )

    asar_patched = False
    try:
        if path and os.path.isfile(path):
            needle = b"initAntigravityQuotaIndicator"
            with open(path, "rb") as f:
                carry = b""
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    window = carry + chunk
                    if needle in window:
                        asar_patched = True
                        break
                    carry = window[-len(needle):]
    except Exception:
        asar_patched = False

    drag_daemon_running = False
    try:
        for proc in _list_windows_processes():
            haystack = "{} {}".format(proc.get("name", "") or "", proc.get("path", "") or "").lower()
            if "antigravity-drag-daemon.js" in haystack or "antigravity_drag_daemon.pyw" in haystack:
                drag_daemon_running = True
                break
    except Exception:
        drag_daemon_running = False

    return {
        "asar_patched": bool(asar_patched),
        "drag_daemon_running": bool(drag_daemon_running),
        "detected": bool(asar_patched or drag_daemon_running),
    }

def get_seconds_until_reset(reset_time_str):
    if not reset_time_str:
        return 999999999
    try:
        ts_clean = reset_time_str.replace("Z", "+00:00")
        dt_utc = datetime.fromisoformat(ts_clean)
        dt_local = dt_utc.astimezone()
        now_local = datetime.now().astimezone()
        diff = (dt_local - now_local).total_seconds()
        return max(0, int(diff))
    except Exception:
        return 999999999


if __name__ == "__main__":
    print("Testing sequential quota fetch (active account only, no parallel RPCs)...")
    accs = get_saved_accounts()
    print("Accounts:", accs)
    active = get_active_email(allow_cred_read=True)
    print("Active:", active)
    t0 = time.time()
    res = fetch_active_quota(active, force_refresh=True)
    t1 = time.time()
    print(f"Active quota fetch took {t1 - t0:.2f} seconds!")
    for a, q in res.items():
        if "error" in q:
            print(f"  {a}: Error = {q['error']}")
        else:
            g5 = q.get("gemini", {}).get("5h", {})
            gw = q.get("gemini", {}).get("weekly", {})
            print(f"  {a}: Gemini 5h={g5.get('remaining')}% (resets in {g5.get('resetDelta')}, target: {g5.get('resetLocalTime')}), Weekly={gw.get('remaining')}% (resets in {gw.get('resetDelta')}, target: {gw.get('resetLocalTime')})")
