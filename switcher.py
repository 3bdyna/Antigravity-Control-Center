"""
Parallel Quota Engine and Account Switcher for Antigravity Control Center.
Handles Windows DPAPI credential management, parallel instant quota polling,
account switching, and reset clock calculations.
"""
import os
import sys
import json
import time
import shutil
import subprocess
import tempfile
import threading
import ctypes
import ctypes.wintypes
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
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

CLIENT_ID = "1071006060591-tmhssin2h21lcre235vtolojh4g403ep.apps.googleusercontent.com"
CLIENT_SECRET = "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"

DPAPI_MAGIC = b"AGDPAPI1"

# In-memory and on-disk quota cache for instant app load (0ms cold-start)
_QUOTA_LOCK = threading.Lock()
_QUOTA_CACHE = {}
_QUOTA_CACHE_TIME = {}
CACHE_TTL = 60.0  # seconds fallback
ACTIVE_CACHE_TTL = 60.0  # Active account cache TTL (1 min)
STANDBY_CACHE_TTL = 300.0  # Standby account cache TTL (5 mins)
_RATE_LIMIT_COOLDOWN = 0.0  # Exponential backoff cooldown timestamp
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
            t = data.get("time", time.time())
            with _QUOTA_LOCK:
                _QUOTA_CACHE.clear()
                _QUOTA_CACHE.update(quotas)
                _QUOTA_CACHE_TIME.clear()
                for acc in quotas:
                    _QUOTA_CACHE_TIME[acc] = t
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
            "persist": cred.Persist,
            "blob": blob
        }
    finally:
        advapi32.CredFree(pcred)

def write_windows_credential(target_name, blob, user_name=""):
    blob_bytes = blob if isinstance(blob, bytes) else blob.encode("utf-8")
    cred = CREDENTIALW()
    cred.Flags = 0
    cred.Type = 1  # CRED_TYPE_GENERIC
    cred.TargetName = target_name
    cred.Comment = "Managed by Antigravity Control Center"
    cred.CredentialBlobSize = len(blob_bytes)
    cred.CredentialBlob = ctypes.cast(ctypes.c_char_p(blob_bytes), ctypes.c_void_p)
    cred.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = None
    cred.UserName = user_name
    return bool(advapi32.CredWriteW(ctypes.byref(cred), 0))

def delete_windows_credential(target_name=CRED_TARGET):
    return bool(advapi32.CredDeleteW(target_name, 1, 0))

def fetch_email_from_blob(blob):
    try:
        data = json.loads(blob.decode("utf-8", errors="ignore"))
        email = data.get("email") or data.get("user") or data.get("account")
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

def refresh_access_token(refresh_token):
    if not refresh_token:
        return None
    try:
        payload = {
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token"
        }
        req_data = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(
            "https://oauth2.googleapis.com/token",
            data=req_data,
            headers={"Content-Type": "application/x-www-form-urlencoded"}
        )
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("access_token")
    except Exception:
        return None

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
_TIER_CACHE_TTL = 6 * 3600.0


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


