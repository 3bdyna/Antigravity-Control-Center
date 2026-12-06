# Antigravity Control Center — Project Knowledge & Agent Guidelines

## Overview
Windows desktop Control Center (PyQt5 + PyQtWebEngine + local HTTP/SSE server on `127.0.0.1:28795`) for managing Antigravity accounts, parallel quota polling, real-time Antigravity + OpenCode Go / DeepSeek token & session analytics, and Antigravity UI integration.

## Repository Structure
- `main.py` — Entry point launcher (`from app import main`).
- `version.py` — Single source of truth for `APP_VERSION`, `GITHUB_REPO`, `is_frozen()`, `user_data_dir()`, `updates_dir()`, and `cleanup_old_installers()`.
- `updater.py` — Stdlib-only GitHub Releases self-updater with HTTPS/trusted-host redirect enforcement, SHA-256 verification (`hmac.compare_digest`), atomic staging, and detached silent installer launch.
- `app.py` — Core HTTP/SSE server (`PORT = 28795`), Windows tray daemon, PyQt5 WebEngine UI window, `AntigravityAsarWatchdog`, in-app update API (`/api/update/*`), `enable_opencode_tracking` setting & `/api/opencode/*` + source-aware `/api/tokens/*` & `/api/sessions/*` endpoints, startup `agy-fast` cache pre-warming, `/api/account-meta`, and single-instance mutex management (`Local\AntigravityControlCenterDaemon`, `Local\AntigravityControlCenterUI`).
- `switcher.py` — Parallel quota engine, Windows DPAPI credential storage (`AGDPAPI1`), account switching, `account_meta.json` persistence (custom tags, subscription renewal countdowns, persistent `hidden` flag), and quota disk caching.
- `token_tracker.py` — Background transcript watcher (`on_poll_tick` hook) persisting token usage and session metrics to SQLite (`tokens_history.db`, WAL mode), plus `context-mode` & TTL-cached `agy-fast` optimizer telemetry.
- `opencode_tracker.py` — Auto-detecting, strictly read-only (`?mode=ro`, `PRAGMA query_only=ON`) SQLite WAL telemetry engine for local OpenCode (`opencode.db` v1 + v2 schemas + `models.json` pricing/context limits), powering combined Antigravity + OpenCode Go analytics, separate speed/TTFT/cache/tool metrics, and session inspection.
- `ui_html.py` — Static asset loader resolving `static/` across source and PyInstaller (`_MEIPASS` / `_internal`) layouts.
- `static/` — Frontend UI assets (`index.html`, `app.js`, `styles.css`, `tailwind.css`).
- `docs/screenshots/` — Redacted README screenshots.
- `installer/AntigravityControlCenter.iss` — Inno Setup 6 per-user installer script (`PrivilegesRequired=lowest`, fixed `AppId`, canonical install dir, mutex wait loop).
- `scripts/` — Companion runtime & release scripts:
  - `build_release.ps1` — 1-click local release build, in-place local installer (`-InstallLocal`, `-SkipLocalInstall`, `-StaticOnly`), & optional GitHub Releases publisher (`-Publish`, `-SkipTests`, `-SkipBuild`).
  - `auto_patch_antigravity.js` — Patches Antigravity `app.asar` to inject the quota top-bar indicator (invoked by `AntigravityAsarWatchdog` in `app.py`).
  - `antigravity-drag-daemon.js` — CDP (`DevToolsActivePort`) daemon keeping draggable titlebars and the quota indicator active.
  - `antigravity_drag_daemon.pyw`, `run_daemon.vbs`, `start-drag-daemon.vbs` — Silent Windows launchers for the drag daemon.
- `tests/` — Automated unit test suite:
  - `tests/test_release.py` — Guardrail tests for version metadata, updater security, installer mutex/`AppId`/data-safety parity, account meta, OpenCode settings, and privacy checks.
  - `tests/test_opencode_tracker.py` — Unit tests for OpenCode v1/v2 SQLite schema parsing, WAL incremental refresh, `models.json` pricing, and combined Antigravity + OpenCode Go merges.
  - `tests/test_watchdog.py` — Unit tests for `AntigravityAsarWatchdog` and IDE patcher behavior.
- `AntigravityControlCenter.spec` — PyInstaller build spec (`app.py`, `app_icon.ico`, `static/`, `scripts/auto_patch_antigravity.js`).

