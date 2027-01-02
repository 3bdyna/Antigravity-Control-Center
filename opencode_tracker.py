"""OpenCode telemetry engine for Antigravity Control Center.

Reads OpenCode's local SQLite database (v1 ``session``/``message``/``part`` and
v2 ``session_v2``/``session_message``/``session_part`` tables) in strict
read-only mode, caches parsed turns in memory with WAL-aware invalidation, and
produces the same style of analytics payloads used by Antigravity's token
tracker.

Pure Python standard library only.  The user's database is never written to.
"""
import calendar
import gc
import json
import math
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

OPENCODE_DB_REL = os.path.join(".local", "share", "opencode", "opencode.db")
MODELS_CACHE_REL = os.path.join(".cache", "opencode", "models.json")
OPENCODE_AUTH_REL = os.path.join(".local", "share", "opencode", "auth.json")

OPENCODE_GO_USAGE_URL = "https://opencode.ai/zen/go/v1/usage"
OPENCODE_GO_CONSOLE_URL = "https://opencode.ai/console"

SOURCE = "opencode"
DEFAULT_CONTEXT_LIMIT = 128000
DEEPSEEK_V4_CONTEXT_LIMIT = 1000000
SWARM_PREFIX = "swarm:"
SWARM_MARKER = "[SWARM WORKER MODE]"

_ACTIVE_WINDOW_MS = 60_000
_ACTIVE_STREAM_WINDOW_MS = 90_000
_VALID_TTFT_MAX_SEC = 300.0
_VALID_STREAM_MIN_SEC = 0.05
_VALID_STREAM_MAX_SEC = 600.0

_TIME_RANGES = {"today", "7d", "month", "year", "all"}
_SCOPES = {"all", "opencode-go", "swarm"}

# Tool records are stored as compact tuples (dicts cost ~2x the RAM).
_TOOL_NAME = 0
_TOOL_STATUS = 1
_TOOL_DURATION = 2
_TOOL_CALL_ID = 3
_TOOL_ERROR = 4

_LOCK = threading.RLock()
_CACHE = {}
_MODELS_CACHE = {}
_SUMMARY_CACHE = {}
_STATUS_CACHE = {}
_HEATMAP_CACHE = {}
_HOURLY_CACHE = {}
_SESSIONS_CACHE = {}
_LOCAL_GO_CACHE = {}
_LAST_SIGNATURES = {}

# Derived views are signature-keyed, so they are safe to keep small.
_DERIVED_CACHE_CAP = 16
_SUMMARY_CACHE_CAP = 32
# Active-worker counts move on a minute scale; keep the small Go summary fresh.
_LOCAL_GO_TTL_SEC = 30.0
# Coarse clock bucket for views whose result depends on "now" (active windows).
_NOW_BUCKET_SEC = 60

_GO_USAGE_LOCK = threading.RLock()
_GO_USAGE_CACHE = {}
_GO_USAGE_CACHE_AT = {}
_GO_USAGE_TTL_SEC = 60.0


# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------

def _home(home_dir=None):
    return home_dir or os.environ.get("USERPROFILE") or os.path.expanduser("~")


def get_opencode_db_path(home_dir=None):
    """Return the canonical OpenCode SQLite database path for this user."""
    return os.path.join(_home(home_dir), OPENCODE_DB_REL)


def get_opencode_models_cache_path(home_dir=None):
    """Return the canonical OpenCode models.json cache path."""
    return os.path.join(_home(home_dir), MODELS_CACHE_REL)


def get_opencode_auth_path(home_dir=None):
    """Return the canonical OpenCode ``auth.json`` credential store path."""
    return os.path.join(_home(home_dir), OPENCODE_AUTH_REL)


def _cache_store(cache, key, value, cap=_DERIVED_CACHE_CAP):
    """Insert into a small derived-view cache with FIFO eviction."""
    cache[key] = value
    while len(cache) > cap:
        try:
            cache.pop(next(iter(cache)))
        except (StopIteration, KeyError):
            break
    return value


def _reset_derived_caches():
    """Drop every signature-keyed derived view.  Callers must hold _LOCK."""
    _SUMMARY_CACHE.clear()
    _HEATMAP_CACHE.clear()
    _HOURLY_CACHE.clear()
    _SESSIONS_CACHE.clear()
    _LOCAL_GO_CACHE.clear()
    _STATUS_CACHE.clear()


def _note_signature(db_key, signature):
    """Invalidate derived views as soon as the database signature moves."""
    with _LOCK:
        if _LAST_SIGNATURES.get(db_key) == signature:
            return False
        first_seen = db_key not in _LAST_SIGNATURES
        _LAST_SIGNATURES[db_key] = signature
        if not first_seen:
            _reset_derived_caches()
        return True


def clear_cache():
    """Drop all in-memory caches.  Primarily useful for tests."""
    with _LOCK:
        _CACHE.clear()
        _MODELS_CACHE.clear()
        _LAST_SIGNATURES.clear()
        _reset_derived_caches()
    with _GO_USAGE_LOCK:
        _GO_USAGE_CACHE.clear()
        _GO_USAGE_CACHE_AT.clear()


def evict_cache():
    """Drop heavy analytics caches but keep the tiny quota snapshot (<2 KB)."""
    with _LOCK:
        _CACHE.clear()
        _MODELS_CACHE.clear()
        _LAST_SIGNATURES.clear()
        _reset_derived_caches()


# ---------------------------------------------------------------------------
# Small generic helpers
# ---------------------------------------------------------------------------

def _to_int(value, default=0):
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


def _to_float(value, default=0.0):
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _json_obj(raw):
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _ms_to_iso(ms):
    ms = _to_int(ms, 0)
    if ms <= 0:
        return ""
    try:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _ms_to_day(ms):
    ms = _to_int(ms, 0)
    if ms <= 0:
        return ""
    try:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return ""


def _ms_to_hour(ms):
    ms = _to_int(ms, 0)
    if ms <= 0:
        return 0
    try:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).hour
    except (OverflowError, OSError, ValueError):
        return 0


def _percentile(values, pct):
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (pct / 100.0)
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    if low == high:
        return ordered[low]
    frac = rank - low
    return ordered[low] + (ordered[high] - ordered[low]) * frac


def _rate(numerator, denominator):
    return round((numerator / denominator) * 100.0, 2) if denominator else 0.0


def _ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else 0.0


def _chunks(values, size=400):
    for idx in range(0, len(values), size):
        yield values[idx:idx + size]


# ---------------------------------------------------------------------------
# Read-only SQLite access
# ---------------------------------------------------------------------------

def _connect_ro(db_path):
    """Open SQLite strictly read-only (URI mode) and never create the file."""
    resolved = Path(db_path).resolve().as_posix()
    conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True, timeout=3.0)
    try:
        conn.execute("PRAGMA query_only=ON;")
        conn.execute("PRAGMA busy_timeout=3000;")
        # Keep the footprint flat while scanning a multi-hundred-MB database.
        conn.execute("PRAGMA cache_size=-512;")
        conn.execute("PRAGMA mmap_size=0;")
    except sqlite3.Error:
        pass
    conn.row_factory = sqlite3.Row
    return conn


