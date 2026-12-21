const DEFAULT_TONEVAULT_ORIGIN = 'https://tonevault.alexdziena.com';

let currentPayload = null;
let scannedListings = [];
let selectedFbIds = new Set();
let pendingActions = [];
let selectedPendingIds = new Set();
let activeMode = 'autofill';

function esc(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function setStatus(kind, htmlContent) {
  const box = document.getElementById('status-box');
  box.className = `status ${kind}`;
  box.innerHTML = htmlContent;
  box.hidden = false;
}

function clearStatus() {
  const box = document.getElementById('status-box');
  box.hidden = true;
  box.innerHTML = '';
}

function normalizeToneVaultOrigin(raw) {
  const str = String(raw || '').trim();
  if (!str) return '';
  try {
    const u = new URL(str.includes('://') ? str : `https://${str}`);
    if (u.protocol !== 'https:' && !(u.protocol === 'http:' && (u.hostname === '127.0.0.1' || u.hostname === 'localhost'))) {
      return '';
    }
    return u.origin;
  } catch (_) {
    return '';
  }
}

async function loadSavedOrigin() {
  const input = document.getElementById('tv-origin-input');
  const tokInput = document.getElementById('tv-api-token-input');
  try {
    const res = await chrome.storage.local.get(['tonevault_origin', 'tonevault_api_token']);
    const saved = normalizeToneVaultOrigin(res?.tonevault_origin);
    if (saved && input) input.value = saved;
    if (tokInput && typeof res?.tonevault_api_token === 'string') {
      tokInput.value = res.tonevault_api_token;
    }
  } catch (_) {}
}

async function saveApiToken(token) {
  const clean = String(token || '').trim();
  try {
    await chrome.storage.local.set({ tonevault_api_token: clean });
  } catch (_) {}
}

async function getSavedApiToken() {
  const tokInput = document.getElementById('tv-api-token-input');
  if (tokInput && tokInput.value.trim()) return tokInput.value.trim();
  try {
    const res = await chrome.storage.local.get(['tonevault_api_token']);
    return String(res?.tonevault_api_token || '').trim();
  } catch (_) {
    return '';
  }
}

async function saveOrigin(origin) {
  const norm = normalizeToneVaultOrigin(origin);
  if (!norm) return;
  const input = document.getElementById('tv-origin-input');
  if (input) input.value = norm;
  try {
    await chrome.storage.local.set({ tonevault_origin: norm });
  } catch (_) {}
}

function switchMode(mode) {
  activeMode = mode === 'sync' ? 'sync' : mode === 'pending' ? 'pending' : 'autofill';
  document.querySelectorAll('.mode-tab').forEach((btn) => {
    const isAct = btn.dataset.mode === activeMode;
    btn.classList.toggle('active', isAct);
    btn.setAttribute('aria-selected', isAct ? 'true' : 'false');
  });
  document.getElementById('pane-autofill').hidden = activeMode !== 'autofill';
  document.getElementById('pane-sync').hidden = activeMode !== 'sync';
  document.getElementById('pane-pending').hidden = activeMode !== 'pending';
  clearStatus();
}

function parseToneVaultPayload(rawText) {
  if (!rawText || !rawText.trim()) return null;
  let obj;
  try {
    obj = JSON.parse(rawText.trim());
  } catch (_) {
    return null;
  }
  if (!obj || typeof obj !== 'object') return null;
  if (obj.__tonevault_pirateship === 1) return obj;
  if (obj.__tonevault_fb === 1 || obj.title) return obj;
  return null;
}

function isPirateShipPayload(payload) {
  return Boolean(payload && payload.__tonevault_pirateship === 1);
}

function renderPreview(payload) {
  const body = document.getElementById('preview-body');
  const titleEl = document.getElementById('preview-card-title');
  const btnFill = document.getElementById('btn-autofill');
  const btnSyncTrk = document.getElementById('btn-ps-sync-tracking');
  if (!payload) {
    currentPayload = null;
    btnFill.disabled = true;
    btnFill.textContent = 'Auto-Fill Active Form';
    if (titleEl) titleEl.textContent = 'Loaded Payload';
    if (btnSyncTrk) btnSyncTrk.hidden = true;
    body.innerHTML =
      'Click <strong>Copy for Extension</strong> (FB Marketplace) or <strong>Buy Label on Pirate Ship</strong> inside SellAnything, then click <strong>Read Clipboard</strong> (or paste JSON below).';
    return;
  }
  currentPayload = payload;
  btnFill.disabled = false;
  if (payload.tonevault_origin) {
    saveOrigin(payload.tonevault_origin);
  }
  if (isPirateShipPayload(payload)) {
    if (titleEl) titleEl.textContent = 'Loaded Pirate Ship Label';
    btnFill.textContent = 'Auto-Fill Pirate Ship Form';
    if (btnSyncTrk) btnSyncTrk.hidden = !payload.order_id;
    try {
      chrome.storage?.local?.set({ last_pirateship_payload: payload });
    } catch (_) {}
    const wWhole = Number.isFinite(Number(payload.weight_whole_lbs))
      ? Number(payload.weight_whole_lbs)
      : Math.floor(Number(payload.weight_lbs || 0));
    const wOz = Number.isFinite(Number(payload.weight_oz))
      ? Number(payload.weight_oz)
      : Math.ceil((Number(payload.weight_lbs || 0) - wWhole) * 16 - 1e-9);
    const dimsStr = `${payload.length_in || '?'}x${payload.width_in || '?'}x${payload.height_in || '?'}"`;
    const destLine = [payload.buyer_name, payload.ship_city, payload.ship_state, payload.ship_zip].filter(Boolean).join(' · ');
    body.innerHTML = `
      <div class="preview-title">${esc(payload.order_number ? `${payload.order_number} — ${payload.item_title || payload.sku}` : payload.item_title || payload.sku || 'Pirate Ship Shipment')}</div>
      <div class="muted">${destLine ? esc(destLine) : 'Enter Ship-To address on Pirate Ship (box size & weight ready)'}</div>
      <div class="chips">
        <span class="chip">${esc(`${wWhole} lb ${Math.max(0, wOz)} oz`)}</span>
        <span class="chip">${esc(dimsStr)}</span>
        ${payload.marketplace_name ? `<span class="chip">${esc(payload.marketplace_name)}</span>` : ''}
      </div>
    `;
    return;
  }

  if (titleEl) titleEl.textContent = 'Loaded FB Listing';
  btnFill.textContent = 'Auto-Fill Facebook Form';
  if (btnSyncTrk) btnSyncTrk.hidden = true;
  const priceNum = Number(payload.price);
  const priceLabel = Number.isFinite(priceNum) ? `$${priceNum.toFixed(2)}` : '';
  const photoCount = Array.isArray(payload.photo_urls) ? payload.photo_urls.length : 0;
  body.innerHTML = `
    <div class="preview-title">${esc(payload.title)}</div>
    <div class="muted">${payload.sku ? `SKU: <strong>${esc(payload.sku)}</strong>` : ''}</div>
    <div class="chips">
      ${priceLabel ? `<span class="chip">${esc(priceLabel)}</span>` : ''}
      ${payload.condition ? `<span class="chip">${esc(payload.condition)}</span>` : ''}
      ${payload.category ? `<span class="chip">${esc(payload.category)}</span>` : ''}
      <span class="chip">${photoCount} photo${photoCount === 1 ? '' : 's'}</span>
    </div>
  `;
}

async function readFromClipboard(silent) {
  try {
    const text = await navigator.clipboard.readText();
    const parsed = parseToneVaultPayload(text);
    if (parsed) {
      renderPreview(parsed);
      if (!silent) {
        const lbl = isPirateShipPayload(parsed)
          ? parsed.order_number || parsed.item_title || parsed.sku || 'Pirate Ship shipment'
          : parsed.sku || parsed.title;
        setStatus('ok', `Loaded <strong>${esc(lbl)}</strong> from clipboard.`);
      }
      return true;
    }
    // Fallback: restore last cached Pirate Ship payload if on ship.pirateship.com
    const stored = await chrome.storage.local.get(['last_pirateship_payload']).catch(() => ({}));
    if (stored?.last_pirateship_payload?.__tonevault_pirateship === 1) {
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      if (/^https:\/\/ship\.pirateship\.com\//i.test(tab?.url || '')) {
        renderPreview(stored.last_pirateship_payload);
        return true;
      }
    }
    if (!silent) {
      setStatus(
        'warn',
        'Clipboard does not contain a SellAnything payload yet. Click <strong>Buy Label on Pirate Ship</strong> or <strong>Copy for Extension</strong> inside SellAnything first.'
      );
    }
  } catch (err) {
    if (!silent) {
      setStatus('err', `Could not read clipboard (${esc(err.message)}). Expand the paste box below and paste with Ctrl+V / Cmd+V.`);
    }
  }
  return false;
}

async function sendMessageWithInject(tabId, message) {
  try {
    return await chrome.tabs.sendMessage(tabId, message);
  } catch (_) {
    await chrome.scripting.executeScript({
      target: { tabId },
      files: ['content.js'],
    });
    return await chrome.tabs.sendMessage(tabId, message);
  }
}

async function runAutofill() {
  if (!currentPayload) return;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const tabUrl = tab?.url || '';

  if (isPirateShipPayload(currentPayload)) {
    if (!tab?.id || !/^https:\/\/ship\.pirateship\.com\//i.test(tabUrl)) {
      setStatus(
        'warn',
        'Open <strong>ship.pirateship.com</strong> (Create a Single Label) in the active tab first, then click <strong>Auto-Fill Pirate Ship Form</strong>.'
      );
      return;
    }
    let res;
    try {
      res = await sendMessageWithInject(tab.id, {
        type: 'TONEVAULT_PIRATESHIP_AUTOFILL',
        payload: currentPayload,
      });
    } catch (err) {
      setStatus('err', `Pirate Ship auto-fill failed: ${esc(err.message)}. Refresh Pirate Ship and try again.`);
      return;
    }
    if (!res || res.error) {
      setStatus('err', `Auto-fill error: ${esc(res?.error || 'No response from Pirate Ship page.')}`);
      return;
    }
    const filledHtml = (res.filled || []).length
      ? `<div><strong>Filled:</strong> ${res.filled.map(esc).join(', ')}</div>`
      : '<div><strong>Filled:</strong> None yet — open <strong>Create a Single Label</strong> on Pirate Ship and click Auto-Fill again.</div>';
    const manualHtml = (res.manualNeeded || []).length
      ? `<div style="margin-top:4px;"><strong>Check / complete:</strong> ${res.manualNeeded.map(esc).join(', ')}</div>`
      : '<div style="margin-top:4px;">Review fields and click <strong>Get Rates</strong> on Pirate Ship.</div>';
    setStatus(res.ok ? 'ok' : 'warn', `${filledHtml}${manualHtml}`);
    return;
  }

  if (!tab?.id || !/^https:\/\/(?:www|m)\.facebook\.com\/marketplace\/create\//i.test(tabUrl)) {
    setStatus(
      'warn',
      'Open <strong>facebook.com/marketplace/create/item</strong> in the active tab first, then click <strong>Auto-Fill Facebook Form</strong>.'
    );
    return;
  }

  let res;
  try {
    res = await sendMessageWithInject(tab.id, {
      type: 'TONEVAULT_FB_AUTOFILL',
      payload: currentPayload,
    });
  } catch (err) {
    setStatus('err', `Auto-fill injection failed: ${esc(err.message)}. Refresh the Facebook tab and try again.`);
    return;
  }

  if (!res) {
    setStatus('err', 'No response from Facebook page. Refresh the tab and try again.');
    return;
  }
  if (res.error) {
    setStatus('err', `Auto-fill error: ${esc(res.error)}`);
    return;
  }

  const filledHtml = (res.filled || []).length
    ? `<div><strong>Filled:</strong> ${res.filled.map(esc).join(', ')}</div>`
    : '<div><strong>Filled:</strong> None (Facebook DOM may have changed — use the field copy buttons in SellAnything).</div>';
  const manualHtml = (res.manualNeeded || []).length
    ? `<div style="margin-top:4px;"><strong>Complete manually:</strong> ${res.manualNeeded.map(esc).join(', ')}</div>`
    : '';

  setStatus(res.ok ? 'ok' : 'warn', `${filledHtml}${manualHtml}`);
}

async function syncPirateShipTrackingToSellEverything() {
  if (!isPirateShipPayload(currentPayload) || !currentPayload.order_id) {
    setStatus('warn', 'Start from an Order card\'s <strong>Buy Label on Pirate Ship</strong> button in SellAnything to link an Order ID.');
    return;
  }
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id || !/^https:\/\/ship\.pirateship\.com\//i.test(tab?.url || '')) {
    setStatus('warn', 'Open your purchased Pirate Ship label page first, then click <strong>Detect &amp; Sync Tracking</strong>.');
    return;
  }
  let scanned;
  try {
    scanned = await sendMessageWithInject(tab.id, { type: 'TONEVAULT_PIRATESHIP_SCAN_TRACKING' });
  } catch (err) {
    setStatus('err', `Could not scan Pirate Ship page: ${esc(err.message)}`);
    return;
  }
  if (!scanned?.ok || !scanned.tracking_number) {
    setStatus('warn', 'No USPS/UPS tracking number found on this page yet. Buy the label first, then retry.');
    return;
  }
  const origin = normalizeToneVaultOrigin(
    currentPayload.tonevault_origin || document.getElementById('tv-origin-input')?.value || DEFAULT_TONEVAULT_ORIGIN
  );
  const permPattern = `${origin}/*`;
  let hasPerm = await chrome.permissions.contains({ origins: [permPattern] }).catch(() => false);
  if (!hasPerm) {
    hasPerm = await chrome.permissions.request({ origins: [permPattern] }).catch(() => false);
  }
  if (!hasPerm) {
    setStatus('warn', `Allow access to <strong>${esc(origin)}</strong> to push tracking back to SellAnything.`);
    return;
  }
  const resp = await new Promise((resolve) =>
    chrome.runtime.sendMessage(
      {
        type: 'TONEVAULT_MARK_ORDER_SHIPPED',
        order_id: currentPayload.order_id,
        carrier: scanned.carrier,
        tracking_number: scanned.tracking_number,
        push_to_marketplace: true,
        origin,
      },
      resolve
    )
  );
  if (resp?.ok) {
    const remoteMsg = resp.remote_push?.pushed
      ? ` and pushed live to <strong>${esc(currentPayload.marketplace_name || 'marketplace')}</strong>!`
      : ' in SellAnything.';
    setStatus(
      'ok',
      `Marked <strong>${esc(currentPayload.order_number || currentPayload.order_id)}</strong> Shipped (${esc(scanned.carrier)} <code>${esc(scanned.tracking_number)}</code>)${remoteMsg}`
    );
  } else {
    setStatus('err', esc(resp?.error || 'Failed to sync tracking to SellAnything.'));
  }
}

