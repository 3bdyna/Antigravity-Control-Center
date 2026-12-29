let currentState = null;
    let currentTab = 'accounts';
    let currentTimeRange = 'month';
    let cachedHeatmapData = null;
    let cachedHeatmapAccount = null;
    let cachedHeatmapAt = 0;
    let cachedHourlyData = null;
    let cachedModelsList = [];
    let cachedModelsTotal = 0;
    let showZeroPctModels = false;
    let cachedSessionsList = [];
    let selectedSessionId = null;
    let expandedTurns = new Set();
    let cachedSessionTurns = [];
    let cachedTurnsSessionId = null;

    // OpenCode Go / DeepSeek telemetry state (defaults to combined both when available)
    let analyticsSource = 'antigravity';
    let userPickedAnalyticsSource = false;
    let opencodeScope = 'opencode-go';
    let opencodeModelFilter = 'all';
    let sessionsSource = 'antigravity';
    let userPickedSessionsSource = false;
    let sessionsOpencodeScope = 'opencode-go';
    let opencodeStatus = null;
    let opencodeAvailable = false;
    let _lastOpenCodePaceData = null;
    let _paceResizeTimer = null;

    // ---- Perf guards (no visual/behavioral change) ----
    // Lazy one-shot hydration of the hidden Analytics optimizer cards.
    let _analyticsLocalHydrated = false;
    // Monotonic request generations: newer request wins, stale responses are dropped.
    let _analyticsSeq = 0;
    let _sessionsSeq = 0;
    let _turnsSeq = 0;
    // Last applied /api/status payload signature (skips redundant localStorage writes + DOM rebuilds).
    let _lastStatusRaw = null;
    // Coalescing timers for rapid SSE bursts (250 ms trailing debounce).
    let _sseStatusTimer = null;
    let _sseOpenCodeRefreshTimer = null;

    // Native Window Dragging on Header
    const header = document.getElementById('header-bar');
    header.addEventListener('mousedown', (e) => {
      if (e.button === 0 && !e.target.closest('button, select, input, a, .tab-pill')) {
        fetch('/api/window/drag', { method: 'POST' }).catch(() => {});
      }
    });

    header.addEventListener('dblclick', (e) => {
      if (!e.target.closest('button, select, input, a, .tab-pill')) {
        fetch('/api/window/maximize', { method: 'POST' }).catch(() => {});
      }
    });

    function fmt(n) {
      return (n || 0).toLocaleString();
    }

    // Compact display helper: 1.24B / 9.7M / 188K / 9,420.
    // Always pair with a title="${fmt(exact)}" tooltip so precision is never lost.
    function fmtCompact(n) {
      let v = Number(n);
      if (!isFinite(v)) return '0';
      const sign = v < 0 ? '-' : '';
      v = Math.abs(v);
      let out;
      if (v >= 1e9) {
        out = (v / 1e9).toFixed(2).replace(/\.?0+$/, '') + 'B';
      } else if (v >= 1e6) {
        out = (v / 1e6).toFixed(1).replace(/\.0+$/, '') + 'M';
      } else if (v >= 100e3) {
        out = Math.round(v / 1e3) + 'K';
      } else if (v >= 10e3) {
        out = (v / 1e3).toFixed(1).replace(/\.0+$/, '') + 'K';
      } else {
        out = fmt(v);
      }
      return sign + out;
    }

    function getPercentColor(pct) {
      if (pct > 50) return 'swiss-text-primary';
      if (pct > 20) return 'text-amber-300';
      return 'swiss-text-accent';
    }
    function getBarColor(pct) {
      if (pct > 50) return 'var(--chart-day)';
      if (pct > 20) return 'var(--amber-text)';
      return 'var(--accent)';
    }

    // Feature 10: Crisp Swiss Toast System
    function showToast(message, type='info', duration=4000) {
      const container = document.getElementById('toast-container');
      const toast = document.createElement('div');
      
      let accentBorder = 'border-left: 3px solid var(--border-strong);';
      let icon = '<svg class="w-4 h-4 swiss-text-secondary shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>';
      
      if (type === 'success') {
        accentBorder = 'border-left: 3px solid var(--sage-text);';
        icon = '<svg class="w-4 h-4 swiss-text-sage shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>';
      } else if (type === 'error') {
        accentBorder = 'border-left: 3px solid var(--accent);';
        icon = '<svg class="w-4 h-4 swiss-text-accent shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>';
      }

      toast.className = 'toast-anim pointer-events-auto px-3.5 py-2 swiss-tooltip flex items-center gap-2.5 text-xs max-w-md';
      toast.style.cssText = accentBorder;
      toast.innerHTML = `
        ${icon}
        <div class="flex-1 font-sans leading-snug swiss-text-primary">${message}</div>
      `;

      container.appendChild(toast);
      setTimeout(() => {
        toast.style.opacity = '0';
        toast.style.transform = 'translateY(8px)';
        toast.style.transition = 'all 0.2s ease-out';
        setTimeout(() => toast.remove(), 220);
      }, duration);
    }

    // Feature 10 Action: Trigger DB Backup
    async function triggerDbBackup() {
      showToast('Initiating SQLite database backup...', 'info', 2000);
      try {
        const res = await fetch('/api/backup/db', { method: 'POST' });
        const d = await res.json();
        if (d && d.ok) {
          const sizeKb = d.size_bytes ? ` (${(d.size_bytes / 1024 / 1024).toFixed(2)} MB)` : '';
          const loc = d.path || d.filename || 'database.db';
          showToast(`Snapshot saved: <strong>${loc}</strong>${sizeKb}`, 'success', 5500);
        } else {
          showToast(`Backup error: ${d.error || 'Unknown'}`, 'error', 4500);
        }
      } catch (e) {
        showToast(`Failed to trigger DB backup: ${e.message}`, 'error', 4500);
      }
    }

    // Feature 10 Action: Open Executive Report
    function openExecutiveReport() {
      const sel = document.getElementById('analytics-account-select');
      const acc = sel ? sel.value : 'all';
      showToast('Opening executive report in browser...', 'info', 2500);
      window.open(`/api/export/report?range=${currentTimeRange}&account=${encodeURIComponent(acc)}`, '_blank');
    }

    function switchTab(tabId) {
      currentTab = tabId;
      document.querySelectorAll('.tab-pill').forEach(b => b.classList.remove('active'));
      const activeBtn = document.getElementById('tab-' + tabId);
      if (activeBtn) activeBtn.classList.add('active');

      ['accounts', 'analytics', 'sessions'].forEach(id => {
        const el = document.getElementById('page-' + id);
        if (!el) return;
        const show = (id === tabId);
        el.classList.toggle('hidden', !show);
        if (show) {
          el.classList.remove('panel-fade');
          void el.offsetWidth;
          el.classList.add('panel-fade');
        }
      });

      if (tabId === 'analytics') {
        _hydrateAnalyticsLocal();
        loadAnalytics();
      } else if (tabId === 'sessions') {
        loadFleetSessions();
      } else if (tabId === 'accounts') {
        // Re-render the pace SVG at the exact container width after re-showing.
        if (_lastOpenCodePaceData) {
          setTimeout(function () { renderOpenCodeMonthlyPaceChart(_lastOpenCodePaceData); }, 0);
        }
      }
    }

    function hasQuotaBucket(bucket) {
      return !!(bucket && typeof bucket.remaining === 'number' && !Number.isNaN(bucket.remaining));
    }

    function renderQuotaRow(label, bucket) {
      const b = bucket || {};
      const hasRem = typeof b.remaining === 'number';
      if (!hasRem) {
        return `
          <div class="space-y-1">
            <div class="flex items-center justify-between text-xs leading-none">
              <span class="swiss-text-secondary font-medium text-[11px] whitespace-nowrap shrink-0">${label}</span>
              <span class="swiss-text-muted font-bold font-mono text-xs">--</span>
            </div>
            <div class="w-full overflow-hidden my-1" style="height: 4px; background-color: var(--bg-well); border-radius: 1px;">
              <div class="quota-bar-fill h-full" style="width: 0%; background-color: var(--border-strong); border-radius: 1px;"></div>
            </div>
            <div class="flex items-center justify-between text-[9.5px] font-mono swiss-text-muted leading-none">
              <span class="swiss-text-muted flex items-center shrink-0" title="Quota data unavailable from API">
                <svg class="w-2.5 h-2.5 swiss-text-muted mr-1.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
                <span>--</span>
              </span>
              <span class="swiss-text-muted font-medium whitespace-nowrap ml-1 text-right truncate">Unavailable</span>
            </div>
          </div>
        `;
      }
      const rem = b.remaining;
      const delta = b.resetDelta || 'Ready';
      const localTarget = b.resetLocalTime || '';

      return `
        <div class="space-y-1">
          <div class="flex items-center justify-between text-xs leading-none">
            <span class="swiss-text-secondary font-medium text-[11px] whitespace-nowrap shrink-0">${label}</span>
            <span class="${getPercentColor(rem)} font-bold font-mono text-xs">${rem.toFixed(0)}%</span>
          </div>
          <div class="w-full overflow-hidden my-1" style="height: 4px; background-color: var(--bg-well); border-radius: 1px;">
            <div class="quota-bar-fill h-full" style="width: ${Math.max(2, rem)}%; background-color: ${getBarColor(rem)}; border-radius: 1px;"></div>
          </div>
          <div class="flex items-center justify-between text-[9.5px] font-mono swiss-text-muted leading-none">
            <span class="swiss-text-muted flex items-center shrink-0" title="Time remaining until reset">
              <svg class="w-2.5 h-2.5 swiss-text-muted mr-1.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
              <span>${delta}</span>
            </span>
            <span class="swiss-text-muted font-medium whitespace-nowrap ml-1 text-right truncate" title="${localTarget ? 'Exact reset time: ' + localTarget : ''}">
              ${localTarget || 'Immediate'}
            </span>
          </div>
        </div>
      `;
    }

    function renderQuotaGroup(title, dotColor, groupData, extraClass = '') {
      const g = groupData || {};
      const rows = [];
      if (hasQuotaBucket(g['5h'])) {
        rows.push(renderQuotaRow('5h Cycle', g['5h']));
      }
      if (hasQuotaBucket(g['weekly'])) {
        rows.push(renderQuotaRow('Weekly', g['weekly']));
      }
      if (!rows.length) return '';
      return `
        <div class="space-y-2 ${extraClass}">
          <div class="flex items-center swiss-micro-label">
            <span class="status-dot w-1.5 h-1.5 mr-1.5 inline-block shrink-0" style="background-color: ${dotColor}; border-radius: 1px;" aria-hidden="true"></span>
            <span>${title}</span>
          </div>
          ${rows.join('')}
        </div>
      `;
    }

    let editingMetaEmail = null;

    function _escHtml(str) {
      return String(str == null ? '' : str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }

    function computeSubDateBadge(subEndDate, subRecurring) {
      if (!subEndDate || !/^\d{4}-\d{2}-\d{2}$/.test(subEndDate)) return null;
      const parts = subEndDate.split('-').map(Number);
      const now = new Date();
      const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
      let target = new Date(parts[0], parts[1] - 1, parts[2]);
      if (isNaN(target.getTime())) return null;

      if (subRecurring && target < today) {
        const day = parts[2];
        let y = today.getFullYear();
        let m = today.getMonth();
        const daysInMonth = (yr, mo) => new Date(yr, mo + 1, 0).getDate();
        target = new Date(y, m, Math.min(day, daysInMonth(y, m)));
        if (target < today) {
          m += 1;
          if (m > 11) { m = 0; y += 1; }
          target = new Date(y, m, Math.min(day, daysInMonth(y, m)));
        }
      }

      const diffDays = Math.round((target - today) / 86400000);
      const monthNames = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
      const shortDate = `${monthNames[target.getMonth()]} ${target.getDate()}`;
      const prefix = subRecurring ? 'Renews' : 'Ends';

      if (diffDays < 0) {
        return { text: `Expired ${shortDate}`, cls: 'sub-date-expired', title: `Subscription ended on ${subEndDate}` };
      }
      if (diffDays === 0) {
        return { text: `${prefix} today`, cls: 'sub-date-warn', title: `Target date: ${subEndDate}` };
      }
      if (diffDays <= 3) {
        return { text: `${prefix} in ${diffDays}d`, cls: 'sub-date-warn', title: `${prefix} ${shortDate} (${subEndDate})` };
      }
      return { text: `${prefix} ${shortDate} · ${diffDays}d`, cls: 'sub-date-normal', title: `${prefix} ${shortDate} (${subEndDate})` };
    }

    function renderAccountPlanRow(acc, q) {
      const tier = (q && q.tier) || {};
      const meta = (q && q.account_meta) || {};
      const autoLabel = (tier.tier_label || '').toUpperCase();
      const customPlan = (meta.custom_plan || '').trim();
      const subEndDate = (meta.sub_end_date || '').trim();
      const subRecurring = !!meta.sub_recurring;

      let pillText = autoLabel;
      if (customPlan && autoLabel && customPlan.toUpperCase() !== autoLabel) {
        pillText = `${autoLabel} · ${customPlan.toUpperCase()}`;
      } else if (customPlan) {
        pillText = customPlan.toUpperCase();
      }

      let pillClass = 'tier-pill tier-free';
      if (customPlan) {
        pillClass = 'tier-pill tier-custom';
      } else if (autoLabel === 'ULTRA') {
        pillClass = 'tier-pill tier-ultra';
      } else if (autoLabel === 'PRO' || autoLabel === 'PLUS') {
        pillClass = 'tier-pill tier-pro';
      } else if (autoLabel === 'ENT' || autoLabel === 'STD') {
        pillClass = 'tier-pill tier-pro';
      }

      const pillHtml = pillText
        ? `<span class="${pillClass}" title="${_escHtml(tier.tier_name || pillText)}">${_escHtml(pillText)}</span>`
        : '';

      const dateInfo = computeSubDateBadge(subEndDate, subRecurring);
      const dateHtml = dateInfo
        ? `<span class="sub-date-badge ${dateInfo.cls}" title="${_escHtml(dateInfo.title)}">${_escHtml(dateInfo.text)}</span>`
        : '';

      const editTitle = (customPlan || subEndDate) ? 'Edit plan tag & end date' : 'Add custom tag (e.g. Jio) or end date';
      const editBtnLabel = (customPlan || subEndDate) ? '' : '<span class="ml-1">Tag / Date</span>';
      const isEditing = editingMetaEmail === acc;

      let editorHtml = '';
      if (isEditing) {
        editorHtml = `
          <div class="sub-meta-editor mt-1.5 p-2 flex flex-col gap-1.5">
            <div class="flex items-center gap-1.5">
              <input type="text" id="meta-plan-input" maxlength="16" placeholder="Tag (e.g. Jio, Ultra)" value="${_escHtml(customPlan)}" class="sub-meta-input flex-1" />
              <input type="date" id="meta-date-input" value="${_escHtml(subEndDate)}" class="sub-meta-input w-[124px]" />
            </div>
            <div class="flex items-center justify-between gap-2">
              <label class="flex items-center gap-1.5 text-[10px] font-mono swiss-text-secondary cursor-pointer select-none">
                <input type="checkbox" id="meta-recurring-input" ${subRecurring ? 'checked' : ''} class="accent-[var(--accent)]" />
                <span>Monthly renewal</span>
              </label>
              <div class="flex items-center gap-1">
                <button type="button" onclick="cancelEditAccountMeta()" class="swiss-btn h-5 px-2 text-[10px]">Cancel</button>
                <button type="button" onclick="saveAccountMeta('${_escHtml(acc)}')" class="swiss-btn-accent h-5 px-2 text-[10px] font-semibold">Save</button>
              </div>
            </div>
          </div>
        `;
      }

      return `
        <div class="pl-8">
          <div class="flex items-center flex-wrap gap-1.5">
            ${pillHtml}
            ${dateHtml}
            <button type="button" onclick="openEditAccountMeta('${_escHtml(acc)}')" title="${_escHtml(editTitle)}" class="sub-meta-edit-btn inline-flex items-center text-[9.5px] font-mono swiss-text-muted hover:text-[var(--text-primary)]">
              <svg class="w-2.5 h-2.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>
              ${editBtnLabel}
            </button>
          </div>
          ${editorHtml}
        </div>
      `;
    }

    function openEditAccountMeta(email) {
      editingMetaEmail = (editingMetaEmail === email) ? null : email;
      renderAccounts(true);
      if (editingMetaEmail) {
        const inp = document.getElementById('meta-plan-input');
        if (inp) inp.focus();
      }
    }

    function cancelEditAccountMeta() {
      editingMetaEmail = null;
      renderAccounts(true);
    }

    async function saveAccountMeta(email) {
      const planEl = document.getElementById('meta-plan-input');
      const dateEl = document.getElementById('meta-date-input');
      const recEl = document.getElementById('meta-recurring-input');
      const custom_plan = planEl ? planEl.value.trim() : '';
      const sub_end_date = dateEl ? dateEl.value.trim() : '';
      const sub_recurring = recEl ? !!recEl.checked : false;

      try {
        const res = await fetch('/api/account-meta', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ email, custom_plan, sub_end_date, sub_recurring })
        });
        const d = await res.json();
        if (res.ok && d.ok) {
          editingMetaEmail = null;
          if (currentState && currentState.quotas && currentState.quotas[email]) {
            currentState.quotas[email].account_meta = d.account_meta || {};
          }
          renderAccounts(true);
          showToast('Account plan info saved', 'success', 2200);
        } else {
          showToast('Could not save: ' + (d.error || 'Unknown error'), 'error', 3500);
        }
      } catch (e) {
        showToast('Save failed: ' + e.message, 'error', 3500);
      }
    }

    let showHiddenAccounts = false;

    function toggleShowHiddenAccounts() {
      showHiddenAccounts = !showHiddenAccounts;
      renderAccounts(true);
    }

    async function toggleHideAccount(email, hide) {
      const wantHidden = Boolean(hide);
      try {
        const res = await fetch('/api/account-meta', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ email, hidden: wantHidden })
        });
        const d = await res.json();
        if (d.ok) {
          if (currentState && currentState.quotas && currentState.quotas[email]) {
            currentState.quotas[email].account_meta = d.account_meta || {};
          }
          renderAccounts(true);
          showToast(
            wantHidden
              ? `Hidden <strong>${_escHtml(email)}</strong> — use "Show Hidden" to view or restore`
              : `Restored <strong>${_escHtml(email)}</strong> to Enrolled Accounts`,
            'info',
            2600
          );
        } else {
          showToast('Could not update account: ' + (d.error || 'Unknown error'), 'error', 3500);
        }
      } catch (e) {
        showToast('Update failed: ' + e.message, 'error', 3500);
      }
    }

    function renderAccounts(forceRender = false) {
      if (!currentState) return;
      if (!forceRender && editingMetaEmail) return;
      const active = currentState.active;
      const accounts = currentState.accounts || [];
      const quotas = currentState.quotas || {};
      const statuses = currentState.statuses || {};

      document.getElementById('active-account-text').innerText = active;
      document.getElementById('active-acc-display').innerText = active;

      const visibleAccounts = [];
      const hiddenAccounts = [];
      accounts.forEach(acc => {
        const meta = (quotas[acc] && quotas[acc].account_meta) || {};
        if (meta.hidden) hiddenAccounts.push(acc);
        else visibleAccounts.push(acc);
      });

      document.getElementById('acc-count-badge').innerText = visibleAccounts.length;

      if (hiddenAccounts.length === 0) {
        showHiddenAccounts = false;
      }

      const hiddenToggleBtn = document.getElementById('btn-toggle-hidden-accounts');
      const hiddenBtnLabel = document.getElementById('hidden-accounts-btn-label');
      const hiddenSection = document.getElementById('hidden-accounts-section');
      const hiddenCountBadge = document.getElementById('hidden-acc-count-badge');
      if (hiddenToggleBtn) {
        hiddenToggleBtn.classList.toggle('opt-hidden', hiddenAccounts.length === 0);
        hiddenToggleBtn.style.borderColor = showHiddenAccounts ? 'var(--border-strong)' : '';
      }
      if (hiddenBtnLabel) {
        hiddenBtnLabel.innerText = showHiddenAccounts
          ? `Hide Hidden (${hiddenAccounts.length})`
          : `Show Hidden (${hiddenAccounts.length})`;
      }
      if (hiddenCountBadge) hiddenCountBadge.innerText = hiddenAccounts.length;
      if (hiddenSection) {
        hiddenSection.classList.toggle('opt-hidden', !(showHiddenAccounts && hiddenAccounts.length > 0));
      }

      const grid = document.getElementById('accounts-grid');
      grid.innerHTML = '';
      const hiddenGrid = document.getElementById('hidden-accounts-grid');
      if (hiddenGrid) hiddenGrid.innerHTML = '';

      function buildAccountCard(acc, isHiddenCard) {
        const isActive = acc === active;
        const q = quotas[acc] || {};
        const gemini = q.gemini || {};
        const claude = q.claude || {};

        const card = document.createElement('div');
        card.className = `${isActive ? 'acc-card acc-card-active' : 'acc-card'} p-4 flex flex-col min-h-[224px]${isHiddenCard ? ' opacity-80' : ''}`;

        // Neutral Active / Saved status comes straight from the backend. No quota-hopping
        // "recommended" logic: an account is simply the active profile or a saved one.
        const statusInfo = statuses[acc] || null;
        let badgeLabel = isActive ? 'Active' : 'Saved';
        let badgeColor = isActive ? 'emerald' : 'gray';
        let badgeReason = isActive ? 'Active Profile' : 'Saved Profile';
        if (statusInfo) {
          if (statusInfo.status) {
            const isActiveStatus = statusInfo.status === 'active';
            badgeLabel = statusInfo.badge_label || (isActiveStatus ? 'Active' : 'Saved');
            badgeColor = statusInfo.badge_color || (isActiveStatus ? 'emerald' : 'gray');
            badgeReason = statusInfo.reason || (isActiveStatus ? 'Active Profile' : 'Saved Profile');
          } else {
            if (statusInfo.badge_label) badgeLabel = statusInfo.badge_label;
            if (statusInfo.badge_color) badgeColor = statusInfo.badge_color;
            if (statusInfo.reason) badgeReason = statusInfo.reason;
          }
        }

        let badgeHtml = '';
        if (badgeColor === 'emerald') {
          badgeHtml = `<span class="inline-flex items-center text-[10.5px] font-medium swiss-text-sage font-mono">
            <span class="status-dot w-1.5 h-1.5 mr-1.5 inline-block shrink-0" style="background-color: var(--sage-text); border-radius: 1px;" aria-hidden="true"></span><span>${badgeLabel}</span>
          </span>`;
        } else if (badgeColor === 'amber') {
          badgeHtml = `<span class="inline-flex items-center text-[10.5px] font-medium text-amber-300 font-mono">
            <span class="status-dot w-1.5 h-1.5 mr-1.5 inline-block shrink-0" style="background-color: var(--amber-text); border-radius: 1px;" aria-hidden="true"></span><span>${badgeLabel}</span>
          </span>`;
        } else {
          badgeHtml = `<span class="inline-flex items-center text-[10.5px] font-medium swiss-text-muted font-mono">
            <span class="status-dot w-1.5 h-1.5 mr-1.5 inline-block shrink-0" style="background-color: var(--text-muted); border-radius: 1px;" aria-hidden="true"></span><span>${badgeLabel}</span>
          </span>`;
        }

        // Subtle cache age + honest stale indicator so a failed refresh never masquerades as live.
        const cachedAge = _formatCachedAge(q.cached_at);
        const refreshErr = (q && q.refresh_error) ? String(q.refresh_error) : '';
        const cacheNote = refreshErr
          ? ('Stale · ' + (cachedAge || 'refresh needed'))
          : (cachedAge || badgeReason);
        const cacheNoteTitle = refreshErr
          ? ('Last refresh failed: ' + refreshErr)
          : badgeReason;
        const cacheNoteClass = refreshErr
          ? 'text-[9.5px] font-mono text-amber-300 truncate max-w-[200px]'
          : 'text-[9.5px] font-mono swiss-text-muted truncate max-w-[200px]';

        let actionBtn = '';
        if (isActive) {
          actionBtn = `<span class="swiss-badge swiss-badge-sage h-6 px-2.5 flex items-center justify-center cursor-default shrink-0">In Use</span>`;
        } else {
          actionBtn = `<button type="button" onclick="switchAccount('${acc}')" class="swiss-btn-accent h-6 px-2.5 text-[11px] font-semibold flex items-center shrink-0">
            <span class="mr-1.5">Switch</span>
            <svg class="w-3 h-3 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><line x1="5" y1="12" x2="19" y2="12"/><polyline points="12 5 19 12 12 19"/></svg>
          </button>`;
        }

        const hideBtn = isHiddenCard
          ? `<button type="button" onclick="toggleHideAccount('${acc}', false)" title="Unhide Account" aria-label="Unhide ${acc}" class="swiss-btn h-6 w-6 swiss-text-sage flex items-center justify-center shrink-0">
              <svg class="w-3 h-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>
            </button>`
          : `<button type="button" onclick="toggleHideAccount('${acc}', true)" title="Hide Account" aria-label="Hide ${acc}" class="swiss-btn h-6 w-6 swiss-text-muted flex items-center justify-center shrink-0">
              <svg class="w-3 h-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>
            </button>`;

        let deleteBtn = '';
        if (!isActive) {
          deleteBtn = `<button type="button" onclick="deleteAccount('${acc}')" title="Delete Account" aria-label="Delete ${acc}" class="swiss-btn h-6 w-6 swiss-text-muted flex items-center justify-center shrink-0">
            <svg class="w-3 h-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>
          </button>`;
        }

        const isDup = q.is_duplicate || (q.google_account && q.google_account !== acc);
        let dupWarning = '';
        if (isDup) {
          const linkedTo = q.duplicate_of || q.google_account || 'another account';
          dupWarning = `
            <div class="px-2 py-1.5 text-[10px] font-mono flex items-center gap-1.5 mt-1" style="background-color: var(--amber-bg); border: 1px solid var(--amber-border); border-radius: 2px; color: var(--amber-text);">
              <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>
              <div class="truncate">
                <span>Linked to <strong class="swiss-text-primary">${linkedTo}</strong></span>
                <span class="text-[9px] block font-sans swiss-text-secondary">Shared quota • Re-enroll to isolate</span>
              </div>
            </div>
          `;
        }

        const hasGemini = hasQuotaBucket(gemini['5h']) || hasQuotaBucket(gemini['weekly']);
        const hasClaude = hasQuotaBucket(claude['5h']) || hasQuotaBucket(claude['weekly']);
        let limitsHtml = '';
        if (hasGemini && hasClaude) {
          limitsHtml = `
            <div class="grid grid-cols-2 gap-3 pt-2 flex-1 divide-x divide-hairline">
              ${renderQuotaGroup('Gemini', 'var(--accent)', gemini)}
              ${renderQuotaGroup('Claude &amp; GPT', 'var(--chart-day)', claude, 'pl-3')}
            </div>
          `;
        } else if (hasGemini || hasClaude) {
          limitsHtml = `
            <div class="grid grid-cols-1 pt-2 flex-1">
              ${hasGemini
                ? renderQuotaGroup('Gemini', 'var(--accent)', gemini)
                : renderQuotaGroup('Claude &amp; GPT', 'var(--chart-day)', claude)}
            </div>
          `;
        } else {
          const errMsg = q.error ? _escHtml(q.error) : 'Quota data unavailable';
          limitsHtml = `
            <div class="pt-2 flex-1 flex items-center justify-center">
              <div class="text-[10.5px] font-mono swiss-text-muted text-center px-2 py-2">${errMsg}</div>
            </div>
          `;
        }

        card.innerHTML = `
          <div class="border-b border-hairline pb-2.5 space-y-1.5">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center min-w-0 flex-1">
                <div class="w-6 h-6 swiss-well flex items-center justify-center swiss-text-primary shrink-0 mr-2.5">
                  <svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                    <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"></path>
                    <circle cx="12" cy="7" r="4"></circle>
                  </svg>
                </div>
                <span class="font-mono font-semibold text-xs swiss-text-primary truncate min-w-0 tracking-tight" title="${acc}">${acc}</span>
              </div>
              <div class="flex items-center gap-1.5 shrink-0">
                ${actionBtn}
                ${hideBtn}
                ${deleteBtn}
              </div>
            </div>
            ${renderAccountPlanRow(acc, q)}
            <div class="flex items-center justify-between text-[10.5px] min-h-[18px] gap-2">
              ${badgeHtml}
              <span class="${cacheNoteClass}" title="${_escHtml(cacheNoteTitle)}">${_escHtml(cacheNote)}</span>
            </div>
            ${dupWarning}
          </div>

          ${limitsHtml}
        `;
        return card;
      }

      if (visibleAccounts.length === 0 && hiddenAccounts.length > 0) {
        grid.innerHTML = '<div class="lg:col-span-3 swiss-card p-4 text-xs font-mono swiss-text-muted text-center">All enrolled accounts are hidden — click <strong class="swiss-text-primary">Show Hidden</strong> above to view or restore them.</div>';
      } else {
        visibleAccounts.forEach(acc => grid.appendChild(buildAccountCard(acc, false)));
      }

      if (hiddenGrid && showHiddenAccounts && hiddenAccounts.length > 0) {
        hiddenAccounts.forEach(acc => hiddenGrid.appendChild(buildAccountCard(acc, true)));
      }

      // Populate Account Selector in Analytics Tab only if changed
      const sel = document.getElementById('analytics-account-select');
      const curVal = sel.value;
      const existingOptions = Array.from(sel.options).map(o => o.value).filter(v => v !== 'all');
      const accountsMatch = existingOptions.length === accounts.length && accounts.every((a, i) => existingOptions[i] === a);
      if (!accountsMatch) {
        sel.innerHTML = '<option value="all">All Accounts (Combined)</option>';
        accounts.forEach(a => {
          const opt = document.createElement('option');
          opt.value = a;
          opt.innerText = a;
          sel.appendChild(opt);
        });
        if (curVal && (curVal === 'all' || accounts.includes(curVal))) {
          sel.value = curVal;
        }
      }
    }

    async function switchAccount(email, force=false) {
      try {
        const res = await fetch('/api/switch', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({email, force})
        });
        const d = await res.json();
        if (d.ok) {
          const extra = d.restarted ? ' (Antigravity restarting...)' : '';
          showToast(`Active account switched to <strong>${email}</strong>${extra}`, 'success');
          await fetchStatus(false);
        } else if (d.ai_generating && !force) {
          if (confirm('Antigravity AI is currently generating a response. Switching now will restart Antigravity and interrupt it. Switch anyway?')) {
            return switchAccount(email, true);
          }
          showToast('Switch cancelled to protect the active AI generation', 'info');
        } else if (d.rapid_switch && !force) {
          const waited = d.seconds_since_last !== undefined ? ` (${d.seconds_since_last}s ago)` : '';
          if (confirm('You switched accounts very recently' + waited + '. Doing it again so quickly can look suspicious to Google and may temporarily lock quota checks. Switch anyway?')) {
            return switchAccount(email, true);
          }
          showToast('Rapid switch cancelled — wait a moment before switching again', 'info');
        } else {
          showToast('Switch error: ' + (d.error || 'Unknown'), 'error');
        }
      } catch (e) {
        showToast('Switch failed: ' + e.message, 'error');
      }
    }

    async function deleteAccount(email) {
      if (!confirm(`Are you sure you want to remove ${email} from Antigravity Control Center?`)) return;
      try {
        const res = await fetch('/api/delete', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({email})
        });
        const d = await res.json();
        if (d.ok) {
          showToast(`Account ${email} removed`, 'info');
          await fetchStatus(false);
        } else {
          showToast('Delete blocked: ' + (d.error || 'Unknown error'), 'error');
        }
      } catch (e) {
        showToast('Delete failed: ' + e.message, 'error');
      }
    }

    // ==========================================
    // Opt-in quota refresh (never background-polls every account)
    // ==========================================
    function _quotaPollingMode() {
      const st = currentState || {};
      let mode = st.quota_polling_mode;
      if (mode === undefined || mode === null) {
        const settings = st.settings || {};
        mode = settings.quota_polling_mode;
      }
      if (mode === 'off' || mode === 'active_auto_5m') return mode;
      return 'manual_active';
    }

    function _isQuotaPollingOff() {
      return _quotaPollingMode() === 'off';
    }

    function _floatingHudEnabled() {
      const st = currentState || {};
      if (st.enable_floating_hud !== undefined && st.enable_floating_hud !== null) {
        return Boolean(st.enable_floating_hud);
      }
      const settings = st.settings || {};
      if (settings.enable_floating_hud !== undefined && settings.enable_floating_hud !== null) {
        return Boolean(settings.enable_floating_hud);
      }
      return true;
    }

    function _formatCachedAge(cachedAt) {
      if (cachedAt === undefined || cachedAt === null || cachedAt === '') return '';
      let ms = NaN;
      if (typeof cachedAt === 'number') {
        ms = cachedAt > 1e11 ? cachedAt : cachedAt * 1000;
      } else if (typeof cachedAt === 'string') {
        const trimmed = cachedAt.trim();
        const asNum = Number(trimmed);
        if (isFinite(asNum) && asNum > 0 && trimmed.indexOf('-') === -1 && trimmed.indexOf('T') === -1 && trimmed.indexOf(' ') === -1) {
          ms = asNum > 1e11 ? asNum : asNum * 1000;
        } else {
          // Normalize space-separated timestamps and treat zone-less values as UTC.
          let iso = trimmed.replace(' ', 'T');
          if (iso.length > 10 && iso.indexOf('T') > -1 && iso.indexOf('Z') === -1 && iso.indexOf('+') === -1) {
            const afterDate = iso.slice(10);
            if (afterDate.indexOf('-') === -1) iso = iso + 'Z';
          }
          ms = Date.parse(iso);
        }
      }
      if (!isFinite(ms) || ms <= 0) return '';
      const secs = Math.max(0, Math.floor((Date.now() - ms) / 1000));
      if (secs < 60) return 'Updated just now';
      const mins = Math.floor(secs / 60);
      if (mins < 60) return `Updated ${mins}m ago`;
      const hours = Math.floor(mins / 60);
      if (hours < 24) return `Updated ${hours}h ago`;
      return 'Cached';
    }

    function _applyQuotaRefreshResult(d) {
      if (!d || !d.quotas) return false;
      if (currentState) {
        currentState.quotas = d.quotas;
        if (d.statuses) currentState.statuses = d.statuses;
        if (d.opencode_go_usage) {
          currentState.opencode_go_usage = d.opencode_go_usage;
          const settingEnabled = currentState.enable_opencode_tracking !== false;
          syncOpenCodeVisibility(currentState.opencode || null, settingEnabled);
        }
      }
      renderAccounts();
      return true;
    }

    function _showQuotaRefreshError(d) {
      if (d && d.mode === 'off') {
        showToast('Local-Only Safe Mode is active — no Google API requests are made. Switch Safety Mode on the Accounts tab to refresh quotas.', 'info', 5000);
        return;
      }
      showToast('Quota refresh failed: ' + ((d && d.error) || 'Unknown error'), 'error', 4500);
    }

    // Header refresh: ACTIVE account only.
    async function refreshActiveQuota() {
      if (_isQuotaPollingOff()) {
        showToast('Local-Only Safe Mode is active — quota refresh is disabled (0 Google API requests).', 'info', 4500);
        return;
      }
      const icon = document.getElementById('refresh-icon');
      if (icon) icon.classList.add('animate-spin');
      try {
        const res = await fetch('/api/refresh-quotas');
        const d = await res.json();
        if (d && d.quotas) _applyQuotaRefreshResult(d);
        if (d && d.ok !== false) {
          showToast('Active account quota refreshed', 'success', 2500);
        } else {
          _showQuotaRefreshError(d);
        }
      } catch (e) {
        showToast('Quota refresh failed: ' + e.message, 'error', 4000);
      } finally {
        if (icon) setTimeout(() => icon.classList.remove('animate-spin'), 400);
      }
    }

    // Clean Sign-Out: gracefully close Antigravity, clear the session credential,
    // and relaunch it into Google's official sign-in screen.
    async function cleanSignOutAntigravity(force = false) {
      if (!force) {
        if (!confirm('Sign out of Antigravity cleanly? This will close Antigravity, clear the current session credential, and reopen Google\u2019s official login screen.')) {
          return;
        }
      }
      const btn = document.getElementById('btn-clean-signout');
      const prevLabel = btn ? btn.innerHTML : '';
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<span>Signing out...</span>';
      }
      try {
        const res = await fetch('/api/sign-out', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ force: Boolean(force) })
        });
        const d = await res.json();
        if (d && d.ok) {
          showToast('Signed out — Antigravity is relaunching into Google\u2019s official sign-in screen.', 'success', 5000);
          await fetchStatus(false);
        } else if (d && d.ai_generating && !force) {
          if (confirm('Antigravity AI is currently generating a response. Signing out now will close Antigravity and interrupt it. Sign out anyway?')) {
            if (btn) {
              btn.disabled = false;
              btn.innerHTML = prevLabel;
            }
            return cleanSignOutAntigravity(true);
          }
          showToast('Clean sign-out cancelled to protect the active AI generation', 'info');
        } else {
          showToast('Clean sign-out failed: ' + ((d && d.error) || 'Unknown error'), 'error', 5000);
        }
      } catch (e) {
        showToast('Clean sign-out failed: ' + e.message, 'error', 4500);
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.innerHTML = prevLabel;
        }
      }
    }

    async function fetchStatus(forceRefresh=false) {
      try {
        const res = await fetch('/api/status' + (forceRefresh ? '?refresh=1' : ''));
        const data = await res.json();
        currentState = data;

        // Cheap change detection: identical payloads skip the localStorage write and the
        // full #accounts-grid / logs rebuild. First load and forced refreshes always render.
        let raw;
        try { raw = JSON.stringify(currentState); } catch (e) { raw = ''; }
        const hasChanged = forceRefresh || _lastStatusRaw === null || raw === '' || raw !== _lastStatusRaw;

        if (hasChanged) {
          _lastStatusRaw = raw;
          try { localStorage.setItem('ag_last_status', JSON.stringify(currentState)); } catch (e) {}
          renderAccounts();
          updateLegacyPatchBanner();
          updateSafetySettingsUI();
          syncOpenCodeVisibility(
            currentState ? currentState.opencode : null,
            currentState ? currentState.enable_opencode_tracking !== false : true
          );
          renderOpenCodeGoAccountCard(
            currentState ? currentState.opencode_go_usage : null,
            currentState ? currentState.enable_opencode_tracking !== false : true
          );

          if (currentState.burn_rate !== undefined) {
            const tpm = currentState.burn_rate || 0;
            const tps = currentState.tokens_per_sec !== undefined ? currentState.tokens_per_sec : Number((tpm / 60.0).toFixed(1));
            document.getElementById('top-burn-rate').innerText = `${tps} tok/s (${fmt(tpm)}/m)`;
          }

          if (currentState.logs) {
            const lb = document.getElementById('system-logs-box');
            lb.innerHTML = currentState.logs.map(l => `<div>${l}</div>`).join('') || '<div class="text-gray-600">No logs yet.</div>';
          }
        }

        if (currentTab === 'analytics') {
          const nowMs = Date.now();
          if (nowMs - _lastSseAnalyticsRefreshAt > 2000) {
            _lastSseAnalyticsRefreshAt = nowMs;
            loadAnalytics();
          }
        }
      } catch (e) {
        console.error('Fetch status error:', e);
      }
    }

    function setTimeRange(r) {
      currentTimeRange = r;
      document.querySelectorAll('.time-btn').forEach(b => {
        b.classList.toggle('active', b.dataset.range === r);
      });
      loadAnalytics();
    }

    // ==========================================
    // OpenCode Go / DeepSeek telemetry controller
    // ==========================================
    function _toggleOptHidden(id, isHidden) {
      const el = document.getElementById(id);
      if (!el) return;
      if (isHidden) el.classList.add('opt-hidden');
      else el.classList.remove('opt-hidden');
    }

    function _updateOpenCodeModelSelectVisibility() {
      _toggleOptHidden('analytics-oc-model-select', !(opencodeAvailable && analyticsSource === 'opencode'));
      _toggleOptHidden('analytics-account-select', opencodeAvailable && analyticsSource === 'opencode');
    }

    function syncOpenCodeVisibility(ocStatus, settingEnabled) {
      const wasAvailable = opencodeAvailable;
      opencodeStatus = ocStatus || null;
      const hasGoData = Boolean(ocStatus && (Number(ocStatus.go_sessions || 0) > 0 || ocStatus.has_data));
      opencodeAvailable = Boolean(ocStatus && ocStatus.enabled && hasGoData);
      const detected = Boolean(ocStatus && ocStatus.detected);
      const enabled = settingEnabled !== false;

      const toggleRow = document.getElementById('opencode-tracking-toggle-row');
      if (toggleRow) toggleRow.classList.toggle('hidden', !detected);
      const toggle = document.getElementById('settings-opencode-toggle');
      if (toggle) toggle.checked = enabled;
      renderOpenCodeGoAccountCard((currentState && currentState.opencode_go_usage) || null, enabled);
      const statusLabel = document.getElementById('opencode-tracking-status-label');
      if (statusLabel) {
        statusLabel.innerText = enabled ? 'ON' : 'OFF';
        statusLabel.style.color = enabled ? 'var(--sage-text)' : '';
      }

      _toggleOptHidden('analytics-source-select', !opencodeAvailable);
      _toggleOptHidden('sessions-source-select', !opencodeAvailable);

      if (!opencodeAvailable) {
        let changed = false;
        if (analyticsSource !== 'antigravity') { analyticsSource = 'antigravity'; changed = true; }
        if (sessionsSource !== 'antigravity') { sessionsSource = 'antigravity'; changed = true; }
        userPickedAnalyticsSource = false;
        userPickedSessionsSource = false;
        _updateOpenCodeModelSelectVisibility();
        if (changed) {
          if (currentTab === 'analytics') loadAnalytics();
          else if (currentTab === 'sessions') loadFleetSessions();
        }
        return;
      }

      // Default to BOTH (Antigravity + OpenCode Go) automatically when OpenCode Go is detected
      let switchedToDefault = false;
      if (!wasAvailable) {
        if (!userPickedAnalyticsSource && analyticsSource !== 'combined') {
          analyticsSource = 'combined';
          switchedToDefault = true;
        }
        if (!userPickedSessionsSource && sessionsSource !== 'all') {
          sessionsSource = 'all';
          switchedToDefault = true;
        }
      }

      const aSel = document.getElementById('analytics-source-select');
      if (aSel) aSel.value = analyticsSource;
      const sSel = document.getElementById('sessions-source-select');
      if (sSel) sSel.value = sessionsSource;
      _updateOpenCodeModelSelectVisibility();

      if (switchedToDefault) {
        if (currentTab === 'analytics') loadAnalytics();
        else if (currentTab === 'sessions') loadFleetSessions();
      }
    }

    function openOpenCodeAnalytics() {
      if (opencodeAvailable) {
        userPickedAnalyticsSource = true;
        analyticsSource = 'opencode';
        const aSel = document.getElementById('analytics-source-select');
        if (aSel) aSel.value = 'opencode';
        _updateOpenCodeModelSelectVisibility();
      }
      switchTab('analytics');
    }

    function setAnalyticsSource(src) {
      if (src !== 'opencode' && src !== 'combined') src = 'antigravity';
      if (src !== 'antigravity' && !opencodeAvailable) src = 'antigravity';
      userPickedAnalyticsSource = true;
      analyticsSource = src;
      const aSel = document.getElementById('analytics-source-select');
      if (aSel) aSel.value = src;
      _updateOpenCodeModelSelectVisibility();
      loadAnalytics();
    }

    function onOpenCodeModelChange() {
      const sel = document.getElementById('analytics-oc-model-select');
      opencodeModelFilter = sel ? (sel.value || 'all') : 'all';
      loadAnalytics();
    }

    function setSessionsSource(src) {
      if (src !== 'opencode' && src !== 'all') src = 'antigravity';
      if (src !== 'antigravity' && !opencodeAvailable) src = 'antigravity';
      userPickedSessionsSource = true;
      sessionsSource = src;
      const sSel = document.getElementById('sessions-source-select');
      if (sSel) sSel.value = src;
      loadFleetSessions();
    }

    async function toggleOpenCodeTracking(enabled) {
      const val = Boolean(enabled);
      try {
        const res = await fetch('/api/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enable_opencode_tracking: val })
        });
        const d = await res.json();
        if (d && d.ok) {
          if (currentState) currentState.enable_opencode_tracking = val;
          showToast(
            val
              ? 'OpenCode / DeepSeek telemetry tracking enabled.'
              : 'OpenCode tracking disabled — showing Antigravity telemetry only.',
            'success',
            3500
          );
          await fetchStatus(false);
        } else {
          throw new Error((d && d.error) || 'unknown error');
        }
      } catch (e) {
        showToast('Failed to save OpenCode setting: ' + e.message, 'error', 4000);
        const toggle = document.getElementById('settings-opencode-toggle');
        if (toggle) toggle.checked = !val;
      }
    }

    // Main Analytics Tab Loader
    function setOptimizerStatusBadge(el, isActive, activeLabel = 'Active', idleLabel = 'Idle') {
      if (!el) return;
      if (isActive) {
        el.innerHTML = `<span class="status-dot w-1.5 h-1.5 shrink-0" style="background-color: var(--sage-text); border-radius: 1px;" aria-hidden="true"></span><span>${activeLabel}</span>`;
        el.className = 'swiss-badge flex items-center gap-1 swiss-text-primary';
      } else {
        el.innerHTML = idleLabel;
        el.className = 'swiss-badge flex items-center gap-1 swiss-text-muted';
      }
    }

    const optimizerCardState = {
      contextMode: null,
      agyFast: null
    };

    function updateOptimizerGridVisibility() {
      const grid = document.getElementById('opt-dual-grid');
      const cmCard = document.getElementById('cm-card');
      const afCard = document.getElementById('af-card');
      if (!grid || !cmCard || !afCard) return;

      // Show Antigravity optimizer cards in both Antigravity and Combined modes (hide only in OpenCode-only mode).
      if (analyticsSource === 'opencode') {
        grid.classList.add('opt-hidden');
        return;
      }

      const previewMode = new URLSearchParams(window.location.search).get('preview');
      const cm = optimizerCardState.contextMode;
      const af = optimizerCardState.agyFast;
      let showContextMode = Boolean(cm && (cm.installed || cm.active || (cm.total_calls || 0) > 0));
      let showAgyFast = Boolean(af && (af.installed || af.active || (af.total_calls || 0) > 0));
      if (previewMode === 'normal' || previewMode === 'none') {
        showContextMode = false;
        showAgyFast = false;
      } else if (previewMode === 'cm') {
        showContextMode = true;
        showAgyFast = false;
      } else if (previewMode === 'af') {
        showContextMode = false;
        showAgyFast = true;
      }
      const visibleCount = (showContextMode ? 1 : 0) + (showAgyFast ? 1 : 0);

      cmCard.classList.toggle('opt-hidden', !showContextMode);
      afCard.classList.toggle('opt-hidden', !showAgyFast);
      grid.classList.toggle('opt-hidden', visibleCount === 0);
      grid.classList.toggle('opt-single-col', visibleCount === 1);
    }

    let _lastSseAnalyticsRefreshAt = 0;

    function _applyContextModeData(d) {
      if (!d) return;
      optimizerCardState.contextMode = d;
      setOptimizerStatusBadge(document.getElementById('cm-status-badge'), Boolean(d.active));
      if (document.getElementById('cm-reduction-pct')) {
        const pct = d.reduction_pct || 0;
        const pctStr = (pct >= 99 && pct < 100) ? pct.toFixed(2) : pct.toFixed(1);
        document.getElementById('cm-reduction-pct').innerText = `${pctStr}%`;
      }
      if (document.getElementById('cm-tokens-saved')) {
        const tok = d.tokens_saved || 0;
        const el = document.getElementById('cm-tokens-saved');
        el.innerText = tok > 0 ? `~${fmtCompact(tok)}` : '0';
        el.title = `~${fmt(tok)} prompt tokens saved`;
      }
      const cmSavedCell = document.getElementById('cm-saved-cell');
      if (cmSavedCell) {
        const mb = ((d.bytes_sandboxed || 0) / (1024 * 1024)).toFixed(2);
        cmSavedCell.title = `Estimated ~${fmt(d.tokens_saved || 0)} prompt tokens kept out of context (${mb} MB suppressed output ÷ 4 bytes/tok, single-turn lower bound)`;
      }
      if (document.getElementById('cm-bytes-sandboxed')) {
        const mb = ((d.bytes_sandboxed || 0) / (1024 * 1024)).toFixed(1);
        document.getElementById('cm-bytes-sandboxed').innerText = `${mb} MB`;
      }
      if (document.getElementById('cm-total-calls')) {
        const calls = Number(d.total_calls || 0);
        const el = document.getElementById('cm-total-calls');
        el.innerText = fmtCompact(calls);
        el.title = `${fmt(calls)} intercepted calls`;
      }
      const cmCallsDetail = document.getElementById('cm-calls-detail');
      if (cmCallsDetail) {
        const entries = Object.entries(d.by_tool || {});
        const detailText = entries.length
          ? entries.slice(0, 3).map(([t, info]) => `${t}: ${fmtCompact(info.calls)}`).join(' · ')
          : 'No intercepted calls';
        cmCallsDetail.innerText = detailText;
        cmCallsDetail.title = entries.length
          ? entries.map(([t, info]) => `${t}: ${fmt(info.calls)} calls`).join(' · ')
          : 'No intercepted calls';
      }
      if (document.getElementById('cm-last-updated') && d.last_updated) {
        const el = document.getElementById('cm-last-updated');
        el.innerText = `Last sync: ${_shortStamp(d.last_updated)}`;
        el.title = `Last context-mode sync: ${d.last_updated}`;
      }
      renderContextModeDaily(d);
      updateOptimizerGridVisibility();
    }

    async function loadContextModeData(seq) {
      const gen = (typeof seq === 'number') ? seq : _analyticsSeq;
      try {
        const res = await fetch('/api/context-mode/stats');
        const d = await res.json();
        if (gen !== _analyticsSeq) return; // stale: a newer analytics load started
        try { localStorage.setItem('ag_last_cm', JSON.stringify(d)); } catch (e) {}
        _applyContextModeData(d);
      } catch (e) {
        if (gen !== _analyticsSeq) return;
        console.error('Failed to load context-mode stats:', e);
        updateOptimizerGridVisibility();
      }
    }

    const AGY_FAST_SHORT_NAMES = {
      batch_search: 'search',
      apply_edits: 'edit',
      quick_outline: 'outline',
      read_slices: 'slice',
      run_checks: 'check'
    };

    function _applyAgyFastData(d) {
      if (!d) return;
      optimizerCardState.agyFast = d;

      const verBadge = document.getElementById('af-version-badge');
      if (verBadge) {
        verBadge.innerText = d.version ? `v${d.version}` : 'Not Installed';
        const modeLabel = d.tool_loading && d.tool_loading !== 'unknown' ? d.tool_loading : 'mcp';
        verBadge.title = d.installed
          ? `agy-fast v${d.version || '--'} (${modeLabel} mode · hook ${d.hook_ready ? 'ok' : 'missing'})`
          : 'agy-fast plugin not detected';
      }

      const statusLabel = d.active ? 'Active' : (d.installed ? 'Ready' : 'Offline');
      setOptimizerStatusBadge(document.getElementById('af-status-badge'), Boolean(d.active), statusLabel, statusLabel);

      const batchBadge = document.getElementById('af-batch-badge');
      if (batchBadge) {
        const mult = Number(d.batch_multiplier || 0);
        batchBadge.innerText = `${mult.toFixed(1)}× batch`;
      }

      if (document.getElementById('af-tokens-saved')) {
        const tok = d.tokens_saved || 0;
        const el = document.getElementById('af-tokens-saved');
        el.innerText = tok > 0 ? `~${fmtCompact(tok)}` : '0';
        el.title = `~${fmt(tok)} conservative uncached tokens saved`;
      }
      const afSavedCell = document.getElementById('af-saved-cell');
      if (afSavedCell) {
        afSavedCell.title = `Conservative uncached tokens saved: ~${fmt(d.outline_tokens_saved || 0)} tok (outline file-reads avoided) + ~${fmt(d.turn_tokens_saved || 0)} tok (collapsed turn output) · Plus ~${fmt(d.cache_reads_avoided || 0)} cached prefix re-reads avoided`;
      }
      if (document.getElementById('af-batched-ops')) {
        const v = Number(d.batched_ops || 0);
        const el = document.getElementById('af-batched-ops');
        el.innerText = fmtCompact(v);
        el.title = `${fmt(v)} batched operations`;
      }
      if (document.getElementById('af-turns-saved')) {
        const v = Number(d.turns_saved || 0);
        const el = document.getElementById('af-turns-saved');
        el.innerText = fmtCompact(v);
        el.title = `${fmt(v)} turns saved`;
      }
      if (document.getElementById('af-total-calls')) {
        const v = Number(d.total_calls || 0);
        const el = document.getElementById('af-total-calls');
        el.innerText = fmtCompact(v);
        el.title = `${fmt(v)} total calls`;
      }

      const afCallsDetail = document.getElementById('af-calls-detail');
      if (afCallsDetail) {
        const entries = Object.entries(d.by_tool || {});
        const detailText = entries.length
          ? entries.slice(0, 3).map(([t, info]) => `${AGY_FAST_SHORT_NAMES[t] || t}: ${fmtCompact(info.calls)}`).join(' · ')
          : (d.installed ? 'Ready for batched MCP calls' : 'Plugin not installed');
        afCallsDetail.innerText = detailText;
        afCallsDetail.title = entries.length
          ? entries.map(([t, info]) => `${AGY_FAST_SHORT_NAMES[t] || t}: ${fmt(info.calls)} calls`).join(' · ')
          : detailText;
      }

      const healthEl = document.getElementById('af-health-detail');
      if (healthEl) {
        const h = d.health || {};
        const spills = h.spills || 0;
        const errs = (h.errors || 0) + (h.corrupted_args || 0);
        const sessFast = d.sessions_with_fast || 0;
        const snaps = d.sessions_with_snapshot || 0;
        healthEl.innerText = errs > 0
          ? `${sessFast} sess · ${spills} spills · ${errs} err`
          : `${sessFast} sess · ${spills} spills`;
        const speedTip = (d.with_fast_tps > 0 && d.baseline_tps > 0)
          ? ` · ${d.with_fast_tps} vs ${d.baseline_tps} tok/s`
          : '';
        healthEl.title = `Sessions: ${sessFast}/${d.total_sessions || 0} · Snapshots: ${snaps} · Spills: ${spills} · Errors: ${h.errors || 0} · Corrupted args: ${h.corrupted_args || 0}${speedTip}`;
      }

      renderAgyFastDaily(d);
      updateOptimizerGridVisibility();
    }

    async function loadAgyFastData(seq) {
      const gen = (typeof seq === 'number') ? seq : _analyticsSeq;
      try {
        const res = await fetch('/api/agy-fast/stats');
        const d = await res.json();
        if (gen !== _analyticsSeq) return; // stale: a newer analytics load started
        try { localStorage.setItem('ag_last_af', JSON.stringify(d)); } catch (e) {}
        _applyAgyFastData(d);
      } catch (e) {
        if (gen !== _analyticsSeq) return;
        console.error('Failed to load agy-fast stats:', e);
        updateOptimizerGridVisibility();
      }
    }

    // Lazy one-shot paint of the optimizer cards from localStorage the first time the
    // (hidden by default) Analytics tab is actually opened. Keeps window startup cheap.
    function _hydrateAnalyticsLocal() {
      if (_analyticsLocalHydrated) return;
      _analyticsLocalHydrated = true;
      try {
        const cachedCm = localStorage.getItem('ag_last_cm');
        if (cachedCm) _applyContextModeData(JSON.parse(cachedCm));
      } catch (e) {}
      try {
        const cachedAf = localStorage.getItem('ag_last_af');
        if (cachedAf) _applyAgyFastData(JSON.parse(cachedAf));
      } catch (e) {}
    }

    function formatShortDay(isoDate) {
      if (!isoDate) return '--';
      const parts = isoDate.split('-');
      if (parts.length !== 3) return isoDate;
      const dt = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
      return dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
    }

    function formatFullDay(isoDate) {
      if (!isoDate) return '--';
      const parts = isoDate.split('-');
      if (parts.length !== 3) return isoDate;
      const dt = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
      return dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
    }

    function formatShortMonth(ym, includeYear = false) {
      if (!ym) return '--';
      const parts = ym.split('-');
      if (parts.length < 2) return ym;
      const dt = new Date(Number(parts[0]), Number(parts[1]) - 1, 1);
      const mon = dt.toLocaleDateString('en-US', { month: 'short' });
      return includeYear ? `${mon} '${String(parts[0]).slice(-2)}` : mon;
    }

    function formatFullMonth(ym) {
      if (!ym) return '--';
      const parts = ym.split('-');
      if (parts.length < 2) return ym;
      const dt = new Date(Number(parts[0]), Number(parts[1]) - 1, 1);
      return dt.toLocaleDateString('en-US', { month: 'long', year: 'numeric' });
    }

    function renderOptimizerActivityDaily(d, opts) {
      const container = document.getElementById(opts.containerId);
      if (!container) return;
      container.innerHTML = '';

      const daily = Array.isArray(d.daily) ? d.daily : [];
      const totalDays = d.total_days || daily.length;
      const activeDays = d.active_days || 0;
      const peakDay = d.peak_day;

      const titleEl = document.getElementById(opts.titleId);
      const activeBadge = document.getElementById(opts.activeId);
      const peakBadge = document.getElementById(opts.peakId);

      if (daily.length === 0) {
        if (titleEl) titleEl.innerText = opts.dayTitle;
        if (activeBadge) activeBadge.innerText = '0d active';
        if (peakBadge) peakBadge.innerText = 'Peak: --';
        container.innerHTML = `<div class="w-full h-full flex items-center justify-center text-[10px] font-mono swiss-text-muted">${opts.emptyText}</div>`;
        return;
      }

      // Switch automatically to monthly rollup after 6 months (>180d) or when daily columns get crowded (<4px/day)
      const containerWidth = container.clientWidth || 0;
      const isCrowded = containerWidth > 0 && (containerWidth / daily.length) < 4;
      const useMonthly = daily.length > 180 || isCrowded;

      let series = [];
      let peakKey = peakDay;

      if (useMonthly) {
        const monthMap = new Map();
        daily.forEach(item => {
          const ym = (item.date || '').slice(0, 7);
          if (!ym) return;
          if (!monthMap.has(ym)) {
            monthMap.set(ym, { key: ym, calls: 0, sessions: 0, secMetric: 0, terMetric: 0, quaMetric: 0, active_days: 0 });
          }
          const m = monthMap.get(ym);
          const c = item.calls || 0;
          const s = item.sessions || 0;
          m.calls += c;
          m.sessions += s;
          m.secMetric += (item[opts.secondaryField] || 0);
          m.terMetric += (opts.tertiaryField ? (item[opts.tertiaryField] || 0) : 0);
          m.quaMetric += (opts.quaternaryField ? (item[opts.quaternaryField] || 0) : 0);
          if (c > 0 || s > 0) m.active_days += 1;
        });
        series = Array.from(monthMap.values());

        let peakScore = 0;
        let activeMonths = 0;
        peakKey = null;
        series.forEach(m => {
          if (m.calls > 0 || m.sessions > 0) activeMonths += 1;
          const score = m.calls > 0 ? m.calls : (m.sessions * 0.01);
          if (score > peakScore) {
            peakScore = score;
            peakKey = m.key;
          }
        });

        const spansMultiYear = series.length > 1 && series[0].key.slice(0, 4) !== series[series.length - 1].key.slice(0, 4);
        if (titleEl) titleEl.innerText = opts.monthTitle;
        if (activeBadge) activeBadge.innerText = `${activeMonths}m/${series.length}m active`;
        if (peakBadge) peakBadge.innerText = peakKey ? `Peak: ${formatShortMonth(peakKey, spansMultiYear)}` : 'Peak: --';
      } else {
        series = daily.map(item => ({
          key: item.date,
          calls: item.calls || 0,
          sessions: item.sessions || 0,
          secMetric: item[opts.secondaryField] || 0,
          terMetric: opts.tertiaryField ? (item[opts.tertiaryField] || 0) : 0,
          quaMetric: opts.quaternaryField ? (item[opts.quaternaryField] || 0) : 0,
          active_days: ((item.calls || 0) > 0 || (item.sessions || 0) > 0) ? 1 : 0
        }));
        if (titleEl) titleEl.innerText = opts.dayTitle;
        if (activeBadge) activeBadge.innerText = totalDays > 0 ? `${activeDays}d/${totalDays}d active` : '0d active';
        if (peakBadge) peakBadge.innerText = peakDay ? `Peak: ${formatShortDay(peakDay)}` : 'Peak: --';
      }

      let maxVal = 0;
      series.forEach(item => {
        if (item.calls > maxVal) maxVal = item.calls;
      });
      const useCalls = maxVal > 0;
      if (!useCalls) {
        series.forEach(item => {
          if (item.sessions > maxVal) maxVal = item.sessions;
        });
      }
      const denom = Math.max(1, maxVal);

      const n = series.length;
      const labelIndices = new Set([0, n - 1]);
      if (useMonthly && n <= 12) {
        for (let i = 0; i < n; i++) labelIndices.add(i);
      } else if (n >= 6) {
        const steps = Math.min(4, Math.floor(n / 4));
        for (let s = 1; s < steps; s++) {
          const idx = Math.round((s * (n - 1)) / steps);
          if (idx > 1 && idx < n - 2) labelIndices.add(idx);
        }
      }

      const spansMultiYear = useMonthly && n > 1 && series[0].key.slice(0, 4) !== series[n - 1].key.slice(0, 4);
      const colPadding = useMonthly ? (n > 24 ? '0 1px' : '0 2px') : (n > 60 ? '0 0.5px' : n > 35 ? '0 1px' : '0 1.5px');
      const barMinWidth = useMonthly ? '4px' : (n > 90 ? '1px' : '2px');
      const barMaxWidth = useMonthly ? '18px' : (n === 1 ? '22px' : n <= 7 ? '16px' : '10px');
      const maxBarPx = 38;
      const frag = document.createDocumentFragment();

      series.forEach((item, idx) => {
        const calls = item.calls;
        const sessions = item.sessions;
        const metric = useCalls ? calls : sessions;

        let barPx = 2;
        let barCls = opts.barEmpty;
        if (calls > 0) {
          barPx = Math.max(5, Math.round((metric / denom) * maxBarPx));
          barCls = (item.key === peakKey) ? opts.barPeak : opts.barActive;
        } else if (sessions > 0) {
          barPx = Math.max(4, useCalls ? 6 : Math.round((sessions / denom) * maxBarPx));
          barCls = opts.barIdle;
        }

        const col = document.createElement('div');
        col.className = 'swiss-chart-col group';
        col.style.padding = colPadding;

        const tip = document.createElement('div');
        tip.className = 'pointer-events-none opacity-0 group-hover:opacity-100 transition-opacity duration-150 absolute -top-12 left-1/2 -translate-x-1/2 px-2 py-1 swiss-tooltip text-[10px] font-mono whitespace-nowrap z-30 flex flex-col items-center gap-0.5';
        const tipTitle = useMonthly ? formatFullMonth(item.key) : formatFullDay(item.key);
        const tipSub = useMonthly
          ? `${item.active_days}d · ${sessions} sess`
          : `${sessions} sess`;
        tip.innerHTML = opts.renderTooltip(tipTitle, calls, tipSub, item);

        const bar = document.createElement('div');
        bar.className = `swiss-bar ${barCls}`;
        bar.style.height = `${barPx}px`;
        bar.style.maxWidth = barMaxWidth;
        bar.style.minWidth = barMinWidth;

        const lbl = document.createElement('div');
        const alignCls = n === 1 ? 'justify-center' : (idx === 0) ? 'justify-start' : (idx === n - 1) ? 'justify-end' : 'justify-center';
        lbl.className = `h-3.5 flex items-center ${alignCls} w-full select-none mt-0.5 overflow-visible`;
        if (labelIndices.has(idx)) {
          const shortLbl = useMonthly
            ? formatShortMonth(item.key, spansMultiYear && (idx === 0 || idx === n - 1 || item.key.endsWith('-01')))
            : formatShortDay(item.key);
          lbl.innerHTML = `<span class="text-[8.5px] font-mono swiss-text-muted leading-none whitespace-nowrap">${shortLbl}</span>`;
        } else {
          lbl.innerHTML = `<span class="text-[7px] swiss-text-muted leading-none">·</span>`;
        }

        col.appendChild(tip);
        col.appendChild(bar);
        col.appendChild(lbl);
        frag.appendChild(col);
      });
      container.appendChild(frag);
    }

    function renderContextModeDaily(d) {
      renderOptimizerActivityDaily(d, {
        containerId: 'cm-daily-bars',
        titleId: 'cm-chart-title',
        activeId: 'cm-active-days-label',
        peakId: 'cm-peak-day-badge',
        dayTitle: 'Shield Activity by Day (All Time)',
        monthTitle: 'Shield Activity by Month (All Time)',
        emptyText: 'No context-mode history yet',
        secondaryField: 'tokens_saved',
        barPeak: 'cm-bar-peak',
        barActive: 'cm-bar-active',
        barIdle: 'cm-bar-idle',
        barEmpty: 'cm-bar-empty',
        renderTooltip: (title, calls, tipSub, item) => `
          <div class="font-bold swiss-text-primary">${title}</div>
          <div class="swiss-text-sage font-semibold">${fmt(calls)} calls <span class="swiss-text-muted font-normal">(${tipSub})</span></div>
          <div class="swiss-text-secondary text-[9px]">${fmt(item.secMetric)} tok shielded</div>
        `
      });
    }

    function renderAgyFastDaily(d) {
      renderOptimizerActivityDaily(d, {
        containerId: 'af-daily-bars',
        titleId: 'af-chart-title',
        activeId: 'af-active-days-label',
        peakId: 'af-peak-day-badge',
        dayTitle: 'Fast Activity by Day (All Time)',
        monthTitle: 'Fast Activity by Month (All Time)',
        emptyText: d.installed ? 'No agy-fast calls logged yet' : 'agy-fast plugin not installed',
        secondaryField: 'batched_ops',
        tertiaryField: 'turns_saved',
        quaternaryField: 'tokens_saved',
        barPeak: 'af-bar-peak',
        barActive: 'af-bar-active',
        barIdle: 'af-bar-idle',
        barEmpty: 'af-bar-empty',
        renderTooltip: (title, calls, tipSub, item) => `
          <div class="font-bold swiss-text-primary">${title}</div>
          <div class="swiss-text-accent font-semibold">${fmt(calls)} calls <span class="swiss-text-muted font-normal">(${tipSub})</span></div>
          <div class="swiss-text-secondary text-[9px]">${fmt(item.secMetric)} ops · ${fmt(item.terMetric)} turns · ~${fmt(item.quaMetric)} tok saved</div>
        `
      });
    }