def _file_sig(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (None, 0)


def _db_signature(db_path):
    db_sig = _file_sig(db_path)
    wal_sig = _file_sig(str(db_path) + "-wal")
    return (db_sig[0], db_sig[1], wal_sig[0], wal_sig[1])


# ---------------------------------------------------------------------------
# models.json pricing
# ---------------------------------------------------------------------------

def _compact_models(raw):
    """Reduce a raw models.json payload to tiny per-model pricing tuples.

    ``models.json`` is ~5 MB of provider metadata; keeping the parsed dict alive
    costs ~20 MB of RAM.  Only the context limit plus the four USD/1M prices are
    ever needed, so the compact form stores just::

        {"__compact__": True,
         "by_provider": {pid: {mid: (ctx, in, out, cache_r, cache_w)}},
         "by_model": {mid: (ctx, in, out, cache_r, cache_w)}}

    A tuple starts with ``None`` costs when the model has no ``cost`` block so
    that ``found`` keeps its original meaning.  Identical tuples are interned
    while loading, which keeps the whole structure well under 2 MB.
    """
    by_provider = {}
    by_model = {}
    interned = {}
    if not isinstance(raw, dict):
        return {"__compact__": True, "by_provider": by_provider, "by_model": by_model}

    for provider_id, blob in raw.items():
        if not isinstance(provider_id, str):
            continue
        models = _provider_models(blob)
        if not models:
            continue
        bucket = {}
        for model_id, entry in models.items():
            if not isinstance(model_id, str) or not isinstance(entry, dict):
                continue
            limit = entry.get("limit")
            cost = entry.get("cost")
            if not isinstance(limit, dict) and not isinstance(cost, dict):
                continue
            ctx = _to_int(limit.get("context"), 0) if isinstance(limit, dict) else 0
            if ctx < 0:
                ctx = 0
            if isinstance(cost, dict):
                row = (
                    ctx,
                    _to_float(cost.get("input"), 0.0),
                    _to_float(cost.get("output"), 0.0),
                    _to_float(cost.get("cache_read"), 0.0),
                    _to_float(cost.get("cache_write"), 0.0),
                )
            else:
                row = (ctx, None, None, None, None)
            row = interned.setdefault(row, row)
            bucket[model_id] = row
            if model_id not in by_model:
                by_model[model_id] = row
        if bucket:
            by_provider[provider_id] = bucket
    return {"__compact__": True, "by_provider": by_provider, "by_model": by_model}


def _compact_models_disk_cache_path():
    return os.path.join(
        _home(), ".gemini", "antigravity-switcher", "opencode_models_compact.json"
    )


def _load_compact_models_from_disk(models_path, mtime):
    """Fast-path loader for the pre-compacted ~40 KB pricing cache (avoids 22 MB JSON spike)."""
    try:
        if os.path.abspath(models_path) != os.path.abspath(get_opencode_models_cache_path()):
            return None
        cpath = _compact_models_disk_cache_path()
        if not os.path.isfile(cpath):
            return None
        with open(cpath, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        if not isinstance(payload, dict) or payload.get("mtime") != mtime:
            return None
        if payload.get("source") != os.path.abspath(models_path):
            return None
        raw_bp = payload.get("by_provider")
        raw_bm = payload.get("by_model")
        if not isinstance(raw_bp, dict) or not isinstance(raw_bm, dict):
            return None
        interned = {}
        by_provider = {}
        for pid, models_map in raw_bp.items():
            if not isinstance(models_map, dict):
                continue
            bucket = {}
            for mid, row in models_map.items():
                if isinstance(row, list) and len(row) == 5:
                    t = tuple(row)
                    bucket[mid] = interned.setdefault(t, t)
            if bucket:
                by_provider[pid] = bucket
        by_model = {}
        for mid, row in raw_bm.items():
            if isinstance(row, list) and len(row) == 5:
                t = tuple(row)
                by_model[mid] = interned.setdefault(t, t)
        return {"__compact__": True, "by_provider": by_provider, "by_model": by_model}
    except Exception:
        return None


def _save_compact_models_to_disk(models_path, mtime, compact):
    try:
        if os.path.abspath(models_path) != os.path.abspath(get_opencode_models_cache_path()):
            return
        cpath = _compact_models_disk_cache_path()
        cdir = os.path.dirname(cpath)
        os.makedirs(cdir, exist_ok=True)
        tmp_path = cpath + f".tmp.{os.getpid()}"
        payload = {
            "source": os.path.abspath(models_path),
            "mtime": mtime,
            "by_provider": compact.get("by_provider") or {},
            "by_model": compact.get("by_model") or {},
        }
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, separators=(",", ":"))
        os.replace(tmp_path, cpath)
    except Exception:
        pass


def _load_models(models_path):
    if not models_path:
        return {}
    try:
        mtime = os.stat(models_path).st_mtime_ns
    except OSError:
        return {}
    with _LOCK:
        cached = _MODELS_CACHE.get(models_path)
        if cached and cached[0] == mtime:
            return cached[1]
    compact = _load_compact_models_from_disk(models_path, mtime)
    if compact is None:
        try:
            with open(models_path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            raw = {}
        # Compact immediately, then drop the multi-megabyte raw graph and reclaim arenas.
        compact = _compact_models(raw)
        del raw
        gc.collect()
        _save_compact_models_to_disk(models_path, mtime, compact)
    with _LOCK:
        _MODELS_CACHE[models_path] = (mtime, compact)
    return compact


def _provider_models(provider_blob):
    if not isinstance(provider_blob, dict):
        return {}
    models = provider_blob.get("models")
    if isinstance(models, dict):
        return models
    # Tolerate a direct {model_id: {...}} mapping.
    if any(isinstance(v, dict) and ("cost" in v or "limit" in v or "id" in v) for v in provider_blob.values()):
        return provider_blob
    return {}


def _model_pricing(provider, model, models):
    """Resolve context limit and USD/1M pricing for a provider/model pair.

    Accepts both the compact ``_load_models`` structure and a legacy raw
    ``models.json`` dict (tests and third-party callers may pass one directly).
    """
    provider = provider or ""
    model = model or ""
    result = {
        "context_limit": DEFAULT_CONTEXT_LIMIT,
        "input": 0.0,
        "output": 0.0,
        "cache_read": 0.0,
        "cache_write": 0.0,
        "found": False,
    }
    if "deepseek-v4" in model.lower():
        result["context_limit"] = DEEPSEEK_V4_CONTEXT_LIMIT

    candidates = [model]
    if model and "/" in model:
        candidates.append(model.rsplit("/", 1)[-1])
    if model and ":" in model:
        candidates.append(model.rsplit(":", 1)[-1])

    if not isinstance(models, dict):
        return result

    if models.get("__compact__"):
        row = None
        pmodels = (models.get("by_provider") or {}).get(provider) if provider else None
        if pmodels:
            for cand in candidates:
                hit = pmodels.get(cand)
                if hit is not None:
                    row = hit
                    break
        if row is None:
            by_model = models.get("by_model") or {}
            for cand in candidates:
                hit = by_model.get(cand)
                if hit is not None:
                    row = hit
                    break
        if row is not None:
            ctx = row[0] or 0
            if ctx > 0:
                result["context_limit"] = ctx
            if row[1] is not None:
                result["input"] = row[1]
                result["output"] = row[2] or 0.0
                result["cache_read"] = row[3] or 0.0
                result["cache_write"] = row[4] or 0.0
                result["found"] = True
        if "deepseek-v4" in model.lower() and not result["found"]:
            result["context_limit"] = DEEPSEEK_V4_CONTEXT_LIMIT
        return result

    entry = None
    provider_blob = models.get(provider)
    pmodels = _provider_models(provider_blob)
    for cand in candidates:
        if cand in pmodels:
            entry = pmodels.get(cand)
            break
    if entry is None:
        # Search all providers as a fallback (model ids are often unique).
        for _pid, blob in models.items():
            other = _provider_models(blob)
            for cand in candidates:
                if cand in other:
                    entry = other.get(cand)
                    break
            if entry is not None:
                break

    if isinstance(entry, dict):
        limit = entry.get("limit")
        if isinstance(limit, dict):
            ctx = _to_int(limit.get("context"), 0)
            if ctx > 0:
                result["context_limit"] = ctx
        cost = entry.get("cost")
        if isinstance(cost, dict):
            result["input"] = _to_float(cost.get("input"), 0.0)
            result["output"] = _to_float(cost.get("output"), 0.0)
            result["cache_read"] = _to_float(cost.get("cache_read"), 0.0)
            result["cache_write"] = _to_float(cost.get("cache_write"), 0.0)
            result["found"] = True

    if "deepseek-v4" in model.lower() and not result["found"]:
        result["context_limit"] = DEEPSEEK_V4_CONTEXT_LIMIT
    return result


def _turn_cost_equiv(turn, pricing):
    input_tokens = turn["input_tokens"]
    generated = turn["generated_tokens"]
    cache_read = turn["cache_read_tokens"]
    cache_write = turn["cache_write_tokens"]
    api = (
        input_tokens * pricing["input"]
        + generated * pricing["output"]
        + cache_read * pricing["cache_read"]
        + cache_write * pricing["cache_write"]
    ) / 1_000_000.0
    saved = cache_read * max(0.0, pricing["input"] - pricing["cache_read"]) / 1_000_000.0
    return api, saved


# ---------------------------------------------------------------------------
# Parsing: sessions, messages, tool parts
# ---------------------------------------------------------------------------

def _parse_model(raw):
    if not raw:
        return "", ""
    if isinstance(raw, dict):
        return str(raw.get("id") or ""), str(raw.get("providerID") or raw.get("provider") or "")
    text = str(raw).strip()
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return text, ""
    if isinstance(parsed, dict):
        return str(parsed.get("id") or ""), str(parsed.get("providerID") or parsed.get("provider") or "")
    if isinstance(parsed, str):
        return parsed, ""
    return text, ""


def _parse_session_row(row, schema):
    model, provider = _parse_model(row["model"])
    return {
        "id": row["id"],
        "schema": schema,
        "parent_id": row["parent_id"] or "",
        "title": row["title"] or "",
        "directory": row["directory"] or "",
        "project_id": row["project_id"] or "",
        "model": model,
        "provider": provider,
        "agent": row["agent"] or "",
        "cost": _to_float(row["cost"], 0.0),
        "time_created": _to_int(row["time_created"], 0),
        "time_updated": _to_int(row["time_updated"], 0),
        "time_archived": _to_int(row["time_archived"], 0) if "time_archived" in row.keys() else 0,
        "time_busy": _to_int(row["time_busy"], 0) if "time_busy" in row.keys() else 0,
        "idle_outcome": row["idle_outcome"] if "idle_outcome" in row.keys() else None,
        "is_swarm": False,
    }


_V1_SESSION_SQL = """
    SELECT id, project_id, parent_id, title, directory, model, agent, cost,
           tokens_input, tokens_output, tokens_reasoning,
           tokens_cache_read, tokens_cache_write,
           summary_additions, summary_deletions, summary_files,
           time_created, time_updated, time_archived
    FROM session
"""

_V2_SESSION_SQL = """
    SELECT id, project_id, parent_id, title, directory, model, agent, cost,
           tokens_input, tokens_output, tokens_reasoning,
           tokens_cache_read, tokens_cache_write,
           summary_additions, summary_deletions, summary_files,
           time_created, time_updated, time_archived, time_busy, idle_outcome
    FROM session_v2
"""

_V2_MESSAGE_SQL = """
    SELECT id, session_id, type, seq, time_created, time_updated,
           json_extract(data, '$.time.created') AS created,
           json_extract(data, '$.time.firstToken') AS first_token,
           json_extract(data, '$.time.streamed') AS streamed,
           json_extract(data, '$.time.completed') AS completed,
           json_extract(data, '$.agent') AS agent,
           json_extract(data, '$.model.id') AS model,
           json_extract(data, '$.model.providerID') AS provider,
           json_extract(data, '$.finish') AS finish,
           json_extract(data, '$.rawFinish') AS raw_finish,
           json_extract(data, '$.cost') AS cost,
           json_extract(data, '$.tokens') AS tokens_json,
           json_extract(data, '$.error') AS error_json
    FROM session_message
    WHERE type = 'assistant'
"""

_V1_MESSAGE_SQL = """
    SELECT id, session_id, time_created, time_updated,
           json_extract(data, '$.time.created') AS created,
           NULL AS first_token,
           NULL AS streamed,
           json_extract(data, '$.time.completed') AS completed,
           json_extract(data, '$.agent') AS agent,
           json_extract(data, '$.modelID') AS model,
           json_extract(data, '$.providerID') AS provider,
           json_extract(data, '$.finish') AS finish,
           NULL AS raw_finish,
           json_extract(data, '$.cost') AS cost,
           json_extract(data, '$.tokens') AS tokens_json,
           json_extract(data, '$.error') AS error_json
    FROM message
    WHERE json_extract(data, '$.role') = 'assistant'
"""

_V2_USER_SQL = """
    SELECT session_id, time_updated, json_extract(data, '$.text') AS text
    FROM session_message
    WHERE type = 'user'
"""

_V1_USER_SQL = """
    SELECT session_id, time_updated,
           json_extract(data, '$.text') AS text,
           json_extract(data, '$.content') AS content
    FROM message
    WHERE json_extract(data, '$.role') = 'user'
"""

_V2_TOOL_SQL = """
    SELECT message_id, session_id, ordinal, call_id, time_updated,
           json_extract(data, '$.name') AS tool,
           json_extract(data, '$.state.status') AS status,
           json_extract(data, '$.time.ran') AS ran,
           json_extract(data, '$.time.created') AS created,
           json_extract(data, '$.time.completed') AS completed
    FROM session_part
    WHERE type = 'tool'
"""

_V1_TOOL_SQL = """
    SELECT message_id, session_id, id, time_created, time_updated,
           json_extract(data, '$.tool') AS tool,
           json_extract(data, '$.state.status') AS status,
           json_extract(data, '$.state.time.start') AS state_start,
           json_extract(data, '$.state.time.end') AS state_end,
           json_extract(data, '$.time.start') AS time_start,
           json_extract(data, '$.time.end') AS time_end
    FROM part
    WHERE json_extract(data, '$.type') = 'tool'
"""


def _error_info(raw_error, finish):
    err = _json_obj(raw_error)
    name = str(err.get("name") or err.get("type") or "")
    message = str(err.get("message") or "")
    data = err.get("data")
    if isinstance(data, dict):
        if not message:
            message = str(data.get("message") or "")
        if not name:
            name = str(data.get("name") or "")
    if not name and (finish or "").lower() == "error":
        name = "Error"
    return name, message


def _build_turn(row, schema, state):
    session_id = row["session_id"]
    meta = state["sessions"].get(session_id, {})
    tokens = _json_obj(row["tokens_json"])

    input_tokens = max(0, _to_int(tokens.get("input"), 0))
    output_tokens = max(0, _to_int(tokens.get("output"), 0))
    reasoning_tokens = max(0, _to_int(tokens.get("reasoning"), 0))
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    cache_read = max(0, _to_int(cache.get("read"), 0))
    cache_write = max(0, _to_int(cache.get("write"), 0))

    generated = output_tokens + reasoning_tokens
    total_tokens = input_tokens + cache_write + generated
    gross_tokens = total_tokens + cache_read
    context_size = input_tokens + cache_read + cache_write

    created_ms = _to_int(row["created"], 0) or _to_int(row["time_created"], 0)
    completed_ms = _to_int(row["completed"], 0)
    first_token_ms = _to_int(row["first_token"], 0)
    streamed_ms = _to_int(row["streamed"], 0)

    ttft_sec = 0.0
    ttft_valid = False
    if first_token_ms >= created_ms > 0:
        candidate = (first_token_ms - created_ms) / 1000.0
        if 0.0 <= candidate <= _VALID_TTFT_MAX_SEC:
            ttft_sec = candidate
            ttft_valid = True

    stream_sec = 0.0
    stream_end = streamed_ms or completed_ms
    if first_token_ms > 0 and stream_end > first_token_ms:
        stream_sec = (stream_end - first_token_ms) / 1000.0
    elif completed_ms > created_ms > 0:
        stream_sec = (completed_ms - created_ms) / 1000.0

    total_duration_sec = 0.0
    if completed_ms >= created_ms > 0:
        total_duration_sec = (completed_ms - created_ms) / 1000.0

    decode_tok_s = 0.0
    stream_valid = generated > 0 and _VALID_STREAM_MIN_SEC <= stream_sec <= _VALID_STREAM_MAX_SEC
    if stream_valid:
        decode_tok_s = generated / stream_sec

    finish = str(row["finish"] or row["raw_finish"] or "")
    error_name, error_message = _error_info(row["error_json"], finish)

    provider = str(row["provider"] or meta.get("provider") or "")
    model = str(row["model"] or meta.get("model") or "")

    return {
        "id": row["id"],
        "session_id": session_id,
        "schema": schema,
        "created_ms": created_ms,
        "created_at": _ms_to_iso(created_ms),
        "day": _ms_to_day(created_ms),
        "hour": _ms_to_hour(created_ms),
        "provider": provider,
        "model": model,
        "agent": str(row["agent"] or meta.get("agent") or ""),
        "cost": _to_float(row["cost"], 0.0),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": reasoning_tokens,
        "generated_tokens": generated,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "total_tokens": total_tokens,
        "gross_tokens": gross_tokens,
        "context_size": context_size,
        "ttft_sec": round(ttft_sec, 4),
        "ttft_valid": ttft_valid,
        "stream_sec": round(stream_sec, 4),
        "total_duration_sec": round(total_duration_sec, 4),
        "decode_tok_s": round(decode_tok_s, 2),
        "finish_reason": finish,
        "error_name": error_name,
        "error_message": error_message,
        "completed": completed_ms > 0,
        "is_compaction": finish.lower() in ("compact", "compaction"),
        "tools": [],
        "tool_count": 0,
    }


def _build_tool_v2(row):
    status = str(row["status"] or "").lower()
    start = _to_int(row["ran"], 0) or _to_int(row["created"], 0)
    end = _to_int(row["completed"], 0)
    duration = end - start if start > 0 and end >= start else None
    return (
        str(row["tool"] or "unknown"),
        status or "unknown",
        duration,
        row["call_id"] or "",
        status in ("error", "failed"),
    )


def _build_tool_v1(row):
    status = str(row["status"] or "").lower()
    start = (
        _to_int(row["state_start"], 0)
        or _to_int(row["time_start"], 0)
        or _to_int(row["time_created"], 0)
    )
    end = _to_int(row["state_end"], 0) or _to_int(row["time_end"], 0)
    duration = end - start if start > 0 and end >= start else None
    return (
        str(row["tool"] or "unknown"),
        status or "unknown",
        duration,
        row["id"] or "",
        status in ("error", "failed"),
    )


def _tool_view(tool, with_name=False):
    """Materialize one internally-stored tool tuple for API output."""
    if with_name:
        return {
            "name": tool[_TOOL_NAME],
            "tool": tool[_TOOL_NAME],
            "status": tool[_TOOL_STATUS],
            "duration_ms": tool[_TOOL_DURATION],
            "call_id": tool[_TOOL_CALL_ID],
            "error": tool[_TOOL_ERROR],
        }
    return {
        "tool": tool[_TOOL_NAME],
        "status": tool[_TOOL_STATUS],
        "duration_ms": tool[_TOOL_DURATION],
        "error": tool[_TOOL_ERROR],
    }


def _is_swarm_text(text):
    if not isinstance(text, str):
        return False
    return text.lstrip().startswith(SWARM_MARKER)


def _is_swarm_title(title):
    return str(title or "").strip().lower().startswith(SWARM_PREFIX)


# ---------------------------------------------------------------------------
# In-memory cache
# ---------------------------------------------------------------------------

def _new_state(db_path):
    return {
        "db_path": db_path,
        "signature": None,
        "tables": set(),
        "sessions": {},
        "v1_sessions": set(),
        "v2_sessions": set(),
        "turns": {},
        "tools": {},
        "swarm_sessions": set(),
        "watermark": 0,
        "full_loaded": False,
    }


def _reset_state(state):
    state["tables"] = set()
    state["sessions"] = {}
    state["v1_sessions"] = set()
    state["v2_sessions"] = set()
    state["turns"] = {}
    state["tools"] = {}
    state["swarm_sessions"] = set()
    state["watermark"] = 0


def _merge_session(state, meta):
    existing = state["sessions"].get(meta["id"])
    if existing and existing.get("schema") == "v2" and meta["schema"] == "v1":
        return
    state["sessions"][meta["id"]] = meta
    if meta["schema"] == "v2":
        state["v2_sessions"].add(meta["id"])
    else:
        state["v1_sessions"].add(meta["id"])


def _merge_turn(state, turn):
    if turn["session_id"] not in state["sessions"]:
        state["sessions"][turn["session_id"]] = {
            "id": turn["session_id"],
            "schema": turn["schema"],
            "parent_id": "",
            "title": "",
            "directory": "",
            "project_id": "",
            "model": turn["model"],
            "provider": turn["provider"],
            "agent": turn["agent"],
            "cost": 0.0,
            "time_created": turn["created_ms"],
            "time_updated": turn["created_ms"],
            "time_archived": 0,
            "time_busy": 0,
            "idle_outcome": None,
            "is_swarm": False,
        }
        if turn["schema"] == "v2":
            state["v2_sessions"].add(turn["session_id"])
        else:
            state["v1_sessions"].add(turn["session_id"])
    state["turns"][turn["id"]] = turn


def _merge_tool(state, message_id, tool):
    tools = state["tools"].setdefault(message_id, [])
    call_id = tool[_TOOL_CALL_ID]
    if call_id:
        for index, existing in enumerate(tools):
            if existing[_TOOL_CALL_ID] == call_id:
                tools[index] = tool
                return
    tools.append(tool)


def _attach_tools(state, message_ids=None):
    if message_ids is None:
        ids = list(state["turns"].keys())
    else:
        ids = list(message_ids)
    for message_id in ids:
        turn = state["turns"].get(message_id)
        if not turn:
            continue
        tools = state["tools"].get(message_id) or []
        turn["tools"] = list(tools)
        turn["tool_count"] = len(tools)


def _apply_swarm(state, session_id, text):
    if _is_swarm_text(text):
        state["swarm_sessions"].add(session_id)


def _finalize_swarm(state):
    for sid, meta in state["sessions"].items():
        title = str(meta.get("title") or "").strip().lower()
        if title.startswith(SWARM_PREFIX) or sid in state["swarm_sessions"]:
            meta["is_swarm"] = True
            state["swarm_sessions"].add(sid)
        else:
            meta["is_swarm"] = False


def _full_load(state, conn, tables):
    _reset_state(state)
    state["tables"] = set(tables)
    row_max = 0

    # Sessions: parse v1 first so v2 wins when both exist.
    if "session" in tables:
        for row in conn.execute(_V1_SESSION_SQL):
            _merge_session(state, _parse_session_row(row, "v1"))
            row_max = max(row_max, _to_int(row["time_updated"], 0))
    if "session_v2" in tables:
        for row in conn.execute(_V2_SESSION_SQL):
            _merge_session(state, _parse_session_row(row, "v2"))
            row_max = max(row_max, _to_int(row["time_updated"], 0))

    # Swarm markers from user text.
    if "message" in tables:
        for row in conn.execute(_V1_USER_SQL):
            text = row["text"] if row["text"] is not None else row["content"]
            _apply_swarm(state, row["session_id"], text)
    if "session_message" in tables:
        for row in conn.execute(_V2_USER_SQL):
            _apply_swarm(state, row["session_id"], row["text"])
    # Assistant turns.
    if "message" in tables:
        for row in conn.execute(_V1_MESSAGE_SQL):
            _merge_turn(state, _build_turn(row, "v1", state))
            row_max = max(row_max, _to_int(row["time_updated"], 0))
    if "session_message" in tables:
        for row in conn.execute(_V2_MESSAGE_SQL):
            _merge_turn(state, _build_turn(row, "v2", state))
            row_max = max(row_max, _to_int(row["time_updated"], 0))

    # Tool parts (small extracted columns only; huge outputs never materialize).
    if "part" in tables:
        for row in conn.execute(_V1_TOOL_SQL):
            _merge_tool(state, row["message_id"], _build_tool_v1(row))
            row_max = max(row_max, _to_int(row["time_updated"], 0))
    if "session_part" in tables:
        for row in conn.execute(_V2_TOOL_SQL):
            _merge_tool(state, row["message_id"], _build_tool_v2(row))
            row_max = max(row_max, _to_int(row["time_updated"], 0))

    _attach_tools(state)
    _finalize_swarm(state)
    state["watermark"] = row_max
    state["full_loaded"] = True


def _incremental_load(state, conn, tables):
    watermark = _to_int(state.get("watermark"), 0)
    row_max = watermark
    affected_messages = set()

    # Sessions
    if "session" in tables:
        for row in conn.execute(_V1_SESSION_SQL + " WHERE time_updated > ?", (watermark,)):
            _merge_session(state, _parse_session_row(row, "v1"))
            row_max = max(row_max, _to_int(row["time_updated"], 0))
    if "session_v2" in tables:
        for row in conn.execute(
            _V2_SESSION_SQL + " WHERE time_updated > ? OR idle_outcome IS NULL", (watermark,)
        ):
            _merge_session(state, _parse_session_row(row, "v2"))
            row_max = max(row_max, _to_int(row["time_updated"], 0))

    # New user messages (swarm marker detection)
    if "message" in tables:
        for row in conn.execute(
            _V1_USER_SQL + " AND time_updated > ?", (watermark,)
        ):
            text = row["text"] if row["text"] is not None else row["content"]
            _apply_swarm(state, row["session_id"], text)
            row_max = max(row_max, _to_int(row["time_updated"], 0))
    if "session_message" in tables:
        for row in conn.execute(
            _V2_USER_SQL + " AND time_updated > ?", (watermark,)
        ):
            _apply_swarm(state, row["session_id"], row["text"])
            row_max = max(row_max, _to_int(row["time_updated"], 0))

    # Updated or unfinished assistant messages.
    if "message" in tables:
        for row in conn.execute(
            _V1_MESSAGE_SQL
            + " AND (time_updated > ? OR json_extract(data, '$.time.completed') IS NULL)",
            (watermark,),
        ):
            turn = _build_turn(row, "v1", state)
            _merge_turn(state, turn)
            affected_messages.add(turn["id"])
            row_max = max(row_max, _to_int(row["time_updated"], 0))
    if "session_message" in tables:
        for row in conn.execute(
            _V2_MESSAGE_SQL
            + " AND (time_updated > ? OR json_extract(data, '$.time.completed') IS NULL)",
            (watermark,),
        ):
            turn = _build_turn(row, "v2", state)
            _merge_turn(state, turn)
            affected_messages.add(turn["id"])
            row_max = max(row_max, _to_int(row["time_updated"], 0))

    # Tool parts changed since the watermark, plus any tools for messages we re-read.
    if "part" in tables:
        for row in conn.execute(_V1_TOOL_SQL + " AND time_updated > ?", (watermark,)):
            _merge_tool(state, row["message_id"], _build_tool_v1(row))
            row_max = max(row_max, _to_int(row["time_updated"], 0))
        for chunk in _chunks(sorted(affected_messages)):
            placeholders = ",".join("?" for _ in chunk)
            sql = _V1_TOOL_SQL + f" AND message_id IN ({placeholders})"
            for row in conn.execute(sql, tuple(chunk)):
                _merge_tool(state, row["message_id"], _build_tool_v1(row))
    if "session_part" in tables:
        for row in conn.execute(_V2_TOOL_SQL + " AND time_updated > ?", (watermark,)):
            _merge_tool(state, row["message_id"], _build_tool_v2(row))
            row_max = max(row_max, _to_int(row["time_updated"], 0))
        for chunk in _chunks(sorted(affected_messages)):
            placeholders = ",".join("?" for _ in chunk)
            sql = _V2_TOOL_SQL + f" AND message_id IN ({placeholders})"
            for row in conn.execute(sql, tuple(chunk)):
                _merge_tool(state, row["message_id"], _build_tool_v2(row))

    # De-duplicate tool lists produced by the two queries above.
    for message_id in affected_messages:
        tools = state["tools"].get(message_id)
        if not tools:
            continue
        seen = set()
        unique = []
        for tool in tools:
            if tool in seen:
                continue
            seen.add(tool)
            unique.append(tool)
        state["tools"][message_id] = unique

    _attach_tools(state, affected_messages)
    _finalize_swarm(state)
    state["watermark"] = max(watermark, row_max)


def _ensure_cache(db_path):
    """Refresh the cache for db_path.  Must be called while holding _LOCK."""
    key = str(Path(db_path).resolve()) if db_path else str(db_path)
    state = _CACHE.get(key)
    if state is None:
        state = _new_state(db_path)
        _CACHE[key] = state

    signature = _db_signature(db_path)
    if state["full_loaded"] and state.get("signature") == signature:
        return state

    if not os.path.exists(db_path):
        _reset_state(state)
        state["signature"] = signature
        state["full_loaded"] = True
        return state

    conn = None
    try:
        conn = _connect_ro(db_path)
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if not state["full_loaded"] or not state["tables"] or tables != state["tables"]:
            _full_load(state, conn, tables)
        else:
            try:
                _incremental_load(state, conn, tables)
            except Exception:
                _full_load(state, conn, tables)
        state["signature"] = signature
    except sqlite3.Error:
        # Keep the last good snapshot; do not crash the UI thread.
        state.setdefault("signature", signature)
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
    return state


# ---------------------------------------------------------------------------
# Selection helpers
# ---------------------------------------------------------------------------

def _all_turns(state):
    """Return turns with migrated v1 duplicates removed (v2 is authoritative)."""
    v2_ids = state["v2_sessions"]
    turns = []
    for turn in state["turns"].values():
        if turn["schema"] == "v1" and turn["session_id"] in v2_ids:
            continue
        turns.append(turn)
    return turns


def _session_meta(state, session_id):
    meta = state["sessions"].get(session_id)
    if meta is not None:
        return meta
    return {
        "id": session_id,
        "schema": "",
        "parent_id": "",
        "title": "",
        "directory": "",
        "project_id": "",
        "model": "",
        "provider": "",
        "agent": "",
        "cost": 0.0,
        "time_created": 0,
        "time_updated": 0,
        "time_archived": 0,
        "time_busy": 0,
        "idle_outcome": None,
        "is_swarm": session_id in state["swarm_sessions"],
    }


def _time_matches(turn, time_range, now_dt):
    if time_range == "all":
        return True
    day = turn.get("day") or ""
    created = _to_int(turn.get("created_ms"), 0)
    if time_range == "today":
        return day == now_dt.strftime("%Y-%m-%d")
    if time_range == "7d":
        return created >= int((now_dt - timedelta(days=7)).timestamp() * 1000)
    if time_range == "month":
        return day[:7] == now_dt.strftime("%Y-%m")
    if time_range == "year":
        return day[:4] == now_dt.strftime("%Y")
    return True


def _filter_turns(state, time_range="month", scope="all", model_filter="all", now_dt=None):
    now_dt = now_dt or datetime.now(timezone.utc)
    turns = _all_turns(state)
    filtered = []
    model_lower = (model_filter or "all").lower()
    for turn in turns:
        if not _time_matches(turn, time_range, now_dt):
            continue
        meta = _session_meta(state, turn["session_id"])
        provider = turn.get("provider") or meta.get("provider") or ""
        if scope == "opencode-go" and provider != "opencode-go":
            continue
        if scope == "swarm" and turn["session_id"] not in state["swarm_sessions"]:
            continue
        if model_lower != "all" and (turn.get("model") or "").lower() != model_lower:
            continue
        filtered.append(turn)
    return filtered


def _is_session_active(state, session_id, now_ms):
    meta = _session_meta(state, session_id)
    if meta.get("schema") == "v2" and meta.get("idle_outcome") is None:
        last_seen = max(_to_int(meta.get("time_busy"), 0), _to_int(meta.get("time_updated"), 0))
        if last_seen and (now_ms - last_seen) < _ACTIVE_WINDOW_MS:
            return True
    for turn in state["turns"].values():
        if turn["session_id"] != session_id:
            continue
        if not turn.get("completed"):
            created = _to_int(turn.get("created_ms"), 0)
            if created and (now_ms - created) < _ACTIVE_STREAM_WINDOW_MS:
                return True
    return False


def _active_session_ids(state, turns, now_ms):
    ids = {t["session_id"] for t in turns}
    if not ids:
        return set()
    active = set()
    for sid in ids:
        meta = _session_meta(state, sid)
        if meta.get("schema") == "v2" and meta.get("idle_outcome") is None:
            last_seen = max(
                _to_int(meta.get("time_busy"), 0), _to_int(meta.get("time_updated"), 0)
            )
            if last_seen and (now_ms - last_seen) < _ACTIVE_WINDOW_MS:
                active.add(sid)
    # One pass over the turn map instead of a full scan per session.
    stream_cutoff = now_ms - _ACTIVE_STREAM_WINDOW_MS
    for turn in state["turns"].values():
        sid = turn["session_id"]
        if sid in active or sid not in ids:
            continue
        if turn.get("completed"):
            continue
        created = _to_int(turn.get("created_ms"), 0)
        if created and created > stream_cutoff:
            active.add(sid)
    return active


def _context_limit_for_turn(turn, models):
    pricing = _model_pricing(turn.get("provider"), turn.get("model"), models)
    return pricing["context_limit"]


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

def _empty_status_payload(enabled, db_exists, models_exists):
    return {
        "detected": bool(db_exists or models_exists),
        "db_exists": bool(db_exists),
        "enabled": bool(enabled),
        "has_data": False,
        "total_sessions": 0,
        "v2_sessions": 0,
        "v1_sessions": 0,
        "go_sessions": 0,
        "swarm_sessions": 0,
        "total_turns": 0,
        "active_workers": 0,
        "last_activity_iso": "",
        "providers": [],
    }


def _status_from_state(state):
    """Status counts derived from a fully loaded in-memory snapshot."""
    turns = _all_turns(state)
    unique_sessions = set(state["sessions"].keys())
    for turn in turns:
        unique_sessions.add(turn["session_id"])

    providers = set()
    go_sessions = set()
    for meta in state["sessions"].values():
        if meta.get("provider"):
            providers.add(meta["provider"])
        if meta.get("provider") == "opencode-go":
            go_sessions.add(meta["id"])
    for turn in turns:
        if turn.get("provider"):
            providers.add(turn["provider"])
        if turn.get("provider") == "opencode-go":
            go_sessions.add(turn["session_id"])

    now_ms = int(time.time() * 1000)
    active = _active_session_ids(state, turns, now_ms)
    last_ms = max([_to_int(t.get("created_ms"), 0) for t in turns] + [0])
    return {
        "has_data": bool(turns) or bool(unique_sessions),
        "total_sessions": len(unique_sessions),
        "v2_sessions": len(state["v2_sessions"]),
        "v1_sessions": len(state["v1_sessions"] - state["v2_sessions"]),
        "go_sessions": len(go_sessions),
        "swarm_sessions": len(state["swarm_sessions"]),
        "total_turns": len(turns),
        "active_workers": len(active),
        "last_activity_iso": _ms_to_iso(last_ms),
        "providers": sorted(providers),
    }


_V2_STATUS_TURN_SQL = """
    SELECT session_id,
           json_extract(data, '$.model.providerID') AS provider,
           COUNT(*) AS turns,
           MIN(COALESCE(NULLIF(json_extract(data, '$.time.created'), 0), time_created)) AS first_ms,
           MAX(COALESCE(NULLIF(json_extract(data, '$.time.created'), 0), time_created)) AS last_ms,
           SUM(CASE WHEN COALESCE(json_extract(data, '$.time.completed'), 0) <= 0
                     AND COALESCE(NULLIF(json_extract(data, '$.time.created'), 0), time_created) > ?
                    THEN 1 ELSE 0 END) AS open_recent
    FROM session_message
    WHERE type = 'assistant'
    GROUP BY session_id, json_extract(data, '$.model.providerID')
"""

_V1_STATUS_TURN_SQL = """
    SELECT session_id,
           json_extract(data, '$.providerID') AS provider,
           COUNT(*) AS turns,
           MIN(COALESCE(NULLIF(json_extract(data, '$.time.created'), 0), time_created)) AS first_ms,
           MAX(COALESCE(NULLIF(json_extract(data, '$.time.created'), 0), time_created)) AS last_ms,
           SUM(CASE WHEN COALESCE(json_extract(data, '$.time.completed'), 0) <= 0
                     AND COALESCE(NULLIF(json_extract(data, '$.time.created'), 0), time_created) > ?
                    THEN 1 ELSE 0 END) AS open_recent
    FROM message
    WHERE json_extract(data, '$.role') = 'assistant'
    GROUP BY session_id, json_extract(data, '$.providerID')
"""

_V2_STATUS_SWARM_SQL = """
    SELECT session_id, json_extract(data, '$.text') AS text
    FROM session_message
    WHERE type = 'user'
      AND json_extract(data, '$.text') LIKE '%SWARM WORKER MODE%'
"""

_V1_STATUS_SWARM_SQL = """
    SELECT session_id,
           json_extract(data, '$.text') AS text,
           json_extract(data, '$.content') AS content
    FROM message
    WHERE json_extract(data, '$.role') = 'user'
      AND COALESCE(json_extract(data, '$.text'), json_extract(data, '$.content'))
          LIKE '%SWARM WORKER MODE%'
"""


def _probe_status(db_path, now_ms):
    """Count everything the status card needs with one lightweight SQL pass.

    Returns ``None`` when SQLite cannot answer so the caller can fall back.
    No turns, tool parts or session metadata are kept in memory afterwards.
    """
    conn = None
    try:
        conn = _connect_ro(db_path)
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        v1_session_ids = set()
        v2_session_ids = set()
        session_provider = {}
        swarm_sessions = set()
        v2_meta = {}

        if "session" in tables:
            for row in conn.execute("SELECT id, title, model FROM session"):
                sid = row["id"]
                if sid is None:
                    continue
                v1_session_ids.add(sid)
                provider = _parse_model(row["model"])[1]
                if provider:
                    session_provider[sid] = provider
                else:
                    session_provider.pop(sid, None)
                if _is_swarm_title(row["title"]):
                    swarm_sessions.add(sid)

        if "session_v2" in tables:
            try:
                cursor = conn.execute(
                    "SELECT id, title, model, time_updated, time_busy, idle_outcome"
                    " FROM session_v2"
                )
            except sqlite3.Error:
                cursor = conn.execute("SELECT id, title, model FROM session_v2")
            for row in cursor:
                sid = row["id"]
                if sid is None:
                    continue
                v2_session_ids.add(sid)
                keys = row.keys()
                provider = _parse_model(row["model"])[1]
                if provider:
                    session_provider[sid] = provider
                else:
                    session_provider.pop(sid, None)
                if _is_swarm_title(row["title"]):
                    swarm_sessions.add(sid)
                v2_meta[sid] = (
                    row["idle_outcome"] if "idle_outcome" in keys else None,
                    _to_int(row["time_busy"], 0) if "time_busy" in keys else 0,
                    _to_int(row["time_updated"], 0) if "time_updated" in keys else 0,
                )

        stream_cutoff = now_ms - _ACTIVE_STREAM_WINDOW_MS
        providers = set(str(value) for value in session_provider.values())
        go_sessions = {
            sid for sid, provider in session_provider.items() if provider == "opencode-go"
        }
        v2_turn_sessions = set()
        v1_turn_sessions = set()
        v2_turn_count = 0
        v1_turn_count = 0
        open_streams = set()
        last_ms = 0

        if "session_message" in tables:
            for row in conn.execute(_V2_STATUS_TURN_SQL, (stream_cutoff,)):
                sid = row["session_id"]
                if sid is None:
                    continue
                v2_turn_sessions.add(sid)
                v2_turn_count += row["turns"] or 0
                provider = row["provider"]
                if provider:
                    provider = str(provider)
                    providers.add(provider)
                    if provider == "opencode-go":
                        go_sessions.add(sid)
                if row["open_recent"]:
                    open_streams.add(sid)
                last_ms = max(last_ms, _to_int(row["last_ms"], 0))
                v2_session_ids.add(sid)
                if sid not in v2_meta:
                    # Synthesized session metadata (mirrors _merge_turn).
                    v2_meta[sid] = (None, 0, _to_int(row["first_ms"], 0))
            try:
                for row in conn.execute(_V2_STATUS_SWARM_SQL):
                    if _is_swarm_text(row["text"]):
                        swarm_sessions.add(row["session_id"])
            except sqlite3.Error:
                pass

        if "message" in tables:
            for row in conn.execute(_V1_STATUS_TURN_SQL, (stream_cutoff,)):
                sid = row["session_id"]
                if sid is None or sid in v2_session_ids:
                    continue
                v1_turn_sessions.add(sid)
                v1_turn_count += row["turns"] or 0
                provider = row["provider"]
                if provider:
                    provider = str(provider)
                    providers.add(provider)
                    if provider == "opencode-go":
                        go_sessions.add(sid)
                if row["open_recent"]:
                    open_streams.add(sid)
                last_ms = max(last_ms, _to_int(row["last_ms"], 0))
            try:
                for row in conn.execute(_V1_STATUS_SWARM_SQL):
                    text = row["text"] if row["text"] is not None else row["content"]
                    if _is_swarm_text(text):
                        swarm_sessions.add(row["session_id"])
            except sqlite3.Error:
                pass

        v1_session_ids |= v1_turn_sessions
        active_window_start = now_ms - _ACTIVE_WINDOW_MS
        active = 0
        for sid in v2_turn_sessions | v1_turn_sessions:
            if sid in open_streams:
                active += 1
                continue
            meta = v2_meta.get(sid)
            if meta is not None and meta[0] is None:
                last_seen = meta[1] if meta[1] > meta[2] else meta[2]
                if last_seen and last_seen > active_window_start:
                    active += 1

        total_sessions = len(v1_session_ids | v2_session_ids)
        total_turns = v2_turn_count + v1_turn_count
        return {
            "has_data": bool(total_turns) or bool(total_sessions),
            "total_sessions": total_sessions,
            "v2_sessions": len(v2_session_ids),
            "v1_sessions": len(v1_session_ids - v2_session_ids),
            "go_sessions": len(go_sessions),
            "swarm_sessions": len(swarm_sessions),
            "total_turns": total_turns,
            "active_workers": active,
            "last_activity_iso": _ms_to_iso(last_ms),
            "providers": sorted(providers),
        }
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def get_opencode_status(enabled=True, db_path=None, models_path=None):
    """Lightweight detection/status payload.  Never opens SQLite when disabled.

    A freshly loaded in-memory snapshot is used when available; otherwise the
    counts come from one small read-only SQL probe (cached by database
    signature) so ``/api/status`` never triggers a full +16 MB load.
    """
    db_path = db_path or get_opencode_db_path()
    models_path = models_path or get_opencode_models_cache_path()
    db_exists = os.path.exists(db_path)
    models_exists = os.path.exists(models_path)
    result = _empty_status_payload(enabled, db_exists, models_exists)
    if not enabled:
        return result

    db_key = str(Path(db_path).resolve())
    signature = _db_signature(db_path)
    _note_signature(db_key, signature)
    with _LOCK:
        cached = _STATUS_CACHE.get((db_key, signature))
        if cached is not None:
            return cached

        state = _CACHE.get(db_key)
        if state is not None and state.get("full_loaded") and state.get("signature") == signature:
            result.update(_status_from_state(state))
            _cache_store(_STATUS_CACHE, (db_key, signature), result)
            return result

        probed = _probe_status(db_path, int(time.time() * 1000)) if db_exists else {}
        if probed is None:
            # SQLite could not answer: keep the last good snapshot if we have one.
            if state is not None and state.get("full_loaded"):
                result.update(_status_from_state(state))
                _cache_store(_STATUS_CACHE, (db_key, signature), result)
                return result
            probed = {}
        result.update(probed)
        _cache_store(_STATUS_CACHE, (db_key, signature), result)
    return result


def check_opencode_changed(db_path=None):
    """Return True when the DB/WAL signature differs from the cached snapshot."""
    db_path = db_path or get_opencode_db_path()
    signature = _db_signature(db_path)
    with _LOCK:
        state = _CACHE.get(str(Path(db_path).resolve()))
        if state is None:
            return True
        return state.get("signature") != signature


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def _speed_stats(turns, state, models):
    ttft_values = [t["ttft_sec"] for t in turns if t.get("ttft_valid")]
    decode_samples = []
    gen_sum = 0
    stream_sum = 0
    for turn in turns:
        generated = turn["generated_tokens"]
        stream = turn["stream_sec"]
        if generated > 0 and _VALID_STREAM_MIN_SEC <= stream <= _VALID_STREAM_MAX_SEC:
            decode_samples.append(generated / stream)
            gen_sum += generated
            stream_sum += stream

    recent = sorted(turns, key=lambda t: t["created_ms"], reverse=True)
    recent_samples = []
    recent_gen = 0
    recent_stream = 0
    for turn in recent:
        generated = turn["generated_tokens"]
        stream = turn["stream_sec"]
        if generated > 0 and _VALID_STREAM_MIN_SEC <= stream <= _VALID_STREAM_MAX_SEC:
            recent_samples.append(generated / stream)
            recent_gen += generated
            recent_stream += stream
        if len(recent_samples) >= 20:
            break

    durations = [t["total_duration_sec"] for t in turns if t["total_duration_sec"] > 0]
    return {
        "decode_tok_s": round(gen_sum / stream_sum, 2) if stream_sum > 0 else 0.0,
        "recent_tok_s": round(recent_gen / recent_stream, 2) if recent_stream > 0 else 0.0,
        "median_tok_s": round(_percentile(decode_samples, 50), 2),
        "peak_tok_s": round(max(decode_samples), 2) if decode_samples else 0.0,
        "ttft_avg_sec": round(sum(ttft_values) / len(ttft_values), 3) if ttft_values else 0.0,
        "ttft_p50_sec": round(_percentile(ttft_values, 50), 3),
        "ttft_p95_sec": round(_percentile(ttft_values, 95), 3),
        "ttft_samples": len(ttft_values),
        "avg_turn_sec": round(sum(durations) / len(durations), 2) if durations else 0.0,
    }


def _tool_stats(turns, state):
    by_tool = {}
    total_calls = 0
    error_calls = 0
    duration_total = 0
    duration_samples = 0
    for turn in turns:
        for tool in turn.get("tools") or []:
            name = tool[_TOOL_NAME] or "unknown"
            bucket = by_tool.setdefault(name, {"tool": name, "calls": 0, "errors": 0,
                                                 "_dur": 0, "_n": 0})
            bucket["calls"] += 1
            total_calls += 1
            if tool[_TOOL_ERROR]:
                bucket["errors"] += 1
                error_calls += 1
            duration = tool[_TOOL_DURATION]
            if isinstance(duration, (int, float)) and duration >= 0:
                bucket["_dur"] += float(duration)
                bucket["_n"] += 1
                duration_total += float(duration)
                duration_samples += 1
    rows = []
    for bucket in by_tool.values():
        rows.append({
            "tool": bucket["tool"],
            "calls": bucket["calls"],
            "errors": bucket["errors"],
            "avg_ms": round(bucket["_dur"] / bucket["_n"], 1) if bucket["_n"] else 0.0,
        })
    rows.sort(key=lambda item: (item["calls"], item["tool"]), reverse=True)
    return {
        "total_calls": total_calls,
        "error_calls": error_calls,
        "avg_ms": round(duration_total / duration_samples, 1) if duration_samples else 0.0,
        "by_tool": rows[:10],
    }


def _timeline_period(turn, time_range):
    if time_range == "today":
        return f"{turn['hour']:02d}:00"
    if time_range in ("7d", "month"):
        return turn["day"]
    return turn["day"][:7] if turn["day"] else ""


def _timeline_buckets(time_range, turns, now_dt):
    periods = []
    if time_range == "today":
        periods = [f"{hour:02d}:00" for hour in range(24)]
    elif time_range == "7d":
        start = now_dt.date() - timedelta(days=6)
        periods = [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]
    elif time_range == "month":
        start = now_dt.date().replace(day=1)
        days = (now_dt.date() - start).days + 1
        periods = [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)]
    elif time_range == "year":
        periods = [f"{now_dt.year:04d}-{month:02d}" for month in range(1, now_dt.month + 1)]
    else:
        months = sorted({t["day"][:7] for t in turns if t.get("day")})
        if not months:
            return []
        first = months[0]
        try:
            first_dt = datetime.strptime(first + "-01", "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return months
        cursor = first_dt
        end = now_dt.replace(day=1)
        while cursor <= end:
            periods.append(cursor.strftime("%Y-%m"))
            cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
    return periods


def _build_timeline(time_range, turns, now_dt):
    periods = _timeline_buckets(time_range, turns, now_dt)
    buckets = {
        period: {
            "period": period,
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cache_read_tokens": 0,
            "total_tokens": 0,
            "gross_tokens": 0,
            "decode_tok_s": 0.0,
            "cache_hit_rate": 0.0,
            "turns": 0,
            "_gen": 0,
            "_stream": 0,
        }
        for period in periods
    }
    for turn in turns:
        period = _timeline_period(turn, time_range)
        bucket = buckets.get(period)
        if bucket is None:
            bucket = buckets.setdefault(period, {
                "period": period,
                "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0,
                "cache_read_tokens": 0, "total_tokens": 0, "gross_tokens": 0,
                "decode_tok_s": 0.0, "cache_hit_rate": 0.0, "turns": 0,
                "_gen": 0, "_stream": 0,
            })
        bucket["input_tokens"] += turn["input_tokens"]
        bucket["output_tokens"] += turn["output_tokens"]
        bucket["reasoning_tokens"] += turn["reasoning_tokens"]
        bucket["cache_read_tokens"] += turn["cache_read_tokens"]
        bucket["total_tokens"] += turn["total_tokens"]
        bucket["gross_tokens"] += turn["gross_tokens"]
        bucket["turns"] += 1
        if turn["generated_tokens"] > 0 and _VALID_STREAM_MIN_SEC <= turn["stream_sec"] <= _VALID_STREAM_MAX_SEC:
            bucket["_gen"] += turn["generated_tokens"]
            bucket["_stream"] += turn["stream_sec"]
    result = []
    for period in sorted(buckets.keys()):
        bucket = buckets[period]
        bucket["decode_tok_s"] = round(bucket["_gen"] / bucket["_stream"], 2) if bucket["_stream"] else 0.0
        bucket["cache_hit_rate"] = _rate(
            bucket["cache_read_tokens"],
            bucket["input_tokens"] + bucket["cache_read_tokens"],
        )
        bucket.pop("_gen", None)
        bucket.pop("_stream", None)
        result.append(bucket)
    return result


def _build_daily_workers(time_range, turns, now_dt):
    today = now_dt.date()
    if time_range == "today":
        start = today
    elif time_range == "7d":
        start = today - timedelta(days=6)
    elif time_range == "month":
        start = today.replace(day=1)
    elif time_range == "year":
        start = today.replace(month=1, day=1)
    else:
        active_days = sorted({t["day"] for t in turns if t.get("day")})
        start = today
        if active_days:
            try:
                start = datetime.strptime(active_days[0], "%Y-%m-%d").date()
            except ValueError:
                start = today
        if start > today:
            start = today

    buckets = {}
    for turn in turns:
        day = turn["day"]
        if not day:
            continue
        bucket = buckets.setdefault(day, {"date": day, "calls": 0, "turns": 0,
                                          "sessions": set(), "tokens": 0})
        bucket["calls"] += turn.get("tool_count", 0)
        bucket["turns"] += 1
        bucket["sessions"].add(turn["session_id"])
        bucket["tokens"] += turn["total_tokens"]

    result = []
    cursor = start
    while cursor <= today:
        key = cursor.strftime("%Y-%m-%d")
        bucket = buckets.get(key)
        result.append({
            "date": key,
            "calls": bucket["calls"] if bucket else 0,
            "turns": bucket["turns"] if bucket else 0,
            "sessions": len(bucket["sessions"]) if bucket else 0,
            "tokens": bucket["tokens"] if bucket else 0,
        })
        cursor += timedelta(days=1)
    return result


def _event_dict(turn, state):
    meta = _session_meta(state, turn["session_id"])
    cache_denom = turn["input_tokens"] + turn["cache_read_tokens"] + turn["cache_write_tokens"]
    return {
        "id": turn["id"],
        "session_id": turn["session_id"],
        "created_at": turn["created_at"],
        "day": turn["day"],
        "account": turn.get("provider") or meta.get("provider") or SOURCE,
        "model": turn.get("model") or "",
        "provider": turn.get("provider") or "",
        "input_tokens": turn["input_tokens"],
        "output_tokens": turn["output_tokens"],
        "reasoning_tokens": turn["reasoning_tokens"],
        "cache_read_tokens": turn["cache_read_tokens"],
        "cache_write_tokens": turn["cache_write_tokens"],
        "total_tokens": turn["total_tokens"],
        "gross_tokens": turn["gross_tokens"],
        "decode_tok_s": turn["decode_tok_s"],
        "ttft_sec": turn["ttft_sec"],
        "cache_hit_rate": _rate(turn["cache_read_tokens"], cache_denom),
        "finish_reason": turn["finish_reason"],
        "error_name": turn["error_name"],
        "tool_count": turn.get("tool_count", 0),
        "source": SOURCE,
        "_created_ms": turn["created_ms"],
    }


def _strip_internal(event):
    return {key: value for key, value in event.items() if not key.startswith("_")}


# ---------------------------------------------------------------------------
# Public summary API
# ---------------------------------------------------------------------------

def get_opencode_summary(time_range="month", scope="all", model_filter="all",
                         db_path=None, models_path=None):
    time_range = time_range if time_range in _TIME_RANGES else "month"
    scope = scope if scope in _SCOPES else "all"
    db_path = db_path or get_opencode_db_path()
    models_path = models_path or get_opencode_models_cache_path()
    models = _load_models(models_path)
    now_dt = datetime.now(timezone.utc)
    now_ms = int(now_dt.timestamp() * 1000)
    db_key = str(Path(db_path).resolve())
    signature = _db_signature(db_path)
    try:
        models_mtime = os.stat(models_path).st_mtime_ns
    except OSError:
        models_mtime = 0
    cache_key = (db_key, signature, models_mtime, time_range, scope, model_filter)
    _note_signature(db_key, signature)

    with _LOCK:
        cached_summary = _SUMMARY_CACHE.get(cache_key)
        if cached_summary is not None:
            return cached_summary
        state = _ensure_cache(db_path)
        turns = _filter_turns(state, time_range, scope, model_filter, now_dt)

        total_in = sum(t["input_tokens"] for t in turns)
        total_out = sum(t["output_tokens"] for t in turns)
        total_reasoning = sum(t["reasoning_tokens"] for t in turns)
        total_generated = sum(t["generated_tokens"] for t in turns)
        total_cache = sum(t["cache_read_tokens"] for t in turns)
        total_cache_write = sum(t["cache_write_tokens"] for t in turns)
        total_tokens = sum(t["total_tokens"] for t in turns)
        gross_tokens = sum(t["gross_tokens"] for t in turns)

        session_ids = {t["session_id"] for t in turns}
        swarm_sessions = {sid for sid in session_ids if sid in state["swarm_sessions"]}
        active = _active_session_ids(state, turns, now_ms)
        context_total = sum(t["context_size"] for t in turns)
        peak_context = max([t["context_size"] for t in turns] + [0])

        pricing_cache = {}
        api_equiv = 0.0
        cache_saved = 0.0
        actual_cost = 0.0
        for turn in turns:
            key = (turn.get("provider") or "", turn.get("model") or "")
            pricing = pricing_cache.get(key)
            if pricing is None:
                pricing = _model_pricing(key[0], key[1], models)
                pricing_cache[key] = pricing
            turn_api, turn_saved = _turn_cost_equiv(turn, pricing)
            api_equiv += turn_api
            cache_saved += turn_saved
            actual_cost += turn["cost"]

        cache_denom = total_in + total_cache + total_cache_write
        totals = {
            "total_in": total_in,
            "total_out": total_out,
            "total_reasoning": total_reasoning,
            "total_generated": total_generated,
            "total_cache": total_cache,
            "total_cache_write": total_cache_write,
            "total_tokens": total_tokens,
            "gross_tokens": gross_tokens,
            "total_sessions": len(session_ids),
            "total_steps": len(turns),
            "swarm_sessions": len(swarm_sessions),
            "active_workers": len(active),
            "cache_hit_rate": _rate(total_cache, cache_denom),
            "reasoning_pct": _rate(total_reasoning, total_generated),
            "avg_context_per_turn": round(context_total / len(turns)) if turns else 0,
            "avg_context_per_session": round(context_total / len(session_ids)) if session_ids else 0,
            "peak_context_tokens": peak_context,
            "actual_cost_usd": round(actual_cost, 6),
            "api_equiv_usd": round(api_equiv, 4),
            "cache_saved_usd": round(cache_saved, 4),
            "estimated_cost_usd": round(api_equiv, 4),
        }

        speed = _speed_stats(turns, state, models)
        tools = _tool_stats(turns, state)

        error_turns = sum(
            1 for t in turns
            if t.get("error_name") or (t.get("finish_reason") or "").lower() == "error"
        )
        finish_reasons = {}
        for turn in turns:
            reason = turn.get("finish_reason") or "unknown"
            finish_reasons[reason] = finish_reasons.get(reason, 0) + 1
        reliability = {
            "total_turns": len(turns),
            "error_turns": error_turns,
            "error_rate_pct": _rate(error_turns, len(turns)),
            "success_rate_pct": round(100.0 - _rate(error_turns, len(turns)), 2) if turns else 0.0,
            "finish_reasons": finish_reasons,
        }

        hour_cutoff = now_ms - 3_600_000
        last_hour = [t for t in turns if t["created_ms"] >= hour_cutoff]
        tokens_last_hour = sum(t["total_tokens"] for t in last_hour)
        output_last_hour = sum(t["output_tokens"] for t in last_hour)
        gen_sec_last_hour = sum(
            t["stream_sec"] for t in last_hour
            if t["generated_tokens"] > 0 and _VALID_STREAM_MIN_SEC <= t["stream_sec"] <= _VALID_STREAM_MAX_SEC
        )
        hour_gen = sum(
            t["generated_tokens"] for t in last_hour
            if t["generated_tokens"] > 0 and _VALID_STREAM_MIN_SEC <= t["stream_sec"] <= _VALID_STREAM_MAX_SEC
        )
        burn_rate = {
            "tokens_last_hour": tokens_last_hour,
            "tokens_per_min": round(tokens_last_hour / 60.0, 1),
            "tokens_per_sec": round(tokens_last_hour / 3600.0, 2),
            "gen_speed_tok_s": round(hour_gen / gen_sec_last_hour, 2) if gen_sec_last_hour else 0.0,
            "throughput_tok_s": round(tokens_last_hour / 3600.0, 2),
            "output_tokens_last_hour": output_last_hour,
            "gen_sec_last_hour": round(gen_sec_last_hour, 1),
        }

        daily_workers = _build_daily_workers(time_range, turns, now_dt)
        peak_day = None
        peak_turns = 0
        for bucket in daily_workers:
            if bucket["turns"] > peak_turns:
                peak_turns = bucket["turns"]
                peak_day = bucket["date"]
        active_days = sum(1 for bucket in daily_workers if bucket["turns"] > 0)

        timeline = _build_timeline(time_range, turns, now_dt)

        by_model_map = {}
        for turn in turns:
            key = (turn.get("model") or "", turn.get("provider") or "")
            bucket = by_model_map.setdefault(key, {
                "model": key[0],
                "provider": key[1],
                "input_tokens": 0,
                "output_tokens": 0,
                "reasoning_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "total_tokens": 0,
                "gross_tokens": 0,
                "turns": 0,
                "_ttft": [],
                "_gen": 0,
                "_stream": 0,
                "_api": 0.0,
                "_saved": 0.0,
            })
            bucket["input_tokens"] += turn["input_tokens"]
            bucket["output_tokens"] += turn["output_tokens"]
            bucket["reasoning_tokens"] += turn["reasoning_tokens"]
            bucket["cache_read_tokens"] += turn["cache_read_tokens"]
            bucket["cache_write_tokens"] += turn["cache_write_tokens"]
            bucket["total_tokens"] += turn["total_tokens"]
            bucket["gross_tokens"] += turn["gross_tokens"]
            bucket["turns"] += 1
            if turn.get("ttft_valid"):
                bucket["_ttft"].append(turn["ttft_sec"])
            if turn["generated_tokens"] > 0 and _VALID_STREAM_MIN_SEC <= turn["stream_sec"] <= _VALID_STREAM_MAX_SEC:
                bucket["_gen"] += turn["generated_tokens"]
                bucket["_stream"] += turn["stream_sec"]
            pricing = _model_pricing(key[1], key[0], models)
            api, saved = _turn_cost_equiv(turn, pricing)
            bucket["_api"] += api
            bucket["_saved"] += saved

        by_model = []
        for bucket in by_model_map.values():
            cache_denom_model = (
                bucket["input_tokens"] + bucket["cache_read_tokens"]
                + bucket["cache_write_tokens"]
            )
            bucket["cache_hit_rate"] = _rate(bucket["cache_read_tokens"], cache_denom_model)
            bucket["decode_tok_s"] = round(bucket["_gen"] / bucket["_stream"], 2) if bucket["_stream"] else 0.0
            bucket["ttft_avg_sec"] = (
                round(sum(bucket["_ttft"]) / len(bucket["_ttft"]), 3) if bucket["_ttft"] else 0.0
            )
            bucket["reasoning_pct"] = _rate(
                bucket["reasoning_tokens"], bucket["output_tokens"] + bucket["reasoning_tokens"]
            )
            bucket["api_equiv_usd"] = round(bucket["_api"], 4)
            bucket["source"] = SOURCE
            for internal in ("_ttft", "_gen", "_stream", "_api", "_saved"):
                bucket.pop(internal, None)
            by_model.append(bucket)
        by_model.sort(key=lambda item: item["total_tokens"], reverse=True)

        model_names = set()
        for turn in _all_turns(state):
            if turn.get("model"):
                model_names.add(turn["model"])
        for meta in state["sessions"].values():
            if meta.get("model"):
                model_names.add(meta["model"])

        events = []
        for turn in sorted(turns, key=lambda t: t["created_ms"], reverse=True)[:100]:
            events.append(_strip_internal(_event_dict(turn, state)))

        summary = {
            "source": SOURCE,
            "time_range": time_range,
            "scope": scope,
            "model_filter": model_filter,
            "totals": totals,
            "burn_rate": burn_rate,
            "speed": speed,
            "reliability": reliability,
            "tools": tools,
            "daily_workers": daily_workers,
            "daily_peak_day": peak_day,
            "daily_peak_turns": peak_turns,
            "daily_active_days": active_days,
            "timeline": timeline,
            "by_model": by_model,
            "available_models": sorted(m for m in model_names if m),
            "recent_events": events,
            "cache_hit_rate": totals["cache_hit_rate"],
            "avg_context_per_session": totals["avg_context_per_session"],
            "avg_context_per_turn": totals["avg_context_per_turn"],
        }
        _cache_store(_SUMMARY_CACHE, cache_key, summary, cap=_SUMMARY_CACHE_CAP)
    return summary


def get_opencode_heatmap(scope="all", model_filter="all", db_path=None, models_path=None):
    scope = scope if scope in _SCOPES else "all"
    db_path = db_path or get_opencode_db_path()
    models_path = models_path or get_opencode_models_cache_path()
    now_dt = datetime.now(timezone.utc)
    today = now_dt.date()
    start_date = today - timedelta(days=364)
    start_str = start_date.strftime("%Y-%m-%d")
    today_str = today.strftime("%Y-%m-%d")
    db_key = str(Path(db_path).resolve())
    signature = _db_signature(db_path)
    cache_key = (db_key, signature, today_str, scope, model_filter)
    _note_signature(db_key, signature)

    with _LOCK:
        cached = _HEATMAP_CACHE.get(cache_key)
        if cached is not None:
            return cached
        state = _ensure_cache(db_path)
        turns = _filter_turns(state, "all", scope, model_filter, now_dt)

        day_totals = {}
        day_models = {}
        for turn in turns:
            day = turn["day"]
            if not day or len(day) != 10 or day < start_str or day > today_str:
                continue
            bucket = day_totals.setdefault(day, {
                "total_tokens": 0, "gross_tokens": 0, "input_tokens": 0,
                "output_tokens": 0, "reasoning_tokens": 0, "cache_tokens": 0,
                "turns": 0, "_gen": 0, "_stream": 0,
            })
            bucket["total_tokens"] += turn["total_tokens"]
            bucket["gross_tokens"] += turn["gross_tokens"]
            bucket["input_tokens"] += turn["input_tokens"]
            bucket["output_tokens"] += turn["output_tokens"]
            bucket["reasoning_tokens"] += turn["reasoning_tokens"]
            bucket["cache_tokens"] += turn["cache_read_tokens"]
            bucket["turns"] += 1
            if turn["generated_tokens"] > 0 and _VALID_STREAM_MIN_SEC <= turn["stream_sec"] <= _VALID_STREAM_MAX_SEC:
                bucket["_gen"] += turn["generated_tokens"]
                bucket["_stream"] += turn["stream_sec"]
            model = turn.get("model") or "Unknown"
            models_for_day = day_models.setdefault(day, {})
            models_for_day[model] = models_for_day.get(model, 0) + turn["total_tokens"]

        result = []
        for offset in range(365):
            day = (start_date + timedelta(days=offset)).strftime("%Y-%m-%d")
            bucket = day_totals.get(day)
            top_model = "None"
            if day in day_models and day_models[day]:
                top_model = max(day_models[day].items(), key=lambda kv: kv[1])[0]
            if bucket:
                decode = round(bucket["_gen"] / bucket["_stream"], 2) if bucket["_stream"] else 0.0
                cache_rate = _rate(bucket["cache_tokens"], bucket["input_tokens"] + bucket["cache_tokens"])
                result.append({
                    "date": day,
                    "total_tokens": bucket["total_tokens"],
                    "gross_tokens": bucket["gross_tokens"],
                    "input_tokens": bucket["input_tokens"],
                    "output_tokens": bucket["output_tokens"],
                    "reasoning_tokens": bucket["reasoning_tokens"],
                    "cache_tokens": bucket["cache_tokens"],
                    "turns": bucket["turns"],
                    "top_model": top_model,
                    "cache_hit_rate": cache_rate,
                    "decode_tok_s": decode,
                })
            else:
                result.append({
                    "date": day,
                    "total_tokens": 0,
                    "gross_tokens": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "reasoning_tokens": 0,
                    "cache_tokens": 0,
                    "turns": 0,
                    "top_model": "None",
                    "cache_hit_rate": 0.0,
                    "decode_tok_s": 0.0,
                })
        _cache_store(_HEATMAP_CACHE, cache_key, result)
    return result


def get_opencode_hourly(time_range="month", scope="all", model_filter="all",
                        db_path=None, models_path=None):
    time_range = time_range if time_range in _TIME_RANGES else "month"
    scope = scope if scope in _SCOPES else "all"
    db_path = db_path or get_opencode_db_path()
    now_dt = datetime.now(timezone.utc)
    db_key = str(Path(db_path).resolve())
    signature = _db_signature(db_path)
    cache_key = (db_key, signature, now_dt.strftime("%Y-%m-%d"), time_range, scope, model_filter)
    _note_signature(db_key, signature)

    with _LOCK:
        cached = _HOURLY_CACHE.get(cache_key)
        if cached is not None:
            return cached
        state = _ensure_cache(db_path)
        turns = _filter_turns(state, time_range, scope, model_filter, now_dt)
        buckets = {
            hour: {"hour": hour, "total_tokens": 0, "gross_tokens": 0, "turns": 0,
                   "_models": {}}
            for hour in range(24)
        }
        for turn in turns:
            bucket = buckets[turn["hour"]]
            bucket["total_tokens"] += turn["total_tokens"]
            bucket["gross_tokens"] += turn["gross_tokens"]
            bucket["turns"] += 1
            model = turn.get("model") or "None"
            bucket["_models"][model] = bucket["_models"].get(model, 0) + turn["total_tokens"]
        result = []
        for hour in range(24):
            bucket = buckets[hour]
            primary = "None"
            if bucket["_models"]:
                primary = max(bucket["_models"].items(), key=lambda kv: kv[1])[0]
            result.append({
                "hour": hour,
                "total_tokens": bucket["total_tokens"],
                "gross_tokens": bucket["gross_tokens"],
                "turns": bucket["turns"],
                "primary_model": primary,
            })
        _cache_store(_HOURLY_CACHE, cache_key, result)
    return result


def get_opencode_sessions(limit=50, scope="all", include_subagents=True,
                          db_path=None, models_path=None):
    scope = scope if scope in _SCOPES else "all"
    db_path = db_path or get_opencode_db_path()
    models_path = models_path or get_opencode_models_cache_path()
    models = _load_models(models_path)
    now_ms = int(time.time() * 1000)
    db_key = str(Path(db_path).resolve())
    signature = _db_signature(db_path)
    try:
        models_mtime = os.stat(models_path).st_mtime_ns
    except OSError:
        models_mtime = 0
    cache_key = (db_key, signature, models_mtime, scope, bool(include_subagents), int(now_ms // 15000))
    _note_signature(db_key, signature)

    with _LOCK:
        cached = _SESSIONS_CACHE.get(cache_key)
        if cached is not None:
            return cached[:max(0, int(limit))]
        state = _ensure_cache(db_path)
        turns = _all_turns(state)
        if scope != "all":
            turns = _filter_turns(state, "all", scope, "all", datetime.now(timezone.utc))

        grouped = {}
        for turn in turns:
            grouped.setdefault(turn["session_id"], []).append(turn)

        all_ids = set(state["sessions"].keys()) | set(grouped.keys())
        sessions = []
        for sid in all_ids:
            meta = _session_meta(state, sid)
            is_subagent = bool(meta.get("parent_id"))
            is_swarm = sid in state["swarm_sessions"]
            if scope == "swarm" and not is_swarm:
                continue
            if scope == "opencode-go":
                provider_ok = meta.get("provider") == "opencode-go" or any(
                    t.get("provider") == "opencode-go" for t in grouped.get(sid, [])
                )
                if not provider_ok:
                    continue
            if not include_subagents and is_subagent:
                continue

            session_turns = sorted(grouped.get(sid, []), key=lambda t: t["created_ms"])
            total_in = sum(t["input_tokens"] for t in session_turns)
            total_out = sum(t["output_tokens"] for t in session_turns)
            total_reasoning = sum(t["reasoning_tokens"] for t in session_turns)
            total_cache = sum(t["cache_read_tokens"] for t in session_turns)
            total_cache_write = sum(t["cache_write_tokens"] for t in session_turns)
            total_tokens = sum(t["total_tokens"] for t in session_turns)
            gross_tokens = sum(t["gross_tokens"] for t in session_turns)
            context_total = sum(t["context_size"] for t in session_turns)
            max_context = max([t["context_size"] for t in session_turns] + [0])

            gen_sum = 0
            stream_sum = 0
            ttft_values = []
            model_tokens = {}
            actual_cost = 0.0
            api_equiv = 0.0
            tool_calls = 0
            error_count = 0
            compactions = 0
            for turn in session_turns:
                if turn["generated_tokens"] > 0 and _VALID_STREAM_MIN_SEC <= turn["stream_sec"] <= _VALID_STREAM_MAX_SEC:
                    gen_sum += turn["generated_tokens"]
                    stream_sum += turn["stream_sec"]
                if turn.get("ttft_valid"):
                    ttft_values.append(turn["ttft_sec"])
                model_tokens[turn.get("model") or ""] = (
                    model_tokens.get(turn.get("model") or "", 0) + turn["total_tokens"]
                )
                actual_cost += turn["cost"]
                pricing = _model_pricing(turn.get("provider"), turn.get("model"), models)
                api, _saved = _turn_cost_equiv(turn, pricing)
                api_equiv += api
                tool_calls += turn.get("tool_count", 0)
                if turn.get("error_name") or (turn.get("finish_reason") or "").lower() == "error":
                    error_count += 1
                if turn.get("is_compaction"):
                    compactions += 1

            primary_model = meta.get("model") or ""
            if model_tokens:
                primary_model = max(model_tokens.items(), key=lambda kv: kv[1])[0] or primary_model
            provider = meta.get("provider") or (session_turns[0].get("provider") if session_turns else "")
            pricing = _model_pricing(provider, primary_model, models)
            cache_denom = total_in + total_cache + total_cache_write
            active = _is_session_active(state, sid, now_ms)
            idle_outcome = (meta.get("idle_outcome") or "").lower()
            last_turn_error = bool(
                error_count and session_turns and (
                    session_turns[-1].get("error_name")
                    or (session_turns[-1].get("finish_reason") or "").lower() == "error"
                )
            )
            if active:
                status = "active"
            elif idle_outcome == "failed" or last_turn_error:
                status = "error"
            elif idle_outcome == "succeeded":
                status = "succeeded"
            elif meta.get("time_archived") and session_turns:
                status = "completed"
            elif meta.get("time_archived"):
                status = "archived"
            else:
                status = "idle"

            last_ms = session_turns[-1]["created_ms"] if session_turns else _to_int(meta.get("time_updated"), 0)
            first_ms = session_turns[0]["created_ms"] if session_turns else _to_int(meta.get("time_created"), 0)
            directory = meta.get("directory") or ""
            project_name = os.path.basename(directory.rstrip("/\\")) if directory else (
                (meta.get("project_id") or "")[:12]
            )

            sessions.append({
                "session_id": sid,
                "source": SOURCE,
                "schema_version": meta.get("schema") or (session_turns[0]["schema"] if session_turns else ""),
                "title": meta.get("title") or f"Session ({sid[:8]})",
                "directory": directory,
                "project_name": project_name,
                "account": provider or SOURCE,
                "provider": provider,
                "model": primary_model,
                "total_turns": len(session_turns),
                "total_tokens": total_tokens,
                "gross_tokens": gross_tokens,
                "input_tokens": total_in,
                "output_tokens": total_out,
                "reasoning_tokens": total_reasoning,
                "cache_tokens": total_cache,
                "cache_write_tokens": total_cache_write,
                "cache_hit_rate": _rate(total_cache, cache_denom),
                "avg_context_tokens": round(context_total / len(session_turns)) if session_turns else 0,
                "max_context_tokens": max_context,
                "context_limit": pricing["context_limit"],
                "decode_tok_s": round(gen_sum / stream_sum, 2) if stream_sum else 0.0,
                "ttft_avg_sec": round(sum(ttft_values) / len(ttft_values), 3) if ttft_values else 0.0,
                "tool_calls": tool_calls,
                "error_count": error_count,
                "status": status,
                "is_swarm": is_swarm,
                "is_subagent": is_subagent,
                "agent_name": meta.get("agent") or "",
                "parent_id": meta.get("parent_id") or "",
                "compactions": compactions,
                "api_equiv_usd": round(api_equiv, 4),
                "actual_cost_usd": round(actual_cost, 6),
                "first_turn": _ms_to_iso(first_ms),
                "last_turn": _ms_to_iso(last_ms),
                "_last_ms": last_ms,
            })

        sessions.sort(key=lambda item: item["_last_ms"], reverse=True)
        for session in sessions:
            session.pop("_last_ms", None)
        _cache_store(_SESSIONS_CACHE, cache_key, sessions)
    return sessions[:max(0, int(limit))]


def get_opencode_session_turns(session_id, limit=150, db_path=None, models_path=None):
    if not session_id:
        return []
    db_path = db_path or get_opencode_db_path()
    models_path = models_path or get_opencode_models_cache_path()
    models = _load_models(models_path)

    with _LOCK:
        state = _ensure_cache(db_path)
        turn_list = [
            t for t in _all_turns(state) if t["session_id"] == session_id
        ]
        turn_list.sort(key=lambda t: (t["created_ms"], t["id"]))
        result = []
        for index, turn in enumerate(turn_list[:max(0, int(limit))]):
            pricing = _model_pricing(turn.get("provider"), turn.get("model"), models)
            result.append({
                "id": turn["id"],
                "session_id": session_id,
                "source": SOURCE,
                "step_index": index,
                "created_at": turn["created_at"],
                "day": turn["day"],
                "hour": turn["hour"],
                "account": turn.get("provider") or SOURCE,
                "provider": turn.get("provider") or "",
                "model": turn.get("model") or "",
                "input_tokens": turn["input_tokens"],
                "output_tokens": turn["output_tokens"],
                "reasoning_tokens": turn["reasoning_tokens"],
                "generated_tokens": turn["generated_tokens"],
                "cache_read_tokens": turn["cache_read_tokens"],
                "cache_write_tokens": turn["cache_write_tokens"],
                "total_tokens": turn["total_tokens"],
                "gross_tokens": turn["gross_tokens"],
                "context_size": turn["context_size"],
                "context_limit": pricing["context_limit"],
                "ttft_sec": turn["ttft_sec"],
                "stream_sec": turn["stream_sec"],
                "total_duration_sec": turn["total_duration_sec"],
                "decode_tok_s": turn["decode_tok_s"],
                "finish_reason": turn["finish_reason"],
                "error_name": turn["error_name"],
                "error_message": turn["error_message"],
                "is_compaction": turn.get("is_compaction", False),
                "tools": [
                    _tool_view(tool, with_name=True)
                    for tool in (turn.get("tools") or [])
                ],
            })
    return result


def get_opencode_export_events(time_range="month", scope="all", model_filter="all",
                               db_path=None, models_path=None):
    time_range = time_range if time_range in _TIME_RANGES else "month"
    scope = scope if scope in _SCOPES else "all"
    db_path = db_path or get_opencode_db_path()
    now_dt = datetime.now(timezone.utc)

    with _LOCK:
        state = _ensure_cache(db_path)
        turns = _filter_turns(state, time_range, scope, model_filter, now_dt)
        result = []
        for turn in sorted(turns, key=lambda t: t["created_ms"]):
            event = _strip_internal(_event_dict(turn, state))
            event["generated_tokens"] = turn["generated_tokens"]
            event["cache_write_tokens"] = turn["cache_write_tokens"]
            event["context_size"] = turn["context_size"]
            event["agent"] = turn.get("agent") or ""
            event["status"] = "error" if event["error_name"] else "ok"
            event["tools"] = [
                _tool_view(tool)
                for tool in (turn.get("tools") or [])
            ]
            result.append(event)
    return result


# ---------------------------------------------------------------------------
# Combined Antigravity + OpenCode merge helpers
# ---------------------------------------------------------------------------

def _as_int(value, default=0):
    return _to_int(value, default)


def _as_float(value, default=0.0):
    return _to_float(value, default)


def _ag_total(summary, key, default=0):
    totals = summary.get("totals") if isinstance(summary, dict) else {}
    return (totals or {}).get(key, default) if isinstance(totals, dict) else default


def merge_combined_summary(ag_summary, oc_summary):
    """Merge Antigravity's token_tracker summary with an OpenCode summary."""
    ag_summary = ag_summary or {}
    oc_summary = oc_summary or {}
    ag_totals = ag_summary.get("totals") or {}
    oc_totals = oc_summary.get("totals") or {}
    ag_burn = ag_summary.get("burn_rate") or {}
    oc_burn = oc_summary.get("burn_rate") or {}
    oc_speed = oc_summary.get("speed") or {}

    ag_in = _as_int(ag_totals.get("total_in"), 0)
    ag_out = _as_int(ag_totals.get("total_out"), 0)
    ag_cache = _as_int(ag_totals.get("total_cache"), 0)
    ag_total = _as_int(ag_totals.get("total_tokens"), ag_in + ag_out)
    ag_sessions = _as_int(ag_totals.get("total_sessions"), 0)
    ag_steps = _as_int(ag_totals.get("total_steps"), 0)
    ag_cache_rate = _as_float(ag_totals.get("cache_hit_rate", ag_summary.get("cache_hit_rate")), 0.0)
    ag_peak = _as_int(ag_totals.get("peak_context_tokens"), 0)
    ag_actual = _as_float(ag_totals.get("actual_cost_usd"), 0.0)
    ag_estimated = _as_float(ag_summary.get("estimated_cost_usd", ag_totals.get("estimated_cost_usd")), 0.0)
    ag_saved = _as_float(
        (ag_summary.get("cost_equivalency") or {}).get("cache_savings_usd"), 0.0
    )

    oc_in = _as_int(oc_totals.get("total_in"), 0)
    oc_out = _as_int(oc_totals.get("total_out"), 0)
    oc_reasoning = _as_int(oc_totals.get("total_reasoning"), 0)
    oc_generated = _as_int(oc_totals.get("total_generated"), oc_out + oc_reasoning)
    oc_cache = _as_int(oc_totals.get("total_cache"), 0)
    oc_cache_write = _as_int(oc_totals.get("total_cache_write"), 0)
    oc_total = _as_int(oc_totals.get("total_tokens"), oc_in + oc_cache_write + oc_generated)
    oc_gross = _as_int(oc_totals.get("gross_tokens"), oc_total + oc_cache)
    oc_sessions = _as_int(oc_totals.get("total_sessions"), 0)
    oc_steps = _as_int(oc_totals.get("total_steps"), 0)
    oc_actual = _as_float(oc_totals.get("actual_cost_usd"), 0.0)
    oc_api = _as_float(oc_totals.get("api_equiv_usd"), 0.0)
    oc_saved = _as_float(oc_totals.get("cache_saved_usd"), 0.0)
    oc_estimated = _as_float(oc_totals.get("estimated_cost_usd", oc_api), oc_api)
    oc_peak = _as_int(oc_totals.get("peak_context_tokens"), 0)

    combined_in = ag_in + oc_in
    combined_out = ag_out + oc_out
    combined_reasoning = oc_reasoning
    combined_generated = ag_out + oc_generated
    combined_cache = ag_cache + oc_cache
    combined_cache_write = oc_cache_write
    combined_total = ag_total + oc_total
    combined_gross = (ag_total + ag_cache) + oc_gross
    combined_sessions = ag_sessions + oc_sessions
    combined_steps = ag_steps + oc_steps
    combined_cache_denom = combined_in + combined_cache + combined_cache_write

    ag_context_total = _as_int(ag_totals.get("avg_context_per_turn"), 0) * ag_steps
    oc_context_total = _as_int(oc_totals.get("avg_context_per_turn"), 0) * oc_steps
    combined_context_total = ag_context_total + oc_context_total

    totals = {
        "total_in": combined_in,
        "total_out": combined_out,
        "total_reasoning": combined_reasoning,
        "total_generated": combined_generated,
        "total_cache": combined_cache,
        "total_cache_write": combined_cache_write,
        "total_tokens": combined_total,
        "gross_tokens": combined_gross,
        "total_sessions": combined_sessions,
        "total_steps": combined_steps,
        "swarm_sessions": _as_int(oc_totals.get("swarm_sessions"), 0),
        "active_workers": _as_int(oc_totals.get("active_workers"), 0),
        "cache_hit_rate": _rate(combined_cache, combined_cache_denom),
        "reasoning_pct": _rate(combined_reasoning, combined_generated),
        "avg_context_per_turn": round(combined_context_total / combined_steps) if combined_steps else 0,
        "avg_context_per_session": round(combined_context_total / combined_sessions) if combined_sessions else 0,
        "peak_context_tokens": max(ag_peak, oc_peak),
        "actual_cost_usd": round(ag_actual + oc_actual, 6),
        "api_equiv_usd": round(ag_estimated + oc_api, 4),
        "cache_saved_usd": round(ag_saved + oc_saved, 4),
        "estimated_cost_usd": round(ag_estimated + oc_estimated, 4),
        "ag_tokens": ag_total,
        "oc_tokens": oc_total,
        "ag_turns": ag_steps,
        "oc_turns": oc_steps,
        "ag_sessions": ag_sessions,
        "oc_sessions": oc_sessions,
    }

    ag_out_hour = _as_int(ag_burn.get("output_tokens_last_hour"), 0)
    oc_out_hour = _as_int(oc_burn.get("output_tokens_last_hour"), 0)
    ag_gen_sec = _as_float(ag_burn.get("gen_sec_last_hour"), 0.0)
    oc_gen_sec = _as_float(oc_burn.get("gen_sec_last_hour"), 0.0)
    tokens_last_hour = _as_int(ag_burn.get("tokens_last_hour"), 0) + _as_int(oc_burn.get("tokens_last_hour"), 0)
    gen_sec_last_hour = ag_gen_sec + oc_gen_sec
    gen_speed = (
        round((ag_out_hour + oc_out_hour) / gen_sec_last_hour, 2)
        if gen_sec_last_hour > 0 else 0.0
    )
    burn_rate = {
        "tokens_last_hour": tokens_last_hour,
        "tokens_per_min": round(tokens_last_hour / 60.0, 1),
        "tokens_per_sec": round(tokens_last_hour / 3600.0, 2),
        "gen_speed_tok_s": gen_speed,
        "throughput_tok_s": round(tokens_last_hour / 3600.0, 2),
        "output_tokens_last_hour": ag_out_hour + oc_out_hour,
        "gen_sec_last_hour": round(gen_sec_last_hour, 1),
    }

    timeline_map = {}

    def _timeline_bucket(period):
        return timeline_map.setdefault(period, {
            "period": period,
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cache_read_tokens": 0,
            "total_tokens": 0,
            "gross_tokens": 0,
            "decode_tok_s": 0.0,
            "cache_hit_rate": 0.0,
            "turns": 0,
            "_decode_weight": 0.0,
            "_decode_turns": 0,
        })

    for source_summary in (ag_summary, oc_summary):
        for entry in source_summary.get("timeline") or []:
            if not isinstance(entry, dict):
                continue
            period = entry.get("period")
            if period is None:
                continue
            bucket = _timeline_bucket(period)
            bucket["input_tokens"] += _as_int(entry.get("input_tokens"), 0)
            bucket["output_tokens"] += _as_int(entry.get("output_tokens"), 0)
            bucket["reasoning_tokens"] += _as_int(entry.get("reasoning_tokens"), 0)
            bucket["cache_read_tokens"] += _as_int(entry.get("cache_read_tokens"), 0)
            bucket["total_tokens"] += _as_int(entry.get("total_tokens"), 0)
            bucket["gross_tokens"] += _as_int(entry.get("gross_tokens"), 0)
            entry_turns = _as_int(entry.get("turns"), 0)
            bucket["turns"] += entry_turns
            decode = _as_float(entry.get("decode_tok_s"), 0.0)
            if decode > 0:
                weight = entry_turns if entry_turns > 0 else 1
                bucket["_decode_weight"] += decode * weight
                bucket["_decode_turns"] += weight

    timeline = []
    for period in sorted(timeline_map.keys()):
        bucket = timeline_map[period]
        bucket["decode_tok_s"] = (
            round(bucket["_decode_weight"] / bucket["_decode_turns"], 2)
            if bucket["_decode_turns"] else 0.0
        )
        bucket["cache_hit_rate"] = _rate(
            bucket["cache_read_tokens"],
            bucket["input_tokens"] + bucket["cache_read_tokens"],
        )
        bucket.pop("_decode_weight", None)
        bucket.pop("_decode_turns", None)
        timeline.append(bucket)

    by_model = []
    for source_name, source_summary in (("antigravity", ag_summary), ("opencode", oc_summary)):
        for entry in source_summary.get("by_model") or []:
            if not isinstance(entry, dict):
                continue
            row = dict(entry)
            row["source"] = source_name
            by_model.append(row)
    by_model.sort(key=lambda item: _as_int(item.get("total_tokens"), 0), reverse=True)

    recent_events = []
    for source_name, source_summary in (("antigravity", ag_summary), ("opencode", oc_summary)):
        for entry in source_summary.get("recent_events") or []:
            if not isinstance(entry, dict):
                continue
            row = dict(entry)
            row["source"] = source_name
            recent_events.append(row)
    recent_events.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)

    ag_tokens_for_split = ag_total
    oc_tokens_for_split = oc_total
    split_denom = ag_tokens_for_split + oc_tokens_for_split
    ag_share = round((ag_tokens_for_split / split_denom) * 100.0, 2) if split_denom else 0.0
    oc_share = round(100.0 - ag_share, 2) if split_denom else 0.0
    ag_speed = ag_summary.get("ag_speed") if isinstance(ag_summary.get("ag_speed"), dict) else None
    ag_tok_s_val = _as_float(ag_speed.get("decode_tok_s"), 0.0) if ag_speed else _as_float(ag_burn.get("gen_speed_tok_s"), 0.0)
    offload_split = {
        "ag_tokens": ag_tokens_for_split,
        "oc_tokens": oc_tokens_for_split,
        "ag_share_pct": ag_share,
        "oc_share_pct": oc_share,
        "ag_turns": ag_steps,
        "oc_turns": oc_steps,
        "ag_sessions": ag_sessions,
        "oc_sessions": oc_sessions,
        "ag_cache_rate": ag_cache_rate,
        "oc_cache_rate": _as_float(oc_totals.get("cache_hit_rate"), 0.0),
        "ag_tok_s": ag_tok_s_val,
        "oc_tok_s": _as_float(oc_speed.get("decode_tok_s"), 0.0),
        "oc_ttft_p50_sec": _as_float(oc_speed.get("ttft_p50_sec"), 0.0),
        "oc_reasoning_tokens": oc_reasoning,
        "oc_api_equiv_usd": round(oc_api, 4),
    }

    available_models = []
    for entry in by_model:
        model = entry.get("model")
        if model and model not in available_models:
            available_models.append(model)

    result = {
        "source": "combined",
        "time_range": oc_summary.get("time_range", ag_summary.get("time_range", "month")),
        "scope": oc_summary.get("scope", "all"),
        "model_filter": oc_summary.get("model_filter", "all"),
        "totals": totals,
        "opencode_totals": oc_totals,
        "burn_rate": burn_rate,
        "ag_speed": ag_speed,
        "speed": oc_speed,
        "reliability": oc_summary.get("reliability") or {},
        "tools": oc_summary.get("tools") or {},
        "daily_workers": oc_summary.get("daily_workers") or [],
        "daily_peak_day": oc_summary.get("daily_peak_day"),
        "daily_peak_turns": oc_summary.get("daily_peak_turns", 0),
        "daily_active_days": oc_summary.get("daily_active_days", 0),
        "timeline": timeline,
        "by_model": by_model,
        "available_models": available_models,
        "recent_events": recent_events[:100],
        "cache_hit_rate": totals["cache_hit_rate"],
        "avg_context_per_session": totals["avg_context_per_session"],
        "avg_context_per_turn": totals["avg_context_per_turn"],
        "offload_split": offload_split,
    }
    return result


def merge_combined_heatmap(ag_hm, oc_hm):
    """Merge 365-day heatmaps from Antigravity and OpenCode."""
    ag_map = {entry.get("date"): entry for entry in (ag_hm or []) if isinstance(entry, dict)}
    oc_map = {entry.get("date"): entry for entry in (oc_hm or []) if isinstance(entry, dict)}
    dates = sorted(set(ag_map.keys()) | set(oc_map.keys()))
    result = []
    for date in dates:
        if not date:
            continue
        ag = ag_map.get(date) or {}
        oc = oc_map.get(date) or {}
        ag_total = _as_int(ag.get("total_tokens"), 0)
        oc_total = _as_int(oc.get("total_tokens"), 0)
        total = ag_total + oc_total
        input_tokens = _as_int(ag.get("input_tokens"), 0) + _as_int(oc.get("input_tokens"), 0)
        cache_tokens = _as_int(ag.get("cache_tokens"), 0) + _as_int(oc.get("cache_tokens"), 0)
        ag_turns = _as_int(ag.get("turns"), 0)
        oc_turns = _as_int(oc.get("turns"), 0)
        turns = ag_turns + oc_turns
        ag_decode = _as_float(ag.get("decode_tok_s"), 0.0)
        oc_decode = _as_float(oc.get("decode_tok_s"), 0.0)
        decode = 0.0
        if turns:
            decode = round((ag_decode * ag_turns + oc_decode * oc_turns) / turns, 2)
        top_model = "None"
        if ag_total >= oc_total and ag.get("top_model"):
            top_model = ag.get("top_model")
        elif oc.get("top_model"):
            top_model = oc.get("top_model")
        result.append({
            "date": date,
            "total_tokens": total,
            "gross_tokens": _as_int(ag.get("gross_tokens"), ag_total + cache_tokens)
            + _as_int(oc.get("gross_tokens"), oc_total + _as_int(oc.get("cache_tokens"), 0)),
            "input_tokens": input_tokens,
            "output_tokens": _as_int(ag.get("output_tokens"), 0) + _as_int(oc.get("output_tokens"), 0),
            "reasoning_tokens": _as_int(ag.get("reasoning_tokens"), 0)
            + _as_int(oc.get("reasoning_tokens"), 0),
            "cache_tokens": cache_tokens,
            "turns": turns,
            "top_model": top_model,
            "cache_hit_rate": _rate(cache_tokens, input_tokens + cache_tokens),
            "decode_tok_s": decode,
        })
    return result


def merge_combined_hourly(ag_hr, oc_hr):
    """Merge 24-hour productivity buckets from Antigravity and OpenCode."""
    ag_map = {entry.get("hour"): entry for entry in (ag_hr or []) if isinstance(entry, dict)}
    oc_map = {entry.get("hour"): entry for entry in (oc_hr or []) if isinstance(entry, dict)}
    hours = sorted(set(ag_map.keys()) | set(oc_map.keys()))
    if not hours:
        hours = list(range(24))
    result = []
    for hour in hours:
        ag = ag_map.get(hour) or {}
        oc = oc_map.get(hour) or {}
        ag_total = _as_int(ag.get("total_tokens"), 0)
        oc_total = _as_int(oc.get("total_tokens"), 0)
        primary = "None"
        if ag_total >= oc_total and ag.get("primary_model"):
            primary = ag.get("primary_model")
        elif oc.get("primary_model"):
            primary = oc.get("primary_model")
        result.append({
            "hour": hour,
            "total_tokens": ag_total + oc_total,
            "gross_tokens": _as_int(ag.get("gross_tokens"), ag_total)
            + _as_int(oc.get("gross_tokens"), oc_total),
            "turns": _as_int(ag.get("turns"), 0) + _as_int(oc.get("turns"), 0),
            "primary_model": primary,
        })
    return result


# ---------------------------------------------------------------------------
# OpenCode Go live quota / usage
# ---------------------------------------------------------------------------

def _credential_token(parsed):
    """Extract a bearer token from a credential blob (first match wins)."""
    if not isinstance(parsed, dict):
        return ""
    for key in ("access", "access_token", "key", "apiKey", "token"):
        value = parsed.get(key)
        if not isinstance(value, str):
            continue
        token = value.strip()
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        if token:
            return token
    return ""


def _credential_meta(parsed, label=""):
    """Pull non-secret account metadata out of a credential blob."""
    parsed = parsed if isinstance(parsed, dict) else {}
    metadata = parsed.get("metadata") if isinstance(parsed.get("metadata"), dict) else {}
    email = str(metadata.get("email") or parsed.get("email") or "")
    org_name = str(
        metadata.get("orgName")
        or metadata.get("org_name")
        or label
        or parsed.get("orgName")
        or ""
    )
    org_id = str(
        metadata.get("orgID")
        or metadata.get("orgId")
        or metadata.get("org_id")
        or parsed.get("orgID")
        or parsed.get("orgId")
        or ""
    )
    server = str(
        metadata.get("server")
        or parsed.get("server")
        or OPENCODE_GO_CONSOLE_URL
    )
    return {
        "expires_ms": _to_int(parsed.get("expires"), 0),
        "email": email,
        "org_name": org_name,
        "org_id": org_id,
        "server": server or OPENCODE_GO_CONSOLE_URL,
    }


def _empty_credential():
    return {
        "token": "",
        "expires_ms": 0,
        "email": "",
        "org_name": "",
        "org_id": "",
        "server": OPENCODE_GO_CONSOLE_URL,
        "source": "",
    }


def _credential_from_db(db_path):
    """Read the OpenCode v2 ``credential`` table, strictly read-only."""
    if not db_path or not os.path.exists(db_path):
        return {}
    conn = None
    rows = []
    try:
        conn = _connect_ro(db_path)
        found = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='credential'"
        ).fetchone()
        if found:
            rows = conn.execute(
                "SELECT integration_id, label, value, active, time_updated FROM credential "
                "WHERE integration_id IN ('opencode', 'opencode-go') "
                "ORDER BY COALESCE(active, 0) DESC, COALESCE(time_updated, 0) DESC"
            ).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    for row in rows:
        parsed = _json_obj(row["value"])
        token = _credential_token(parsed)
        if not token:
            continue
        result = _credential_meta(parsed, row["label"] or "")
        result["token"] = token
        result["source"] = "db"
        return result
    return {}


def _credential_from_auth_file(auth_path):
    """Fallback credential reader for OpenCode v1 installations."""
    if not auth_path or not os.path.exists(auth_path):
        return {}
    try:
        with open(auth_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    for name in ("opencode-go", "opencode"):
        entry = data.get(name)
        if not isinstance(entry, dict):
            continue
        token = _credential_token(entry)
        if not token:
            continue
        result = _credential_meta(entry, "")
        result["token"] = token
        result["source"] = "auth.json"
        return result
    return {}


def _read_opencode_go_credential(db_path=None, auth_path=None):
    """Locate the OpenCode Go credential without writing anything to disk.

    The raw token lives only in the returned mapping so the caller can build an
    Authorization header; it is never logged, persisted, or copied into any
    public usage payload.
    """
    db_path = db_path or get_opencode_db_path()
    auth_path = auth_path or get_opencode_auth_path()
    credential = _credential_from_db(db_path) or _credential_from_auth_file(auth_path)
    if not credential:
        return _empty_credential()
    merged = _empty_credential()
    merged.update(credential)
    return merged


def _parse_reset_datetime(raw):
    """Parse an ISO-8601 reset timestamp (``Z`` suffix tolerated)."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        ms = _to_int(raw, 0)
        if ms <= 0:
            return None
        try:
            return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _format_reset_delta(delta_sec):
    if delta_sec <= 0:
        return "Ready"
    if delta_sec < 3600:
        return f"{max(1, int(delta_sec // 60))}m"
    if delta_sec < 86400:
        hours = int(delta_sec // 3600)
        minutes = int((delta_sec % 3600) // 60)
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    days = int(delta_sec // 86400)
    hours = int((delta_sec % 86400) // 3600)
    if delta_sec < 7 * 86400:
        return f"{days}d {hours}h" if hours else f"{days}d"
    return f"{days}d"


def _format_reset_local(local_dt, kind, now_local):
    if kind == "rolling":
        clock = local_dt.strftime("%I:%M %p").lstrip("0")
        prefix = "Tomorrow " if local_dt.date() > now_local.date() else ""
        return prefix + clock
    if kind == "weekly":
        return f"{local_dt.strftime('%a, %b')} {local_dt.day}"
    if kind == "monthly":
        return f"{local_dt.strftime('%b')} {local_dt.day}, {local_dt.year}"
    return ""


def _format_usage_window(win, kind, now_dt=None):
    """Normalize one usage window into display-friendly fields."""
    win = win if isinstance(win, dict) else {}
    percent_raw = win.get("percent")
    if percent_raw is None:
        percent_raw = win.get("usagePercent")
    percent_used = round(min(100.0, max(0.0, _to_float(percent_raw, 0.0))), 1)
    percent_remaining = round(max(0.0, 100.0 - percent_used), 1)
    status = str(win.get("status") or "ok")

    now_dt = now_dt or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    reset_local = ""
    reset_delta = ""
    resets_at = ""
    resets_dt = _parse_reset_datetime(win.get("resetsAt") or win.get("resets_at"))
    if resets_dt is not None:
        local_dt = resets_dt.astimezone()
        now_local = now_dt.astimezone()
        reset_delta = _format_reset_delta((resets_dt - now_dt).total_seconds())
        reset_local = _format_reset_local(local_dt, kind, now_local)
        resets_at = resets_dt.isoformat()

    return {
        "kind": kind,
        "percent_used": percent_used,
        "percent_remaining": percent_remaining,
        "status": status,
        "resets_at": resets_at,
        "reset_delta": reset_delta,
        "reset_local": reset_local,
    }


def _subtract_one_month(dt):
    """Subtract one calendar month, clamping the day to the target month."""
    month = dt.month - 1
    year = dt.year
    if month < 1:
        month = 12
        year -= 1
    last_day = calendar.monthrange(year, month)[1]
    day = min(dt.day, last_day)
    return dt.replace(year=year, month=month, day=day)


def _build_monthly_pace(monthly_window, db_path=None, models_path=None, now_dt=None):
    """Build a monthly usage/pace series aligned to the live billing cycle.

    The cumulative curve is anchored to the live ``percent_used`` reported by
    the OpenCode Go usage endpoint; local per-day turns from ``opencode.db``
    only decide *how* that total is distributed across the cycle.  The database
    is opened strictly read-only and any failure degrades to a baseline series.
    """
    if not isinstance(monthly_window, dict) or not monthly_window.get("resets_at"):
        return None
    cycle_end = _parse_reset_datetime(monthly_window.get("resets_at"))
    if cycle_end is None:
        return None

    now_dt = now_dt or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    cycle_start = _subtract_one_month(cycle_end)
    if cycle_start >= cycle_end:
        cycle_start = cycle_end - timedelta(days=30)

    local_tz = now_dt.astimezone().tzinfo
    start_local = cycle_start.astimezone(local_tz)
    end_local = cycle_end.astimezone(local_tz)
    now_local = now_dt.astimezone(local_tz)
    start_date = start_local.date()
    end_date = end_local.date()
    today_date = min(max(now_local.date(), start_date), end_date)

    total_days = max(1, (end_date - start_date).days)
    total_sec = max(1.0, (cycle_end - cycle_start).total_seconds())
    elapsed_sec = max(0.0, min(total_sec, (now_dt - cycle_start).total_seconds()))

    percent_used = round(
        max(0.0, _to_float(monthly_window.get("percent_used"), 0.0)), 1
    )
    if percent_used <= 0.0:
        projected_pct = 0.0
    else:
        # Match OpenCode Console's daily-average pace by counting completed
        # 24h cycle days (minimum 1) rather than intra-day fractional seconds.
        completed_days = max(1, int(elapsed_sec // 86400.0))
        projected_pct = round(
            min(999.0, percent_used * (total_days / completed_days)), 1
        )

    elapsed_days = round(elapsed_sec / 86400.0, 2)
    days_remaining = max(0, (end_date - today_date).days)

    # ---- Local per-day breakdown (strictly read-only) ---------------------
    day_buckets = {}
    weight_source = "none"
    total_weight = 0.0
    try:
        cycle_start_ms = int(cycle_start.timestamp() * 1000)
        now_ms = int(now_dt.timestamp() * 1000)
        db_path = db_path or get_opencode_db_path()
        models_path = models_path or get_opencode_models_cache_path()
        models = _load_models(models_path)
        with _LOCK:
            state = _ensure_cache(db_path)
            turns = _all_turns(state)
        pricing_cache = {}
        for turn in turns:
            if turn.get("provider") != "opencode-go":
                continue
            created_ms = _to_int(turn.get("created_ms"), 0)
            if created_ms < cycle_start_ms or created_ms > now_ms:
                continue
            try:
                bucket_date = datetime.fromtimestamp(
                    created_ms / 1000.0, tz=timezone.utc
                ).astimezone(local_tz).date()
            except (OverflowError, OSError, ValueError):
                continue
            if bucket_date < start_date or bucket_date > today_date:
                continue
            key = (turn.get("provider") or "", turn.get("model") or "")
            pricing = pricing_cache.get(key)
            if pricing is None:
                pricing = _model_pricing(key[0], key[1], models)
                pricing_cache[key] = pricing
            api_usd, _saved = _turn_cost_equiv(turn, pricing)
            bucket = day_buckets.setdefault(
                bucket_date,
                {"requests": 0, "cost_usd": 0.0, "gross_tokens": 0, "total_tokens": 0},
            )
            bucket["requests"] += 1
            bucket["cost_usd"] += max(0.0, _to_float(api_usd, 0.0))
            bucket["gross_tokens"] += _to_int(turn.get("gross_tokens"), 0)
            bucket["total_tokens"] += _to_int(turn.get("total_tokens"), 0)
    except Exception:
        day_buckets = {}

    sum_cost = sum(b["cost_usd"] for b in day_buckets.values())
    sum_gross = sum(b["gross_tokens"] for b in day_buckets.values())
    sum_tokens = sum(b["total_tokens"] for b in day_buckets.values())
    sum_requests = sum(b["requests"] for b in day_buckets.values())
    if sum_cost > 0:
        weight_source = "cost"
    elif sum_gross > 0:
        weight_source = "gross_tokens"
    elif sum_tokens > 0:
        weight_source = "tokens"
    elif sum_requests > 0:
        weight_source = "requests"
    else:
        weight_source = "none"

    def _day_weight(bucket):
        if weight_source == "cost":
            return max(0.0, bucket["cost_usd"])
        if weight_source == "gross_tokens":
            return float(bucket["gross_tokens"])
        if weight_source == "tokens":
            return float(bucket["total_tokens"])
        if weight_source == "requests":
            return float(bucket["requests"])
        return 0.0

    if weight_source != "none":
        total_weight = sum(_day_weight(b) for b in day_buckets.values())

    points = []
    today_index = max(0, (today_date - start_date).days)

    def _point(day, index, bucket, used_pct, day_pct):
        bucket = bucket or {}
        gross = _to_int(bucket.get("gross_tokens"), 0)
        return {
            "date": day.isoformat(),
            "day_index": index,
            "short_label": f"{day.strftime('%b').upper()} {day.day}",
            "full_label": f"{day.strftime('%a, %b')} {day.day}",
            "requests": _to_int(bucket.get("requests"), 0),
            "tokens": gross if gross > 0 else _to_int(bucket.get("total_tokens"), 0),
            "day_pct": float(day_pct),
            "used_pct": float(used_pct),
        }

    has_local_daily = False
    if total_weight > 0 and percent_used > 0:
        # Distribute the live percentage across days using the local weights,
        # while guaranteeing the daily deltas sum exactly to ``percent_used``.
        has_local_daily = True
        cum_raw = 0.0
        prev_used = 0.0
        for index in range(today_index + 1):
            day = start_date + timedelta(days=index)
            bucket = day_buckets.get(day)
            weight = _day_weight(bucket) if bucket else 0.0
            cum_raw += percent_used * (weight / total_weight)
            used_pct = percent_used if index == today_index else round(cum_raw, 1)
            day_pct = round(max(0.0, used_pct - prev_used), 1)
            prev_used = used_pct
            points.append(_point(day, index, bucket, used_pct, day_pct))
    elif percent_used > 0:
        # No local turns in this cycle yet: show a straight baseline ramp.
        has_local_daily = False
        prev_used = 0.0
        for index in range(today_index + 1):
            day = start_date + timedelta(days=index)
            bucket = day_buckets.get(day)
            if today_index <= 0:
                used_pct = percent_used
            else:
                used_pct = percent_used if index == today_index else round(
                    percent_used * (index / today_index), 1
                )
            day_pct = round(max(0.0, used_pct - prev_used), 1)
            prev_used = used_pct
            points.append(_point(day, index, bucket, used_pct, day_pct))
    else:
        has_local_daily = bool(total_weight > 0)
        for index in range(today_index + 1):
            day = start_date + timedelta(days=index)
            points.append(_point(day, index, day_buckets.get(day), 0.0, 0.0))

    total_requests = sum(_to_int(p.get("requests"), 0) for p in points)

    return {
        "percent_used": percent_used,
        "projected_pct": projected_pct,
        "cycle_start": cycle_start.isoformat(),
        "cycle_end": cycle_end.isoformat(),
        "cycle_start_date": start_date.isoformat(),
        "cycle_end_date": end_date.isoformat(),
        "today_date": today_date.isoformat(),
        "cycle_start_label": f"{start_date.strftime('%b').upper()} {start_date.day}",
        "cycle_end_label": f"{end_date.strftime('%b').upper()} {end_date.day}",
        "renews_label": f"{end_local.strftime('%b')} {end_local.day}, {end_local.year}",
        "total_days": total_days,
        "elapsed_days": elapsed_days,
        "today_index": today_index,
        "days_remaining": days_remaining,
        "total_requests": total_requests,
        "has_local_daily": has_local_daily,
        "weight_source": weight_source,
        "points": points,
    }


def _compute_local_go_summary(db_path=None, models_path=None):
    summary = {}
    status = {}
    try:
        summary = get_opencode_summary(
            time_range="month",
            scope="opencode-go",
            db_path=db_path,
            models_path=models_path,
        ) or {}
    except Exception:
        summary = {}
    try:
        status = get_opencode_status(
            enabled=True, db_path=db_path, models_path=models_path
        ) or {}
    except Exception:
        status = {}

    totals = summary.get("totals") if isinstance(summary.get("totals"), dict) else {}
    by_model = summary.get("by_model") if isinstance(summary.get("by_model"), list) else []
    speed = summary.get("speed") if isinstance(summary.get("speed"), dict) else {}

    top_model = ""
    top_tokens = 0
    if by_model:
        top = by_model[0] if isinstance(by_model[0], dict) else {}
        top_model = str(top.get("model") or "")
        top_tokens = _to_int(top.get("total_tokens"), 0)
    month_tokens = _to_int(totals.get("total_tokens"), 0)
    top_model_pct = round(top_tokens / month_tokens * 100.0, 1) if month_tokens else 0.0

    return {
        "month_turns": _to_int(totals.get("total_steps"), 0),
        "month_tokens": month_tokens,
        "month_gross_tokens": _to_int(totals.get("gross_tokens"), 0),
        "month_sessions": _to_int(totals.get("total_sessions"), 0),
        "api_equiv_usd": round(_to_float(totals.get("api_equiv_usd"), 0.0), 4),
        "top_model": top_model,
        "top_model_pct": top_model_pct,
        "decode_tok_s": round(_to_float(speed.get("decode_tok_s"), 0.0), 2),
        "active_workers": _to_int(status.get("active_workers"), 0),
    }


def _build_local_go_summary(db_path=None, models_path=None, force_refresh=False, allow_cold_scan=True):
    """Condense this month's local OpenCode Go analytics into a small dict.

    Cached by ``(db_signature, models_mtime, current_month)`` so repeated
    ``/api/status`` polls do not recompute it; the short TTL keeps the
    time-sensitive active-worker count reasonably fresh. When
    ``allow_cold_scan`` is False and no fresh cached entry exists, returns
    ``None`` immediately so the caller can hydrate asynchronously without
    blocking the HTTP request thread.
    """
    db_path = db_path or get_opencode_db_path()
    models_path = models_path or get_opencode_models_cache_path()
    db_key = str(Path(db_path).resolve())
    signature = _db_signature(db_path)
    _note_signature(db_key, signature)
    try:
        models_mtime = os.stat(models_path).st_mtime_ns
    except OSError:
        models_mtime = 0
    month_key = datetime.now(timezone.utc).strftime("%Y-%m")
    cache_key = (db_key, signature, models_mtime, month_key)
    now_ts = time.time()
    if not force_refresh:
        with _LOCK:
            entry = _LOCAL_GO_CACHE.get(cache_key)
            if entry is not None and (now_ts - entry[0]) < _LOCAL_GO_TTL_SEC:
                return dict(entry[1])
        if not allow_cold_scan:
            return None
    payload = _compute_local_go_summary(db_path, models_path)
    with _LOCK:
        _cache_store(_LOCAL_GO_CACHE, cache_key, (now_ts, payload))
    return dict(payload)


def _go_usage_key(db_path, auth_path):
    return f"{os.path.abspath(db_path)}|{os.path.abspath(auth_path)}"


def _local_iso(ts):
    try:
        return datetime.fromtimestamp(float(ts)).replace(microsecond=0).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def _go_usage_base_payload(credential, local, console_url, **overrides):
    payload = {
        "available": True,
        "detected": True,
        "enabled": True,
        "has_credentials": bool(credential.get("token")),
        "email": credential.get("email") or "",
        "org_name": credential.get("org_name") or "",
        "console_url": console_url,
        "windows": {},
        "monthly_pace": None,
        "local": local,
        "stale": False,
        "loading": False,
        "needs_refresh": False,
        "error": "",
        "auth_error": "",
        "fetched_at": "",
    }
    payload.update(overrides)
    return payload


def get_opencode_go_usage(force_refresh=False, db_path=None, auth_path=None,
                          models_path=None, enabled=True, allow_network=True,
                          timeout=6, usage_url=None, allow_cold_local_scan=True):
    """Return live OpenCode Go quota windows plus local month-to-date usage.

    Strictly read-only.  When ``enabled`` is False no SQLite connection is
    opened and no network call is made.  The raw credential token never appears
    in the returned payload.
    """
    if not enabled:
        return {"available": False, "detected": False, "enabled": False}

    db_path = db_path or get_opencode_db_path()
    auth_path = auth_path or get_opencode_auth_path()
    models_path = models_path or get_opencode_models_cache_path()

    db_exists = os.path.exists(db_path)
    auth_exists = os.path.exists(auth_path)
    if not db_exists and not auth_exists:
        return {"available": False, "detected": False, "enabled": True}

    credential = _read_opencode_go_credential(db_path=db_path, auth_path=auth_path)
    token = credential.get("token") or ""
    if not db_exists and not token:
        return {"available": False, "detected": False, "enabled": True}
    server = credential.get("server") or OPENCODE_GO_CONSOLE_URL
    org_id = credential.get("org_id") or ""
    console_url = (
        f"{server.rstrip('/')}/{org_id}" if org_id else OPENCODE_GO_CONSOLE_URL
    )

    cache_key = _go_usage_key(db_path, auth_path)
    now_ts = time.time()
    with _GO_USAGE_LOCK:
        cached = _GO_USAGE_CACHE.get(cache_key)
        cached_at = _GO_USAGE_CACHE_AT.get(cache_key, 0.0)
    cache_age = now_ts - cached_at

    local = _build_local_go_summary(
        db_path=db_path,
        models_path=models_path,
        force_refresh=force_refresh,
        allow_cold_scan=(allow_network or allow_cold_local_scan),
    )
    local_loading = (local is None)
    if local is None:
        local = {}

    def _remember(payload):
        with _GO_USAGE_LOCK:
            _GO_USAGE_CACHE[cache_key] = payload
            _GO_USAGE_CACHE_AT[cache_key] = now_ts
        return payload

    def _attach_pace(payload):
        """Refresh the monthly pace series from local turns (read-only)."""
        windows = payload.get("windows") if isinstance(payload, dict) else None
        if isinstance(windows, dict) and windows.get("monthly"):
            payload["monthly_pace"] = _build_monthly_pace(
                windows.get("monthly"), db_path=db_path, models_path=models_path
            )
        else:
            payload["monthly_pace"] = None
        return payload

    def _safe_error(exc):
        text = str(exc)
        return text.replace(token, "[redacted]") if token else text

    # Fresh in-memory cache wins unless a forced refresh was requested.
    if not force_refresh and cached is not None and cache_age < _GO_USAGE_TTL_SEC:
        result = dict(cached)
        result["local"] = local
        result = _attach_pace(result)
        with _GO_USAGE_LOCK:
            _GO_USAGE_CACHE[cache_key] = result
        return result

    if not allow_network:
        if cached is not None:
            result = dict(cached)
            if local:
                result["local"] = local
            if local_loading:
                result["local_loading"] = True
                result["needs_refresh"] = True
            if cache_age >= _GO_USAGE_TTL_SEC:
                result["stale"] = True
                result["needs_refresh"] = bool(token) and not result.get("auth_error")
            return _attach_pace(result)
        return _go_usage_base_payload(
            credential,
            local,
            console_url,
            loading=bool(token) or local_loading,
            needs_refresh=bool(token) or local_loading,
            local_loading=local_loading,
        )

    if not token:
        return _remember(_go_usage_base_payload(
            credential,
            local,
            console_url,
            loading=False,
            needs_refresh=False,
        ))

    url = usage_url or OPENCODE_GO_USAGE_URL
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "AntigravityControlCenter/1.0",
    }
    request = urllib.request.Request(url, headers=headers, method="GET")

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            windows = dict(cached.get("windows") or {}) if cached else {}
            return _remember(_attach_pace(_go_usage_base_payload(
                credential,
                local,
                console_url,
                windows=windows,
                auth_error="OpenCode Go session expired \u2014 sign in via OpenCode",
                fetched_at=_local_iso(now_ts),
            )))
        error_text = _safe_error(exc)
        windows = dict(cached.get("windows") or {}) if cached else {}
        return _remember(_attach_pace(_go_usage_base_payload(
            credential,
            local,
            console_url,
            windows=windows,
            stale=bool(cached),
            error=error_text,
        )))
    except Exception as exc:  # network, TLS, JSON, timeout...
        error_text = _safe_error(exc)
        windows = dict(cached.get("windows") or {}) if cached else {}
        return _remember(_attach_pace(_go_usage_base_payload(
            credential,
            local,
            console_url,
            windows=windows,
            stale=bool(cached),
            error=error_text,
        )))

    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        usage = data if isinstance(data, dict) else {}

    windows = {}
    rolling = usage.get("rolling") or usage.get("rolling5h")
    if isinstance(rolling, dict):
        windows["rolling"] = _format_usage_window(rolling, "rolling")
    weekly = usage.get("weekly")
    if isinstance(weekly, dict):
        windows["weekly"] = _format_usage_window(weekly, "weekly")
    monthly = usage.get("monthly")
    if isinstance(monthly, dict):
        windows["monthly"] = _format_usage_window(monthly, "monthly")

    return _remember(_attach_pace(_go_usage_base_payload(
        credential,
        local,
        console_url,
        windows=windows,
        fetched_at=_local_iso(now_ts),
    )))

