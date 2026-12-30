"""Main web server, REST API, and background Paxos TTL sweeper & attribute poller."""

from __future__ import annotations

import difflib
import hashlib
import html
import io
import ipaddress
import json
import mimetypes
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

from auth import (
    AdminRequiredError,
    AuthRequiredError,
    DEFAULT_USER_ID,
    InviteOnlyAccessError,
    add_invited_email,
    authenticate_request,
    create_user_api_token,
    get_active_user_id,
    get_public_auth_config,
    is_supabase_auth_enabled,
    list_invited_emails,
    list_registered_users,
    list_user_api_tokens,
    remove_invited_email,
    revoke_user_api_token,
    update_registered_user,
    user_scope,
)
from community_bst import (
    accept_community_offer,
    add_custom_community_group,
    build_community_post_draft,
    build_community_state,
    create_or_publish_community_post,
    decline_community_offer,
    delete_community_group,
    discover_communities_for_category,
    ingest_community_message,
    list_community_groups_for_item,
    poll_reddit_bst_messages,
    trigger_category_discovery_async,
    update_community_group,
)
from db import (
    get_app_settings,
    get_connection,
    get_decrypted_easypost_api_key,
    init_db,
    list_active_tenant_user_ids,
    log_sync_event,
    row_to_dict,
    update_app_settings,
)
from inventory_ops import (
    bulk_update_items,
    commit_marketplace_import,
    create_folder,
    delete_folder,
    delete_inventory,
    export_marketplace_listings,
    export_sweetwater_gx_csv,
    get_export_channel_capabilities,
    list_fb_pending_actions,
    list_folders,
    move_items_to_folder,
    preview_marketplace_import,
    resolve_fb_pending_action,
    resolve_fb_pending_actions_batch,
    update_folder,
)
from live_sync import (
    activate_ebay_draft,
    activate_etsy_draft,
    bulk_activate_ebay_drafts,
    bulk_activate_etsy_drafts,
    bulk_publish_items_to_marketplace,
    is_demo_item,
    list_etsy_shipping_profiles,
    poll_live_marketplace_orders,
    publish_item_to_marketplace,
    push_live_shipment_tracking,
    sync_etsy_shipping_and_policies,
    sync_item_live_channels,
)
from marketplace_auth import (
    MarketplaceAuthError,
    _get_ssl_context,
    build_oauth_authorize_url,
    clear_marketplace_credentials,
    exchange_oauth_code,
    get_auth_status_for_marketplace,
    refresh_expiring_oauth_tokens,
    save_and_verify_credentials,
)
from marketplaces import (
    build_marketplace_listing_url,
    calculate_marketplace_fees,
    get_marketplace_fee_disclosure,
    get_user_marketplace,
    get_user_marketplaces,
    poll_marketplaces_for_attribute_changes,
    simulate_external_marketplace_edit,
    sync_item_across_enabled_marketplaces,
    toggle_marketplace,
    update_item_attributes,
)
from materials import generate_order_materials, render_printable_html, try_send_smtp_email
from offers_engine import (
    dispatch_offer_or_price_drop,
    evaluate_gross_sales_recommendations,
    refresh_ebay_eligible_offers,
    update_listing_engagement,
)
from paxos_consensus import (
    CART_GRACE_PERIOD_SECONDS,
    InsufficientInventoryError,
    ReservationStateError,
    commit_sale_consensus,
    expire_stale_cart_reservations,
    fast_forward_reservation,
    get_paxos_status,
    reserve_cart_item,
    release_cart_reservation,
)
from pricing import (
    CircularPricingError,
    apply_global_channel_pricing_rule,
    resolve_all_marketplace_prices,
    update_marketplace_pricing_rule,
)
from shipping_optimizer import (
    build_carrier_tracking_url,
    compare_shipping_options,
    compute_boxed_dimensions,
    get_item_shipping_policy_warnings,
    resolve_item_boxed_dimensions,
)
from spellcheck_engine import (
    add_user_dictionary_word,
    list_user_dictionary_words,
    remove_user_dictionary_word,
    spellcheck_listing_fields,
)


STATIC_DIR = Path(__file__).resolve().parent / "static"
FB_AUTOFILL_EXT_DIR = Path(__file__).resolve().parent / "chrome_extension" / "fb_marketplace_autofill"
_MAX_PHOTO_BYTES = 15 * 1024 * 1024
_ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
_ALLOWED_FB_PERSONAL_HOSTS = {
    "facebook.com",
    "www.facebook.com",
    "m.facebook.com",
    "fb.com",
    "www.fb.com",
}


def _validate_safe_remote_image_url(url: str) -> str:
    """Validate an outbound photo URL is HTTPS and resolves exclusively to public global IPs."""
    raw = str(url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"Unsupported or unsafe photo URL scheme/host: {raw[:80]}")
    host = parsed.hostname.strip().lower()
    if host in ("localhost", "127.0.0.1", "::1", "metadata.google.internal") or host.endswith(".local"):
        raise ValueError(f"Blocked non-public photo host: {host}")

    port = parsed.port or 443
    try:
        addr_infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve photo host {host}: {exc}") from exc
    if not addr_infos:
        raise ValueError(f"No IP addresses resolved for photo host {host}")
    for info in addr_infos:
        ip_str = info[4][0]
        ip_obj = ipaddress.ip_address(ip_str)
        if not ip_obj.is_global or ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_reserved:
            raise ValueError(f"Blocked non-global IP {ip_str} for photo host {host}")
    return raw


class _SafeImageRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Ensure every redirect hop when downloading item photos passes SSRF validation."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_safe_remote_image_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download_safe_remote_image(url: str) -> Tuple[bytes, str]:
    """Download a single HTTPS remote image with strict TLS and SSRF protection."""
    safe_url = _validate_safe_remote_image_url(url)
    opener = urllib.request.build_opener(
        _SafeImageRedirectHandler(),
        urllib.request.HTTPSHandler(context=_get_ssl_context()),
    )
    req = urllib.request.Request(
        safe_url,
        headers={
            "User-Agent": "ToneVault-Crosslist/1.0",
            "Accept": "image/*,*/*;q=0.8",
        },
        method="GET",
    )
    with opener.open(req, timeout=10) as resp:
        ctype = str(resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        data = resp.read(_MAX_PHOTO_BYTES + 1)
    if not data:
        raise ValueError("Empty image response.")
    if len(data) > _MAX_PHOTO_BYTES:
        raise ValueError("Photo exceeds 15 MB download limit.")
    ext = ""
    if ctype.startswith("image/"):
        ext_map = {
            "image/jpeg": ".jpg",
            "image/jpg": ".jpg",
            "image/png": ".png",
            "image/webp": ".webp",
            "image/gif": ".gif",
        }
        ext = ext_map.get(ctype, "")
    if not ext:
        url_ext = Path(urlparse(safe_url).path).suffix.lower()
        if url_ext in _ALLOWED_IMAGE_EXTS:
            ext = ".jpg" if url_ext == ".jpeg" else url_ext
        elif ctype.startswith("image/"):
            ext = ".jpg"
        else:
            raise ValueError(f"URL did not return an image (Content-Type: {ctype or 'unknown'}).")
    return data, ext


def build_item_photos_zip(
    item_id: str,
    db_path: Optional[Path] = None,
    fetcher: Optional[Callable[[str], Tuple[bytes, str]]] = None,
) -> Dict[str, Any]:
    """Bundle up to 10 item photos into a ZIP archive ready to drag-and-drop into Facebook Marketplace."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT id, sku, title, image_urls_json FROM items WHERE id = ? AND user_id = ?",
        (item_id, uid),
    ).fetchone()
    if not row:
        raise KeyError(f"Item {item_id} not found.")
    item = row_to_dict(row)
    raw_urls = json.loads(item.get("image_urls_json") or "[]")
    urls = [str(u).strip() for u in raw_urls if str(u).strip()][:10]
    if not urls:
        raise ValueError("This SKU has no photo URLs saved yet.")

    safe_sku = re.sub(r"[^A-Za-z0-9._-]+", "_", str(item["sku"] or item["id"])).strip("_") or "item"
    fetch_fn = fetcher or _download_safe_remote_image
    buf = io.BytesIO()
    count = 0
    failed = 0
    errors = []
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_STORED) as zf:
        for idx, url in enumerate(urls, start=1):
            try:
                img_bytes, ext = fetch_fn(url)
                if not img_bytes:
                    raise ValueError("Empty image")
                clean_ext = ext if ext in _ALLOWED_IMAGE_EXTS else ".jpg"
                zf.writestr(f"{idx:02d}_{safe_sku}{clean_ext}", img_bytes)
                count += 1
            except Exception as exc:
                failed += 1
                errors.append(f"Photo #{idx}: {exc}")

    if count == 0:
        detail = "; ".join(errors[:3]) if errors else "No photos reachable"
        raise RuntimeError(f"Could not download item photos for {item['sku']}: {detail}")

    return {
        "zip_bytes": buf.getvalue(),
        "filename": f"{safe_sku}-fb-photos.zip",
        "photo_count": count,
        "failed_count": failed,
    }


def build_fb_autofill_extension_zip() -> bytes:
    """Package the local unpacked SellAnything Chrome extension as a ZIP."""
    allowed_files = ["manifest.json", "background.js", "content.js", "popup.html", "popup.css", "popup.js", "README.md"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in allowed_files:
            fpath = FB_AUTOFILL_EXT_DIR / name
            if not fpath.is_file():
                raise FileNotFoundError(f"Missing Chrome extension asset: {name}")
            zf.write(fpath, arcname=f"sellanything-extension/{name}")
    return buf.getvalue()


def _canonicalize_fb_personal_url(listing_url: str) -> Tuple[str, str]:
    """Validate and canonicalize a personal Facebook Marketplace listing URL into (fb_item_id, canonical_url)."""
    raw_url = str(listing_url or "").strip()
    parsed = urlparse(raw_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in _ALLOWED_FB_PERSONAL_HOSTS:
        raise ValueError(
            "Please paste a valid https://www.facebook.com/marketplace/item/<id>/ URL."
        )
    m = re.search(r"/marketplace/item/([A-Za-z0-9_-]{4,64})", parsed.path or "")
    if not m:
        raise ValueError(
            "URL must point to a Facebook Marketplace listing (e.g. https://www.facebook.com/marketplace/item/1234567890/)."
        )
    fb_item_id = m.group(1)
    canonical_url = f"https://www.facebook.com/marketplace/item/{fb_item_id}/"
    return fb_item_id, canonical_url


def mark_facebook_personal_listing(
    item_id: str,
    listing_url: str = "",
    clear: bool = False,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Save or clear a user-pasted live Facebook Marketplace (Personal) listing URL for an item."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not row:
        raise KeyError(f"Item {item_id} not found.")
    item = row_to_dict(row)
    now = time.time()

    if clear:
        conn.execute(
            """
            UPDATE item_marketplace_listings
            SET external_listing_id = '', listing_url = '', status = 'not_listed', synced_quantity = 0, last_synced_at = ?
            WHERE item_id = ? AND marketplace_id = 'facebook_personal'
            """,
            (now, item_id),
        )
        conn.commit()
        log_sync_event(
            "facebook_personal_unlinked",
            f"Cleared Facebook Marketplace (Personal) live URL for {item['sku']}",
            item_id=item_id,
            marketplace_id="facebook_personal",
            db_path=db_path,
        )
        return {"ok": True, "cleared": True, "item_id": item_id, "sku": item["sku"]}

    if is_demo_item(item_id, db_path=db_path):
        raise ValueError("Demo items ([TEST/DEMO]) cannot be marked live on Facebook Marketplace (Personal).")

    fb_item_id, canonical_url = _canonicalize_fb_personal_url(listing_url)

    from category_matcher import match_channel_category

    cat = match_channel_category(
        "facebook_personal",
        item.get("category", ""),
        title=item.get("title", ""),
        brand=item.get("brand", ""),
        model=item.get("model", ""),
    )
    avail = max(0, int(item["total_quantity"]) - int(item["reserved_quantity"]) - int(item["sold_quantity"]))
    resolved_prices = resolve_all_marketplace_prices(item_id, db_path=db_path)
    resolved_price = float(resolved_prices.get("facebook_personal", item["base_price"]))

    existing = conn.execute(
        "SELECT id FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'facebook_personal'",
        (item_id,),
    ).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE item_marketplace_listings
            SET status = 'active',
                external_listing_id = ?,
                listing_url = ?,
                resolved_price = ?,
                synced_quantity = ?,
                matched_category_id = ?,
                matched_category_name = ?,
                matched_category_confidence = ?,
                last_synced_at = ?
            WHERE item_id = ? AND marketplace_id = 'facebook_personal'
            """,
            (
                fb_item_id,
                canonical_url,
                resolved_price,
                avail,
                cat["category_id"],
                cat["category_name"],
                cat["confidence"],
                now,
                item_id,
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO item_marketplace_listings
                (id, item_id, marketplace_id, status, pricing_mode, resolved_price, synced_quantity, external_listing_id,
                 listing_url, matched_category_id, matched_category_name, matched_category_confidence, last_synced_at)
            VALUES (?, ?, 'facebook_personal', 'active', 'match_base', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"lst-{uuid.uuid4().hex[:12]}",
                item_id,
                resolved_price,
                avail,
                fb_item_id,
                canonical_url,
                cat["category_id"],
                cat["category_name"],
                cat["confidence"],
                now,
            ),
        )
    conn.commit()
    log_sync_event(
        "facebook_personal_marked_live",
        f"Linked live Facebook Marketplace (Personal) listing {fb_item_id} for {item['sku']}",
        item_id=item_id,
        marketplace_id="facebook_personal",
        details={"external_listing_id": fb_item_id, "listing_url": canonical_url},
        db_path=db_path,
    )
    return {
        "ok": True,
        "item_id": item_id,
        "sku": item["sku"],
        "external_listing_id": fb_item_id,
        "listing_url": canonical_url,
    }


_FB_MATCH_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "this", "that", "very", "good", "mint",
        "excellent", "used", "new", "condition", "vintage", "pro", "free", "shipping",
        "local", "pickup", "only", "sale", "item", "listing", "marketplace",
    }
)


