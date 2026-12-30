"""Live outbound inventory/price PUT sync and live order/awaiting-payment polling."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as xml_escape

from auth import get_active_user_id
from category_matcher import match_channel_category
from db import get_app_settings, get_connection, log_sync_event, row_to_dict
from marketplace_auth import (
    MarketplaceAuthError,
    _decrypt_cred_dict,
    _get_ssl_context,
    _http_request,
    refresh_marketplace_token,
)
from shipping_optimizer import (
    compute_boxed_dimensions,
    resolve_item_boxed_dimensions,
    validate_ebay_fulfillment_policy_for_item,
)


_SYNTHETIC_LOCAL_RE = re.compile(
    r"^(?:REV|EBY|EBA|ETS|DEP|FAC|BON|SWE|MER|POS|OFF)-[0-9A-F]{10}$"
)
_EBAY_TRANSIENT_HTTP_RE = re.compile(r"Upstream HTTP (?:429|500|502|503|504)\b")


def _is_synthetic_local_id(ext_id: str, marketplace_id: Optional[str] = None) -> bool:
    """Detect locally generated placeholder IDs (e.g. EBA-<10-hex> or *-PENDING) that do not exist remotely."""
    up = (ext_id or "").strip().upper()
    if not up or up.endswith("-PENDING"):
        return True
    if marketplace_id:
        mp = marketplace_id.strip().lower()
        if mp == "ebay":
            return bool(re.match(r"^(?:EBA|EBY)-[0-9A-F]{10}$", up))
        mp_prefix = f"{mp[:3].upper()}-"
        return bool(re.match(rf"^{re.escape(mp_prefix)}[0-9A-F]{{10}}$", up))
    return bool(_SYNTHETIC_LOCAL_RE.match(up))


def _is_published_ebay_item_id(ext_id: str) -> bool:
    """Return True only when ext_id is a real numeric eBay listing/Item ID (8-20 digits), not an inventory SKU."""
    return bool(re.fullmatch(r"\d{8,20}", str(ext_id or "").strip()))


def _is_ebay_listing_truly_live(ext_id: str, status: str, listing_url: str = "") -> bool:
    """Return True only when an eBay row is published live with a real numeric Item ID (not a SKU draft or /sh/lst/ link)."""
    if str(status or "").strip().lower() != "active":
        return False
    if not _is_published_ebay_item_id(ext_id):
        return False
    if "/sh/lst/" in str(listing_url or "").lower():
        return False
    return True


def _is_transient_ebay_error(exc: Exception) -> bool:
    """Return True for transient eBay Sell Inventory 5xx/429/errorId 25001 failures safe to retry on idempotent PUTs."""
    msg = str(exc or "")
    return bool(
        _EBAY_TRANSIENT_HTTP_RE.search(msg)
        or '"errorId":25001' in msg
        or "Core Inventory Service internal error" in msg
        or msg.startswith("Network error contacting ")
    )


def _ebay_inventory_put(
    url: str,
    headers: Dict[str, str],
    body: bytes,
    retry_delays: Tuple[float, ...] = (0.6, 1.5),
) -> Tuple[int, str]:
    """Execute an idempotent eBay Sell Inventory PUT with bounded backoff on transient 5xx/25001 errors."""
    last_exc: Optional[Exception] = None
    for attempt in range(len(retry_delays) + 1):
        try:
            return _http_request(url, method="PUT", headers=headers, body=body)
        except Exception as exc:
            last_exc = exc
            if attempt >= len(retry_delays) or not _is_transient_ebay_error(exc):
                raise
            time.sleep(retry_delays[attempt])
    assert last_exc is not None
    raise last_exc


def _build_ebay_inventory_item_body(
    item: Dict[str, Any],
    avail_qty: int,
    matched_cat: Dict[str, Any],
    image_urls: List[str],
) -> Dict[str, Any]:
    """Build an eBay Sell Inventory Item payload including boxed package dimensions, packageType, and Brand/Model/Type aspects."""
    boxed = resolve_item_boxed_dimensions(item)
    brand_val = str(item.get("brand") or "Unbranded").strip()[:65] or "Unbranded"
    model_val = str(item.get("model") or item["title"]).strip()[:65]
    mpn_val = (model_val or "Does Not Apply")[:65]
    type_val = matched_cat["category_name"].split(">")[-1].strip()[:65] or "Musical Equipment"
    cond_low = str(item.get("condition") or "").lower()
    ebay_cond = "FOR_PARTS_OR_NOT_WORKING" if ("poor" in cond_low or "parts" in cond_low) else "USED_EXCELLENT"
    aspects: Dict[str, List[str]] = {
        "Brand": [brand_val],
        "MPN": [mpn_val],
        "Type": [type_val],
    }
    if model_val:
        aspects["Model"] = [model_val]
    return {
        "availability": {"shipToLocationAvailability": {"quantity": avail_qty}},
        "condition": ebay_cond,
        "packageWeightAndSize": {
            # eBay's PACKAGE_THICK_ENVELOPE is the required enum for standard rectangular cardboard boxes
            # across USPS/UPS/FedEx calculated shipping (MAILING_BOX triggers eBay err:216305|MailingBoxes).
            "packageType": "PACKAGE_THICK_ENVELOPE",
            "dimensions": {
                "length": boxed["length_in"],
                "width": boxed["width_in"],
                "height": boxed["height_in"],
                "unit": "INCH",
            },
            "weight": {
                "value": boxed["weight_lbs"],
                "unit": "POUND",
            },
        },
        "product": {
            "title": str(item["title"])[:80],
            "description": str(item.get("description") or item["title"]),
            "brand": brand_val,
            "mpn": mpn_val,
            "aspects": aspects,
            "imageUrls": image_urls[:12],
        },
    }


def _depop_product_path(external_listing_id: str) -> str:
    """Resolve Depop Selling API product path by numeric product_id or URL slug."""
    ext = str(external_listing_id).strip()
    if ext.isdigit():
        return f"by-product-id/{urllib.parse.quote(ext)}"
    return f"by-slug/{urllib.parse.quote(ext)}"


def is_demo_item(
    item_id: Optional[str] = None,
    marketplace_id: Optional[str] = None,
    external_listing_id: str = "",
    sku: str = "",
    db_path: Optional[Path] = None,
) -> bool:
    """Return True if the target item is flagged is_demo=1 in SQLite (gated from all live marketplace pushes)."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    if item_id:
        row = conn.execute("SELECT is_demo FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
        if row and int(row["is_demo"] or 0) == 1:
            return True
    if marketplace_id and external_listing_id:
        row = conn.execute(
            """
            SELECT i.is_demo FROM items i
            JOIN item_marketplace_listings l ON l.item_id = i.id
            WHERE i.user_id = ? AND l.marketplace_id = ? AND l.external_listing_id = ?
            """,
            (uid, marketplace_id, str(external_listing_id)),
        ).fetchone()
        if row and int(row["is_demo"] or 0) == 1:
            return True
    if sku:
        row = conn.execute(
            "SELECT is_demo FROM items WHERE user_id = ? AND LOWER(sku) = LOWER(?)",
            (uid, sku.strip()),
        ).fetchone()
        if row and int(row["is_demo"] or 0) == 1:
            return True
    return False


def _get_live_cred(marketplace_id: str, db_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    from marketplaces import get_user_marketplace

    uid = get_active_user_id()
    conn = get_connection(db_path)
    mp = get_user_marketplace(marketplace_id, db_path=db_path, user_id=uid)
    if not mp or not mp["enabled"]:
        return None
    cred = conn.execute(
        "SELECT * FROM marketplace_credentials WHERE user_id = ? AND marketplace_id = ? AND verified_at IS NOT NULL",
        (uid, marketplace_id),
    ).fetchone()
    if not cred:
        return None
    d = _decrypt_cred_dict(row_to_dict(cred))
    if d.get("refresh_token"):
        try:
            refreshed = refresh_marketplace_token(marketplace_id, db_path=db_path, user_id=uid)
            if refreshed:
                d = refreshed
        except Exception as exc:
            log_sync_event(
                "oauth_token_refresh_error",
                f"Auto-refresh before live {marketplace_id} call failed: {exc}",
                marketplace_id=marketplace_id,
                db_path=db_path,
                user_id=uid,
            )
    if not (d.get("access_token") or d.get("api_key")):
        return None
    return d


def push_live_quantity_to_marketplace(
    marketplace_id: str,
    external_listing_id: str,
    sku: str,
    quantity: int,
    item_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Send live outbound PUT/POST/PATCH inventory quantity update (0 = end/mark-as-sold) to authenticated channel."""
    if is_demo_item(
        item_id=item_id,
        marketplace_id=marketplace_id,
        external_listing_id=external_listing_id,
        sku=sku,
        db_path=db_path,
    ):
        log_sync_event(
            "demo_item_push_blocked",
            f"Blocked live {marketplace_id} quantity push for demo item (sku={sku or 'n/a'}, ext={external_listing_id or 'n/a'}).",
            item_id=item_id,
            marketplace_id=marketplace_id,
            details={"reason": "is_demo", "attempted_qty": max(0, int(quantity))},
            db_path=db_path,
        )
        return {"pushed": False, "reason": "demo_item_blocked"}

    if marketplace_id not in ("reverb", "ebay", "etsy", "depop", "stockx", "bonanza"):
        return {"pushed": False, "reason": "no_public_write_api"}

    cred = _get_live_cred(marketplace_id, db_path=db_path)
    if not cred:
        return {"pushed": False, "reason": "not_authenticated"}

    if _is_synthetic_local_id(external_listing_id, marketplace_id=marketplace_id):
        return {"pushed": False, "reason": "synthetic_local_listing_id"}

    qty = max(0, int(quantity))
    use_sandbox = bool(cred.get("use_sandbox"))

    try:
        if marketplace_id == "reverb":
            base = "https://sandbox.reverb.com/api" if use_sandbox else "https://api.reverb.com/api"
            payload = json.dumps({"has_inventory": True, "inventory": qty}).encode("utf-8")
            status, raw = _http_request(
                f"{base}/listings/{urllib.parse.quote(str(external_listing_id))}",
                method="PUT",
                headers={
                    "Authorization": f"Bearer {cred['access_token']}",
                    "Accept-Version": "3.0",
                    "Content-Type": "application/hal+json",
                    "Accept": "application/hal+json",
                },
                body=payload,
            )
            log_sync_event(
                "outbound_put_ok",
                f"Live PUT to Reverb listing {external_listing_id}: inventory={qty} (HTTP {status})",
                item_id=item_id,
                marketplace_id="reverb",
                details={"quantity": qty, "http_status": status},
                db_path=db_path,
            )
            return {"pushed": True, "http_status": status, "quantity": qty}

        if marketplace_id == "ebay":
            base = "https://api.sandbox.ebay.com" if use_sandbox else "https://api.ebay.com"
            # If numeric ItemID (standard web-created eBay listing), use Trading API ReviseInventoryStatus / EndFixedPriceItem
            if str(external_listing_id).isdigit():
                if qty == 0:
                    xml_body = (
                        '<?xml version="1.0" encoding="utf-8"?>'
                        '<EndFixedPriceItemRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
                        f"<ItemID>{external_listing_id}</ItemID>"
                        "<EndingReason>NotAvailable</EndingReason>"
                        "</EndFixedPriceItemRequest>"
                    ).encode("utf-8")
                    call_name = "EndFixedPriceItem"
                else:
                    xml_body = (
                        '<?xml version="1.0" encoding="utf-8"?>'
                        '<ReviseInventoryStatusRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
                        f"<InventoryStatus><ItemID>{external_listing_id}</ItemID><Quantity>{qty}</Quantity></InventoryStatus>"
                        "</ReviseInventoryStatusRequest>"
                    ).encode("utf-8")
                    call_name = "ReviseInventoryStatus"

                status, raw_xml = _http_request(
                    f"{base}/ws/api.dll",
                    method="POST",
                    headers={
                        "X-EBAY-API-CALL-NAME": call_name,
                        "X-EBAY-API-SITEID": "0",
                        "X-EBAY-API-COMPATIBILITY-LEVEL": "1271",
                        "X-EBAY-API-IAF-TOKEN": cred["access_token"],
                        "Content-Type": "text/xml",
                    },
                    body=xml_body,
                )
                log_sync_event(
                    "outbound_put_ok",
                    f"Live {call_name} to eBay ItemID {external_listing_id}: qty={qty}",
                    item_id=item_id,
                    marketplace_id="ebay",
                    details={"call": call_name, "quantity": qty},
                    db_path=db_path,
                )
                return {"pushed": True, "http_status": status, "quantity": qty}

            # Otherwise Sell Inventory API GET + PUT inventory_item/{sku}
            sku_q = urllib.parse.quote(sku)
            _, existing_raw = _http_request(
                f"{base}/sell/inventory/v1/inventory_item/{sku_q}",
                headers={"Authorization": f"Bearer {cred['access_token']}", "Accept": "application/json"},
            )
            inv_obj = json.loads(existing_raw)
            inv_obj.setdefault("availability", {}).setdefault("shipToLocationAvailability", {})["quantity"] = qty
            status, _ = _ebay_inventory_put(
                f"{base}/sell/inventory/v1/inventory_item/{sku_q}",
                headers={
                    "Authorization": f"Bearer {cred['access_token']}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Content-Language": "en-US",
                },
                body=json.dumps(inv_obj).encode("utf-8"),
            )
            log_sync_event(
                "outbound_put_ok",
                f"Live PUT to eBay Sell Inventory SKU {sku}: quantity={qty} (HTTP {status})",
                item_id=item_id,
                marketplace_id="ebay",
                details={"quantity": qty, "http_status": status},
                db_path=db_path,
            )
            return {"pushed": True, "http_status": status, "quantity": qty}

        if marketplace_id == "etsy":
            shop_id = cred.get("shop_or_user_id", "")
            headers = {
                "x-api-key": cred["api_key"],
                "Authorization": f"Bearer {cred['access_token']}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            lid = urllib.parse.quote(str(external_listing_id))
            if qty == 0:
                if not shop_id:
                    raise MarketplaceAuthError("Etsy Shop ID required to deactivate listing.")
                status, _ = _http_request(
                    f"https://openapi.etsy.com/v3/application/shops/{urllib.parse.quote(shop_id)}/listings/{lid}",
                    method="PATCH",
                    headers=headers,
                    body=json.dumps({"state": "inactive"}).encode("utf-8"),
                )
            else:
                _, inv_raw = _http_request(
                    f"https://openapi.etsy.com/v3/application/listings/{lid}/inventory",
                    headers=headers,
                )
                inv = json.loads(inv_raw)
                payload = _sanitize_etsy_inventory_for_put(inv, new_qty=qty)
                status, _ = _http_request(
                    f"https://openapi.etsy.com/v3/application/listings/{lid}/inventory",
                    method="PUT",
                    headers=headers,
                    body=json.dumps(payload).encode("utf-8"),
                )
            log_sync_event(
                "outbound_put_ok",
                f"Live PUT to Etsy listing {external_listing_id}: qty={qty} (HTTP {status})",
                item_id=item_id,
                marketplace_id="etsy",
                details={"quantity": qty, "http_status": status},
                db_path=db_path,
            )
            return {"pushed": True, "http_status": status, "quantity": qty}

        if marketplace_id == "depop":
            base = "https://partnerapi-staging.depop.com" if use_sandbox else "https://partnerapi.depop.com"
            by_path = _depop_product_path(external_listing_id)
            headers = {
                "Authorization": f"Bearer {cred['access_token']}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            }
            if qty == 0:
                status, _ = _http_request(
                    f"{base}/api/v1/products/{by_path}/mark-as-sold/",
                    method="POST",
                    headers=headers,
                    body=b"",
                )
                action_label = "mark-as-sold"
            else:
                status, _ = _http_request(
                    f"{base}/api/v1/products/{by_path}/",
                    method="PATCH",
                    headers=headers,
                    body=json.dumps({"quantity": qty}).encode("utf-8"),
                )
                action_label = f"quantity={qty}"
            log_sync_event(
                "outbound_put_ok",
                f"Live Depop sync on {external_listing_id}: {action_label} (HTTP {status})",
                item_id=item_id,
                marketplace_id="depop",
                details={"quantity": qty, "action": action_label, "http_status": status},
                db_path=db_path,
            )
            return {"pushed": True, "http_status": status, "quantity": qty}

        if marketplace_id == "stockx":
            if qty == 0:
                status, _ = _http_request(
                    f"https://api.stockx.com/v2/selling/listings/{urllib.parse.quote(str(external_listing_id))}",
                    method="DELETE",
                    headers={
                        "x-api-key": cred["api_key"],
                        "Authorization": f"Bearer {cred['access_token']}",
                        "Accept": "application/json",
                    },
                )
                log_sync_event(
                    "outbound_put_ok",
                    f"Live StockX Ask deleted/deactivated ({external_listing_id}, qty=0, HTTP {status})",
                    item_id=item_id,
                    marketplace_id="stockx",
                    details={"quantity": 0, "http_status": status},
                    db_path=db_path,
                )
                return {"pushed": True, "http_status": status, "quantity": 0}
            return {"pushed": False, "reason": "stockx_single_unit_ask_only"}

        if marketplace_id == "bonanza":
            api_call = "endFixedPriceItem" if qty == 0 else "reviseFixedPriceItem"
            req_payload: Dict[str, Any] = {
                "requesterCredentials": {"bonanzleAuthToken": cred.get("access_token") or cred.get("shop_or_user_id") or ""},
                "itemID": str(external_listing_id),
            }
            if qty > 0:
                req_payload["item"] = {"quantity": qty}
            form_body = urllib.parse.urlencode({f"{api_call}Request": json.dumps(req_payload)}).encode("utf-8")
            status, _ = _http_request(
                "https://api.bonanza.com/api_requests/secure_request",
                method="POST",
                headers={
                    "X-BONANZLE-API-DEV-NAME": cred["api_key"],
                    "X-BONANZLE-API-CERT-NAME": cred["api_secret"],
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                body=form_body,
            )
            log_sync_event(
                "outbound_put_ok",
                f"Live Bonanza {api_call} on {external_listing_id}: qty={qty} (HTTP {status})",
                item_id=item_id,
                marketplace_id="bonanza",
                details={"quantity": qty, "api_call": api_call, "http_status": status},
                db_path=db_path,
            )
            return {"pushed": True, "http_status": status, "quantity": qty}

    except MarketplaceAuthError as exc:
        log_sync_event(
            "outbound_put_error",
            f"Outbound PUT to {marketplace_id} ({external_listing_id}) failed: {exc}",
            item_id=item_id,
            marketplace_id=marketplace_id,
            details={"error": str(exc), "attempted_qty": qty},
            db_path=db_path,
        )
        return {"pushed": False, "error": str(exc)}

    return {"pushed": False, "reason": "unsupported"}


def _is_already_ended_error(exc: Exception) -> bool:
    msg = str(exc or "").lower()
    return any(
        needle in msg
        for needle in (
            "http 404",
            "not found",
            "already ended",
            "has already ended",
            "does not exist",
            "cannot be found",
            "25702",  # eBay offer already withdrawn/ended
        )
    )


def delist_live_marketplace_listing(
    marketplace_id: str,
    external_listing_id: str,
    sku: str,
    listing_status: str = "active",
    item_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """End/withdraw/delete a remote marketplace listing when a non-demo SKU is deleted in ToneVault."""
    if is_demo_item(
        item_id=item_id,
        marketplace_id=marketplace_id,
        external_listing_id=external_listing_id,
        sku=sku,
        db_path=db_path,
    ):
        log_sync_event(
            "demo_item_push_blocked",
            f"Blocked live {marketplace_id} delist for demo item (sku={sku or 'n/a'}).",
            item_id=item_id,
            marketplace_id=marketplace_id,
            details={"reason": "is_demo", "action": "delist"},
            db_path=db_path,
        )
        return {"delisted": False, "reason": "demo_item_blocked"}

    if marketplace_id not in ("reverb", "ebay", "etsy", "depop", "facebook", "stockx", "bonanza"):
        return {"delisted": False, "reason": "no_public_write_api"}

    if _is_synthetic_local_id(external_listing_id, marketplace_id=marketplace_id):
        return {"delisted": False, "reason": "synthetic_local_listing_id"}

    cred = _get_live_cred(marketplace_id, db_path=db_path)
    if not cred:
        return {"delisted": False, "reason": "not_authenticated"}

    use_sandbox = bool(cred.get("use_sandbox"))
    st_lower = str(listing_status or "active").strip().lower()

    try:
        if marketplace_id == "reverb":
            base = "https://sandbox.reverb.com/api" if use_sandbox else "https://api.reverb.com/api"
            headers = {
                "Authorization": f"Bearer {cred['access_token']}",
                "Accept-Version": "3.0",
                "Content-Type": "application/hal+json",
                "Accept": "application/hal+json",
            }
            lid = urllib.parse.quote(str(external_listing_id))
            if st_lower == "draft":
                status, _ = _http_request(f"{base}/listings/{lid}", method="DELETE", headers=headers)
                action = "deleted_draft"
            else:
                status, _ = _http_request(
                    f"{base}/my/listings/{lid}/state/end",
                    method="PUT",
                    headers=headers,
                    body=json.dumps({"reason": "not_sold"}).encode("utf-8"),
                )
                action = "ended"
            log_sync_event(
                "remote_delist_ok",
                f"Reverb listing {external_listing_id} ({sku}) {action} (HTTP {status})",
                item_id=item_id,
                marketplace_id="reverb",
                details={"external_listing_id": external_listing_id, "action": action, "http_status": status},
                db_path=db_path,
            )
            return {"delisted": True, "action": action, "http_status": status, "external_listing_id": external_listing_id}

        if marketplace_id == "ebay":
            base = "https://api.sandbox.ebay.com" if use_sandbox else "https://api.ebay.com"
            eb_headers = {
                "Authorization": f"Bearer {cred['access_token']}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Content-Language": "en-US",
            }
            handled_via_inventory = False
            action = "ended"
            http_status = 200
            last_offer_exc: Optional[Exception] = None
            if sku:
                sku_q = urllib.parse.quote(str(sku))
                try:
                    _, raw_offers = _http_request(
                        f"{base}/sell/inventory/v1/offer?sku={sku_q}",
                        headers=eb_headers,
                    )
                    offers = (json.loads(raw_offers) or {}).get("offers") or []
                    for off in offers:
                        oid = str(off.get("offerId") or "").strip()
                        if not oid:
                            continue
                        if str(off.get("status") or "").upper() == "PUBLISHED":
                            http_status, _ = _http_request(
                                f"{base}/sell/inventory/v1/offer/{urllib.parse.quote(oid)}/withdraw",
                                method="POST",
                                headers=eb_headers,
                                body=b"{}",
                            )
                            action = "withdrawn_offer"
                        else:
                            http_status, _ = _http_request(
                                f"{base}/sell/inventory/v1/offer/{urllib.parse.quote(oid)}",
                                method="DELETE",
                                headers=eb_headers,
                            )
                            action = "deleted_offer"
                        handled_via_inventory = True
                except MarketplaceAuthError as offer_exc:
                    if not _is_already_ended_error(offer_exc):
                        last_offer_exc = offer_exc

                # Also delete Sell Inventory Item SKU if it exists (handles both ended offers & unpublished SKU drafts)
                if handled_via_inventory or not _is_published_ebay_item_id(external_listing_id):
                    try:
                        del_st, _ = _http_request(
                            f"{base}/sell/inventory/v1/inventory_item/{sku_q}",
                            method="DELETE",
                            headers=eb_headers,
                        )
                        http_status = del_st
                        if not handled_via_inventory:
                            action = "deleted_inventory_item"
                        handled_via_inventory = True
                    except MarketplaceAuthError as inv_exc:
                        if not handled_via_inventory and not _is_already_ended_error(inv_exc):
                            raise

            if not handled_via_inventory and _is_published_ebay_item_id(external_listing_id):
                xml_body = (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<EndFixedPriceItemRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
                    f"<ItemID>{external_listing_id}</ItemID>"
                    "<EndingReason>NotAvailable</EndingReason>"
                    "</EndFixedPriceItemRequest>"
                ).encode("utf-8")
                http_status, xml_resp = _http_request(
                    f"{base}/ws/api.dll",
                    method="POST",
                    headers={
                        "X-EBAY-API-CALL-NAME": "EndFixedPriceItem",
                        "X-EBAY-API-SITEID": "0",
                        "X-EBAY-API-COMPATIBILITY-LEVEL": "1271",
                        "X-EBAY-API-IAF-TOKEN": cred["access_token"],
                        "Content-Type": "text/xml",
                    },
                    body=xml_body,
                )
                if "<Ack>Failure</Ack>" in xml_resp:
                    if "1047" in xml_resp or "already ended" in xml_resp.lower() or "has ended" in xml_resp.lower():
                        return {"delisted": True, "already_ended": True, "external_listing_id": external_listing_id}
                    raise MarketplaceAuthError(f"eBay EndFixedPriceItem failed: {xml_resp[:300]}")
                action = "ended_trading_item"
                handled_via_inventory = True

            if not handled_via_inventory:
                if last_offer_exc is not None:
                    raise last_offer_exc
                return {"delisted": True, "already_ended": True, "external_listing_id": external_listing_id}

            log_sync_event(
                "remote_delist_ok",
                f"eBay listing {external_listing_id} ({sku}) {action} (HTTP {http_status})",
                item_id=item_id,
                marketplace_id="ebay",
                details={"external_listing_id": external_listing_id, "action": action, "http_status": http_status},
                db_path=db_path,
            )
            return {"delisted": True, "action": action, "http_status": http_status, "external_listing_id": external_listing_id}

        if marketplace_id == "etsy":
            shop_id = cred.get("shop_or_user_id", "")
            headers = {
                "x-api-key": cred["api_key"],
                "Authorization": f"Bearer {cred['access_token']}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            lid = urllib.parse.quote(str(external_listing_id))
            if st_lower == "draft":
                status, _ = _http_request(
                    f"https://openapi.etsy.com/v3/application/listings/{lid}",
                    method="DELETE",
                    headers=headers,
                )
                action = "deleted_draft"
            else:
                if not shop_id:
                    raise MarketplaceAuthError("Etsy Shop ID required to deactivate listing.")
                status, _ = _http_request(
                    f"https://openapi.etsy.com/v3/application/shops/{urllib.parse.quote(str(shop_id))}/listings/{lid}",
                    method="PATCH",
                    headers=headers,
                    body=json.dumps({"state": "inactive"}).encode("utf-8"),
                )
                action = "deactivated"
            log_sync_event(
                "remote_delist_ok",
                f"Etsy listing {external_listing_id} ({sku}) {action} (HTTP {status})",
                item_id=item_id,
                marketplace_id="etsy",
                details={"external_listing_id": external_listing_id, "action": action, "http_status": status},
                db_path=db_path,
            )
            return {"delisted": True, "action": action, "http_status": status, "external_listing_id": external_listing_id}

        if marketplace_id == "depop":
            base = "https://partnerapi-staging.depop.com" if use_sandbox else "https://partnerapi.depop.com"
            by_path = _depop_product_path(external_listing_id)
            status, _ = _http_request(
                f"{base}/api/v1/products/{by_path}/mark-as-sold/",
                method="POST",
                headers={
                    "Authorization": f"Bearer {cred['access_token']}",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                body=b"",
            )
            log_sync_event(
                "remote_delist_ok",
                f"Depop listing {external_listing_id} ({sku}) marked sold/delisted (HTTP {status})",
                item_id=item_id,
                marketplace_id="depop",
                details={"external_listing_id": external_listing_id, "action": "mark_as_sold", "http_status": status},
                db_path=db_path,
            )
            return {"delisted": True, "action": "mark_as_sold", "http_status": status, "external_listing_id": external_listing_id}

        if marketplace_id == "facebook":
            lid = urllib.parse.quote(str(external_listing_id))
            status, _ = _http_request(
                f"https://graph.facebook.com/v21.0/{lid}",
                method="DELETE",
                headers={"Authorization": f"Bearer {cred['access_token']}", "Accept": "application/json"},
            )
            log_sync_event(
                "remote_delist_ok",
                f"Facebook Business Catalog item {external_listing_id} ({sku}) deleted (HTTP {status})",
                item_id=item_id,
                marketplace_id="facebook",
                details={"external_listing_id": external_listing_id, "action": "deleted_catalog_item", "http_status": status},
                db_path=db_path,
            )
            return {"delisted": True, "action": "deleted_catalog_item", "http_status": status, "external_listing_id": external_listing_id}

        if marketplace_id == "stockx":
            lid = urllib.parse.quote(str(external_listing_id))
            status, _ = _http_request(
                f"https://api.stockx.com/v2/selling/listings/{lid}",
                method="DELETE",
                headers={
                    "x-api-key": cred["api_key"],
                    "Authorization": f"Bearer {cred['access_token']}",
                    "Accept": "application/json",
                },
            )
            log_sync_event(
                "remote_delist_ok",
                f"StockX listing {external_listing_id} ({sku}) deleted (HTTP {status})",
                item_id=item_id,
                marketplace_id="stockx",
                details={"external_listing_id": external_listing_id, "action": "deleted_ask", "http_status": status},
                db_path=db_path,
            )
            return {"delisted": True, "action": "deleted_ask", "http_status": status, "external_listing_id": external_listing_id}

        if marketplace_id == "bonanza":
            req_payload = {
                "requesterCredentials": {"bonanzleAuthToken": cred.get("access_token") or cred.get("shop_or_user_id") or ""},
                "itemID": str(external_listing_id),
            }
            form_body = urllib.parse.urlencode({"endFixedPriceItemRequest": json.dumps(req_payload)}).encode("utf-8")
            status, _ = _http_request(
                "https://api.bonanza.com/api_requests/secure_request",
                method="POST",
                headers={
                    "X-BONANZLE-API-DEV-NAME": cred["api_key"],
                    "X-BONANZLE-API-CERT-NAME": cred["api_secret"],
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                body=form_body,
            )
            log_sync_event(
                "remote_delist_ok",
                f"Bonanza item {external_listing_id} ({sku}) ended (HTTP {status})",
                item_id=item_id,
                marketplace_id="bonanza",
                details={"external_listing_id": external_listing_id, "action": "ended", "http_status": status},
                db_path=db_path,
            )
            return {"delisted": True, "action": "ended", "http_status": status, "external_listing_id": external_listing_id}

    except MarketplaceAuthError as exc:
        if _is_already_ended_error(exc):
            log_sync_event(
                "remote_delist_ok",
                f"{marketplace_id} listing {external_listing_id} ({sku}) already ended/removed upstream",
                item_id=item_id,
                marketplace_id=marketplace_id,
                details={"external_listing_id": external_listing_id, "already_ended": True},
                db_path=db_path,
            )
            return {"delisted": True, "already_ended": True, "external_listing_id": external_listing_id}
        log_sync_event(
            "remote_delist_failed",
            f"Failed to delist {marketplace_id} listing {external_listing_id} ({sku}): {exc}",
            item_id=item_id,
            marketplace_id=marketplace_id,
            details={"external_listing_id": external_listing_id, "error": str(exc)},
            db_path=db_path,
        )
        return {"delisted": False, "error": str(exc), "external_listing_id": external_listing_id}

    return {"delisted": False, "reason": "unsupported"}


def delist_item_remote_channels(
    item: Dict[str, Any],
    listings: List[Dict[str, Any]],
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Delist all remote live/draft channel listings for an item and collect manual reminders."""
    ended: List[Dict[str, Any]] = []
    manual_reminders: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []

    if int(item.get("is_demo") or 0) == 1:
        return {"ended": ended, "manual_reminders": manual_reminders, "errors": errors}

    for lst in listings:
        mp_id = str(lst.get("marketplace_id") or "")
        ext_id = str(lst.get("external_listing_id") or "")
        url = str(lst.get("listing_url") or "")
        st = str(lst.get("status") or "")
        mp_name = str(lst.get("marketplace_name") or mp_id)

        if _is_synthetic_local_id(ext_id, marketplace_id=mp_id):
            continue

        if mp_id in ("reverb", "ebay", "etsy", "depop", "facebook"):
            if st in ("local_draft", "ended", "sold", "deleted"):
                continue
            res = delist_live_marketplace_listing(
                marketplace_id=mp_id,
                external_listing_id=ext_id,
                sku=str(item.get("sku") or ""),
                listing_status=st,
                item_id=str(item.get("id") or ""),
                db_path=db_path,
            )
            if res.get("delisted"):
                ended.append(
                    {
                        "sku": item.get("sku"),
                        "item_title": item.get("title"),
                        "marketplace_id": mp_id,
                        "marketplace_name": mp_name,
                        "external_listing_id": ext_id,
                        "action": res.get("action") or ("already_ended" if res.get("already_ended") else "ended"),
                        "already_ended": bool(res.get("already_ended")),
                    }
                )
            elif res.get("error"):
                errors.append(
                    {
                        "sku": item.get("sku"),
                        "item_title": item.get("title"),
                        "marketplace_id": mp_id,
                        "marketplace_name": mp_name,
                        "external_listing_id": ext_id,
                        "listing_url": url,
                        "error": res["error"],
                    }
                )
        elif url and st == "active":
            manual_reminders.append(
                {
                    "sku": item.get("sku"),
                    "item_title": item.get("title"),
                    "marketplace_id": mp_id,
                    "marketplace_name": mp_name,
                    "external_listing_id": ext_id,
                    "listing_url": url,
                }
            )

    return {"ended": ended, "manual_reminders": manual_reminders, "errors": errors}


def _sanitize_etsy_inventory_for_put(
    inv: Dict[str, Any],
    *,
    new_price: Optional[float] = None,
    new_qty: Optional[int] = None,
) -> Dict[str, Any]:
    """Convert an Etsy v3 getListingInventory response into a valid updateListingInventory PUT payload.

    Etsy's GET /listings/{id}/inventory returns read-only fields (product_id, offering_id,
    is_deleted, scale_name) and price as {amount, divisor, currency_code}, while PUT expects
    each offering's price as a float in major currency units and preserves readiness_state_id.
    """
    clean_products: List[Dict[str, Any]] = []
    for prod in inv.get("products") or []:
        if prod.get("is_deleted"):
            continue
        clean_offerings: List[Dict[str, Any]] = []
        for off in prod.get("offerings") or []:
            if off.get("is_deleted"):
                continue
            if new_price is not None:
                price_val = round(float(new_price), 2)
            else:
                raw_p = off.get("price")
                if isinstance(raw_p, dict):
                    amt = float(raw_p.get("amount") or 0)
                    div = float(raw_p.get("divisor") or 100) or 100.0
                    price_val = round(amt / div, 2)
                else:
                    price_val = round(float(raw_p or 0.0), 2)
            qty_val = int(new_qty) if new_qty is not None else int(off.get("quantity") or 0)
            enabled_val = True if (new_qty is not None and new_qty > 0) else bool(off.get("is_enabled", True))
            clean_off: Dict[str, Any] = {
                "price": price_val,
                "quantity": max(0, qty_val),
                "is_enabled": enabled_val,
            }
            if off.get("readiness_state_id") is not None:
                clean_off["readiness_state_id"] = int(off["readiness_state_id"])
            clean_offerings.append(clean_off)
        if not clean_offerings:
            continue
        clean_pvs: List[Dict[str, Any]] = []
        for pv in prod.get("property_values") or []:
            clean_pv: Dict[str, Any] = {
                "property_id": pv["property_id"],
                "value_ids": pv.get("value_ids") or [],
                "values": pv.get("values") or [],
            }
            if pv.get("property_name") is not None:
                clean_pv["property_name"] = pv["property_name"]
            if pv.get("scale_id") is not None:
                clean_pv["scale_id"] = pv["scale_id"]
            clean_pvs.append(clean_pv)
        clean_products.append(
            {
                "sku": str(prod.get("sku") or ""),
                "property_values": clean_pvs,
                "offerings": clean_offerings,
            }
        )
    payload: Dict[str, Any] = {
        "products": clean_products,
        "price_on_property": inv.get("price_on_property") or [],
        "quantity_on_property": inv.get("quantity_on_property") or [],
        "sku_on_property": inv.get("sku_on_property") or [],
    }
    if "readiness_state_on_property" in inv:
        payload["readiness_state_on_property"] = inv.get("readiness_state_on_property") or []
    return payload


def push_live_price_to_marketplace(
    marketplace_id: str,
    external_listing_id: str,
    sku: str,
    new_price: float,
    item_id: Optional[str] = None,
    auto_offer_pct: Optional[float] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Push a live price update (or auto-offer toggle) via official Reverb/eBay/Etsy/Depop/StockX/Bonanza APIs."""
    if is_demo_item(
        item_id=item_id,
        marketplace_id=marketplace_id,
        external_listing_id=external_listing_id,
        sku=sku,
        db_path=db_path,
    ):
        log_sync_event(
            "demo_item_push_blocked",
            f"Blocked live {marketplace_id} price push for demo item (sku={sku or 'n/a'}, ext={external_listing_id or 'n/a'}).",
            item_id=item_id,
            marketplace_id=marketplace_id,
            details={"reason": "is_demo", "attempted_price": round(float(new_price), 2)},
            db_path=db_path,
        )
        return {"pushed": False, "reason": "demo_item_blocked"}

    cred = _get_live_cred(marketplace_id, db_path=db_path)
    if not cred:
        return {"pushed": False, "reason": "not_authenticated"}
    if _is_synthetic_local_id(external_listing_id, marketplace_id=marketplace_id):
        return {"pushed": False, "reason": "synthetic_local_listing_id"}

    use_sandbox = bool(cred.get("use_sandbox"))
    try:
        if marketplace_id == "reverb":
            base = "https://sandbox.reverb.com/api" if use_sandbox else "https://api.reverb.com/api"
            body: Dict[str, Any] = {"price": {"amount": f"{new_price:.2f}", "currency": "USD"}}
            if auto_offer_pct is not None and auto_offer_pct > 0:
                body["offers_enabled"] = True
            status, _ = _http_request(
                f"{base}/listings/{urllib.parse.quote(str(external_listing_id))}",
                method="PUT",
                headers={
                    "Authorization": f"Bearer {cred['access_token']}",
                    "Accept-Version": "3.0",
                    "Content-Type": "application/hal+json",
                    "Accept": "application/hal+json",
                },
                body=json.dumps(body).encode("utf-8"),
            )
            return {"pushed": True, "http_status": status, "new_price": round(new_price, 2)}

        if marketplace_id == "ebay":
            base = "https://api.sandbox.ebay.com" if use_sandbox else "https://api.ebay.com"
            ebay_headers = {
                "Authorization": f"Bearer {cred['access_token']}",
                "Content-Type": "application/json",
                "Content-Language": "en-US",
                "Accept": "application/json",
            }
            # 1. Check Sell Inventory API Offers FIRST — published Inventory API listings have a numeric
            # listingId (external_listing_id) that Trading API ReviseFixedPriceItem rejects with HTTP 200
            # <Ack>Failure</Ack>. Updating the Offer updates the live listing price reliably.
            offers_list: List[Dict[str, Any]] = []
            if sku:
                sku_q = urllib.parse.quote(str(sku))
                try:
                    _, offers_raw = _http_request(
                        f"{base}/sell/inventory/v1/offer?sku={sku_q}",
                        headers=ebay_headers,
                    )
                    offers_list = (json.loads(offers_raw) if (offers_raw or "").strip() else {}).get("offers") or []
                except MarketplaceAuthError as exc:
                    if "404" not in str(exc) and "25713" not in str(exc):
                        raise

            ext_str = str(external_listing_id).strip()
            matching_offers = [
                off for off in offers_list
                if str((off.get("listing") or {}).get("listingId") or "").strip() == ext_str
                or str(off.get("offerId") or "").strip() == ext_str
            ]
            target_offers = matching_offers or offers_list
            updated_offers = 0
            last_status = 200
            read_only_offer_keys = {"offerId", "sku", "marketplaceId", "format", "status", "listing"}
            for off in target_offers:
                offer_id = str(off.get("offerId") or "").strip()
                if not offer_id:
                    continue
                offer_update: Dict[str, Any] = {
                    k: v for k, v in off.items() if k not in read_only_offer_keys and v is not None
                }
                existing_pricing = dict(off.get("pricingSummary") or {})
                existing_pricing["price"] = {"value": f"{new_price:.2f}", "currency": "USD"}
                offer_update["pricingSummary"] = existing_pricing
                last_status, _ = _ebay_inventory_put(
                    f"{base}/sell/inventory/v1/offer/{urllib.parse.quote(offer_id)}",
                    headers=ebay_headers,
                    body=json.dumps(offer_update).encode("utf-8"),
                )
                updated_offers += 1

            if updated_offers > 0:
                return {"pushed": True, "http_status": last_status, "new_price": round(new_price, 2), "updated_offers": updated_offers}

            # 2. Fallback for Trading API listings (no Sell Inventory Offer) — MUST check <Ack>Failure</Ack>
            if ext_str.isdigit():
                xml_body = (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<ReviseFixedPriceItemRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
                    f"<Item><ItemID>{xml_escape(ext_str)}</ItemID><StartPrice>{new_price:.2f}</StartPrice></Item>"
                    "</ReviseFixedPriceItemRequest>"
                ).encode("utf-8")
                status, xml_resp = _http_request(
                    f"{base}/ws/api.dll",
                    method="POST",
                    headers={
                        "X-EBAY-API-CALL-NAME": "ReviseFixedPriceItem",
                        "X-EBAY-API-SITEID": "0",
                        "X-EBAY-API-COMPATIBILITY-LEVEL": "1271",
                        "X-EBAY-API-IAF-TOKEN": cred["access_token"],
                        "Content-Type": "text/xml",
                    },
                    body=xml_body,
                )
                if "<Ack>Failure</Ack>" in (xml_resp or ""):
                    err_msgs = re.findall(r"<LongMessage>(.*?)</LongMessage>", xml_resp or "", flags=re.DOTALL)
                    raise MarketplaceAuthError(
                        "eBay ReviseFixedPriceItem failed: " + ("; ".join(err_msgs) or (xml_resp or "")[:240])
                    )
                return {"pushed": True, "http_status": status, "new_price": round(new_price, 2)}

            # 3. Direct offerId bulk_update_price_quantity fallback (check per-item statusCode/errors!)
            payload = {
                "requests": [
                    {
                        "offers": [
                            {
                                "offerId": ext_str,
                                "price": {"currency": "USD", "value": f"{new_price:.2f}"},
                            }
                        ],
                        "sku": sku,
                    }
                ]
            }
            status, bulk_raw = _http_request(
                f"{base}/sell/inventory/v1/bulk_update_price_quantity",
                method="POST",
                headers=ebay_headers,
                body=json.dumps(payload).encode("utf-8"),
            )
            bulk_obj = json.loads(bulk_raw) if (bulk_raw or "").strip() else {}
            for r_item in bulk_obj.get("responses") or []:
                if int(r_item.get("statusCode") or 200) >= 400 or r_item.get("errors"):
                    errs = [e.get("message") or str(e) for e in (r_item.get("errors") or [])]
                    raise MarketplaceAuthError(
                        f"eBay bulk_update_price_quantity failed (HTTP {r_item.get('statusCode')}): "
                        + ("; ".join(errs) or bulk_raw[:240])
                    )
            return {"pushed": True, "http_status": status, "new_price": round(new_price, 2)}

        if marketplace_id == "depop":
            base = "https://partnerapi-staging.depop.com" if use_sandbox else "https://partnerapi.depop.com"
            by_path = _depop_product_path(external_listing_id)
            body: Dict[str, Any] = {"price_amount": f"{new_price:.2f}"}
            if auto_offer_pct is not None and auto_offer_pct > 0:
                offer_price = max(1.0, round(new_price * (1.0 - float(auto_offer_pct) / 100.0), 2))
                body["auto_send_offer_price"] = f"{offer_price:.2f}"
            status, _ = _http_request(
                f"{base}/api/v1/products/{by_path}/",
                method="PATCH",
                headers={
                    "Authorization": f"Bearer {cred['access_token']}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                body=json.dumps(body).encode("utf-8"),
            )
            return {"pushed": True, "http_status": status, "new_price": round(new_price, 2)}

        if marketplace_id == "etsy":
            from marketplace_auth import _normalize_etsy_api_key

            _, _, norm_key = _normalize_etsy_api_key(cred.get("api_key", ""), cred.get("api_secret", ""))
            x_api_key = norm_key or cred.get("api_key", "")
            headers = {
                "x-api-key": x_api_key,
                "Authorization": f"Bearer {cred['access_token']}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            lid = urllib.parse.quote(str(external_listing_id))
            # In Etsy Open API v3, listing prices live on the Listing Inventory offerings
            # (PUT /v3/application/listings/{listing_id}/inventory), NOT PATCH updateListing.
            _, inv_raw = _http_request(
                f"https://openapi.etsy.com/v3/application/listings/{lid}/inventory",
                headers=headers,
            )
            inv = json.loads(inv_raw) if (inv_raw or "").strip() else {}
            payload = _sanitize_etsy_inventory_for_put(inv, new_price=round(float(new_price), 2))
            if not payload["products"]:
                raise MarketplaceAuthError(f"Etsy listing {external_listing_id} returned no inventory offerings to reprice.")
            status, _ = _http_request(
                f"https://openapi.etsy.com/v3/application/listings/{lid}/inventory",
                method="PUT",
                headers=headers,
                body=json.dumps(payload).encode("utf-8"),
            )
            return {"pushed": True, "http_status": status, "new_price": round(new_price, 2)}

        if marketplace_id == "stockx":
            lid = urllib.parse.quote(str(external_listing_id))
            payload = {"amount": str(int(round(float(new_price)))), "currencyCode": "USD"}
            status, _ = _http_request(
                f"https://api.stockx.com/v2/selling/listings/{lid}",
                method="PATCH",
                headers={
                    "x-api-key": cred["api_key"],
                    "Authorization": f"Bearer {cred['access_token']}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                body=json.dumps(payload).encode("utf-8"),
            )
            return {"pushed": True, "http_status": status, "new_price": round(new_price, 2)}

        if marketplace_id == "bonanza":
            req_payload = {
                "requesterCredentials": {"bonanzleAuthToken": cred.get("access_token") or cred.get("shop_or_user_id") or ""},
                "itemID": str(external_listing_id),
                "item": {"price": round(float(new_price), 2)},
            }
            form_body = urllib.parse.urlencode({"reviseFixedPriceItemRequest": json.dumps(req_payload)}).encode("utf-8")
            status, _ = _http_request(
                "https://api.bonanza.com/api_requests/secure_request",
                method="POST",
                headers={
                    "X-BONANZLE-API-DEV-NAME": cred["api_key"],
                    "X-BONANZLE-API-CERT-NAME": cred["api_secret"],
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                body=form_body,
            )
            return {"pushed": True, "http_status": status, "new_price": round(new_price, 2)}

    except MarketplaceAuthError as exc:
        return {"pushed": False, "error": str(exc)}

    return {"pushed": False, "reason": "unsupported"}


_POLL_ERROR_LAST_LOGGED: Dict[Tuple[str, str, str], float] = {}


def _extract_reverb_order_identifiers(ord_obj: Dict[str, Any]) -> Tuple[str, str]:
    """Extract Reverb listing ID and SKU from a Selling Order payload.

    Reverb's GET /api/my/orders/selling/* returns the listing ID under ``product_id``
    (not ``listing_id``) and also exposes it in ``_links.listing.href`` / ``_links.web_listing.href``.
    Listings without a custom seller SKU omit ``sku``; local Reverb imports synthesize ``REV-<id>``.
    """
    ext_id = str(ord_obj.get("product_id") or ord_obj.get("listing_id") or "").strip()
    links = ord_obj.get("_links") or {}
    if not ext_id:
        for link_key, pat in (
            ("listing", r"/listings/(\d+)"),
            ("web_listing", r"/item/(\d+)"),
            ("start_conversation", r"[?&]listing_id=(\d+)"),
        ):
            href = str((links.get(link_key) or {}).get("href") or "")
            if href:
                m = re.search(pat, href)
                if m:
                    ext_id = m.group(1)
                    break
    if ext_id and not ext_id.isdigit():
        m_lead = re.match(r"^(\d+)(?:-|$)", ext_id)
        if m_lead:
            ext_id = m_lead.group(1)

    sku = str(ord_obj.get("sku") or "").strip()
    if not sku and ext_id:
        sku = f"REV-{ext_id}"
    return ext_id, sku


def _norm_match_title(text: str) -> str:
    cleaned = re.sub(r"^\s*\[test/demo\]\s*", "", str(text or "").strip().lower())
    return re.sub(r"[^a-z0-9]+", " ", cleaned).strip()


def _match_local_item(
    marketplace_id: str,
    external_listing_id: str,
    sku: str,
    title: str = "",
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    uid = get_active_user_id()
    conn = get_connection(db_path)
    ext_clean = str(external_listing_id or "").strip()
    if ext_clean:
        row = conn.execute(
            """
            SELECT i.* FROM items i
            JOIN item_marketplace_listings l ON l.item_id = i.id
            WHERE i.user_id = ? AND l.marketplace_id = ? AND l.external_listing_id = ?
            """,
            (uid, marketplace_id, ext_clean),
        ).fetchone()
        if row:
            return row_to_dict(row)
        # Also handle stored listing IDs with trailing slugs (e.g. "12345-joyo") or listing_url containing the exact ID
        id_pat = re.compile(rf"(?:^|[/?=&_-]){re.escape(ext_clean)}(?:$|[/?&#_-])")
        cand_rows = conn.execute(
            """
            SELECT i.*, l.external_listing_id AS _ext_id, l.listing_url AS _lurl
            FROM items i
            JOIN item_marketplace_listings l ON l.item_id = i.id
            WHERE i.user_id = ? AND l.marketplace_id = ?
            """,
            (uid, marketplace_id),
        ).fetchall()
        for cr in cand_rows:
            d_cr = row_to_dict(cr)
            stored_ext = str(d_cr.pop("_ext_id", "") or "").strip()
            stored_url = str(d_cr.pop("_lurl", "") or "").strip()
            if (stored_ext and id_pat.search(stored_ext)) or (stored_url and id_pat.search(stored_url)):
                return d_cr

    sku_candidates: List[str] = []
    if sku and sku.strip():
        sku_candidates.append(sku.strip())
    if marketplace_id == "reverb" and ext_clean:
        rev_synth = f"REV-{ext_clean}"
        if rev_synth.lower() not in {s.lower() for s in sku_candidates}:
            sku_candidates.append(rev_synth)
    for cand_sku in sku_candidates:
        row = conn.execute(
            "SELECT * FROM items WHERE user_id = ? AND LOWER(sku) = LOWER(?)",
            (uid, cand_sku),
        ).fetchone()
        if row:
            return row_to_dict(row)

    # Safe unique normalized-title fallback for non-demo items when channel omits SKU/ID mapping
    norm_t = _norm_match_title(title)
    if norm_t:
        all_items = conn.execute(
            "SELECT * FROM items WHERE user_id = ? AND COALESCE(is_demo, 0) = 0",
            (uid,),
        ).fetchall()
        title_matches = [row_to_dict(r) for r in all_items if _norm_match_title(r["title"]) == norm_t]
        if len(title_matches) == 1:
            return title_matches[0]
    return None


def build_marketplace_order_url(
    marketplace_id: str,
    external_order_id: str,
    raw_order: Optional[Dict[str, Any]] = None,
) -> str:
    """Return the official marketplace order / shipping-label page URL (strictly http/https)."""
    mp = str(marketplace_id or "").strip().lower()
    raw = raw_order or {}
    ext = str(external_order_id or "").strip()

    if mp == "reverb":
        links = raw.get("_links") or {}
        for key in ("purchase_shipping_label", "web"):
            href = str((links.get(key) or {}).get("href") or "").strip()
            if href.startswith(("http://", "https://")):
                return href
        return f"https://reverb.com/my/selling/orders/{urllib.parse.quote(ext)}" if ext else "https://reverb.com/my/selling/orders"

    if mp == "ebay":
        base_oid = str(raw.get("orderId") or raw.get("OrderID") or "").strip()
        if not base_oid and ext:
            base_oid = ext
        if base_oid:
            return f"https://www.ebay.com/sh/ord/details?orderid={urllib.parse.quote(base_oid)}"
        return "https://www.ebay.com/sh/ord/?filter=status:AWAITING_SHIPMENT"

    if mp == "etsy":
        receipt_id = str(raw.get("receipt_id") or (ext.split("-", 1)[0] if ext else "")).strip()
        if receipt_id:
            return f"https://www.etsy.com/your/orders/sold?order_id={urllib.parse.quote(receipt_id)}"
        return "https://www.etsy.com/your/orders/sold"

    if mp == "depop":
        return "https://www.depop.com/sellinghub/sold-items/"

    return ""


def _clean_external_order_display_id(
    marketplace_id: str,
    external_order_id: str,
    raw_order: Optional[Dict[str, Any]] = None,
) -> str:
    mp = str(marketplace_id or "").strip().lower()
    raw = raw_order or {}
    ext = str(external_order_id or "").strip()
    if mp == "ebay":
        return str(raw.get("orderId") or raw.get("OrderID") or ext).strip()
    if mp == "etsy":
        return str(raw.get("receipt_id") or (ext.split("-", 1)[0] if ext else "")).strip()
    return ext


def _process_external_order_event(
    marketplace_id: str,
    external_order_id: str,
    external_listing_id: str,
    sku: str,
    order_state: str,  # 'awaiting_payment' | 'paid' | 'cancelled'
    buyer_info: Dict[str, Any],
    raw_order: Dict[str, Any],
    title: str = "",
    db_path: Optional[Path] = None,
    materials_dir: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Idempotently handle an incoming live marketplace order or awaiting-payment checkout."""
    from app import create_order_and_materials
    from paxos_consensus import InsufficientInventoryError, ReservationStateError, release_cart_reservation, reserve_cart_item

    uid = get_active_user_id()
    conn = get_connection(db_path)
    existing = conn.execute(
        "SELECT * FROM external_orders_processed WHERE user_id = ? AND marketplace_id = ? AND external_order_id = ?",
        (uid, marketplace_id, external_order_id),
    ).fetchone()

    item = _match_local_item(marketplace_id, external_listing_id, sku, title=title, db_path=db_path)
    if not item:
        return None

    display_ext_id = _clean_external_order_display_id(marketplace_id, external_order_id, raw_order)
    order_url = build_marketplace_order_url(marketplace_id, external_order_id, raw_order)
    enriched_buyer: Dict[str, Any] = {
        **buyer_info,
        "external_order_id": display_ext_id,
        "external_order_url": order_url,
    }

    now = time.time()
    if existing:
        ex = row_to_dict(existing)
        # Transition awaiting_payment -> paid or cancelled cleanly!
        if ex["order_state"] == "awaiting_payment" and order_state == "paid":
            order = create_order_and_materials(
                {
                    "item_id": item["id"],
                    "marketplace_id": marketplace_id,
                    "reservation_id": ex.get("reservation_id"),
                    **enriched_buyer,
                },
                db_path=db_path,
                materials_dir=materials_dir,
            )
            conn.execute(
                "UPDATE external_orders_processed SET order_state = 'paid', local_order_id = ?, raw_order_json = ?, processed_at = ? WHERE id = ? AND user_id = ?",
                (order["id"], json.dumps(raw_order), now, ex["id"], uid),
            )
            return {"action": "converted_awaiting_payment_to_sale", "order_number": order["order_number"], "item_sku": item["sku"]}

        if ex["order_state"] == "awaiting_payment" and order_state == "cancelled" and ex.get("reservation_id"):
            try:
                release_cart_reservation(ex["reservation_id"], reason="released", db_path=db_path)
            except ReservationStateError:
                pass
            conn.execute(
                "UPDATE external_orders_processed SET order_state = 'cancelled', processed_at = ? WHERE id = ? AND user_id = ?",
                (now, ex["id"], uid),
            )
            return {"action": "released_cancelled_checkout", "item_sku": item["sku"]}

        # Backfill real carrier/tracking/order URL/shipped status onto already-paid local order if newly available on marketplace
        if ex["order_state"] == "paid" and ex.get("local_order_id"):
            ord_row = conn.execute(
                "SELECT external_order_id, external_order_url, tracking_number, tracking_is_real, shipping_carrier, fulfillment_status, shipped_at FROM orders WHERE id = ? AND user_id = ?",
                (ex["local_order_id"], uid),
            ).fetchone()
            if ord_row:
                upd_cols: List[str] = []
                upd_vals: List[Any] = []
                if display_ext_id and not str(ord_row["external_order_id"] or "").strip():
                    upd_cols.append("external_order_id = ?")
                    upd_vals.append(display_ext_id)
                if order_url and order_url != str(ord_row["external_order_url"] or "").strip():
                    upd_cols.append("external_order_url = ?")
                    upd_vals.append(order_url)
                real_trk = str(buyer_info.get("tracking_number") or "").strip()
                real_car = str(buyer_info.get("shipping_carrier") or "").strip()
                if real_trk and (not int(ord_row["tracking_is_real"] or 0) or real_trk != str(ord_row["tracking_number"] or "").strip()):
                    upd_cols.extend(["tracking_number = ?", "tracking_is_real = 1"])
                    upd_vals.append(real_trk)
                    if real_car:
                        upd_cols.append("shipping_carrier = ?")
                        upd_vals.append(real_car)
                if (
                    str(buyer_info.get("fulfillment_status") or "").lower() == "shipped"
                    and str(ord_row["fulfillment_status"] or "unshipped") != "shipped"
                ):
                    upd_cols.append("fulfillment_status = 'shipped'")
                    if not ord_row["shipped_at"]:
                        upd_cols.append("shipped_at = ?")
                        upd_vals.append(float(buyer_info.get("shipped_at") or now))
                if upd_cols:
                    upd_vals.extend([ex["local_order_id"], uid])
                    conn.execute(f"UPDATE orders SET {', '.join(upd_cols)} WHERE id = ? AND user_id = ?", upd_vals)
                    conn.execute(
                        "UPDATE external_orders_processed SET raw_order_json = ?, processed_at = ? WHERE id = ? AND user_id = ?",
                        (json.dumps(raw_order), now, ex["id"], uid),
                    )
        return None

    # Brand new external order event
    proc_id = f"extord-{uuid.uuid4().hex[:10]}"
    if order_state == "awaiting_payment":
        try:
            # Unpaid eBay/Reverb orders remain open up to 4 days (96h) — never release after 60 minutes
            hold = reserve_cart_item(
                item_id=item["id"],
                marketplace_id=marketplace_id,
                buyer_session=f"{marketplace_id}-order-{external_order_id}",
                quantity=1,
                grace_seconds=96 * 3600,
                db_path=db_path,
            )
            res_id = hold["reservation"]["id"]
        except InsufficientInventoryError:
            res_id = None
        conn.execute(
            """
            INSERT INTO external_orders_processed (
                id, user_id, marketplace_id, external_order_id, order_state, item_id,
                reservation_id, raw_order_json, processed_at
            ) VALUES (?, ?, ?, ?, 'awaiting_payment', ?, ?, ?, ?)
            """,
            (proc_id, uid, marketplace_id, external_order_id, item["id"], res_id, json.dumps(raw_order), now),
        )
        log_sync_event(
            "live_awaiting_payment_detected",
            f"Live {marketplace_id} Awaiting Payment order {external_order_id} detected for {item['sku']}: held -1 & pushed PUT to other channels.",
            item_id=item["id"],
            marketplace_id=marketplace_id,
            db_path=db_path,
            user_id=uid,
        )
        return {"action": "held_awaiting_payment", "external_order_id": external_order_id, "item_sku": item["sku"]}

    if order_state == "paid":
        try:
            order = create_order_and_materials(
                {"item_id": item["id"], "marketplace_id": marketplace_id, **enriched_buyer},
                db_path=db_path,
                materials_dir=materials_dir,
            )
            conn.execute(
                """
                INSERT INTO external_orders_processed (
                    id, user_id, marketplace_id, external_order_id, order_state, item_id,
                    local_order_id, raw_order_json, processed_at
                ) VALUES (?, ?, ?, ?, 'paid', ?, ?, ?, ?)
                """,
                (proc_id, uid, marketplace_id, external_order_id, item["id"], order["id"], json.dumps(raw_order), now),
            )
            log_sync_event(
                "live_sale_detected",
                f"Live {marketplace_id} sale {external_order_id} detected for {item['sku']}: generated order {order['order_number']} & delisted other channels.",
                item_id=item["id"],
                marketplace_id=marketplace_id,
                db_path=db_path,
                user_id=uid,
            )
            return {"action": "committed_live_sale", "order_number": order["order_number"], "item_sku": item["sku"]}
        except InsufficientInventoryError as exc:
            log_sync_event(
                "live_sale_conflict",
                f"Live {marketplace_id} order {external_order_id} conflicted with zero available stock: {exc}",
                item_id=item["id"],
                marketplace_id=marketplace_id,
                db_path=db_path,
                user_id=uid,
            )
            return {"action": "conflict", "error": str(exc)}

    return None


def poll_live_marketplace_orders(
    db_path: Optional[Path] = None,
    materials_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Poll Reverb, eBay, Etsy, and Depop for live sales, Awaiting Payment checkouts, and engagement stats."""
    processed: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []

    # 1. Reverb Live Orders
    rev_cred = _get_live_cred("reverb", db_path=db_path)
    if rev_cred:
        try:
            base = "https://sandbox.reverb.com/api" if rev_cred.get("use_sandbox") else "https://api.reverb.com/api"
            rev_headers = {
                "Authorization": f"Bearer {rev_cred['access_token']}",
                "Accept-Version": "3.0",
                "Accept": "application/hal+json",
            }
            rev_orders_by_num: Dict[str, Dict[str, Any]] = {}
            rev_endpoints = (
                f"{base}/my/orders/selling/all?per_page=50",
                f"{base}/my/orders/selling/awaiting_shipment",
                f"{base}/my/orders/selling/unpaid",
            )
            primary_ok = False
            for idx_ep, ep_url in enumerate(rev_endpoints):
                try:
                    _, raw = _http_request(ep_url, headers=rev_headers)
                    data = json.loads(raw)
                    primary_ok = primary_ok or (idx_ep == 0)
                    for ord_obj in data.get("orders") or (data.get("_embedded") or {}).get("orders") or []:
                        onum = str(ord_obj.get("order_number") or "").strip()
                        if onum and onum not in rev_orders_by_num:
                            rev_orders_by_num[onum] = ord_obj
                except Exception:
                    if idx_ep == 0 and not primary_ok:
                        raise
            for onum, ord_obj in rev_orders_by_num.items():
                st = (ord_obj.get("status") or "").lower().strip()
                if st in ("unpaid", "payment_pending", "awaiting_payment", "pending_review"):
                    norm_state = "awaiting_payment"
                elif st in ("paid", "awaiting_shipment", "shipped", "picked_up", "received", "completed"):
                    norm_state = "paid"
                elif st in ("cancelled", "canceled", "refunded", "blocked"):
                    norm_state = "cancelled"
                else:
                    continue
                addr = ord_obj.get("shipping_address") or {}
                ship_amt_raw = (ord_obj.get("shipping") or {}).get("amount")
                buyer_info: Dict[str, Any] = {
                    "buyer_name": ord_obj.get("buyer_name") or addr.get("name") or "Reverb Buyer",
                    "buyer_email": ord_obj.get("buyer_email") or "buyer@reverb.local",
                    "ship_street": addr.get("street_address") or "Address Pending",
                    "ship_city": addr.get("locality") or "Unknown",
                    "ship_state": addr.get("region") or "TN",
                    "ship_zip": addr.get("postal_code") or "37203",
                    "sale_price": float((ord_obj.get("amount_product") or {}).get("amount") or 0) or None,
                }
                if ship_amt_raw not in (None, ""):
                    try:
                        buyer_info["buyer_shipping_paid"] = float(ship_amt_raw)
                    except (TypeError, ValueError):
                        pass
                rev_tracking = str(ord_obj.get("shipping_code") or "").strip()
                rev_carrier = str(ord_obj.get("shipping_provider") or "").strip()
                if rev_tracking:
                    buyer_info["tracking_number"] = rev_tracking
                if rev_carrier:
                    buyer_info["shipping_carrier"] = rev_carrier
                if st in ("shipped", "picked_up", "received") or bool(ord_obj.get("shipped_at")):
                    buyer_info["fulfillment_status"] = "shipped"
                rev_ext_id, rev_sku = _extract_reverb_order_identifiers(ord_obj)
                res = _process_external_order_event(
                    marketplace_id="reverb",
                    external_order_id=onum,
                    external_listing_id=rev_ext_id,
                    sku=rev_sku,
                    order_state=norm_state,
                    buyer_info=buyer_info,
                    raw_order=ord_obj,
                    title=str(ord_obj.get("title") or ""),
                    db_path=db_path,
                    materials_dir=materials_dir,
                )
                if res:
                    processed.append(res)
        except Exception as exc:
            err_msg = str(exc)
            if "HTTP 401" in err_msg or "HTTP 403" in err_msg:
                err_msg = (
                    f"{err_msg} — Ensure your Reverb Personal Access Token includes the "
                    "'read_orders' scope in Reverb -> Account -> API & Integrations."
                )
            errors.append({"marketplace_id": "reverb", "error": err_msg})

    # 2. eBay Live Orders (Fulfillment API + Trading API Awaiting Payment)
    eb_cred = _get_live_cred("ebay", db_path=db_path)
    if eb_cred:
        base = "https://api.sandbox.ebay.com" if eb_cred.get("use_sandbox") else "https://api.ebay.com"
        try:
            _, raw = _http_request(
                f"{base}/sell/fulfillment/v1/order?limit=25",
                headers={"Authorization": f"Bearer {eb_cred['access_token']}", "Accept": "application/json"},
            )
            for ord_obj in json.loads(raw).get("orders", []):
                pay_status = (ord_obj.get("orderPaymentStatus") or "").upper()
                if pay_status in ("PENDING", "UNPAID"):
                    norm_state = "awaiting_payment"
                elif pay_status == "PAID":
                    norm_state = "paid"
                elif (ord_obj.get("cancelStatus") or {}).get("cancelState") == "CANCELED":
                    norm_state = "cancelled"
                else:
                    continue
                ship_to = (
                    ((ord_obj.get("fulfillmentStartInstructions") or [{}])[0].get("shippingStep") or {}).get("shipTo") or {}
                )
                addr = ship_to.get("contactAddress") or {}
                eb_ful_shipped = str(ord_obj.get("orderFulfillmentStatus") or "").upper() == "FULFILLED"
                for li in ord_obj.get("lineItems", []):
                    buyer_info = {
                        "buyer_name": ship_to.get("fullName") or (ord_obj.get("buyer") or {}).get("username") or "eBay Buyer",
                        "buyer_email": ship_to.get("email") or "buyer@ebay.local",
                        "ship_street": addr.get("addressLine1") or "Address Pending",
                        "ship_city": addr.get("city") or "Unknown",
                        "ship_state": addr.get("stateOrProvince") or "CA",
                        "ship_zip": addr.get("postalCode") or "90210",
                        "sale_price": float((li.get("lineItemCost") or {}).get("value") or 0) or None,
                    }
                    if eb_ful_shipped:
                        buyer_info["fulfillment_status"] = "shipped"
                    res = _process_external_order_event(
                        marketplace_id="ebay",
                        external_order_id=f"{ord_obj['orderId']}-{li.get('lineItemId', '1')}",
                        external_listing_id=str(li.get("legacyItemId") or ""),
                        sku=str(li.get("sku") or ""),
                        order_state=norm_state,
                        buyer_info=buyer_info,
                        raw_order=ord_obj,
                        db_path=db_path,
                        materials_dir=materials_dir,
                    )
                    if res:
                        processed.append(res)
        except Exception as exc:
            errors.append({"marketplace_id": "ebay_fulfillment", "error": str(exc)})

        # Also check Trading API GetOrders for Awaiting Payment checkouts not finalized in Fulfillment API
        try:
            now_dt = dt.datetime.utcnow()
            from_dt = (now_dt - dt.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
            to_dt = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            xml_body = (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<GetOrdersRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
                f"<CreateTimeFrom>{from_dt}</CreateTimeFrom><CreateTimeTo>{to_dt}</CreateTimeTo>"
                "<OrderRole>Seller</OrderRole><OrderStatus>All</OrderStatus>"
                "</GetOrdersRequest>"
            ).encode("utf-8")
            _, raw_xml = _http_request(
                f"{base}/ws/api.dll",
                method="POST",
                headers={
                    "X-EBAY-API-CALL-NAME": "GetOrders",
                    "X-EBAY-API-SITEID": "0",
                    "X-EBAY-API-COMPATIBILITY-LEVEL": "1271",
                    "X-EBAY-API-IAF-TOKEN": eb_cred["access_token"],
                    "Content-Type": "text/xml",
                },
                body=xml_body,
            )
            root = ET.fromstring(raw_xml)
            ns = {"e": "urn:ebay:apis:eBLBaseComponents"}
            for ord_el in root.findall(".//e:OrderArray/e:Order", namespaces=ns):
                oid = ord_el.findtext("e:OrderID", default="", namespaces=ns)
                ostatus = ord_el.findtext("e:OrderStatus", default="", namespaces=ns)
                paid_amt = float(ord_el.findtext("e:AmountPaid", default="0", namespaces=ns) or 0)
                if ostatus == "Cancelled":
                    norm_state = "cancelled"
                elif ostatus == "Completed" and paid_amt > 0:
                    norm_state = "paid"
                elif ostatus in ("Active", "Authenticated", "Default") and paid_amt == 0:
                    norm_state = "awaiting_payment"
                else:
                    continue
                addr_el = ord_el.find("e:ShippingAddress", namespaces=ns)
                shipped_time = (ord_el.findtext("e:ShippedTime", default="", namespaces=ns) or "").strip()
                eb_tracking = (
                    ord_el.findtext(".//e:ShippingDetails/e:ShipmentTrackingDetails/e:ShipmentTrackingNumber", default="", namespaces=ns)
                    or ""
                ).strip()
                eb_carrier = (
                    ord_el.findtext(".//e:ShippingDetails/e:ShipmentTrackingDetails/e:ShippingCarrierUsed", default="", namespaces=ns)
                    or ""
                ).strip()
                buyer_info: Dict[str, Any] = {
                    "buyer_name": (addr_el.findtext("e:Name", default="", namespaces=ns) if addr_el is not None else "") or "eBay Buyer",
                    "buyer_email": ord_el.findtext(".//e:Buyer/e:Email", default="buyer@ebay.local", namespaces=ns) or "buyer@ebay.local",
                    "ship_street": (addr_el.findtext("e:Street1", default="", namespaces=ns) if addr_el is not None else "") or "Pending",
                    "ship_city": (addr_el.findtext("e:CityName", default="", namespaces=ns) if addr_el is not None else "") or "Unknown",
                    "ship_state": (addr_el.findtext("e:StateOrProvince", default="", namespaces=ns) if addr_el is not None else "") or "CA",
                    "ship_zip": (addr_el.findtext("e:PostalCode", default="", namespaces=ns) if addr_el is not None else "") or "90210",
                }
                if eb_tracking:
                    buyer_info["tracking_number"] = eb_tracking
                if eb_carrier:
                    buyer_info["shipping_carrier"] = eb_carrier
                for tx in ord_el.findall(".//e:TransactionArray/e:Transaction", namespaces=ns):
                    item_id_eb = tx.findtext("e:Item/e:ItemID", default="", namespaces=ns)
                    sku_eb = tx.findtext("e:Item/e:SKU", default="", namespaces=ns)
                    tx_shipped_time = (tx.findtext("e:ShippedTime", default="", namespaces=ns) or shipped_time).strip()
                    tx_tracking = (
                        tx.findtext(".//e:ShippingDetails/e:ShipmentTrackingDetails/e:ShipmentTrackingNumber", default="", namespaces=ns)
                        or eb_tracking
                    ).strip()
                    tx_carrier = (
                        tx.findtext(".//e:ShippingDetails/e:ShipmentTrackingDetails/e:ShippingCarrierUsed", default="", namespaces=ns)
                        or eb_carrier
                    ).strip()
                    tx_buyer = dict(buyer_info)
                    if tx_tracking:
                        tx_buyer["tracking_number"] = tx_tracking
                    if tx_carrier:
                        tx_buyer["shipping_carrier"] = tx_carrier
                    if tx_shipped_time or tx_tracking:
                        tx_buyer["fulfillment_status"] = "shipped"
                    res = _process_external_order_event(
                        marketplace_id="ebay",
                        external_order_id=oid,
                        external_listing_id=item_id_eb,
                        sku=sku_eb,
                        order_state=norm_state,
                        buyer_info=tx_buyer,
                        raw_order={
                            "OrderID": oid,
                            "OrderStatus": ostatus,
                            "AmountPaid": paid_amt,
                            "ShippedTime": tx_shipped_time,
                            "tracking_number": tx_tracking,
                            "shipping_carrier": tx_carrier,
                        },
                        db_path=db_path,
                        materials_dir=materials_dir,
                    )
                    if res:
                        processed.append(res)
        except Exception as exc:
            errors.append({"marketplace_id": "ebay_trading", "error": str(exc)})

    # 3. Etsy Live Receipts
    et_cred = _get_live_cred("etsy", db_path=db_path)
    if et_cred and et_cred.get("shop_or_user_id"):
        try:
            shop_id = urllib.parse.quote(str(et_cred["shop_or_user_id"]))
            _, raw = _http_request(
                f"https://openapi.etsy.com/v3/application/shops/{shop_id}/receipts?limit=25",
                headers={
                    "x-api-key": et_cred["api_key"],
                    "Authorization": f"Bearer {et_cred['access_token']}",
                    "Accept": "application/json",
                },
            )
            for rec in json.loads(raw).get("results", []):
                is_paid = bool(rec.get("is_paid"))
                st = (rec.get("status") or "").lower()
                if st in ("canceled", "cancelled"):
                    norm_state = "cancelled"
                elif is_paid:
                    norm_state = "paid"
                elif st == "open":
                    norm_state = "awaiting_payment"
                else:
                    continue
                et_tracking = ""
                et_carrier = ""
                for sh in rec.get("shipments") or []:
                    if sh.get("tracking_code"):
                        et_tracking = str(sh["tracking_code"]).strip()
                        et_carrier = str(sh.get("carrier_name") or "").strip()
                        break
                et_shipped = bool(rec.get("is_shipped")) or bool(et_tracking)
                for tx in rec.get("transactions", []):
                    buyer_info = {
                        "buyer_name": rec.get("name") or "Etsy Buyer",
                        "buyer_email": rec.get("buyer_email") or "buyer@etsy.local",
                        "ship_street": rec.get("first_line") or "Pending",
                        "ship_city": rec.get("city") or "Unknown",
                        "ship_state": rec.get("state") or "NY",
                        "ship_zip": rec.get("zip") or "10001",
                    }
                    if et_tracking:
                        buyer_info["tracking_number"] = et_tracking
                    if et_carrier:
                        buyer_info["shipping_carrier"] = et_carrier
                    if et_shipped:
                        buyer_info["fulfillment_status"] = "shipped"
                    res = _process_external_order_event(
                        marketplace_id="etsy",
                        external_order_id=f"{rec['receipt_id']}-{tx.get('transaction_id', '1')}",
                        external_listing_id=str(tx.get("listing_id") or ""),
                        sku=str(tx.get("sku") or ""),
                        order_state=norm_state,
                        buyer_info=buyer_info,
                        raw_order=rec,
                        db_path=db_path,
                        materials_dir=materials_dir,
                    )
                    if res:
                        processed.append(res)
        except Exception as exc:
            errors.append({"marketplace_id": "etsy", "error": str(exc)})

    # 4. Depop Live Orders (Partner Selling API v1)
    dp_cred = _get_live_cred("depop", db_path=db_path)
    if dp_cred:
        try:
            base = "https://partnerapi-staging.depop.com" if dp_cred.get("use_sandbox") else "https://partnerapi.depop.com"
            _, raw = _http_request(
                f"{base}/api/v1/orders/?limit=50",
                headers={
                    "Authorization": f"Bearer {dp_cred['access_token']}",
                    "Accept": "application/json",
                },
            )
            for ord_obj in json.loads(raw).get("data") or []:
                st = (ord_obj.get("status") or "").upper()
                if st in ("CANCELLED", "CANCELED", "REFUNDED"):
                    norm_state = "cancelled"
                elif st in ("PAYMENT_PENDING", "PENDING", "AWAITING_PAYMENT"):
                    norm_state = "awaiting_payment"
                elif st in ("SHIPPING_PENDING", "SHIPPED", "DELIVERED", "COMPLETED", "PAID"):
                    norm_state = "paid"
                else:
                    continue
                addr = ord_obj.get("buyer_address") or {}
                purchase_id = str(ord_obj.get("purchase_id") or "")
                dp_tracking = str(ord_obj.get("tracking_number") or "").strip()
                dp_carrier = str(ord_obj.get("shipping_provider") or "").strip()
                dp_shipped = st in ("SHIPPED", "DELIVERED")
                for li in ord_obj.get("line_items") or []:
                    buyer_info = {
                        "buyer_name": addr.get("name") or "Depop Buyer",
                        "buyer_email": "buyer@depop.local",
                        "ship_street": addr.get("address") or "Address Pending",
                        "ship_city": addr.get("city") or "Unknown",
                        "ship_state": addr.get("state") or "CA",
                        "ship_zip": addr.get("postal_code") or "90210",
                        "sale_price": float(li.get("sold_price") or 0) or None,
                    }
                    if dp_tracking:
                        buyer_info["tracking_number"] = dp_tracking
                    if dp_carrier:
                        buyer_info["shipping_carrier"] = dp_carrier
                    if dp_shipped:
                        buyer_info["fulfillment_status"] = "shipped"
                    res = _process_external_order_event(
                        marketplace_id="depop",
                        external_order_id=f"{purchase_id}-{li.get('purchase_item_id', '1')}",
                        external_listing_id=str(li.get("product_id") or ""),
                        sku=str(li.get("sku") or ""),
                        order_state=norm_state,
                        buyer_info=buyer_info,
                        raw_order=ord_obj,
                        db_path=db_path,
                        materials_dir=materials_dir,
                    )
                    if res:
                        processed.append(res)
        except Exception as exc:
            errors.append({"marketplace_id": "depop", "error": str(exc)})

    if errors:
        uid = get_active_user_id()
        now_err = time.time()
        for err_entry in errors:
            mp_key = str(err_entry.get("marketplace_id") or "unknown")
            err_txt = str(err_entry.get("error") or "")
            cache_key = (uid, mp_key, err_txt[:160])
            last_ts = _POLL_ERROR_LAST_LOGGED.get(cache_key, 0.0)
            if now_err - last_ts >= 600.0:
                _POLL_ERROR_LAST_LOGGED[cache_key] = now_err
                base_mp = mp_key.split("_", 1)[0]
                log_sync_event(
                    "live_order_poll_error",
                    f"Live order poll error on {mp_key}: {err_txt}",
                    marketplace_id=base_mp if base_mp in ("reverb", "ebay", "etsy", "depop") else None,
                    details={"marketplace_key": mp_key, "error": err_txt},
                    db_path=db_path,
                    user_id=uid,
                )

    return {"processed": processed, "errors": errors}


_ETSY_TAXONOMY_CACHE: List[Dict[str, Any]] = []
_PUBLISHABLE_MARKETPLACES = ("etsy", "facebook", "reverb", "depop", "ebay")


def _extract_reverb_photo_urls(listing_obj: Dict[str, Any]) -> List[str]:
    urls: List[str] = []
    for ph in listing_obj.get("photos") or []:
        ph_links = ph.get("_links") or {}
        for size_key in ("full", "large_crop", "small_crop", "thumbnail"):
            href = (ph_links.get(size_key) or {}).get("href")
            if href:
                urls.append(str(href).strip())
                break
    return urls[:10]


def _ensure_item_image_urls(item: Dict[str, Any], db_path: Optional[Path] = None) -> List[str]:
    """Return stored item photo URLs, backfilling from live Reverb listing if missing."""
    existing = [str(u).strip() for u in json.loads(item.get("image_urls_json") or "[]") if str(u).strip()]
    if existing:
        return existing

    conn = get_connection(db_path)
    rev_lst = conn.execute(
        "SELECT external_listing_id FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'reverb'",
        (item["id"],),
    ).fetchone()
    if not rev_lst or _is_synthetic_local_id(rev_lst["external_listing_id"]):
        return []

    rev_cred = _get_live_cred("reverb", db_path=db_path)
    if not rev_cred:
        return []

    base = "https://sandbox.reverb.com/api" if rev_cred.get("use_sandbox") else "https://api.reverb.com/api"
    try:
        _, raw = _http_request(
            f"{base}/listings/{urllib.parse.quote(str(rev_lst['external_listing_id']))}",
            headers={
                "Authorization": f"Bearer {rev_cred['access_token']}",
                "Accept-Version": "3.0",
                "Accept": "application/hal+json",
            },
        )
        urls = _extract_reverb_photo_urls(json.loads(raw))
        if urls:
            conn.execute(
                "UPDATE items SET image_urls_json = ? WHERE id = ? AND user_id = ?",
                (json.dumps(urls), item["id"], get_active_user_id()),
            )
        return urls
    except Exception:
        return []


def _download_image_bytes(url: str, max_bytes: int = 10 * 1024 * 1024) -> Tuple[bytes, str, str]:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported image URL scheme: {parsed.scheme}")
    req = urllib.request.Request(url, headers={"User-Agent": "ToneVault-Crosslist/2.0", "Accept": "image/*"})
    with urllib.request.urlopen(req, timeout=15.0, context=_get_ssl_context()) as resp:
        ctype = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip().lower()
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("Image exceeds 10MB upload limit")
    ext = ".png" if "png" in ctype else ".webp" if "webp" in ctype else ".jpg"
    return data, ctype, f"photo{ext}"


def _encode_multipart_image(
    field_name: str,
    filename: str,
    content_type: str,
    data: bytes,
    extra_fields: Optional[Dict[str, str]] = None,
) -> Tuple[bytes, str]:
    boundary = f"----ToneVaultBoundary{uuid.uuid4().hex}"
    parts: List[bytes] = []
    for k, v in (extra_fields or {}).items():
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                f"{v}\r\n"
            ).encode("utf-8")
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        + data
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _flatten_etsy_taxonomy(
    nodes: List[Dict[str, Any]],
    out: List[Dict[str, Any]],
    ancestors: Tuple[str, ...] = (),
) -> None:
    for node in nodes or []:
        raw_name = str(node.get("name") or "").strip()
        path_parts = ancestors + ((raw_name,) if raw_name else ())
        out.append(
            {
                "id": int(node["id"]),
                "name": raw_name.lower(),
                "display_name": raw_name,
                "path": " > ".join(path_parts) if path_parts else raw_name,
                "full_path": " ".join(str(x).lower() for x in (node.get("full_path_taxonomy_ids") or [])),
            }
        )
        children = node.get("children") or []
        if children:
            _flatten_etsy_taxonomy(children, out, ancestors=path_parts)


def _resolve_etsy_taxonomy(
    category: str,
    headers: Dict[str, str],
    title: str = "",
    brand: str = "",
    model: str = "",
) -> Dict[str, Any]:
    global _ETSY_TAXONOMY_CACHE
    if not _ETSY_TAXONOMY_CACHE:
        try:
            _, raw = _http_request(
                "https://openapi.etsy.com/v3/application/seller-taxonomy/nodes",
                headers=headers,
            )
            flat: List[Dict[str, Any]] = []
            _flatten_etsy_taxonomy(json.loads(raw).get("results") or [], flat)
            if flat:
                _ETSY_TAXONOMY_CACHE = flat
        except Exception:
            pass

    return match_channel_category(
        "etsy",
        category,
        title=title,
        brand=brand,
        model=model,
        live_nodes=_ETSY_TAXONOMY_CACHE or None,
    )


def _resolve_etsy_taxonomy_id(
    category: str,
    headers: Dict[str, str],
    title: str = "",
    brand: str = "",
    model: str = "",
) -> int:
    matched = _resolve_etsy_taxonomy(category, headers, title=title, brand=brand, model=model)
    return int(matched["category_id"])


def _map_etsy_when_made(year_str: str) -> str:
    m = re.search(r"(19\d\d|20\d\d)", str(year_str or ""))
    if not m:
        return "2010_2019"
    yr = int(m.group(1))
    if yr >= 2020:
        return "2020_2026"
    if yr >= 2010:
        return "2010_2019"
    if yr >= 2007:
        return "2007_2009"
    if yr >= 2000:
        return "2000_2006"
    if yr >= 1990:
        return "1990s"
    if yr >= 1980:
        return "1980s"
    if yr >= 1970:
        return "1970s"
    if yr >= 1960:
        return "1960s"
    if yr >= 1950:
        return "1950s"
    return "before_1946"


def _map_depop_condition(cond: str) -> str:
    low = (cond or "").lower()
    if "mint" in low or "brand new" in low:
        return "brand_new"
    if "excellent" in low or "like new" in low:
        return "used_like_new"
    if "very good" in low:
        return "used_excellent"
    if "good" in low:
        return "used_good"
    return "used_fair"


def _save_published_listing_row(
    item: Dict[str, Any],
    marketplace_id: str,
    external_listing_id: str,
    listing_url: str,
    resolved_price: float,
    quantity: int,
    status: str,
    matched_category: Optional[Dict[str, Any]] = None,
    db_path: Optional[Path] = None,
) -> None:
    conn = get_connection(db_path)
    now = time.time()
    cat_id = str((matched_category or {}).get("category_id") or "")
    cat_name = str((matched_category or {}).get("category_name") or "")
    cat_conf = int((matched_category or {}).get("confidence") or 0)
    existing = conn.execute(
        "SELECT id FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = ?",
        (item["id"], marketplace_id),
    ).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE item_marketplace_listings
            SET external_listing_id = ?, status = ?, resolved_price = ?,
                synced_quantity = ?, synced_attribute_revision = ?,
                listing_url = ?, matched_category_id = ?, matched_category_name = ?,
                matched_category_confidence = ?, last_synced_at = ?
            WHERE id = ?
            """,
            (
                str(external_listing_id),
                status,
                round(resolved_price, 2),
                quantity,
                int(item.get("attribute_revision") or 1),
                listing_url,
                cat_id,
                cat_name,
                cat_conf,
                now,
                existing["id"],
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO item_marketplace_listings (
                id, item_id, marketplace_id, external_listing_id, status,
                pricing_mode, resolved_price, synced_quantity,
                synced_attribute_revision, last_fencing_token, listing_url,
                matched_category_id, matched_category_name, matched_category_confidence,
                last_synced_at
            ) VALUES (?, ?, ?, ?, ?, 'match_base', ?, ?, ?, 0, ?, ?, ?, ?, ?)
            """,
            (
                f"lst-{marketplace_id}-{item['id']}",
                item["id"],
                marketplace_id,
                str(external_listing_id),
                status,
                round(resolved_price, 2),
                quantity,
                int(item.get("attribute_revision") or 1),
                listing_url,
                cat_id,
                cat_name,
                cat_conf,
                now,
            ),
        )


def _select_etsy_shipping_profile(
    sp_list: List[Dict[str, Any]],
    preferred_profile_id: str = "",
) -> Optional[Dict[str, Any]]:
    """Select the configured Etsy shipping profile, or auto-prefer a Calculated profile over fixed/manual."""
    active = [p for p in (sp_list or []) if not p.get("is_deleted")]
    if not active:
        return None
    pref = str(preferred_profile_id or "").strip()
    if pref:
        for p in active:
            if str(p.get("shipping_profile_id") or "") == pref:
                return p
    for p in active:
        if str(p.get("profile_type") or "").lower() == "calculated":
            return p
    return active[0]


def list_etsy_shipping_profiles(db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Fetch all active shipping profiles (Calculated & Fixed/Manual) from the authenticated Etsy shop."""
    cred = _get_live_cred("etsy", db_path=db_path)
    if not cred:
        return []
    shop_id = str(cred.get("shop_or_user_id") or "").strip()
    if not shop_id:
        return []
    base_headers = {
        "x-api-key": cred["api_key"],
        "Authorization": f"Bearer {cred['access_token']}",
        "Accept": "application/json",
    }
    _, sp_raw = _http_request(
        f"https://openapi.etsy.com/v3/application/shops/{urllib.parse.quote(shop_id)}/shipping-profiles",
        headers=base_headers,
    )
    results = json.loads(sp_raw).get("results") or []
    profiles: List[Dict[str, Any]] = []
    for p in results:
        if p.get("is_deleted"):
            continue
        ptype = str(p.get("profile_type") or "manual").lower()
        dests = p.get("shipping_profile_destinations") or []
        primary_usd = None
        if dests and isinstance(dests[0].get("primary_cost"), dict):
            pc = dests[0]["primary_cost"]
            div = float(pc.get("divisor") or 100)
            primary_usd = round(float(pc.get("amount") or 0) / div, 2)
        profiles.append(
            {
                "shipping_profile_id": str(p.get("shipping_profile_id") or ""),
                "title": str(p.get("title") or "Untitled Shipping Profile"),
                "profile_type": ptype,
                "is_calculated": ptype == "calculated",
                "origin_postal_code": str(p.get("origin_postal_code") or ""),
                "origin_country_iso": str(p.get("origin_country_iso") or "US"),
                "primary_cost": primary_usd,
            }
        )
    return profiles


def _ensure_etsy_shop_profiles(
    shop_id: str,
    base_headers: Dict[str, str],
    origin_zip: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Fetch existing Etsy shipping (respecting preferred/calculated), processing, and return profiles; auto-create defaults if empty."""
    from db import get_app_settings

    settings = get_app_settings(db_path=db_path)
    q_shop = urllib.parse.quote(shop_id)
    form_headers = {**base_headers, "Content-Type": "application/x-www-form-urlencoded"}
    clean_zip = (
        "".join(ch for ch in str(origin_zip or settings.get("origin_zip") or "") if ch.isdigit())[:5]
        or "37203"
    )
    origin_country = str(settings.get("origin_country_iso") or "US").upper()[:2] or "US"
    sp_title = str(settings.get("default_shipping_profile_title") or "ToneVault Standard US Shipping")[:100]
    primary_cost = f"{float(settings.get('default_shipping_primary_cost', 25.0)):.2f}"
    secondary_cost = f"{float(settings.get('default_shipping_secondary_cost', 10.0)):.2f}"
    min_proc = str(int(settings.get("min_processing_days", 1)))
    max_proc = str(int(settings.get("max_processing_days", 3)))
    min_del = str(int(settings.get("min_delivery_days", 3)))
    max_del = str(int(settings.get("max_delivery_days", 7)))
    accepts_returns = bool(settings.get("accepts_returns", True))
    accepts_exchanges = bool(settings.get("accepts_exchanges", False))
    return_deadline = str(int(settings.get("return_deadline_days", 14)))
    preferred_sp_id = str(settings.get("etsy_shipping_profile_id") or "").strip()

    def _scope_guidance(missing_label: str, exc: Exception) -> MarketplaceAuthError:
        msg = str(exc)
        if "401" in msg or "403" in msg or "scope" in msg.lower():
            return MarketplaceAuthError(
                f"Your Etsy shop has no {missing_label} yet, and your current Etsy OAuth token needs the 'shops_w' scope to auto-create one. "
                "Either: (1) go to Channels -> Etsy -> Sign In via Etsy OAuth Browser once to grant 'shops_w' so ToneVault creates default profiles automatically, "
                "OR (2) create a Shipping Profile & Processing Profile in Etsy Shop Manager (https://www.etsy.com/your/shops/me/tools/shipping-profiles) and retry."
            )
        return MarketplaceAuthError(f"Failed to create default Etsy {missing_label}: {msg}")

    # 1. Shipping profile (prefer configured ID, else Calculated profile, else first manual profile)
    shipping_profile_id: Optional[str] = None
    try:
        _, sp_raw = _http_request(
            f"https://openapi.etsy.com/v3/application/shops/{q_shop}/shipping-profiles",
            headers=base_headers,
        )
        sp_list = json.loads(sp_raw).get("results") or []
        chosen_sp = _select_etsy_shipping_profile(sp_list, preferred_profile_id=preferred_sp_id)
        if chosen_sp:
            shipping_profile_id = str(chosen_sp.get("shipping_profile_id") or "") or None
    except Exception:
        sp_list = []

    if not shipping_profile_id:
        try:
            sp_body = urllib.parse.urlencode(
                {
                    "title": sp_title,
                    "origin_country_iso": origin_country,
                    "origin_postal_code": clean_zip,
                    "primary_cost": primary_cost,
                    "secondary_cost": secondary_cost,
                    "min_processing_time": min_proc,
                    "max_processing_time": max_proc,
                    "processing_time_unit": "business_days",
                    "destination_country_iso": origin_country,
                    "min_delivery_days": min_del,
                    "max_delivery_days": max_del,
                }
            ).encode("utf-8")
            _, created_sp_raw = _http_request(
                f"https://openapi.etsy.com/v3/application/shops/{q_shop}/shipping-profiles",
                method="POST",
                headers=form_headers,
                body=sp_body,
            )
            created_sp = json.loads(created_sp_raw)
            shipping_profile_id = str(created_sp.get("shipping_profile_id") or "") or None
        except Exception as exc:
            raise _scope_guidance("Shipping Profile", exc) from exc

    # 2. Readiness state / processing profile (required by Etsy for physical listings)
    readiness_state_id: Optional[str] = None
    try:
        _, rs_raw = _http_request(
            f"https://openapi.etsy.com/v3/application/shops/{q_shop}/readiness-state-definitions",
            headers=base_headers,
        )
        rs_list = json.loads(rs_raw).get("results") or []
        if rs_list:
            readiness_state_id = str(rs_list[0].get("readiness_state_id") or "") or None
    except Exception:
        rs_list = []

    if not readiness_state_id:
        try:
            rs_body = urllib.parse.urlencode(
                {
                    "readiness_state": "ready_to_ship",
                    "min_processing_time": min_proc,
                    "max_processing_time": max_proc,
                    "processing_time_unit": "days",
                }
            ).encode("utf-8")
            _, created_rs_raw = _http_request(
                f"https://openapi.etsy.com/v3/application/shops/{q_shop}/readiness-state-definitions",
                method="POST",
                headers=form_headers,
                body=rs_body,
            )
            created_rs = json.loads(created_rs_raw)
            readiness_state_id = str(created_rs.get("readiness_state_id") or "") or None
        except Exception as exc:
            raise _scope_guidance("Processing Profile (readiness_state_id)", exc) from exc

    # 3. Return policy (required for active physical listings in non-EU shops; optional for drafts)
    return_policy_id: Optional[str] = None
    try:
        _, rp_raw = _http_request(
            f"https://openapi.etsy.com/v3/application/shops/{q_shop}/policies/return",
            headers=base_headers,
        )
        rp_list = json.loads(rp_raw).get("results") or []
        if rp_list:
            return_policy_id = str(rp_list[0].get("return_policy_id") or "") or None
    except Exception:
        rp_list = []

    if not return_policy_id:
        try:
            rp_fields: Dict[str, str] = {
                "accepts_returns": "true" if accepts_returns else "false",
                "accepts_exchanges": "true" if accepts_exchanges else "false",
            }
            if accepts_returns or accepts_exchanges:
                rp_fields["return_deadline"] = return_deadline
            _, created_rp_raw = _http_request(
                f"https://openapi.etsy.com/v3/application/shops/{q_shop}/policies/return",
                method="POST",
                headers=form_headers,
                body=urllib.parse.urlencode(rp_fields).encode("utf-8"),
            )
            created_rp = json.loads(created_rp_raw)
            return_policy_id = str(created_rp.get("return_policy_id") or "") or None
        except Exception:
            pass

    return shipping_profile_id, readiness_state_id, return_policy_id


def sync_etsy_shipping_and_policies(
    db_path: Optional[Path] = None,
    apply_to_etsy_listings: bool = False,
) -> Dict[str, Any]:
    """Push ToneVault's saved shipping origin, rates, processing times, and return policy to your live Etsy shop.

    Preserves Calculated shipping profiles untouched (never overwrites them with fixed rates), and optionally
    reassigns all existing real (non-demo) Etsy listings/drafts to the selected shipping profile.
    """
    from db import get_app_settings

    cred = _get_live_cred("etsy", db_path=db_path)
    if not cred:
        raise MarketplaceAuthError("Authenticate Etsy on the Channels tab before syncing shipping/policy settings.")
    shop_id = str(cred.get("shop_or_user_id") or "").strip()
    if not shop_id:
        raise MarketplaceAuthError("Etsy Shop ID is missing. Re-authenticate Etsy first.")

    settings = get_app_settings(db_path=db_path)
    q_shop = urllib.parse.quote(shop_id)
    base_headers = {
        "x-api-key": cred["api_key"],
        "Authorization": f"Bearer {cred['access_token']}",
        "Accept": "application/json",
    }
    form_headers = {**base_headers, "Content-Type": "application/x-www-form-urlencoded"}
    clean_zip = "".join(ch for ch in str(settings.get("origin_zip") or "") if ch.isdigit())[:5] or "37203"
    origin_country = str(settings.get("origin_country_iso") or "US").upper()[:2] or "US"
    sp_title = str(settings.get("default_shipping_profile_title") or "ToneVault Standard US Shipping")[:100]
    primary_cost = f"{float(settings.get('default_shipping_primary_cost', 25.0)):.2f}"
    secondary_cost = f"{float(settings.get('default_shipping_secondary_cost', 10.0)):.2f}"
    min_proc = str(int(settings.get("min_processing_days", 1)))
    max_proc = str(int(settings.get("max_processing_days", 3)))
    min_del = str(int(settings.get("min_delivery_days", 3)))
    max_del = str(int(settings.get("max_delivery_days", 7)))
    accepts_returns = bool(settings.get("accepts_returns", True))
    accepts_exchanges = bool(settings.get("accepts_exchanges", False))
    return_deadline = str(int(settings.get("return_deadline_days", 14)))
    preferred_sp_id = str(settings.get("etsy_shipping_profile_id") or "").strip()

    # Check existing profiles first so we detect whether the selected profile is Calculated
    chosen_sp_type = "manual"
    try:
        _, existing_sp_raw = _http_request(
            f"https://openapi.etsy.com/v3/application/shops/{q_shop}/shipping-profiles",
            headers=base_headers,
        )
        existing_sp_list = json.loads(existing_sp_raw).get("results") or []
        chosen_sp_obj = _select_etsy_shipping_profile(existing_sp_list, preferred_profile_id=preferred_sp_id)
        if chosen_sp_obj:
            chosen_sp_type = str(chosen_sp_obj.get("profile_type") or "manual").lower()
    except Exception:
        chosen_sp_obj = None

    # Ensure profiles exist (creates any missing ones with current settings)
    sp_id, rs_id, rp_id = _ensure_etsy_shop_profiles(shop_id, base_headers, origin_zip=clean_zip, db_path=db_path)
    updated_parts: List[str] = []

    # 1. Update Shipping Profile ONLY if manual/fixed (never clobber an Etsy Calculated profile!)
    if sp_id:
        if chosen_sp_type == "calculated":
            updated_parts.append(f"shipping_profile_calculated_preserved:{sp_id}")
        else:
            q_sp = urllib.parse.quote(sp_id)
            _, sp_raw = _http_request(
                f"https://openapi.etsy.com/v3/application/shops/{q_shop}/shipping-profiles/{q_sp}",
                method="PUT",
                headers=form_headers,
                body=urllib.parse.urlencode(
                    {
                        "title": sp_title,
                        "origin_country_iso": origin_country,
                        "origin_postal_code": clean_zip,
                        "min_processing_time": min_proc,
                        "max_processing_time": max_proc,
                        "processing_time_unit": "business_days",
                    }
                ).encode("utf-8"),
            )
            sp_obj = json.loads(sp_raw)
            updated_parts.append(f"shipping_profile:{sp_id}")
            dests = sp_obj.get("shipping_profile_destinations") or []
            if dests:
                dest_id = str(dests[0].get("shipping_profile_destination_id") or "")
                if dest_id:
                    _http_request(
                        f"https://openapi.etsy.com/v3/application/shops/{q_shop}/shipping-profiles/{q_sp}/destinations/{urllib.parse.quote(dest_id)}",
                        method="PUT",
                        headers=form_headers,
                        body=urllib.parse.urlencode(
                            {
                                "primary_cost": primary_cost,
                                "secondary_cost": secondary_cost,
                                "destination_country_iso": origin_country,
                                "min_delivery_days": min_del,
                                "max_delivery_days": max_del,
                            }
                        ).encode("utf-8"),
                    )
                    updated_parts.append(f"destination:{dest_id}")

    # 2. Update Processing Profile (readiness state) — reuse gracefully if Etsy returns 409 (already matches an existing definition)
    if rs_id:
        try:
            _http_request(
                f"https://openapi.etsy.com/v3/application/shops/{q_shop}/readiness-state-definitions/{urllib.parse.quote(rs_id)}",
                method="PUT",
                headers=form_headers,
                body=urllib.parse.urlencode(
                    {
                        "readiness_state": "ready_to_ship",
                        "min_processing_time": min_proc,
                        "max_processing_time": max_proc,
                        "processing_time_unit": "days",
                    }
                ).encode("utf-8"),
            )
            updated_parts.append(f"readiness_state:{rs_id}")
        except Exception as exc:
            msg = str(exc)
            if "409" in msg or "existing readiness state" in msg.lower():
                try:
                    _, rs_list_raw = _http_request(
                        f"https://openapi.etsy.com/v3/application/shops/{q_shop}/readiness-state-definitions",
                        headers=base_headers,
                    )
                    for rdef in json.loads(rs_list_raw).get("results") or []:
                        if (
                            str(rdef.get("readiness_state") or "").lower() == "ready_to_ship"
                            and int(rdef.get("min_processing_days") or 0) == int(min_proc)
                            and int(rdef.get("max_processing_days") or 0) == int(max_proc)
                        ):
                            rs_id = str(rdef.get("readiness_state_id") or rs_id)
                            break
                except Exception:
                    pass
                updated_parts.append(f"readiness_state_unchanged:{rs_id}")
            else:
                raise

    # 3. Update Return Policy
    if rp_id:
        rp_fields: Dict[str, str] = {
            "accepts_returns": "true" if accepts_returns else "false",
            "accepts_exchanges": "true" if accepts_exchanges else "false",
        }
        if accepts_returns or accepts_exchanges:
            rp_fields["return_deadline"] = return_deadline
        try:
            _http_request(
                f"https://openapi.etsy.com/v3/application/shops/{q_shop}/policies/return/{urllib.parse.quote(rp_id)}",
                method="PUT",
                headers=form_headers,
                body=urllib.parse.urlencode(rp_fields).encode("utf-8"),
            )
            updated_parts.append(f"return_policy:{rp_id}")
        except Exception:
            # If updating an existing policy conflicts with an identical policy on Etsy, ignore safely
            pass

    # 4. Optionally reassign all existing live/draft non-demo Etsy listings to the selected profile
    reassigned_count = 0
    reassign_errors: List[Dict[str, str]] = []
    if apply_to_etsy_listings and sp_id:
        uid = get_active_user_id()
        conn = get_connection(db_path)
        rows = conn.execute(
            """
            SELECT i.id AS item_id, i.sku, i.is_demo, i.weight_lbs, i.length_in, i.width_in, i.height_in,
                   i.boxed_weight_lbs, i.boxed_length_in, i.boxed_width_in, i.boxed_height_in,
                   l.external_listing_id
            FROM item_marketplace_listings l
            JOIN items i ON i.id = l.item_id
            WHERE i.user_id = ? AND l.marketplace_id = 'etsy'
            """,
            (uid,),
        ).fetchall()
        for r in rows:
            ext_id = str(r["external_listing_id"] or "")
            if not ext_id or _is_synthetic_local_id(ext_id):
                continue
            if r["is_demo"] or is_demo_item(item_id=r["item_id"], sku=r["sku"], db_path=db_path):
                continue
            boxed = resolve_item_boxed_dimensions(dict(r))
            patch_payload: Dict[str, Any] = {
                "shipping_profile_id": int(sp_id),
                "item_weight": boxed["weight_lbs"],
                "item_weight_unit": "lb",
                "item_length": boxed["length_in"],
                "item_width": boxed["width_in"],
                "item_height": boxed["height_in"],
                "item_dimensions_unit": "in",
            }
            if rs_id:
                patch_payload["readiness_state_id"] = int(rs_id)
            if rp_id:
                patch_payload["return_policy_id"] = int(rp_id)
            try:
                _http_request(
                    f"https://openapi.etsy.com/v3/application/shops/{q_shop}/listings/{urllib.parse.quote(ext_id)}",
                    method="PATCH",
                    headers={**base_headers, "Content-Type": "application/json"},
                    body=json.dumps(patch_payload).encode("utf-8"),
                )
                reassigned_count += 1
            except Exception as exc:
                reassign_errors.append({"sku": r["sku"], "listing_id": ext_id, "error": str(exc)})

    mode_desc = (
        f"Calculated profile #{sp_id} preserved"
        if chosen_sp_type == "calculated"
        else f"Fixed profile #{sp_id} (${primary_cost}/${secondary_cost}, ZIP {clean_zip})"
    )
    log_sync_event(
        "etsy_profiles_synced",
        f"Synced Etsy Shop #{shop_id}: {mode_desc}, processing ({min_proc}-{max_proc}d), return policy"
        + (f"; reassigned {reassigned_count} Etsy listing(s)." if apply_to_etsy_listings else "."),
        marketplace_id="etsy",
        details={
            "updated": updated_parts,
            "shipping_profile_type": chosen_sp_type,
            "reassigned_listings_count": reassigned_count,
            "origin_zip": clean_zip,
        },
        db_path=db_path,
    )
    return {
        "synced": True,
        "shop_id": shop_id,
        "shipping_profile_id": sp_id,
        "shipping_profile_type": chosen_sp_type,
        "readiness_state_id": rs_id,
        "return_policy_id": rp_id,
        "reassigned_listings_count": reassigned_count,
        "reassign_errors": reassign_errors,
        "updated": updated_parts,
    }


def publish_item_to_marketplace(
    item_id: str,
    marketplace_id: str,
    activate: bool = False,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Create a real listing (draft or active) on an authenticated marketplace via its official API."""
    from marketplaces import build_marketplace_listing_url
    from pricing import resolve_all_marketplace_prices

    if marketplace_id not in _PUBLISHABLE_MARKETPLACES:
        raise ValueError(
            f"{marketplace_id} does not support live API listing creation. Use Export Channel CSV/JSON instead."
        )

    uid = get_active_user_id()
    conn = get_connection(db_path)
    row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not row:
        raise ValueError(f"Item {item_id} not found.")
    item = row_to_dict(row)

    # Hard gate: demo items can NEVER be published to live marketplaces
    if is_demo_item(item_id=item_id, sku=item["sku"], db_path=db_path):
        log_sync_event(
            "demo_item_push_blocked",
            f"Blocked live publish to {marketplace_id} for demo item {item['sku']}.",
            item_id=item_id,
            marketplace_id=marketplace_id,
            details={"reason": "is_demo", "action": "publish"},
            db_path=db_path,
        )
        raise PermissionError(
            f"Demo item '{item['title']}' (is_demo=True) is strictly blocked from publishing to live marketplaces."
        )

    avail_qty = max(0, int(item["total_quantity"]) - int(item["reserved_quantity"]) - int(item["sold_quantity"]))
    if avail_qty < 1:
        raise ValueError(f"Item {item['sku']} has 0 available quantity and cannot be published.")

    # Prevent duplicate publishing if already linked to a real remote ID
    existing_lst = conn.execute(
        "SELECT external_listing_id, listing_url, status FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = ?",
        (item_id, marketplace_id),
    ).fetchone()
    if existing_lst and not _is_synthetic_local_id(existing_lst["external_listing_id"], marketplace_id=marketplace_id):
        return {
            "published": False,
            "already_live": True,
            "marketplace_id": marketplace_id,
            "item_id": item_id,
            "external_listing_id": existing_lst["external_listing_id"],
            "listing_url": existing_lst["listing_url"]
            or build_marketplace_listing_url(marketplace_id, existing_lst["external_listing_id"]),
            "status": existing_lst["status"],
        }

    cred = _get_live_cred(marketplace_id, db_path=db_path)
    if not cred:
        raise MarketplaceAuthError(
            f"Enable and authenticate {marketplace_id} on the Channels tab before publishing listings."
        )

    resolved_prices = resolve_all_marketplace_prices(item_id, db_path=db_path)
    price = round(float(resolved_prices.get(marketplace_id, item["base_price"])), 2)
    image_urls = _ensure_item_image_urls(item, db_path=db_path)
    use_sandbox = bool(cred.get("use_sandbox"))
    uploaded_photos = 0
    photo_warnings: List[str] = []
    matched_cat: Dict[str, Any] = match_channel_category(
        marketplace_id,
        item.get("category", ""),
        title=item.get("title", ""),
        brand=item.get("brand", ""),
        model=item.get("model", ""),
    )

    if marketplace_id == "etsy":
        shop_id = str(cred.get("shop_or_user_id") or "").strip()
        if not shop_id:
            raise MarketplaceAuthError("Etsy Shop ID is required to create listings. Re-authenticate Etsy first.")
        base_headers = {
            "x-api-key": cred["api_key"],
            "Authorization": f"Bearer {cred['access_token']}",
            "Accept": "application/json",
        }
        matched_cat = _resolve_etsy_taxonomy(
            item.get("category", ""),
            base_headers,
            title=item.get("title", ""),
            brand=item.get("brand", ""),
            model=item.get("model", ""),
        )
        taxonomy_id = int(matched_cat["category_id"])
        shipping_profile_id, readiness_state_id, return_policy_id = _ensure_etsy_shop_profiles(
            shop_id,
            base_headers,
            origin_zip=item.get("origin_zip") or None,
            db_path=db_path,
        )

        boxed = resolve_item_boxed_dimensions(item)
        form_fields: Dict[str, Any] = {
            "quantity": str(avail_qty),
            "title": str(item["title"])[:140],
            "description": str(item["description"] or item["title"]),
            "price": f"{price:.2f}",
            "who_made": "someone_else",
            "when_made": _map_etsy_when_made(item.get("year", "")),
            "is_supply": "false",
            "taxonomy_id": str(taxonomy_id),
            "type": "physical",
            "item_weight": f"{boxed['weight_lbs']:.2f}",
            "item_weight_unit": "lb",
            "item_length": str(boxed["length_in"]),
            "item_width": str(boxed["width_in"]),
            "item_height": str(boxed["height_in"]),
            "item_dimensions_unit": "in",
        }
        if shipping_profile_id:
            form_fields["shipping_profile_id"] = shipping_profile_id
        if readiness_state_id:
            form_fields["readiness_state_id"] = readiness_state_id
        if return_policy_id:
            form_fields["return_policy_id"] = return_policy_id

        try:
            _, raw_created = _http_request(
                f"https://openapi.etsy.com/v3/application/shops/{urllib.parse.quote(shop_id)}/listings",
                method="POST",
                headers={**base_headers, "Content-Type": "application/x-www-form-urlencoded"},
                body=urllib.parse.urlencode(form_fields).encode("utf-8"),
            )
        except Exception as exc:
            msg = str(exc)
            if "invalid_marketplace" in msg or "cannot sell this item on Etsy" in msg:
                raise ValueError(
                    f"Etsy rejected '{item['title']}': Etsy's marketplace policy only allows handmade items, "
                    "craft supplies, or vintage gear (20+ years old, year <= 2006). "
                    f"Modern used gear (year: '{item.get('year') or 'unspecified'}') cannot be listed on Etsy."
                ) from exc
            raise
        created = json.loads(raw_created)
        ext_id = str(created["listing_id"])

        # Upload up to 5 photos via multipart/form-data
        for rank, img_url in enumerate(image_urls[:5], start=1):
            try:
                img_bytes, ctype, fname = _download_image_bytes(img_url)
                mp_body, mp_ctype = _encode_multipart_image(
                    "image", fname, ctype, img_bytes, extra_fields={"rank": str(rank)}
                )
                _http_request(
                    f"https://openapi.etsy.com/v3/application/shops/{urllib.parse.quote(shop_id)}/listings/{urllib.parse.quote(ext_id)}/images",
                    method="POST",
                    headers={**base_headers, "Content-Type": mp_ctype},
                    body=mp_body,
                    timeout=25.0,
                )
                uploaded_photos += 1
            except Exception as exc:
                photo_warnings.append(f"Photo #{rank} upload skipped: {exc}")

        final_state = "draft"
        if activate:
            _http_request(
                f"https://openapi.etsy.com/v3/application/shops/{urllib.parse.quote(shop_id)}/listings/{urllib.parse.quote(ext_id)}",
                method="PATCH",
                headers={**base_headers, "Content-Type": "application/json"},
                body=json.dumps({"state": "active"}).encode("utf-8"),
            )
            final_state = "active"

        listing_url = (
            str(created.get("url") or f"https://www.etsy.com/listing/{ext_id}")
            if final_state == "active"
            else f"https://www.etsy.com/your/shops/me/tools/listings/{ext_id}"
        )

    elif marketplace_id == "facebook":
        catalog_id = str(cred.get("shop_or_user_id") or "").strip()
        if not catalog_id:
            raise MarketplaceAuthError("Meta Commerce Catalog ID is required to publish to Facebook.")
        if not image_urls:
            raise ValueError(
                f"Facebook Commerce Catalog requires at least one photo URL for '{item['title']}'. "
                "Ensure the item was imported with photos (or has a live Reverb listing)."
            )
        # Prefer existing real Reverb/Etsy listing URL as Meta product link, else PUBLIC_BASE_URL
        src_url_row = conn.execute(
            "SELECT listing_url, external_listing_id FROM item_marketplace_listings WHERE item_id = ? AND listing_url != ''",
            (item_id,),
        ).fetchall()
        product_link = next(
            (r["listing_url"] for r in src_url_row if not _is_synthetic_local_id(r["external_listing_id"])),
            os.environ.get("PUBLIC_BASE_URL", "https://tonevault.alexdziena.com").rstrip("/"),
        )
        cond_low = str(item.get("condition") or "").lower()
        fb_cond = "new" if ("mint" in cond_low or "brand new" in cond_low) else "used"
        fb_fields: Dict[str, str] = {
            "access_token": cred["access_token"],
            "retailer_id": item["sku"],
            "name": str(item["title"])[:150],
            "description": str(item["description"] or item["title"])[:5000],
            "availability": "in stock",
            "condition": fb_cond,
            "price": str(int(round(price * 100))),
            "currency": "USD",
            "inventory": str(avail_qty),
            "brand": str(item.get("brand") or "Custom")[:100],
            "fb_product_category": matched_cat["category_name"],
            "category": matched_cat.get("google_category_name") or matched_cat["category_name"],
            "product_type": str(item.get("category") or matched_cat["category_name"])[:750],
            "image_url": image_urls[0],
            "url": product_link,
        }
        if len(image_urls) > 1:
            fb_fields["additional_image_urls"] = json.dumps(image_urls[1:10])
        try:
            _, raw_fb = _http_request(
                f"https://graph.facebook.com/v20.0/{urllib.parse.quote(catalog_id)}/products",
                method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                body=urllib.parse.urlencode(fb_fields).encode("utf-8"),
            )
        except Exception as exc:
            msg = str(exc)
            if "Permissions error" in msg or '"code":200' in msg or '"code": 200' in msg:
                raise MarketplaceAuthError(
                    f"Meta Graph API returned Permissions error (code 200) writing to Catalog {catalog_id}. "
                    "In Meta Business Settings -> Users -> System Users -> select your System User: "
                    "(1) click Assign Assets -> Catalogs -> toggle ON 'Manage Catalog' (Full Control) for this catalog, "
                    "(2) click Generate New Token with BOTH 'catalog_management' AND 'business_management' permissions checked, "
                    "and (3) save the new token under Channels -> Facebook Marketplace."
                ) from exc
            raise
        fb_res = json.loads(raw_fb)
        ext_id = str(fb_res["id"])
        final_state = "active"
        uploaded_photos = min(len(image_urls), 10)
        listing_url = f"https://business.facebook.com/commerce/catalogs/{urllib.parse.quote(catalog_id)}/products/"

    elif marketplace_id == "reverb":
        base = "https://sandbox.reverb.com/api" if use_sandbox else "https://api.reverb.com/api"
        rev_body: Dict[str, Any] = {
            "title": str(item["title"]),
            "make": str(item.get("brand") or "Custom"),
            "model": str(item.get("model") or "Standard"),
            "description": str(item["description"] or item["title"]),
            "price": {"amount": f"{price:.2f}", "currency": "USD"},
            "sku": item["sku"],
            "has_inventory": True,
            "inventory": avail_qty,
            "publish": bool(activate),
        }
        if item.get("year"):
            rev_body["year"] = str(item["year"])
        if item.get("finish_color"):
            rev_body["finish"] = str(item["finish_color"])
        if image_urls:
            rev_body["photos"] = image_urls[:10]
        _, raw_rev = _http_request(
            f"{base}/listings",
            method="POST",
            headers={
                "Authorization": f"Bearer {cred['access_token']}",
                "Accept-Version": "3.0",
                "Content-Type": "application/hal+json",
                "Accept": "application/hal+json",
            },
            body=json.dumps(rev_body).encode("utf-8"),
        )
        rev_obj = json.loads(raw_rev)
        listing_obj = rev_obj.get("listing") or rev_obj
        ext_id = str(listing_obj["id"])
        final_state = "active" if activate else "draft"
        uploaded_photos = len(image_urls[:10])
        listing_url = ((listing_obj.get("_links") or {}).get("web") or {}).get("href") or build_marketplace_listing_url(
            "reverb", ext_id
        )

    elif marketplace_id == "depop":
        base = "https://partnerapi-staging.depop.com" if use_sandbox else "https://partnerapi.depop.com"
        depop_body: Dict[str, Any] = {
            "sku": item["sku"],
            "description": f"{item['title']}\n\n{item.get('description') or ''}".strip()[:1000],
            "price_currency": "USD",
            "price_amount": f"{price:.2f}",
            "national_shipping_cost": "15.00",
            "quantity": avail_qty,
            "condition": _map_depop_condition(item.get("condition", "")),
            "brand_name": str(item.get("brand") or "Other"),
            "address": {"country_code": "US"},
            "pictures": [{"url": u} for u in image_urls[:4]],
        }
        _, raw_dp = _http_request(
            f"{base}/api/v1/products/",
            method="POST",
            headers={
                "Authorization": f"Bearer {cred['access_token']}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            body=json.dumps(depop_body).encode("utf-8"),
        )
        dp_obj = json.loads(raw_dp)
        ext_id = str(dp_obj.get("product_id") or dp_obj.get("slug") or item["sku"])
        slug = str(dp_obj.get("slug") or ext_id)
        final_state = "active"
        uploaded_photos = len(image_urls[:4])
        listing_url = build_marketplace_listing_url("depop", slug)

    elif marketplace_id == "ebay":
        base = "https://api.sandbox.ebay.com" if use_sandbox else "https://api.ebay.com"
        sku_q = urllib.parse.quote(item["sku"])
        ebay_body = _build_ebay_inventory_item_body(item, avail_qty, matched_cat, image_urls)
        _ebay_inventory_put(
            f"{base}/sell/inventory/v1/inventory_item/{sku_q}",
            headers={
                "Authorization": f"Bearer {cred['access_token']}",
                "Content-Type": "application/json",
                "Content-Language": "en-US",
                "Accept": "application/json",
            },
            body=json.dumps(ebay_body).encode("utf-8"),
        )
        ext_id = item["sku"]
        final_state = "draft"
        uploaded_photos = len(image_urls[:12])
        listing_url = ""

    else:
        raise ValueError(f"Unsupported publish channel: {marketplace_id}")

    _save_published_listing_row(
        item=item,
        marketplace_id=marketplace_id,
        external_listing_id=ext_id,
        listing_url=listing_url,
        resolved_price=price,
        quantity=avail_qty,
        status=final_state,
        matched_category=matched_cat,
        db_path=db_path,
    )
    if marketplace_id == "ebay" and activate:
        act_res = activate_ebay_draft(item_id=item_id, db_path=db_path)
        ext_id = str(act_res.get("external_listing_id") or ext_id)
        listing_url = str(act_res.get("listing_url") or listing_url)
        final_state = str(act_res.get("status") or "active")
    log_sync_event(
        "live_listing_published",
        (
            f"Published {item['sku']} to {marketplace_id} ({final_state}, ID={ext_id}, "
            f"category='{matched_cat['category_name']}' [{matched_cat['confidence']}%], photos={uploaded_photos})"
        ),
        item_id=item_id,
        marketplace_id=marketplace_id,
        details={
            "external_listing_id": ext_id,
            "listing_url": listing_url,
            "status": final_state,
            "price": price,
            "uploaded_photos": uploaded_photos,
            "photo_warnings": photo_warnings,
            "matched_category": matched_cat,
        },
        db_path=db_path,
    )
    return {
        "published": True,
        "marketplace_id": marketplace_id,
        "item_id": item_id,
        "sku": item["sku"],
        "external_listing_id": ext_id,
        "listing_url": listing_url,
        "status": final_state,
        "price": price,
        "uploaded_photos": uploaded_photos,
        "photo_warnings": photo_warnings,
        "matched_category": matched_cat,
    }


def bulk_publish_items_to_marketplace(
    item_ids: List[str],
    marketplace_id: str,
    activate: bool = False,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Publish multiple non-demo items to an authenticated marketplace, collecting per-item results."""
    results: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    published_count = 0
    skipped_count = 0

    for iid in item_ids:
        try:
            res = publish_item_to_marketplace(iid, marketplace_id, activate=activate, db_path=db_path)
            results.append(res)
            if res.get("published"):
                published_count += 1
            else:
                skipped_count += 1
        except Exception as exc:
            errors.append({"item_id": iid, "error": str(exc)})

    return {
        "marketplace_id": marketplace_id,
        "published_count": published_count,
        "skipped_count": skipped_count,
        "error_count": len(errors),
        "results": results,
        "errors": errors,
    }


def push_live_attributes_to_marketplace(
    item_id: str,
    marketplace_id: str,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Push current item attributes and fuzzy-matched category to an already-published live channel listing."""
    from pricing import resolve_all_marketplace_prices

    if marketplace_id not in _PUBLISHABLE_MARKETPLACES:
        return {"pushed": False, "marketplace_id": marketplace_id, "reason": "no_public_write_api"}

    uid = get_active_user_id()
    conn = get_connection(db_path)
    row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not row:
        raise ValueError(f"Item {item_id} not found.")
    item = row_to_dict(row)

    # Hard gate: demo items can NEVER be pushed to live marketplaces
    if is_demo_item(item_id=item_id, sku=item["sku"], db_path=db_path):
        log_sync_event(
            "demo_item_push_blocked",
            f"Blocked live {marketplace_id} attribute/category sync for demo item {item['sku']}.",
            item_id=item_id,
            marketplace_id=marketplace_id,
            details={"reason": "is_demo", "action": "sync_attributes"},
            db_path=db_path,
        )
        return {"pushed": False, "marketplace_id": marketplace_id, "reason": "demo_item_blocked"}

    lst = conn.execute(
        "SELECT * FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = ?",
        (item_id, marketplace_id),
    ).fetchone()
    if not lst or _is_synthetic_local_id(lst["external_listing_id"], marketplace_id=marketplace_id):
        return {"pushed": False, "marketplace_id": marketplace_id, "reason": "not_published_remotely"}

    cred = _get_live_cred(marketplace_id, db_path=db_path)
    if not cred:
        return {"pushed": False, "marketplace_id": marketplace_id, "reason": "not_authenticated"}

    ext_id = str(lst["external_listing_id"])
    avail_qty = max(0, int(item["total_quantity"]) - int(item["reserved_quantity"]) - int(item["sold_quantity"]))
    resolved_prices = resolve_all_marketplace_prices(item_id, db_path=db_path)
    price = round(float(resolved_prices.get(marketplace_id, item["base_price"])), 2)
    use_sandbox = bool(cred.get("use_sandbox"))

    matched_cat: Dict[str, Any] = match_channel_category(
        marketplace_id,
        item.get("category", ""),
        title=item.get("title", ""),
        brand=item.get("brand", ""),
        model=item.get("model", ""),
    )

    if marketplace_id == "facebook":
        cond_low = str(item.get("condition") or "").lower()
        fb_cond = "new" if ("mint" in cond_low or "brand new" in cond_low) else "used"
        fb_update: Dict[str, str] = {
            "access_token": cred["access_token"],
            "name": str(item["title"])[:150],
            "description": str(item["description"] or item["title"])[:5000],
            "brand": str(item.get("brand") or "Custom")[:100],
            "condition": fb_cond,
            "price": str(int(round(price * 100))),
            "currency": "USD",
            "inventory": str(avail_qty),
            "availability": "in stock" if avail_qty > 0 else "out of stock",
            "fb_product_category": matched_cat["category_name"],
            "category": matched_cat.get("google_category_name") or matched_cat["category_name"],
            "product_type": str(item.get("category") or matched_cat["category_name"])[:750],
        }
        status_code, _ = _http_request(
            f"https://graph.facebook.com/v20.0/{urllib.parse.quote(ext_id)}",
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            body=urllib.parse.urlencode(fb_update).encode("utf-8"),
        )

    elif marketplace_id == "etsy":
        shop_id = str(cred.get("shop_or_user_id") or "").strip()
        if not shop_id:
            raise MarketplaceAuthError("Etsy Shop ID is required to sync listings.")
        base_headers = {
            "x-api-key": cred["api_key"],
            "Authorization": f"Bearer {cred['access_token']}",
            "Accept": "application/json",
        }
        matched_cat = _resolve_etsy_taxonomy(
            item.get("category", ""),
            base_headers,
            title=item.get("title", ""),
            brand=item.get("brand", ""),
            model=item.get("model", ""),
        )
        boxed = resolve_item_boxed_dimensions(item)
        patch_payload: Dict[str, Any] = {
            "title": str(item["title"])[:140],
            "description": str(item["description"] or item["title"]),
            "taxonomy_id": int(matched_cat["category_id"]),
            "item_weight": boxed["weight_lbs"],
            "item_weight_unit": "lb",
            "item_length": boxed["length_in"],
            "item_width": boxed["width_in"],
            "item_height": boxed["height_in"],
            "item_dimensions_unit": "in",
        }
        try:
            status_code, _ = _http_request(
                f"https://openapi.etsy.com/v3/application/shops/{urllib.parse.quote(shop_id)}/listings/{urllib.parse.quote(ext_id)}",
                method="PATCH",
                headers={**base_headers, "Content-Type": "application/json"},
                body=json.dumps(patch_payload).encode("utf-8"),
            )
        except Exception as exc:
            msg = str(exc)
            if "unable to ship domestically" in msg.lower():
                lpg = boxed["length_in"] + 2 * (boxed["width_in"] + boxed["height_in"])
                raise MarketplaceAuthError(
                    f"Etsy shipping profile rejected boxed dimensions ({boxed['weight_lbs']:g} lbs, "
                    f"{boxed['length_in']}x{boxed['width_in']}x{boxed['height_in']}\", L+G={lpg}\"). "
                    "Check that your Etsy Calculated Shipping profile & Shop Manager -> Settings -> Shipping settings -> "
                    "Package preferences support this box size/carrier (USPS Priority max 108\" L+G / Ground Advantage max 130\" L+G / 70 lbs). "
                    f"(Etsy detail: {msg})"
                ) from exc
            raise

    elif marketplace_id == "reverb":
        base = "https://sandbox.reverb.com/api" if use_sandbox else "https://api.reverb.com/api"
        rev_update: Dict[str, Any] = {
            "title": str(item["title"]),
            "make": str(item.get("brand") or "Custom"),
            "model": str(item.get("model") or "Standard"),
            "description": str(item["description"] or item["title"]),
        }
        if item.get("year"):
            rev_update["year"] = str(item["year"])
        if item.get("finish_color"):
            rev_update["finish"] = str(item["finish_color"])
        status_code, _ = _http_request(
            f"{base}/listings/{urllib.parse.quote(ext_id)}",
            method="PUT",
            headers={
                "Authorization": f"Bearer {cred['access_token']}",
                "Accept-Version": "3.0",
                "Content-Type": "application/hal+json",
                "Accept": "application/hal+json",
            },
            body=json.dumps(rev_update).encode("utf-8"),
        )

    elif marketplace_id == "depop":
        base = "https://partnerapi-staging.depop.com" if use_sandbox else "https://partnerapi.depop.com"
        by_path = _depop_product_path(ext_id)
        dp_update: Dict[str, Any] = {
            "description": f"{item['title']}\n\n{item.get('description') or ''}".strip()[:1000],
            "brand_name": str(item.get("brand") or "Other"),
            "condition": _map_depop_condition(item.get("condition", "")),
            "price_amount": f"{price:.2f}",
        }
        status_code, _ = _http_request(
            f"{base}/api/v1/products/{by_path}/",
            method="PATCH",
            headers={
                "Authorization": f"Bearer {cred['access_token']}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            body=json.dumps(dp_update).encode("utf-8"),
        )

    elif marketplace_id == "ebay":
        base = "https://api.sandbox.ebay.com" if use_sandbox else "https://api.ebay.com"
        sku_q = urllib.parse.quote(item["sku"])
        image_urls = _ensure_item_image_urls(item, db_path=db_path)
        ebay_headers = {
            "Authorization": f"Bearer {cred['access_token']}",
            "Content-Type": "application/json",
            "Content-Language": "en-US",
            "Accept": "application/json",
        }
        ebay_body = _build_ebay_inventory_item_body(item, avail_qty, matched_cat, image_urls)
        status_code, _ = _ebay_inventory_put(
            f"{base}/sell/inventory/v1/inventory_item/{sku_q}",
            headers=ebay_headers,
            body=json.dumps(ebay_body).encode("utf-8"),
        )

        # In eBay's Sell Inventory API, live listingDescription, price, categoryId, and
        # availableQuantity live on the Offer object (which overrides inventory_item.product.description).
        # Updating only inventory_item leaves live eBay descriptions & prices stale until updateOffer runs.
        offers_list: List[Dict[str, Any]] = []
        try:
            _, offers_raw = _http_request(
                f"{base}/sell/inventory/v1/offer?sku={sku_q}",
                headers=ebay_headers,
            )
            offers_list = (json.loads(offers_raw) if offers_raw.strip() else {}).get("offers") or []
        except Exception as exc:
            if "404" not in str(exc) and "25713" not in str(exc):
                raise

        updated_offers = 0
        read_only_offer_keys = {"offerId", "sku", "marketplaceId", "format", "status", "listing"}
        new_description = str(item.get("description") or item["title"])
        for off in offers_list:
            offer_id = str(off.get("offerId") or "").strip()
            if not offer_id:
                continue
            existing_cat_id = str(off.get("categoryId") or "").strip()
            offer_update: Dict[str, Any] = {
                k: v for k, v in off.items() if k not in read_only_offer_keys and v is not None
            }
            offer_update["availableQuantity"] = avail_qty
            offer_update["listingDescription"] = new_description
            offer_update["categoryId"] = str(matched_cat["category_id"]) or existing_cat_id
            existing_pricing = dict(off.get("pricingSummary") or {})
            existing_pricing["price"] = {"value": f"{price:.2f}", "currency": "USD"}
            offer_update["pricingSummary"] = existing_pricing
            offer_url = f"{base}/sell/inventory/v1/offer/{urllib.parse.quote(offer_id)}"
            try:
                status_code, _ = _ebay_inventory_put(
                    offer_url,
                    headers=ebay_headers,
                    body=json.dumps(offer_update).encode("utf-8"),
                )
            except Exception:
                # eBay can reject changing categoryId on an active listing with watchers/offers;
                # retry keeping the existing categoryId so description/price/quantity still propagate.
                if existing_cat_id and offer_update.get("categoryId") != existing_cat_id:
                    offer_update["categoryId"] = existing_cat_id
                    status_code, _ = _ebay_inventory_put(
                        offer_url,
                        headers=ebay_headers,
                        body=json.dumps(offer_update).encode("utf-8"),
                    )
                else:
                    raise
            updated_offers += 1

        # Fallback for listings published via Trading API AddFixedPriceItem (no Sell Inventory Offer)
        if updated_offers == 0 and str(ext_id).isdigit():
            xml_body = (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<ReviseFixedPriceItemRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
                "<Item>"
                f"<ItemID>{xml_escape(str(ext_id))}</ItemID>"
                f"<Title>{xml_escape(str(item['title'])[:80])}</Title>"
                f"<Description>{xml_escape(new_description)}</Description>"
                f"<StartPrice>{price:.2f}</StartPrice>"
                f"<Quantity>{avail_qty}</Quantity>"
                "</Item>"
                "</ReviseFixedPriceItemRequest>"
            ).encode("utf-8")
            status_code, xml_resp = _http_request(
                f"{base}/ws/api.dll",
                method="POST",
                headers={
                    "X-EBAY-API-CALL-NAME": "ReviseFixedPriceItem",
                    "X-EBAY-API-SITEID": "0",
                    "X-EBAY-API-COMPATIBILITY-LEVEL": "1271",
                    "X-EBAY-API-IAF-TOKEN": cred["access_token"],
                    "Content-Type": "text/xml",
                },
                body=xml_body,
            )
            if "<Ack>Failure</Ack>" in (xml_resp or ""):
                err_msgs = re.findall(r"<LongMessage>(.*?)</LongMessage>", xml_resp or "", flags=re.DOTALL)
                raise MarketplaceAuthError(
                    "eBay ReviseFixedPriceItem failed: " + ("; ".join(err_msgs) or xml_resp[:240])
                )
    else:
        return {"pushed": False, "marketplace_id": marketplace_id, "reason": "unsupported"}

    conn.execute(
        """
        UPDATE item_marketplace_listings
        SET synced_attribute_revision = ?, matched_category_id = ?, matched_category_name = ?,
            matched_category_confidence = ?, last_synced_at = ?
        WHERE id = ?
        """,
        (
            int(item.get("attribute_revision") or 1),
            str(matched_cat["category_id"]),
            str(matched_cat["category_name"]),
            int(matched_cat["confidence"]),
            time.time(),
            lst["id"],
        ),
    )
    log_sync_event(
        "live_attributes_synced",
        (
            f"Synced {item['sku']} to {marketplace_id} (ID={ext_id}, "
            f"category='{matched_cat['category_name']}' [{matched_cat['confidence']}%], HTTP {status_code})"
        ),
        item_id=item_id,
        marketplace_id=marketplace_id,
        details={
            "external_listing_id": ext_id,
            "http_status": status_code,
            "matched_category": matched_cat,
        },
        db_path=db_path,
    )
    return {
        "pushed": True,
        "marketplace_id": marketplace_id,
        "item_id": item_id,
        "sku": item["sku"],
        "external_listing_id": ext_id,
        "http_status": status_code,
        "matched_category": matched_cat,
    }


def sync_item_live_channels(
    item_id: str,
    marketplace_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Sync attributes + fuzzy-matched categories for an item across one or all live remote channels."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    if marketplace_id:
        targets = [marketplace_id]
    else:
        rows = conn.execute(
            """
            SELECT l.marketplace_id, l.external_listing_id
            FROM item_marketplace_listings l
            JOIN items i ON i.id = l.item_id
            JOIN user_marketplaces um ON um.marketplace_id = l.marketplace_id AND um.user_id = i.user_id
            WHERE i.user_id = ? AND l.item_id = ? AND um.enabled = 1
            """,
            (uid, item_id),
        ).fetchall()
        targets = [
            r["marketplace_id"]
            for r in rows
            if r["marketplace_id"] in _PUBLISHABLE_MARKETPLACES
            and not _is_synthetic_local_id(r["external_listing_id"], marketplace_id=r["marketplace_id"])
        ]

    synced: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    for mp_id in targets:
        try:
            res = push_live_attributes_to_marketplace(item_id, mp_id, db_path=db_path)
            if res.get("pushed"):
                synced.append(res)
            elif marketplace_id:
                errors.append({"marketplace_id": mp_id, "error": str(res.get("reason") or "Sync skipped")})
        except Exception as exc:
            errors.append({"marketplace_id": mp_id, "error": str(exc)})

    return {
        "item_id": item_id,
        "synced_count": len(synced),
        "error_count": len(errors),
        "synced": synced,
        "errors": errors,
    }


def activate_etsy_draft(
    item_id: str,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Publish an existing unpublished Etsy draft listing live (PATCH state='active')."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not row:
        raise ValueError(f"Item {item_id} not found.")
    item = row_to_dict(row)

    # Hard gate: demo items can NEVER be published live
    if is_demo_item(item_id=item_id, sku=item["sku"], db_path=db_path):
        log_sync_event(
            "demo_item_push_blocked",
            f"Blocked live Etsy draft publish for demo item {item['sku']}.",
            item_id=item_id,
            marketplace_id="etsy",
            details={"reason": "is_demo", "action": "activate_etsy_draft"},
            db_path=db_path,
        )
        raise PermissionError(
            f"Demo item '{item['title']}' (is_demo=True) is strictly blocked from publishing to live marketplaces."
        )

    avail_qty = max(0, int(item["total_quantity"]) - int(item["reserved_quantity"]) - int(item["sold_quantity"]))
    if avail_qty < 1:
        raise ValueError(f"Item {item['sku']} has 0 available quantity and cannot be published live on Etsy.")

    lst = conn.execute(
        "SELECT * FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'etsy'",
        (item_id,),
    ).fetchone()
    if not lst or _is_synthetic_local_id(lst["external_listing_id"]):
        raise ValueError(f"Item {item['sku']} does not have a remote Etsy draft to publish.")

    ext_id = str(lst["external_listing_id"])
    if str(lst["status"] or "").lower() == "active":
        return {
            "activated": False,
            "already_active": True,
            "marketplace_id": "etsy",
            "item_id": item_id,
            "sku": item["sku"],
            "external_listing_id": ext_id,
            "listing_url": lst["listing_url"] or f"https://www.etsy.com/listing/{ext_id}",
            "status": "active",
        }
    if str(lst["status"] or "").lower() != "draft":
        raise ValueError(f"Etsy listing {ext_id} for {item['sku']} is in status '{lst['status']}', not 'draft'.")

    cred = _get_live_cred("etsy", db_path=db_path)
    if not cred:
        raise MarketplaceAuthError("Enable and authenticate Etsy on the Channels tab before publishing drafts.")
    shop_id = str(cred.get("shop_or_user_id") or "").strip()
    if not shop_id:
        raise MarketplaceAuthError("Etsy Shop ID is required to publish drafts. Re-authenticate Etsy first.")

    base_headers = {
        "x-api-key": cred["api_key"],
        "Authorization": f"Bearer {cred['access_token']}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    try:
        _, raw_resp = _http_request(
            f"https://openapi.etsy.com/v3/application/shops/{urllib.parse.quote(shop_id)}/listings/{urllib.parse.quote(ext_id)}",
            method="PATCH",
            headers=base_headers,
            body=json.dumps({"state": "active"}).encode("utf-8"),
        )
    except Exception as exc:
        msg = str(exc)
        if "invalid_marketplace" in msg or "cannot sell this item on Etsy" in msg:
            raise ValueError(
                f"Etsy rejected activating '{item['title']}': Etsy only allows handmade items, craft supplies, "
                "or vintage gear (20+ years old, year <= 2006)."
            ) from exc
        raise

    resp_obj = json.loads(raw_resp) if raw_resp else {}
    live_url = str(resp_obj.get("url") or f"https://www.etsy.com/listing/{ext_id}")
    conn.execute(
        """
        UPDATE item_marketplace_listings
        SET status = 'active', listing_url = ?, last_synced_at = ?
        WHERE id = ?
        """,
        (live_url, time.time(), lst["id"]),
    )
    log_sync_event(
        "etsy_draft_published",
        f"Published Etsy draft {ext_id} live for {item['sku']} ({live_url})",
        item_id=item_id,
        marketplace_id="etsy",
        details={"external_listing_id": ext_id, "listing_url": live_url, "status": "active"},
        db_path=db_path,
    )
    return {
        "activated": True,
        "already_active": False,
        "marketplace_id": "etsy",
        "item_id": item_id,
        "sku": item["sku"],
        "external_listing_id": ext_id,
        "listing_url": live_url,
        "status": "active",
    }


def bulk_activate_etsy_drafts(
    item_ids: List[str],
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Publish multiple selected Etsy draft listings live, skipping items without unpublished Etsy drafts."""
    conn = get_connection(db_path)
    results: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    activated_count = 0
    skipped_count = 0

    for iid in item_ids:
        # Demo items always explicitly blocked & recorded
        if is_demo_item(item_id=iid, db_path=db_path):
            try:
                activate_etsy_draft(iid, db_path=db_path)
            except Exception as exc:
                errors.append({"item_id": iid, "error": str(exc)})
            continue

        lst = conn.execute(
            "SELECT external_listing_id, status FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'etsy'",
            (iid,),
        ).fetchone()
        if not lst or _is_synthetic_local_id(lst["external_listing_id"]) or str(lst["status"] or "").lower() != "draft":
            skipped_count += 1
            continue

        try:
            res = activate_etsy_draft(iid, db_path=db_path)
            results.append(res)
            if res.get("activated"):
                activated_count += 1
            else:
                skipped_count += 1
        except Exception as exc:
            errors.append({"item_id": iid, "error": str(exc)})

    return {
        "marketplace_id": "etsy",
        "activated_count": activated_count,
        "skipped_count": skipped_count,
        "error_count": len(errors),
        "results": results,
        "errors": errors,
    }


def _get_ebay_business_policies(base: str, headers: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """Fetch default US eBay Business Policies, returning None if account is not opted in (errorId 20403)."""
    policy_specs = [
        ("fulfillment", f"{base}/sell/account/v1/fulfillment_policy?marketplace_id=EBAY_US", "fulfillmentPolicies", "fulfillmentPolicyId"),
        ("payment", f"{base}/sell/account/v1/payment_policy?marketplace_id=EBAY_US", "paymentPolicies", "paymentPolicyId"),
        ("return", f"{base}/sell/account/v1/return_policy?marketplace_id=EBAY_US", "returnPolicies", "returnPolicyId"),
    ]
    resolved: Dict[str, Any] = {}
    for key, url, list_key, id_key in policy_specs:
        try:
            _, raw = _http_request(url, headers=headers)
        except Exception as exc:
            msg = str(exc)
            if "20403" in msg or "not eligible for Business Policy" in msg or "404" in msg:
                return None
            raise
        data = json.loads(raw) if raw.strip() else {}
        policies = data.get(list_key) or []
        if not policies:
            return None
        chosen = next((p for p in policies if p.get("categoryTypes") and any(ct.get("default") for ct in p.get("categoryTypes") or [])), policies[0])
        pid = str(chosen.get(id_key) or "").strip()
        if not pid:
            return None
        resolved[id_key] = pid
        if key == "fulfillment":
            resolved["fulfillment_policy"] = chosen
    return resolved


def _ensure_ebay_inventory_location(base: str, headers: Dict[str, str], settings: Dict[str, Any]) -> str:
    """Return an existing enabled eBay merchantLocationKey or create one from ToneVault's origin ZIP."""
    try:
        _, raw = _http_request(f"{base}/sell/inventory/v1/location?limit=10", headers=headers)
        data = json.loads(raw) if raw.strip() else {}
        for loc in data.get("locations") or []:
            key = str(loc.get("merchantLocationKey") or "").strip()
            status = str(loc.get("merchantLocationStatus") or "ENABLED").upper()
            if key and status == "ENABLED":
                return key
    except Exception:
        pass

    origin_zip = str(settings.get("origin_zip") or "11218").strip() or "11218"
    origin_country = str(settings.get("origin_country_iso") or "US").strip().upper() or "US"
    loc_key = f"tonevault-{origin_country.lower()}-{re.sub(r'[^A-Za-z0-9_-]', '', origin_zip)[:16]}"
    loc_body = {
        "location": {
            "address": {
                "postalCode": origin_zip,
                "country": origin_country,
            }
        },
        "locationTypes": ["WAREHOUSE"],
        "name": f"ToneVault Primary ({origin_zip})",
        "merchantLocationStatus": "ENABLED",
    }
    _http_request(
        f"{base}/sell/inventory/v1/location/{urllib.parse.quote(loc_key)}",
        method="POST",
        headers=headers,
        body=json.dumps(loc_body).encode("utf-8"),
    )
    return loc_key


def _publish_ebay_via_sell_inventory_offer(
    base: str,
    cred: Dict[str, Any],
    item: Dict[str, Any],
    avail_qty: int,
    price: float,
    matched_cat: Dict[str, Any],
    image_urls: List[str],
    policies: Dict[str, Any],
    settings: Dict[str, Any],
) -> Tuple[str, List[str]]:
    """Create (or reuse) an eBay Sell Inventory Offer and publish it, returning (live listingId, policy_warnings)."""
    boxed = resolve_item_boxed_dimensions(item)
    policy_check = validate_ebay_fulfillment_policy_for_item(
        policies.get("fulfillment_policy"),
        boxed,
        item_category=str(item.get("category") or ""),
    )
    if not policy_check["compatible"]:
        raise MarketplaceAuthError("Shipping policy incompatible: " + " ".join(policy_check["blocking_errors"]))

    headers = {
        "Authorization": f"Bearer {cred['access_token']}",
        "Content-Type": "application/json",
        "Content-Language": "en-US",
        "Accept": "application/json",
    }
    sku = str(item["sku"])
    sku_q = urllib.parse.quote(sku)

    # Ensure Inventory Item is current (including boxed MAILING_BOX packageWeightAndSize)
    inv_body = _build_ebay_inventory_item_body(item, avail_qty, matched_cat, image_urls)
    _ebay_inventory_put(
        f"{base}/sell/inventory/v1/inventory_item/{sku_q}",
        headers=headers,
        body=json.dumps(inv_body).encode("utf-8"),
    )

    merchant_loc_key = _ensure_ebay_inventory_location(base, headers, settings)
    offer_payload: Dict[str, Any] = {
        "sku": sku,
        "marketplaceId": "EBAY_US",
        "format": "FIXED_PRICE",
        "availableQuantity": avail_qty,
        "categoryId": str(matched_cat["category_id"]),
        "listingDescription": str(item.get("description") or item["title"]),
        "merchantLocationKey": merchant_loc_key,
        "pricingSummary": {
            "price": {"value": f"{price:.2f}", "currency": "USD"},
        },
        "listingPolicies": {
            "fulfillmentPolicyId": policies["fulfillmentPolicyId"],
            "paymentPolicyId": policies["paymentPolicyId"],
            "returnPolicyId": policies["returnPolicyId"],
        },
    }

    offer_id = ""
    try:
        _, offers_raw = _http_request(f"{base}/sell/inventory/v1/offer?sku={sku_q}", headers=headers)
        existing_offers = (json.loads(offers_raw) if offers_raw.strip() else {}).get("offers") or []
        for off in existing_offers:
            if str(off.get("status") or "").upper() == "PUBLISHED":
                existing_lid = str((off.get("listing") or {}).get("listingId") or "").strip()
                if existing_lid:
                    return existing_lid, policy_check["warnings"]
        if existing_offers:
            offer_id = str(existing_offers[0].get("offerId") or "").strip()
    except Exception as exc:
        if "404" not in str(exc) and "25713" not in str(exc):
            raise

    if offer_id:
        _http_request(
            f"{base}/sell/inventory/v1/offer/{urllib.parse.quote(offer_id)}",
            method="PUT",
            headers=headers,
            body=json.dumps(offer_payload).encode("utf-8"),
        )
    else:
        _, create_raw = _http_request(
            f"{base}/sell/inventory/v1/offer",
            method="POST",
            headers=headers,
            body=json.dumps(offer_payload).encode("utf-8"),
        )
        offer_id = str((json.loads(create_raw) if create_raw.strip() else {}).get("offerId") or "").strip()
        if not offer_id:
            raise MarketplaceAuthError("eBay did not return an offerId when creating the Offer.")

    try:
        _, pub_raw = _http_request(
            f"{base}/sell/inventory/v1/offer/{urllib.parse.quote(offer_id)}/publish",
            method="POST",
            headers=headers,
            body=b"",
        )
    except Exception as exc:
        msg = str(exc)
        low = msg.lower()
        if "media" in low or "shipping service" in low or "shippingservice" in low:
            raise MarketplaceAuthError(
                "eBay rejected publishing due to a shipping service in your Business Policy (for example, USPS Media Mail "
                "is not allowed for Musical Instruments & Gear). Edit your Shipping Policy at https://www.ebay.com/bp/manage "
                f"to use USPS Ground Advantage / Priority Mail or UPS Ground, then retry Publish Draft. (eBay detail: {msg})"
            ) from exc
        raise
    pub_obj = json.loads(pub_raw) if pub_raw.strip() else {}
    listing_id = str(pub_obj.get("listingId") or "").strip()
    if not listing_id:
        raise MarketplaceAuthError(f"eBay published Offer {offer_id} without returning a listingId.")
    return listing_id, policy_check["warnings"]


def _publish_ebay_via_trading_api(
    base: str,
    cred: Dict[str, Any],
    item: Dict[str, Any],
    avail_qty: int,
    price: float,
    matched_cat: Dict[str, Any],
    image_urls: List[str],
    settings: Dict[str, Any],
) -> str:
    """Publish a live fixed-price listing via eBay Trading API AddFixedPriceItem (no Business Policies required)."""
    boxed = resolve_item_boxed_dimensions(item)
    weight_major = int(boxed["weight_lbs"])
    weight_minor = max(0, int(round((boxed["weight_lbs"] - weight_major) * 16.0)))
    if weight_minor >= 16:
        weight_major += 1
        weight_minor = 0

    origin_zip = str(item.get("origin_zip") or settings.get("origin_zip") or "11218").strip() or "11218"
    origin_country = str(settings.get("origin_country_iso") or "US").strip().upper() or "US"
    valid_dispatch = [1, 2, 3, 4, 5, 10, 15, 20, 30]
    raw_proc = max(1, int(settings.get("max_processing_days") or 3))
    dispatch_days = next((d for d in valid_dispatch if d >= raw_proc), 30)

    cond_low = str(item.get("condition") or "").lower()
    cond_id = 7000 if ("poor" in cond_low or "parts" in cond_low) else 3000

    accepts_returns = bool(settings.get("accepts_returns", True))
    ret_days = int(settings.get("return_deadline_days") or 30)
    if ret_days >= 60:
        ret_within = "Days_60"
    elif ret_days >= 30:
        ret_within = "Days_30"
    else:
        ret_within = "Days_14"

    if accepts_returns:
        return_xml = (
            "<ReturnPolicy>"
            "<ReturnsAcceptedOption>ReturnsAccepted</ReturnsAcceptedOption>"
            f"<ReturnsWithinOption>{ret_within}</ReturnsWithinOption>"
            "<ShippingCostPaidByOption>Buyer</ShippingCostPaidByOption>"
            "</ReturnPolicy>"
        )
    else:
        return_xml = "<ReturnPolicy><ReturnsAcceptedOption>ReturnsNotAccepted</ReturnsAcceptedOption></ReturnPolicy>"

    longest_side = max(boxed["length_in"], boxed["width_in"], boxed["height_in"])
    if longest_side > 22 or boxed["weight_lbs"] > 15.0:
        svc1, svc2 = "UPSGround", "FedExHomeDelivery"
    else:
        svc1, svc2 = "USPSPriority", "UPSGround"

    pic_xml = ""
    if image_urls:
        pics = "".join(f"<PictureURL>{xml_escape(u)}</PictureURL>" for u in image_urls[:12])
        pic_xml = f"<PictureDetails>{pics}</PictureDetails>"

    brand_val = str(item.get("brand") or "Unbranded").strip()[:65] or "Unbranded"
    model_val = str(item.get("model") or item["title"]).strip()[:65]
    type_val = matched_cat["category_name"].split(">")[-1].strip()[:65] or "Musical Equipment"
    specifics_xml = (
        "<ItemSpecifics>"
        f"<NameValueList><Name>Brand</Name><Value>{xml_escape(brand_val)}</Value></NameValueList>"
        f"<NameValueList><Name>Model</Name><Value>{xml_escape(model_val)}</Value></NameValueList>"
        f"<NameValueList><Name>Type</Name><Value>{xml_escape(type_val)}</Value></NameValueList>"
        "</ItemSpecifics>"
    )

    xml_body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<AddFixedPriceItemRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
        "<ErrorLanguage>en_US</ErrorLanguage>"
        "<WarningLevel>High</WarningLevel>"
        "<Item>"
        f"<Title>{xml_escape(str(item['title'])[:80])}</Title>"
        f"<Description>{xml_escape(str(item.get('description') or item['title']))}</Description>"
        f"<PrimaryCategory><CategoryID>{xml_escape(str(matched_cat['category_id']))}</CategoryID></PrimaryCategory>"
        f'<StartPrice currencyID="USD">{price:.2f}</StartPrice>'
        f"<ConditionID>{cond_id}</ConditionID>"
        f"<Country>{xml_escape(origin_country)}</Country>"
        "<Currency>USD</Currency>"
        f"<DispatchTimeMax>{dispatch_days}</DispatchTimeMax>"
        "<ListingDuration>GTC</ListingDuration>"
        "<ListingType>FixedPriceItem</ListingType>"
        f"<PostalCode>{xml_escape(origin_zip)}</PostalCode>"
        f"<Quantity>{avail_qty}</Quantity>"
        f"<SKU>{xml_escape(str(item['sku'])[:50])}</SKU>"
        "<Site>US</Site>"
        f"{pic_xml}"
        f"{specifics_xml}"
        "<ShippingPackageDetails>"
        "<MeasurementUnit>English</MeasurementUnit>"
        "<ShippingPackage>PackageThickEnvelope</ShippingPackage>"
        f'<PackageDepth unit="inches">{boxed["height_in"]}</PackageDepth>'
        f'<PackageLength unit="inches">{boxed["length_in"]}</PackageLength>'
        f'<PackageWidth unit="inches">{boxed["width_in"]}</PackageWidth>'
        f'<WeightMajor unit="lbs">{weight_major}</WeightMajor>'
        f'<WeightMinor unit="oz">{weight_minor}</WeightMinor>'
        "</ShippingPackageDetails>"
        "<ShippingDetails>"
        "<ShippingType>Calculated</ShippingType>"
        f"<CalculatedShippingRate><OriginatingPostalCode>{xml_escape(origin_zip)}</OriginatingPostalCode></CalculatedShippingRate>"
        "<ShippingServiceOptions>"
        "<ShippingServicePriority>1</ShippingServicePriority>"
        f"<ShippingService>{svc1}</ShippingService>"
        "</ShippingServiceOptions>"
        "<ShippingServiceOptions>"
        "<ShippingServicePriority>2</ShippingServicePriority>"
        f"<ShippingService>{svc2}</ShippingService>"
        "</ShippingServiceOptions>"
        "</ShippingDetails>"
        f"{return_xml}"
        "</Item>"
        "</AddFixedPriceItemRequest>"
    )

    _, raw_xml = _http_request(
        f"{base}/ws/api.dll",
        method="POST",
        headers={
            "X-EBAY-API-SITEID": "0",
            "X-EBAY-API-COMPATIBILITY-LEVEL": "1199",
            "X-EBAY-API-CALL-NAME": "AddFixedPriceItem",
            "X-EBAY-API-IAF-TOKEN": cred["access_token"],
            "Content-Type": "text/xml; charset=utf-8",
        },
        body=xml_body.encode("utf-8"),
        timeout=25.0,
    )

    ns = {"e": "urn:ebay:apis:eBLBaseComponents"}
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError as exc:
        raise MarketplaceAuthError(f"Unexpected non-XML response from eBay Trading API: {raw_xml[:200]}") from exc

    ack = (root.findtext("e:Ack", default="", namespaces=ns) or "").strip()
    item_id_text = (root.findtext("e:ItemID", default="", namespaces=ns) or "").strip()
    if ack in ("Success", "Warning") and item_id_text:
        return item_id_text

    err_msgs: List[str] = []
    err_codes: List[str] = []
    for err_el in root.findall("e:Errors", namespaces=ns):
        sev = (err_el.findtext("e:SeverityCode", default="", namespaces=ns) or "").strip()
        if sev == "Warning":
            continue
        code = (err_el.findtext("e:ErrorCode", default="", namespaces=ns) or "").strip()
        long_msg = (err_el.findtext("e:LongMessage", default="", namespaces=ns) or "").strip()
        short_msg = (err_el.findtext("e:ShortMessage", default="", namespaces=ns) or "").strip()
        if code:
            err_codes.append(code)
        err_msgs.append(f"[{code}] {long_msg or short_msg}" if code else (long_msg or short_msg))

    joined = "; ".join(m for m in err_msgs if m) or f"eBay Trading API returned Ack={ack or 'Failure'}"
    if any(c in ("931", "932", "21916984") for c in err_codes) or "iaf token" in joined.lower() or "auth token" in joined.lower() or "scope" in joined.lower():
        raise MarketplaceAuthError(
            "Your eBay account does not have Business Policies enabled, so ToneVault uses eBay's Trading API to publish drafts. "
            "Please click Channels -> eBay -> Sign in via eBay OAuth Browser once to grant the updated eBay Trading API scope "
            f"(or opt into Business Policies at https://www.ebay.com/bp/manage). (eBay detail: {joined})"
        )
    raise MarketplaceAuthError(f"eBay AddFixedPriceItem failed: {joined}")


def activate_ebay_draft(
    item_id: str,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Publish an existing eBay draft live via Sell Inventory Offers (if Business Policies enabled) or Trading API AddFixedPriceItem."""
    from pricing import resolve_all_marketplace_prices

    uid = get_active_user_id()
    conn = get_connection(db_path)
    item_row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not item_row:
        raise ValueError(f"Item {item_id} not found")
    item = row_to_dict(item_row)

    # Hard gate: demo items can NEVER be published live
    if is_demo_item(item_id=item_id, sku=item["sku"], db_path=db_path):
        log_sync_event(
            "demo_item_push_blocked",
            f"Blocked live eBay draft publish for demo item {item['sku']}.",
            item_id=item_id,
            marketplace_id="ebay",
            details={"reason": "is_demo", "action": "activate_ebay_draft"},
            db_path=db_path,
        )
        raise PermissionError(
            f"Demo item '{item['title']}' (is_demo=True) is strictly blocked from publishing to live marketplaces."
        )

    avail_qty = max(0, int(item["total_quantity"]) - int(item["reserved_quantity"]) - int(item["sold_quantity"]))
    if avail_qty < 1:
        raise ValueError(f"Item {item['sku']} has 0 available quantity and cannot be published live on eBay.")

    lst = conn.execute(
        "SELECT * FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'ebay'",
        (item_id,),
    ).fetchone()
    if not lst or _is_synthetic_local_id(lst["external_listing_id"], marketplace_id="ebay"):
        raise ValueError(f"Item {item['sku']} does not have a remote eBay draft to publish.")

    ext_id = str(lst["external_listing_id"])
    lst_status = str(lst["status"] or "").lower()
    lst_url = str(lst["listing_url"] or "")
    if _is_ebay_listing_truly_live(ext_id, lst_status, lst_url):
        return {
            "activated": False,
            "already_active": True,
            "marketplace_id": "ebay",
            "item_id": item_id,
            "sku": item["sku"],
            "external_listing_id": ext_id,
            "listing_url": lst_url or f"https://www.ebay.com/itm/{ext_id}",
            "status": "active",
        }
    if lst_status not in ("draft", "active"):
        raise ValueError(f"eBay listing {ext_id} for {item['sku']} is in status '{lst['status']}', not 'draft'.")

    cred = _get_live_cred("ebay", db_path=db_path)
    if not cred:
        raise MarketplaceAuthError("Enable and authenticate eBay on the Channels tab before publishing drafts.")

    use_sandbox = bool(cred.get("use_sandbox"))
    base = "https://api.sandbox.ebay.com" if use_sandbox else "https://api.ebay.com"
    resolved_prices = resolve_all_marketplace_prices(item_id, db_path=db_path)
    price = round(float(resolved_prices.get("ebay", item["base_price"])), 2)
    image_urls = _ensure_item_image_urls(item, db_path=db_path)
    settings = get_app_settings(db_path=db_path)
    matched_cat = match_channel_category(
        "ebay",
        item.get("category", ""),
        title=item.get("title", ""),
        brand=item.get("brand", ""),
        model=item.get("model", ""),
    )

    api_headers = {
        "Authorization": f"Bearer {cred['access_token']}",
        "Accept": "application/json",
    }
    policies = _get_ebay_business_policies(base, api_headers)
    policy_warnings: List[str] = []
    if policies:
        publish_method = "sell_inventory_offer"
        listing_id, policy_warnings = _publish_ebay_via_sell_inventory_offer(
            base=base,
            cred=cred,
            item=item,
            avail_qty=avail_qty,
            price=price,
            matched_cat=matched_cat,
            image_urls=image_urls,
            policies=policies,
            settings=settings,
        )
    else:
        publish_method = "trading_add_fixed_price_item"
        listing_id = _publish_ebay_via_trading_api(
            base=base,
            cred=cred,
            item=item,
            avail_qty=avail_qty,
            price=price,
            matched_cat=matched_cat,
            image_urls=image_urls,
            settings=settings,
        )

    live_url = (
        f"https://www.sandbox.ebay.com/itm/{urllib.parse.quote(listing_id)}"
        if use_sandbox
        else f"https://www.ebay.com/itm/{urllib.parse.quote(listing_id)}"
    )
    conn.execute(
        """
        UPDATE item_marketplace_listings
        SET external_listing_id = ?, status = 'active', listing_url = ?,
            matched_category_id = ?, matched_category_name = ?, matched_category_confidence = ?,
            last_synced_at = ?
        WHERE id = ?
        """,
        (
            listing_id,
            live_url,
            str(matched_cat["category_id"]),
            str(matched_cat["category_name"]),
            int(matched_cat["confidence"]),
            time.time(),
            lst["id"],
        ),
    )
    log_sync_event(
        "ebay_draft_published",
        f"Published eBay draft live for {item['sku']} via {publish_method} (ItemID={listing_id}, {live_url})",
        item_id=item_id,
        marketplace_id="ebay",
        details={
            "external_listing_id": listing_id,
            "listing_url": live_url,
            "status": "active",
            "publish_method": publish_method,
            "matched_category": matched_cat,
            "policy_warnings": policy_warnings,
        },
        db_path=db_path,
    )
    return {
        "activated": True,
        "already_active": False,
        "marketplace_id": "ebay",
        "item_id": item_id,
        "sku": item["sku"],
        "external_listing_id": listing_id,
        "listing_url": live_url,
        "status": "active",
        "publish_method": publish_method,
        "matched_category": matched_cat,
        "policy_warnings": policy_warnings,
    }


def bulk_activate_ebay_drafts(
    item_ids: List[str],
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Publish multiple selected eBay draft listings live, skipping items without unpublished eBay drafts."""
    conn = get_connection(db_path)
    results: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    activated_count = 0
    skipped_count = 0

    for iid in item_ids:
        if is_demo_item(item_id=iid, db_path=db_path):
            try:
                activate_ebay_draft(iid, db_path=db_path)
            except Exception as exc:
                errors.append({"item_id": iid, "error": str(exc)})
            continue

        lst = conn.execute(
            "SELECT external_listing_id, status, listing_url FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'ebay'",
            (iid,),
        ).fetchone()
        if (
            not lst
            or _is_synthetic_local_id(lst["external_listing_id"], marketplace_id="ebay")
            or _is_ebay_listing_truly_live(lst["external_listing_id"], lst["status"], lst["listing_url"])
            or str(lst["status"] or "").lower() not in ("draft", "active")
        ):
            skipped_count += 1
            continue

        try:
            res = activate_ebay_draft(iid, db_path=db_path)
            results.append(res)
            if res.get("activated"):
                activated_count += 1
            else:
                skipped_count += 1
        except Exception as exc:
            errors.append({"item_id": iid, "error": str(exc)})

    return {
        "marketplace_id": "ebay",
        "activated_count": activated_count,
        "skipped_count": skipped_count,
        "error_count": len(errors),
        "results": results,
        "errors": errors,
    }


def _normalize_carrier_for_channel(marketplace_id: str, carrier: str) -> str:
    raw = str(carrier or "").strip()
    low = raw.lower()
    if marketplace_id == "etsy":
        if "usps" in low or "postal" in low:
            return "usps"
        if "ups" in low:
            return "ups"
        if "fedex" in low or "fed ex" in low:
            return "fedex"
        if "dhl" in low:
            return "dhl"
        return low or "other"
    if marketplace_id == "ebay":
        if "usps" in low or "postal" in low:
            return "USPS"
        if "ups" in low:
            return "UPS"
        if "fedex" in low or "fed ex" in low:
            return "FedEx"
        if "dhl" in low:
            return "DHL"
        return raw or "Other"
    # Reverb expects human-readable provider names (USPS, UPS, FedEx, DHL, etc.)
    if "usps" in low or "postal" in low:
        return "USPS"
    if "ups" in low:
        return "UPS"
    if "fedex" in low or "fed ex" in low:
        return "FedEx"
    if "dhl" in low:
        return "DHL"
    return raw or "Other"


def push_live_shipment_tracking(
    order: Dict[str, Any],
    carrier: str,
    tracking_number: str,
    send_notification: bool = True,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Push carrier + tracking number to a live marketplace order and notify the buyer.

    Supports:
    - Reverb: POST /my/orders/selling/{order_number}/ship (with send_notification)
    - eBay: Sell Fulfillment API shipping_fulfillment with automatic Trading API CompleteSale fallback
    - Etsy: POST /v3/application/shops/{shop_id}/receipts/{receipt_id}/tracking
    Manual/CSV channels return a structured local-only result without failing.
    """
    mp_id = str(order.get("marketplace_id") or "").strip().lower()
    item_id = order.get("item_id")
    sku = str(order.get("item_sku_snapshot") or order.get("item_sku") or "").strip()

    # Hard gate: demo items can NEVER push tracking or mutations to live marketplaces (even if item was later deleted)
    snap_is_demo = False
    try:
        snap_obj = json.loads(order.get("item_snapshot_json") or "{}")
        snap_is_demo = bool(snap_obj.get("is_demo"))
    except Exception:
        snap_is_demo = False
    title_snap = str(order.get("item_title_snapshot") or order.get("item_title") or "")
    if snap_is_demo or "[TEST/DEMO]" in title_snap or is_demo_item(item_id=item_id, sku=sku, db_path=db_path):
        return {
            "pushed": False,
            "marketplace_id": mp_id,
            "reason": "demo_item_blocked",
            "message": "Demo items are strictly blocked from pushing tracking to live marketplaces.",
        }

    if mp_id not in ("reverb", "ebay", "etsy"):
        return {
            "pushed": False,
            "marketplace_id": mp_id,
            "reason": "no_public_tracking_api",
            "message": (
                f"{mp_id} does not support automated tracking uploads via API. "
                "Marked Shipped locally and updated email receipt — use Copy Tracking to paste into the channel."
            ),
        }

    uid = get_active_user_id()
    conn = get_connection(db_path)
    ext_id = str(order.get("external_order_id") or "").strip()
    raw_order: Dict[str, Any] = {}
    ext_row = conn.execute(
        """
        SELECT external_order_id, raw_order_json
        FROM external_orders_processed
        WHERE local_order_id = ? AND user_id = ?
        ORDER BY processed_at DESC LIMIT 1
        """,
        (order.get("id"), uid),
    ).fetchone()
    if ext_row:
        if not ext_id:
            ext_id = str(ext_row["external_order_id"] or "").strip()
        try:
            raw_order = json.loads(ext_row["raw_order_json"] or "{}")
        except Exception:
            raw_order = {}

    if not ext_id:
        return {
            "pushed": False,
            "marketplace_id": mp_id,
            "reason": "no_external_order_id",
            "message": (
                "This order was recorded locally without a linked marketplace order ID. "
                "Marked Shipped locally and updated email receipt."
            ),
        }

    cred = _get_live_cred(mp_id, db_path=db_path)
    if not cred:
        return {
            "pushed": False,
            "marketplace_id": mp_id,
            "reason": "not_authenticated",
            "message": f"Authenticate {mp_id} on the Channels tab to push tracking automatically.",
        }

    norm_carrier = _normalize_carrier_for_channel(mp_id, carrier)
    clean_tracking = str(tracking_number or "").strip()

    try:
        if mp_id == "reverb":
            base = "https://sandbox.reverb.com/api" if cred.get("use_sandbox") else "https://api.reverb.com/api"
            q_oid = urllib.parse.quote(ext_id, safe="")
            payload = {
                "provider": norm_carrier,
                "tracking_number": clean_tracking,
                "send_notification": bool(send_notification),
            }
            _http_request(
                f"{base}/my/orders/selling/{q_oid}/ship",
                method="POST",
                headers={
                    "Authorization": f"Bearer {cred['access_token']}",
                    "Accept-Version": "3.0",
                    "Accept": "application/hal+json",
                    "Content-Type": "application/hal+json",
                },
                body=json.dumps(payload).encode("utf-8"),
            )
            return {
                "pushed": True,
                "marketplace_id": "reverb",
                "external_order_id": ext_id,
                "method": "reverb_ship_api",
                "buyer_notified": bool(send_notification),
                "message": f"Marked Reverb order #{ext_id} Shipped ({norm_carrier} {clean_tracking}) and notified buyer.",
            }

        if mp_id == "ebay":
            base = "https://api.sandbox.ebay.com" if cred.get("use_sandbox") else "https://api.ebay.com"
            base_oid = str(raw_order.get("orderId") or raw_order.get("OrderID") or ext_id).strip()
            fulfillment_err: Optional[str] = None
            raw_line_items = raw_order.get("lineItems") or []
            if raw_line_items:
                line_items_payload = [
                    {
                        "lineItemId": str(li.get("lineItemId") or ""),
                        "quantity": int(li.get("quantity") or 1),
                    }
                    for li in raw_line_items
                    if li.get("lineItemId")
                ]
                if line_items_payload:
                    try:
                        q_oid = urllib.parse.quote(base_oid, safe="")
                        ful_payload = {
                            "lineItems": line_items_payload,
                            "shippedDate": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                            "shippingCarrierCode": norm_carrier,
                            "trackingNumber": clean_tracking,
                        }
                        _http_request(
                            f"{base}/sell/fulfillment/v1/order/{q_oid}/shipping_fulfillment",
                            method="POST",
                            headers={
                                "Authorization": f"Bearer {cred['access_token']}",
                                "Accept": "application/json",
                                "Content-Type": "application/json",
                            },
                            body=json.dumps(ful_payload).encode("utf-8"),
                        )
                        return {
                            "pushed": True,
                            "marketplace_id": "ebay",
                            "external_order_id": base_oid,
                            "method": "ebay_fulfillment_api",
                            "buyer_notified": True,
                            "message": f"Marked eBay order #{base_oid} Shipped ({norm_carrier} {clean_tracking}) via Fulfillment API.",
                        }
                    except Exception as f_exc:
                        fulfillment_err = str(f_exc)

            # Fallback to eBay Trading API CompleteSale (works with standard Trading/IAF tokens)
            xml_body = (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<CompleteSaleRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
                f"<OrderID>{xml_escape(base_oid)}</OrderID>"
                "<Shipped>true</Shipped>"
                "<Shipment>"
                "<ShipmentTrackingDetails>"
                f"<ShipmentTrackingNumber>{xml_escape(clean_tracking)}</ShipmentTrackingNumber>"
                f"<ShippingCarrierUsed>{xml_escape(norm_carrier)}</ShippingCarrierUsed>"
                "</ShipmentTrackingDetails>"
                "</Shipment>"
                "</CompleteSaleRequest>"
            ).encode("utf-8")
            _, raw_xml = _http_request(
                f"{base}/ws/api.dll",
                method="POST",
                headers={
                    "X-EBAY-API-CALL-NAME": "CompleteSale",
                    "X-EBAY-API-SITEID": "0",
                    "X-EBAY-API-COMPATIBILITY-LEVEL": "1271",
                    "X-EBAY-API-IAF-TOKEN": cred["access_token"],
                    "Content-Type": "text/xml",
                },
                body=xml_body,
            )
            root = ET.fromstring(raw_xml)
            ns = {"e": "urn:ebay:apis:eBLBaseComponents"}
            ack = (root.findtext("e:Ack", default="", namespaces=ns) or "").strip()
            if ack in ("Success", "Warning"):
                return {
                    "pushed": True,
                    "marketplace_id": "ebay",
                    "external_order_id": base_oid,
                    "method": "ebay_trading_complete_sale",
                    "buyer_notified": True,
                    "message": f"Marked eBay order #{base_oid} Shipped ({norm_carrier} {clean_tracking}) and notified buyer.",
                }
            err_msg = (
                root.findtext(".//e:Errors/e:LongMessage", default="", namespaces=ns)
                or root.findtext(".//e:Errors/e:ShortMessage", default="", namespaces=ns)
                or f"eBay CompleteSale returned Ack={ack or 'Unknown'}"
            )
            if fulfillment_err:
                err_msg = f"{err_msg} (Fulfillment API error: {fulfillment_err})"
            return {
                "pushed": False,
                "marketplace_id": "ebay",
                "external_order_id": base_oid,
                "reason": "upstream_error",
                "error": err_msg,
                "message": f"Marked Shipped locally, but eBay rejected tracking upload: {err_msg}",
            }

        if mp_id == "etsy":
            shop_id = str(cred.get("shop_or_user_id") or "").strip()
            if not shop_id:
                return {
                    "pushed": False,
                    "marketplace_id": "etsy",
                    "reason": "missing_shop_id",
                    "message": "Etsy Shop ID is missing. Re-authenticate Etsy on the Channels tab.",
                }
            receipt_id = str(raw_order.get("receipt_id") or ext_id.split("-", 1)[0]).strip()
            q_shop = urllib.parse.quote(shop_id, safe="")
            q_receipt = urllib.parse.quote(receipt_id, safe="")
            payload = {
                "tracking_code": clean_tracking,
                "carrier_name": norm_carrier,
                "send_bcc": False,
            }
            _http_request(
                f"https://openapi.etsy.com/v3/application/shops/{q_shop}/receipts/{q_receipt}/tracking",
                method="POST",
                headers={
                    "x-api-key": cred["api_key"],
                    "Authorization": f"Bearer {cred['access_token']}",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                body=json.dumps(payload).encode("utf-8"),
            )
            return {
                "pushed": True,
                "marketplace_id": "etsy",
                "external_order_id": receipt_id,
                "method": "etsy_receipt_tracking_api",
                "buyer_notified": True,
                "message": f"Marked Etsy receipt #{receipt_id} Shipped ({norm_carrier.upper()} {clean_tracking}) and notified buyer.",
            }
    except Exception as exc:
        err_msg = str(exc)
        if mp_id == "reverb" and ("HTTP 401" in err_msg or "HTTP 403" in err_msg):
            err_msg = (
                f"{err_msg} — Ensure your Reverb Personal Access Token includes the "
                "'write_orders' scope in Reverb -> Account -> API & Integrations."
            )
        return {
            "pushed": False,
            "marketplace_id": mp_id,
            "external_order_id": ext_id,
            "reason": "upstream_error",
            "error": err_msg,
            "message": f"Marked Shipped locally, but failed to push tracking to {mp_id}: {err_msg}",
        }

    return {
        "pushed": False,
        "marketplace_id": mp_id,
        "reason": "unsupported",
        "message": "Marked Shipped locally.",
    }