function updateSyncButtons() {
  const count = selectedFbIds.size;
  const syncBtn = document.getElementById('btn-sync-to-tv');
  const copyBtn = document.getElementById('btn-copy-sync-json');
  syncBtn.textContent = `Sync ${count} Link${count === 1 ? '' : 's'} to SellAnything`;
  syncBtn.disabled = count === 0;
  copyBtn.disabled = count === 0;
}

function renderScannedListings() {
  const container = document.getElementById('sync-list-body');
  if (!scannedListings.length) {
    container.innerHTML =
      'No Facebook Marketplace item links detected on this tab. Open <strong>facebook.com/marketplace/you/selling</strong>, scroll so your listings load, and click <strong>Rescan Page</strong>.';
    updateSyncButtons();
    return;
  }

  container.innerHTML = `<div class="sync-items">${scannedListings
    .map((item) => {
      const checked = selectedFbIds.has(item.fb_item_id);
      const priceTag = item.price !== null && item.price !== undefined ? `$${Number(item.price).toFixed(0)}` : '';
      const statusClass = item.status === 'active' ? 'chip' : item.status === 'pending' ? 'chip chip-warn' : 'chip chip-muted';
      return `
        <label class="sync-item-row">
          <input type="checkbox" class="sync-item-cb" data-fb-id="${esc(item.fb_item_id)}" ${checked ? 'checked' : ''} />
          <div class="sync-item-meta">
            <div class="sync-item-title">${esc(item.title || `Listing #${item.fb_item_id}`)}</div>
            <div class="sync-item-sub">
              <span class="${statusClass}">${esc(item.status || 'active')}</span>
              ${priceTag ? `<span>${esc(priceTag)}</span>` : ''}
              <span>#${esc(item.fb_item_id)}</span>
            </div>
          </div>
        </label>
      `;
    })
    .join('')}</div>`;

  container.querySelectorAll('.sync-item-cb').forEach((cb) => {
    cb.addEventListener('change', (e) => {
      const id = e.target.dataset.fbId;
      if (e.target.checked) selectedFbIds.add(id);
      else selectedFbIds.delete(id);
      updateSyncButtons();
    });
  });

  updateSyncButtons();
}

