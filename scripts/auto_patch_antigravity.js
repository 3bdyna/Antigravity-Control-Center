const fs = require('fs');

const path = require('path');

const os = require('os');

const { execSync } = require('child_process');



const ASAR_PATH = path.join(process.env.LOCALAPPDATA || '', 'Programs', 'Antigravity', 'resources', 'app.asar');

const UNPACKED_PATH = path.join(process.env.LOCALAPPDATA || '', 'Programs', 'Antigravity', 'resources', 'app.asar.unpacked');

const UPDATER_DIR = path.join(process.env.LOCALAPPDATA || '', 'antigravity-updater');

const MARKER = 'initAntigravityQuotaIndicator';

// Staging + lock live in Control Center's own user state dir, never inside Antigravity's resources/ dir.
const SWITCHER_STATE_DIR = path.join(os.homedir(), '.gemini', 'antigravity-switcher');
const STAGE_DIR = path.join(SWITCHER_STATE_DIR, 'asar_stage');
const STAGED_ASAR_PATH = path.join(STAGE_DIR, 'app.asar.staged');
const STAGED_UNPACKED_PATH = path.join(STAGE_DIR, 'app.asar.staged.unpacked');
const STAGE_META_PATH = path.join(STAGE_DIR, 'stage_meta.json');
const PATCH_LOCK_PATH = path.join(SWITCHER_STATE_DIR, 'asar_patch.lock');

// Optional path overrides (env or explicit function options) so unit tests can use temp paths
// without ever touching a real Antigravity install. Defaults always remain the constants above.
function _paths(overrides) {
    const o = overrides || {};
    const asarPath = o.asarPath || process.env.AG_ASAR_PATH || ASAR_PATH;
    const unpackedPath = o.unpackedPath || process.env.AG_ASAR_UNPACKED || UNPACKED_PATH;
    const stageDir = o.stageDir || process.env.AG_ASAR_STAGE_DIR || STAGE_DIR;
    const stagedAsarPath = o.stagedAsarPath || path.join(stageDir, 'app.asar.staged');
    const stagedUnpackedPath = o.stagedUnpackedPath || path.join(stageDir, 'app.asar.staged.unpacked');
    const stageMetaPath = o.stageMetaPath || path.join(stageDir, 'stage_meta.json');
    const lockPath = o.lockPath || process.env.AG_ASAR_LOCK || PATCH_LOCK_PATH;
    return { asarPath, unpackedPath, stageDir, stagedAsarPath, stagedUnpackedPath, stageMetaPath, lockPath };
}

function _ensureDir(dirPath) {
    try {
        fs.mkdirSync(dirPath, { recursive: true });
    } catch (err) {
        if (!err || err.code !== 'EEXIST') throw err;
    }
}

function _cleanStageDir(p) {
    try {
        if (fs.existsSync(p.stagedAsarPath)) fs.rmSync(p.stagedAsarPath, { force: true });
        if (fs.existsSync(p.stagedUnpackedPath)) fs.rmSync(p.stagedUnpackedPath, { recursive: true, force: true });
        if (fs.existsSync(p.stageMetaPath)) fs.rmSync(p.stageMetaPath, { force: true });
    } catch (_) {}
    try {
        if (fs.existsSync(p.stageDir) && fs.readdirSync(p.stageDir).length === 0) {
            fs.rmdirSync(p.stageDir);
        }
    } catch (_) {}
}



function isBufferPatched(buf) {
    if (!buf) return false;
    return buf.includes(Buffer.from(MARKER)) &&
           buf.includes(Buffer.from('lastValidStatus')) &&
           buf.includes(Buffer.from('control-center:ensure-daemon')) &&
           buf.includes(Buffer.from('ag-swiss-ui-v5')) &&
           buf.includes(Buffer.from('.updating.lock')) &&
           !buf.includes(Buffer.from("'http://127.0.0.1:28795/'"));
}



function isAlreadyPatched(overrides) {
    const p = _paths(overrides);

    if (!fs.existsSync(p.asarPath)) return false;

    try {

        return isBufferPatched(fs.readFileSync(p.asarPath));

    } catch (e) {

        return false;

    }

}



function cleanUpdaterCache() {
    // Preserved for official Google Antigravity auto-updates. Never delete updater files.
    return;
}



