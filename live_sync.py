"""Live outbound inventory/price PUT sync and live order/awaiting-payment polling."""

from __future__ import annotations

import datetime as dt
import json
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional

from db import get_connection, log_sync_event, row_to_dict
from marketplace_auth import MarketplaceAuthError, _http_request, refresh_marketplace_token


_SYNTHETIC_LOCAL_PREFIXES = (
    "REV-",
    "EBY-",
    "EBA-",
    "ETS-",
    "DEP-",
    "FAC-",
    "BON-",
    "SWE-",
    "MER-",
    "POS-",
    "OFF-",
)


def _is_synthetic_local_id(ext_id: str) -> bool:
    """Detect locally generated placeholder IDs that do not exist remotely on the channel."""
    up = (ext_id or "").strip().upper()
    return not up or up.endswith("-PENDING") or up.startswith(_SYNTHETIC_LOCAL_PREFIXES)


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
    conn = get_connection(db_path)
    if item_id:
        row = conn.execute("SELECT is_demo FROM items WHERE id = ?", (item_id,)).fetchone()
        if row and int(row["is_demo"] or 0) == 1:
            return True
    if marketplace_id and external_listing_id:
        row = conn.execute(
            """
            SELECT i.is_demo FROM items i
            JOIN item_marketplace_listings l ON l.item_id = i.id
            WHERE l.marketplace_id = ? AND l.external_listing_id = ?
            """,
            (marketplace_id, str(external_listing_id)),
        ).fetchone()
        if row and int(row["is_demo"] or 0) == 1:
            return True
    if sku:
        row = conn.execute("SELECT is_demo FROM items WHERE LOWER(sku) = LOWER(?)", (sku.strip(),)).fetchone()
        if row and int(row["is_demo"] or 0) == 1:
            return True
    return False