## Runtime & Deployment Paths
- **Installed binary (canonical per-user install dir):** `%LOCALAPPDATA%\Programs\AntigravityControlCenter\AntigravityControlCenter.exe`
- **Deployed companion scripts:** `%LOCALAPPDATA%\Programs\AntigravityControlCenter\` (`auto_patch_antigravity.js`, `antigravity-drag-daemon.js`, `.vbs`, `.pyw`) — bundled automatically by the Inno Setup installer.
- **User state, SQLite DB & updates cache:** `%USERPROFILE%\.gemini\antigravity-switcher\` (`accounts/`, `account_meta.json`, `settings.json`, `active_email.txt`, `quotas_cache.json`, `tokens_history.db`, `autopilot.log`, `app_crash.log`, `updates/`)
- **Optional read-only OpenCode sources (auto-detected if present):** `%USERPROFILE%\.local\share\opencode\opencode.db` and `%USERPROFILE%\.cache\opencode\models.json`

## Commands & On-Demand Release Runbook
- **Run from source:** `python main.py`
- **Full unit test suite:** `$env:PYTHONPATH=".;tests"; python -m unittest discover -s tests -p "test_*.py" -v`
- **Guardrail unit tests only:** `$env:PYTHONPATH=".;tests"; python -m unittest test_release -v`
- **Local app updates (`-InstallLocal` / `-StaticOnly`), packaging, installer/updater edits, or `"publish update"`:** Load the on-demand `publish-release` skill (`.agents/skills/publish-release/SKILL.md`).

## Always-On Architectural & Safety Rules
1. **Preserve DPAPI & Atomic Writes:** Always use `atomic_write_bytes` / `atomic_write_text` in `switcher.py` for credential, metadata, and cache files; never write plaintext credentials outside DPAPI blobs.
2. **Never Break Official Auto-Updater:** In `scripts/auto_patch_antigravity.js`, preserve `cleanUpdaterCache()` as a no-op; never delete `%LOCALAPPDATA%\antigravity-updater`.
3. **Single-Instance & Low-Memory Tray:** Keep Windows Named Mutex checks (`Local\AntigravityControlCenterDaemon`, `Local\AntigravityControlCenterUI`), safe handle release, and working-set trimming intact.
4. **Zero-Clutter Read-Only OpenCode Telemetry:** Always open `opencode.db` strictly read-only (`?mode=ro`, `PRAGMA query_only=ON`). Never show OpenCode selectors/cards/toggles when `opencode.db` is absent, and perform zero SQLite opens when `enable_opencode_tracking` is `False`. Keep Antigravity speed and OpenCode Go speed strictly separate in the UI.
5. **PyQtWebEngine 5.15 / Chromium 83 Compatibility:** Keep `static/` CSS and JS compatible with Chromium 83 (avoid `:where()`, unshimmed flex `gap`, and ES2021+ APIs like `replaceAll`, `structuredClone`, `Object.hasOwn`, `.at()`). Because `styles.css` loads after `tailwind.css`, use `.opt-hidden` or explicit `.hidden` rules for custom `.swiss-*` components.
6. **No Hardcoded Secrets, Personal Paths, or Personal Emails in Git:** Never commit personal tokens, `.env*`, `*.key`, `*.pem`, `accounts/` folders, `tokens_history.db`, `quotas_cache.json`, or hardcoded `C:\Users\<username>` paths. Keep git `user.email` set to GitHub noreply (`128217913+3bdyna@users.noreply.github.com`) — never personal/university emails.
7. **Process & Timeout Discipline:** All HTTP/network/subprocess calls must use explicit timeouts and clean up background threads/processes deterministically.
8. **Explicit Release Gate & Smart Verification:** Never bump `version.APP_VERSION`, create git tags, or run `-Publish` unless the user explicitly says `"publish update"`. For quick/iterative edits, run targeted syntax checks (`python -m py_compile` / `node --check`) on touched files; always run full tests (`discover -s tests`) for updater, DPAPI/auth, OpenCode tracker, packaging, installer, or release changes.
9. **Auto-Commit & Push:** After completing and verifying any code or config update, stage changed files (excluding secrets/state in rule 6), commit clearly, and push to `origin/main`. *(If running as a delegated swarm/background worker, leave changes uncommitted for the supervising master agent to review, test, commit, and push.)*