const PRELOAD_INJECTION = `

// --- Antigravity Active Account Quota Top-Bar Indicator ---

(function initAntigravityQuotaIndicator() {
    const UI_VERSION = 'ag-swiss-ui-v5';
    window.__agQuotaIndicatorRunning = true;

    function quotaColor(val) {

        if (val === null || val === undefined || isNaN(val)) return '#f2f0ea';

        if (val >= 50) return '#52c47e';

        if (val >= 20) return '#d9a043';

        return '#e55333';

    }



    async function openControlCenter(e) {

        if (e) {

            e.stopPropagation();

            e.preventDefault();

        }

        if (window.__agOpeningCC && (Date.now() - window.__agOpeningCC < 600)) {
            return;
        }
        window.__agOpeningCC = Date.now();

        const btn = document.getElementById('ag-btn-control-center');

        if (btn) {

            btn.style.transform = 'scale(0.92)';

            setTimeout(() => { btn.style.transform = 'scale(1)'; }, 150);

        }

        // 1. Direct daemon API call to show/restore native GUI
        try {
            const resp = await fetch('http://127.0.0.1:28795/api/open-ui', { cache: 'no-store' });
            if (resp && resp.ok) return;
        } catch (_) {}

        // 2. Main process IPC handler (spawns native exe directly, never opens a browser tab)
        try {
            if (typeof electron_1 !== 'undefined' && electron_1.ipcRenderer) {
                const opened = await electron_1.ipcRenderer.invoke('control-center:open');
                if (opened) return;
            }
        } catch (_) {}

        // 3. Fallback: launch native Control Center via registered Windows URL protocol (never opens a browser tab)
        try {
            if (typeof electron_1 !== 'undefined' && electron_1.ipcRenderer) {
                await electron_1.ipcRenderer.invoke('shell:open-external', 'antigravity-cc://open');
            }
        } catch (_) {}

    }



    function ensureStyles() {

        let style = document.getElementById('ag-quota-styles');

        if (style && style.dataset.uiVersion === UI_VERSION) return;

        if (!style) {

            style = document.createElement('style');

            style.id = 'ag-quota-styles';

            const target = document.head || document.documentElement;

            if (target) target.appendChild(style);

        }

        style.dataset.uiVersion = UI_VERSION;

        style.textContent = \`

            /* Window Draggable Titlebar & Topbar Areas */

            [class*="@container/titlebar"],

            .shrink-0:has(> [class*="@container/titlebar"]),

            .bg-sidebar > .shrink-0,

            #ag-quota-pill {

                -webkit-app-region: drag !important;

            }



            /* Interactive Elements inside Draggable Areas */

            [class*="@container/titlebar"] button,

            [class*="@container/titlebar"] input,

            [class*="@container/titlebar"] a,

            [class*="@container/titlebar"] [role="button"],

            [class*="@container/titlebar"] [class*="cursor-pointer"],

            .bg-sidebar > .shrink-0 button,

            .bg-sidebar > .shrink-0 [role="button"],

            #ag-btn-control-center,

            [style*="no-drag"] {

                -webkit-app-region: no-drag !important;

            }



            #ag-quota-pill {

                white-space: nowrap !important;

                flex-wrap: nowrap !important;

                overflow: hidden !important;

                transition: background 0.15s ease, border-color 0.15s ease, opacity 0.15s ease;

            }

            #ag-quota-pill > *,

            #ag-quota-pill span,

            #ag-quota-pill div,

            #ag-quota-pill button {

                white-space: nowrap !important;

                flex-shrink: 0;

            }

            .ag-badge-5h {

                display: inline-flex;

                align-items: center;

                gap: 4px;

                background: transparent;

                border: none;

                padding: 0;

                font-family: "IBM Plex Mono", "Cascadia Mono", Consolas, monospace;

                font-variant-numeric: tabular-nums;

            }

            .ag-badge-wk {

                display: inline-flex;

                align-items: center;

                gap: 3px;

                background: transparent;

                border: none;

                padding: 0 0 0 4px;

                font-family: "IBM Plex Mono", "Cascadia Mono", Consolas, monospace;

                font-variant-numeric: tabular-nums;

            }

            #ag-btn-control-center {

                display: inline-flex;

                align-items: center;

                gap: 4px;

                background: rgba(255, 255, 255, 0.04);

                border: 1px solid transparent;

                border-radius: 4px;

                color: #a8a59c;

                font-family: inherit;

                font-size: 10.5px;

                font-weight: 500;

                letter-spacing: 0.01em;

                text-transform: none;

                height: 16px;

                padding: 0 6px;

                cursor: pointer;

                -webkit-app-region: no-drag;

                pointer-events: auto;

                outline: none;

                transition: background 0.12s ease, color 0.12s ease, border-color 0.12s ease;

            }

            #ag-btn-control-center:hover {

                background: rgba(255, 255, 255, 0.09) !important;

                border-color: rgba(229, 83, 51, 0.55) !important;

                color: #f2f0ea !important;

            }

            #ag-btn-control-center:hover svg {

                color: #e55333;

            }

            /* Progressive Responsive Tiers (driven by real titlebar free-space measurement) */

            #ag-quota-pill[data-ag-tier="no-wk"] .ag-badge-wk {

                display: none !important;

            }

            #ag-quota-pill[data-ag-tier="compact-btn"] {

                gap: 6px !important;

                padding: 0 4px 0 7px !important;

            }

            #ag-quota-pill[data-ag-tier="compact-btn"] .ag-badge-wk,

            #ag-quota-pill[data-ag-tier="compact-btn"] .ag-btn-text {

                display: none !important;

            }

            #ag-quota-pill[data-ag-tier="compact-btn"] .ag-acct-text {

                max-width: 68px !important;

            }

            #ag-quota-pill[data-ag-tier="compact-btn"] #ag-btn-control-center {

                padding: 0 5px !important;

            }

            #ag-quota-pill[data-ag-tier="no-acct"] {

                gap: 6px !important;

                padding: 0 4px 0 7px !important;

            }

            #ag-quota-pill[data-ag-tier="no-acct"] .ag-badge-wk,

            #ag-quota-pill[data-ag-tier="no-acct"] .ag-btn-text,

            #ag-quota-pill[data-ag-tier="no-acct"] .ag-acct-text,

            #ag-quota-pill[data-ag-tier="no-acct"] .ag-sep-acct {

                display: none !important;

            }

            #ag-quota-pill[data-ag-tier="no-acct"] #ag-btn-control-center {

                padding: 0 5px !important;

            }

            #ag-quota-pill[data-ag-tier="minimal"] {

                gap: 5px !important;

                padding: 0 4px 0 6px !important;

            }

            #ag-quota-pill[data-ag-tier="minimal"] .ag-badge-wk,

            #ag-quota-pill[data-ag-tier="minimal"] .ag-btn-text,

            #ag-quota-pill[data-ag-tier="minimal"] .ag-acct-text,

            #ag-quota-pill[data-ag-tier="minimal"] .ag-sep-acct,

            #ag-quota-pill[data-ag-tier="minimal"] .ag-delta-5h {

                display: none !important;

            }

            #ag-quota-pill[data-ag-tier="minimal"] .ag-seg {

                gap: 3px !important;

            }

            #ag-quota-pill[data-ag-tier="minimal"] #ag-btn-control-center {

                padding: 0 5px !important;

            }

            #ag-quota-pill[data-ag-tier="hidden"] {

                display: none !important;

            }

        \`;

    }



    const LAYOUT_TIERS = ['full', 'no-wk', 'compact-btn', 'no-acct', 'minimal'];
    let renderSeq = 0;

    function getTitlebarBounds() {
        const vw = window.innerWidth || document.documentElement.clientWidth || 0;
        const MARGIN = 12;
        let leftEdge = 294;
        let rightEdge = vw - 142;

        try {
            if (navigator.windowControlsOverlay && navigator.windowControlsOverlay.visible) {
                const rect = navigator.windowControlsOverlay.getTitlebarAreaRect();
                if (rect && rect.width > 0) {
                    rightEdge = Math.min(rightEdge, rect.x + rect.width);
                }
            }
        } catch (_) {}

        try {
            const pill = document.getElementById('ag-quota-pill');
            const candidates = document.querySelectorAll(
                '[role="menuitem"], [role="menubar"] > *, .menubar-menu-button, [class*="@container/titlebar"] button, [class*="@container/titlebar"] [role="button"], [class*="@container/titlebar"] a'
            );
            let measuredLeftMax = 0;
            let measuredRightMin = vw;
            const leftScanLimit = Math.min(480, vw * 0.6);
            for (let i = 0; i < candidates.length; i++) {
                const node = candidates[i];
                if (pill && (node === pill || pill.contains(node))) continue;
                const r = node.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0 || r.top < -2 || r.top > 36 || r.bottom > 48) continue;
                if (r.width > 180) continue;
                if (r.left < leftScanLimit && r.right < leftScanLimit) {
                    if (r.right > measuredLeftMax) measuredLeftMax = r.right;
                }
                if (r.left > vw - 240 && r.right <= vw + 2) {
                    if (r.left < measuredRightMin) measuredRightMin = r.left;
                }
            }
            if (measuredLeftMax > 0) {
                leftEdge = Math.max(leftEdge, measuredLeftMax);
            }
            if (measuredRightMin < vw - 10) {
                rightEdge = Math.min(rightEdge, measuredRightMin);
            }
        } catch (_) {}

        const leftBound = Math.ceil(leftEdge + MARGIN);
        const rightBound = Math.floor(rightEdge - MARGIN);
        return {
            vw,
            leftBound,
            rightBound,
            availW: Math.max(0, rightBound - leftBound)
        };
    }

    function layoutPill(pill, force) {
        if (!pill) pill = document.getElementById('ag-quota-pill');
        if (!pill) return;

        const bounds = getTitlebarBounds();
        const availW = bounds.availW;
        const key = bounds.vw + '|' + bounds.leftBound + '|' + bounds.rightBound + '|' + renderSeq;
        if (!force && pill.dataset.layoutKey === key) return;

        if (availW < 120) {
            pill.dataset.agTier = 'hidden';
            pill.dataset.layoutKey = key;
            return;
        }

        const prevVis = pill.style.visibility;
        pill.style.visibility = 'hidden';
        pill.style.maxWidth = 'none';

        let chosenTier = 'hidden';
        let chosenWidth = 0;
        for (let i = 0; i < LAYOUT_TIERS.length; i++) {
            const tier = LAYOUT_TIERS[i];
            pill.dataset.agTier = tier;
            const w = Math.ceil(pill.getBoundingClientRect().width);
            if (w > 0 && w <= availW) {
                chosenTier = tier;
                chosenWidth = w;
                break;
            }
        }

        pill.dataset.agTier = chosenTier;
        if (chosenTier !== 'hidden') {
            const idealCenter = bounds.leftBound + (availW / 2);
            const halfW = chosenWidth / 2;
            const clampedCenter = Math.max(bounds.leftBound + halfW, Math.min(bounds.rightBound - halfW, idealCenter));
            pill.style.left = Math.round(clampedCenter) + 'px';
            pill.style.maxWidth = availW + 'px';
        }
        pill.style.visibility = prevVis || '';
        pill.dataset.layoutKey = key;
    }

    function bindResizeLayout() {
        if (window.__agResizeListener) {
            window.removeEventListener('resize', window.__agResizeListener);
        }
        let rafId = 0;
        window.__agResizeListener = () => {
            if (rafId) return;
            rafId = requestAnimationFrame(() => {
                rafId = 0;
                layoutPill(null, false);
            });
        };
        window.addEventListener('resize', window.__agResizeListener);
    }



    function ensurePillElement() {

        ensureStyles();

        let el = document.getElementById('ag-quota-pill');

        if (!document.body) return null;

        if (el && document.body.contains(el) && el.dataset.uiVersion === UI_VERSION) {

            layoutPill(el, false);

            return el;

        }

        if (!el) {

            el = document.createElement('div');

            el.id = 'ag-quota-pill';

        }

        if (el.dataset.uiVersion !== UI_VERSION) {

            el.style.cssText = [

                'position: fixed',

                'top: 5px',

                'left: calc(50vw + 76px)',

                'transform: translateX(-50%)',

                'height: 22px',

                'z-index: 99999',

                'user-select: none',

                'display: inline-flex',

                'align-items: center',

                'flex-wrap: nowrap',

                'white-space: nowrap',

                'overflow: hidden',

                'gap: 8px',

                'padding: 0 4px 0 8px',

                'border-radius: 5px',

                'background: rgba(255, 255, 255, 0.03)',

                'border: 1px solid rgba(255, 255, 255, 0.07)',

                'color: #a8a59c',

                'font-family: "Inter", "Segoe UI", -apple-system, BlinkMacSystemFont, sans-serif',

                'font-size: 11px',

                'line-height: 1',

                'cursor: pointer',

                'transition: background 0.15s ease, border-color 0.15s ease, opacity 0.15s ease',

                'box-sizing: border-box',

                'pointer-events: auto'

            ].join(';') + ';';

            el.dataset.uiVersion = UI_VERSION;

            delete el.dataset.layoutKey;

        }

        if (!el.dataset.listenersBound) {

            el.dataset.listenersBound = 'true';

            el.addEventListener('mouseenter', () => {

                el.style.background = 'rgba(255, 255, 255, 0.06)';

                el.style.borderColor = 'rgba(255, 255, 255, 0.13)';

            });

            el.addEventListener('mouseleave', () => {

                el.style.background = 'rgba(255, 255, 255, 0.03)';

                el.style.borderColor = 'rgba(255, 255, 255, 0.07)';

            });

            el.addEventListener('click', (e) => {

                openControlCenter(e);

            });

        }

        if (!document.body.contains(el)) {

            document.body.appendChild(el);

        }

        layoutPill(el, false);

        return el;

    }



    let lastValidStatus = window.__agLastValidStatus || null;
    let isFetching = false;
    let lastEnsureDaemonCall = 0;

    function triggerEnsureDaemon() {
        const now = Date.now();
        if (now - lastEnsureDaemonCall < 10000) return;
        lastEnsureDaemonCall = now;
        try {
            if (typeof electron_1 !== 'undefined' && electron_1.ipcRenderer) {
                electron_1.ipcRenderer.invoke('control-center:ensure-daemon').catch(() => {});
            }
        } catch (_) {}
    }

    async function updateQuota() {
        if (isFetching) return;
        isFetching = true;
        try {
            let status = null;

            // 1. Live status from Control Center daemon
            try {
                const resp = await fetch('http://127.0.0.1:28795/api/status', { cache: 'no-store' });
                if (resp && resp.ok) {
                    const data = await resp.json();
                    if (data && data.active) {
                        status = data;
                        lastValidStatus = data;
                        window.__agLastValidStatus = data;
                    }
                }
            } catch (_) {
                triggerEnsureDaemon();
            }

            // 2. In-memory cache continuity: if daemon is busy/refreshing, never flip to old stale accounts
            if (!status && lastValidStatus) {
                status = lastValidStatus;
            }

            const pill = ensurePillElement();
            if (!pill) return;

            const controlBtnHtml = [
                '<button id="ag-btn-control-center" title="Click to open Antigravity Control Center">',
                '  <svg width="10" height="10" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="square" aria-hidden="true" style="flex-shrink:0;">',
                '    <line x1="2" y1="4" x2="14" y2="4"></line>',
                '    <circle cx="5.5" cy="4" r="1.5" fill="none"></circle>',
                '    <line x1="2" y1="8" x2="14" y2="8"></line>',
                '    <circle cx="10.5" cy="8" r="1.5" fill="none"></circle>',
                '    <line x1="2" y1="12" x2="14" y2="12"></line>',
                '    <circle cx="6.5" cy="12" r="1.5" fill="none"></circle>',
                '  </svg>',
                '  <span class="ag-btn-text">Control</span>',
                '</button>'
            ].join('');

            if (!status || !status.active) {
                if (pill.dataset.hasRendered === 'true' && pill.dataset.renderedUiVersion === UI_VERSION) {
                    return;
                }
                pill.dataset.renderedUiVersion = UI_VERSION;
                pill.innerHTML = [
                    '<span style="width:5px;height:5px;border-radius:50%;background:#d9a043;flex-shrink:0;display:inline-block;"></span>',
                    '<span class="ag-acct-text" style="color:#a8a59c;font-size:10.5px;font-weight:400;">Syncing</span>',
                    '<span class="ag-sep ag-sep-acct" style="width:1px;height:10px;background:rgba(255,255,255,0.10);flex-shrink:0;"></span>',
                    controlBtnHtml
                ].join('');
                renderSeq++;
                pill.title = 'Antigravity Quota: Waiting for switchboard status...\\nClick [Control] to open Control Center';
                attachButtonHandler();
                layoutPill(pill, true);
                return;
            }

            pill.dataset.hasRendered = 'true';
            pill.dataset.renderedUiVersion = UI_VERSION;



            const activeAccount = status.active;

            const shortName = activeAccount.includes('@') ? activeAccount.split('@')[0] : activeAccount;

            const quotaData = (status.quotas && status.quotas[activeAccount]) ? status.quotas[activeAccount] : null;



            let gemini5h = null;

            let gemini5hDelta = '';

            let geminiWeekly = null;

            let geminiWeeklyDelta = '';



            let claude5h = null;

            let claude5hDelta = '';

            let claudeWeekly = null;

            let claudeWeeklyDelta = '';



            if (quotaData) {

                if (quotaData.gemini) {

                    if (quotaData.gemini['5h']) {

                        gemini5h = quotaData.gemini['5h'].remaining;

                        gemini5hDelta = quotaData.gemini['5h'].resetDelta || '';

                    }

                    if (quotaData.gemini['weekly']) {

                        geminiWeekly = quotaData.gemini['weekly'].remaining;

                        geminiWeeklyDelta = quotaData.gemini['weekly'].resetDelta || '';

                    }

                }

                if (quotaData.claude) {

                    if (quotaData.claude['5h']) {

                        claude5h = quotaData.claude['5h'].remaining;

                        claude5hDelta = quotaData.claude['5h'].resetDelta || '';

                    }

                    if (quotaData.claude['weekly']) {

                        claudeWeekly = quotaData.claude['weekly'].remaining;

                        claudeWeeklyDelta = quotaData.claude['weekly'].resetDelta || '';

                    }

                }

            } else if (status.gemini !== undefined || status.claude !== undefined) {

                gemini5h = status.gemini;

                claude5h = status.claude;

                gemini5hDelta = status.geminiDelta || '';

                claude5hDelta = status.claudeDelta || '';

                geminiWeekly = status.geminiWeekly ?? null;

                claudeWeekly = status.claudeWeekly ?? null;

                geminiWeeklyDelta = status.geminiWeeklyDelta || '';

                claudeWeeklyDelta = status.claudeWeeklyDelta || '';

            }



            const gColor = quotaColor(gemini5h);

            const cColor = quotaColor(claude5h);



            const gVal = gemini5h !== null ? Math.round(gemini5h) + '%' : '--';

            const cVal = claude5h !== null ? Math.round(claude5h) + '%' : '--';



            const gWVal = geminiWeekly !== null ? Math.round(geminiWeekly) + '%' : '--';

            const cWVal = claudeWeekly !== null ? Math.round(claudeWeekly) + '%' : '--';



            const nextHtml = [

                // Account Badge

                '<span class="ag-acct-wrap" style="display:inline-flex;align-items:center;gap:5px;flex-shrink:0;">',

                '  <span style="width:5px;height:5px;border-radius:50%;background:#52c47e;flex-shrink:0;display:inline-block;"></span>',

                '  <span class="ag-acct-text" style="max-width:96px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:inline-block;vertical-align:middle;color:#d6d3cb;font-weight:400;">' + shortName + '</span>',

                '</span>',

                '<span class="ag-sep ag-sep-acct" style="width:1px;height:10px;background:rgba(255,255,255,0.10);flex-shrink:0;"></span>',



                // Gemini Segment

                '<div class="ag-seg" style="display:inline-flex;align-items:center;gap:5px;flex-shrink:0;">',

                '  <span style="font-family:&quot;IBM Plex Mono&quot;,&quot;Cascadia Mono&quot;,Consolas,monospace;font-size:10.5px;font-weight:600;color:#a8a59c;">G</span>',

                '  <span class="ag-badge-5h" title="Gemini 5h cycle remaining">',

                '    <span style="font-weight:600;color:' + gColor + ';font-size:11px;">' + gVal + '</span>',

                '    <span class="ag-delta-5h" style="color:#b8b4aa;font-size:10.5px;font-weight:400;">' + (gemini5hDelta || '--') + '</span>',

                '  </span>',

                '  <span class="ag-badge-wk" title="Gemini Weekly quota remaining">',

                '    <span style="color:#9c988e;font-size:10px;font-weight:600;">W</span>',

                '    <span style="font-weight:600;color:#e6e3db;font-size:11px;">' + gWVal + '</span>',

                '    <span style="color:#b8b4aa;font-size:10.5px;font-weight:400;">' + (geminiWeeklyDelta || '--') + '</span>',

                '  </span>',

                '</div>',

                '<span class="ag-sep" style="width:1px;height:10px;background:rgba(255,255,255,0.10);flex-shrink:0;"></span>',



                // Claude Segment

                '<div class="ag-seg" style="display:inline-flex;align-items:center;gap:5px;flex-shrink:0;">',

                '  <span style="font-family:&quot;IBM Plex Mono&quot;,&quot;Cascadia Mono&quot;,Consolas,monospace;font-size:10.5px;font-weight:600;color:#a8a59c;">C</span>',

                '  <span class="ag-badge-5h" title="Claude 5h cycle remaining">',

                '    <span style="font-weight:600;color:' + cColor + ';font-size:11px;">' + cVal + '</span>',

                '    <span class="ag-delta-5h" style="color:#b8b4aa;font-size:10.5px;font-weight:400;">' + (claude5hDelta || '--') + '</span>',

                '  </span>',

                '  <span class="ag-badge-wk" title="Claude Weekly quota remaining">',

                '    <span style="color:#9c988e;font-size:10px;font-weight:600;">W</span>',

                '    <span style="font-weight:600;color:#e6e3db;font-size:11px;">' + cWVal + '</span>',

                '    <span style="color:#b8b4aa;font-size:10.5px;font-weight:400;">' + (claudeWeeklyDelta || '--') + '</span>',

                '  </span>',

                '</div>',

                '<span class="ag-sep" style="width:1px;height:10px;background:rgba(255,255,255,0.10);flex-shrink:0;"></span>',



                // Control Center Button

                controlBtnHtml

            ].join('');

            if (pill.dataset.lastHtml !== nextHtml) {
                pill.innerHTML = nextHtml;
                pill.dataset.lastHtml = nextHtml;
                renderSeq++;
            }



            let tip = 'Active Account: ' + activeAccount + '\\n';

            if (gemini5h !== null) tip += '• Gemini (5h cycle): ' + gemini5h.toFixed(1) + '% (Resets in ' + (gemini5hDelta || 'N/A') + ')\\n';

            if (geminiWeekly !== null) tip += '• Gemini (Weekly): ' + geminiWeekly.toFixed(1) + '% (Resets in ' + (geminiWeeklyDelta || 'N/A') + ')\\n';

            if (claude5h !== null) tip += '• Claude (5h cycle): ' + claude5h.toFixed(1) + '% (Resets in ' + (claude5hDelta || 'N/A') + ')\\n';

            if (claudeWeekly !== null) tip += '• Claude (Weekly): ' + claudeWeekly.toFixed(1) + '% (Resets in ' + (claudeWeeklyDelta || 'N/A') + ')\\n';

            tip += '\\nClick [Control] to open Control Center';



            pill.title = tip;
            attachButtonHandler();
            layoutPill(pill, false);
        } catch (_) {}
        finally {
            isFetching = false;
        }
    }

    window.__agUpdateQuota = updateQuota;



    function attachButtonHandler() {

        const btn = document.getElementById('ag-btn-control-center');

        if (btn && !btn.dataset.bound) {

            btn.dataset.bound = 'true';

            btn.addEventListener('click', (e) => {

                openControlCenter(e);

            });

        }

    }



    function startMonitor() {
        triggerEnsureDaemon();
        bindResizeLayout();
        ensurePillElement();
        updateQuota();
        if (window.__agQuotaInterval) clearInterval(window.__agQuotaInterval);
        if (window.__agPillInterval) clearInterval(window.__agPillInterval);
        window.__agQuotaInterval = setInterval(updateQuota, 4000);
        window.__agPillInterval = setInterval(ensurePillElement, 2000);
    }



    if (document.readyState === 'loading') {

        window.addEventListener('DOMContentLoaded', startMonitor);

    } else {

        startMonitor();

    }

})();

`;



