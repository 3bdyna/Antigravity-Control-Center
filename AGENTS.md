# Antigravity Control Center — Project Knowledge & Agent Guidelines

## Overview
Windows desktop Control Center (PyQt5 + PyQtWebEngine + local HTTP/SSE server on `127.0.0.1:28795`) for managing local Antigravity account profiles, opt-in quota monitoring, real-time Antigravity + OpenCode Go / DeepSeek token & session analytics, and a standalone Chromium-free `FloatingHudPill` mini-HUD. The app never patches the Antigravity IDE (`app.asar`) and never drives it over CDP.

## Repository Structure
- `main.py` — Entry point launcher (`from app import main`).
- `version.py` — Single source of truth for `APP_VERSION`, `GITHUB_REPO`, `is_frozen()`, `user_data_dir()`, `updates_dir()`, and `cleanup_old_installers()`.
- `updater.py` — Stdlib-only GitHub Releases self-updater with HTTPS/trusted-host redirect enforcement, SHA-256 verification (`hmac.compare_digest`), atomic staging, and detached silent installer launch.
- `app.py` — Core HTTP/SSE server (`PORT = 28795`), Windows tray daemon, PyQt5 WebEngine UI window, standalone `FloatingHudPill` mini-HUD (frameless always-on-top, Chromium-free), `quota_polling_mode` setting (`off` / `manual_active` / `active_auto_5m`), local-only safe mode, in-app update API (`/api/update/*`), `enable_opencode_tracking` setting & `/api/opencode/*` + source-aware `/api/tokens/*` & `/api/sessions/*` endpoints, startup `agy-fast` cache pre-warming, `/api/account-meta`, and single-instance mutex management (`Local\AntigravityControlCenterDaemon`, `Local\AntigravityControlCenterUI`).
- `switcher.py` — Opt-in quota engine (active-account manual refresh / optional 5-minute active-account refresh), Windows DPAPI credential storage (`AGDPAPI1`), clean sign-out profile capture and graceful full-restart profile switching, `account_meta.json` persistence (custom tags, subscription renewal countdowns, persistent `hidden` flag), and quota disk caching. **No `CLIENT_SECRET`, no external OAuth token minting.**
- `token_tracker.py` — Background transcript watcher (`on_poll_tick` hook) persisting token usage and session metrics to SQLite (`tokens_history.db`, WAL mode), plus local `context-mode` & TTL-cached `agy-fast` optimizer telemetry.
- `opencode_tracker.py` — Auto-detecting, strictly read-only (`?mode=ro`, `PRAGMA query_only=ON`) SQLite WAL telemetry engine for local OpenCode (`opencode.db` v1 + v2 schemas + `models.json` pricing/context limits), powering combined Antigravity + OpenCode Go analytics, separate speed/TTFT/cache/tool metrics, and session inspection.
- `ui_html.py` — Static asset loader resolving `static/` across source and PyInstaller (`_MEIPASS` / `_internal`) layouts.
- `static/` — Frontend UI assets (`index.html`, `app.js`, `styles.css`, `tailwind.css`).
- `docs/screenshots/` — Redacted README screenshots.
- `installer/AntigravityControlCenter.iss` — Inno Setup 6 per-user installer script (`PrivilegesRequired=lowest`, fixed `AppId`, canonical install dir, mutex wait loop, and an `[InstallDelete]` section that purges the 5 legacy patcher/CDP scripts left by older installs).
- `scripts/` — Build/release scripts only:
  - `build_release.ps1` — 1-click local release build, in-place local installer (`-InstallLocal`, `-SkipLocalInstall`, `-StaticOnly`), `Remove-LegacyCompanionScripts` purge of obsolete patcher/CDP files, & optional GitHub Releases publisher (`-Publish`, `-SkipTests`, `-SkipBuild`).
- `tests/` — Automated unit test suite:
  - `tests/test_release.py` — Guardrail tests for version metadata, updater security, installer mutex/`AppId`/data-safety parity, account meta, OpenCode settings, and privacy checks.
  - `tests/test_opencode_tracker.py` — Unit tests for OpenCode v1/v2 SQLite schema parsing, WAL incremental refresh, `models.json` pricing, and combined Antigravity + OpenCode Go merges.
- `AntigravityControlCenter.spec` — PyInstaller build spec (`app.py`, `app_icon.ico`, `static/`, `certifi.where()`); no companion JS/py/vbs scripts are bundled.