def _normalize_fb_match_text(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


def _fb_match_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in _normalize_fb_match_text(text).split()
        if len(tok) >= 2 and tok not in _FB_MATCH_STOPWORDS
    }


def _score_fb_listing_match(scanned_title: str, scanned_price: Optional[float], item: Dict[str, Any]) -> float:
    """Compute a 0.0-1.0 similarity score between a scraped FB Marketplace listing and a ToneVault item."""
    fb_norm = _normalize_fb_match_text(scanned_title)
    if not fb_norm:
        return 0.0
    item_title = str(item.get("title") or "")
    item_norm = _normalize_fb_match_text(item_title)
    if not item_norm:
        return 0.0
    if fb_norm == item_norm:
        return 1.0

    # Sequence ratio (handles truncation at FB's 99-char title limit cleanly)
    prefix_cmp = item_norm[: max(len(fb_norm), 24)]
    seq_ratio = max(
        difflib.SequenceMatcher(None, fb_norm, item_norm).ratio(),
        difflib.SequenceMatcher(None, fb_norm, prefix_cmp).ratio(),
    )

    fb_tokens = _fb_match_tokens(fb_norm)
    item_tokens = _fb_match_tokens(f"{item_title} {item.get('brand', '')} {item.get('model', '')}")
    if not fb_tokens or not item_tokens:
        return round(seq_ratio * 0.7, 4)

    overlap = fb_tokens & item_tokens
    if not overlap:
        return 0.0

    # Symmetric containment + Jaccard
    recall_fb = len(overlap) / len(fb_tokens)
    recall_item = len(overlap) / len(item_tokens)
    jaccard = len(overlap) / len(fb_tokens | item_tokens)
    token_score = 0.45 * recall_fb + 0.30 * recall_item + 0.25 * jaccard

    # Brand & model exact match bonus
    brand_norm = _normalize_fb_match_text(str(item.get("brand") or ""))
    model_norm = _normalize_fb_match_text(str(item.get("model") or ""))
    bonus = 0.0
    if brand_norm and brand_norm in fb_norm:
        bonus += 0.08
    if model_norm and len(model_norm) >= 2 and model_norm in fb_norm:
        bonus += 0.14

    # Price proximity bonus (never sufficient alone without title overlap)
    if scanned_price is not None and scanned_price > 0:
        base_price = float(item.get("base_price") or 0.0)
        if base_price > 0:
            diff_pct = abs(scanned_price - base_price) / max(base_price, 1.0)
            if diff_pct <= 0.15:
                bonus += 0.06
            elif diff_pct > 0.75:
                bonus -= 0.08

    score = max(0.0, min(0.99, 0.55 * token_score + 0.45 * seq_ratio + bonus))
    return round(score, 4)


