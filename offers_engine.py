"""Direct Offers, Price-Drop execution, and statistical gross-sales optimizer."""

from __future__ import annotations

import json
import math
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from auth import get_active_user_id
from db import get_connection, log_sync_event, row_to_dict
from live_sync import _get_live_cred, _is_synthetic_local_id, is_demo_item, push_live_price_to_marketplace
from marketplace_auth import MarketplaceAuthError, _http_request
from pricing import update_marketplace_pricing_rule


CATEGORY_BASE_7D_CONVERSION = {
    "Effects Pedals": 0.24,
    "Pro Audio / Studio": 0.21,
    "Electric Guitars": 0.18,
    "Basses": 0.17,
    "Acoustic Guitars": 0.16,
    "Synths & Keyboards": 0.16,
    "Amplifiers": 0.14,
    "Drums & Percussion": 0.14,
}


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def refresh_ebay_eligible_offers(db_path: Optional[Path] = None) -> Dict[str, Any]:
    """Query eBay Negotiation API find_eligible_items to discover listings with interested buyers."""
    uid = get_active_user_id()
    cred = _get_live_cred("ebay", db_path=db_path)
    if not cred:
        return {"refreshed": False, "reason": "ebay_not_authenticated", "eligible_count": 0}

    base = "https://api.sandbox.ebay.com" if cred.get("use_sandbox") else "https://api.ebay.com"
    try:
        _, raw = _http_request(
            f"{base}/sell/negotiation/v1/find_eligible_items?limit=50",
            headers={
                "Authorization": f"Bearer {cred['access_token']}",
                "Accept": "application/json",
                "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
            },
        )
        data = json.loads(raw)
        eligible = data.get("eligibleItems") or []
        conn = get_connection(db_path)
        updated = 0
        for el in eligible:
            lid = str(el.get("listingId") or "")
            if not lid:
                continue
            conn.execute(
                """
                UPDATE item_marketplace_listings
                SET ebay_eligible_buyers = MAX(1, ebay_eligible_buyers)
                WHERE marketplace_id = 'ebay'
                  AND external_listing_id = ?
                  AND item_id IN (SELECT id FROM items WHERE user_id = ?)
                """,
                (lid, uid),
            )
            updated += conn.execute("SELECT changes()").fetchone()[0]
        return {"refreshed": True, "eligible_count": len(eligible), "matched_local_listings": updated}
    except MarketplaceAuthError as exc:
        return {"refreshed": False, "error": str(exc), "eligible_count": 0}


