// ToneVault Crosslist -> Facebook Marketplace (Personal) Auto-Fill Content Script
// Scoped strictly to https://www.facebook.com/marketplace/create/*

if (!window.__tonevaultFbAutofillLoaded) {
  window.__tonevaultFbAutofillLoaded = true;

  function isVisible(el) {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function normalizeText(s) {
    return String(s || '')
      .replace(/\s+/g, ' ')
      .trim();
  }

  function setReactControlValue(el, value) {
    const strVal = String(value ?? '');
    el.focus();

    if (el.isContentEditable) {
      try {
        document.execCommand('selectAll', false, null);
        document.execCommand('insertText', false, strVal);
      } catch (_) {
        el.textContent = strVal;
      }
      el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: strVal }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      el.dispatchEvent(new Event('blur', { bubbles: true }));
      return true;
    }

    const proto =
      el.tagName === 'TEXTAREA'
        ? window.HTMLTextAreaElement.prototype
        : window.HTMLInputElement.prototype;
    const nativeSetter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    if (nativeSetter) {
      nativeSetter.call(el, strVal);
    } else {
      el.value = strVal;
    }
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    el.dispatchEvent(new Event('blur', { bubbles: true }));
    return true;
  }

  function findTextInputByLabel(labelRegex, preferredTags) {
    const tags = preferredTags || ['INPUT', 'TEXTAREA'];
    const selector = 'input:not([type="hidden"]):not([type="file"]):not([type="checkbox"]):not([type="radio"]), textarea, [contenteditable="true"]';
    const allControls = Array.from(document.querySelectorAll(selector)).filter(isVisible);

    // 1. Direct aria-label / placeholder match
    for (const el of allControls) {
      const aria = normalizeText(el.getAttribute('aria-label'));
      const ph = normalizeText(el.getAttribute('placeholder'));
      if (labelRegex.test(aria) || labelRegex.test(ph)) {
        if (tags.includes(el.tagName) || (tags.includes('CONTENTEDITABLE') && el.isContentEditable)) {
          return el;
        }
      }
    }

    // 2. Enclosing <label> whose text starts with or matches the field label
    const labels = Array.from(document.querySelectorAll('label')).filter(isVisible);
    for (const lbl of labels) {
      const spanTexts = Array.from(lbl.querySelectorAll('span')).map((s) => normalizeText(s.textContent));
      const directMatch = spanTexts.some((t) => labelRegex.test(t));
      const fullText = normalizeText(lbl.textContent);
      if (directMatch || labelRegex.test(fullText)) {
        const ctrl = lbl.querySelector(selector);
        if (ctrl && isVisible(ctrl)) {
          return ctrl;
        }
        const forId = lbl.getAttribute('for');
        if (forId) {
          const target = document.getElementById(forId);
          if (target && isVisible(target)) return target;
        }
      }
    }

    // 3. Fallback: aria-labelledby or nearby span matching labelRegex
    for (const el of allControls) {
      const labelledBy = el.getAttribute('aria-labelledby');
      if (labelledBy) {
        const refText = labelledBy
          .split(/\s+/)
          .map((id) => normalizeText(document.getElementById(id)?.textContent))
          .join(' ');
        if (labelRegex.test(refText)) return el;
      }
    }

    return null;
  }

  function formatFacebookPrice(rawPrice) {
    const num = Number(rawPrice);
    if (!Number.isFinite(num) || num < 0) return '';
    return Number.isInteger(num) ? String(num) : num.toFixed(2).replace(/\.00$/, '');
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function findDropdownTrigger(labelRegex) {
    const candidates = Array.from(
      document.querySelectorAll('label, [role="combobox"], [role="button"], [aria-haspopup="listbox"]')
    ).filter(isVisible);

    for (const el of candidates) {
      const aria = normalizeText(el.getAttribute('aria-label'));
      if (labelRegex.test(aria)) return el;
      if (el.tagName === 'LABEL') {
        const hasTextInput = el.querySelector('input:not([type="hidden"]), textarea');
        if (hasTextInput) continue;
        const spans = Array.from(el.querySelectorAll('span')).map((s) => normalizeText(s.textContent));
        if (spans.some((t) => labelRegex.test(t))) {
          return el.querySelector('[role="combobox"], [role="button"]') || el;
        }
      }
    }
    return null;
  }

  async function trySelectDropdown(labelRegex, candidateValues) {
    const trigger = findDropdownTrigger(labelRegex);
    if (!trigger) return false;

    const targets = candidateValues
      .map((v) => normalizeText(v).toLowerCase())
      .filter(Boolean);
    if (!targets.length) return false;

    trigger.click();
    await sleep(350);

    const optionSelectors = '[role="option"], [role="menuitem"], [role="menuitemradio"], [role="listbox"] [role="button"]';
    const options = Array.from(document.querySelectorAll(optionSelectors)).filter(isVisible);

    let best = null;
    for (const target of targets) {
      best = options.find((opt) => normalizeText(opt.textContent).toLowerCase() === target);
      if (best) break;
    }
    if (!best) {
      for (const target of targets) {
        best = options.find((opt) => {
          const txt = normalizeText(opt.textContent).toLowerCase();
          return txt.includes(target) || target.includes(txt);
        });
        if (best) break;
      }
    }

    if (best) {
      best.click();
      await sleep(200);
      return true;
    }

    // Close menu cleanly if nothing matched
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    await sleep(100);
    return false;
  }

  async function applyAutofill(payload) {
    const filled = [];
    const manualNeeded = ['Photos (drag-and-drop downloaded ZIP photos)'];

    // 1. Title
    const titleVal = normalizeText(payload.title).slice(0, 99);
    if (titleVal) {
      const titleInput = findTextInputByLabel(/^title$/i, ['INPUT']);
      if (titleInput && setReactControlValue(titleInput, titleVal)) {
        filled.push('Title');
      } else {
        manualNeeded.push('Title');
      }
    }

    // 2. Price
    const priceVal = formatFacebookPrice(payload.price);
    if (priceVal) {
      const priceInput = findTextInputByLabel(/^price$/i, ['INPUT']);
      if (priceInput && setReactControlValue(priceInput, priceVal)) {
        filled.push(`Price ($${priceVal})`);
      } else {
        manualNeeded.push('Price');
      }
    }

    // 3. Description (scroll down / expand More Details if needed, or fill visible Description)
    const descVal = String(payload.description || '').trim();
    if (descVal) {
      const descInput = findTextInputByLabel(/^description$/i, ['TEXTAREA', 'CONTENTEDITABLE', 'INPUT']);
      if (descInput && setReactControlValue(descInput, descVal)) {
        filled.push('Description');
      } else {
        manualNeeded.push('Description');
      }
    }

    // 4. Optional Brand field (only appears after Category is selected on some FB forms)
    const brandVal = normalizeText(payload.brand);
    if (brandVal) {
      const brandInput = findTextInputByLabel(/^brand$/i, ['INPUT']);
      if (brandInput && setReactControlValue(brandInput, brandVal)) {
        filled.push('Brand');
      }
    }

    // 5. Best-effort Category dropdown
    if (payload.category) {
      const catSelected = await trySelectDropdown(/^category$/i, [
        payload.category,
        'Musical Instruments',
      ]);
      if (catSelected) {
        filled.push(`Category (${payload.category})`);
      } else {
        manualNeeded.push(`Category (${payload.category})`);
      }
    }

    // 6. Best-effort Condition dropdown
    if (payload.condition) {
      const condAlt = String(payload.condition).replace(' - ', ' \u2013 ');
      const condSelected = await trySelectDropdown(/^condition$/i, [
        payload.condition,
        condAlt,
      ]);
      if (condSelected) {
        filled.push(`Condition (${payload.condition})`);
      } else {
        manualNeeded.push(`Condition (${payload.condition})`);
      }
    }

    // 7. Retry Brand once Category is selected (FB sometimes reveals Brand dynamically)
    if (brandVal && !filled.includes('Brand')) {
      await sleep(250);
      const brandInputAfter = findTextInputByLabel(/^brand$/i, ['INPUT']);
      if (brandInputAfter && setReactControlValue(brandInputAfter, brandVal)) {
        filled.push('Brand');
      }
    }

    return {
      ok: filled.length > 0,
      filled,
      manualNeeded,
      url: window.location.href,
    };
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type === 'TONEVAULT_FB_AUTOFILL' && msg.payload) {
      applyAutofill(msg.payload)
        .then((result) => sendResponse(result))
        .catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
      return true;
    }
    return false;
  });
}