def bulk_sync_facebook_personal_listings(
    listings: List[Dict[str, Any]],
    dry_run: bool = False,
    include_inactive: bool = False,
    min_confidence: float = 0.45,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Match and link scraped personal Facebook Marketplace listings to non-demo ToneVault items.

    Supports both `dry_run=True` preview mode and live commit mode. Enforces HTTPS FB URL validation,
    strict `is_demo` gating, and 1-to-1 highest-confidence assignment so non-gear personal listings
    on the seller's Facebook page are never erroneously attached to musical gear SKUs.
    """
    if not isinstance(listings, list):
        raise ValueError("listings must be a JSON array.")
    if len(listings) > 250:
        raise ValueError("Too many listings in a single sync request (max 250).")

    uid = get_active_user_id()
    conn = get_connection(db_path)
    item_rows = [
        row_to_dict(r)
        for r in conn.execute(
            "SELECT * FROM items WHERE user_id = ? AND COALESCE(is_demo, 0) = 0 ORDER BY created_at DESC",
            (uid,),
        ).fetchall()
    ]
    items_by_id = {it["id"]: it for it in item_rows}

    existing_fb_rows = conn.execute(
        """
        SELECT item_id, external_listing_id, listing_url, status
        FROM item_marketplace_listings
        WHERE marketplace_id = 'facebook_personal'
        """
    ).fetchall()
    existing_by_fb_id: Dict[str, str] = {}
    existing_url_by_item: Dict[str, str] = {}
    for r in existing_fb_rows:
        ext_id = str(r["external_listing_id"] or "").strip()
        url = str(r["listing_url"] or "").strip()
        if ext_id and url and "/marketplace/item/" in url and r["item_id"] in items_by_id:
            existing_by_fb_id[ext_id] = r["item_id"]
            existing_url_by_item[r["item_id"]] = url

    valid_entries: List[Dict[str, Any]] = []
    seen_fb_ids: set[str] = set()
    skipped: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []

    for idx, raw in enumerate(listings):
        if not isinstance(raw, dict):
            errors.append({"index": idx, "error": "Listing entry must be an object."})
            continue
        raw_url = str(raw.get("listing_url") or raw.get("url") or "").strip()
        title = str(raw.get("title") or "").strip()
        status = str(raw.get("status") or "active").strip().lower()
        explicit_item_id = str(raw.get("item_id") or "").strip()
        raw_price = raw.get("price")
        parsed_price: Optional[float] = None
        if raw_price is not None and raw_price != "":
            try:
                parsed_price = float(str(raw_price).replace("$", "").replace(",", "").strip())
            except ValueError:
                parsed_price = None

        try:
            fb_item_id, canonical_url = _canonicalize_fb_personal_url(raw_url)
        except ValueError as exc:
            errors.append({"index": idx, "title": title, "listing_url": raw_url, "error": str(exc)})
            continue

        if fb_item_id in seen_fb_ids:
            skipped.append(
                {"fb_item_id": fb_item_id, "listing_url": canonical_url, "title": title, "reason": "Duplicate listing URL in batch."}
            )
            continue
        seen_fb_ids.add(fb_item_id)

        if status in ("sold", "deleted", "draft", "archived", "out_of_stock") and not include_inactive and not explicit_item_id:
            skipped.append(
                {
                    "fb_item_id": fb_item_id,
                    "listing_url": canonical_url,
                    "title": title,
                    "status": status,
                    "reason": f"Listing status is '{status}' (inactive).",
                }
            )
            continue

        if explicit_item_id:
            if explicit_item_id not in items_by_id:
                if is_demo_item(explicit_item_id, db_path=db_path):
                    errors.append(
                        {
                            "index": idx,
                            "title": title,
                            "listing_url": canonical_url,
                            "item_id": explicit_item_id,
                            "error": "Demo items ([TEST/DEMO]) cannot be marked live on Facebook Marketplace (Personal).",
                        }
                    )
                else:
                    errors.append(
                        {
                            "index": idx,
                            "title": title,
                            "listing_url": canonical_url,
                            "item_id": explicit_item_id,
                            "error": f"Item {explicit_item_id} not found.",
                        }
                    )
                continue

        valid_entries.append(
            {
                "entry_idx": len(valid_entries),
                "fb_item_id": fb_item_id,
                "listing_url": canonical_url,
                "title": title,
                "price": parsed_price,
                "status": status,
                "explicit_item_id": explicit_item_id,
            }
        )

    assigned_entries: Dict[int, Tuple[str, float, str]] = {}
    used_item_ids: set[str] = set()

    # Priority 1: Explicit user-selected item_id overrides
    for entry in valid_entries:
        eid = entry["explicit_item_id"]
        if eid and eid not in used_item_ids:
            assigned_entries[entry["entry_idx"]] = (eid, 1.0, "explicit")
            used_item_ids.add(eid)

    # Priority 2: Already linked to this exact FB item ID
    for entry in valid_entries:
        if entry["entry_idx"] in assigned_entries:
            continue
        linked_item_id = existing_by_fb_id.get(entry["fb_item_id"])
        if linked_item_id and linked_item_id not in used_item_ids:
            assigned_entries[entry["entry_idx"]] = (linked_item_id, 1.0, "existing_link")
            used_item_ids.add(linked_item_id)

    # Priority 3: Greedy 1-to-1 fuzzy title/brand/model/price matching
    candidates: List[Tuple[float, int, str]] = []
    for entry in valid_entries:
        if entry["entry_idx"] in assigned_entries:
            continue
        if not entry["title"]:
            continue
        for item in item_rows:
            if item["id"] in used_item_ids:
                continue
            score = _score_fb_listing_match(entry["title"], entry["price"], item)
            if score >= min_confidence:
                candidates.append((score, entry["entry_idx"], item["id"]))
    candidates.sort(key=lambda tup: tup[0], reverse=True)
    for score, eidx, iid in candidates:
        if eidx in assigned_entries or iid in used_item_ids:
            continue
        assigned_entries[eidx] = (iid, score, "fuzzy_title")
        used_item_ids.add(iid)

    matched: List[Dict[str, Any]] = []
    unmatched: List[Dict[str, Any]] = []
    linked_count = 0
    already_linked_count = 0

    for entry in valid_entries:
        assignment = assigned_entries.get(entry["entry_idx"])
        if not assignment:
            unmatched.append(
                {
                    "fb_item_id": entry["fb_item_id"],
                    "listing_url": entry["listing_url"],
                    "title": entry["title"],
                    "price": entry["price"],
                    "status": entry["status"],
                }
            )
            continue

        item_id, score, match_reason = assignment
        item = items_by_id[item_id]
        already_linked = existing_url_by_item.get(item_id) == entry["listing_url"]
        if not dry_run:
            if not already_linked:
                mark_facebook_personal_listing(
                    item_id=item_id,
                    listing_url=entry["listing_url"],
                    clear=False,
                    db_path=db_path,
                )
                linked_count += 1
            else:
                already_linked_count += 1
        elif already_linked:
            already_linked_count += 1

        matched.append(
            {
                "item_id": item_id,
                "sku": item["sku"],
                "item_title": item["title"],
                "fb_item_id": entry["fb_item_id"],
                "listing_url": entry["listing_url"],
                "scanned_title": entry["title"],
                "price": entry["price"],
                "confidence": int(round(score * 100)),
                "match_reason": match_reason,
                "already_linked": already_linked,
                "linked": (not dry_run and not already_linked),
            }
        )

    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "matched_count": len(matched),
        "linked_count": linked_count,
        "already_linked_count": already_linked_count,
        "unmatched_count": len(unmatched),
        "skipped_count": len(skipped),
        "error_count": len(errors),
        "matched": matched,
        "unmatched": unmatched,
        "skipped": skipped,
        "errors": errors,
    }


def _resolve_public_base_url(headers: Any) -> str:
    """Resolve external origin (preferring PUBLIC_BASE_URL, then X-Forwarded-Proto + Host)."""
    configured = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if configured:
        return configured
    forwarded_proto = (headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    scheme = forwarded_proto if forwarded_proto in ("http", "https") else "http"
    host_hdr = (headers.get("Host") or "127.0.0.1:8765").strip()
    return f"{scheme}://{host_hdr}"


def _check_cf_access_authorized(headers: Any) -> bool:
    """Optional defense-in-depth gate when running behind Cloudflare Tunnel + Cloudflare Access."""
    allowed_raw = os.environ.get("REQUIRE_CF_ACCESS_EMAIL", "").strip()
    if not allowed_raw:
        return True
    allowed_emails = {e.strip().lower() for e in allowed_raw.split(",") if e.strip()}
    if not allowed_emails:
        return True
    email = (headers.get("Cf-Access-Authenticated-User-Email") or "").strip().lower()
    jwt_assertion = (headers.get("Cf-Access-Jwt-Assertion") or "").strip()
    return bool(jwt_assertion and email in allowed_emails)


def build_dashboard_state(
    db_path: Optional[Path] = None,
    current_user: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Assemble full hydrated tenant-scoped state for the Material Design 3 frontend."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    mps = get_user_marketplaces(db_path=db_path, user_id=uid)
    for mp in mps:
        mp["config"] = json.loads(mp.pop("config_json") or "{}")
        mp["disclosure"] = get_marketplace_fee_disclosure(mp["id"], db_path=db_path)
        mp["auth"] = get_auth_status_for_marketplace(mp["id"], db_path=db_path, user_id=uid)

    folders = list_folders(db_path=db_path, user_id=uid)
    folders_by_id = {f["id"]: f for f in folders}
    items = [
        row_to_dict(r)
        for r in conn.execute("SELECT * FROM items WHERE user_id = ? ORDER BY updated_at DESC", (uid,)).fetchall()
    ]
    mp_by_id = {m["id"]: m for m in mps}

    for item in items:
        fid = str(item.get("folder_id") or "").strip() or None
        fobj = folders_by_id.get(fid) if fid else None
        item["folder_id"] = fobj["id"] if fobj else None
        item["folder_name"] = fobj["name"] if fobj else ""
        item["folder_icon"] = fobj["icon"] if fobj else ""
        item["folder_color"] = fobj["color"] if fobj else ""
        item["available_quantity"] = max(
            0, int(item["total_quantity"]) - int(item["reserved_quantity"]) - int(item["sold_quantity"])
        )
        resolved = resolve_all_marketplace_prices(item["id"], db_path=db_path)
        listings_rows = conn.execute(
            "SELECT * FROM item_marketplace_listings WHERE item_id = ?",
            (item["id"],),
        ).fetchall()
        listings_map = {r["marketplace_id"]: row_to_dict(r) for r in listings_rows}
        from live_sync import _is_ebay_listing_truly_live, _is_synthetic_local_id

        channels = []
        for mp in mps:
            mp_id = mp["id"]
            lst = listings_map.get(mp_id)
            ext_id = lst["external_listing_id"] if lst else None
            is_live_remote = bool(lst and ext_id and not _is_synthetic_local_id(ext_id, marketplace_id=mp_id))
            is_unpublished_ebay = bool(
                mp_id == "ebay"
                and lst
                and is_live_remote
                and not _is_ebay_listing_truly_live(
                    ext_id or "",
                    str(lst.get("status") or ""),
                    str(lst.get("listing_url") or ""),
                )
            )
            effective_status = (
                "channel_disabled"
                if not mp["enabled"]
                else (
                    "draft"
                    if is_unpublished_ebay
                    else (lst["status"] if (lst and is_live_remote) else "local_draft")
                )
            )
            price = resolved.get(mp_id, float(item["base_price"]))
            fee_calc = calculate_marketplace_fees(
                mp,
                item_price=price,
                shipping_charged_to_buyer=0.0,
                category=item["category"],
            )
            channels.append(
                {
                    "marketplace_id": mp_id,
                    "marketplace_name": mp["name"],
                    "domain": mp["domain"],
                    "enabled": bool(mp["enabled"]),
                    "is_live_remote": is_live_remote,
                    "status": effective_status,
                    "external_listing_id": ext_id if is_live_remote else None,
                    "pricing_mode": lst["pricing_mode"] if lst else "match_base",
                    "custom_price": lst["custom_price"] if lst else None,
                    "ref_marketplace_id": lst["ref_marketplace_id"] if lst else None,
                    "percent_of_ref": lst["percent_of_ref"] if lst else 100.0,
                    "resolved_price": price,
                    "synced_quantity": lst["synced_quantity"] if lst else 0,
                    "synced_attribute_revision": lst["synced_attribute_revision"] if lst else 0,
                    "last_fencing_token": lst["last_fencing_token"] if lst else 0,
                    "listing_url": (
                        ""
                        if is_unpublished_ebay
                        else (
                            f"https://business.facebook.com/commerce/catalogs/{mp['auth']['shop_or_user_id']}/products/"
                            if (
                                mp_id == "facebook"
                                and mp.get("auth", {}).get("shop_or_user_id")
                                and (
                                    not lst.get("listing_url")
                                    or "facebook.com/commerce/products/" in str(lst.get("listing_url") or "")
                                )
                            )
                            else (lst.get("listing_url") or build_marketplace_listing_url(mp_id, ext_id or ""))
                        )
                    )
                    if (lst and is_live_remote and mp["enabled"])
                    else "",
                    "watchers_count": int(lst.get("watchers_count") or 0) if lst else 0,
                    "views_count": int(lst.get("views_count") or 0) if lst else 0,
                    "ebay_eligible_buyers": int(lst.get("ebay_eligible_buyers") or 0) if lst else 0,
                    "auto_offer_pct": float(lst.get("auto_offer_pct") or 0.0) if lst else 0.0,
                    "matched_category_id": str(lst.get("matched_category_id") or "") if lst else "",
                    "matched_category_name": str(lst.get("matched_category_name") or "") if lst else "",
                    "matched_category_confidence": int(lst.get("matched_category_confidence") or 0) if lst else 0,
                    "estimated_fees": fee_calc,
                }
            )
        item["is_demo"] = bool(item.get("is_demo"))
        item["image_urls"] = json.loads(item.get("image_urls_json") or "[]")
        item["channels"] = channels
        boxed = resolve_item_boxed_dimensions(item)
        item["boxed_dimensions"] = {
            "weight_lbs": boxed["weight_lbs"],
            "length_in": boxed["length_in"],
            "width_in": boxed["width_in"],
            "height_in": boxed["height_in"],
        }
        item["has_custom_boxed_dimensions"] = bool(boxed.get("is_custom_boxed"))
        item["shipping_warnings"] = get_item_shipping_policy_warnings(boxed)
        from category_matcher import match_channel_category
        from inventory_ops import _map_channel_condition, _strip_html_plain

        fbp_cat = match_channel_category(
            "facebook_personal",
            item.get("category", ""),
            title=item.get("title", ""),
            brand=item.get("brand", ""),
            model=item.get("model", ""),
        )
        fbp_price = resolved.get("facebook_personal", float(item["base_price"]))
        fbp_cond = _map_channel_condition("facebook_personal", item.get("condition", ""))
        item["fb_personal_listing"] = {
            "item_id": str(item["id"]),
            "sku": str(item["sku"]),
            "title": str(item["title"])[:99],
            "price": round(float(fbp_price), 2),
            "category": fbp_cat["category_name"],
            "condition": fbp_cond,
            "brand": str(item.get("brand") or ""),
            "model": str(item.get("model") or ""),
            "description": _strip_html_plain(item.get("description") or item["title"]),
            "location_zip": str(item.get("origin_zip") or ""),
            "boxed_dimensions": f"{boxed['weight_lbs']:g} lbs, {boxed['length_in']}x{boxed['width_in']}x{boxed['height_in']}\"",
            "photo_urls": item["image_urls"][:10],
        }
        item["shipping_preview"] = compare_shipping_options(
            weight_lbs=boxed["weight_lbs"],
            length_in=boxed["length_in"],
            width_in=boxed["width_in"],
            height_in=boxed["height_in"],
            origin_zip=item["origin_zip"],
            dest_zip="90210",
            marketplace_id="reverb",
            declared_value=float(item["base_price"]),
        )

    paxos = get_paxos_status(db_path=db_path, user_id=uid)
    events = [
        row_to_dict(r)
        for r in conn.execute(
            "SELECT * FROM sync_events WHERE user_id = ? ORDER BY id DESC LIMIT 40",
            (uid,),
        ).fetchall()
    ]
    for ev in events:
        ev["details"] = json.loads(ev.pop("details_json") or "{}")

    orders = [
        row_to_dict(r)
        for r in conn.execute(
            """
            SELECT o.*,
                   COALESCE(i.title, o.item_title_snapshot, '(Deleted Item)') AS item_title,
                   COALESCE(i.sku, o.item_sku_snapshot, 'DELETED') AS item_sku,
                   m.name AS marketplace_name
            FROM orders o
            LEFT JOIN items i ON i.id = o.item_id
            JOIN marketplaces m ON m.id = o.marketplace_id
            WHERE o.user_id = ?
            ORDER BY o.created_at DESC
            """,
            (uid,),
        ).fetchall()
    ]
    for o in orders:
        o["marketplace_fee_breakdown"] = json.loads(o.pop("marketplace_fee_breakdown_json") or "{}")
        o["tracking_url"] = (
            build_carrier_tracking_url(o.get("shipping_carrier"), o.get("tracking_number"))
            if o.get("tracking_is_real")
            else ""
        )

    offer_recs = evaluate_gross_sales_recommendations(db_path=db_path)
    offer_campaigns = [
        row_to_dict(r)
        for r in conn.execute(
            """
            SELECT oc.*, i.sku, i.title, m.name AS marketplace_name
            FROM offer_campaigns oc
            JOIN items i ON i.id = oc.item_id
            JOIN marketplaces m ON m.id = oc.marketplace_id
            WHERE oc.user_id = ?
            ORDER BY oc.created_at DESC LIMIT 30
            """,
            (uid,),
        ).fetchall()
    ]

    user_summary = current_user
    if not user_summary:
        urow = conn.execute("SELECT id, email, display_name, role FROM users WHERE id = ?", (uid,)).fetchone()
        if urow:
            user_summary = row_to_dict(urow)
        else:
            user_summary = {"id": uid, "email": "local@tonevault.local", "display_name": "Local Owner", "role": "admin"}

    return {
        "server_time": time.time(),
        "cart_grace_period_seconds": CART_GRACE_PERIOD_SECONDS,
        "auth": get_public_auth_config(),
        "current_user": {
            "id": user_summary.get("id", uid),
            "email": user_summary.get("email", ""),
            "display_name": user_summary.get("display_name", ""),
            "role": user_summary.get("role", "user"),
        },
        "settings": get_app_settings(db_path=db_path, user_id=uid),
        "marketplaces": mps,
        "export_channels": get_export_channel_capabilities(),
        "folders": folders,
        "fb_pending_actions": list_fb_pending_actions(status="pending", db_path=db_path, user_id=uid),
        "items": items,
        "paxos": paxos,
        "sync_events": events,
        "orders": orders,
        "offer_recommendations": offer_recs,
        "offer_campaigns": offer_campaigns,
        "community": build_community_state(db_path=db_path, user_id=uid),
    }


def create_item_record(payload: Dict[str, Any], db_path: Optional[Path] = None) -> Dict[str, Any]:
    """Insert a new inventory item for the active user and sync to their enabled marketplaces."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    app_cfg = get_app_settings(db_path=db_path, user_id=uid)
    now = time.time()
    item_id = f"item-{uuid.uuid4().hex[:10]}"
    sku = (payload.get("sku") or f"GEAR-{uuid.uuid4().hex[:6].upper()}").strip()
    title = (payload.get("title") or "").strip()
    if not title:
        raise ValueError("Item title is required.")
    base_price = float(payload.get("base_price") or 0)
    if base_price <= 0:
        raise ValueError("base_price must be > 0.")
    total_qty = int(payload.get("total_quantity") or 1)
    if total_qty < 1:
        raise ValueError("total_quantity must be >= 1.")
    image_urls = [str(u).strip() for u in (payload.get("image_urls") or []) if str(u).strip()][:10]
    raw_folder_id = str(payload.get("folder_id") or "").strip()
    folder_id: Optional[str] = None
    if raw_folder_id:
        frow = conn.execute(
            "SELECT id FROM inventory_folders WHERE id = ? AND user_id = ?",
            (raw_folder_id, uid),
        ).fetchone()
        if not frow:
            raise ValueError(f"Folder not found: {raw_folder_id}")
        folder_id = raw_folder_id

    from marketplaces import _parse_optional_boxed_float

    boxed_weight_lbs = _parse_optional_boxed_float(payload.get("boxed_weight_lbs"), "boxed_weight_lbs")
    boxed_length_in = _parse_optional_boxed_float(payload.get("boxed_length_in"), "boxed_length_in")
    boxed_width_in = _parse_optional_boxed_float(payload.get("boxed_width_in"), "boxed_width_in")
    boxed_height_in = _parse_optional_boxed_float(payload.get("boxed_height_in"), "boxed_height_in")

    item_category = str(payload.get("category") or "Electric Guitars").strip() or "Electric Guitars"
    conn.execute(
        """
        INSERT INTO items (
            id, user_id, sku, title, description, brand, model, category, condition,
            year, finish_color, serial_number, weight_lbs, length_in, width_in, height_in,
            boxed_weight_lbs, boxed_length_in, boxed_width_in, boxed_height_in,
            base_price, total_quantity, reserved_quantity, sold_quantity,
            attribute_revision, origin_zip, seller_name, seller_email, is_demo, image_urls_json,
            folder_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 1, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item_id,
            uid,
            sku,
            title,
            payload.get("description") or f"Used {title} in verified working condition.",
            payload.get("brand") or "Custom",
            payload.get("model") or "Standard",
            item_category,
            payload.get("condition") or "Very Good",
            str(payload.get("year") or ""),
            payload.get("finish_color") or "",
            payload.get("serial_number") or "",
            float(payload.get("weight_lbs") or 10.0),
            float(payload.get("length_in") or 44.0),
            float(payload.get("width_in") or 17.0),
            float(payload.get("height_in") or 6.0),
            boxed_weight_lbs,
            boxed_length_in,
            boxed_width_in,
            boxed_height_in,
            base_price,
            total_qty,
            payload.get("origin_zip") or app_cfg["origin_zip"],
            payload.get("seller_name") or app_cfg["seller_name"],
            payload.get("seller_email") or app_cfg["seller_email"],
            1 if payload.get("is_demo") else 0,
            json.dumps(image_urls),
            folder_id,
            now,
            now,
        ),
    )
    sync_item_across_enabled_marketplaces(item_id, reason="item_created", db_path=db_path, user_id=uid)
    log_sync_event("item_created", f"Created {sku}: {title}", item_id=item_id, db_path=db_path, user_id=uid)
    try:
        trigger_category_discovery_async(item_category, db_path=db_path, user_id=uid)
    except Exception:
        pass
    return row_to_dict(conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone())


def create_order_and_materials(payload: Dict[str, Any], db_path: Optional[Path] = None,
                               materials_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Execute sale via Paxos consensus, optimize shipping, and generate PDFs + email receipt."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    item_id = payload["item_id"]
    marketplace_id = payload["marketplace_id"]
    reservation_id = payload.get("reservation_id")

    item_row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    mp = get_user_marketplace(marketplace_id, db_path=db_path, user_id=uid)
    if not item_row or not mp:
        raise ValueError("Valid item_id and marketplace_id are required.")
    item = row_to_dict(item_row)

    # Atomic Paxos sale commit BEFORE creating order/labels
    commit_sale_consensus(
        item_id=item_id,
        marketplace_id=marketplace_id,
        quantity=1,
        reservation_id=reservation_id,
        db_path=db_path,
        user_id=uid,
    )
    if reservation_id:
        conn.execute(
            "UPDATE community_messages SET status = 'converted' WHERE user_id = ? AND reservation_id = ? AND status = 'accepted'",
            (uid, reservation_id),
        )

    prices = resolve_all_marketplace_prices(item_id, db_path=db_path)
    sale_price = float(payload.get("sale_price") or prices.get(marketplace_id, item["base_price"]))
    ship_zip = str(payload.get("ship_zip") or "90210").strip()

    boxed = resolve_item_boxed_dimensions(item)
    ship_opt = compare_shipping_options(
        weight_lbs=boxed["weight_lbs"],
        length_in=boxed["length_in"],
        width_in=boxed["width_in"],
        height_in=boxed["height_in"],
        origin_zip=item["origin_zip"],
        dest_zip=ship_zip,
        marketplace_id=marketplace_id,
        declared_value=sale_price,
    )
    best_ship = ship_opt["recommended"]
    buyer_shipping_paid = float(
        payload.get("buyer_shipping_paid")
        if payload.get("buyer_shipping_paid") is not None
        else (0.0 if marketplace_id == "offerup" else best_ship["cost"])
    )

    fee_calc = calculate_marketplace_fees(
        mp,
        item_price=sale_price,
        shipping_charged_to_buyer=buyer_shipping_paid,
        category=item["category"],
        payout_mode=payload.get("payout_mode") or mp["payout_mode"],
    )

    order_id = f"ord-{uuid.uuid4().hex[:10]}"
    order_number = f"TV-{int(time.time()) % 1000000:06d}-{uuid.uuid4().hex[:4].upper()}"
    real_tracking = str(payload.get("tracking_number") or "").strip()
    if real_tracking:
        tracking_number = real_tracking
        tracking_is_real = 1
    else:
        tracking_seed = hashlib.sha1(order_number.encode()).hexdigest()[:10].upper()
        tracking_number = f"REF-LOCAL-{tracking_seed}"
        tracking_is_real = 0

    real_carrier = str(payload.get("shipping_carrier") or "").strip()
    external_order_id = str(payload.get("external_order_id") or "").strip()
    external_order_url = str(payload.get("external_order_url") or "").strip()
    if external_order_url and not external_order_url.startswith(("http://", "https://")):
        external_order_url = ""

    net_payout = round(sale_price + buyer_shipping_paid - fee_calc["total_fees"] - best_ship["cost"], 2)
    now = time.time()
    fulfillment_status = (
        "shipped" if str(payload.get("fulfillment_status") or "").strip().lower() == "shipped" else "unshipped"
    )
    shipped_at: Optional[float] = (
        float(payload.get("shipped_at") or now) if fulfillment_status == "shipped" else None
    )

    order_dict = {
        "id": order_id,
        "user_id": uid,
        "order_number": order_number,
        "item_id": item_id,
        "marketplace_id": marketplace_id,
        "buyer_name": str(payload.get("buyer_name") or "").strip() or "Direct / Local Buyer",
        "buyer_email": str(payload.get("buyer_email") or "").strip(),
        "ship_street": str(payload.get("ship_street") or "").strip(),
        "ship_city": str(payload.get("ship_city") or "").strip(),
        "ship_state": str(payload.get("ship_state") or "").strip(),
        "ship_zip": str(payload.get("ship_zip") or "").strip(),
        "sale_price": round(sale_price, 2),
        "buyer_shipping_paid": round(buyer_shipping_paid, 2),
        "estimated_tax": fee_calc["estimated_tax"],
        "marketplace_fee_total": fee_calc["total_fees"],
        "marketplace_fee_breakdown": fee_calc,
        "shipping_carrier": real_carrier or best_ship["carrier"],
        "shipping_service": best_ship["service"],
        "shipping_provider": best_ship["provider"],
        "shipping_cost": best_ship["cost"],
        "shipping_savings_vs_default": max(0.0, ship_opt["savings_vs_marketplace_default"]),
        "tracking_number": tracking_number,
        "tracking_is_real": tracking_is_real,
        "external_order_id": external_order_id,
        "external_order_url": external_order_url,
        "fulfillment_status": fulfillment_status,
        "shipped_at": shipped_at,
        "net_payout": net_payout,
        "created_at": now,
    }

    mats = generate_order_materials(order_dict, item, mp["name"], base_dir=materials_dir)
    smtp_res = try_send_smtp_email(mats["email_eml_path"])

    conn.execute(
        """
        INSERT INTO orders (
            id, user_id, order_number, item_id, item_title_snapshot, item_sku_snapshot, item_snapshot_json,
            marketplace_id, buyer_name, buyer_email,
            ship_street, ship_city, ship_state, ship_zip,
            sale_price, buyer_shipping_paid, estimated_tax,
            marketplace_fee_total, marketplace_fee_breakdown_json,
            shipping_carrier, shipping_service, shipping_provider, shipping_cost,
            shipping_savings_vs_default, tracking_number, tracking_is_real,
            external_order_id, external_order_url, fulfillment_status, shipped_at, net_payout,
            label_pdf_path, insert_pdf_path, receipt_pdf_path, email_eml_path, email_sent, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            order_id,
            uid,
            order_number,
            item_id,
            item["title"],
            item["sku"],
            json.dumps(item),
            marketplace_id,
            order_dict["buyer_name"],
            order_dict["buyer_email"],
            order_dict["ship_street"],
            order_dict["ship_city"],
            order_dict["ship_state"],
            order_dict["ship_zip"],
            order_dict["sale_price"],
            order_dict["buyer_shipping_paid"],
            order_dict["estimated_tax"],
            order_dict["marketplace_fee_total"],
            json.dumps(fee_calc),
            order_dict["shipping_carrier"],
            order_dict["shipping_service"],
            order_dict["shipping_provider"],
            order_dict["shipping_cost"],
            order_dict["shipping_savings_vs_default"],
            tracking_number,
            tracking_is_real,
            external_order_id,
            external_order_url,
            fulfillment_status,
            shipped_at,
            net_payout,
            mats["label_pdf_path"],
            mats["insert_pdf_path"],
            mats["receipt_pdf_path"],
            mats["email_eml_path"],
            1 if smtp_res["sent"] else 0,
            now,
        ),
    )

    log_sync_event(
        "order_fulfilled",
        (
            f"Order {order_number} sold on {mp['name']} (${sale_price:.2f}). "
            f"Best shipping: {best_ship['provider']} {best_ship['service']} (${best_ship['cost']:.2f}, "
            f"saved ${order_dict['shipping_savings_vs_default']:.2f} vs default). Generated label/insert/receipt/email."
        ),
        item_id=item_id,
        marketplace_id=marketplace_id,
        details={"order_number": order_number, "net_payout": net_payout, "email_mode": smtp_res["mode"]},
        db_path=db_path,
        user_id=uid,
    )

    saved = row_to_dict(conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (order_id, uid)).fetchone())
    saved["marketplace_fee_breakdown"] = fee_calc
    saved["tracking_url"] = (
        build_carrier_tracking_url(saved.get("shipping_carrier"), saved.get("tracking_number"))
        if saved.get("tracking_is_real")
        else ""
    )
    saved["shipping_comparison"] = ship_opt
    saved["email_status"] = smtp_res
    saved["email_html"] = mats["email_html"]
    return saved


