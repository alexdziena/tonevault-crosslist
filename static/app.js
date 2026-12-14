/* ToneVault Material Design 3 Multi-Channel Gear Crosslister Frontend */

const state = {
  data: null,
  activeTab: 'marketplaces',
  pendingToggleMpId: null,
  pendingAuthMpId: null,
  selectedShippingItemId: null,
  shippingResult: null,
  importPreview: null,
  pendingDeleteSku: null,
  intenseDeleteSpec: null,
  selectedItemIds: new Set(),
  etsyProfiles: [],
  etsyProfilesLoaded: false,
};

const TAB_TITLES = {
  marketplaces: 'Marketplaces & Commission Transparency',
  inventory: 'Inventory, Attributes & Channel Pricing',
  consistency: 'Paxos Inventory Quorum & 60-Min Cart Holds',
  shipping: 'Independent Shipping Cost Optimizer',
  orders: 'Orders, Printable Labels, Inserts & Email Receipts',
  offers: 'Direct Offers, Price Drops & Gross-Sales Optimizer',
  settings: 'Store, Shipping & Policy Settings',
};

const VALID_TABS = new Set(Object.keys(TAB_TITLES));
const ACTIVE_TAB_STORAGE_KEY = 'tonevault.activeTab';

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

function hideSnackbar() {
  const el = document.getElementById('snackbar');
  clearTimeout(showSnackbar._timer);
  showSnackbar._timer = null;
  if (el) {
    el.classList.remove('show', 'snackbar-error');
  }
}