async function scanActiveFacebookTab(silent = false) {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const url = tab?.url || '';
  const isFbMarketplace = /^https:\/\/(?:www|m)\.facebook\.com\/marketplace\/(?:you|item)/i.test(url);
  if (!tab?.id || !isFbMarketplace) {
    scannedListings = [];
    selectedFbIds.clear();
    renderScannedListings();
    if (!silent) {
      setStatus(
        'warn',
        'Navigate to <strong>facebook.com/marketplace/you/selling</strong> (or an individual FB listing) first, then click <strong>Rescan Page</strong>.'
      );
    }
    return;
  }

  let res;
  try {
    res = await sendMessageWithInject(tab.id, { type: 'TONEVAULT_FB_SCAN_LISTINGS' });
  } catch (err) {
    if (!silent) {
      setStatus('err', `Could not scan Facebook page (${esc(err.message)}). Refresh the tab and try again.`);
    }
    return;
  }

  scannedListings = Array.isArray(res?.listings) ? res.listings : [];
  selectedFbIds = new Set(
    scannedListings.filter((l) => (l.status || 'active') === 'active' || l.status === 'pending').map((l) => l.fb_item_id)
  );
  renderScannedListings();

  if (!silent) {
    if (scannedListings.length) {
      setStatus(
        'ok',
        `Found <strong>${scannedListings.length}</strong> listing${scannedListings.length === 1 ? '' : 's'} (${selectedFbIds.size} active selected). Click <strong>Sync to SellAnything</strong>.`
      );
    } else {
      setStatus('warn', 'No listing links found yet. Scroll down on <strong>Your Listings</strong> and click <strong>Rescan Page</strong>.');
    }
  }
}