def mark_order_shipped(
    order_id: str,
    payload: Dict[str, Any],
    db_path: Optional[Path] = None,
    materials_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Mark an order shipped with real carrier + tracking, regenerate receipt/EML, and optionally push tracking live."""
    uid = get_active_user_id()
    conn = get_connection(db_path)

    raw_carrier = re.sub(r"[\r\n\t]+", " ", str(payload.get("carrier") or "")).strip()[:40]
    raw_tracking = re.sub(r"[\r\n\t]+", "", str(payload.get("tracking_number") or "")).strip()[:80]
    if not raw_carrier:
        raise ValueError("Shipping carrier is required (e.g. USPS, UPS, FedEx, DHL).")
    if not raw_tracking:
        raise ValueError("Tracking number is required.")

    ord_row = conn.execute(
        "SELECT * FROM orders WHERE id = ? AND user_id = ?",
        (order_id, uid),
    ).fetchone()
    if not ord_row:
        raise LookupError(f"Order {order_id} not found.")
    order = row_to_dict(ord_row)

    # Reconstruct item context (even if item was later deleted — preserves order history)
    item: Dict[str, Any] = {}
    if order.get("item_id"):
        irow = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (order["item_id"], uid)).fetchone()
        if irow:
            item = row_to_dict(irow)
    if not item:
        try:
            item = json.loads(order.get("item_snapshot_json") or "{}")
        except Exception:
            item = {}
    app_cfg = get_app_settings(db_path=db_path, user_id=uid)
    item.setdefault("title", order.get("item_title_snapshot") or "Sold Item")
    item.setdefault("sku", order.get("item_sku_snapshot") or "SKU")
    item.setdefault("brand", "")
    item.setdefault("model", "")
    item.setdefault("category", "General")
    item.setdefault("year", "")
    item.setdefault("finish_color", "")
    item.setdefault("condition", "Used")
    item.setdefault("serial_number", "")
    item.setdefault("weight_lbs", 5.0)
    item.setdefault("length_in", 12.0)
    item.setdefault("width_in", 10.0)
    item.setdefault("height_in", 6.0)
    item.setdefault("origin_zip", app_cfg.get("origin_zip") or "37203")
    item.setdefault("seller_name", app_cfg.get("seller_name") or "SellEverything Seller")
    item.setdefault("seller_email", app_cfg.get("seller_email") or "orders@selleverything.local")

    mp = get_user_marketplace(order["marketplace_id"], db_path=db_path, user_id=uid)
    mp_name = mp["name"] if mp else str(order["marketplace_id"])

    now = time.time()
    fee_breakdown = json.loads(order.get("marketplace_fee_breakdown_json") or "{}")
    updated_order_dict = {
        **order,
        "marketplace_fee_breakdown": fee_breakdown,
        "shipping_carrier": raw_carrier,
        "tracking_number": raw_tracking,
        "tracking_is_real": 1,
        "fulfillment_status": "shipped",
        "shipped_at": now,
    }

    mats = generate_order_materials(updated_order_dict, item, mp_name, base_dir=materials_dir)
    smtp_res = try_send_smtp_email(mats["email_eml_path"])

    conn.execute(
        """
        UPDATE orders
        SET shipping_carrier = ?,
            tracking_number = ?,
            tracking_is_real = 1,
            fulfillment_status = 'shipped',
            shipped_at = ?,
            label_pdf_path = ?,
            insert_pdf_path = ?,
            receipt_pdf_path = ?,
            email_eml_path = ?,
            email_sent = ?
        WHERE id = ? AND user_id = ?
        """,
        (
            raw_carrier,
            raw_tracking,
            now,
            mats["label_pdf_path"],
            mats["insert_pdf_path"],
            mats["receipt_pdf_path"],
            mats["email_eml_path"],
            1 if smtp_res["sent"] else 0,
            order_id,
            uid,
        ),
    )

    push_to_mp = bool(payload.get("push_to_marketplace", True))
    send_notif = bool(payload.get("send_notification", True))
    if push_to_mp:
        remote_push = push_live_shipment_tracking(
            updated_order_dict,
            carrier=raw_carrier,
            tracking_number=raw_tracking,
            send_notification=send_notif,
            db_path=db_path,
        )
    else:
        remote_push = {
            "pushed": False,
            "marketplace_id": order["marketplace_id"],
            "reason": "skipped_by_user",
            "message": "Marked Shipped locally (marketplace push unchecked).",
        }

    push_summary = remote_push.get("message") or ("Pushed to marketplace." if remote_push.get("pushed") else "Local only.")
    log_sync_event(
        "order_marked_shipped",
        f"Order {order['order_number']} marked Shipped ({raw_carrier} {raw_tracking}). {push_summary}",
        item_id=order.get("item_id"),
        marketplace_id=order["marketplace_id"],
        details={
            "order_id": order_id,
            "order_number": order["order_number"],
            "carrier": raw_carrier,
            "tracking_number": raw_tracking,
            "remote_push": remote_push,
            "email_mode": smtp_res.get("mode"),
        },
        db_path=db_path,
        user_id=uid,
    )

    saved = row_to_dict(conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (order_id, uid)).fetchone())
    saved["marketplace_fee_breakdown"] = fee_breakdown
    saved["tracking_url"] = (
        build_carrier_tracking_url(saved.get("shipping_carrier"), saved.get("tracking_number"))
        if saved.get("tracking_is_real")
        else ""
    )
    saved["email_status"] = smtp_res
    return {
        "order": saved,
        "remote_push": remote_push,
        "email_status": smtp_res,
    }


_PUBLIC_GET_EXACT = {
    "/healthz",
    "/favicon.ico",
    "/logo.svg",
    "/privacy",
    "/terms",
    "/api/auth/config",
    "/api/webhooks/ebay/account-deletion",
    "/api/extensions/sellanything-extension.zip",
    "/api/extensions/fb-marketplace-autofill.zip",
    "/",
    "/index.html",
    "/app.js",
    "/styles.css",
}
_PUBLIC_POST_EXACT = {
    "/api/webhooks/ebay/account-deletion",
    "/api/webhooks/facebook/data-deletion",
    "/api/auth/session-cookie",
    "/api/auth/logout",
}


def _render_legal_page(title: str, body_html: str) -> bytes:
    doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(title)} — SellEverything</title>
  <link rel="icon" type="image/svg+xml" href="/logo.svg" />
  <style>
    body {{ font-family: Inter, system-ui, -apple-system, sans-serif; max-width: 760px; margin: 48px auto; padding: 0 20px; line-height: 1.65; color: #ededed; background: #121212; }}
    h1 {{ color: #3ecf8e; font-size: 22px; letter-spacing: -0.02em; margin-top: 0; }}
    a {{ color: #3ecf8e; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    .card {{ background: #1c1c1c; border: 1px solid #292929; border-radius: 10px; padding: 28px 32px; box-shadow: inset 0 1px 0 rgba(255,255,255,0.035); }}
    .eyebrow {{ font-size: 11px; font-weight: 600; letter-spacing: 0.08em; text-transform: uppercase; color: #8f8f8f; margin-bottom: 6px; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="eyebrow">SellEverything &bull; List everything. Everywhere. All at once.</div>
    <h1>{html.escape(title)}</h1>
    {body_html}
    <p style="margin-top:24px"><a href="/">&larr; Return to SellEverything</a></p>
  </div>
</body>
</html>"""
    return doc.encode("utf-8")


class CrosslistRequestHandler(BaseHTTPRequestHandler):
    """REST + static file HTTP handler with multi-user Supabase Auth & invite-only allowlist."""

    server_version = "ToneVaultCrosslist/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy access logs during normal operation
        pass

    def _send_json(
        self,
        status: int,
        payload: Any,
        extra_headers: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        for hk, hv in extra_headers or []:
            self.send_header(hk, hv)
        self.end_headers()
        self.wfile.write(raw)

    def _send_bytes(self, status: int, content_type: str, data: bytes, filename: Optional[str] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        if filename:
            self.send_header("Content-Disposition", f'inline; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _is_public_route(self, method: str, path: str) -> bool:
        if method == "GET":
            if path in _PUBLIC_GET_EXACT:
                return True
            if re.fullmatch(r"/api/oauth/[^/]+/callback", path):
                return True
        elif method == "POST":
            if path in _PUBLIC_POST_EXACT:
                return True
        return False

    def _authenticate_or_reject(self, method: str, path: str) -> Optional[Dict[str, Any]]:
        """Authenticate request via Supabase JWT/API token (when enabled) or legacy CF Access gate."""
        if not is_supabase_auth_enabled():
            if path in (
                "/healthz",
                "/privacy",
                "/terms",
                "/api/auth/config",
                "/api/webhooks/ebay/account-deletion",
                "/api/webhooks/facebook/data-deletion",
            ):
                return {"id": DEFAULT_USER_ID, "email": "local@tonevault.local", "display_name": "Local Owner", "role": "admin"}
            if not _check_cf_access_authorized(self.headers):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Cloudflare Access authentication required."})
                return None
            return {"id": DEFAULT_USER_ID, "email": "local@tonevault.local", "display_name": "Local Owner", "role": "admin"}

        if self._is_public_route(method, path):
            return {"id": DEFAULT_USER_ID, "email": "", "display_name": "", "role": "public"}

        try:
            return authenticate_request(self.headers)
        except AuthRequiredError as exc:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": str(exc), "code": "auth_required"})
            return None
        except InviteOnlyAccessError as exc:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc), "code": "invite_only"})
            return None

    def _require_admin(self, user: Dict[str, Any]) -> None:
        if user.get("role") != "admin":
            raise AdminRequiredError("Administrator access is required for this action.")

    def _session_cookie_header(self, token: str, clear: bool = False) -> Tuple[str, str]:
        base_url = _resolve_public_base_url(self.headers)
        secure_flag = "; Secure" if base_url.startswith("https://") else ""
        if clear:
            return ("Set-Cookie", f"tv_access_token=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{secure_flag}")
        safe_tok = re.sub(r"[^A-Za-z0-9._-]", "", str(token or ""))
        return ("Set-Cookie", f"tv_access_token={safe_tok}; Path=/; Max-Age=3600; HttpOnly; SameSite=Lax{secure_flag}")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        user = self._authenticate_or_reject("GET", path)
        if user is None:
            return
        self._current_user = user

        with user_scope(user["id"]):
            self._handle_get(path, qs, user)

    def _handle_get(self, path: str, qs: Dict[str, List[str]], user: Dict[str, Any]) -> None:
        try:
            if path == "/healthz":
                conn = get_connection()
                conn.execute("SELECT 1").fetchone()
                return self._send_json(HTTPStatus.OK, {"status": "ok"})

            if path == "/privacy":
                return self._send_bytes(
                    HTTPStatus.OK,
                    "text/html; charset=utf-8",
                    _render_legal_page(
                        "Privacy Policy",
                        "<p>SellEverything is a private invite-only multi-marketplace inventory management studio.</p>"
                        "<p><strong>Data we store:</strong> Your authentication email/ID (via Supabase Auth), your private inventory listings, "
                        "shipping preferences, and encrypted marketplace API tokens solely to synchronize your own listings across marketplaces you connect.</p>"
                        "<p><strong>Data deletion:</strong> You may disconnect any marketplace or request full account deletion at any time by contacting the instance administrator.</p>",
                    ),
                )

            if path == "/terms":
                return self._send_bytes(
                    HTTPStatus.OK,
                    "text/html; charset=utf-8",
                    _render_legal_page(
                        "Terms of Service",
                        "<p>SellEverything is provided to invited beta users on an as-is basis for managing personal inventory across supported marketplaces.</p>"
                        "<p>You are responsible for compliance with the seller terms and policies of Reverb, eBay, Etsy, Depop, Facebook Marketplace, and any other channel you connect.</p>",
                    ),
                )

            if path == "/api/auth/config":
                return self._send_json(HTTPStatus.OK, get_public_auth_config())

            if path == "/api/auth/me":
                return self._send_json(
                    HTTPStatus.OK,
                    {
                        "user": {
                            "id": user.get("id"),
                            "email": user.get("email"),
                            "display_name": user.get("display_name"),
                            "role": user.get("role"),
                        },
                        "auth": get_public_auth_config(),
                    },
                )

            if path == "/api/auth/tokens":
                return self._send_json(HTTPStatus.OK, {"tokens": list_user_api_tokens()})

            if path == "/api/admin/invites":
                self._require_admin(user)
                return self._send_json(
                    HTTPStatus.OK,
                    {
                        "invites": list_invited_emails(),
                        "users": list_registered_users(),
                    },
                )

            if path == "/api/webhooks/ebay/account-deletion":
                challenge_code = qs.get("challenge_code", [""])[0].strip()
                if not challenge_code:
                    return self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Missing challenge_code parameter."})
                verification_token = str(get_app_settings(user_id=DEFAULT_USER_ID).get("ebay_verification_token") or "").strip()
                if not verification_token:
                    return self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "eBay verification token not configured."})
                endpoint_url = (
                    os.environ.get("EBAY_DELETION_ENDPOINT_URL", "").strip()
                    or f"{_resolve_public_base_url(self.headers)}/api/webhooks/ebay/account-deletion"
                )
                digest = hashlib.sha256(
                    f"{challenge_code}{verification_token}{endpoint_url}".encode("utf-8")
                ).hexdigest()
                log_sync_event(
                    "ebay_deletion_challenge_verified",
                    f"Answered eBay Marketplace Account Deletion challenge for {endpoint_url}",
                    marketplace_id="ebay",
                    details={"endpoint": endpoint_url},
                )
                return self._send_json(HTTPStatus.OK, {"challengeResponse": digest})

            if path == "/api/state":
                return self._send_json(HTTPStatus.OK, build_dashboard_state(current_user=user))

            if path == "/api/settings":
                return self._send_json(HTTPStatus.OK, {"settings": get_app_settings()})

            if path == "/api/folders":
                return self._send_json(HTTPStatus.OK, {"folders": list_folders()})

            if path == "/api/community/state":
                return self._send_json(HTTPStatus.OK, build_community_state())

            m_citem = re.fullmatch(r"/api/community/items/([^/]+)/groups", path)
            if m_citem:
                iid = m_citem.group(1)
                conn = get_connection()
                irow = conn.execute(
                    "SELECT * FROM items WHERE id = ? AND user_id = ?",
                    (iid, get_active_user_id()),
                ).fetchone()
                if not irow:
                    return self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Item {iid} not found."})
                item = row_to_dict(irow)
                grps = list_community_groups_for_item(iid)
                resolved = resolve_all_marketplace_prices(iid)
                app_cfg = get_app_settings()
                drafts = [
                    build_community_post_draft(
                        item,
                        g,
                        float(resolved.get("reddit_bst" if g["platform"] == "reddit" else "facebook_groups") or item["base_price"]),
                        origin_zip=item.get("origin_zip") or app_cfg.get("origin_zip") or "",
                    )
                    for g in grps
                ]
                return self._send_json(HTTPStatus.OK, {"item_id": iid, "groups": grps, "drafts": drafts})

            if path == "/api/spellcheck/dictionary":
                return self._send_json(HTTPStatus.OK, {"words": list_user_dictionary_words()})

            if path == "/api/facebook-personal/pending-actions":
                status_filter = qs.get("status", ["pending"])[0].strip().lower() or "pending"
                if status_filter not in ("pending", "completed", "dismissed", "all"):
                    status_filter = "pending"
                actions = list_fb_pending_actions(status=status_filter)
                return self._send_json(HTTPStatus.OK, {"actions": actions, "count": len(actions)})

            if path == "/api/settings/etsy-profiles":
                return self._send_json(
                    HTTPStatus.OK,
                    {
                        "profiles": list_etsy_shipping_profiles(),
                        "selected_profile_id": get_app_settings().get("etsy_shipping_profile_id", ""),
                    },
                )

            if path == "/api/export/sweetwater-gx.csv":
                raw_ids = qs.get("item_ids", [""])[0]
                item_ids = [s.strip() for s in raw_ids.split(",") if s.strip()] if raw_ids else None
                include_oos = qs.get("include_out_of_stock", ["0"])[0].lower() in ("1", "true", "yes")
                exp = export_sweetwater_gx_csv(item_ids=item_ids, include_out_of_stock=include_oos)
                raw = exp["csv_text"].encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Content-Disposition", f'attachment; filename="{exp["filename"]}"')
                self.send_header("X-Export-Count", str(exp["exported_count"]))
                self.send_header("X-Export-Truncated", "1" if exp["truncated"] else "0")
                matched_hdr = "; ".join(exp.get("matched_categories") or [])[:500]
                matched_hdr = re.sub(r"[\r\n]+", " ", matched_hdr).encode("ascii", "ignore").decode("ascii").strip()
                if matched_hdr:
                    self.send_header("X-Matched-Categories", matched_hdr)
                self.end_headers()
                self.wfile.write(raw)
                return

            m = re.fullmatch(r"/api/export/([a-z0-9_-]+)\.(csv|json)", path)
            if m:
                mp_id, fmt = m.group(1), m.group(2)
                raw_ids = qs.get("item_ids", [""])[0]
                item_ids = [s.strip() for s in raw_ids.split(",") if s.strip()] if raw_ids else None
                include_oos = qs.get("include_out_of_stock", ["0"])[0].lower() in ("1", "true", "yes")
                exp = export_marketplace_listings(
                    marketplace_id=mp_id,
                    fmt=fmt,
                    item_ids=item_ids,
                    include_out_of_stock=include_oos,
                )
                raw = exp["content_text"].encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", exp["content_type"])
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Content-Disposition", f'attachment; filename="{exp["filename"]}"')
                self.send_header("X-Export-Count", str(exp["exported_count"]))
                self.send_header("X-Export-Truncated", "1" if exp["truncated"] else "0")
                matched_hdr = "; ".join(exp.get("matched_categories") or [])[:500]
                matched_hdr = re.sub(r"[\r\n]+", " ", matched_hdr).encode("ascii", "ignore").decode("ascii").strip()
                if matched_hdr:
                    self.send_header("X-Matched-Categories", matched_hdr)
                self.end_headers()
                self.wfile.write(raw)
                return

            if path in ("/api/extensions/sellanything-extension.zip", "/api/extensions/fb-marketplace-autofill.zip"):
                raw_zip = build_fb_autofill_extension_zip()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(len(raw_zip)))
                self.send_header(
                    "Content-Disposition",
                    'attachment; filename="sellanything-extension.zip"',
                )
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw_zip)
                return

            m = re.fullmatch(r"/api/items/([^/]+)/photos\.zip", path)
            if m:
                try:
                    zres = build_item_photos_zip(item_id=m.group(1))
                except KeyError as exc:
                    return self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except RuntimeError as exc:
                    return self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
                raw_zip = zres["zip_bytes"]
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(len(raw_zip)))
                self.send_header("Content-Disposition", f'attachment; filename="{zres["filename"]}"')
                self.send_header("X-Photo-Count", str(zres["photo_count"]))
                self.send_header("X-Photo-Failed", str(zres["failed_count"]))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw_zip)
                return

            m = re.fullmatch(r"/api/oauth/([^/]+)/callback", path)
            if m:
                code = qs.get("code", [""])[0]
                state_tok = qs.get("state", [""])[0]
                err = qs.get("error", [""])[0]
                if err:
                    safe_err = html.escape(err)
                    html_err = f"<html><body style='font-family:sans-serif;padding:24px'><h2>OAuth Cancelled/Failed: {safe_err}</h2><p>You can close this window.</p></body></html>"
                    return self._send_bytes(HTTPStatus.BAD_REQUEST, "text/html; charset=utf-8", html_err.encode("utf-8"))
                try:
                    auth_res = exchange_oauth_code(state_tok, code)
                except MarketplaceAuthError as exc:
                    safe_msg = html.escape(str(exc))
                    html_fail = (
                        "<html><body style='font-family:Inter,system-ui,sans-serif;padding:32px;background:#121212;color:#ededed'>"
                        "<h2 style='color:#f87171'>OAuth Verification Failed</h2>"
                        f"<p>{safe_msg}</p>"
                        "<p><a href='/' style='color:#3ecf8e'>Return to SellEverything</a></p></body></html>"
                    )
                    return self._send_bytes(HTTPStatus.UNAUTHORIZED, "text/html; charset=utf-8", html_fail.encode("utf-8"))
                safe_mp = html.escape(str(auth_res["marketplace_id"]))
                safe_label = html.escape(str(auth_res["account_label"]))
                html_ok = (
                    "<html><body style='font-family:Inter,system-ui,sans-serif;padding:32px;background:#121212;color:#ededed'>"
                    f"<h2 style='color:#3ecf8e'>Connected {safe_mp}!</h2>"
                    f"<p>Signed in as <strong>{safe_label}</strong>. Portal open.</p>"
                    "<script>if(window.opener){window.opener.postMessage({type:'oauth_complete'},'*');window.close();}</script>"
                    "<p><a href='/' style='color:#3ecf8e'>Return to SellEverything</a></p></body></html>"
                )
                return self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", html_ok.encode("utf-8"))

            m = re.fullmatch(r"/api/marketplaces/([^/]+)/disclosure", path)
            if m:
                mp_id = m.group(1)
                price = float(qs.get("price", ["500"])[0])
                shipping = float(qs.get("shipping", ["35"])[0])
                category = qs.get("category", ["Electric Guitars"])[0]
                return self._send_json(
                    HTTPStatus.OK,
                    get_marketplace_fee_disclosure(mp_id, sample_price=price, sample_shipping=shipping, category=category),
                )

            m = re.fullmatch(r"/api/orders/([^/]+)/materials/(label|insert|receipt|email)\.(pdf|html|eml)", path)
            if m:
                order_id, kind, ext = m.group(1), m.group(2), m.group(3)
                uid = get_active_user_id()
                conn = get_connection()
                ord_row = conn.execute(
                    "SELECT * FROM orders WHERE id = ? AND user_id = ?",
                    (order_id, uid),
                ).fetchone()
                if not ord_row:
                    return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Order not found"})
                order = row_to_dict(ord_row)
                order["marketplace_fee_breakdown"] = json.loads(order.pop("marketplace_fee_breakdown_json") or "{}")
                item_row = (
                    conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (order["item_id"], uid)).fetchone()
                    if order.get("item_id")
                    else None
                )
                item = row_to_dict(item_row) if item_row else json.loads(order.get("item_snapshot_json") or "{}")
                if not item:
                    item = {
                        "title": order.get("item_title_snapshot") or "Musical Gear",
                        "sku": order.get("item_sku_snapshot") or "DELETED",
                        "condition": "Used",
                        "category": "Electric Guitars",
                        "serial_number": "N/A",
                        "weight_lbs": 10.0,
                    }
                mp = row_to_dict(conn.execute("SELECT * FROM marketplaces WHERE id = ?", (order["marketplace_id"],)).fetchone())

                if ext == "pdf" and kind in ("label", "insert", "receipt"):
                    pdf_path = Path(order[f"{kind}_pdf_path"])
                    return self._send_bytes(
                        HTTPStatus.OK,
                        "application/pdf",
                        pdf_path.read_bytes(),
                        filename=f"{order['order_number']}_{kind}.pdf",
                    )
                if ext == "eml" and kind == "email":
                    eml_path = Path(order["email_eml_path"])
                    return self._send_bytes(
                        HTTPStatus.OK,
                        "message/rfc822",
                        eml_path.read_bytes(),
                        filename=f"{order['order_number']}_receipt.eml",
                    )
                if ext == "html":
                    html_doc = render_printable_html(kind, order, item, mp["name"])
                    return self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", html_doc.encode("utf-8"))

            if path == "/favicon.ico":
                self.send_response(HTTPStatus.NO_CONTENT)
                self.end_headers()
                return

            # Static files
            rel = "index.html" if path == "/" else path.lstrip("/")
            target = (STATIC_DIR / rel).resolve()
            if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
                return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            raw_bytes = target.read_bytes()
            if rel == "index.html":
                html_text = raw_bytes.decode("utf-8")
                for asset in ("styles.css", "app.js"):
                    asset_path = STATIC_DIR / asset
                    if asset_path.is_file():
                        digest = hashlib.sha256(asset_path.read_bytes()).hexdigest()[:10]
                        html_text = html_text.replace(f'"/{asset}"', f'"/{asset}?v={digest}"')
                raw_bytes = html_text.encode("utf-8")
            ctype, _ = mimetypes.guess_type(str(target))
            return self._send_bytes(HTTPStatus.OK, ctype or "application/octet-stream", raw_bytes)

        except AdminRequiredError as exc:
            return self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
        except AuthRequiredError as exc:
            return self._send_json(HTTPStatus.UNAUTHORIZED, {"error": str(exc)})
        except InviteOnlyAccessError as exc:
            return self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc), "code": "invite_only"})
        except ValueError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        user = self._authenticate_or_reject("POST", path)
        if user is None:
            return
        self._current_user = user

        with user_scope(user["id"]):
            self._handle_post(path, user)

    def _handle_post(self, path: str, user: Dict[str, Any]) -> None:
        try:
            body = self._read_json()

            if path == "/api/auth/session-cookie":
                raw_token = str(body.get("access_token") or "").strip()
                if not raw_token:
                    auth_hdr = str(self.headers.get("Authorization") or "").strip()
                    if auth_hdr.lower().startswith("bearer "):
                        raw_token = auth_hdr[7:].strip()
                if is_supabase_auth_enabled():
                    verified_user = authenticate_request({"Authorization": f"Bearer {raw_token}"})
                    return self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "user": {
                                "id": verified_user.get("id"),
                                "email": verified_user.get("email"),
                                "display_name": verified_user.get("display_name"),
                                "role": verified_user.get("role"),
                            },
                        },
                        extra_headers=[self._session_cookie_header(raw_token)],
                    )
                return self._send_json(HTTPStatus.OK, {"ok": True, "user": user})

            if path == "/api/auth/logout":
                return self._send_json(
                    HTTPStatus.OK,
                    {"ok": True},
                    extra_headers=[self._session_cookie_header("", clear=True)],
                )

            if path == "/api/auth/tokens":
                created = create_user_api_token(label=str(body.get("label") or "Chrome Extension"))
                return self._send_json(
                    HTTPStatus.CREATED,
                    {"token": created, "tokens": list_user_api_tokens()},
                )

            if path == "/api/admin/invites":
                self._require_admin(user)
                invite = add_invited_email(
                    email=str(body.get("email") or ""),
                    role=str(body.get("role") or "user"),
                    invited_by=str(user.get("email") or "admin"),
                    note=str(body.get("note") or ""),
                )
                return self._send_json(
                    HTTPStatus.CREATED,
                    {"invite": invite, "invites": list_invited_emails(), "users": list_registered_users()},
                )

            if path == "/api/webhooks/facebook/data-deletion":
                conf_code = f"tv-fbdel-{uuid.uuid4().hex[:10]}"
                status_url = f"{_resolve_public_base_url(self.headers)}/privacy?deletion_code={conf_code}"
                log_sync_event(
                    "facebook_data_deletion_received",
                    f"Acknowledged Facebook data deletion callback ({conf_code})",
                    marketplace_id="facebook",
                    details={"confirmation_code": conf_code},
                )
                return self._send_json(
                    HTTPStatus.OK,
                    {"url": status_url, "confirmation_code": conf_code},
                )

            if path == "/api/webhooks/ebay/account-deletion":
                meta = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
                notif = body.get("notification") if isinstance(body.get("notification"), dict) else {}
                data = notif.get("data") if isinstance(notif.get("data"), dict) else {}
                topic = str(meta.get("topic") or "MARKETPLACE_ACCOUNT_DELETION")
                notif_id = str(notif.get("notificationId") or "")
                username = str(data.get("username") or "").strip()
                redacted = 0
                if username and topic == "MARKETPLACE_ACCOUNT_DELETION":
                    conn = get_connection()
                    cur = conn.execute(
                        """
                        UPDATE orders
                        SET buyer_name = '[REDACTED]',
                            buyer_email = 'redacted@deleted.local',
                            ship_street = '[REDACTED]'
                        WHERE marketplace_id = 'ebay' AND LOWER(buyer_name) = LOWER(?)
                        """,
                        (username,),
                    )
                    redacted = cur.rowcount
                log_sync_event(
                    "ebay_account_deletion_received",
                    f"Acknowledged eBay {topic} notification ({notif_id or 'test'}; redacted {redacted} order record(s)).",
                    marketplace_id="ebay",
                    details={"topic": topic, "notification_id": notif_id, "redacted_orders": redacted},
                )
                return self._send_json(
                    HTTPStatus.OK,
                    {"status": "acknowledged", "topic": topic, "notification_id": notif_id, "redacted_orders": redacted},
                )

            m = re.fullmatch(r"/api/marketplaces/([^/]+)/toggle", path)
            if m:
                mp_id = m.group(1)
                res = toggle_marketplace(
                    mp_id,
                    enabled=bool(body.get("enabled")),
                    accepted_fee_disclosure=bool(body.get("accepted_fee_disclosure", False)),
                    payout_mode=body.get("payout_mode"),
                )
                return self._send_json(HTTPStatus.OK, {"marketplace": res, "state": build_dashboard_state()})

            if path == "/api/items":
                item = create_item_record(body)
                return self._send_json(HTTPStatus.CREATED, {"item": item, "state": build_dashboard_state()})

            m = re.fullmatch(r"/api/marketplaces/([^/]+)/auth", path)
            if m:
                auth_res = save_and_verify_credentials(m.group(1), body)
                return self._send_json(HTTPStatus.OK, {"auth": auth_res, "state": build_dashboard_state()})

            m = re.fullmatch(r"/api/oauth/([^/]+)/start", path)
            if m:
                mp_id = m.group(1)
                default_cb = f"{_resolve_public_base_url(self.headers)}/api/oauth/{mp_id}/callback"
                url = build_oauth_authorize_url(
                    marketplace_id=mp_id,
                    client_id=body["client_id"],
                    client_secret=body.get("client_secret", ""),
                    redirect_uri=body.get("redirect_uri") or default_cb,
                    use_sandbox=bool(body.get("use_sandbox", False)),
                )
                return self._send_json(HTTPStatus.OK, {"authorize_url": url})

            if path == "/api/import/preview":
                preview = preview_marketplace_import(
                    marketplace_id=body["marketplace_id"],
                    custom_listings=body.get("custom_listings"),
                    raw_export_text=body.get("raw_export_text"),
                )
                return self._send_json(HTTPStatus.OK, preview)

            if path == "/api/import/commit":
                res = commit_marketplace_import(
                    marketplace_id=body["marketplace_id"],
                    decisions=body.get("decisions", []),
                )
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state()})

            if path == "/api/folders":
                folder = create_folder(
                    name=body.get("name", ""),
                    icon=body.get("icon", "folder"),
                    color=body.get("color", "#0f766e"),
                )
                return self._send_json(HTTPStatus.CREATED, {"folder": folder, "state": build_dashboard_state()})

            if path == "/api/spellcheck":
                fields = body.get("fields") if isinstance(body.get("fields"), dict) else {}
                context = body.get("context") if isinstance(body.get("context"), dict) else {}
                res = spellcheck_listing_fields(fields, context=context)
                return self._send_json(HTTPStatus.OK, res)

            if path == "/api/spellcheck/dictionary":
                words = add_user_dictionary_word(str(body.get("word") or ""))
                return self._send_json(HTTPStatus.CREATED, {"words": words})

            if path == "/api/inventory/move-folder":
                res = move_items_to_folder(
                    item_ids=body.get("item_ids", []),
                    folder_id=body.get("folder_id"),
                )
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state()})

            if path == "/api/inventory/delete":
                res = delete_inventory(
                    scope=body["scope"],
                    sku=body.get("sku"),
                    skus=body.get("skus"),
                    category=body.get("category"),
                    confirm_acknowledged=bool(body.get("confirm_acknowledged", False)),
                    confirm_phrase=str(body.get("confirm_phrase") or ""),
                    delist_remote=bool(body.get("delist_remote", False)),
                )
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state()})

            if path == "/api/inventory/bulk-edit":
                item_ids = body.get("item_ids", [])
                res = bulk_update_items(
                    item_ids=item_ids,
                    updates=body.get("updates", {}),
                )
                synced_all = []
                errors_all = []
                for iid in item_ids:
                    ls = sync_item_live_channels(iid)
                    synced_all.extend(ls.get("synced") or [])
                    errors_all.extend(ls.get("errors") or [])
                return self._send_json(
                    HTTPStatus.OK,
                    {
                        **res,
                        "live_sync": {
                            "synced_count": len(synced_all),
                            "error_count": len(errors_all),
                            "synced": synced_all,
                            "errors": errors_all,
                        },
                        "state": build_dashboard_state(),
                    },
                )

            if path == "/api/inventory/publish":
                res = bulk_publish_items_to_marketplace(
                    item_ids=body.get("item_ids", []),
                    marketplace_id=body["marketplace_id"],
                    activate=bool(body.get("activate", False)),
                )
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state()})

            if path == "/api/inventory/activate-etsy-drafts":
                res = bulk_activate_etsy_drafts(item_ids=body.get("item_ids", []))
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state()})

            if path == "/api/inventory/activate-ebay-drafts":
                res = bulk_activate_ebay_drafts(item_ids=body.get("item_ids", []))
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state()})

            m = re.fullmatch(r"/api/items/([^/]+)/publish/([^/]+)", path)
            if m:
                res = publish_item_to_marketplace(
                    item_id=m.group(1),
                    marketplace_id=m.group(2),
                    activate=bool(body.get("activate", False)),
                )
                return self._send_json(HTTPStatus.OK, {"result": res, "state": build_dashboard_state()})

            m = re.fullmatch(r"/api/items/([^/]+)/activate/etsy", path)
            if m:
                res = activate_etsy_draft(item_id=m.group(1))
                return self._send_json(HTTPStatus.OK, {"result": res, "state": build_dashboard_state()})

            m = re.fullmatch(r"/api/items/([^/]+)/activate/ebay", path)
            if m:
                res = activate_ebay_draft(item_id=m.group(1))
                return self._send_json(HTTPStatus.OK, {"result": res, "state": build_dashboard_state()})

            if path == "/api/facebook-personal/bulk-sync-links":
                dry_run = bool(body.get("dry_run", False))
                res = bulk_sync_facebook_personal_listings(
                    listings=body.get("listings") or [],
                    dry_run=dry_run,
                    include_inactive=bool(body.get("include_inactive", False)),
                )
                payload: Dict[str, Any] = {"result": res}
                if not dry_run:
                    payload["state"] = build_dashboard_state()
                return self._send_json(HTTPStatus.OK, payload)

            if path == "/api/facebook-personal/pending-actions/resolve-batch":
                res = resolve_fb_pending_actions_batch(
                    action_ids=body.get("ids") or body.get("action_ids") or [],
                    status=str(body.get("status") or "completed"),
                )
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state()})

            m = re.fullmatch(r"/api/facebook-personal/pending-actions/([^/]+)/resolve", path)
            if m:
                act = resolve_fb_pending_action(
                    action_id=m.group(1),
                    status=str(body.get("status") or "completed"),
                )
                return self._send_json(HTTPStatus.OK, {"action": act, "state": build_dashboard_state()})

            m = re.fullmatch(r"/api/items/([^/]+)/facebook-personal/mark-live", path)
            if m:
                res = mark_facebook_personal_listing(
                    item_id=m.group(1),
                    listing_url=str(body.get("listing_url") or ""),
                    clear=bool(body.get("clear", False)),
                )
                return self._send_json(HTTPStatus.OK, {"result": res, "state": build_dashboard_state()})

            m = re.fullmatch(r"/api/items/([^/]+)/sync-live(?:/([^/]+))?", path)
            if m:
                sync_res = sync_item_live_channels(
                    item_id=m.group(1),
                    marketplace_id=m.group(2),
                )
                return self._send_json(HTTPStatus.OK, {"live_sync": sync_res, "state": build_dashboard_state()})

            m = re.fullmatch(r"/api/items/([^/]+)/simulate-external-edit", path)
            if m:
                if not get_app_settings().get("qa_debug_mode"):
                    return self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "Sim Edit requires Administrator QA / Testing / Debug Mode enabled in Settings."},
                    )
                item_id = m.group(1)
                res = simulate_external_marketplace_edit(
                    item_id=item_id,
                    marketplace_id=body["marketplace_id"],
                    updates=body.get("updates", {}),
                )
                polled = []
                if body.get("poll_immediately", True):
                    polled = poll_marketplaces_for_attribute_changes()
                return self._send_json(HTTPStatus.OK, {"queued": res, "polled": polled, "state": build_dashboard_state()})

            if path == "/api/poller/run":
                token_refresh = refresh_expiring_oauth_tokens()
                detected = poll_marketplaces_for_attribute_changes() if get_app_settings().get("qa_debug_mode") else []
                expired = expire_stale_cart_reservations()
                live_orders = poll_live_marketplace_orders()
                ebay_offers = refresh_ebay_eligible_offers()
                return self._send_json(
                    HTTPStatus.OK,
                    {
                        "token_refresh": token_refresh,
                        "attribute_changes": detected,
                        "expired_holds": expired,
                        "live_orders": live_orders,
                        "ebay_offers": ebay_offers,
                        "state": build_dashboard_state(),
                    },
                )

            if path == "/api/pricing/global-channel":
                res = apply_global_channel_pricing_rule(
                    marketplace_id=str(body["marketplace_id"]),
                    pricing_mode=str(body["pricing_mode"]),
                    percent_of_ref=float(body["percent_of_ref"]) if body.get("percent_of_ref") not in (None, "") else None,
                    ref_marketplace_id=body.get("ref_marketplace_id"),
                )
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state(current_user=user)})

            if path == "/api/offers/dispatch":
                res = dispatch_offer_or_price_drop(
                    item_id=body["item_id"],
                    marketplace_id=body["marketplace_id"],
                    action_type=body["action_type"],
                    discount_pct=float(body["discount_pct"]) if body.get("discount_pct") not in (None, "") else None,
                    new_price=float(body["new_price"]) if body.get("new_price") not in (None, "") else None,
                    message=str(body.get("message") or "Thanks for watching! Here is a special offer on this item."),
                )
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state()})

            if path == "/api/offers/engagement":
                if not get_app_settings().get("qa_debug_mode"):
                    return self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "Manual engagement overrides require Administrator QA / Testing / Debug Mode enabled in Settings."},
                    )
                res = update_listing_engagement(
                    item_id=body["item_id"],
                    marketplace_id=body["marketplace_id"],
                    watchers_count=body.get("watchers_count"),
                    views_count=body.get("views_count"),
                    ebay_eligible_buyers=body.get("ebay_eligible_buyers"),
                    days_listed_override=body.get("days_listed_override"),
                    hours_since_price_change_override=body.get("hours_since_price_change_override"),
                )
                return self._send_json(HTTPStatus.OK, {"listing": res, "state": build_dashboard_state()})

            if path == "/api/inventory/cart-hold":
                res = reserve_cart_item(
                    item_id=body["item_id"],
                    marketplace_id=body["marketplace_id"],
                    buyer_session=body.get("buyer_session") or f"session-{uuid.uuid4().hex[:6]}",
                    quantity=int(body.get("quantity") or 1),
                    grace_seconds=int(body.get("grace_seconds") or CART_GRACE_PERIOD_SECONDS),
                )
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state()})

            m = re.fullmatch(r"/api/inventory/cart-hold/([^/]+)/release", path)
            if m:
                res = release_cart_reservation(m.group(1), reason="released")
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state()})

            m = re.fullmatch(r"/api/inventory/cart-hold/([^/]+)/fast-forward", path)
            if m:
                if not get_app_settings().get("qa_debug_mode"):
                    return self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "Fast-forward hold expiry requires Administrator QA / Testing / Debug Mode enabled in Settings."},
                    )
                res = fast_forward_reservation(m.group(1), seconds=int(body.get("seconds") or 3600))
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state()})

            if path == "/api/settings/sync-etsy":
                sync_res = sync_etsy_shipping_and_policies(
                    apply_to_etsy_listings=bool(body.get("apply_to_etsy_listings")),
                )
                return self._send_json(HTTPStatus.OK, {"etsy_sync": sync_res, "state": build_dashboard_state()})

            if path == "/api/shipping/compare":
                default_zip = str(get_app_settings().get("origin_zip") or "37203")
                res = compare_shipping_options(
                    weight_lbs=float(body.get("weight_lbs", 10.0)),
                    length_in=float(body.get("length_in", 44.0)),
                    width_in=float(body.get("width_in", 17.0)),
                    height_in=float(body.get("height_in", 6.0)),
                    origin_zip=str(body.get("origin_zip") or default_zip),
                    dest_zip=str(body.get("dest_zip", "90210")),
                    marketplace_id=str(body.get("marketplace_id", "reverb")),
                    declared_value=float(body.get("declared_value", 500.0)),
                    easypost_api_key=get_decrypted_easypost_api_key(),
                )
                return self._send_json(HTTPStatus.OK, res)

            if path == "/api/orders":
                order = create_order_and_materials(body)
                return self._send_json(HTTPStatus.CREATED, {"order": order, "state": build_dashboard_state()})

            m_ship = re.fullmatch(r"/api/orders/([^/]+)/ship", path)
            if m_ship:
                res = mark_order_shipped(m_ship.group(1), body)
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state(current_user=user)})

            if path == "/api/community/discover":
                cat = str(body.get("category") or "").strip()
                if not cat:
                    raise ValueError("category is required.")
                if bool(body.get("sync", False)):
                    res = discover_communities_for_category(cat)
                else:
                    res = trigger_category_discovery_async(cat, force=bool(body.get("force", True)))
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state(current_user=user)})

            if path == "/api/community/groups":
                grp = add_custom_community_group(body)
                return self._send_json(HTTPStatus.CREATED, {"group": grp, "state": build_dashboard_state(current_user=user)})

            if path == "/api/community/posts":
                res = create_or_publish_community_post(body["item_id"], body["group_id"], body)
                return self._send_json(HTTPStatus.CREATED, {**res, "state": build_dashboard_state(current_user=user)})

            if path == "/api/community/messages/ingest":
                if isinstance(body.get("messages"), list):
                    results = [ingest_community_message(m) for m in body["messages"][:100]]
                    ingested_cnt = sum(1 for r in results if r.get("ingested"))
                    return self._send_json(
                        HTTPStatus.OK,
                        {"ingested_count": ingested_cnt, "results": results, "state": build_dashboard_state(current_user=user)},
                    )
                res = ingest_community_message(body)
                return self._send_json(HTTPStatus.CREATED, {**res, "state": build_dashboard_state(current_user=user)})

            if path == "/api/community/messages/sync":
                res = poll_reddit_bst_messages()
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state(current_user=user)})

            m_cacc = re.fullmatch(r"/api/community/messages/([^/]+)/accept-offer", path)
            if m_cacc:
                res = accept_community_offer(m_cacc.group(1), body)
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state(current_user=user)})

            m_cdec = re.fullmatch(r"/api/community/messages/([^/]+)/decline-offer", path)
            if m_cdec:
                res = decline_community_offer(m_cdec.group(1))
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state(current_user=user)})

            return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})

        except AdminRequiredError as exc:
            return self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
        except AuthRequiredError as exc:
            return self._send_json(HTTPStatus.UNAUTHORIZED, {"error": str(exc), "code": "auth_required"})
        except InviteOnlyAccessError as exc:
            return self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc), "code": "invite_only"})
        except MarketplaceAuthError as exc:
            return self._send_json(HTTPStatus.UNAUTHORIZED, {"error": str(exc)})
        except PermissionError as exc:
            return self._send_json(HTTPStatus.PRECONDITION_REQUIRED, {"error": str(exc)})
        except (InsufficientInventoryError, ReservationStateError) as exc:
            return self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
        except (ValueError, CircularPricingError, KeyError) as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except LookupError as exc:
            return self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except Exception as exc:
            return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        user = self._authenticate_or_reject("DELETE", parsed.path)
        if user is None:
            return
        self._current_user = user
        with user_scope(user["id"]):
            self._handle_delete(parsed.path, user)

    def _handle_delete(self, path: str, user: Dict[str, Any]) -> None:
        try:
            m_tok = re.fullmatch(r"/api/auth/tokens/([^/]+)", path)
            if m_tok:
                res = revoke_user_api_token(m_tok.group(1))
                return self._send_json(HTTPStatus.OK, {**res, "tokens": list_user_api_tokens()})

            m_inv = re.fullmatch(r"/api/admin/invites/(.+)", path)
            if m_inv:
                self._require_admin(user)
                target_email = unquote(m_inv.group(1))
                res = remove_invited_email(target_email, acting_email=str(user.get("email") or ""))
                return self._send_json(
                    HTTPStatus.OK,
                    {**res, "invites": list_invited_emails(), "users": list_registered_users()},
                )

            m_folder = re.fullmatch(r"/api/folders/([^/]+)", path)
            if m_folder:
                res = delete_folder(m_folder.group(1))
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state(current_user=user)})

            m_cgrp = re.fullmatch(r"/api/community/groups/([^/]+)", path)
            if m_cgrp:
                res = delete_community_group(m_cgrp.group(1))
                return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state(current_user=user)})

            m_dict = re.fullmatch(r"/api/spellcheck/dictionary/(.+)", path)
            if m_dict:
                words = remove_user_dictionary_word(unquote(m_dict.group(1)))
                return self._send_json(HTTPStatus.OK, {"words": words})

            m = re.fullmatch(r"/api/marketplaces/([^/]+)/auth", path)
            if not m:
                return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})
            clear_marketplace_credentials(m.group(1))
            return self._send_json(HTTPStatus.OK, {"cleared": True, "state": build_dashboard_state(current_user=user)})
        except AdminRequiredError as exc:
            return self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
        except LookupError as exc:
            return self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except ValueError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_PATCH(self) -> None:
        parsed = urlparse(self.path)
        user = self._authenticate_or_reject("PATCH", parsed.path)
        if user is None:
            return
        self._current_user = user
        with user_scope(user["id"]):
            self._handle_patch(parsed.path, user)

    def _handle_patch(self, path: str, user: Dict[str, Any]) -> None:
        try:
            m_user = re.fullmatch(r"/api/admin/users/([^/]+)", path)
            if m_user:
                self._require_admin(user)
                body = self._read_json()
                updated_user = update_registered_user(
                    m_user.group(1),
                    role=body.get("role"),
                    is_active=body.get("is_active"),
                    acting_user_id=str(user.get("id") or ""),
                )
                return self._send_json(
                    HTTPStatus.OK,
                    {"user": updated_user, "invites": list_invited_emails(), "users": list_registered_users()},
                )

            m_folder = re.fullmatch(r"/api/folders/([^/]+)", path)
            if m_folder:
                body = self._read_json()
                folder = update_folder(
                    m_folder.group(1),
                    name=body.get("name"),
                    icon=body.get("icon"),
                    color=body.get("color"),
                )
                return self._send_json(HTTPStatus.OK, {"folder": folder, "state": build_dashboard_state(current_user=user)})

            m_cgrp = re.fullmatch(r"/api/community/groups/([^/]+)", path)
            if m_cgrp:
                body = self._read_json()
                grp = update_community_group(m_cgrp.group(1), body)
                return self._send_json(HTTPStatus.OK, {"group": grp, "state": build_dashboard_state(current_user=user)})

            m = re.fullmatch(r"/api/items/([^/]+)", path)
            if not m:
                return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})
            body = self._read_json()
            item_id = m.group(1)
            updated = update_item_attributes(item_id, body, source="app")
            if body.get("category"):
                try:
                    trigger_category_discovery_async(str(body["category"]), user_id=user["id"])
                except Exception:
                    pass
            has_non_folder = any(k != "folder_id" for k in body.keys())
            live_sync = sync_item_live_channels(item_id) if has_non_folder else {"synced_count": 0, "error_count": 0, "synced": [], "errors": []}
            return self._send_json(
                HTTPStatus.OK,
                {"item": updated, "live_sync": live_sync, "state": build_dashboard_state(current_user=user)},
            )
        except AdminRequiredError as exc:
            return self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
        except LookupError as exc:
            return self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except ValueError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        user = self._authenticate_or_reject("PUT", parsed.path)
        if user is None:
            return
        self._current_user = user
        with user_scope(user["id"]):
            self._handle_put(parsed.path, user)

    def _handle_put(self, path: str, user: Dict[str, Any]) -> None:
        if path == "/api/settings":
            try:
                body = self._read_json()
                saved = update_app_settings(
                    body,
                    apply_to_existing_items=bool(body.get("apply_to_existing_items")),
                    is_admin=(str(user.get("role") or "") == "admin"),
                )
                etsy_sync = None
                if body.get("sync_etsy"):
                    etsy_sync = sync_etsy_shipping_and_policies(
                        apply_to_etsy_listings=bool(body.get("apply_to_etsy_listings")),
                    )
                return self._send_json(
                    HTTPStatus.OK,
                    {"settings": saved, "etsy_sync": etsy_sync, "state": build_dashboard_state(current_user=user)},
                )
            except PermissionError as exc:
                return self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
            except MarketplaceAuthError as exc:
                return self._send_json(HTTPStatus.UNAUTHORIZED, {"error": str(exc)})
            except (ValueError, KeyError) as exc:
                return self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

        m = re.fullmatch(r"/api/items/([^/]+)/pricing/([^/]+)", path)
        if not m:
            return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})
        try:
            body = self._read_json()
            res = update_marketplace_pricing_rule(
                item_id=m.group(1),
                marketplace_id=m.group(2),
                pricing_mode=body["pricing_mode"],
                custom_price=float(body["custom_price"]) if body.get("custom_price") not in (None, "") else None,
                ref_marketplace_id=body.get("ref_marketplace_id"),
                percent_of_ref=float(body["percent_of_ref"]) if body.get("percent_of_ref") not in (None, "") else None,
            )
            return self._send_json(HTTPStatus.OK, {**res, "state": build_dashboard_state(current_user=user)})
        except (ValueError, CircularPricingError, KeyError) as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})


