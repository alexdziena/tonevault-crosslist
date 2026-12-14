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
            headers={"Authorization": f"Bearer {cred['access_token']}", "Accept": "application/json"},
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
    """Update listing engagement / age signals (used for Insights & statistical optimization)."""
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
    if days_listed_override is not None:
        created_ts = now - max(0.0, float(days_listed_override)) * 86400.0
        conn.execute("UPDATE items SET created_at = ? WHERE id = ? AND user_id = ?", (created_ts, item_id, uid))

    return row_to_dict(conn.execute("SELECT * FROM item_marketplace_listings WHERE id = ?", (lst["id"],)).fetchone())


def evaluate_gross_sales_recommendations(
    now_override: Optional[float] = None,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Compute statistically optimal Price-Drop / Direct-Offer actions maximizing Expected Gross Sales."""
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
          AND (i.total_quantity - i.reserved_quantity - i.sold_quantity) >= 1
        ORDER BY i.updated_at DESC
        """,
        (uid,),
    ).fetchall()

    recommendations: List[Dict[str, Any]] = []
    discount_grid = (5.0, 7.0, 10.0, 12.0, 15.0, 18.0, 20.0)

    for r in rows:
        row = row_to_dict(r)
        mp_id = row["marketplace_id"]
        price_0 = float(row["resolved_price"] or row["base_price"])
        days_listed = max(0.0, (now - float(row["item_created_at"])) / 86400.0)
        last_price_ts = float(row["last_price_changed_at"] or row["item_created_at"])
        hours_since_price = max(0.0, (now - last_price_ts) / 3600.0)
        watchers = int(row.get("watchers_count") or 0)
        views = int(row.get("views_count") or 0)
        ebay_eligible = int(row.get("ebay_eligible_buyers") or 0)

        base_7d = CATEGORY_BASE_7D_CONVERSION.get(row["category"], 0.17)
        # Organic 7-day sale hazard decays with listing staleness, slight boost from views/watchers
        staleness_decay = math.exp(-0.05 * days_listed)
        p_organic = _clamp(base_7d * staleness_decay * (1.0 + 0.03 * min(watchers, 10)), 0.025, 0.72)
        expected_gross_baseline = round(p_organic * price_0, 2)

        best_action: Optional[Dict[str, Any]] = None

        if mp_id == "reverb":
            # Evaluate Reverb 5%+ Price Drop (requires >= 24h at current price for broadcast badge)
            price_drop_ready = hours_since_price >= 24.0
            for d_pct in discount_grid:
                d = d_pct / 100.0
                new_p = round(price_0 * (1.0 - d), 2)
                # Search visibility boost + watcher notification multiplier
                watcher_mult = 1.0 + (0.26 * min(watchers, 12)) + (0.04 if days_listed >= 5 else 0.0)
                p_drop = _clamp(1.0 - (1.0 - _clamp(p_organic * (1.0 + 2.4 * d), 0.02, 0.85)) ** watcher_mult, 0.03, 0.90)
                exp_gross = round(p_drop * new_p, 2)
                lift = round(exp_gross - expected_gross_baseline, 2)
                cand = {
                    "action_type": "reverb_price_drop",
                    "action_label": f"Reverb {d_pct:.0f}% Price Drop",
                    "discount_pct": d_pct,
                    "new_price": new_p,
                    "projected_conversion_pct": round(p_drop * 100.0, 1),
                    "expected_gross": exp_gross,
                    "expected_gross_lift": lift,
                    "eligible_now": price_drop_ready,
                    "eligibility_note": (
                        "Eligible now (>= 24h at current price & >= 5% drop triggers Reverb red Price Drop alert)."
                        if price_drop_ready
                        else f"Wait {max(0.1, 24.0 - hours_since_price):.1f}h for 24h Reverb Price Drop alert window."
                    ),
                }
                if best_action is None or (
                    (cand["eligible_now"] and not best_action["eligible_now"])
                    or (cand["eligible_now"] == best_action["eligible_now"] and cand["expected_gross_lift"] > best_action["expected_gross_lift"])
                ):
                    best_action = cand

            # Also evaluate Reverb Direct Offer (auto_offer_percentage) when watchers > 0
            # Keeps public list price at price_0 for organic visitors while giving watchers a private discount!
            if watchers > 0:
                for d_pct in (5.0, 7.0, 10.0, 12.0, 15.0):
                    d = d_pct / 100.0
                    offer_p = round(price_0 * (1.0 - d), 2)
                    p_watcher_conv = _clamp(1.0 - (1.0 - (0.09 + 0.85 * d)) ** min(watchers, 8), 0.05, 0.82)
                    p_nonwatcher = p_organic * 0.75
                    # Expected gross = watcher conversion at offer_p + remaining organic chance at full price_0
                    exp_gross = round(p_watcher_conv * offer_p + (1.0 - p_watcher_conv) * p_nonwatcher * price_0, 2)
                    lift = round(exp_gross - expected_gross_baseline, 2)
                    p_total = _clamp(p_watcher_conv + (1.0 - p_watcher_conv) * p_nonwatcher, 0.04, 0.90)
                    cand = {
                        "action_type": "reverb_direct_offer",
                        "action_label": f"Reverb {d_pct:.0f}% Direct Offer to Watchers",
                        "discount_pct": d_pct,
                        "new_price": offer_p,
                        "projected_conversion_pct": round(p_total * 100.0, 1),
                        "expected_gross": exp_gross,
                        "expected_gross_lift": lift,
                        "eligible_now": True,
                        "eligibility_note": f"Targets {watchers} active watcher(s) privately without dropping public list price.",
                    }
                    if best_action is None or cand["expected_gross_lift"] > best_action["expected_gross_lift"]:
                        best_action = cand

        elif mp_id == "ebay":
            interested = max(ebay_eligible, watchers)
            if interested > 0:
                for d_pct in discount_grid:
                    d = d_pct / 100.0
                    offer_p = round(price_0 * (1.0 - d), 2)
                    p_offer = _clamp(1.0 - (1.0 - (0.10 + 0.90 * d)) ** min(interested, 8), 0.05, 0.85)
                    p_non = p_organic * 0.72
                    exp_gross = round(p_offer * offer_p + (1.0 - p_offer) * p_non * price_0, 2)
                    lift = round(exp_gross - expected_gross_baseline, 2)
                    p_total = _clamp(p_offer + (1.0 - p_offer) * p_non, 0.04, 0.90)
                    cand = {
                        "action_type": "ebay_send_offer",
                        "action_label": f"eBay Send {d_pct:.0f}% Offer to Interested Buyers",
                        "discount_pct": d_pct,
                        "new_price": offer_p,
                        "projected_conversion_pct": round(p_total * 100.0, 1),
                        "expected_gross": exp_gross,
                        "expected_gross_lift": lift,
                        "eligible_now": True,
                        "eligibility_note": f"{interested} interested buyer(s) / watcher(s) eligible for 4-day eBay Offer.",
                    }
                    if best_action is None or cand["expected_gross_lift"] > best_action["expected_gross_lift"]:
                        best_action = cand

            # Also evaluate public eBay Price Drop if stale (>= 7 days) or no watchers
            for d_pct in (5.0, 7.0, 10.0, 12.0, 15.0):
                d = d_pct / 100.0
                new_p = round(price_0 * (1.0 - d), 2)
                staleness_lift = 1.0 + (0.03 * min(days_listed, 20))
                p_drop = _clamp(p_organic * (1.0 + 2.2 * d) * staleness_lift, 0.03, 0.85)
                exp_gross = round(p_drop * new_p, 2)
                lift = round(exp_gross - expected_gross_baseline, 2)
                cand = {
                    "action_type": "ebay_price_drop",
                    "action_label": f"eBay {d_pct:.0f}% Public Price Drop",
                    "discount_pct": d_pct,
                    "new_price": new_p,
                    "projected_conversion_pct": round(p_drop * 100.0, 1),
                    "expected_gross": exp_gross,
                    "expected_gross_lift": lift,
                    "eligible_now": hours_since_price >= 24.0,
                    "eligibility_note": "Public price reduction to refresh Best Match rank and attract new buyers.",
                }
                if hours_since_price >= 24.0 and (best_action is None or cand["expected_gross_lift"] > best_action["expected_gross_lift"]):
                    best_action = cand

        min_meaningful_lift = max(4.0, round(price_0 * 0.015, 2))
        should_prompt = bool(best_action and best_action["eligible_now"] and best_action["expected_gross_lift"] >= min_meaningful_lift)

        recommendations.append(
            {
                "item_id": row["item_id"],
                "sku": row["sku"],
                "title": row["title"],
                "category": row["category"],
                "marketplace_id": mp_id,
                "marketplace_name": row["marketplace_name"],
                "external_listing_id": row["external_listing_id"],
                "current_price": price_0,
                "days_listed": round(days_listed, 1),
                "hours_since_price_change": round(hours_since_price, 1),
                "watchers_count": watchers,
                "views_count": views,
                "ebay_eligible_buyers": ebay_eligible,
                "baseline_7d_conversion_pct": round(p_organic * 100.0, 1),
                "baseline_expected_gross": expected_gross_baseline,
                "should_prompt": should_prompt,
                "recommended": best_action,
            }
        )

    recommendations.sort(
        key=lambda x: (
            not x["should_prompt"],
            -(x["recommended"]["expected_gross_lift"] if x["recommended"] else -9999.0),
        )
    )
    return recommendations