function _patchExtractedDir(tempDir) {

        // 2. Patch preload.js

        const preloadPath = path.join(tempDir, 'dist', 'preload.js');

        if (!fs.existsSync(preloadPath)) {
            throw new Error('dist/preload.js not found inside app.asar');
        }

        let preloadContent = fs.readFileSync(preloadPath, 'utf8');

        const markerIdx = preloadContent.indexOf('// --- Antigravity Active Account Quota Top-Bar Indicator ---');

        if (markerIdx !== -1) {

            preloadContent = preloadContent.substring(0, markerIdx).trim();

        }

        preloadContent = preloadContent.trim() + '\n\n' + PRELOAD_INJECTION;

        fs.writeFileSync(preloadPath, preloadContent, 'utf8');



        // 3. Patch ipcHandlers.js (auto-launch daemon on Antigravity startup + control-center:open & ensure-daemon handlers)

        const ipcPath = path.join(tempDir, 'dist', 'ipcHandlers.js');

        if (fs.existsSync(ipcPath)) {

            let ipcContent = fs.readFileSync(ipcPath, 'utf8');

            // Remove any older control-center:open snippet if present
            ipcContent = ipcContent.replace(/\/\/ --- Antigravity Control Center Auto-Launch & IPC ---[\s\S]*?\/\/ --- End Antigravity Control Center IPC ---\s*/g, '');

            if (!ipcContent.includes('control-center:ensure-daemon')) {

                const primaryTarget = "electron_1.ipcMain.handle('storage:get-items',";
                const fallbackTarget = "electron_1.ipcMain.handle(";
                const target = ipcContent.includes(primaryTarget)
                    ? primaryTarget
                    : (ipcContent.includes(fallbackTarget) ? fallbackTarget : null);

                if (target) {
                    const injection = [
                        "// --- Antigravity Control Center Auto-Launch & IPC ---",
                        "    const isControlCenterInstallReady = (exePath) => {",
                        "        try {",
                        "            const fsMod = require('fs');",
                        "            const pathMod = require('path');",
                        "            const dir = pathMod.dirname(exePath);",
                        "            const lockPath = pathMod.join(dir, '.updating.lock');",
                        "            if (fsMod.existsSync(lockPath)) {",
                        "                const ageMs = Date.now() - fsMod.statSync(lockPath).mtimeMs;",
                        "                if (ageMs >= 0 && ageMs < 600000) return false;",
                        "            }",
                        "            const internalDir = pathMod.join(dir, '_internal');",
                        "            return fsMod.existsSync(exePath) &&",
                        "                   fsMod.existsSync(pathMod.join(internalDir, 'base_library.zip')) &&",
                        "                   fsMod.existsSync(pathMod.join(internalDir, '_socket.pyd')) &&",
                        "                   fsMod.existsSync(pathMod.join(internalDir, 'python3.dll'));",
                        "        } catch (_) {",
                        "            return false;",
                        "        }",
                        "    };",
                        "    const spawnControlCenter = (args = []) => {",
                        "        try {",
                        "            const { spawn } = require('child_process');",
                        "            const exePath = require('path').join(process.env.LOCALAPPDATA || '', 'Programs', 'AntigravityControlCenter', 'AntigravityControlCenter.exe');",
                        "            if (isControlCenterInstallReady(exePath)) {",
                        "                spawn(exePath, args, {",
                        "                    cwd: require('path').dirname(exePath),",
                        "                    detached: true,",
                        "                    stdio: 'ignore',",
                        "                    windowsHide: true",
                        "                }).unref();",
                        "                return true;",
                        "            }",
                        "        } catch (_) {}",
                        "        return false;",
                        "    };",
                        "    const ensureControlCenterDaemon = async () => {",
                        "        try {",
                        "            const r = await fetch('http://127.0.0.1:28795/api/ping', { signal: AbortSignal.timeout(800) });",
                        "            if (r && r.ok) return true;",
                        "        } catch (_) {}",
                        "        return spawnControlCenter(['--daemon']);",
                        "    };",
                        "    ensureControlCenterDaemon();",
                        "    electron_1.ipcMain.removeHandler?.('control-center:ensure-daemon');",
                        "    electron_1.ipcMain.handle('control-center:ensure-daemon', async () => {",
                        "        return await ensureControlCenterDaemon();",
                        "    });",
                        "    electron_1.ipcMain.removeHandler?.('control-center:open');",
                        "    electron_1.ipcMain.handle('control-center:open', async () => {",
                        "        try {",
                        "            const r = await fetch('http://127.0.0.1:28795/api/open-ui', { signal: AbortSignal.timeout(1500) });",
                        "            if (r && r.ok) return true;",
                        "        } catch (_) {}",
                        "        return spawnControlCenter([]);",
                        "    });",
                        "    // --- End Antigravity Control Center IPC ---",
                        "    " + target
                    ].join('\n');

                    ipcContent = ipcContent.replace(target, injection);

                    fs.writeFileSync(ipcPath, ipcContent, 'utf8');
                } else {
                    console.warn('[AutoPatcher] Warning: ipcMain.handle anchor not found in dist/ipcHandlers.js');
                }

            }

        }

}