def fetch_quota_summary(email, force_refresh=False):
    """Fetches real-time quota for a given account email with tiered caching & safety backoff."""
    global _RATE_LIMIT_COOLDOWN
    now = time.time()
    active_email = get_active_email()
    ttl = ACTIVE_CACHE_TTL if email == active_email else STANDBY_CACHE_TTL

    # If in rate-limit cooldown, return cached data
    with _QUOTA_LOCK:
        if now < _RATE_LIMIT_COOLDOWN and email in _QUOTA_CACHE:
            return dict(_QUOTA_CACHE[email])
        if not force_refresh and email in _QUOTA_CACHE:
            if now - _QUOTA_CACHE_TIME.get(email, 0) < ttl:
                return dict(_QUOTA_CACHE[email])

    ensure_dirs()
    acc_dir = get_account_dir(email)
    if not acc_dir:
        return {"error": "Invalid account identifier"}
    cred_file = os.path.join(acc_dir, "cred.bin")

    if not os.path.exists(cred_file):
        return {"error": "No credential file found"}

    try:
        blob = read_cred_blob(cred_file)
        cred_data = json.loads(blob.decode("utf-8", errors="ignore"))
    except Exception as e:
        return {"error": f"Failed to load credentials: {e}"}

    tok_obj = cred_data.get("token", {})
    access_token = ""
    refresh_token = ""
    if isinstance(tok_obj, dict):
        access_token = tok_obj.get("access_token", "")
        refresh_token = tok_obj.get("refresh_token", "")
    elif isinstance(tok_obj, str):
        access_token = tok_obj

    def _refresh_and_persist():
        nonlocal access_token
        if not refresh_token:
            return None
        new_tok = refresh_access_token(refresh_token)
        if new_tok:
            access_token = new_tok
            if isinstance(tok_obj, dict):
                tok_obj["access_token"] = new_tok
                try:
                    write_cred_blob(cred_file, json.dumps(cred_data).encode("utf-8"))
                except Exception:
                    pass
        return new_tok

    # Always ensure valid access token
    if not access_token and refresh_token:
        _refresh_and_persist()

    if not access_token:
        return {"error": "Missing access token"}

    ua = get_antigravity_hub_user_agent()
    url = "https://daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary"

    # Fetch cached tier & cloudaicompanionProject from loadCodeAssist (required by
    # Free/Starter accounts, which reject empty {} bodies on quota endpoints with HTTP 403).
    try:
        tier_info, project = fetch_account_code_assist_info(
            email, access_token, ua, force_refresh=force_refresh, raise_on_401=True
        )
    except urllib.error.HTTPError as e:
        if e.code == 401 and refresh_token:
            if _refresh_and_persist():
                tier_info, project = fetch_account_code_assist_info(
                    email, access_token, ua, force_refresh=True
                )
            else:
                return {"error": "HTTP 401: Unauthorized (refresh failed)"}
        else:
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
            if e.code == 429:
                import random
                _RATE_LIMIT_COOLDOWN = time.time() + random.uniform(100.0, 140.0)
                with _QUOTA_LOCK:
                    if email in _QUOTA_CACHE:
                        return dict(_QUOTA_CACHE[email])
                return {"error": "HTTP 429: Rate limited by Google (backing off)"}
            if e.code == 401 and refresh_token:
                # Refresh once
                new_tok = _refresh_and_persist()
                if new_tok:
                    if not project:
                        tier_info, project = fetch_account_code_assist_info(
                            email, new_tok, ua, force_refresh=True
                        )
                    res = do_call(new_tok, project)
                else:
                    return {"error": "HTTP 401: Unauthorized (refresh failed)"}
            elif e.code == 403:
                # Retry once after force-refreshing cloudaicompanionProject if not already sent
                retry_tier, retry_proj = fetch_account_code_assist_info(
                    email, access_token, ua, force_refresh=True
                )
                if retry_tier:
                    tier_info = retry_tier
                if retry_proj and retry_proj != project:
                    project = retry_proj
                    res = do_call(access_token, project)
                else:
                    return {"error": f"HTTP {e.code}"}
            else:
                return {"error": f"HTTP {e.code}"}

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
        # weekly.resetTime), so never mislabel a weekly bucket as a 5h cycle.
        need_gemini_5h = not summary.get("gemini", {}).get("5h")
        need_claude_5h = not summary.get("claude", {}).get("5h")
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
            tier_info = fetch_account_tier(email, access_token, ua, force_refresh=force_refresh)
        if not tier_info:
            with _QUOTA_LOCK:
                prev = _QUOTA_CACHE.get(email, {})
                if isinstance(prev, dict) and isinstance(prev.get("tier"), dict):
                    tier_info = dict(prev["tier"])
        if tier_info:
            summary["tier"] = tier_info

        with _QUOTA_LOCK:
            _QUOTA_CACHE[email] = summary
            _QUOTA_CACHE_TIME[email] = now
        return dict(summary)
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

