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

  // =========================================================================
  // Pirate Ship (https://ship.pirateship.com/*) Single Label Auto-Fill & Sync
  // =========================================================================
  const US_STATE_NAMES = {
    AL: 'Alabama', AK: 'Alaska', AZ: 'Arizona', AR: 'Arkansas', CA: 'California',
    CO: 'Colorado', CT: 'Connecticut', DE: 'Delaware', DC: 'District of Columbia',
    FL: 'Florida', GA: 'Georgia', HI: 'Hawaii', ID: 'Idaho', IL: 'Illinois',
    IN: 'Indiana', IA: 'Iowa', KS: 'Kansas', KY: 'Kentucky', LA: 'Louisiana',
    ME: 'Maine', MD: 'Maryland', MA: 'Massachusetts', MI: 'Michigan', MN: 'Minnesota',
    MS: 'Mississippi', MO: 'Missouri', MT: 'Montana', NE: 'Nebraska', NV: 'Nevada',
    NH: 'New Hampshire', NJ: 'New Jersey', NM: 'New Mexico', NY: 'New York',
    NC: 'North Carolina', ND: 'North Dakota', OH: 'Ohio', OK: 'Oklahoma', OR: 'Oregon',
    PA: 'Pennsylvania', PR: 'Puerto Rico', RI: 'Rhode Island', SC: 'South Carolina',
    SD: 'South Dakota', TN: 'Tennessee', TX: 'Texas', UT: 'Utah', VT: 'Vermont',
    VA: 'Virginia', WA: 'Washington', WV: 'West Virginia', WI: 'Wisconsin', WY: 'Wyoming',
  };

  function isPirateShipHost() {
    return /^ship\.pirateship\.com$/i.test(String(window.location.hostname || ''));
  }

  function _isShipFromField(el) {
    if (!el) return false;
    const attrs = [
      el.getAttribute('name'),
      el.getAttribute('id'),
      el.getAttribute('aria-label'),
      el.getAttribute('placeholder'),
      el.getAttribute('autocomplete'),
    ]
      .filter(Boolean)
      .join(' ');
    if (/\b(ship[_-]?from|from[_-]?address|return[_-]?address|sender|origin)\b/i.test(attrs)) {
      return true;
    }
    let parent = el.parentElement;
    for (let depth = 0; depth < 6 && parent; depth += 1) {
      const pid = `${parent.id || ''} ${parent.className || ''} ${parent.getAttribute('data-testid') || ''}`;
      if (/\b(ship[_-]?from|return[_-]?address|sender)\b/i.test(pid)) return true;
      parent = parent.parentElement;
    }
    return false;
  }

  function _controlMatchMeta(el) {
    const parts = [
      el.getAttribute('name') || '',
      el.getAttribute('id') || '',
      el.getAttribute('aria-label') || '',
      el.getAttribute('placeholder') || '',
      el.getAttribute('autocomplete') || '',
      el.getAttribute('data-testid') || '',
    ];
    const id = el.getAttribute('id');
    if (id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(id)}"]`);
        if (lbl) parts.push(normalizeText(lbl.textContent));
      } catch (_) {}
    }
    const encLabel = el.closest('label');
    if (encLabel) parts.push(normalizeText(encLabel.textContent));
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      labelledBy.split(/\s+/).forEach((lid) => {
        const ref = document.getElementById(lid);
        if (ref) parts.push(normalizeText(ref.textContent));
      });
    }
    // Check immediate sibling/parent label text in common React form groups
    const group = el.closest('.form-group, .field, [class*="Field"], [class*="Input"], [class*="FormControl"], div');
    if (group) {
      const grpLbl = group.querySelector('label, [class*="Label"]');
      if (grpLbl && grpLbl.textContent && grpLbl.textContent.length < 60) {
        parts.push(normalizeText(grpLbl.textContent));
      }
    }
    return parts.filter(Boolean).join(' | ');
  }

  function findPirateShipControl(regex, opts = {}) {
    const { includeSelect = false, includeTextarea = false, excludeShipFrom = true, excludeRegex = null } = opts;
    const parts = ['input:not([type="hidden"]):not([type="file"]):not([type="checkbox"]):not([type="radio"]):not([type="submit"]):not([type="button"])'];
    if (includeSelect) parts.push('select');
    if (includeTextarea) parts.push('textarea');
    const controls = Array.from(document.querySelectorAll(parts.join(', '))).filter((el) => {
      if (!isVisible(el) || el.disabled || el.readOnly) return false;
      if (excludeShipFrom && _isShipFromField(el)) return false;
      return true;
    });
    for (const el of controls) {
      const meta = _controlMatchMeta(el);
      if (excludeRegex && excludeRegex.test(meta)) continue;
      if (regex.test(meta)) return el;
    }
    return null;
  }

  function setNativeSelectOption(selectEl, targetValues) {
    if (!selectEl || selectEl.tagName !== 'SELECT') return false;
    const targets = (Array.isArray(targetValues) ? targetValues : [targetValues])
      .map((t) => normalizeText(t).toLowerCase())
      .filter(Boolean);
    if (!targets.length) return false;
    const opts = Array.from(selectEl.options || []);
    let matched = opts.find((o) => targets.includes(normalizeText(o.value).toLowerCase()) || targets.includes(normalizeText(o.textContent).toLowerCase()));
    if (!matched) {
      matched = opts.find((o) => {
        const valLow = normalizeText(o.value).toLowerCase();
        const txtLow = normalizeText(o.textContent).toLowerCase();
        return targets.some((t) => (t.length >= 3 && (txtLow.includes(t) || valLow.includes(t))));
      });
    }
    if (!matched) return false;
    const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value')?.set;
    if (nativeSetter) nativeSetter.call(selectEl, matched.value);
    else selectEl.value = matched.value;
    selectEl.dispatchEvent(new Event('input', { bubbles: true }));
    selectEl.dispatchEvent(new Event('change', { bubbles: true }));
    selectEl.dispatchEvent(new Event('blur', { bubbles: true }));
    return true;
  }

  function splitLbsAndOz(payload) {
    if (Number.isFinite(Number(payload.weight_whole_lbs)) && Number.isFinite(Number(payload.weight_oz))) {
      return {
        lbs: Math.max(0, Math.floor(Number(payload.weight_whole_lbs))),
        oz: Math.max(0, Math.min(15, Math.round(Number(payload.weight_oz)))),
      };
    }
    const rawW = Number(payload.weight_lbs);
    if (!Number.isFinite(rawW) || rawW <= 0) return { lbs: null, oz: null };
    let lbs = Math.floor(rawW);
    let oz = Math.ceil((rawW - lbs) * 16 - 1e-9);
    if (oz >= 16) {
      lbs += 1;
      oz = 0;
    }
    return { lbs, oz: Math.max(0, oz) };
  }

  async function applyPirateShipAutofill(payload) {
    if (!payload || typeof payload !== 'object') {
      return { ok: false, error: 'Missing Pirate Ship shipment payload.' };
    }

    const filled = [];
    const manualNeeded = [];

    // If user is on the Pirate Ship dashboard (/ship) and "Create a Single Label" button is visible without form inputs, open it first
    const hasFormInputs = Boolean(
      findPirateShipControl(/\b(length|pounds?|lbs|zip|postal|address)\b/i)
    );
    if (!hasFormInputs) {
      const singleBtn = Array.from(document.querySelectorAll('a, button')).find(
        (el) => isVisible(el) && /create\s+a?\s*single\s+label/i.test(normalizeText(el.textContent))
      );
      if (singleBtn) {
        singleBtn.click();
        await sleep(650);
      }
    }

    // 1. Ship-To Address fields
    const emailVal = String(payload.buyer_email || '').trim();
    if (emailVal) {
      const emailEl = findPirateShipControl(/\bemail\b/i);
      if (emailEl) {
        setReactControlValue(emailEl, emailVal);
        filled.push('Email');
      }
    }

    const nameVal = String(payload.buyer_name || '').trim();
    if (nameVal) {
      const nameEl = findPirateShipControl(/\b(full[\s_-]?name|recipient[\s_-]?name|to[\s_-]?name|name)\b/i, {
        excludeRegex: /\b(company|package|nick|save|label|from|return)\b/i,
      });
      if (nameEl) {
        setReactControlValue(nameEl, nameVal);
        filled.push('Name');
      } else {
        manualNeeded.push(`Name (${nameVal})`);
      }
    }

    const streetVal = String(payload.ship_street || '').trim();
    if (streetVal) {
      const addrEl = findPirateShipControl(/\b(street|address[\s_-]?line[\s_-]?1|address1|address)\b/i, {
        excludeRegex: /\b(address[\s_-]?line[\s_-]?2|address2|apt|suite|unit|paste|email|from|return)\b/i,
      });
      if (addrEl) {
        setReactControlValue(addrEl, streetVal);
        filled.push('Address');
      } else {
        manualNeeded.push(`Address (${streetVal})`);
      }
    }

    const cityVal = String(payload.ship_city || '').trim();
    if (cityVal) {
      const cityEl = findPirateShipControl(/\b(city|address-level2)\b/i);
      if (cityEl) {
        setReactControlValue(cityEl, cityVal);
        filled.push('City');
      } else {
        manualNeeded.push(`City (${cityVal})`);
      }
    }

    const stateRaw = String(payload.ship_state || '').trim();
    if (stateRaw) {
      const stateCode = stateRaw.toUpperCase();
      const stateFull = US_STATE_NAMES[stateCode] || stateRaw;
      const stateEl = findPirateShipControl(/\b(state|province|region|address-level1)\b/i, {
        includeSelect: true,
      });
      if (stateEl) {
        if (stateEl.tagName === 'SELECT') {
          if (setNativeSelectOption(stateEl, [stateCode, stateFull])) {
            filled.push('State');
          } else {
            manualNeeded.push(`State (${stateCode})`);
          }
        } else {
          setReactControlValue(stateEl, stateCode);
          filled.push('State');
        }
      } else {
        manualNeeded.push(`State (${stateCode})`);
      }
    }

    const zipVal = String(payload.ship_zip || '').trim();
    if (zipVal) {
      const zipEl = findPirateShipControl(/\b(zip|postal[\s_-]?code|postal)\b/i);
      if (zipEl) {
        setReactControlValue(zipEl, zipVal);
        filled.push('ZIP');
      } else {
        manualNeeded.push(`ZIP (${zipVal})`);
      }
    }

    // Fallback: If Pirate Ship's "Paste Address" textarea is open and individual fields weren't found
    if (payload.address_block && !filled.includes('Address') && !filled.includes('Name')) {
      const pasteArea = findPirateShipControl(/paste\s*address/i, { includeTextarea: true });
      if (pasteArea) {
        setReactControlValue(pasteArea, payload.address_block);
        filled.push('Paste Address');
      }
    }

    // 2. Package Type -> Box or Rigid Packaging
    const pkgSelect = findPirateShipControl(/\b(type\s+of\s+packaging|package\s*type|packaging)\b/i, {
      includeSelect: true,
      excludeShipFrom: false,
    });
    if (pkgSelect && pkgSelect.tagName === 'SELECT') {
      if (setNativeSelectOption(pkgSelect, ['Box or Rigid Packaging', 'Box', 'box', 'parcel'])) {
        filled.push('Package Type (Box)');
        await sleep(150);
      }
    }

    // 3. Exact Boxed Dimensions (Length, Width, Height) — NEVER auto-padded
    const dimFields = [
      { key: 'length_in', label: 'Length', regex: /\b(length|dim[_-]?l)\b/i },
      { key: 'width_in', label: 'Width', regex: /\b(width|dim[_-]?w)\b/i },
      { key: 'height_in', label: 'Height', regex: /\b(height|dim[_-]?h)\b/i },
    ];
    for (const df of dimFields) {
      const num = Number(payload[df.key]);
      if (!Number.isFinite(num) || num <= 0) continue;
      const el = findPirateShipControl(df.regex, { excludeShipFrom: false });
      if (el) {
        setReactControlValue(el, String(num));
        filled.push(`${df.label} (${num}")`);
      } else {
        manualNeeded.push(`${df.label} (${num}")`);
      }
    }

    // 4. Exact Boxed Weight (Pounds & Ounces)
    const { lbs, oz } = splitLbsAndOz(payload);
    if (lbs !== null) {
      const lbsEl = findPirateShipControl(/\b(pounds?|lbs?|weight[_-]?lbs?)\b/i, {
        excludeShipFrom: false,
        excludeRegex: /\b(ounces?|oz)\b/i,
      });
      if (lbsEl) {
        setReactControlValue(lbsEl, String(lbs));
        filled.push(`Pounds (${lbs})`);
      } else {
        manualNeeded.push(`Pounds (${lbs})`);
      }
    }
    if (oz !== null) {
      const ozEl = findPirateShipControl(/\b(ounces?|oz|weight[_-]?oz)\b/i, {
        excludeShipFrom: false,
      });
      if (ozEl) {
        setReactControlValue(ozEl, String(oz));
        filled.push(`Ounces (${oz})`);
      } else if (oz > 0) {
        manualNeeded.push(`Ounces (${oz})`);
      }
    }

    try {
      chrome.storage?.local?.set({ last_pirateship_payload: payload });
    } catch (_) {}

    return {
      ok: filled.length > 0,
      filled,
      manualNeeded,
      order_id: payload.order_id || '',
    };
  }

  function scanPirateShipTracking() {
    // 1. Check carrier tracking links first (most reliable)
    const links = Array.from(document.querySelectorAll('a[href]')).filter(isVisible);
    for (const a of links) {
      const href = String(a.getAttribute('href') || '');
      const text = normalizeText(a.textContent || '');
      const upsMatch = href.match(/\b(1Z[A-Z0-9]{16})\b/i) || text.match(/\b(1Z[A-Z0-9]{16})\b/i);
      if (upsMatch) {
        return { ok: true, carrier: 'UPS', tracking_number: upsMatch[1].toUpperCase() };
      }
      if (/tools\.usps\.com|usps\.com\/go\/Track/i.test(href)) {
        const uspsMatch = href.match(/\b(9[2-5]\d{18,22})\b/) || text.replace(/\s+/g, '').match(/\b(9[2-5]\d{18,22})\b/);
        if (uspsMatch) {
          return { ok: true, carrier: 'USPS', tracking_number: uspsMatch[1] };
        }
      }
    }

    // 2. Scan visible tracking elements or body text
    const trackingNodes = Array.from(
      document.querySelectorAll('[data-testid*="tracking"], [class*="tracking" i], [class*="Tracking"], code, strong')
    ).filter(isVisible);
    for (const node of trackingNodes) {
      const txt = normalizeText(node.textContent || '').replace(/\s+/g, '');
      const ups = txt.match(/\b(1Z[A-Z0-9]{16})\b/i);
      if (ups) return { ok: true, carrier: 'UPS', tracking_number: ups[1].toUpperCase() };
      const usps = txt.match(/\b(9[2-5]\d{18,22})\b/);
      if (usps) return { ok: true, carrier: 'USPS', tracking_number: usps[1] };
    }

    const bodyTxt = normalizeText(document.body?.innerText || '');
    const bodyUps = bodyTxt.match(/\b(1Z[A-Z0-9]{16})\b/i);
    if (bodyUps) return { ok: true, carrier: 'UPS', tracking_number: bodyUps[1].toUpperCase() };
    const bodyUsps = bodyTxt.replace(/(\d)\s+(\d)/g, '$1$2').match(/\b(9[2-5]\d{18,22})\b/);
    if (bodyUsps) return { ok: true, carrier: 'USPS', tracking_number: bodyUsps[1] };

    return { ok: false, carrier: '', tracking_number: '' };
  }

  function renderPirateShipFloatingBar(cachedPayload) {
    if (!isPirateShipHost()) return;
    if (document.getElementById('tonevault-pirateship-bar')) return;

    const bar = document.createElement('div');
    bar.id = 'tonevault-pirateship-bar';
    bar.setAttribute('role', 'region');
    bar.setAttribute('aria-label', 'SellEverything Pirate Ship Auto-Fill');
    bar.style.cssText = [
      'position:fixed',
      'bottom:18px',
      'right:18px',
      'z-index:2147483640',
      'width:340px',
      'max-width:calc(100vw - 32px)',
      'background:#121212',
      'color:#ededed',
      'border:1px solid #2e2e2e',
      'border-radius:12px',
      'box-shadow:0 12px 32px rgba(0, 0, 0, 0.45)',
      'font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif',
      'font-size:12.5px',
      'overflow:hidden',
    ].join(';');

    const titleText = cachedPayload?.order_number
      ? `${cachedPayload.order_number} · ${cachedPayload.item_title || cachedPayload.sku || 'Order'}`
      : cachedPayload?.item_title || 'Ready to read SellEverything clipboard';

    bar.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;padding:9px 12px;background:#1c1c1c;border-bottom:1px solid #2e2e2e;">
        <div>
          <div style="font-weight:700;font-size:12.5px;color:#3ecf8e;">SellEverything &rarr; Pirate Ship</div>
          <div id="tv-ps-sub" style="font-size:11px;color:#a0a0a0;max-width:255px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escHtml(titleText)}</div>
        </div>
        <button type="button" id="tv-ps-close" aria-label="Close SellEverything Pirate Ship bar" style="border:none;background:transparent;color:#a0a0a0;cursor:pointer;font-size:18px;line-height:1;padding:2px 4px;">&times;</button>
      </div>
      <div style="padding:10px 12px;display:flex;flex-direction:column;gap:8px;">
        <div style="display:flex;gap:8px;">
          <button type="button" id="tv-ps-autofill" style="flex:1;border:none;border-radius:8px;padding:8px 10px;font-weight:700;font-size:12px;cursor:pointer;background:#3ecf8e;color:#081c13;">
            Auto-Fill Single Label
          </button>
          <button type="button" id="tv-ps-sync-trk" style="border:1px solid #383838;border-radius:8px;padding:8px 10px;font-weight:600;font-size:11.5px;cursor:pointer;background:#222222;color:#ededed;" title="Detect purchased tracking number on this page and push to SellEverything">
            Sync Tracking
          </button>
        </div>
        <div id="tv-ps-status" style="display:none;font-size:11.5px;line-height:1.4;padding:6px 8px;border-radius:6px;background:#1b1b1b;border:1px solid #2e2e2e;color:#d4d4d4;"></div>
      </div>
    `;

    document.body.appendChild(bar);
    bar.querySelector('#tv-ps-close')?.addEventListener('click', () => bar.remove());

    const statusEl = bar.querySelector('#tv-ps-status');
    const subEl = bar.querySelector('#tv-ps-sub');
    const setBarStatus = (text, color = '#d4d4d4') => {
      if (!statusEl) return;
      statusEl.style.display = 'block';
      statusEl.style.color = color;
      statusEl.textContent = text;
    };

    const loadPayload = async () => {
      try {
        const clip = await navigator.clipboard.readText();
        if (clip && clip.trim().startsWith('{')) {
          const parsed = JSON.parse(clip.trim());
          if (parsed && parsed.__tonevault_pirateship === 1) {
            return parsed;
          }
        }
      } catch (_) {}
      try {
        const stored = await chrome.storage.local.get(['last_pirateship_payload']);
        if (stored?.last_pirateship_payload?.__tonevault_pirateship === 1) {
          return stored.last_pirateship_payload;
        }
      } catch (_) {}
      return cachedPayload || null;
    };

    bar.querySelector('#tv-ps-autofill')?.addEventListener('click', async () => {
      const payload = await loadPayload();
      if (!payload) {
        setBarStatus('Click "Buy Label on Pirate Ship" inside SellEverything first so shipment details are copied.', '#f59e0b');
        return;
      }
      if (subEl) {
        subEl.textContent = payload.order_number
          ? `${payload.order_number} · ${payload.item_title || payload.sku}`
          : payload.item_title || 'Loaded shipment';
      }
      const res = await applyPirateShipAutofill(payload);
      if (res.ok) {
        const note = res.manualNeeded?.length ? ` | Check: ${res.manualNeeded.join(', ')}` : '';
        setBarStatus(`Filled: ${res.filled.join(', ')}.${note} Review & click Get Rates.`, '#3ecf8e');
      } else {
        setBarStatus(res.error || 'Open "Create a Single Label" first, then click Auto-Fill again.', '#f59e0b');
      }
    });

    bar.querySelector('#tv-ps-sync-trk')?.addEventListener('click', async () => {
      const payload = await loadPayload();
      if (!payload?.order_id) {
        setBarStatus('No SellEverything Order ID loaded. Start from an Order card\'s "Buy Label on Pirate Ship" button to sync tracking back.', '#f59e0b');
        return;
      }
      const scanned = scanPirateShipTracking();
      if (!scanned.ok || !scanned.tracking_number) {
        setBarStatus('No USPS/UPS tracking number detected on this page yet. Buy the label first, then click Sync Tracking.', '#f59e0b');
        return;
      }
      setBarStatus(`Pushing ${scanned.carrier} ${scanned.tracking_number} to SellEverything...`, '#a0a0a0');
      chrome.runtime.sendMessage(
        {
          type: 'TONEVAULT_MARK_ORDER_SHIPPED',
          order_id: payload.order_id,
          carrier: scanned.carrier,
          tracking_number: scanned.tracking_number,
          push_to_marketplace: true,
          origin: payload.tonevault_origin || '',
        },
        (resp) => {
          if (chrome.runtime.lastError) {
            setBarStatus(`Extension error: ${chrome.runtime.lastError.message}`, '#f87171');
            return;
          }
          if (resp?.ok) {
            const remoteNote = resp.remote_push?.pushed
              ? ` & pushed live to ${payload.marketplace_name || 'marketplace'}!`
              : ' (saved in SellEverything).';
            setBarStatus(`Marked ${payload.order_number || payload.order_id} Shipped (${scanned.carrier} ${scanned.tracking_number})${remoteNote}`, '#3ecf8e');
          } else {
            setBarStatus(resp?.error || 'Could not sync tracking to SellEverything.', '#f87171');
          }
        }
      );
    });
  }

  function initPirateShipBarOnVisit() {
    if (!isPirateShipHost()) return;
    try {
      chrome.storage?.local?.get(['last_pirateship_payload'], (res) => {
        renderPirateShipFloatingBar(res?.last_pirateship_payload || null);
      });
    } catch (_) {
      renderPirateShipFloatingBar(null);
    }
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type === 'TONEVAULT_FB_AUTOFILL' && msg.payload) {
      applyAutofill(msg.payload)
        .then((result) => sendResponse(result))
        .catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
      return true;
    }
    if (msg?.type === 'TONEVAULT_PIRATESHIP_AUTOFILL' && msg.payload) {
      applyPirateShipAutofill(msg.payload)
        .then((result) => sendResponse(result))
        .catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
      return true;
    }
    if (msg?.type === 'TONEVAULT_PIRATESHIP_SCAN_TRACKING') {
      try {
        sendResponse(scanPirateShipTracking());
      } catch (err) {
        sendResponse({ ok: false, error: err?.message || String(err), carrier: '', tracking_number: '' });
      }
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
  // Pirate Ship Single Label floating auto-fill & tracking sync bar (never auto-buys)
  setTimeout(initPirateShipBarOnVisit, 700);
}