// --- ASAR format helpers (pure Node.js Chromium Pickle parsing) ---

function readAsarHeader(asarPath) {
    const fd = fs.openSync(asarPath, 'r');
    try {
        const sizeBuf = Buffer.alloc(16);
        fs.readSync(fd, sizeBuf, 0, 16, 0);
        const headerSize = sizeBuf.readUInt32LE(4);
        const strLen = sizeBuf.readUInt32LE(12);
        if (!headerSize || !strLen || strLen > 64 * 1024 * 1024) {
            throw new Error('Invalid ASAR header size');
        }
        const strBuf = Buffer.alloc(strLen);
        fs.readSync(fd, strBuf, 0, strLen, 16);
        return JSON.parse(strBuf.toString('utf8'));
    } finally {
        try { fs.closeSync(fd); } catch (_) {}
    }
}

function _walkAsarFiles(node, prefix, out) {
    const files = (node && node.files) || {};
    for (const name of Object.keys(files)) {
        const entry = files[name] || {};
        const rel = prefix ? prefix + '/' + name : name;
        if (entry.files) {
            _walkAsarFiles(entry, rel, out);
        } else {
            out.push({ path: rel, unpacked: entry.unpacked === true });
        }
    }
}

function _getAsarEntry(header, relPath) {
    const parts = String(relPath || '').split('/').filter(Boolean);
    let node = header;
    for (const part of parts) {
        if (!node || !node.files || !node.files[part]) return null;
        node = node.files[part];
    }
    return node || null;
}

