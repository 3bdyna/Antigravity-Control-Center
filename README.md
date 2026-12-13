# Antigravity Control Center

**Free, open-source Windows tray app for Google Antigravity IDE — first-page 3-tier Safety Mode selector, clean multi-account profile switching, on-demand quota monitoring, local token & session analytics, and a Chromium-free Mini-HUD anchored to the IDE window.**

[![Download Latest Windows Installer (.exe)](https://img.shields.io/badge/Download-Latest%20Windows%20Installer%20(.exe)-2ea44f?style=for-the-badge&logo=windows)](https://github.com/3bdyna/Antigravity-Control-Center/releases/latest)

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?style=flat-square) ![Stack](https://img.shields.io/badge/Stack-Python%20%7C%20PyQt5%20%7C%20WebEngine-3776AB?style=flat-square) ![Storage](https://img.shields.io/badge/Storage-SQLite%20WAL%20%2B%20DPAPI-4479A1?style=flat-square) ![License](https://img.shields.io/badge/License-MIT-blue?style=flat-square)

> **100% local · Windows DPAPI-encrypted credentials · Zero telemetry · Zero IDE patching · SHA-256 verified built-in auto-updater**

![Antigravity Control Center — Accounts & Quotas Overview](docs/screenshots/accounts-overview.png)
*First-page overview with the compact top-bar Safety Mode switcher (expands on first run to pick among the 3 tiers, then stays tucked away until clicked), Clean Sign-Out & DPAPI-encrypted profiles, 5-hour & weekly quota bars, real-time token velocity, and the auto-detected OpenCode Go card with its interactive Monthly Usage & Pace chart.*

---

## Disclaimer & Safety Modes — Read This First

> [!IMPORTANT]
> **Unofficial Community Tool — Use at Your Own Discretion**
>
> Antigravity Control Center is an independent, open-source project and is **not affiliated with, endorsed by, sponsored by, or supported by Google**.
>
> - This software is provided **"as is"**, without warranty of any kind, express or implied (see [LICENSE](LICENSE)).
> - **Local-Only Safe Mode** makes zero Google network requests and zero Credential Manager reads.
> - Optional quota checks (`Manual Active` / `Auto Active`) and multi-account profile switching interact with unofficial workflows and Google account policies. **You are solely responsible** for how you configure and use these features and for complying with Google's Terms of Service. The authors accept no liability for account throttling, restrictions, suspensions, or data loss.

### 3 Safety Modes (First-Run Chooser + Compact Top-Bar Pill)

On your first launch, the **Accounts** tab presents all 3 safety tiers up front; once you pick a mode (or click **Hide**), it collapses into a compact **Safety Mode pill** next to **Live Sync** so everyday usage stays clutter-free — click that pill anytime to switch modes (synced automatically with **Session & Fleet → Privacy & Safety**):

| Mode | Setting Value | Est. ToS Risk | Outbound Google Calls | Best For |
| --- | --- | --- | --- | --- |
| **Local-Only Safe** | `off` | **~0.5 / 10** | **Zero** (0 CLI/API calls, 0 Credential Manager reads) | Maximum safety — offline token/session analytics, heatmaps, exports, OpenCode Go telemetry, and Local Mode HUD only. |
| **Manual Active** *(Default / Recommended)* | `manual_active` | **~1.0 / 10** | **On-demand only** via official `agy usage --json` CLI when you click **Refresh** | Balanced everyday use — zero background polling, zero OAuth minting, with 401/403/429 circuit breakers. |
| **Live Active (CLI)** | `active_auto_5m` | **~1.5 / 10** | **Active account only** via official `agy usage --json` (~45s visible + post-turn, 5m idle backoff) | Real-time Mini-HUD & dashboard quota tracking at minimal risk without ever polling inactive accounts. |

> *Risk ratings assume Google's official `agy` CLI is installed (~2.5–3.5/10 if falling back without `agy`) and normal usage — rapidly hopping between multiple accounts on one IP raises Google account-policy risk regardless of which polling mode you select.*

### ✅ What is 100% local, offline, and ToS-neutral

| Feature | Network impact |
| --- | --- |
| **Local Analytics** (token volume, cache hit rate, I/O ratio, 52-week heatmaps, model breakdowns, session/subagent inspection) | Reads local IDE transcripts only. **Zero network calls.** |
| **OpenCode Go Telemetry** *(auto-detected)* | Opens local `opencode.db` strictly read-only (`?mode=ro`, `PRAGMA query_only=ON`). **Zero Google calls.** |
| **Anchored Floating Mini-HUD** | Standalone native Qt sidebar card that passively tracks the Antigravity window via Windows `WinEventHook`. **No IDE patching, no CDP, no Chromium, no network.** |
| **Clean Sign-Out (Official Login)** account enrollment | You sign in through Google's own Antigravity login screen. Control Center never touches OAuth endpoints. |
| **Local-Only Safe Mode** | Hard-blocks all Google quota calls and Windows Credential Manager reads. Only optional user-triggered GitHub update checks leave your machine. |

### ⚠️ What carries residual Google Terms of Service risk

- **Optional quota checks (`Manual Active` / `Live Active (CLI)`):** When enabled, Control Center prefers Google's unmodified official `agy usage --json` CLI (handling auth and token renewal natively with zero embedded `CLIENT_SECRET`). Only if `agy` is not installed does it fall back to querying internal quota endpoints with your already signed-in active IDE session token.
- **Switching between multiple Google accounts:** Managing multiple accounts on one machine is governed by Google's account policies. Rapidly hopping between accounts to bypass rate limits can result in throttling, restrictions, or suspension.

### 🛑 What this app deliberately does **not** do

- **No `app.asar` patching.** The Antigravity IDE binary/archive is never modified, and the official updater (`%LOCALAPPDATA%\antigravity-updater`) is never altered. If an older install left a patched `app.asar`, Control Center detects it read-only and recommends reinstalling stock Antigravity.
- **No CDP / `DevToolsActivePort` injection.** The IDE is never launched with a debugging port or driven remotely.
- **No third-party OAuth enrollment, no embedded `CLIENT_SECRET`, no token minting.** The official IDE owns login and token refresh; Control Center only snapshots and DPAPI-encrypts local profiles.
- **No automatic account hopping ("Auto-Pilot") and no inactive-account background polling.** Switching is always manual, with a graceful full IDE restart.
- **No telemetry, no cloud sync, no analytics upload.**

---

## Why Antigravity Control Center?

Rate-limit ceilings and reset windows are invisible until you hit them. Control Center runs as a lightweight Windows tray daemon (`~20–30 MB` RAM) with an on-demand `PyQtWebEngine` dashboard that releases **100% of Chromium memory** when minimized, plus a compact native Mini-HUD anchored to the IDE without ever patching it.

- **First-Page 3-Mode Safety Selector:** Choose **Local-Only Safe**, **Manual Active**, or **Live Active (CLI)** directly from the top of the **Accounts** page so you always know whether outbound quota checks are off, manual, or live active-only via official `agy usage --json`.
- **Clean Sign-Out Profile Switching:** Enroll an account by clicking **Clean Sign-Out** and signing in through Google's **official Antigravity login screen**; Control Center snapshots the resulting local profile. Switching performs a **graceful full restart** — clean IDE shutdown, atomic DPAPI-encrypted profile swap, clean relaunch — and aborts safely if the official Antigravity updater is running.
- **On-Demand Quota Monitoring:** Quotas are cached locally (`quotas_cache.json`) and rendered as **5-hour cycle** and **weekly** bars for **Gemini** and **Claude & GPT** with reset countdowns, backed by 401 stop-on-expiry, 30-minute 403 cooldowns, and exponential 429 backoff.
- **Anchored Floating Mini-HUD (Chromium-Free):** A compact **232px 2-row native Qt sidebar card** anchored above Antigravity's bottom-left Settings area, following window move/resize/focus events at zero lag via out-of-context `WinEventHook` and auto-hiding when minimized, occluded, or resized too small. Freely draggable to re-anchor anywhere on the IDE window.
- **Subscription Tier Badges & Renewal Countdowns:** Displays each account's subscription tier (`PRO`, `ULTRA`, `PLUS`, `FREE`) with 1-click inline custom tags (e.g., `JIO`), hide/unhide toggles, and subscription renewal countdowns stored locally in `account_meta.json`.
- **OpenCode Go Live Quotas & Monthly Pace Chart *(Auto-Detected)*:** When OpenCode is detected locally, the Accounts page shows a dedicated **OpenCode Go** card tracking live **5-hour**, **weekly**, and **monthly** limits alongside an interactive **Monthly Usage & Pace** SVG chart with per-day delta tooltips and end-of-cycle pace projection. Stays completely hidden if OpenCode is absent or disabled.
- **Local Token, Session & OpenCode Go Analytics (SQLite):** A background transcript watcher persists token usage into local SQLite (`tokens_history.db`, WAL mode) and streams live updates over local SSE on `127.0.0.1:28795`. Track token volume, prompt cache hit rate, I/O ratio, separate Antigravity & OpenCode Go decode speeds (`tok/s`), 52-week heatmaps, model breakdowns, and subagent fleets; export to **Executive HTML / CSV / JSON / SQLite**; auto-detect optional companion tools (**OpenCode Go / DeepSeek**, **[`context-mode`](https://github.com/mksglu/context-mode)**, **[`agy-fast`](https://github.com/INK-Q/agy-fast)**).
- **Security & Privacy First:** Credentials encrypted at rest with **Windows DPAPI (`AGDPAPI1`)** and atomic writes, single-instance tray mutexes, and a stdlib-only SHA-256 self-updater (`updater.py`) enforcing HTTPS, trusted-host redirects, and `hmac.compare_digest` verification.

---

## Inside the Dashboard

### Anchored Floating Mini-HUD (Chromium-Free)
A standalone **232px 2-row native Qt card** — never injected into Antigravity. It anchors above the bottom-left Settings area of the IDE window via out-of-context Windows `WinEventHook`, hides automatically when the IDE is minimized, occluded, or resized too small, and can be dragged to any anchor corner. In quota modes it displays the active account alongside restrained neutral-palette **Gemini (`G`)**, **Claude & GPT (`C`)**, and **Weekly (`Wk`)** percentages; in Local-Only Safe Mode it switches cleanly to `Local Mode · Local Safe Mode` with zero quota calls.

![Antigravity Control Center — Anchored Floating Mini-HUD (Active & Local Safe Mode)](docs/screenshots/floating-mini-hud.png)
*Left: Active quota mode (`G` / `C` 5-hour + `Wk` weekly cap). Right: Local-Only Safe Mode (zero Google API calls).*

### Token Analytics & 52-Week Heatmaps
Inspect lifetime or per-account usage across **Today**, **Last 7D**, **Month**, **Year**, or **All Time** — combining **Antigravity + OpenCode Go** by default when OpenCode is detected, with separate decode speeds (`tok/s`), workload offload split, live `context-mode` & `agy-fast` savings cards, a 52-week coding activity heatmap, 24-hour cadence split, model distribution bars, and a live SQL event log.

![Antigravity Control Center — All-Time Token Analytics](docs/screenshots/token-analytics.png)

### OpenCode Go & DeepSeek Telemetry *(Auto-Detected)*
When local OpenCode data (`~/.local/share/opencode/opencode.db`) is present, Control Center reads it strictly read-only (`?mode=ro`, `PRAGMA query_only=ON`) to power both the Accounts-page **OpenCode Go** quota & **Monthly Usage & Pace** forecast card and a full analytics view surfacing **OpenCode Go / DeepSeek** decode speed (`tok/s`), Time to First Token (TTFT), prompt cache hit rate, API-equivalent value, tool-call latency breakdown, and turn-by-turn worker inspection. Users without OpenCode (or with tracking disabled in Settings) see zero extra UI clutter and incur zero SQLite opens.

![Antigravity Control Center — OpenCode Go & DeepSeek Telemetry](docs/screenshots/opencode-go-analytics.png)

### Session & Subagent Fleet Inspector
Inspect Antigravity and OpenCode Go conversations and background subagent workers turn by turn — monitor context-window headroom before auto-compaction, expand steps for prompt/output/cache breakdowns, manage Privacy & Safety + Floating Mini-HUD settings, check daemon and DPAPI health, and view the live system activity log.

![Antigravity Control Center — Session & Subagent Fleet Inspector](docs/screenshots/session-fleet-inspector.png)

---

## Download & Install (Windows 10/11)

### Option A: Windows Installer *(Recommended)*
1. [**Download Latest Windows Installer (.exe)**](https://github.com/3bdyna/Antigravity-Control-Center/releases/latest) (`AntigravityControlCenter-Setup-*.exe`).
2. Run the per-user installer (installs to `%LOCALAPPDATA%\Programs\AntigravityControlCenter\`, no administrator rights required).
3. **Windows SmartScreen:** Because this is an unsigned open-source indie installer, SmartScreen may display *"Windows protected your PC"*. Click **More info** → **Run anyway**.

> [!TIP]
> **No Python, Node.js, or Antigravity patching required.** The installer bundles the tray daemon, dashboard, local analytics, and the anchored floating mini-HUD. Upgrading from an older release automatically deletes the obsolete `app.asar` patcher and CDP drag-daemon scripts via `[InstallDelete]` — your session data in `%USERPROFILE%\.gemini\antigravity-switcher\` is never touched.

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

Everything stays locally in `%USERPROFILE%\.gemini\antigravity-switcher\` (`accounts/`, `account_meta.json`, `settings.json`, `quotas_cache.json`, `tokens_history.db`, `app_crash.log`, `updates/`). Account profiles are encrypted at rest with **Windows DPAPI (`AGDPAPI1`)** using atomic file writes — no plaintext tokens touch disk and no telemetry is sent anywhere. The only outbound traffic is optional GitHub Releases update checks, plus quota requests to Google endpoints **only if you choose `Manual Active` or `Auto Active (5m)`**.

</details>

<details>
<summary><strong>What exactly does Local-Only Safe Mode disable?</strong></summary>

Selecting **Local-Only Safe** on the Accounts page sets `quota_polling_mode` to `off` and blocks credential access entirely, so Control Center makes **zero Google API calls and zero Windows Credential Manager touches**. Local analytics, OpenCode Go telemetry, the Local Mode Mini-HUD, exports, and cached account displays keep working completely offline.

</details>

<details>
<summary><strong>How does the Floating Mini-HUD follow Antigravity without patching it?</strong></summary>

The HUD is a separate native Qt window owned by Control Center. It uses passive, out-of-context Windows `WinEventHook` and window-rectangle queries to stay anchored above Antigravity's bottom-left Settings area (and hides whenever Antigravity is minimized, covered, or too small). No `app.asar` is rewritten, no CDP port is opened, no DLL is injected, and `%LOCALAPPDATA%\antigravity-updater` is never touched.

</details>

<details>
<summary><strong>How does account switching work without OAuth enrollment?</strong></summary>

Control Center never mints tokens. You add an account by clicking **Clean Sign-Out**, completing Google's official login inside Antigravity, and snapshotting the resulting local profile. Switching performs a graceful IDE shutdown, verifies full exit, swaps the DPAPI-protected profile atomically, and relaunches Antigravity cleanly.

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
├── app.py                         # HTTP/SSE (:28795), tray, UI, anchored FloatingHudPill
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

Originally inspired by **[`demusraph/antigravity-control-center`](https://github.com/demusraph/antigravity-control-center)** (MIT License) by `@demusraph`, and expanded with a first-page 3-tier Safety Mode selector, opt-in quota monitoring, SQLite WAL token analytics, session/subagent inspection, a Chromium-free anchored floating mini-HUD, and a native installer with SHA-256 verified auto-updates.

Released under the **MIT License** — see [`LICENSE`](LICENSE).
