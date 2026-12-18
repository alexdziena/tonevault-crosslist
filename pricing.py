"""Cross-marketplace pricing engine supporting uniform, fixed, and relative-% rules."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from auth import get_active_user_id
from db import get_connection, log_sync_event, row_to_dict


class CircularPricingError(ValueError):
    """Raised when a marketplace percentage pricing rule creates a cycle."""


def resolve_all_marketplace_prices(item_id: str, db_path: Optional[Path] = None) -> Dict[str, float]:
    """Resolve final prices for all marketplaces on an item owned by the active user."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    item = conn.execute("SELECT base_price FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not item:
        raise ValueError(f"Item not found: {item_id}")
    base_price = float(item["base_price"])

    all_mps = [r["id"] for r in conn.execute("SELECT id FROM marketplaces").fetchall()]
    listings = {
        r["marketplace_id"]: row_to_dict(r)
        for r in conn.execute("SELECT * FROM item_marketplace_listings WHERE item_id = ?", (item_id,)).fetchall()
    }

    memo: Dict[str, float] = {}

    def resolve_one(mp_id: str, visiting: Set[str]) -> float:
        if mp_id in memo:
            return memo[mp_id]
        if mp_id in visiting:
            raise CircularPricingError(f"Circular pricing dependency detected involving {mp_id}")

        rule = listings.get(mp_id)
        if not rule or rule["pricing_mode"] == "match_base":
            val = round(base_price, 2)
        elif rule["pricing_mode"] == "fixed":
            val = round(float(rule["custom_price"] if rule["custom_price"] is not None else base_price), 2)
        elif rule["pricing_mode"] == "percent_of_base":
            pct = float(rule.get("percent_of_ref") if rule.get("percent_of_ref") is not None else 100.0)
            val = round(base_price * (pct / 100.0), 2)
        elif rule["pricing_mode"] == "percent_of_marketplace":
            ref_id = rule.get("ref_marketplace_id")
            pct = float(rule.get("percent_of_ref") if rule.get("percent_of_ref") is not None else 100.0)
            if not ref_id or ref_id == mp_id:
                raise CircularPricingError(f"Invalid reference marketplace {ref_id} for {mp_id}")
            ref_price = resolve_one(ref_id, visiting | {mp_id})
            val = round(ref_price * (pct / 100.0), 2)
        else:
            val = round(base_price, 2)

        memo[mp_id] = max(0.01, val)
        return memo[mp_id]

    for mp_id in all_mps:
        resolve_one(mp_id, set())

    return memo