function _listRelativeFiles(rootDir) {
    const out = [];
    try {
        const walk = (dir, prefix) => {
            const entries = fs.readdirSync(dir, { withFileTypes: true });
            for (const entry of entries) {
                const rel = prefix ? prefix + '/' + entry.name : entry.name;
                if (entry.isDirectory()) {
                    walk(path.join(dir, entry.name), rel);
                } else {
                    out.push(rel);
                }
            }
        };
        if (fs.existsSync(rootDir)) walk(rootDir, '');
    } catch (_) {}
    return out;
}

function collectUnpackedSpecs(header, options) {
    const opts = options || {};
    const p = _paths(opts);
    const unpackedPath = opts.unpackedPath || p.unpackedPath;
    const tempDir = opts.tempDir || null;

    const allFiles = [];
    _walkAsarFiles(header, '', allFiles);
    const allPaths = new Set(allFiles.map((f) => f.path));
    const unpackedSet = new Set();
    for (const f of allFiles) {
        if (f.unpacked) unpackedSet.add(f.path);
    }

    // Preserve anything already unpacked on disk (fixes icon.ico losing its unpacked flag).
    if (unpackedPath && fs.existsSync(unpackedPath)) {
        for (const rel of _listRelativeFiles(unpackedPath)) {
            if (allPaths.size === 0 || allPaths.has(rel)) {
                if (!tempDir || fs.existsSync(path.join(tempDir, rel))) {
                    unpackedSet.add(rel);
                }
            }
        }
    }

    const unpackedFiles = Array.from(unpackedSet).sort();
    const unpackedLookup = new Set(unpackedFiles);

    // Find topmost directories where every contained file is unpacked.
    const candidates = new Set();
    for (const rel of unpackedFiles) {
        const parts = rel.split('/');
        for (let i = 1; i < parts.length; i++) {
            candidates.add(parts.slice(0, i).join('/'));
        }
    }
    const fullyUnpackedDirs = [];
    for (const dir of candidates) {
        const prefix = dir + '/';
        const under = Array.from(allPaths).filter((f) => f.startsWith(prefix));
        if (under.length > 0 && under.every((f) => unpackedLookup.has(f))) {
            fullyUnpackedDirs.push(dir);
        }
    }
    fullyUnpackedDirs.sort();
    const topDirs = [];
    for (const dir of fullyUnpackedDirs) {
        if (topDirs.some((t) => dir === t || dir.startsWith(t + '/'))) continue;
        topDirs.push(dir);
    }

    // Fallback: always keep the MCP bundle unpacked when it exists in the extracted tree.
    const mcpDir = 'node_modules/chrome-devtools-mcp';
    const mcpCovered = topDirs.some((dir) => mcpDir === dir || mcpDir.startsWith(dir + '/'));
    if (!mcpCovered && tempDir && fs.existsSync(path.join(tempDir, mcpDir))) {
        topDirs.push(mcpDir);
    }

    const standaloneFiles = unpackedFiles.filter((rel) => !topDirs.some((dir) => rel.startsWith(dir + '/')));

    return {
        files: unpackedFiles,
        dirs: topDirs,
        standaloneFiles: standaloneFiles,
    };
}