async function loadAnalytics() {
      _hydrateAnalyticsLocal();
      // New generation: any in-flight response from an older load is discarded on arrival.
      const gen = ++_analyticsSeq;

      if (analyticsSource !== 'antigravity' && !opencodeAvailable) analyticsSource = 'antigravity';
      const accSel = document.getElementById('analytics-account-select');
      const acc = accSel ? accSel.value : 'all';

      // Keep mode controls in sync (source dropdown may be hidden/unavailable).
      const aSel = document.getElementById('analytics-source-select');
      if (aSel) aSel.value = analyticsSource;
      _updateOpenCodeModelSelectVisibility();

      // Fire optimizer cards, heatmap, and hourly in parallel immediately (do not wait on summary)
      if (analyticsSource !== 'opencode') {
        loadContextModeData(gen);
        loadAgyFastData(gen);
      } else {
        const grid = document.getElementById('opt-dual-grid');
        if (grid) grid.classList.add('opt-hidden');
      }
      loadHeatmapData(acc, false, gen);
      loadHourlyData(acc, gen);

      let summaryUrl = `/api/tokens/summary?range=${currentTimeRange}&account=${encodeURIComponent(acc)}&source=${analyticsSource}`;
      if (analyticsSource !== 'antigravity') {
        summaryUrl += `&scope=${encodeURIComponent(opencodeScope)}&model=${encodeURIComponent(opencodeModelFilter)}`;
      }
      try {
        const res = await fetch(summaryUrl);
        const data = await res.json();
        if (gen !== _analyticsSeq) return; // stale response for an outdated range/account/source
        renderAnalyticsData(data);
      } catch (e) {
        if (gen !== _analyticsSeq) return;
        console.error('Failed to load token analytics:', e);
      }
    }

    function _setKpiChrome(src) {
      const map = {
        antigravity: {
          l1: 'Total Volume', b1: 'VOLUME',
          l2: 'Prompt Cache Hit', b2: 'CACHE', f2: 'Saved Bandwidth',
          l3: 'I/O Volume Ratio', b3: 'I/O',
          l4: 'Avg Output Speed', b4: 'SPEED', f4: 'Hourly Burn'
        },
        opencode: {
          l1: 'OpenCode Volume', b1: 'VOLUME',
          l2: 'Cache Hit Rate', b2: 'CACHE', f2: 'Saved Bandwidth',
          l3: 'Reasoning Share', b3: 'REASON',
          l4: 'Decode Speed', b4: 'SPEED', f4: 'Median'
        },
        combined: {
          l1: 'Combined Volume', b1: 'VOLUME',
          l2: 'Blended Cache Hit', b2: 'CACHE', f2: 'Cache Split',
          l3: 'Offload Split', b3: 'AGY / OC',
          l4: 'Antigravity Speed', b4: 'SPEED', f4: 'OpenCode Go'
        }
      };
      const m = map[src] || map.antigravity;
      const set = (id, text) => { const el = document.getElementById(id); if (el) el.innerText = text; };
      set('kpi-1-label', m.l1); set('kpi-1-badge', m.b1);
      set('kpi-2-label', m.l2); set('kpi-2-badge', m.b2); set('kpi-2-foot-label', m.f2);
      set('kpi-3-label', m.l3); set('kpi-3-badge', m.b3);
      set('kpi-4-label', m.l4); set('kpi-4-badge', m.b4); set('kpi-4-foot-label', m.f4);
    }

    function _fmtRate(v) {
      const n = Number(v || 0);
      return n > 0 ? n.toFixed(1) : '0.0';
    }

    function _fmtUsd(v) {
      const n = Number(v || 0);
      if (n >= 1000) return '$' + (n / 1000).toFixed(1) + 'k';
      return '$' + n.toFixed(2);
    }

    // Short local timestamp (HH:MM) with the full value kept in tooltips.
    function _shortStamp(v) {
      if (!v) return '--';
      const s = String(v);
      const m = s.match(/(\d{2}:\d{2})/);
      if (m) return m[1];
      return s.length > 19 ? s.slice(0, 19) : s;
    }

    let opencodeGoConsoleUrl = 'https://opencode.ai/console';

    function _ocUsageWindow(label, win, isMonthly, isLoading) {
      const hasWin = Boolean(win && (win.percent_used !== undefined || win.percent_remaining !== undefined));
      if (!hasWin) {
        const stateText = isLoading ? 'Syncing…' : 'Unavailable';
        return `
          <div class="oc-go-window">
            <div class="oc-go-window-head">
              <span class="oc-go-window-title">${label}</span>
              <span class="oc-go-window-val swiss-text-muted">--</span>
            </div>
            <div class="oc-go-window-track">
              <div class="oc-go-window-fill" style="width: 0%; background-color: var(--border-subtle);"></div>
            </div>
            <div class="oc-go-window-foot">
              <span class="oc-go-window-reset">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
                <span>${stateText}</span>
              </span>
              <span class="oc-go-window-time">--</span>
            </div>
          </div>
        `;
      }
      const w = win;
      let used = Number(w.percent_used);
      if (!isFinite(used)) {
        const rem = Number(w.percent_remaining);
        used = isFinite(rem) ? (100 - rem) : 0;
      }
      used = Math.max(0, Math.min(100, used));
      const barWidth = used > 0 ? Math.max(3, used) : 0;
      const valCls = used >= 85 ? 'swiss-text-accent' : (used >= 60 ? 'text-amber-300' : 'swiss-text-primary');
      const barColor = used >= 85 ? 'var(--accent)' : (used >= 60 ? 'var(--amber-text)' : 'var(--sage-text)');
      const delta = w.reset_delta ? String(w.reset_delta) : '';
      const local = w.reset_local ? String(w.reset_local) : '';
      const verb = isMonthly ? 'Renews in' : 'Resets in';
      const resetText = !delta
        ? 'Reset time n/a'
        : (delta === 'Ready' ? 'Ready' : `${verb} ${delta}`);
      return `
        <div class="oc-go-window">
          <div class="oc-go-window-head">
            <span class="oc-go-window-title">${label}</span>
            <span class="oc-go-window-val ${valCls}" title="${_escHtml(used.toFixed(1))}% of window used">${used.toFixed(0)}% used</span>
          </div>
          <div class="oc-go-window-track" title="${_escHtml(used.toFixed(1))}% used · ${_escHtml((100 - used).toFixed(1))}% remaining">
            <div class="oc-go-window-fill" style="width: ${barWidth}%; background-color: ${barColor};"></div>
          </div>
          <div class="oc-go-window-foot">
            <span class="oc-go-window-reset" title="${_escHtml(resetText)}">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
              <span>${_escHtml(resetText)}</span>
            </span>
            <span class="oc-go-window-time" title="${_escHtml(local || 'Exact reset time unavailable')}">${_escHtml(local || '--')}</span>
          </div>
        </div>
      `;
    }

    function renderOpenCodeGoAccountCard(usage, settingEnabled) {
      const section = document.getElementById('opencode-go-accounts-section');
      if (!section) return;
      const enabled = settingEnabled !== false && (!usage || usage.enabled !== false);
      const show = Boolean(usage && usage.available && enabled && usage.detected !== false);
      section.classList.toggle('opt-hidden', !show);
      if (!show) return;

      if (usage.console_url) {
        const cu = String(usage.console_url);
        if (/^https:\/\/(?:[a-z0-9-]+\.)?opencode\.ai(\/|$)/i.test(cu)) opencodeGoConsoleUrl = cu;
      }

      const local = usage.local || {};
      const windows = usage.windows || {};

      const orgBadge = document.getElementById('oc-acc-org-badge');
      if (orgBadge) {
        orgBadge.innerText = usage.org_name || 'Go Plan';
        orgBadge.title = usage.org_name ? `OpenCode Go organization: ${usage.org_name}` : 'OpenCode Go plan';
      }

      const workers = Number(local.active_workers || 0);
      const workersBadge = document.getElementById('oc-acc-workers-badge');
      if (workersBadge) {
        workersBadge.innerHTML = `<span class="status-dot w-1.5 h-1.5 shrink-0" style="background-color: ${workers > 0 ? 'var(--sage-text)' : 'var(--text-muted)'}; border-radius: 1px;" aria-hidden="true"></span><span>${workers > 0 ? workers + ' Live' : 'Idle'}</span>`;
        workersBadge.className = workers > 0 ? 'swiss-badge swiss-badge-sage gap-1' : 'swiss-badge gap-1';
        workersBadge.title = workers > 0 ? `${workers} active OpenCode worker session(s)` : 'No active OpenCode worker sessions';
      }

      const monthly = windows.monthly || {};
      const renewBadge = document.getElementById('oc-acc-renew-badge');
      if (renewBadge) {
        if (monthly.reset_delta) {
          renewBadge.innerText = `Renews in ${monthly.reset_delta}`;
          renewBadge.title = monthly.reset_local ? `Monthly quota renews at ${monthly.reset_local}` : 'Monthly quota renewal window';
          renewBadge.classList.remove('opt-hidden');
        } else {
          renewBadge.classList.add('opt-hidden');
        }
      }

      const emailEl = document.getElementById('oc-acc-email');
      if (emailEl) {
        emailEl.innerText = usage.email || 'OpenCode Go (local)';
        emailEl.title = usage.email || 'Local OpenCode Go telemetry';
      }

      const noteEl = document.getElementById('oc-acc-status-note');
      if (noteEl) {
        let note = 'No usage data';
        if (usage.loading) note = 'Refreshing…';
        else if (usage.auth_error) note = 'Sign-in required';
        else if (usage.error) note = 'Refresh failed';
        else if (usage.stale) note = 'Cached snapshot';
        else if (usage.fetched_at) note = `Updated ${_shortStamp(usage.fetched_at)}`;
        noteEl.innerText = note;
        noteEl.title = usage.fetched_at ? `Fetched at ${usage.fetched_at}` : note;
      }

      const alertEl = document.getElementById('oc-acc-alert');
      if (alertEl) {
        if (usage.auth_error) {
          alertEl.innerHTML = 'OpenCode Go credentials are missing or expired. Run <strong>opencode auth login</strong>, then refresh.';
          alertEl.classList.remove('opt-hidden');
        } else if (usage.error) {
          alertEl.innerText = `OpenCode Go usage unavailable: ${usage.error}`;
          alertEl.classList.remove('opt-hidden');
        } else {
          alertEl.classList.add('opt-hidden');
          alertEl.innerText = '';
        }
      }

      const grid = document.getElementById('oc-acc-limits-grid');
      if (grid) {
        const isLoading = Boolean(usage.loading);
        grid.innerHTML = _ocUsageWindow('5-Hour Window', windows.rolling, false, isLoading)
          + _ocUsageWindow('Weekly Limit', windows.weekly, false, isLoading)
          + _ocUsageWindow('Monthly Limit', windows.monthly, true, isLoading);
      }

      renderOpenCodeMonthlyPaceChart((usage && usage.monthly_pace) ? usage.monthly_pace : null);

      const topModelEl = document.getElementById('oc-acc-top-model');
      if (topModelEl) {
        const topModel = local.top_model ? String(local.top_model) : '';
        const topPct = Number(local.top_model_pct || 0);
        if (topModel) {
          topModelEl.innerText = `Top: ${topModel}${topPct > 0 ? ' · ' + topPct.toFixed(0) + '%' : ''}`;
          topModelEl.title = `Top model this month: ${topModel}${topPct > 0 ? ` (${topPct.toFixed(1)}% of tokens)` : ''}`;
        } else {
          topModelEl.innerText = 'Top: —';
          topModelEl.title = 'No model usage recorded this month';
        }
      }

      const summaryEl = document.getElementById('oc-acc-local-summary');
      if (summaryEl) {
        const monthGross = Number(local.month_gross_tokens || 0);
        const monthTokens = Number(local.month_tokens || 0);
        const displayTokens = monthGross > 0 ? monthGross : monthTokens;
        const monthTurns = Number(local.month_turns || 0);
        summaryEl.innerText = `${fmtCompact(displayTokens)} tok · ${fmt(monthTurns)} turns`;
        summaryEl.title = `This month: ${fmt(monthTurns)} turns · ${fmt(displayTokens)} total tokens`
          + `${monthGross > 0 && monthTokens > 0 ? ` (${fmt(monthTokens)} uncached)` : ''}`
          + ` · ${fmt(local.month_sessions || 0)} sessions`
          + ` · API-equivalent ${_fmtUsd(local.api_equiv_usd || 0)}`
          + ` · decode ${_fmtRate(local.decode_tok_s)} tok/s`
          + ` · ${Number(local.active_workers || 0)} active worker(s)`;
      }
    }

    // ------------------------------------------------------------------
    // Monthly Usage & Pace Chart (OpenCode Go card)
    // Pure SVG, Chromium 83 / QtWebEngine 5.15 safe (no ES2021+ APIs).
    // ------------------------------------------------------------------
    function _paceNum(v) {
      const n = Math.round(Number(v) * 10) / 10;
      if (!isFinite(n)) return '0';
      return Number.isInteger(n) ? String(n) : n.toFixed(1);
    }

    function _paceDateInfo(pace, idx) {
      const parts = String((pace && pace.cycle_start_date) || '').split('-');
      const year = Number(parts[0]) || 2026;
      const month = (Number(parts[1]) || 1) - 1;
      const day = Number(parts[2]) || 1;
      const dt = new Date(Date.UTC(year, month, day + idx));
      const dows = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
      const mons = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
      return {
        short: mons[dt.getUTCMonth()].toUpperCase() + ' ' + dt.getUTCDate(),
        full: dows[dt.getUTCDay()] + ', ' + mons[dt.getUTCMonth()] + ' ' + dt.getUTCDate(),
      };
    }

    function renderOpenCodeMonthlyPaceChart(pace) {
      const section = document.getElementById('oc-acc-pace-section');
      const wrap = document.getElementById('oc-pace-chart-wrap');
      const host = document.getElementById('oc-pace-svg-host');
      const tooltip = document.getElementById('oc-pace-tooltip');
      const xaxis = document.getElementById('oc-pace-xaxis');
      const titleEl = document.getElementById('oc-pace-title');
      const subEl = document.getElementById('oc-pace-sub');
      if (!section) return;

      const hasPoints = Boolean(pace && pace.points && pace.points.length);
      _lastOpenCodePaceData = hasPoints ? pace : null;
      if (!hasPoints) {
        section.classList.add('opt-hidden');
        if (host) host.innerHTML = '';
        if (xaxis) xaxis.innerHTML = '';
        if (tooltip) tooltip.classList.add('opt-hidden');
        return;
      }
      section.classList.remove('opt-hidden');

      const percentUsed = Number(pace.percent_used) || 0;
      const projected = Number(pace.projected_pct) || 0;
      const pts = pace.points;
      const totalDays = Math.max(1, Number(pace.total_days) || 1);
      let todayIndex = Number(pace.today_index);
      if (!isFinite(todayIndex)) todayIndex = pts.length - 1;
      todayIndex = Math.max(0, Math.min(totalDays, todayIndex));

      if (titleEl) {
        titleEl.innerText = 'Monthly ' + _paceNum(percentUsed) + '% used';
        titleEl.title = _paceNum(percentUsed) + '% of the monthly OpenCode Go quota used';
      }
      if (subEl) {
        const renews = pace.renews_label ? String(pace.renews_label) : '';
        subEl.innerHTML = 'Go usage'
          + (renews ? ' &middot; Renews ' + _escHtml(renews) : '')
          + ' &middot; <span class="' + (projected > 100 ? 'oc-pace-over' : '') + '">On pace for '
          + _escHtml(_paceNum(projected)) + '%</span>';
        subEl.title = pace.has_local_daily
          ? 'Daily curve apportioned from local OpenCode Go logs and anchored to live monthly quota'
          : 'Linear monthly baseline anchored to live monthly quota (no local cycle logs yet)';
      }

      const width = Math.max(280, Math.round((wrap && wrap.clientWidth) || 720));
      const height = 148;
      const padL = 40;
      const padR = 16;
      const padT = 18;
      const padB = 8;
      const plotW = Math.max(1, width - padL - padR);
      const plotH = Math.max(1, height - padT - padB);
      const baseline = height - padB;

      function xFor(index) { return padL + (index / totalDays) * plotW; }

      let yMax = 150;
      const peak = Math.max(percentUsed, projected);
      if (peak > 140) {
        yMax = 200;
        while (yMax < peak + 10) yMax += 50;
      }
      const tickStep = yMax <= 250 ? 50 : 100;
      const ticks = [];
      for (let t = 0; t <= yMax; t += tickStep) ticks.push(t);

      function yFor(value) {
        const clamped = Math.min(Math.max(Number(value) || 0, 0), yMax);
        return padT + (1 - clamped / yMax) * plotH;
      }

      const paceColor = projected > 100 ? '#e55333' : '#dfb457';

      const actual = [];
      for (let i = 0; i < pts.length; i++) {
        const p = pts[i] || {};
        let dayIndex = Number(p.day_index);
        if (!isFinite(dayIndex)) dayIndex = i;
        if (dayIndex < 0 || dayIndex > todayIndex) continue;
        actual.push({
          idx: dayIndex,
          x: xFor(dayIndex),
          y: yFor(Number(p.used_pct) || 0),
          pt: p,
        });
      }
      if (!actual.length) {
        actual.push({ idx: todayIndex, x: xFor(todayIndex), y: yFor(percentUsed), pt: null });
      } else if (actual[actual.length - 1].idx < todayIndex) {
        actual.push({ idx: todayIndex, x: xFor(todayIndex), y: yFor(percentUsed), pt: null });
      }
      const lastActual = actual[actual.length - 1];
      const todayX = xFor(todayIndex);
      const todayY = yFor(percentUsed);
      const endX = xFor(totalDays);
      const projY = yFor(projected);

      const polyPoints = [];
      for (let i = 0; i < actual.length; i++) {
        polyPoints.push(actual[i].x.toFixed(1) + ',' + actual[i].y.toFixed(1));
      }
      const areaPoints = lastActual.x.toFixed(1) + ',' + baseline
        + ' ' + polyPoints.join(' ')
        + ' ' + actual[0].x.toFixed(1) + ',' + baseline;

      const projLabel = _paceNum(projected) + '%';
      const projLabelX = Math.min(endX + 2, width - 3);

      const svg = [];
      svg.push('<svg class="oc-pace-svg" width="' + width + '" height="' + height
        + '" viewBox="0 0 ' + width + ' ' + height
        + '" role="img" aria-label="Monthly usage and pace chart">');
      svg.push('<defs>');
      svg.push('<linearGradient id="ocPaceAreaFill" x1="0" y1="0" x2="0" y2="1">'
        + '<stop offset="0%" stop-color="rgba(82,196,126,0.14)"/>'
        + '<stop offset="100%" stop-color="rgba(82,196,126,0)"/></linearGradient>');
      svg.push('<pattern id="ocPaceHatch" width="7" height="7" patternUnits="userSpaceOnUse"'
        + ' patternTransform="rotate(-45)"><line x1="0" y1="0" x2="0" y2="7" stroke="'
        + paceColor + '" stroke-width="1" opacity="0.18"/></pattern>');
      svg.push('</defs>');

      // Gridlines + Y-axis labels.
      for (let t = 0; t < ticks.length; t++) {
        const tick = ticks[t];
        const y = yFor(tick);
        if (tick === 100) {
          svg.push('<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (width - padR)
            + '" y2="' + y.toFixed(1) + '" stroke="#4a4842" stroke-width="1" stroke-dasharray="3 4"/>');
        } else {
          svg.push('<line class="oc-pace-grid" x1="' + padL + '" y1="' + y.toFixed(1)
            + '" x2="' + (width - padR) + '" y2="' + y.toFixed(1) + '"/>');
        }
        svg.push('<text class="oc-pace-ylabel" x="' + (padL - 8) + '" y="' + (y + 3.5).toFixed(1)
          + '" text-anchor="end">' + tick + '%</text>');
      }

      // Today divider.
      svg.push('<line class="oc-pace-today-line" x1="' + todayX.toFixed(1) + '" y1="' + padT
        + '" x2="' + todayX.toFixed(1) + '" y2="' + baseline + '"/>');

      // Actual cumulative area + line.
      svg.push('<polygon fill="url(#ocPaceAreaFill)" points="' + areaPoints + '"/>');
      svg.push('<polyline fill="none" stroke="#52c47e" stroke-width="2" stroke-linejoin="round"'
        + ' stroke-linecap="round" points="' + polyPoints.join(' ') + '"/>');

      // Projected pace hatch + line.
      svg.push('<polygon fill="url(#ocPaceHatch)" points="'
        + todayX.toFixed(1) + ',' + todayY.toFixed(1)
        + ' ' + endX.toFixed(1) + ',' + projY.toFixed(1)
        + ' ' + endX.toFixed(1) + ',' + baseline
        + ' ' + todayX.toFixed(1) + ',' + baseline + '"/>');
      svg.push('<line x1="' + todayX.toFixed(1) + '" y1="' + todayY.toFixed(1)
        + '" x2="' + endX.toFixed(1) + '" y2="' + projY.toFixed(1)
        + '" stroke="' + paceColor + '" stroke-width="1.75" stroke-linecap="round"/>');

      // Today endpoint glow.
      svg.push('<circle cx="' + todayX.toFixed(1) + '" cy="' + todayY.toFixed(1)
        + '" r="7" fill="rgba(82,196,126,0.22)"/>');
      svg.push('<circle cx="' + todayX.toFixed(1) + '" cy="' + todayY.toFixed(1)
        + '" r="3.2" fill="#191917" stroke="#52c47e" stroke-width="2"/>');

      // Renewal endpoint glow + label.
      svg.push('<circle cx="' + endX.toFixed(1) + '" cy="' + projY.toFixed(1)
        + '" r="7" fill="' + (projected > 100 ? 'rgba(229,83,51,0.22)' : 'rgba(223,180,87,0.22)') + '"/>');
      svg.push('<circle cx="' + endX.toFixed(1) + '" cy="' + projY.toFixed(1)
        + '" r="3.2" fill="#191917" stroke="' + paceColor + '" stroke-width="2"/>');
      svg.push('<text class="oc-pace-endlabel" x="' + projLabelX.toFixed(1) + '" y="'
        + Math.max(11, projY - 9).toFixed(1) + '" text-anchor="end" fill="' + paceColor + '">'
        + projLabel + '</text>');

      // Hover crosshair group (populated on mousemove).
      svg.push('<g id="oc-pace-hover" style="display:none">'
        + '<line id="oc-pace-cross" class="oc-pace-cross" x1="0" y1="' + padT + '" x2="0" y2="' + baseline + '"/>'
        + '<circle id="oc-pace-hover-halo" r="7" fill="rgba(242,240,234,0.16)"/>'
        + '<circle id="oc-pace-hover-ring" r="3.2" fill="#191917" stroke="#f2f0ea" stroke-width="2"/>'
        + '</g>');

      // Transparent hit area covering the full plot.
      svg.push('<rect id="oc-pace-hit" x="' + padL + '" y="' + padT + '" width="' + plotW
        + '" height="' + plotH + '" fill="transparent" style="cursor:crosshair"/>');
      svg.push('</svg>');
      if (host) host.innerHTML = svg.join('');

      // Bottom recessed X-axis track.
      function clampTickX(px) {
        return Math.round(Math.max(26, Math.min(width - 26, px)));
      }
      if (xaxis) {
        const tickIdx = [0, Math.round(totalDays / 3), Math.round((2 * totalDays) / 3), totalDays];
        const xparts = [];
        for (let i = 0; i < tickIdx.length; i++) {
          const info = _paceDateInfo(pace, tickIdx[i]);
          const left = clampTickX(xFor(tickIdx[i]));
          xparts.push('<span class="oc-pace-xtick" style="left:' + left + 'px">' + _escHtml(info.short) + '</span>');
        }
        xparts.push('<span id="oc-pace-xtick-active" class="oc-pace-xtick-active opt-hidden" style="left:0px"></span>');
        xaxis.innerHTML = xparts.join('');
      }

      const hoverGroup = host ? host.querySelector('#oc-pace-hover') : null;
      const crossLine = host ? host.querySelector('#oc-pace-cross') : null;
      const hoverHalo = host ? host.querySelector('#oc-pace-hover-halo') : null;
      const hoverRing = host ? host.querySelector('#oc-pace-hover-ring') : null;
      const activeTick = xaxis ? xaxis.querySelector('#oc-pace-xtick-active') : null;
      const staticTicks = xaxis ? xaxis.querySelectorAll('.oc-pace-xtick') : [];

      function hideHover() {
        if (hoverGroup) hoverGroup.style.display = 'none';
        if (tooltip) tooltip.classList.add('opt-hidden');
        if (activeTick) activeTick.classList.add('opt-hidden');
        for (let i = 0; i < staticTicks.length; i++) staticTicks[i].style.visibility = '';
      }

      function showHover(ev) {
        if (!wrap || !host) return;
        const rect = wrap.getBoundingClientRect();
        const localX = ev.clientX - rect.left;
        let idx = Math.round(((localX - padL) / plotW) * totalDays);
        if (!isFinite(idx)) idx = 0;
        idx = Math.max(0, Math.min(totalDays, idx));

        const isFuture = idx > todayIndex;
        let valueAt = percentUsed;
        let pt = null;
        if (!isFuture) {
          for (let i = 0; i < actual.length; i++) {
            if (actual[i].idx === idx) { pt = actual[i].pt; break; }
          }
          valueAt = pt ? (Number(pt.used_pct) || 0) : (idx === todayIndex ? percentUsed : 0);
          if (idx === todayIndex) valueAt = percentUsed;
        } else {
          const span = Math.max(1, totalDays - todayIndex);
          const frac = (idx - todayIndex) / span;
          valueAt = percentUsed + (projected - percentUsed) * frac;
        }
        const hx = xFor(idx);
        const hy = yFor(valueAt);

        const activeStroke = isFuture ? paceColor : '#52c47e';
        const activeHalo = isFuture
          ? (projected > 100 ? 'rgba(229,83,51,0.26)' : 'rgba(223,180,87,0.26)')
          : 'rgba(82,196,126,0.28)';
        if (crossLine) {
          crossLine.setAttribute('x1', hx.toFixed(1));
          crossLine.setAttribute('x2', hx.toFixed(1));
        }
        if (hoverHalo) {
          hoverHalo.setAttribute('cx', hx.toFixed(1));
          hoverHalo.setAttribute('cy', hy.toFixed(1));
          hoverHalo.setAttribute('fill', activeHalo);
        }
        if (hoverRing) {
          hoverRing.setAttribute('cx', hx.toFixed(1));
          hoverRing.setAttribute('cy', hy.toFixed(1));
          hoverRing.setAttribute('stroke', activeStroke);
        }
        if (hoverGroup) hoverGroup.style.display = '';

        const info = _paceDateInfo(pace, idx);
        if (tooltip) {
          let html;
          if (!isFuture) {
            const dayPct = pt ? (Number(pt.day_pct) || 0) : 0;
            const reqs = pt ? (Number(pt.requests) || 0) : 0;
            html = '<div class="oc-pace-tt-head">' + _escHtml(info.full) + '</div>'
              + '<div class="oc-pace-tr oc-pace-tr-main oc-pace-tr-used"><span class="oc-pace-tr-k">Used</span><span class="oc-pace-tr-v">' + _escHtml(_paceNum(valueAt)) + '%</span></div>'
              + '<div class="oc-pace-tr oc-pace-tr-sub"><span class="oc-pace-tr-k">That day</span><span class="oc-pace-tr-v">+' + _escHtml(_paceNum(dayPct)) + '%</span></div>';
            if (pace.has_local_daily || reqs > 0) {
              html += '<div class="oc-pace-tr oc-pace-tr-sub"><span class="oc-pace-tr-k">Requests</span><span class="oc-pace-tr-v">' + fmt(reqs) + '</span></div>';
            } else {
              html += '<div class="oc-pace-tr oc-pace-tr-sub"><span class="oc-pace-tr-k">Local logs</span><span class="oc-pace-tr-v oc-pace-tr-dim">None yet</span></div>';
            }
          } else {
            const remaining = 100 - valueAt;
            const paceAccentCls = projected > 100 ? 'oc-pace-tr-over' : 'oc-pace-tr-pace';
            html = '<div class="oc-pace-tt-head">' + _escHtml(info.full) + ' &middot; Pace</div>'
              + '<div class="oc-pace-tr oc-pace-tr-main ' + paceAccentCls + '"><span class="oc-pace-tr-k">On pace</span><span class="oc-pace-tr-v">' + _escHtml(_paceNum(valueAt)) + '%</span></div>';
            if (valueAt > 100) {
              html += '<div class="oc-pace-tr oc-pace-tr-sub"><span class="oc-pace-tr-k">Over limit</span><span class="oc-pace-tr-v oc-pace-over">+' + _escHtml(_paceNum(valueAt - 100)) + '%</span></div>';
            } else {
              html += '<div class="oc-pace-tr oc-pace-tr-sub"><span class="oc-pace-tr-k">Remaining</span><span class="oc-pace-tr-v">' + _escHtml(_paceNum(Math.max(0, remaining))) + '%</span></div>';
            }
          }
          tooltip.innerHTML = html;
          tooltip.classList.remove('opt-hidden');
          const ttW = tooltip.offsetWidth || 150;
          const ttH = tooltip.offsetHeight || 84;
          let left = hx + 12;
          if (left + ttW > width - 4) left = hx - ttW - 12;
          if (left < 4) left = 4;
          let top = hy - ttH - 12;
          if (top < 2) top = hy + 14;
          if (top + ttH > height - 2) top = Math.max(2, height - ttH - 2);
          tooltip.style.left = Math.round(left) + 'px';
          tooltip.style.top = Math.round(top) + 'px';
        }

        if (activeTick && xaxis) {
          const tickLeft = clampTickX(hx);
          activeTick.innerText = info.short;
          activeTick.style.left = tickLeft + 'px';
          activeTick.classList.remove('opt-hidden');
          for (let i = 0; i < staticTicks.length; i++) {
            const tx = parseFloat(staticTicks[i].style.left) || 0;
            staticTicks[i].style.visibility = Math.abs(tx - tickLeft) < 46 ? 'hidden' : '';
          }
        }
      }

      if (host) {
        host.onmousemove = showHover;
        host.onmouseleave = hideHover;
      }
      hideHover();
    }

    window.addEventListener('resize', function () {
      if (_paceResizeTimer) clearTimeout(_paceResizeTimer);
      _paceResizeTimer = setTimeout(function () {
        _paceResizeTimer = null;
        if (_lastOpenCodePaceData) renderOpenCodeMonthlyPaceChart(_lastOpenCodePaceData);
      }, 120);
    });

    async function refreshOpenCodeUsage() {
      const icon = document.getElementById('oc-usage-refresh-icon');
      if (icon) icon.classList.add('animate-spin');
      try {
        const res = await fetch('/api/opencode/usage?refresh=1');
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const d = await res.json();
        const usage = (d && d.opencode_go_usage) ? d.opencode_go_usage : d;
        if (currentState) currentState.opencode_go_usage = usage;
        const settingEnabled = currentState ? currentState.enable_opencode_tracking !== false : true;
        renderOpenCodeGoAccountCard(usage, settingEnabled);
        if (usage && usage.auth_error) {
          showToast('OpenCode Go sign-in required — credentials missing or expired.', 'error', 4500);
        } else if (usage && usage.error) {
          showToast('OpenCode Go usage refresh failed: ' + usage.error, 'error', 4500);
        } else {
          showToast('OpenCode Go usage refreshed', 'success', 2500);
        }
      } catch (e) {
        showToast('Failed to refresh OpenCode Go usage: ' + e.message, 'error', 4500);
      } finally {
        if (icon) setTimeout(() => icon.classList.remove('animate-spin'), 500);
      }
    }

    function openOpenCodeConsole() {
      const url = /^https:\/\/(?:[a-z0-9-]+\.)?opencode\.ai(\/|$)/i.test(opencodeGoConsoleUrl)
        ? opencodeGoConsoleUrl
        : 'https://opencode.ai/console';
      window.open(url, '_blank');
    }

    function _populateOpenCodeModels(models) {
      const sel = document.getElementById('analytics-oc-model-select');
      if (!sel) return;
      const list = Array.isArray(models) ? models : [];
      const current = opencodeModelFilter || 'all';
      sel.innerHTML = '';
      const optAll = document.createElement('option');
      optAll.value = 'all';
      optAll.textContent = 'All Models';
      sel.appendChild(optAll);
      list.forEach(function (name) {
        if (!name) return;
        const opt = document.createElement('option');
        opt.value = name;
        opt.textContent = name;
        sel.appendChild(opt);
      });
      if (current !== 'all' && list.indexOf(current) === -1) {
        opencodeModelFilter = 'all';
        sel.value = 'all';
      } else {
        sel.value = current;
      }
    }

    function renderAnalyticsData(data) {
      data = data || {};
      let src = analyticsSource;
      if (data.source === 'opencode' && data.enabled === false) src = 'antigravity';
      else if (data.source === 'opencode' || data.source === 'combined') src = data.source;
      else if (analyticsSource !== 'antigravity' && !data.source) src = 'antigravity';

      const tot = data.totals || {};
      const totalTokens = tot.total_tokens || 0;
      const inp = tot.total_in || 0;
      const outp = tot.total_out || 0;
      const reasoning = tot.total_reasoning || 0;
      const cache = tot.total_cache || 0;
      const steps = tot.total_steps || 0;
      const sessions = tot.total_sessions || 0;
      const burn = data.burn_rate || {};
      const speed = data.speed || {};
      const offload = data.offload_split || {};

      _setKpiChrome(src);

      // Card Totals (shared across all sources)
      const heroTokensEl = document.getElementById('stat-total-tokens');
      if (heroTokensEl) {
        heroTokensEl.innerText = fmtCompact(totalTokens);
        heroTokensEl.title = `${fmt(totalTokens)} tokens`;
      }
      const turnsSubEl = document.getElementById('stat-turns-count');
      if (turnsSubEl) {
        turnsSubEl.innerText = `${fmt(steps)} turns · ${fmt(sessions)} sessions`;
        const grossNote = (src === 'opencode' && Number(tot.gross_tokens || 0) > totalTokens)
          ? ` · ${fmt(tot.gross_tokens)} gross tokens`
          : '';
        turnsSubEl.title = `${fmt(steps)} turns · ${fmt(sessions)} sessions${grossNote}`;
      }

      const cacheSubEl = document.getElementById('stat-cache-tokens');
      if (cacheSubEl) {
        cacheSubEl.innerText = `${fmtCompact(cache)} cached tokens`;
        cacheSubEl.title = `${fmt(cache)} cached tokens`;
      }

      const cacheRatio = (inp + cache) > 0 ? ((cache / (inp + cache)) * 100) : 0;
      const cacheRatioVal = typeof tot.cache_hit_rate === 'number' ? tot.cache_hit_rate : cacheRatio;
      const cacheRatioEl = document.getElementById('stat-cache-ratio');
      if (cacheRatioEl) {
        cacheRatioEl.innerText = `${cacheRatioVal.toFixed(1)}%`;
        cacheRatioEl.title = `${cacheRatioVal.toFixed(1)}% cache hit rate`;
      }

      // KPI 2 footer: split in Combined mode, bandwidth saved in single-source modes
      const foot2Label = document.getElementById('kpi-2-foot-label');
      const statSaved = document.getElementById('stat-quota-saved');
      if (src === 'combined') {
        if (foot2Label) foot2Label.innerText = 'Cache Split';
        if (statSaved) {
          statSaved.innerText = `AGY ${_fmtRate(offload.ag_cache_rate)}% · OC ${_fmtRate(offload.oc_cache_rate)}%`;
          statSaved.title = `Antigravity cache hit ${_fmtRate(offload.ag_cache_rate)}% · OpenCode Go cache hit ${_fmtRate(offload.oc_cache_rate)}%`;
        }
      } else {
        if (foot2Label) foot2Label.innerText = 'Saved Bandwidth';
        if (statSaved) {
          statSaved.innerText = `${fmtCompact(cache)} tok`;
          statSaved.title = `${fmt(cache)} cached tokens`;
        }
      }

      const avgCtx = tot.avg_context_per_session !== undefined && tot.avg_context_per_session !== null
        ? Number(tot.avg_context_per_session)
        : (steps > 0 ? Math.round((inp + cache) / Math.max(1, steps)) : 0);
      const avgCtxEl = document.getElementById('stat-avg-context');
      if (avgCtxEl) {
        avgCtxEl.innerText = fmtCompact(avgCtx);
        avgCtxEl.title = `${fmt(avgCtx)} average context tokens per session`;
      }

      const footLeft = document.getElementById('kpi-3-foot-left');
      const footRight = document.getElementById('kpi-3-foot-right');
      const metaLeft = document.getElementById('kpi-3-meta-left');
      const metaRight = document.getElementById('kpi-3-meta-right');
      const barIn = document.getElementById('stat-input-bar');
      const barOut = document.getElementById('stat-output-bar');
      const ratioEl = document.getElementById('stat-io-ratio');

      if (src === 'antigravity') {
        const inPct = totalTokens > 0 ? ((inp / totalTokens) * 100).toFixed(1) : 0;
        const outPct = totalTokens > 0 ? ((outp / totalTokens) * 100).toFixed(1) : 0;
        if (metaLeft) metaLeft.innerHTML = `In: <strong class="swiss-text-primary" id="stat-input-pct">${inPct}%</strong>`;
        if (metaRight) metaRight.innerHTML = `Out: <strong class="swiss-text-primary" id="stat-output-pct">${outPct}%</strong>`;
        if (barIn) barIn.style.width = `${inPct}%`;
        if (barOut) barOut.style.width = `${outPct}%`;
        if (footLeft) footLeft.innerHTML = `In: <strong title="${fmt(inp)}">${fmtCompact(inp)}</strong>`;
        if (footRight) footRight.innerHTML = `Out: <strong title="${fmt(outp)}">${fmtCompact(outp)}</strong>`;
        const ioRatio = outp > 0 ? (inp / outp).toFixed(1) : (inp > 0 ? 'inf' : '1.0');
        if (ratioEl) ratioEl.innerText = `${ioRatio} : 1`;
      } else if (src === 'opencode') {
        const active = reasoning + outp;
        const reasonShare = typeof tot.reasoning_pct === 'number' ? tot.reasoning_pct : (active > 0 ? (reasoning / active) * 100 : 0);
        const visShare = Math.max(0, 100 - reasonShare);
        if (ratioEl) ratioEl.innerText = `${reasonShare.toFixed(1)}%`;
        if (metaLeft) metaLeft.innerHTML = `Reasoning: <strong class="text-amber-300" id="stat-input-pct">${reasonShare.toFixed(1)}%</strong>`;
        if (metaRight) metaRight.innerHTML = `Visible: <strong class="swiss-text-primary" id="stat-output-pct">${visShare.toFixed(1)}%</strong>`;
        if (barIn) barIn.style.width = `${Math.max(0, Math.min(100, reasonShare))}%`;
        if (barOut) barOut.style.width = `${Math.max(0, Math.min(100, visShare))}%`;
        if (footLeft) footLeft.innerHTML = `Reas: <strong title="${fmt(reasoning)}">${fmtCompact(reasoning)}</strong>`;
        if (footRight) footRight.innerHTML = `Out: <strong title="${fmt(outp)}">${fmtCompact(outp)}</strong>`;
      } else {
        const agShare = Number(offload.ag_share_pct || 0);
        const ocShare = Number(offload.oc_share_pct || 0);
        const agTok = Number(offload.ag_tokens || inp);
        const ocTok = Number(offload.oc_tokens || outp);
        if (ratioEl) ratioEl.innerText = `${agShare.toFixed(0)}% : ${ocShare.toFixed(0)}%`;
        if (metaLeft) metaLeft.innerHTML = `AGY <strong class="swiss-text-primary" id="stat-input-pct">${agShare.toFixed(0)}%</strong>`;
        if (metaRight) metaRight.innerHTML = `OC <strong class="swiss-text-sage" id="stat-output-pct">${ocShare.toFixed(0)}%</strong>`;
        if (barIn) barIn.style.width = `${Math.max(0, Math.min(100, agShare))}%`;
        if (barOut) barOut.style.width = `${Math.max(0, Math.min(100, ocShare))}%`;
        if (footLeft) footLeft.innerHTML = `AGY: <strong title="${fmt(agTok)}">${fmtCompact(agTok)}</strong>`;
        if (footRight) footRight.innerHTML = `OC: <strong title="${fmt(ocTok)}">${fmtCompact(ocTok)}</strong>`;
      }

      // Velocity / speed card — keep Antigravity speed and OpenCode Go speed strictly separate
      // (Page 1 #top-burn-rate is owned exclusively by fetchStatus so neither pill ever flickers)
      const tpm = burn.tokens_per_min || 0;
      const burnTps = burn.tokens_per_sec !== undefined ? burn.tokens_per_sec : Number((tpm / 60.0).toFixed(1));
      const hourly = burn.tokens_last_hour !== undefined ? burn.tokens_last_hour : Math.round(tpm * 60);
      const agSpeed = (data.ag_speed && typeof data.ag_speed === 'object') ? data.ag_speed : null;
      const agTps = agSpeed
        ? Number(agSpeed.decode_tok_s || 0)
        : (offload.ag_tok_s !== undefined ? Number(offload.ag_tok_s) : burnTps);
      const ocTps = offload.oc_tok_s !== undefined ? Number(offload.oc_tok_s) : (speed.decode_tok_s !== undefined ? Number(speed.decode_tok_s) : 0);
      const peakTps = speed.peak_tok_s !== undefined ? Number(speed.peak_tok_s) : ocTps;

      const heroTps = src === 'opencode' ? ocTps : agTps;
      const statTps = document.getElementById('stat-tokens-per-sec');
      if (statTps) {
        if (src !== 'opencode' && agSpeed && Number(agSpeed.samples || 0) === 0) {
          statTps.innerText = '-- tok/s';
          statTps.title = 'No timed Antigravity turns in this range (legacy synthetic estimates excluded).';
        } else {
          statTps.innerText = `${_fmtRate(heroTps)} tok/s`;
          if (src !== 'opencode' && agSpeed) {
            statTps.title = `Inter-step estimate across ${fmt(agSpeed.samples)} timed turns · median ${_fmtRate(agSpeed.median_tok_s)} tok/s (Antigravity logs step-start timestamps only; excludes legacy 235/s placeholders and >600 tok/s 1s bursts).`;
          } else {
            statTps.title = '';
          }
        }
      }
      const statTpm = document.getElementById('stat-tokens-per-min');
      if (statTpm) {
        if (src === 'opencode') {
          statTpm.innerText = `Peak ${_fmtRate(peakTps)} tok/s`;
          statTpm.title = `Peak ${_fmtRate(peakTps)} tok/s · median ${_fmtRate(speed.median_tok_s)} tok/s`;
        } else if (agSpeed && Number(agSpeed.samples || 0) > 0) {
          statTpm.innerText = `${fmt(agSpeed.samples)} timed · med ${_fmtRate(agSpeed.median_tok_s)}/s`;
          statTpm.title = `${fmt(tpm)} tok/min last hour · ${fmt(hourly)} tok/h · ${fmt(agSpeed.samples)} real inter-step turns in selected range`;
        } else {
          statTpm.innerText = `${fmtCompact(Math.round(tpm))} tok/min`;
          statTpm.title = `${fmt(tpm)} tok/min · ${fmt(hourly)} tok/h`;
        }
      }
      const statHourly = document.getElementById('stat-hourly-burn');
      if (statHourly) {
        if (src === 'opencode') {
          statHourly.innerText = `${_fmtRate(speed.median_tok_s)} tok/s`;
          statHourly.title = `Median decode ${_fmtRate(speed.median_tok_s)} tok/s`;
        } else if (src === 'combined') {
          statHourly.innerText = `${_fmtRate(ocTps)} tok/s`;
          statHourly.title = `OpenCode Go ${_fmtRate(ocTps)} tok/s (Antigravity is shown separately: ${_fmtRate(agTps)} tok/s)`;
        } else {
          statHourly.innerText = `${fmtCompact(hourly)} tok/h`;
          statHourly.title = `${fmt(hourly)} tokens in the last hour`;
        }
      }

      // Model selector population for OpenCode
      if (Array.isArray(data.available_models)) _populateOpenCodeModels(data.available_models);

      // Telemetry panels visibility: show OpenCode Go deep cards in BOTH Combined (default) and OpenCode Only modes
      const ocGrid = document.getElementById('oc-telemetry-grid');
      if (ocGrid) {
        if (src === 'opencode' || src === 'combined') ocGrid.classList.remove('opt-hidden');
        else ocGrid.classList.add('opt-hidden');
      }
      const optGrid = document.getElementById('opt-dual-grid');
      if (optGrid && src === 'opencode') optGrid.classList.add('opt-hidden');

      if (src === 'opencode' || src === 'combined') renderOpenCodeTelemetry(data);

      // Timeline & Model Split & Events
      renderSvgChart(data.timeline || []);
      renderModelSplit(data.by_model || [], totalTokens);
      renderEventsTable(data.recent_events || []);
    }

    function renderOpenCodeTelemetry(data) {
      if (!data) return;
      const tot = data.opencode_totals || data.totals || {};
      const sp = data.speed || {};
      const rel = data.reliability || {};
      const tools = data.tools || {};
      const setTxt = (id, text) => { const el = document.getElementById(id); if (el) el.innerText = text; };

      const decode = Number(sp.decode_tok_s || 0);
      const peak = Number(sp.peak_tok_s || 0);
      const median = Number(sp.median_tok_s || 0);
      const ttft50 = Number(sp.ttft_p50_sec || 0);
      const ttft95 = Number(sp.ttft_p95_sec || 0);
      const ttftAvg = Number(sp.ttft_avg_sec || 0);
      const reasoning = Number(tot.total_reasoning || 0);
      const outp = Number(tot.total_out || 0);

      setTxt('oc-peak-tps-badge', 'Peak: ' + _fmtRate(peak) + ' tok/s');
      setTxt('oc-reliability-badge', (Number(rel.success_rate_pct || 0)).toFixed(1) + '% success');
      setTxt('oc-decode-tps', _fmtRate(decode) + ' tok/s');
      setTxt('oc-ttft-p50', ttft50 > 0 ? ttft50.toFixed(2) + ' s' : '-- s');
      setTxt('oc-api-value', _fmtUsd(tot.api_equiv_usd || tot.estimated_cost_usd || 0));

      const active = reasoning + outp;
      const reasonShare = active > 0 ? (reasoning / active) * 100 : 0;
      const reasonBar = document.getElementById('oc-reason-bar');
      const visBar = document.getElementById('oc-vis-bar');
      if (reasonBar) reasonBar.style.width = `${Math.max(0, Math.min(100, reasonShare))}%`;
      if (visBar) visBar.style.width = `${Math.max(0, Math.min(100, 100 - reasonShare))}%`;
      const reasonHead = document.getElementById('oc-reason-head');
      if (reasonHead) {
        reasonHead.innerText = `Reasoning · ${reasonShare.toFixed(1)}%`;
        reasonHead.title = `${reasonShare.toFixed(1)}% reasoning share of reasoning + visible output`;
      }
      const reasonCounts = document.getElementById('oc-reason-tokens-lbl');
      if (reasonCounts) {
        reasonCounts.innerText = `${fmtCompact(reasoning)} / ${fmtCompact(active)}`;
        reasonCounts.title = `${fmt(reasoning)} reasoning / ${fmt(active)} reasoning + visible tokens`;
      }

      const ttftDetail = document.getElementById('oc-ttft-detail');
      if (ttftDetail) {
        ttftDetail.innerText = ttft95 > 0 ? `TTFT p95 ${ttft95.toFixed(2)}s` : 'TTFT p95 --';
        ttftDetail.title = `TTFT p50 ${ttft50.toFixed(2)}s · p95 ${ttft95.toFixed(2)}s · avg ${ttftAvg.toFixed(2)}s`;
      }
      const relDetail = document.getElementById('oc-reliability-detail');
      if (relDetail) {
        const turnCount = Number(rel.total_turns || 0);
        const errCount = Number(rel.error_turns || 0);
        relDetail.innerText = `${fmt(turnCount)} turns · ${fmt(errCount)} err`;
        relDetail.title = `${fmt(turnCount)} turns · ${fmt(errCount)} error turns · ${(Number(rel.error_rate_pct || 0)).toFixed(1)}% error rate`;
      }

      const workers = (opencodeStatus && Number(opencodeStatus.active_workers)) || 0;
      const workerBadge = document.getElementById('oc-workers-status-badge');
      if (workerBadge) {
        workerBadge.innerHTML = `<span class="status-dot w-1.5 h-1.5 shrink-0" style="background-color: ${workers > 0 ? 'var(--sage-text)' : 'var(--text-muted)'}; border-radius: 1px;" aria-hidden="true"></span><span>${workers > 0 ? workers + ' Live' : 'Idle'}</span>`;
        workerBadge.className = workers > 0 ? 'swiss-badge swiss-badge-sage gap-1' : 'swiss-badge gap-1';
      }
      const avgMs = Number(tools.avg_ms || 0);
      setTxt('oc-tool-avg-ms-badge', avgMs > 0 ? Math.round(avgMs) + ' ms avg' : '-- ms');
      const toolCallsEl = document.getElementById('oc-tool-calls');
      if (toolCallsEl) {
        const toolCalls = Number(tools.total_calls || 0);
        toolCallsEl.innerText = fmtCompact(toolCalls);
        toolCallsEl.title = `${fmt(toolCalls)} tool calls`;
      }
      setTxt('oc-swarm-count', fmt(tot.swarm_sessions || tot.total_sessions || 0));
      setTxt('oc-tool-errors', fmt(tools.error_calls || 0));

      const allTools = Array.isArray(tools.by_tool) ? tools.by_tool : [];
      const toolList = allTools.slice(0, 3);
      const toolsDetail = document.getElementById('oc-tools-detail');
      if (toolsDetail) {
        if (toolList.length) {
          toolsDetail.innerText = toolList.map(function (t) {
            return (t.tool || 'tool') + ' ×' + fmtCompact(t.calls || 0);
          }).join(' · ');
          toolsDetail.title = allTools.map(function (t) {
            const ms = Number(t.avg_ms || 0);
            const msTag = ms >= 1000 ? ` (${(ms / 1000).toFixed(1)}s avg)` : (ms > 0 ? ` (${Math.round(ms)}ms avg)` : '');
            return (t.tool || 'tool') + ' ×' + fmt(t.calls || 0) + msTag;
          }).join(' · ');
        } else {
          toolsDetail.innerText = 'No tool calls logged';
          toolsDetail.title = 'No tool calls logged';
        }
      }
      setTxt('oc-cache-saved-detail', 'Cache saved ' + _fmtUsd(tot.cache_saved_usd || 0));

      const daily = Array.isArray(data.daily_workers) ? data.daily_workers : [];
      renderOptimizerActivityDaily({
        daily: daily,
        total_days: daily.length,
        active_days: data.daily_active_days || 0,
        peak_day: data.daily_peak_day
      }, {
        containerId: 'oc-daily-bars',
        titleId: null,
        activeId: 'oc-active-days-label',
        peakId: 'oc-peak-day-badge',
        dayTitle: 'Worker Activity by Day',
        monthTitle: 'Worker Activity by Month',
        emptyText: 'No OpenCode worker activity yet',
        secondaryField: 'tokens',
        tertiaryField: 'turns',
        barPeak: 'cm-bar-peak',
        barActive: 'cm-bar-active',
        barIdle: 'cm-bar-idle',
        barEmpty: 'cm-bar-empty',
        renderTooltip: function (title, calls, tipSub, item) {
          return `<div class="font-bold swiss-text-primary">${title}</div>`
            + `<div class="swiss-text-sage font-semibold">${fmt(calls)} calls <span class="swiss-text-muted font-normal">(${tipSub})</span></div>`
            + `<div class="swiss-text-secondary text-[9px]">${fmt(item.secMetric)} tok · ${fmt(item.terMetric)} turns</div>`;
        }
      });
    }

    // Feature 1: 52-Week GitHub-style Activity Heatmap
    async function loadHeatmapData(acc, force=false, seq) {
      const gen = (typeof seq === 'number') ? seq : _analyticsSeq;
      const targetAcc = acc || 'all';
      const cacheKey = analyticsSource + '|' + targetAcc + '|' + opencodeScope + '|' + opencodeModelFilter;
      const now = Date.now();
      if (!force && cachedHeatmapData && cachedHeatmapAccount === cacheKey && (now - cachedHeatmapAt < 30000)) {
        return;
      }
      try {
        let url = `/api/tokens/heatmap?account=${encodeURIComponent(targetAcc)}&source=${analyticsSource}`;
        if (analyticsSource !== 'antigravity') {
          url += `&scope=${encodeURIComponent(opencodeScope)}&model=${encodeURIComponent(opencodeModelFilter)}`;
        }
        const res = await fetch(url);
        let data = await res.json();
        if (gen !== _analyticsSeq) return; // stale response: skip caching + SVG rebuild
        if (data && data.heatmap) data = data.heatmap;
        if (data && data.days) data = data.days;
        cachedHeatmapData = Array.isArray(data) ? data : [];
        cachedHeatmapAccount = cacheKey;
        cachedHeatmapAt = Date.now();
        renderHeatmapGrid(cachedHeatmapData);
      } catch (e) {
        if (gen !== _analyticsSeq) return;
        console.warn('Heatmap endpoint not ready or empty:', e);
        renderHeatmapGrid([]);
      }
    }

    function renderHeatmapGrid(daysData) {
      const container = document.getElementById('heatmap-svg-wrap');
      container.innerHTML = '';

      // Build a fast lookup map: 'YYYY-MM-DD' -> object
      const dayMap = {};
      let totalYearTokens = 0;
      let activeDaysCount = 0;

      daysData.forEach(d => {
        const dateKey = d.date || d.day;
        if (dateKey) {
          dayMap[dateKey] = d;
          totalYearTokens += (d.total_tokens || 0);
          if ((d.total_tokens || 0) > 0) activeDaysCount++;
        }
      });

      const yearEl = document.getElementById('heatmap-year-tokens');
      if (yearEl) {
        yearEl.innerText = fmtCompact(totalYearTokens);
        yearEl.title = `${fmt(totalYearTokens)} tokens in the last 52 weeks`;
      }
      document.getElementById('heatmap-active-days').innerText = fmt(activeDaysCount);

      // Compute streak (consecutive active days backwards from today)
      let streak = 0;
      const now = new Date();
      for (let i = 0; i < 365; i++) {
        const checkDate = new Date(now.getTime() - i * 86400000);
        const y = checkDate.getFullYear();
        const m = String(checkDate.getMonth() + 1).padStart(2, '0');
        const dayStr = String(checkDate.getDate()).padStart(2, '0');
        const key = `${y}-${m}-${dayStr}`;
        const item = dayMap[key];
        if (item && item.total_tokens > 0) {
          streak++;
        } else {
          if (i === 0) continue; // Allow today to not be active yet
          break;
        }
      }
      document.getElementById('heatmap-streak').innerText = `${streak} ${streak === 1 ? 'day' : 'days'}`;

      // Build 52 weeks x 7 days grid (364 days ending today)
      const cellSize = 11;
      const cellGap = 3;
      const leftPad = 30;
      const topPad = 20;

      const endDate = new Date();
      const endDayOfWeek = endDate.getDay(); // 0..6
      const startDate = new Date(endDate.getTime() - (51 * 7 + endDayOfWeek) * 86400000);

      const maxTokens = Math.max(...daysData.map(d => d.total_tokens || 0), 50000);

      // Create SVG
      const totalWidth = leftPad + 53 * (cellSize + cellGap);
      const totalHeight = topPad + 7 * (cellSize + cellGap);
      const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      svg.setAttribute('viewBox', `0 0 ${totalWidth} ${totalHeight}`);
      svg.setAttribute('class', 'w-full h-auto overflow-visible');

      const svgFrag = document.createDocumentFragment();
      const cellInfoMap = {};

      // Month labels (enforce >= 3 week columns apart to prevent Nov/Dec collision)
      const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
      let lastMonth = -1;
      let lastMonthCol = -99;

      // Day labels on left (monospace)
      const dayLabels = [
        { label: 'Mon', row: 1 },
        { label: 'Wed', row: 3 },
        { label: 'Fri', row: 5 }
      ];
      dayLabels.forEach(dl => {
        const t = document.createElementNS('http://www.w3.org/2000/svg', 'text');
        t.setAttribute('x', '2');
        t.setAttribute('y', topPad + dl.row * (cellSize + cellGap) + cellSize - 2);
        t.setAttribute('fill', '#76736b');
        t.setAttribute('font-size', '8.5');
        t.setAttribute('font-family', '"IBM Plex Mono", "Cascadia Mono", Consolas, monospace');
        t.textContent = dl.label;
        svgFrag.appendChild(t);
      });

      // Generate week columns
      let cur = new Date(startDate.getTime());
      for (let w = 0; w < 52; w++) {
        const monthIdx = cur.getMonth();
        if (monthIdx !== lastMonth && w < 50 && (w - lastMonthCol >= 3)) {
          const mt = document.createElementNS('http://www.w3.org/2000/svg', 'text');
          mt.setAttribute('x', leftPad + w * (cellSize + cellGap));
          mt.setAttribute('y', topPad - 6);
          mt.setAttribute('fill', '#76736b');
          mt.setAttribute('font-size', '8.5');
          mt.setAttribute('font-family', '"IBM Plex Mono", "Cascadia Mono", Consolas, monospace');
          mt.textContent = months[monthIdx];
          svgFrag.appendChild(mt);
          lastMonth = monthIdx;
          lastMonthCol = w;
        } else if (monthIdx !== lastMonth) {
          lastMonth = monthIdx;
        }

        for (let d = 0; d < 7; d++) {
          const y = cur.getFullYear();
          const m = String(cur.getMonth() + 1).padStart(2, '0');
          const dayNum = String(cur.getDate()).padStart(2, '0');
          const dateStr = `${y}-${m}-${dayNum}`;

          const dayInfo = dayMap[dateStr] || { date: dateStr, total_tokens: 0, turns: 0, top_model: 'None' };
          cellInfoMap[dateStr] = dayInfo;
          const tok = dayInfo.total_tokens || 0;

          // Swiss Studio 5-step sage scale (Levels 0-4)
          let fillColor = '#1f1e1c'; // Level 0
          let strokeColor = '#2b2a27';
          let strokeWidth = '0.5';
          if (tok > 0) {
            const ratio = tok / maxTokens;
            if (ratio < 0.15) fillColor = '#1b3b27';      // Level 1
            else if (ratio < 0.40) fillColor = '#25613d'; // Level 2
            else if (ratio < 0.70) fillColor = '#36945c'; // Level 3
            else fillColor = '#52c47e';                   // Level 4
            strokeColor = 'none';
            strokeWidth = '0';
          }

          const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
          rect.setAttribute('x', leftPad + w * (cellSize + cellGap));
          rect.setAttribute('y', topPad + d * (cellSize + cellGap));
          rect.setAttribute('width', cellSize);
          rect.setAttribute('height', cellSize);
          rect.setAttribute('rx', '1');
          rect.setAttribute('fill', fillColor);
          rect.setAttribute('stroke', strokeColor);
          if (strokeWidth !== '0') rect.setAttribute('stroke-width', strokeWidth);
          rect.setAttribute('class', 'hm-cell');
          rect.setAttribute('data-date', dateStr);

          svgFrag.appendChild(rect);
          cur.setDate(cur.getDate() + 1);
        }
      }

      svg.appendChild(svgFrag);

      // Single delegated tooltip handler (replaces 728 per-cell listeners)
      svg.addEventListener('mouseover', (ev) => {
        const target = ev.target;
        if (target && target.classList && target.classList.contains('hm-cell')) {
          const info = cellInfoMap[target.getAttribute('data-date')];
          if (info) showHeatmapTooltip(ev, info);
        }
      });
      svg.addEventListener('mouseout', (ev) => {
        if (ev.target && ev.target.classList && ev.target.classList.contains('hm-cell')) {
          hideHeatmapTooltip();
        }
      });
      svg.addEventListener('mouseleave', hideHeatmapTooltip);
      container.appendChild(svg);
    }

    function showHeatmapTooltip(ev, day) {
      const tip = document.getElementById('heatmap-tooltip');
      if (!tip) return;
      const rect = ev.target.getBoundingClientRect();

      const tok = day.total_tokens || 0;
      const inp = day.input_tokens || 0;
      const outp = day.output_tokens || 0;
      const reas = day.reasoning_tokens || 0;
      const turns = day.turns || 0;
      const model = _escHtml(day.top_model || 'None');
      const cacheRate = Number(day.cache_hit_rate || 0);
      const decode = Number(day.decode_tok_s || 0);
      const hasExtras = reas > 0 || cacheRate > 0 || decode > 0;

      tip.innerHTML = `
        <div class="swiss-text-primary font-semibold text-xs border-b border-hairline pb-1 mb-1">${day.date}</div>
        <div class="swiss-text-primary font-bold">${fmt(tok)} tokens <span class="swiss-text-muted font-normal">(${fmt(turns)} turns)</span></div>
        <div class="swiss-text-secondary text-[10px]">In: ${fmt(inp)} • Out: ${fmt(outp)}${reas > 0 ? ` • Reas: ${fmt(reas)}` : ''}</div>
        ${hasExtras ? `<div class="swiss-text-sage text-[10px]">${cacheRate > 0 ? cacheRate.toFixed(1) + '% cache' : ''}${cacheRate > 0 && decode > 0 ? ' · ' : ''}${decode > 0 ? decode.toFixed(1) + ' tok/s' : ''}</div>` : ''}
        <div class="swiss-text-muted text-[10px] truncate max-w-[170px]">Top: <span class="swiss-text-primary">${model}</span></div>
      `;

      const tipWidth = 190;
      const tipHeight = hasExtras ? 96 : 78;
      let left = rect.left + (rect.width / 2) - (tipWidth / 2);
      let top = rect.top - tipHeight - 10;

      // Flip below if cell is too close to window top
      if (top < 12) {
        top = rect.bottom + 10;
      }
      // Clamp within horizontal viewport
      if (left < 10) left = 10;
      if (left + tipWidth > window.innerWidth - 10) {
        left = window.innerWidth - tipWidth - 10;
      }

      tip.style.left = `${Math.round(left)}px`;
      tip.style.top = `${Math.round(top)}px`;
      tip.classList.remove('hidden');
    }

    function hideHeatmapTooltip() {
      const tip = document.getElementById('heatmap-tooltip');
      if (tip) tip.classList.add('hidden');
    }

    // Feature 5: 24-Hour Productivity Radar / Hourly Chart
    async function loadHourlyData(acc, seq) {
      const gen = (typeof seq === 'number') ? seq : _analyticsSeq;
      try {
        let url = `/api/tokens/hourly?account=${encodeURIComponent(acc || 'all')}&range=${currentTimeRange}&source=${analyticsSource}`;
        if (analyticsSource !== 'antigravity') {
          url += `&scope=${encodeURIComponent(opencodeScope)}&model=${encodeURIComponent(opencodeModelFilter)}`;
        }
        const res = await fetch(url);
        let data = await res.json();
        if (gen !== _analyticsSeq) return; // stale response: skip cache write + chart rebuild
        if (data && data.hourly) data = data.hourly;
        cachedHourlyData = Array.isArray(data) ? data : [];
        renderHourlyChart(cachedHourlyData);
      } catch (e) {
        if (gen !== _analyticsSeq) return;
        console.warn('Hourly productivity endpoint not ready:', e);
        renderHourlyChart([]);
      }
    }

    function renderHourlyChart(hourlyList) {
      const container = document.getElementById('hourly-radar-container');
      container.innerHTML = '';

      // Prepare 24 hours (0..23)
      const hourMap = {};
      let maxTokens = 1;
      let nightTokens = 0;
      let dayTokens = 0;
      let peakHour = 0;
      let peakHourTokens = -1;

      hourlyList.forEach(h => {
        const hr = h.hour;
        hourMap[hr] = h;
        const t = h.total_tokens || 0;
        if (t > maxTokens) maxTokens = t;
        if (t > peakHourTokens) {
          peakHourTokens = t;
          peakHour = hr;
        }
        if (hr >= 0 && hr < 7) nightTokens += t;
        else if (hr >= 22) nightTokens += t;
        else dayTokens += t;
      });

      const totalH = Math.max(1, nightTokens + dayTokens);
      const nightPct = Math.round((nightTokens / totalH) * 100);
      const dayPct = Math.round((dayTokens / totalH) * 100);

      const peak12 = (peakHour === 0) ? '12 AM' : (peakHour < 12) ? `${peakHour} AM` : (peakHour === 12) ? '12 PM' : `${peakHour - 12} PM`;
      const peakEndHour = (peakHour + 2) % 24;
      const peakEnd12 = (peakEndHour === 0) ? '12 AM' : (peakEndHour < 12) ? `${peakEndHour} AM` : (peakEndHour === 12) ? '12 PM' : `${peakEndHour - 12} PM`;

      const peakBadge = document.getElementById('peak-hour-badge');
      if (peakBadge) {
        peakBadge.innerText = `Peak: ${peak12}`;
        peakBadge.title = `Peak hour ${String(peakHour).padStart(2, '0')}:00 (${peak12})`;
      }

      const peakTok = document.getElementById('hourly-peak-tok');
      if (peakTok) {
        const peakVal = peakHourTokens > 0 ? peakHourTokens : 0;
        peakTok.innerText = `Peak: ${fmtCompact(peakVal)}`;
        peakTok.title = `Peak hour volume: ${fmt(peakVal)} tokens`;
      }

      document.getElementById('hourly-night-pct').innerText = `${nightPct}%`;
      document.getElementById('hourly-day-pct').innerText = `${dayPct}%`;
      document.getElementById('hourly-top-span').innerText = `${peak12} – ${peakEnd12}`;

      const shortLabels = {
        0: '12 AM',
        3: '3 AM',
        6: '6 AM',
        9: '9 AM',
        12: '12 PM',
        15: '3 PM',
        18: '6 PM',
        21: '9 PM'
      };

      const maxBarPx = 116;
      const frag = document.createDocumentFragment();
      for (let h = 0; h < 24; h++) {
        const item = hourMap[h] || { hour: h, total_tokens: 0, turns: 0, primary_model: 'None' };
        const tok = item.total_tokens || 0;
        const barPx = tok > 0 ? Math.max(4, Math.round((tok / maxTokens) * maxBarPx)) : 2;
        const pctOfPeak = maxTokens > 0 ? Math.round((tok / maxTokens) * 100) : 0;

        const col = document.createElement('div');
        col.className = 'swiss-chart-col group';

        const hour12 = (h === 0) ? '12:00 AM' : (h < 12) ? `${h}:00 AM` : (h === 12) ? '12:00 PM' : `${h - 12}:00 PM`;
        const hour24 = `${String(h).padStart(2, '0')}:00`;

        // Crisp Swiss hover tooltip
        const tip = document.createElement('div');
        tip.className = 'pointer-events-none opacity-0 group-hover:opacity-100 transition-opacity duration-150 absolute -top-12 left-1/2 -translate-x-1/2 px-2 py-1 swiss-tooltip text-[10px] font-mono whitespace-nowrap z-30 flex flex-col items-center gap-0.5';
        tip.innerHTML = `
          <div class="font-bold swiss-text-primary flex items-center gap-1.5 border-b border-hairline pb-0.5 mb-0.5">
            <span>${hour12}</span>
            <span class="swiss-text-muted text-[9px] font-normal">(${hour24})</span>
          </div>
          <div class="swiss-text-primary font-semibold">${fmt(tok)} tokens <span class="swiss-text-muted font-normal">(${pctOfPeak}%)</span></div>
          <div class="swiss-text-secondary text-[9px]">${item.turns || 0} prompt turns • ${item.primary_model || 'No activity'}</div>
        `;

        // Bar coloring: Peak is Signal Vermilion (#e55333), Day is #66635b, Night is #2c2b27
        let barColor = 'swiss-bar-day';
        if (h === peakHour && tok > 0) {
          barColor = 'swiss-bar-peak';
        } else if (h < 7 || h >= 22) {
          barColor = 'swiss-bar-night';
        }

        const bar = document.createElement('div');
        bar.className = `swiss-bar ${barColor}`;
        bar.style.height = `${barPx}px`;
        bar.style.maxWidth = '12px';
        bar.style.minWidth = '3px';

        const lbl = document.createElement('div');
        lbl.className = 'h-5 flex items-center justify-center w-full select-none';
        if (shortLabels[h]) {
          lbl.innerHTML = `<span class="text-[8.5px] font-mono swiss-text-muted tracking-tight whitespace-nowrap">${shortLabels[h]}</span>`;
        } else {
          lbl.innerHTML = `<span class="text-[7px] swiss-text-muted leading-none">·</span>`;
        }

        col.appendChild(tip);
        col.appendChild(bar);
        col.appendChild(lbl);
        frag.appendChild(col);
      }
      container.appendChild(frag);
    }

    function renderSvgChart(timeline) {
      const container = document.getElementById('chart-svg-container');
      container.innerHTML = '';
      if (!timeline || !timeline.length) {
        container.innerHTML = '<div class="w-full text-center text-xs swiss-text-muted py-16 font-mono">No token history recorded for this period.</div>';
        const label = document.getElementById('chart-timeline-label');
        if (label) label.innerText = 'Distribution';
        return;
      }

      const maxVal = Math.max(...timeline.map(d => d.total_tokens || 0), 1);
      const label = document.getElementById('chart-timeline-label');
      if (label) {
        label.innerText = `Peak: ${fmtCompact(maxVal)}`;
        label.title = `Peak volume: ${fmt(maxVal)} tokens`;
      }

      const n = timeline.length;
      // Update legend labels to match active grouping (Hourly / Daily / Monthly)
      const firstPeriod = (timeline[0] && timeline[0].period) || '';
      const peakLeg = document.getElementById('chart-legend-peak');
      const baseLeg = document.getElementById('chart-legend-base');
      if (peakLeg && baseLeg) {
        if (firstPeriod.includes(':')) {
          peakLeg.innerText = 'Peak Hour';
          baseLeg.innerText = 'Hourly Volume';
        } else if (firstPeriod.length === 7) {
          peakLeg.innerText = 'Peak Month';
          baseLeg.innerText = 'Monthly Volume';
        } else {
          peakLeg.innerText = 'Peak Day';
          baseLeg.innerText = 'Daily Volume';
        }
      }

      // Stride calculation for label decimation to prevent overlapping (show all when <= 10 bars)
      let stride = 1;
      if (n >= 22) stride = 4;
      else if (n >= 15) stride = 3;
      else if (n >= 11) stride = 2;

      const maxBarPx = 116;
      const frag = document.createDocumentFragment();
      timeline.forEach((item, idx) => {
        const tok = item.total_tokens || 0;
        const isPeak = tok > 0 && tok === maxVal;
        const barPx = tok > 0 ? Math.max(4, Math.round((tok / maxVal) * maxBarPx)) : 2;

        const col = document.createElement('div');
        col.className = 'swiss-chart-col group';

        // Crisp Swiss hover tooltip
        const tip = document.createElement('div');
        tip.className = 'pointer-events-none opacity-0 group-hover:opacity-100 transition-opacity duration-150 absolute -top-10 left-1/2 -translate-x-1/2 px-2 py-1 swiss-tooltip text-[10px] font-mono whitespace-nowrap z-30 flex flex-col items-center gap-0.5';
        tip.innerHTML = `
          <div class="font-semibold swiss-text-primary">${item.period}</div>
          <div class="swiss-text-secondary">${fmt(tok)} tokens (${Math.round((tok / maxVal) * 100)}%)</div>
        `;

        // Bar: Signal Vermilion for peak day, #525049 base for remaining bars (explicit px height)
        const bar = document.createElement('div');
        bar.className = `swiss-bar ${isPeak ? 'swiss-bar-peak' : 'swiss-bar-base'}`;
        bar.style.height = `${barPx}px`;
        bar.style.maxWidth = n <= 10 ? '24px' : '14px';
        bar.style.minWidth = '4px';

        // Date label decimation: show every label when stride === 1
        const isLabeled = (stride === 1) || (idx === 0) || (idx === n - 1) || (idx % stride === 0 && idx < n - 2);

        let displayLabel = item.period;
        if (item.period && item.period.length === 10) {
          displayLabel = item.period.slice(5); // e.g. "10-02"
        }

        const lbl = document.createElement('div');
        lbl.className = 'h-5 flex items-center justify-center w-full select-none';
        if (isLabeled) {
          lbl.innerHTML = `<span class="text-[9px] font-mono swiss-text-muted tracking-tight whitespace-nowrap">${displayLabel}</span>`;
        } else {
          lbl.innerHTML = `<span class="text-[7px] swiss-text-muted leading-none">·</span>`;
        }

        col.appendChild(tip);
        col.appendChild(bar);
        col.appendChild(lbl);
        frag.appendChild(col);
      });
      container.appendChild(frag);
    }

    function toggleZeroPctModels() {
      showZeroPctModels = !showZeroPctModels;
      renderModelSplit(cachedModelsList, cachedModelsTotal);
    }

    function renderModelSplit(models, totalTokens) {
      cachedModelsList = Array.isArray(models) ? models : [];
      cachedModelsTotal = totalTokens || 0;
      const list = document.getElementById('model-split-list');
      list.innerHTML = '';
      if (!cachedModelsList.length) {
        list.innerHTML = '<div class="text-xs swiss-text-muted font-mono">No model usage recorded.</div>';
        return;
      }

      const primaryModels = [];
      const minorModels = [];
      cachedModelsList.forEach((m, idx) => {
        const exactPct = cachedModelsTotal > 0 ? (m.total_tokens / cachedModelsTotal) * 100 : 0;
        const roundPct = Math.round(exactPct);
        const entry = { m, idx, exactPct, roundPct };
        if (roundPct >= 1 || idx === 0) {
          primaryModels.push(entry);
        } else {
          minorModels.push(entry);
        }
      });

      const visible = showZeroPctModels ? primaryModels.concat(minorModels) : primaryModels;
      const frag = document.createDocumentFragment();

      visible.forEach(({ m, idx, exactPct, roundPct }) => {
        const isTop = idx === 0;
        const pctLabel = roundPct >= 1 ? `${roundPct}%` : (exactPct >= 0.05 ? `${exactPct.toFixed(1)}%` : '<0.1%');
        const barWidth = Math.max(exactPct > 0 ? 1 : 0, Math.min(100, exactPct));
        const modelLabel = _escHtml(m.model || 'Unknown');
        let srcTag = '';
        if (m.source === 'opencode') srcTag = '<span class="oc-source-pill oc-source-pill-oc">OC</span>';
        else if (m.source === 'antigravity') srcTag = '<span class="oc-source-pill oc-source-pill-ag">AGY</span>';
        const metaBits = [];
        const metaTitleBits = [];
        if (Number(m.reasoning_tokens || 0) > 0) {
          metaBits.push(`${fmtCompact(m.reasoning_tokens)} reas`);
          metaTitleBits.push(`${fmt(m.reasoning_tokens)} reasoning tokens`);
        }
        if (Number(m.cache_hit_rate || 0) > 0) {
          metaBits.push(`${Number(m.cache_hit_rate).toFixed(1)}% cache`);
          metaTitleBits.push(`${Number(m.cache_hit_rate).toFixed(1)}% cache hit`);
        }
        if (Number(m.decode_tok_s || 0) > 0) {
          metaBits.push(`${Number(m.decode_tok_s).toFixed(1)} tok/s`);
          metaTitleBits.push(`${Number(m.decode_tok_s).toFixed(1)} tok/s decode`);
        }
        const metaText = metaBits.join(' · ');
        const metaTitle = metaTitleBits.join(' · ');
        const div = document.createElement('div');
        div.className = 'space-y-1.5';
        div.innerHTML = `
          <div class="flex items-center justify-between text-xs gap-2">
            <span class="font-mono ${isTop ? 'swiss-text-primary font-semibold' : 'swiss-text-secondary'} truncate max-w-[160px]" title="${modelLabel}">${modelLabel}${srcTag}</span>
            <span class="font-mono ${isTop ? 'swiss-text-primary font-semibold' : 'swiss-text-muted'} whitespace-nowrap" title="${fmt(m.total_tokens)} tokens (${pctLabel})">${fmtCompact(m.total_tokens)} (${pctLabel})</span>
          </div>
          ${metaText ? `<div class="text-[9px] font-mono swiss-text-muted truncate" title="${_escHtml(metaTitle)}">${_escHtml(metaText)}</div>` : ''}
          <div class="swiss-model-track">
            <div class="${isTop ? 'swiss-model-fill-top' : 'swiss-model-fill-rest'}" style="width: ${barWidth}%"></div>
          </div>
        `;
        frag.appendChild(div);
      });

      if (minorModels.length > 0) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'swiss-model-toggle';
        btn.onclick = toggleZeroPctModels;
        const chevron = showZeroPctModels
          ? '<svg class="w-3 h-3 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="18 15 12 9 6 15"/></svg>'
          : '<svg class="w-3 h-3 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>';
        btn.innerHTML = `${chevron}<span>${showZeroPctModels ? `Hide ${minorModels.length} low-usage (~0%) models` : `Show ${minorModels.length} low-usage (~0%) models`}</span>`;
        frag.appendChild(btn);
      }

      list.appendChild(frag);
    }

    function setTokenEventsHeader(srcOverride) {
      const thead = document.getElementById('token-events-thead');
      if (!thead) return;
      const src = srcOverride || analyticsSource;
      if (src === 'antigravity') {
        thead.innerHTML = '<tr>'
          + '<th>Time</th>'
          + '<th>Model</th>'
          + '<th class="text-right">In</th>'
          + '<th class="text-right">Out</th>'
          + '<th class="text-right">Cache</th>'
          + '<th class="text-right swiss-text-primary">Total</th>'
          + '</tr>';
      } else {
        thead.innerHTML = '<tr>'
          + '<th>Time</th>'
          + '<th>Model</th>'
          + '<th class="text-right">In</th>'
          + '<th class="text-right">Out / Reas</th>'
          + '<th class="text-right">Cache</th>'
          + '<th class="text-right">Speed</th>'
          + '<th class="text-right">TTFT</th>'
          + '<th class="text-right swiss-text-primary">Total</th>'
          + '</tr>';
      }
    }

    function renderEventsTable(events) {
      const tbody = document.getElementById('token-events-tbody');
      if (!tbody) return;
      const src = analyticsSource;
      setTokenEventsHeader(src);
      const extended = src !== 'antigravity';
      tbody.innerHTML = '';
      const list = Array.isArray(events) ? events : [];
      if (!list.length) {
        tbody.innerHTML = `<tr><td colspan="${extended ? 8 : 6}" class="py-3 text-center swiss-text-muted">No recent events found.</td></tr>`;
        return;
      }
      const frag = document.createDocumentFragment();
      list.slice(0, 60).forEach(ev => {
        const tr = document.createElement('tr');
        let timeStr = '--';
        if (ev.created_at) {
          try {
            const dt = new Date(ev.created_at);
            timeStr = dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
          } catch (e) {
            timeStr = String(ev.created_at).slice(11, 19);
          }
        }
        const cacheVal = ev.cache_read_tokens || 0;
        const cacheClass = cacheVal > 0 ? 'swiss-text-accent font-semibold' : 'swiss-text-muted';
        const modelLabel = _escHtml(ev.model || 'Unknown');
        let srcPill = '';
        if (ev.source === 'opencode') srcPill = '<span class="oc-source-pill oc-source-pill-oc">OC</span>';
        else if (ev.source === 'antigravity') srcPill = '<span class="oc-source-pill oc-source-pill-ag">AGY</span>';
        if (!extended) {
          tr.innerHTML = `
            <td class="swiss-text-muted whitespace-nowrap">${ev.day ? String(ev.day).slice(5) : ''} ${timeStr}</td>
            <td class="swiss-text-secondary truncate max-w-[130px]" title="${modelLabel}">${modelLabel}</td>
            <td class="text-right swiss-text-secondary" title="${fmt(ev.input_tokens)}">${fmtCompact(ev.input_tokens)}</td>
            <td class="text-right swiss-text-secondary" title="${fmt(ev.output_tokens)}">${fmtCompact(ev.output_tokens)}</td>
            <td class="text-right ${cacheClass}" title="${fmt(cacheVal)}">${fmtCompact(cacheVal)}</td>
            <td class="text-right font-bold swiss-text-primary" title="${fmt(ev.total_tokens)}">${fmtCompact(ev.total_tokens)}</td>
          `;
        } else {
          const reas = Number(ev.reasoning_tokens || 0);
          const spd = Number(ev.decode_tok_s || 0);
          const ttft = Number(ev.ttft_sec || 0);
          const outCell = reas > 0
            ? `${fmtCompact(ev.output_tokens)} <span class="swiss-text-muted" title="${fmt(reas)} reasoning tokens">/ ${fmtCompact(reas)}</span>`
            : fmtCompact(ev.output_tokens);
          tr.innerHTML = `
            <td class="swiss-text-muted whitespace-nowrap">${ev.day ? String(ev.day).slice(5) : ''} ${timeStr}</td>
            <td class="swiss-text-secondary truncate max-w-[130px]" title="${modelLabel}">${modelLabel}${srcPill}</td>
            <td class="text-right swiss-text-secondary" title="${fmt(ev.input_tokens)}">${fmtCompact(ev.input_tokens)}</td>
            <td class="text-right swiss-text-secondary whitespace-nowrap" title="Out ${fmt(ev.output_tokens)} · Reasoning ${fmt(reas)}">${outCell}</td>
            <td class="text-right ${cacheClass}" title="${fmt(cacheVal)}">${fmtCompact(cacheVal)}</td>
            <td class="text-right swiss-text-sage whitespace-nowrap">${spd > 0 ? spd.toFixed(1) + ' t/s' : '--'}</td>
            <td class="text-right swiss-text-muted whitespace-nowrap">${ttft > 0 ? ttft.toFixed(2) + 's' : '--'}</td>
            <td class="text-right font-bold swiss-text-primary" title="${fmt(ev.total_tokens)}">${fmtCompact(ev.total_tokens)}</td>
          `;
        }
        frag.appendChild(tr);
      });
      tbody.appendChild(frag);
    }

    function exportTokenData(format) {
      const sel = document.getElementById('analytics-account-select');
      const acc = sel ? sel.value : 'all';
      let url = `/api/tokens/export?format=${format}&range=${currentTimeRange}&account=${encodeURIComponent(acc)}&source=${analyticsSource}`;
      if (analyticsSource !== 'antigravity') {
        url += `&scope=${encodeURIComponent(opencodeScope)}&model=${encodeURIComponent(opencodeModelFilter)}`;
      }
      const a = document.createElement('a');
      a.href = url;
      a.download = '';
      document.body.appendChild(a);
      a.click();
      a.remove();
      showToast(`Preparing ${format.toUpperCase()} export (${analyticsSource})...`, 'info', 2500);
    }

    // ==========================================
    // PAGE 3: FEATURE 8 SESSION & FLEET INSPECTOR
    // ==========================================
    async function loadFleetSessions(forceNotice=false) {
      const gen = ++_sessionsSeq;
      try {
        const inc = hideSubagentsFilter ? '0' : '1';
        let url = `/api/sessions/recent?limit=30&include_subagents=${inc}&source=${sessionsSource}`;
        if (sessionsSource !== 'antigravity') {
          url += `&scope=${encodeURIComponent(sessionsOpencodeScope)}`;
        }
        const res = await fetch(url);
        let sessions = await res.json();
        if (gen !== _sessionsSeq) return; // stale: a newer fleet load (tab/source switch) started
        if (sessions && sessions.sessions) sessions = sessions.sessions;
        cachedSessionsList = Array.isArray(sessions) ? sessions : [];

        populateSessionDropdown(cachedSessionsList);

        if (cachedSessionsList.length > 0) {
          // If no session selected, select the first
          if (!selectedSessionId || !cachedSessionsList.find(s => s.session_id === selectedSessionId)) {
            selectedSessionId = cachedSessionsList[0].session_id;
          }
          renderActiveSessionCard(cachedSessionsList.find(s => s.session_id === selectedSessionId) || cachedSessionsList[0]);
          loadSessionTurns(selectedSessionId);
        } else {
          const titleElem = document.getElementById('session-title-display');
          if (titleElem) titleElem.innerText = 'No Active Sessions';
          document.getElementById('session-selected-id').innerText = 'No sessions found in history';
          document.getElementById('session-turns-tbody').innerHTML = '<tr><td colspan="10" class="py-8 text-center text-gray-500">No session turns recorded.</td></tr>';
        }

        if (forceNotice) showToast(`Fleet updated (${cachedSessionsList.length} sessions detected)`, 'info', 2500);
      } catch (e) {
        console.warn('Failed to load fleet sessions:', e);
      }
    }

    let hideSubagentsFilter = true;

    function toggleSubagentsFilter() {
      hideSubagentsFilter = !hideSubagentsFilter;
      const btn = document.getElementById('btn-toggle-subagents');
      const lbl = document.getElementById('subagents-toggle-label');
      if (hideSubagentsFilter) {
        if (lbl) lbl.innerText = 'Show Subagents';
        if (btn) btn.classList.remove('border-sky-500/60', 'bg-surface-3');
      } else {
        if (lbl) lbl.innerText = 'Hide Subagents';
        if (btn) btn.classList.add('border-sky-500/60', 'bg-surface-3');
      }
      loadFleetSessions();
    }

    function formatContextLimit(n) {
      const v = Number(n || 0);
      if (v >= 1000000) return (v / 1000000).toFixed(v % 1000000 === 0 ? 0 : 1) + 'M';
      if (v >= 1000) return Math.round(v / 1000) + 'k';
      return String(v);
    }

    function getContextStatus(s) {
      if (!s) return { tag: 'OK', dotColor: 'var(--sage-text)', status: 'Optimal', pct: 0, textClass: 'swiss-text-sage', limit: 512000, limitLabel: '512k' };
      const modelStr = (s.model || '').toLowerCase();
      let maxContextLimit = 512000; // Antigravity doubled auto-compaction ceiling (512k tokens)
      if (modelStr.includes('claude')) {
        maxContextLimit = 160000;
      }
      const declared = Number(s.context_limit || 0);
      if (declared > 0) maxContextLimit = declared;
      const currentContext = Number(s.max_context_tokens || s.avg_context_tokens || 0);
      const pct = maxContextLimit > 0 ? Math.min(100, (currentContext / maxContextLimit) * 100) : 0;
      const limitLabel = formatContextLimit(maxContextLimit);
      if (pct >= 85) return { tag: 'HIGH', dotColor: 'var(--accent)', status: 'Near Compaction', pct: pct, textClass: 'swiss-text-accent', limit: maxContextLimit, limitLabel: limitLabel };
      if (pct >= 60) return { tag: 'MED', dotColor: 'var(--amber-text)', status: 'Elevated', pct: pct, textClass: 'text-amber-300', limit: maxContextLimit, limitLabel: limitLabel };
      return { tag: 'OK', dotColor: 'var(--sage-text)', status: 'Optimal', pct: pct, textClass: 'swiss-text-sage', limit: maxContextLimit, limitLabel: limitLabel };
    }

    function populateSessionDropdown(sessions) {
      const select = document.getElementById('session-dropdown-select');
      select.innerHTML = '';

      if (!sessions || !sessions.length) {
        select.innerHTML = '<option value="">No sessions found</option>';
        return;
      }

      // Filter subagents if toggled
      let displayList = sessions;
      if (hideSubagentsFilter) {
        displayList = sessions.filter(s => !s.is_subagent);
        // If selected session was a subagent and got filtered out, fallback to first main session
        if (displayList.length > 0 && !displayList.find(s => s.session_id === selectedSessionId)) {
          selectedSessionId = displayList[0].session_id;
          renderActiveSessionCard(displayList[0]);
          loadSessionTurns(selectedSessionId);
        }
      }

      // Partition into Main Conversations and Autonomous Subagents
      const mainSessions = displayList.filter(s => !s.is_subagent);
      const subagentSessions = displayList.filter(s => s.is_subagent);

      if (mainSessions.length > 0) {
        const groupMain = document.createElement('optgroup');
        groupMain.label = `Main Conversations (${mainSessions.length})`;
        mainSessions.forEach(s => {
          const opt = document.createElement('option');
          opt.value = s.session_id;
          const title = s.title || (s.session_id ? s.session_id.slice(0, 18) + '...' : 'Unknown Session');
          const turns = s.total_turns || 0;
          const st = getContextStatus(s);
          const compText = s.compactions > 0 ? ` • ${s.compactions} ${s.compactions === 1 ? 'compact' : 'compacts'}` : '';
          const srcTag = s.source === 'opencode' ? '[OC] ' : (s.source === 'antigravity' ? '[AGY] ' : '');
          const speedText = Number(s.decode_tok_s || 0) > 0 ? ` • ${Number(s.decode_tok_s).toFixed(1)} t/s` : '';
          opt.innerText = `${srcTag}[${st.tag}] ${title} • ${turns} turns${speedText}${compText}`;
          opt.title = `${title}\nSource: ${s.source || 'antigravity'}\nContext Load: ${st.pct.toFixed(1)}% (${st.status})\nCapacity: ${st.limitLabel} Limit\nCompactions: ${s.compactions || 0}\nTurns: ${turns}\nID: ${s.session_id}`;
          if (s.session_id === selectedSessionId) opt.selected = true;
          groupMain.appendChild(opt);
        });
        select.appendChild(groupMain);
      }

      if (subagentSessions.length > 0) {
        const groupSub = document.createElement('optgroup');
        groupSub.label = `Autonomous Subagents (${subagentSessions.length})`;
        subagentSessions.forEach(s => {
          const opt = document.createElement('option');
          opt.value = s.session_id;
          const title = s.title || (s.session_id ? s.session_id.slice(0, 18) + '...' : 'Subagent Session');
          const turns = s.total_turns || 0;
          const st = getContextStatus(s);
          const compText = s.compactions > 0 ? ` • ${s.compactions}c` : '';
          const srcTag = s.source === 'opencode' ? '[OC] ' : (s.source === 'antigravity' ? '[AGY] ' : '');
          opt.innerText = `${srcTag}[${st.tag}] ↳ ${title} • ${turns} turns${compText}`;
          opt.title = `${title}\nSource: ${s.source || 'antigravity'}\nContext Load: ${st.pct.toFixed(1)}% (${st.status})\nCapacity: ${st.limitLabel} Limit\nCompactions: ${s.compactions || 0}\nTurns: ${turns}\nID: ${s.session_id}`;
          if (s.session_id === selectedSessionId) opt.selected = true;
          groupSub.appendChild(opt);
        });
        select.appendChild(groupSub);
      }
    }

    function onSessionSelectChange(sid) {
      selectedSessionId = sid;
      const s = cachedSessionsList.find(x => x.session_id === sid);
      if (s) renderActiveSessionCard(s);
      loadSessionTurns(sid);
    }

    async function copySessionId() {
      if (!selectedSessionId) return;
      try {
        await navigator.clipboard.writeText(selectedSessionId);
        showToast('Session ID copied to clipboard', 'success', 2000);
      } catch (e) {
        try {
          const ta = document.createElement('textarea');
          ta.value = selectedSessionId;
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          const ok = document.execCommand('copy');
          ta.remove();
          if (ok) {
            showToast('Session ID copied to clipboard', 'success', 2000);
          } else {
            showToast('Failed to copy Session ID', 'error', 3000);
          }
        } catch (err) {
          showToast('Failed to copy Session ID', 'error', 3000);
        }
      }
    }

    async function clearSystemLogs() {
      try {
        await fetch('/api/clear-logs', { method: 'POST' });
        await fetchStatus(false);
        showToast('System logs cleared', 'info', 2000);
      } catch (e) {
        showToast('Failed to clear logs: ' + e.message, 'error', 3000);
      }
    }

    function renderActiveSessionCard(s) {
      if (!s) return;
      const st = getContextStatus(s);
      const isOc = s.source === 'opencode';
      const titleElem = document.getElementById('session-title-display');
      if (titleElem) {
        titleElem.innerHTML = `<span class="swiss-dot-inline" style="background-color: ${st.dotColor};" aria-hidden="true"></span><span>${_escHtml(s.title || s.session_id || 'Session')}</span>`;
      }
      document.getElementById('session-selected-id').innerText = s.session_id;

      const subBadge = document.getElementById('session-subagent-badge');
      if (subBadge) {
        if (!isOc && s.is_subagent) {
          subBadge.classList.remove('hidden');
          subBadge.innerText = s.agent_name ? `Subagent: ${s.agent_name}` : 'Subagent';
        } else {
          subBadge.classList.add('hidden');
        }
      }

      // Source + worker status badge
      const srcBadge = document.getElementById('session-source-badge');
      if (srcBadge) {
        const statusRaw = String(s.status || '').toLowerCase();
        let statusLabel = '';
        if (statusRaw === 'running' || statusRaw === 'active') statusLabel = 'Running';
        else if (statusRaw === 'failed' || statusRaw === 'error') statusLabel = 'Failed';
        else if (statusRaw === 'succeeded' || statusRaw === 'completed' || statusRaw === 'done') statusLabel = 'Succeeded';
        const srcLabel = isOc ? 'OpenCode' : (s.source === 'antigravity' ? 'Antigravity' : (s.source || 'Antigravity'));
        srcBadge.innerText = statusLabel ? `${srcLabel} · ${statusLabel}` : srcLabel;
        if (isOc) {
          const isErr = (statusRaw === 'failed' || statusRaw === 'error');
          srcBadge.className = 'swiss-badge ' + (isErr ? 'swiss-badge-accent' : (statusLabel === 'Running' ? 'swiss-badge-sage' : '')) + ' oc-source-pill-oc';
        } else {
          srcBadge.className = 'swiss-badge oc-source-pill-ag';
        }
        srcBadge.classList.remove('hidden');
      }

      // Feature: Compaction tracker badge & card indicator (Antigravity only)
      const compCount = s.compactions || 0;
      const compTextEl = document.getElementById('session-compaction-text');
      const compBadgeEl = document.getElementById('session-compaction-badge');
      const compPillEl = document.getElementById('session-compaction-count-pill');
      const compLabel = `${compCount} ${compCount === 1 ? 'Compaction' : 'Compactions'}`;
      if (compTextEl) compTextEl.innerText = compLabel;
      if (compPillEl) {
        if (isOc) {
          const spd = Number(s.decode_tok_s || 0);
          compPillEl.innerText = spd > 0 ? `${spd.toFixed(1)} tok/s` : `${fmt(s.tool_calls || 0)} tools`;
        } else {
          compPillEl.innerText = compLabel;
        }
      }
      if (compBadgeEl) {
        if (isOc) {
          compBadgeEl.className = 'hidden swiss-badge gap-1';
        } else if (compCount > 0) {
          compBadgeEl.className = 'swiss-badge swiss-badge-accent gap-1';
        } else {
          compBadgeEl.className = 'swiss-badge gap-1';
        }
      }

      document.getElementById('session-turn-count').innerText = `${fmt(s.total_turns || 0)} turns`;
      const modelLabel = s.model || (isOc ? 'DeepSeek' : 'Gemini');
      const projectLabel = s.project_name ? ` • ${s.project_name}` : '';
      const speedLabel = Number(s.decode_tok_s || 0) > 0 ? ` • ${Number(s.decode_tok_s).toFixed(1)} tok/s` : '';
      if (isOc) {
        const prov = s.provider || s.account || 'opencode';
        document.getElementById('session-account-pill').innerText = `${prov} • ${modelLabel}${projectLabel}${speedLabel}`;
      } else {
        document.getElementById('session-account-pill').innerText = `Account: ${s.account || 'default'} • ${modelLabel}`;
      }
      document.getElementById('session-account-pill').title = s.directory || s.account || '';

      // Context Window Token Gauge (declared OpenCode limit or Antigravity ceiling)
      const maxContextLimit = st.limit;
      const ceilingText = st.limitLabel;

      const limitLabelEl = document.getElementById('session-context-limit-label');
      const currentContext = Number(s.max_context_tokens || s.avg_context_tokens || 0);
      const ctxPct = Math.min(100, Math.max(0.1, maxContextLimit > 0 ? (currentContext / maxContextLimit) * 100 : 0));
      const headroom = Math.max(0, maxContextLimit - currentContext);

      if (limitLabelEl) limitLabelEl.innerText = `${fmt(headroom)} headroom (${ceilingText} limit)`;

      document.getElementById('session-context-val').innerText = fmt(currentContext);

      const statusText = ctxPct < 60 ? 'Optimal' : ctxPct < 85 ? 'Elevated' : 'Near Compaction';
      const pctColor = ctxPct < 60 ? 'swiss-text-primary' : ctxPct < 85 ? 'text-amber-300' : 'swiss-text-accent';
      const pctEl = document.getElementById('session-context-pct');
      if (pctEl) {
        pctEl.className = `font-mono text-[10.5px] ${pctColor} font-bold`;
        pctEl.innerText = `${ctxPct.toFixed(1)}% of ${ceilingText} (${statusText})`;
      }

      const bar = document.getElementById('session-context-bar');
      if (bar) {
        bar.style.width = `${Math.max(1.5, ctxPct)}%`;
        bar.style.backgroundColor = ctxPct >= 85 ? 'var(--accent)' : ctxPct >= 60 ? 'var(--amber-text)' : 'var(--chart-day)';
      }

      // Cache percentage for session
      const inp = Number(s.input_tokens || 0);
      const cache = Number(s.cache_tokens || 0);
      const cachePct = typeof s.cache_hit_rate === 'number'
        ? Number(s.cache_hit_rate)
        : ((inp + cache) > 0 ? ((cache / (inp + cache)) * 100) : 0);
      document.getElementById('session-cache-pct').innerText = `${cachePct.toFixed(1)}%`;
      document.getElementById('session-cache-tokens').innerText = `${fmt(cache)} tokens saved from quota`;

      // OpenCode-only context subtitle: reasoning + TTFT
      const ctxSub = document.getElementById('session-context-sub');
      if (ctxSub) {
        if (isOc) {
          const bits = [];
          if (Number(s.reasoning_tokens || 0) > 0) bits.push(`${fmt(s.reasoning_tokens)} reasoning`);
          if (Number(s.ttft_avg_sec || 0) > 0) bits.push(`${Number(s.ttft_avg_sec).toFixed(2)}s TTFT`);
          if (Number(s.tool_calls || 0) > 0) bits.push(`${fmt(s.tool_calls)} tools`);
          ctxSub.innerText = bits.length ? bits.join(' · ') : 'Active OpenCode context memory';
        } else {
          ctxSub.innerText = 'Active conversation memory';
        }
      }
    }

    async function loadSessionTurns(sid) {
      if (!sid) return;
      const gen = ++_turnsSeq;
      const tbody = document.getElementById('session-turns-tbody');
      const isSameSession = (sid === cachedTurnsSessionId);
      if (!isSameSession) {
        tbody.innerHTML = '<tr><td colspan="10" class="py-4 text-center text-gray-500">Loading turns for session...</td></tr>';
      }

      try {
        const sess = cachedSessionsList.find(function (x) { return x.session_id === sid; });
        let turnSource = 'antigravity';
        if (sess && sess.source === 'opencode') turnSource = 'opencode';
        else if (!sess && sid.indexOf('ses_') === 0 && opencodeAvailable) turnSource = 'opencode';
        else if (sessionsSource === 'opencode') turnSource = 'opencode';
        const turnLimit = turnSource === 'opencode' ? 150 : 100;
        const res = await fetch(`/api/sessions/turns?session_id=${encodeURIComponent(sid)}&limit=${turnLimit}&source=${turnSource}`);
        let turns = await res.json();
        if (gen !== _turnsSeq) return; // stale: another session was selected in the meantime
        if (turns && turns.turns) turns = turns.turns;
        const turnList = Array.isArray(turns) ? turns : [];

        cachedTurnsSessionId = sid;
        cachedSessionTurns = turnList;
        document.getElementById('turns-table-count').innerText = `${turnList.length} steps`;
        const wrap = tbody.closest('.swiss-table-wrap');
        const prevScrollTop = (isSameSession && wrap) ? wrap.scrollTop : 0;
        renderSessionTurnsTable(turnList);
        if (isSameSession && wrap) wrap.scrollTop = prevScrollTop;
      } catch (e) {
        if (gen !== _turnsSeq) return;
        tbody.innerHTML = `<tr><td colspan="10" class="py-4 text-center text-rose-400">Failed to load turns: ${e.message}</td></tr>`;
      }
    }

    function getTurnTypeBadge(turn) {
      const outp = turn.output_tokens || 0;
      const isOc = turn.source === 'opencode';
      if (turn.error_name || String(turn.finish_reason || '').toLowerCase() === 'error') {
        return `<span class="swiss-badge swiss-badge-accent whitespace-nowrap gap-1" title="${_escHtml(turn.error_name || 'error')}"><span class="w-1.5 h-1.5 inline-block" style="background-color: var(--accent); border-radius: 1px;" aria-hidden="true"></span><span>${_escHtml(turn.error_name || 'Error')}</span></span>`;
      }
      if (turn.is_compaction) {
        return `<span class="swiss-badge swiss-badge-accent whitespace-nowrap gap-1"><svg class="w-2.5 h-2.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg><span>Compaction</span></span>`;
      }
      const agentLabel = isOc ? 'Model Turn' : 'Agent Turn';
      return outp > 0
        ? `<span class="swiss-badge whitespace-nowrap gap-1"><span class="w-1.5 h-1.5 inline-block" style="background-color: var(--text-primary); border-radius: 1px;" aria-hidden="true"></span><span>${agentLabel}</span></span>`
        : `<span class="swiss-badge swiss-badge-sage whitespace-nowrap gap-1"><span class="w-1.5 h-1.5 inline-block" style="background-color: var(--sage-text); border-radius: 1px;" aria-hidden="true"></span><span>User Prompt</span></span>`;
    }

    function createTurnDetailRow(turn, stepNum, typeBadge) {
      const inp = turn.input_tokens || 0;
      const outp = turn.output_tokens || 0;
      const reas = Number(turn.reasoning_tokens || 0);
      const cache = turn.cache_read_tokens || 0;
      const tot = turn.total_tokens || (inp + outp + reas);
      const badge = typeBadge || getTurnTypeBadge(turn);
      const isOc = turn.source === 'opencode';

      let ocMeta = '';
      let toolHtml = '';
      let errorHtml = '';
      if (isOc) {
        const bits = [];
        if (Number(turn.ttft_sec || 0) > 0) bits.push(`TTFT <strong class="swiss-text-primary">${Number(turn.ttft_sec).toFixed(2)}s</strong>`);
        if (Number(turn.decode_tok_s || 0) > 0) bits.push(`Decode <strong class="swiss-text-sage">${Number(turn.decode_tok_s).toFixed(1)} tok/s</strong>`);
        if (Number(turn.stream_sec || 0) > 0) bits.push(`Stream <strong class="swiss-text-primary">${Number(turn.stream_sec).toFixed(2)}s</strong>`);
        if (Number(turn.total_duration_sec || 0) > 0) bits.push(`Total <strong class="swiss-text-primary">${Number(turn.total_duration_sec).toFixed(2)}s</strong>`);
        if (turn.finish_reason) bits.push(`Finish <strong class="swiss-text-primary">${_escHtml(turn.finish_reason)}</strong>`);
        if (turn.context_size) bits.push(`Ctx <strong class="swiss-text-primary">${fmt(turn.context_size)}</strong>`);
        if (reas > 0) bits.push(`Reasoning <strong class="swiss-text-amber-300">${fmt(reas)}</strong>`);
        ocMeta = bits.join(' <span class="swiss-text-muted">·</span> ');

        const tools = Array.isArray(turn.tools) ? turn.tools : [];
        if (tools.length) {
          toolHtml = '<div class="oc-turn-tools">' + tools.map(function (t) {
            const name = _escHtml(t.name || t.tool || 'tool');
            const status = String(t.status || '').toLowerCase();
            const cls = (status === 'error' || status === 'failed') ? 'oc-tool-chip oc-tool-chip-error' : 'oc-tool-chip';
            const ms = Number(t.duration_ms || 0);
            const label = ms > 0 ? `${name} ${Math.round(ms)}ms` : name;
            return `<span class="${cls}" title="${name} (${_escHtml(status || 'ok')})">${label}</span>`;
          }).join('') + '</div>';
        }
        if (turn.error_name || turn.error_message) {
          const msg = turn.error_name ? `${turn.error_name}${turn.error_message ? ': ' + turn.error_message : ''}` : turn.error_message;
          errorHtml = `<div class="oc-error-note">${_escHtml(String(msg))}</div>`;
        }
      }

      const expTr = document.createElement('tr');
      expTr.dataset.detailFor = String(stepNum);
      expTr.style.backgroundColor = 'var(--bg-card)';
      expTr.innerHTML = `
        <td colspan="10" class="p-3 space-y-2">
          <div class="flex flex-wrap items-center justify-between gap-3 text-xs font-mono">
            <div class="space-y-1">
              <div class="swiss-text-primary font-semibold text-[11px] flex items-center gap-2">
                <span>Step ${stepNum} Detailed Volume Breakdown</span>
                ${badge}
              </div>
              <div class="flex items-center gap-3 text-[11px] swiss-text-muted flex-wrap">
                <span>Prompt: <strong class="swiss-text-primary">${fmt(inp)}</strong> (${tot > 0 ? (inp/tot*100).toFixed(1) : 0}%)</span>
                <span>Output: <strong class="swiss-text-primary">${fmt(outp)}</strong> (${tot > 0 ? (outp/tot*100).toFixed(1) : 0}%)</span>
                ${reas > 0 ? `<span>Reasoning: <strong class="swiss-text-primary">${fmt(reas)}</strong></span>` : ''}
                <span>Cache Hit: <strong class="${cache > 0 ? 'swiss-text-accent' : 'swiss-text-primary'}">${fmt(cache)}</strong></span>
              </div>
              ${ocMeta ? `<div class="oc-turn-meta"><span>${ocMeta}</span></div>` : ''}
            </div>
            <div class="text-[10.5px] font-mono swiss-text-muted">
              <span>Timestamp: <strong class="swiss-text-primary">${_escHtml(turn.created_at || '--')}</strong></span>
            </div>
          </div>
          <div class="swiss-io-track">
            <div class="h-full" style="width: ${tot > 0 ? (inp/tot*100) : 50}%; background-color: var(--accent);" title="Input Prompt"></div>
            <div class="h-full" style="width: ${tot > 0 ? (outp/tot*100) : 50}%; background-color: var(--chart-day);" title="Generated Output"></div>
          </div>
          ${toolHtml}
          ${errorHtml}
        </td>
      `;
      return expTr;
    }

    function renderSessionTurnsTable(turns) {
      const tbody = document.getElementById('session-turns-tbody');
      tbody.innerHTML = '';

      if (!turns.length) {
        tbody.innerHTML = '<tr><td colspan="10" class="py-4 text-center text-gray-500">No recorded turns for this session.</td></tr>';
        return;
      }

      turns.forEach((turn, idx) => {
        const stepNum = turn.step_index !== undefined ? turn.step_index : (idx + 1);
        const inp = turn.input_tokens || 0;
        const outp = turn.output_tokens || 0;
        const reas = Number(turn.reasoning_tokens || 0);
        const cache = turn.cache_read_tokens || 0;
        const tot = turn.total_tokens || (inp + outp + reas);
        const typeBadge = getTurnTypeBadge(turn);
        const isOc = turn.source === 'opencode';

        const cacheEff = (inp + cache) > 0 ? ((cache / (inp + cache)) * 100) : 0;
        let badgeClass = 'swiss-badge';
        let badgeText = 'Full Context';
        const decode = Number(turn.decode_tok_s || 0);
        if (isOc && decode > 0) {
          badgeClass = 'swiss-badge swiss-badge-sage';
          badgeText = `${decode.toFixed(1)} t/s`;
        } else if (cacheEff > 0) {
          badgeClass = 'swiss-badge swiss-badge-sage';
          badgeText = `${cacheEff.toFixed(0)}% Cached`;
        }

        let timeStr = '--';
        if (turn.created_at) {
          try {
            timeStr = new Date(turn.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
          } catch(e) {
            timeStr = String(turn.created_at).slice(11, 19);
          }
        }

        const rawModel = turn.model || (isOc ? 'DeepSeek' : 'Gemini');
        const modelDisplay = _escHtml(rawModel)
          .replace('gemini-', '')
          .replace('-thinking', ' (think)');

        // Main Turn Row
        const tr = document.createElement('tr');
        tr.dataset.step = String(stepNum);
        tr.className = 'hover:bg-surface-2/60 cursor-pointer transition-colors';
        tr.onclick = () => toggleTurnExpand(stepNum, tr, turn);

        const isExpanded = expandedTurns.has(stepNum);
        const outCell = reas > 0
          ? `${fmt(outp)} <span class="swiss-text-muted">/ ${fmt(reas)}</span>`
          : fmt(outp);

        tr.innerHTML = `
          <td class="py-1.5 px-3 text-center font-bold swiss-text-muted">${stepNum}</td>
          <td class="py-1.5 px-3 swiss-text-muted whitespace-nowrap">${timeStr}</td>
          <td class="py-1.5 px-3 text-center">${typeBadge}</td>
          <td class="py-1.5 px-3 swiss-text-secondary truncate max-w-[130px]" title="${_escHtml(rawModel)}">${modelDisplay}</td>
          <td class="py-1.5 px-3 text-right swiss-text-secondary">${fmt(inp)}</td>
          <td class="py-1.5 px-3 text-right swiss-text-secondary whitespace-nowrap">${outCell}</td>
          <td class="py-1.5 px-3 text-right ${cache > 0 ? 'swiss-text-accent font-semibold' : 'swiss-text-muted'}">${fmt(cache)}</td>
          <td class="py-1.5 px-3 text-right font-bold swiss-text-primary">${fmt(tot)}</td>
          <td class="py-1.5 px-3 text-center">
            <span class="${badgeClass} whitespace-nowrap" title="${isOc && Number(turn.ttft_sec || 0) > 0 ? 'TTFT ' + Number(turn.ttft_sec).toFixed(2) + 's' : ''}">
              ${badgeText}
            </span>
          </td>
          <td class="py-1.5 px-3 text-center swiss-text-muted">
            <button type="button" class="p-0.5 hover:text-white transition-colors" title="Toggle Detail" aria-label="Toggle step ${stepNum} detail" aria-expanded="${isExpanded}">
              <svg class="w-3 h-3 transform transition-transform ${isExpanded ? 'rotate-180' : ''}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>
            </button>
          </td>
        `;
        tbody.appendChild(tr);

        // Expandable Detail Drawer Row
        if (isExpanded) {
          tbody.appendChild(createTurnDetailRow(turn, stepNum, typeBadge));
        }
      });
    }

    function toggleTurnExpand(stepNum, rowEl, turnObj) {
      const willExpand = !expandedTurns.has(stepNum);
      if (willExpand) {
        expandedTurns.add(stepNum);
      } else {
        expandedTurns.delete(stepNum);
      }

      const tbody = document.getElementById('session-turns-tbody');
      const mainRow = rowEl || (tbody ? tbody.querySelector(`tr[data-step="${stepNum}"]`) : null);
      if (!mainRow) {
        if (cachedSessionTurns.length) renderSessionTurnsTable(cachedSessionTurns);
        return;
      }

      const btn = mainRow.querySelector('button');
      if (btn) btn.setAttribute('aria-expanded', String(willExpand));
      const icon = mainRow.querySelector('button svg');
      if (icon) icon.classList.toggle('rotate-180', willExpand);

      const nextRow = mainRow.nextElementSibling;
      const hasDetailRow = nextRow && nextRow.dataset.detailFor === String(stepNum);
      if (willExpand && !hasDetailRow) {
        const turn = turnObj || cachedSessionTurns.find((t, i) => (t.step_index !== undefined ? t.step_index : (i + 1)) === stepNum);
        if (turn) {
          mainRow.insertAdjacentElement('afterend', createTurnDetailRow(turn, stepNum));
        }
      } else if (!willExpand && hasDetailRow) {
        nextRow.remove();
      }
    }

    // ==========================================
    // Legacy patch notice + Privacy & Safety controls
    // ==========================================
    const LEGACY_PATCH_DISMISS_KEY = 'ag_legacy_patch_dismissed';
    const SAFETY_MODE_CONFIRMED_KEY = 'ag_safety_mode_confirmed_v1';
    let _safetyPickerOpen = null;

    function _isSafetyModeConfirmed() {
      try {
        return localStorage.getItem(SAFETY_MODE_CONFIRMED_KEY) === '1';
      } catch (e) {
        return false;
      }
    }

    function _markSafetyModeConfirmed() {
      try { localStorage.setItem(SAFETY_MODE_CONFIRMED_KEY, '1'); } catch (e) {}
    }

    function syncSafetyModePickerVisibility() {
      if (_safetyPickerOpen === null) {
        _safetyPickerOpen = !_isSafetyModeConfirmed();
      }
      const bar = document.getElementById('accounts-safety-bar');
      if (bar) bar.classList.toggle('opt-hidden', !_safetyPickerOpen);
      const pill = document.getElementById('safety-mode-compact-pill');
      if (pill) pill.setAttribute('aria-expanded', _safetyPickerOpen ? 'true' : 'false');
      const chev = document.getElementById('safety-compact-chevron');
      if (chev) chev.classList.toggle('open', Boolean(_safetyPickerOpen));
    }

    function toggleSafetyModePicker() {
      if (_safetyPickerOpen === null) {
        _safetyPickerOpen = !_isSafetyModeConfirmed();
      }
      _safetyPickerOpen = !_safetyPickerOpen;
      if (!_safetyPickerOpen) _markSafetyModeConfirmed();
      syncSafetyModePickerVisibility();
    }

    function dismissSafetyModePicker() {
      _markSafetyModeConfirmed();
      _safetyPickerOpen = false;
      syncSafetyModePickerVisibility();
    }

    async function selectSafetyModeFromCard(mode) {
      _markSafetyModeConfirmed();
      _safetyPickerOpen = false;
      syncSafetyModePickerVisibility();
      await updateQuotaPollingMode(mode);
    }

    function _legacyPatchDismissed() {
      try {
        return localStorage.getItem(LEGACY_PATCH_DISMISS_KEY) === '1';
      } catch (e) {
        return false;
      }
    }

    function updateLegacyPatchBanner() {
      const banner = document.getElementById('legacy-patch-banner');
      if (!banner) return;

      const legacy = (currentState && currentState.legacy_patch) || null;
      const detected = Boolean(legacy && legacy.detected);
      const asarPatched = Boolean(legacy && legacy.asar_patched);
      const dragDaemon = Boolean(legacy && legacy.drag_daemon_running);

      const visible = detected && !_legacyPatchDismissed();
      banner.classList.toggle('opt-hidden', !visible);
      if (!visible) return;

      const sub = document.getElementById('legacy-patch-banner-sub');
      if (!sub) return;

      const parts = [];
      if (asarPatched) {
        parts.push('Control Center no longer modifies <span class="font-mono">app.asar</span> or injects anything into Antigravity. Updating or reinstalling official Antigravity restores the clean stock binary.');
      } else {
        parts.push('Control Center no longer modifies <span class="font-mono">app.asar</span> or injects anything into Antigravity. Reinstalling official Antigravity guarantees the clean stock binary.');
      }
      if (dragDaemon) {
        parts.push('A legacy <span class="font-mono">antigravity-drag-daemon.js</span> script also appears to be running — stop it (and any leftover launcher) so nothing touches the IDE.');
      }
      sub.innerHTML = parts.join(' ');
    }

    function dismissLegacyPatchBanner() {
      try { localStorage.setItem(LEGACY_PATCH_DISMISS_KEY, '1'); } catch (e) {}
      const banner = document.getElementById('legacy-patch-banner');
      if (banner) banner.classList.add('opt-hidden');
    }

    function updateSafetySettingsUI() {
      const mode = _quotaPollingMode();
      const off = mode === 'off';

      const modeSelect = document.getElementById('settings-quota-mode');
      if (modeSelect && modeSelect.value !== mode) modeSelect.value = mode;

      const modeStatus = document.getElementById('quota-mode-status');
      if (modeStatus) {
        modeStatus.innerText = off ? 'Local-Only' : (mode === 'active_auto_5m' ? 'Live CLI' : 'Manual');
        modeStatus.style.color = off ? 'var(--sage-text)' : (mode === 'active_auto_5m' ? 'var(--amber-text)' : 'var(--text-primary)');
      }

      const modePill = document.getElementById('safety-mode-active-pill');
      if (modePill) {
        if (off) {
          modePill.innerText = 'Local-Only · ~0.5/10 Risk';
          modePill.style.color = 'var(--sage-text)';
          modePill.style.borderColor = 'var(--sage-border)';
          modePill.style.backgroundColor = 'var(--sage-bg)';
        } else if (mode === 'active_auto_5m') {
          modePill.innerText = 'Live Active (CLI) · ~1.5/10 Risk';
          modePill.style.color = 'var(--amber-text)';
          modePill.style.borderColor = 'var(--amber-border)';
          modePill.style.backgroundColor = 'var(--amber-bg)';
        } else {
          modePill.innerText = 'Manual Active · ~1.0/10 Risk';
          modePill.style.color = 'var(--text-primary)';
          modePill.style.borderColor = 'var(--border-strong)';
          modePill.style.backgroundColor = 'var(--bg-well)';
        }
      }

      const modeSummary = document.getElementById('safety-mode-summary');
      if (modeSummary) {
        if (off) {
          modeSummary.innerText = 'Zero Google API calls and zero Windows Credential Manager reads. Offline analytics & HUD only.';
        } else if (mode === 'active_auto_5m') {
          modeSummary.innerText = 'Refreshes only the active account every ~45s + after turns via the official agy CLI (backs off to 5m when idle). Inactive accounts are never polled.';
        } else {
          modeSummary.innerText = 'Refreshes the active account only when you click Refresh. Zero background polling.';
        }
      }

      const safetyModes = [
        { id: 'off', activeClass: 'active-safe' },
        { id: 'manual_active', activeClass: 'active-manual' },
        { id: 'active_auto_5m', activeClass: 'active-auto' }
      ];
      for (let i = 0; i < safetyModes.length; i++) {
        const cfg = safetyModes[i];
        const btn = document.getElementById('safety-mode-btn-' + cfg.id);
        if (!btn) continue;
        const isActive = (mode === cfg.id);
        btn.classList.toggle('active', isActive);
        btn.classList.toggle('active-safe', isActive && cfg.activeClass === 'active-safe');
        btn.classList.toggle('active-manual', isActive && cfg.activeClass === 'active-manual');
        btn.classList.toggle('active-auto', isActive && cfg.activeClass === 'active-auto');
        btn.setAttribute('aria-checked', isActive ? 'true' : 'false');
      }

      const compactDot = document.getElementById('safety-compact-dot');
      const compactLabel = document.getElementById('safety-compact-label');
      const compactPill = document.getElementById('safety-mode-compact-pill');
      if (compactDot && compactLabel) {
        if (off) {
          compactDot.style.backgroundColor = 'var(--sage-text)';
          compactLabel.innerText = 'Local-Only Safe';
          if (compactPill) compactPill.title = 'Local-Only Safe (~0.5/10 risk · 0 Google API calls) — click to switch Safety Mode';
        } else if (mode === 'active_auto_5m') {
          compactDot.style.backgroundColor = 'var(--amber-text)';
          compactLabel.innerText = 'Live Active';
          if (compactPill) compactPill.title = 'Live Active (~1.5/10 risk · ~45s + post-turn via official agy CLI · active account only) — click to switch Safety Mode';
        } else {
          compactDot.style.backgroundColor = 'var(--accent)';
          compactLabel.innerText = 'Manual Active';
          if (compactPill) compactPill.title = 'Manual Active (~1.0/10 risk · official agy CLI on demand only) — click to switch Safety Mode';
        }
      }
      syncSafetyModePickerVisibility();

      const refreshBtn = document.getElementById('btn-refresh');
      if (refreshBtn) {
        refreshBtn.disabled = off;
        refreshBtn.title = off
          ? 'Local-Only Safe Mode — quota refresh is disabled (0 Google API requests)'
          : 'Refresh active account quota';
        refreshBtn.style.opacity = off ? '0.45' : '';
        refreshBtn.style.cursor = off ? 'not-allowed' : '';
      }
      const refreshLabel = document.getElementById('btn-refresh-label');
      if (refreshLabel) refreshLabel.innerText = off ? 'Local-Only' : 'Refresh';

      const hudEnabled = _floatingHudEnabled();
      const hudToggle = document.getElementById('settings-floating-hud-toggle');
      if (hudToggle) hudToggle.checked = hudEnabled;
      const hudLabel = document.getElementById('floating-hud-status-label');
      if (hudLabel) {
        hudLabel.innerText = hudEnabled ? 'ON' : 'OFF';
        hudLabel.style.color = hudEnabled ? 'var(--sage-text)' : '';
      }
    }

    async function updateQuotaPollingMode(val) {
      const allowed = ['off', 'manual_active', 'active_auto_5m'];
      const mode = allowed.indexOf(val) === -1 ? 'manual_active' : val;
      _markSafetyModeConfirmed();
      try {
        const res = await fetch('/api/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ quota_polling_mode: mode })
        });
        const d = await res.json();
        if (d && d.ok) {
          if (currentState) {
            currentState.quota_polling_mode = mode;
            if (d.settings) {
              currentState.settings = d.settings;
              currentState.quota_polling_mode = d.settings.quota_polling_mode || mode;
            }
          }
          updateSafetySettingsUI();
          renderAccounts(true);
          if (mode === 'off') {
            showToast('Local-Only Safe Mode enabled — zero Google API requests and no credential reads.', 'success', 4500);
          } else if (mode === 'active_auto_5m') {
            showToast('Live Active enabled — active account refreshes every ~45s + after turns via official agy CLI.', 'success', 4500);
          } else {
            showToast('Manual Active Only enabled — quotas refresh only when you ask.', 'success', 4500);
          }
        } else {
          throw new Error((d && d.error) || 'unknown error');
        }
      } catch (e) {
        showToast('Failed to save quota refresh mode: ' + e.message, 'error', 4000);
        updateSafetySettingsUI();
      }
    }

    async function toggleFloatingHud(checked) {
      const val = Boolean(checked);
      try {
        const res = await fetch('/api/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enable_floating_hud: val })
        });
        const d = await res.json();
        if (d && d.ok) {
          if (currentState) {
            currentState.enable_floating_hud = val;
            if (d.settings) {
              currentState.settings = d.settings;
              if (d.settings.enable_floating_hud !== undefined) {
                currentState.enable_floating_hud = Boolean(d.settings.enable_floating_hud);
              }
            }
          }
          updateSafetySettingsUI();
          showToast(val ? 'Floating Mini-HUD pill enabled.' : 'Floating Mini-HUD pill hidden.', 'success', 3000);
        } else {
          throw new Error((d && d.error) || 'unknown error');
        }
      } catch (e) {
        showToast('Failed to save HUD setting: ' + e.message, 'error', 4000);
        updateSafetySettingsUI();
      }
    }

    async function restartAntigravityIde() {
      showToast('Restarting Antigravity...', 'info', 2500);
      try {
        const res = await fetch('/api/antigravity/restart', { method: 'POST' });
        const d = await res.json();
        if (d && d.ok) {
          showToast('Antigravity restarted.', 'success', 4000);
          await fetchStatus(false);
        } else {
          showToast(`Could not restart Antigravity: ${(d && d.error) || 'Unknown error'}`, 'error', 4500);
        }
      } catch (e) {
        showToast('Error restarting Antigravity: ' + e.message, 'error', 4500);
      }
    }

    async function cleanStaleLocks() {
      const btn = document.getElementById('stale-lock-status');
      btn.innerText = 'Cleaning...';
      try {
        const res = await fetch('/api/clean-cache', {method: 'POST'});
        const d = await res.json();
        btn.innerText = `Cleaned ${d.cleaned} files`;
        showToast(`Cleaned ${d.cleaned} orphan session locks/cache files`, 'success');
        setTimeout(() => btn.innerText = 'Ready', 3000);
      } catch (e) {
        btn.innerText = 'Error';
        showToast('Error cleaning cache: ' + e.message, 'error');
      }
    }

    function openEnrollModal() {
      document.getElementById('enroll-modal').classList.remove('hidden');
    }
    function closeEnrollModal() {
      document.getElementById('enroll-modal').classList.add('hidden');
    }
    async function importActiveCredential() {
      closeEnrollModal();
      try {
        const res = await fetch('/api/import-active', {method: 'POST'});
        const d = await res.json();
        if (d.ok) {
          showToast(`Successfully imported profile: <strong>${d.imported}</strong>`, 'success', 5000);
          await fetchStatus(false);
        } else {
          showToast(`Import failed: ${d.error || 'Unknown'}`, 'error', 5000);
        }
      } catch (e) {
        showToast('Failed to import profile: ' + e.message, 'error');
      }
    }

    // ==========================================
    // SOFTWARE SELF-UPDATER MODAL & POLLING
    // ==========================================
    let updateState = null;
    let updatePollTimer = null;
    let autoInstallAfterDownload = false;

    function _stopUpdatePoll() {
      if (updatePollTimer) {
        clearInterval(updatePollTimer);
        updatePollTimer = null;
      }
    }

    function _ensureUpdatePoll() {
      if (!updatePollTimer) {
        updatePollTimer = setInterval(() => {
          fetchUpdateStatus();
        }, 600);
      }
    }

    function renderUpdateUI() {
      if (!updateState) return;
      const badge = document.getElementById('app-version-badge');
      if (badge && updateState.current_version) {
        badge.innerText = `v${updateState.current_version}`;
      }

      const dot = document.getElementById('update-indicator-dot');
      const headerBtn = document.getElementById('btn-check-updates');
      const headerLabel = document.getElementById('btn-check-updates-label');
      const hasUpdate = (updateState.status === 'available' || updateState.status === 'ready');
      if (dot) dot.classList.toggle('hidden', !hasUpdate);
      if (headerBtn) {
        headerBtn.title = hasUpdate && updateState.latest_version
          ? `Update available: v${updateState.latest_version}`
          : 'Check for updates';
      }
      if (headerLabel) {
        headerLabel.innerText = hasUpdate && updateState.latest_version
          ? `Update v${updateState.latest_version}`
          : 'Check for Updates';
      }

      const modal = document.getElementById('update-modal');
      if (!modal || modal.classList.contains('hidden')) return;

      const curEl = document.getElementById('update-current-ver');
      const latEl = document.getElementById('update-latest-ver');
      const statusBadge = document.getElementById('update-status-badge');
      const devNotice = document.getElementById('update-dev-notice');
      const msgBox = document.getElementById('update-message-box');
      const progWrap = document.getElementById('update-progress-wrap');
      const progPct = document.getElementById('update-progress-pct');
      const progBar = document.getElementById('update-progress-bar');
      const notesWrap = document.getElementById('update-notes-wrap');
      const notesEl = document.getElementById('update-release-notes');
      const btnRecheck = document.getElementById('btn-update-recheck');
      const btnCancel = document.getElementById('btn-update-cancel');
      const btnAction = document.getElementById('btn-update-action');

      if (curEl) curEl.innerText = updateState.current_version ? `v${updateState.current_version}` : 'v--';
      if (latEl) latEl.innerText = updateState.latest_version ? `v${updateState.latest_version}` : '--';
      if (devNotice) devNotice.classList.toggle('hidden', Boolean(updateState.is_frozen));

      const st = updateState.status || 'idle';
      const statusMeta = {
        idle: { text: 'Idle', cls: 'swiss-badge shrink-0' },
        checking: { text: 'Checking...', cls: 'swiss-badge shrink-0' },
        up_to_date: { text: 'Up to Date', cls: 'swiss-badge swiss-badge-sage shrink-0' },
        available: { text: 'Update Available', cls: 'swiss-badge shrink-0' },
        downloading: { text: 'Downloading', cls: 'swiss-badge shrink-0' },
        ready: { text: 'Ready to Install', cls: 'swiss-badge swiss-badge-sage shrink-0' },
        error: { text: 'Error', cls: 'swiss-badge shrink-0' }
      }[st] || { text: st, cls: 'swiss-badge shrink-0' };

      if (statusBadge) {
        statusBadge.className = statusMeta.cls;
        statusBadge.innerText = statusMeta.text;
        statusBadge.style.borderColor = st === 'available' || st === 'error' ? 'var(--accent)' : '';
        statusBadge.style.color = st === 'available' || st === 'error' ? 'var(--accent)' : '';
      }

      if (msgBox) {
        let msg = '';
        let borderStyle = '';
        if (st === 'checking') {
          msg = 'Checking GitHub Releases for the latest version...';
        } else if (st === 'up_to_date') {
          msg = `You are running the latest version (v${updateState.current_version}).`;
          borderStyle = 'border-left: 3px solid var(--sage-text);';
        } else if (st === 'error') {
          msg = updateState.error || 'Failed to check or download update.';
          borderStyle = 'border-left: 3px solid var(--accent);';
        } else if (st === 'ready') {
          msg = 'Installer downloaded and verified with SHA-256. Click Install & Restart to apply the update.';
          borderStyle = 'border-left: 3px solid var(--sage-text);';
        } else if (st === 'available' && !updateState.has_installer) {
          msg = 'A new release is available on GitHub, but no matching Windows installer asset was attached yet.';
          borderStyle = 'border-left: 3px solid var(--amber-text);';
        }
        msgBox.style.cssText = borderStyle;
        msgBox.innerText = msg;
        msgBox.classList.toggle('hidden', !msg);
      }

      if (progWrap) {
        const showProg = (st === 'downloading' || st === 'ready');
        progWrap.classList.toggle('hidden', !showProg);
        const pct = Math.max(0, Math.min(100, Number(updateState.progress_pct || 0)));
        if (progPct) progPct.innerText = `${pct}%`;
        if (progBar) progBar.style.width = `${pct}%`;
      }

      if (notesWrap && notesEl) {
        const notes = (updateState.release_notes || '').trim();
        notesWrap.classList.toggle('hidden', !notes);
        notesEl.innerText = notes;
      }

      if (btnRecheck) {
        const hideRecheck = (st === 'downloading');
        btnRecheck.disabled = (st === 'checking' || st === 'downloading');
        btnRecheck.classList.toggle('hidden', hideRecheck);
        btnRecheck.classList.toggle('opt-hidden', hideRecheck);
      }
      if (btnCancel) {
        const hideCancel = (st !== 'downloading');
        btnCancel.classList.toggle('hidden', hideCancel);
        btnCancel.classList.toggle('opt-hidden', hideCancel);
      }
      if (btnAction) {
        const canDownload = (st === 'available' && Boolean(updateState.has_installer));
        const canInstall = (st === 'ready');
        const showAction = (canDownload || canInstall);
        btnAction.classList.toggle('hidden', !showAction);
        btnAction.classList.toggle('opt-hidden', !showAction);
        btnAction.disabled = !updateState.is_frozen || !showAction || st === 'downloading';
        const lbl = btnAction.querySelector('span');
        if (lbl) lbl.innerText = canInstall ? 'Install & Restart' : 'Download & Install';
      }
    }

    async function fetchUpdateStatus() {
      try {
        const res = await fetch('/api/update/status', { cache: 'no-store' });
        if (!res.ok) return;
        updateState = await res.json();
        renderUpdateUI();

        const st = updateState.status;
        if (st === 'checking' || st === 'downloading') {
          _ensureUpdatePoll();
        } else {
          _stopUpdatePoll();
        }

        if (st === 'ready' && autoInstallAfterDownload) {
          autoInstallAfterDownload = false;
          await installReadyUpdate();
        } else if (st === 'error' || st === 'available') {
          if (st === 'error') autoInstallAfterDownload = false;
        }
      } catch (e) {}
    }

    function openUpdateModal() {
      const modal = document.getElementById('update-modal');
      if (modal) modal.classList.remove('hidden');
      renderUpdateUI();
      if (!updateState || ['idle', 'up_to_date', 'error'].includes(updateState.status)) {
        triggerUpdateCheck();
      } else {
        fetchUpdateStatus();
      }
    }

    function closeUpdateModal() {
      const modal = document.getElementById('update-modal');
      if (modal) modal.classList.add('hidden');
      if (!updateState || updateState.status !== 'downloading') {
        _stopUpdatePoll();
      }
    }

    async function triggerUpdateCheck() {
      try {
        const res = await fetch('/api/update/check', { method: 'POST' });
        const d = await res.json();
        if (d && d.update) {
          updateState = d.update;
          renderUpdateUI();
        }
        _ensureUpdatePoll();
      } catch (e) {
        showToast('Failed to check for updates: ' + e.message, 'error');
      }
    }

    async function downloadAndInstallUpdate() {
      if (!updateState) return;
      if (!updateState.is_frozen) {
        showToast('In-app install is disabled in dev mode. Use GitHub Releases instead.', 'info', 4500);
        return;
      }
      if (updateState.status === 'ready') {
        await installReadyUpdate();
        return;
      }
      if (updateState.status !== 'available' || !updateState.has_installer) return;
      autoInstallAfterDownload = true;
      try {
        const res = await fetch('/api/update/download', { method: 'POST' });
        const d = await res.json();
        if (!res.ok || !d.ok) {
          autoInstallAfterDownload = false;
          showToast(d.error || 'Failed to start update download', 'error', 5000);
          await fetchUpdateStatus();
          return;
        }
        _ensureUpdatePoll();
        await fetchUpdateStatus();
      } catch (e) {
        autoInstallAfterDownload = false;
        showToast('Download error: ' + e.message, 'error', 5000);
      }
    }

    async function cancelUpdateDownload() {
      autoInstallAfterDownload = false;
      try {
        await fetch('/api/update/cancel', { method: 'POST' });
        showToast('Update download cancelled.', 'info', 3000);
        await fetchUpdateStatus();
      } catch (e) {}
    }

    async function installReadyUpdate() {
      try {
        const res = await fetch('/api/update/install', { method: 'POST' });
        const d = await res.json();
        if (res.ok && d.ok) {
          showToast('Launching verified installer and restarting Control Center...', 'success', 6000);
          _stopUpdatePoll();
        } else {
          showToast(d.error || 'Failed to launch installer', 'error', 5000);
        }
      } catch (e) {
        showToast('Install error: ' + e.message, 'error', 5000);
      }
    }

    function openUpdateReleasePage() {
      const url = (updateState && updateState.release_url)
        ? updateState.release_url
        : 'https://github.com/3bdyna/Antigravity-Control-Center/releases';
      if (url.startsWith('https://github.com/')) {
        window.open(url, '_blank');
      }
    }

    window.addEventListener('DOMContentLoaded', () => {
      // Instant Local Storage Hydration (0ms load time)
      try {
        const cached = localStorage.getItem('ag_last_status');
        if (cached) {
          currentState = JSON.parse(cached);
          renderAccounts();
          updateLegacyPatchBanner();
          updateSafetySettingsUI();
          renderOpenCodeGoAccountCard(
            currentState.opencode_go_usage || null,
            currentState.enable_opencode_tracking !== false
          );
          if (currentState.burn_rate !== undefined) {
            const tpm = currentState.burn_rate || 0;
            const tps = currentState.tokens_per_sec !== undefined ? currentState.tokens_per_sec : Number((tpm / 60.0).toFixed(1));
            document.getElementById('top-burn-rate').innerText = `${tps} tok/s (${fmt(tpm)}/m)`;
          }
          if (currentState.logs) {
            const lb = document.getElementById('system-logs-box');
            lb.innerHTML = currentState.logs.map(l => `<div>${l}</div>`).join('') || '<div class="text-gray-600">No logs yet.</div>';
          }
        }
        // The optimizer cards (ag_last_cm / ag_last_af) live in the hidden Analytics tab and
        // are hydrated lazily by _hydrateAnalyticsLocal() on the first Analytics visit.
      } catch (e) {}

      if (window.location.hash === '#analytics') {
        switchTab('analytics');
      } else if (window.location.hash === '#sessions') {
        switchTab('sessions');
      }
      fetchStatus(false);
      fetchUpdateStatus();
      // Real-time Server-Sent Events stream (replaces constant 8s polling)
      let _sseFallbackTimer = null;
      let _activeEs = null;
      let _sseReconnectTimer = null;
      let _accHidden = false;
      function setSseState(connected) {
        const dot = document.getElementById('sse-dot');
        const lbl = document.getElementById('sse-label');
        if (dot) {
          dot.className = 'status-dot w-1.5 h-1.5 shrink-0 mr-2 inline-block';
          dot.style.backgroundColor = connected ? 'var(--sage-text)' : 'var(--amber-text)';
          dot.style.borderRadius = '1px';
        }
        if (lbl) lbl.innerText = connected ? 'Live Sync' : 'Reconnecting';
      }
      function disconnectSSE() {
        if (_sseReconnectTimer !== null) {
          clearTimeout(_sseReconnectTimer);
          _sseReconnectTimer = null;
        }
        if (_activeEs) {
          try { _activeEs.close(); } catch (e) {}
          _activeEs = null;
        }
      }
      function connectSSE() {
        if (_accHidden || _activeEs) return;
        try {
          const es = new EventSource('/api/events');
          _activeEs = es;
          es.onopen = () => setSseState(true);
          // 250 ms trailing debounce: background transcript/DB writes can emit bursts of
          // status/opencode events; collapse them into a single fetch + DOM refresh.
          es.addEventListener('status', () => {
            if (_sseStatusTimer !== null) clearTimeout(_sseStatusTimer);
            _sseStatusTimer = setTimeout(() => {
              _sseStatusTimer = null;
              if (!_accHidden && !document.hidden) fetchStatus(false);
            }, 250);
          });
          es.addEventListener('update', () => {
            if (!_accHidden) fetchUpdateStatus();
          });
          es.addEventListener('opencode', () => {
            if (_accHidden || document.hidden) return;
            if (_sseOpenCodeRefreshTimer !== null) clearTimeout(_sseOpenCodeRefreshTimer);
            _sseOpenCodeRefreshTimer = setTimeout(() => {
              _sseOpenCodeRefreshTimer = null;
              if (_accHidden || document.hidden) return;
              if (currentTab === 'analytics') loadAnalytics();
              else if (currentTab === 'sessions') loadFleetSessions();
              else if (currentTab === 'accounts') fetchStatus(false);
            }, 250);
          });
          es.onerror = () => {
            setSseState(false);
            try { es.close(); } catch (e) {}
            if (_activeEs === es) _activeEs = null;
            if (_accHidden) return;
            if (_sseReconnectTimer !== null) clearTimeout(_sseReconnectTimer);
            _sseReconnectTimer = setTimeout(() => {
              _sseReconnectTimer = null;
              connectSSE();
            }, 5000);
          };
        } catch (e) {}
      }
      function startFallbackTimer() {
        if (_sseFallbackTimer !== null) return;
        _sseFallbackTimer = setInterval(() => {
          if (!_accHidden && !document.hidden) fetchStatus(false);
        }, 60000);
      }
      function stopFallbackTimer() {
        if (_sseFallbackTimer !== null) {
          clearInterval(_sseFallbackTimer);
          _sseFallbackTimer = null;
        }
      }
      window.__accOnHidden = () => {
        _accHidden = true;
        if (_sseStatusTimer !== null) { clearTimeout(_sseStatusTimer); _sseStatusTimer = null; }
        if (_sseOpenCodeRefreshTimer !== null) { clearTimeout(_sseOpenCodeRefreshTimer); _sseOpenCodeRefreshTimer = null; }
        stopFallbackTimer();
        disconnectSSE();
      };
      window.__accOnShown = () => {
        _accHidden = false;
        fetchStatus(false);
        if (currentTab === 'analytics') loadAnalytics();
        else if (currentTab === 'sessions') loadFleetSessions();
        connectSSE();
        startFallbackTimer();
      };
      connectSSE();
      startFallbackTimer();
      document.addEventListener('visibilitychange', () => {
        if (!_accHidden && !document.hidden) fetchStatus(false);
      });
    });