def start_background_workers(stop_event: threading.Event) -> threading.Thread:
    """Run periodic cart lease expiration, OAuth refresh, and per-tenant live marketplace polling."""

    def _loop() -> None:
        tick = 0
        while not stop_event.is_set():
            try:
                expire_stale_cart_reservations()
                if tick % 5 == 0:
                    refresh_expiring_oauth_tokens()
                    for uid in list_active_tenant_user_ids():
                        with user_scope(uid):
                            try:
                                if get_app_settings(user_id=uid).get("qa_debug_mode"):
                                    poll_marketplaces_for_attribute_changes(user_id=uid)
                                poll_live_marketplace_orders()
                                poll_reddit_bst_messages(user_id=uid)
                            except Exception:
                                pass
                if tick % 10 == 0:
                    for uid in list_active_tenant_user_ids():
                        with user_scope(uid):
                            try:
                                refresh_ebay_eligible_offers()
                            except Exception:
                                pass
            except Exception:
                pass
            tick += 1
            stop_event.wait(3.0)

    t = threading.Thread(target=_loop, name="crosslist-background-worker", daemon=True)
    t.start()
    return t


def run_server(port: int = 8765, host: str = "127.0.0.1") -> None:
    import signal

    init_db()
    stop_event = threading.Event()
    start_background_workers(stop_event)
    server = ThreadingHTTPServer((host, port), CrosslistRequestHandler)

    def _handle_sigterm(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _handle_sigterm)

    print(f"ToneVault Material 3 Gear Crosslister running at http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.server_close()


if __name__ == "__main__":
    bind_host = os.environ.get("HOST", "127.0.0.1").strip() or "127.0.0.1"
    bind_port = int(os.environ.get("PORT", "8765"))
    run_server(port=bind_port, host=bind_host)