function getSelectedListingsPayload() {
  return scannedListings
    .filter((l) => selectedFbIds.has(l.fb_item_id))
    .map((l) => ({
      listing_url: l.listing_url,
      title: l.title,
      price: l.price,
      status: l.status || 'active',
    }));
}

async function syncDirectlyToToneVault() {
  const toSync = getSelectedListingsPayload();
  if (!toSync.length) return;

  const rawOrigin = document.getElementById('tv-origin-input').value;
  const origin = normalizeToneVaultOrigin(rawOrigin);
  if (!origin) {
    setStatus('err', 'Enter a valid SellAnything HTTPS URL (e.g. <code>https://tonevault.alexdziena.com</code>) or <code>http://127.0.0.1:8765</code>.');
    return;
  }
  await saveOrigin(origin);

  const originPattern = `${origin}/*`;
  try {
    const hasPerm = await chrome.permissions.contains({ origins: [originPattern] });
    if (!hasPerm) {
      const granted = await chrome.permissions.request({ origins: [originPattern] });
      if (!granted) {
        setStatus(
          'warn',
          'Site access was declined. Click <strong>Copy Sync JSON</strong> below and paste it into SellAnything\'s <strong>Sync FB Links</strong> modal instead.'
        );
        return;
      }
    }
  } catch (err) {
    setStatus(
      'warn',
      `Could not request permission for ${esc(origin)} (${esc(err.message)}). Use <strong>Copy Sync JSON</strong> below instead.`
    );
    return;
  }

  const syncBtn = document.getElementById('btn-sync-to-tv');
  const origText = syncBtn.textContent;
  syncBtn.disabled = true;
  syncBtn.textContent = 'Syncing to SellAnything...';

  try {
    const headers = { 'Content-Type': 'application/json', Accept: 'application/json' };
    const apiTok = await getSavedApiToken();
    if (apiTok) {
      headers.Authorization = `Bearer ${apiTok}`;
    }
    const resp = await fetch(`${origin}/api/facebook-personal/bulk-sync-links`, {
      method: 'POST',
      credentials: 'include',
      headers,
      body: JSON.stringify({ listings: toSync, dry_run: false }),
    });

    const contentType = (resp.headers.get('content-type') || '').toLowerCase();
    if (resp.status === 401 || resp.status === 403 || !contentType.includes('application/json')) {
      setStatus(
        'warn',
        `SellAnything login required at <strong>${esc(origin)}</strong>. Sign in to SellAnything or paste a <strong>SellAnything API Token</strong> (from Settings &rarr; Chrome Extension API Tokens) above, then retry.`
      );
      return;
    }

    const data = await resp.json();
    if (!resp.ok) {
      setStatus('err', `Sync failed: ${esc(data?.error || `HTTP ${resp.status}`)}`);
      return;
    }

    const r = data.result || {};
    const matchedList = (r.matched || [])
      .map(
        (m) =>
          `<li><strong>${esc(m.sku)}</strong> (${esc(m.item_title)})${
            m.already_linked ? ' — already linked' : ' — <strong>linked live!</strong>'
          }</li>`
      )
      .join('');
    const unmatchedNote = r.unmatched_count
      ? `<div style="margin-top:4px;">Skipped ${r.unmatched_count} unmatched non-gear FB listing${r.unmatched_count === 1 ? '' : 's'} (use SellAnything's <strong>Sync FB Links</strong> modal to assign manually if needed).</div>`
      : '';

    setStatus(
      r.matched_count > 0 ? 'ok' : 'warn',
      `<div><strong>Synced!</strong> ${r.linked_count || 0} newly linked, ${r.already_linked_count || 0} already linked.</div>` +
        (matchedList ? `<ul>${matchedList}</ul>` : '') +
        unmatchedNote
    );
  } catch (err) {
    setStatus(
      'err',
      `Could not reach ${esc(origin)} (${esc(err.message)}). Verify SellAnything is reachable or click <strong>Copy Sync JSON</strong> and paste inside SellAnything.`
    );
  } finally {
    syncBtn.disabled = false;
    syncBtn.textContent = origText;
    updateSyncButtons();
  }
}

