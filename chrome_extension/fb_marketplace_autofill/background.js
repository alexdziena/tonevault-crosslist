// ToneVault Crosslist -> Facebook Marketplace v1.2.0 MV3 Service Worker
// Fetches & resolves pending Delete / Mark-as-Sold actions from ToneVault using the user's browser session.

const DEFAULT_TONEVAULT_ORIGIN = 'https://tonevault.alexdziena.com';

function normalizeOrigin(raw) {
  const str = String(raw || '').trim();
  if (!str) return DEFAULT_TONEVAULT_ORIGIN;
  try {
    const u = new URL(str.includes('://') ? str : `https://${str}`);
    if (u.protocol !== 'https:' && !(u.protocol === 'http:' && (u.hostname === '127.0.0.1' || u.hostname === 'localhost'))) {
      return DEFAULT_TONEVAULT_ORIGIN;
    }
    return u.origin;
  } catch (_) {
    return DEFAULT_TONEVAULT_ORIGIN;
  }
}

async function getSavedOrigin() {
  try {
    const res = await chrome.storage.local.get(['tonevault_origin']);
    return normalizeOrigin(res?.tonevault_origin || DEFAULT_TONEVAULT_ORIGIN);
  } catch (_) {
    return DEFAULT_TONEVAULT_ORIGIN;
  }
}

async function updateBadge(actions) {
  const count = Array.isArray(actions) ? actions.length : 0;
  try {
    await chrome.action.setBadgeText({ text: count > 0 ? String(count) : '' });
    if (count > 0) {
      const hasDelete = actions.some((a) => a.action === 'delete');
      await chrome.action.setBadgeBackgroundColor({ color: hasDelete ? '#b91c1c' : '#d97706' });
    }
  } catch (_) {}
}

async function getCachedActions() {
  try {
    const res = await chrome.storage.local.get(['pending_fb_actions']);
    return Array.isArray(res?.pending_fb_actions) ? res.pending_fb_actions : [];
  } catch (_) {
    return [];
  }
}

async function setCachedActions(actions) {
  const list = Array.isArray(actions) ? actions : [];
  try {
    await chrome.storage.local.set({ pending_fb_actions: list, pending_fb_actions_at: Date.now() });
  } catch (_) {}
  await updateBadge(list);
  return list;
}

async function getSavedApiToken() {
  try {
    const res = await chrome.storage.local.get(['tonevault_api_token']);
    return String(res?.tonevault_api_token || '').trim();
  } catch (_) {
    return '';
  }
}

async function buildAuthHeaders(extra = {}) {
  const headers = { Accept: 'application/json', ...extra };
  const token = await getSavedApiToken();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  return headers;
}

async function fetchPendingActions(explicitOrigin) {
  const origin = explicitOrigin ? normalizeOrigin(explicitOrigin) : await getSavedOrigin();
  const hasPerm = await chrome.permissions.contains({ origins: [`${origin}/*`] }).catch(() => false);
  if (!hasPerm) {
    const cached = await getCachedActions();
    return {
      ok: false,
      needs_permission: true,
      origin,
      actions: cached,
      error: `Grant host access to ${origin} from the extension popup to sync pending actions.`,
    };
  }

  try {
    const headers = await buildAuthHeaders();
    const resp = await fetch(`${origin}/api/facebook-personal/pending-actions`, {
      method: 'GET',
      credentials: 'include',
      headers,
    });
    const text = await resp.text();
    let data = {};
    try {
      data = JSON.parse(text);
    } catch (_) {
      const cached = await getCachedActions();
      return {
        ok: false,
        auth_required: true,
        origin,
        actions: cached,
        error: `ToneVault returned non-JSON (HTTP ${resp.status}). Sign in to ${origin} or paste a ToneVault API Token in the Sync tab.`,
      };
    }
    if (!resp.ok) {
      const cached = await getCachedActions();
      return {
        ok: false,
        auth_required: resp.status === 401 || resp.status === 403,
        origin,
        actions: cached,
        error: data.error || `HTTP ${resp.status}`,
      };
    }
    const actions = await setCachedActions(data.actions || []);
    return { ok: true, origin, actions };
  } catch (err) {
    const cached = await getCachedActions();
    return { ok: false, origin, actions: cached, error: err?.message || String(err) };
  }
}