function showSnackbar(message, isError = false, durationMs = 4200) {
  const el = document.getElementById('snackbar');
  el.setAttribute('role', isError ? 'alert' : 'status');
  el.setAttribute('aria-live', isError ? 'assertive' : 'polite');
  el.style.background = isError ? 'var(--md-sys-color-error)' : 'var(--md-sys-color-on-surface)';
  el.style.color = isError ? '#ffffff' : 'var(--md-sys-color-surface)';
  el.innerHTML = `
    <span class="snackbar-text">${esc(message)}</span>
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
    parts.push(`${errs.length} sync error(s): ${errs[0].marketplace_id}: ${errs[0].error}`);
  }
  return { text: parts.join(' • '), hasErrors: errs.length > 0 };
}

async function api(url, options = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  const json = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(json.error || `HTTP ${res.status}`);
  }
  return json;
}

async function refreshState() {
  state.data = await api('/api/state');
  renderAll();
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
    btn.classList.toggle('active', btn.dataset.tab === target);
  });
  document.querySelectorAll('.tab-panel').forEach((panel) => {
    panel.classList.toggle('active', panel.id === `panel-${target}`);
  });
  document.getElementById('page-title').textContent = TAB_TITLES[target] || 'Dashboard';
  renderAll();
}

function renderAll() {
  if (!state.data) return;
  renderKPIs();
  renderOfferPromptBanner();
  if (state.activeTab === 'marketplaces') renderMarketplaces();
  if (state.activeTab === 'inventory') renderInventory();
  if (state.activeTab === 'consistency') renderConsistency();
  if (state.activeTab === 'shipping') renderShipping();
  if (state.activeTab === 'orders') renderOrders();
  if (state.activeTab === 'offers') renderOffers();
  if (state.activeTab === 'settings') renderSettings();
}

function renderOfferPromptBanner() {
  const banner = document.getElementById('offer-prompt-banner');
  if (!banner) return;
  const recs = (state.data.offer_recommendations || []).filter((r) => r.should_prompt);
  if (!recs.length || state.activeTab === 'offers') {
    banner.innerHTML = '';
    return;
  }
  const totalLift = recs.reduce((acc, r) => acc + (r.recommended?.expected_gross_lift || 0), 0);
  const top = recs[0];
  banner.innerHTML = `
    <div class="m3-card" style="padding:12px 18px;border-color:var(--md-sys-color-primary);background:var(--md-sys-color-primary-container);color:var(--md-sys-color-on-primary-container);flex-direction:row;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
      <div>
        <strong>Gross-Sales Optimizer Prompt:</strong> ${recs.length} optimal Reverb/eBay Price-Drop or Direct-Offer opportunity(ies) ready
        (<strong>+${money(totalLift)}</strong> expected 7-day gross lift &bull; Top: <strong>${esc(top.sku)}</strong> via ${esc(top.recommended.action_label)}).
      </div>
      <md-filled-button id="btn-banner-open-offers">
        <md-icon slot="icon">local_offer</md-icon>
        Review &amp; Send Offers
      </md-filled-button>
    </div>
  `;
  document.getElementById('btn-banner-open-offers').onclick = () => switchTab('offers');
}

function renderKPIs() {
  const d = state.data;
  const enabledCount = d.marketplaces.filter((m) => m.enabled).length;
  const totalAvailable = d.items.reduce((acc, it) => acc + it.available_quantity, 0);
  const activeHolds = d.paxos.reservations.filter((r) => r.status === 'active').length;
  const latestToken = d.paxos.recent_decrees.length ? d.paxos.recent_decrees[0].log_index : 0;

  document.getElementById('quorum-pill-text').textContent =
    `Paxos 3/3 Quorum • Token #${latestToken}`;

  document.getElementById('kpi-strip').innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Active Marketplaces</div>
      <div class="kpi-value">${enabledCount} / ${d.marketplaces.length}</div>
      <div class="kpi-sub">All free-to-list (except Etsy $0.20/listing)</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Sellable Gear Units</div>
      <div class="kpi-value">${totalAvailable}</div>
      <div class="kpi-sub">${d.items.length} unique SKUs cataloged</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Active 60-Min Cart Holds</div>
      <div class="kpi-value">${activeHolds}</div>
      <div class="kpi-sub">Auto-restores +1 after 60m expiry</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Orders Fulfilled</div>
      <div class="kpi-value">${d.orders.length}</div>
      <div class="kpi-sub">PDF Labels, Inserts, Receipts &amp; Email</div>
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
        : mp.id === 'facebook'
        ? `<label class="native-select-wrap" style="min-width:170px;">
             <span>Selling Mode</span>
             <select class="mp-payout-select" data-mp="${esc(mp.id)}">
               <option value="cash" ${mp.payout_mode !== 'local_cash' ? 'selected' : ''}>Shipped Checkout (10% fee)</option>
               <option value="local_cash" ${mp.payout_mode === 'local_cash' ? 'selected' : ''}>Local Pickup Cash (0% fee)</option>
             </select>
           </label>`
        : '';

    return `
      <div class="m3-card ${mp.enabled ? 'enabled-card' : ''}">
        <div class="card-top">
          <div>
            <div class="mp-title-row">
              <span class="mp-name">${esc(mp.name)}</span>
              ${mp.is_primary ? '<span class="badge badge-primary">Primary</span>' : '<span class="badge badge-secondary">Free-to-List</span>'}
              ${mp.enabled ? '<span class="badge badge-success">LIVE</span>' : '<span class="badge badge-warning">OFF</span>'}
            </div>
            <div class="mp-domain">${esc(mp.domain)}</div>
          </div>
          <md-switch
            class="mp-toggle"
            data-mp="${esc(mp.id)}"
            ${mp.enabled ? 'selected' : ''}
            aria-label="Toggle ${esc(mp.name)}"
          ></md-switch>
        </div>

        <div class="fee-box">
          <div class="fee-headline">
            <span>Est. Total Fee ($500 guitar + $35 ship)</span>
            <span>${money(bd.total_fees)} (${bd.effective_fee_pct}%)</span>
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
          <ul class="hidden-fee-list">${hiddenItems}</ul>
        </div>

        <div class="btn-row">
          ${feasibilityBadge(mp.cart_feasibility)}
          ${mp.auth?.authenticated
            ? `<span class="badge badge-success">Signed in: ${esc(mp.auth.account_label)}</span>${
                mp.auth?.has_refresh_token ? `<span class="badge badge-primary">Auto-Refresh ON</span>` : ''
              }`
            : mp.auth?.spec?.supports_live_api
            ? `<span class="badge badge-warning">Seller API Not Authenticated</span>`
            : `<span class="badge badge-secondary">CSV/JSON Export Only (No Public API)</span>`}
        </div>
        <div class="feasibility-note">${esc(mp.cart_feasibility_note)}</div>

        <div class="card-footer-actions">
          ${payoutOptions}
          <div class="btn-row">
            <a href="${esc(mp.auth?.store_url || '#')}" target="_blank" rel="noopener">
              <md-outlined-button>
                <md-icon slot="icon">storefront</md-icon>
                Store Homepage
              </md-outlined-button>
            </a>
            <a href="${esc(mp.auth?.api_portal_url || '#')}" target="_blank" rel="noopener">
              <md-outlined-button>
                <md-icon slot="icon">api</md-icon>
                ${esc(mp.auth?.spec?.api_portal_label || 'API Access')}
              </md-outlined-button>
            </a>
            ${mp.auth?.spec?.supports_live_api ? `
              <md-filled-tonal-button class="btn-auth-mp" data-mp="${esc(mp.id)}">
                <md-icon slot="icon">key</md-icon>
                ${mp.auth?.authenticated ? 'Account Auth' : 'Authenticate'}
              </md-filled-tonal-button>` : ''}
            <md-outlined-button class="btn-inspect-fees" data-mp="${esc(mp.id)}">
              <md-icon slot="icon">calculate</md-icon>
              Simulate Fees
            </md-outlined-button>
          </div>
        </div>
      </div>
    `;
  };

  document.getElementById('panel-marketplaces').innerHTML = `
    <div class="section-header">
      <div>
        <h2>Primary Musical Equipment Marketplaces</h2>
        <div class="section-sub">Before enabling any channel, review the complete commission &amp; hidden-fee disclosure dialog.</div>
      </div>
    </div>
    <div class="cards-grid">${primary.map(renderCard).join('')}</div>

    <div class="section-header" style="margin-top:28px;">
      <div>
        <h2>Additional Free-to-List Commission Marketplaces</h2>
        <div class="section-sub">Verified free-to-list resale platforms with transparent shipped vs. local fee breakdowns.</div>
      </div>
    </div>
    <div class="cards-grid">${additional.map(renderCard).join('')}</div>
  `;

  document.querySelectorAll('.mp-toggle').forEach((sw) => {
    sw.addEventListener('change', async (e) => {
      const mpId = e.target.dataset.mp;
      const wantEnable = e.target.selected;
      if (wantEnable) {
        // Revert visual state until fee disclosure is explicitly accepted
        e.target.selected = false;
        await openFeeDisclosureDialog(mpId);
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

function renderInventory() {
  const items = state.data.items;
  const mps = state.data.marketplaces;
  const enabledCount = mps.filter((m) => m.enabled).length;

  // Prune any stale IDs from selection set
  const validIds = new Set(items.map((i) => i.id));
  state.selectedItemIds = new Set([...state.selectedItemIds].filter((id) => validIds.has(id)));
  const selectedCount = state.selectedItemIds.size;
  const allSelected = items.length > 0 && selectedCount === items.length;

  const html = items
    .map((item) => {
      const isSelected = state.selectedItemIds.has(item.id);
      const enabledChannels = item.channels.filter((c) => c.enabled);
      const rowsHtml = (enabledChannels.length ? enabledChannels : item.channels.slice(0, 4))
        .map((ch) => {
          const ruleText =
            ch.pricing_mode === 'match_base'
              ? 'Match Base'
              : ch.pricing_mode === 'fixed'
              ? `Fixed (${money(ch.custom_price)})`
              : `${ch.percent_of_ref}% of ${ch.ref_marketplace_id}`;
          const mpObj = mps.find((m) => m.id === ch.marketplace_id);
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
            ? `<div style="font-size:11px;color:var(--md-sys-color-on-surface-variant);margin-top:3px;">Category: <strong>${esc(ch.matched_category_name)}</strong>${ch.matched_category_confidence ? ` (${ch.matched_category_confidence}%)` : ''}</div>`
            : '';
          const activateEtsyBtn = canActivateEtsyDraft
            ? `<md-filled-tonal-button class="btn-activate-etsy-draft" data-item="${esc(item.id)}" title="Publish this Etsy draft live ($0.20 Etsy listing fee)" style="--md-filled-tonal-button-container-height:28px;margin-left:6px;">
                 <md-icon slot="icon">rocket_launch</md-icon>
                 Publish Draft
               </md-filled-tonal-button>`
            : '';
          const activateEbayBtn = canActivateEbayDraft
            ? `<md-filled-tonal-button class="btn-activate-ebay-draft" data-item="${esc(item.id)}" title="Publish this eBay draft live (uses Business Policies Offer or Trading API fallback)" style="--md-filled-tonal-button-container-height:28px;margin-left:6px;">
                 <md-icon slot="icon">rocket_launch</md-icon>
                 Publish Draft
               </md-filled-tonal-button>`
            : '';
          const syncLiveBtn = canSyncLive
            ? `<md-outlined-button class="btn-sync-channel" data-item="${esc(item.id)}" data-mp="${esc(ch.marketplace_id)}" title="Push attributes &amp; fuzzy-matched category to ${esc(ch.marketplace_name)}" style="--md-outlined-button-container-height:28px;margin-left:6px;">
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
          const fbPersonalControls =
            ch.marketplace_id === 'facebook_personal' && ch.enabled
              ? `<div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;">
                   ${
                     ch.is_live_remote && ch.listing_url
                       ? `<a href="${esc(ch.listing_url)}" target="_blank" rel="noopener" class="listing-link">
                            Live Listing <span class="material-symbols-rounded" style="font-size:15px;">open_in_new</span>
                          </a>`
                       : ''
                   }
                   <md-filled-tonal-button class="btn-copy-fb-personal" data-item="${esc(item.id)}" title="Open guided Facebook Marketplace (Personal) post helper with field-by-field copy, photo ZIP download, and Chrome extension auto-fill" style="--md-filled-tonal-button-container-height:28px;">
                     <md-icon slot="icon">storefront</md-icon>
                     Post to FB
                   </md-filled-tonal-button>
                   ${
                     !(ch.is_live_remote && ch.listing_url)
                       ? `<a href="https://www.facebook.com/marketplace/create/item" target="_blank" rel="noopener" class="fb-create-link" style="display:inline-flex;align-items:center;gap:3px;font-size:12px;font-weight:600;color:var(--md-sys-color-primary);text-decoration:none;">
                            Create on FB <span class="material-symbols-rounded" style="font-size:15px;">open_in_new</span>
                          </a>`
                       : ''
                   }
                 </div>`
              : '';
          const linkCell =
            fbPersonalControls
              ? fbPersonalControls
              : ch.enabled && ch.is_live_remote
              ? `<div style="display:flex;align-items:center;flex-wrap:wrap;gap:4px;">
                   ${
                     ch.listing_url
                       ? `<a href="${esc(ch.listing_url)}" target="_blank" rel="noopener" class="listing-link">
                            ${linkLabel} <span class="material-symbols-rounded" style="font-size:15px;">open_in_new</span>
                          </a>`
                       : `<span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);" title="eBay API Inventory Items do not appear in Seller Hub until published live">API Draft (not in Seller Hub until published)</span>`
                   }
                   ${activateEtsyBtn}
                   ${activateEbayBtn}
                   ${syncLiveBtn}
                 </div>`
              : canPublish
              ? `<md-outlined-button class="btn-publish-channel" data-item="${esc(item.id)}" data-mp="${esc(ch.marketplace_id)}" style="--md-outlined-button-container-height:30px;">
                   <md-icon slot="icon">publish</md-icon>
                   ${isDraftChannel ? 'Create Draft' : 'Publish Live'}
                 </md-outlined-button>`
              : ch.enabled && item.is_demo
              ? '<span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">Demo — Push Blocked</span>'
              : ch.enabled && isPublishableApi && !mpObj?.auth?.authenticated
              ? '<span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">Auth required on Channels</span>'
              : ch.enabled
              ? '<span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">Use CSV/JSON Export</span>'
              : '<span style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">Not listed</span>';
          return `
            <tr>
              <td>
                <strong>${esc(ch.marketplace_name)}</strong>
                ${statusBadge}
                ${matchedCatLine}
              </td>
              <td class="mono">${ch.is_live_remote ? esc(ch.external_listing_id) : '—'}</td>
              <td>${linkCell}</td>
              <td><strong>${money(ch.resolved_price)}</strong><br><span style="font-size:11px;color:var(--md-sys-color-on-surface-variant);">${esc(ruleText)}</span></td>
              <td>${money(ch.estimated_fees.total_fees)} <span style="font-size:11px;">(${ch.estimated_fees.effective_fee_pct}%)</span></td>
              <td><strong>${ch.enabled && ch.is_live_remote ? ch.synced_quantity : '—'}</strong></td>
              <td class="mono">rev ${ch.synced_attribute_revision} / tok ${ch.last_fencing_token}</td>
            </tr>
          `;
        })
        .join('');

      const shipWarnHtml = (item.shipping_warnings || []).length
        ? `<div style="margin-top:8px;padding:8px 10px;border-radius:10px;background:var(--md-sys-color-warning-container);color:var(--md-sys-color-on-warning-container);font-size:12px;display:flex;align-items:flex-start;gap:6px;">
             <span class="material-symbols-rounded" style="font-size:16px;margin-top:1px;">warning</span>
             <div><strong>Shipping Policy Alert:</strong> ${item.shipping_warnings.map((w) => esc(w)).join(' ')}</div>
           </div>`
        : '';

      return `
        <div class="item-card ${isSelected ? 'selected-item-card' : ''}">
          <div class="item-header">
            <div>
              <label class="sku-select-wrap">
                <md-checkbox class="sku-select-cb" data-item-id="${esc(item.id)}" ${isSelected ? 'checked' : ''} aria-label="Select ${esc(item.sku)}"></md-checkbox>
                <span style="font-size:18px;font-weight:700;">${esc(item.title)}</span>
              </label>
              <div class="item-meta">
                ${item.is_demo ? '<span class="badge badge-warning">TEST/DEMO &bull; Live Push Blocked</span>' : ''}
                <span class="badge badge-primary">${esc(item.category)}</span>
                <span class="badge badge-secondary">SKU: ${esc(item.sku)}</span>
                <span class="badge badge-secondary">${esc(item.condition)}</span>
                <span class="badge badge-secondary">Base: ${money(item.base_price)}</span>
                <span class="badge ${item.available_quantity > 0 ? 'badge-success' : 'badge-error'}">
                  Avail: ${item.available_quantity} / Total: ${item.total_quantity} (Held: ${item.reserved_quantity}, Sold: ${item.sold_quantity})
                </span>
                <span class="badge badge-secondary">Attr Rev #${item.attribute_revision}</span>
              </div>
              <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-top:8px;">
                ${esc(item.brand)} ${esc(item.model)} (${esc(item.year || 'N/A')}) &bull; Finish: ${esc(item.finish_color || 'N/A')} &bull;
                Origin: ${esc(item.origin_zip)} &bull; Item: ${item.weight_lbs} lbs, ${item.length_in}x${item.width_in}x${item.height_in}" &bull;
                Boxed (+2lb/+10%): <strong>${item.boxed_dimensions?.weight_lbs ?? item.weight_lbs} lbs, ${item.boxed_dimensions?.length_in ?? item.length_in}x${item.boxed_dimensions?.width_in ?? item.width_in}x${item.boxed_dimensions?.height_in ?? item.height_in}"</strong> &bull;
                Best Est. Ship: <strong>${money(item.shipping_preview.recommended.cost)}</strong> (${esc(item.shipping_preview.recommended.provider)})
              </div>
              ${shipWarnHtml}
            </div>
            <div class="btn-row">
              <md-filled-tonal-button class="btn-edit-item" data-item="${esc(item.id)}">
                <md-icon slot="icon">edit</md-icon>
                Edit Attributes
              </md-filled-tonal-button>
              <md-outlined-button class="btn-config-pricing" data-item="${esc(item.id)}">
                <md-icon slot="icon">price_change</md-icon>
                Channel Pricing
              </md-outlined-button>
              <md-outlined-button class="btn-sim-ext-edit" data-item="${esc(item.id)}">
                <md-icon slot="icon">cloud_sync</md-icon>
                Simulate Marketplace Edit
              </md-outlined-button>
              <md-filled-button class="btn-quick-sell" data-item="${esc(item.id)}" ${item.available_quantity < 1 ? 'disabled' : ''}>
                <md-icon slot="icon">shopping_bag</md-icon>
                Sell Now
              </md-filled-button>
              <md-outlined-button class="btn-delete-sku danger-outlined-btn" data-sku="${esc(item.sku)}">
                <md-icon slot="icon">delete</md-icon>
                Delete SKU
              </md-outlined-button>
            </div>
          </div>

          <div class="channel-table-wrap">
            <table class="m3-table">
              <thead>
                <tr>
                  <th>Marketplace</th>
                  <th>External ID</th>
                  <th>Live Listing</th>
                  <th>Channel Price</th>
                  <th>Est. Fees</th>
                  <th>Synced Qty</th>
                  <th>Rev / Fence Token</th>
                </tr>
              </thead>
              <tbody>${rowsHtml}</tbody>
            </table>
          </div>
        </div>
      `;
    })
    .join('');

  const categories = [...new Set(items.map((i) => i.category))];
  const catOptions = categories.length
    ? categories.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join('')
    : '<option value="">No categories</option>';
  const authPublishMps = mps.filter(
    (m) => m.enabled && m.auth?.authenticated && ['etsy', 'facebook', 'reverb', 'depop', 'ebay'].includes(m.id)
  );
  const nonDemoSelectedIds = [...state.selectedItemIds].filter((id) => {
    const it = items.find((x) => x.id === id);
    return it && !it.is_demo;
  });
  const etsyAuthed = !!mps.find((m) => m.id === 'etsy' && m.enabled && m.auth?.authenticated);
  const selectedEtsyDraftIds = nonDemoSelectedIds.filter((id) => {
    const it = items.find((x) => x.id === id);
    return (it?.channels || []).some(
      (ch) => ch.marketplace_id === 'etsy' && ch.enabled && ch.is_live_remote && ch.status === 'draft'
    );
  });
  const ebayAuthed = !!mps.find((m) => m.id === 'ebay' && m.enabled && m.auth?.authenticated);
  const selectedEbayDraftIds = nonDemoSelectedIds.filter((id) => {
    const it = items.find((x) => x.id === id);
    return (it?.channels || []).some(
      (ch) => ch.marketplace_id === 'ebay' && ch.enabled && ch.is_live_remote && ch.status === 'draft'
    );
  });

  document.getElementById('panel-inventory').innerHTML = `
    <div class="section-header">
      <div>
        <h2>Catalog &amp; Multi-Channel Sync (${enabledCount} Marketplaces Enabled)</h2>
        <div class="section-sub">Attribute changes in the app or polled from any marketplace propagate automatically across published channels.</div>
      </div>
      <div class="btn-row">
        <md-filled-tonal-button id="btn-open-import">
          <md-icon slot="icon">cloud_download</md-icon>
          Import from Marketplace
        </md-filled-tonal-button>
      </div>
    </div>

    <div class="bulk-toolbar">
      <div class="btn-row">
        <md-outlined-button id="btn-select-all" ${items.length ? '' : 'disabled'}>
          <md-icon slot="icon">${allSelected ? 'deselect' : 'select_all'}</md-icon>
          ${allSelected ? 'Deselect All' : 'Select All'}
        </md-outlined-button>
        <span class="badge ${selectedCount ? 'badge-primary' : 'badge-secondary'}" id="selected-count-badge">
          ${selectedCount} SKU${selectedCount === 1 ? '' : 's'} selected
        </span>
      </div>
      <div class="btn-row">
        <md-filled-tonal-button id="btn-bulk-edit" ${selectedCount ? '' : 'disabled'}>
          <md-icon slot="icon">edit_note</md-icon>
          Bulk Edit (${selectedCount})
        </md-filled-tonal-button>
        <md-filled-button id="btn-bulk-delete" class="danger-filled-btn" ${selectedCount ? '' : 'disabled'}>
          <md-icon slot="icon">delete_sweep</md-icon>
          Bulk Delete (${selectedCount})
        </md-filled-button>
      </div>
    </div>

    ${authPublishMps.length ? `<div class="bulk-toolbar" style="margin-top:-6px;">
      <div class="btn-row">
        <span class="material-symbols-rounded" style="color:var(--md-sys-color-primary);">publish</span>
        <strong>Publish to Live Channel:</strong>
        <select id="publish-channel-select" class="inline-input" style="width:auto;min-width:190px;">
          ${authPublishMps.map((m) => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join('')}
        </select>
        <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;">
          <input type="checkbox" id="publish-activate-cb" />
          Activate immediately (leave unchecked for free Etsy/Reverb drafts)
        </label>
      </div>
      <div class="btn-row">
        <md-filled-tonal-button id="btn-bulk-publish" ${nonDemoSelectedIds.length ? '' : 'disabled'}>
          <md-icon slot="icon">rocket_launch</md-icon>
          Publish Selected (${nonDemoSelectedIds.length})
        </md-filled-tonal-button>
        ${etsyAuthed ? `<md-filled-button id="btn-bulk-activate-etsy-drafts" ${selectedEtsyDraftIds.length ? '' : 'disabled'} title="Publish selected unpublished Etsy drafts live ($0.20 Etsy listing fee each)">
          <md-icon slot="icon">publish</md-icon>
          Publish Etsy Drafts (${selectedEtsyDraftIds.length})
        </md-filled-button>` : ''}
        ${ebayAuthed ? `<md-filled-button id="btn-bulk-activate-ebay-drafts" ${selectedEbayDraftIds.length ? '' : 'disabled'} title="Publish selected unpublished eBay drafts live">
          <md-icon slot="icon">publish</md-icon>
          Publish eBay Drafts (${selectedEbayDraftIds.length})
        </md-filled-button>` : ''}
      </div>
    </div>` : ''}

    <div class="bulk-toolbar" style="margin-top:-6px;">
      <div class="btn-row">
        <span class="material-symbols-rounded" style="color:var(--md-sys-color-primary);">ios_share</span>
        <strong>Export Channel CSV/JSON:</strong>
        <select id="export-channel-select" class="inline-input" style="width:auto;min-width:210px;" ${items.length ? '' : 'disabled'}>
          <option value="facebook_personal">Facebook Marketplace (Personal)</option>
          <option value="mercari">Mercari</option>
          <option value="offerup">OfferUp (Local Pickup)</option>
          <option value="poshmark">Poshmark</option>
          <option value="depop">Depop</option>
          <option value="sweetwater">Sweetwater Gear Exchange</option>
        </select>
      </div>
      <div class="btn-row">
        <md-outlined-button id="btn-export-channel-csv" ${items.length ? '' : 'disabled'}>
          <md-icon slot="icon">table_view</md-icon>
          Export CSV${selectedCount ? ` (${selectedCount})` : ''}
        </md-outlined-button>
        <md-outlined-button id="btn-export-channel-json" ${items.length ? '' : 'disabled'}>
          <md-icon slot="icon">data_object</md-icon>
          Export JSON${selectedCount ? ` (${selectedCount})` : ''}
        </md-outlined-button>
      </div>
    </div>

    <div class="danger-zone-bar">
      <div class="danger-zone-title">
        <span class="material-symbols-rounded">dangerous</span>
        INVENTORY DANGER ZONE — BULK DESTRUCTIVE ACTIONS
      </div>
      <div class="btn-row">
        <select id="del-cat-select" class="inline-input" style="width:auto;min-width:190px;border-color:#d50000;" ${categories.length ? '' : 'disabled'}>
          ${catOptions}
        </select>
        <md-outlined-button id="btn-delete-category" class="danger-outlined-btn" ${categories.length ? '' : 'disabled'}>
          <md-icon slot="icon">folder_delete</md-icon>
          Delete Category
        </md-outlined-button>
        <md-filled-button id="btn-delete-all" class="danger-filled-btn" ${items.length ? '' : 'disabled'}>
          <md-icon slot="icon">delete_forever</md-icon>
          DELETE ALL INVENTORY
        </md-filled-button>
      </div>
    </div>

    ${enabledCount === 0 ? `<div class="m3-card" style="margin-bottom:16px;border-color:var(--md-sys-color-warning);">
      <strong>No marketplaces enabled yet.</strong> Visit the <strong>Channels</strong> tab to review full fees and toggle on Reverb, Sweetwater, eBay, Etsy, or others.
    </div>` : ''}
    ${items.length ? html : `<div class="m3-card"><strong>Inventory is empty.</strong> Click <strong>Add Gear</strong> or <strong>Import from Marketplace</strong> to add musical equipment.</div>`}
  `;

  document.getElementById('btn-export-channel-csv').addEventListener('click', () => {
    const mpId = document.getElementById('export-channel-select').value;
    exportMarketplaceListings(mpId, 'csv');
  });
  document.getElementById('btn-export-channel-json').addEventListener('click', () => {
    const mpId = document.getElementById('export-channel-select').value;
    exportMarketplaceListings(mpId, 'json');
  });
  const bulkPubBtn = document.getElementById('btn-bulk-publish');
  if (bulkPubBtn) {
    bulkPubBtn.addEventListener('click', async () => {
      const mpId = document.getElementById('publish-channel-select').value;
      const activate = !!document.getElementById('publish-activate-cb')?.checked;
      bulkPubBtn.disabled = true;
      showSnackbar(`Publishing ${nonDemoSelectedIds.length} item(s) to ${mpId}...`);
      try {
        const res = await api('/api/inventory/publish', {
          method: 'POST',
          body: JSON.stringify({ item_ids: nonDemoSelectedIds, marketplace_id: mpId, activate }),
        });
        state.data = res.state;
        renderAll();
        const catSummaryList = [...new Set((res.results || []).map((r) => formatCategoryBadgeText(r.matched_category)).filter(Boolean))];
        const catHint = catSummaryList.length
          ? ` • Category matched: ${catSummaryList.slice(0, 3).join(', ')}${catSummaryList.length > 3 ? '…' : ''}`
          : '';
        const errHint = res.error_count ? ` (${res.error_count} failed: ${res.errors[0]?.error || ''})` : '';
        showSnackbar(
          `Published ${res.published_count} to ${mpId}, skipped ${res.skipped_count}${catHint}${errHint}`,
          res.error_count > 0,
          8000
        );
      } catch (err) {
        bulkPubBtn.disabled = false;
        showSnackbar(err.message, true);
      }
    });
  }
  const bulkActivateEtsyBtn = document.getElementById('btn-bulk-activate-etsy-drafts');
  const setBtnBusy = (btn, busy, busyText) => {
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
  };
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
        state.data = res.state;
        renderAll();
        const errHint = res.error_count ? ` (${res.error_count} failed: ${res.errors[0]?.error || ''})` : '';
        showSnackbar(
          `Published ${res.activated_count} Etsy draft(s) live, skipped ${res.skipped_count}${errHint}`,
          res.error_count > 0,
          8000
        );
      } catch (err) {
        setBtnBusy(bulkActivateEtsyBtn, false);
        showSnackbar(err.message, true);
      }
    });
  }
  document.querySelectorAll('.btn-activate-etsy-draft').forEach((btn) =>
    btn.addEventListener('click', async () => {
      const itemId = btn.dataset.item;
      setBtnBusy(btn, true, 'Publishing...');
      showSnackbar('Publishing Etsy draft live...');
      try {
        const res = await api(`/api/items/${encodeURIComponent(itemId)}/activate/etsy`, {
          method: 'POST',
          body: JSON.stringify({}),
        });
        state.data = res.state;
        renderAll();
        const r = res.result || {};
        if (r.already_active) {
          showSnackbar(`Etsy listing ${r.external_listing_id} is already live.`);
        } else {
          showSnackbar(`Published Etsy draft live (ID: ${r.external_listing_id})!`, false, 8000);
        }
      } catch (err) {
        setBtnBusy(btn, false);
        showSnackbar(err.message, true);
      }
    })
  );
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
        state.data = res.state;
        renderAll();
        const errHint = res.error_count ? ` (${res.error_count} failed: ${res.errors[0]?.error || ''})` : '';
        showSnackbar(
          `Published ${res.activated_count} eBay draft(s) live, skipped ${res.skipped_count}${errHint}`,
          res.error_count > 0,
          8000
        );
      } catch (err) {
        setBtnBusy(bulkActivateEbayBtn, false);
        showSnackbar(err.message, true);
      }
    });
  }
  document.querySelectorAll('.btn-activate-ebay-draft').forEach((btn) =>
    btn.addEventListener('click', async () => {
      const itemId = btn.dataset.item;
      setBtnBusy(btn, true, 'Publishing...');
      showSnackbar('Publishing eBay draft live...');
      try {
        const res = await api(`/api/items/${encodeURIComponent(itemId)}/activate/ebay`, {
          method: 'POST',
          body: JSON.stringify({}),
        });
        state.data = res.state;
        renderAll();
        const r = res.result || {};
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
        showSnackbar(err.message, true);
      }
    })
  );
  document.querySelectorAll('.btn-copy-fb-personal').forEach((btn) =>
    btn.addEventListener('click', () => {
      openFacebookPersonalModal(btn.dataset.item);
    })
  );
  document.querySelectorAll('.btn-publish-channel').forEach((btn) =>
    btn.addEventListener('click', async () => {
      const itemId = btn.dataset.item;
      const mpId = btn.dataset.mp;
      const activate = !!document.getElementById('publish-activate-cb')?.checked;
      btn.disabled = true;
      showSnackbar(`Publishing to ${mpId}...`);
      try {
        const res = await api(`/api/items/${encodeURIComponent(itemId)}/publish/${encodeURIComponent(mpId)}`, {
          method: 'POST',
          body: JSON.stringify({ activate }),
        });
        state.data = res.state;
        renderAll();
        const r = res.result || {};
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
        btn.disabled = false;
        showSnackbar(err.message, true);
      }
    })
  );
  document.querySelectorAll('.btn-sync-channel').forEach((btn) =>
    btn.addEventListener('click', async () => {
      const itemId = btn.dataset.item;
      const mpId = btn.dataset.mp;
      btn.disabled = true;
      showSnackbar(`Syncing attributes & category to ${mpId}...`);
      try {
        const res = await api(`/api/items/${encodeURIComponent(itemId)}/sync-live/${encodeURIComponent(mpId)}`, {
          method: 'POST',
          body: JSON.stringify({}),
        });
        state.data = res.state;
        renderAll();
        const ls = res.live_sync || {};
        const syncedRow = (ls.synced || [])[0];
        if (ls.error_count > 0) {
          showSnackbar(`Sync to ${mpId} failed: ${ls.errors[0]?.error || 'Unknown error'}`, true);
        } else if (syncedRow) {
          const catText = formatCategoryBadgeText(syncedRow.matched_category);
          showSnackbar(
            `Synced to ${mpId} (ID: ${syncedRow.external_listing_id})${catText ? ` • Category matched: ${catText}` : ''}`,
            false,
            8000
          );
        } else {
          showSnackbar(`No remote changes pushed for ${mpId}.`);
        }
      } catch (err) {
        btn.disabled = false;
        showSnackbar(err.message, true);
      }
    })
  );
  document.getElementById('btn-open-import').addEventListener('click', openImportDialog);
  document.getElementById('btn-select-all').addEventListener('click', () => {
    if (state.selectedItemIds.size === items.length) {
      state.selectedItemIds.clear();
    } else {
      state.selectedItemIds = new Set(items.map((i) => i.id));
    }
    renderInventory();
  });
  document.getElementById('btn-bulk-edit').addEventListener('click', openBulkEditDialog);
  document.getElementById('btn-bulk-delete').addEventListener('click', () => {
    const selectedItems = items.filter((i) => state.selectedItemIds.has(i.id));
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

  document.querySelectorAll('.sku-select-cb').forEach((cb) => {
    cb.addEventListener('change', (e) => {
      const id = e.target.dataset.itemId;
      if (e.target.checked) state.selectedItemIds.add(id);
      else state.selectedItemIds.delete(id);
      renderInventory();
    });
  });
  document.getElementById('btn-delete-category').addEventListener('click', () => {
    const cat = document.getElementById('del-cat-select').value;
    if (cat) openIntenseDeleteDialog('category', cat);
  });
  document.getElementById('btn-delete-all').addEventListener('click', () => openIntenseDeleteDialog('all', null));

  document.querySelectorAll('.btn-edit-item').forEach((b) =>
    b.addEventListener('click', () => openItemDialog(b.dataset.item))
  );
  document.querySelectorAll('.btn-config-pricing').forEach((b) =>
    b.addEventListener('click', () => openPricingDialog(b.dataset.item))
  );
  document.querySelectorAll('.btn-sim-ext-edit').forEach((b) =>
    b.addEventListener('click', () => openExtEditDialog(b.dataset.item))
  );
  document.querySelectorAll('.btn-quick-sell').forEach((b) =>
    b.addEventListener('click', () => openCheckoutDialog(b.dataset.item, null))
  );
  document.querySelectorAll('.btn-delete-sku').forEach((b) =>
    b.addEventListener('click', () => openSkuDeleteDialog(b.dataset.sku))
  );
}

function openItemDialog(itemId = null) {
  const item = itemId ? state.data.items.find((i) => i.id === itemId) : null;
  document.getElementById('item-dialog-title').textContent = item
    ? `Edit Attributes — ${item.sku} (Propagates Everywhere)`
    : 'Add Used Musical Equipment';
  document.getElementById('edit-item-id').value = item ? item.id : '';
  document.getElementById('f-title').value = item ? item.title : '';
  document.getElementById('f-sku').value = item ? item.sku : `GEAR-${Math.floor(1000 + Math.random() * 9000)}`;
  document.getElementById('f-brand').value = item ? item.brand : '';
  document.getElementById('f-model').value = item ? item.model : '';
  document.getElementById('f-year').value = item ? item.year : '';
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
  document.getElementById('f-origin-zip').value = item
    ? item.origin_zip
    : (state.data?.settings?.origin_zip || '37203');
  document.getElementById('f-description').value = item ? item.description : '';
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
}

function openPricingDialog(itemId) {
  const item = state.data.items.find((i) => i.id === itemId);
  document.getElementById('pricing-dialog-title').textContent = `Channel Pricing — ${item.title}`;

  const rows = item.channels
    .map((ch) => {
      const otherMps = state.data.marketplaces.filter((m) => m.id !== ch.marketplace_id);
      return `
        <div class="m3-card" style="padding:14px;margin-bottom:10px;">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <strong>${esc(ch.marketplace_name)} ${ch.enabled ? '(Enabled)' : '(Off)'}</strong>
            <span class="badge badge-primary">Resolved: ${money(ch.resolved_price)} | Est. Fees: ${money(ch.estimated_fees.total_fees)}</span>
          </div>
          <div class="form-grid" style="margin-top:8px;">
            <label class="native-select-wrap">
              <span>Pricing Mode</span>
              <select class="pr-mode" data-mp="${esc(ch.marketplace_id)}">
                <option value="match_base" ${ch.pricing_mode === 'match_base' ? 'selected' : ''}>Match Base (${money(item.base_price)})</option>
                <option value="fixed" ${ch.pricing_mode === 'fixed' ? 'selected' : ''}>Custom Fixed Price ($)</option>
                <option value="percent_of_marketplace" ${ch.pricing_mode === 'percent_of_marketplace' ? 'selected' : ''}>% of Another Marketplace</option>
              </select>
            </label>
            <label class="native-select-wrap">
              <span>Fixed Price ($)</span>
              <input type="number" step="0.01" class="inline-input pr-fixed" data-mp="${esc(ch.marketplace_id)}" value="${ch.custom_price ?? item.base_price}" />
            </label>
            <label class="native-select-wrap">
              <span>Reference Marketplace</span>
              <select class="pr-ref" data-mp="${esc(ch.marketplace_id)}">
                ${otherMps
                  .map((o) => `<option value="${esc(o.id)}" ${ch.ref_marketplace_id === o.id ? 'selected' : ''}>${esc(o.name)}</option>`)
                  .join('')}
              </select>
            </label>
            <label class="native-select-wrap">
              <span>Percentage (%)</span>
              <input type="number" step="0.1" class="inline-input pr-pct" data-mp="${esc(ch.marketplace_id)}" value="${ch.percent_of_ref ?? 105}" />
            </label>
          </div>
          <div style="display:flex;justify-content:flex-end;">
            <md-filled-tonal-button class="btn-save-pr" data-mp="${esc(ch.marketplace_id)}">Apply Rule</md-filled-tonal-button>
          </div>
        </div>
      `;
    })
    .join('');

  document.getElementById('pricing-dialog-body').innerHTML = rows;
  document.querySelectorAll('.btn-save-pr').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const mpId = btn.dataset.mp;
      const mode = document.querySelector(`.pr-mode[data-mp="${mpId}"]`).value;
      const fixed = document.querySelector(`.pr-fixed[data-mp="${mpId}"]`).value;
      const refMp = document.querySelector(`.pr-ref[data-mp="${mpId}"]`).value;
      const pct = document.querySelector(`.pr-pct[data-mp="${mpId}"]`).value;
      try {
        const res = await api(`/api/items/${itemId}/pricing/${mpId}`, {
          method: 'PUT',
          body: JSON.stringify({
            pricing_mode: mode,
            custom_price: mode === 'fixed' ? Number(fixed) : null,
            ref_marketplace_id: mode === 'percent_of_marketplace' ? refMp : null,
            percent_of_ref: mode === 'percent_of_marketplace' ? Number(pct) : null,
          }),
        });
        state.data = res.state;
        openPricingDialog(itemId);
        renderAll();
        showSnackbar(`Updated ${mpId} price to ${money(res.resolved_prices[mpId])}`);
      } catch (err) {
        showSnackbar(err.message, true);
      }
    });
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

async function runShippingComparison(payload) {
  state.shippingResult = await api('/api/shipping/compare', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  renderShipping();
}

function renderShipping() {
  const items = state.data.items;
  const selected = items.find((i) => i.id === state.selectedShippingItemId) || items[0];
  state.selectedShippingItemId = selected.id;
  const res = state.shippingResult || selected.shipping_preview;

  const quotesHtml = res.quotes
    .map(
      (q) => `
      <tr class="${q.is_recommended ? 'winner-row' : ''}">
        <td>
          <strong>${esc(q.provider)}</strong>
          ${q.is_recommended ? '<span class="badge badge-success">LOWEST VERIFIED</span>' : ''}
          ${q.is_marketplace_default ? '<span class="badge badge-warning">Marketplace Default</span>' : ''}
        </td>
        <td>${esc(q.carrier)} &bull; ${esc(q.service)}</td>
        <td class="mono"><strong>${money(q.cost)}</strong></td>
        <td>${esc(q.transit_days)} days</td>
        <td style="font-size:12px;">${esc(q.notes)}</td>
      </tr>`
    )
    .join('');

  document.getElementById('panel-shipping').innerHTML = `
    <div class="m3-card">
      <div class="section-header" style="margin-top:0;">
        <div>
          <h2>Independent Multi-Carrier Shipping Optimizer</h2>
          <div class="section-sub">Shops Pirate Ship, Shippo, and EasyPost independently before ever accepting a marketplace's default shipping label.</div>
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
              .map((m) => `<option value="${esc(m.id)}" ${m.id === res.marketplace_id ? 'selected' : ''}>${esc(m.name)}</option>`)
              .join('')}
          </select>
        </label>
        <md-outlined-text-field label="Boxed Weight (lbs)" id="ship-w" type="number" step="0.1" value="${selected.boxed_dimensions?.weight_lbs ?? selected.weight_lbs}"></md-outlined-text-field>
        <md-outlined-text-field label="Boxed Length (in)" id="ship-l" type="number" step="1" value="${selected.boxed_dimensions?.length_in ?? selected.length_in}"></md-outlined-text-field>
        <md-outlined-text-field label="Boxed Width (in)" id="ship-wi" type="number" step="1" value="${selected.boxed_dimensions?.width_in ?? selected.width_in}"></md-outlined-text-field>
        <md-outlined-text-field label="Boxed Height (in)" id="ship-h" type="number" step="1" value="${selected.boxed_dimensions?.height_in ?? selected.height_in}"></md-outlined-text-field>
        <md-outlined-text-field label="Origin ZIP" id="ship-orig" value="${selected.origin_zip}"></md-outlined-text-field>
        <md-outlined-text-field label="Destination ZIP" id="ship-dest" value="${res.dest_zip || '90210'}"></md-outlined-text-field>
      </div>

      <div class="btn-row">
        <md-filled-button id="btn-compare-shipping">
          <md-icon slot="icon">search</md-icon>
          Compare Independent Rates
        </md-filled-button>
        <span class="badge badge-success">
          Recommended: ${esc(res.recommended.provider)} (${money(res.recommended.cost)})
        </span>
        <span class="badge ${res.used_marketplace_default ? 'badge-primary' : 'badge-secondary'}">
          ${res.used_marketplace_default
            ? 'Marketplace default won (cheapest verified)'
            : `Independent rate beats marketplace default by ${money(res.savings_vs_marketplace_default)}`}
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

  document.getElementById('ship-item-select').onchange = (e) => {
    state.selectedShippingItemId = e.target.value;
    state.shippingResult = null;
    renderShipping();
  };

  document.getElementById('btn-compare-shipping').onclick = () => {
    runShippingComparison({
      weight_lbs: Number(document.getElementById('ship-w').value),
      length_in: Number(document.getElementById('ship-l').value),
      width_in: Number(document.getElementById('ship-wi').value),
      height_in: Number(document.getElementById('ship-h').value),
      origin_zip: document.getElementById('ship-orig').value,
      dest_zip: document.getElementById('ship-dest').value,
      marketplace_id: document.getElementById('ship-mp-select').value,
      declared_value: selected.base_price,
    });
  };
}

function openCheckoutDialog(itemId = null, reservationId = null, marketplaceId = null) {
  const items = state.data.items;
  const mps = state.data.marketplaces;
  const activeItems = items.filter((i) => i.available_quantity > 0 || reservationId);
  const targetItem = items.find((i) => i.id === itemId) || activeItems[0] || items[0];
  const enabledMps = mps.filter((m) => m.enabled);

  document.getElementById('chk-reservation-id').value = reservationId || '';
  document.getElementById('chk-item-id').innerHTML = items
    .map((i) => `<option value="${esc(i.id)}" ${i.id === targetItem.id ? 'selected' : ''}>${esc(i.title)} (Avail: ${i.available_quantity})</option>`)
    .join('');
  document.getElementById('chk-marketplace-id').innerHTML = (enabledMps.length ? enabledMps : mps)
    .map((m) => `<option value="${esc(m.id)}" ${m.id === marketplaceId ? 'selected' : ''}>${esc(m.name)}</option>`)
    .join('');
  document.getElementById('checkout-dialog').show();
}

function renderOrders() {
  const orders = state.data.orders;
  const cards = orders.length
    ? orders
        .map(
          (o) => `
          <div class="m3-card">
            <div class="card-top">
              <div>
                <div class="mp-title-row">
                  <span class="mp-name">${esc(o.order_number)}</span>
                  <span class="badge badge-primary">${esc(o.marketplace_name)}</span>
                  <span class="badge badge-success">Net Payout: ${money(o.net_payout)}</span>
                </div>
                <div style="font-size:13px;margin-top:4px;"><strong>${esc(o.item_title)}</strong> (${esc(o.item_sku)})</div>
                <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-top:4px;">
                  Buyer: ${esc(o.buyer_name)} (${esc(o.buyer_email)}) &bull; Ship To: ${esc(o.ship_city)}, ${esc(o.ship_state)} ${esc(o.ship_zip)}
                </div>
              </div>
            </div>

            <div class="fee-box">
              <div>Sale: <strong>${money(o.sale_price)}</strong> + Buyer Shipping: <strong>${money(o.buyer_shipping_paid)}</strong> &bull;
              Marketplace Fees: <strong style="color:var(--md-sys-color-error);">-${money(o.marketplace_fee_total)}</strong> &bull;
              Label (${esc(o.shipping_provider)}): <strong>-${money(o.shipping_cost)}</strong>
              (Saved ${money(o.shipping_savings_vs_default)} vs default)</div>
              <div class="mono" style="font-size:12px;margin-top:4px;">Tracking #: ${esc(o.tracking_number)}</div>
            </div>

            <div class="btn-row">
              <a href="/api/orders/${esc(o.id)}/materials/label.pdf" target="_blank"><md-filled-tonal-button><md-icon slot="icon">picture_as_pdf</md-icon>Label PDF</md-filled-tonal-button></a>
              <a href="/api/orders/${esc(o.id)}/materials/label.html" target="_blank"><md-outlined-button><md-icon slot="icon">print</md-icon>Print Label</md-outlined-button></a>
              <a href="/api/orders/${esc(o.id)}/materials/insert.pdf" target="_blank"><md-filled-tonal-button><md-icon slot="icon">description</md-icon>Insert PDF</md-filled-tonal-button></a>
              <a href="/api/orders/${esc(o.id)}/materials/receipt.pdf" target="_blank"><md-filled-tonal-button><md-icon slot="icon">receipt</md-icon>Receipt PDF</md-filled-tonal-button></a>
              <md-filled-button class="btn-preview-email" data-order="${esc(o.id)}"><md-icon slot="icon">mail</md-icon>Preview Email Receipt</md-filled-button>
              <a href="/api/orders/${esc(o.id)}/materials/email.eml" download><md-outlined-button><md-icon slot="icon">download</md-icon>.EML</md-outlined-button></a>
            </div>
          </div>`
        )
        .join('')
    : `<div class="m3-card">No orders completed yet. Click <strong>Record Sale &amp; Generate Materials</strong> to complete a sale and generate printable PDF labels, inserts, receipts, and email receipts.</div>`;

  document.getElementById('panel-orders').innerHTML = `
    <div class="section-header">
      <div>
        <h2>Completed Orders &amp; Fulfillment Materials</h2>
        <div class="section-sub">Every sale automatically generates a 4x6" shipping label PDF, gear care packing insert PDF, itemized receipt PDF, and MIME email receipt.</div>
      </div>
      <md-filled-button id="btn-new-order">
        <md-icon slot="icon">point_of_sale</md-icon>
        Record Sale &amp; Generate Materials
      </md-filled-button>
    </div>
    <div style="display:flex;flex-direction:column;gap:14px;">${cards}</div>
  `;

  document.getElementById('btn-new-order').onclick = () => openCheckoutDialog();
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

  const recCards = recs.length
    ? recs
        .map((r) => {
          const rec = r.recommended;
          const isPrompt = r.should_prompt;
          return `
            <div class="m3-card ${isPrompt ? 'enabled-card' : ''}" style="margin-bottom:14px;">
              <div class="card-top">
                <div>
                  <div class="mp-title-row">
                    <span class="mp-name">${esc(r.title)}</span>
                    <span class="badge badge-primary">${esc(r.marketplace_name)}</span>
                    <span class="badge badge-secondary">SKU: ${esc(r.sku)}</span>
                    ${isPrompt
                      ? `<span class="badge badge-success">STATISTICALLY OPTIMAL (+${money(rec.expected_gross_lift)} LIFT)</span>`
                      : `<span class="badge badge-secondary">Hold Current Price</span>`}
                  </div>
                  <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-top:6px;">
                    Current Price: <strong>${money(r.current_price)}</strong> &bull;
                    Listed: <strong>${r.days_listed}d</strong> &bull;
                    Price Stable: <strong>${r.hours_since_price_change}h</strong> &bull;
                    Watchers: <strong>${r.watchers_count}</strong> &bull;
                    Views: <strong>${r.views_count}</strong> &bull;
                    eBay Eligible Buyers: <strong>${r.ebay_eligible_buyers}</strong>
                  </div>
                </div>
                <md-outlined-button class="btn-edit-eng" data-item="${esc(r.item_id)}" data-mp="${esc(r.marketplace_id)}">
                  <md-icon slot="icon">analytics</md-icon>
                  Update Insights
                </md-outlined-button>
              </div>

              <div class="fee-box">
                <div class="fee-headline">
                  <span>Baseline 7d Expected Gross (${r.baseline_7d_conversion_pct}% conv): ${money(r.baseline_expected_gross)}</span>
                  ${rec
                    ? `<span style="color:var(--md-sys-color-primary);">Optimal: ${esc(rec.action_label)} &rarr; ${money(rec.expected_gross)} (${rec.expected_gross_lift >= 0 ? '+' : ''}${money(rec.expected_gross_lift)})</span>`
                    : ''}
                </div>
                ${rec ? `
                  <div style="font-size:12px;margin-top:4px;">
                    New / Offer Price: <strong>${money(rec.new_price)}</strong> (-${rec.discount_pct}%) &bull;
                    Projected 7d Conversion: <strong>${rec.projected_conversion_pct}%</strong> &bull;
                    ${esc(rec.eligibility_note)}
                  </div>` : ''}
              </div>

              <div class="btn-row">
                ${rec && rec.eligible_now ? `
                  <md-filled-button class="btn-dispatch-offer"
                    data-item="${esc(r.item_id)}"
                    data-mp="${esc(r.marketplace_id)}"
                    data-action="${esc(rec.action_type)}"
                    data-discount="${rec.discount_pct}">
                    <md-icon slot="icon">send</md-icon>
                    Execute ${esc(rec.action_label)} (${money(rec.new_price)})
                  </md-filled-button>` : ''}
                ${r.marketplace_id === 'reverb' ? `
                  <md-filled-tonal-button class="btn-dispatch-offer"
                    data-item="${esc(r.item_id)}"
                    data-mp="reverb"
                    data-action="reverb_direct_offer"
                    data-discount="10">
                    <md-icon slot="icon">campaign</md-icon>
                    Send 10% Direct Offer
                  </md-filled-tonal-button>
                  <md-outlined-button class="btn-dispatch-offer"
                    data-item="${esc(r.item_id)}"
                    data-mp="reverb"
                    data-action="reverb_price_drop"
                    data-discount="5">
                    5% Price Drop
                  </md-outlined-button>` : `
                  <md-filled-tonal-button class="btn-dispatch-offer"
                    data-item="${esc(r.item_id)}"
                    data-mp="ebay"
                    data-action="ebay_send_offer"
                    data-discount="10">
                    <md-icon slot="icon">campaign</md-icon>
                    Send 10% eBay Offer
                  </md-filled-tonal-button>
                  <md-outlined-button class="btn-dispatch-offer"
                    data-item="${esc(r.item_id)}"
                    data-mp="ebay"
                    data-action="ebay_price_drop"
                    data-discount="5">
                    5% eBay Price Drop
                  </md-outlined-button>`}
              </div>
            </div>
          `;
        })
        .join('')
    : `<div class="m3-card">Enable <strong>Reverb</strong> or <strong>eBay</strong> on the Channels tab with active inventory to see Direct Offer &amp; Price-Drop recommendations.</div>`;

  const campRows = camps.length
    ? camps
        .map(
          (c) => `
          <tr>
            <td class="mono">${new Date(c.created_at * 1000).toLocaleString()}</td>
            <td><strong>${esc(c.sku)}</strong> &bull; ${esc(c.marketplace_name)}</td>
            <td><span class="badge badge-primary">${esc(c.action_type)}</span></td>
            <td>${money(c.old_price)} &rarr; <strong>${money(c.new_price)}</strong> (-${c.discount_pct}%)</td>
            <td>+${money(c.expected_gross_lift)}</td>
            <td><span class="badge badge-secondary">${esc(c.status)}</span></td>
          </tr>`
        )
        .join('')
    : '<tr><td colspan="6">No Direct Offers or Price Drops dispatched yet.</td></tr>';

  document.getElementById('panel-offers').innerHTML = `
    <div class="section-header">
      <div>
        <h2>Reverb &amp; eBay Direct Offers, Price Drops &amp; Gross-Sales Optimizer</h2>
        <div class="section-sub">Evaluates listing staleness, watcher demand, and 24h Reverb 5%+ Price-Drop rules to recommend actions maximizing 7-day Expected Gross Sales ($).</div>
      </div>
    </div>
    ${recCards}
    <div class="m3-card" style="margin-top:16px;">
      <h3 style="margin:0;">Dispatched Offers &amp; Price Drops History</h3>
      <div class="channel-table-wrap">
        <table class="m3-table">
          <thead><tr><th>Time</th><th>Item &amp; Channel</th><th>Action</th><th>Price Change</th><th>Expected Lift</th><th>Status</th></tr></thead>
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
        showSnackbar(
          `${res.action_type}: ${money(res.old_price)} → ${money(res.new_price)} (-${res.discount_pct}%). Remote: ${res.remote_result?.pushed ? 'Live API Updated' : 'Saved Locally (' + (res.remote_result?.reason || res.remote_result?.error || 'ok') + ')'}`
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
      document.getElementById('eng-dialog-title').textContent = `Insights & Engagement — ${rec.sku} (${rec.marketplace_name})`;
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
  const html = document.documentElement;
  const next = html.dataset.theme === 'dark' ? 'light' : 'dark';
  html.dataset.theme = next;
  document.getElementById('theme-icon').textContent = next === 'dark' ? 'light_mode' : 'dark_mode';
});

document.getElementById('btn-run-poller').addEventListener('click', async () => {
  const res = await api('/api/poller/run', { method: 'POST', body: '{}' });
  state.data = res.state;
  renderAll();
  const liveCount = res.live_orders?.processed?.length || 0;
  showSnackbar(
    `Poll complete: ${liveCount} live orders/holds, ${res.attribute_changes.length} attr edits, ${res.expired_holds.length} expired holds.`
  );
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
    { key: 'title', label: 'Title', display: titleVal, copyVal: titleVal },
    { key: 'price', label: 'Price', display: priceDisplay, copyVal: pricePlain },
    { key: 'description', label: 'Description', display: descVal, copyVal: descVal },
    ...(brandVal ? [{ key: 'brand', label: 'Brand', display: brandVal, copyVal: brandVal }] : []),
    ...(zipVal ? [{ key: 'location_zip', label: 'Location ZIP', display: zipVal, copyVal: zipVal }] : []),
  ];

  const fieldRowsHtml = fields
    .map(
      (f) => `
      <div class="fb-helper-field-row" data-fb-row="${esc(f.key)}">
        <div>
          <div class="fb-helper-field-label">${esc(f.label)}</div>
          <div class="fb-helper-field-val">${esc(f.display)}</div>
        </div>
        <md-filled-tonal-button class="btn-fb-copy-field" data-fb-field="${esc(f.key)}" style="--md-filled-tonal-button-container-height:30px;">
          <md-icon slot="icon">content_copy</md-icon>
          Copy
        </md-filled-tonal-button>
      </div>`
    )
    .join('');

  const thumbsHtml = photoUrls.length
    ? `<div class="fb-helper-thumbs">${photoUrls
        .map(
          (u, idx) =>
            `<a href="${esc(u)}" target="_blank" rel="noopener" title="Open Photo #${idx + 1}">
               <img class="fb-helper-thumb" src="${esc(u)}" alt="Photo ${idx + 1}" loading="lazy" />
             </a>`
        )
        .join('')}</div>`
    : `<div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">No photo URLs saved on this SKU yet.</div>`;

  const dlg = document.getElementById('fb-personal-dialog');
  document.getElementById('fb-personal-dialog-title').textContent = `Post to Facebook Marketplace (Personal) — ${item.sku}`;
  const bodyEl = document.getElementById('fb-personal-dialog-body');

  bodyEl.innerHTML = `
    <div class="fb-helper-section fb-helper-ext-banner">
      <div class="fb-helper-section-title">
        <span>Fast Path: Chrome Extension Auto-Fill</span>
        <a href="/api/extensions/fb-marketplace-autofill.zip" download="tonevault-fb-marketplace-autofill-extension.zip" style="font-size:12px;font-weight:600;color:var(--md-sys-color-primary);text-decoration:none;">
          Download Chrome Extension (.zip)
        </a>
      </div>
      <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);margin-bottom:8px;">
        Copies structured JSON for the local ToneVault Chrome extension, which auto-fills Facebook's Title, Price, Description, and attempts Category/Condition in one click.
      </div>
      <div class="btn-row">
        <md-filled-button id="btn-fb-copy-ext-payload">
          <md-icon slot="icon">bolt</md-icon>
          1. Copy for Extension
        </md-filled-button>
        <a href="https://www.facebook.com/marketplace/create/item" target="_blank" rel="noopener" style="text-decoration:none;">
          <md-outlined-button type="button">
            <md-icon slot="icon">open_in_new</md-icon>
            2. Open FB Create Page
          </md-outlined-button>
        </a>
      </div>
      <details style="margin-top:8px;font-size:12px;color:var(--md-sys-color-on-surface-variant);">
        <summary style="cursor:pointer;font-weight:600;color:var(--md-sys-color-primary);">One-time 30-second Chrome setup</summary>
        <ol style="margin:6px 0 0 18px;padding:0;line-height:1.5;">
          <li>Click <strong>Download Chrome Extension (.zip)</strong> above and unzip it.</li>
          <li>Open <code>chrome://extensions</code> and enable <strong>Developer mode</strong> (top right).</li>
          <li>Click <strong>Load unpacked</strong> and select the unzipped <code>tonevault-fb-autofill</code> folder.</li>
          <li>On <code>facebook.com/marketplace/create/item</code>, click the <strong>ToneVault FB Auto-Fill</strong> extension icon and hit <strong>Auto-Fill Facebook Form</strong>.</li>
        </ol>
      </details>
    </div>

    <div class="fb-helper-section">
      <div class="fb-helper-section-title">
        <span>Step 1 — Photos (${photoUrls.length})</span>
        <md-filled-tonal-button id="btn-fb-download-photos" ${photoUrls.length ? '' : 'disabled'} style="--md-filled-tonal-button-container-height:30px;">
          <md-icon slot="icon">folder_zip</md-icon>
          Download Photos (.zip)
        </md-filled-tonal-button>
      </div>
      <div style="font-size:12px;color:var(--md-sys-color-on-surface-variant);">
        Download the ZIP, double-click to unzip, then drag all photos at once into Facebook Marketplace's photo uploader.
      </div>
      ${thumbsHtml}
    </div>

    <div class="fb-helper-section">
      <div class="fb-helper-section-title">
        <span>Step 2 — Field-by-Field Copy (Works in Any Browser)</span>
        <span style="font-size:11px;font-weight:500;color:var(--md-sys-color-on-surface-variant);">Click Copy on each field &rarr; paste into Facebook</span>
      </div>
      ${fieldRowsHtml}
      <div class="fb-helper-chips">
        <span class="fb-helper-chip"><strong>Category dropdown:</strong> ${esc(categoryVal)}</span>
        <span class="fb-helper-chip"><strong>Condition dropdown:</strong> ${esc(conditionVal)}</span>
        ${boxedVal ? `<span class="fb-helper-chip"><strong>Boxed shipping size:</strong> ${esc(boxedVal)}</span>` : ''}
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
               After publishing on Facebook, paste your listing URL below so ToneVault marks this SKU live with a direct link.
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
      btn.innerHTML = '<md-icon slot="icon">check</md-icon>Payload Copied! Open FB & Click Extension';
      showSnackbar(`Copied ToneVault extension payload for ${item.sku}. Now open facebook.com/marketplace/create/item and click the ToneVault Chrome extension.`);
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
    </div>
  `;
  document.getElementById('bulk-edit-dialog').show();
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

function openSkuDeleteDialog(sku) {
  const item = state.data.items.find((i) => i.sku === sku);
  if (!item) return;
  state.pendingDeleteSku = sku;
  document.getElementById('sku-delete-body').innerHTML = `
    <p>Permanently delete <strong>${esc(item.title)}</strong> (<span class="mono">${esc(item.sku)}</span>)?</p>
    <p style="font-size:13px;color:var(--md-sys-color-on-surface-variant);">
      This will remove its marketplace listings and any active cart holds. Existing order receipts remain preserved.
    </p>
  `;
  document.getElementById('sku-delete-dialog').show();
}

document.getElementById('btn-sku-del-confirm').addEventListener('click', async () => {
  const sku = state.pendingDeleteSku;
  if (!sku) return;
  try {
    const res = await api('/api/inventory/delete', {
      method: 'POST',
      body: JSON.stringify({ scope: 'sku', sku }),
    });
    document.getElementById('sku-delete-dialog').close();
    state.data = res.state;
    renderAll();
    showSnackbar(`Deleted SKU ${sku}.`);
  } catch (err) {
    showSnackbar(err.message, true);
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
      <div style="margin-top:8px;font-size:12px;color:#b71c1c;font-weight:700;">
        Affected SKUs: ${affected.map((i) => esc(i.sku)).join(', ') || 'None'}
      </div>
    </div>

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
  try {
    const res = await api('/api/inventory/delete', {
      method: 'POST',
      body: JSON.stringify({
        scope: spec.scope,
        category: spec.category,
        skus: spec.skus,
        confirm_acknowledged: acked,
        confirm_phrase: phrase,
      }),
    });
    document.getElementById('intense-delete-dialog').close();
    state.data = res.state;
    renderAll();
    showSnackbar(`Permanently deleted ${res.deleted_count} item(s).`);
  } catch (err) {
    showSnackbar(err.message, true);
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

document.getElementById('btn-item-save').addEventListener('click', async () => {
  const saveBtn = document.getElementById('btn-item-save');
  const cancelBtn = document.getElementById('btn-item-cancel');
  const spinner = document.getElementById('btn-item-save-spinner');
  const label = document.getElementById('btn-item-save-label');
  if (saveBtn?.disabled) return;

  const editId = document.getElementById('edit-item-id').value;
  const payload = {
    title: document.getElementById('f-title').value,
    sku: document.getElementById('f-sku').value,
    brand: document.getElementById('f-brand').value,
    model: document.getElementById('f-model').value,
    year: document.getElementById('f-year').value,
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
        <div class="section-sub">Configure your default shipping origin ZIP, Etsy Calculated vs. Fixed shipping profile, processing/delivery windows, and return policy across ToneVault and live marketplaces.</div>
      </div>
    </div>

    ${etsyAuthed ? `<div class="m3-card" style="margin-bottom:16px;border-color:var(--md-sys-color-primary);">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:12px;">
        <div>
          <h3 style="margin:0;">Etsy Shipping Profile (Calculated vs. Fixed)</h3>
          <div class="section-sub">
            Etsy's API can assign any Calculated Shipping Profile created in
            <a href="https://www.etsy.com/your/shops/me/tools/shipping-profiles" target="_blank" rel="noopener" class="listing-link">Etsy Shop Manager &rarr; Shipping Settings</a>
            (ToneVault automatically sends item weight &amp; box dimensions on every listing).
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
        <strong>Cloudflare Access note:</strong> Because your ToneVault URL is protected by Cloudflare Access, ensure a <strong>Bypass</strong> Access Application exists for the path <code>/api/webhooks/ebay/account-deletion</code> so eBay's verification challenge can reach this endpoint directly.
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
              <td><strong>Facebook Commerce Catalog</strong></td>
              <td>Catalog items carry item price, photos, and checkout link; shipping rates &amp; return policies are configured at the catalog/shop level inside Meta Commerce Manager.</td>
              <td>Managed in Meta Commerce Manager &rarr; Settings &rarr; Shipping &amp; Returns.</td>
            </tr>
            <tr>
              <td><strong>Reverb</strong></td>
              <td>Imported Reverb listings keep their existing Reverb shipping profiles. New Reverb listings use your Reverb shop's default shipping profile and item Origin ZIP (<strong>${esc(s.origin_zip)}</strong>).</td>
              <td>Managed in Reverb Shop Policies.</td>
            </tr>
            <tr>
              <td><strong>CSV/JSON Exports &amp; Shipping Optimizer</strong></td>
              <td>Calculates carrier quotes from each item's Origin ZIP (default <strong>${esc(s.origin_zip)}</strong>) + package dimensions/weight via Pirate Ship, Shippo, and EasyPost.</td>
              <td>Included per channel export format (Mercari, OfferUp local ZIP, Depop, Sweetwater GX).</td>
            </tr>
          </tbody>
        </table>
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

  const collectPayload = (syncEtsy) => ({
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
  });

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
  const hashTab = (window.location.hash || '').replace(/^#/, '').trim();
  if (VALID_TABS.has(hashTab) && hashTab !== state.activeTab) {
    switchTab(hashTab, { updateHash: false });
  }
});

switchTab(getInitialTab(), { updateHash: true });
refreshState().catch((err) => showSnackbar(err.message, true));
