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

  const FB_NOISE_LINE_RE =
    /^(active|sold|pending|draft|in stock|out of stock|renew|relist|mark as sold|mark as pending|mark as available|boost listing|share|edit listing|delete listing|view listing|more options|see insights|listing insights|message|save|send|free|local pickup|shipping available|available|\d+\s+clicks?|\d+\s+views?|\d+\s+saves?|listed\s+.*|posted\s+.*|updated\s+.*|\$[\d,]+(?:\.\d{2})?)$/i;

  function parsePriceFromText(text) {
    const str = String(text || '');
    if (/^\s*free\s*$/i.test(str)) return 0;
    const m = str.match(/\$\s*([\d,]+(?:\.\d{1,2})?)/);
    if (!m) return null;
    const n = Number(m[1].replace(/,/g, ''));
    return Number.isFinite(n) ? n : null;
  }

  function detectStatusFromText(fullText) {
    const lower = String(fullText || '').toLowerCase();
    if (/\b(sold|marked as sold)\b/.test(lower) && !/\bmark as sold\b/.test(lower.replace(/\bmarked as sold\b/g, ''))) {
      // Distinguish "Sold" badge from action button "Mark as sold"
      const withoutAction = lower.replace(/mark as sold/g, '').trim();
      if (/\bsold\b/.test(withoutAction)) return 'sold';
    }
    if (/\b(draft|unpublished)\b/.test(lower)) return 'draft';
    if (/\bpending\b/.test(lower) && !/\bmark as pending\b/.test(lower.replace(/\bpending\b/, ''))) {
      const withoutAction = lower.replace(/mark as pending/g, '').trim();
      if (/\bpending\b/.test(withoutAction)) return 'pending';
    }
    if (/\bout of stock\b/.test(lower)) return 'out_of_stock';
    return 'active';
  }

  function extractLinesFromNode(node) {
    if (!node) return [];
    const lines = [];
    const seen = new Set();
    const pushLine = (rawPart) => {
      const clean = normalizeText(rawPart);
      if (!clean || seen.has(clean)) return;
      seen.add(clean);
      lines.push(clean);
    };
    // First collect leaf element texts so inline <span>Title</span><span>$495</span> stay distinct
    const leaves = Array.from(node.querySelectorAll('span, h1, h2, h3, h4, p, div')).filter(
      (el) => el.children.length === 0
    );
    for (const leaf of leaves) {
      pushLine(leaf.textContent);
    }
    const raw = (node.innerText || node.textContent || '').split(/\r?\n/);
    for (const part of raw) {
      pushLine(part);
    }
    return lines;
  }

  function pickBestTitleFromLines(lines, fallbackAria) {
    const candidates = [];
    for (const rawLine of lines) {
      const line = normalizeText(rawLine.replace(/\s+\$\s*[\d,]+(?:\.\d{1,2})?\s*$/, ''));
      if (line.length < 3 || line.length > 140) continue;
      if (FB_NOISE_LINE_RE.test(line)) continue;
      if (/^[\$\d,\.\s•·\-]+$/.test(line)) continue;
      if (/^(clicks on listing|views on listing|listed on|listed in|shared to)/i.test(line)) continue;
      candidates.push(line);
    }
    if (candidates.length) {
      // Prefer the first substantive descriptive line (Facebook renders Title above price/metadata)
      return candidates[0];
    }
    const aria = normalizeText(fallbackAria);
    if (aria && !FB_NOISE_LINE_RE.test(aria) && aria.length >= 3) {
      return aria.replace(/^(view|open|edit)\s+/i, '').trim();
    }
    return '';
  }

  function findCompactListingCard(anchorEl, fbItemId) {
    let cur = anchorEl;
    let best = anchorEl;
    for (let depth = 0; depth < 7 && cur && cur.parentElement; depth += 1) {
      const parent = cur.parentElement;
      if (parent === document.body || parent === document.documentElement) break;
      // Stop ascending as soon as parent contains a *different* marketplace item link
      const links = Array.from(parent.querySelectorAll('a[href*="/marketplace/item/"]'));
      const distinctIds = new Set();
      for (const a of links) {
        const m = String(a.getAttribute('href') || '').match(/\/marketplace\/item\/([A-Za-z0-9_-]{4,64})/);
        if (m) distinctIds.add(m[1]);
      }
      if (distinctIds.size > 1) break;
      if (parent.matches('[role="article"], [role="listitem"], li, div')) {
        best = parent;
      }
      cur = parent;
    }
    return best;
  }

  function scanFacebookListings() {
    const pageUrl = window.location.href;
    const byId = new Map();

    // 1. Single listing detail page (/marketplace/item/<id>/)
    const pageMatch = String(window.location.pathname || '').match(/\/marketplace\/item\/([A-Za-z0-9_-]{4,64})/);
    if (pageMatch) {
      const fbId = pageMatch[1];
      const canonical = `https://www.facebook.com/marketplace/item/${fbId}/`;
      const h1 = Array.from(document.querySelectorAll('h1'))
        .filter(isVisible)
        .map((el) => normalizeText(el.textContent))
        .find((t) => t.length >= 3 && !/^marketplace$/i.test(t));
      const ogTitle = normalizeText(document.querySelector('meta[property="og:title"]')?.getAttribute('content') || '');
      const docTitle = normalizeText(document.title)
        .replace(/^\(\d+\)\s*/, '')
        .replace(/^Marketplace\s*[-–|]\s*/i, '')
        .replace(/\s*\|\s*Facebook\s*$/i, '')
        .trim();
      const title = h1 || ogTitle || docTitle || '';
      const mainText = document.querySelector('[role="main"]')?.innerText || document.body.innerText || '';
      const price = parsePriceFromText(mainText.slice(0, 600));
      const status = detectStatusFromText(mainText.slice(0, 400));
      byId.set(fbId, {
        fb_item_id: fbId,
        listing_url: canonical,
        title,
        price,
        status,
      });
    }

    // 2. Seller dashboard (/marketplace/you/selling* or any page listing item links)
    const anchors = Array.from(document.querySelectorAll('a[href*="/marketplace/item/"]'));
    for (const anchor of anchors) {
      const href = String(anchor.getAttribute('href') || '');
      const m = href.match(/\/marketplace\/item\/([A-Za-z0-9_-]{4,64})/);
      if (!m) continue;
      const fbId = m[1];
      const canonical = `https://www.facebook.com/marketplace/item/${fbId}/`;

      const card = findCompactListingCard(anchor, fbId);
      const anchorLines = extractLinesFromNode(anchor);
      const cardLines = extractLinesFromNode(card);
      const combinedLines = anchorLines.length ? [...anchorLines, ...cardLines.filter((l) => !anchorLines.includes(l))] : cardLines;

      const title = pickBestTitleFromLines(combinedLines, anchor.getAttribute('aria-label') || anchor.getAttribute('title') || '');
      let price = null;
      for (const l of combinedLines) {
        const p = parsePriceFromText(l);
        if (p !== null) {
          price = p;
          break;
        }
      }
      const status = detectStatusFromText(cardLines.join(' \n '));

      const prev = byId.get(fbId);
      if (!prev || (!prev.title && title) || (prev.price === null && price !== null)) {
        byId.set(fbId, {
          fb_item_id: fbId,
          listing_url: canonical,
          title: title || prev?.title || '',
          price: price !== null ? price : (prev?.price ?? null),
          status: prev?.status && prev.status !== 'active' ? prev.status : status,
        });
      }
    }

    const listings = Array.from(byId.values());
    return {
      ok: true,
      page_url: pageUrl,
      count: listings.length,
      listings,
    };
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type === 'TONEVAULT_FB_AUTOFILL' && msg.payload) {
      applyAutofill(msg.payload)
        .then((result) => sendResponse(result))
        .catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
      return true;
    }
    if (msg?.type === 'TONEVAULT_FB_SCAN_LISTINGS') {
      try {
        sendResponse(scanFacebookListings());
      } catch (err) {
        sendResponse({ ok: false, error: err?.message || String(err), listings: [] });
      }
      return true;
    }
    return false;
  });
}