async function copySyncJson() {
  const toSync = getSelectedListingsPayload();
  if (!toSync.length) return;
  const payload = {
    __tonevault_fb_sync: 1,
    source: 'chrome_extension',
    listings: toSync,
  };
  try {
    await navigator.clipboard.writeText(JSON.stringify(payload, null, 2));
    setStatus(
      'ok',
      `Copied <strong>${toSync.length}</strong> FB listing${toSync.length === 1 ? '' : 's'} to clipboard! In SellAnything Inventory, click <strong>Sync FB Links</strong> &rarr; <strong>Read Clipboard</strong>.`
    );
  } catch (err) {
    setStatus('err', `Clipboard write failed: ${esc(err.message)}`);
  }
}

function updatePendingButtons() {
  const count = selectedPendingIds.size;
  const runBtn = document.getElementById('btn-run-pending');
  if (runBtn) {
    runBtn.disabled = count === 0;
    runBtn.textContent = `Run ${count} Pending Action${count === 1 ? '' : 's'} on Page`;
  }
  const tabCnt = document.getElementById('pending-tab-count');
  if (tabCnt) tabCnt.textContent = String(pendingActions.length);
}

function renderPendingQueue() {
  const container = document.getElementById('pending-list-body');
  if (!container) return;
  if (!pendingActions.length) {
    selectedPendingIds.clear();
    container.innerHTML =
      '<div class="muted">No pending Delete or Mark-as-Sold actions in SellAnything. You&rsquo;re all caught up!</div>';
    updatePendingButtons();
    return;
  }

  selectedPendingIds = new Set(pendingActions.map((a) => a.id));
  container.innerHTML = `
    <div class="sync-items">
      ${pendingActions
        .map((a) => {
          const isDel = a.action === 'delete';
          const chipClass = isDel ? 'chip-danger' : 'chip-warn';
          const chipLabel = isDel ? 'DELETE' : 'MARK AS SOLD';
          return `
            <label class="sync-item-row">
              <input type="checkbox" class="pending-cb" data-action-id="${esc(a.id)}" checked />
              <div class="sync-item-meta">
                <div class="sync-item-title">${esc(a.item_title || a.sku)}</div>
                <div class="sync-item-sub">
                  <span class="chip ${chipClass}">${chipLabel}</span>
                  <span class="chip chip-muted">${esc(a.sku)}</span>
                  <a href="${esc(a.listing_url)}" target="_blank" rel="noopener" style="color:#0f5c5c;font-weight:600;text-decoration:none;">Open &nearr;</a>
                  <button type="button" class="pending-mini-btn btn-pending-done" data-action-id="${esc(a.id)}" title="Mark already completed in SellAnything">Done</button>
                  <button type="button" class="pending-mini-btn btn-pending-dismiss" data-action-id="${esc(a.id)}" title="Dismiss from queue">Dismiss</button>
                </div>
              </div>
            </label>
          `;
        })
        .join('')}
    </div>
  `;

  container.querySelectorAll('.pending-cb').forEach((cb) => {
    cb.addEventListener('change', () => {
      if (cb.checked) selectedPendingIds.add(cb.dataset.actionId);
      else selectedPendingIds.delete(cb.dataset.actionId);
      updatePendingButtons();
    });
  });

  const handleResolveClick = async (aid, status) => {
    const origin = normalizeToneVaultOrigin(document.getElementById('tv-origin-input')?.value || DEFAULT_TONEVAULT_ORIGIN);
    const res = await new Promise((resolve) =>
      chrome.runtime.sendMessage(
        { type: 'TONEVAULT_RESOLVE_PENDING_ACTION', action_id: aid, status, origin },
        resolve
      )
    );
    if (res?.ok) {
      pendingActions = Array.isArray(res.actions) ? res.actions : pendingActions.filter((x) => x.id !== aid);
      renderPendingQueue();
      setStatus('ok', `Marked action ${status === 'dismissed' ? 'dismissed' : 'completed'} in SellAnything.`);
    } else {
      setStatus('err', `Could not update SellAnything: ${esc(res?.error || 'Unknown error')}`);
    }
  };

  container.querySelectorAll('.btn-pending-done').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      handleResolveClick(btn.dataset.actionId, 'completed');
    });
  });
  container.querySelectorAll('.btn-pending-dismiss').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      handleResolveClick(btn.dataset.actionId, 'dismissed');
    });
  });

  updatePendingButtons();
}

