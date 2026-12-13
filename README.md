# Antigravity Control Center

**Free, open-source Windows tray app for Google Antigravity IDE — clean multi-account profile switching, on-demand quota monitoring, local token & session analytics, and an optional Chromium-free floating mini-HUD.**

[![Download Latest Windows Installer (.exe)](https://img.shields.io/badge/Download-Latest%20Windows%20Installer%20(.exe)-2ea44f?style=for-the-badge&logo=windows)](https://github.com/3bdyna/Antigravity-Control-Center/releases/latest)

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?style=flat-square) ![Stack](https://img.shields.io/badge/Stack-Python%20%7C%20PyQt5%20%7C%20WebEngine-3776AB?style=flat-square) ![Storage](https://img.shields.io/badge/Storage-SQLite%20WAL%20%2B%20DPAPI-4479A1?style=flat-square) ![License](https://img.shields.io/badge/License-MIT-blue?style=flat-square)

> **100% local · Windows DPAPI-encrypted credentials · Zero telemetry · No IDE patching · SHA-256 verified built-in auto-updater**

![Antigravity Control Center — Accounts & Quotas Overview](docs/screenshots/accounts-overview.png)
*Multi-account overview with 5-hour & weekly quota bars, Windows DPAPI-encrypted storage, real-time token velocity, and the auto-detected OpenCode Go card with its interactive Monthly Usage & Pace forecast chart.*

---

## Terms of Service & Safety Modes — Read This First

Antigravity Control Center is an **unofficial community tool**, not affiliated with, endorsed by, or supported by Google. It is a local profile manager and analytics dashboard for the **Google Antigravity IDE** that runs on your own machine. Before installing, understand exactly which parts are offline-safe and which parts are not guaranteed to be ToS-neutral.

### ✅ What is 100% local, offline, and ToS-neutral

| Feature | Network impact |
| --- | --- |
| **Local Analytics** (token volume, cache hit rate, I/O ratio, 52-week heatmaps, model breakdowns, session/subagent inspection) | Reads local IDE transcripts only. **Zero network calls.** |
| **OpenCode Go Telemetry** *(auto-detected)* | Opens local `opencode.db` strictly read-only (`?mode=ro`). **Zero network calls.** |
| **Floating Mini-HUD** | Standalone always-on-top pill rendered by Control Center itself. **No IDE patching, no CDP, no network.** |
| **Clean Sign-Out (Official Login)** account enrollment | You sign in through Google's own Antigravity login screen. Control Center never talks to OAuth endpoints. |
| **Local-Only Safe Mode** | Explicitly disables quota polling + credential access. Only optional GitHub update checks leave your machine. |

### ⚠️ What carries residual Google Terms of Service risk

- **Manual or automatic quota checks.** When enabled (`quota_polling_mode = manual_active` or `active_auto_5m`), Control Center sends quota requests to the same Antigravity/Gemini endpoints the IDE itself talks to, using your **already signed-in local session**. This is not a Google-sanctioned API. Automated background polling of multiple accounts can be interpreted as rate-limit circumvention.
- **Using more than one Google account.** Multiple accounts on one machine is a Google account-policy area, not a feature Antigravity supports. Accounts can be throttled, restricted, or suspended.

### 🛑 What this app deliberately does **not** do anymore

- **No `app.asar` patching.** The IDE's bundled archive is never modified, so IDE integrity checks and the official updater (`%LOCALAPPDATA%\antigravity-updater`) stay completely untouched.
- **No CDP / `DevToolsActivePort` injection.** The IDE is never launched with a debugging port or driven remotely.
- **No third-party OAuth enrollment, no embedded `CLIENT_SECRET`, no token minting.** Credentials are only ever the session files the official IDE login produces — copied locally and encrypted with Windows DPAPI.
- **No automatic account hopping ("Auto-Pilot").** Switching is always an explicit user action with a graceful IDE restart.
- **No telemetry, no cloud sync, no analytics upload.** Nothing leaves your machine except optional GitHub Releases update checks (and quota requests if you opt in).

### Recommendation

If you only care about analytics and convenience, run **Local-Only Safe Mode**: zero Google API calls, zero Credential Manager touches, zero IDE modification, all data local. If you choose to enable quota checks or manage several accounts, do so knowing the residual ToS risk is yours to accept. **No warranty is provided — see [LICENSE](LICENSE).**

---

## Why Antigravity Control Center?

Rate-limit ceilings and reset windows are invisible until you hit them. Control Center is a lightweight tray daemon (`~20–30 MB` RAM) with an on-demand `PyQtWebEngine` dashboard that releases **100% of Chromium memory** when minimized, plus a native pill that stays visible without ever touching the IDE.

- **Clean Sign-Out Profile Switching:** Enroll an account by signing out of Antigravity and logging in through Google's **official login screen**; Control Center snapshots the resulting local profile. Switching performs a **graceful full restart** — clean IDE shutdown, atomic DPAPI-encrypted profile swap, clean relaunch — so the IDE never sees a half-written session directory. No OAuth client secrets, no browser OAuth enrollment flows.
- **On-Demand Quota Monitoring (`quota_polling_mode`):** Choose `off` (no quota network calls ever), `manual_active` (**manual active-account quota check** only — click to refresh), or `active_auto_5m` (background refresh of the active account every ~5 minutes). Quotas are cached locally (`quotas_cache.json`) and shown as **5-hour cycle** and **weekly** bars for **Gemini** and **Claude & GPT** with reset countdowns.
- **Local-Only Safe Mode:** A one-toggle safety level that disables all Google quota endpoints and all Credential Manager access. Dashboard, analytics, heatmaps, exports and the mini-HUD keep working fully offline; only the official GitHub update check is allowed out.
- **Standalone Floating Mini-HUD:** An always-on-top, frameless, **Chromium-free** quota pill showing account status plus `G`/`C` 5-hour and `W` weekly percentages and reset countdowns, with one-click access to the dashboard. It floats over any window, survives IDE updates, and requires zero `app.asar` modification or Node.js.
- **Subscription Tier Badges & Renewal Countdowns:** Detects each account's Google subscription tier (`PRO`, `ULTRA`, `PLUS`, `FREE`) under its email, with 1-click inline custom tags (e.g., `Jio`), hide/unhide toggles, and subscription end/renewal countdowns stored locally in `account_meta.json`.
- **OpenCode Go Live Quotas & Monthly Pace Chart *(Auto-Detected)*:** When OpenCode is detected locally, the Accounts page shows a dedicated **OpenCode Go** card tracking live **5-hour**, **weekly**, and **monthly** limits alongside an interactive **Monthly Usage & Pace** SVG chart — cumulative daily burn anchored to your live monthly quota, per-day delta and request tooltips, a 100% threshold reference line, and an end-of-cycle pace projection. Stays completely hidden if OpenCode is absent or disabled.
- **Local Token, Session & OpenCode Go Analytics (SQLite):** A background transcript watcher persists token usage into local SQLite (`tokens_history.db`, WAL mode) and streams live updates over local SSE on `127.0.0.1:28795`. Track token volume, prompt cache hit rate, I/O ratio, separate Antigravity & OpenCode Go decode speeds (`tok/s`), 52-week heatmaps, model breakdowns, and subagent fleets; export to **Executive HTML / CSV / JSON / SQLite**; auto-detect optional companion tools (**OpenCode Go / DeepSeek**, **[`context-mode`](https://github.com/mksglu/context-mode)**, **[`agy-fast`](https://github.com/INK-Q/agy-fast)**).
- **Security & Privacy First:** Credentials encrypted at rest with **Windows DPAPI (`AGDPAPI1`)** and atomic writes, a single-instance low-memory tray daemon, and a stdlib-only SHA-256 self-updater (`updater.py`) enforcing HTTPS, trusted-host redirects, and `hmac.compare_digest` verification.

---

## Inside the Dashboard

### Floating Mini-HUD (Chromium-Free)
A standalone always-on-top pill — not injected into the IDE. It renders the active account plus live `Gemini` (`G`) and `Claude & GPT` (`C`) 5-hour and weekly (`W`) percentages with reset countdowns, and a one-click **Control** button that opens the dashboard. Because it is its own native window, it works over any app, keeps working after Antigravity updates, and needs no Node.js, no `app.asar` patching, and no debugging port.

### Token Analytics & 52-Week Heatmaps
Inspect lifetime or per-account usage across **Today**, **Last 7D**, **Month**, **Year**, or **All Time** — combining **Antigravity + OpenCode Go** by default when OpenCode is detected, with separate decode speeds (`tok/s`), workload offload split, live `context-mode` & `agy-fast` savings cards, a 52-week coding activity heatmap, 24-hour cadence split, model distribution bars, and a live SQL event log.

![Antigravity Control Center — All-Time Token Analytics](docs/screenshots/token-analytics.png)

### OpenCode Go & DeepSeek Telemetry *(Auto-Detected)*
When local OpenCode data (`~/.local/share/opencode/opencode.db`) is present, Control Center reads it strictly read-only (`?mode=ro`) to power both the Accounts-page **OpenCode Go** quota & **Monthly Usage & Pace** forecast card and a full analytics view surfacing **OpenCode Go / DeepSeek** decode speed (`tok/s`), Time to First Token (TTFT), prompt cache hit rate, API-equivalent value, tool-call latency breakdown, and turn-by-turn worker inspection. Users without OpenCode (or with tracking disabled in Settings) see zero extra UI clutter and incur zero SQLite opens.

![Antigravity Control Center — OpenCode Go & DeepSeek Telemetry](docs/screenshots/opencode-go-analytics.png)

### Session & Subagent Fleet Inspector
Inspect Antigravity and OpenCode Go conversations and background subagent workers turn by turn — monitor context-window headroom before auto-compaction, expand steps for prompt/output/cache breakdowns, check daemon and DPAPI health, and view the system activity log.

![Antigravity Control Center — Session & Subagent Fleet Inspector](docs/screenshots/session-fleet-inspector.png)

---

## Download & Install (Windows 10/11)

### Option A: Windows Installer *(Recommended)*
1. [**Download Latest Windows Installer (.exe)**](https://github.com/3bdyna/Antigravity-Control-Center/releases/latest) (`AntigravityControlCenter-Setup-*.exe`).
2. Run the per-user installer (installs to `%LOCALAPPDATA%\Programs\AntigravityControlCenter\`, no administrator rights required).
3. **Windows SmartScreen:** Because this is an unsigned open-source indie installer, SmartScreen may display *"Windows protected your PC"*. Click **More info** → **Run anyway**.

> [!TIP]
> **No Python, Node.js, or Antigravity patching required.** The installer bundles the tray daemon, dashboard, local analytics, and the floating mini-HUD. Upgrading from an older release automatically deletes the obsolete `app.asar` patcher and CDP drag-daemon scripts via the installer's `[InstallDelete]` section — your session data in `%USERPROFILE%\.gemini\antigravity-switcher\` is never touched.

### Option B: Run from Source
**Prerequisites:** Windows 10/11 and Python 3.10+.

```powershell
git clone https://github.com/3bdyna/Antigravity-Control-Center.git
cd Antigravity-Control-Center
pip install PyQt5 PyQtWebEngine
python main.py
```

**CLI Flags:**
- `python main.py --daemon` *(or `--tray`, `--minimized`, `--hidden`)* — Start only the background tray daemon and local `127.0.0.1:28795` API/SSE server.
- `python main.py --ui` — Open the frameless WebEngine dashboard (auto-starts `--daemon` if not running).

### Build Standalone `.exe` Locally

```powershell
pip install pyinstaller
pyinstaller AntigravityControlCenter.spec --noconfirm
```

Output binary: `dist\AntigravityControlCenter\AntigravityControlCenter.exe`.

---

## Optional Companion MCP Tools

Control Center **automatically detects** these optional open-source MCP tools when installed locally and displays live token-savings and batching cards on the dashboard (if not installed, the cards stay hidden):

- **[`context-mode`](https://github.com/mksglu/context-mode)** *(Elastic License 2.0)* — Sandboxes large command outputs and compacts context-window usage to reduce token burn.
- **[`agy-fast`](https://github.com/INK-Q/agy-fast)** *(MIT License)* — Batches search, outlines, multi-file edits, and checks to reduce round-trips.

---

## FAQ & Troubleshooting

<details>
<summary><strong>Where is my data stored, and how are credentials protected?</strong></summary>

Everything stays locally in `%USERPROFILE%\.gemini\antigravity-switcher\` (`accounts/`, `account_meta.json`, `settings.json`, `quotas_cache.json`, `tokens_history.db`, `app_crash.log`, `updates/`). Account profiles are encrypted at rest with **Windows DPAPI (`AGDPAPI1`)** using atomic file writes — no plaintext tokens touch disk and no telemetry is sent anywhere. The only outbound traffic is optional GitHub Releases update checks, plus quota requests to Google endpoints **only if you opt into `manual_active` or `active_auto_5m` polling**.

</details>

<details>
<summary><strong>What exactly does Local-Only Safe Mode disable?</strong></summary>

It sets quota polling to `off` and blocks credential access entirely, so Control Center makes **zero Google API calls and zero Windows Credential Manager touches**. Local analytics, OpenCode Go telemetry, the mini-HUD, exports, and account-profile *display* keep working from local data. Switching then relies on the **Clean Sign-Out (Official Login)** flow, where Google's own IDE login screen handles authentication.

</details>

<details>
<summary><strong>How does the floating mini-HUD avoid patching Antigravity?</strong></summary>

The HUD is a separate always-on-top window owned by Control Center. No `app.asar` is rewritten, no CDP port is opened, no titlebar is injected, and `%LOCALAPPDATA%\antigravity-updater` is never cleared or altered. IDE updates therefore cannot break it, and uninstalling Control Center leaves the IDE byte-identical.

</details>

<details>
<summary><strong>How does account switching work without OAuth enrollment?</strong></summary>

Control Center never mints tokens. You add an account by signing out of Antigravity and completing Google's official login, then snapshotting the resulting local profile. Switching performs a graceful IDE shutdown, an atomic DPAPI-encrypted profile swap, and a full IDE restart — so no half-written session state is ever read.

</details>

<details>
<summary><strong>How does the built-in auto-updater verify downloads?</strong></summary>

`updater.py` uses Python's standard library only. It checks GitHub Releases over HTTPS, enforces `TRUSTED_DOWNLOAD_HOSTS` on every redirect hop, waits for user confirmation, verifies the installer's SHA-256 hash against `SHA256SUMS.txt` using `hmac.compare_digest` before staging, and launches a clean per-user upgrade that preserves `%USERPROFILE%\.gemini\antigravity-switcher\`.

</details>

---

## Architecture

```text
.
├── main.py                        # Entry launcher (app.main)
├── app.py                         # HTTP/SSE (:28795), tray, UI, FloatingHudPill
├── switcher.py                    # Quota engine & DPAPI profile switcher
├── token_tracker.py               # Transcript watcher & SQLite WAL analytics
├── opencode_tracker.py            # Read-only OpenCode Go / DeepSeek telemetry
├── updater.py                     # HTTPS + SHA-256 GitHub Releases updater
├── version.py                     # Version & user-data/update path helpers
├── ui_html.py                     # Static loader (source & PyInstaller)
├── AntigravityControlCenter.spec  # PyInstaller spec (app, icon, static/)
├── installer/                     # Inno Setup 6 per-user installer
├── static/                        # Web UI (HTML, JS, CSS, Tailwind)
├── scripts/build_release.ps1      # Release / local-install build pipeline
└── docs/screenshots/              # Redacted README screenshots
```

---

## Inspiration & License

Originally inspired by **[`demusraph/antigravity-control-center`](https://github.com/demusraph/antigravity-control-center)** (MIT License) by `@demusraph`, and expanded with opt-in quota monitoring, SQLite WAL token analytics, session/subagent inspection, a standalone Chromium-free floating mini-HUD, and a native installer with SHA-256 verified auto-updates.

Released under the **MIT License** — see [`LICENSE`](LICENSE).