function _braceList(items) {
    if (!items || items.length === 0) return '';
    if (items.length === 1) return items[0];
    return '{' + items.join(',') + '}';
}

function buildPackArgs(tempDir, patchedAsar, specs) {
    const args = [`"${tempDir}"`, `"${patchedAsar}"`];
    const dirs = (specs && specs.dirs) || [];
    const files = (specs && specs.standaloneFiles) || [];
    if (dirs.length > 0) {
        args.push(`--unpack-dir "${_braceList(dirs)}"`);
    }
    if (files.length > 0) {
        args.push(`--unpack "${_braceList(files)}"`);
    }
    return args;
}

function verifyPatchedAsar(asarPath, expectedUnpackedFiles) {
    try {
        if (!fs.existsSync(asarPath)) return false;
        const stat = fs.statSync(asarPath);
        if (!stat.isFile() || stat.size <= 1024) return false;

        const header = readAsarHeader(asarPath);
        if (!_getAsarEntry(header, 'dist/preload.js')) return false;
        if (!_getAsarEntry(header, 'dist/ipcHandlers.js')) return false;
        if (!isBufferPatched(fs.readFileSync(asarPath))) return false;

        const required = expectedUnpackedFiles || [];
        for (const rel of required) {
            const entry = _getAsarEntry(header, rel);
            if (!entry) continue;
            if (entry.unpacked !== true) {
                console.warn('[AutoPatcher] Verification: expected unpacked file was packed: ' + rel);
                return false;
            }
        }
        return true;
    } catch (err) {
        console.warn('[AutoPatcher] Verification failed for ' + asarPath + ': ' + (err && err.message));
        return false;
    }
}



function isAntigravityProcessRunning() {
    if (process.platform !== 'win32') return false;
    try {
        const out = execSync('tasklist /FI "IMAGENAME eq Antigravity.exe" /NH', {
            encoding: 'utf8',
            windowsHide: true,
            timeout: 4000,
        });
        return /antigravity\.exe/i.test(out || '');
    } catch (err) {
        // Fail safe: if we cannot detect processes, never risk clobbering a live app.asar.
        console.warn('[AutoPatcher] Process detection failed; assuming Antigravity is running:', err && err.message);
        return true;
    }
}

function stagePatch(force = false, overrides) {
    const p = _paths(overrides);

    if (!fs.existsSync(p.asarPath)) {
        console.error('[AutoPatcher] Antigravity app.asar not found at: ' + p.asarPath);
        return { ok: false, status: 'missing' };
    }

    if (!force && isAlreadyPatched({ asarPath: p.asarPath })) {
        _cleanStageDir(p);
        console.log('[AutoPatcher] Already patched. Nothing to do.');
        return { ok: true, status: 'already_patched' };
    }

    let stat;
    try {
        stat = fs.statSync(p.asarPath);
    } catch (err) {
        console.error('[AutoPatcher] Could not stat app.asar:', err && err.message);
        return { ok: false, status: 'error' };
    }
    const sourceMtimeMs = stat.mtimeMs;
    const sourceSize = stat.size;

    // Reuse a still-valid staged build from a previous run.
    if (!force && fs.existsSync(p.stageMetaPath) && fs.existsSync(p.stagedAsarPath)) {
        try {
            const prev = JSON.parse(fs.readFileSync(p.stageMetaPath, 'utf8'));
            if (prev &&
                Math.abs(Number(prev.sourceMtimeMs) - sourceMtimeMs) < 2 &&
                Number(prev.sourceSize) === sourceSize &&
                verifyPatchedAsar(p.stagedAsarPath)) {
                console.log('[AutoPatcher] Staged patch already ready.');
                return { ok: true, status: 'staged' };
            }
        } catch (_) {}
    }

    console.log('[AutoPatcher] Applying beautiful micro-badge top-bar patch...');

    const tempDir = path.join(os.tmpdir(), 'ag_asar_patch_' + Date.now() + '_' + process.pid);
    const patchedAsar = path.join(os.tmpdir(), 'patched_app_' + Date.now() + '_' + process.pid + '.asar');

    try {
        _cleanStageDir(p);
        _ensureDir(p.stageDir);

        // 1. Extract (strictly read-only on the live app.asar)
        execSync(`npx --yes asar extract "${p.asarPath}" "${tempDir}"`, { stdio: 'ignore', windowsHide: true, timeout: 45000 });

        // 2. + 3. Patch preload.js and ipcHandlers.js in the extracted tree
        _patchExtractedDir(tempDir);

        // 4. Repack, preserving every unpacked dir + file discovered from the header/disk
        const header = readAsarHeader(p.asarPath);
        const specs = collectUnpackedSpecs(header, { unpackedPath: p.unpackedPath, tempDir: tempDir });
        const packArgs = buildPackArgs(tempDir, patchedAsar, specs);
        execSync(`npx --yes asar pack ${packArgs.join(' ')}`, { stdio: 'ignore', windowsHide: true, timeout: 45000 });

        if (!verifyPatchedAsar(patchedAsar, specs.files)) {
            throw new Error('Staged app.asar failed verification');
        }

        // 5. Move the verified build into the staging area (never touch the live app.asar)
        fs.copyFileSync(patchedAsar, p.stagedAsarPath);
        const patchedUnpacked = patchedAsar + '.unpacked';
        if (fs.existsSync(patchedUnpacked)) {
            try { fs.rmSync(p.stagedUnpackedPath, { recursive: true, force: true }); } catch (_) {}
            fs.cpSync(patchedUnpacked, p.stagedUnpackedPath, { recursive: true, force: true });
        }

        fs.writeFileSync(
            p.stageMetaPath,
            JSON.stringify({ sourceMtimeMs: sourceMtimeMs, sourceSize: sourceSize, createdAt: Date.now() }, null, 2),
            'utf8'
        );

        cleanUpdaterCache();
        console.log('[AutoPatcher] Successfully staged patched Antigravity app.asar!');
        return { ok: true, status: 'staged' };
    } catch (err) {
        console.error('[AutoPatcher] Patching failed:', err && err.message);
        _cleanStageDir(p);
        return { ok: false, status: 'error' };
    } finally {
        try {
            if (fs.existsSync(tempDir)) fs.rmSync(tempDir, { recursive: true, force: true });
            if (fs.existsSync(patchedAsar)) fs.rmSync(patchedAsar, { force: true });
            const pUnpacked = patchedAsar + '.unpacked';
            if (fs.existsSync(pUnpacked)) fs.rmSync(pUnpacked, { recursive: true, force: true });
        } catch (_) {}
    }
}