def fetch_all_quotas_parallel(accounts, force_refresh=False):
    """
    Instantly refreshes quotas for ALL accounts concurrently in parallel.
    Completes in <1.0 second.
    """
    results = {}
    if not accounts:
        return results

    meta_info = get_account_meta_info(accounts)

    with ThreadPoolExecutor(max_workers=min(6, len(accounts))) as executor:
        future_map = {executor.submit(fetch_quota_summary, acc, force_refresh): acc for acc in accounts}
        for future in as_completed(future_map):
            acc = future_map[future]
            try:
                res = future.result()
                if isinstance(res, dict):
                    m = meta_info.get(acc, {})
                    res["google_account"] = m.get("google_account", acc)
                    res["is_duplicate"] = m.get("is_duplicate", False)
                    res["duplicate_of"] = m.get("duplicate_of", None)
                results[acc] = res
            except Exception as e:
                results[acc] = {"error": str(e)}

    # Inject meta for cached results as well
    for acc, res in results.items():
        if isinstance(res, dict) and "google_account" not in res:
            m = meta_info.get(acc, {})
            res["google_account"] = m.get("google_account", acc)
            res["is_duplicate"] = m.get("is_duplicate", False)
            res["duplicate_of"] = m.get("duplicate_of", None)

    save_quota_disk_cache()
    return results

def get_saved_accounts():
    ensure_dirs()
    accs = []
    if os.path.exists(ACCOUNTS_DIR):
        for name in os.listdir(ACCOUNTS_DIR):
            p = os.path.join(ACCOUNTS_DIR, name)
            if os.path.isdir(p) and os.path.exists(os.path.join(p, "cred.bin")):
                accs.append(name)
    active = get_active_email()
    if active and active not in accs:
        accs.append(active)
    return sorted(list(set(accs)))

def get_active_email():
    if os.path.exists(ACTIVE_FILE):
        try:
            with open(ACTIVE_FILE, "r", encoding="utf-8") as f:
                em = f.read().strip()
                if em:
                    return em
        except Exception:
            pass
    win = read_windows_credential()
    if win and win.get("blob"):
        em = fetch_email_from_blob(win["blob"])
        if em:
            with open(ACTIVE_FILE, "w", encoding="utf-8") as f:
                f.write(em)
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
        json.dumps({"email": email, "user_name": cred["user_name"], "updated": datetime.now().isoformat()}, indent=2)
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


def stop_antigravity(timeout_sec=6.0):
    """Stop Antigravity.exe and its language-server sidecars without ever killing Control Center."""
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

    target_names = {"antigravity.exe", "language_server.exe", "language_server_windows_x64.exe"}
    deadline = time.time() + max(0.0, float(timeout_sec))
    alive = []
    while True:
        try:
            alive = [p for p in _list_windows_processes() if (p.get("name") or "").lower() in target_names]
        except Exception:
            alive = []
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

def reload_language_server():
    """
    Gracefully restarts the language_server process without closing Antigravity IDE.
    The IDE's host bridge automatically respawns language_server with the updated credentials.
    """
    try:
        flags = 0x08000000 if os.name == 'nt' else 0  # CREATE_NO_WINDOW
        for img in ("language_server_windows_x64.exe", "language_server.exe"):
            subprocess.run(["taskkill", "/F", "/IM", img], capture_output=True, creationflags=flags, timeout=5)
        return True
    except Exception:
        return False

def switch_to_account(target_email, restart_ide=False, reload_ls=True):
    ensure_dirs()
    acc_dir = get_account_dir(target_email)
    if not acc_dir:
        return {"ok": False, "error": "Invalid target account identifier"}
    save_active_credential()

    cred_file = os.path.join(acc_dir, "cred.bin")
    if not os.path.exists(cred_file):
        return {"ok": False, "error": f"Credential for {target_email} not found"}

    try:
        blob = read_cred_blob(cred_file)
    except Exception as e:
        return {"ok": False, "error": f"Could not read credential blob: {e}"}

    success = write_windows_credential(CRED_TARGET, blob, user_name=target_email)
    if not success:
        return {"ok": False, "error": "Win32 CredWriteW failed"}

    atomic_write_text(ACTIVE_FILE, target_email)

    clear_session_cache()
    # Invalidate cache for target
    with _QUOTA_LOCK:
        _QUOTA_CACHE.pop(target_email, None)

    restarted = False
    ls_reloaded = False
    if restart_ide:
        restarted = restart_antigravity()
    elif reload_ls:
        ls_reloaded = reload_language_server()

    return {"ok": True, "active": target_email, "restarted": restarted, "ls_reloaded": ls_reloaded}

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