async function fetchPendingQueue(silent, allowPermissionPrompt) {
  const origin = normalizeToneVaultOrigin(document.getElementById('tv-origin-input')?.value || DEFAULT_TONEVAULT_ORIGIN);
  if (!origin) {
    if (!silent) setStatus('err', 'Enter a valid SellAnything URL first.');
    return [];
  }
  await saveOrigin(origin);

  const permPattern = `${origin}/*`;
  let hasPerm = await chrome.permissions.contains({ origins: [permPattern] }).catch(() => false);
  if (!hasPerm && allowPermissionPrompt) {
    hasPerm = await chrome.permissions.request({ origins: [permPattern] }).catch(() => false);
  }
  if (!hasPerm) {
    if (!silent) {
      setStatus(
        'warn',
        `Permission needed to fetch pending actions from <strong>${esc(origin)}</strong>. Click <strong>Refresh Queue</strong> and allow access.`
      );
    }
    return [];
  }

  const res = await new Promise((resolve) =>
    chrome.runtime.sendMessage({ type: 'TONEVAULT_FETCH_PENDING_ACTIONS', origin }, resolve)
  );
  if (res?.ok) {
    pendingActions = Array.isArray(res.actions) ? res.actions : [];
    renderPendingQueue();
    if (!silent) {
      setStatus(
        'ok',
        pendingActions.length
          ? `Loaded <strong>${pendingActions.length}</strong> pending action${pendingActions.length === 1 ? '' : 's'} from SellAnything.`
          : 'No pending Facebook Marketplace actions in SellAnything.'
      );
    }
    return pendingActions;
  }

  pendingActions = Array.isArray(res?.actions) ? res.actions : [];
  renderPendingQueue();
  if (!silent) {
    setStatus('warn', esc(res?.error || 'Could not load pending actions from SellAnything.'));
  }
  return pendingActions;
}