def _push_affected_live_prices(
    item_id: str,
    item_row: Dict[str, Any],
    old_prices: Dict[str, float],
    new_prices: Dict[str, float],
    target_mp_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Push newly resolved prices live to any affected channels with genuine remote listings."""
    from live_sync import _is_synthetic_local_id, is_demo_item, push_live_price_to_marketplace
    from marketplaces import get_user_marketplaces

    if is_demo_item(item_id=item_id, sku=item_row.get("sku"), db_path=db_path):
        return []

    uid = get_active_user_id()
    conn = get_connection(db_path)
    enabled_ids = {m["id"] for m in get_user_marketplaces(db_path=db_path, user_id=uid, enabled_only=True)}
    listings = {
        r["marketplace_id"]: row_to_dict(r)
        for r in conn.execute("SELECT * FROM item_marketplace_listings WHERE item_id = ?", (item_id,)).fetchall()
    }

    pushes: List[Dict[str, Any]] = []
    for mp_id, new_price in new_prices.items():
        if mp_id not in enabled_ids:
            continue
        old_price = old_prices.get(mp_id)
        changed = old_price is None or abs(float(new_price) - float(old_price)) >= 0.01
        if not changed and mp_id != target_mp_id:
            continue
        lst = listings.get(mp_id)
        if not lst:
            continue
        ext_id = str(lst.get("external_listing_id") or "").strip()
        if not ext_id or _is_synthetic_local_id(ext_id, marketplace_id=mp_id):
            continue
        if str(lst.get("status") or "") not in ("active", "out_of_stock_held"):
            continue
        res = push_live_price_to_marketplace(
            marketplace_id=mp_id,
            external_listing_id=ext_id,
            sku=str(item_row.get("sku") or ""),
            new_price=float(new_price),
            item_id=item_id,
            db_path=db_path,
        )
        pushes.append({"marketplace_id": mp_id, "new_price": float(new_price), **res})
    return pushes


def update_marketplace_pricing_rule(
    item_id: str,
    marketplace_id: str,
    pricing_mode: str,
    custom_price: Optional[float] = None,
    ref_marketplace_id: Optional[str] = None,
    percent_of_ref: Optional[float] = None,
    push_live: bool = True,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Validate and store a per-marketplace pricing rule, cascade resolved prices, and push live."""
    if pricing_mode not in ("match_base", "fixed", "percent_of_base", "percent_of_marketplace"):
        raise ValueError(f"Unsupported pricing_mode: {pricing_mode}")

    uid = get_active_user_id()
    conn = get_connection(db_path)
    item_row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not item_row:
        raise ValueError(f"Item not found: {item_id}")
    item_dict = row_to_dict(item_row)

    if pricing_mode == "fixed":
        if custom_price is None or float(custom_price) <= 0:
            raise ValueError("custom_price must be > 0 for fixed pricing mode.")
    elif pricing_mode == "percent_of_base":
        if percent_of_ref is None or float(percent_of_ref) <= 0:
            raise ValueError("percent_of_ref must be > 0 for percent_of_base mode.")
        ref_marketplace_id = None
    elif pricing_mode == "percent_of_marketplace":
        if not ref_marketplace_id:
            raise ValueError("ref_marketplace_id is required for percent_of_marketplace mode.")
        if ref_marketplace_id == marketplace_id:
            raise CircularPricingError("A marketplace cannot reference its own price.")
        if percent_of_ref is None or float(percent_of_ref) <= 0:
            raise ValueError("percent_of_ref must be > 0.")

    old_prices = resolve_all_marketplace_prices(item_id, db_path=db_path)

    # Check cycle BEFORE committing if percent_of_marketplace
    listings = {
        r["marketplace_id"]: row_to_dict(r)
        for r in conn.execute("SELECT * FROM item_marketplace_listings WHERE item_id = ?", (item_id,)).fetchall()
    }
    if pricing_mode == "percent_of_marketplace":
        cursor = ref_marketplace_id
        seen: Set[str] = {marketplace_id}
        while cursor:
            if cursor in seen:
                raise CircularPricingError(
                    f"Cannot set {marketplace_id} -> {ref_marketplace_id}: circular dependency detected."
                )
            seen.add(cursor)
            ref_rule = listings.get(cursor)
            if ref_rule and ref_rule["pricing_mode"] == "percent_of_marketplace":
                cursor = ref_rule.get("ref_marketplace_id")
            else:
                cursor = None

    existing = listings.get(marketplace_id)
    if existing:
        conn.execute(
            """
            UPDATE item_marketplace_listings
            SET pricing_mode = ?, custom_price = ?, ref_marketplace_id = ?, percent_of_ref = ?
            WHERE id = ?
            """,
            (pricing_mode, custom_price, ref_marketplace_id, percent_of_ref, existing["id"]),
        )
    else:
        listing_id = f"lst-{marketplace_id}-{item_id}"
        conn.execute(
            """
            INSERT INTO item_marketplace_listings (
                id, item_id, marketplace_id, external_listing_id, status,
                pricing_mode, custom_price, ref_marketplace_id, percent_of_ref,
                resolved_price, synced_quantity, synced_attribute_revision, last_fencing_token
            ) VALUES (?, ?, ?, '', 'not_listed', ?, ?, ?, ?, ?, 0, 0, 0)
            """,
            (
                listing_id,
                item_id,
                marketplace_id,
                pricing_mode,
                custom_price,
                ref_marketplace_id,
                percent_of_ref,
                float(item_dict["base_price"]),
            ),
        )

    from marketplaces import sync_item_across_enabled_marketplaces

    resolved = resolve_all_marketplace_prices(item_id, db_path=db_path)
    for mp_id, price in resolved.items():
        conn.execute(
            "UPDATE item_marketplace_listings SET resolved_price = ? WHERE item_id = ? AND marketplace_id = ?",
            (price, item_id, mp_id),
        )

    sync_item_across_enabled_marketplaces(item_id, reason=f"pricing_rule_{marketplace_id}", db_path=db_path)
    live_pushes = (
        _push_affected_live_prices(
            item_id=item_id,
            item_row=item_dict,
            old_prices=old_prices,
            new_prices=resolved,
            target_mp_id=marketplace_id,
            db_path=db_path,
        )
        if push_live
        else []
    )
    pushed_count = sum(1 for p in live_pushes if p.get("pushed"))
    log_sync_event(
        "pricing_updated",
        f"Updated pricing rule on {marketplace_id} ({pricing_mode}); resolved=${resolved[marketplace_id]:.2f}"
        + (f" ({pushed_count} live price push(es))" if live_pushes else ""),
        item_id=item_id,
        marketplace_id=marketplace_id,
        details={
            "pricing_mode": pricing_mode,
            "custom_price": custom_price,
            "ref_marketplace_id": ref_marketplace_id,
            "percent_of_ref": percent_of_ref,
            "resolved_prices": resolved,
            "live_price_pushes": live_pushes,
        },
        db_path=db_path,
    )
    return {"item_id": item_id, "resolved_prices": resolved, "live_price_pushes": live_pushes}


def apply_global_channel_pricing_rule(
    marketplace_id: str,
    pricing_mode: str,
    percent_of_ref: Optional[float] = None,
    ref_marketplace_id: Optional[str] = None,
    push_live: bool = True,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Apply a channel-wide pricing rule (match_base, percent_of_base, or percent_of_marketplace) across all user items."""
    if pricing_mode not in ("match_base", "percent_of_base", "percent_of_marketplace"):
        raise ValueError("Global channel rule supports match_base, percent_of_base, or percent_of_marketplace.")
    uid = get_active_user_id()
    conn = get_connection(db_path)
    items = conn.execute("SELECT id FROM items WHERE user_id = ?", (uid,)).fetchall()
    updated = 0
    live_pushed = 0
    errors: List[str] = []
    for row in items:
        try:
            res = update_marketplace_pricing_rule(
                item_id=row["id"],
                marketplace_id=marketplace_id,
                pricing_mode=pricing_mode,
                ref_marketplace_id=ref_marketplace_id,
                percent_of_ref=percent_of_ref,
                push_live=push_live,
                db_path=db_path,
            )
            updated += 1
            live_pushed += sum(1 for p in res.get("live_price_pushes") or [] if p.get("pushed"))
        except Exception as exc:
            errors.append(f"{row['id']}: {exc}")
    return {
        "marketplace_id": marketplace_id,
        "pricing_mode": pricing_mode,
        "updated_items": updated,
        "live_prices_pushed": live_pushed,
        "errors": errors,
    }
