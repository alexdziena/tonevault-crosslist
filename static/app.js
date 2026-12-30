/* SellEverything — Multi-Channel Crosslist Studio Frontend */

const ACTIVE_FOLDER_STORAGE_KEY = 'tonevault.activeFolder';

function getInitialFolder() {
  try {
    const saved = localStorage.getItem(ACTIVE_FOLDER_STORAGE_KEY);
    if (saved && saved.trim()) return saved.trim();
  } catch (_) {}
  return 'all';
}

function setActiveFolder(folderKey) {
  state.activeFolder = folderKey || 'all';
  try {
    localStorage.setItem(ACTIVE_FOLDER_STORAGE_KEY, state.activeFolder);
  } catch (_) {}
}

const FOLDER_ICON_OPTIONS = [
  { id: 'folder', label: 'Folder' },
  { id: 'music_note', label: 'Musical Gear' },
  { id: 'sports_esports', label: 'Video Games' },
  { id: 'fitness_center', label: 'Fitness Equipment' },
  { id: 'devices', label: 'Electronics' },
  { id: 'headphones', label: 'Audio' },
  { id: 'photo_camera', label: 'Cameras' },
  { id: 'home', label: 'Home & Kitchen' },
  { id: 'checkroom', label: 'Apparel' },
  { id: 'toys', label: 'Collectibles' },
  { id: 'menu_book', label: 'Books & Media' },
  { id: 'directions_bike', label: 'Sports & Outdoors' },
  { id: 'inventory_2', label: 'General Box' },
];

const FOLDER_COLOR_OPTIONS = [
  '#0f766e',
  '#2563eb',
  '#7c3aed',
  '#d97706',
  '#dc2626',
  '#059669',
  '#db2777',
  '#475569',
];

const FOLDER_QUICK_PRESETS = [
  { name: 'Musical Gear', icon: 'music_note', color: '#0f766e' },
  { name: 'Video Games', icon: 'sports_esports', color: '#7c3aed' },
  { name: 'Fitness Equipment', icon: 'fitness_center', color: '#d97706' },
  { name: 'Electronics', icon: 'devices', color: '#2563eb' },
  { name: 'Home & Goods', icon: 'home', color: '#059669' },
];

const state = {
  data: null,
  activeTab: 'marketplaces',
  activeFolder: getInitialFolder(),
  editingFolderId: null,
  pendingDeleteFolderId: null,
  pendingToggleMpId: null,
  pendingAuthMpId: null,
  selectedShippingItemId: null,
  shippingResult: null,
  shippingForm: null,
  importPreview: null,
  pendingDeleteSku: null,
  intenseDeleteSpec: null,
  selectedItemIds: new Set(),
  etsyProfiles: [],
  etsyProfilesLoaded: false,
  inventoryShowAllChannels: false,
  expandedChannelCards: new Set(),
  inventorySearch: '',
  inventoryBanner: null,
  bulkPublishActivate: false,
  exportChannel: 'sweetwater',
  pricingShowDisabledChannels: false,
  offerBannerDismissed: false,
  authConfig: { enabled: false, provider: 'local' },
  supabaseClient: null,
  accessToken: '',
  _activatingToken: '',
  authMode: 'signin',
  mfaFactorId: null,
  adminInvites: [],
  adminUsers: [],
  adminLoaded: false,
  apiTokens: [],
  apiTokensLoaded: false,
  newlyCreatedToken: null,
  customDictionary: [],
  customDictionaryLoaded: false,
  itemSpellcheckTimer: null,
  itemSpellcheckSeq: 0,
  itemSpellcheckIssues: [],
  bulkSpellcheckTimer: null,
  bulkSpellcheckSeq: 0,
  communityInboxFilter: 'all',
  communityPostItemId: null,
  communityDraftsCache: {},
};

function isQaDebugMode() {
  return Boolean(state.data?.settings?.qa_debug_mode);
}

function getExportChannelMeta(mpId) {
  const list = state.data?.export_channels || [];
  return list.find((c) => c.id === mpId) || null;
}

const EXPORT_JSON_UNSUPPORTED_REASONS = {
  sweetwater: 'Sweetwater Gear Exchange only supports CSV bulk imports — JSON export is not supported.',
  whatnot: 'Whatnot Seller Hub only supports CSV bulk upload — JSON export is not supported.',
  poshmark: 'Poshmark Bulk Upload Template only supports CSV — JSON export is not supported.',
};

const TAB_TITLES = {
  marketplaces: 'Marketplaces — Sell Everywhere',
  inventory: 'Inventory — Sell Everything',
  consistency: 'Paxos & Carts — Timeline Protection',
  shipping: 'Shipping — Rate & Box Optimizer',
  orders: 'Orders — Fulfillment & Receipts',
  offers: 'Offers — Price Drops & Direct Offers',
  community: 'Community BST — Reddit & Facebook Groups',
  settings: 'Settings — Multiverse & Store Config',
};

const TAB_BREADCRUMBS = {
  marketplaces: 'Channels',
  inventory: 'Inventory',
  consistency: 'Paxos & Carts',
  shipping: 'Shipping',
  orders: 'Orders',
  offers: 'Offers',
  community: 'Community BST',
  settings: 'Settings',
};

const TAB_SUBTITLES = {
  marketplaces: 'Connect every marketplace in the multiverse, inspect true fees, and sync live',
  inventory: 'One source of truth — list guitars, games, gear, or anything else everywhere all at once',
  consistency: 'Multi-Paxos fencing tokens and 60-minute cart locks so nothing sells twice in parallel universes',
  shipping: 'Compare carrier rates across Pirate Ship, Shippo, EasyPost, and marketplace labels',
  orders: 'Every sale across every timeline — thermal labels, packing inserts, and receipts ready to ship',
  offers: 'Turn watchers into buyers with statistical 7-day price drops and targeted marketplace offers',
  community: 'Auto-discover & manage Reddit and Facebook Buy/Sell/Trade groups, capture offers, and trigger 60-min cart holds',
  settings: 'Manage origin ZIP, shipping profiles, custom spellcheck dictionary, invites, and API tokens',
};

const VALID_TABS = new Set(Object.keys(TAB_TITLES));
const ACTIVE_TAB_STORAGE_KEY = 'tonevault.activeTab';
const THEME_STORAGE_KEY = 'tonevault.theme';

function applyTheme(theme, persist = false) {
  const normalized = theme === 'dark' ? 'dark' : 'light';
  document.documentElement.dataset.theme = normalized;
  const icon = document.getElementById('theme-icon');
  if (icon) icon.textContent = normalized === 'dark' ? 'light_mode' : 'dark_mode';
  if (persist) {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, normalized);
    } catch (_) {}
  }
}

function getInitialTheme() {
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === 'dark' || saved === 'light') return saved;
  } catch (_) {}
  return 'dark';
}

function getInitialTab() {
  const hashTab = (window.location.hash || '').replace(/^#/, '').trim();
  if (VALID_TABS.has(hashTab)) return hashTab;
  try {
    const saved = localStorage.getItem(ACTIVE_TAB_STORAGE_KEY);
    if (saved && VALID_TABS.has(saved)) return saved;
  } catch (_) {}
  return 'marketplaces';
}

function esc(val) {
  return String(val ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function money(val) {
  return `$${Number(val || 0).toFixed(2)}`;
}

function formatApiError(raw) {
  const str = String(raw || 'Unknown error').trim();
  // Try candidate JSON start positions independently so bracket prefixes like "eBay [US] error: {...}" still parse cleanly
  const candidates = [];
  for (let i = 0; i < str.length; i += 1) {
    if (str[i] === '{' || str[i] === '[') {
      candidates.push(i);
      if (candidates.length >= 6) break;
    }
  }
  for (const idx of candidates) {
    const prefix = str.slice(0, idx).replace(/:\s*$/, '').trim();
    const jsonPart = str.slice(idx);
    try {
      const parsed = JSON.parse(jsonPart);
      if (Array.isArray(parsed) && parsed[0]?.message) {
        return prefix ? `${prefix}: ${parsed[0].message}` : parsed[0].message;
      }
      if (Array.isArray(parsed?.errors) && parsed.errors[0]) {
        const e = parsed.errors[0];
        const msg = e.longMessage || e.message || JSON.stringify(e);
        const code = e.errorId ? ` (Error ${e.errorId})` : '';
        return `${prefix ? `${prefix}${code}: ` : ''}${msg}`;
      }
      if (parsed?.error?.message) {
        return `${prefix ? `${prefix}: ` : ''}${parsed.error.message}`;
      }
      if (typeof parsed?.error === 'string') {
        return `${prefix ? `${prefix}: ` : ''}${parsed.error}`;
      }
      if (typeof parsed?.message === 'string') {
        return `${prefix ? `${prefix}: ` : ''}${parsed.message}`;
      }
    } catch (_) {
      // Try next candidate
    }
  }
  return str;
}
window.formatApiError = formatApiError;

function hideSnackbar() {
  const el = document.getElementById('snackbar');
  clearTimeout(showSnackbar._timer);
  showSnackbar._timer = null;
  if (el) {
    el.classList.remove('show', 'snackbar-error');
  }
}

function showDialogInlineAlert(dialogEl, message, isError) {
  const contentSlot = dialogEl?.querySelector('[slot="content"]');
  if (!contentSlot) return;
  let alertEl = contentSlot.querySelector('.dialog-inline-alert');
  if (!alertEl) {
    alertEl = document.createElement('div');
    alertEl.className = 'dialog-inline-alert';
    contentSlot.prepend(alertEl);
  }
  alertEl.className = `dialog-inline-alert ${isError ? '' : 'tone-ok'}`;
  alertEl.setAttribute('role', isError ? 'alert' : 'status');
  alertEl.innerHTML = `
    <span>${esc(message)}</span>
    <button type="button" class="dialog-inline-alert-close" aria-label="Dismiss message">&times;</button>
  `;
  alertEl.querySelector('.dialog-inline-alert-close')?.addEventListener('click', () => alertEl.remove());
  if (!isError) {
    clearTimeout(alertEl._timer);
    alertEl._timer = setTimeout(() => alertEl.remove(), 4200);
  }
}

function showSnackbar(message, isError = false, durationMs = 4200) {
  const formatted = isError ? formatApiError(message) : String(message ?? '');
  const el = document.getElementById('snackbar');
  el.setAttribute('role', isError ? 'alert' : 'status');
  el.setAttribute('aria-live', isError ? 'assertive' : 'polite');
  el.style.background = isError ? 'var(--md-sys-color-error)' : 'var(--md-sys-color-on-surface)';
  el.style.color = isError ? '#ffffff' : 'var(--md-sys-color-surface)';
  el.innerHTML = `
    <span class="snackbar-text">${esc(formatted)}</span>
    <button type="button" id="btn-snackbar-close" class="snackbar-close" aria-label="Close message" title="Close">&times;</button>
  `;
  const closeBtn = document.getElementById('btn-snackbar-close');
  if (closeBtn) {
    closeBtn.addEventListener('click', hideSnackbar);
  }
  el.classList.toggle('snackbar-error', !!isError);
  el.classList.add('show');
  clearTimeout(showSnackbar._timer);
  showSnackbar._timer = null;
  if (!isError) {
    showSnackbar._timer = setTimeout(hideSnackbar, durationMs);
  }
  // Surface alerts inside any open top-layer <md-dialog> so messages aren't obscured behind modal scrim
  const openDialog = document.querySelector('md-dialog[open]');
  if (openDialog && isError) {
    showDialogInlineAlert(openDialog, formatted, true);
  }
}

function formatCategoryBadgeText(matched) {
  if (!matched || !matched.category_name) return '';
  const conf = matched.confidence ? ` (${matched.confidence}%)` : '';
  return `"${matched.category_name}"${conf}`;
}

function formatLiveSyncSummary(liveSync) {
  if (!liveSync) return { text: '', hasErrors: false };
  const synced = liveSync.synced || [];
  const errs = liveSync.errors || [];
  const parts = [];
  if (synced.length) {
    const uniq = [];
    const seen = new Set();
    for (const s of synced) {
      const catText = formatCategoryBadgeText(s.matched_category);
      const entry = catText ? `${s.marketplace_id} → ${catText}` : s.marketplace_id;
      if (!seen.has(entry)) {
        seen.add(entry);
        uniq.push(entry);
      }
    }
    parts.push(`Live synced (${synced.length}): ${uniq.slice(0, 4).join('; ')}${uniq.length > 4 ? '…' : ''}`);
  }
  if (errs.length) {
    parts.push(`${errs.length} sync error(s): ${errs[0].marketplace_id}: ${formatApiError(errs[0].error)}`);
  }
  return { text: parts.join(' • '), hasErrors: errs.length > 0 };
}

async function api(url, options = {}) {
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  if (state.accessToken && !headers.Authorization) {
    headers.Authorization = `Bearer ${state.accessToken}`;
  }
  const res = await fetch(url, {
    credentials: 'same-origin',
    ...options,
    headers,
  });
  const json = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(json.error || `HTTP ${res.status}`);
    err.status = res.status;
    err.code = json.code || '';
    if (res.status === 401 && state.authConfig?.enabled) {
      showAuthScreen('main', json.error || 'Please sign in to continue.');
    } else if (res.status === 403 && json.code === 'invite_only' && state.authConfig?.enabled) {
      showAuthScreen('blocked', json.error || 'Your email is not on the invite-only beta allowlist.');
    }
    throw err;
  }
  return json;
}

async function refreshState() {
  state.data = await api('/api/state');
  renderAll();
}

function renderUserAccountBar() {
  const bar = document.getElementById('user-account-bar');
  if (!bar) return;
  const authEnabled = Boolean(state.data?.auth?.enabled || state.authConfig?.enabled);
  const cu = state.data?.current_user;
  if (!authEnabled || !cu || !cu.email) {
    bar.hidden = true;
    return;
  }
  bar.hidden = false;
  const emailEl = document.getElementById('user-account-email');
  const roleEl = document.getElementById('user-role-pill');
  if (emailEl) emailEl.textContent = cu.email;
  if (roleEl) roleEl.hidden = cu.role !== 'admin';
}

function switchTab(tab, { updateHash = true } = {}) {
  const target = VALID_TABS.has(tab) ? tab : 'marketplaces';
  state.activeTab = target;
  try {
    localStorage.setItem(ACTIVE_TAB_STORAGE_KEY, target);
  } catch (_) {}
  if (updateHash && window.location.hash !== `#${target}`) {
    history.replaceState(null, '', `#${target}`);
  }
  document.querySelectorAll('.rail-item').forEach((btn) => {
    const isActive = btn.dataset.tab === target;
    btn.classList.toggle('active', isActive);
    btn.setAttribute('aria-current', isActive ? 'page' : 'false');
  });
  document.querySelectorAll('.tab-panel').forEach((panel) => {
    panel.classList.toggle('active', panel.id === `panel-${target}`);
  });
  document.getElementById('page-title').textContent = TAB_TITLES[target] || 'Dashboard';
  const subEl = document.getElementById('page-subtitle');
  if (subEl) subEl.textContent = TAB_SUBTITLES[target] || '';
  const crumbEl = document.getElementById('topbar-section-name');
  if (crumbEl) crumbEl.textContent = TAB_BREADCRUMBS[target] || target;
  renderAll();
}

function renderSidebarCounts() {
  const d = state.data;
  if (!d) return;
  const setBadge = (id, text, show) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = text;
    el.hidden = !show;
  };
  const enabledMp = (d.marketplaces || []).filter((m) => m.enabled).length;
  const itemCount = (d.items || []).length;
  const orderCount = (d.orders || []).length;
  const communityUnread = Number(d.community?.unread_offer_count || 0);
  setBadge('nav-count-marketplaces', String(enabledMp), enabledMp > 0);
  setBadge('nav-count-inventory', String(itemCount), itemCount > 0);
  setBadge('nav-count-orders', String(orderCount), orderCount > 0);
  setBadge('nav-count-community', String(communityUnread), communityUnread > 0);
}

function renderAll() {
  if (!state.data) return;
  const qaMode = isQaDebugMode();
  const qPill = document.getElementById('quorum-pill');
  if (qPill) qPill.hidden = !qaMode;
  const consNav = document.getElementById('nav-tab-consistency');
  if (consNav) consNav.hidden = !qaMode;
  const footerTxt = document.getElementById('nav-footer-text');
  if (footerTxt) footerTxt.textContent = qaMode ? 'QA / Debug Mode • Multi-Paxos' : 'SellEverything • Live Sync';
  if (!qaMode && state.activeTab === 'consistency') {
    switchTab('inventory');
    return;
  }
  renderUserAccountBar();
  renderSidebarCounts();
  renderKPIs();
  renderOfferPromptBanner();
  if (state.activeTab === 'marketplaces') renderMarketplaces();
  if (state.activeTab === 'inventory') renderInventory();
  if (state.activeTab === 'consistency') renderConsistency();
  if (state.activeTab === 'shipping') renderShipping();
  if (state.activeTab === 'orders') renderOrders();
  if (state.activeTab === 'offers') renderOffers();
  if (state.activeTab === 'community') renderCommunity();
  if (state.activeTab === 'settings') renderSettings();
}

function renderOfferPromptBanner() {
  // Removed intrusive cross-tab nag banner; live Reverb/eBay offer actions live in the Offers tab
  const banner = document.getElementById('offer-prompt-banner');
  if (!banner) return;
  banner.hidden = true;
  banner.innerHTML = '';
}

function renderKPIs() {
  const d = state.data;
  const qaMode = isQaDebugMode();
  const enabledCount = d.marketplaces.filter((m) => m.enabled).length;
  const totalAvailable = d.items.reduce((acc, it) => acc + it.available_quantity, 0);
  const activeHolds = d.paxos.reservations.filter((r) => r.status === 'active').length;
  const unshippedCount = d.orders.filter((o) => String(o.fulfillment_status || 'unshipped').toLowerCase() !== 'shipped').length;
  const latestToken = d.paxos.recent_decrees.length ? d.paxos.recent_decrees[0].log_index : 0;

  const qText = document.getElementById('quorum-pill-text');
  if (qText) {
    qText.textContent = `QA Mode • Paxos 3/3 Quorum • Token #${latestToken}`;
  }

  document.getElementById('kpi-strip').innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Active Marketplaces</div>
      <div class="kpi-value">${enabledCount} / ${d.marketplaces.length}</div>
      <div class="kpi-sub">All free-to-list (except Etsy $0.20/listing)</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Sellable Units</div>
      <div class="kpi-value">${totalAvailable}</div>
      <div class="kpi-sub">${d.items.length} unique SKUs cataloged</div>
    </div>
    ${
      qaMode
        ? `<div class="kpi-card">
             <div class="kpi-label">Active 60-Min Cart Holds (QA)</div>
             <div class="kpi-value">${activeHolds}</div>
             <div class="kpi-sub">Auto-restores +1 after 60m expiry</div>
           </div>`
        : `<div class="kpi-card">
             <div class="kpi-label">Awaiting Shipment</div>
             <div class="kpi-value">${unshippedCount}</div>
             <div class="kpi-sub">${activeHolds ? `${activeHolds} active item hold(s)` : 'Paid orders needing tracking'}</div>
           </div>`
    }
    <div class="kpi-card">
      <div class="kpi-label">Orders Fulfilled</div>
      <div class="kpi-value">${d.orders.length}</div>
      <div class="kpi-sub">${qaMode ? 'Labels, Inserts, Receipts &amp; EML (QA)' : 'Synced &amp; direct sales history'}</div>
    </div>
  `;
}

function feasibilityBadge(code) {
  if (code === 'checkout_hold_only') {
    return '<span class="badge badge-warning">Cart API: Checkout Holds Only</span>';
  }
  if (code === 'watcher_proxy_only') {
    return '<span class="badge badge-warning">Cart API: Storefront Counter Proxy</span>';
  }
  return '<span class="badge badge-secondary">Cart API: Order Webhook / Simulated</span>';
}

function renderMarketplaces() {
  const mps = state.data.marketplaces;
  const primary = mps.filter((m) => m.is_primary);
  const additional = mps.filter((m) => !m.is_primary);
  const qaMode = isQaDebugMode();

  const renderCard = (mp) => {
    const bd = mp.disclosure.sample_cash_breakdown;
    const alt = mp.disclosure.alternate_scenario_breakdown;
    const hiddenItems = (bd.hidden_fees || []).map((f) => `<li>${esc(f)}</li>`).join('');
    const payoutOptions =
      mp.id === 'sweetwater'
        ? `<label class="native-select-wrap" style="min-width:170px;">
             <span>Payout Mode</span>
             <select class="mp-payout-select" data-mp="${esc(mp.id)}">
               <option value="cash" ${mp.payout_mode === 'cash' ? 'selected' : ''}>Cash / ACH (7.5% fee)</option>
               <option value="gift_card" ${mp.payout_mode === 'gift_card' ? 'selected' : ''}>Sweetwater Gift Card (0% fee)</option>
             </select>
           </label>`
        : mp.id === 'facebook' || mp.id === 'facebook_personal'
        ? `<label class="native-select-wrap" style="min-width:170px;">
             <span>Selling Mode</span>
             <select class="mp-payout-select" data-mp="${esc(mp.id)}">
               <option value="cash" ${mp.payout_mode !== 'local_cash' ? 'selected' : ''}>Shipped Checkout (10% fee)</option>
               <option value="local_cash" ${mp.payout_mode === 'local_cash' ? 'selected' : ''}>Local Pickup Cash (0% fee)</option>
             </select>
           </label>`
        : '';

    const hiddenCount = (bd.hidden_fees || []).length;
    const expMeta = getExportChannelMeta(mp.id);
    const channelModeBadge = mp.auth?.authenticated
      ? `<span class="badge badge-success">Signed in: ${esc(mp.auth.account_label)}</span>${
          mp.auth?.has_refresh_token ? `<span class="badge badge-primary">Auto-Refresh ON</span>` : ''
        }`
      : mp.auth?.spec?.supports_live_api
      ? `<span class="badge badge-warning">Seller API Not Authenticated</span>`
      : mp.id === 'facebook_personal'
      ? `<span class="badge badge-primary">Chrome Extension + 1-Click Copy</span>`
      : mp.id === 'facebook_groups'
      ? `<span class="badge badge-primary">Community BST Tab + Extension</span>`
      : expMeta?.csv_enabled
      ? `<span class="badge badge-secondary">CSV Bulk Uploader</span>`
      : `<span class="badge badge-secondary">Fee Tracker &amp; Guided Copy</span>`;

    const metaBizWarning =
      mp.id === 'facebook'
        ? `<div style="margin-top:8px;padding:7px 10px;border-radius:8px;background:var(--md-sys-color-warning-container);color:var(--md-sys-color-on-warning-container);font-size:12px;">
             <strong>Business Catalogs Only:</strong> For Meta Business Shops &amp; Catalog Ads — does <em>not</em> post to personal Facebook Marketplace. Use <strong>Facebook Marketplace (Personal)</strong> above for personal listings.
           </div>`
        : '';

    return `
      <div class="m3-card ${mp.enabled ? 'enabled-card' : ''}">
        <div class="card-top">
          <div style="min-width:0;">
            <div class="mp-title-row">
              <span class="mp-name">${esc(mp.name)}</span>
            </div>
            <div class="mp-domain">${esc(mp.domain)} &bull; ${mp.is_primary ? 'Primary' : 'Additional'}</div>
          </div>
          <div class="card-top-right">
            ${mp.enabled ? '<span class="badge badge-success">LIVE</span>' : '<span class="badge badge-secondary">OFF</span>'}
            <md-switch
              class="mp-toggle"
              data-mp="${esc(mp.id)}"
              ${mp.enabled ? 'selected' : ''}
              aria-label="Toggle ${esc(mp.name)}"
            ></md-switch>
          </div>
        </div>

        ${metaBizWarning}

        <div class="fee-box">
          <div class="fee-headline">
            <span>Est. Total Fee ($500 item + $35 ship)</span>
            <span class="fee-headline-amount">${money(bd.total_fees)} (${bd.effective_fee_pct}%)</span>
          </div>
          <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">
            Listing: <strong>${money(bd.listing_fee)}</strong> &bull;
            Commission: <strong>${money(bd.commission_fee)}</strong> &bull;
            Processing/Order: <strong>${money(bd.processing_fee + bd.per_order_fee)}</strong>
          </div>
          ${alt ? `<div style="font-size:12px;margin-top:4px;color:var(--md-sys-color-primary);font-weight:600;">
            Alt scenario (${esc(alt.payout_mode === 'gift_card' ? 'Gift Card' : alt.payout_mode === 'local_cash' ? 'Local Cash' : 'Worst-case/Other Gear')}):
            ${money(alt.total_fees)} (${alt.effective_fee_pct}%)
          </div>` : ''}
          ${hiddenCount ? `<details class="fee-notes-details">
            <summary>Fee traps &amp; terms (${hiddenCount})</summary>
            <ul class="hidden-fee-list">${hiddenItems}</ul>
          </details>` : ''}
        </div>

        <div class="btn-row">
          ${qaMode ? feasibilityBadge(mp.cart_feasibility) : ''}
          ${channelModeBadge}
        </div>
        <div class="feasibility-note">${esc(mp.cart_feasibility_note)}</div>

        <div class="card-footer-actions">
          ${payoutOptions}
          <div class="btn-row">
            ${mp.auth?.spec?.supports_live_api ? `
              <md-filled-tonal-button class="btn-auth-mp" data-mp="${esc(mp.id)}" style="--md-filled-tonal-button-container-height:34px;">
                <md-icon slot="icon">key</md-icon>
                ${mp.auth?.authenticated ? 'Account Auth' : 'Authenticate'}
              </md-filled-tonal-button>` : ''}
            <md-outlined-button class="btn-inspect-fees" data-mp="${esc(mp.id)}" style="--md-outlined-button-container-height:34px;">
              <md-icon slot="icon">calculate</md-icon>
              Simulate Fees
            </md-outlined-button>
            <a class="btn-link-pill" href="${esc(mp.auth?.store_url || '#')}" target="_blank" rel="noopener">
              <span class="material-symbols-rounded" aria-hidden="true">storefront</span>
              Store Homepage
            </a>
            <a class="btn-link-pill" href="${esc(mp.auth?.api_portal_url || '#')}" target="_blank" rel="noopener">
              <span class="material-symbols-rounded" aria-hidden="true">api</span>
              ${esc(mp.auth?.spec?.api_portal_label || 'API Access')}
            </a>
          </div>
        </div>
      </div>
    `;
  };

  document.getElementById('panel-marketplaces').innerHTML = `
    <div class="section-header">
      <div>
        <h2>Primary Marketplaces</h2>
        <div class="section-sub">Core crosslisting channels. First-time enablement displays the complete fee breakdown; previously acknowledged channels toggle in 1 click.</div>
      </div>
    </div>
    <div class="cards-grid cards-grid-primary">${primary.map(renderCard).join('')}</div>

    <div class="section-header" style="margin-top:28px;">
      <div>
        <h2>Additional Free-to-List Commission Marketplaces</h2>
        <div class="section-sub">Verified resale platforms with accurate 2026 fee calculators, CSV uploaders where supported, and live API connectors.</div>
      </div>
    </div>
    <div class="cards-grid">${additional.map(renderCard).join('')}</div>
  `;

  document.querySelectorAll('.mp-toggle').forEach((sw) => {
    sw.addEventListener('change', async (e) => {
      const mpId = e.target.dataset.mp;
      const wantEnable = e.target.selected;
      const mpObj = mps.find((m) => m.id === mpId);
      if (wantEnable) {
        if (mpObj && mpObj.fee_disclosure_accepted) {
          try {
            const res = await api(`/api/marketplaces/${mpId}/toggle`, {
              method: 'POST',
              body: JSON.stringify({ enabled: true, accepted_fee_disclosure: true }),
            });
            state.data = res.state;
            renderAll();
            showSnackbar(`Enabled ${res.marketplace.name}`);
          } catch (err) {
            e.target.selected = false;
            showSnackbar(err.message, true);
          }
        } else {
          // Revert visual state until first-time fee disclosure is explicitly accepted
          e.target.selected = false;
          await openFeeDisclosureDialog(mpId);
        }
      } else {
        try {
          const res = await api(`/api/marketplaces/${mpId}/toggle`, {
            method: 'POST',
            body: JSON.stringify({ enabled: false }),
          });
          state.data = res.state;
          renderAll();
          showSnackbar(`Disabled ${res.marketplace.name}`);
        } catch (err) {
          showSnackbar(err.message, true);
        }
      }
    });
  });

  document.querySelectorAll('.btn-inspect-fees').forEach((btn) => {
    btn.addEventListener('click', () => openFeeDisclosureDialog(btn.dataset.mp));
  });

  document.querySelectorAll('.btn-auth-mp').forEach((btn) => {
    btn.addEventListener('click', () => openAuthDialog(btn.dataset.mp));
  });

  document.querySelectorAll('.mp-payout-select').forEach((sel) => {
    sel.addEventListener('change', async (e) => {
      const mpId = e.target.dataset.mp;
      const mp = state.data.marketplaces.find((m) => m.id === mpId);
      if (!mp.enabled) {
        showSnackbar('Enable this marketplace after reviewing fees to persist payout mode.');
        return;
      }
      try {
        const res = await api(`/api/marketplaces/${mpId}/toggle`, {
          method: 'POST',
          body: JSON.stringify({ enabled: true, accepted_fee_disclosure: true, payout_mode: e.target.value }),
        });
        state.data = res.state;
        renderAll();
        showSnackbar(`Updated payout mode for ${mp.name}`);
      } catch (err) {
        showSnackbar(err.message, true);
      }
    });
  });
}

async function openFeeDisclosureDialog(mpId, samplePrice = 500, sampleShipping = 35, category = 'Electric Guitars') {
  state.pendingToggleMpId = mpId;
  const disc = await api(
    `/api/marketplaces/${mpId}/disclosure?price=${samplePrice}&shipping=${sampleShipping}&category=${encodeURIComponent(category)}`
  );
  const mp = disc.marketplace;
  const bd = disc.sample_cash_breakdown;
  const alt = disc.alternate_scenario_breakdown;

  document.getElementById('disclosure-title').textContent = `${mp.name} (${mp.domain}) — Full Fee & Hidden-Cost Disclosure`;
  document.getElementById('disclosure-body').innerHTML = `
    <div style="display:flex;flex-direction:column;gap:14px;">
      <div class="form-grid">
        <md-outlined-text-field label="Simulator Item Price ($)" id="sim-fee-price" type="number" value="${samplePrice}"></md-outlined-text-field>
        <md-outlined-text-field label="Simulator Buyer Shipping ($)" id="sim-fee-ship" type="number" value="${sampleShipping}"></md-outlined-text-field>
        <label class="native-select-wrap span-2">
          <span>Equipment Category (affects eBay 6.7% vs 13.6%)</span>
          <select id="sim-fee-cat">
            ${['Electric Guitars', 'Acoustic Guitars', 'Basses', 'Amplifiers', 'Effects Pedals', 'Synths & Keyboards']
              .map((c) => `<option ${c === category ? 'selected' : ''}>${c}</option>`)
              .join('')}
          </select>
        </label>
      </div>
      <md-filled-tonal-button id="btn-recalc-disclosure">Recalculate Exact Fees</md-filled-tonal-button>

      <div class="fee-box">
        <div class="fee-headline">
          <span>Full Cash Payout Deduction</span>
          <span style="color:var(--md-sys-color-error);">${money(bd.total_fees)} (${bd.effective_fee_pct}%)</span>
        </div>
        <div>Listing Fee: <strong>${money(bd.listing_fee)}</strong></div>
        <div>Base Commission: <strong>${money(bd.commission_fee)}</strong></div>
        <div>Payment Processing: <strong>${money(bd.processing_fee)}</strong></div>
        <div>Per-Order Fee: <strong>${money(bd.per_order_fee)}</strong></div>
        <div style="margin-top:6px;">Estimated Buyer Sales Tax Base Used by Channel: <strong>${money(bd.estimated_tax)}</strong></div>
        <div style="margin-top:6px;font-size:14px;font-weight:700;color:var(--md-sys-color-success);">
          Net Proceeds Before Shipping Label Cost: ${money(bd.net_before_shipping_cost)}
        </div>
        ${alt ? `<div style="margin-top:8px;padding-top:8px;border-top:1px solid var(--md-sys-color-outline-variant);">
          <strong>Alternate Scenario (${esc(alt.payout_mode)}):</strong> Total Fees = <strong>${money(alt.total_fees)} (${alt.effective_fee_pct}%)</strong>
        </div>` : ''}
      </div>

      <div>
        <strong>Hidden Fees &amp; Terms to Know Before Enabling:</strong>
        <ul class="hidden-fee-list">
          ${(bd.hidden_fees || []).map((h) => `<li>${esc(h)}</li>`).join('')}
        </ul>
      </div>

      <div class="feasibility-note">
        <strong>Cart Reservation Feasibility:</strong> ${esc(mp.cart_feasibility_note)}
      </div>
    </div>
  `;

  document.getElementById('btn-recalc-disclosure').onclick = () => {
    const p = Number(document.getElementById('sim-fee-price').value || 500);
    const s = Number(document.getElementById('sim-fee-ship').value || 35);
    const c = document.getElementById('sim-fee-cat').value;
    openFeeDisclosureDialog(mpId, p, s, c);
  };

  const confirmBtn = document.getElementById('btn-disclosure-confirm');
  confirmBtn.style.display = mp.enabled ? 'none' : 'inline-flex';
  document.getElementById('fee-disclosure-dialog').show();
}

function setBtnBusy(btn, busy, busyText) {
  if (!btn) return;
  if (busy) {
    if (btn.dataset.origHtml === undefined) btn.dataset.origHtml = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = `<span class="btn-inline-content"><span class="btn-spinner" aria-hidden="true"></span><span>${esc(busyText)}</span></span>`;
  } else {
    btn.disabled = false;
    if (btn.dataset.origHtml !== undefined) {
      btn.innerHTML = btn.dataset.origHtml;
      delete btn.dataset.origHtml;
    }
  }
}

function renderInventory() {
  const allItems = state.data.items;
  const folders = state.data.folders || [];
  const foldersById = Object.fromEntries(folders.map((f) => [f.id, f]));
  if (
    state.activeFolder !== 'all' &&
    state.activeFolder !== 'unfiled' &&
    !foldersById[state.activeFolder]
  ) {
    setActiveFolder('all');
  }
  const unfiledCount = allItems.filter((i) => !i.folder_id).length;
  const activeFolderObj = foldersById[state.activeFolder] || null;
  const mps = state.data.marketplaces;
  const mpById = Object.fromEntries(mps.map((m) => [m.id, m]));
  const enabledCount = mps.filter((m) => m.enabled).length;

  // Prune any stale IDs from selection set
  const validIds = new Set(allItems.map((i) => i.id));
  state.selectedItemIds = new Set([...state.selectedItemIds].filter((id) => validIds.has(id)));

  const getFilteredItems = () => {
    const query = (state.inventorySearch || '').trim().toLowerCase();
    return allItems.filter((it) => {
      if (state.activeFolder === 'unfiled' && it.folder_id) return false;
      if (state.activeFolder !== 'all' && state.activeFolder !== 'unfiled' && it.folder_id !== state.activeFolder) {
        return false;
      }
      if (!query) return true;
      const hay = `${it.title || ''} ${it.sku || ''} ${it.brand || ''} ${it.model || ''} ${it.category || ''} ${it.folder_name || ''}`.toLowerCase();
      return hay.includes(query);
    });
  };

  const isPrimaryChannel = (ch) => {
    const mpObj = mpById[ch.marketplace_id];
    return Boolean(ch.is_live_remote || mpObj?.auth?.authenticated || ch.marketplace_id === 'facebook_personal');
  };

  const buildItemsHtml = (items) => {
    if (allItems.length === 0) {
      return `<div class="m3-card"><div><strong>Nothing in this universe yet.</strong> Click <strong>Add Item</strong> or <strong>Import from Marketplace</strong> to start listing everywhere.</div></div>`;
    }
    if (items.length === 0) {
      if ((state.inventorySearch || '').trim()) {
        return `<div class="m3-card"><div><strong>No matching SKUs</strong> for &ldquo;${esc(state.inventorySearch)}&rdquo;${activeFolderObj ? ` in <strong>${esc(activeFolderObj.name)}</strong>` : ''}. Clear the search box or switch folders to view all ${allItems.length} item${allItems.length === 1 ? '' : 's'}.</div></div>`;
      }
      if (activeFolderObj) {
        return `<div class="m3-card"><div><strong>${esc(activeFolderObj.name)}</strong> has no items yet. Click <strong>Add Item</strong> to create one directly in this folder, or move items here using any item&rsquo;s folder menu or <strong>Move to Folder</strong> above.</div></div>`;
      }
      return `<div class="m3-card"><div><strong>No unfiled items.</strong> All ${allItems.length} item${allItems.length === 1 ? '' : 's'} are organized into folders.</div></div>`;
    }
    return items
      .map((item) => {
        const isSelected = state.selectedItemIds.has(item.id);
        const enabledChannels = item.channels.filter((c) => c.enabled);
        const baseChannels = enabledChannels.length ? enabledChannels : item.channels.slice(0, 4);
        const primaryChannels = baseChannels.filter(isPrimaryChannel);
        const secondaryChannels = baseChannels.filter((c) => !isPrimaryChannel(c));
        const shouldFilterSecondary =
          !state.inventoryShowAllChannels &&
          !state.expandedChannelCards.has(item.id) &&
          baseChannels.length > 3 &&
          primaryChannels.length > 0 &&
          secondaryChannels.length > 0;
        const visibleChannels = shouldFilterSecondary ? primaryChannels : baseChannels;

        const rowsHtml = visibleChannels
          .map((ch) => {
            const ruleText =
              ch.pricing_mode === 'match_base'
                ? 'Match Base'
                : ch.pricing_mode === 'fixed'
                ? `Fixed (${money(ch.custom_price)})`
                : `${ch.percent_of_ref}% of ${ch.ref_marketplace_id}`;
            const mpObj = mpById[ch.marketplace_id];
            const isPublishableApi = ['etsy', 'facebook', 'reverb', 'depop', 'ebay'].includes(ch.marketplace_id);
            const canPublish = ch.enabled && !ch.is_live_remote && !item.is_demo && isPublishableApi && !!mpObj?.auth?.authenticated;
            const canSyncLive = ch.enabled && ch.is_live_remote && !item.is_demo && isPublishableApi && !!mpObj?.auth?.authenticated;
            const canActivateEtsyDraft =
              ch.marketplace_id === 'etsy' &&
              ch.enabled &&
              ch.is_live_remote &&
              ch.status === 'draft' &&
              !item.is_demo &&
              !!mpObj?.auth?.authenticated;
            const canActivateEbayDraft =
              ch.marketplace_id === 'ebay' &&
              ch.enabled &&
              ch.is_live_remote &&
              ch.status === 'draft' &&
              !item.is_demo &&
              !!mpObj?.auth?.authenticated;
            const isDraftChannel = ['etsy', 'reverb', 'ebay'].includes(ch.marketplace_id);
            const statusBadge = !ch.enabled
              ? '<span class="badge badge-secondary">Disabled</span>'
              : ch.is_live_remote && ch.status === 'draft'
              ? `<span class="badge badge-primary">${ch.marketplace_id === 'ebay' ? 'API Draft (Not Live Yet)' : 'Draft on Channel'}</span>`
              : ch.is_live_remote
              ? `<span class="badge badge-success">${ch.marketplace_id === 'facebook' ? 'In Business Catalog' : 'Live on Channel'}</span>`
              : '<span class="badge badge-warning">Not Published (Local Draft)</span>';
            const matchedCatLine = ch.matched_category_name
              ? `<div style="font-size:11px;color:var(--md-sys-color-on-surface-variant);margin-top:3px;">${esc(ch.matched_category_name)}${ch.matched_category_confidence ? ` (${ch.matched_category_confidence}%)` : ''}</div>`
              : '';
            const extIdSub = ch.is_live_remote && ch.external_listing_id
              ? `<span class="mono" style="color:var(--md-sys-color-on-surface-variant);">#${esc(ch.external_listing_id)}</span>`
              : '';
            const activateEtsyBtn = canActivateEtsyDraft
              ? `<md-filled-tonal-button class="btn-activate-etsy-draft" data-item="${esc(item.id)}" title="Publish this Etsy draft live ($0.20 Etsy listing fee)" style="--md-filled-tonal-button-container-height:28px;">
                   <md-icon slot="icon">rocket_launch</md-icon>
                   Publish Draft
                 </md-filled-tonal-button>`
              : '';
            const activateEbayBtn = canActivateEbayDraft
              ? `<md-filled-tonal-button class="btn-activate-ebay-draft" data-item="${esc(item.id)}" title="Publish this eBay draft live (uses Business Policies Offer or Trading API fallback)" style="--md-filled-tonal-button-container-height:28px;">
                   <md-icon slot="icon">rocket_launch</md-icon>
                   Publish Draft
                 </md-filled-tonal-button>`
              : '';
            const syncLiveBtn = canSyncLive
              ? `<md-outlined-button class="btn-sync-channel" data-item="${esc(item.id)}" data-mp="${esc(ch.marketplace_id)}" title="Push attributes &amp; fuzzy-matched category to ${esc(ch.marketplace_name)}" style="--md-outlined-button-container-height:28px;">
                   <md-icon slot="icon">sync</md-icon>
                   Sync
                 </md-outlined-button>`
              : '';
            const linkLabel =
              ch.status === 'draft'
                ? 'View Draft'
                : ch.marketplace_id === 'facebook'
                ? 'Business Catalog'
                : 'Live Listing';
            const fbIsLive = Boolean(ch.is_live_remote && ch.listing_url);
            const fbPersonalControls =
              ch.marketplace_id === 'facebook_personal' && ch.enabled
                ? `<div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;">
                     ${
                       fbIsLive
                         ? `<a href="${esc(ch.listing_url)}" target="_blank" rel="noopener" class="listing-link">
                              Live Listing <span class="material-symbols-rounded" aria-hidden="true" style="font-size:15px;">open_in_new</span>
                            </a>`
                         : ''
                     }
                     <md-filled-tonal-button class="btn-copy-fb-personal" data-item="${esc(item.id)}" title="Open guided Facebook Marketplace (Personal) post helper with field-by-field copy, photo ZIP download, and Chrome extension auto-fill" style="--md-filled-tonal-button-container-height:28px;">
                       <md-icon slot="icon">storefront</md-icon>
                       ${fbIsLive ? 'Manage FB' : 'Post to FB'}
                     </md-filled-tonal-button>
                   </div>`
                : '';
            const linkCell =
              fbPersonalControls
                ? fbPersonalControls
                : ch.enabled && ch.is_live_remote
                ? `<div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;">
                     ${
                       ch.listing_url
                         ? `<a href="${esc(ch.listing_url)}" target="_blank" rel="noopener" class="listing-link">
                              ${linkLabel} <span class="material-symbols-rounded" aria-hidden="true" style="font-size:15px;">open_in_new</span>
                            </a>`
                         : `<span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);" title="eBay API Inventory Items do not appear in Seller Hub until published live">API Draft</span>`
                     }
                     ${activateEtsyBtn}
                     ${activateEbayBtn}
                     ${syncLiveBtn}
                   </div>`
                : canPublish
                ? `<md-outlined-button class="btn-publish-channel" data-item="${esc(item.id)}" data-mp="${esc(ch.marketplace_id)}" title="${isDraftChannel ? 'Create a free draft on channel (use Publish Draft to go live)' : 'Publish live to channel'}" style="--md-outlined-button-container-height:28px;">
                     <md-icon slot="icon">publish</md-icon>
                     ${isDraftChannel ? 'Create Draft' : 'Publish Live'}
                   </md-outlined-button>`
                : ch.enabled && item.is_demo
                ? '<span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">Demo — Push Blocked</span>'
                : ch.enabled && isPublishableApi && !mpObj?.auth?.authenticated
                ? '<span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">Connect on Channels</span>'
                : ch.enabled
                ? '<span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">CSV/JSON Export</span>'
                : '<span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">Not listed</span>';
            const syncMeta =
              ch.enabled && ch.is_live_remote
                ? isQaDebugMode()
                  ? `<div class="mono" style="color:var(--md-sys-color-on-surface-variant);" title="Synced attribute revision ${ch.synced_attribute_revision} • Paxos fencing token ${ch.last_fencing_token}">r${ch.synced_attribute_revision} &middot; t${ch.last_fencing_token}</div>`
                  : `<div style="font-size:11px;color:var(--md-sys-color-on-surface-variant);">Live synced</div>`
                : `<div style="font-size:11px;color:var(--md-sys-color-on-surface-variant);">Not synced</div>`;
            return `
              <tr>
                <td>
                  <div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;">
                    <strong>${esc(ch.marketplace_name)}</strong>
                    ${statusBadge}
                    ${extIdSub}
                  </div>
                  ${matchedCatLine}
                </td>
                <td>${linkCell}</td>
                <td class="num-col">
                  <strong>${money(ch.resolved_price)}</strong>
                  <div style="font-size:11px;color:var(--md-sys-color-on-surface-variant);">${esc(ruleText)}</div>
                </td>
                <td class="num-col">
                  ${money(ch.estimated_fees.total_fees)}
                  <div style="font-size:11px;color:var(--md-sys-color-on-surface-variant);">${ch.estimated_fees.effective_fee_pct}%</div>
                </td>
                <td class="num-col">
                  <div><strong>${ch.enabled && ch.is_live_remote ? `Qty ${ch.synced_quantity}` : '—'}</strong></div>
                  ${syncMeta}
                </td>
              </tr>
            `;
          })
          .join('');

        const expandFooterHtml =
          secondaryChannels.length > 0 && baseChannels.length > 3 && primaryChannels.length > 0 && !state.inventoryShowAllChannels
            ? `<div class="channel-expand-footer">
                 <button type="button" class="btn-expand-channels" data-item="${esc(item.id)}" aria-expanded="${state.expandedChannelCards.has(item.id) ? 'true' : 'false'}">
                   <span class="material-symbols-rounded" aria-hidden="true" style="font-size:16px;">${state.expandedChannelCards.has(item.id) ? 'expand_less' : 'expand_more'}</span>
                   ${
                     state.expandedChannelCards.has(item.id)
                       ? `Hide ${secondaryChannels.length} unconnected channel${secondaryChannels.length === 1 ? '' : 's'}`
                       : `Show ${secondaryChannels.length} unconnected channel${secondaryChannels.length === 1 ? '' : 's'} (${secondaryChannels.map((c) => c.marketplace_name).slice(0, 4).join(', ')}${secondaryChannels.length > 4 ? ', ...' : ''})`
                   }
                 </button>
               </div>`
            : '';

        const shipWarnHtml = (item.shipping_warnings || []).length
          ? `<div style="margin-top:8px;padding:7px 10px;border-radius:8px;background:var(--md-sys-color-warning-container);color:var(--md-sys-color-on-warning-container);font-size:12px;display:flex;align-items:flex-start;gap:6px;">
               <span class="material-symbols-rounded" aria-hidden="true" style="font-size:16px;margin-top:1px;">warning</span>
               <div><strong>Shipping Policy Alert:</strong> ${item.shipping_warnings.map((w) => esc(w)).join(' ')}</div>
             </div>`
          : '';

        const firstPhoto = (item.image_urls || []).find((u) => /^https:\/\//i.test(String(u || '')));
        const thumbHtml = firstPhoto
          ? `<img class="item-thumb" src="${esc(firstPhoto)}" alt="${esc(item.title)}" loading="lazy" onerror="this.style.display='none'" />`
          : '';

        const itemFolderOpts = [
          `<option value="" ${!item.folder_id ? 'selected' : ''}>Unfiled</option>`,
          ...folders.map(
            (f) => `<option value="${esc(f.id)}" ${item.folder_id === f.id ? 'selected' : ''}>${esc(f.name)}</option>`
          ),
        ].join('');
        const itemFolderIcon = item.folder_icon || 'folder_open';
        const itemFolderColor = item.folder_color || 'var(--md-sys-color-on-surface-variant)';

        return `
          <div class="item-card ${isSelected ? 'selected-item-card' : ''}">
            <div class="item-header">
              <div class="item-identity">
                ${thumbHtml}
                <div style="min-width:0;flex:1;">
                  <div class="sku-select-wrap">
                    <md-checkbox class="sku-select-cb" data-item-id="${esc(item.id)}" ${isSelected ? 'checked' : ''} aria-label="Select ${esc(item.sku)}"></md-checkbox>
                    <span class="item-title-text">${esc(item.title)}</span>
                  </div>
                  <div class="item-meta">
                    <span class="item-price-pill">${money(item.base_price)}</span>
                    <span class="item-folder-pill" title="Move ${esc(item.sku)} to another folder">
                      <span class="material-symbols-rounded" aria-hidden="true" style="font-size:14px;color:${esc(itemFolderColor)};">${esc(itemFolderIcon)}</span>
                      <select class="item-folder-select" data-item-id="${esc(item.id)}" aria-label="Folder for ${esc(item.sku)}">${itemFolderOpts}</select>
                    </span>
                    ${item.is_demo ? '<span class="badge badge-warning">TEST/DEMO &bull; Live Push Blocked</span>' : ''}
                    <span class="badge badge-secondary">${esc(item.category)}</span>
                    <span class="badge badge-secondary mono">${esc(item.sku)}</span>
                    <span class="badge badge-secondary">${esc(item.condition)}</span>
                    <span class="badge ${item.available_quantity > 0 ? 'badge-success' : 'badge-error'}">
                      Avail: ${item.available_quantity} / ${item.total_quantity}${item.reserved_quantity || item.sold_quantity ? ` (Held ${item.reserved_quantity}, Sold ${item.sold_quantity})` : ''}
                    </span>
                  </div>
                  <div class="item-specs-line">
                    ${esc(item.brand)} ${esc(item.model)}${item.year ? ` (${esc(item.year)})` : ''} &bull;
                    Origin: ${esc(item.origin_zip)} &bull;
                    Boxed: <strong>${item.boxed_dimensions?.weight_lbs ?? item.weight_lbs} lbs, ${item.boxed_dimensions?.length_in ?? item.length_in}x${item.boxed_dimensions?.width_in ?? item.width_in}x${item.boxed_dimensions?.height_in ?? item.height_in}"</strong> &bull;
                    Est. Ship: <strong>${money(item.shipping_preview.recommended.cost)}</strong> (${esc(item.shipping_preview.recommended.provider)})
                  </div>
                  ${shipWarnHtml}
                </div>
              </div>
              <div class="item-actions-bar">
                <md-filled-tonal-button class="btn-edit-item" data-item="${esc(item.id)}" style="--md-filled-tonal-button-container-height:32px;">
                  <md-icon slot="icon">edit</md-icon>
                  Edit
                </md-filled-tonal-button>
                <md-outlined-button class="btn-config-pricing" data-item="${esc(item.id)}" style="--md-outlined-button-container-height:32px;">
                  <md-icon slot="icon">price_change</md-icon>
                  Pricing
                </md-outlined-button>
                <md-filled-tonal-button class="btn-quick-sell" data-item="${esc(item.id)}" ${item.available_quantity < 1 ? 'disabled' : ''} style="--md-filled-tonal-button-container-height:32px;">
                  <md-icon slot="icon">shopping_bag</md-icon>
                  Sell
                </md-filled-tonal-button>
                ${
                  isQaDebugMode()
                    ? `<md-text-button class="btn-sim-ext-edit" data-item="${esc(item.id)}" title="QA/Debug Mode: Simulate External Marketplace Edit" style="--md-text-button-container-height:32px;">
                         <md-icon slot="icon">cloud_sync</md-icon>
                         Sim Edit (QA)
                       </md-text-button>`
                    : ''
                }
                <md-icon-button class="btn-delete-sku danger-icon-btn" data-sku="${esc(item.sku)}" aria-label="Delete SKU ${esc(item.sku)}" title="Delete SKU ${esc(item.sku)}">
                  <md-icon>delete</md-icon>
                </md-icon-button>
              </div>
            </div>

            <div class="channel-table-wrap">
              <table class="m3-table">
                <thead>
                  <tr>
                    <th>Channel &amp; Status</th>
                    <th>Listing &amp; Actions</th>
                    <th class="num-col">Price</th>
                    <th class="num-col">Est. Fees</th>
                    <th class="num-col">Stock &amp; Sync</th>
                  </tr>
                </thead>
                <tbody>${rowsHtml}</tbody>
              </table>
              ${expandFooterHtml}
            </div>
          </div>
        `;
      })
      .join('');
  };

  const items = getFilteredItems();
  const visibleIds = items.map((i) => i.id);
  const selectedCount = state.selectedItemIds.size;
  const allVisibleSelected = visibleIds.length > 0 && visibleIds.every((id) => state.selectedItemIds.has(id));

  const categories = [...new Set(allItems.map((i) => i.category))];
  const catOptions = categories.length
    ? categories.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join('')
    : '<option value="">No categories</option>';
  const authPublishMps = mps.filter(
    (m) => m.enabled && m.auth?.authenticated && ['etsy', 'facebook', 'reverb', 'depop', 'ebay'].includes(m.id)
  );
  const nonDemoSelectedIds = [...state.selectedItemIds].filter((id) => {
    const it = allItems.find((x) => x.id === id);
    return it && !it.is_demo;
  });
  const etsyAuthed = !!mps.find((m) => m.id === 'etsy' && m.enabled && m.auth?.authenticated);
  const selectedEtsyDraftIds = nonDemoSelectedIds.filter((id) => {
    const it = allItems.find((x) => x.id === id);
    return (it?.channels || []).some(
      (ch) => ch.marketplace_id === 'etsy' && ch.enabled && ch.is_live_remote && ch.status === 'draft'
    );
  });
  const ebayAuthed = !!mps.find((m) => m.id === 'ebay' && m.enabled && m.auth?.authenticated);
  const selectedEbayDraftIds = nonDemoSelectedIds.filter((id) => {
    const it = allItems.find((x) => x.id === id);
    return (it?.channels || []).some(
      (ch) => ch.marketplace_id === 'ebay' && ch.enabled && ch.is_live_remote && ch.status === 'draft'
    );
  });

  const bannerHtml = state.inventoryBanner
    ? `<div id="inventory-action-banner" class="inv-action-banner ${state.inventoryBanner.kind === 'err' ? 'banner-err' : 'banner-ok'}" role="status">
         <div class="inv-action-banner-hdr">
           <span>${esc(state.inventoryBanner.title)}</span>
           <button type="button" id="btn-close-inv-banner" class="inv-action-banner-close" aria-label="Dismiss status summary">&times;</button>
         </div>
         ${
           (state.inventoryBanner.entries || []).length
             ? `<ul class="inv-action-banner-list">${state.inventoryBanner.entries
                 .map(
                   (e) =>
                     `<li>${e.warn ? '&#9888;' : e.ok ? '&#10003;' : '&#10007;'} ${esc(e.text)}${
                       e.url
                         ? ` &mdash; <a href="${esc(e.url)}" target="_blank" rel="noopener" class="listing-link">${esc(e.linkLabel || 'Open Live Listing')} &nearr;</a>`
                         : ''
                     }</li>`
                 )
                 .join('')}</ul>`
             : ''
         }
       </div>`
    : '';

  const folderPillsHtml = `
    <div id="inv-folder-strip" class="folder-strip" role="tablist" aria-label="Inventory Folders">
      <div class="folder-pill-wrap ${state.activeFolder === 'all' ? 'active' : ''}">
        <button type="button" class="folder-pill-btn" data-folder="all" role="tab" aria-selected="${state.activeFolder === 'all' ? 'true' : 'false'}">
          <span class="material-symbols-rounded" aria-hidden="true" style="font-size:17px;">apps</span>
          <span>All Items</span>
          <span class="folder-count-badge">${allItems.length}</span>
        </button>
      </div>
      ${folders
        .map((f) => {
          const isAct = state.activeFolder === f.id;
          return `
            <div class="folder-pill-wrap ${isAct ? 'active' : ''}" data-folder-wrap="${esc(f.id)}">
              <button type="button" class="folder-pill-btn" data-folder="${esc(f.id)}" role="tab" aria-selected="${isAct ? 'true' : 'false'}">
                <span class="material-symbols-rounded" aria-hidden="true" style="font-size:17px;color:${esc(f.color || '#0f766e')};">${esc(f.icon || 'folder')}</span>
                <span>${esc(f.name)}</span>
                <span class="folder-count-badge">${Number(f.item_count || 0)}</span>
              </button>
              <span class="folder-pill-actions">
                <button type="button" class="folder-pill-icon-btn btn-edit-folder" data-folder-id="${esc(f.id)}" title="Rename or restyle folder ${esc(f.name)}" aria-label="Edit folder ${esc(f.name)}">
                  <span class="material-symbols-rounded" aria-hidden="true" style="font-size:14px;">edit</span>
                </button>
                <button type="button" class="folder-pill-icon-btn danger btn-delete-folder" data-folder-id="${esc(f.id)}" title="Delete folder ${esc(f.name)} (items move to Unfiled)" aria-label="Delete folder ${esc(f.name)}">
                  <span class="material-symbols-rounded" aria-hidden="true" style="font-size:14px;">close</span>
                </button>
              </span>
            </div>
          `;
        })
        .join('')}
      ${
        unfiledCount > 0 || state.activeFolder === 'unfiled'
          ? `<div class="folder-pill-wrap ${state.activeFolder === 'unfiled' ? 'active' : ''}">
               <button type="button" class="folder-pill-btn" data-folder="unfiled" role="tab" aria-selected="${state.activeFolder === 'unfiled' ? 'true' : 'false'}">
                 <span class="material-symbols-rounded" aria-hidden="true" style="font-size:17px;">folder_off</span>
                 <span>Unfiled</span>
                 <span class="folder-count-badge">${unfiledCount}</span>
               </button>
             </div>`
          : ''
      }
      <button type="button" id="btn-new-folder" class="folder-new-btn">
        <span class="material-symbols-rounded" aria-hidden="true" style="font-size:16px;">create_new_folder</span>
        <span>New Folder</span>
      </button>
    </div>
  `;

  const bulkMoveOptions = [
    ...folders.map((f) => `<option value="${esc(f.id)}">${esc(f.name)}</option>`),
    '<option value="">Unfiled</option>',
  ].join('');

  const etsyDraftBtnTag = selectedEtsyDraftIds.length ? 'md-filled-button' : 'md-outlined-button';
  const ebayDraftBtnTag = selectedEbayDraftIds.length ? 'md-filled-button' : 'md-outlined-button';

  document.getElementById('panel-inventory').innerHTML = `
    <div class="section-header">
      <div>
        <h2>Catalog &amp; Multi-Channel Sync (${items.length}${state.activeFolder !== 'all' ? ` of ${allItems.length}` : ''} SKU${items.length === 1 ? '' : 's'} &bull; ${enabledCount} Channels Enabled)</h2>
        <div class="section-sub">Organize inventory into folders; connected &amp; active channels are shown first and attribute edits propagate automatically.</div>
      </div>
      <div class="btn-row">
        <md-filled-tonal-button id="btn-open-import" style="--md-filled-tonal-button-container-height:34px;">
          <md-icon slot="icon">cloud_download</md-icon>
          Import from Marketplace
        </md-filled-tonal-button>
      </div>
    </div>

    ${folderPillsHtml}

    <div class="inv-command-deck">
      <div class="inv-cmd-row">
        <div class="inv-cmd-group">
          <md-outlined-button id="btn-select-all" ${visibleIds.length ? '' : 'disabled'} aria-label="${allVisibleSelected ? 'Deselect all visible SKUs' : 'Select all visible SKUs'}" style="--md-outlined-button-container-height:32px;">
            <md-icon slot="icon">${allVisibleSelected ? 'deselect' : 'select_all'}</md-icon>
            ${allVisibleSelected ? 'Deselect All' : 'Select All'}
          </md-outlined-button>
          <span class="badge ${selectedCount ? 'badge-primary' : 'badge-secondary'}" id="selected-count-badge">
            ${selectedCount} SKU${selectedCount === 1 ? '' : 's'} selected
          </span>
          <md-filled-tonal-button id="btn-bulk-edit" ${selectedCount ? '' : 'disabled'} aria-label="Bulk edit ${selectedCount} selected SKUs" style="--md-filled-tonal-button-container-height:32px;">
            <md-icon slot="icon">edit_note</md-icon>
            Bulk Edit (${selectedCount})
          </md-filled-tonal-button>
          <select id="bulk-move-folder-select" aria-label="Destination folder for selected SKUs" class="inline-input" style="width:auto;min-width:135px;padding:6px 9px;font-size:12.5px;" ${selectedCount ? '' : 'disabled'}>
            ${bulkMoveOptions}
          </select>
          <md-outlined-button id="btn-bulk-move-folder" ${selectedCount ? '' : 'disabled'} aria-label="Move ${selectedCount} selected SKUs to folder" style="--md-outlined-button-container-height:32px;">
            <md-icon slot="icon">drive_file_move</md-icon>
            Move (${selectedCount})
          </md-outlined-button>
          <md-outlined-button id="btn-bulk-delete" class="danger-outlined-btn" ${selectedCount ? '' : 'disabled'} aria-label="Bulk delete ${selectedCount} selected SKUs" style="--md-outlined-button-container-height:32px;">
            <md-icon slot="icon">delete_sweep</md-icon>
            Bulk Delete (${selectedCount})
          </md-outlined-button>
        </div>
        <div class="inv-cmd-group">
          <input type="search" id="inv-search-input" class="inv-search-input" placeholder="Filter by title, SKU, brand... (/)" value="${esc(state.inventorySearch)}" aria-label="Filter inventory by title, SKU, or brand" />
          ${
            enabledCount > 3
              ? `<button type="button" id="btn-toggle-all-channels" class="inv-toggle-chip ${!state.inventoryShowAllChannels ? 'active' : ''}" aria-pressed="${!state.inventoryShowAllChannels ? 'true' : 'false'}" title="Toggle between connected/active channels only vs all enabled channels">
                   <span class="material-symbols-rounded" aria-hidden="true" style="font-size:15px;">filter_list</span>
                   ${state.inventoryShowAllChannels ? `All Channels (${enabledCount})` : 'Connected & Active Only'}
                 </button>`
              : ''
          }
        </div>
      </div>

      ${
        authPublishMps.length
          ? `<div class="inv-cmd-row">
               <div class="inv-cmd-group">
                 <span class="inv-cmd-label"><span class="material-symbols-rounded" aria-hidden="true" style="font-size:16px;">publish</span> Publish</span>
                 <select id="publish-channel-select" aria-label="Target marketplace to publish" class="inline-input" style="width:auto;min-width:155px;padding:6px 10px;font-size:12.5px;">
                   ${authPublishMps.map((m) => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join('')}
                 </select>
                 <label style="display:inline-flex;align-items:center;gap:5px;font-size:12px;color:var(--md-sys-color-on-surface-variant);cursor:pointer;" title="Activate immediately on bulk publish instead of creating free Etsy/Reverb/eBay drafts">
                   <input type="checkbox" id="publish-activate-cb" ${state.bulkPublishActivate ? 'checked' : ''} />
                   Live now
                 </label>
                 <md-filled-tonal-button id="btn-bulk-publish" ${nonDemoSelectedIds.length ? '' : 'disabled'} style="--md-filled-tonal-button-container-height:32px;">
                   <md-icon slot="icon">rocket_launch</md-icon>
                   Publish (${nonDemoSelectedIds.length})
                 </md-filled-tonal-button>
                 ${etsyAuthed ? `<${etsyDraftBtnTag} id="btn-bulk-activate-etsy-drafts" ${selectedEtsyDraftIds.length ? '' : 'disabled'} title="Publish selected unpublished Etsy drafts live ($0.20 Etsy listing fee each)" style="--md-filled-button-container-height:32px;--md-outlined-button-container-height:32px;">
                   <md-icon slot="icon">publish</md-icon>
                   Publish Etsy Drafts (${selectedEtsyDraftIds.length})
                 </${etsyDraftBtnTag}>` : ''}
                 ${ebayAuthed ? `<${ebayDraftBtnTag} id="btn-bulk-activate-ebay-drafts" ${selectedEbayDraftIds.length ? '' : 'disabled'} title="Publish selected unpublished eBay drafts live" style="--md-filled-button-container-height:32px;--md-outlined-button-container-height:32px;">
                   <md-icon slot="icon">publish</md-icon>
                   Publish eBay Drafts (${selectedEbayDraftIds.length})
                 </${ebayDraftBtnTag}>` : ''}
               </div>
             </div>`
          : ''
      }

      <div class="inv-cmd-row">
        <div class="inv-cmd-group">
          <span class="inv-cmd-label"><span class="material-symbols-rounded" aria-hidden="true" style="font-size:16px;">ios_share</span> Export</span>
          ${(() => {
            const exportChannels = state.data.export_channels || [
              { id: 'sweetwater', label: 'Sweetwater Gear Exchange (CSV Uploader)', csv_enabled: true, json_enabled: false, upload_disabled_reason: '', json_disabled_reason: EXPORT_JSON_UNSUPPORTED_REASONS.sweetwater || '' },
              { id: 'whatnot', label: 'Whatnot Seller Hub (CSV Uploader)', csv_enabled: true, json_enabled: false, upload_disabled_reason: '', json_disabled_reason: EXPORT_JSON_UNSUPPORTED_REASONS.whatnot || '' },
              { id: 'poshmark', label: 'Poshmark Bulk Upload (CSV Template)', csv_enabled: true, json_enabled: false, upload_disabled_reason: '', json_disabled_reason: EXPORT_JSON_UNSUPPORTED_REASONS.poshmark || '' },
              { id: 'generic', label: 'Generic Inventory Backup (CSV / JSON)', csv_enabled: true, json_enabled: true, upload_disabled_reason: '', json_disabled_reason: '' },
            ];
            if (!exportChannels.some((c) => c.id === state.exportChannel)) {
              state.exportChannel = exportChannels[0]?.id || 'sweetwater';
            }
            const curMeta = exportChannels.find((c) => c.id === state.exportChannel) || exportChannels[0];
            const csvReason = curMeta?.csv_enabled ? '' : (curMeta?.upload_disabled_reason || 'This marketplace has no bulk CSV uploader.');
            const jsonReason = curMeta?.json_enabled ? '' : (curMeta?.json_disabled_reason || curMeta?.upload_disabled_reason || EXPORT_JSON_UNSUPPORTED_REASONS[state.exportChannel] || 'JSON export is not supported for this marketplace.');
            const supportedOpts = exportChannels.filter((c) => c.csv_enabled || c.json_enabled);
            const disabledOpts = exportChannels.filter((c) => !c.csv_enabled && !c.json_enabled);
            return `
              <select id="export-channel-select" aria-label="Marketplace export format" class="inline-input" style="width:auto;min-width:235px;padding:6px 10px;font-size:12.5px;" ${allItems.length ? '' : 'disabled'}>
                <optgroup label="Supported Uploaders &amp; Backup">
                  ${supportedOpts.map((c) => `<option value="${esc(c.id)}" ${state.exportChannel === c.id ? 'selected' : ''}>${esc(c.label)}</option>`).join('')}
                </optgroup>
                ${disabledOpts.length ? `
                <optgroup label="No Bulk Uploader (Export Disabled)">
                  ${disabledOpts.map((c) => `<option value="${esc(c.id)}" ${state.exportChannel === c.id ? 'selected' : ''}>${esc(c.label)} (No Bulk Uploader)</option>`).join('')}
                </optgroup>` : ''}
              </select>
              <span id="export-csv-btn-wrap" class="tooltip-wrap" title="${esc(csvReason)}" data-tooltip="${esc(csvReason)}">
                <md-outlined-button id="btn-export-channel-csv" ${(!allItems.length || !curMeta?.csv_enabled) ? 'disabled' : ''} title="${esc(csvReason)}" style="--md-outlined-button-container-height:32px;">
                  <md-icon slot="icon">table_view</md-icon>
                  ${selectedCount ? `Export CSV (${selectedCount})` : 'Export All CSV'}
                </md-outlined-button>
              </span>
              <span id="export-json-btn-wrap" class="tooltip-wrap" title="${esc(jsonReason)}" data-tooltip="${esc(jsonReason)}">
                <md-outlined-button id="btn-export-channel-json" ${(!allItems.length || !curMeta?.json_enabled) ? 'disabled' : ''} title="${esc(jsonReason)}" style="--md-outlined-button-container-height:32px;">
                  <md-icon slot="icon">data_object</md-icon>
                  ${selectedCount ? `Export JSON (${selectedCount})` : 'Export All JSON'}
                </md-outlined-button>
              </span>
            `;
          })()}
        </div>
        ${
          mpById.facebook_personal?.enabled
            ? `<div class="inv-cmd-group">
                 <md-filled-tonal-button id="btn-open-fb-sync" title="Bulk sync live facebook.com/marketplace/item/... URLs from the Chrome extension or pasted links" style="--md-filled-tonal-button-container-height:32px;">
                   <md-icon slot="icon">add_link</md-icon>
                   Sync FB Links
                 </md-filled-tonal-button>
               </div>`
            : ''
        }
      </div>
    </div>

    ${bannerHtml}

    ${enabledCount === 0 ? `<div class="m3-card" style="margin-bottom:14px;border-color:rgba(245, 158, 11, 0.45);background:var(--md-sys-color-warning-container);color:var(--md-sys-color-on-warning-container);">
      <div><strong>No marketplaces enabled yet.</strong> Visit the <strong>Channels</strong> tab to review full fees and toggle on Reverb, Sweetwater, eBay, Etsy, or others.</div>
    </div>` : ''}

    <div id="inv-items-container">${buildItemsHtml(items)}</div>

    <div class="danger-zone-bar">
      <div class="danger-zone-title">
        <span class="material-symbols-rounded" aria-hidden="true" style="font-size:18px;">dangerous</span>
        Danger Zone &mdash; Bulk Destructive Actions
      </div>
      <div class="btn-row">
        <select id="del-cat-select" aria-label="Category to delete" class="inline-input" style="width:auto;min-width:170px;padding:6px 10px;font-size:12.5px;" ${categories.length ? '' : 'disabled'}>
          ${catOptions}
        </select>
        <md-outlined-button id="btn-delete-category" class="danger-outlined-btn" ${categories.length ? '' : 'disabled'} style="--md-outlined-button-container-height:32px;">
          <md-icon slot="icon">folder_delete</md-icon>
          Delete Category
        </md-outlined-button>
        <md-filled-button id="btn-delete-all" class="danger-filled-btn" ${allItems.length ? '' : 'disabled'} style="--md-filled-button-container-height:32px;">
          <md-icon slot="icon">delete_forever</md-icon>
          DELETE ALL INVENTORY
        </md-filled-button>
      </div>
    </div>
  `;

  const wireItemCardEvents = (root) => {
    if (!root) return;
    root.querySelectorAll('.btn-expand-channels').forEach((btn) => {
      btn.addEventListener('click', () => {
        const iid = btn.dataset.item;
        if (state.expandedChannelCards.has(iid)) state.expandedChannelCards.delete(iid);
        else state.expandedChannelCards.add(iid);
        renderInventory();
      });
    });

    root.querySelectorAll('.btn-activate-etsy-draft').forEach((btn) =>
      btn.addEventListener('click', async () => {
        const itemId = btn.dataset.item;
        setBtnBusy(btn, true, 'Publishing...');
        showSnackbar('Publishing Etsy draft live...');
        try {
          const res = await api(`/api/items/${encodeURIComponent(itemId)}/activate/etsy`, {
            method: 'POST',
            body: JSON.stringify({}),
          });
          const r = res.result || {};
          state.inventoryBanner = {
            kind: 'ok',
            title: `Published Etsy draft live (${r.sku || itemId})`,
            entries: [{ ok: true, text: `Etsy Listing #${r.external_listing_id}`, url: r.listing_url || '' }],
          };
          state.data = res.state;
          renderAll();
          if (r.already_active) {
            showSnackbar(`Etsy listing ${r.external_listing_id} is already live.`);
          } else {
            showSnackbar(`Published Etsy draft live (ID: ${r.external_listing_id})!`, false, 8000);
          }
        } catch (err) {
          setBtnBusy(btn, false);
          const msg = formatApiError(err.message);
          state.inventoryBanner = { kind: 'err', title: 'Etsy Draft Publish Failed', entries: [{ ok: false, text: msg }] };
          renderInventory();
          showSnackbar(msg, true);
        }
      })
    );

    root.querySelectorAll('.btn-activate-ebay-draft').forEach((btn) =>
      btn.addEventListener('click', async () => {
        const itemId = btn.dataset.item;
        setBtnBusy(btn, true, 'Publishing...');
        showSnackbar('Publishing eBay draft live...');
        try {
          const res = await api(`/api/items/${encodeURIComponent(itemId)}/activate/ebay`, {
            method: 'POST',
            body: JSON.stringify({}),
          });
          const r = res.result || {};
          state.inventoryBanner = {
            kind: 'ok',
            title: `Published eBay draft live (${r.sku || itemId})`,
            entries: [{ ok: true, text: `eBay Item #${r.external_listing_id}`, url: r.listing_url || '' }],
          };
          state.data = res.state;
          renderAll();
          if (r.already_active) {
            showSnackbar(`eBay listing ${r.external_listing_id} is already live.`);
          } else {
            const catText = formatCategoryBadgeText(r.matched_category);
            const catPart = catText ? ` • Category: ${catText}` : '';
            const warnPart = (r.policy_warnings || []).length ? ` • Shipping alert: ${r.policy_warnings.join(' ')}` : '';
            showSnackbar(
              `Published eBay draft live (Item ID: ${r.external_listing_id})${catPart}${warnPart}!`,
              (r.policy_warnings || []).length > 0,
              8000
            );
          }
        } catch (err) {
          setBtnBusy(btn, false);
          const msg = formatApiError(err.message);
          state.inventoryBanner = { kind: 'err', title: 'eBay Draft Publish Failed', entries: [{ ok: false, text: msg }] };
          renderInventory();
          showSnackbar(msg, true);
        }
      })
    );

    root.querySelectorAll('.btn-copy-fb-personal').forEach((btn) =>
      btn.addEventListener('click', () => {
        openFacebookPersonalModal(btn.dataset.item);
      })
    );

    root.querySelectorAll('.btn-publish-channel').forEach((btn) =>
      btn.addEventListener('click', async () => {
        const itemId = btn.dataset.item;
        const mpId = btn.dataset.mp;
        // Row-level buttons labeled "Create Draft" strictly create a draft; live activation uses the explicit "Publish Draft" button.
        const isDraftChannel = ['etsy', 'reverb', 'ebay'].includes(mpId);
        const activate = !isDraftChannel;
        setBtnBusy(btn, true, isDraftChannel ? 'Creating Draft...' : 'Publishing...');
        showSnackbar(`${isDraftChannel ? 'Creating draft on' : 'Publishing to'} ${mpId}...`);
        try {
          const res = await api(`/api/items/${encodeURIComponent(itemId)}/publish/${encodeURIComponent(mpId)}`, {
            method: 'POST',
            body: JSON.stringify({ activate }),
          });
          const r = res.result || {};
          state.inventoryBanner = {
            kind: 'ok',
            title: `${isDraftChannel ? 'Created draft on' : 'Published to'} ${mpId} (${r.sku || itemId})`,
            entries: [
              {
                ok: true,
                text: `${mpId} (${r.status || 'live'}, ID ${r.external_listing_id}, ${r.uploaded_photos || 0} photos)`,
                url: r.listing_url || '',
              },
            ],
          };
          state.data = res.state;
          renderAll();
          if (r.already_live) {
            showSnackbar(`Already listed on ${mpId} (ID: ${r.external_listing_id}).`);
          } else {
            const catText = formatCategoryBadgeText(r.matched_category);
            const catPart = catText ? ` • Category matched: ${catText}` : '';
            showSnackbar(
              `Published to ${mpId} (${r.status || 'live'}, ID: ${r.external_listing_id}, ${r.uploaded_photos || 0} photos)${catPart}`,
              false,
              8000
            );
          }
        } catch (err) {
          setBtnBusy(btn, false);
          const msg = formatApiError(err.message);
          state.inventoryBanner = { kind: 'err', title: `Publish to ${mpId} Failed`, entries: [{ ok: false, text: msg }] };
          renderInventory();
          showSnackbar(msg, true);
        }
      })
    );

    root.querySelectorAll('.btn-sync-channel').forEach((btn) =>
      btn.addEventListener('click', async () => {
        const itemId = btn.dataset.item;
        const mpId = btn.dataset.mp;
        setBtnBusy(btn, true, 'Syncing...');
        showSnackbar(`Syncing attributes & category to ${mpId}...`);
        try {
          const res = await api(`/api/items/${encodeURIComponent(itemId)}/sync-live/${encodeURIComponent(mpId)}`, {
            method: 'POST',
            body: JSON.stringify({}),
          });
          const ls = res.live_sync || {};
          const syncedRow = (ls.synced || [])[0];
          if (ls.error_count > 0) {
            const msg = formatApiError(ls.errors[0]?.error || 'Unknown error');
            state.inventoryBanner = { kind: 'err', title: `Sync to ${mpId} Failed`, entries: [{ ok: false, text: msg }] };
            state.data = res.state;
            renderAll();
            showSnackbar(`Sync to ${mpId} failed: ${msg}`, true);
          } else {
            if (syncedRow) {
              state.inventoryBanner = {
                kind: 'ok',
                title: `Synced to ${mpId}`,
                entries: [
                  {
                    ok: true,
                    text: `Updated listing #${syncedRow.external_listing_id}${
                      syncedRow.matched_category ? ` • ${formatCategoryBadgeText(syncedRow.matched_category)}` : ''
                    }`,
                  },
                ],
              };
            }
            state.data = res.state;
            renderAll();
            if (syncedRow) {
              const catText = formatCategoryBadgeText(syncedRow.matched_category);
              showSnackbar(
                `Synced to ${mpId} (ID: ${syncedRow.external_listing_id})${catText ? ` • Category matched: ${catText}` : ''}`,
                false,
                8000
              );
            } else {
              showSnackbar(`No remote changes pushed for ${mpId}.`);
            }
          }
        } catch (err) {
          setBtnBusy(btn, false);
          const msg = formatApiError(err.message);
          state.inventoryBanner = { kind: 'err', title: `Sync to ${mpId} Failed`, entries: [{ ok: false, text: msg }] };
          renderInventory();
          showSnackbar(msg, true);
        }
      })
    );

    root.querySelectorAll('.sku-select-cb').forEach((cb) => {
      cb.addEventListener('change', (e) => {
        const id = e.target.dataset.itemId;
        if (e.target.checked) state.selectedItemIds.add(id);
        else state.selectedItemIds.delete(id);
        renderInventory();
      });
    });

    root.querySelectorAll('.btn-edit-item').forEach((b) =>
      b.addEventListener('click', () => openItemDialog(b.dataset.item))
    );
    root.querySelectorAll('.btn-config-pricing').forEach((b) =>
      b.addEventListener('click', () => openPricingDialog(b.dataset.item))
    );
    root.querySelectorAll('.btn-sim-ext-edit').forEach((b) =>
      b.addEventListener('click', () => openExtEditDialog(b.dataset.item))
    );
    root.querySelectorAll('.btn-quick-sell').forEach((b) =>
      b.addEventListener('click', () => openCheckoutDialog(b.dataset.item, null))
    );
    root.querySelectorAll('.btn-delete-sku').forEach((b) =>
      b.addEventListener('click', () => openSkuDeleteDialog(b.dataset.sku))
    );
    root.querySelectorAll('.item-folder-select').forEach((sel) => {
      sel.addEventListener('change', async () => {
        const itemId = sel.dataset.itemId;
        const folderId = sel.value || null;
        sel.disabled = true;
        try {
          const res = await api('/api/inventory/move-folder', {
            method: 'POST',
            body: JSON.stringify({ item_ids: [itemId], folder_id: folderId }),
          });
          state.data = res.state;
          renderInventory();
          showSnackbar(`Moved item to "${res.folder_name}".`);
        } catch (err) {
          sel.disabled = false;
          showSnackbar(err.message, true);
        }
      });
    });
  };

  wireItemCardEvents(document.getElementById('inv-items-container'));

  document.querySelectorAll('#inv-folder-strip .folder-pill-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      setActiveFolder(btn.dataset.folder);
      renderInventory();
    });
  });

  document.querySelectorAll('#inv-folder-strip .btn-edit-folder').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      openFolderDialog(btn.dataset.folderId);
    });
  });

  document.querySelectorAll('#inv-folder-strip .btn-delete-folder').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      openFolderDeleteDialog(btn.dataset.folderId);
    });
  });

  document.getElementById('btn-new-folder')?.addEventListener('click', () => {
    openFolderDialog(null);
  });

  document.getElementById('btn-bulk-move-folder')?.addEventListener('click', async () => {
    const ids = [...state.selectedItemIds];
    if (!ids.length) return;
    const targetFolderId = document.getElementById('bulk-move-folder-select')?.value || null;
    const moveBtn = document.getElementById('btn-bulk-move-folder');
    setBtnBusy(moveBtn, true, 'Moving...');
    try {
      const res = await api('/api/inventory/move-folder', {
        method: 'POST',
        body: JSON.stringify({ item_ids: ids, folder_id: targetFolderId }),
      });
      state.selectedItemIds.clear();
      state.data = res.state;
      renderInventory();
      showSnackbar(`Moved ${res.moved_count} SKU(s) to "${res.folder_name}".`);
    } catch (err) {
      setBtnBusy(moveBtn, false);
      showSnackbar(err.message, true);
    }
  });

  document.getElementById('btn-close-inv-banner')?.addEventListener('click', () => {
    state.inventoryBanner = null;
    renderInventory();
  });

  // Incremental search: only re-renders #inv-items-container and updates #btn-select-all without tearing down focus/IME
  const searchInput = document.getElementById('inv-search-input');
  if (searchInput) {
    searchInput.addEventListener('input', (e) => {
      state.inventorySearch = e.target.value;
      const filtered = getFilteredItems();
      const container = document.getElementById('inv-items-container');
      if (container) {
        container.innerHTML = buildItemsHtml(filtered);
        wireItemCardEvents(container);
      }
      const selAllBtn = document.getElementById('btn-select-all');
      if (selAllBtn) {
        const visIds = filtered.map((i) => i.id);
        const allVis = visIds.length > 0 && visIds.every((id) => state.selectedItemIds.has(id));
        selAllBtn.disabled = visIds.length === 0;
        selAllBtn.innerHTML = `<md-icon slot="icon">${allVis ? 'deselect' : 'select_all'}</md-icon>${allVis ? 'Deselect All' : 'Select All'}`;
      }
    });
  }

  document.getElementById('publish-activate-cb')?.addEventListener('change', (e) => {
    state.bulkPublishActivate = !!e.target.checked;
  });

  document.getElementById('btn-toggle-all-channels')?.addEventListener('click', () => {
    state.inventoryShowAllChannels = !state.inventoryShowAllChannels;
    renderInventory();
  });

  const exportSelect = document.getElementById('export-channel-select');
  const exportCsvBtn = document.getElementById('btn-export-channel-csv');
  const exportCsvWrap = document.getElementById('export-csv-btn-wrap');
  const exportJsonBtn = document.getElementById('btn-export-channel-json');
  const exportJsonWrap = document.getElementById('export-json-btn-wrap');
  const syncExportButtonState = () => {
    const mpId = exportSelect?.value || 'sweetwater';
    state.exportChannel = mpId;
    const meta = getExportChannelMeta(mpId);
    const csvEnabled = meta ? Boolean(meta.csv_enabled) : true;
    const jsonEnabled = meta ? Boolean(meta.json_enabled) : !EXPORT_JSON_UNSUPPORTED_REASONS[mpId];
    const csvReason = csvEnabled ? '' : (meta?.upload_disabled_reason || 'This marketplace has no bulk CSV uploader.');
    const jsonReason = jsonEnabled
      ? ''
      : (meta?.json_disabled_reason || meta?.upload_disabled_reason || EXPORT_JSON_UNSUPPORTED_REASONS[mpId] || 'JSON export is not supported for this marketplace.');
    if (exportCsvBtn) {
      exportCsvBtn.disabled = !allItems.length || !csvEnabled;
      exportCsvBtn.title = csvReason;
    }
    if (exportCsvWrap) {
      exportCsvWrap.title = csvReason;
      exportCsvWrap.dataset.tooltip = csvReason;
    }
    if (exportJsonBtn) {
      exportJsonBtn.disabled = !allItems.length || !jsonEnabled;
      exportJsonBtn.title = jsonReason;
    }
    if (exportJsonWrap) {
      exportJsonWrap.title = jsonReason;
      exportJsonWrap.dataset.tooltip = jsonReason;
    }
  };
  exportSelect?.addEventListener('change', syncExportButtonState);
  syncExportButtonState();

  document.getElementById('btn-export-channel-csv')?.addEventListener('click', () => {
    const mpId = document.getElementById('export-channel-select').value;
    const meta = getExportChannelMeta(mpId);
    if (meta && !meta.csv_enabled) {
      showSnackbar(meta.upload_disabled_reason || 'CSV export disabled for this channel.', true);
      return;
    }
    exportMarketplaceListings(mpId, 'csv');
  });
  document.getElementById('btn-export-channel-json')?.addEventListener('click', () => {
    const mpId = document.getElementById('export-channel-select').value;
    const meta = getExportChannelMeta(mpId);
    if ((meta && !meta.json_enabled) || (!meta && EXPORT_JSON_UNSUPPORTED_REASONS[mpId])) {
      showSnackbar(meta?.json_disabled_reason || meta?.upload_disabled_reason || EXPORT_JSON_UNSUPPORTED_REASONS[mpId] || 'JSON export disabled for this channel.', true);
      return;
    }
    exportMarketplaceListings(mpId, 'json');
  });
  document.getElementById('btn-open-fb-sync')?.addEventListener('click', openFacebookSyncLinksModal);

  const bulkPubBtn = document.getElementById('btn-bulk-publish');
  if (bulkPubBtn) {
    bulkPubBtn.addEventListener('click', async () => {
      const mpId = document.getElementById('publish-channel-select').value;
      const activate = !!document.getElementById('publish-activate-cb')?.checked;
      state.bulkPublishActivate = activate;
      setBtnBusy(bulkPubBtn, true, `Publishing ${nonDemoSelectedIds.length}...`);
      showSnackbar(`Publishing ${nonDemoSelectedIds.length} item(s) to ${mpId}...`);
      try {
        const res = await api('/api/inventory/publish', {
          method: 'POST',
          body: JSON.stringify({ item_ids: nonDemoSelectedIds, marketplace_id: mpId, activate }),
        });
        const entries = [
          ...(res.results || []).map((r) => ({
            ok: true,
            text: `${r.sku || r.item_id}: Published to ${mpId} (${r.status || 'live'}, ID ${r.external_listing_id})`,
            url: r.listing_url || '',
          })),
          ...(res.errors || []).map((e) => ({
            ok: false,
            text: `${e.sku || e.item_id}: ${formatApiError(e.error)}`,
          })),
        ];
        state.inventoryBanner = {
          kind: res.error_count > 0 ? 'err' : 'ok',
          title: `Publish to ${mpId}: ${res.published_count} published, ${res.skipped_count} skipped, ${res.error_count} failed`,
          entries,
        };
        state.data = res.state;
        renderAll();
        const catSummaryList = [...new Set((res.results || []).map((r) => formatCategoryBadgeText(r.matched_category)).filter(Boolean))];
        const catHint = catSummaryList.length
          ? ` • Category matched: ${catSummaryList.slice(0, 3).join(', ')}${catSummaryList.length > 3 ? '…' : ''}`
          : '';
        const errHint = res.error_count ? ` (${res.error_count} failed: ${formatApiError(res.errors[0]?.error || '')})` : '';
        showSnackbar(
          `Published ${res.published_count} to ${mpId}, skipped ${res.skipped_count}${catHint}${errHint}`,
          res.error_count > 0,
          8000
        );
      } catch (err) {
        setBtnBusy(bulkPubBtn, false);
        showSnackbar(formatApiError(err.message), true);
      }
    });
  }

  const bulkActivateEtsyBtn = document.getElementById('btn-bulk-activate-etsy-drafts');
  if (bulkActivateEtsyBtn) {
    bulkActivateEtsyBtn.addEventListener('click', async () => {
      if (!selectedEtsyDraftIds.length) return;
      setBtnBusy(bulkActivateEtsyBtn, true, `Publishing ${selectedEtsyDraftIds.length} Etsy Draft(s)...`);
      showSnackbar(`Publishing ${selectedEtsyDraftIds.length} Etsy draft(s) live...`);
      try {
        const res = await api('/api/inventory/activate-etsy-drafts', {
          method: 'POST',
          body: JSON.stringify({ item_ids: selectedEtsyDraftIds }),
        });
        const entries = [
          ...(res.results || []).map((r) => ({
            ok: true,
            text: `${r.sku || r.item_id}: Live on Etsy (ID ${r.external_listing_id})`,
            url: r.listing_url || '',
          })),
          ...(res.errors || []).map((e) => ({
            ok: false,
            text: `${e.sku || e.item_id}: ${formatApiError(e.error)}`,
          })),
        ];
        state.inventoryBanner = {
          kind: res.error_count > 0 ? 'err' : 'ok',
          title: `Etsy Draft Publish: ${res.activated_count} live, ${res.skipped_count} skipped, ${res.error_count} failed`,
          entries,
        };
        state.data = res.state;
        renderAll();
        const errHint = res.error_count ? ` (${res.error_count} failed: ${formatApiError(res.errors[0]?.error || '')})` : '';
        showSnackbar(
          `Published ${res.activated_count} Etsy draft(s) live, skipped ${res.skipped_count}${errHint}`,
          res.error_count > 0,
          8000
        );
      } catch (err) {
        setBtnBusy(bulkActivateEtsyBtn, false);
        showSnackbar(formatApiError(err.message), true);
      }
    });
  }

  const bulkActivateEbayBtn = document.getElementById('btn-bulk-activate-ebay-drafts');
  if (bulkActivateEbayBtn) {
    bulkActivateEbayBtn.addEventListener('click', async () => {
      if (!selectedEbayDraftIds.length) return;
      setBtnBusy(bulkActivateEbayBtn, true, `Publishing ${selectedEbayDraftIds.length} eBay Draft(s)...`);
      showSnackbar(`Publishing ${selectedEbayDraftIds.length} eBay draft(s) live...`);
      try {
        const res = await api('/api/inventory/activate-ebay-drafts', {
          method: 'POST',
          body: JSON.stringify({ item_ids: selectedEbayDraftIds }),
        });
        const entries = [
          ...(res.results || []).map((r) => ({
            ok: true,
            text: `${r.sku || r.item_id}: Live on eBay (Item ID ${r.external_listing_id})`,
            url: r.listing_url || '',
          })),
          ...(res.errors || []).map((e) => ({
            ok: false,
            text: `${e.sku || e.item_id}: ${formatApiError(e.error)}`,
          })),
        ];
        state.inventoryBanner = {
          kind: res.error_count > 0 ? 'err' : 'ok',
          title: `eBay Draft Publish: ${res.activated_count} live, ${res.skipped_count} skipped, ${res.error_count} failed`,
          entries,
        };
        state.data = res.state;
        renderAll();
        const errHint = res.error_count ? ` (${res.error_count} failed: ${formatApiError(res.errors[0]?.error || '')})` : '';
        showSnackbar(
          `Published ${res.activated_count} eBay draft(s) live, skipped ${res.skipped_count}${errHint}`,
          res.error_count > 0,
          8000
        );
      } catch (err) {
        setBtnBusy(bulkActivateEbayBtn, false);
        showSnackbar(formatApiError(err.message), true);
      }
    });
  }

  document.getElementById('btn-open-import').addEventListener('click', openImportDialog);
  document.getElementById('btn-select-all').addEventListener('click', () => {
    const currentVisibleIds = getFilteredItems().map((i) => i.id);
    const allVisNow = currentVisibleIds.length > 0 && currentVisibleIds.every((id) => state.selectedItemIds.has(id));
    if (allVisNow) {
      currentVisibleIds.forEach((id) => state.selectedItemIds.delete(id));
    } else {
      currentVisibleIds.forEach((id) => state.selectedItemIds.add(id));
    }
    renderInventory();
  });
  document.getElementById('btn-bulk-edit').addEventListener('click', openBulkEditDialog);
  document.getElementById('btn-bulk-delete').addEventListener('click', () => {
    const selectedItems = allItems.filter((i) => state.selectedItemIds.has(i.id));
    if (selectedItems.length === 1) {
      openSkuDeleteDialog(selectedItems[0].sku);
    } else if (selectedItems.length > 1) {
      openIntenseDeleteDialog(
        'skus',
        null,
        selectedItems.map((i) => i.sku)
      );
    }
  });

  document.getElementById('btn-delete-category').addEventListener('click', () => {
    const cat = document.getElementById('del-cat-select').value;
    if (cat) openIntenseDeleteDialog('category', cat);
  });
  document.getElementById('btn-delete-all').addEventListener('click', () => openIntenseDeleteDialog('all', null));
}

const SPELLCHECK_FIELD_LABELS = {
  title: 'Title',
  description: 'Description',
  finish_color: 'Finish / Color',
  seller_name: 'Seller Name',
};

function escapeRegExp(str) {
  return String(str).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function replaceWholeWordSafe(text, targetWord, replacement) {
  if (!text || !targetWord || !replacement) return text;
  const escaped = escapeRegExp(targetWord);
  const wordRe = new RegExp(`(^|[^A-Za-z0-9'’])(${escaped})(?=$|[^A-Za-z0-9'’])`, 'g');
  // Never rewrite inside HTML tags or URLs
  const segments = String(text).split(/(<[^>]+>|https?:\/\/\S+|www\.\S+)/gi);
  return segments
    .map((seg, idx) => (idx % 2 === 1 ? seg : seg.replace(wordRe, (_, prefix) => `${prefix}${replacement}`)))
    .join('');
}

function renderSpellcheckPanel({ panelEl, issues, showClean, fieldInputMap, onRevalidate, onFixAllAndSave }) {
  if (!panelEl) return;
  if (!issues || issues.length === 0) {
    if (!showClean) {
      panelEl.hidden = true;
      panelEl.innerHTML = '';
      return;
    }
    panelEl.hidden = false;
    panelEl.className = 'spellcheck-panel span-2 clean';
    panelEl.innerHTML = `
      <div class="spellcheck-header">
        <span class="spellcheck-title">
          <span class="material-symbols-rounded" aria-hidden="true">check_circle</span>
          No typos detected across this timeline (brand, model, SKU &amp; product terms automatically ignored)
        </span>
      </div>
    `;
    return;
  }

  const fixableCount = issues.filter((iss) => (iss.suggestions || []).length > 0).length;
  panelEl.hidden = false;
  panelEl.className = 'spellcheck-panel span-2';
  panelEl.innerHTML = `
    <div class="spellcheck-header">
      <span class="spellcheck-title">
        <span class="material-symbols-rounded" aria-hidden="true">spellcheck</span>
        ${issues.length} spelling ${issues.length === 1 ? 'suggestion' : 'suggestions'} (brand, model &amp; gear terms ignored)
      </span>
      <div class="spellcheck-actions">
        ${fixableCount > 0 ? `<button type="button" class="user-action-btn btn-spellcheck-fix-all">Fix All (${fixableCount})</button>` : ''}
        ${fixableCount > 0 && onFixAllAndSave ? `<button type="button" class="spellcheck-chip btn-spellcheck-fix-save">Fix All &amp; Save</button>` : ''}
      </div>
    </div>
    <div class="spellcheck-list">
      ${issues
        .map(
          (iss, idx) => `
        <div class="spellcheck-row" data-issue-idx="${idx}">
          <div class="spellcheck-word-meta">
            <span class="spellcheck-field-tag">${esc(SPELLCHECK_FIELD_LABELS[iss.field] || iss.field)}</span>
            <span class="spellcheck-word">${esc(iss.word)}</span>
            ${iss.occurrences > 1 ? `<span style="font-size:11px;color:var(--md-sys-color-on-surface-variant);">&times;${iss.occurrences}</span>` : ''}
          </div>
          <div class="spellcheck-chips">
            ${
              (iss.suggestions || []).length
                ? iss.suggestions
                    .map(
                      (sug) =>
                        `<button type="button" class="spellcheck-chip btn-spellcheck-replace" data-field="${esc(iss.field)}" data-word="${esc(iss.word)}" data-suggestion="${esc(sug)}">${esc(sug)}</button>`
                    )
                    .join('')
                : `<span style="font-size:11px;color:var(--md-sys-color-on-surface-variant);">No suggestions</span>`
            }
            <button type="button" class="spellcheck-ignore-btn btn-spellcheck-add-dict" data-word="${esc(iss.normalized || iss.word)}" title="Always ignore this word across your listings">+ Dictionary</button>
          </div>
        </div>`
        )
        .join('')}
    </div>
  `;

  const applyReplacement = (field, word, suggestion) => {
    const el = fieldInputMap[field];
    if (!el) return;
    el.value = replaceWholeWordSafe(el.value || '', word, suggestion);
  };

  panelEl.querySelectorAll('.btn-spellcheck-replace').forEach((btn) => {
    btn.addEventListener('click', () => {
      applyReplacement(btn.dataset.field, btn.dataset.word, btn.dataset.suggestion);
      onRevalidate({ showClean: true });
    });
  });

  panelEl.querySelector('.btn-spellcheck-fix-all')?.addEventListener('click', () => {
    issues.forEach((iss) => {
      if (iss.suggestions && iss.suggestions.length > 0) {
        applyReplacement(iss.field, iss.word, iss.suggestions[0]);
      }
    });
    onRevalidate({ showClean: true });
  });

  panelEl.querySelector('.btn-spellcheck-fix-save')?.addEventListener('click', () => {
    issues.forEach((iss) => {
      if (iss.suggestions && iss.suggestions.length > 0) {
        applyReplacement(iss.field, iss.word, iss.suggestions[0]);
      }
    });
    panelEl.hidden = true;
    panelEl.innerHTML = '';
    if (onFixAllAndSave) onFixAllAndSave();
  });

  panelEl.querySelectorAll('.btn-spellcheck-add-dict').forEach((btn) => {
    btn.addEventListener('click', async () => {
      if (btn.disabled) return;
      const word = btn.dataset.word;
      const matchingBtns = Array.from(panelEl.querySelectorAll('.btn-spellcheck-add-dict')).filter(
        (b) => b.dataset.word === word
      );
      matchingBtns.forEach((b) => {
        setBtnBusy(b, true, 'Adding…');
        b.setAttribute('aria-busy', 'true');
      });
      try {
        const res = await api('/api/spellcheck/dictionary', {
          method: 'POST',
          body: JSON.stringify({ word }),
        });
        state.customDictionary = res.words || [];
        state.customDictionaryLoaded = true;
        showSnackbar(`Added "${word}" to your personal spellcheck dictionary.`);
        await onRevalidate({ showClean: true });
      } catch (err) {
        showSnackbar(err.message, true);
      } finally {
        matchingBtns.forEach((b) => {
          if (b.isConnected) {
            b.removeAttribute('aria-busy');
            setBtnBusy(b, false);
          }
        });
      }
    });
  });
}

async function runItemSpellcheck({ showClean = false } = {}) {
  if (state.itemSpellcheckTimer) {
    clearTimeout(state.itemSpellcheckTimer);
    state.itemSpellcheckTimer = null;
  }
  if (state.itemSpellcheckAbort) {
    try {
      state.itemSpellcheckAbort.abort();
    } catch (_) {}
    state.itemSpellcheckAbort = null;
  }
  const panelEl = document.getElementById('item-spellcheck-panel');
  if (!panelEl) return;
  const seq = ++state.itemSpellcheckSeq;
  const fields = {
    title: document.getElementById('f-title')?.value || '',
    description: document.getElementById('f-description')?.value || '',
    finish_color: document.getElementById('f-finish')?.value || '',
  };
  const hasAnyText = Object.values(fields).some((v) => String(v).trim().length >= 3);
  if (!hasAnyText) {
    state.itemSpellcheckIssues = [];
    panelEl.hidden = true;
    panelEl.innerHTML = '';
    return;
  }
  const context = {
    brand: document.getElementById('f-brand')?.value || '',
    model: document.getElementById('f-model')?.value || '',
    sku: document.getElementById('f-sku')?.value || '',
    serial_number: document.getElementById('f-serial')?.value || '',
    category: document.getElementById('f-category')?.value || '',
  };
  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
  state.itemSpellcheckAbort = controller;
  try {
    const res = await api('/api/spellcheck', {
      method: 'POST',
      body: JSON.stringify({ fields, context }),
      ...(controller ? { signal: controller.signal } : {}),
    });
    if (seq !== state.itemSpellcheckSeq) return;
    state.itemSpellcheckIssues = res.issues || [];
    if (Array.isArray(res.custom_dictionary)) {
      state.customDictionary = res.custom_dictionary;
      state.customDictionaryLoaded = true;
    }
    renderSpellcheckPanel({
      panelEl,
      issues: state.itemSpellcheckIssues,
      showClean,
      fieldInputMap: {
        title: document.getElementById('f-title'),
        description: document.getElementById('f-description'),
        finish_color: document.getElementById('f-finish'),
      },
      onRevalidate: (opts) => runItemSpellcheck(opts),
      onFixAllAndSave: () => document.getElementById('btn-item-save')?.click(),
    });
  } catch (_) {
    // Non-blocking: ignore aborted or transient spellcheck network errors
  } finally {
    if (state.itemSpellcheckAbort === controller) {
      state.itemSpellcheckAbort = null;
    }
  }
}

function scheduleItemSpellcheck() {
  if (state.itemSpellcheckTimer) clearTimeout(state.itemSpellcheckTimer);
  state.itemSpellcheckTimer = setTimeout(() => {
    runItemSpellcheck({ showClean: false });
  }, 600);
}

let _itemSpellcheckWired = false;
function wireItemSpellcheckListeners() {
  if (_itemSpellcheckWired) return;
  _itemSpellcheckWired = true;
  ['f-title', 'f-description', 'f-finish', 'f-brand', 'f-model', 'f-sku', 'f-serial', 'f-category'].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('input', scheduleItemSpellcheck);
    el.addEventListener('change', scheduleItemSpellcheck);
  });
  document.getElementById('btn-item-spellcheck')?.addEventListener('click', () => {
    runItemSpellcheck({ showClean: true });
  });
}

function openItemDialog(itemId = null) {
  wireItemSpellcheckListeners();
  const item = itemId ? state.data.items.find((i) => i.id === itemId) : null;
  document.getElementById('item-dialog-title').textContent = item
    ? `Edit Attributes — ${item.sku} (Propagates Everywhere, All at Once)`
    : 'Add Item to Inventory';
  document.getElementById('edit-item-id').value = item ? item.id : '';
  document.getElementById('f-title').value = item ? item.title : '';
  document.getElementById('f-sku').value = item ? item.sku : `SKU-${Math.floor(1000 + Math.random() * 9000)}`;
  document.getElementById('f-brand').value = item ? item.brand : '';
  document.getElementById('f-model').value = item ? item.model : '';
  document.getElementById('f-year').value = item ? item.year : '';

  const folderSelect = document.getElementById('f-folder');
  if (folderSelect) {
    const folders = state.data?.folders || [];
    const defaultFolderId = item
      ? (item.folder_id || '')
      : (state.activeFolder && state.activeFolder !== 'all' && state.activeFolder !== 'unfiled'
          ? state.activeFolder
          : '');
    folderSelect.innerHTML = [
      '<option value="">Unfiled</option>',
      ...folders.map((f) => `<option value="${esc(f.id)}">${esc(f.name)}</option>`),
    ].join('');
    folderSelect.value = defaultFolderId;
  }

  document.getElementById('f-category').value = item ? item.category : 'Electric Guitars';
  document.getElementById('f-condition').value = item ? item.condition : 'Very Good';
  document.getElementById('f-finish').value = item ? item.finish_color : '';
  document.getElementById('f-serial').value = item ? item.serial_number : '';
  document.getElementById('f-price').value = item ? item.base_price : 599;
  document.getElementById('f-qty').value = item ? item.total_quantity : 1;
  document.getElementById('f-weight').value = item ? item.weight_lbs : 14;
  document.getElementById('f-length').value = item ? item.length_in : 44;
  document.getElementById('f-width').value = item ? item.width_in : 17;
  document.getElementById('f-height').value = item ? item.height_in : 6;
  const setOptionalBoxed = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.value = val !== null && val !== undefined && val !== '' ? String(val) : '';
  };
  setOptionalBoxed('f-boxed-weight', item ? item.boxed_weight_lbs : '');
  setOptionalBoxed('f-boxed-length', item ? item.boxed_length_in : '');
  setOptionalBoxed('f-boxed-width', item ? item.boxed_width_in : '');
  setOptionalBoxed('f-boxed-height', item ? item.boxed_height_in : '');
  document.getElementById('f-origin-zip').value = item
    ? item.origin_zip
    : (state.data?.settings?.origin_zip || '37203');
  document.getElementById('f-description').value = item ? item.description : '';
  const spellPanel = document.getElementById('item-spellcheck-panel');
  if (spellPanel) {
    spellPanel.hidden = true;
    spellPanel.innerHTML = '';
  }
  state.itemSpellcheckIssues = [];
  const saveBtn = document.getElementById('btn-item-save');
  const cancelBtn = document.getElementById('btn-item-cancel');
  const spinner = document.getElementById('btn-item-save-spinner');
  const label = document.getElementById('btn-item-save-label');
  if (saveBtn) {
    saveBtn.disabled = false;
    saveBtn.ariaBusy = null;
    saveBtn.removeAttribute('aria-busy');
    saveBtn.removeAttribute('data-aria-busy');
  }
  if (cancelBtn) cancelBtn.disabled = false;
  if (spinner) spinner.hidden = true;
  if (label) label.textContent = 'Save & Propagate';
  document.getElementById('item-dialog').show();
  if (item) {
    runItemSpellcheck({ showClean: false });
  }
}

function openPricingDialog(itemId) {
  const item = state.data.items.find((i) => i.id === itemId);
  if (!item) return;
  document.getElementById('pricing-dialog-title').textContent = `Channel Pricing — ${item.title}`;

  const enabledChannels = item.channels.filter((ch) => ch.enabled);
  const visibleChannels = state.pricingShowDisabledChannels
    ? item.channels
    : (enabledChannels.length ? enabledChannels : item.channels.slice(0, 4));
  const hiddenCount = Math.max(0, item.channels.length - visibleChannels.length);

  const globalMpOptions = (enabledChannels.length ? enabledChannels : item.channels)
    .map((ch) => `<option value="${esc(ch.marketplace_id)}">${esc(ch.marketplace_name)}</option>`)
    .join('');

  const globalBarHtml = `
    <div class="m3-card" style="padding:12px 14px;margin-bottom:12px;border-color:rgba(62,207,142,0.35);">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
        <div>
          <strong style="font-size:13px;">Global Channel Markup (All Inventory SKUs)</strong>
          <div style="font-size:11.5px;color:var(--md-sys-color-on-surface-variant);">Apply a % of Base Price rule across every non-demo SKU for a channel and push live prices immediately.</div>
        </div>
      </div>
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;margin-top:8px;">
        <label class="native-select-wrap" style="min-width:170px;flex:1;">
          <span>Channel</span>
          <select id="global-pr-mp">${globalMpOptions}</select>
        </label>
        <label class="native-select-wrap" style="width:140px;">
          <span>% of Base Price</span>
          <input type="number" step="0.5" min="10" max="500" id="global-pr-pct" class="inline-input" value="108" />
        </label>
        <md-filled-tonal-button id="btn-apply-global-pr" style="--md-filled-tonal-button-container-height:34px;">
          <md-icon slot="icon">auto_fix_high</md-icon>
          Apply to All SKUs &amp; Push Live
        </md-filled-tonal-button>
      </div>
    </div>
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:10px;">
      <label style="display:flex;align-items:center;gap:8px;font-size:12.5px;cursor:pointer;">
        <input type="checkbox" id="pr-show-disabled-cb" ${state.pricingShowDisabledChannels ? 'checked' : ''} />
        Show disabled channels ${hiddenCount ? `(${hiddenCount} hidden)` : ''}
      </label>
      <md-filled-button id="btn-save-all-pr" style="--md-filled-button-container-height:34px;">
        <md-icon slot="icon">publish</md-icon>
        Save All &amp; Push Live
      </md-filled-button>
    </div>
  `;

  const rows = visibleChannels
    .map((ch) => {
      const otherMps = state.data.marketplaces.filter((m) => m.id !== ch.marketplace_id);
      const mode = ch.pricing_mode || 'match_base';
      const showFixed = mode === 'fixed';
      const showRef = mode === 'percent_of_marketplace';
      const showPct = mode === 'percent_of_marketplace' || mode === 'percent_of_base';
      const pctLabel = mode === 'percent_of_base' ? '% of Base Price' : '% of Reference Channel';
      return `
        <div class="m3-card pr-channel-card" data-mp="${esc(ch.marketplace_id)}" style="padding:14px;margin-bottom:10px;">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;">
            <div>
              <strong>${esc(ch.marketplace_name)}</strong>
              <span class="badge ${ch.enabled ? 'badge-success' : 'badge-secondary'}" style="margin-left:6px;">${ch.enabled ? 'Enabled' : 'Off'}</span>
              ${ch.is_live_remote ? '<span class="badge badge-primary" style="margin-left:4px;">Live Remote</span>' : ''}
            </div>
            <span class="badge badge-primary">Resolved: ${money(ch.resolved_price)} | Est. Fees: ${money(ch.estimated_fees.total_fees)}</span>
          </div>
          <div class="form-grid" style="margin-top:8px;">
            <label class="native-select-wrap">
              <span>Pricing Mode</span>
              <select class="pr-mode" data-mp="${esc(ch.marketplace_id)}">
                <option value="match_base" ${mode === 'match_base' ? 'selected' : ''}>Match Base (${money(item.base_price)})</option>
                <option value="percent_of_base" ${mode === 'percent_of_base' ? 'selected' : ''}>% of Base Price (Markup / Discount)</option>
                <option value="fixed" ${mode === 'fixed' ? 'selected' : ''}>Custom Fixed Price ($)</option>
                <option value="percent_of_marketplace" ${mode === 'percent_of_marketplace' ? 'selected' : ''}>% of Another Marketplace</option>
              </select>
            </label>
            <label class="native-select-wrap pr-fixed-wrap" data-mp="${esc(ch.marketplace_id)}" style="${showFixed ? '' : 'display:none;'}">
              <span>Fixed Price ($)</span>
              <input type="number" step="0.01" class="inline-input pr-fixed" data-mp="${esc(ch.marketplace_id)}" value="${ch.custom_price ?? item.base_price}" />
            </label>
            <label class="native-select-wrap pr-ref-wrap" data-mp="${esc(ch.marketplace_id)}" style="${showRef ? '' : 'display:none;'}">
              <span>Reference Marketplace</span>
              <select class="pr-ref" data-mp="${esc(ch.marketplace_id)}">
                ${otherMps
                  .map((o) => `<option value="${esc(o.id)}" ${ch.ref_marketplace_id === o.id ? 'selected' : ''}>${esc(o.name)}</option>`)
                  .join('')}
              </select>
            </label>
            <label class="native-select-wrap pr-pct-wrap" data-mp="${esc(ch.marketplace_id)}" style="${showPct ? '' : 'display:none;'}">
              <span class="pr-pct-label">${esc(pctLabel)}</span>
              <input type="number" step="0.5" class="inline-input pr-pct" data-mp="${esc(ch.marketplace_id)}" value="${ch.percent_of_ref ?? 105}" />
            </label>
          </div>
          <div style="display:flex;justify-content:flex-end;margin-top:8px;">
            <md-filled-tonal-button class="btn-save-pr" data-mp="${esc(ch.marketplace_id)}">Apply &amp; Push Live</md-filled-tonal-button>
          </div>
        </div>
      `;
    })
    .join('');

  document.getElementById('pricing-dialog-body').innerHTML = globalBarHtml + rows;

  const syncCardVisibility = (mpId) => {
    const mode = document.querySelector(`.pr-mode[data-mp="${mpId}"]`)?.value || 'match_base';
    const fixedWrap = document.querySelector(`.pr-fixed-wrap[data-mp="${mpId}"]`);
    const refWrap = document.querySelector(`.pr-ref-wrap[data-mp="${mpId}"]`);
    const pctWrap = document.querySelector(`.pr-pct-wrap[data-mp="${mpId}"]`);
    const pctLbl = pctWrap?.querySelector('.pr-pct-label');
    if (fixedWrap) fixedWrap.style.display = mode === 'fixed' ? '' : 'none';
    if (refWrap) refWrap.style.display = mode === 'percent_of_marketplace' ? '' : 'none';
    if (pctWrap) pctWrap.style.display = (mode === 'percent_of_marketplace' || mode === 'percent_of_base') ? '' : 'none';
    if (pctLbl) pctLbl.textContent = mode === 'percent_of_base' ? '% of Base Price' : '% of Reference Channel';
  };

  document.querySelectorAll('.pr-mode').forEach((sel) => {
    sel.addEventListener('change', () => syncCardVisibility(sel.dataset.mp));
  });

  document.getElementById('pr-show-disabled-cb')?.addEventListener('change', (e) => {
    state.pricingShowDisabledChannels = Boolean(e.target.checked);
    openPricingDialog(itemId);
  });

  const buildPayloadForMp = (mpId) => {
    const mode = document.querySelector(`.pr-mode[data-mp="${mpId}"]`).value;
    const fixed = document.querySelector(`.pr-fixed[data-mp="${mpId}"]`).value;
    const refMp = document.querySelector(`.pr-ref[data-mp="${mpId}"]`).value;
    const pct = document.querySelector(`.pr-pct[data-mp="${mpId}"]`).value;
    return {
      pricing_mode: mode,
      custom_price: mode === 'fixed' ? Number(fixed) : null,
      ref_marketplace_id: mode === 'percent_of_marketplace' ? refMp : null,
      percent_of_ref: (mode === 'percent_of_marketplace' || mode === 'percent_of_base') ? Number(pct) : null,
    };
  };

  document.querySelectorAll('.btn-save-pr').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const mpId = btn.dataset.mp;
      setBtnBusy(btn, true, 'Saving...');
      try {
        const res = await api(`/api/items/${itemId}/pricing/${mpId}`, {
          method: 'PUT',
          body: JSON.stringify(buildPayloadForMp(mpId)),
        });
        state.data = res.state;
        openPricingDialog(itemId);
        renderAll();
        const pushes = res.live_price_pushes || [];
        const pushed = pushes.filter((p) => p.pushed).length;
        const errPushes = pushes.filter((p) => p.error);
        const errDetail = errPushes.length
          ? `${errPushes[0].marketplace_id}: ${formatApiError(errPushes[0].error)}`
          : '';
        const syncNote = pushed && !errPushes.length
          ? ` (pushed live to ${pushed} channel${pushed > 1 ? 's' : ''})`
          : errPushes.length
            ? ` (saved locally; live push failed: ${errDetail})`
            : '';
        showSnackbar(`Updated ${mpId} price to ${money(res.resolved_prices[mpId])}${syncNote}`, errPushes.length > 0);
      } catch (err) {
        setBtnBusy(btn, false);
        showSnackbar(err.message, true);
      }
    });
  });

  document.getElementById('btn-save-all-pr')?.addEventListener('click', async () => {
    const btn = document.getElementById('btn-save-all-pr');
    const mpIds = Array.from(document.querySelectorAll('.pr-channel-card')).map((el) => el.dataset.mp);
    setBtnBusy(btn, true, 'Saving All...');
    let totalPushed = 0;
    const allErrs = [];
    try {
      let lastRes = null;
      for (const mpId of mpIds) {
        lastRes = await api(`/api/items/${itemId}/pricing/${mpId}`, {
          method: 'PUT',
          body: JSON.stringify(buildPayloadForMp(mpId)),
        });
        const pushes = lastRes.live_price_pushes || [];
        totalPushed += pushes.filter((p) => p.pushed).length;
        pushes.filter((p) => p.error).forEach((p) => allErrs.push(`${p.marketplace_id}: ${formatApiError(p.error)}`));
      }
      if (lastRes?.state) state.data = lastRes.state;
      openPricingDialog(itemId);
      renderAll();
      showSnackbar(
        `Saved ${mpIds.length} channel rule(s)${totalPushed ? ` • Pushed live to ${totalPushed} listing(s)` : ''}${allErrs.length ? ` • ${allErrs.length} live error(s): ${allErrs[0]}` : ''}.`,
        allErrs.length > 0
      );
    } catch (err) {
      setBtnBusy(btn, false);
      showSnackbar(err.message, true);
    }
  });

  document.getElementById('btn-apply-global-pr')?.addEventListener('click', async () => {
    const btn = document.getElementById('btn-apply-global-pr');
    const mpId = document.getElementById('global-pr-mp')?.value;
    const pct = Number(document.getElementById('global-pr-pct')?.value || 100);
    if (!mpId) return;
    setBtnBusy(btn, true, 'Applying...');
    try {
      const res = await api('/api/pricing/global-channel', {
        method: 'POST',
        body: JSON.stringify({
          marketplace_id: mpId,
          pricing_mode: 'percent_of_base',
          percent_of_ref: pct,
          push_live: true,
        }),
      });
      state.data = res.state;
      openPricingDialog(itemId);
      renderAll();
      const errCount = (res.errors || []).length;
      showSnackbar(
        `Applied ${pct}% of Base Price on ${mpId} across ${res.updated_items} SKU(s) (${res.live_prices_pushed || 0} pushed live).`,
        errCount > 0
      );
    } catch (err) {
      setBtnBusy(btn, false);
      showSnackbar(err.message, true);
    }
  });

  document.getElementById('pricing-dialog').show();
}

function openExtEditDialog(itemId) {
  const item = state.data.items.find((i) => i.id === itemId);
  const enabledMps = state.data.marketplaces.filter((m) => m.enabled);
  if (!enabledMps.length) {
    showSnackbar('Enable at least one marketplace first to simulate an external listing edit.', true);
    return;
  }
  document.getElementById('ext-item-id').value = itemId;
  document.getElementById('ext-marketplace-id').innerHTML = enabledMps
    .map((m) => `<option value="${esc(m.id)}">${esc(m.name)}</option>`)
    .join('');
  document.getElementById('ext-title').value = item.title;
  document.getElementById('ext-condition').value = item.condition;
  document.getElementById('ext-finish').value = item.finish_color;
  document.getElementById('ext-edit-dialog').show();
}

function renderConsistency() {
  const { paxos, items, marketplaces, sync_events, server_time } = state.data;
  const enabledMps = marketplaces.filter((m) => m.enabled);
  const mpOptions = (enabledMps.length ? enabledMps : marketplaces)
    .map((m) => `<option value="${esc(m.id)}">${esc(m.name)} ${m.enabled ? '' : '(currently off)'}</option>`)
    .join('');
  const itemOptions = items
    .map((it) => `<option value="${esc(it.id)}">${esc(it.sku)} — ${esc(it.title)} (Avail: ${it.available_quantity})</option>`)
    .join('');

  const acceptorsHtml = paxos.acceptors
    .map(
      (a) => `
      <div class="acceptor-tile">
        <div style="font-weight:700;">${esc(a.acceptor_id)}</div>
        <div class="mono" style="font-size:12px;margin-top:4px;">Promised Ballot: #${a.promised_ballot}</div>
        <div class="mono" style="font-size:12px;">Accepted Ballot: #${a.accepted_ballot}</div>
      </div>`
    )
    .join('');

  const holdsHtml = paxos.reservations.length
    ? paxos.reservations
        .map((r) => {
          const remaining = Math.max(0, Math.floor(r.expires_at - server_time));
          const mins = String(Math.floor(remaining / 60)).padStart(2, '0');
          const secs = String(remaining % 60).padStart(2, '0');
          return `
            <tr>
              <td class="mono">${esc(r.id)}</td>
              <td><strong>${esc(r.sku)}</strong><br><span style="font-size:11px;">${esc(r.title.slice(0, 34))}</span></td>
              <td>${esc(r.marketplace_name)}</td>
              <td class="mono">tok #${r.fencing_token}</td>
              <td><span class="badge ${r.status === 'active' ? 'badge-warning' : r.status === 'converted' ? 'badge-success' : 'badge-secondary'}">${esc(r.status)}</span></td>
              <td>${r.status === 'active' ? `<span class="countdown-chip" data-expires="${r.expires_at}">${mins}:${secs}</span>` : '—'}</td>
              <td>
                ${r.status === 'active' ? `
                  <div class="btn-row">
                    <md-filled-tonal-button class="btn-ff-hold" data-res="${esc(r.id)}">Expire 60m Now</md-filled-tonal-button>
                    <md-outlined-button class="btn-rel-hold" data-res="${esc(r.id)}">Release</md-outlined-button>
                    <md-filled-button class="btn-chk-hold" data-res="${esc(r.id)}" data-item="${esc(r.item_id)}" data-mp="${esc(r.marketplace_id)}">Checkout</md-filled-button>
                  </div>` : 'Resolved'}
              </td>
            </tr>
          `;
        })
        .join('')
    : '<tr><td colspan="7">No cart reservations yet. Trigger a buyer cart hold above to test -1 cross-channel inventory locking.</td></tr>';

  const eventsHtml = sync_events
    .slice(0, 15)
    .map(
      (ev) => `
      <tr>
        <td class="mono">${new Date(ev.created_at * 1000).toLocaleTimeString()}</td>
        <td><span class="badge badge-secondary">${esc(ev.event_type)}</span></td>
        <td class="mono">${ev.fencing_token ? `#${ev.fencing_token}` : '—'}</td>
        <td>${esc(ev.summary)}</td>
      </tr>`
    )
    .join('');

  document.getElementById('panel-consistency').innerHTML = `
    <div class="split-grid">
      <div class="m3-card">
        <h3 style="margin:0;">3-Acceptor Multi-Paxos Quorum + Fencing Tokens</h3>
        <div class="section-sub">Every cart hold, release, expiry, and sale passes Prepare/Promise &amp; Accept/Accepted (2-of-3 quorum) and issues a monotonic fencing token to reject stale syncs.</div>
        <div class="acceptor-row">${acceptorsHtml}</div>
      </div>

      <div class="m3-card">
        <h3 style="margin:0;">Simulate Buyer Cart Hold (-1 Inventory for 60 Min)</h3>
        <div class="section-sub">Simulates a buyer adding an item to their cart (or webhook arrival), locking 1 unit across all other marketplaces for 60 minutes.</div>
        <div class="form-grid">
          <label class="native-select-wrap span-2">
            <span>Equipment Item</span>
            <select id="hold-item-id">${itemOptions}</select>
          </label>
          <label class="native-select-wrap span-2">
            <span>Originating Marketplace</span>
            <select id="hold-mp-id">${mpOptions}</select>
          </label>
        </div>
        <div class="btn-row">
          <md-filled-button id="btn-trigger-cart-hold">
            <md-icon slot="icon">add_shopping_cart</md-icon>
            Add to Cart (-1 Everywhere)
          </md-filled-button>
          <md-filled-tonal-button id="btn-concurrent-race">
            <md-icon slot="icon">bolt</md-icon>
            Test Concurrent 2-Buyer Race
          </md-filled-tonal-button>
        </div>
      </div>
    </div>

    <div class="m3-card" style="margin-top:16px;">
      <h3 style="margin:0;">Cart Reservations &amp; 60-Minute Grace Countdowns</h3>
      <div class="channel-table-wrap">
        <table class="m3-table">
          <thead>
            <tr>
              <th>Reservation ID</th>
              <th>Item</th>
              <th>Channel</th>
              <th>Fence Token</th>
              <th>Status</th>
              <th>60m TTL Left</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>${holdsHtml}</tbody>
        </table>
      </div>
    </div>

    <div class="m3-card" style="margin-top:16px;">
      <h3 style="margin:0;">Consensus &amp; Cross-Channel Sync Audit Log</h3>
      <div class="channel-table-wrap">
        <table class="m3-table">
          <thead><tr><th>Time</th><th>Event</th><th>Token</th><th>Details</th></tr></thead>
          <tbody>${eventsHtml}</tbody>
        </table>
      </div>
    </div>
  `;

  document.getElementById('btn-trigger-cart-hold').onclick = async () => {
    try {
      const itemId = document.getElementById('hold-item-id').value;
      const mpId = document.getElementById('hold-mp-id').value;
      const res = await api('/api/inventory/cart-hold', {
        method: 'POST',
        body: JSON.stringify({ item_id: itemId, marketplace_id: mpId, quantity: 1 }),
      });
      state.data = res.state;
      renderAll();
      showSnackbar(`Paxos token #${res.consensus.fencing_token}: Reserved on ${mpId}, decremented all other marketplaces for 60 min.`);
    } catch (err) {
      showSnackbar(err.message, true);
    }
  };

  document.getElementById('btn-concurrent-race').onclick = async () => {
    const itemId = document.getElementById('hold-item-id').value;
    const mpId = document.getElementById('hold-mp-id').value;
    const results = await Promise.allSettled([
      api('/api/inventory/cart-hold', {
        method: 'POST',
        body: JSON.stringify({ item_id: itemId, marketplace_id: mpId, buyer_session: 'race-buyer-A' }),
      }),
      api('/api/inventory/cart-hold', {
        method: 'POST',
        body: JSON.stringify({ item_id: itemId, marketplace_id: 'ebay', buyer_session: 'race-buyer-B' }),
      }),
    ]);
    const okCount = results.filter((r) => r.status === 'fulfilled').length;
    const rejected = results.filter((r) => r.status === 'rejected').map((r) => r.reason.message);
    await refreshState();
    showSnackbar(`Race result: ${okCount} succeeded, ${rejected.length} blocked (${rejected[0] || 'if qty>=2 both pass'}).`);
  };

  document.querySelectorAll('.btn-ff-hold').forEach((b) =>
    b.addEventListener('click', async () => {
      const res = await api(`/api/inventory/cart-hold/${b.dataset.res}/fast-forward`, {
        method: 'POST',
        body: JSON.stringify({ seconds: 3600 }),
      });
      state.data = res.state;
      renderAll();
      showSnackbar('60-minute grace period expired: +1 inventory automatically restored across marketplaces.');
    })
  );

  document.querySelectorAll('.btn-rel-hold').forEach((b) =>
    b.addEventListener('click', async () => {
      const res = await api(`/api/inventory/cart-hold/${b.dataset.res}/release`, { method: 'POST', body: '{}' });
      state.data = res.state;
      renderAll();
      showSnackbar('Cart hold released and inventory restored.');
    })
  );

  document.querySelectorAll('.btn-chk-hold').forEach((b) =>
    b.addEventListener('click', () => openCheckoutDialog(b.dataset.item, b.dataset.res, b.dataset.mp))
  );
}

function _defaultShippingFormForItem(selected, existingDestZip = '') {
  const bd = selected.boxed_dimensions || {};
  return {
    item_id: selected.id,
    weight_lbs: String(bd.weight_lbs ?? selected.weight_lbs ?? 10),
    length_in: String(bd.length_in ?? selected.length_in ?? 12),
    width_in: String(bd.width_in ?? selected.width_in ?? 12),
    height_in: String(bd.height_in ?? selected.height_in ?? 6),
    origin_zip: String(selected.origin_zip || state.data?.settings?.origin_zip || '37203'),
    dest_zip: String(existingDestZip || selected.shipping_preview?.dest_zip || '90210'),
    marketplace_id: String(selected.shipping_preview?.marketplace_id || 'reverb'),
    dirty: false,
  };
}

async function runShippingComparison(payload) {
  state.shippingResult = await api('/api/shipping/compare', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (state.shippingForm) {
    state.shippingForm.weight_lbs = String(payload.weight_lbs);
    state.shippingForm.length_in = String(payload.length_in);
    state.shippingForm.width_in = String(payload.width_in);
    state.shippingForm.height_in = String(payload.height_in);
    state.shippingForm.origin_zip = String(payload.origin_zip);
    state.shippingForm.dest_zip = String(payload.dest_zip);
    state.shippingForm.marketplace_id = String(payload.marketplace_id);
  }
  renderShipping();
}

function renderShipping() {
  const items = state.data.items;
  const panel = document.getElementById('panel-shipping');
  if (!items.length) {
    panel.innerHTML = `<div class="m3-card">Add at least one item in <strong>Inventory</strong> to compare multi-carrier shipping rates.</div>`;
    return;
  }
  const selected = items.find((i) => i.id === state.selectedShippingItemId) || items[0];
  state.selectedShippingItemId = selected.id;
  if (!state.shippingForm || state.shippingForm.item_id !== selected.id) {
    state.shippingForm = _defaultShippingFormForItem(selected, state.shippingForm?.dest_zip || '');
  } else if (!state.shippingForm.dirty) {
    const fresh = _defaultShippingFormForItem(selected, state.shippingForm.dest_zip);
    state.shippingForm = { ...fresh, marketplace_id: state.shippingForm.marketplace_id || fresh.marketplace_id };
  }
  const form = state.shippingForm;
  const res = state.shippingResult || selected.shipping_preview;
  const easypostConfigured = Boolean(state.data?.settings?.easypost_configured);
  const hasLiveRates = Boolean(res.has_live_rates);
  const buyLabelUrl = res.buy_label_url || 'https://ship.pirateship.com/';
  const isCustomSaved = Boolean(selected.has_custom_boxed_dimensions);

  const quotesHtml = res.quotes
    .map(
      (q) => {
        const isPirateShip = String(q.provider || '').toLowerCase().includes('pirate ship');
        return `
      <tr class="${q.is_recommended ? 'winner-row' : ''}">
        <td>
          <strong>${esc(q.provider)}</strong>
          ${q.is_verified_live
            ? '<span class="badge badge-success">LIVE CARRIER QUOTE</span>'
            : '<span class="badge badge-secondary">ESTIMATED (Offline)</span>'}
          ${q.is_recommended ? '<span class="badge badge-primary">Lowest</span>' : ''}
          ${q.is_marketplace_default ? '<span class="badge badge-warning">Marketplace Default</span>' : ''}
        </td>
        <td>${esc(q.carrier)} &bull; ${esc(q.service)}</td>
        <td class="mono"><strong>${money(q.cost)}</strong></td>
        <td>${esc(q.transit_days)} days</td>
        <td style="font-size:12px;">
          ${esc(q.notes)}
          ${isPirateShip
            ? ` <a class="listing-link btn-pirateship-quote" href="${esc(buyLabelUrl)}" target="_blank" rel="noopener" style="margin-left:6px;white-space:nowrap;">Buy on Pirate Ship &rarr;</a>`
            : ''}
        </td>
      </tr>`;
      }
    )
    .join('');

  panel.innerHTML = `
    <div class="m3-card">
      <div class="section-header" style="margin-top:0;">
        <div>
          <h2>Independent Multi-Carrier Shipping Optimizer</h2>
          <div class="section-sub">Compares Commercial Plus estimates (Haversine USPS Zone ${res.zone}) and optional live EasyPost carrier rates against marketplace default labels.</div>
        </div>
        <div class="btn-row" style="margin-top:0;">
          <a id="btn-download-ext-shipping" class="btn-link-pill btn-link-pill-tonal" href="/api/extensions/sellanything-extension.zip" download="sellanything-extension.zip" title="Download SellAnything Chrome Extension v1.4 (.zip) for Pirate Ship &amp; FB Marketplace auto-fill">
            <span class="material-symbols-rounded" aria-hidden="true">extension</span>
            Download SellAnything Extension (v1.4)
          </a>
          <a id="btn-pirateship-header" class="btn-link-pill btn-link-pill-primary" href="${esc(buyLabelUrl)}" target="_blank" rel="noopener">
            <span class="material-symbols-rounded" aria-hidden="true">open_in_new</span>
            Buy Label on Pirate Ship
          </a>
        </div>
      </div>

      <div class="fee-box" style="margin-bottom:14px;">
        ${hasLiveRates
          ? `<strong>Live EasyPost Carrier Quotes Active</strong> — quotes marked <code>LIVE CARRIER QUOTE</code> came directly from EasyPost's live carrier API.`
          : easypostConfigured
            ? `<strong>EasyPost API key configured</strong> — click <strong>Compare Independent Rates</strong> to fetch live carrier quotes for this ZIP pair.`
            : `<strong>Offline Rate Estimates Active</strong> — rates below are Commercial Plus / Haversine Zone ${res.zone} estimates (not live carrier quotes). Add an optional EasyPost API key in <strong>Settings</strong> for real-time USPS/UPS/FedEx quotes, or purchase discounted postage directly on <strong>Pirate Ship</strong>.`}
        <div style="margin-top:6px;font-size:12px;color:var(--md-sys-color-on-surface-variant);">
          ${form.dirty
            ? '<span class="badge badge-primary">Custom Boxed Dimensions (Edited)</span> Your typed boxed dimensions are used as-is and will not be overwritten.'
            : isCustomSaved
              ? '<span class="badge badge-success">Saved Custom Boxed Dimensions</span> Using exact boxed dimensions saved on this item (no auto-padding applied).'
              : '<span class="badge badge-secondary">Auto-derived from Inventory Dimensions (+10% / +2 lbs)</span> Edit any boxed field below to compare your exact box without overriding.'}
          &nbsp;&bull;&nbsp;Clicking <strong>Buy Label on Pirate Ship</strong> copies your box &amp; address for <a class="listing-link" href="/api/extensions/sellanything-extension.zip" download="sellanything-extension.zip">SellAnything Chrome Extension v1.4</a>.
        </div>
      </div>

      <div class="form-grid">
        <label class="native-select-wrap">
          <span>Load Specs from Gear Item</span>
          <select id="ship-item-select">
            ${items.map((i) => `<option value="${esc(i.id)}" ${i.id === selected.id ? 'selected' : ''}>${esc(i.title)}</option>`).join('')}
          </select>
        </label>
        <label class="native-select-wrap">
          <span>Compare Against Marketplace Default</span>
          <select id="ship-mp-select">
            ${state.data.marketplaces
              .map((m) => `<option value="${esc(m.id)}" ${m.id === form.marketplace_id ? 'selected' : ''}>${esc(m.name)}</option>`)
              .join('')}
          </select>
        </label>
        <md-outlined-text-field label="Boxed Weight (lbs)" id="ship-w" type="number" step="0.1" value="${esc(form.weight_lbs)}"></md-outlined-text-field>
        <md-outlined-text-field label="Boxed Length (in)" id="ship-l" type="number" step="0.5" value="${esc(form.length_in)}"></md-outlined-text-field>
        <md-outlined-text-field label="Boxed Width (in)" id="ship-wi" type="number" step="0.5" value="${esc(form.width_in)}"></md-outlined-text-field>
        <md-outlined-text-field label="Boxed Height (in)" id="ship-h" type="number" step="0.5" value="${esc(form.height_in)}"></md-outlined-text-field>
        <md-outlined-text-field label="Origin ZIP" id="ship-orig" value="${esc(form.origin_zip)}"></md-outlined-text-field>
        <md-outlined-text-field label="Destination ZIP" id="ship-dest" value="${esc(form.dest_zip)}"></md-outlined-text-field>
      </div>

      <div class="btn-row">
        <md-filled-button id="btn-compare-shipping">
          <md-icon slot="icon">search</md-icon>
          Compare Independent Rates
        </md-filled-button>
        <a id="btn-pirateship-action" class="btn-link-pill btn-link-pill-primary" href="${esc(buyLabelUrl)}" target="_blank" rel="noopener" style="height:36px;padding:0 14px;">
          <span class="material-symbols-rounded" aria-hidden="true">open_in_new</span>
          Buy Label on Pirate Ship
        </a>
        <md-filled-tonal-button id="btn-save-boxed-dims" title="Save these exact boxed dimensions to this inventory item so they are never auto-padded on shipping or marketplace pushes">
          <md-icon slot="icon">save</md-icon>
          Save Boxed Dimensions to Item
        </md-filled-tonal-button>
        ${form.dirty
          ? `<md-outlined-button id="btn-reset-shipping-dims">Reset to Item Default</md-outlined-button>`
          : ''}
        <span class="badge ${res.recommended.is_verified_live ? 'badge-success' : 'badge-primary'}">
          Lowest ${res.recommended.is_verified_live ? 'Live Quote' : 'Estimate'}: ${esc(res.recommended.provider)} (${money(res.recommended.cost)})
        </span>
        <span class="badge ${res.used_marketplace_default ? 'badge-primary' : 'badge-secondary'}">
          ${res.used_marketplace_default
            ? 'Marketplace default is lowest'
            : `Independent rate saves est. ${money(res.savings_vs_marketplace_default)} vs default`}
        </span>
      </div>

      ${res.warnings.length ? `<div class="fee-box" style="border-left:4px solid var(--md-sys-color-warning);">
        <strong>Packaging &amp; Dimensional Weight Alerts (Zone ${res.zone}):</strong>
        <ul class="hidden-fee-list">${res.warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul>
      </div>` : ''}

      <div class="channel-table-wrap">
        <table class="m3-table">
          <thead>
            <tr><th>Provider</th><th>Carrier &amp; Service</th><th>Cost</th><th>Transit</th><th>Notes</th></tr>
          </thead>
          <tbody>${quotesHtml}</tbody>
        </table>
      </div>
    </div>
  `;

  const syncFormFromInputs = (markDirty = true) => {
    if (!state.shippingForm) return;
    state.shippingForm.weight_lbs = document.getElementById('ship-w')?.value ?? state.shippingForm.weight_lbs;
    state.shippingForm.length_in = document.getElementById('ship-l')?.value ?? state.shippingForm.length_in;
    state.shippingForm.width_in = document.getElementById('ship-wi')?.value ?? state.shippingForm.width_in;
    state.shippingForm.height_in = document.getElementById('ship-h')?.value ?? state.shippingForm.height_in;
    state.shippingForm.origin_zip = document.getElementById('ship-orig')?.value ?? state.shippingForm.origin_zip;
    state.shippingForm.dest_zip = document.getElementById('ship-dest')?.value ?? state.shippingForm.dest_zip;
    state.shippingForm.marketplace_id = document.getElementById('ship-mp-select')?.value ?? state.shippingForm.marketplace_id;
    if (markDirty) state.shippingForm.dirty = true;
  };

  ['ship-w', 'ship-l', 'ship-wi', 'ship-h', 'ship-orig', 'ship-dest'].forEach((id) => {
    const el = document.getElementById(id);
    if (el) {
      el.addEventListener('input', () => syncFormFromInputs(true));
      el.addEventListener('change', () => syncFormFromInputs(true));
    }
  });
  document.getElementById('ship-mp-select')?.addEventListener('change', () => syncFormFromInputs(false));

  document.getElementById('ship-item-select').onchange = (e) => {
    state.selectedShippingItemId = e.target.value;
    state.shippingResult = null;
    const nextItem = items.find((i) => i.id === e.target.value) || items[0];
    state.shippingForm = _defaultShippingFormForItem(nextItem, state.shippingForm?.dest_zip || '');
    renderShipping();
  };

  document.getElementById('btn-compare-shipping').onclick = () => {
    syncFormFromInputs(true);
    runShippingComparison({
      weight_lbs: Number(state.shippingForm.weight_lbs),
      length_in: Number(state.shippingForm.length_in),
      width_in: Number(state.shippingForm.width_in),
      height_in: Number(state.shippingForm.height_in),
      origin_zip: state.shippingForm.origin_zip,
      dest_zip: state.shippingForm.dest_zip,
      marketplace_id: state.shippingForm.marketplace_id,
      declared_value: selected.base_price,
    });
  };

  document.getElementById('btn-save-boxed-dims')?.addEventListener('click', async () => {
    syncFormFromInputs(true);
    const w = Number(state.shippingForm.weight_lbs);
    const l = Number(state.shippingForm.length_in);
    const wi = Number(state.shippingForm.width_in);
    const h = Number(state.shippingForm.height_in);
    if (![w, l, wi, h].every((v) => Number.isFinite(v) && v > 0)) {
      showSnackbar('Enter valid positive numbers for Boxed Weight, Length, Width, and Height.', true);
      return;
    }
    const btn = document.getElementById('btn-save-boxed-dims');
    setBtnBusy(btn, true, 'Saving...');
    try {
      const updated = await api(`/api/items/${encodeURIComponent(selected.id)}`, {
        method: 'PATCH',
        body: JSON.stringify({
          boxed_weight_lbs: w,
          boxed_length_in: l,
          boxed_width_in: wi,
          boxed_height_in: h,
        }),
      });
      state.data = updated.state;
      state.shippingForm.dirty = false;
      renderAll();
      showSnackbar(`Saved exact boxed dimensions (${w} lbs, ${l}x${wi}x${h}") to ${selected.title}.`);
    } catch (err) {
      showSnackbar(err.message || 'Failed to save boxed dimensions.', true);
    } finally {
      setBtnBusy(btn, false);
    }
  });

  document.getElementById('btn-reset-shipping-dims')?.addEventListener('click', () => {
    state.shippingResult = null;
    state.shippingForm = _defaultShippingFormForItem(selected, state.shippingForm?.dest_zip || '');
    renderShipping();
  });

  panel.querySelectorAll('#btn-pirateship-header, #btn-pirateship-action, .btn-pirateship-quote').forEach((link) => {
    link.addEventListener('click', () => {
      syncFormFromInputs(false);
      const payload = buildPirateShipPayload({
        item: selected,
        weight_lbs: Number(state.shippingForm?.weight_lbs ?? selected.boxed_dimensions?.weight_lbs ?? selected.weight_lbs),
        length_in: Number(state.shippingForm?.length_in ?? selected.boxed_dimensions?.length_in ?? selected.length_in),
        width_in: Number(state.shippingForm?.width_in ?? selected.boxed_dimensions?.width_in ?? selected.width_in),
        height_in: Number(state.shippingForm?.height_in ?? selected.boxed_dimensions?.height_in ?? selected.height_in),
        origin_zip: state.shippingForm?.origin_zip || selected.origin_zip,
        ship_zip: state.shippingForm?.dest_zip || '',
      });
      copyTextToClipboard(JSON.stringify(payload, null, 2))
        .then(() => {
          showSnackbar(
            `Copied shipment details (${payload.weight_whole_lbs} lb ${payload.weight_oz} oz, ${payload.length_in}x${payload.width_in}x${payload.height_in}") — click "Auto-Fill Single Label" in Pirate Ship.`
          );
        })
        .catch(() => {});
    });
  });
}

function buildPirateShipPayload({
  order = null,
  item = null,
  weight_lbs = null,
  length_in = null,
  width_in = null,
  height_in = null,
  origin_zip = '',
  ship_zip = '',
} = {}) {
  const bd = item?.boxed_dimensions || {};
  const rawW = Number(weight_lbs ?? bd.weight_lbs ?? item?.weight_lbs ?? 10);
  const safeW = Number.isFinite(rawW) && rawW > 0 ? Math.round(rawW * 100) / 100 : 10;
  let wholeLbs = Math.floor(safeW);
  let wholeOz = Math.ceil((safeW - wholeLbs) * 16 - 1e-9);
  if (wholeOz >= 16) {
    wholeLbs += 1;
    wholeOz = 0;
  }
  const safeL = Number(length_in ?? bd.length_in ?? item?.length_in ?? 12);
  const safeWi = Number(width_in ?? bd.width_in ?? item?.width_in ?? 12);
  const safeH = Number(height_in ?? bd.height_in ?? item?.height_in ?? 6);
  const buyerName = String(order?.buyer_name || '').trim();
  const buyerEmail = String(order?.buyer_email || '').trim();
  const shipStreet = String(order?.ship_street || '').trim();
  const shipCity = String(order?.ship_city || '').trim();
  const shipState = String(order?.ship_state || '').trim();
  const destZip = String(order?.ship_zip || ship_zip || '').trim();
  const cityStateZip = [
    [shipCity, shipState].filter(Boolean).join(', '),
    destZip,
  ]
    .filter(Boolean)
    .join(' ')
    .trim();
  const addressBlock = [buyerName, shipStreet, cityStateZip].filter(Boolean).join('\n');
  return {
    __tonevault_pirateship: 1,
    tonevault_origin: window.location.origin,
    order_id: order?.id || '',
    order_number: order?.order_number || '',
    marketplace_id: order?.marketplace_id || '',
    marketplace_name: order?.marketplace_name || order?.marketplace_id || '',
    item_id: item?.id || order?.item_id || '',
    sku: item?.sku || order?.item_sku || '',
    item_title: item?.title || order?.item_title || '',
    buyer_name: buyerName,
    buyer_email: buyerEmail,
    ship_street: shipStreet,
    ship_city: shipCity,
    ship_state: shipState,
    ship_zip: destZip,
    origin_zip: String(origin_zip || item?.origin_zip || state.data?.settings?.origin_zip || '').trim(),
    weight_lbs: safeW,
    weight_whole_lbs: wholeLbs,
    weight_oz: Math.max(0, wholeOz),
    length_in: Number.isFinite(safeL) && safeL > 0 ? safeL : 12,
    width_in: Number.isFinite(safeWi) && safeWi > 0 ? safeWi : 12,
    height_in: Number.isFinite(safeH) && safeH > 0 ? safeH : 6,
    declared_value: Number(order?.sale_price ?? item?.base_price ?? 0) || 0,
    address_block: addressBlock,
  };
}

function openCheckoutDialog(itemId = null, reservationId = null, marketplaceId = null, opts = {}) {
  const items = state.data.items;
  const mps = state.data.marketplaces;
  const activeItems = items.filter((i) => i.available_quantity > 0 || reservationId);
  const targetItem = items.find((i) => i.id === itemId) || activeItems[0] || items[0];
  const enabledMps = mps.filter((m) => m.enabled);
  const mpPool = enabledMps.length ? [...enabledMps] : [...mps];
  if (marketplaceId && !mpPool.some((m) => m.id === marketplaceId)) {
    const extraMp = mps.find((m) => m.id === marketplaceId);
    if (extraMp) mpPool.unshift(extraMp);
  }

  document.getElementById('chk-reservation-id').value = reservationId || '';
  const fieldValues = {
    'chk-sale-price': opts?.salePrice ? String(opts.salePrice) : '',
    'chk-buyer-name': opts?.buyerName || '',
    'chk-buyer-email': opts?.buyerEmail || '',
    'chk-addr': opts?.shipAddress || '',
    'chk-city': opts?.shipCity || '',
    'chk-state': opts?.shipState || '',
    'chk-zip': opts?.shipZip || '',
  };
  Object.entries(fieldValues).forEach(([id, val]) => {
    const el = document.getElementById(id);
    if (el) el.value = val;
  });

  document.getElementById('chk-item-id').innerHTML = items
    .map((i) => `<option value="${esc(i.id)}" ${i.id === targetItem?.id ? 'selected' : ''}>${esc(i.title)} (Avail: ${i.available_quantity})</option>`)
    .join('');
  document.getElementById('chk-marketplace-id').innerHTML = mpPool
    .map((m) => `<option value="${esc(m.id)}" ${m.id === marketplaceId ? 'selected' : ''}>${esc(m.name)}</option>`)
    .join('');
  document.getElementById('checkout-dialog').show();
}

let activeShipOrderId = null;

function openShipOrderDialog(orderId) {
  const o = (state.data?.orders || []).find((x) => x.id === orderId);
  if (!o) return;
  activeShipOrderId = orderId;
  const mpId = String(o.marketplace_id || '').toLowerCase();
  const mpName = o.marketplace_name || o.marketplace_id || 'Marketplace';
  const extId = String(o.external_order_id || '').trim();
  const supportsPush = ['reverb', 'ebay', 'etsy'].includes(mpId);
  const canPushRemote = supportsPush && Boolean(extId);

  const summaryEl = document.getElementById('ship-order-summary');
  if (summaryEl) {
    summaryEl.innerHTML = `<strong>${esc(o.order_number)}</strong> &bull; ${esc(o.item_title)}<br/>Buyer: ${esc(o.buyer_name)} &bull; Channel: <strong>${esc(mpName)}</strong>${extId ? ` (<span class="mono">#${esc(extId)}</span>)` : ''}`;
  }

  const carrierSel = document.getElementById('ship-carrier-select');
  if (carrierSel) {
    const rawCar = String(o.shipping_carrier || 'USPS').trim().toUpperCase();
    const matchOpt = Array.from(carrierSel.options).find((opt) => opt.value.toUpperCase() === rawCar);
    carrierSel.value = matchOpt ? matchOpt.value : 'USPS';
  }

  const trkInput = document.getElementById('ship-tracking-input');
  if (trkInput) {
    trkInput.value = o.tracking_is_real ? String(o.tracking_number || '') : '';
  }

  const pushRow = document.getElementById('ship-push-row');
  const pushChk = document.getElementById('ship-push-channel');
  const pushLbl = document.getElementById('ship-push-label');
  const manualNote = document.getElementById('ship-manual-note');
  const submitLbl = document.getElementById('ship-submit-label');

  if (canPushRemote) {
    if (pushRow) pushRow.style.display = 'flex';
    if (pushChk) pushChk.checked = true;
    if (pushLbl) pushLbl.textContent = `Push tracking to ${mpName} (#${extId}) & notify buyer automatically`;
    if (manualNote) {
      manualNote.style.display = 'none';
      manualNote.textContent = '';
    }
    if (submitLbl) submitLbl.textContent = 'Mark Shipped & Push Tracking';
  } else {
    if (pushRow) pushRow.style.display = 'none';
    if (pushChk) pushChk.checked = false;
    if (manualNote) {
      manualNote.style.display = 'block';
      manualNote.textContent = supportsPush
        ? `This ${mpName} order was recorded locally without a linked remote order ID. Saving marks it Shipped locally, updates the buyer receipt with your real tracking number, and enables 1-click Copy Tracking.`
        : `${mpName} does not provide a public tracking upload API. Saving marks it Shipped locally, updates the buyer receipt with your real tracking number, and enables 1-click Copy Tracking so you can paste it into ${mpName}.`;
    }
    if (submitLbl) submitLbl.textContent = 'Mark Shipped & Save Tracking';
  }

  const submitBtn = document.getElementById('btn-ship-submit');
  const cancelBtn = document.getElementById('btn-ship-cancel');
  if (submitBtn) submitBtn.disabled = false;
  if (cancelBtn) cancelBtn.disabled = false;
  document.getElementById('ship-order-dialog')?.show();
}

function buildCarrierTrackingUrl(carrier, trackingNumber) {
  const cleaned = String(trackingNumber || '').replace(/\s+/g, '');
  if (!cleaned) return '';
  const upper = cleaned.toUpperCase();
  if (upper.startsWith('REF-LOCAL-')) return '';
  const q = encodeURIComponent(cleaned);
  const c = String(carrier || '').trim().toLowerCase();

  if (/^1Z[A-Z0-9]{16}$/.test(upper)) {
    return `https://www.ups.com/track?tracknum=${q}`;
  }
  if (/^[A-Z]{2}\d{9}US$/.test(upper)) {
    return `https://tools.usps.com/go/TrackConfirmAction?tLabels=${q}`;
  }

  if (c.includes('fedex') || c.includes('fed ex')) {
    return `https://www.fedex.com/fedextrack/?trknbr=${q}`;
  }
  if (c.includes('dhl')) {
    return `https://www.dhl.com/us-en/home/tracking.html?tracking-id=${q}`;
  }
  if (c.includes('ontrac') || c.includes('lasership')) {
    return `https://www.ontrac.com/tracking/?number=${q}`;
  }
  if (c.includes('canada')) {
    return `https://www.canadapost-postescanada.ca/track-reperage/en#/search?searchFor=${q}`;
  }

  const hasUsps = c.includes('usps') || c.includes('postal') || c.includes('stamps');
  const hasUps = /(?:^|[^a-z])ups/.test(c);
  if (hasUsps && !hasUps) {
    return `https://tools.usps.com/go/TrackConfirmAction?tLabels=${q}`;
  }
  if (hasUps && !hasUsps) {
    return `https://www.ups.com/track?tracknum=${q}`;
  }

  if (/^(?:420\d{5})?9[2-5]\d{18,22}$/.test(upper)) {
    return `https://tools.usps.com/go/TrackConfirmAction?tLabels=${q}`;
  }

  return `https://parcelsapp.com/en/tracking/${q}`;
}

function renderOrders() {
  const orders = state.data.orders;
  const qaMode = isQaDebugMode();
  const cards = orders.length
    ? orders
        .map((o) => {
          const extId = String(o.external_order_id || '').trim();
          const extUrl = String(o.external_order_url || '').trim();
          const hasSafeExtUrl = /^https?:\/\//i.test(extUrl);
          const isRealTracking = Boolean(o.tracking_is_real);
          const isShipped = String(o.fulfillment_status || 'unshipped').toLowerCase() === 'shipped';
          const shippedDateStr = o.shipped_at ? new Date(Number(o.shipped_at) * 1000).toLocaleDateString() : '';
          const mpId = String(o.marketplace_id || '').toLowerCase();
          const mpName = o.marketplace_name || o.marketplace_id || 'Marketplace';
          const canPushRemote = ['reverb', 'ebay', 'etsy'].includes(mpId) && Boolean(extId);
          const extBadge = extId
            ? `<span class="badge badge-secondary mono">${esc(mpName)} #${esc(extId)}</span>`
            : '';
          const fulfillmentBadge = isShipped
            ? `<span class="badge badge-success">Shipped${shippedDateStr ? ` &bull; ${esc(shippedDateStr)}` : ''}</span>`
            : `<span class="badge badge-warning">Awaiting Shipment</span>`;
          const rawTrackingUrl = isRealTracking
            ? (String(o.tracking_url || '').trim() || buildCarrierTrackingUrl(o.shipping_carrier, o.tracking_number))
            : '';
          const safeTrackingUrl = /^https:\/\//i.test(rawTrackingUrl) ? rawTrackingUrl : '';
          const trackingNumHtml = safeTrackingUrl
            ? `<a class="listing-link order-tracking-link" href="${esc(safeTrackingUrl)}" target="_blank" rel="noopener" title="Track shipment on ${esc(o.shipping_carrier || 'carrier')}"><strong>${esc(o.tracking_number)}</strong><span class="material-symbols-rounded" aria-hidden="true" style="font-size:13px;">open_in_new</span></a>`
            : `<strong>${esc(o.tracking_number)}</strong>`;
          const trackingHtml = isRealTracking
            ? `<div class="mono" style="font-size:12px;margin-top:4px;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <span>Carrier Tracking (${esc(o.shipping_carrier || 'Carrier')}): ${trackingNumHtml}</span>
                <span class="badge badge-success" style="font-size:10px;">Verified from ${esc(mpName)}</span>
                <button type="button" class="btn-link-pill btn-copy-tracking" data-tracking="${esc(o.tracking_number)}" data-carrier="${esc(o.shipping_carrier || 'Carrier')}" style="height:24px;padding:0 9px;font-size:11px;" title="Copy tracking number to clipboard to paste into Facebook Messenger, Sweetwater GX, Mercari, etc."><span class="material-symbols-rounded" aria-hidden="true" style="font-size:14px;">content_copy</span>Copy Tracking</button>
              </div>`
            : `<div class="mono" style="font-size:12px;margin-top:4px;color:var(--md-sys-color-on-surface-variant);">
                Ref #: ${esc(o.tracking_number)} <span style="font-family:inherit;">(No paid carrier label yet — buy official postage on ${esc(mpName)} or Pirate Ship)</span>
              </div>`;
          const officialLabelBtn = hasSafeExtUrl
            ? `<a class="btn-link-pill btn-link-pill-primary" href="${esc(extUrl)}" target="_blank" rel="noopener"><span class="material-symbols-rounded" aria-hidden="true">open_in_new</span>Open Order &amp; Get Label on ${esc(mpName)}</a>`
            : '';
          const pirateShipOrderBtn = `<a class="btn-link-pill ${hasSafeExtUrl ? 'btn-link-pill-tonal' : 'btn-link-pill-primary'} btn-order-pirateship" data-order="${esc(o.id)}" href="https://ship.pirateship.com/" target="_blank" rel="noopener" title="Copies buyer address &amp; boxed dimensions for Pirate Ship Chrome Extension Auto-Fill, then opens Pirate Ship"><span class="material-symbols-rounded" aria-hidden="true">open_in_new</span>Buy Label on Pirate Ship</a>`;
          const shipBtnLabel = isShipped
            ? 'Update Tracking'
            : canPushRemote
              ? 'Mark Shipped & Push Tracking'
              : 'Mark Shipped & Add Tracking';
          const qaRefLabelBtns = qaMode
            ? `<a class="btn-link-pill btn-link-pill-tonal" href="/api/orders/${esc(o.id)}/materials/label.pdf" target="_blank" rel="noopener" title="QA/Debug offline reference label only — not valid paid postage"><span class="material-symbols-rounded" aria-hidden="true">picture_as_pdf</span>Ref Label PDF (Not Postage)</a>
               <a class="btn-link-pill" href="/api/orders/${esc(o.id)}/materials/label.html" target="_blank" rel="noopener" title="QA/Debug offline reference label only — not valid paid postage"><span class="material-symbols-rounded" aria-hidden="true">print</span>Print Ref Label</a>`
            : '';
          const qaEmailBtns = qaMode
            ? `<md-filled-button class="btn-preview-email" data-order="${esc(o.id)}" style="--md-filled-button-container-height:34px;"><md-icon slot="icon">mail</md-icon>Preview Email Receipt</md-filled-button>
               <a class="btn-link-pill" href="/api/orders/${esc(o.id)}/materials/email.eml" download><span class="material-symbols-rounded" aria-hidden="true">download</span>.EML</a>`
            : '';
          const buyerEmailPart = o.buyer_email ? ` (${esc(o.buyer_email)})` : '';
          const shipToParts = [o.ship_city, o.ship_state, o.ship_zip].filter((p) => String(p || '').trim()).join(' ');
          return `
          <div class="m3-card">
            <div class="card-top">
              <div>
                <div class="mp-title-row">
                  <span class="mp-name">${esc(o.order_number)}</span>
                  <span class="badge badge-primary">${esc(mpName)}</span>
                  ${extBadge}
                  ${fulfillmentBadge}
                  <span class="badge badge-success">Net Payout: ${money(o.net_payout)}</span>
                </div>
                <div style="font-size:13px;margin-top:4px;"><strong>${esc(o.item_title)}</strong> (${esc(o.item_sku)})</div>
                <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-top:4px;">
                  Buyer: ${esc(o.buyer_name || 'Buyer')}${buyerEmailPart}${shipToParts ? ` &bull; Ship To: ${esc(shipToParts)}` : ''}
                </div>
              </div>
            </div>

            <div class="fee-box">
              <div>Sale: <strong>${money(o.sale_price)}</strong> + Buyer Shipping: <strong>${money(o.buyer_shipping_paid)}</strong> &bull;
              Marketplace Fees: <strong style="color:var(--md-sys-color-error);">-${money(o.marketplace_fee_total)}</strong> &bull;
              Est. Shipping (${esc(o.shipping_provider)}): <strong>-${money(o.shipping_cost)}</strong>
              (Saved ${money(o.shipping_savings_vs_default)} vs default)</div>
              ${trackingHtml}
            </div>

            <div class="btn-row">
              ${officialLabelBtn}
              ${pirateShipOrderBtn}
              <md-filled-tonal-button class="btn-ship-order" data-order="${esc(o.id)}" style="--md-filled-tonal-button-container-height:34px;"><md-icon slot="icon">local_shipping</md-icon>${esc(shipBtnLabel)}</md-filled-tonal-button>
              ${qaRefLabelBtns}
              <a class="btn-link-pill btn-link-pill-tonal" href="/api/orders/${esc(o.id)}/materials/insert.pdf" target="_blank" rel="noopener"><span class="material-symbols-rounded" aria-hidden="true">description</span>Insert PDF</a>
              <a class="btn-link-pill btn-link-pill-tonal" href="/api/orders/${esc(o.id)}/materials/receipt.pdf" target="_blank" rel="noopener"><span class="material-symbols-rounded" aria-hidden="true">receipt</span>Receipt PDF</a>
              ${qaEmailBtns}
            </div>
          </div>`;
        })
        .join('')
    : `<div class="m3-card">No orders completed yet. Click <strong>Record Sale &amp; Generate Materials</strong> to record an order and generate packing inserts and buyer-safe receipts.</div>`;

  document.getElementById('panel-orders').innerHTML = `
    <div class="section-header">
      <div>
        <h2>Completed Orders &amp; Fulfillment Materials</h2>
        <div class="section-sub">Synced channel orders include a 1-click link to buy/print official postage on Reverb, eBay, Etsy, or Pirate Ship (auto-filled via <a class="listing-link" href="/api/extensions/sellanything-extension.zip" download="sellanything-extension.zip">SellAnything Chrome Extension v1.4</a>), one-click tracking push &amp; buyer notification, packing inserts, and buyer-safe itemized receipts.</div>
      </div>
      <div class="btn-row" style="margin-top:0;">
        <a id="btn-download-ext-orders" class="btn-link-pill btn-link-pill-tonal" href="/api/extensions/sellanything-extension.zip" download="sellanything-extension.zip" style="height:36px;padding:0 14px;" title="Download SellAnything Chrome Extension v1.4 (.zip) for Pirate Ship &amp; FB Marketplace auto-fill">
          <span class="material-symbols-rounded" aria-hidden="true">extension</span>
          Download SellAnything Extension (v1.4)
        </a>
        <md-filled-button id="btn-new-order">
          <md-icon slot="icon">point_of_sale</md-icon>
          Record Sale &amp; Generate Materials
        </md-filled-button>
      </div>
    </div>
    <div style="display:flex;flex-direction:column;gap:14px;">${cards}</div>
  `;

  document.getElementById('btn-new-order').onclick = () => openCheckoutDialog();
  document.querySelectorAll('.btn-ship-order').forEach((b) => {
    b.addEventListener('click', () => openShipOrderDialog(b.dataset.order));
  });
  document.querySelectorAll('.btn-order-pirateship').forEach((a) => {
    a.addEventListener('click', () => {
      const ord = (state.data?.orders || []).find((x) => x.id === a.dataset.order);
      if (!ord) return;
      const item = (state.data?.items || []).find((i) => i.id === ord.item_id || i.sku === ord.item_sku) || null;
      const payload = buildPirateShipPayload({ order: ord, item });
      copyTextToClipboard(JSON.stringify(payload, null, 2))
        .then(() => {
          showSnackbar(
            `Copied ${ord.order_number} Ship-To & box (${payload.weight_whole_lbs} lb ${payload.weight_oz} oz, ${payload.length_in}x${payload.width_in}x${payload.height_in}") — click "Auto-Fill Single Label" in Pirate Ship.`
          );
        })
        .catch(() => {});
    });
  });
  document.querySelectorAll('.btn-copy-tracking').forEach((b) => {
    b.addEventListener('click', async () => {
      const trk = b.dataset.tracking || '';
      const carrier = b.dataset.carrier || 'Carrier';
      try {
        await copyTextToClipboard(trk);
        showSnackbar(`Copied ${carrier} tracking ${trk} to clipboard.`);
      } catch (err) {
        showSnackbar(err.message || 'Could not copy tracking number.', true);
      }
    });
  });
  document.querySelectorAll('.btn-preview-email').forEach((b) => {
    b.addEventListener('click', async () => {
      const html = await fetch(`/api/orders/${b.dataset.order}/materials/email.html`).then((r) => r.text());
      document.getElementById('email-preview-body').innerHTML = `<iframe style="width:100%;height:420px;border:none;border-radius:12px;" srcdoc="${esc(html)}"></iframe>`;
      document.getElementById('email-preview-dialog').show();
    });
  });
}

function renderOffers() {
  const recs = state.data.offer_recommendations || [];
  const camps = state.data.offer_campaigns || [];
  const qaMode = isQaDebugMode();

  const recCards = recs.length
    ? recs
        .map((r) => {
          const rec = r.recommended;
          const isPrompt = r.should_prompt;
          const statusBadge = isPrompt
            ? `<span class="badge badge-success">${esc(rec?.action_label || 'Action Ready')}</span>`
            : `<span class="badge badge-secondary">Live Listing &bull; #${esc(r.external_listing_id || '')}</span>`;
          return `
            <div class="m3-card ${isPrompt ? 'enabled-card' : ''}" style="margin-bottom:14px;">
              <div class="card-top">
                <div>
                  <div class="mp-title-row">
                    <span class="mp-name">${esc(r.title)}</span>
                    <span class="badge badge-primary">${esc(r.marketplace_name)}</span>
                    <span class="badge badge-secondary">SKU: ${esc(r.sku)}</span>
                    ${statusBadge}
                  </div>
                  <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-top:6px;">
                    Current Price: <strong>${money(r.current_price)}</strong> &bull;
                    Listed: <strong>${r.days_listed}d</strong> &bull;
                    Price Stable: <strong>${r.hours_since_price_change}h</strong> &bull;
                    Watchers: <strong>${r.watchers_count}</strong> &bull;
                    Views: <strong>${r.views_count}</strong>
                    ${r.marketplace_id === 'ebay' ? `&bull; eBay Eligible Buyers: <strong>${r.ebay_eligible_buyers}</strong>` : ''}
                  </div>
                </div>
                ${qaMode ? `
                <md-outlined-button class="btn-edit-eng" data-item="${esc(r.item_id)}" data-mp="${esc(r.marketplace_id)}">
                  <md-icon slot="icon">analytics</md-icon>
                  Update Insights (QA)
                </md-outlined-button>` : ''}
              </div>

              ${rec ? `
              <div class="fee-box">
                <div class="fee-headline">
                  <span><strong>${esc(rec.action_label)}</strong> &rarr; ${money(rec.new_price)} (-${rec.discount_pct}%)</span>
                  <span class="badge ${rec.eligible_now ? 'badge-success' : 'badge-secondary'}">${rec.eligible_now ? 'Eligible Now' : 'Cooldown'}</span>
                </div>
                <div style="font-size:12px;margin-top:4px;">${esc(rec.eligibility_note)}</div>
              </div>` : ''}

              <div class="btn-row">
                ${r.marketplace_id === 'reverb' ? `
                  <md-filled-button class="btn-dispatch-offer"
                    data-item="${esc(r.item_id)}"
                    data-mp="reverb"
                    data-action="reverb_price_drop"
                    data-discount="5">
                    <md-icon slot="icon">trending_down</md-icon>
                    5% Price Drop (${money(r.current_price * 0.95)})
                  </md-filled-button>
                  <md-filled-tonal-button class="btn-dispatch-offer"
                    data-item="${esc(r.item_id)}"
                    data-mp="reverb"
                    data-action="reverb_price_drop"
                    data-discount="10">
                    <md-icon slot="icon">trending_down</md-icon>
                    10% Price Drop (${money(r.current_price * 0.90)})
                  </md-filled-tonal-button>
                  <md-outlined-button class="btn-dispatch-offer"
                    data-item="${esc(r.item_id)}"
                    data-mp="reverb"
                    data-action="reverb_enable_offers"
                    data-discount="0"
                    title="Sets offers_enabled=true on your Reverb listing so buyers can submit offers (Reverb's public API does not send seller-initiated private offers to watchers).">
                    <md-icon slot="icon">handshake</md-icon>
                    Enable Buyer Offers on Reverb
                  </md-outlined-button>
                  ${r.reverb_insights_url ? `<a class="btn-link-pill" href="${esc(r.reverb_insights_url)}" target="_blank" rel="noopener" title="Send private watcher offers directly inside Reverb's seller dashboard"><span class="material-symbols-rounded" aria-hidden="true">open_in_new</span>Reverb Seller Dashboard</a>` : ''}
                ` : `
                  <md-filled-button class="btn-dispatch-offer"
                    data-item="${esc(r.item_id)}"
                    data-mp="ebay"
                    data-action="ebay_send_offer"
                    data-discount="10">
                    <md-icon slot="icon">campaign</md-icon>
                    Send 10% eBay Offer (${money(r.current_price * 0.90)})
                  </md-filled-button>
                  <md-outlined-button class="btn-dispatch-offer"
                    data-item="${esc(r.item_id)}"
                    data-mp="ebay"
                    data-action="ebay_price_drop"
                    data-discount="5">
                    5% eBay Price Drop (${money(r.current_price * 0.95)})
                  </md-outlined-button>
                  <md-outlined-button class="btn-dispatch-offer"
                    data-item="${esc(r.item_id)}"
                    data-mp="ebay"
                    data-action="ebay_price_drop"
                    data-discount="10">
                    10% eBay Price Drop (${money(r.current_price * 0.90)})
                  </md-outlined-button>
                `}
              </div>
            </div>
          `;
        })
        .join('')
    : `<div class="m3-card">No live published <strong>Reverb</strong> or <strong>eBay</strong> listings found yet. Connect &amp; publish a listing to Reverb or eBay first to run live Price Drops or eBay Negotiation Offers.</div>`;

  const campRows = camps.length
    ? camps
        .map(
          (c) => `
          <tr>
            <td class="mono">${new Date(c.created_at * 1000).toLocaleString()}</td>
            <td><strong>${esc(c.sku)}</strong> &bull; ${esc(c.marketplace_name)}</td>
            <td><span class="badge badge-primary">${esc(c.action_type)}</span></td>
            <td>${money(c.old_price)} &rarr; <strong>${money(c.new_price)}</strong>${Number(c.discount_pct || 0) > 0 ? ` (-${c.discount_pct}%)` : ''}</td>
            <td><span class="badge badge-secondary">${esc(c.status)}</span></td>
          </tr>`
        )
        .join('')
    : '<tr><td colspan="5">No live Offers or Price Drops dispatched yet.</td></tr>';

  document.getElementById('panel-offers').innerHTML = `
    <div class="section-header">
      <div>
        <h2>Reverb &amp; eBay Live Offers &amp; Price Drops</h2>
        <div class="section-sub">Shows only real published Reverb &amp; eBay listings. Run live 5%/10% Price Drops, enable Buyer Offers on Reverb, or send private eBay Negotiation API offers to interested buyers.</div>
      </div>
    </div>
    ${recCards}
    <div class="m3-card" style="margin-top:16px;">
      <h3 style="margin:0;">Dispatched Offers &amp; Price Drops History</h3>
      <div class="channel-table-wrap">
        <table class="m3-table">
          <thead><tr><th>Time</th><th>Item &amp; Channel</th><th>Action</th><th>Price Change</th><th>Status</th></tr></thead>
          <tbody>${campRows}</tbody>
        </table>
      </div>
    </div>
  `;

  document.querySelectorAll('.btn-dispatch-offer').forEach((b) => {
    b.addEventListener('click', async () => {
      try {
        const res = await api('/api/offers/dispatch', {
          method: 'POST',
          body: JSON.stringify({
            item_id: b.dataset.item,
            marketplace_id: b.dataset.mp,
            action_type: b.dataset.action,
            discount_pct: Number(b.dataset.discount),
          }),
        });
        state.data = res.state;
        renderAll();
        const remote = res.remote_result || {};
        const note = remote.note ? ` ${remote.note}` : '';
        showSnackbar(
          `${res.action_type}: ${money(res.old_price)} → ${money(res.new_price)}. Remote: ${remote.pushed ? 'Live API Updated' : 'Saved Locally (' + (remote.reason || remote.error || 'ok') + ')'}${note}`,
          Boolean(remote.error)
        );
      } catch (err) {
        showSnackbar(err.message, true);
      }
    });
  });

  document.querySelectorAll('.btn-edit-eng').forEach((b) => {
    b.addEventListener('click', () => {
      const rec = recs.find((x) => x.item_id === b.dataset.item && x.marketplace_id === b.dataset.mp);
      if (!rec) return;
      document.getElementById('eng-dialog-title').textContent = `Insights & Engagement (QA) — ${rec.sku} (${rec.marketplace_name})`;
      document.getElementById('eng-item-id').value = rec.item_id;
      document.getElementById('eng-mp-id').value = rec.marketplace_id;
      document.getElementById('eng-watchers').value = rec.watchers_count;
      document.getElementById('eng-views').value = rec.views_count;
      document.getElementById('eng-eligible').value = rec.ebay_eligible_buyers;
      document.getElementById('eng-days').value = rec.days_listed;
      document.getElementById('eng-hours').value = rec.hours_since_price_change;
      document.getElementById('engagement-dialog').show();
    });
  });
}

// Wire static shell controls
document.querySelectorAll('.rail-item').forEach((btn) => {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});

document.getElementById('btn-theme-toggle').addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  applyTheme(next, true);
});

document.getElementById('btn-run-poller').addEventListener('click', async () => {
  const res = await api('/api/poller/run', { method: 'POST', body: '{}' });
  state.data = res.state;
  renderAll();
  const liveCount = res.live_orders?.processed?.length || 0;
  const pollErrors = res.live_orders?.errors || [];
  const summary = `Poll complete: ${liveCount} live orders/holds, ${res.attribute_changes.length} attr edits, ${res.expired_holds.length} expired holds.`;
  if (pollErrors.length) {
    const errText = pollErrors.map((e) => `${e.marketplace_id}: ${e.error}`).join(' | ');
    showSnackbar(`${summary} Errors: ${errText}`, true);
  } else {
    showSnackbar(summary);
  }
});

document.getElementById('btn-eng-cancel').addEventListener('click', () => document.getElementById('engagement-dialog').close());
document.getElementById('btn-eng-save').addEventListener('click', async () => {
  try {
    const res = await api('/api/offers/engagement', {
      method: 'POST',
      body: JSON.stringify({
        item_id: document.getElementById('eng-item-id').value,
        marketplace_id: document.getElementById('eng-mp-id').value,
        watchers_count: Number(document.getElementById('eng-watchers').value || 0),
        views_count: Number(document.getElementById('eng-views').value || 0),
        ebay_eligible_buyers: Number(document.getElementById('eng-eligible').value || 0),
        days_listed_override: Number(document.getElementById('eng-days').value || 0),
        hours_since_price_change_override: Number(document.getElementById('eng-hours').value || 0),
      }),
    });
    document.getElementById('engagement-dialog').close();
    state.data = res.state;
    renderAll();
    showSnackbar('Updated engagement & recalculated optimal Gross-Sales recommendations.');
  } catch (err) {
    showSnackbar(err.message, true);
  }
});

document.getElementById('btn-open-new-item').addEventListener('click', () => openItemDialog(null));
document.getElementById('btn-item-cancel').addEventListener('click', () => document.getElementById('item-dialog').close());
document.getElementById('btn-disclosure-cancel').addEventListener('click', () => document.getElementById('fee-disclosure-dialog').close());
document.getElementById('btn-pricing-close').addEventListener('click', () => document.getElementById('pricing-dialog').close());
document.getElementById('btn-ext-cancel').addEventListener('click', () => document.getElementById('ext-edit-dialog').close());
document.getElementById('btn-chk-cancel').addEventListener('click', () => document.getElementById('checkout-dialog').close());
document.getElementById('btn-ship-cancel')?.addEventListener('click', () => document.getElementById('ship-order-dialog').close());
document.getElementById('btn-ship-submit')?.addEventListener('click', async () => {
  if (!activeShipOrderId) return;
  const carrier = (document.getElementById('ship-carrier-select')?.value || 'USPS').trim();
  const trackingNumber = (document.getElementById('ship-tracking-input')?.value || '').trim();
  if (!trackingNumber) {
    showSnackbar('Please enter a tracking number before marking shipped.', true);
    return;
  }
  const pushRow = document.getElementById('ship-push-row');
  const pushChk = document.getElementById('ship-push-channel');
  const pushToMarketplace = Boolean(pushChk?.checked && pushRow && pushRow.style.display !== 'none');

  const submitBtn = document.getElementById('btn-ship-submit');
  const cancelBtn = document.getElementById('btn-ship-cancel');
  const submitLbl = document.getElementById('ship-submit-label');
  const prevLabel = submitLbl ? submitLbl.textContent : 'Mark Shipped';
  if (submitBtn) submitBtn.disabled = true;
  if (cancelBtn) cancelBtn.disabled = true;
  if (submitLbl) submitLbl.textContent = pushToMarketplace ? 'Pushing Tracking...' : 'Saving...';

  try {
    const res = await api(`/api/orders/${encodeURIComponent(activeShipOrderId)}/ship`, {
      method: 'POST',
      body: JSON.stringify({
        carrier,
        tracking_number: trackingNumber,
        push_to_marketplace: pushToMarketplace,
        send_notification: true,
      }),
    });
    document.getElementById('ship-order-dialog').close();
    state.data = res.state;
    renderAll();
    const rp = res.remote_push || {};
    if (rp.pushed) {
      showSnackbar(rp.message || `Marked order shipped & pushed ${carrier} ${trackingNumber}.`);
    } else if (rp.reason === 'upstream_error' || rp.reason === 'demo_item_blocked' || rp.reason === 'not_authenticated') {
      showSnackbar(rp.message || rp.error || 'Marked shipped locally, but remote push failed.', true);
    } else {
      showSnackbar(`Marked ${res.order?.order_number || 'order'} Shipped (${carrier} ${trackingNumber}) & updated buyer receipt.`);
    }
  } catch (err) {
    showSnackbar(err.message || 'Failed to mark order shipped.', true);
  } finally {
    if (submitBtn) submitBtn.disabled = false;
    if (cancelBtn) cancelBtn.disabled = false;
    if (submitLbl) submitLbl.textContent = prevLabel;
  }
});
document.getElementById('btn-email-close').addEventListener('click', () => document.getElementById('email-preview-dialog').close());
document.getElementById('btn-import-cancel').addEventListener('click', () => document.getElementById('import-dialog').close());
document.getElementById('btn-auth-close').addEventListener('click', () => document.getElementById('auth-dialog').close());
document.getElementById('btn-sku-del-cancel').addEventListener('click', () => document.getElementById('sku-delete-dialog').close());
document.getElementById('btn-bulk-edit-cancel').addEventListener('click', () => document.getElementById('bulk-edit-dialog').close());
document.getElementById('btn-intense-del-cancel').addEventListener('click', () => document.getElementById('intense-delete-dialog').close());
document.getElementById('item-form')?.addEventListener('submit', (e) => e.preventDefault());

// Guard Material Web <md-dialog> against closing when drag-selecting text across a field/dialog edge
// or accidentally clicking the backdrop scrim on form/confirmation dialogs.
(function hardenMaterialDialogs() {
  let pointerDownInDialog = false;
  let pointerDownX = 0;
  let pointerDownY = 0;
  let wasPointerDrag = false;
  let recentEscapeAt = 0;
  let inClickDispatch = false;

  const isInsideDialogContainer = (dialog, clientX, clientY, eventPath) => {
    const container = dialog?.shadowRoot?.querySelector('.container');
    if (container) {
      if (Array.isArray(eventPath) && eventPath.includes(container)) return true;
      const r = container.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        return clientX >= r.left && clientX <= r.right && clientY >= r.top && clientY <= r.bottom;
      }
    }
    return false;
  };

  document.addEventListener(
    'keydown',
    (e) => {
      if (e.key === 'Escape') recentEscapeAt = Date.now();
    },
    true
  );

  document.addEventListener(
    'pointerdown',
    (e) => {
      pointerDownX = e.clientX;
      pointerDownY = e.clientY;
      wasPointerDrag = false;
      const openDialog = document.querySelector('md-dialog[open]');
      pointerDownInDialog = openDialog
        ? isInsideDialogContainer(openDialog, e.clientX, e.clientY, e.composedPath?.() || [])
        : false;
    },
    true
  );

  document.addEventListener(
    'pointermove',
    (e) => {
      if (e.buttons > 0) {
        if (Math.abs(e.clientX - pointerDownX) > 3 || Math.abs(e.clientY - pointerDownY) > 3) {
          wasPointerDrag = true;
        }
      }
    },
    true
  );

  document.addEventListener(
    'pointerup',
    (e) => {
      if (Math.abs(e.clientX - pointerDownX) > 3 || Math.abs(e.clientY - pointerDownY) > 3) {
        wasPointerDrag = true;
      }
    },
    true
  );

  document.addEventListener(
    'click',
    () => {
      inClickDispatch = true;
      queueMicrotask(() => {
        inClickDispatch = false;
      });
    },
    true
  );

  const FORM_DIALOG_IDS = new Set([
    'item-dialog',
    'pricing-dialog',
    'ext-edit-dialog',
    'checkout-dialog',
    'auth-dialog',
    'import-dialog',
    'bulk-edit-dialog',
    'engagement-dialog',
    'fee-disclosure-dialog',
    'sku-delete-dialog',
    'intense-delete-dialog',
    'fb-personal-dialog',
    'fb-sync-links-dialog',
    'folder-dialog',
    'folder-delete-dialog',
  ]);

  document.querySelectorAll('md-dialog').forEach((dlg) => {
    dlg.addEventListener('cancel', (e) => {
      if (dlg.id === 'item-dialog' && document.getElementById('btn-item-save')?.disabled) {
        e.preventDefault();
        return;
      }
      const isEscape = Date.now() - recentEscapeAt < 150 && !inClickDispatch;
      if (isEscape) return;
      if (pointerDownInDialog || wasPointerDrag || FORM_DIALOG_IDS.has(dlg.id)) {
        e.preventDefault();
      }
    });
  });
})();

async function copyTextToClipboard(text) {
  const val = String(text ?? '');
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(val);
      return true;
    } catch (_) {
      // Fallback below
    }
  }
  const ta = document.createElement('textarea');
  ta.value = val;
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  const ok = document.execCommand('copy');
  ta.remove();
  if (!ok) {
    throw new Error('Clipboard write blocked by browser permissions.');
  }
  return true;
}

function formatFbPriceInput(priceVal) {
  const num = Number(priceVal);
  if (!Number.isFinite(num)) return '';
  return Number.isInteger(num) ? String(num) : num.toFixed(2).replace(/\.00$/, '');
}

function openFacebookPersonalModal(itemId) {
  const item = (state.data?.items || []).find((i) => i.id === itemId);
  if (!item) return;
  const fb = item.fb_personal_listing || {};
  const fbpChannel = (item.channels || []).find((c) => c.marketplace_id === 'facebook_personal');
  const existingLiveUrl = fbpChannel?.is_live_remote ? fbpChannel.listing_url || '' : '';

  const titleVal = fb.title || item.title || '';
  const priceNum = Number(fb.price ?? item.base_price);
  const pricePlain = formatFbPriceInput(priceNum);
  const priceDisplay = Number.isFinite(priceNum) ? `$${priceNum.toFixed(2)} (copies "${pricePlain}")` : '';
  const descVal = fb.description || item.title || '';
  const brandVal = fb.brand || item.brand || '';
  const zipVal = fb.location_zip || item.origin_zip || '';
  const categoryVal = fb.category || 'Musical Instruments';
  const conditionVal = fb.condition || item.condition || '';
  const boxedVal = fb.boxed_dimensions || '';
  const photoUrls = (fb.photo_urls || item.image_urls || []).filter((u) => /^https:\/\//i.test(String(u || '')));

  const extPayload = {
    __tonevault_fb: 1,
    tonevault_origin: window.location.origin,
    item_id: item.id,
    sku: item.sku,
    title: titleVal,
    price: Number.isFinite(priceNum) ? Number(priceNum.toFixed(2)) : 0,
    category: categoryVal,
    condition: conditionVal,
    brand: brandVal,
    model: fb.model || item.model || '',
    description: descVal,
    location_zip: zipVal,
    boxed_dimensions: boxedVal,
    photo_urls: photoUrls,
  };

  const fields = [
    { key: 'title', label: 'Title', display: titleVal, copyVal: titleVal, wide: true },
    { key: 'price', label: 'Price', display: priceDisplay, copyVal: pricePlain, wide: false },
    ...(brandVal ? [{ key: 'brand', label: 'Brand', display: brandVal, copyVal: brandVal, wide: false }] : []),
    ...(zipVal ? [{ key: 'location_zip', label: 'Location ZIP', display: zipVal, copyVal: zipVal, wide: false }] : []),
    { key: 'description', label: 'Description', display: descVal, copyVal: descVal, wide: true },
  ];

  const fieldRowsHtml = `<div class="fb-helper-fields-grid">${fields
    .map(
      (f) => `
      <div class="fb-helper-field-row${f.wide ? ' span-2' : ''}" data-fb-row="${esc(f.key)}">
        <div style="min-width:0;">
          <div class="fb-helper-field-label">${esc(f.label)}</div>
          <div class="fb-helper-field-val">${esc(f.display)}</div>
        </div>
        <md-filled-tonal-button class="btn-fb-copy-field" data-fb-field="${esc(f.key)}" style="--md-filled-tonal-button-container-height:28px;">
          <md-icon slot="icon">content_copy</md-icon>
          Copy
        </md-filled-tonal-button>
      </div>`
    )
    .join('')}</div>`;

  const thumbsHtml = photoUrls.length
    ? `<div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">
         Download the ZIP, double-click to unzip, then drag all photos at once into Facebook Marketplace's photo uploader.
       </div>
       <div class="fb-helper-thumbs">${photoUrls
        .map(
          (u, idx) =>
            `<a href="${esc(u)}" target="_blank" rel="noopener" title="Open Photo #${idx + 1}">
               <img class="fb-helper-thumb" src="${esc(u)}" alt="Photo ${idx + 1}" loading="lazy" />
             </a>`
        )
        .join('')}</div>`
    : '';

  const dlg = document.getElementById('fb-personal-dialog');
  document.getElementById('fb-personal-dialog-title').textContent = `Post to Facebook Marketplace (Personal) — ${item.sku}`;
  const bodyEl = document.getElementById('fb-personal-dialog-body');

  bodyEl.innerHTML = `
    <div class="fb-helper-section fb-helper-ext-banner">
      <div class="fb-helper-section-title">
        <span>Fast Path: SellAnything Chrome Extension Auto-Fill</span>
        <a href="/api/extensions/sellanything-extension.zip" download="sellanything-extension.zip" class="listing-link" style="font-size:12px;">
          Download SellAnything Extension (.zip)
        </a>
      </div>
      <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-bottom:8px;">
        Copies structured JSON for the SellAnything Chrome extension to auto-fill Title, Price, Description, Category &amp; Condition in one click.
      </div>
      <div class="btn-row">
        <md-filled-button id="btn-fb-copy-ext-payload" style="--md-filled-button-container-height:34px;">
          <md-icon slot="icon">bolt</md-icon>
          1. Copy for Extension
        </md-filled-button>
        <a class="btn-link-pill" href="https://www.facebook.com/marketplace/create/item" target="_blank" rel="noopener">
          <span class="material-symbols-rounded" aria-hidden="true">open_in_new</span>
          2. Open FB Create Page
        </a>
      </div>
      <details style="margin-top:6px;font-size:12px;color:var(--md-sys-color-on-surface-variant);">
        <summary style="cursor:pointer;font-weight:600;color:var(--md-sys-color-primary);">One-time 30-second Chrome setup</summary>
        <ol style="margin:6px 0 0 18px;padding:0;line-height:1.5;">
          <li>Click <strong>Download SellAnything Extension (.zip)</strong> above and unzip it.</li>
          <li>Open <code>chrome://extensions</code> and enable <strong>Developer mode</strong> (top right).</li>
          <li>Click <strong>Load unpacked</strong> and select the unzipped <code>sellanything-extension</code> folder.</li>
          <li>On <code>facebook.com/marketplace/create/item</code>, click the <strong>SellAnything</strong> extension icon and hit <strong>Auto-Fill Facebook Form</strong>.</li>
        </ol>
      </details>
    </div>

    <div class="fb-helper-section">
      <div class="fb-helper-section-title" style="${photoUrls.length ? '' : 'margin-bottom:0;'}">
        <span>Step 1 — Photos (${photoUrls.length})${photoUrls.length ? '' : ' <span style="font-weight:400;color:var(--md-sys-color-on-surface-variant);">&bull; No photo URLs saved on this SKU yet</span>'}</span>
        <md-filled-tonal-button id="btn-fb-download-photos" ${photoUrls.length ? '' : 'disabled'} style="--md-filled-tonal-button-container-height:30px;">
          <md-icon slot="icon">folder_zip</md-icon>
          Download Photos (.zip)
        </md-filled-tonal-button>
      </div>
      ${thumbsHtml}
    </div>

    <div class="fb-helper-section">
      <div class="fb-helper-section-title">
        <span>Step 2 — Field-by-Field Copy (Works in Any Browser)</span>
        <span style="font-size:11px;font-weight:500;color:var(--md-sys-color-on-surface-variant);">Click Copy &rarr; paste into Facebook</span>
      </div>
      ${fieldRowsHtml}
      <div class="fb-helper-chips">
        <span class="fb-helper-chip"><strong>Category:</strong> ${esc(categoryVal)}</span>
        <span class="fb-helper-chip"><strong>Condition:</strong> ${esc(conditionVal)}</span>
        ${boxedVal ? `<span class="fb-helper-chip"><strong>Boxed size:</strong> ${esc(boxedVal)}</span>` : ''}
      </div>
    </div>

    <div class="fb-helper-section" style="margin-bottom:0;">
      <div class="fb-helper-section-title">
        <span>Step 3 — Track Your Live FB Marketplace Link</span>
        ${
          existingLiveUrl
            ? `<a href="${esc(existingLiveUrl)}" target="_blank" rel="noopener" style="font-size:12px;font-weight:600;color:var(--md-sys-color-primary);text-decoration:none;">Open Live Listing &nearr;</a>`
            : ''
        }
      </div>
      ${
        item.is_demo
          ? `<div style="font-size:12px;color:var(--md-sys-color-error);">Demo items (<code>[TEST/DEMO]</code>) cannot be marked live on Facebook Marketplace.</div>`
          : `<div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-bottom:8px;">
               After publishing on Facebook, paste your listing URL below so SellEverything marks this SKU live with a direct link.
             </div>
             <div class="fb-helper-live-row">
               <md-outlined-text-field
                 id="fb-live-url-input"
                 label="Facebook Marketplace Listing URL"
                 placeholder="https://www.facebook.com/marketplace/item/1234567890/"
                 value="${esc(existingLiveUrl)}"
                 style="flex:1;min-width:260px;"
               ></md-outlined-text-field>
               <md-filled-button id="btn-fb-save-live-url">
                 <md-icon slot="icon">check_circle</md-icon>
                 Save Live URL
               </md-filled-button>
               ${
                 existingLiveUrl
                   ? `<md-outlined-button id="btn-fb-clear-live-url">Unlink</md-outlined-button>`
                   : ''
               }
             </div>`
      }
    </div>
  `;

  // Wire field-by-field copy buttons
  const fieldLookup = Object.fromEntries(fields.map((f) => [f.key, f]));
  bodyEl.querySelectorAll('.btn-fb-copy-field').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const f = fieldLookup[btn.dataset.fbField];
      if (!f) return;
      try {
        await copyTextToClipboard(f.copyVal);
        const row = bodyEl.querySelector(`.fb-helper-field-row[data-fb-row="${CSS.escape(f.key)}"]`);
        if (row) row.classList.add('copied');
        btn.innerHTML = '<md-icon slot="icon">check</md-icon>Copied';
        showSnackbar(`Copied ${f.label} for ${item.sku}`);
      } catch (err) {
        showSnackbar(err.message, true);
      }
    });
  });

  // Wire Chrome Extension JSON payload copy
  bodyEl.querySelector('#btn-fb-copy-ext-payload')?.addEventListener('click', async (ev) => {
    const btn = ev.currentTarget;
    try {
      await copyTextToClipboard(JSON.stringify(extPayload));
      btn.innerHTML = '<md-icon slot="icon">check</md-icon>Payload Copied!';
      showSnackbar(`Copied SellEverything extension payload for ${item.sku}. Now open facebook.com/marketplace/create/item and click the SellEverything Chrome extension.`);
    } catch (err) {
      showSnackbar(err.message, true);
    }
  });

  // Wire Download Photos (.zip)
  bodyEl.querySelector('#btn-fb-download-photos')?.addEventListener('click', async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    showSnackbar(`Downloading & zipping ${photoUrls.length} photo(s) for ${item.sku}...`);
    try {
      const resp = await fetch(`/api/items/${encodeURIComponent(item.id)}/photos.zip`);
      if (!resp.ok) {
        let msg = `Photo ZIP download failed (HTTP ${resp.status})`;
        try {
          const data = await resp.json();
          if (data?.error) msg = data.error;
        } catch (_) {
          // ignore
        }
        throw new Error(msg);
      }
      const blob = await resp.blob();
      const disp = resp.headers.get('Content-Disposition') || '';
      const match = disp.match(/filename="([^"]+)"/);
      const filename = match ? match[1] : `${item.sku}-fb-photos.zip`;
      const count = resp.headers.get('X-Photo-Count') || photoUrls.length;
      const failed = Number(resp.headers.get('X-Photo-Failed') || 0);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 4000);
      showSnackbar(
        `Downloaded ${count} photo(s) in ${filename}${failed ? ` (${failed} failed to fetch)` : ''}. Unzip and drag-and-drop into Facebook!`
      );
    } catch (err) {
      showSnackbar(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  // Wire Save Live FB Listing URL
  bodyEl.querySelector('#btn-fb-save-live-url')?.addEventListener('click', async (ev) => {
    const btn = ev.currentTarget;
    const urlInput = bodyEl.querySelector('#fb-live-url-input');
    const urlVal = (urlInput?.value || '').trim();
    if (!urlVal) {
      showSnackbar('Paste your live https://www.facebook.com/marketplace/item/... URL first.', true);
      return;
    }
    btn.disabled = true;
    try {
      const res = await api(`/api/items/${encodeURIComponent(item.id)}/facebook-personal/mark-live`, {
        method: 'POST',
        body: JSON.stringify({ listing_url: urlVal }),
      });
      state.data = res.state;
      renderAll();
      openFacebookPersonalModal(item.id);
      showSnackbar(`Linked live Facebook Marketplace (Personal) listing for ${item.sku}!`);
    } catch (err) {
      showSnackbar(err.message, true);
      btn.disabled = false;
    }
  });

  // Wire Unlink Live FB Listing URL
  bodyEl.querySelector('#btn-fb-clear-live-url')?.addEventListener('click', async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    try {
      const res = await api(`/api/items/${encodeURIComponent(item.id)}/facebook-personal/mark-live`, {
        method: 'POST',
        body: JSON.stringify({ clear: true }),
      });
      state.data = res.state;
      renderAll();
      openFacebookPersonalModal(item.id);
      showSnackbar(`Unlinked Facebook Marketplace (Personal) listing for ${item.sku}.`);
    } catch (err) {
      showSnackbar(err.message, true);
      btn.disabled = false;
    }
  });

  if (!dlg.open) {
    dlg.show();
  }
}

document.getElementById('btn-fb-personal-close')?.addEventListener('click', () => {
  document.getElementById('fb-personal-dialog')?.close();
});

function parseFacebookSyncInput(rawText) {
  const text = String(rawText || '').trim();
  if (!text) return [];
  // 1. Try JSON payload from Chrome extension or raw JSON array
  try {
    const parsed = JSON.parse(text);
    const list = Array.isArray(parsed) ? parsed : Array.isArray(parsed?.listings) ? parsed.listings : null;
    if (list) {
      return list
        .filter((x) => x && typeof x === 'object' && (x.listing_url || x.url))
        .map((x) => ({
          listing_url: String(x.listing_url || x.url || '').trim(),
          title: String(x.title || '').trim(),
          price: x.price ?? null,
          status: String(x.status || 'active').trim().toLowerCase(),
        }));
    }
  } catch (_) {
    // Fall through to plain-text URL extraction
  }

  // 2. Plain text: one listing per line with optional title text beside the FB URL
  const results = [];
  const seen = new Set();
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    const urlMatch = line.match(/https:\/\/(?:www\.|m\.|mbasic\.)?facebook\.com\/marketplace\/item\/[A-Za-z0-9_-]{4,64}[^\s]*/i);
    if (!urlMatch) continue;
    const url = urlMatch[0];
    if (seen.has(url)) continue;
    seen.add(url);
    const title = line
      .replace(url, '')
      .replace(/^[\s\-–—:|•]+|[\s\-–—:|•]+$/g, '')
      .trim();
    results.push({ listing_url: url, title, price: null, status: 'active' });
  }
  return results;
}

function openFacebookSyncLinksModal() {
  const dlg = document.getElementById('fb-sync-links-dialog');
  const bodyEl = document.getElementById('fb-sync-links-body');
  const commitBtn = document.getElementById('btn-fb-sync-commit');
  if (!dlg || !bodyEl || !commitBtn) return;

  const nonDemoItems = (state.data?.items || []).filter((it) => !it.is_demo);
  let previewRows = [];

  const updateCommitButton = () => {
    const selected = previewRows.filter((r) => r.selectedItemId);
    commitBtn.disabled = selected.length === 0;
    commitBtn.innerHTML = `<md-icon slot="icon">link</md-icon>Link ${selected.length} Matched SKU${selected.length === 1 ? '' : 's'}`;
  };

  const renderPreviewTable = (summary) => {
    const box = bodyEl.querySelector('#fb-sync-preview-area');
    if (!box) return;
    if (!previewRows.length) {
      box.innerHTML = `<div style="font-size:12.5px;color:var(--md-sys-color-on-surface-variant);">No valid Facebook Marketplace listing URLs found yet.</div>`;
      updateCommitButton();
      return;
    }

    const skuOptions = (selectedId) =>
      `<option value="">— Skip / Do Not Link —</option>` +
      nonDemoItems
        .map(
          (it) =>
            `<option value="${esc(it.id)}" ${it.id === selectedId ? 'selected' : ''}>${esc(it.sku)} — ${esc(it.title)} (${money(it.base_price)})</option>`
        )
        .join('');

    const rowsHtml = previewRows
      .map(
        (r, idx) => `
          <tr>
            <td>
              <div style="font-weight:600;font-size:12.5px;">${esc(r.title || `FB Listing #${r.fb_item_id}`)}</div>
              <a href="${esc(r.listing_url)}" target="_blank" rel="noopener" style="font-size:11.5px;color:var(--md-sys-color-primary);text-decoration:none;">
                facebook.com/marketplace/item/${esc(r.fb_item_id)}/ &nearr;
              </a>
            </td>
            <td>
              ${
                r.already_linked
                  ? '<span class="badge badge-success">Already linked</span>'
                  : r.confidence > 0
                  ? `<span class="badge badge-primary">${r.confidence}% match</span>`
                  : '<span class="badge badge-secondary">Manual pick</span>'
              }
            </td>
            <td>
              <select class="inline-input fb-sync-sku-select" data-row-idx="${idx}" aria-label="Matched SellEverything SKU for ${esc(r.title || r.fb_item_id)}" style="padding:6px 9px;font-size:12px;">
                ${skuOptions(r.selectedItemId)}
              </select>
            </td>
          </tr>
        `
      )
      .join('');

    const skippedNote = summary?.skipped_count
      ? `<div style="font-size:11.5px;color:var(--md-sys-color-on-surface-variant);margin-top:6px;">Skipped ${summary.skipped_count} inactive/duplicate FB listing(s).</div>`
      : '';
    const errNote = summary?.error_count
      ? `<div style="font-size:11.5px;color:var(--md-sys-color-error);margin-top:4px;">${summary.error_count} invalid URL(s) ignored.</div>`
      : '';

    box.innerHTML = `
      <div class="channel-table-wrap" style="margin-top:8px;">
        <table class="m3-table">
          <thead>
            <tr>
              <th>Facebook Marketplace Listing</th>
              <th>Match</th>
              <th>SellEverything SKU</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
      ${skippedNote}${errNote}
    `;

    box.querySelectorAll('.fb-sync-sku-select').forEach((sel) => {
      sel.addEventListener('change', (e) => {
        const idx = Number(e.target.dataset.rowIdx);
        if (previewRows[idx]) {
          previewRows[idx].selectedItemId = e.target.value;
          updateCommitButton();
        }
      });
    });

    updateCommitButton();
  };

  const runPreview = async (rawText) => {
    const parsed = parseFacebookSyncInput(rawText);
    if (!parsed.length) {
      previewRows = [];
      renderPreviewTable(null);
      showSnackbar('Paste extension Sync JSON or one or more https://www.facebook.com/marketplace/item/... URLs.', true);
      return;
    }
    try {
      const res = await api('/api/facebook-personal/bulk-sync-links', {
        method: 'POST',
        body: JSON.stringify({ listings: parsed, dry_run: true }),
      });
      const r = res.result || {};
      previewRows = [
        ...(r.matched || []).map((m) => ({
          fb_item_id: m.fb_item_id,
          listing_url: m.listing_url,
          title: m.scanned_title,
          price: m.price,
          confidence: m.confidence || 0,
          already_linked: !!m.already_linked,
          selectedItemId: m.item_id,
        })),
        ...(r.unmatched || []).map((u) => ({
          fb_item_id: u.fb_item_id,
          listing_url: u.listing_url,
          title: u.title,
          price: u.price,
          confidence: 0,
          already_linked: false,
          selectedItemId: '',
        })),
      ];
      renderPreviewTable(r);
    } catch (err) {
      showSnackbar(err.message, true);
    }
  };

  bodyEl.innerHTML = `
    <div class="fb-helper-section fb-helper-ext-banner">
      <div class="fb-helper-section-title">
        <span>Fastest Path: SellAnything Chrome Extension v1.4 (1-Click Sync, Pirate Ship &amp; Pending Actions)</span>
        <a href="/api/extensions/sellanything-extension.zip" download="sellanything-extension.zip" style="font-size:12px;font-weight:600;color:var(--md-sys-color-primary);text-decoration:none;">
          Download SellAnything Extension v1.4 (.zip)
        </a>
      </div>
      <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-bottom:8px;">
        Open <strong>facebook.com/marketplace/you/selling</strong>, click the <strong>SellAnything</strong> extension icon, and click <strong>Sync Links to SellAnything</strong> (or click <strong>Copy Sync JSON</strong> and paste below).
      </div>
      <div class="btn-row">
        <a class="btn-link-pill" href="https://www.facebook.com/marketplace/you/selling" target="_blank" rel="noopener">
          <span class="material-symbols-rounded" aria-hidden="true">open_in_new</span>
          Open Your FB Listings
        </a>
      </div>
    </div>

    <div class="fb-helper-section" style="margin-bottom:0;">
      <div class="fb-helper-section-title">
        <span>Paste Extension Sync JSON or Facebook Listing URLs</span>
        <md-filled-tonal-button id="btn-fb-sync-read-clip" style="--md-filled-tonal-button-container-height:30px;">
          <md-icon slot="icon">content_paste</md-icon>
          Read Clipboard &amp; Match
        </md-filled-tonal-button>
      </div>
      <textarea
        id="fb-sync-input"
        class="inline-input mono"
        rows="4"
        placeholder='Paste extension Sync JSON ({"__tonevault_fb_sync":1,...}) OR one https://www.facebook.com/marketplace/item/... URL per line'
        style="resize:vertical;font-size:12px;"
      ></textarea>
      <div class="btn-row" style="margin-top:8px;">
        <md-outlined-button id="btn-fb-sync-preview" style="--md-outlined-button-container-height:32px;">
          <md-icon slot="icon">search</md-icon>
          Preview Matches
        </md-outlined-button>
      </div>
      <div id="fb-sync-preview-area" style="margin-top:8px;"></div>
    </div>
  `;

  bodyEl.querySelector('#btn-fb-sync-read-clip')?.addEventListener('click', async () => {
    try {
      const txt = await navigator.clipboard.readText();
      const ta = bodyEl.querySelector('#fb-sync-input');
      if (ta) ta.value = txt;
      await runPreview(txt);
    } catch (err) {
      showSnackbar(`Could not read clipboard (${err.message}). Paste into the box and click Preview Matches.`, true);
    }
  });

  bodyEl.querySelector('#btn-fb-sync-preview')?.addEventListener('click', () => {
    const txt = bodyEl.querySelector('#fb-sync-input')?.value || '';
    runPreview(txt);
  });

  commitBtn.onclick = async () => {
    const selected = previewRows.filter((r) => r.selectedItemId);
    if (!selected.length) return;
    commitBtn.disabled = true;
    try {
      const res = await api('/api/facebook-personal/bulk-sync-links', {
        method: 'POST',
        body: JSON.stringify({
          dry_run: false,
          listings: selected.map((r) => ({
            listing_url: r.listing_url,
            title: r.title,
            price: r.price,
            status: 'active',
            item_id: r.selectedItemId,
          })),
        }),
      });
      const r = res.result || {};
      state.inventoryBanner = {
        kind: r.error_count > 0 ? 'err' : 'ok',
        title: `Synced Facebook Marketplace (Personal): ${r.linked_count} newly linked, ${r.already_linked_count} already linked`,
        entries: (r.matched || []).map((m) => ({
          ok: true,
          text: `${m.sku} (${m.item_title})`,
          url: m.listing_url,
        })),
      };
      state.data = res.state;
      dlg.close();
      renderAll();
      showSnackbar(`Linked ${r.linked_count} live Facebook Marketplace listing(s)!`, false, 7000);
    } catch (err) {
      showSnackbar(err.message, true);
      updateCommitButton();
    }
  };

  updateCommitButton();
  if (!dlg.open) {
    dlg.show();
  }
}

document.getElementById('btn-fb-sync-close')?.addEventListener('click', () => {
  document.getElementById('fb-sync-links-dialog')?.close();
});

async function exportMarketplaceListings(mpId, fmt = 'csv') {
  try {
    const selectedIds = [...state.selectedItemIds];
    const query = selectedIds.length ? `?item_ids=${encodeURIComponent(selectedIds.join(','))}` : '';
    const endpoint =
      mpId === 'sweetwater' && fmt === 'csv'
        ? `/api/export/sweetwater-gx.csv${query}`
        : `/api/export/${encodeURIComponent(mpId)}.${encodeURIComponent(fmt)}${query}`;
    const resp = await fetch(endpoint);
    if (!resp.ok) {
      let msg = `Export failed (HTTP ${resp.status})`;
      try {
        const data = await resp.json();
        if (data?.error) msg = data.error;
      } catch (_) {
        // fallback to status message
      }
      throw new Error(msg);
    }
    const blob = await resp.blob();
    const disp = resp.headers.get('Content-Disposition') || '';
    const match = disp.match(/filename="([^"]+)"/);
    const filename = match ? match[1] : `${mpId}-listings.${fmt}`;
    const count = resp.headers.get('X-Export-Count') || '?';
    const truncated = resp.headers.get('X-Export-Truncated') === '1';

    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);

    const extra = truncated ? ' (capped at channel per-file limit)' : '';
    const matchedCatsHdr = resp.headers.get('X-Matched-Categories') || '';
    const catPart = matchedCatsHdr ? ` • Categories: ${matchedCatsHdr}` : '';
    const hint =
      mpId === 'sweetwater'
        ? ' Upload in Sweetwater Gear Exchange → Selling → Bulk Imports.'
        : '';
    showSnackbar(`Exported ${count} item(s) to ${filename}${extra}.${catPart}${hint}`, false, 8000);
  } catch (err) {
    showSnackbar(err.message || `Export failed for ${mpId}.`, true);
  }
}

async function exportSweetwaterGxCsv() {
  return exportMarketplaceListings('sweetwater', 'csv');
}

function commonFieldValue(selectedItems, field) {
  const vals = selectedItems.map((i) => String(i[field] ?? ''));
  return vals.every((v) => v === vals[0]) ? vals[0] : '';
}

function openBulkEditDialog() {
  const selectedItems = state.data.items.filter((i) => state.selectedItemIds.has(i.id));
  if (!selectedItems.length) return;

  document.getElementById('bulk-edit-title').textContent = `Bulk Edit Common Attributes (${selectedItems.length} SKUs)`;
  const commonCat = commonFieldValue(selectedItems, 'category');
  const commonCond = commonFieldValue(selectedItems, 'condition');
  const commonBrand = commonFieldValue(selectedItems, 'brand');
  const commonOrigin = commonFieldValue(selectedItems, 'origin_zip');
  const commonYear = commonFieldValue(selectedItems, 'year');
  const commonFinish = commonFieldValue(selectedItems, 'finish_color');
  const commonSeller = commonFieldValue(selectedItems, 'seller_name');
  const commonEmail = commonFieldValue(selectedItems, 'seller_email');
  const commonWeight = commonFieldValue(selectedItems, 'weight_lbs');
  const commonPrice = commonFieldValue(selectedItems, 'base_price');

  const tag = (val) =>
    val !== ''
      ? '<span class="badge badge-success">Common Value</span>'
      : '<span class="badge badge-secondary">Mixed — Leave blank to keep each</span>';

  document.getElementById('bulk-edit-body').innerHTML = `
    <div style="margin-bottom:12px;">
      <div class="section-sub">
        Selected SKUs: <span class="mono">${selectedItems.map((i) => esc(i.sku)).join(', ')}</span>.
        Shared values are pre-filled; leave any field blank to keep each SKU's existing value.
      </div>
    </div>
    <div class="form-grid">
      <label class="native-select-wrap">
        <span>Category ${tag(commonCat)}</span>
        <select id="be-category">
          <option value="">— Keep existing —</option>
          ${['Electric Guitars', 'Acoustic Guitars', 'Basses', 'Amplifiers', 'Effects Pedals', 'Synths & Keyboards', 'Pro Audio / Studio', 'Drums & Percussion']
            .map((c) => `<option value="${c}" ${commonCat === c ? 'selected' : ''}>${c}</option>`)
            .join('')}
        </select>
      </label>
      <label class="native-select-wrap">
        <span>Condition ${tag(commonCond)}</span>
        <select id="be-condition">
          <option value="">— Keep existing —</option>
          ${['Mint', 'Excellent', 'Very Good', 'Good', 'Fair', 'Poor']
            .map((c) => `<option value="${c}" ${commonCond === c ? 'selected' : ''}>${c}</option>`)
            .join('')}
        </select>
      </label>
      <label class="native-select-wrap">
        <span>Brand ${tag(commonBrand)}</span>
        <input type="text" id="be-brand" class="inline-input" value="${esc(commonBrand)}" placeholder="Leave blank to keep" />
      </label>
      <label class="native-select-wrap">
        <span>Origin ZIP ${tag(commonOrigin)}</span>
        <input type="text" id="be-origin-zip" class="inline-input" value="${esc(commonOrigin)}" placeholder="Leave blank to keep" />
      </label>
      <label class="native-select-wrap">
        <span>Year ${tag(commonYear)}</span>
        <input type="text" id="be-year" class="inline-input" value="${esc(commonYear)}" placeholder="Leave blank to keep" />
      </label>
      <label class="native-select-wrap">
        <span>Finish / Color ${tag(commonFinish)}</span>
        <input type="text" id="be-finish" class="inline-input" value="${esc(commonFinish)}" placeholder="Leave blank to keep" />
      </label>
      <label class="native-select-wrap">
        <span>Seller Name ${tag(commonSeller)}</span>
        <input type="text" id="be-seller-name" class="inline-input" value="${esc(commonSeller)}" placeholder="Leave blank to keep" />
      </label>
      <label class="native-select-wrap">
        <span>Seller Email ${tag(commonEmail)}</span>
        <input type="email" id="be-seller-email" class="inline-input" value="${esc(commonEmail)}" placeholder="Leave blank to keep" />
      </label>
      <label class="native-select-wrap">
        <span>Weight (lbs) ${tag(commonWeight)}</span>
        <input type="number" step="0.1" id="be-weight" class="inline-input" value="${esc(commonWeight)}" placeholder="Leave blank to keep" />
      </label>
      <label class="native-select-wrap">
        <span>Base Price ($) ${tag(commonPrice)}</span>
        <input type="number" step="0.01" id="be-price" class="inline-input" value="${esc(commonPrice)}" placeholder="Leave blank to keep" />
      </label>
      <div id="bulk-spellcheck-panel" class="spellcheck-panel span-2" hidden aria-live="polite"></div>
    </div>
  `;

  const runBulkSpellcheck = async ({ showClean = false } = {}) => {
    const panelEl = document.getElementById('bulk-spellcheck-panel');
    if (!panelEl) return;
    if (state.bulkSpellcheckAbort) {
      try {
        state.bulkSpellcheckAbort.abort();
      } catch (_) {}
      state.bulkSpellcheckAbort = null;
    }
    const seq = ++state.bulkSpellcheckSeq;
    const fields = {
      finish_color: document.getElementById('be-finish')?.value || '',
    };
    if (!fields.finish_color.trim() || fields.finish_color.trim().length < 3) {
      panelEl.hidden = true;
      panelEl.innerHTML = '';
      return;
    }
    const context = {
      brand: document.getElementById('be-brand')?.value || '',
      category: document.getElementById('be-category')?.value || '',
    };
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    state.bulkSpellcheckAbort = controller;
    try {
      const res = await api('/api/spellcheck', {
        method: 'POST',
        body: JSON.stringify({ fields, context }),
        ...(controller ? { signal: controller.signal } : {}),
      });
      if (seq !== state.bulkSpellcheckSeq) return;
      renderSpellcheckPanel({
        panelEl,
        issues: res.issues || [],
        showClean,
        fieldInputMap: {
          finish_color: document.getElementById('be-finish'),
        },
        onRevalidate: (opts) => runBulkSpellcheck(opts),
        onFixAllAndSave: () => document.getElementById('btn-bulk-edit-save')?.click(),
      });
    } catch (_) {
    } finally {
      if (state.bulkSpellcheckAbort === controller) {
        state.bulkSpellcheckAbort = null;
      }
    }
  };

  const scheduleBulkSpellcheck = () => {
    if (state.bulkSpellcheckTimer) clearTimeout(state.bulkSpellcheckTimer);
    state.bulkSpellcheckTimer = setTimeout(() => runBulkSpellcheck({ showClean: false }), 600);
  };
  ['be-finish', 'be-brand', 'be-category'].forEach((id) => {
    document.getElementById(id)?.addEventListener('input', scheduleBulkSpellcheck);
    document.getElementById(id)?.addEventListener('change', scheduleBulkSpellcheck);
  });

  document.getElementById('bulk-edit-dialog').show();
  if (commonFinish) runBulkSpellcheck({ showClean: false });
}

document.getElementById('btn-bulk-edit-save').addEventListener('click', async () => {
  const itemIds = [...state.selectedItemIds];
  const updates = {
    category: document.getElementById('be-category').value,
    condition: document.getElementById('be-condition').value,
    brand: document.getElementById('be-brand').value,
    origin_zip: document.getElementById('be-origin-zip').value,
    year: document.getElementById('be-year').value,
    finish_color: document.getElementById('be-finish').value,
    seller_name: document.getElementById('be-seller-name').value,
    seller_email: document.getElementById('be-seller-email').value,
    weight_lbs: document.getElementById('be-weight').value,
    base_price: document.getElementById('be-price').value,
  };
  try {
    const res = await api('/api/inventory/bulk-edit', {
      method: 'POST',
      body: JSON.stringify({ item_ids: itemIds, updates }),
    });
    document.getElementById('bulk-edit-dialog').close();
    state.data = res.state;
    renderAll();
    const liveSummary = formatLiveSyncSummary(res.live_sync);
    showSnackbar(
      `Bulk updated ${res.updated_fields.join(', ')} across ${res.updated_count} SKU(s).` +
        (liveSummary.text ? ` ${liveSummary.text}` : ''),
      liveSummary.hasErrors,
      8000
    );
  } catch (err) {
    showSnackbar(err.message, true);
  }
});

function buildAuthFieldsHtml(mp, prefix) {
  const spec = mp.auth?.spec || {};
  const auth = mp.auth || {};
  if (!spec.supports_live_api) {
    return `
      <div class="fee-box" style="border-left:4px solid var(--md-sys-color-warning);">
        <strong>${esc(spec.title || mp.name)}</strong>
        <div style="font-size:12px;margin-top:4px;">${esc(spec.instructions || '')}</div>
      </div>
      <div style="margin-top:10px;">
        <label class="native-select-wrap">
          <span>Upload Seller Export File (.csv or .json)</span>
          <input type="file" id="${prefix}-export-file" accept=".csv,.json,.txt" class="inline-input" />
        </label>
        <label class="native-select-wrap" style="margin-top:8px;">
          <span>Or Paste Your Exported For-Sale Listings (CSV or JSON)</span>
          <textarea id="${prefix}-export-text" rows="5" class="inline-input mono" style="font-size:12px;" placeholder="title,sku,price,quantity,condition,serial_number&#10;1998 Fender Stratocaster,GTR-001,1750,1,Very Good,V114892"></textarea>
        </label>
      </div>
    `;
  }

  const fieldInputs = (spec.fields || [])
    .map((f) => {
      if (f.type === 'boolean') {
        return `
          <label class="span-2" style="display:flex;align-items:center;gap:8px;font-size:13px;cursor:pointer;">
            <input type="checkbox" id="${prefix}-f-${esc(f.key)}" ${auth.use_sandbox ? 'checked' : ''} />
            <span>${esc(f.label)}</span>
          </label>`;
      }
      const placeholder =
        f.key === 'access_token' && auth.masked_token
          ? `Saved (${auth.masked_token}) — paste new token to replace`
          : f.key === 'api_key' && auth.masked_api_key
          ? `Saved (${auth.masked_api_key}) — paste new key to replace`
          : '';
      const val = f.key === 'shop_or_user_id' ? auth.shop_or_user_id || '' : '';
      return `
        <label class="native-select-wrap span-2">
          <span>${esc(f.label)}</span>
          <input type="${f.secret ? 'password' : 'text'}" id="${prefix}-f-${esc(f.key)}" class="inline-input mono"
                 value="${esc(val)}" placeholder="${esc(placeholder)}" autocomplete="off" />
        </label>`;
    })
    .join('');

  const oauthBtn = spec.supports_oauth
    ? `<md-outlined-button id="${prefix}-btn-oauth" type="button">
         <md-icon slot="icon">login</md-icon>
         Sign in via ${esc(mp.name)} OAuth Browser
       </md-outlined-button>`
    : '';
  const callbackHint =
    spec.supports_oauth && mp.id !== 'ebay'
      ? `<div style="font-size:12px;margin-top:8px;padding:6px 10px;border-radius:8px;background:var(--md-sys-color-surface-container-high);">
           <strong>OAuth Callback URL</strong> (register in ${esc(mp.name)} app settings):
           <code class="mono" style="user-select:all;">${esc(window.location.origin)}/api/oauth/${esc(mp.id)}/callback</code>
         </div>`
      : '';

  return `
    <div class="fee-box">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
        <strong>${esc(spec.title)}</strong>
        ${auth.authenticated
          ? `<span class="badge badge-success">Verified: ${esc(auth.account_label)}</span>`
          : `<span class="badge badge-warning">Not Authenticated</span>`}
      </div>
      <div style="font-size:12px;margin-top:6px;color:var(--md-sys-color-on-surface-variant);">${esc(spec.instructions)}</div>
      ${callbackHint}
      <div class="form-grid" style="margin-top:10px;">${fieldInputs}</div>
      <div class="btn-row" style="margin-top:12px;">
        <md-filled-tonal-button id="${prefix}-btn-verify" type="button">
          <md-icon slot="icon">verified_user</md-icon>
          Authenticate as Me &amp; Verify
        </md-filled-tonal-button>
        ${oauthBtn}
        ${auth.authenticated ? `<md-text-button id="${prefix}-btn-clear" type="button">Disconnect</md-text-button>` : ''}
      </div>
    </div>
  `;
}

function collectAuthFormPayload(mp, prefix) {
  const spec = mp.auth?.spec || {};
  const payload = {};
  for (const f of spec.fields || []) {
    const el = document.getElementById(`${prefix}-f-${f.key}`);
    if (!el) continue;
    payload[f.key] = f.type === 'boolean' ? el.checked : el.value;
  }
  return payload;
}

function wireAuthPanelHandlers(mp, prefix, onUpdated) {
  const verifyBtn = document.getElementById(`${prefix}-btn-verify`);
  if (verifyBtn) {
    verifyBtn.onclick = async () => {
      try {
        const res = await api(`/api/marketplaces/${mp.id}/auth`, {
          method: 'POST',
          body: JSON.stringify(collectAuthFormPayload(mp, prefix)),
        });
        state.data = res.state;
        renderAll();
        showSnackbar(`Authenticated on ${mp.name}: ${res.auth.account_label}`);
        onUpdated();
      } catch (err) {
        showSnackbar(err.message, true);
      }
    };
  }

  const clearBtn = document.getElementById(`${prefix}-btn-clear`);
  if (clearBtn) {
    clearBtn.onclick = async () => {
      const res = await api(`/api/marketplaces/${mp.id}/auth`, { method: 'DELETE' });
      state.data = res.state;
      renderAll();
      showSnackbar(`Disconnected ${mp.name} credentials.`);
      onUpdated();
    };
  }

  const oauthBtn = document.getElementById(`${prefix}-btn-oauth`);
  if (oauthBtn) {
    oauthBtn.onclick = async () => {
      const form = collectAuthFormPayload(mp, prefix);
      const clientId = (form.api_key || '').trim();
      const clientSecret = (form.api_secret || '').trim();
      if (!clientId) {
        showSnackbar(`Enter your ${mp.name} Client ID / Keystring first to start OAuth sign-in.`, true);
        return;
      }
      if (mp.id === 'etsy' && !clientSecret && !clientId.includes(':')) {
        showSnackbar('Enter your Etsy Shared Secret too (required for Etsy x-api-key verification).', true);
        return;
      }
      if (mp.id === 'depop' && !clientSecret) {
        showSnackbar('Enter your Depop OAuth Client Secret too (required for Depop token exchange & refresh).', true);
        return;
      }
      try {
        const res = await api(`/api/oauth/${mp.id}/start`, {
          method: 'POST',
          body: JSON.stringify({
            client_id: clientId,
            client_secret: clientSecret,
            redirect_uri: mp.id === 'ebay' ? (form.shop_or_user_id || '') : undefined,
            use_sandbox: !!form.use_sandbox,
          }),
        });
        const popup = window.open(res.authorize_url, 'oauthPopup', 'width=640,height=740');
        window.addEventListener(
          'message',
          async (ev) => {
            if (ev.data?.type === 'oauth_complete') {
              await refreshState();
              onUpdated();
              showSnackbar(`OAuth sign-in completed for ${mp.name}!`);
              if (popup && !popup.closed) popup.close();
            }
          },
          { once: true }
        );
      } catch (err) {
        showSnackbar(err.message, true);
      }
    };
  }

  const fileInput = document.getElementById(`${prefix}-export-file`);
  if (fileInput) {
    fileInput.onchange = async (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      document.getElementById(`${prefix}-export-text`).value = await file.text();
    };
  }
}

function openAuthDialog(mpId) {
  state.pendingAuthMpId = mpId;
  const mp = state.data.marketplaces.find((m) => m.id === mpId);
  document.getElementById('auth-dialog-title').textContent = `Authenticate ${mp.name} (${mp.domain})`;
  document.getElementById('auth-dialog-body').innerHTML = buildAuthFieldsHtml(mp, 'dlgauth');
  document.getElementById('btn-auth-save').style.display = mp.auth?.spec?.supports_live_api ? 'inline-flex' : 'none';
  document.getElementById('btn-auth-disconnect').style.display = mp.auth?.authenticated ? 'inline-flex' : 'none';

  wireAuthPanelHandlers(mp, 'dlgauth', () => openAuthDialog(mpId));
  document.getElementById('btn-auth-save').onclick = () => document.getElementById('dlgauth-btn-verify')?.click();
  document.getElementById('btn-auth-disconnect').onclick = () => document.getElementById('dlgauth-btn-clear')?.click();
  document.getElementById('auth-dialog').show();
}

function renderImportAuthPanel() {
  const mpId = document.getElementById('imp-marketplace-id').value;
  const mp = state.data.marketplaces.find((m) => m.id === mpId);
  if (!mp) return;
  document.getElementById('import-auth-panel').innerHTML = buildAuthFieldsHtml(mp, 'impauth');
  wireAuthPanelHandlers(mp, 'impauth', () => renderImportAuthPanel());

  const scanBtn = document.getElementById('btn-import-scan');
  if (mp.auth?.spec?.supports_live_api) {
    scanBtn.disabled = !mp.auth?.authenticated;
    document.getElementById('import-preview-container').innerHTML = mp.auth?.authenticated
      ? `<div class="section-sub">Authenticated as <strong>${esc(mp.auth.account_label)}</strong>. Click <strong>Fetch My For-Sale Listings &amp; Scan Duplicates</strong> to pull your live active listings.</div>`
      : `<div class="section-sub" style="color:var(--md-sys-color-error);font-weight:600;">Authenticate as yourself above before fetching your live for-sale listings from ${esc(mp.name)}.</div>`;
  } else {
    scanBtn.disabled = false;
    document.getElementById('import-preview-container').innerHTML =
      '<div class="section-sub">Upload or paste your seller export CSV/JSON above, then click <strong>Fetch My For-Sale Listings &amp; Scan Duplicates</strong>.</div>';
  }
}

function openImportDialog() {
  const connected = state.data.marketplaces.filter((m) => m.enabled);
  if (!connected.length) {
    showSnackbar('Connect/enable at least one marketplace on the Channels tab before importing.', true);
    return;
  }
  state.importPreview = null;
  document.getElementById('imp-marketplace-id').innerHTML = connected
    .map((m) => {
      const tag = m.auth?.authenticated ? `Signed in: ${m.auth.account_label}` : m.auth?.spec?.supports_live_api ? 'Needs Auth' : 'CSV/JSON Export';
      return `<option value="${esc(m.id)}">${esc(m.name)} — ${esc(tag)}</option>`;
    })
    .join('');
  document.getElementById('imp-marketplace-id').onchange = () => {
    state.importPreview = null;
    document.getElementById('btn-import-commit').disabled = true;
    renderImportAuthPanel();
  };
  document.getElementById('btn-import-commit').disabled = true;
  renderImportAuthPanel();
  document.getElementById('import-dialog').show();
}

document.getElementById('btn-import-scan').addEventListener('click', async () => {
  const mpId = document.getElementById('imp-marketplace-id').value;
  const exportEl = document.getElementById('impauth-export-text');
  const rawExportText = exportEl ? exportEl.value : null;
  try {
    const preview = await api('/api/import/preview', {
      method: 'POST',
      body: JSON.stringify({ marketplace_id: mpId, raw_export_text: rawExportText }),
    });
    state.importPreview = preview;
    const cardsHtml = preview.candidates.length
      ? preview.candidates
          .map((c, idx) => {
            const d = c.dedup;
            const isDup = d.match_status !== 'unique';
            const matched = d.matched_local_item;
            return `
              <div class="dedup-card ${isDup ? 'is-dup' : ''}">
                <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;flex-wrap:wrap;">
                  <div>
                    <strong>${esc(c.title)}</strong>
                    <div style="font-size:12px;margin-top:2px;">
                      Remote ID: <span class="mono">${esc(c.remote_id)}</span> &bull;
                      SKU: <span class="mono">${esc(c.sku)}</span> &bull;
                      S/N: <span class="mono">${esc(c.serial_number || 'N/A')}</span> &bull;
                      ${money(c.price)} &bull; Qty ${c.quantity}
                    </div>
                  </div>
                  <span class="badge ${isDup ? 'badge-error' : 'badge-success'}">
                    ${isDup ? `DUPLICATE (${d.match_confidence}% MATCH)` : 'UNIQUE NEW ITEM'}
                  </span>
                </div>
                ${isDup && matched ? `
                  <div class="dedup-match-box">
                    <strong>Deduplication Match:</strong> ${esc(d.match_reason)}<br>
                    <strong>Existing Local Item:</strong> ${esc(matched.sku)} — ${esc(matched.title)} (S/N: ${esc(matched.serial_number || 'N/A')}, Stock: ${matched.total_quantity})
                  </div>` : ''}
                <div style="margin-top:10px;">
                  <label class="native-select-wrap">
                    <span>Your Verification Decision</span>
                    <select class="imp-decision-select" data-idx="${idx}">
                      <option value="import_as_new" ${d.recommended_action === 'import_as_new' ? 'selected' : ''}>Import as New Local SKU</option>
                      ${matched ? `<option value="merge_link" ${d.recommended_action === 'merge_link' ? 'selected' : ''}>Link / Merge with Existing SKU (${esc(matched.sku)})</option>` : ''}
                      <option value="skip" ${d.recommended_action === 'skip' ? 'selected' : ''}>Skip Duplicate (Do Not Import)</option>
                    </select>
                  </label>
                </div>
              </div>
            `;
          })
          .join('')
      : `<div class="m3-card">0 active for-sale listings found on your ${esc(preview.marketplace_name)} account (${esc(preview.account_label || 'authenticated')}).</div>`;

    document.getElementById('import-preview-container').innerHTML = `
      <div class="btn-row" style="margin-bottom:12px;">
        ${preview.account_label ? `<span class="badge badge-secondary">Account: ${esc(preview.account_label)}</span>` : ''}
        <span class="badge badge-primary">My Live Listings: ${preview.total_remote_listings}</span>
        <span class="badge ${preview.duplicates_flagged ? 'badge-warning' : 'badge-success'}">Duplicates Flagged: ${preview.duplicates_flagged}</span>
        <span class="badge badge-success">Unique Ready: ${preview.unique_items}</span>
      </div>
      ${cardsHtml}
    `;
    document.getElementById('btn-import-commit').disabled = preview.candidates.length === 0;
  } catch (err) {
    showSnackbar(err.message, true);
  }
});

document.getElementById('btn-import-commit').addEventListener('click', async () => {
  const preview = state.importPreview;
  if (!preview) return;
  const decisions = preview.candidates.map((c, idx) => {
    const action = document.querySelector(`.imp-decision-select[data-idx="${idx}"]`).value;
    return {
      action,
      candidate: c,
      target_item_id: c.dedup.matched_local_item ? c.dedup.matched_local_item.id : null,
    };
  });
  try {
    const res = await api('/api/import/commit', {
      method: 'POST',
      body: JSON.stringify({ marketplace_id: preview.marketplace_id, decisions }),
    });
    document.getElementById('import-dialog').close();
    state.data = res.state;
    renderAll();
    showSnackbar(
      `Import verified: ${res.imported} imported, ${res.merged} linked/merged, ${res.skipped} duplicates skipped.`
    );
  } catch (err) {
    showSnackbar(err.message, true);
  }
});

const REMOTE_API_DELIST_CHANNELS = new Set(['reverb', 'ebay', 'etsy', 'depop', 'facebook']);

function collectRemoteDelistPreview(items) {
  const apiChannelNames = new Set();
  const manualItems = [];
  let hasNonDemo = false;
  (items || []).forEach((item) => {
    if (!item || item.is_demo) return;
    hasNonDemo = true;
    (item.channels || []).forEach((ch) => {
      if (!ch || !ch.is_live_remote) return;
      if (REMOTE_API_DELIST_CHANNELS.has(ch.marketplace_id)) {
        if (!['local_draft', 'ended', 'sold', 'deleted'].includes(ch.status)) {
          apiChannelNames.add(ch.marketplace_name || ch.marketplace_id);
        }
      } else if (ch.status === 'active' && ch.listing_url) {
        manualItems.push({
          sku: item.sku,
          marketplace_name: ch.marketplace_name || ch.marketplace_id,
          listing_url: ch.listing_url,
        });
      }
    });
  });
  return {
    hasNonDemo,
    apiChannelNames: [...apiChannelNames],
    manualItems,
  };
}

function applyDeleteInventoryResult(res, defaultMsg) {
  const rd = res?.remote_delist || {};
  const ended = rd.ended || [];
  const reminders = rd.manual_reminders || [];
  const errors = rd.errors || [];

  if (ended.length || reminders.length || errors.length) {
    const entries = [
      ...ended.map((e) => ({
        ok: true,
        text: `${e.sku} on ${e.marketplace_name || e.marketplace_id}: ${
          e.already_ended ? 'already ended/removed remotely' : `ended remotely (${e.action || 'ended'})`
        } [ID ${e.external_listing_id}]`,
      })),
      ...reminders.map((m) => ({
        ok: true,
        warn: true,
        text: m.queued_action === 'delete'
          ? `${m.sku} on ${m.marketplace_name || m.marketplace_id}: queued for 1-click delete in Chrome Extension on your next FB Marketplace visit (or remove manually)`
          : `${m.sku} on ${m.marketplace_name || m.marketplace_id}: no public delete API — remove manually`,
        url: m.listing_url || '',
        linkLabel: 'Open Listing to Delete',
      })),
      ...errors.map((err) => ({
        ok: false,
        text: `${err.sku} on ${err.marketplace_name || err.marketplace_id}: remote delist failed (${formatApiError(err.error)})`,
        url: err.listing_url || '',
        linkLabel: 'Open Listing',
      })),
    ];
    const parts = [`Deleted ${res.deleted_count} SKU(s)`];
    if (ended.length) parts.push(`${ended.length} remote listing(s) ended`);
    if (reminders.length) parts.push(`${reminders.length} manual delete reminder(s)`);
    if (errors.length) parts.push(`${errors.length} remote error(s)`);
    state.inventoryBanner = {
      kind: errors.length > 0 ? 'err' : 'ok',
      title: parts.join(' • '),
      entries,
    };
    return {
      snackbarText: parts.join(' • '),
      isError: errors.length > 0,
    };
  }
  return { snackbarText: defaultMsg, isError: false };
}

function openSkuDeleteDialog(sku) {
  const item = state.data.items.find((i) => i.sku === sku);
  if (!item) return;
  state.pendingDeleteSku = sku;
  const preview = collectRemoteDelistPreview([item]);
  const apiListText = preview.apiChannelNames.length
    ? `Connected API listings to end/withdraw: <strong>${esc(preview.apiChannelNames.join(', '))}</strong>.`
    : 'Will also end/withdraw any live or draft listings on connected API channels (Reverb, eBay, Etsy, Depop).';
  const manualHint = preview.manualItems.length
    ? `<div style="margin-top:8px;font-size:12px;color:#b45309;">
         <strong>Manual channel reminder:</strong> ${esc(preview.manualItems.map((m) => m.marketplace_name).join(', '))} has no public delete API — after deleting, we&rsquo;ll show you a direct link to remove it manually.
       </div>`
    : '';
  const remoteSection = item.is_demo
    ? `<div style="margin-top:10px;padding:10px 12px;border-radius:10px;background:var(--md-sys-color-surface-container-low);font-size:12px;color:var(--md-sys-color-on-surface-variant);">
         <strong>Demo item safety gate:</strong> Demo SKUs are local-only and never send requests to live marketplaces.
       </div>`
    : `<div style="margin-top:12px;padding:10px 12px;border-radius:10px;border:1px solid var(--md-sys-color-outline-variant);background:var(--md-sys-color-surface-container-low);">
         <label style="display:flex;align-items:flex-start;gap:10px;cursor:pointer;font-size:13px;font-weight:600;color:var(--md-sys-color-on-surface);">
           <input type="checkbox" id="sku-delist-remote-cb" checked style="margin-top:2px;width:16px;height:16px;accent-color:var(--md-sys-color-error);" />
           <span>Also end / delist live &amp; draft listings on connected marketplaces</span>
         </label>
         <div style="margin-top:6px;margin-left:26px;font-size:12px;color:var(--md-sys-color-on-surface-variant);">
           ${apiListText}
           ${manualHint}
         </div>
       </div>`;

  document.getElementById('sku-delete-body').innerHTML = `
    <p>Permanently delete <strong>${esc(item.title)}</strong> (<span class="mono">${esc(item.sku)}</span>)?</p>
    <p style="font-size:13px;color:var(--md-sys-color-on-surface-variant);">
      This removes the SKU from SellEverything along with any active cart holds. Existing order receipts remain preserved.
    </p>
    ${remoteSection}
  `;
  document.getElementById('sku-delete-dialog').show();
}

document.getElementById('btn-sku-del-confirm').addEventListener('click', async () => {
  const sku = state.pendingDeleteSku;
  if (!sku) return;
  const confirmBtn = document.getElementById('btn-sku-del-confirm');
  const delistRemote = !!document.getElementById('sku-delist-remote-cb')?.checked;
  setBtnBusy(confirmBtn, true, delistRemote ? 'Delisting & Deleting...' : 'Deleting...');
  try {
    const res = await api('/api/inventory/delete', {
      method: 'POST',
      body: JSON.stringify({ scope: 'sku', sku, delist_remote: delistRemote }),
    });
    document.getElementById('sku-delete-dialog').close();
    state.data = res.state;
    const summary = applyDeleteInventoryResult(res, `Deleted SKU ${sku}.`);
    renderAll();
    showSnackbar(summary.snackbarText, summary.isError, summary.isError ? 0 : 7000);
  } catch (err) {
    showSnackbar(err.message, true);
  } finally {
    setBtnBusy(confirmBtn, false);
  }
});

function openIntenseDeleteDialog(scope, category, skus = null) {
  const affected =
    scope === 'category'
      ? state.data.items.filter((i) => i.category === category)
      : scope === 'skus'
      ? state.data.items.filter((i) => (skus || []).includes(i.sku))
      : state.data.items;
  const expectedPhrase =
    scope === 'category'
      ? `DELETE CATEGORY ${category.toUpperCase()}`
      : scope === 'skus'
      ? 'DELETE SELECTED INVENTORY'
      : 'DELETE ALL INVENTORY';

  state.intenseDeleteSpec = { scope, category, skus, expectedPhrase };
  document.getElementById('intense-del-btn-label').textContent =
    scope === 'category'
      ? `PERMANENTLY WIPE ${category.toUpperCase()}`
      : scope === 'skus'
      ? `PERMANENTLY WIPE ${affected.length} SELECTED SKUS`
      : 'PERMANENTLY WIPE ALL INVENTORY';

  const preview = collectRemoteDelistPreview(affected);
  const intenseRemoteHtml = preview.hasNonDemo
    ? `<div style="margin-top:12px;padding:10px 12px;border-radius:10px;border:1px solid #fecaca;background:#fff5f5;">
         <label style="display:flex;align-items:flex-start;gap:10px;cursor:pointer;font-size:13px;font-weight:700;color:#7f1d1d;">
           <input type="checkbox" id="intense-delist-remote-cb" checked style="margin-top:2px;width:16px;height:16px;accent-color:#b91c1c;" />
           <span>Also end / delist live &amp; draft listings on connected marketplaces (${esc(
             preview.apiChannelNames.length ? preview.apiChannelNames.join(', ') : 'Reverb, eBay, Etsy, Depop'
           )})</span>
         </label>
         ${
           preview.manualItems.length
             ? `<div style="margin-top:6px;margin-left:26px;font-size:12px;color:#92400e;">
                  Plus ${preview.manualItems.length} manual channel listing(s) (e.g. Facebook Marketplace Personal) will appear as clickable reminder links after deletion.
                </div>`
             : ''
         }
       </div>`
    : '';

  document.getElementById('intense-delete-body').innerHTML = `
    <div class="intense-danger-banner">
      WARNING: IRREVERSIBLE DESTRUCTIVE OPERATION &mdash; ${affected.length} ITEM(S) WILL BE PERMANENTLY ERASED
    </div>

    <div style="margin-top:14px;">
      <div class="intense-red-lettering" style="font-size:14px;">
        ${scope === 'category'
          ? `YOU ARE ABOUT TO DELETE THE ENTIRE "${esc(category.toUpperCase())}" CATEGORY (${affected.length} SKUS)!`
          : scope === 'skus'
          ? `YOU ARE ABOUT TO BULK DELETE ${affected.length} SELECTED SKUS!`
          : `YOU ARE ABOUT TO WIPE EVERY SINGLE ITEM IN YOUR INVENTORY (${affected.length} SKUS)!`}
      </div>
      <div class="intense-red-lettering" style="font-size:12px;margin-top:6px;">
        ALL SYNCED MARKETPLACE LISTINGS, PRICING RULES, AND ACTIVE 60-MINUTE CART HOLDS FOR THESE ITEMS WILL BE DESTROYED IMMEDIATELY.
      </div>
      <div class="intense-red-lettering" style="margin-top:8px;font-size:12px;text-transform:none;">
        Affected SKUs: ${affected.map((i) => esc(i.sku)).join(', ') || 'None'}
      </div>
    </div>

    ${intenseRemoteHtml}

    <div class="intense-confirm-step">
      <div class="intense-red-lettering" style="font-size:12px;margin-bottom:8px;">
        DOUBLE-CONFIRMATION STEP 1 OF 2: MANDATORY ACKNOWLEDGMENT
      </div>
      <label class="intense-checkbox-row">
        <input type="checkbox" id="intense-ack-checkbox" />
        <span>YES, I UNDERSTAND THIS ACTION CANNOT BE UNDONE AND WILL PERMANENTLY DELETE ALL ${affected.length} ITEM(S) FROM LOCAL &amp; SYNCED CHANNELS.</span>
      </label>
    </div>

    <div class="intense-confirm-step locked" id="intense-step-2-box">
      <div class="intense-red-lettering" style="font-size:12px;">
        DOUBLE-CONFIRMATION STEP 2 OF 2: TYPE EXACT PHRASE BELOW TO UNLOCK DELETION
      </div>
      <div class="intense-red-lettering mono" style="font-size:14px;margin-top:6px;">
        ${esc(expectedPhrase)}
      </div>
      <input
        type="text"
        id="intense-phrase-input"
        class="intense-phrase-input"
        placeholder="TYPE EXACT RED PHRASE HERE..."
        autocomplete="off"
        disabled
      />
    </div>
  `;

  const ackBox = document.getElementById('intense-ack-checkbox');
  const step2Box = document.getElementById('intense-step-2-box');
  const phraseInput = document.getElementById('intense-phrase-input');
  const confirmBtn = document.getElementById('btn-intense-del-confirm');
  confirmBtn.disabled = true;

  const updateGate = () => {
    const acked = ackBox.checked;
    step2Box.classList.toggle('locked', !acked);
    phraseInput.disabled = !acked;
    if (!acked) {
      phraseInput.value = '';
    }
    const matches = phraseInput.value.trim().toUpperCase() === expectedPhrase;
    confirmBtn.disabled = !(acked && matches);
  };

  ackBox.addEventListener('change', () => {
    updateGate();
    if (ackBox.checked) phraseInput.focus();
  });
  phraseInput.addEventListener('input', updateGate);

  document.getElementById('intense-delete-dialog').show();
}

document.getElementById('btn-intense-del-confirm').addEventListener('click', async () => {
  const spec = state.intenseDeleteSpec;
  if (!spec) return;
  const acked = document.getElementById('intense-ack-checkbox').checked;
  const phrase = document.getElementById('intense-phrase-input').value;
  const delistRemote = !!document.getElementById('intense-delist-remote-cb')?.checked;
  const confirmBtn = document.getElementById('btn-intense-del-confirm');
  const btnLabel = document.getElementById('intense-del-btn-label');
  const prevLabel = btnLabel ? btnLabel.textContent : '';
  confirmBtn.disabled = true;
  if (btnLabel) btnLabel.textContent = delistRemote ? 'DELISTING & DELETING...' : 'DELETING...';
  try {
    const res = await api('/api/inventory/delete', {
      method: 'POST',
      body: JSON.stringify({
        scope: spec.scope,
        category: spec.category,
        skus: spec.skus,
        confirm_acknowledged: acked,
        confirm_phrase: phrase,
        delist_remote: delistRemote,
      }),
    });
    document.getElementById('intense-delete-dialog').close();
    state.data = res.state;
    const summary = applyDeleteInventoryResult(res, `Permanently deleted ${res.deleted_count} item(s).`);
    renderAll();
    showSnackbar(summary.snackbarText, summary.isError, summary.isError ? 0 : 7000);
  } catch (err) {
    showSnackbar(err.message, true);
    confirmBtn.disabled = false;
  } finally {
    if (btnLabel) btnLabel.textContent = prevLabel;
  }
});

document.getElementById('btn-disclosure-confirm').addEventListener('click', async () => {
  const mpId = state.pendingToggleMpId;
  if (!mpId) return;
  try {
    const res = await api(`/api/marketplaces/${mpId}/toggle`, {
      method: 'POST',
      body: JSON.stringify({ enabled: true, accepted_fee_disclosure: true }),
    });
    document.getElementById('fee-disclosure-dialog').close();
    state.data = res.state;
    renderAll();
    showSnackbar(`${res.marketplace.name} enabled and inventory synced.`);
  } catch (err) {
    showSnackbar(err.message, true);
  }
});

function openFolderDialog(folderId = null) {
  const folder = folderId ? (state.data?.folders || []).find((f) => f.id === folderId) : null;
  state.editingFolderId = folder ? folder.id : null;
  let selectedIcon = folder?.icon || 'folder';
  let selectedColor = folder?.color || '#0f766e';

  document.getElementById('folder-dialog-title').textContent = folder
    ? `Edit Folder — ${folder.name}`
    : 'Create Inventory Folder';
  document.getElementById('btn-folder-save-label').textContent = folder ? 'Save Folder' : 'Create Folder';

  const existingNames = new Set((state.data?.folders || []).map((f) => f.name.toLowerCase()));
  const presetHtml = !folder
    ? `<div style="margin-top:12px;">
         <div style="font-size:12px;font-weight:600;color:var(--md-sys-color-on-surface-variant);">Quick presets</div>
         <div class="folder-preset-row">
           ${FOLDER_QUICK_PRESETS.filter((p) => !existingNames.has(p.name.toLowerCase()))
             .map(
               (p) => `<button type="button" class="folder-preset-chip" data-preset-name="${esc(p.name)}" data-preset-icon="${esc(p.icon)}" data-preset-color="${esc(p.color)}">
                         <span class="material-symbols-rounded" aria-hidden="true" style="font-size:15px;color:${esc(p.color)};">${esc(p.icon)}</span>
                         <span>${esc(p.name)}</span>
                       </button>`
             )
             .join('')}
         </div>
       </div>`
    : '';

  const bodyEl = document.getElementById('folder-dialog-body');
  bodyEl.innerHTML = `
    <div id="folder-dialog-alert"></div>
    <label class="native-select-wrap">
      <span>Folder Name</span>
      <input type="text" id="folder-name-input" class="inline-input" maxlength="60" placeholder="e.g. Video Games, Fitness Equipment..." value="${esc(folder?.name || '')}" autocomplete="off" />
    </label>
    ${presetHtml}
    <div style="margin-top:14px;">
      <div style="font-size:12px;font-weight:600;color:var(--md-sys-color-on-surface-variant);">Icon</div>
      <div class="folder-icon-grid" id="folder-icon-grid">
        ${FOLDER_ICON_OPTIONS.map(
          (opt) => `<button type="button" class="folder-icon-opt ${opt.id === selectedIcon ? 'selected' : ''}" data-icon="${esc(opt.id)}" title="${esc(opt.label)}" aria-label="${esc(opt.label)}">
                      <span class="material-symbols-rounded" aria-hidden="true" style="font-size:20px;">${esc(opt.id)}</span>
                    </button>`
        ).join('')}
      </div>
    </div>
    <div style="margin-top:14px;">
      <div style="font-size:12px;font-weight:600;color:var(--md-sys-color-on-surface-variant);">Accent Color</div>
      <div class="folder-color-row" id="folder-color-row">
        ${FOLDER_COLOR_OPTIONS.map(
          (hex) => `<button type="button" class="folder-color-swatch ${hex.toLowerCase() === selectedColor.toLowerCase() ? 'selected' : ''}" data-color="${esc(hex)}" style="background:${esc(hex)};" aria-label="Color ${esc(hex)}"></button>`
        ).join('')}
      </div>
    </div>
  `;

  const syncSelection = () => {
    bodyEl.dataset.selectedIcon = selectedIcon;
    bodyEl.dataset.selectedColor = selectedColor;
    bodyEl.querySelectorAll('.folder-icon-opt').forEach((b) => {
      b.classList.toggle('selected', b.dataset.icon === selectedIcon);
    });
    bodyEl.querySelectorAll('.folder-color-swatch').forEach((b) => {
      b.classList.toggle('selected', b.dataset.color.toLowerCase() === selectedColor.toLowerCase());
    });
  };
  syncSelection();

  bodyEl.querySelectorAll('.folder-icon-opt').forEach((b) => {
    b.addEventListener('click', () => {
      selectedIcon = b.dataset.icon;
      syncSelection();
    });
  });
  bodyEl.querySelectorAll('.folder-color-swatch').forEach((b) => {
    b.addEventListener('click', () => {
      selectedColor = b.dataset.color;
      syncSelection();
    });
  });
  bodyEl.querySelectorAll('.folder-preset-chip').forEach((b) => {
    b.addEventListener('click', () => {
      const nameInput = document.getElementById('folder-name-input');
      if (nameInput) nameInput.value = b.dataset.presetName;
      selectedIcon = b.dataset.presetIcon;
      selectedColor = b.dataset.presetColor;
      syncSelection();
    });
  });
  document.getElementById('folder-name-input')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      document.getElementById('btn-folder-save')?.click();
    }
  });

  document.getElementById('folder-dialog').show();
  setTimeout(() => document.getElementById('folder-name-input')?.focus(), 50);
}

function openFolderDeleteDialog(folderId) {
  const folder = (state.data?.folders || []).find((f) => f.id === folderId);
  if (!folder) return;
  state.pendingDeleteFolderId = folder.id;
  const count = Number(folder.item_count || 0);
  document.getElementById('folder-delete-body').innerHTML = `
    <p>Delete folder <strong>${esc(folder.name)}</strong>?</p>
    <p style="font-size:13px;color:var(--md-sys-color-on-surface-variant);">
      ${
        count > 0
          ? `Its <strong>${count} item${count === 1 ? '' : 's'}</strong> will <strong>NOT</strong> be deleted — they will simply move to <strong>Unfiled</strong>.`
          : 'This empty folder will be removed.'
      }
    </p>
  `;
  document.getElementById('folder-delete-dialog').show();
}

document.getElementById('btn-folder-cancel')?.addEventListener('click', () => {
  document.getElementById('folder-dialog').close();
});

document.getElementById('btn-folder-save')?.addEventListener('click', async () => {
  const bodyEl = document.getElementById('folder-dialog-body');
  const name = (document.getElementById('folder-name-input')?.value || '').trim();
  const icon = bodyEl?.dataset.selectedIcon || 'folder';
  const color = bodyEl?.dataset.selectedColor || '#0f766e';
  if (!name) {
    showSnackbar('Please enter a folder name.', true);
    return;
  }
  const editId = state.editingFolderId;
  const saveBtn = document.getElementById('btn-folder-save');
  setBtnBusy(saveBtn, true, editId ? 'Saving...' : 'Creating...');
  try {
    const res = editId
      ? await api(`/api/folders/${encodeURIComponent(editId)}`, {
          method: 'PATCH',
          body: JSON.stringify({ name, icon, color }),
        })
      : await api('/api/folders', {
          method: 'POST',
          body: JSON.stringify({ name, icon, color }),
        });
    document.getElementById('folder-dialog').close();
    state.data = res.state;
    if (!editId && res.folder?.id) {
      setActiveFolder(res.folder.id);
    }
    renderAll();
    showSnackbar(editId ? `Updated folder "${res.folder.name}".` : `Created folder "${res.folder.name}".`);
  } catch (err) {
    showSnackbar(err.message, true);
  } finally {
    setBtnBusy(saveBtn, false);
  }
});

document.getElementById('btn-folder-del-cancel')?.addEventListener('click', () => {
  document.getElementById('folder-delete-dialog').close();
});

document.getElementById('btn-folder-del-confirm')?.addEventListener('click', async () => {
  const fid = state.pendingDeleteFolderId;
  if (!fid) return;
  const delBtn = document.getElementById('btn-folder-del-confirm');
  setBtnBusy(delBtn, true, 'Deleting...');
  try {
    const res = await api(`/api/folders/${encodeURIComponent(fid)}`, { method: 'DELETE' });
    document.getElementById('folder-delete-dialog').close();
    if (state.activeFolder === fid) {
      setActiveFolder('all');
    }
    state.data = res.state;
    renderAll();
    showSnackbar(
      res.unfiled_count > 0
        ? `Deleted folder "${res.folder_name}" (${res.unfiled_count} item(s) moved to Unfiled).`
        : `Deleted folder "${res.folder_name}".`
    );
  } catch (err) {
    showSnackbar(err.message, true);
  } finally {
    setBtnBusy(delBtn, false);
  }
});

document.getElementById('btn-item-save').addEventListener('click', async () => {
  const saveBtn = document.getElementById('btn-item-save');
  const cancelBtn = document.getElementById('btn-item-cancel');
  const spinner = document.getElementById('btn-item-save-spinner');
  const label = document.getElementById('btn-item-save-label');
  if (saveBtn?.disabled) return;

  const editId = document.getElementById('edit-item-id').value;
  const readOptNum = (id) => {
    const raw = String(document.getElementById(id)?.value ?? '').trim();
    return raw === '' ? null : Number(raw);
  };
  const payload = {
    title: document.getElementById('f-title').value,
    sku: document.getElementById('f-sku').value,
    brand: document.getElementById('f-brand').value,
    model: document.getElementById('f-model').value,
    year: document.getElementById('f-year').value,
    folder_id: document.getElementById('f-folder')?.value || '',
    category: document.getElementById('f-category').value,
    condition: document.getElementById('f-condition').value,
    finish_color: document.getElementById('f-finish').value,
    serial_number: document.getElementById('f-serial').value,
    base_price: Number(document.getElementById('f-price').value),
    total_quantity: Number(document.getElementById('f-qty').value),
    weight_lbs: Number(document.getElementById('f-weight').value),
    length_in: Number(document.getElementById('f-length').value),
    width_in: Number(document.getElementById('f-width').value),
    height_in: Number(document.getElementById('f-height').value),
    boxed_weight_lbs: readOptNum('f-boxed-weight'),
    boxed_length_in: readOptNum('f-boxed-length'),
    boxed_width_in: readOptNum('f-boxed-width'),
    boxed_height_in: readOptNum('f-boxed-height'),
    origin_zip: document.getElementById('f-origin-zip').value,
    description: document.getElementById('f-description').value,
  };
  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.ariaBusy = 'true';
  }
  if (cancelBtn) cancelBtn.disabled = true;
  if (spinner) spinner.hidden = false;
  if (label) label.textContent = editId ? 'Saving & Propagating...' : 'Creating & Syncing...';

  try {
    const res = editId
      ? await api(`/api/items/${editId}`, { method: 'PATCH', body: JSON.stringify(payload) })
      : await api('/api/items', { method: 'POST', body: JSON.stringify(payload) });
    document.getElementById('item-dialog').close();
    state.data = res.state;
    renderAll();
    if (editId) {
      const liveSummary = formatLiveSyncSummary(res.live_sync);
      showSnackbar(
        'Updated attributes & propagated to all marketplaces.' +
          (liveSummary.text ? ` ${liveSummary.text}` : ''),
        liveSummary.hasErrors,
        8000
      );
    } else {
      showSnackbar('Created item & synced.');
    }
  } catch (err) {
    showSnackbar(err.message, true);
  } finally {
    if (saveBtn) {
      saveBtn.disabled = false;
      saveBtn.ariaBusy = null;
      saveBtn.removeAttribute('aria-busy');
      saveBtn.removeAttribute('data-aria-busy');
    }
    if (cancelBtn) cancelBtn.disabled = false;
    if (spinner) spinner.hidden = true;
    if (label) label.textContent = 'Save & Propagate';
  }
});

document.getElementById('btn-ext-submit').addEventListener('click', async () => {
  const itemId = document.getElementById('ext-item-id').value;
  const mpId = document.getElementById('ext-marketplace-id').value;
  try {
    const res = await api(`/api/items/${itemId}/simulate-external-edit`, {
      method: 'POST',
      body: JSON.stringify({
        marketplace_id: mpId,
        poll_immediately: true,
        updates: {
          title: document.getElementById('ext-title').value,
          condition: document.getElementById('ext-condition').value,
          finish_color: document.getElementById('ext-finish').value,
        },
      }),
    });
    document.getElementById('ext-edit-dialog').close();
    state.data = res.state;
    renderAll();
    showSnackbar(`Poller detected external change on ${mpId} and propagated to all listed channels.`);
  } catch (err) {
    showSnackbar(err.message, true);
  }
});

document.getElementById('btn-chk-submit').addEventListener('click', async () => {
  const rawSalePrice = document.getElementById('chk-sale-price')?.value;
  const payload = {
    item_id: document.getElementById('chk-item-id').value,
    marketplace_id: document.getElementById('chk-marketplace-id').value,
    reservation_id: document.getElementById('chk-reservation-id').value || null,
    buyer_name: document.getElementById('chk-buyer-name').value,
    buyer_email: document.getElementById('chk-buyer-email').value,
    ship_street: document.getElementById('chk-street').value,
    ship_city: document.getElementById('chk-city').value,
    ship_state: document.getElementById('chk-state').value,
    ship_zip: document.getElementById('chk-zip').value,
  };
  if (rawSalePrice && Number(rawSalePrice) > 0) {
    payload.sale_price = Number(rawSalePrice);
  }
  try {
    const res = await api('/api/orders', { method: 'POST', body: JSON.stringify(payload) });
    document.getElementById('checkout-dialog').close();
    state.data = res.state;
    switchTab('orders');
    showSnackbar(`Order ${res.order.order_number} fulfilled! Generated label, insert, receipt & email.`);
  } catch (err) {
    showSnackbar(err.message, true);
  }
});

let activeAcceptMsgId = null;

function openCommunityLogMsgDialog(defaultItemId = '') {
  const items = state.data?.items || [];
  const itemSel = document.getElementById('cmsg-item-id');
  if (itemSel) {
    itemSel.innerHTML =
      `<option value="">Auto-detect from message / SKU</option>` +
      items
        .map(
          (i) =>
            `<option value="${esc(i.id)}" ${i.id === defaultItemId ? 'selected' : ''}>${esc(i.title)} (${esc(i.sku)})</option>`
        )
        .join('');
  }
  const senderEl = document.getElementById('cmsg-sender');
  const subjEl = document.getElementById('cmsg-subject');
  const bodyEl = document.getElementById('cmsg-body');
  if (senderEl) senderEl.value = '';
  if (subjEl) subjEl.value = '';
  if (bodyEl) bodyEl.value = '';
  document.getElementById('community-log-msg-dialog')?.show();
}

function openCommunityAcceptOfferDialog(msgId) {
  const msgs = state.data?.community?.messages || [];
  const msg = msgs.find((m) => m.id === msgId);
  if (!msg) return;
  activeAcceptMsgId = msgId;

  const items = state.data?.items || [];
  const itemSel = document.getElementById('cacc-item-id');
  if (itemSel) {
    itemSel.innerHTML = items
      .map(
        (i) =>
          `<option value="${esc(i.id)}" ${i.id === msg.item_id ? 'selected' : ''}>${esc(i.title)} (${esc(i.sku)} &bull; Avail: ${i.available_quantity})</option>`
      )
      .join('');
  }
  const matchedItem = items.find((i) => i.id === msg.item_id) || items[0];
  const priceEl = document.getElementById('cacc-price');
  if (priceEl) {
    const defPrice = msg.detected_offer_amount || matchedItem?.base_price || 100;
    priceEl.value = String(defPrice);
  }
  const zipEl = document.getElementById('cacc-buyer-zip');
  if (zipEl) zipEl.value = '90210';

  const sumEl = document.getElementById('cacc-summary');
  if (sumEl) {
    sumEl.innerHTML = `From <strong>${esc(msg.sender_handle)}</strong> via <strong>${msg.platform === 'reddit' ? 'Reddit BST' : 'Facebook BST Group'}</strong>:<br/><em>"${esc(String(msg.body || '').slice(0, 180))}"</em>`;
  }
  const redditMp = (state.data?.marketplaces || []).find((m) => m.id === 'reddit_bst');
  const replyRow = document.getElementById('cacc-reddit-reply-row');
  const replyChk = document.getElementById('cacc-send-reddit-reply');
  if (replyRow) {
    const showReply = msg.platform === 'reddit' && Boolean(redditMp?.auth?.authenticated);
    replyRow.style.display = showReply ? 'flex' : 'none';
    if (replyChk) replyChk.checked = showReply;
  }
  document.getElementById('community-accept-offer-dialog')?.show();
}

document.getElementById('btn-cmsg-cancel')?.addEventListener('click', () => {
  document.getElementById('community-log-msg-dialog')?.close();
});
document.getElementById('btn-cmsg-submit')?.addEventListener('click', async () => {
  const bodyTxt = (document.getElementById('cmsg-body')?.value || '').trim();
  if (!bodyTxt) {
    showSnackbar('Enter the buyer message or comment text.', true);
    return;
  }
  try {
    const res = await api('/api/community/messages/ingest', {
      method: 'POST',
      body: JSON.stringify({
        platform: document.getElementById('cmsg-platform')?.value || 'reddit',
        source_type: document.getElementById('cmsg-source-type')?.value || 'dm',
        sender_handle: (document.getElementById('cmsg-sender')?.value || '').trim() || 'Buyer',
        item_id: document.getElementById('cmsg-item-id')?.value || '',
        subject: (document.getElementById('cmsg-subject')?.value || '').trim(),
        body: bodyTxt,
      }),
    });
    document.getElementById('community-log-msg-dialog')?.close();
    state.data = res.state;
    renderAll();
    const m = res.message || {};
    showSnackbar(
      m.is_offer && m.detected_offer_amount
        ? `Logged inbound message & detected ${money(m.detected_offer_amount)} offer from ${m.sender_handle}.`
        : `Logged inbound message from ${m.sender_handle || 'buyer'}.`
    );
  } catch (err) {
    showSnackbar(err.message, true);
  }
});

document.getElementById('btn-cacc-cancel')?.addEventListener('click', () => {
  document.getElementById('community-accept-offer-dialog')?.close();
});
document.getElementById('btn-cacc-submit')?.addEventListener('click', async () => {
  if (!activeAcceptMsgId) return;
  const itemId = document.getElementById('cacc-item-id')?.value || '';
  const acceptedPrice = Number(document.getElementById('cacc-price')?.value || 0);
  const buyerZip = (document.getElementById('cacc-buyer-zip')?.value || '90210').trim();
  const payoutMode = document.getElementById('cacc-payout-mode')?.value || 'cash';
  const sendRedditReply = Boolean(document.getElementById('cacc-send-reddit-reply')?.checked);
  if (!itemId || !acceptedPrice || acceptedPrice <= 0) {
    showSnackbar('Select an item and enter a valid accepted price > $0.', true);
    return;
  }
  try {
    const res = await api(`/api/community/messages/${encodeURIComponent(activeAcceptMsgId)}/accept-offer`, {
      method: 'POST',
      body: JSON.stringify({
        item_id: itemId,
        accepted_price: acceptedPrice,
        buyer_zip: buyerZip,
        payout_mode: payoutMode,
        send_reddit_reply: sendRedditReply,
      }),
    });
    document.getElementById('community-accept-offer-dialog')?.close();
    state.data = res.state;
    renderAll();
    showSnackbar(
      `Offer accepted (${money(acceptedPrice)})! Created 60-min Paxos cart hold ${res.reservation?.id || ''} & prepped shipping + buyer reply.`
    );
  } catch (err) {
    showSnackbar(err.message, true);
  }
});

async function loadCommunityDraftsForItem(itemId) {
  if (!itemId) return;
  try {
    const res = await api(`/api/community/items/${encodeURIComponent(itemId)}/groups`);
    state.communityDraftsCache[itemId] = res.drafts || [];
    if (state.activeTab === 'community') renderCommunity();
  } catch (_) {}
}

function renderCommunity() {
  const panel = document.getElementById('panel-community');
  if (!panel) return;
  const comm = state.data?.community || { groups: [], discovery_jobs: [], posts: [], messages: [], categories: [] };
  const items = state.data?.items || [];
  const groups = comm.groups || [];
  const jobs = comm.discovery_jobs || [];
  const allMsgs = comm.messages || [];
  const categories = comm.categories || [];
  const redditMp = (state.data?.marketplaces || []).find((m) => m.id === 'reddit_bst');
  const redditAuthed = Boolean(redditMp?.auth?.authenticated);

  if (!state.communityPostItemId && items.length) {
    state.communityPostItemId = items[0].id;
  }
  const activePostItemId = state.communityPostItemId || '';
  if (activePostItemId && !state.communityDraftsCache[activePostItemId]) {
    state.communityDraftsCache[activePostItemId] = [];
    loadCommunityDraftsForItem(activePostItemId);
  }

  const filteredMsgs = allMsgs.filter((m) => {
    if (state.communityInboxFilter === 'offers') return m.is_offer && m.status !== 'declined';
    if (state.communityInboxFilter === 'accepted') return m.status === 'accepted' || m.status === 'converted';
    return true;
  });

  const msgCardsHtml = filteredMsgs.length
    ? filteredMsgs
        .map((m) => {
          const platLabel = m.platform === 'reddit' ? 'Reddit BST' : 'FB BST Group';
          const srcLabel = m.source_type === 'group_comment' ? 'Group Comment' : m.source_type === 'post_reply' ? 'Post Reply' : 'DM';
          const statusBadge =
            m.status === 'accepted'
              ? '<span class="badge badge-success">Offer Accepted &bull; 60m Cart Hold Active</span>'
              : m.status === 'converted'
                ? '<span class="badge badge-primary">Converted to Order</span>'
                : m.status === 'declined'
                  ? '<span class="badge badge-secondary">Declined</span>'
                  : m.is_offer
                    ? '<span class="badge badge-warning">Pending Offer</span>'
                    : '<span class="badge badge-secondary">Message</span>';
          const offerBadge = m.detected_offer_amount
            ? `<span class="badge badge-success mono">Offer: ${money(m.detected_offer_amount)}</span>`
            : '';
          const prep = m.payment_prep || {};
          const shipQuote = prep.recommended_shipping;
          const prepHtml =
            m.status === 'accepted' && prep.reservation_id
              ? `<div class="fee-box" style="margin-top:10px;border-color:rgba(62,207,142,0.45);">
                  <div class="fee-headline">
                    <span><strong>Payment &amp; Shipping Prep Ready</strong> &bull; Hold <span class="mono">${esc(prep.reservation_id)}</span></span>
                    <span class="badge badge-success">Est. Net: ${money(prep.estimated_net_payout ?? m.accepted_price)}</span>
                  </div>
                  <div style="font-size:12px;margin-top:6px;">
                    Accepted Price: <strong>${money(m.accepted_price)}</strong>
                    ${shipQuote ? ` &bull; Best Shipping: <strong>${esc(shipQuote.provider)} ${esc(shipQuote.service)} (${money(shipQuote.cost)})</strong>` : ''}
                    ${prep.boxed_dimensions ? ` &bull; Box: ${prep.boxed_dimensions.weight_lbs} lbs (${prep.boxed_dimensions.length_in}x${prep.boxed_dimensions.width_in}x${prep.boxed_dimensions.height_in}")` : ''}
                  </div>
                  <div style="font-size:12px;margin-top:8px;padding:8px 10px;border-radius:8px;background:var(--md-sys-color-surface);color:var(--md-sys-color-on-surface-variant);white-space:pre-wrap;">${esc(prep.reply_text || '')}</div>
                  <div class="btn-row" style="margin-top:8px;">
                    <md-outlined-button class="btn-copy-prep-reply" data-msg="${esc(m.id)}" style="--md-outlined-button-container-height:32px;"><md-icon slot="icon">content_copy</md-icon>Copy Buyer Reply</md-outlined-button>
                    <md-filled-button class="btn-complete-community-sale" data-msg="${esc(m.id)}" style="--md-filled-button-container-height:32px;"><md-icon slot="icon">point_of_sale</md-icon>Payment Received &rarr; Complete Sale &amp; Ship</md-filled-button>
                    <md-text-button class="btn-decline-offer" data-msg="${esc(m.id)}">Release Hold &amp; Decline</md-text-button>
                  </div>
                </div>`
              : '';
          const actionBtns =
            m.status !== 'accepted' && m.status !== 'converted'
              ? `<div class="btn-row" style="margin-top:8px;">
                  <md-filled-button class="btn-accept-offer" data-msg="${esc(m.id)}" style="--md-filled-button-container-height:34px;"><md-icon slot="icon">handshake</md-icon>Accept Offer &amp; Hold Item (60m)</md-filled-button>
                  ${m.status !== 'declined' ? `<md-outlined-button class="btn-decline-offer" data-msg="${esc(m.id)}" style="--md-outlined-button-container-height:34px;">Decline</md-outlined-button>` : ''}
                  ${m.thread_url && /^https?:\/\//i.test(m.thread_url) ? `<a class="btn-link-pill" href="${esc(m.thread_url)}" target="_blank" rel="noopener"><span class="material-symbols-rounded" aria-hidden="true">open_in_new</span>Open Thread</a>` : ''}
                </div>`
              : '';
          return `
            <div class="m3-card" style="padding:14px;">
              <div class="mp-title-row">
                <span class="mp-name">${esc(m.sender_handle)}</span>
                <span class="badge badge-primary">${esc(platLabel)} &bull; ${esc(srcLabel)}</span>
                ${offerBadge}
                ${statusBadge}
                ${m.item_title ? `<span class="badge badge-secondary">${esc(m.item_title)} (${esc(m.item_sku || '')})</span>` : '<span class="badge badge-secondary">Unlinked Item</span>'}
              </div>
              ${m.subject ? `<div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-top:4px;"><strong>Re:</strong> ${esc(m.subject)}</div>` : ''}
              <div style="font-size:13px;margin-top:6px;line-height:1.45;">${esc(m.body)}</div>
              ${actionBtns}
              ${prepHtml}
            </div>`;
        })
        .join('')
    : `<div class="m3-card">No community messages or offers in this view yet. Click <strong>Log / Paste Message</strong> to record a buyer DM/comment, connect Reddit OAuth2 on <strong>Channels</strong> for automatic inbox polling, or use the Chrome Extension v1.3.0 to scan Facebook Group comments &amp; Messenger threads.</div>`;

  const jobPills = jobs
    .slice(0, 5)
    .map((j) => {
      const cls = j.status === 'completed' ? 'badge-success' : j.status === 'error' ? 'badge-error' : 'badge-warning';
      return `<span class="badge ${cls}">${esc(j.category)}: ${esc(j.status)}${j.status === 'completed' ? ` (${j.reddit_found} Reddit, ${j.facebook_found} FB)` : ''}</span>`;
    })
    .join('');

  const groupCardsHtml = groups.length
    ? groups
        .map((g) => {
          const isReddit = g.platform === 'reddit';
          const openUrl = isReddit
            ? `https://www.reddit.com/${String(g.handle_or_url || '').replace(/^\/+/, '')}`
            : g.handle_or_url;
          const scopeLabel =
            g.scope_type === 'item'
              ? `Item: ${g.item_sku || g.item_id}`
              : `Category: ${g.category}`;
          const srcLabel =
            g.source === 'custom'
              ? 'Custom'
              : g.source === 'auto_discovered'
                ? 'Auto-Discovered'
                : 'Curated BST';
          return `
            <div class="m3-card" style="padding:12px 14px;">
              <div class="card-top" style="align-items:center;">
                <div>
                  <div class="mp-title-row">
                    <span class="mp-name" style="font-size:14px;">${esc(g.name)}</span>
                    <span class="badge ${isReddit ? 'badge-primary' : 'badge-secondary'}">${isReddit ? 'Reddit' : 'Facebook Group'}</span>
                    <span class="badge badge-secondary">${esc(scopeLabel)}</span>
                    <span class="badge ${g.source === 'custom' ? 'badge-success' : 'badge-secondary'}">${esc(srcLabel)}</span>
                    ${g.enabled ? '' : '<span class="badge badge-warning">Disabled</span>'}
                  </div>
                  <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-top:4px;">${esc(g.description || g.handle_or_url)}</div>
                  ${g.posting_rules ? `<div style="font-size:11.5px;color:var(--md-sys-color-on-surface-variant);margin-top:3px;"><strong>Rules:</strong> ${esc(g.posting_rules)}</div>` : ''}
                </div>
                <div class="btn-row" style="margin-top:0;">
                  ${/^https?:\/\//i.test(openUrl) ? `<a class="btn-link-pill" href="${esc(openUrl)}" target="_blank" rel="noopener"><span class="material-symbols-rounded" aria-hidden="true">open_in_new</span>Open</a>` : ''}
                  <md-outlined-button class="btn-toggle-cgroup" data-id="${esc(g.id)}" data-enabled="${g.enabled ? '1' : '0'}" style="--md-outlined-button-container-height:30px;">${g.enabled ? 'Disable' : 'Enable'}</md-outlined-button>
                  <md-text-button class="btn-del-cgroup" data-id="${esc(g.id)}">Remove</md-text-button>
                </div>
              </div>
            </div>`;
        })
        .join('')
    : `<div class="m3-card">No BST groups discovered yet. Enter any category above and click <strong>Discover Groups (Async)</strong>, or add a custom Reddit subreddit / Facebook Group below.</div>`;

  const fbSearchLinks = comm.fb_group_search_links || [];
  const fbSearchCardHtml = fbSearchLinks.length
    ? `<div class="m3-card" style="padding:12px 14px;margin-bottom:24px;">
        <div style="font-weight:600;margin-bottom:4px;">Find Facebook BST Groups (Search Links)</div>
        <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-bottom:10px;">
          Facebook does not expose a public group directory API. Open a search below, join a real BST group on Facebook, then paste its exact <code>https://www.facebook.com/groups/...</code> URL into <strong>Add Custom Group</strong> above.
        </div>
        <div style="display:flex;flex-wrap:wrap;gap:8px;">
          ${fbSearchLinks
            .map(
              (fl) =>
                `<a class="btn-link-pill" href="${esc(fl.search_url)}" target="_blank" rel="noopener" title="${esc(fl.description || '')}"><span class="material-symbols-rounded" aria-hidden="true">search</span>${esc(fl.name)}</a>`
            )
            .join('')}
        </div>
      </div>`
    : '';

  const drafts = state.communityDraftsCache[activePostItemId] || [];
  const draftCardsHtml = drafts.length
    ? drafts
        .map((dr) => {
          const isReddit = dr.platform === 'reddit';
          return `
            <div class="m3-card" style="padding:12px 14px;">
              <div class="mp-title-row">
                <span class="mp-name" style="font-size:14px;">${esc(dr.group_name)}</span>
                <span class="badge ${isReddit ? 'badge-primary' : 'badge-secondary'}">${isReddit ? 'Reddit [WTS]' : 'FB Group Post'}</span>
                <span class="badge badge-success mono">${money(dr.price)}</span>
              </div>
              <div class="mono" style="font-size:12px;margin-top:6px;"><strong>Title:</strong> ${esc(dr.post_title)}</div>
              <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-top:4px;white-space:pre-wrap;max-height:110px;overflow:auto;">${esc(dr.post_body)}</div>
              ${isReddit ? `
              <div style="margin-top:8px;">
                <label class="native-select-wrap" style="max-width:480px;">
                  <span>Timestamp Photo URL (Imgur / Drive — required by Reddit BST AutoMod)</span>
                  <input type="url" class="inline-input cpost-timestamp-url" data-group="${esc(dr.group_id)}" placeholder="https://imgur.com/a/... (photo with handwritten username &amp; date)" />
                </label>
              </div>` : ''}
              <div class="btn-row" style="margin-top:8px;">
                <md-outlined-button class="btn-copy-cpost" data-group="${esc(dr.group_id)}" style="--md-outlined-button-container-height:32px;"><md-icon slot="icon">content_copy</md-icon>Copy Post</md-outlined-button>
                <a class="btn-link-pill btn-link-pill-tonal" href="${esc(dr.submit_url)}" target="_blank" rel="noopener"><span class="material-symbols-rounded" aria-hidden="true">open_in_new</span>${isReddit ? 'Open Prefilled Reddit Submit' : 'Open Facebook Group'}</a>
                ${isReddit && redditAuthed ? `<md-filled-button class="btn-submit-cpost-live" data-group="${esc(dr.group_id)}" style="--md-filled-button-container-height:32px;"><md-icon slot="icon">send</md-icon>Submit Live to Reddit</md-filled-button>` : ''}
                <md-filled-tonal-button class="btn-track-cpost" data-group="${esc(dr.group_id)}" style="--md-filled-tonal-button-container-height:32px;"><md-icon slot="icon">bookmark_add</md-icon>Track Post</md-filled-tonal-button>
              </div>
            </div>`;
        })
        .join('')
    : `<div class="m3-card">No enabled BST groups match this item yet. Discover groups for its category or add a custom group for this SKU above.</div>`;

  panel.innerHTML = `
    <div class="section-header">
      <div>
        <h2>Inbound Offers &amp; Group Messages</h2>
        <div class="section-sub">Propagate buyer DMs &amp; comments from Reddit BST subreddits and Facebook Buy/Sell/Trade groups. Accepting an offer atomically creates a 60-minute cart hold across all channels and preps payment + shipping.</div>
      </div>
      <div class="btn-row" style="margin-top:0;">
        <md-outlined-button id="btn-sync-reddit-inbox" title="Poll Reddit OAuth2 inbox for new buyer DMs &amp; post replies">
          <md-icon slot="icon">sync</md-icon>
          Sync Reddit Inbox
        </md-outlined-button>
        <md-filled-button id="btn-open-log-cmsg">
          <md-icon slot="icon">add_comment</md-icon>
          Log / Paste Message
        </md-filled-button>
      </div>
    </div>

    <div class="btn-row" style="margin-bottom:12px;">
      <md-outlined-button class="btn-cmsg-filter ${state.communityInboxFilter === 'all' ? 'active-chip' : ''}" data-filter="all">All (${allMsgs.length})</md-outlined-button>
      <md-outlined-button class="btn-cmsg-filter ${state.communityInboxFilter === 'offers' ? 'active-chip' : ''}" data-filter="offers">Offers (${allMsgs.filter((m) => m.is_offer && m.status !== 'declined').length})</md-outlined-button>
      <md-outlined-button class="btn-cmsg-filter ${state.communityInboxFilter === 'accepted' ? 'active-chip' : ''}" data-filter="accepted">Accepted Holds (${allMsgs.filter((m) => m.status === 'accepted' || m.status === 'converted').length})</md-outlined-button>
    </div>
    <div style="display:flex;flex-direction:column;gap:12px;margin-bottom:24px;">${msgCardsHtml}</div>

    <div class="section-header">
      <div>
        <h2>Auto-Discovered &amp; Custom BST Groups</h2>
        <div class="section-sub">Adding or editing a category triggers background auto-discovery of Reddit BST subreddits. Add custom subreddits or joined Facebook BST groups to an entire category or a single SKU.</div>
      </div>
    </div>

    <div class="m3-card" style="margin-bottom:14px;">
      <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end;">
        <label class="native-select-wrap" style="min-width:220px;flex:1;">
          <span>Discover BST Groups for Category (Async)</span>
          <input id="comm-discover-cat" class="inline-input" list="comm-cat-datalist" placeholder="e.g. Effects Pedals, Sneakers, Video Games" value="${esc(categories[0] || 'Effects Pedals')}" />
          <datalist id="comm-cat-datalist">${categories.map((c) => `<option value="${esc(c)}"></option>`).join('')}</datalist>
        </label>
        <md-filled-tonal-button id="btn-comm-discover">
          <md-icon slot="icon">travel_explore</md-icon>
          Discover Groups (Async)
        </md-filled-tonal-button>
      </div>
      ${jobPills ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:10px;">${jobPills}</div>` : ''}
    </div>

    <div class="m3-card" style="margin-bottom:14px;">
      <div style="font-weight:600;margin-bottom:8px;">Add Custom Reddit Subreddit or Facebook BST Group</div>
      <div class="form-grid">
        <label class="native-select-wrap">
          <span>Platform</span>
          <select id="cgrp-platform">
            <option value="reddit">Reddit Subreddit (r/...)</option>
            <option value="facebook_group">Facebook Buy/Sell/Trade Group</option>
          </select>
        </label>
        <label class="native-select-wrap">
          <span>Attach Scope</span>
          <select id="cgrp-scope">
            <option value="category">Entire Category</option>
            <option value="item">Individual Item (SKU)</option>
          </select>
        </label>
        <label class="native-select-wrap" id="cgrp-cat-wrap">
          <span>Category</span>
          <input id="cgrp-category" class="inline-input" list="comm-cat-datalist" placeholder="e.g. Effects Pedals" value="${esc(categories[0] || 'Effects Pedals')}" />
        </label>
        <label class="native-select-wrap" id="cgrp-item-wrap" style="display:none;">
          <span>Item (SKU)</span>
          <select id="cgrp-item-id">
            ${items.map((i) => `<option value="${esc(i.id)}">${esc(i.title)} (${esc(i.sku)})</option>`).join('')}
          </select>
        </label>
        <label class="native-select-wrap">
          <span>Subreddit (r/...) or Facebook Group URL</span>
          <input id="cgrp-target" class="inline-input" placeholder="r/Gear4Sale or https://www.facebook.com/groups/..." />
        </label>
        <label class="native-select-wrap">
          <span>Display Name (Optional)</span>
          <input id="cgrp-name" class="inline-input" placeholder="e.g. Brooklyn Guitar BST" />
        </label>
      </div>
      <div style="display:flex;justify-content:flex-end;margin-top:10px;">
        <md-filled-button id="btn-add-cgroup">
          <md-icon slot="icon">group_add</md-icon>
          Add Custom Group
        </md-filled-button>
      </div>
    </div>

    <div style="display:flex;flex-direction:column;gap:10px;margin-bottom:16px;">${groupCardsHtml}</div>
    ${fbSearchCardHtml}

    <div class="section-header">
      <div>
        <h2>Post Item to Matching Community Groups</h2>
        <div class="section-sub">Formatted [WTS] Reddit posts and Facebook BST Group posts for all enabled groups matching the selected item's category or SKU.</div>
      </div>
      <label class="native-select-wrap" style="min-width:260px;">
        <span>Select Item to Post</span>
        <select id="comm-post-item-select">
          ${items.map((i) => `<option value="${esc(i.id)}" ${i.id === activePostItemId ? 'selected' : ''}>${esc(i.title)} (${esc(i.sku)})</option>`).join('')}
        </select>
      </label>
    </div>
    <div style="display:flex;flex-direction:column;gap:10px;">${draftCardsHtml}</div>
  `;

  document.getElementById('btn-open-log-cmsg')?.addEventListener('click', () => openCommunityLogMsgDialog(activePostItemId));
  document.getElementById('btn-sync-reddit-inbox')?.addEventListener('click', async () => {
    try {
      const res = await api('/api/community/messages/sync', { method: 'POST', body: '{}' });
      state.data = res.state;
      renderAll();
      if (!res.polled && res.reason === 'reddit_not_authenticated') {
        showSnackbar('Connect Reddit BST (OAuth2) on the Channels tab to auto-poll Reddit DMs & comments.', true);
      } else {
        showSnackbar(`Synced Reddit inbox: ${res.ingested_count || 0} new message(s) ingested.`);
      }
    } catch (err) {
      showSnackbar(err.message, true);
    }
  });

  document.querySelectorAll('.btn-cmsg-filter').forEach((b) => {
    b.addEventListener('click', () => {
      state.communityInboxFilter = b.dataset.filter || 'all';
      renderCommunity();
    });
  });

  document.querySelectorAll('.btn-accept-offer').forEach((b) => {
    b.addEventListener('click', () => openCommunityAcceptOfferDialog(b.dataset.msg));
  });
  document.querySelectorAll('.btn-decline-offer').forEach((b) => {
    b.addEventListener('click', async () => {
      try {
        const res = await api(`/api/community/messages/${encodeURIComponent(b.dataset.msg)}/decline-offer`, { method: 'POST', body: '{}' });
        state.data = res.state;
        renderAll();
        showSnackbar(res.released_hold ? 'Offer declined & 60-minute cart hold released.' : 'Offer marked declined.');
      } catch (err) {
        showSnackbar(err.message, true);
      }
    });
  });
  document.querySelectorAll('.btn-copy-prep-reply').forEach((b) => {
    b.addEventListener('click', async () => {
      const m = allMsgs.find((x) => x.id === b.dataset.msg);
      if (!m?.payment_prep?.reply_text) return;
      try {
        await copyTextToClipboard(m.payment_prep.reply_text);
        showSnackbar('Copied buyer acceptance & payment instructions reply to clipboard.');
      } catch (err) {
        showSnackbar(err.message, true);
      }
    });
  });
  document.querySelectorAll('.btn-complete-community-sale').forEach((b) => {
    b.addEventListener('click', () => {
      const m = allMsgs.find((x) => x.id === b.dataset.msg);
      const pf = m?.payment_prep?.checkout_prefill;
      if (!pf) return;
      openCheckoutDialog(pf.item_id, pf.reservation_id, pf.marketplace_id, {
        salePrice: pf.sale_price,
        buyerName: pf.buyer_name,
        shipZip: pf.ship_zip,
      });
    });
  });

  document.getElementById('btn-comm-discover')?.addEventListener('click', async () => {
    const cat = (document.getElementById('comm-discover-cat')?.value || '').trim();
    if (!cat) {
      showSnackbar('Enter a category name to discover BST groups.', true);
      return;
    }
    try {
      const res = await api('/api/community/discover', {
        method: 'POST',
        body: JSON.stringify({ category: cat, force: true }),
      });
      state.data = res.state;
      state.communityDraftsCache = {};
      renderAll();
      showSnackbar(`Background BST discovery queued for "${cat}". Refreshing results automatically...`);
      setTimeout(() => refreshState().catch(() => {}), 1500);
    } catch (err) {
      showSnackbar(err.message, true);
    }
  });

  const scopeSel = document.getElementById('cgrp-scope');
  const catWrap = document.getElementById('cgrp-cat-wrap');
  const itemWrap = document.getElementById('cgrp-item-wrap');
  scopeSel?.addEventListener('change', () => {
    const isItem = scopeSel.value === 'item';
    if (catWrap) catWrap.style.display = isItem ? 'none' : '';
    if (itemWrap) itemWrap.style.display = isItem ? '' : 'none';
  });

  document.getElementById('btn-add-cgroup')?.addEventListener('click', async () => {
    const scopeType = document.getElementById('cgrp-scope')?.value || 'category';
    const payload = {
      platform: document.getElementById('cgrp-platform')?.value || 'reddit',
      scope_type: scopeType,
      category: scopeType === 'category' ? (document.getElementById('cgrp-category')?.value || '').trim() : '',
      item_id: scopeType === 'item' ? document.getElementById('cgrp-item-id')?.value || '' : '',
      handle_or_url: (document.getElementById('cgrp-target')?.value || '').trim(),
      name: (document.getElementById('cgrp-name')?.value || '').trim(),
    };
    try {
      const res = await api('/api/community/groups', { method: 'POST', body: JSON.stringify(payload) });
      state.data = res.state;
      state.communityDraftsCache = {};
      renderAll();
      showSnackbar(`Added custom group "${res.group?.name || payload.handle_or_url}".`);
    } catch (err) {
      showSnackbar(err.message, true);
    }
  });

  document.querySelectorAll('.btn-toggle-cgroup').forEach((b) => {
    b.addEventListener('click', async () => {
      try {
        const res = await api(`/api/community/groups/${encodeURIComponent(b.dataset.id)}`, {
          method: 'PATCH',
          body: JSON.stringify({ enabled: b.dataset.enabled !== '1' }),
        });
        state.data = res.state;
        state.communityDraftsCache = {};
        renderAll();
      } catch (err) {
        showSnackbar(err.message, true);
      }
    });
  });

  document.querySelectorAll('.btn-del-cgroup').forEach((b) => {
    b.addEventListener('click', async () => {
      try {
        const res = await api(`/api/community/groups/${encodeURIComponent(b.dataset.id)}`, { method: 'DELETE' });
        state.data = res.state;
        state.communityDraftsCache = {};
        renderAll();
        showSnackbar('Removed community group.');
      } catch (err) {
        showSnackbar(err.message, true);
      }
    });
  });

  document.getElementById('comm-post-item-select')?.addEventListener('change', (e) => {
    state.communityPostItemId = e.target.value;
    loadCommunityDraftsForItem(state.communityPostItemId);
  });

  document.querySelectorAll('.btn-copy-cpost').forEach((b) => {
    b.addEventListener('click', async () => {
      const dr = drafts.find((d) => d.group_id === b.dataset.group);
      if (!dr) return;
      const tsInput = document.querySelector(`.cpost-timestamp-url[data-group="${b.dataset.group}"]`);
      const tsUrl = (tsInput?.value || '').trim();
      let bodyText = dr.post_body;
      if (tsUrl) {
        bodyText = bodyText.replace(/\[Add your handwritten username \+ today's date photo URL here\]/g, tsUrl);
      }
      try {
        await copyTextToClipboard(`${dr.post_title}\n\n${bodyText}`);
        showSnackbar(`Copied formatted post for ${dr.group_name}.`);
      } catch (err) {
        showSnackbar(err.message, true);
      }
    });
  });

  document.querySelectorAll('.btn-track-cpost, .btn-submit-cpost-live').forEach((b) => {
    b.addEventListener('click', async () => {
      const submitLive = b.classList.contains('btn-submit-cpost-live');
      const tsInput = document.querySelector(`.cpost-timestamp-url[data-group="${b.dataset.group}"]`);
      const tsUrl = (tsInput?.value || '').trim();
      try {
        const res = await api('/api/community/posts', {
          method: 'POST',
          body: JSON.stringify({
            item_id: activePostItemId,
            group_id: b.dataset.group,
            submit_live: submitLive,
            timestamp_photo_url: tsUrl,
          }),
        });
        state.data = res.state;
        renderAll();
        showSnackbar(
          submitLive
            ? `Submitted live Reddit post! ${res.post?.external_post_url || ''}`
            : `Saved tracked community post for ${res.draft?.group_name || 'group'}.`
        );
      } catch (err) {
        showSnackbar(err.message, true);
      }
    });
  });
}

async function loadEtsyProfiles(showToast = false) {
  try {
    const res = await api('/api/settings/etsy-profiles');
    state.etsyProfiles = res.profiles || [];
    state.etsyProfilesLoaded = true;
    if (state.activeTab === 'settings') renderSettings();
    if (showToast) {
      const calcCount = state.etsyProfiles.filter((p) => p.is_calculated).length;
      showSnackbar(`Loaded ${state.etsyProfiles.length} Etsy shipping profile(s) (${calcCount} Calculated).`);
    }
  } catch (err) {
    state.etsyProfilesLoaded = true;
    if (showToast) showSnackbar(err.message, true);
  }
}

function renderSettings() {
  const s = state.data?.settings || {};
  const etsyMp = (state.data?.marketplaces || []).find((m) => m.id === 'etsy');
  const etsyAuthed = !!(etsyMp && etsyMp.auth?.authenticated);
  const deadlines = [7, 14, 21, 30, 45, 60, 90];

  if (etsyAuthed && !state.etsyProfilesLoaded) {
    loadEtsyProfiles(false);
  }

  const liveEtsyListingCount = (state.data?.items || []).filter(
    (it) => !it.is_demo && (it.channels || []).some((ch) => ch.marketplace_id === 'etsy' && ch.is_live_remote)
  ).length;
  const profiles = state.etsyProfiles || [];
  const selectedSpId = String(s.etsy_shipping_profile_id || '');
  const resolvedProfile =
    (selectedSpId && profiles.find((p) => p.shipping_profile_id === selectedSpId)) ||
    profiles.find((p) => p.is_calculated) ||
    profiles[0] ||
    null;
  const etsyProfileOptions = [
    `<option value="" ${!selectedSpId ? 'selected' : ''}>Auto (Prefer Calculated Shipping if available)</option>`,
    ...profiles.map((p) => {
      const kind = p.is_calculated
        ? 'CALCULATED'
        : `FIXED${p.primary_cost != null ? ` ${money(p.primary_cost)}` : ''}`;
      const zipPart = p.origin_postal_code ? ` • ZIP ${p.origin_postal_code}` : '';
      return `<option value="${esc(p.shipping_profile_id)}" ${selectedSpId === p.shipping_profile_id ? 'selected' : ''}>${esc(p.title)} [${esc(kind)}${esc(zipPart)}]</option>`;
    }),
  ].join('');

  document.getElementById('panel-settings').innerHTML = `
    <div class="section-header">
      <div>
        <h2>Store, Shipping Origin &amp; Policy Settings</h2>
        <div class="section-sub">Configure your default shipping origin ZIP, Etsy Calculated vs. Fixed shipping profile, processing/delivery windows, and return policy across SellEverything and live marketplaces.</div>
      </div>
    </div>

    ${etsyAuthed ? `<div class="m3-card" style="margin-bottom:16px;border-color:var(--md-sys-color-primary);">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:12px;">
        <div>
          <h3 style="margin:0;">Etsy Shipping Profile (Calculated vs. Fixed)</h3>
          <div class="section-sub">
            Etsy's API can assign any Calculated Shipping Profile created in
            <a href="https://www.etsy.com/your/shops/me/tools/shipping-profiles" target="_blank" rel="noopener" class="listing-link">Etsy Shop Manager &rarr; Shipping Settings</a>
            (SellEverything automatically sends item weight &amp; box dimensions on every listing).
          </div>
        </div>
        <md-outlined-button id="btn-refresh-etsy-profiles">
          <md-icon slot="icon">refresh</md-icon>
          Refresh Etsy Profiles
        </md-outlined-button>
      </div>
      <div class="form-grid" style="margin-top:12px;">
        <label class="native-select-wrap span-2">
          <span>Active Etsy Shipping Profile</span>
          <select id="set-etsy-profile-select">${etsyProfileOptions}</select>
        </label>
      </div>
      <div style="margin-top:8px;display:flex;align-items:center;flex-wrap:wrap;gap:10px;font-size:12px;">
        ${resolvedProfile?.is_calculated
          ? `<span class="badge badge-success">Calculated Shipping Active (${esc(resolvedProfile.title)})</span>
             <span style="color:var(--md-sys-color-on-surface-variant);">Etsy calculates live USPS/FedEx shipping from buyer ZIP + item weight/dimensions. Syncing preserves this Calculated profile untouched.</span>`
          : resolvedProfile
          ? `<span class="badge badge-secondary">Fixed Shipping Active (${esc(resolvedProfile.title)}${resolvedProfile.origin_postal_code ? ` • ZIP ${esc(resolvedProfile.origin_postal_code)}` : ''})</span>
             <span style="color:var(--md-sys-color-on-surface-variant);">Want Calculated Shipping? Create a Calculated profile in Etsy Shop Manager, click <strong>Refresh Etsy Profiles</strong>, and select it above.</span>`
          : `<span class="badge badge-warning">No Etsy shipping profiles loaded yet</span>`}
      </div>
    </div>` : ''}

    <div class="split-grid">
      <div class="m3-card">
        <h3 style="margin:0;">Shipping Origin &amp; Seller Identity</h3>
        <div class="section-sub">Used for new gear, marketplace imports, shipping rate comparisons, CSV/JSON exports, and fixed Etsy shipping profiles.</div>
        <div class="form-grid" style="margin-top:10px;">
          <label class="native-select-wrap">
            <span>Origin ZIP Code (5-digit US)</span>
            <input type="text" id="set-origin-zip" class="inline-input" maxlength="10" value="${esc(s.origin_zip || '37203')}" placeholder="e.g. 11218" />
          </label>
          <label class="native-select-wrap">
            <span>Origin Country (ISO)</span>
            <input type="text" id="set-origin-country" class="inline-input" maxlength="2" value="${esc(s.origin_country_iso || 'US')}" />
          </label>
          <label class="native-select-wrap">
            <span>Seller / Shop Name</span>
            <input type="text" id="set-seller-name" class="inline-input" value="${esc(s.seller_name || '')}" />
          </label>
          <label class="native-select-wrap">
            <span>Seller Contact Email</span>
            <input type="email" id="set-seller-email" class="inline-input" value="${esc(s.seller_email || '')}" />
          </label>
        </div>
      </div>

      <div class="m3-card">
        <h3 style="margin:0;">Fixed Shipping Fallback &amp; Processing Terms</h3>
        <div class="section-sub">Fixed rates apply only when using a Fixed/Manual Etsy profile; Processing Days apply to all Etsy profiles.</div>
        <div class="form-grid" style="margin-top:10px;">
          <label class="native-select-wrap span-2">
            <span>Fixed Shipping Profile Title</span>
            <input type="text" id="set-sp-title" class="inline-input" value="${esc(s.default_shipping_profile_title || 'ToneVault Standard US Shipping')}" />
          </label>
          <label class="native-select-wrap">
            <span>Primary Item Shipping ($)</span>
            <input type="number" step="0.01" min="0" id="set-sp-primary" class="inline-input" value="${Number(s.default_shipping_primary_cost ?? 25).toFixed(2)}" />
          </label>
          <label class="native-select-wrap">
            <span>Additional Item Shipping ($)</span>
            <input type="number" step="0.01" min="0" id="set-sp-secondary" class="inline-input" value="${Number(s.default_shipping_secondary_cost ?? 10).toFixed(2)}" />
          </label>
          <label class="native-select-wrap">
            <span>Min Processing Days (1-10)</span>
            <input type="number" min="1" max="10" id="set-min-proc" class="inline-input" value="${esc(s.min_processing_days ?? 1)}" />
          </label>
          <label class="native-select-wrap">
            <span>Max Processing Days (1-10)</span>
            <input type="number" min="1" max="10" id="set-max-proc" class="inline-input" value="${esc(s.max_processing_days ?? 3)}" />
          </label>
          <label class="native-select-wrap">
            <span>Min Delivery Days (1-45)</span>
            <input type="number" min="1" max="45" id="set-min-del" class="inline-input" value="${esc(s.min_delivery_days ?? 3)}" />
          </label>
          <label class="native-select-wrap">
            <span>Max Delivery Days (1-45)</span>
            <input type="number" min="1" max="45" id="set-max-del" class="inline-input" value="${esc(s.max_delivery_days ?? 7)}" />
          </label>
        </div>
      </div>
    </div>

    <div class="m3-card" style="margin-top:16px;">
      <h3 style="margin:0;">Return &amp; Exchange Policy</h3>
      <div class="section-sub">Applied to your Etsy Return Policy (required by Etsy for active US listings).</div>
      <div class="form-grid" style="margin-top:10px;">
        <label style="display:flex;align-items:center;gap:8px;font-size:13px;">
          <input type="checkbox" id="set-accepts-returns" ${s.accepts_returns ? 'checked' : ''} />
          Accept Returns
        </label>
        <label style="display:flex;align-items:center;gap:8px;font-size:13px;">
          <input type="checkbox" id="set-accepts-exchanges" ${s.accepts_exchanges ? 'checked' : ''} />
          Accept Exchanges
        </label>
        <label class="native-select-wrap">
          <span>Return / Exchange Window</span>
          <select id="set-return-deadline">
            ${deadlines.map((d) => `<option value="${d}" ${Number(s.return_deadline_days) === d ? 'selected' : ''}>${d} days</option>`).join('')}
          </select>
        </label>
      </div>

      <div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--md-sys-color-outline-variant);display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
        <div style="display:flex;flex-direction:column;gap:6px;">
          <label style="display:flex;align-items:center;gap:8px;font-size:13px;">
            <input type="checkbox" id="set-apply-existing" checked />
            Also update Origin ZIP &amp; Seller info on all ${state.data.items.length} existing inventory item(s)
          </label>
          ${etsyAuthed && liveEtsyListingCount > 0 ? `<label style="display:flex;align-items:center;gap:8px;font-size:13px;">
            <input type="checkbox" id="set-apply-etsy-listings" checked />
            Also reassign all ${liveEtsyListingCount} existing Etsy draft/live listing(s) to the selected shipping profile &amp; box dimensions
          </label>` : ''}
        </div>
        <div class="btn-row">
          <md-filled-button id="btn-save-settings">
            <md-icon slot="icon">save</md-icon>
            Save Settings
          </md-filled-button>
          ${etsyAuthed ? `<md-filled-tonal-button id="btn-save-sync-etsy">
            <md-icon slot="icon">cloud_upload</md-icon>
            Save &amp; Sync to Live Etsy Shop
          </md-filled-tonal-button>` : ''}
        </div>
      </div>
    </div>

    <div class="m3-card" style="margin-top:16px;">
      <h3 style="margin:0;">eBay Marketplace Account Deletion Notification Webhook</h3>
      <div class="section-sub">
        Paste both values into <strong>eBay Developer Portal &rarr; Alerts &amp; Notifications &rarr; Marketplace Account Deletion</strong> to unlock Production API keys.
      </div>
      <div class="form-grid" style="margin-top:10px;">
        <label class="native-select-wrap span-2">
          <span>Marketplace Account Deletion Notification Endpoint URL</span>
          <div style="display:flex;gap:8px;align-items:center;">
            <input type="text" id="set-ebay-endpoint" class="inline-input mono" readonly value="${esc(`${window.location.origin}/api/webhooks/ebay/account-deletion`)}" />
            <md-outlined-button id="btn-copy-ebay-endpoint" type="button" style="flex-shrink:0;">
              <md-icon slot="icon">content_copy</md-icon>
              Copy URL
            </md-outlined-button>
          </div>
        </label>
        <label class="native-select-wrap span-2">
          <span>Verification Token (32–80 chars: letters, digits, <code>_</code>, <code>-</code>)</span>
          <div style="display:flex;gap:8px;align-items:center;">
            <input type="text" id="set-ebay-verify-token" class="inline-input mono" maxlength="80" value="${esc(s.ebay_verification_token || '')}" />
            <md-outlined-button id="btn-copy-ebay-token" type="button" style="flex-shrink:0;">
              <md-icon slot="icon">content_copy</md-icon>
              Copy Token
            </md-outlined-button>
          </div>
        </label>
      </div>
      <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-top:8px;">
        <strong>Cloudflare Access note:</strong> Because your SellEverything URL is protected by Cloudflare Access, ensure a <strong>Bypass</strong> Access Application exists for the path <code>/api/webhooks/ebay/account-deletion</code> so eBay's verification challenge can reach this endpoint directly.
      </div>
    </div>

    <div class="m3-card" id="easypost-settings-card" style="margin-top:16px;">
      <div class="row-between" style="flex-wrap:wrap;gap:8px;">
        <div>
          <h3 style="margin:0;">EasyPost Live Carrier Rates API (Optional)</h3>
          <div class="section-sub">
            Add an EasyPost API key to fetch real-time USPS, UPS, and FedEx carrier quotes on the <strong>Shipping</strong> tab (stored Fernet-encrypted at rest and never sent back to the browser). Without a key, SellEverything shows offline Haversine Zone estimates and links directly to Pirate Ship.
          </div>
        </div>
        <span class="badge ${s.easypost_configured ? 'badge-success' : 'badge-secondary'}">
          ${s.easypost_configured ? 'Configured (Encrypted)' : 'Not Configured (Offline Estimates)'}
        </span>
      </div>
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;margin-top:12px;">
        <label class="native-select-wrap" style="flex:1;min-width:260px;">
          <span>${s.easypost_configured ? 'Replace EasyPost API Key (write-only)' : 'EasyPost API Key (EZAK... / EZTK...)'}</span>
          <input type="password" id="set-easypost-key" class="inline-input mono" autocomplete="off" placeholder="${s.easypost_configured ? '•••••••••••• (leave blank to keep saved key)' : 'Paste EasyPost API key'}" />
        </label>
        <md-filled-tonal-button id="btn-save-easypost-key" type="button">
          <md-icon slot="icon">key</md-icon>
          Save Key
        </md-filled-tonal-button>
        ${s.easypost_configured ? `<md-outlined-button id="btn-clear-easypost-key" type="button">Clear Key</md-outlined-button>` : ''}
      </div>
    </div>

    <div class="m3-card" style="margin-top:16px;">
      <h3 style="margin:0;">How Shipping Prices &amp; Terms Are Applied Per Channel</h3>
      <div class="channel-table-wrap" style="margin-top:10px;">
        <table class="m3-table">
          <thead>
            <tr>
              <th>Channel</th>
              <th>Shipping Price &amp; Origin</th>
              <th>Processing &amp; Return Terms</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>Etsy</strong></td>
              <td>${resolvedProfile?.is_calculated
                ? `Uses your <strong>Calculated</strong> Etsy Shipping Profile (<strong>${esc(resolvedProfile.title)}</strong>) with each item's package weight &amp; dimensions.`
                : `Uses your Etsy Shipping Profile (Origin ZIP <strong>${esc(s.origin_zip)}</strong>, <strong>${money(s.default_shipping_primary_cost)}</strong> primary / <strong>${money(s.default_shipping_secondary_cost)}</strong> additional, <strong>${esc(s.min_delivery_days)}–${esc(s.max_delivery_days)}d</strong> delivery).`}</td>
              <td>Etsy Processing Profile (<code>ready_to_ship</code>, <strong>${esc(s.min_processing_days)}–${esc(s.max_processing_days)}d</strong>) &amp; Return Policy (${s.accepts_returns ? `Returns: ${esc(s.return_deadline_days)}d` : 'No returns'}${s.accepts_exchanges ? `, Exchanges: ${esc(s.return_deadline_days)}d` : ''}).</td>
            </tr>
            <tr>
              <td><strong>Meta Business Commerce Catalog</strong></td>
              <td>Catalog items carry item price, photos, and checkout link; shipping rates &amp; return policies are configured at the catalog/shop level inside Meta Commerce Manager.</td>
              <td>Managed in Meta Commerce Manager &rarr; Settings &rarr; Shipping &amp; Returns.</td>
            </tr>
            <tr>
              <td><strong>Reverb</strong></td>
              <td>Imported Reverb listings keep their existing Reverb shipping profiles. New Reverb listings use your Reverb shop's default shipping profile and item Origin ZIP (<strong>${esc(s.origin_zip)}</strong>).</td>
              <td>Managed in Reverb Shop Policies.</td>
            </tr>
            <tr>
              <td><strong>Supported Exports &amp; Shipping Optimizer</strong></td>
              <td>Calculates Haversine USPS Zone estimates (and optional live EasyPost carrier rates) from each item's Origin ZIP (default <strong>${esc(s.origin_zip)}</strong>) + boxed dimensions/weight.</td>
              <td>Bulk CSV exports enabled for Sweetwater GX, Whatnot (with weight tiers), Poshmark, and Generic Inventory Backup (CSV/JSON).</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    ${state.data?.current_user?.role === 'admin' ? `
    <div class="m3-card" id="admin-qa-mode-card" style="margin-top:16px;border-color:${s.qa_debug_mode ? 'var(--md-sys-color-warning)' : 'var(--md-sys-color-outline-variant)'};">
      <div class="row-between" style="flex-wrap:wrap;gap:12px;align-items:center;">
        <div style="flex:1;min-width:260px;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <h3 style="margin:0;">QA / Testing / Debug Mode (Admin Only)</h3>
            <span class="badge ${s.qa_debug_mode ? 'badge-warning' : 'badge-secondary'}">${s.qa_debug_mode ? 'ENABLED' : 'OFF (Production Default)'}</span>
          </div>
          <p style="margin:6px 0 0;font-size:13px;color:var(--md-sys-color-on-surface-variant);">
            Exposes internal simulation, consensus inspection, and offline artifact tools for QA verification:
            <strong>(1)</strong> External Edit Simulator &amp; local poller,
            <strong>(2)</strong> Paxos &amp; Carts quorum tab, topbar pill, per-row revision tokens &amp; 60m hold fast-forward,
            <strong>(3)</strong> Offline <code>.EML</code> Email Receipt preview/download, and
            <strong>(4)</strong> Non-postage Reference Labels &amp; QA engagement overrides.
          </p>
        </div>
        <label style="display:flex;align-items:center;gap:10px;font-size:13px;font-weight:600;cursor:pointer;">
          <input type="checkbox" id="set-qa-debug-mode" ${s.qa_debug_mode ? 'checked' : ''} style="width:18px;height:18px;accent-color:var(--md-sys-color-primary);cursor:pointer;" />
          <span>Enable QA / Debug Mode</span>
        </label>
      </div>
    </div>

    <div class="m3-card" id="admin-invites-card" style="margin-top:16px;">
      <div class="row-between" style="flex-wrap:wrap;gap:8px;">
        <div>
          <h3 style="margin:0;">Invite-Only Private Beta Access (Admin)</h3>
          <p style="margin:4px 0 0;font-size:13px;color:var(--md-sys-color-on-surface-variant);">
            Only invited emails can sign in when Supabase Auth is active. Each user gets their own isolated inventory, folders, marketplace credentials, and orders.
          </p>
        </div>
        <span class="chip">${state.data?.auth?.enabled ? 'Supabase Auth Active' : 'Local Mode (Pre-Configure Invites)'}</span>
      </div>

      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;margin-top:14px;">
        <label style="flex:2;min-width:200px;display:flex;flex-direction:column;gap:4px;font-size:12px;font-weight:600;">
          <span>Friend / Bandmate Email</span>
          <input type="email" id="invite-email-input" class="inline-input" placeholder="bandmate@example.com" />
        </label>
        <label style="min-width:120px;display:flex;flex-direction:column;gap:4px;font-size:12px;font-weight:600;">
          <span>Role</span>
          <select id="invite-role-select" class="inline-select">
            <option value="user">Beta User</option>
            <option value="admin">Admin</option>
          </select>
        </label>
        <label style="flex:1;min-width:160px;display:flex;flex-direction:column;gap:4px;font-size:12px;font-weight:600;">
          <span>Note (Optional)</span>
          <input type="text" id="invite-note-input" class="inline-input" placeholder="Guitarist / friend" maxlength="140" />
        </label>
        <md-filled-button id="btn-add-invite" type="button">
          <md-icon slot="icon">person_add</md-icon>
          Add Invite
        </md-filled-button>
      </div>

      <div id="admin-invites-list" style="margin-top:14px;">
        <span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">Loading invite allowlist…</span>
      </div>
    </div>
    ` : ''}

    <div class="m3-card" id="api-tokens-card" style="margin-top:16px;">
      <div class="row-between" style="flex-wrap:wrap;gap:8px;align-items:center;">
        <div>
          <h3 style="margin:0;">SellAnything Chrome Extension &amp; API Tokens</h3>
          <p style="margin:4px 0 0;font-size:13px;color:var(--md-sys-color-on-surface-variant);">
            Generate a personal API token (<code>tv_pat_...</code>) to connect the SellAnything Chrome extension (Facebook Marketplace, BST Groups &amp; Pirate Ship auto-fill) directly to your account.
          </p>
        </div>
        <a id="btn-download-ext-settings" class="btn-link-pill btn-link-pill-tonal" href="/api/extensions/sellanything-extension.zip" download="sellanything-extension.zip">
          <span class="material-symbols-rounded" aria-hidden="true">extension</span>
          Download SellAnything Extension (v1.4)
        </a>
      </div>

      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;margin-top:12px;">
        <label style="flex:1;min-width:200px;display:flex;flex-direction:column;gap:4px;font-size:12px;font-weight:600;">
          <span>Token Label</span>
          <input type="text" id="api-token-label-input" class="inline-input" placeholder="MacBook Chrome Extension" value="Chrome Extension" maxlength="60" />
        </label>
        <md-filled-tonal-button id="btn-create-api-token" type="button">
          <md-icon slot="icon">key</md-icon>
          Generate Token
        </md-filled-tonal-button>
      </div>

      ${state.newlyCreatedToken ? `
        <div class="token-reveal-box" id="new-api-token-banner">
          <div style="font-weight:700;margin-bottom:4px;">Copy this API token now — it will not be shown again:</div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <code class="mono" style="word-break:break-all;flex:1;">${esc(state.newlyCreatedToken.token)}</code>
            <md-outlined-button id="btn-copy-new-api-token" type="button">Copy Token</md-outlined-button>
          </div>
        </div>
      ` : ''}

      <div id="api-tokens-list" style="margin-top:12px;">
        <span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">Loading API tokens…</span>
      </div>
    </div>

    <div class="m3-card" id="spellcheck-dict-card" style="margin-top:16px;">
      <div class="row-between" style="flex-wrap:wrap;gap:8px;">
        <div>
          <h3 style="margin:0;">Custom Spellcheck Dictionary</h3>
          <p style="margin:4px 0 0;font-size:13px;color:var(--md-sys-color-on-surface-variant);">
            Brand names, model names, SKUs, and common gear terms are ignored automatically. Add any extra custom shop names or lingo here to ignore permanently.
          </p>
        </div>
      </div>
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;margin-top:10px;">
        <label style="flex:1;min-width:200px;display:flex;flex-direction:column;gap:4px;font-size:12px;font-weight:600;">
          <span>Add Ignored Word / Brand</span>
          <input type="text" id="spellcheck-dict-input" class="inline-input" placeholder="e.g. analogman, zvex, toneking" maxlength="64" />
        </label>
        <md-filled-tonal-button id="btn-add-dict-word" type="button">
          <md-icon slot="icon">add</md-icon>
          Add Word
        </md-filled-tonal-button>
      </div>
      <div id="spellcheck-dict-list" style="display:flex;flex-wrap:wrap;gap:6px;margin-top:12px;">
        <span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">Loading custom dictionary…</span>
      </div>
    </div>
  `;

  const refreshProfilesBtn = document.getElementById('btn-refresh-etsy-profiles');
  if (refreshProfilesBtn) {
    refreshProfilesBtn.addEventListener('click', () => loadEtsyProfiles(true));
  }
  const copyText = async (val, label) => {
    try {
      await navigator.clipboard.writeText(val);
      showSnackbar(`Copied ${label} to clipboard.`);
    } catch (_) {
      showSnackbar(`Select and copy the ${label} field manually.`);
    }
  };
  document.getElementById('btn-copy-ebay-endpoint')?.addEventListener('click', () => {
    copyText(document.getElementById('set-ebay-endpoint')?.value || '', 'eBay Endpoint URL');
  });
  document.getElementById('btn-copy-ebay-token')?.addEventListener('click', () => {
    copyText(document.getElementById('set-ebay-verify-token')?.value || '', 'eBay Verification Token');
  });
  document.getElementById('btn-copy-new-api-token')?.addEventListener('click', () => {
    copyText(state.newlyCreatedToken?.token || '', 'API Token');
  });

  // Wire Invite-Only Beta Admin Card
  const renderAdminInvitesContent = () => {
    const host = document.getElementById('admin-invites-list');
    if (!host) return;
    const invites = state.adminInvites || [];
    const users = state.adminUsers || [];
    const invRows = invites.length
      ? invites
          .map(
            (inv) => `
          <tr>
            <td><strong>${esc(inv.email)}</strong></td>
            <td><span class="chip">${esc(inv.role)}</span></td>
            <td>${esc(inv.note || '—')}</td>
            <td style="text-align:right;">
              <button type="button" class="user-action-btn btn-revoke-invite" data-email="${esc(inv.email)}">Revoke</button>
            </td>
          </tr>`
          )
          .join('')
      : '<tr><td colspan="4" style="color:var(--md-sys-color-on-surface-variant);">No invited emails yet. Add emails above or set <code>ADMIN_EMAILS</code> on the server.</td></tr>';

    const userRows = users.length
      ? `
      <h4 style="margin:16px 0 8px;font-size:13px;">Registered Beta Accounts (${users.length})</h4>
      <div class="channel-table-wrap">
        <table class="m3-table">
          <thead><tr><th>Email</th><th>Role</th><th>Inventory</th><th>Status</th><th style="text-align:right;">Action</th></tr></thead>
          <tbody>
            ${users
              .map(
                (u) => `
              <tr>
                <td><strong>${esc(u.email)}</strong></td>
                <td><span class="chip">${esc(u.role)}</span></td>
                <td>${Number(u.item_count || 0)} SKU(s) &bull; ${Number(u.order_count || 0)} order(s)</td>
                <td>${u.is_active ? '<span class="status-badge active">Active</span>' : '<span class="status-badge ended">Disabled</span>'}</td>
                <td style="text-align:right;">
                  <button type="button" class="user-action-btn btn-toggle-user-active" data-uid="${esc(u.id)}" data-active="${u.is_active ? '1' : '0'}">
                    ${u.is_active ? 'Disable' : 'Re-enable'}
                  </button>
                </td>
              </tr>`
              )
              .join('')}
          </tbody>
        </table>
      </div>`
      : '';

    host.innerHTML = `
      <div class="channel-table-wrap">
        <table class="m3-table">
          <thead><tr><th>Invited Email</th><th>Role</th><th>Note</th><th style="text-align:right;">Action</th></tr></thead>
          <tbody>${invRows}</tbody>
        </table>
      </div>
      ${userRows}
    `;

    host.querySelectorAll('.btn-revoke-invite').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const em = btn.dataset.email;
        try {
          const res = await api(`/api/admin/invites/${encodeURIComponent(em)}`, { method: 'DELETE' });
          state.adminInvites = res.invites || [];
          state.adminUsers = res.users || [];
          renderAdminInvitesContent();
          showSnackbar(`Revoked invite for ${em}.`);
        } catch (err) {
          showSnackbar(err.message, true);
        }
      });
    });

    host.querySelectorAll('.btn-toggle-user-active').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const uid = btn.dataset.uid;
        const currentlyActive = btn.dataset.active === '1';
        try {
          const res = await api(`/api/admin/users/${encodeURIComponent(uid)}`, {
            method: 'PATCH',
            body: JSON.stringify({ is_active: !currentlyActive }),
          });
          state.adminInvites = res.invites || [];
          state.adminUsers = res.users || [];
          renderAdminInvitesContent();
          showSnackbar(`Updated account status.`);
        } catch (err) {
          showSnackbar(err.message, true);
        }
      });
    });
  };

  if (state.data?.current_user?.role === 'admin') {
    if (!state.adminLoaded) {
      api('/api/admin/invites')
        .then((res) => {
          state.adminInvites = res.invites || [];
          state.adminUsers = res.users || [];
          state.adminLoaded = true;
          renderAdminInvitesContent();
        })
        .catch(() => {});
    } else {
      renderAdminInvitesContent();
    }

    document.getElementById('btn-add-invite')?.addEventListener('click', async () => {
      const emailInput = document.getElementById('invite-email-input');
      const roleSelect = document.getElementById('invite-role-select');
      const noteInput = document.getElementById('invite-note-input');
      const email = (emailInput?.value || '').trim();
      if (!email) {
        showSnackbar('Enter an email address to invite.', true);
        return;
      }
      try {
        const res = await api('/api/admin/invites', {
          method: 'POST',
          body: JSON.stringify({
            email,
            role: roleSelect?.value || 'user',
            note: noteInput?.value || '',
          }),
        });
        state.adminInvites = res.invites || [];
        state.adminUsers = res.users || [];
        state.adminLoaded = true;
        if (emailInput) emailInput.value = '';
        if (noteInput) noteInput.value = '';
        renderAdminInvitesContent();
        showSnackbar(`Invited ${email} to the SellEverything private beta.`);
      } catch (err) {
        showSnackbar(err.message, true);
      }
    });
  }

  // Wire Chrome Extension API Tokens Card
  const renderApiTokensContent = () => {
    const host = document.getElementById('api-tokens-list');
    if (!host) return;
    const tokens = state.apiTokens || [];
    if (!tokens.length) {
      host.innerHTML = '<div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">No API tokens created yet.</div>';
      return;
    }
    host.innerHTML = `
      <div class="channel-table-wrap">
        <table class="m3-table">
          <thead><tr><th>Label</th><th>Prefix</th><th>Last Used</th><th style="text-align:right;">Action</th></tr></thead>
          <tbody>
            ${tokens
              .map(
                (t) => `
              <tr>
                <td><strong>${esc(t.label)}</strong></td>
                <td class="mono">${esc(t.token_prefix)}…</td>
                <td>${t.last_used_at ? new Date(t.last_used_at * 1000).toLocaleString() : 'Never'}</td>
                <td style="text-align:right;">
                  <button type="button" class="user-action-btn btn-revoke-api-token" data-tid="${esc(t.id)}">Revoke</button>
                </td>
              </tr>`
              )
              .join('')}
          </tbody>
        </table>
      </div>
    `;
    host.querySelectorAll('.btn-revoke-api-token').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const tid = btn.dataset.tid;
        try {
          const res = await api(`/api/auth/tokens/${encodeURIComponent(tid)}`, { method: 'DELETE' });
          state.apiTokens = res.tokens || [];
          renderApiTokensContent();
          showSnackbar('API token revoked.');
        } catch (err) {
          showSnackbar(err.message, true);
        }
      });
    });
  };

  if (!state.apiTokensLoaded) {
    api('/api/auth/tokens')
      .then((res) => {
        state.apiTokens = res.tokens || [];
        state.apiTokensLoaded = true;
        renderApiTokensContent();
      })
      .catch(() => {});
  } else {
    renderApiTokensContent();
  }

  document.getElementById('btn-create-api-token')?.addEventListener('click', async () => {
    const label = (document.getElementById('api-token-label-input')?.value || 'Chrome Extension').trim();
    try {
      const res = await api('/api/auth/tokens', {
        method: 'POST',
        body: JSON.stringify({ label }),
      });
      state.newlyCreatedToken = res.token;
      state.apiTokens = res.tokens || [];
      state.apiTokensLoaded = true;
      renderSettings();
      showSnackbar('Created new Chrome Extension API token.');
    } catch (err) {
      showSnackbar(err.message, true);
    }
  });

  const renderCustomDictContent = () => {
    const host = document.getElementById('spellcheck-dict-list');
    if (!host) return;
    const words = state.customDictionary || [];
    if (!words.length) {
      host.innerHTML =
        '<span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">No custom words added yet. Click <strong>+ Dictionary</strong> on any flagged word while editing a listing to save it here.</span>';
      return;
    }
    host.innerHTML = words
      .map(
        (w) => `
      <span class="dict-word-chip">
        <span>${esc(w)}</span>
        <button type="button" class="dict-word-remove" data-word="${esc(w)}" title="Remove from custom dictionary" aria-label="Remove ${esc(w)}">&times;</button>
      </span>`
      )
      .join('');
    host.querySelectorAll('.dict-word-remove').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const w = btn.dataset.word;
        try {
          const res = await api(`/api/spellcheck/dictionary/${encodeURIComponent(w)}`, { method: 'DELETE' });
          state.customDictionary = res.words || [];
          renderCustomDictContent();
          showSnackbar(`Removed "${w}" from your custom dictionary.`);
        } catch (err) {
          showSnackbar(err.message, true);
        }
      });
    });
  };

  if (!state.customDictionaryLoaded) {
    api('/api/spellcheck/dictionary')
      .then((res) => {
        state.customDictionary = res.words || [];
        state.customDictionaryLoaded = true;
        renderCustomDictContent();
      })
      .catch(() => {});
  } else {
    renderCustomDictContent();
  }

  document.getElementById('btn-add-dict-word')?.addEventListener('click', async () => {
    const input = document.getElementById('spellcheck-dict-input');
    const word = (input?.value || '').trim();
    if (!word) return;
    try {
      const res = await api('/api/spellcheck/dictionary', {
        method: 'POST',
        body: JSON.stringify({ word }),
      });
      state.customDictionary = res.words || [];
      state.customDictionaryLoaded = true;
      if (input) input.value = '';
      renderCustomDictContent();
      showSnackbar(`Added "${word}" to your custom dictionary.`);
    } catch (err) {
      showSnackbar(err.message, true);
    }
  });

  document.getElementById('set-qa-debug-mode')?.addEventListener('change', async (e) => {
    const enabled = Boolean(e.target.checked);
    e.target.disabled = true;
    try {
      const res = await api('/api/settings', {
        method: 'PUT',
        body: JSON.stringify({ qa_debug_mode: enabled }),
      });
      state.data = res.state;
      renderAll();
      showSnackbar(
        enabled
          ? 'QA / Testing / Debug Mode enabled — Sim Edit, Paxos & Carts, .EML receipts, and Ref Labels are now visible.'
          : 'QA / Testing / Debug Mode disabled — production UI restored.'
      );
    } catch (err) {
      e.target.checked = !enabled;
      e.target.disabled = false;
      showSnackbar(err.message, true);
    }
  });

  document.getElementById('btn-save-easypost-key')?.addEventListener('click', async () => {
    const keyInput = document.getElementById('set-easypost-key');
    const rawKey = (keyInput?.value || '').trim();
    if (!rawKey) {
      showSnackbar('Paste an EasyPost API key before clicking Save Key.', true);
      return;
    }
    try {
      const res = await api('/api/settings', {
        method: 'PUT',
        body: JSON.stringify({ easypost_api_key: rawKey }),
      });
      state.data = res.state;
      state.shippingResult = null;
      renderAll();
      showSnackbar('Saved EasyPost API key (encrypted at rest). Live carrier quotes are now enabled on the Shipping tab.');
    } catch (err) {
      showSnackbar(err.message, true);
    }
  });

  document.getElementById('btn-clear-easypost-key')?.addEventListener('click', async () => {
    try {
      const res = await api('/api/settings', {
        method: 'PUT',
        body: JSON.stringify({ clear_easypost_api_key: true }),
      });
      state.data = res.state;
      state.shippingResult = null;
      renderAll();
      showSnackbar('Cleared EasyPost API key. Shipping tab reverted to offline Haversine estimates.');
    } catch (err) {
      showSnackbar(err.message, true);
    }
  });

  const collectPayload = (syncEtsy) => {
    const typedEasypostKey = (document.getElementById('set-easypost-key')?.value || '').trim();
    const payload = {
      origin_zip: document.getElementById('set-origin-zip').value.trim(),
      origin_country_iso: document.getElementById('set-origin-country').value.trim().toUpperCase(),
      seller_name: document.getElementById('set-seller-name').value.trim(),
      seller_email: document.getElementById('set-seller-email').value.trim(),
      default_shipping_profile_title: document.getElementById('set-sp-title').value.trim(),
      default_shipping_primary_cost: Number(document.getElementById('set-sp-primary').value),
      default_shipping_secondary_cost: Number(document.getElementById('set-sp-secondary').value),
      min_processing_days: Number(document.getElementById('set-min-proc').value),
      max_processing_days: Number(document.getElementById('set-max-proc').value),
      min_delivery_days: Number(document.getElementById('set-min-del').value),
      max_delivery_days: Number(document.getElementById('set-max-del').value),
      accepts_returns: !!document.getElementById('set-accepts-returns').checked,
      accepts_exchanges: !!document.getElementById('set-accepts-exchanges').checked,
      return_deadline_days: Number(document.getElementById('set-return-deadline').value),
      etsy_shipping_profile_id: document.getElementById('set-etsy-profile-select')?.value ?? (s.etsy_shipping_profile_id || ''),
      ebay_verification_token: document.getElementById('set-ebay-verify-token')?.value.trim() ?? (s.ebay_verification_token || ''),
      apply_to_existing_items: !!document.getElementById('set-apply-existing').checked,
      apply_to_etsy_listings: !!document.getElementById('set-apply-etsy-listings')?.checked,
      sync_etsy: syncEtsy,
    };
    if (typedEasypostKey) {
      payload.easypost_api_key = typedEasypostKey;
    }
    return payload;
  };

  const handleSave = async (syncEtsy) => {
    const saveBtn = document.getElementById('btn-save-settings');
    const syncBtn = document.getElementById('btn-save-sync-etsy');
    if (saveBtn) saveBtn.disabled = true;
    if (syncBtn) syncBtn.disabled = true;
    try {
      const res = await api('/api/settings', {
        method: 'PUT',
        body: JSON.stringify(collectPayload(syncEtsy)),
      });
      state.data = res.state;
      if (syncEtsy) state.etsyProfilesLoaded = false;
      renderAll();
      const updatedCount = res.settings?.updated_existing_items || 0;
      const itemNote = updatedCount ? ` Updated ${updatedCount} existing item(s).` : '';
      let etsyNote = '';
      let hasErr = false;
      if (res.etsy_sync?.synced) {
        const modeTag = res.etsy_sync.shipping_profile_type === 'calculated' ? 'Calculated profile preserved' : 'Fixed profile updated';
        const reassigned = res.etsy_sync.reassigned_listings_count || 0;
        const rErrs = res.etsy_sync.reassign_errors || [];
        hasErr = rErrs.length > 0;
        etsyNote =
          ` Synced Etsy Shop #${res.etsy_sync.shop_id} (${modeTag})` +
          (reassigned ? ` & reassigned ${reassigned} Etsy listing(s)` : '') +
          (rErrs.length ? ` (${rErrs.length} listing error: ${rErrs[0].error})` : '') +
          '.';
      }
      showSnackbar(`Settings saved (Origin ZIP ${res.settings.origin_zip}).${itemNote}${etsyNote}`, hasErr);
    } catch (err) {
      if (saveBtn) saveBtn.disabled = false;
      if (syncBtn) syncBtn.disabled = false;
      showSnackbar(err.message, true);
    }
  };

  document.getElementById('btn-save-settings').addEventListener('click', () => handleSave(false));
  const syncBtn = document.getElementById('btn-save-sync-etsy');
  if (syncBtn) {
    syncBtn.addEventListener('click', () => handleSave(true));
  }
}

/* --- Multi-User Supabase Auth Screen & Security (2FA / Passkeys) --- */

function setAuthAlert(message = '', isInfo = false) {
  const el = document.getElementById('auth-alert');
  if (!el) return;
  if (!message) {
    el.hidden = true;
    el.textContent = '';
    el.classList.remove('info');
    return;
  }
  el.textContent = message;
  el.classList.toggle('info', isInfo);
  el.hidden = false;
}

function showAuthScreen(view = 'main', message = '', isInfo = false) {
  const screen = document.getElementById('auth-screen');
  const shell = document.getElementById('app-shell');
  if (screen) screen.hidden = false;
  if (shell) shell.style.display = 'none';
  const mainView = document.getElementById('auth-main-view');
  const mfaView = document.getElementById('auth-mfa-view');
  const blockedView = document.getElementById('auth-blocked-view');
  if (mainView) mainView.hidden = view !== 'main';
  if (mfaView) mfaView.hidden = view !== 'mfa';
  if (blockedView) blockedView.hidden = view !== 'blocked';
  if (view === 'blocked' && message) {
    const bm = document.getElementById('auth-blocked-msg');
    if (bm) bm.textContent = message;
    setAuthAlert('');
  } else {
    setAuthAlert(message, isInfo);
  }
}

function hideAuthScreen() {
  const screen = document.getElementById('auth-screen');
  const shell = document.getElementById('app-shell');
  if (screen) screen.hidden = true;
  if (shell) shell.style.display = '';
  setAuthAlert('');
}

async function syncServerSessionCookie(accessToken) {
  if (!accessToken) return;
  await fetch('/api/auth/session-cookie', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${accessToken}` },
    body: JSON.stringify({ access_token: accessToken }),
  }).catch(() => {});
}

async function handleSignOut() {
  try {
    if (state.supabaseClient) {
      await state.supabaseClient.auth.signOut();
    }
  } catch (_) {}
  state.accessToken = '';
  state._activatingToken = '';
  state.data = null;
  state.adminLoaded = false;
  state.apiTokensLoaded = false;
  state.customDictionary = [];
  state.customDictionaryLoaded = false;
  await fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin' }).catch(() => {});
  if (state.authConfig?.enabled) {
    showAuthScreen('main', 'You have been signed out.', true);
  }
}

function hasOAuthCallbackInUrl() {
  const h = window.location.hash || '';
  const q = window.location.search || '';
  return (
    /[#&](?:access_token|refresh_token|provider_token|error|error_description)=/.test(h) ||
    /[?&](?:code|error|error_description)=/.test(q)
  );
}

function extractOAuthErrorFromUrl() {
  try {
    const qParams = new URLSearchParams(window.location.search || '');
    const hParams = new URLSearchParams((window.location.hash || '').replace(/^#/, ''));
    const desc = qParams.get('error_description') || hParams.get('error_description') || '';
    const err = qParams.get('error') || hParams.get('error') || '';
    if (desc) return desc.replace(/\+/g, ' ');
    if (err) return err.replace(/\+/g, ' ');
  } catch (_) {}
  return '';
}

async function activateSupabaseSession(session) {
  if (!session?.access_token) {
    state.accessToken = '';
    state._activatingToken = '';
    showAuthScreen('main');
    return;
  }
  if (state._activatingToken === session.access_token) {
    return;
  }
  state._activatingToken = session.access_token;

  // Enforce TOTP 2FA challenge if user has verified MFA factor at AAL2
  try {
    const { data: aalData } = await state.supabaseClient.auth.mfa.getAuthenticatorAssuranceLevel();
    if (aalData?.nextLevel === 'aal2' && aalData?.currentLevel !== 'aal2') {
      const { data: factors } = await state.supabaseClient.auth.mfa.listFactors();
      const totpFactor = (factors?.totp || []).find((f) => f.status === 'verified');
      if (totpFactor) {
        state.mfaFactorId = totpFactor.id;
        state._activatingToken = '';
        showAuthScreen('mfa');
        return;
      }
    }
  } catch (_) {}

  state.accessToken = session.access_token;
  await syncServerSessionCookie(session.access_token);
  try {
    await refreshState();
    hideAuthScreen();
    // Clean OAuth callback tokens/codes out of the address bar and restore active tab hash
    if (hasOAuthCallbackInUrl() || !window.location.hash) {
      history.replaceState(null, '', `/#${state.activeTab}`);
    }
  } catch (err) {
    state._activatingToken = '';
    if (err.status === 403 && err.code === 'invite_only') {
      showAuthScreen('blocked', err.message);
    } else if (err.status === 401) {
      showAuthScreen('main', err.message);
    } else {
      showAuthScreen('main', err.message || 'Sign-in failed.');
    }
  }
}

async function openSecurityDialog() {
  const dlg = document.getElementById('security-dialog');
  const body = document.getElementById('security-dialog-body');
  if (!dlg || !body || !state.supabaseClient) return;

  body.innerHTML = '<div style="padding:12px;">Loading your 2FA &amp; Passkey settings…</div>';
  dlg.show();

  const renderSecurityBody = async () => {
    const { data: factors, error } = await state.supabaseClient.auth.mfa.listFactors();
    if (error) {
      body.innerHTML = `<div class="auth-alert">${esc(error.message)}</div>`;
      return;
    }
    const totpList = (factors?.totp || []).filter((f) => f.status === 'verified');

    let passkeys = [];
    let passkeyListNote = '';
    if (typeof state.supabaseClient.auth.passkey?.list === 'function') {
      try {
        const { data: pkData, error: pkErr } = await state.supabaseClient.auth.passkey.list();
        if (pkErr) {
          passkeyListNote = pkErr.message || 'Could not load passkeys.';
        } else if (Array.isArray(pkData)) {
          passkeys = pkData;
        } else if (Array.isArray(pkData?.passkeys)) {
          passkeys = pkData.passkeys;
        }
      } catch (e) {
        passkeyListNote = e?.message || 'Could not load passkeys.';
      }
    }

    body.innerHTML = `
      <div style="display:flex;flex-direction:column;gap:16px;">
        <div class="m3-card" style="padding:14px;">
          <h4 style="margin:0 0 6px;">Two-Factor Authentication (Authenticator App / TOTP)</h4>
          <p style="margin:0 0 10px;font-size:12px;color:var(--md-sys-color-on-surface-variant);">
            Protect your account with Google Authenticator, 1Password, or Apple Passwords.
          </p>
          ${totpList.length ? totpList.map((f) => `
            <div class="row-between" style="padding:8px 10px;border:1px solid var(--md-sys-color-outline-variant);border-radius:6px;margin-bottom:8px;">
              <div><strong>${esc(f.friendly_name || 'Authenticator App')}</strong> <span class="status-badge active">Active</span></div>
              <button type="button" class="user-action-btn btn-unenroll-factor" data-fid="${esc(f.id)}">Remove 2FA</button>
            </div>
          `).join('') : '<div style="font-size:12px;margin-bottom:8px;color:var(--md-sys-color-on-surface-variant);">No authenticator app enrolled yet.</div>'}
          <md-filled-tonal-button id="btn-enroll-totp" type="button">
            <md-icon slot="icon">qr_code_2</md-icon>
            Set Up Authenticator App (2FA)
          </md-filled-tonal-button>
          <div id="totp-enroll-area"></div>
        </div>

        <div class="m3-card" style="padding:14px;">
          <h4 style="margin:0 0 6px;">Passkeys (Face ID / Touch ID / Security Key)</h4>
          <p style="margin:0 0 10px;font-size:12px;color:var(--md-sys-color-on-surface-variant);">
            Sign in passwordlessly using your device's built-in biometric passkey or hardware security key.
          </p>
          ${passkeyListNote ? `<div class="auth-alert" style="margin-bottom:10px;">${esc(passkeyListNote)}</div>` : ''}
          ${passkeys.length ? passkeys.map((pk) => `
            <div class="row-between" style="padding:8px 10px;border:1px solid var(--md-sys-color-outline-variant);border-radius:6px;margin-bottom:8px;">
              <div>
                <strong>${esc(pk.friendly_name || 'Device Passkey')}</strong>
                <span class="status-badge active" style="margin-left:6px;">Active</span>
                ${pk.last_used_at ? `<div style="font-size:11px;color:var(--md-sys-color-on-surface-variant);margin-top:2px;">Last used ${esc(new Date(pk.last_used_at).toLocaleDateString())}</div>` : ''}
              </div>
              <div style="display:flex;gap:6px;">
                <button type="button" class="user-action-btn btn-rename-passkey" data-pkid="${esc(pk.id)}" data-pkname="${esc(pk.friendly_name || 'Device Passkey')}">Rename</button>
                <button type="button" class="user-action-btn btn-delete-passkey" data-pkid="${esc(pk.id)}">Remove</button>
              </div>
            </div>
          `).join('') : '<div style="font-size:12px;margin-bottom:8px;color:var(--md-sys-color-on-surface-variant);">No passkeys registered yet.</div>'}
          <md-filled-button id="btn-enroll-passkey" type="button">
            <md-icon slot="icon">passkey</md-icon>
            Add Passkey on This Device
          </md-filled-button>
        </div>
      </div>
    `;

    body.querySelectorAll('.btn-unenroll-factor').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const { error: uErr } = await state.supabaseClient.auth.mfa.unenroll({ factorId: btn.dataset.fid });
        if (uErr) {
          showSnackbar(uErr.message, true);
        } else {
          showSnackbar('Removed security factor.');
          await renderSecurityBody();
        }
      });
    });

    body.querySelectorAll('.btn-rename-passkey').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const nextName = window.prompt('Enter a new name for this passkey:', btn.dataset.pkname || '');
        if (!nextName || !nextName.trim()) return;
        const { error: rErr } = await state.supabaseClient.auth.passkey.update({
          passkeyId: btn.dataset.pkid,
          friendlyName: nextName.trim().slice(0, 120),
        });
        if (rErr) {
          showSnackbar(rErr.message, true);
        } else {
          showSnackbar('Passkey renamed.');
          await renderSecurityBody();
        }
      });
    });

    body.querySelectorAll('.btn-delete-passkey').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const { error: dErr } = await state.supabaseClient.auth.passkey.delete({
          passkeyId: btn.dataset.pkid,
        });
        if (dErr) {
          showSnackbar(dErr.message, true);
        } else {
          showSnackbar('Passkey removed.');
          await renderSecurityBody();
        }
      });
    });

    body.querySelector('#btn-enroll-totp')?.addEventListener('click', async () => {
      const area = body.querySelector('#totp-enroll-area');
      const { data: enrollData, error: eErr } = await state.supabaseClient.auth.mfa.enroll({
        factorType: 'totp',
        friendlyName: 'SellEverything Authenticator',
      });
      if (eErr) {
        showSnackbar(eErr.message, true);
        return;
      }
      area.innerHTML = `
        <div class="security-qr-wrap">
          <img src="${enrollData.totp.qr_code}" alt="Scan 2FA QR code" />
          <div style="flex:1;min-width:190px;">
            <div style="font-size:12px;font-weight:600;margin-bottom:4px;">1. Scan with your authenticator app</div>
            <div style="font-size:11px;color:var(--md-sys-color-on-surface-variant);margin-bottom:8px;">Or enter secret manually: <code class="mono">${esc(enrollData.totp.secret)}</code></div>
            <div style="font-size:12px;font-weight:600;margin-bottom:4px;">2. Enter the 6-digit code to activate</div>
            <div style="display:flex;gap:8px;align-items:center;">
              <input type="text" id="totp-verify-code" class="inline-input mono" maxlength="6" placeholder="123456" style="width:120px;" />
              <md-filled-button id="btn-confirm-totp" type="button">Verify</md-filled-button>
            </div>
          </div>
        </div>
      `;
      area.querySelector('#btn-confirm-totp')?.addEventListener('click', async () => {
        const code = (area.querySelector('#totp-verify-code')?.value || '').trim();
        const { data: chal, error: cErr } = await state.supabaseClient.auth.mfa.challenge({ factorId: enrollData.id });
        if (cErr) {
          showSnackbar(cErr.message, true);
          return;
        }
        const { error: vErr } = await state.supabaseClient.auth.mfa.verify({
          factorId: enrollData.id,
          challengeId: chal.id,
          code,
        });
        if (vErr) {
          showSnackbar(vErr.message, true);
          return;
        }
        showSnackbar('Two-factor authentication (2FA) is now enabled!');
        await renderSecurityBody();
      });
    });

    body.querySelector('#btn-enroll-passkey')?.addEventListener('click', async () => {
      try {
        if (typeof state.supabaseClient.auth.registerPasskey === 'function') {
          const { data: pkData, error: pErr } = await state.supabaseClient.auth.registerPasskey();
          if (pErr) throw pErr;
          showSnackbar(`Passkey "${pkData?.friendly_name || 'Device Passkey'}" added to your SellEverything account!`);
          await renderSecurityBody();
          return;
        }
        throw new Error('This browser session loaded an older Supabase JS SDK without registerPasskey(). Hard-refresh the page and try again.');
      } catch (err) {
        const msg = err?.message || String(err);
        if (err?.name === 'NotAllowedError') {
          showSnackbar('Passkey prompt was cancelled or timed out.', true);
        } else if (msg.includes('passkey_disabled')) {
          showSnackbar('Passkeys are disabled in Supabase Dashboard → Authentication → Passkeys.', true);
        } else if (msg.includes('webauthn_credential_exists')) {
          showSnackbar('This authenticator is already registered as a passkey on your account.', true);
        } else {
          showSnackbar(`Could not register passkey: ${msg}`, true);
        }
      }
    });
  };

  await renderSecurityBody();
}

function wireAuthUiHandlers() {
  document.getElementById('btn-sign-out')?.addEventListener('click', () => handleSignOut());
  document.getElementById('btn-auth-blocked-signout')?.addEventListener('click', () => handleSignOut());
  document.getElementById('btn-auth-mfa-signout')?.addEventListener('click', () => handleSignOut());
  document.getElementById('btn-open-security')?.addEventListener('click', () => openSecurityDialog());
  document.getElementById('btn-security-close')?.addEventListener('click', () => {
    document.getElementById('security-dialog')?.close();
  });

  const updateAuthFormMode = () => {
    const lbl = document.getElementById('auth-submit-label');
    const toggleBtn = document.getElementById('btn-auth-toggle-mode');
    const pwWrap = document.getElementById('auth-password-wrap');
    const pwInput = document.getElementById('auth-password-input');
    if (state.authMode === 'signup') {
      if (lbl) lbl.textContent = 'Create Beta Account';
      if (toggleBtn) toggleBtn.textContent = 'Already have an account? Sign In';
      if (pwWrap) pwWrap.hidden = false;
      if (pwInput) pwInput.required = true;
    } else if (state.authMode === 'reset') {
      if (lbl) lbl.textContent = 'Send Password Reset Email';
      if (toggleBtn) toggleBtn.textContent = 'Back to Sign In';
      if (pwWrap) pwWrap.hidden = true;
      if (pwInput) pwInput.required = false;
    } else {
      if (lbl) lbl.textContent = 'Sign In';
      if (toggleBtn) toggleBtn.textContent = 'Need an account? Sign Up';
      if (pwWrap) pwWrap.hidden = false;
      if (pwInput) pwInput.required = true;
    }
  };

  document.getElementById('btn-auth-toggle-mode')?.addEventListener('click', () => {
    state.authMode = state.authMode === 'signin' ? 'signup' : 'signin';
    setAuthAlert('');
    updateAuthFormMode();
  });

  document.getElementById('btn-auth-forgot')?.addEventListener('click', () => {
    state.authMode = 'reset';
    setAuthAlert('');
    updateAuthFormMode();
  });

  document.getElementById('btn-auth-google')?.addEventListener('click', async () => {
    if (!state.supabaseClient) return;
    setAuthAlert('');
    const { error } = await state.supabaseClient.auth.signInWithOAuth({
      provider: 'google',
      options: { redirectTo: window.location.origin },
    });
    if (error) setAuthAlert(error.message);
  });

  document.getElementById('btn-auth-facebook')?.addEventListener('click', async () => {
    if (!state.supabaseClient) return;
    setAuthAlert('');
    const { error } = await state.supabaseClient.auth.signInWithOAuth({
      provider: 'facebook',
      options: { redirectTo: window.location.origin, scopes: 'email,public_profile' },
    });
    if (error) setAuthAlert(error.message);
  });

  document.getElementById('btn-auth-passkey')?.addEventListener('click', async () => {
    if (!state.supabaseClient) return;
    setAuthAlert('');
    try {
      if (typeof state.supabaseClient.auth.signInWithPasskey === 'function') {
        const { data, error } = await state.supabaseClient.auth.signInWithPasskey();
        if (error) throw error;
        if (data?.session) await activateSupabaseSession(data.session);
        return;
      }
      throw new Error('Passkeys require a newer Supabase JS SDK. Hard-refresh the page and try again.');
    } catch (err) {
      if (err?.name === 'NotAllowedError') {
        setAuthAlert('Passkey prompt was cancelled or timed out.');
      } else {
        setAuthAlert(err.message || 'Passkey sign-in failed.');
      }
    }
  });

  document.getElementById('auth-email-form')?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    if (!state.supabaseClient) return;
    setAuthAlert('');
    const email = (document.getElementById('auth-email-input')?.value || '').trim();
    const password = document.getElementById('auth-password-input')?.value || '';
    try {
      if (state.authMode === 'reset') {
        const { error } = await state.supabaseClient.auth.resetPasswordForEmail(email, {
          redirectTo: window.location.origin,
        });
        if (error) throw error;
        setAuthAlert('Password reset link sent! Check your email inbox.', true);
        return;
      }
      if (state.authMode === 'signup') {
        const { data, error } = await state.supabaseClient.auth.signUp({
          email,
          password,
          options: { emailRedirectTo: window.location.origin },
        });
        if (error) throw error;
        if (data?.session) {
          await activateSupabaseSession(data.session);
        } else {
          setAuthAlert('Check your email to confirm your account, then sign in.', true);
        }
        return;
      }
      const { data, error } = await state.supabaseClient.auth.signInWithPassword({ email, password });
      if (error) throw error;
      if (data?.session) {
        await activateSupabaseSession(data.session);
      }
    } catch (err) {
      setAuthAlert(err.message || 'Authentication failed.');
    }
  });

  document.getElementById('auth-mfa-form')?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    if (!state.supabaseClient || !state.mfaFactorId) return;
    setAuthAlert('');
    const code = (document.getElementById('auth-mfa-code')?.value || '').trim();
    try {
      const { data: chal, error: cErr } = await state.supabaseClient.auth.mfa.challenge({
        factorId: state.mfaFactorId,
      });
      if (cErr) throw cErr;
      const { error: vErr } = await state.supabaseClient.auth.mfa.verify({
        factorId: state.mfaFactorId,
        challengeId: chal.id,
        code,
      });
      if (vErr) throw vErr;
      const { data: sData } = await state.supabaseClient.auth.getSession();
      if (sData?.session) {
        await activateSupabaseSession(sData.session);
      }
    } catch (err) {
      setAuthAlert(err.message || 'Invalid 2FA code.');
    }
  });
}

async function bootstrapAuthAndApp() {
  wireAuthUiHandlers();
  const oauthErr = extractOAuthErrorFromUrl();
  try {
    const cfgResp = await fetch('/api/auth/config', { credentials: 'same-origin' });
    state.authConfig = (await cfgResp.json().catch(() => ({}))) || { enabled: false };
  } catch (_) {
    state.authConfig = { enabled: false };
  }

  if (!state.authConfig.enabled) {
    hideAuthScreen();
    await refreshState().catch((err) => showSnackbar(err.message, true));
    return;
  }

  // Hide unavailable social providers if customized via SUPABASE_SOCIAL_PROVIDERS
  const providers = new Set(state.authConfig.social_providers || ['google', 'facebook']);
  const gBtn = document.getElementById('btn-auth-google');
  const fBtn = document.getElementById('btn-auth-facebook');
  const pBtn = document.getElementById('btn-auth-passkey');
  if (gBtn) gBtn.hidden = !providers.has('google');
  if (fBtn) fBtn.hidden = !providers.has('facebook');
  if (pBtn) pBtn.hidden = state.authConfig.passkeys_enabled === false;

  try {
    const { createClient } = await import('https://esm.sh/@supabase/supabase-js@2');
    state.supabaseClient = createClient(state.authConfig.supabase_url, state.authConfig.supabase_anon_key, {
      auth: {
        persistSession: true,
        autoRefreshToken: true,
        detectSessionInUrl: true,
        experimental: { passkey: true },
      },
    });

    state.supabaseClient.auth.onAuthStateChange((event, session) => {
      if ((event === 'SIGNED_IN' || event === 'INITIAL_SESSION') && session?.access_token) {
        setTimeout(() => {
          activateSupabaseSession(session);
        }, 0);
      } else if (event === 'TOKEN_REFRESHED' && session?.access_token) {
        state.accessToken = session.access_token;
        syncServerSessionCookie(session.access_token);
      } else if (event === 'SIGNED_OUT') {
        state.accessToken = '';
        state._activatingToken = '';
        showAuthScreen('main');
      }
    });

    const urlParams = new URLSearchParams(window.location.search || '');
    const pkceCode = urlParams.get('code');
    let { data, error: sessionErr } = await state.supabaseClient.auth.getSession();
    if (!data?.session && pkceCode) {
      const exch = await state.supabaseClient.auth.exchangeCodeForSession(pkceCode);
      if (exch?.error) {
        showAuthScreen('main', exch.error.message);
        return;
      }
      data = exch?.data || data;
    }

    if (data?.session) {
      await activateSupabaseSession(data.session);
    } else if (oauthErr) {
      showAuthScreen('main', `Sign-in error: ${oauthErr}`);
    } else if (sessionErr) {
      showAuthScreen('main', `Sign-in error: ${sessionErr.message}`);
    } else {
      showAuthScreen('main');
    }
  } catch (err) {
    showAuthScreen('main', `Could not initialize Supabase Auth SDK: ${err.message}`);
  }
}

// Live 1-second timer for 60-minute cart reservation countdowns
setInterval(() => {
  if (!state.data) return;
  const nowSec = Date.now() / 1000;
  document.querySelectorAll('.countdown-chip[data-expires]').forEach((chip) => {
    const exp = Number(chip.dataset.expires);
    const rem = Math.max(0, Math.floor(exp - nowSec));
    const mins = String(Math.floor(rem / 60)).padStart(2, '0');
    const secs = String(rem % 60).padStart(2, '0');
    chip.textContent = `${mins}:${secs}`;
  });
}, 1000);

window.addEventListener('hashchange', () => {
  if (hasOAuthCallbackInUrl()) return;
  const hashTab = (window.location.hash || '').replace(/^#/, '').trim();
  if (VALID_TABS.has(hashTab) && hashTab !== state.activeTab) {
    switchTab(hashTab, { updateHash: false });
  }
});

// Power-user studio keyboard shortcuts: `/` focus inventory search, `n` add item, `1`–`7` switch tabs
document.addEventListener('keydown', (e) => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const authScreen = document.getElementById('auth-screen');
  if (authScreen && !authScreen.hidden) return;
  if (document.querySelector('md-dialog[open]')) return;
  const path = typeof e.composedPath === 'function' ? e.composedPath() : [e.target];
  const isTyping = path.some((el) => {
    if (!el || !el.tagName) return false;
    const tag = el.tagName.toUpperCase();
    return (
      tag === 'INPUT' ||
      tag === 'TEXTAREA' ||
      tag === 'SELECT' ||
      tag === 'MD-OUTLINED-TEXT-FIELD' ||
      tag === 'MD-FILLED-TEXT-FIELD' ||
      el.isContentEditable
    );
  });
  if (isTyping) return;

  if (e.key === '/') {
    e.preventDefault();
    if (state.activeTab !== 'inventory') switchTab('inventory');
    setTimeout(() => {
      const inp = document.getElementById('inv-search-input');
      if (inp) {
        inp.focus();
        inp.select();
      }
    }, 0);
  } else if (e.key === 'n' || e.key === 'N') {
    e.preventDefault();
    openItemDialog(null);
  } else if (e.key >= '1' && e.key <= '7') {
    const order = ['marketplaces', 'inventory', 'orders', 'consistency', 'shipping', 'offers', 'settings'];
    const target = order[Number(e.key) - 1];
    if (target) switchTab(target);
  }
});

applyTheme(getInitialTheme(), false);
switchTab(getInitialTab(), { updateHash: !hasOAuthCallbackInUrl() });
bootstrapAuthAndApp();
