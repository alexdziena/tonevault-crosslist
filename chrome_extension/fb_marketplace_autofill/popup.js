const DEFAULT_TONEVAULT_ORIGIN = 'https://tonevault.alexdziena.com';

let currentPayload = null;
let scannedListings = [];
let selectedFbIds = new Set();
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
  try {
    const res = await chrome.storage.local.get(['tonevault_origin']);
    const saved = normalizeToneVaultOrigin(res?.tonevault_origin);
    if (saved && input) input.value = saved;
  } catch (_) {}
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
  activeMode = mode === 'sync' ? 'sync' : 'autofill';
  document.querySelectorAll('.mode-tab').forEach((btn) => {
    const isAct = btn.dataset.mode === activeMode;
    btn.classList.toggle('active', isAct);
    btn.setAttribute('aria-selected', isAct ? 'true' : 'false');
  });
  document.getElementById('pane-autofill').hidden = activeMode !== 'autofill';
  document.getElementById('pane-sync').hidden = activeMode !== 'sync';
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
  if (obj.__tonevault_fb !== 1 && !obj.title) return null;
  return obj;
}

function renderPreview(payload) {
  const body = document.getElementById('preview-body');
  const btnFill = document.getElementById('btn-autofill');
  if (!payload) {
    currentPayload = null;
    btnFill.disabled = true;
    body.innerHTML =
      "Click <strong>Copy for Extension</strong> in ToneVault's FB Post Helper modal, then click <strong>Read Clipboard</strong> (or paste JSON below).";
    return;
  }
  currentPayload = payload;
  btnFill.disabled = false;
  if (payload.tonevault_origin) {
    saveOrigin(payload.tonevault_origin);
  }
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
        setStatus('ok', `Loaded <strong>${esc(parsed.sku || parsed.title)}</strong> from clipboard.`);
      }
      return true;
    }
    if (!silent) {
      setStatus(
        'warn',
        'Clipboard does not contain a ToneVault extension payload yet. Click <strong>Copy for Extension</strong> inside ToneVault first.'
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
  if (!tab?.id || !/^https:\/\/(?:www|m)\.facebook\.com\/marketplace\/create\//i.test(tab.url || '')) {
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
    : '<div><strong>Filled:</strong> None (Facebook DOM may have changed — use the field copy buttons in ToneVault).</div>';
  const manualHtml = (res.manualNeeded || []).length
    ? `<div style="margin-top:4px;"><strong>Complete manually:</strong> ${res.manualNeeded.map(esc).join(', ')}</div>`
    : '';

  setStatus(res.ok ? 'ok' : 'warn', `${filledHtml}${manualHtml}`);
}

function updateSyncButtons() {
  const count = selectedFbIds.size;
  const syncBtn = document.getElementById('btn-sync-to-tv');
  const copyBtn = document.getElementById('btn-copy-sync-json');
  syncBtn.textContent = `Sync ${count} Link${count === 1 ? '' : 's'} to ToneVault`;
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
        `Found <strong>${scannedListings.length}</strong> listing${scannedListings.length === 1 ? '' : 's'} (${selectedFbIds.size} active selected). Click <strong>Sync to ToneVault</strong>.`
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
    setStatus('err', 'Enter a valid ToneVault HTTPS URL (e.g. <code>https://tonevault.alexdziena.com</code>) or <code>http://127.0.0.1:8765</code>.');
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
          'Site access was declined. Click <strong>Copy Sync JSON</strong> below and paste it into ToneVault\'s <strong>Sync FB Links</strong> modal instead.'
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
  syncBtn.textContent = 'Syncing to ToneVault...';

  try {
    const resp = await fetch(`${origin}/api/facebook-personal/bulk-sync-links`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ listings: toSync, dry_run: false }),
    });

    const contentType = (resp.headers.get('content-type') || '').toLowerCase();
    if (resp.status === 401 || resp.status === 403 || !contentType.includes('application/json')) {
      setStatus(
        'warn',
        `ToneVault session login required at <strong>${esc(origin)}</strong> (Cloudflare Access). Open ToneVault in a tab to sign in, then retry — or click <strong>Copy Sync JSON</strong> and paste inside ToneVault.`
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
      ? `<div style="margin-top:4px;">Skipped ${r.unmatched_count} unmatched non-gear FB listing${r.unmatched_count === 1 ? '' : 's'} (use ToneVault's <strong>Sync FB Links</strong> modal to assign manually if needed).</div>`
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
      `Could not reach ${esc(origin)} (${esc(err.message)}). Verify ToneVault is reachable or click <strong>Copy Sync JSON</strong> and paste inside ToneVault.`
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
      `Copied <strong>${toSync.length}</strong> FB listing${toSync.length === 1 ? '' : 's'} to clipboard! In ToneVault Inventory, click <strong>Sync FB Links</strong> &rarr; <strong>Read Clipboard</strong>.`
    );
  } catch (err) {
    setStatus('err', `Clipboard write failed: ${esc(err.message)}`);
  }
}

// Wire controls
document.querySelectorAll('.mode-tab').forEach((btn) => {
  btn.addEventListener('click', () => {
    switchMode(btn.dataset.mode);
    if (btn.dataset.mode === 'sync') {
      scanActiveFacebookTab(true);
    }
  });
});

document.getElementById('btn-read-clip').addEventListener('click', () => readFromClipboard(false));
document.getElementById('btn-parse-text').addEventListener('click', () => {
  const parsed = parseToneVaultPayload(document.getElementById('payload-textarea').value);
  if (!parsed) {
    setStatus('err', 'Invalid JSON payload. Copy using "Copy for Extension" in ToneVault.');
    return;
  }
  renderPreview(parsed);
  setStatus('ok', `Loaded <strong>${esc(parsed.sku || parsed.title)}</strong> from pasted JSON.`);
});
document.getElementById('btn-autofill').addEventListener('click', runAutofill);
document.getElementById('btn-open-fb').addEventListener('click', () => {
  chrome.tabs.create({ url: 'https://www.facebook.com/marketplace/create/item' });
});

document.getElementById('btn-rescan-fb').addEventListener('click', () => scanActiveFacebookTab(false));
document.getElementById('btn-sync-to-tv').addEventListener('click', syncDirectlyToToneVault);
document.getElementById('btn-copy-sync-json').addEventListener('click', copySyncJson);
document.getElementById('btn-open-fb-selling').addEventListener('click', () => {
  chrome.tabs.create({ url: 'https://www.facebook.com/marketplace/you/selling' });
});
document.getElementById('tv-origin-input').addEventListener('change', (e) => {
  saveOrigin(e.target.value);
});

// Initialize popup smartly based on active tab URL
(async () => {
  await loadSavedOrigin();
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const url = tab?.url || '';
  if (/^https:\/\/(?:www|m)\.facebook\.com\/marketplace\/(?:you|item)/i.test(url)) {
    switchMode('sync');
    await scanActiveFacebookTab(true);
  } else {
    switchMode('autofill');
    await readFromClipboard(true);
  }
})();