def evaluate_account_recommendations(active_email, accounts, quotas):
    """
    Intelligent multi-factor recommendation engine:
    1. Session Continuity: If active account has healthy quota (5h >= 20% and weekly >= 15%),
       keep active account as optimal (no disruptive switching recommended).
    2. Rate Limit Detection: If active account 5h is low (<20%), find the optimal fallback standby.
    3. Urgency Optimization ("Use-it-before-you-lose-it"): Prioritize standby accounts whose
       weekly quota resets soonest, provided they have available 5h capacity (>= 20%).
    4. Cooldown & Duplicate Exclusion: Standbys with 0% 5h quota are marked Cooldown; duplicates are penalized.
    """
    if not accounts:
        return {"best": active_email, "details": {}}

    account_metrics = {}
    for acc in accounts:
        q = quotas.get(acc, {})
        if not q or "error" in q:
            account_metrics[acc] = {
                "g5": 0.0, "gw": 0.0, "g5_sec": 999999, "gw_sec": 999999,
                "gw_delta": "", "is_dup": False, "valid": False
            }
            continue

        gemini = q.get("gemini", {})
        g5_obj = gemini.get("5h", {})
        gw_obj = gemini.get("weekly", {})
        has_g5 = isinstance(g5_obj.get("remaining"), (int, float))
        has_gw = isinstance(gw_obj.get("remaining"), (int, float))
        g5 = float(g5_obj["remaining"]) if has_g5 else None
        gw = float(gw_obj["remaining"]) if has_gw else None
        g5_sec = get_seconds_until_reset(g5_obj.get("resetTime", ""))
        gw_sec = get_seconds_until_reset(gw_obj.get("resetTime", ""))
        gw_delta = gw_obj.get("resetDelta", "")
        is_dup = bool(q.get("is_duplicate", False))

        account_metrics[acc] = {
            "g5": g5,
            "gw": gw,
            "has_g5": has_g5,
            "has_gw": has_gw,
            "g5_sec": g5_sec,
            "gw_sec": gw_sec,
            "gw_delta": gw_delta,
            "is_dup": is_dup,
            "valid": True
        }

    # 1. Check if active account is healthy (only enforce thresholds on buckets actually reported)
    active_m = account_metrics.get(active_email, {"g5": None, "gw": None, "has_g5": False, "has_gw": False})
    if active_m.get("has_g5") and active_m.get("has_gw"):
        active_is_healthy = active_m["g5"] >= 20.0 and active_m["gw"] >= 15.0
    elif active_m.get("has_g5"):
        active_is_healthy = active_m["g5"] >= 20.0
    elif active_m.get("has_gw"):
        active_is_healthy = active_m["gw"] >= 15.0
    else:
        active_is_healthy = False

    best_acc = active_email
    best_fallback = None
    best_fallback_score = -999.0

    # Evaluate standbys
    for acc in accounts:
        if acc == active_email:
            continue
        m = account_metrics.get(acc, {})
        if not m.get("valid") or m.get("is_dup"):
            continue
        has_g5 = m.get("has_g5", False)
        has_gw = m.get("has_gw", False)
        if not has_g5 and not has_gw:
            continue
        m_g5 = m.get("g5") if has_g5 else m.get("gw")
        m_gw = m.get("gw") if has_gw else m_g5
        if (has_g5 and m_g5 < 20.0) or (not has_g5 and m_gw < 15.0):
            continue  # Not enough capacity

        # Standby score: capacity + reset urgency bonus
        score = (m_g5 * 0.4) + (m_gw * 0.3)
        if m["gw_sec"] < 2 * 86400:     # Resets within 2 days
            score += 35.0
        elif m["gw_sec"] < 4 * 86400:   # Resets within 4 days
            score += 20.0
        elif m["gw_sec"] < 6 * 86400:   # Resets within 6 days
            score += 10.0

        if score > best_fallback_score:
            best_fallback_score = score
            best_fallback = acc

    if not active_is_healthy and best_fallback:
        best_acc = best_fallback

    # Build per-account recommendation details
    details = {}
    for acc in accounts:
        is_active = (acc == active_email)
        m = account_metrics.get(acc, {})

        if is_active:
            if active_is_healthy:
                status = "active"
                badge_label = "Active"
                badge_color = "emerald"
                reason = "Active • Quota Healthy"
            else:
                status = "active_low"
                badge_label = "Active (Low)"
                badge_color = "amber"
                reason = "Quota Low • Switch Recommended"
        elif acc == best_fallback and not active_is_healthy:
            status = "recommended"
            badge_label = "Recommended"
            badge_color = "blue"
            urgency_str = f"Resets in {m['gw_delta']}" if m.get("gw_delta") else "Optimal Quota"
            reason = f"Best Fallback • {urgency_str}"
        elif m.get("has_g5") and m.get("g5", 100.0) <= 0.0:
            status = "cooldown"
            badge_label = "Cooldown"
            badge_color = "amber"
            reason = "5h Cycle Depleted"
        else:
            status = "standby"
            badge_label = "Standby"
            badge_color = "gray"
            urgency_str = f"Resets in {m['gw_delta']}" if m.get("gw_delta") else "Ready"
            reason = f"Standby • {urgency_str}"

        details[acc] = {
            "status": status,
            "badge_label": badge_label,
            "badge_color": badge_color,
            "reason": reason,
            "is_best": (acc == best_acc)
        }

    return {"best": best_acc, "details": details}