def _get_live_cred(marketplace_id: str, db_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    conn = get_connection(db_path)
    mp = conn.execute("SELECT enabled FROM marketplaces WHERE id = ?", (marketplace_id,)).fetchone()
    if not mp or not mp["enabled"]:
        return None
    cred = conn.execute(
        "SELECT * FROM marketplace_credentials WHERE marketplace_id = ? AND verified_at IS NOT NULL",
        (marketplace_id,),
    ).fetchone()
    if not cred:
        return None
    d = row_to_dict(cred)
    if d.get("refresh_token"):
        try:
            refreshed = refresh_marketplace_token(marketplace_id, db_path=db_path)
            if refreshed:
                d = refreshed
        except Exception as exc:
            log_sync_event(
                "oauth_token_refresh_error",
                f"Auto-refresh before live {marketplace_id} call failed: {exc}",
                marketplace_id=marketplace_id,
                db_path=db_path,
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

    if marketplace_id not in ("reverb", "ebay", "etsy", "depop"):
        return {"pushed": False, "reason": "no_public_write_api"}

    cred = _get_live_cred(marketplace_id, db_path=db_path)
    if not cred:
        return {"pushed": False, "reason": "not_authenticated"}

    if _is_synthetic_local_id(external_listing_id):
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
            status, _ = _http_request(
                f"{base}/sell/inventory/v1/inventory_item/{sku_q}",
                method="PUT",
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
                    method="PUT",
                    headers=headers,
                    body=json.dumps({"state": "inactive"}).encode("utf-8"),
                )
            else:
                _, inv_raw = _http_request(
                    f"https://openapi.etsy.com/v3/application/listings/{lid}/inventory",
                    headers=headers,
                )
                inv = json.loads(inv_raw)
                products = inv.get("products") or []
                for prod in products:
                    for off in prod.get("offerings") or []:
                        off["quantity"] = qty
                        off["is_enabled"] = True
                payload = {
                    "products": products,
                    "price_on_property": inv.get("price_on_property", []),
                    "quantity_on_property": inv.get("quantity_on_property", []),
                    "sku_on_property": inv.get("sku_on_property", []),
                }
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


def push_live_price_to_marketplace(
    marketplace_id: str,
    external_listing_id: str,
    sku: str,
    new_price: float,
    item_id: Optional[str] = None,
    auto_offer_pct: Optional[float] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Push a live price drop (or auto-offer percentage) via official Reverb/eBay/Depop APIs."""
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
    if _is_synthetic_local_id(external_listing_id):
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
            if str(external_listing_id).isdigit():
                xml_body = (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<ReviseFixedPriceItemRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
                    f"<Item><ItemID>{external_listing_id}</ItemID><StartPrice>{new_price:.2f}</StartPrice></Item>"
                    "</ReviseFixedPriceItemRequest>"
                ).encode("utf-8")
                status, _ = _http_request(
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
                return {"pushed": True, "http_status": status, "new_price": round(new_price, 2)}

            # Sell Inventory bulk_update_price_quantity
            payload = {
                "requests": [
                    {
                        "offers": [
                            {
                                "offerId": str(external_listing_id),
                                "price": {"currency": "USD", "value": f"{new_price:.2f}"},
                            }
                        ],
                        "sku": sku,
                    }
                ]
            }
            status, _ = _http_request(
                f"{base}/sell/inventory/v1/bulk_update_price_quantity",
                method="POST",
                headers={
                    "Authorization": f"Bearer {cred['access_token']}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                body=json.dumps(payload).encode("utf-8"),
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

    except MarketplaceAuthError as exc:
        return {"pushed": False, "error": str(exc)}

    return {"pushed": False, "reason": "unsupported"}


def _match_local_item(
    marketplace_id: str,
    external_listing_id: str,
    sku: str,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    conn = get_connection(db_path)
    if external_listing_id:
        row = conn.execute(
            """
            SELECT i.* FROM items i
            JOIN item_marketplace_listings l ON l.item_id = i.id
            WHERE l.marketplace_id = ? AND l.external_listing_id = ?
            """,
            (marketplace_id, str(external_listing_id)),
        ).fetchone()
        if row:
            return row_to_dict(row)
    if sku:
        row = conn.execute("SELECT * FROM items WHERE LOWER(sku) = LOWER(?)", (sku.strip(),)).fetchone()
        if row:
            return row_to_dict(row)
    return None


def _process_external_order_event(
    marketplace_id: str,
    external_order_id: str,
    external_listing_id: str,
    sku: str,
    order_state: str,  # 'awaiting_payment' | 'paid' | 'cancelled'
    buyer_info: Dict[str, Any],
    raw_order: Dict[str, Any],
    db_path: Optional[Path] = None,
    materials_dir: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Idempotently handle an incoming live marketplace order or awaiting-payment checkout."""
    from app import create_order_and_materials
    from paxos_consensus import InsufficientInventoryError, ReservationStateError, release_cart_reservation, reserve_cart_item

    conn = get_connection(db_path)
    existing = conn.execute(
        "SELECT * FROM external_orders_processed WHERE marketplace_id = ? AND external_order_id = ?",
        (marketplace_id, external_order_id),
    ).fetchone()

    item = _match_local_item(marketplace_id, external_listing_id, sku, db_path=db_path)
    if not item:
        return None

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
                    **buyer_info,
                },
                db_path=db_path,
                materials_dir=materials_dir,
            )
            conn.execute(
                "UPDATE external_orders_processed SET order_state = 'paid', local_order_id = ?, raw_order_json = ?, processed_at = ? WHERE id = ?",
                (order["id"], json.dumps(raw_order), now, ex["id"]),
            )
            return {"action": "converted_awaiting_payment_to_sale", "order_number": order["order_number"], "item_sku": item["sku"]}

        if ex["order_state"] == "awaiting_payment" and order_state == "cancelled" and ex.get("reservation_id"):
            try:
                release_cart_reservation(ex["reservation_id"], reason="released", db_path=db_path)
            except ReservationStateError:
                pass
            conn.execute(
                "UPDATE external_orders_processed SET order_state = 'cancelled', processed_at = ? WHERE id = ?",
                (now, ex["id"]),
            )
            return {"action": "released_cancelled_checkout", "item_sku": item["sku"]}
        return None

    # Brand new external order event
    proc_id = f"extord-{uuid.uuid4().hex[:10]}"
    if order_state == "awaiting_payment":
        try:
            hold = reserve_cart_item(
                item_id=item["id"],
                marketplace_id=marketplace_id,
                buyer_session=f"{marketplace_id}-order-{external_order_id}",
                quantity=1,
                db_path=db_path,
            )
            res_id = hold["reservation"]["id"]
        except InsufficientInventoryError:
            res_id = None
        conn.execute(
            """
            INSERT INTO external_orders_processed (
                id, marketplace_id, external_order_id, order_state, item_id,
                reservation_id, raw_order_json, processed_at
            ) VALUES (?, ?, ?, 'awaiting_payment', ?, ?, ?, ?)
            """,
            (proc_id, marketplace_id, external_order_id, item["id"], res_id, json.dumps(raw_order), now),
        )
        log_sync_event(
            "live_awaiting_payment_detected",
            f"Live {marketplace_id} Awaiting Payment order {external_order_id} detected for {item['sku']}: held -1 & pushed PUT to other channels.",
            item_id=item["id"],
            marketplace_id=marketplace_id,
            db_path=db_path,
        )
        return {"action": "held_awaiting_payment", "external_order_id": external_order_id, "item_sku": item["sku"]}

    if order_state == "paid":
        try:
            order = create_order_and_materials(
                {"item_id": item["id"], "marketplace_id": marketplace_id, **buyer_info},
                db_path=db_path,
                materials_dir=materials_dir,
            )
            conn.execute(
                """
                INSERT INTO external_orders_processed (
                    id, marketplace_id, external_order_id, order_state, item_id,
                    local_order_id, raw_order_json, processed_at
                ) VALUES (?, ?, ?, 'paid', ?, ?, ?, ?)
                """,
                (proc_id, marketplace_id, external_order_id, item["id"], order["id"], json.dumps(raw_order), now),
            )
            log_sync_event(
                "live_sale_detected",
                f"Live {marketplace_id} sale {external_order_id} detected for {item['sku']}: generated order {order['order_number']} & delisted other channels.",
                item_id=item["id"],
                marketplace_id=marketplace_id,
                db_path=db_path,
            )
            return {"action": "committed_live_sale", "order_number": order["order_number"], "item_sku": item["sku"]}
        except InsufficientInventoryError as exc:
            log_sync_event(
                "live_sale_conflict",
                f"Live {marketplace_id} order {external_order_id} conflicted with zero available stock: {exc}",
                item_id=item["id"],
                marketplace_id=marketplace_id,
                db_path=db_path,
            )
            return {"action": "conflict", "error": str(exc)}

    return None


def poll_live_marketplace_orders(
    db_path: Optional[Path] = None,
    materials_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Poll Reverb, eBay, and Etsy for live sales, Awaiting Payment checkouts, and engagement stats."""
    processed: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []

    # 1. Reverb Live Orders
    rev_cred = _get_live_cred("reverb", db_path=db_path)
    if rev_cred:
        try:
            base = "https://sandbox.reverb.com/api" if rev_cred.get("use_sandbox") else "https://api.reverb.com/api"
            _, raw = _http_request(
                f"{base}/my/orders/selling/all?per_page=25",
                headers={
                    "Authorization": f"Bearer {rev_cred['access_token']}",
                    "Accept-Version": "3.0",
                    "Accept": "application/hal+json",
                },
            )
            data = json.loads(raw)
            for ord_obj in data.get("orders") or (data.get("_embedded") or {}).get("orders") or []:
                st = (ord_obj.get("status") or "").lower()
                if st in ("unpaid", "payment_pending", "awaiting_payment"):
                    norm_state = "awaiting_payment"
                elif st in ("paid", "awaiting_shipment", "shipped", "picked_up", "received"):
                    norm_state = "paid"
                elif st in ("cancelled", "refunded"):
                    norm_state = "cancelled"
                else:
                    continue
                addr = ord_obj.get("shipping_address") or {}
                buyer_info = {
                    "buyer_name": ord_obj.get("buyer_name") or addr.get("name") or "Reverb Buyer",
                    "buyer_email": ord_obj.get("buyer_email") or "buyer@reverb.local",
                    "ship_street": addr.get("street_address") or "Address Pending",
                    "ship_city": addr.get("locality") or "Unknown",
                    "ship_state": addr.get("region") or "TN",
                    "ship_zip": addr.get("postal_code") or "37203",
                    "sale_price": float((ord_obj.get("amount_product") or {}).get("amount") or 0) or None,
                }
                res = _process_external_order_event(
                    marketplace_id="reverb",
                    external_order_id=str(ord_obj["order_number"]),
                    external_listing_id=str(ord_obj.get("listing_id") or ""),
                    sku=str(ord_obj.get("sku") or ""),
                    order_state=norm_state,
                    buyer_info=buyer_info,
                    raw_order=ord_obj,
                    db_path=db_path,
                    materials_dir=materials_dir,
                )
                if res:
                    processed.append(res)
        except Exception as exc:
            errors.append({"marketplace_id": "reverb", "error": str(exc)})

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
                buyer_info = {
                    "buyer_name": (addr_el.findtext("e:Name", default="", namespaces=ns) if addr_el is not None else "") or "eBay Buyer",
                    "buyer_email": ord_el.findtext(".//e:Buyer/e:Email", default="buyer@ebay.local", namespaces=ns) or "buyer@ebay.local",
                    "ship_street": (addr_el.findtext("e:Street1", default="", namespaces=ns) if addr_el is not None else "") or "Pending",
                    "ship_city": (addr_el.findtext("e:CityName", default="", namespaces=ns) if addr_el is not None else "") or "Unknown",
                    "ship_state": (addr_el.findtext("e:StateOrProvince", default="", namespaces=ns) if addr_el is not None else "") or "CA",
                    "ship_zip": (addr_el.findtext("e:PostalCode", default="", namespaces=ns) if addr_el is not None else "") or "90210",
                }
                for tx in ord_el.findall(".//e:TransactionArray/e:Transaction", namespaces=ns):
                    item_id_eb = tx.findtext("e:Item/e:ItemID", default="", namespaces=ns)
                    sku_eb = tx.findtext("e:Item/e:SKU", default="", namespaces=ns)
                    res = _process_external_order_event(
                        marketplace_id="ebay",
                        external_order_id=oid,
                        external_listing_id=item_id_eb,
                        sku=sku_eb,
                        order_state=norm_state,
                        buyer_info=buyer_info,
                        raw_order={"OrderID": oid, "OrderStatus": ostatus, "AmountPaid": paid_amt},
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
                for tx in rec.get("transactions", []):
                    buyer_info = {
                        "buyer_name": rec.get("name") or "Etsy Buyer",
                        "buyer_email": rec.get("buyer_email") or "buyer@etsy.local",
                        "ship_street": rec.get("first_line") or "Pending",
                        "ship_city": rec.get("city") or "Unknown",
                        "ship_state": rec.get("state") or "NY",
                        "ship_zip": rec.get("zip") or "10001",
                    }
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

    return {"processed": processed, "errors": errors}