## Runtime & Deployment Paths
- **Installed binary (canonical per-user install dir):** `%LOCALAPPDATA%\Programs\AntigravityControlCenter\AntigravityControlCenter.exe`
- **Installed app payload:** the PyInstaller bundle only (`_internal/`, `static/`, `.exe`). No patcher, drag-daemon, `.pyw`, or `.vbs` companion files are deployed; upgrades delete the legacy copies via `[InstallDelete]`.
- **User state, SQLite DB & updates cache:** `%USERPROFILE%\.gemini\antigravity-switcher\` (`accounts/`, `account_meta.json`, `settings.json`, `active_email.txt`, `quotas_cache.json`, `tokens_history.db`, `app_crash.log`, `updates/`)
- **Optional read-only OpenCode sources (auto-detected if present):** `%USERPROFILE%\.local\share\opencode\opencode.db` and `%USERPROFILE%\.cache\opencode\models.json`

## Commands & On-Demand Release Runbook
- **Run from source:** `python main.py`
- **Full unit test suite:** `$env:PYTHONPATH=".;tests"; python -m unittest discover -s tests -p "test_*.py" -v`
- **Guardrail unit tests only:** `$env:PYTHONPATH=".;tests"; python -m unittest test_release -v`
- **Local app updates (`-InstallLocal` / `-StaticOnly`), packaging, installer/updater edits, or `"publish update"`:** Load the on-demand `publish-release` skill (`.agents/skills/publish-release/SKILL.md`).

## Always-On Architectural & Safety Rules
1. **Preserve DPAPI & Atomic Writes:** Always use `atomic_write_bytes` / `atomic_write_text` in `switcher.py` for credential, metadata, and cache files; never write plaintext credentials outside DPAPI blobs.
2. **Never Touch the Antigravity IDE or Its Updater:** Zero `app.asar` patching, zero `AntigravityAsarWatchdog`-style patchers, zero CDP / `DevToolsActivePort` injection or remote IDE driving. Never delete or modify `%LOCALAPPDATA%\antigravity-updater`, and never ship the 5 legacy companion scripts (`auto_patch_antigravity.js`, `antigravity-drag-daemon.js`, `antigravity_drag_daemon.pyw`, `run_daemon.vbs`, `start-drag-daemon.vbs`) — only purge them via `[InstallDelete]` / `Remove-LegacyCompanionScripts`.
3. **Single-Instance & Low-Memory Tray:** Keep Windows Named Mutex checks (`Local\AntigravityControlCenterDaemon`, `Local\AntigravityControlCenterUI`), safe handle release, and working-set trimming intact. `FloatingHudPill` must stay a standalone native window (no embedded IDE UI, no Chromium render surface).
4. **Zero-Clutter Read-Only OpenCode Telemetry:** Always open `opencode.db` strictly read-only (`?mode=ro`, `PRAGMA query_only=ON`). Never show OpenCode selectors/cards/toggles when `opencode.db` is absent, and perform zero SQLite opens when `enable_opencode_tracking` is `False`. Keep Antigravity speed and OpenCode Go speed strictly separate in the UI.
5. **No OAuth Client Secret, No Token Minting:** Never reintroduce a hardcoded `CLIENT_SECRET`, third-party OAuth enrollment flows, or external token endpoints. Account enrollment is **Clean Sign-Out (Official Login)** — capture the profile the official IDE login produced — and switching is a graceful full restart with an atomic profile swap.
6. **Quota Polling Is Opt-In & Honest:** Honor `quota_polling_mode` exactly — `off` (zero quota network calls), `manual_active` (manual active-account quota check only), `active_auto_5m` (active account only, ~5 min). Never background-poll inactive accounts, never auto-hop accounts (no Auto-Pilot), and keep Local-Only Safe Mode at zero Google API calls and zero Credential Manager touches.
7. **PyQtWebEngine 5.15 / Chromium 83 Compatibility:** Keep `static/` CSS and JS compatible with Chromium 83 (avoid `:where()`, unshimmed flex `gap`, and ES2021+ APIs like `replaceAll`, `structuredClone`, `Object.hasOwn`, `.at()`). Because `styles.css` loads after `tailwind.css`, use `.opt-hidden` or explicit `.hidden` rules for custom `.swiss-*` components.
8. **No Hardcoded Secrets, Personal Paths, or Personal Emails in Git:** Never commit personal tokens, `.env*`, `*.key`, `*.pem`, `accounts/` folders, `tokens_history.db`, `quotas_cache.json`, or hardcoded `C:\Users\<username>` paths. Keep git `user.email` set to GitHub noreply (`128217913+3bdyna@users.noreply.github.com`) — never personal/university emails.
9. **Process & Timeout Discipline:** All HTTP/network/subprocess calls must use explicit timeouts and clean up background threads/processes deterministically.
10. **Explicit Release Gate & Smart Verification:** Never bump `version.APP_VERSION`, create git tags, or run `-Publish` unless the user explicitly says `"publish update"`. For quick/iterative edits, run targeted syntax checks (`python -m py_compile` / `node --check`) on touched files; always run full tests (`discover -s tests`) for updater, DPAPI/auth, OpenCode tracker, packaging, installer, or release changes. Installer changes must preserve `AppId={{6E3A9B14-7C2D-4F8A-9B51-2D8E4C7A1F03}}`, `PrivilegesRequired=lowest`, both mutex checks, `.updating.lock` coordination, and must never reference `.gemini` or `antigravity-switcher`.
11. **Auto-Commit & Push:** After completing and verifying any code or config update, stage changed files (excluding secrets/state in rule 8), commit clearly, and push to `origin/main`. *(If running as a delegated swarm/background worker, leave changes uncommitted for the supervising master agent to review, test, commit, and push.)*