function applyStagedPatch(overrides) {
    const p = _paths(overrides);

    if (isAntigravityProcessRunning()) {
        console.error('[AutoPatcher] Refusing to overwrite app.asar while Antigravity.exe is running.');
        return false;
    }

    if (!fs.existsSync(p.asarPath)) {
        console.error('[AutoPatcher] Antigravity app.asar not found at: ' + p.asarPath);
        return false;
    }

    if (isAlreadyPatched({ asarPath: p.asarPath })) {
        _cleanStageDir(p);
        console.log('[AutoPatcher] Already patched. Nothing to do.');
        return true;
    }

    if (!fs.existsSync(p.stageMetaPath) || !fs.existsSync(p.stagedAsarPath)) {
        console.error('[AutoPatcher] No staged patch available to apply.');
        return false;
    }

    let meta = null;
    try {
        meta = JSON.parse(fs.readFileSync(p.stageMetaPath, 'utf8'));
    } catch (_) {
        meta = null;
    }

    let stat;
    try {
        stat = fs.statSync(p.asarPath);
    } catch (err) {
        console.error('[AutoPatcher] Could not stat app.asar:', err && err.message);
        return false;
    }

    const fresh = meta &&
        Math.abs(Number(meta.sourceMtimeMs) - stat.mtimeMs) < 2 &&
        Number(meta.sourceSize) === stat.size;
    if (!fresh) {
        _cleanStageDir(p);
        console.error('[AutoPatcher] Staged patch is stale (app.asar changed since staging).');
        return false;
    }

    if (!verifyPatchedAsar(p.stagedAsarPath)) {
        _cleanStageDir(p);
        console.error('[AutoPatcher] Staged patch failed verification.');
        return false;
    }

    const tmpTarget = p.asarPath + '.cc-tmp';
    const bakTarget = p.asarPath + '.cc-bak';
    const originalMoved = { value: false };

    try {
        fs.copyFileSync(p.stagedAsarPath, tmpTarget);
        if (!verifyPatchedAsar(tmpTarget)) {
            throw new Error('Temporary asar copy failed verification');
        }

        try { fs.rmSync(bakTarget, { force: true }); } catch (_) {}

        fs.renameSync(p.asarPath, bakTarget);
        originalMoved.value = true;

        try {
            fs.renameSync(tmpTarget, p.asarPath);
        } catch (err) {
            try { fs.renameSync(bakTarget, p.asarPath); } catch (_) {}
            originalMoved.value = false;
            try { fs.rmSync(tmpTarget, { force: true }); } catch (_) {}
            throw err;
        }

        try { fs.rmSync(bakTarget, { force: true }); } catch (_) {}
    } catch (err) {
        if (originalMoved.value) {
            try {
                if (!fs.existsSync(p.asarPath) && fs.existsSync(bakTarget)) {
                    fs.renameSync(bakTarget, p.asarPath);
                }
            } catch (_) {}
        }
        try { fs.rmSync(tmpTarget, { force: true }); } catch (_) {}
        console.error('[AutoPatcher] Applying staged patch failed:', err && err.message);
        return false;
    }

    if (fs.existsSync(p.stagedUnpackedPath)) {
        try {
            fs.cpSync(p.stagedUnpackedPath, p.unpackedPath, { recursive: true, force: true });
        } catch (_) {}
    }

    _cleanStageDir(p);
    cleanUpdaterCache();
    console.log('[AutoPatcher] Successfully patched Antigravity app.asar!');
    return true;
}