async function runSelectedPendingActionsOnPage() {
  const chosen = pendingActions.filter((a) => selectedPendingIds.has(a.id));
  if (!chosen.length) return;

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const url = tab?.url || '';
  if (!tab?.id || !/^https:\/\/(?:www|m)\.facebook\.com\/marketplace\/(?:you|item)/i.test(url)) {
    setStatus(
      'warn',
      'Open <strong>facebook.com/marketplace/you/selling</strong> (or a specific listing page) first, then click <strong>Run Pending Actions on Page</strong>.'
    );
    return;
  }

  const origin = normalizeToneVaultOrigin(document.getElementById('tv-origin-input')?.value || DEFAULT_TONEVAULT_ORIGIN);
  const runBtn = document.getElementById('btn-run-pending');
  runBtn.disabled = true;
  runBtn.textContent = 'Running...';

  let completed = 0;
  const failedItems = [];
  for (const act of chosen) {
    try {
      const res = await sendMessageWithInject(tab.id, {
        type: 'TONEVAULT_FB_RUN_PENDING_ACTION',
        action: act,
      });
      if (res?.ok && res?.completed) {
        completed += 1;
        await new Promise((resolve) =>
          chrome.runtime.sendMessage(
            { type: 'TONEVAULT_RESOLVE_PENDING_ACTION', action_id: act.id, status: 'completed', origin },
            resolve
          )
        );
      } else {
        failedItems.push({ act, reason: res?.error || res?.reason || 'Not found on page' });
      }
    } catch (err) {
      failedItems.push({ act, reason: err?.message || String(err) });
    }
  }

  await fetchPendingQueue(true, false);

  if (failedItems.length === 0) {
    setStatus('ok', `Completed <strong>${completed}</strong> Facebook Marketplace action${completed === 1 ? '' : 's'} and updated SellAnything!`);
  } else {
    const listHtml = failedItems
      .map(
        (f) =>
          `<li><strong>${esc(f.act.sku)}</strong> (${f.act.action === 'delete' ? 'Delete' : 'Mark Sold'}): ${esc(f.reason)} &mdash; <a href="${esc(f.act.listing_url)}" target="_blank" rel="noopener">Open &nearr;</a></li>`
      )
      .join('');
    setStatus(
      completed > 0 ? 'warn' : 'err',
      `<div>Completed ${completed}, ${failedItems.length} could not run on this page:</div><ul>${listHtml}</ul>`
    );
  }
}

