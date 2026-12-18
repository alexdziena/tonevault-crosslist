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

  function findListingContainerByFbId(fbItemId) {
    const cleanId = String(fbItemId || '').trim();
    if (!cleanId) return null;

    // 1. Check card anchor on /marketplace/you/selling (or any list page)
    const anchors = Array.from(document.querySelectorAll('a[href*="/marketplace/item/"]'));
    for (const a of anchors) {
      const m = String(a.getAttribute('href') || '').match(/\/marketplace\/item\/(\d{6,25})/);
      if (m && m[1] === cleanId) {
        return {
          mode: 'card',
          node: findCompactListingCard(a, cleanId),
          anchor: a,
        };
      }
    }

    // 2. Check if currently viewing the listing detail page (/marketplace/item/<id>/)
    const pageMatch = String(window.location.pathname || '').match(/\/marketplace\/item\/(\d{6,25})/);
    if (pageMatch && pageMatch[1] === cleanId) {
      return {
        mode: 'detail',
        node: document.querySelector('[role="main"]') || document.body,
        anchor: null,
      };
    }

    return null;
  }

  function findVisibleClickable(root, textOrAriaRegex) {
    const scope = root || document;
    const els = Array.from(
      scope.querySelectorAll('button, [role="button"], [role="menuitem"], a[role="button"], a[role="menuitem"]')
    ).filter((el) => isVisible(el) && !el.closest('#tonevault-pending-banner'));
    for (const el of els) {
      const txt = normalizeText(el.textContent);
      const aria = normalizeText(el.getAttribute('aria-label'));
      if (textOrAriaRegex.test(txt) || textOrAriaRegex.test(aria)) {
        return el;
      }
    }
    return null;
  }

  function findMoreMenuButton(containerNode) {
    if (!containerNode) return null;
    const btns = Array.from(containerNode.querySelectorAll('button, [role="button"]')).filter(
      (el) => isVisible(el) && !el.closest('#tonevault-pending-banner')
    );
    for (const el of btns) {
      const aria = normalizeText(el.getAttribute('aria-label'));
      const txt = normalizeText(el.textContent);
      if (/^(?:more|more options|more actions|actions|options|manage|listing actions)\b/i.test(aria)) {
        return el;
      }
      if (/^(?:\.\.\.|⋯|•••|⋮)$/.test(txt) || /more/i.test(aria)) {
        return el;
      }
    }
    return null;
  }

  async function waitForVisibleDialog(timeoutMs) {
    const deadline = Date.now() + (timeoutMs || 1500);
    while (Date.now() < deadline) {
      const dialogs = Array.from(document.querySelectorAll('[role="dialog"]')).filter(
        (d) => isVisible(d) && !d.closest('#tonevault-pending-banner')
      );
      if (dialogs.length) return dialogs[dialogs.length - 1];
      await sleep(75);
    }
    return null;
  }

  async function waitForVisibleMenuItem(regex, timeoutMs) {
    const deadline = Date.now() + (timeoutMs || 1500);
    while (Date.now() < deadline) {
      const menus = Array.from(document.querySelectorAll('[role="menu"], [role="listbox"], [role="dialog"]')).filter(
        (m) => isVisible(m) && !m.closest('#tonevault-pending-banner')
      );
      for (const m of menus) {
        const hit = findVisibleClickable(m, regex);
        if (hit) return hit;
      }
      const globalHit = Array.from(document.querySelectorAll('[role="menuitem"]')).find((el) => {
        if (!isVisible(el) || el.closest('#tonevault-pending-banner')) return false;
        const txt = normalizeText(el.textContent);
        const aria = normalizeText(el.getAttribute('aria-label'));
        return regex.test(txt) || regex.test(aria);
      });
      if (globalHit) return globalHit;
      await sleep(75);
    }
    return null;
  }

  async function runPendingFacebookAction(act) {
    const fbItemId = String(act?.fb_item_id || '').trim();
    const action = String(act?.action || '').trim().toLowerCase();
    const listingUrl = String(act?.listing_url || `https://www.facebook.com/marketplace/item/${fbItemId}/`);

    if (!fbItemId || (action !== 'delete' && action !== 'mark_sold')) {
      return { ok: false, reason: 'invalid_action', fb_item_id: fbItemId, action, listing_url: listingUrl };
    }

    const found = findListingContainerByFbId(fbItemId);
    if (!found || !found.node) {
      return {
        ok: false,
        reason: 'not_found_on_page',
        fb_item_id: fbItemId,
        action,
        listing_url: listingUrl,
        error: 'Listing not visible on this page. Open its link directly or scroll Your Listings.',
      };
    }

    const cardNode = found.node;

    if (action === 'mark_sold') {
      // STRICT: Mark as sold ONLY — never click Delete!
      const alreadySoldBtn = findVisibleClickable(cardNode, /^mark as available$/i);
      if (alreadySoldBtn) {
        return { ok: true, completed: true, already_done: true, action: 'mark_sold', fb_item_id: fbItemId };
      }

      let trigger = findVisibleClickable(cardNode, /^mark as sold$/i);
      if (!trigger) {
        const moreBtn = findMoreMenuButton(cardNode);
        if (moreBtn) {
          moreBtn.click();
          trigger = await waitForVisibleMenuItem(/mark as sold/i, 1200);
        }
      }
      if (!trigger) {
        return {
          ok: false,
          reason: 'control_not_found',
          fb_item_id: fbItemId,
          action: 'mark_sold',
          listing_url: listingUrl,
          error: 'Could not locate Facebook "Mark as sold" button on this card.',
        };
      }

      trigger.click();
      await sleep(180);

      // Handle optional Facebook "Who bought this?" / "Did you sell on Facebook?" survey dialog
      const dlg = await waitForVisibleDialog(700);
      if (dlg) {
        const surveyBtn =
          findVisibleClickable(dlg, /(?:no,?\s*sold elsewhere|sold elsewhere|skip|not on facebook|didn't sell on facebook|done|confirm|next)/i);
        if (surveyBtn && !/delete/i.test(normalizeText(surveyBtn.textContent))) {
          surveyBtn.click();
          await sleep(150);
          // Handle 2nd-step Done/Confirm if present
          const dlg2 = await waitForVisibleDialog(350);
          if (dlg2) {
            const doneBtn = findVisibleClickable(dlg2, /^(?:done|confirm|save|skip|submit)$/i);
            if (doneBtn && !/delete/i.test(normalizeText(doneBtn.textContent))) {
              doneBtn.click();
              await sleep(120);
            }
          }
        }
      }

      return { ok: true, completed: true, action: 'mark_sold', fb_item_id: fbItemId };
    }

    // action === 'delete'
    let delTrigger = findVisibleClickable(cardNode, /^delete listing$|^delete$/i);
    if (!delTrigger) {
      const moreBtn = findMoreMenuButton(cardNode);
      if (moreBtn) {
        moreBtn.click();
        delTrigger = await waitForVisibleMenuItem(/^delete listing$|^delete$/i, 1400);
      }
    }
    if (!delTrigger) {
      return {
        ok: false,
        reason: 'control_not_found',
        fb_item_id: fbItemId,
        action: 'delete',
        listing_url: listingUrl,
        error: 'Could not locate Facebook "Delete listing" option on this card.',
      };
    }

    delTrigger.click();
    await sleep(180);

    // Confirm deletion inside Facebook's confirmation dialog
    const confirmDlg = await waitForVisibleDialog(1200);
    if (confirmDlg) {
      const confirmBtn = findVisibleClickable(confirmDlg, /^(?:delete|delete listing|confirm|yes,?\s*delete)$/i);
      if (confirmBtn) {
        confirmBtn.click();
        await sleep(180);
      }
      // Handle optional follow-up survey dialog ("Did you sell this item?")
      const surveyDlg = await waitForVisibleDialog(450);
      if (surveyDlg) {
        const skipBtn = findVisibleClickable(surveyDlg, /^(?:no|skip|not sold|prefer not to answer|done|close)$/i);
        if (skipBtn) {
          skipBtn.click();
          await sleep(120);
        }
      }
    }

    return { ok: true, completed: true, action: 'delete', fb_item_id: fbItemId };
  }

  function escHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function renderPendingActionsBanner(actions, meta) {
    const existing = document.getElementById('tonevault-pending-banner');
    if (existing) existing.remove();

    const list = Array.isArray(actions) ? actions : [];
    if (!list.length) return;

    const matchedCount = list.filter((a) => !!findListingContainerByFbId(a.fb_item_id)).length;
    const banner = document.createElement('div');
    banner.id = 'tonevault-pending-banner';
    banner.setAttribute('role', 'region');
    banner.setAttribute('aria-label', 'ToneVault Pending Facebook Marketplace Actions');
    banner.style.cssText = [
      'position:fixed',
      'top:72px',
      'right:18px',
      'z-index:2147483640',
      'width:360px',
      'max-width:calc(100vw - 32px)',
      'background:#ffffff',
      'color:#132022',
      'border:1px solid #cbd5d1',
      'border-radius:14px',
      'box-shadow:0 12px 32px rgba(15, 23, 42, 0.22)',
      'font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif',
      'font-size:12.5px',
      'overflow:hidden',
    ].join(';');

    const rowsHtml = list
      .map((a) => {
        const isDel = a.action === 'delete';
        const onPage = !!findListingContainerByFbId(a.fb_item_id);
        const pillBg = isDel ? '#fee2e2' : '#fef3c7';
        const pillFg = isDel ? '#991b1b' : '#92400e';
        const pillLabel = isDel ? 'DELETE' : 'MARK AS SOLD';
        return `
          <div class="tv-pa-row" data-action-id="${escHtml(a.id)}" style="display:flex;align-items:flex-start;justify-content:space-between;gap:8px;padding:7px 0;border-bottom:1px solid #eef2f0;">
            <div style="min-width:0;flex:1;">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:2px;">
                <span style="display:inline-block;padding:1px 6px;border-radius:999px;font-size:10px;font-weight:800;letter-spacing:0.3px;background:${pillBg};color:${pillFg};">${pillLabel}</span>
                <span style="font-size:11px;color:${onPage ? '#0f766e' : '#64748b'};font-weight:600;">${onPage ? 'Found on page' : 'Open link'}</span>
              </div>
              <div style="font-weight:600;color:#132022;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escHtml(a.item_title)}">${escHtml(a.item_title || a.sku)}</div>
              <div style="font-size:11px;color:#5b6b6e;">SKU ${escHtml(a.sku)} &bull; <a href="${escHtml(a.listing_url)}" target="_blank" rel="noopener" style="color:#0f766e;text-decoration:none;font-weight:600;">Open &nearr;</a></div>
            </div>
            <button type="button" class="tv-pa-dismiss" data-action-id="${escHtml(a.id)}" title="Dismiss from queue" style="border:none;background:transparent;color:#64748b;cursor:pointer;font-size:16px;line-height:1;padding:2px 4px;">&times;</button>
          </div>
        `;
      })
      .join('');

    banner.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;padding:10px 12px;background:#0f766e;color:#ffffff;">
        <div>
          <div style="font-weight:700;font-size:13px;">ToneVault Pending FB Actions (${list.length})</div>
          <div style="font-size:11px;opacity:0.9;">1-click Delete (deleted SKUs) &amp; Mark Sold (sold-out SKUs)</div>
        </div>
        <button type="button" id="tv-pa-close" aria-label="Close ToneVault banner" style="border:none;background:transparent;color:#ffffff;cursor:pointer;font-size:18px;line-height:1;padding:2px 4px;">&times;</button>
      </div>
      <div style="padding:8px 12px;max-height:220px;overflow-y:auto;">
        ${rowsHtml}
      </div>
      <div id="tv-pa-status" style="display:none;padding:6px 12px;font-size:11.5px;background:#f8faf9;border-top:1px solid #e2e8f0;"></div>
      <div style="display:flex;gap:8px;padding:10px 12px;background:#f8faf9;border-top:1px solid #e2e8f0;">
        <button type="button" id="tv-pa-run-all" ${matchedCount ? '' : 'disabled'} style="flex:1;border:none;border-radius:9px;padding:8px 10px;font-weight:700;font-size:12.5px;cursor:${matchedCount ? 'pointer' : 'not-allowed'};background:${matchedCount ? '#0f766e' : '#94a3b8'};color:#ffffff;">
          ${matchedCount ? `Run ${matchedCount} Action${matchedCount === 1 ? '' : 's'} on Page` : 'No Matched Items on This Page'}
        </button>
      </div>
    `;

    document.body.appendChild(banner);

    banner.querySelector('#tv-pa-close')?.addEventListener('click', () => banner.remove());

    banner.querySelectorAll('.tv-pa-dismiss').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const aid = btn.dataset.actionId;
        btn.disabled = true;
        try {
          const res = await new Promise((resolve) =>
            chrome.runtime.sendMessage(
              { type: 'TONEVAULT_RESOLVE_PENDING_ACTION', action_id: aid, status: 'dismissed' },
              resolve
            )
          );
          const next = Array.isArray(res?.actions) ? res.actions : list.filter((x) => x.id !== aid);
          renderPendingActionsBanner(next, meta);
        } catch (_) {
          banner.querySelector(`.tv-pa-row[data-action-id="${CSS.escape(aid)}"]`)?.remove();
        }
      });
    });

    const runBtn = banner.querySelector('#tv-pa-run-all');
    const statusEl = banner.querySelector('#tv-pa-status');
    runBtn?.addEventListener('click', async () => {
      runBtn.disabled = true;
      runBtn.textContent = 'Running...';
      if (statusEl) {
        statusEl.style.display = 'block';
        statusEl.textContent = 'Executing pending Facebook Marketplace actions...';
      }
      let succeeded = 0;
      let failed = 0;
      const remaining = [];
      for (const act of list) {
        if (!findListingContainerByFbId(act.fb_item_id)) {
          remaining.push(act);
          continue;
        }
        const res = await runPendingFacebookAction(act);
        if (res.ok && res.completed) {
          succeeded += 1;
          try {
            await new Promise((resolve) =>
              chrome.runtime.sendMessage(
                { type: 'TONEVAULT_RESOLVE_PENDING_ACTION', action_id: act.id, status: 'completed' },
                resolve
              )
            );
          } catch (_) {}
        } else {
          failed += 1;
          remaining.push(act);
        }
        await sleep(220);
      }
      if (!remaining.length) {
        if (statusEl) {
          statusEl.style.color = '#0f766e';
          statusEl.textContent = `Done! Completed ${succeeded} action(s) and updated ToneVault.`;
        }
        setTimeout(() => banner.remove(), 2400);
      } else {
        renderPendingActionsBanner(remaining, meta);
        const st2 = document.getElementById('tv-pa-status');
        if (st2) {
          st2.style.display = 'block';
          st2.style.color = failed > 0 ? '#991b1b' : '#0f766e';
          st2.textContent = `Completed ${succeeded}, ${remaining.length} remaining${failed ? ` (${failed} needed manual click — use Open link)` : ''}.`;
        }
      }
    });
  }

  function initPendingBannerOnVisit() {
    if (!/\/marketplace\/(?:you|item)\//i.test(String(window.location.pathname || ''))) {
      return;
    }
    if (!chrome?.runtime?.sendMessage) return;
    try {
      chrome.runtime.sendMessage({ type: 'TONEVAULT_FETCH_PENDING_ACTIONS' }, (res) => {
        if (chrome.runtime.lastError) return;
        const actions = Array.isArray(res?.actions) ? res.actions : [];
        if (actions.length) {
          renderPendingActionsBanner(actions, res);
        }
      });
    } catch (_) {}
  }

  function scanFacebookCommunityMessages() {
    const path = String(window.location.pathname || '');
    const isMessenger = /\/messages\//i.test(path);
    const isGroup = /\/groups\//i.test(path);
    if (!isMessenger && !isGroup) {
      return { ok: false, messages: [], error: 'Open a Facebook Group post or Facebook Messenger thread to scan buyer messages.' };
    }
    const nodes = Array.from(
      document.querySelectorAll('[role="article"], [role="row"], [data-testid="message-container"]')
    ).filter(isVisible);
    const seen = new Set();
    const messages = [];
    const pageTitle = normalizeText(document.title || '');
    const pageUrl = String(window.location.href || '');

    for (const el of nodes) {
      const txt = normalizeText(el.innerText || el.textContent || '');
      if (!txt || txt.length < 4 || txt.length > 1500) continue;
      // Only capture messages that look relevant to a sale or offer ($ amount or buy/offer language)
      if (!/(\$\s*\d|\boffer\b|\btake\b|\bavailable\b|\binterested\b|\bship\b|\bpaypal\b|\bvenmo\b|\bzelle\b|\bprice\b|\bdibs\b)/i.test(txt)) {
        continue;
      }
      const authorEl = el.querySelector('a[role="link"] span, h3, strong');
      const sender = normalizeText(authorEl?.textContent || '') || 'Facebook User';
      const sig = `${sender.slice(0, 40)}::${txt.slice(0, 120)}`;
      if (seen.has(sig)) continue;
      seen.add(sig);
      let hash = 0;
      for (let i = 0; i < sig.length; i++) {
        hash = ((hash << 5) - hash + sig.charCodeAt(i)) | 0;
      }
      messages.push({
        platform: 'facebook_group',
        source_type: isMessenger ? 'dm' : 'group_comment',
        external_message_id: `fbext-${Math.abs(hash).toString(36)}`,
        sender_handle: sender,
        sender_name: sender,
        subject: pageTitle.slice(0, 160),
        body: txt.slice(0, 1000),
        thread_url: pageUrl,
      });
      if (messages.length >= 25) break;
    }
    return { ok: true, source: isMessenger ? 'messenger' : 'group', messages };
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
    if (msg?.type === 'TONEVAULT_FB_SCAN_COMMUNITY_MESSAGES') {
      try {
        const scanned = scanFacebookCommunityMessages();
        if (msg.push && scanned.ok && scanned.messages.length && chrome?.runtime?.sendMessage) {
          chrome.runtime.sendMessage(
            { type: 'TONEVAULT_INGEST_COMMUNITY_MESSAGES', messages: scanned.messages, origin: msg.origin },
            (ingestRes) => sendResponse({ ...scanned, ingest: ingestRes })
          );
          return true;
        }
        sendResponse(scanned);
      } catch (err) {
        sendResponse({ ok: false, error: err?.message || String(err), messages: [] });
      }
      return true;
    }
    if (msg?.type === 'TONEVAULT_FB_RUN_PENDING_ACTION' && msg.action) {
      runPendingFacebookAction(msg.action)
        .then((result) => sendResponse(result))
        .catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
      return true;
    }
    if (msg?.type === 'TONEVAULT_FB_INIT_PENDING_BANNER') {
      const actions = Array.isArray(msg.actions) ? msg.actions : [];
      renderPendingActionsBanner(actions, { source: 'explicit' });
      sendResponse({ ok: true, count: actions.length });
      return true;
    }
    return false;
  });

  // Option 1: Non-destructively show pending Delete / Mark-as-Sold banner on FB Marketplace visits (never auto-runs)
  setTimeout(initPendingBannerOnVisit, 900);
}