function _sleepMs(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

async function withPatchLock(fn, overrides) {
    const p = _paths(overrides);

    try { _ensureDir(path.dirname(p.lockPath)); } catch (_) {}

    const acquire = () => {
        try {
            const fd = fs.openSync(p.lockPath, 'wx');
            try {
                fs.writeSync(fd, JSON.stringify({ pid: process.pid, ts: Date.now() }));
            } finally {
                fs.closeSync(fd);
            }
            return true;
        } catch (err) {
            if (err && err.code === 'EEXIST') return false;
            throw err;
        }
    };

    const isStale = () => {
        try {
            const raw = fs.readFileSync(p.lockPath, 'utf8');
            const info = JSON.parse(raw || '{}');
            const ts = Number(info.ts) || 0;
            if (ts && (Date.now() - ts) > 180000) return true;
            const pid = Number(info.pid) || 0;
            if (pid > 0) {
                try {
                    process.kill(pid, 0);
                } catch (err) {
                    if (err && err.code === 'ESRCH') return true;
                }
            }
            return false;
        } catch (_) {
            return true;
        }
    };

    let acquired = acquire();
    if (!acquired && isStale()) {
        try { fs.unlinkSync(p.lockPath); } catch (_) {}
        acquired = acquire();
    }
    if (!acquired) {
        const deadline = Date.now() + 3000;
        while (Date.now() < deadline && !acquired) {
            await _sleepMs(200);
            acquired = acquire();
            if (!acquired && isStale()) {
                try { fs.unlinkSync(p.lockPath); } catch (_) {}
                acquired = acquire();
            }
        }
    }

    if (!acquired) {
        console.log('[AutoPatcher] Another patch operation is already in progress; skipping.');
        return false;
    }

    try {
        return await fn();
    } finally {
        try { fs.unlinkSync(p.lockPath); } catch (_) {}
    }
}

function applyDiskPatch(force = false, overrides) {
    if (isAntigravityProcessRunning()) {
        console.log('[AutoPatcher] Antigravity is running; staging patch safely without modifying live app.asar.');
        return stagePatch(force, overrides).ok;
    }
    const staged = stagePatch(force, overrides);
    if (!staged.ok) return false;
    if (staged.status === 'already_patched') return true;
    return applyStagedPatch(overrides);
}

async function isAntigravityRunning() {

    const portFile = path.join(process.env.APPDATA, 'Antigravity', 'DevToolsActivePort');

    if (!fs.existsSync(portFile)) return false;

    try {

        const port = fs.readFileSync(portFile, 'utf8').trim().split('\n')[0].trim();

        const resp = await fetch(`http://127.0.0.1:${port}/json`, { signal: AbortSignal.timeout(1500) });

        return resp.ok;

    } catch (_) {

        return false;

    }

}



async function injectLiveCDP() {

    const portFile = path.join(process.env.APPDATA, 'Antigravity', 'DevToolsActivePort');

    if (!fs.existsSync(portFile)) {

        console.log('[AutoPatcher] DevToolsActivePort not found. Antigravity may not be running.');

        return false;

    }



    const DRAG_PERSISTENT_SCRIPT = `

(function installAntigravityDragStyles() {

    function applyStyles() {

        if (!document.getElementById('ag-window-drag-fix')) {

            const style = document.createElement('style');

            style.id = 'ag-window-drag-fix';

            style.textContent = \`

                /* Titlebar & Top Bar Draggable Regions */

                [class*="@container/titlebar"],

                .shrink-0:has(> [class*="@container/titlebar"]),

                .bg-sidebar > .shrink-0,

                #ag-quota-pill {

                    -webkit-app-region: drag !important;

                }



                /* Interactive Controls Inside Titlebar Must Be Clickable */

                [class*="@container/titlebar"] button,

                [class*="@container/titlebar"] input,

                [class*="@container/titlebar"] a,

                [class*="@container/titlebar"] [role="button"],

                [class*="@container/titlebar"] [class*="cursor-pointer"],

                .bg-sidebar > .shrink-0 button,

                .bg-sidebar > .shrink-0 [role="button"],

                #ag-btn-control-center,

                [style*="no-drag"] {

                    -webkit-app-region: no-drag !important;

                }

            \`;

            const root = document.head || document.documentElement;

            if (root) root.appendChild(style);

        }

    }



    if (document.readyState === 'loading') {

        window.addEventListener('DOMContentLoaded', applyStyles);

    } else {

        applyStyles();

    }

    setInterval(applyStyles, 1000);

})();

`;



    try {

        const port = fs.readFileSync(portFile, 'utf8').trim().split('\n')[0].trim();

        const resp = await fetch(`http://127.0.0.1:${port}/json`, { signal: AbortSignal.timeout(2000) });

        if (!resp.ok) return false;

        const targets = await resp.json();

        const pages = targets.filter(t => {
            if (t.type !== 'page' || !t.webSocketDebuggerUrl) return false;
            const u = t.url || '';
            if (u.startsWith('data:') || u.startsWith('about:')) return false;
            if (/^https?:\/\/(?!127\.0\.0\.1|localhost)/i.test(u)) return false;
            return true;
        });

        if (!pages.length) {
            console.log('[AutoPatcher] No active Antigravity page targets found.');
            return false;
        }

        let injected = 0;
        for (const page of pages) {
            await new Promise((resolve) => {
                const ws = new WebSocket(page.webSocketDebuggerUrl);
                ws.onopen = () => {
                    // 1. Invalidate/ensure drag styles immediately
                    ws.send(JSON.stringify({
                        id: 1,
                        method: 'Runtime.evaluate',
                        params: { expression: DRAG_PERSISTENT_SCRIPT }
                    }));
                    // 2. Persist drag styles across ALL future document navigations/reloads
                    ws.send(JSON.stringify({
                        id: 2,
                        method: 'Page.addScriptToEvaluateOnNewDocument',
                        params: { source: DRAG_PERSISTENT_SCRIPT }
                    }));
                    // 3. Ensure Quota Pill
                    ws.send(JSON.stringify({
                        id: 3,
                        method: 'Runtime.evaluate',
                        params: { expression: 'Boolean(document.getElementById("ag-quota-pill"))' }
                    }));
                };
                ws.onmessage = (msg) => {
                    try {
                        const data = JSON.parse(msg.data);
                        if (data.id === 3) {
                            ws.send(JSON.stringify({
                                id: 4,
                                method: 'Runtime.evaluate',
                                params: { expression: PRELOAD_INJECTION }
                            }));
                        } else if (data.id === 4) {

                            injected++;

                            setImmediate(() => { try { ws.close(); } catch(_) {} resolve(); });

                        }

                    } catch (_) {

                        ws.close();

                        resolve();

                    }

                };

                ws.onerror = () => resolve();

                setTimeout(() => {

                    try { ws.close(); } catch(_) {}

                    resolve();

                }, 2500);

            });

        }

        console.log(`[AutoPatcher] Successfully ensured draggable titlebar & quota pill on ${injected} page(s).`);

        return true;

    } catch (e) {

        console.error('[AutoPatcher] Live CDP injection error:', e.message);

        return false;

    }

}



async function applyPatch(force = false) {
    const argv = process.argv;
    const isLiveOnly = argv.includes('--live');
    const isDiskOnly = argv.includes('--disk');
    const isStageOnly = argv.includes('--stage');
    const isApplyStaged = argv.includes('--apply-staged');

    if (isStageOnly) {
        return withPatchLock(() => stagePatch(force).ok);
    }

    if (isApplyStaged) {
        return withPatchLock(() => applyStagedPatch());
    }

    let liveOk = false;
    if (!isDiskOnly) {
        const running = await isAntigravityRunning();
        if (running) {
            console.log('[AutoPatcher] Antigravity CDP active. Performing zero-downtime Live CDP injection...');
            liveOk = await injectLiveCDP();
            if (liveOk && !force && isAlreadyPatched()) return true;
        }
    }

    if (isLiveOnly) {
        return liveOk;
    }

    if (!force && isAlreadyPatched()) {
        console.log('[AutoPatcher] Already patched. Nothing to do.');
        return true;
    }

    return withPatchLock(() => {
        if (isAntigravityProcessRunning()) {
            // NEVER overwrite a live app.asar: stage only, apply once Antigravity closes.
            const res = stagePatch(force);
            if (res.ok) {
                console.log('[AutoPatcher] Antigravity is running; staged patch safely without modifying live app.asar.');
            }
            return res.ok;
        }

        const res = stagePatch(force);
        if (!res.ok) return false;
        if (res.status === 'staged') {
            return applyStagedPatch();
        }
        return true;
    });
}



// If run directly:

if (require.main === module) {
    const force = process.argv.includes('--force');
    applyPatch(force).then(success => {
        setTimeout(() => {
            process.exit(success ? 0 : 1);
        }, 200);
    }).catch(err => {
        console.error('[AutoPatcher] Fatal error:', err);
        setTimeout(() => {
            process.exit(1);
        }, 200);
    });
}



module.exports = {
    isAlreadyPatched,
    isBufferPatched,
    applyPatch,
    applyDiskPatch,
    stagePatch,
    applyStagedPatch,
    readAsarHeader,
    collectUnpackedSpecs,
    buildPackArgs,
    verifyPatchedAsar,
    injectLiveCDP,
    isAntigravityRunning,
    isAntigravityProcessRunning,
    ASAR_PATH,
    STAGE_DIR,
    STAGED_ASAR_PATH,
    STAGE_META_PATH,
};




