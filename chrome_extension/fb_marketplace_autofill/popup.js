let currentPayload = null;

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
      'Click <strong>Copy for Extension</strong> in ToneVault\'s FB Post Helper modal, then click <strong>Read Clipboard</strong> (or paste JSON below).';
    return;
  }
  currentPayload = payload;
  btnFill.disabled = false;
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

async function runAutofill() {
  if (!currentPayload) return;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id || !/^https:\/\/www\.facebook\.com\/marketplace\/create\//i.test(tab.url || '')) {
    setStatus(
      'warn',
      'Open <strong>facebook.com/marketplace/create/item</strong> in the active tab first, then click <strong>Auto-Fill Facebook Form</strong>.'
    );
    return;
  }

  const sendToTab = async () =>
    chrome.tabs.sendMessage(tab.id, {
      type: 'TONEVAULT_FB_AUTOFILL',
      payload: currentPayload,
    });

  let res;
  try {
    res = await sendToTab();
  } catch (_) {
    // Tab may have been open before extension was installed; inject content script on demand.
    try {
      await chrome.scripting.executeScript({
        target: { tabId: tab.id },
        files: ['content.js'],
      });
      res = await sendToTab();
    } catch (err) {
      setStatus('err', `Auto-fill injection failed: ${esc(err.message)}. Refresh the Facebook tab and try again.`);
      return;
    }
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

// Auto-attempt clipboard load on popup open
readFromClipboard(true);