def update_listing_engagement(
    item_id: str,
    marketplace_id: str,
    watchers_count: Optional[int] = None,
    views_count: Optional[int] = None,
    ebay_eligible_buyers: Optional[int] = None,
    days_listed_override: Optional[float] = None,
    hours_since_price_change_override: Optional[float] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Update cached engagement counters on a listing (never mutates canonical items.created_at)."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    owner = conn.execute("SELECT id FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not owner:
        raise ValueError(f"Item not found: {item_id}")
    lst = conn.execute(
        "SELECT * FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = ?",
        (item_id, marketplace_id),
    ).fetchone()
    if not lst:
        raise ValueError(f"Listing not found for item={item_id}, marketplace={marketplace_id}")

    now = time.time()
    if watchers_count is not None:
        conn.execute("UPDATE item_marketplace_listings SET watchers_count = ? WHERE id = ?", (max(0, int(watchers_count)), lst["id"]))
    if views_count is not None:
        conn.execute("UPDATE item_marketplace_listings SET views_count = ? WHERE id = ?", (max(0, int(views_count)), lst["id"]))
    if ebay_eligible_buyers is not None:
        conn.execute(
            "UPDATE item_marketplace_listings SET ebay_eligible_buyers = ? WHERE id = ?",
            (max(0, int(ebay_eligible_buyers)), lst["id"]),
        )
    if hours_since_price_change_override is not None:
        ts = now - max(0.0, float(hours_since_price_change_override)) * 3600.0
        conn.execute("UPDATE item_marketplace_listings SET last_price_changed_at = ? WHERE id = ?", (ts, lst["id"]))

    return row_to_dict(conn.execute("SELECT * FROM item_marketplace_listings WHERE id = ?", (lst["id"],)).fetchone())


def evaluate_gross_sales_recommendations(
    now_override: Optional[float] = None,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Evaluate real published Reverb & eBay listings for factual Price-Drop and eBay Negotiation Offer eligibility."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    now = float(now_override if now_override is not None else time.time())

    rows = conn.execute(
        """
        SELECT l.*, i.sku, i.title, i.category, i.base_price, i.created_at AS item_created_at,
               i.total_quantity, i.reserved_quantity, i.sold_quantity,
               m.name AS marketplace_name, COALESCE(um.enabled, 0) AS mp_enabled
        FROM item_marketplace_listings l
        JOIN items i ON i.id = l.item_id
        JOIN marketplaces m ON m.id = l.marketplace_id
        LEFT JOIN user_marketplaces um ON um.marketplace_id = m.id AND um.user_id = i.user_id
        WHERE i.user_id = ?
          AND COALESCE(um.enabled, 0) = 1
          AND l.marketplace_id IN ('reverb', 'ebay')
          AND l.status = 'active'
          AND COALESCE(l.external_listing_id, '') != ''
          AND (i.total_quantity - i.reserved_quantity - i.sold_quantity) >= 1
        ORDER BY i.updated_at DESC
        """,
        (uid,),
    ).fetchall()

    recommendations: List[Dict[str, Any]] = []

    for r in rows:
        row = row_to_dict(r)
        mp_id = row["marketplace_id"]
        ext_id = str(row.get("external_listing_id") or "").strip()
        if not ext_id or _is_synthetic_local_id(ext_id, marketplace_id=mp_id):
            continue

        price_0 = float(row["resolved_price"] or row["base_price"])
        days_listed = max(0.0, (now - float(row["item_created_at"])) / 86400.0)
        last_price_ts = float(row["last_price_changed_at"] or row["item_created_at"])
        hours_since_price = max(0.0, (now - last_price_ts) / 3600.0)
        watchers = int(row.get("watchers_count") or 0)
        views = int(row.get("views_count") or 0)
        ebay_eligible = int(row.get("ebay_eligible_buyers") or 0)

        best_action: Optional[Dict[str, Any]] = None
        should_prompt = False

        if mp_id == "reverb":
            price_drop_ready = hours_since_price >= 24.0
            drop_5_price = round(price_0 * 0.95, 2)
            best_action = {
                "action_type": "reverb_price_drop",
                "action_label": "Reverb 5% Price Drop",
                "discount_pct": 5.0,
                "new_price": drop_5_price,
                "eligible_now": price_drop_ready,
                "eligibility_note": (
                    "Eligible now (>= 24h at current price; a 5%+ drop triggers Reverb's official Price Drop alert to watchers)."
                    if price_drop_ready
                    else f"Wait {max(0.1, 24.0 - hours_since_price):.1f}h before dropping price to qualify for Reverb's 24h Price Drop alert."
                ),
            }
            should_prompt = bool(price_drop_ready and days_listed >= 14.0)

        elif mp_id == "ebay":
            if ebay_eligible > 0:
                offer_price = round(price_0 * 0.90, 2)
                best_action = {
                    "action_type": "ebay_send_offer",
                    "action_label": "eBay Send 10% Offer to Interested Buyers",
                    "discount_pct": 10.0,
                    "new_price": offer_price,
                    "eligible_now": True,
                    "eligibility_note": f"{ebay_eligible} interested buyer(s) detected via eBay Negotiation API (sends 4-day private offer).",
                }
                should_prompt = True
            else:
                drop_5_price = round(price_0 * 0.95, 2)
                price_drop_ready = hours_since_price >= 24.0
                best_action = {
                    "action_type": "ebay_price_drop",
                    "action_label": "eBay 5% Public Price Drop",
                    "discount_pct": 5.0,
                    "new_price": drop_5_price,
                    "eligible_now": price_drop_ready,
                    "eligibility_note": (
                        "No eBay Negotiation API eligible buyers yet; reduce public price live if listing is stale."
                        if price_drop_ready
                        else f"Price updated {hours_since_price:.1f}h ago."
                    ),
                }
                should_prompt = bool(price_drop_ready and days_listed >= 14.0)

        recommendations.append(
            {
                "item_id": row["item_id"],
                "sku": row["sku"],
                "title": row["title"],
                "category": row["category"],
                "marketplace_id": mp_id,
                "marketplace_name": row["marketplace_name"],
                "external_listing_id": ext_id,
                "reverb_insights_url": f"https://reverb.com/my/selling/listings/{ext_id}/edit" if mp_id == "reverb" else "",
                "current_price": price_0,
                "days_listed": round(days_listed, 1),
                "hours_since_price_change": round(hours_since_price, 1),
                "watchers_count": watchers,
                "views_count": views,
                "ebay_eligible_buyers": ebay_eligible,
                "should_prompt": should_prompt,
                "recommended": best_action,
            }
        )

    recommendations.sort(key=lambda x: (not x["should_prompt"], -x["ebay_eligible_buyers"], -x["days_listed"]))
    return recommendations


def dispatch_offer_or_price_drop(
    item_id: str,
    marketplace_id: str,
    action_type: str,
    discount_pct: Optional[float] = None,
    new_price: Optional[float] = None,
    message: str = "Thanks for watching! Here is a special offer on this item.",
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Execute a live Reverb/eBay Price Drop, Reverb Enable-Offers toggle, or eBay Negotiation Offer."""
    if action_type not in ("reverb_price_drop", "reverb_enable_offers", "reverb_direct_offer", "ebay_send_offer", "ebay_price_drop"):
        raise ValueError(f"Unsupported offer/price-drop action: {action_type}")

    uid = get_active_user_id()
    conn = get_connection(db_path)
    owner_row = conn.execute("SELECT sku FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not owner_row:
        raise ValueError(f"Item not found: {item_id}")
    lst = conn.execute(
        "SELECT * FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = ?",
        (item_id, marketplace_id),
    ).fetchone()
    if not lst:
        raise ValueError(f"Listing not found for {item_id} on {marketplace_id}")
    lst_d = row_to_dict(lst)
    old_price = float(lst_d["resolved_price"])
    ext_id = str(lst_d.get("external_listing_id") or "").strip()

    if action_type in ("reverb_enable_offers", "reverb_direct_offer"):
        target_price = old_price
        calc_disc = float(discount_pct or 0.0)
    elif new_price is not None:
        target_price = round(float(new_price), 2)
        calc_disc = round(((old_price - target_price) / old_price) * 100.0, 2) if old_price > 0 else 0.0
    elif discount_pct is not None:
        calc_disc = float(discount_pct)
        target_price = round(old_price * (1.0 - calc_disc / 100.0), 2)
    else:
        raise ValueError("Specify discount_pct or new_price.")

    if action_type not in ("reverb_enable_offers", "reverb_direct_offer"):
        if target_price <= 0 or target_price >= old_price:
            raise ValueError("New price must be > $0 and lower than the current listing price.")
        if action_type == "reverb_price_drop" and calc_disc < 5.0:
            raise ValueError("Reverb requires at least a 5.0% reduction to trigger an official Price Drop alert.")

    now = time.time()
    sku = owner_row["sku"] if owner_row else ""
    remote_res: Dict[str, Any] = {}

    if action_type in ("reverb_price_drop", "ebay_price_drop"):
        update_marketplace_pricing_rule(
            item_id=item_id,
            marketplace_id=marketplace_id,
            pricing_mode="fixed",
            custom_price=target_price,
            push_live=False,
            db_path=db_path,
        )
        conn.execute(
            "UPDATE item_marketplace_listings SET last_price_changed_at = ? WHERE id = ?",
            (now, lst_d["id"]),
        )
        remote_res = push_live_price_to_marketplace(
            marketplace_id=marketplace_id,
            external_listing_id=ext_id,
            sku=sku,
            new_price=target_price,
            item_id=item_id,
            db_path=db_path,
        )

    elif action_type in ("reverb_enable_offers", "reverb_direct_offer"):
        # Honest Reverb API behavior: Reverb REST API v3 does not expose direct watcher-offer dispatch;
        # it only enables offers_enabled=true on the listing.
        remote_res = push_live_price_to_marketplace(
            marketplace_id="reverb",
            external_listing_id=ext_id,
            sku=sku,
            new_price=old_price,
            item_id=item_id,
            auto_offer_pct=max(1.0, calc_disc),
            db_path=db_path,
        )
        remote_res["offers_enabled_only"] = True
        remote_res["reverb_insights_url"] = f"https://reverb.com/my/selling/listings/{ext_id}/edit" if ext_id else "https://reverb.com/my/selling/listings"
        remote_res["note"] = (
            "Enabled buyer offers (offers_enabled=true) on Reverb. Reverb's public API does not send direct offers to watchers; use Reverb Seller Insights to send private watcher offers."
        )

    elif action_type == "ebay_send_offer":
        if is_demo_item(item_id=item_id, marketplace_id="ebay", external_listing_id=ext_id, sku=sku, db_path=db_path):
            log_sync_event(
                "demo_item_push_blocked",
                f"Blocked live eBay send_offer for demo item (sku={sku or 'n/a'}, ext={ext_id or 'n/a'}).",
                item_id=item_id,
                marketplace_id="ebay",
                details={"reason": "is_demo", "action_type": action_type},
                db_path=db_path,
            )
            remote_res = {"pushed": False, "reason": "demo_item_blocked"}
        else:
            cred = _get_live_cred("ebay", db_path=db_path)
            if cred and ext_id and not _is_synthetic_local_id(ext_id, marketplace_id="ebay"):
                base = "https://api.sandbox.ebay.com" if cred.get("use_sandbox") else "https://api.ebay.com"
                payload = {
                    "allowCounterOffer": False,
                    "offeredItems": [
                        {
                            "listingId": str(ext_id),
                            "price": {"value": f"{target_price:.2f}", "currency": "USD"},
                            "quantity": 1,
                        }
                    ],
                    "message": message[:2000],
                    "offerDuration": {"unit": "DAY", "value": 4},
                }
                try:
                    status, raw = _http_request(
                        f"{base}/sell/negotiation/v1/send_offer_to_interested_buyers",
                        method="POST",
                        headers={
                            "Authorization": f"Bearer {cred['access_token']}",
                            "Content-Type": "application/json",
                            "Accept": "application/json",
                            "Content-Language": "en-US",
                            "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
                        },
                        body=json.dumps(payload).encode("utf-8"),
                    )
                    resp_obj = json.loads(raw or "{}")
                    offers_sent = resp_obj.get("offers") if isinstance(resp_obj, dict) else None
                    remote_res = {
                        "pushed": True,
                        "http_status": status,
                        "offers_sent_count": len(offers_sent) if isinstance(offers_sent, list) else 1,
                        "response": resp_obj,
                    }
                    conn.execute(
                        "UPDATE item_marketplace_listings SET ebay_eligible_buyers = 0 WHERE id = ?",
                        (lst_d["id"],),
                    )
                except MarketplaceAuthError as exc:
                    remote_res = {"pushed": False, "error": str(exc)}
            else:
                remote_res = {"pushed": False, "reason": "ebay_not_authenticated_or_not_published"}

    camp_id = f"off-{uuid.uuid4().hex[:10]}"
    conn.execute(
        """
        INSERT INTO offer_campaigns (
            id, user_id, item_id, marketplace_id, action_type, old_price, new_price,
            discount_pct, expected_gross_lift, status, remote_response_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?)
        """,
        (
            camp_id,
            uid,
            item_id,
            marketplace_id,
            action_type,
            old_price,
            target_price,
            calc_disc,
            "dispatched" if remote_res.get("pushed") else "recorded_locally",
            json.dumps(remote_res),
            now,
        ),
    )

    log_sync_event(
        "offer_or_pricedrop_dispatched",
        f"{action_type} on {marketplace_id} ({sku}): ${old_price:.2f} -> ${target_price:.2f} (-{calc_disc:.1f}%)",
        item_id=item_id,
        marketplace_id=marketplace_id,
        details={"campaign_id": camp_id, "remote_result": remote_res},
        db_path=db_path,
    )
    return {
        "campaign_id": camp_id,
        "action_type": action_type,
        "old_price": old_price,
        "new_price": target_price,
        "discount_pct": calc_disc,
        "remote_result": remote_res,
    }