def dispatch_offer_or_price_drop(
    item_id: str,
    marketplace_id: str,
    action_type: str,
    discount_pct: Optional[float] = None,
    new_price: Optional[float] = None,
    message: str = "Thanks for watching! Here is a special offer on this gear.",
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Execute a Reverb/eBay Price Drop or Direct Offer and record the campaign."""
    if action_type not in ("reverb_price_drop", "reverb_direct_offer", "ebay_send_offer", "ebay_price_drop"):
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

    if new_price is not None:
        target_price = round(float(new_price), 2)
        calc_disc = round(((old_price - target_price) / old_price) * 100.0, 2) if old_price > 0 else 0.0
    elif discount_pct is not None:
        calc_disc = float(discount_pct)
        target_price = round(old_price * (1.0 - calc_disc / 100.0), 2)
    else:
        raise ValueError("Specify discount_pct or new_price.")

    if target_price <= 0 or target_price >= old_price:
        raise ValueError("New price must be > $0 and lower than the current listing price.")

    if action_type == "reverb_price_drop" and calc_disc < 5.0:
        raise ValueError("Reverb requires at least a 5.0% reduction to trigger an official Price Drop alert.")

    # Compute statistical expected gross lift for audit logging
    recs = evaluate_gross_sales_recommendations(db_path=db_path)
    match_rec = next((r for r in recs if r["item_id"] == item_id and r["marketplace_id"] == marketplace_id), None)
    expected_lift = (
        float(match_rec["recommended"]["expected_gross_lift"])
        if match_rec and match_rec.get("recommended")
        else 0.0
    )

    now = time.time()
    sku = owner_row["sku"] if owner_row else ""
    ext_id = lst_d.get("external_listing_id", "")
    remote_res: Dict[str, Any] = {}

    if action_type in ("reverb_price_drop", "ebay_price_drop"):
        # Update pricing rule locally + push live price update
        update_marketplace_pricing_rule(
            item_id=item_id,
            marketplace_id=marketplace_id,
            pricing_mode="fixed",
            custom_price=target_price,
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

    elif action_type == "reverb_direct_offer":
        conn.execute(
            "UPDATE item_marketplace_listings SET auto_offer_pct = ? WHERE id = ?",
            (calc_disc, lst_d["id"]),
        )
        remote_res = push_live_price_to_marketplace(
            marketplace_id="reverb",
            external_listing_id=ext_id,
            sku=sku,
            new_price=old_price,
            item_id=item_id,
            auto_offer_pct=calc_disc,
            db_path=db_path,
        )
        remote_res["note"] = (
            "Enabled offers_enabled via Reverb API; configure auto_offer_percentage in Reverb Insights if needed."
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
            if cred and not _is_synthetic_local_id(ext_id):
                base = "https://api.sandbox.ebay.com" if cred.get("use_sandbox") else "https://api.ebay.com"
                payload = {
                    "offeredItems": [
                        {
                            "listingId": str(ext_id),
                            "price": {"value": f"{target_price:.2f}", "currency": "USD"},
                            "quantity": 1,
                        }
                    ],
                    "message": message[:2000],
                    "offerDuration": 4,
                }
                try:
                    status, raw = _http_request(
                        f"{base}/sell/negotiation/v1/send_offer_to_interested_buyers",
                        method="POST",
                        headers={
                            "Authorization": f"Bearer {cred['access_token']}",
                            "Content-Type": "application/json",
                            "Accept": "application/json",
                        },
                        body=json.dumps(payload).encode("utf-8"),
                    )
                    remote_res = {"pushed": True, "http_status": status, "response": json.loads(raw or "{}")}
                except MarketplaceAuthError as exc:
                    remote_res = {"pushed": False, "error": str(exc)}
            else:
                remote_res = {"pushed": False, "reason": "ebay_not_authenticated_or_synthetic_id"}

    camp_id = f"off-{uuid.uuid4().hex[:10]}"
    conn.execute(
        """
        INSERT INTO offer_campaigns (
            id, user_id, item_id, marketplace_id, action_type, old_price, new_price,
            discount_pct, expected_gross_lift, status, remote_response_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            expected_lift,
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
