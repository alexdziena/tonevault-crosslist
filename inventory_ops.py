"""Marketplace inventory import with multi-signal deduplication and safe/double-confirmed deletion."""

from __future__ import annotations

import csv
import datetime as dt
import difflib
import io
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from auth import get_active_user_id
from category_matcher import SWEETWATER_GX_CATEGORIES, match_channel_category
from db import get_connection, log_sync_event, row_to_dict
from marketplace_auth import (
    AUTH_SPECS,
    MarketplaceAuthError,
    fetch_my_for_sale_listings,
    get_auth_status_for_marketplace,
    parse_seller_export_text,
)
from live_sync import delist_item_remote_channels
from marketplaces import (
    build_marketplace_listing_url,
    get_user_marketplace,
    sync_item_across_enabled_marketplaces,
    update_item_attributes,
)
from pricing import resolve_all_marketplace_prices
from shipping_optimizer import compare_shipping_options, compute_boxed_dimensions


def _normalize(text: str) -> str:
    cleaned = re.sub(r"^\s*\[test/demo\]\s*", "", (text or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", cleaned).strip()


def _title_similarity(a: str, b: str) -> float:
    na, nb = _normalize(a), _normalize(b)
    if not na or not nb:
        return 0.0
    seq_ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    tok_a, tok_b = set(na.split()), set(nb.split())
    jaccard = len(tok_a & tok_b) / max(1, len(tok_a | tok_b))
    return round(max(seq_ratio, jaccard), 3)


def _detect_duplicate(
    candidate: Dict[str, Any],
    marketplace_id: str,
    local_items: List[Dict[str, Any]],
    existing_links: Dict[Tuple[str, str], Dict[str, Any]],
    ext_id_index: Dict[str, str],
) -> Dict[str, Any]:
    """Compare a remote marketplace listing against all local items to detect duplicates."""
    remote_id = str(candidate.get("remote_id") or "")
    sku = str(candidate.get("sku") or "").strip().lower()
    serial = str(candidate.get("serial_number") or "").strip().lower()
    brand = _normalize(str(candidate.get("brand") or ""))
    model = _normalize(str(candidate.get("model") or ""))
    title = str(candidate.get("title") or "")

    # 1. Exact external listing ID already synced
    if remote_id and remote_id in ext_id_index:
        matched_id = ext_id_index[remote_id]
        matched = next((i for i in local_items if i["id"] == matched_id), None)
        if matched:
            return {
                "match_status": "duplicate",
                "match_confidence": 100,
                "match_reason": f"Exact external listing ID match ({remote_id})",
                "matched_local_item": matched,
                "recommended_action": "skip",
            }

    # 2. Exact SKU match
    if sku:
        for it in local_items:
            if it["sku"].strip().lower() == sku:
                return {
                    "match_status": "duplicate",
                    "match_confidence": 100,
                    "match_reason": f"Exact SKU match ({it['sku']})",
                    "matched_local_item": it,
                    "recommended_action": "merge_link"
                    if (it["id"], marketplace_id) not in existing_links
                    else "skip",
                }

    # 3. Exact non-empty Serial Number match
    if serial:
        for it in local_items:
            if it["serial_number"].strip().lower() == serial:
                return {
                    "match_status": "duplicate",
                    "match_confidence": 99,
                    "match_reason": f"Exact serial number match (S/N {it['serial_number']})",
                    "matched_local_item": it,
                    "recommended_action": "skip",
                }

    # 4. Brand + Model + Fuzzy Title similarity
    best_score = 0.0
    best_item: Optional[Dict[str, Any]] = None
    best_reason = ""
    for it in local_items:
        sim = _title_similarity(title, it["title"])
        same_bm = (
            bool(brand)
            and bool(model)
            and _normalize(it["brand"]) == brand
            and (_normalize(it["model"]) == model or model in _normalize(it["model"]) or _normalize(it["model"]) in model)
        )
        score = sim + (0.20 if same_bm else 0.0)
        if score > best_score:
            best_score = score
            best_item = it
            best_reason = (
                f"Same Brand/Model ({it['brand']} {it['model']}) & {int(sim * 100)}% title match"
                if same_bm
                else f"Fuzzy title similarity ({int(sim * 100)}%)"
            )

    if best_item and best_score >= 0.72:
        conf = min(98, int(round(best_score * 100)))
        return {
            "match_status": "possible_duplicate",
            "match_confidence": conf,
            "match_reason": best_reason,
            "matched_local_item": best_item,
            "recommended_action": "skip",
        }

    return {
        "match_status": "unique",
        "match_confidence": 0,
        "match_reason": "No matching SKU, serial number, or title in local inventory",
        "matched_local_item": None,
        "recommended_action": "import_as_new",
    }


def preview_marketplace_import(
    marketplace_id: str,
    custom_listings: Optional[List[Dict[str, Any]]] = None,
    raw_export_text: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Authenticate as the seller, fetch their live for-sale listings, and check for duplicates."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    mp_row = get_user_marketplace(marketplace_id, db_path=db_path, user_id=uid)
    if not mp_row:
        raise ValueError(f"Unknown marketplace: {marketplace_id}")
    if not mp_row["enabled"]:
        raise PermissionError(
            f"{mp_row['name']} is not connected/enabled. Enable it on the Channels tab first."
        )

    auth_status = get_auth_status_for_marketplace(marketplace_id, db_path=db_path, user_id=uid)
    source_mode = "live_authenticated_api"

    if custom_listings is not None:
        raw_feed = custom_listings
        source_mode = "custom_listings"
    elif raw_export_text and raw_export_text.strip():
        raw_feed = parse_seller_export_text(marketplace_id, raw_export_text)
        source_mode = "seller_export_file"
    else:
        spec = AUTH_SPECS.get(marketplace_id, {})
        if not spec.get("supports_live_api"):
            raise MarketplaceAuthError(
                f"{mp_row['name']} does not offer a public seller listing API. "
                "Upload or paste your seller CSV/JSON export to scan duplicates and import."
            )
        if not auth_status["authenticated"]:
            raise MarketplaceAuthError(
                f"Not authenticated as you on {mp_row['name']}. Enter your seller credentials / OAuth token first."
            )
        raw_feed = fetch_my_for_sale_listings(marketplace_id, db_path=db_path)

    local_items = [
        row_to_dict(r)
        for r in conn.execute("SELECT * FROM items WHERE user_id = ?", (uid,)).fetchall()
    ]
    links = [
        row_to_dict(r)
        for r in conn.execute(
            """
            SELECT l.*
            FROM item_marketplace_listings l
            JOIN items i ON i.id = l.item_id
            WHERE i.user_id = ?
            """,
            (uid,),
        ).fetchall()
    ]
    existing_links = {(l["item_id"], l["marketplace_id"]): l for l in links}
    ext_id_index = {l["external_listing_id"]: l["item_id"] for l in links if l.get("external_listing_id")}

    candidates = []
    dup_count = 0
    for idx, entry in enumerate(raw_feed):
        cand = {
            "remote_id": str(entry.get("remote_id") or f"{marketplace_id[:3].upper()}-IMP-{idx + 1}"),
            "sku": str(entry.get("sku") or f"IMP-{uuid.uuid4().hex[:6].upper()}").strip(),
            "title": str(entry.get("title") or "").strip(),
            "description": str(entry.get("description") or f"Imported from {mp_row['name']}"),
            "brand": str(entry.get("brand") or "Unknown"),
            "model": str(entry.get("model") or "Standard"),
            "category": str(entry.get("category") or "Electric Guitars"),
            "condition": str(entry.get("condition") or "Very Good"),
            "year": str(entry.get("year") or ""),
            "finish_color": str(entry.get("finish_color") or ""),
            "serial_number": str(entry.get("serial_number") or ""),
            "weight_lbs": float(entry.get("weight_lbs") or 10.0),
            "length_in": float(entry.get("length_in") or 44.0),
            "width_in": float(entry.get("width_in") or 17.0),
            "height_in": float(entry.get("height_in") or 6.0),
            "price": float(entry.get("price") or 100.0),
            "quantity": max(1, int(entry.get("quantity") or 1)),
            "watchers_count": int(entry.get("watchers_count") or 0),
            "views_count": int(entry.get("views_count") or 0),
            "url": str(entry.get("url") or ""),
            "image_urls": [str(u).strip() for u in (entry.get("image_urls") or []) if str(u).strip()],
        }
        dedup = _detect_duplicate(cand, marketplace_id, local_items, existing_links, ext_id_index)
        if dedup["match_status"] != "unique":
            dup_count += 1
        candidates.append({**cand, "dedup": dedup})

    return {
        "marketplace_id": marketplace_id,
        "marketplace_name": mp_row["name"],
        "account_label": auth_status.get("account_label") or "",
        "source_mode": source_mode,
        "total_remote_listings": len(candidates),
        "duplicates_flagged": dup_count,
        "unique_items": len(candidates) - dup_count,
        "candidates": candidates,
    }


def commit_marketplace_import(
    marketplace_id: str,
    decisions: List[Dict[str, Any]],
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Commit user-verified marketplace import decisions (import_as_new / merge_link / skip)."""
    uid = get_active_user_id()
    conn = get_connection(db_path)
    mp_row = get_user_marketplace(marketplace_id, db_path=db_path, user_id=uid)
    if not mp_row or not mp_row["enabled"]:
        raise PermissionError(f"Marketplace {marketplace_id} must be connected/enabled before importing.")

    imported = 0
    merged = 0
    skipped = 0
    now = time.time()

    for dec in decisions:
        action = dec.get("action", "skip")
        if action == "skip":
            skipped += 1
            continue

        cand = dec.get("candidate") or {}
        cand_images = [str(u).strip() for u in (cand.get("image_urls") or []) if str(u).strip()]
        if action == "merge_link":
            target_id = dec.get("target_item_id")
            target = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (target_id, uid)).fetchone()
            if not target:
                raise ValueError(f"Cannot merge/link: local item {target_id} not found.")
            if cand_images and not json.loads(target["image_urls_json"] or "[]"):
                conn.execute(
                    "UPDATE items SET image_urls_json = ? WHERE id = ? AND user_id = ?",
                    (json.dumps(cand_images[:10]), target_id, uid),
                )
            existing_lst = conn.execute(
                "SELECT id FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = ?",
                (target_id, marketplace_id),
            ).fetchone()
            remote_id = str(cand.get("remote_id") or f"{marketplace_id[:3].upper()}-LINKED")
            listing_url = build_marketplace_listing_url(marketplace_id, remote_id, str(cand.get("url") or ""))
            if existing_lst:
                conn.execute(
                    "UPDATE item_marketplace_listings SET external_listing_id = ?, listing_url = ? WHERE id = ?",
                    (remote_id, listing_url, existing_lst["id"]),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO item_marketplace_listings (
                        id, item_id, marketplace_id, external_listing_id, status,
                        pricing_mode, resolved_price, synced_quantity,
                        synced_attribute_revision, last_fencing_token, listing_url
                    ) VALUES (?, ?, ?, ?, 'active', 'match_base', ?, 0, 0, 0, ?)
                    """,
                    (f"lst-{marketplace_id}-{target_id}", target_id, marketplace_id, remote_id, float(target["base_price"]), listing_url),
                )
            sync_item_across_enabled_marketplaces(target_id, reason=f"import_merge_{marketplace_id}", db_path=db_path)
            merged += 1
            continue

        if action == "import_as_new":
            sku = str(cand.get("sku") or f"IMP-{uuid.uuid4().hex[:6].upper()}").strip()
            # Ensure per-user SKU uniqueness if user overrides a duplicate check intentionally
            if conn.execute("SELECT 1 FROM items WHERE user_id = ? AND sku = ?", (uid, sku)).fetchone():
                sku = f"{sku}-{uuid.uuid4().hex[:4].upper()}"

            from db import get_app_settings

            app_cfg = get_app_settings(db_path=db_path, user_id=uid)
            item_id = f"item-{uuid.uuid4().hex[:10]}"
            price = max(0.01, float(cand.get("price") or 100.0))
            qty = max(1, int(cand.get("quantity") or 1))
            conn.execute(
                """
                INSERT INTO items (
                    id, user_id, sku, title, description, brand, model, category, condition,
                    year, finish_color, serial_number, weight_lbs, length_in, width_in, height_in,
                    base_price, total_quantity, reserved_quantity, sold_quantity,
                    attribute_revision, origin_zip, seller_name, seller_email, image_urls_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 1, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    uid,
                    sku,
                    cand.get("title") or "Imported Gear Item",
                    cand.get("description") or f"Imported from {mp_row['name']}",
                    cand.get("brand") or "Custom",
                    cand.get("model") or "Standard",
                    cand.get("category") or "Electric Guitars",
                    cand.get("condition") or "Very Good",
                    str(cand.get("year") or ""),
                    cand.get("finish_color") or "",
                    cand.get("serial_number") or "",
                    float(cand.get("weight_lbs") or 10.0),
                    float(cand.get("length_in") or 44.0),
                    float(cand.get("width_in") or 17.0),
                    float(cand.get("height_in") or 6.0),
                    price,
                    qty,
                    str(cand.get("origin_zip") or app_cfg["origin_zip"]),
                    str(app_cfg["seller_name"]),
                    str(app_cfg["seller_email"]),
                    json.dumps(cand_images[:10]),
                    now,
                    now,
                ),
            )
            remote_id = str(cand.get("remote_id") or f"{marketplace_id[:3].upper()}-{uuid.uuid4().hex[:8].upper()}")
            listing_url = build_marketplace_listing_url(marketplace_id, remote_id, str(cand.get("url") or ""))
            conn.execute(
                """
                INSERT INTO item_marketplace_listings (
                    id, item_id, marketplace_id, external_listing_id, status,
                    pricing_mode, resolved_price, synced_quantity,
                    synced_attribute_revision, last_fencing_token, listing_url,
                    watchers_count, views_count, last_price_changed_at
                ) VALUES (?, ?, ?, ?, 'active', 'match_base', ?, ?, 1, 0, ?, ?, ?, ?)
                """,
                (
                    f"lst-{marketplace_id}-{item_id}",
                    item_id,
                    marketplace_id,
                    remote_id,
                    price,
                    qty,
                    listing_url,
                    int(cand.get("watchers_count") or 0),
                    int(cand.get("views_count") or 0),
                    now,
                ),
            )
            sync_item_across_enabled_marketplaces(item_id, reason=f"imported_from_{marketplace_id}", db_path=db_path)
            imported += 1

    log_sync_event(
        "marketplace_import",
        f"Verified import from {mp_row['name']}: {imported} new, {merged} linked/merged, {skipped} duplicates skipped",
        marketplace_id=marketplace_id,
        details={"imported": imported, "merged": merged, "skipped": skipped},
        db_path=db_path,
        user_id=uid,
    )
    return {"marketplace_id": marketplace_id, "imported": imported, "merged": merged, "skipped": skipped}


BULK_EDITABLE_FIELDS = (
    "brand",
    "model",
    "category",
    "condition",
    "year",
    "finish_color",
    "origin_zip",
    "seller_name",
    "seller_email",
    "weight_lbs",
    "length_in",
    "width_in",
    "height_in",
    "base_price",
    "description",
)


def bulk_update_items(
    item_ids: List[str],
    updates: Dict[str, Any],
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Update shared/common attributes across multiple selected SKUs and propagate to channels."""
    clean_ids = [str(i).strip() for i in (item_ids or []) if str(i).strip()]
    if not clean_ids:
        raise ValueError("Select at least one SKU to bulk edit.")

    filtered = {
        k: updates[k]
        for k in BULK_EDITABLE_FIELDS
        if k in updates and updates[k] is not None and str(updates[k]).strip() != ""
    }
    if not filtered:
        raise ValueError("Specify at least one common attribute value to update.")

    # Validate numeric fields cleanly
    for num_field in ("weight_lbs", "length_in", "width_in", "height_in", "base_price"):
        if num_field in filtered:
            val = float(filtered[num_field])
            if val <= 0:
                raise ValueError(f"{num_field} must be > 0.")
            filtered[num_field] = val

    updated_items = []
    for item_id in clean_ids:
        updated_items.append(update_item_attributes(item_id, filtered, source="app_bulk_edit", db_path=db_path))

    log_sync_event(
        "bulk_attribute_update",
        f"Bulk updated {', '.join(filtered.keys())} across {len(updated_items)} SKU(s) and propagated to marketplaces.",
        details={"item_ids": clean_ids, "fields": filtered},
        db_path=db_path,
    )
    return {"updated_count": len(updated_items), "updated_fields": list(filtered.keys())}


def delete_inventory(
    scope: str,
    sku: Optional[str] = None,
    skus: Optional[List[str]] = None,
    category: Optional[str] = None,
    confirm_acknowledged: bool = False,
    confirm_phrase: str = "",
    delist_remote: bool = False,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Delete a specific SKU, multiple selected SKUs, a whole category, or ALL inventory."""
    if scope not in ("sku", "skus", "category", "all"):
        raise ValueError(f"Invalid deletion scope: {scope}")

    uid = get_active_user_id()
    conn = get_connection(db_path)

    if scope == "sku":
        if not sku:
            raise ValueError("sku is required when scope='sku'.")
        rows = conn.execute(
            "SELECT * FROM items WHERE user_id = ? AND LOWER(sku) = LOWER(?)",
            (uid, sku.strip()),
        ).fetchall()
        if not rows:
            raise ValueError(f"SKU not found: {sku}")
    elif scope == "skus":
        clean_skus = [str(s).strip() for s in (skus or []) if str(s).strip()]
        if not clean_skus:
            raise ValueError("skus list is required when scope='skus'.")
        if len(clean_skus) > 1:
            expected_phrase = "DELETE SELECTED INVENTORY"
            if not confirm_acknowledged or confirm_phrase.strip().upper() != expected_phrase:
                raise PermissionError(
                    f"Double-confirmation required: check acknowledgment and type exact phrase '{expected_phrase}'."
                )
        placeholders = ",".join("?" for _ in clean_skus)
        rows = conn.execute(
            f"SELECT * FROM items WHERE user_id = ? AND LOWER(sku) IN ({placeholders})",
            [uid, *[s.lower() for s in clean_skus]],
        ).fetchall()
        if not rows:
            raise ValueError("None of the selected SKUs were found.")
    elif scope == "category":
        if not category:
            raise ValueError("category is required when scope='category'.")
        expected_phrase = f"DELETE CATEGORY {category.strip().upper()}"
        if not confirm_acknowledged or confirm_phrase.strip().upper() != expected_phrase:
            raise PermissionError(
                f"Double-confirmation required: check acknowledgment and type exact phrase '{expected_phrase}'."
            )
        rows = conn.execute(
            "SELECT * FROM items WHERE user_id = ? AND category = ?",
            (uid, category.strip()),
        ).fetchall()
        if not rows:
            raise ValueError(f"No inventory found in category: {category}")
    else:  # scope == "all"
        expected_phrase = "DELETE ALL INVENTORY"
        if not confirm_acknowledged or confirm_phrase.strip().upper() != expected_phrase:
            raise PermissionError(
                f"Double-confirmation required: check acknowledgment and type exact phrase '{expected_phrase}'."
            )
        rows = conn.execute("SELECT * FROM items WHERE user_id = ?", (uid,)).fetchall()
        if not rows:
            raise ValueError("Inventory is already empty.")

    deleted_items = [row_to_dict(r) for r in rows]
    deleted_ids = [d["id"] for d in deleted_items]
    deleted_skus = [d["sku"] for d in deleted_items]

    remote_ended: List[Dict[str, Any]] = []
    remote_manual_reminders: List[Dict[str, Any]] = []
    remote_errors: List[Dict[str, Any]] = []

    queued_fb_actions: List[Dict[str, Any]] = []
    if delist_remote:
        for item in deleted_items:
            item_listings = [
                row_to_dict(r)
                for r in conn.execute(
                    """
                    SELECT iml.*, m.name AS marketplace_name
                    FROM item_marketplace_listings iml
                    LEFT JOIN marketplaces m ON m.id = iml.marketplace_id
                    WHERE iml.item_id = ?
                    """,
                    (item["id"],),
                ).fetchall()
            ]
            d_res = delist_item_remote_channels(item, item_listings, db_path=db_path)
            remote_ended.extend(d_res.get("ended") or [])
            for rem in d_res.get("manual_reminders") or []:
                if rem.get("marketplace_id") == "facebook_personal" and not int(item.get("is_demo") or 0):
                    queued = queue_facebook_personal_action(
                        sku=str(item.get("sku") or ""),
                        item_title=str(item.get("title") or ""),
                        fb_item_id=str(rem.get("external_listing_id") or ""),
                        listing_url=str(rem.get("listing_url") or ""),
                        action="delete",
                        reason="deleted_in_tonevault",
                        item_id=str(item.get("id") or ""),
                        is_demo=bool(item.get("is_demo")),
                        db_path=db_path,
                    )
                    if queued:
                        queued_fb_actions.append(queued)
                        rem = {**rem, "queued_action_id": queued["id"], "queued_action": "delete"}
                remote_manual_reminders.append(rem)
            remote_errors.extend(d_res.get("errors") or [])

    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        for item in deleted_items:
            # Preserve historical orders & generated materials cleanly before deleting item
            conn.execute(
                """
                UPDATE orders
                SET item_title_snapshot = CASE WHEN item_title_snapshot = '' THEN ? ELSE item_title_snapshot END,
                    item_sku_snapshot = CASE WHEN item_sku_snapshot = '' THEN ? ELSE item_sku_snapshot END,
                    item_snapshot_json = CASE WHEN item_snapshot_json = '{}' THEN ? ELSE item_snapshot_json END,
                    item_id = NULL
                WHERE item_id = ? AND user_id = ?
                """,
                (item["title"], item["sku"], json.dumps(item), item["id"], uid),
            )
            conn.execute(
                """
                INSERT INTO paxos_log (user_id, ballot, operation, item_id, payload_json, quorum_votes, status, created_at)
                VALUES (?, 0, 'DELETE_INVENTORY', ?, ?, 3, 'committed', ?)
                """,
                (uid, item["id"], json.dumps({"scope": scope, "sku": item["sku"], "delist_remote": bool(delist_remote)}), now),
            )
            conn.execute("DELETE FROM items WHERE id = ? AND user_id = ?", (item["id"], uid))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    remote_delist = {
        "requested": bool(delist_remote),
        "ended_count": len(remote_ended),
        "manual_reminder_count": len(remote_manual_reminders),
        "queued_fb_action_count": len(queued_fb_actions),
        "error_count": len(remote_errors),
        "ended": remote_ended,
        "manual_reminders": remote_manual_reminders,
        "queued_fb_actions": queued_fb_actions,
        "errors": remote_errors,
    }

    log_sync_event(
        "inventory_deleted",
        f"Deleted {len(deleted_skus)} item(s) [scope={scope}, delist_remote={bool(delist_remote)}]: {', '.join(deleted_skus[:6])}"
        + ("..." if len(deleted_skus) > 6 else ""),
        details={
            "scope": scope,
            "category": category,
            "deleted_skus": deleted_skus,
            "deleted_ids": deleted_ids,
            "remote_delist": remote_delist,
        },
        db_path=db_path,
    )
    return {
        "scope": scope,
        "deleted_count": len(deleted_skus),
        "deleted_skus": deleted_skus,
        "remote_delist": remote_delist,
    }


GX_MAX_IMPORT_ROWS = 200

GX_CATEGORY_MAP: Dict[str, Tuple[str, str]] = {
    "electric guitars": ("guitars", "electric-guitars"),
    "acoustic guitars": ("guitars", "acoustic-guitars"),
    "guitars": ("guitars", "guitar-other"),
    "basses": ("bass-gear", "bass-guitars"),
    "bass": ("bass-gear", "bass-guitars"),
    "amplifiers": ("amplifiers", "amplifiers-other"),
    "effects pedals": ("effects-and-pedals", "other-effects"),
    "effects & pedals": ("effects-and-pedals", "other-effects"),
    "synths & keyboards": ("keyboards-and-synthesizers", "synthesizers"),
    "keyboards & synthesizers": ("keyboards-and-synthesizers", "synthesizers"),
    "pro audio / studio": ("studio-recording-gear", "recording-other"),
    "studio & recording gear": ("studio-recording-gear", "recording-other"),
    "drums & percussion": ("drums-and-percussion", "acoustic-drums"),
    "drum & percussion": ("drums-and-percussion", "acoustic-drums"),
}

GX_CONDITION_MAP = {
    "brand new": "Mint",
    "new": "Mint",
    "mint": "Mint",
    "near mint": "Mint",
    "excellent": "Excellent",
    "very good": "Very Good",
    "good": "Good",
    "fair": "Fair",
    "poor": "Poor",
    "non functioning": "Non Functioning",
    "non-functioning": "Non Functioning",
    "for parts": "Non Functioning",
}

GX_CSV_COLUMNS = [
    "title",
    "condition",
    "brand",
    "description",
    "price",
    "top_category",
    "sub_category",
    "offers_enabled",
    "delivery_method",
    "shipping_price",
    "model",
    "year",
    "finish",
    "sku",
    "serial_number",
    "quantity",
]


def _csv_safe_text(val: Any) -> str:
    text = str(val or "").strip()
    if text and text[0] in ("=", "+", "@"):
        return "'" + text
    return text


def _map_gx_category(category: str, title: str = "", brand: str = "", model: str = "") -> Tuple[str, str]:
    matched = match_channel_category("sweetwater", category, title=title, brand=brand, model=model)
    top = str(matched.get("top_category") or "").strip()
    sub = str(matched.get("sub_category") or "").strip()
    if top in SWEETWATER_GX_CATEGORIES and sub in SWEETWATER_GX_CATEGORIES[top]:
        return top, sub
    raw = (category or "").strip().lower()
    return GX_CATEGORY_MAP.get(raw, ("guitars", "guitar-other"))


def _map_gx_condition(condition: str) -> str:
    raw = (condition or "").strip()
    return GX_CONDITION_MAP.get(raw.lower(), "Very Good")


EXPORT_CHANNEL_SPECS: Dict[str, Dict[str, Any]] = {
    "sweetwater": {
        "label": "Sweetwater Gear Exchange",
        "filename_prefix": "sweetwater-gx-drafts",
        "max_rows": GX_MAX_IMPORT_ROWS,
        "supports_bulk_upload": True,
        "supported_formats": ["csv"],
        "json_disabled_reason": "Sweetwater Gear Exchange only supports CSV bulk imports — JSON export is not supported.",
        "upload_disabled_reason": "",
        "columns": GX_CSV_COLUMNS,
    },
    "whatnot": {
        "label": "Whatnot",
        "filename_prefix": "whatnot-listings",
        "max_rows": 500,
        "supports_bulk_upload": True,
        "supported_formats": ["csv"],
        "json_disabled_reason": "Whatnot Seller Hub only supports CSV bulk upload — JSON export is not supported.",
        "upload_disabled_reason": "",
        "columns": ["Category", "Sub Category", "Title", "Description", "Quantity", "Type", "Price", "Shipping Profile", "SKU", "Condition", "Brand"],
    },
    "poshmark": {
        "label": "Poshmark",
        "filename_prefix": "poshmark-listings",
        "max_rows": 500,
        "supports_bulk_upload": True,
        "supported_formats": ["csv"],
        "json_disabled_reason": "Poshmark Bulk Upload Template only supports CSV — JSON export is not supported.",
        "upload_disabled_reason": "",
        "columns": [
            "title",
            "description",
            "brand",
            "category",
            "condition",
            "price",
            "original_price",
            "weight_lbs",
            "weight_warning",
            "model",
            "year",
            "finish",
            "sku",
            "quantity",
        ],
    },
    "generic": {
        "label": "Generic Inventory Backup (CSV / JSON)",
        "filename_prefix": "selleverything-inventory-backup",
        "max_rows": 2000,
        "supports_bulk_upload": True,
        "supported_formats": ["csv", "json"],
        "json_disabled_reason": "",
        "upload_disabled_reason": "",
        "columns": [
            "sku",
            "title",
            "brand",
            "model",
            "category",
            "condition",
            "year",
            "finish_color",
            "base_price",
            "quantity",
            "weight_lbs",
            "boxed_dimensions",
            "origin_zip",
            "description",
            "photo_urls",
        ],
    },
    "mercari": {
        "label": "Mercari",
        "filename_prefix": "mercari-listings",
        "max_rows": 500,
        "supports_bulk_upload": False,
        "supported_formats": [],
        "upload_disabled_reason": "Mercari does not provide a bulk CSV/JSON file uploader. Use Mercari's web importer or Generic Inventory Backup.",
        "columns": ["title", "description", "brand", "category", "condition", "price", "sku", "quantity"],
    },
    "offerup": {
        "label": "OfferUp (Local Pickup)",
        "filename_prefix": "offerup-listings",
        "max_rows": 500,
        "supports_bulk_upload": False,
        "supported_formats": [],
        "upload_disabled_reason": "OfferUp is mobile-app only and has no CSV/JSON bulk listing uploader.",
        "columns": ["title", "description", "brand", "category", "condition", "price", "sku", "quantity"],
    },
    "depop": {
        "label": "Depop",
        "filename_prefix": "depop-listings",
        "max_rows": 500,
        "supports_bulk_upload": False,
        "supported_formats": [],
        "upload_disabled_reason": "Depop does not support CSV/JSON bulk file uploads — connect the Depop Partner Selling API on the Channels tab.",
        "columns": ["title", "description", "brand", "category", "condition", "price", "sku", "quantity"],
    },
    "facebook_personal": {
        "label": "Facebook Marketplace (Personal)",
        "filename_prefix": "facebook-marketplace-personal",
        "max_rows": 500,
        "supports_bulk_upload": False,
        "supported_formats": [],
        "upload_disabled_reason": "Personal Facebook Marketplace has no CSV/JSON uploader — use the Chrome Extension Auto-Fill & 1-click Copy Listing helper.",
        "columns": ["title", "price", "category", "condition", "description", "sku", "quantity"],
    },
    "goat": {
        "label": "GOAT",
        "filename_prefix": "goat-listings",
        "max_rows": 500,
        "supports_bulk_upload": False,
        "supported_formats": [],
        "upload_disabled_reason": "GOAT Alias has no public CSV/JSON listing uploader — list directly in the Alias app by sneaker SKU/size.",
        "columns": ["title", "brand", "model", "sku", "category", "condition", "price", "quantity"],
    },
    "stockx": {
        "label": "StockX",
        "filename_prefix": "stockx-listings",
        "max_rows": 500,
        "supports_bulk_upload": False,
        "supported_formats": [],
        "upload_disabled_reason": "StockX has no public CSV/JSON listing uploader — connect the StockX Public API v2 on the Channels tab.",
        "columns": ["title", "brand", "model", "style_sku", "ask_price", "quantity"],
    },
    "grailed": {
        "label": "Grailed",
        "filename_prefix": "grailed-listings",
        "max_rows": 500,
        "supports_bulk_upload": False,
        "supported_formats": [],
        "upload_disabled_reason": "Grailed does not offer a CSV/JSON bulk listing uploader.",
        "columns": ["title", "designer_brand", "category", "condition", "price", "sku", "quantity"],
    },
    "thredup": {
        "label": "ThredUp",
        "filename_prefix": "thredup-listings",
        "max_rows": 500,
        "supports_bulk_upload": False,
        "supported_formats": [],
        "upload_disabled_reason": "ThredUp is a mail-in Clean Out consignment / direct mobile workflow and has no CSV/JSON bulk uploader.",
        "columns": ["title", "brand", "category", "condition", "price", "sku", "quantity"],
    },
    "vinted": {
        "label": "Vinted",
        "filename_prefix": "vinted-listings",
        "max_rows": 500,
        "supports_bulk_upload": False,
        "supported_formats": [],
        "upload_disabled_reason": "Vinted does not support CSV/JSON bulk listing uploads.",
        "columns": ["title", "brand", "category", "condition", "price", "sku", "quantity"],
    },
    "vestiaire": {
        "label": "Vestiaire Collective",
        "filename_prefix": "vestiaire-collective-listings",
        "max_rows": 500,
        "supports_bulk_upload": False,
        "supported_formats": [],
        "upload_disabled_reason": "Vestiaire Collective individual accounts do not support CSV/JSON bulk uploads.",
        "columns": ["title", "brand", "model", "category", "condition", "price", "sku", "quantity"],
    },
    "facebook_groups": {
        "label": "Facebook Buy/Sell/Trade Groups",
        "filename_prefix": "facebook-bst-groups",
        "max_rows": 500,
        "supports_bulk_upload": False,
        "supported_formats": [],
        "upload_disabled_reason": "Facebook Groups have no CSV/JSON uploader — use the Community BST tab to generate and copy group posts.",
        "columns": ["title", "price", "category", "condition", "description", "sku", "quantity"],
    },
    "reddit_bst": {
        "label": "Reddit Buy/Sell/Trade Subreddits",
        "filename_prefix": "reddit-bst-posts",
        "max_rows": 500,
        "supports_bulk_upload": False,
        "supported_formats": [],
        "upload_disabled_reason": "Reddit has no CSV/JSON uploader — use the Community BST tab to generate [WTS] posts or submit via Reddit OAuth2.",
        "columns": ["reddit_title", "price", "reddit_body", "sku", "quantity"],
    },
}


def get_export_channel_capabilities() -> List[Dict[str, Any]]:
    """Return export channel metadata so the UI enables only channels/formats backed by real uploaders or backup."""
    out: List[Dict[str, Any]] = []
    for mp_id, spec in EXPORT_CHANNEL_SPECS.items():
        fmts = list(spec.get("supported_formats") or [])
        out.append(
            {
                "id": mp_id,
                "label": spec["label"],
                "supports_bulk_upload": bool(spec.get("supports_bulk_upload")),
                "supported_formats": fmts,
                "csv_enabled": "csv" in fmts,
                "json_enabled": "json" in fmts,
                "upload_disabled_reason": str(spec.get("upload_disabled_reason") or ""),
                "json_disabled_reason": str(spec.get("json_disabled_reason") or spec.get("upload_disabled_reason") or ""),
            }
        )
    return out


def _whatnot_shipping_profile(weight_lbs: float) -> str:
    """Map boxed weight in lbs to a valid Whatnot Seller Hub CSV Shipping Profile tier."""
    w = max(0.1, float(weight_lbs or 1.0))
    if w <= 0.25:
        return "0-1 oz"
    if w <= 0.5:
        return "4-7 oz"
    if w <= 0.75:
        return "8-11 oz"
    if w <= 1.0:
        return "12-15 oz"
    if w <= 2.0:
        return "1-2 lbs"
    if w <= 3.0:
        return "2-3 lbs"
    if w <= 4.0:
        return "3-4 lbs"
    if w <= 5.0:
        return "4-5 lbs"
    if w <= 10.0:
        return "5-10 lbs"
    if w <= 20.0:
        return "10-20 lbs"
    return "20+ lbs"


def _strip_html_plain(text: str) -> str:
    """Convert HTML descriptions to clean plain text suitable for personal Facebook Marketplace copy/paste."""
    s = str(text or "")
    s = re.sub(r"</(?:p|div|li|h[1-6]|tr)>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"<li[^>]*>", "• ", s, flags=re.IGNORECASE)
    s = re.sub(r"<[^>]+>", "", s)
    s = (
        s.replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#39;", "'")
    )
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in s.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(ln for ln in lines if ln)).strip()


def _map_channel_condition(marketplace_id: str, condition: str) -> str:
    low = (condition or "").strip().lower()
    if marketplace_id == "sweetwater":
        return _map_gx_condition(condition)
    if marketplace_id == "facebook_personal":
        if "brand new" in low or low == "new":
            return "New"
        if "mint" in low or "excellent" in low or "like new" in low:
            return "Used - Like New"
        if "very good" in low or "good" in low:
            return "Used - Good"
        return "Used - Fair"
    if marketplace_id == "mercari":
        if "mint" in low or "new" in low or "excellent" in low:
            return "Like new"
        if "very good" in low or "good" in low:
            return "Good"
        if "fair" in low:
            return "Fair"
        return "Poor"
    if marketplace_id == "offerup":
        if "mint" in low or "new" in low:
            return "Open box (never used)"
        if "poor" in low or "parts" in low or "non" in low:
            return "For parts"
        return "Used (normal wear)"
    if marketplace_id == "depop":
        if "mint" in low or "new" in low:
            return "Like new"
        if "excellent" in low:
            return "Used - Excellent"
        if "very good" in low or "good" in low:
            return "Used - Good"
        return "Used - Fair"
    if marketplace_id in ("goat", "stockx"):
        if "brand new" in low or low == "new" or "deadstock" in low or "mint" in low:
            return "New"
        return "Used"
    if marketplace_id == "grailed":
        if "brand new" in low or low == "new":
            return "New/Never Worn"
        if "mint" in low or "excellent" in low or "like new" in low:
            return "Gently Used"
        if "very good" in low or "good" in low:
            return "Used"
        return "Very Worn"
    if marketplace_id == "vinted":
        if "brand new" in low or low == "new":
            return "New with tags"
        if "mint" in low or "excellent" in low:
            return "Very good"
        if "very good" in low or "good" in low:
            return "Good"
        return "Satisfactory"
    if marketplace_id == "vestiaire":
        if "brand new" in low or low == "new":
            return "Never worn"
        if "mint" in low or "excellent" in low:
            return "Very good condition"
        if "very good" in low or "good" in low:
            return "Good condition"
        return "Fair condition"
    if marketplace_id == "thredup":
        if "brand new" in low or low == "new":
            return "New with tags"
        if "mint" in low or "excellent" in low:
            return "Excellent"
        return "Very Good"
    return (condition or "Very Good").strip()


def _fallback_description(item: Dict[str, Any], mapped_condition: str) -> str:
    desc = (item.get("description") or "").strip()
    if desc:
        return desc
    parts = [
        f"{item.get('brand', '').strip()} {item.get('model', '').strip()}".strip() or item["title"],
        f"Condition: {mapped_condition}.",
    ]
    if item.get("year"):
        parts.append(f"Year: {item['year']}.")
    if item.get("finish_color"):
        parts.append(f"Finish: {item['finish_color']}.")
    return " ".join(parts)


def export_marketplace_listings(
    marketplace_id: str,
    fmt: str = "csv",
    item_ids: Optional[List[str]] = None,
    include_out_of_stock: bool = False,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build a channel-formatted CSV or JSON listing export (Sweetwater, Mercari, OfferUp, Poshmark, Depop)."""
    mp_id = (marketplace_id or "").strip().lower()
    fmt_clean = (fmt or "csv").strip().lower()
    if mp_id not in EXPORT_CHANNEL_SPECS:
        raise ValueError(
            f"Unsupported export marketplace '{marketplace_id}'. Supported: {', '.join(EXPORT_CHANNEL_SPECS.keys())}"
        )
    if fmt_clean not in ("csv", "json"):
        raise ValueError("Export format must be 'csv' or 'json'.")

    uid = get_active_user_id()
    spec = EXPORT_CHANNEL_SPECS[mp_id]
    supported_fmts = list(spec.get("supported_formats") or [])
    if not spec.get("supports_bulk_upload") or not supported_fmts:
        raise ValueError(
            str(spec.get("upload_disabled_reason") or f"{spec['label']} does not provide a bulk CSV/JSON listing uploader.")
        )
    if fmt_clean not in supported_fmts:
        reason = (
            spec.get("json_disabled_reason")
            if fmt_clean == "json"
            else spec.get("upload_disabled_reason")
        )
        raise ValueError(str(reason or f"{spec['label']} does not support {fmt_clean.upper()} export."))
    conn = get_connection(db_path)
    clean_ids = [str(i).strip() for i in (item_ids or []) if str(i).strip()]
    if clean_ids:
        placeholders = ",".join("?" for _ in clean_ids)
        rows = [
            row_to_dict(r)
            for r in conn.execute(
                f"SELECT * FROM items WHERE user_id = ? AND id IN ({placeholders}) ORDER BY created_at DESC",
                (uid, *clean_ids),
            ).fetchall()
        ]
    else:
        rows = [
            row_to_dict(r)
            for r in conn.execute("SELECT * FROM items WHERE user_id = ? ORDER BY created_at DESC", (uid,)).fetchall()
        ]

    eligible: List[Dict[str, Any]] = []
    for item in rows:
        available = max(0, int(item["total_quantity"]) - int(item["reserved_quantity"]) - int(item["sold_quantity"]))
        if available <= 0 and not include_out_of_stock:
            continue
        item["_available_qty"] = available
        eligible.append(item)

    if not eligible:
        raise ValueError(f"No available in-stock items to export to {spec['label']}.")

    max_rows = int(spec["max_rows"])
    total_matching = len(eligible)
    truncated = total_matching > max_rows
    export_items = eligible[:max_rows]

    from db import get_app_settings

    default_origin_zip = str(get_app_settings(db_path=db_path).get("origin_zip") or "37203")
    records: List[Dict[str, Any]] = []
    exported_skus: List[str] = []
    matched_categories_summary: List[str] = []
    seen_cat_pairs: set[str] = set()
    for item in export_items:
        resolved = resolve_all_marketplace_prices(item["id"], db_path=db_path)
        mp_price = resolved.get(mp_id)
        price_val = float(mp_price) if mp_price is not None else float(item["base_price"])
        boxed = compute_boxed_dimensions(
            max(0.5, float(item.get("weight_lbs") or 10.0)),
            max(1.0, float(item.get("length_in") or 20.0)),
            max(1.0, float(item.get("width_in") or 12.0)),
            max(1.0, float(item.get("height_in") or 6.0)),
        )
        weight_lbs = float(boxed["weight_lbs"])
        item_origin_zip = str(item.get("origin_zip") or default_origin_zip)

        shipping_price = 0.0
        if mp_id not in ("offerup", "generic"):
            ship_cmp = compare_shipping_options(
                weight_lbs=boxed["weight_lbs"],
                length_in=boxed["length_in"],
                width_in=boxed["width_in"],
                height_in=boxed["height_in"],
                origin_zip=item_origin_zip,
                dest_zip="46818",
                marketplace_id=mp_id,
                declared_value=price_val,
            )
            shipping_price = float(ship_cmp["recommended"]["cost"])

        mapped_cond = _map_channel_condition(mp_id, item.get("condition", ""))
        desc = _fallback_description(item, mapped_cond)
        qty_int = max(1, int(item["_available_qty"]))
        if mp_id == "generic":
            matched_cat_name = str(item.get("category") or "General")
            cat_match = {"source_category": matched_cat_name, "category_name": matched_cat_name, "confidence": 100}
        else:
            cat_match = match_channel_category(
                mp_id,
                item.get("category", ""),
                title=item.get("title", ""),
                brand=item.get("brand", ""),
                model=item.get("model", ""),
            )
            matched_cat_name = cat_match["category_name"]
            pair_label = f"{cat_match['source_category']} -> {matched_cat_name} ({cat_match['confidence']}%)"
            if pair_label not in seen_cat_pairs:
                seen_cat_pairs.add(pair_label)
                matched_categories_summary.append(pair_label)

        if mp_id == "sweetwater":
            sw_top = str(cat_match.get("top_category") or "").strip()
            sw_sub = str(cat_match.get("sub_category") or "").strip()
            if sw_top not in SWEETWATER_GX_CATEGORIES or sw_sub not in SWEETWATER_GX_CATEGORIES[sw_top]:
                sw_top, sw_sub = _map_gx_category(
                    item.get("category", ""),
                    title=item.get("title", ""),
                    brand=item.get("brand", ""),
                    model=item.get("model", ""),
                )
            rec: Dict[str, Any] = {
                "title": item["title"],
                "condition": mapped_cond,
                "brand": item.get("brand") or "Unbranded",
                "description": desc,
                "price": f"{price_val:.2f}",
                "top_category": sw_top,
                "sub_category": sw_sub,
                "offers_enabled": "true",
                "delivery_method": "shipping",
                "shipping_price": f"{shipping_price:.2f}",
                "model": item.get("model") or "",
                "year": item.get("year") or "",
                "finish": item.get("finish_color") or "",
                "sku": item.get("sku") or "",
                "serial_number": item.get("serial_number") or "",
                "quantity": str(qty_int),
            }
        elif mp_id == "mercari":
            rec = {
                "title": item["title"],
                "description": desc,
                "brand": item.get("brand") or "No Brand",
                "category": matched_cat_name,
                "condition": mapped_cond,
                "price": f"{price_val:.2f}",
                "shipping_payer": "buyer",
                "shipping_price": f"{shipping_price:.2f}",
                "weight_lbs": f"{weight_lbs:.1f}",
                "origin_zip": item_origin_zip,
                "model": item.get("model") or "",
                "year": item.get("year") or "",
                "finish": item.get("finish_color") or "",
                "sku": item.get("sku") or "",
                "quantity": str(qty_int),
            }
        elif mp_id == "offerup":
            rec = {
                "title": item["title"],
                "description": desc,
                "brand": item.get("brand") or "Unbranded",
                "category": matched_cat_name,
                "condition": mapped_cond,
                "price": f"{price_val:.2f}",
                "delivery_method": "local_pickup",
                "origin_zip": item_origin_zip,
                "model": item.get("model") or "",
                "year": item.get("year") or "",
                "finish": item.get("finish_color") or "",
                "sku": item.get("sku") or "",
                "quantity": str(qty_int),
            }
        elif mp_id == "poshmark":
            if weight_lbs > 10.0:
                weight_warning = "Exceeds Poshmark 10 lb max shipping limit"
            elif weight_lbs > 5.0:
                weight_warning = "Over 5 lbs: requires seller-paid Poshmark weight upgrade label"
            else:
                weight_warning = ""
            rec = {
                "title": item["title"],
                "description": desc,
                "brand": item.get("brand") or "Other",
                "category": matched_cat_name,
                "condition": mapped_cond,
                "price": f"{price_val:.2f}",
                "original_price": f"{float(item['base_price']):.2f}",
                "weight_lbs": f"{weight_lbs:.1f}",
                "weight_warning": weight_warning,
                "model": item.get("model") or "",
                "year": item.get("year") or "",
                "finish": item.get("finish_color") or "",
                "sku": item.get("sku") or "",
                "quantity": str(qty_int),
            }
        elif mp_id == "facebook_personal":
            try:
                imgs = json.loads(item.get("image_urls_json") or "[]")
                if not isinstance(imgs, list):
                    imgs = []
            except Exception:
                imgs = []
            rec = {
                "title": str(item["title"])[:99],
                "price": f"{price_val:.2f}",
                "category": matched_cat_name,
                "condition": mapped_cond,
                "brand": item.get("brand") or "",
                "model": item.get("model") or "",
                "year": item.get("year") or "",
                "finish": item.get("finish_color") or "",
                "description": _strip_html_plain(desc),
                "location_zip": item_origin_zip,
                "delivery_method": "Local pickup & shipping",
                "shipping_price": f"{shipping_price:.2f}",
                "weight_lbs": f"{weight_lbs:.1f}",
                "boxed_dimensions": f"{boxed['length_in']}x{boxed['width_in']}x{boxed['height_in']} in",
                "photo_urls": " | ".join(str(u) for u in imgs[:10] if u),
                "sku": item.get("sku") or "",
                "quantity": str(qty_int),
            }
        elif mp_id == "goat":
            rec = {
                "title": item["title"],
                "brand": item.get("brand") or "Other",
                "model": item.get("model") or "",
                "sku": item.get("sku") or "",
                "category": matched_cat_name,
                "condition": mapped_cond,
                "price": f"{price_val:.2f}",
                "size": item.get("size") or "OS",
                "colorway": item.get("finish_color") or "",
                "description": _strip_html_plain(desc),
                "quantity": str(qty_int),
            }
        elif mp_id == "whatnot":
            cat_parts = [p.strip() for p in matched_cat_name.split(">")]
            rec = {
                "Category": cat_parts[0] if cat_parts else "Electronics",
                "Sub Category": cat_parts[1] if len(cat_parts) > 1 else cat_parts[0],
                "Title": str(item["title"])[:120],
                "Description": _strip_html_plain(desc),
                "Quantity": str(qty_int),
                "Type": "Buy It Now",
                "Price": f"{price_val:.2f}",
                "Shipping Profile": _whatnot_shipping_profile(weight_lbs),
                "SKU": item.get("sku") or "",
                "Condition": mapped_cond,
                "Brand": item.get("brand") or "",
            }
        elif mp_id == "generic":
            photos = [str(u).strip() for u in json.loads(item.get("image_urls_json") or "[]") if str(u).strip()]
            rec = {
                "sku": item.get("sku") or "",
                "title": item["title"],
                "brand": item.get("brand") or "",
                "model": item.get("model") or "",
                "category": matched_cat_name,
                "condition": item.get("condition") or "",
                "year": item.get("year") or "",
                "finish_color": item.get("finish_color") or "",
                "base_price": f"{float(item['base_price']):.2f}",
                "quantity": str(qty_int),
                "weight_lbs": f"{weight_lbs:g}",
                "boxed_dimensions": f"{boxed['length_in']}x{boxed['width_in']}x{boxed['height_in']} in",
                "origin_zip": item_origin_zip,
                "description": _strip_html_plain(desc),
                "photo_urls": " | ".join(photos),
            }
        elif mp_id == "stockx":
            rec = {
                "title": item["title"],
                "brand": item.get("brand") or "",
                "model": item.get("model") or "",
                "style_sku": item.get("sku") or "",
                "category": matched_cat_name,
                "condition": mapped_cond,
                "ask_price": f"{price_val:.2f}",
                "size": item.get("size") or "OS",
                "description": _strip_html_plain(desc),
                "quantity": str(qty_int),
            }
        elif mp_id == "grailed":
            rec = {
                "title": str(item["title"])[:80],
                "designer_brand": item.get("brand") or "Vintage",
                "category": matched_cat_name,
                "size": item.get("size") or "OS",
                "color": item.get("finish_color") or "Multi",
                "condition": mapped_cond,
                "price": f"{price_val:.2f}",
                "shipping_price": f"{shipping_price:.2f}",
                "description": _strip_html_plain(desc),
                "sku": item.get("sku") or "",
                "quantity": str(qty_int),
            }
        elif mp_id == "thredup":
            rec = {
                "title": item["title"],
                "brand": item.get("brand") or "Unbranded",
                "category": matched_cat_name,
                "condition": mapped_cond,
                "listing_type": "Direct Listing" if price_val >= 20.0 else "Clean Out Kit",
                "price": f"{price_val:.2f}",
                "color": item.get("finish_color") or "",
                "description": _strip_html_plain(desc),
                "sku": item.get("sku") or "",
                "quantity": str(qty_int),
            }
        elif mp_id == "vinted":
            pkg_size = "Small" if weight_lbs <= 2.0 else ("Medium" if weight_lbs <= 6.0 else "Large")
            rec = {
                "title": item["title"],
                "brand": item.get("brand") or "",
                "category": matched_cat_name,
                "condition": mapped_cond,
                "color": item.get("finish_color") or "",
                "price": f"{price_val:.2f}",
                "package_size": pkg_size,
                "description": _strip_html_plain(desc),
                "sku": item.get("sku") or "",
                "quantity": str(qty_int),
            }
        elif mp_id == "vestiaire":
            rec = {
                "title": item["title"],
                "brand": item.get("brand") or "",
                "model": item.get("model") or "",
                "category": matched_cat_name,
                "condition": mapped_cond,
                "color": item.get("finish_color") or "",
                "price": f"{price_val:.2f}",
                "description": _strip_html_plain(desc),
                "serial_number": item.get("serial_number") or "",
                "sku": item.get("sku") or "",
                "quantity": str(qty_int),
            }
        elif mp_id == "facebook_groups":
            rec = {
                "title": item["title"],
                "price": f"{price_val:.2f}",
                "category": matched_cat_name,
                "condition": mapped_cond,
                "brand": item.get("brand") or "",
                "model": item.get("model") or "",
                "description": _strip_html_plain(desc),
                "location_zip": item_origin_zip,
                "shipping_price": f"{shipping_price:.2f}",
                "sku": item.get("sku") or "",
                "quantity": str(qty_int),
            }
        elif mp_id == "reddit_bst":
            reddit_title = f"[WTS] [US] [H] {item['title']} [W] ${price_val:.0f} PayPal G&S"
            reddit_body = (
                f"**{item['title']}**\n\n"
                f"- **Condition:** {mapped_cond}\n"
                f"- **Price:** ${price_val:.2f} (+ ${shipping_price:.2f} est. shipping from {item_origin_zip})\n"
                f"- **SKU:** {item.get('sku') or ''}\n\n"
                f"{_strip_html_plain(desc)}\n\n"
                "Comment before PM/chat. PayPal Goods & Services."
            )
            rec = {
                "reddit_title": reddit_title,
                "price": f"{price_val:.2f}",
                "category": matched_cat_name,
                "condition": mapped_cond,
                "brand": item.get("brand") or "",
                "model": item.get("model") or "",
                "reddit_body": reddit_body,
                "location_zip": item_origin_zip,
                "shipping_price": f"{shipping_price:.2f}",
                "sku": item.get("sku") or "",
                "quantity": str(qty_int),
            }
        else:  # depop
            rec = {
                "title": item["title"],
                "description": desc,
                "brand": item.get("brand") or "Other",
                "category": matched_cat_name,
                "condition": mapped_cond,
                "price": f"{price_val:.2f}",
                "shipping_price": f"{shipping_price:.2f}",
                "weight_lbs": f"{weight_lbs:.1f}",
                "origin_zip": item_origin_zip,
                "model": item.get("model") or "",
                "year": item.get("year") or "",
                "finish": item.get("finish_color") or "",
                "sku": item.get("sku") or "",
                "quantity": str(qty_int),
            }
        records.append(rec)
        exported_skus.append(item["sku"])

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
    filename = f"{spec['filename_prefix']}-{stamp}.{fmt_clean}"

    if fmt_clean == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=spec["columns"], lineterminator="\n")
        writer.writeheader()
        for rec in records:
            safe_row = {
                k: (rec[k] if k in ("price", "original_price", "shipping_price", "weight_lbs", "quantity", "offers_enabled", "Price", "Quantity", "ask_price") else _csv_safe_text(rec[k]))
                for k in spec["columns"]
            }
            writer.writerow(safe_row)
        payload_text = buf.getvalue()
        content_type = "text/csv; charset=utf-8"
    else:
        json_obj = {
            "marketplace_id": mp_id,
            "marketplace_name": spec["label"],
            "exported_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "exported_count": len(records),
            "total_matching": total_matching,
            "truncated": truncated,
            "matched_categories": matched_categories_summary,
            "listings": records,
        }
        payload_text = json.dumps(json_obj, indent=2) + "\n"
        content_type = "application/json; charset=utf-8"

    log_sync_event(
        "marketplace_listings_exported",
        f"Exported {len(exported_skus)} item(s) for {spec['label']} as {fmt_clean.upper()} ({filename})",
        marketplace_id=mp_id,
        details={
            "format": fmt_clean,
            "exported_count": len(exported_skus),
            "total_matching": total_matching,
            "truncated": truncated,
            "matched_categories": matched_categories_summary,
        },
        db_path=db_path,
    )
    return {
        "marketplace_id": mp_id,
        "format": fmt_clean,
        "content_type": content_type,
        "filename": filename,
        "content_text": payload_text,
        "csv_text": payload_text if fmt_clean == "csv" else "",
        "exported_count": len(exported_skus),
        "total_matching": total_matching,
        "truncated": truncated,
        "skus": exported_skus,
        "matched_categories": matched_categories_summary,
    }


def export_sweetwater_gx_csv(
    item_ids: Optional[List[str]] = None,
    include_out_of_stock: bool = False,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build a Sweetwater Gear Exchange Bulk Imports CSV (max 200 drafts per upload)."""
    return export_marketplace_listings(
        marketplace_id="sweetwater",
        fmt="csv",
        item_ids=item_ids,
        include_out_of_stock=include_out_of_stock,
        db_path=db_path,
    )


FOLDER_ALLOWED_ICONS = (
    "folder",
    "music_note",
    "sports_esports",
    "fitness_center",
    "devices",
    "headphones",
    "photo_camera",
    "home",
    "checkroom",
    "toys",
    "menu_book",
    "directions_bike",
    "inventory_2",
)
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _sanitize_folder_icon(icon: Optional[str]) -> str:
    cleaned = str(icon or "folder").strip()
    return cleaned if cleaned in FOLDER_ALLOWED_ICONS else "folder"


def _sanitize_folder_color(color: Optional[str]) -> str:
    cleaned = str(color or "#0f766e").strip()
    return cleaned.lower() if _HEX_COLOR_RE.fullmatch(cleaned) else "#0f766e"


def list_folders(db_path: Optional[Path] = None, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """List all inventory folders for the active user with live item counts."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    rows = conn.execute(
        """
        SELECT f.*, COUNT(i.id) AS item_count
        FROM inventory_folders f
        LEFT JOIN items i ON i.folder_id = f.id AND i.user_id = f.user_id
        WHERE f.user_id = ?
        GROUP BY f.id
        ORDER BY f.sort_order ASC, f.name COLLATE NOCASE ASC
        """,
        (uid,),
    ).fetchall()
    return [row_to_dict(r) for r in rows]


def create_folder(
    name: str,
    icon: str = "folder",
    color: str = "#0f766e",
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a new inventory folder (e.g., Musical Gear, Video Games, Fitness Equipment)."""
    uid = get_active_user_id(user_id)
    clean_name = re.sub(r"\s+", " ", str(name or "")).strip()
    if not clean_name:
        raise ValueError("Folder name is required.")
    if len(clean_name) > 60:
        raise ValueError("Folder name must be 60 characters or fewer.")

    conn = get_connection(db_path)
    existing = conn.execute(
        "SELECT id FROM inventory_folders WHERE user_id = ? AND LOWER(name) = LOWER(?)",
        (uid, clean_name),
    ).fetchone()
    if existing:
        raise ValueError(f"A folder named '{clean_name}' already exists.")

    slug = re.sub(r"[^a-z0-9]+", "-", clean_name.lower()).strip("-")[:28] or "folder"
    folder_id = f"folder-{slug}-{uuid.uuid4().hex[:6]}"
    max_order_row = conn.execute(
        "SELECT COALESCE(MAX(sort_order), -1) AS mx FROM inventory_folders WHERE user_id = ?",
        (uid,),
    ).fetchone()
    next_order = int(max_order_row["mx"]) + 1 if max_order_row else 0
    clean_icon = _sanitize_folder_icon(icon)
    clean_color = _sanitize_folder_color(color)
    now = time.time()

    conn.execute(
        """
        INSERT INTO inventory_folders (id, user_id, name, icon, color, sort_order, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (folder_id, uid, clean_name, clean_icon, clean_color, next_order, now),
    )
    log_sync_event(
        "folder_created",
        f"Created inventory folder '{clean_name}'",
        details={"folder_id": folder_id, "name": clean_name, "icon": clean_icon, "color": clean_color},
        db_path=db_path,
        user_id=uid,
    )
    row = conn.execute(
        """
        SELECT f.*, COUNT(i.id) AS item_count
        FROM inventory_folders f
        LEFT JOIN items i ON i.folder_id = f.id AND i.user_id = f.user_id
        WHERE f.id = ? AND f.user_id = ?
        GROUP BY f.id
        """,
        (folder_id, uid),
    ).fetchone()
    return row_to_dict(row)


def update_folder(
    folder_id: str,
    name: Optional[str] = None,
    icon: Optional[str] = None,
    color: Optional[str] = None,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Rename or restyle an existing inventory folder owned by the active user."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT * FROM inventory_folders WHERE id = ? AND user_id = ?",
        (folder_id, uid),
    ).fetchone()
    if not row:
        raise ValueError(f"Folder not found: {folder_id}")

    cur = row_to_dict(row)
    new_name = cur["name"]
    if name is not None:
        clean_name = re.sub(r"\s+", " ", str(name)).strip()
        if not clean_name:
            raise ValueError("Folder name cannot be empty.")
        if len(clean_name) > 60:
            raise ValueError("Folder name must be 60 characters or fewer.")
        dup = conn.execute(
            "SELECT id FROM inventory_folders WHERE user_id = ? AND LOWER(name) = LOWER(?) AND id != ?",
            (uid, clean_name, folder_id),
        ).fetchone()
        if dup:
            raise ValueError(f"A folder named '{clean_name}' already exists.")
        new_name = clean_name

    new_icon = _sanitize_folder_icon(icon) if icon is not None else cur["icon"]
    new_color = _sanitize_folder_color(color) if color is not None else cur["color"]

    conn.execute(
        "UPDATE inventory_folders SET name = ?, icon = ?, color = ? WHERE id = ? AND user_id = ?",
        (new_name, new_icon, new_color, folder_id, uid),
    )
    log_sync_event(
        "folder_updated",
        f"Updated inventory folder '{new_name}'",
        details={"folder_id": folder_id, "name": new_name, "icon": new_icon, "color": new_color},
        db_path=db_path,
        user_id=uid,
    )
    updated = conn.execute(
        """
        SELECT f.*, COUNT(i.id) AS item_count
        FROM inventory_folders f
        LEFT JOIN items i ON i.folder_id = f.id AND i.user_id = f.user_id
        WHERE f.id = ? AND f.user_id = ?
        GROUP BY f.id
        """,
        (folder_id, uid),
    ).fetchone()
    return row_to_dict(updated)


def delete_folder(
    folder_id: str,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Delete an inventory folder owned by the active user and move its items safely to Unfiled."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT * FROM inventory_folders WHERE id = ? AND user_id = ?",
        (folder_id, uid),
    ).fetchone()
    if not row:
        raise ValueError(f"Folder not found: {folder_id}")
    folder_name = str(row["name"])

    conn.execute("BEGIN IMMEDIATE")
    try:
        unfiled_count = conn.execute(
            "SELECT COUNT(*) FROM items WHERE user_id = ? AND folder_id = ?",
            (uid, folder_id),
        ).fetchone()[0]
        conn.execute(
            "UPDATE items SET folder_id = NULL WHERE user_id = ? AND folder_id = ?",
            (uid, folder_id),
        )
        conn.execute(
            "DELETE FROM inventory_folders WHERE id = ? AND user_id = ?",
            (folder_id, uid),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    log_sync_event(
        "folder_deleted",
        f"Deleted folder '{folder_name}' ({unfiled_count} item(s) moved to Unfiled)",
        details={"folder_id": folder_id, "name": folder_name, "unfiled_count": unfiled_count},
        db_path=db_path,
        user_id=uid,
    )
    return {
        "deleted": True,
        "folder_id": folder_id,
        "folder_name": folder_name,
        "unfiled_count": int(unfiled_count),
    }


def move_items_to_folder(
    item_ids: List[str],
    folder_id: Optional[str] = None,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Move one or more inventory items owned by the active user into a folder (or Unfiled)."""
    uid = get_active_user_id(user_id)
    clean_ids = [str(i).strip() for i in (item_ids or []) if str(i).strip()]
    if not clean_ids:
        raise ValueError("Select at least one SKU to move.")

    conn = get_connection(db_path)
    target_id = str(folder_id or "").strip() or None
    target_name = "Unfiled"
    if target_id is not None:
        frow = conn.execute(
            "SELECT id, name FROM inventory_folders WHERE id = ? AND user_id = ?",
            (target_id, uid),
        ).fetchone()
        if not frow:
            raise ValueError(f"Folder not found: {target_id}")
        target_name = str(frow["name"])

    placeholders = ",".join("?" for _ in clean_ids)
    existing_rows = conn.execute(
        f"SELECT id, sku FROM items WHERE user_id = ? AND id IN ({placeholders})",
        [uid, *clean_ids],
    ).fetchall()
    if not existing_rows:
        raise ValueError("None of the specified items were found.")

    found_ids = [r["id"] for r in existing_rows]
    found_skus = [r["sku"] for r in existing_rows]
    now = time.time()
    p2 = ",".join("?" for _ in found_ids)
    conn.execute(
        f"UPDATE items SET folder_id = ?, updated_at = ? WHERE user_id = ? AND id IN ({p2})",
        [target_id, now, uid, *found_ids],
    )
    log_sync_event(
        "items_moved_folder",
        f"Moved {len(found_ids)} item(s) to folder '{target_name}'",
        details={"folder_id": target_id, "folder_name": target_name, "item_ids": found_ids, "skus": found_skus},
        db_path=db_path,
        user_id=uid,
    )
    return {
        "moved_count": len(found_ids),
        "folder_id": target_id,
        "folder_name": target_name,
        "item_ids": found_ids,
    }


_FB_ITEM_URL_ID_RE = re.compile(r"facebook\.com/marketplace/item/(\d{6,25})", re.IGNORECASE)


def _extract_fb_item_id_and_url(fb_item_id: str, listing_url: str) -> Tuple[str, str]:
    """Extract canonical numeric FB Marketplace item ID and canonical URL, or ('', '') if synthetic/invalid."""
    raw_url = str(listing_url or "").strip()
    m = _FB_ITEM_URL_ID_RE.search(raw_url)
    extracted_id = m.group(1) if m else ""
    raw_id = str(fb_item_id or "").strip()
    if not extracted_id and re.fullmatch(r"\d{6,25}", raw_id):
        extracted_id = raw_id
    if not extracted_id:
        return "", ""
    return extracted_id, f"https://www.facebook.com/marketplace/item/{extracted_id}/"


def queue_facebook_personal_action(
    sku: str,
    item_title: str,
    fb_item_id: str,
    listing_url: str,
    action: str,
    reason: str = "",
    item_id: Optional[str] = None,
    is_demo: bool = False,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Queue a pending Facebook Marketplace Personal action ('delete' or 'mark_sold') for the active user."""
    if is_demo:
        return None
    clean_action = str(action or "").strip().lower()
    if clean_action not in ("delete", "mark_sold"):
        raise ValueError(f"Invalid FB pending action: {action}")

    clean_fb_id, canonical_url = _extract_fb_item_id_and_url(fb_item_id, listing_url)
    if not clean_fb_id:
        return None

    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    now = time.time()
    existing = conn.execute(
        "SELECT * FROM fb_pending_actions WHERE user_id = ? AND fb_item_id = ? AND status = 'pending'",
        (uid, clean_fb_id),
    ).fetchone()
    if existing:
        # Upgrade mark_sold -> delete if item was later deleted; never downgrade delete -> mark_sold
        ex_dict = row_to_dict(existing)
        final_action = "delete" if (ex_dict["action"] == "delete" or clean_action == "delete") else "mark_sold"
        final_reason = reason or ex_dict["reason"]
        conn.execute(
            """
            UPDATE fb_pending_actions
            SET action = ?, reason = ?, sku = ?, item_title = ?, listing_url = ?
            WHERE id = ? AND user_id = ?
            """,
            (final_action, final_reason, sku or ex_dict["sku"], item_title or ex_dict["item_title"], canonical_url, ex_dict["id"], uid),
        )
        return row_to_dict(
            conn.execute("SELECT * FROM fb_pending_actions WHERE id = ? AND user_id = ?", (ex_dict["id"], uid)).fetchone()
        )

    action_id = f"fbact-{uuid.uuid4().hex[:10]}"
    conn.execute(
        """
        INSERT INTO fb_pending_actions (
            id, user_id, item_id, sku, item_title, fb_item_id, listing_url, action, reason, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
        """,
        (action_id, uid, item_id, sku, item_title, clean_fb_id, canonical_url, clean_action, reason, now),
    )
    log_sync_event(
        "fb_pending_action_queued",
        f"Queued Facebook Marketplace {clean_action} for {sku} (FB ID {clean_fb_id})",
        item_id=item_id,
        marketplace_id="facebook_personal",
        details={"action_id": action_id, "fb_item_id": clean_fb_id, "action": clean_action, "reason": reason},
        db_path=db_path,
        user_id=uid,
    )
    return row_to_dict(
        conn.execute("SELECT * FROM fb_pending_actions WHERE id = ? AND user_id = ?", (action_id, uid)).fetchone()
    )


def list_fb_pending_actions(
    status: str = "pending",
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """List pending (or all) Facebook Marketplace Personal extension actions for the active user."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    if status == "all":
        rows = conn.execute(
            "SELECT * FROM fb_pending_actions WHERE user_id = ? ORDER BY created_at DESC",
            (uid,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM fb_pending_actions WHERE user_id = ? AND status = ? ORDER BY created_at ASC",
            (uid, status),
        ).fetchall()
    return [row_to_dict(r) for r in rows]


def resolve_fb_pending_action(
    action_id: str,
    status: str = "completed",
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Mark a pending Facebook Marketplace action owned by the active user as completed or dismissed."""
    clean_status = str(status or "completed").strip().lower()
    if clean_status not in ("completed", "dismissed"):
        raise ValueError("status must be 'completed' or 'dismissed'.")

    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT * FROM fb_pending_actions WHERE id = ? AND user_id = ?",
        (action_id, uid),
    ).fetchone()
    if not row:
        raise ValueError(f"Pending Facebook action not found: {action_id}")
    act = row_to_dict(row)
    now = time.time()
    conn.execute(
        "UPDATE fb_pending_actions SET status = ?, resolved_at = ? WHERE id = ? AND user_id = ?",
        (clean_status, now, action_id, uid),
    )
    if clean_status == "completed" and act["action"] == "mark_sold" and act.get("item_id"):
        conn.execute(
            """
            UPDATE item_marketplace_listings
            SET status = 'sold', synced_quantity = 0
            WHERE item_id = ? AND marketplace_id = 'facebook_personal'
            """,
            (act["item_id"],),
        )
    log_sync_event(
        "fb_pending_action_resolved",
        f"Facebook Marketplace {act['action']} for {act['sku']} (FB ID {act['fb_item_id']}) marked {clean_status}",
        item_id=act.get("item_id"),
        marketplace_id="facebook_personal",
        details={"action_id": action_id, "action": act["action"], "status": clean_status, "fb_item_id": act["fb_item_id"]},
        db_path=db_path,
        user_id=uid,
    )
    return row_to_dict(
        conn.execute("SELECT * FROM fb_pending_actions WHERE id = ? AND user_id = ?", (action_id, uid)).fetchone()
    )


def resolve_fb_pending_actions_batch(
    action_ids: List[str],
    status: str = "completed",
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve multiple pending Facebook Marketplace actions in one request."""
    clean_ids = [str(a).strip() for a in (action_ids or []) if str(a).strip()]
    if not clean_ids:
        raise ValueError("action_ids must contain at least one ID.")
    resolved = []
    for aid in clean_ids:
        resolved.append(resolve_fb_pending_action(aid, status=status, db_path=db_path, user_id=user_id))
    return {"resolved_count": len(resolved), "actions": resolved}