async function resolvePendingAction(actionId, status, explicitOrigin) {
  const origin = explicitOrigin ? normalizeOrigin(explicitOrigin) : await getSavedOrigin();
  const cleanStatus = status === 'dismissed' ? 'dismissed' : 'completed';
  try {
    const headers = await buildAuthHeaders({ 'Content-Type': 'application/json' });
    const resp = await fetch(
      `${origin}/api/facebook-personal/pending-actions/${encodeURIComponent(actionId)}/resolve`,
      {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({ status: cleanStatus }),
      }
    );
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      return { ok: false, error: data.error || `HTTP ${resp.status}` };
    }
    const remaining = Array.isArray(data?.state?.fb_pending_actions)
      ? data.state.fb_pending_actions
      : (await getCachedActions()).filter((a) => a.id !== actionId);
    await setCachedActions(remaining);
    return { ok: true, action: data.action, actions: remaining };
  } catch (err) {
    return { ok: false, error: err?.message || String(err) };
  }
}

async function ingestCommunityMessages(messages, explicitOrigin) {
  const origin = explicitOrigin ? normalizeOrigin(explicitOrigin) : await getSavedOrigin();
  const list = Array.isArray(messages) ? messages : [];
  if (!list.length) return { ok: true, ingested_count: 0 };
  try {
    const headers = await buildAuthHeaders({ 'Content-Type': 'application/json' });
    const resp = await fetch(`${origin}/api/community/messages/ingest`, {
      method: 'POST',
      credentials: 'include',
      headers,
      body: JSON.stringify({ messages: list }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      return { ok: false, error: data.error || `HTTP ${resp.status}` };
    }
    return { ok: true, ingested_count: data.ingested_count || 0 };
  } catch (err) {
    return { ok: false, error: err?.message || String(err) };
  }
}

async function markOrderShipped(orderId, carrier, trackingNumber, pushToMarketplace, explicitOrigin) {
  const origin = explicitOrigin ? normalizeOrigin(explicitOrigin) : await getSavedOrigin();
  const oid = String(orderId || '').trim();
  const trk = String(trackingNumber || '').trim();
  if (!oid || !trk) {
    return { ok: false, error: 'Order ID and tracking number are required.' };
  }
  const hasPerm = await chrome.permissions.contains({ origins: [`${origin}/*`] }).catch(() => false);
  if (!hasPerm) {
    return {
      ok: false,
      needs_permission: true,
      origin,
      error: `Grant host access to ${origin} from the extension popup (Sync Links tab) to push tracking back to SellEverything.`,
    };
  }
  try {
    const headers = await buildAuthHeaders({ 'Content-Type': 'application/json' });
    const resp = await fetch(`${origin}/api/orders/${encodeURIComponent(oid)}/ship`, {
      method: 'POST',
      credentials: 'include',
      headers,
      body: JSON.stringify({
        carrier: String(carrier || 'USPS').trim(),
        tracking_number: trk,
        push_to_marketplace: pushToMarketplace !== false,
        notify_buyer: true,
      }),
    });
    const text = await resp.text();
    let data = {};
    try {
      data = JSON.parse(text);
    } catch (_) {
      return {
        ok: false,
        auth_required: true,
        origin,
        error: `SellEverything login required at ${origin} (HTTP ${resp.status}). Paste a SellEverything API Token in the extension Sync Links tab.`,
      };
    }
    if (!resp.ok) {
      return {
        ok: false,
        auth_required: resp.status === 401 || resp.status === 403,
        origin,
        error: data.error || `HTTP ${resp.status}`,
      };
    }
    return { ok: true, origin, order: data.order, remote_push: data.remote_push };
  } catch (err) {
    return { ok: false, origin, error: err?.message || String(err) };
  }
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type === 'TONEVAULT_FETCH_PENDING_ACTIONS') {
    fetchPendingActions(msg.origin)
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, actions: [], error: err?.message || String(err) }));
    return true;
  }
  if (msg?.type === 'TONEVAULT_RESOLVE_PENDING_ACTION' && msg.action_id) {
    resolvePendingAction(msg.action_id, msg.status || 'completed', msg.origin)
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
    return true;
  }
  if (msg?.type === 'TONEVAULT_INGEST_COMMUNITY_MESSAGES') {
    ingestCommunityMessages(msg.messages || [], msg.origin)
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
    return true;
  }
  if (msg?.type === 'TONEVAULT_MARK_ORDER_SHIPPED') {
    markOrderShipped(
      msg.order_id,
      msg.carrier,
      msg.tracking_number,
      msg.push_to_marketplace,
      msg.origin
    )
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
    return true;
  }
  return false;
});
