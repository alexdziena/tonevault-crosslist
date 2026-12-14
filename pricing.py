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


def update_marketplace_pricing_rule(
    item_id: str,
    marketplace_id: str,
    pricing_mode: str,
    custom_price: Optional[float] = None,
    ref_marketplace_id: Optional[str] = None,
    percent_of_ref: Optional[float] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Validate and store a per-marketplace pricing rule, then cascade resolved prices."""
    if pricing_mode not in ("match_base", "fixed", "percent_of_marketplace"):
        raise ValueError(f"Unsupported pricing_mode: {pricing_mode}")

    uid = get_active_user_id()
    conn = get_connection(db_path)
    item_row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not item_row:
        raise ValueError(f"Item not found: {item_id}")

    if pricing_mode == "fixed":
        if custom_price is None or float(custom_price) <= 0:
            raise ValueError("custom_price must be > 0 for fixed pricing mode.")
    elif pricing_mode == "percent_of_marketplace":
        if not ref_marketplace_id:
            raise ValueError("ref_marketplace_id is required for percent_of_marketplace mode.")
        if ref_marketplace_id == marketplace_id:
            raise CircularPricingError("A marketplace cannot reference its own price.")
        if percent_of_ref is None or float(percent_of_ref) <= 0:
            raise ValueError("percent_of_ref must be > 0.")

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
            ) VALUES (?, ?, ?, ?, 'channel_disabled', ?, ?, ?, ?, ?, 0, 0, 0)
            """,
            (
                listing_id,
                item_id,
                marketplace_id,
                f"{marketplace_id[:3].upper()}-PENDING",
                pricing_mode,
                custom_price,
                ref_marketplace_id,
                percent_of_ref,
                float(item_row["base_price"]),
            ),
        )

    from marketplaces import sync_item_across_enabled_marketplaces

    resolved = resolve_all_marketplace_prices(item_id, db_path=db_path)
    # Also update disabled listing rows' resolved_price for UI preview accuracy
    for mp_id, price in resolved.items():
        conn.execute(
            "UPDATE item_marketplace_listings SET resolved_price = ? WHERE item_id = ? AND marketplace_id = ?",
            (price, item_id, mp_id),
        )

    sync_item_across_enabled_marketplaces(item_id, reason=f"pricing_rule_{marketplace_id}", db_path=db_path)
    log_sync_event(
        "pricing_updated",
        f"Updated pricing rule on {marketplace_id} ({pricing_mode}); resolved=${resolved[marketplace_id]:.2f}",
        item_id=item_id,
        marketplace_id=marketplace_id,
        details={
            "pricing_mode": pricing_mode,
            "custom_price": custom_price,
            "ref_marketplace_id": ref_marketplace_id,
            "percent_of_ref": percent_of_ref,
            "resolved_prices": resolved,
        },
        db_path=db_path,
    )
    return {"item_id": item_id, "resolved_prices": resolved}