def score_account(quota_data):
    if not quota_data or "error" in quota_data:
        return -1.0
    gemini = quota_data.get("gemini", {})
    claude = quota_data.get("claude", {})
    g5_val = gemini.get("5h", {}).get("remaining")
    gw_val = gemini.get("weekly", {}).get("remaining")
    has_g5 = isinstance(g5_val, (int, float))
    has_gw = isinstance(gw_val, (int, float))
    if not has_g5 and not has_gw:
        return 0.0
    g5 = float(g5_val) if has_g5 else float(gw_val)
    gw = float(gw_val) if has_gw else g5
    c5 = float(claude.get("5h", {}).get("remaining", 0.0))
    cw = float(claude.get("weekly", {}).get("remaining", 0.0))
    if (has_g5 and g5 < 10.0) or (not has_g5 and gw < 10.0):
        return 0.0
    gw_sec = get_seconds_until_reset(gemini.get("weekly", {}).get("resetTime", ""))
    urgency = 0.0
    if gw_sec < 2 * 86400:
        urgency = 25.0
    elif gw_sec < 4 * 86400:
        urgency = 15.0
    return (g5 * 0.4) + (gw * 0.3) + (c5 * 0.2) + (cw * 0.1) + urgency

if __name__ == "__main__":
    print("Testing Parallel Quota Fetcher...")
    accs = get_saved_accounts()
    print("Accounts:", accs)
    t0 = time.time()
    res = fetch_all_quotas_parallel(accs, force_refresh=True)
    t1 = time.time()
    print(f"Parallel fetch took {t1 - t0:.2f} seconds!")
    for a, q in res.items():
        if "error" in q:
            print(f"  {a}: Error = {q['error']}")
        else:
            g5 = q.get("gemini", {}).get("5h", {})
            gw = q.get("gemini", {}).get("weekly", {})
            print(f"  {a}: Gemini 5h={g5.get('remaining')}% (resets in {g5.get('resetDelta')}, target: {g5.get('resetLocalTime')}), Weekly={gw.get('remaining')}% (resets in {gw.get('resetDelta')}, target: {gw.get('resetLocalTime')})")