// Wire controls
document.querySelectorAll('.mode-tab').forEach((btn) => {
  btn.addEventListener('click', () => {
    switchMode(btn.dataset.mode);
    if (btn.dataset.mode === 'sync') {
      scanActiveFacebookTab(true);
    } else if (btn.dataset.mode === 'pending') {
      fetchPendingQueue(true, false);
    }
  });
});

document.getElementById('btn-read-clip').addEventListener('click', () => readFromClipboard(false));
document.getElementById('btn-parse-text').addEventListener('click', () => {
  const parsed = parseToneVaultPayload(document.getElementById('payload-textarea').value);
  if (!parsed) {
    setStatus('err', 'Invalid JSON payload. Copy using "Copy for Extension" or "Buy Label on Pirate Ship" in SellAnything.');
    return;
  }
  renderPreview(parsed);
  setStatus('ok', `Loaded <strong>${esc(parsed.sku || parsed.title)}</strong> from pasted JSON.`);
});
document.getElementById('btn-autofill').addEventListener('click', runAutofill);
document.getElementById('btn-ps-sync-tracking')?.addEventListener('click', syncPirateShipTrackingToSellEverything);
document.getElementById('btn-open-fb').addEventListener('click', () => {
  chrome.tabs.create({ url: 'https://www.facebook.com/marketplace/create/item' });
});
document.getElementById('btn-open-ps')?.addEventListener('click', () => {
  chrome.tabs.create({ url: 'https://ship.pirateship.com/ship/single' });
});

document.getElementById('btn-rescan-fb').addEventListener('click', () => scanActiveFacebookTab(false));
document.getElementById('btn-sync-to-tv').addEventListener('click', syncDirectlyToToneVault);
document.getElementById('btn-copy-sync-json').addEventListener('click', copySyncJson);
document.getElementById('btn-open-fb-selling').addEventListener('click', () => {
  chrome.tabs.create({ url: 'https://www.facebook.com/marketplace/you/selling' });
});
document.getElementById('btn-refresh-pending').addEventListener('click', () => fetchPendingQueue(false, true));
document.getElementById('btn-run-pending').addEventListener('click', runSelectedPendingActionsOnPage);
document.getElementById('btn-pending-open-selling').addEventListener('click', () => {
  chrome.tabs.create({ url: 'https://www.facebook.com/marketplace/you/selling' });
});
document.getElementById('tv-origin-input').addEventListener('change', (e) => {
  saveOrigin(e.target.value);
});
document.getElementById('tv-api-token-input')?.addEventListener('change', (e) => {
  saveApiToken(e.target.value);
});

// Initialize popup smartly based on active tab URL & pending actions
(async () => {
  await loadSavedOrigin();
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const url = tab?.url || '';
  const pending = await fetchPendingQueue(true, false);
  if (/^https:\/\/(?:www|m)\.facebook\.com\/marketplace\/(?:you|item)/i.test(url)) {
    if (pending.length > 0) {
      switchMode('pending');
    } else {
      switchMode('sync');
      await scanActiveFacebookTab(true);
    }
  } else {
    switchMode('autofill');
    await readFromClipboard(true);
  }
})();
