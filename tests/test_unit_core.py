"""Unit tests refactored from legacy unittest suite into pytest."""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from app import build_dashboard_state, create_order_and_materials
from db import get_connection
from inventory_ops import bulk_update_items, commit_marketplace_import, delete_inventory, preview_marketplace_import
from live_sync import poll_live_marketplace_orders
from marketplace_auth import MarketplaceAuthError, save_and_verify_credentials
from marketplaces import (
    get_marketplace_fee_disclosure,
    poll_marketplaces_for_attribute_changes,
    simulate_external_marketplace_edit,
    toggle_marketplace,
    update_item_attributes,
)
from offers_engine import dispatch_offer_or_price_drop, evaluate_gross_sales_recommendations, update_listing_engagement
from paxos_consensus import (
    CART_GRACE_PERIOD_SECONDS,
    InsufficientInventoryError,
    expire_stale_cart_reservations,
    reserve_cart_item,
)
from pricing import CircularPricingError, resolve_all_marketplace_prices, update_marketplace_pricing_rule
from shipping_optimizer import compare_shipping_options
from tests.conftest import MockHttpResponse

pytestmark = pytest.mark.unit


def _attach_remote_listing(
    conn,
    item_id: str,
    marketplace_id: str,
    external_listing_id: str,
    status: str = "active",
    listing_url: str = "",
    resolved_price: float | None = None,
    synced_quantity: int = 1,
) -> None:
    """Attach a real remote listing row in item_marketplace_listings (replaces legacy shadow rows)."""
    row = conn.execute("SELECT base_price, attribute_revision FROM items WHERE id = ?", (item_id,)).fetchone()
    base_price = float(row["base_price"]) if row else 100.0
    attr_rev = int(row["attribute_revision"]) if row else 1
    price = float(resolved_price) if resolved_price is not None else base_price
    now = time.time()
    conn.execute(
        """
        INSERT INTO item_marketplace_listings (
            id, item_id, marketplace_id, external_listing_id, listing_url, status,
            pricing_mode, resolved_price, synced_quantity, synced_attribute_revision,
            last_fencing_token, remote_snapshot_json, last_synced_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'match_base', ?, ?, ?, 0, '{}', ?)
        ON CONFLICT(item_id, marketplace_id) DO UPDATE SET
            external_listing_id = excluded.external_listing_id,
            listing_url = excluded.listing_url,
            status = excluded.status,
            resolved_price = excluded.resolved_price,
            synced_quantity = excluded.synced_quantity,
            last_synced_at = excluded.last_synced_at
        """,
        (
            f"lst-{item_id[:8]}-{marketplace_id[:6]}-{int(now * 1000) % 100000}",
            item_id,
            marketplace_id,
            external_listing_id,
            listing_url,
            status,
            price,
            synced_quantity,
            attr_rev,
            now,
        ),
    )
    conn.commit()


def test_fee_disclosure_required_before_enable_and_hidden_fees_accurate(isolated_env) -> None:
    db_path, _ = isolated_env
    with pytest.raises(PermissionError):
        toggle_marketplace("reverb", enabled=True, accepted_fee_disclosure=False, db_path=db_path)

    sw = get_marketplace_fee_disclosure("sweetwater", sample_price=500.0, sample_shipping=35.0, db_path=db_path)
    assert sw["sample_cash_breakdown"]["total_fees"] > 0.0
    assert sw["alternate_scenario_breakdown"]["total_fees"] == 0.0

    eb_gtr = get_marketplace_fee_disclosure(
        "ebay", sample_price=500.0, sample_shipping=35.0, category="Electric Guitars", db_path=db_path
    )
    eb_amp = get_marketplace_fee_disclosure(
        "ebay", sample_price=500.0, sample_shipping=35.0, category="Amplifiers", db_path=db_path
    )
    assert eb_gtr["sample_cash_breakdown"]["commission_fee"] < eb_amp["sample_cash_breakdown"]["commission_fee"]


@pytest.mark.parametrize(
    "mp_id",
    [
        "reverb",
        "sweetwater",
        "ebay",
        "etsy",
        "mercari",
        "facebook",
        "facebook_personal",
        "facebook_groups",
        "reddit_bst",
        "bonanza",
        "poshmark",
        "offerup",
        "depop",
        "goat",
        "whatnot",
        "stockx",
        "grailed",
        "thredup",
        "vinted",
        "vestiaire",
    ],
)
def test_all_marketplaces_expose_disclosure_and_urls(isolated_env, mp_id: str) -> None:
    db_path, _ = isolated_env
    disc = get_marketplace_fee_disclosure(mp_id, sample_price=500.0, sample_shipping=25.0, db_path=db_path)
    assert disc["marketplace"]["id"] == mp_id
    assert len(disc["sample_cash_breakdown"]["hidden_fees"]) >= 1
    assert disc["marketplace"]["cart_feasibility_note"]


def test_paxos_concurrent_cart_hold_prevents_overselling_and_expires_after_60_min(
    isolated_env, enable_primary_channels
) -> None:
    db_path, _ = isolated_env
    enable_primary_channels()
    item_id = "item-fender-strat-62"

    def try_reserve(idx: int) -> str:
        mps = ["reverb", "ebay", "etsy", "sweetwater"]
        res = reserve_cart_item(
            item_id=item_id,
            marketplace_id=mps[idx % len(mps)],
            buyer_session=f"buyer-{idx}",
            db_path=db_path,
        )
        return res["reservation"]["id"]

    successes = []
    failures = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(try_reserve, i) for i in range(8)]
        for f in futs:
            try:
                successes.append(f.result())
            except InsufficientInventoryError as exc:
                failures.append(str(exc))

    assert len(successes) == 1
    assert len(failures) == 7

    conn = get_connection(db_path)
    listings = conn.execute(
        "SELECT marketplace_id, synced_quantity FROM item_marketplace_listings WHERE item_id = ?",
        (item_id,),
    ).fetchall()
    assert all(lst["synced_quantity"] == 0 for lst in listings)

    res_row = conn.execute("SELECT * FROM cart_reservations WHERE id = ?", (successes[0],)).fetchone()
    assert round(res_row["expires_at"] - res_row["created_at"]) == CART_GRACE_PERIOD_SECONDS

    still_active = expire_stale_cart_reservations(now_override=res_row["created_at"] + 3590, db_path=db_path)
    assert len(still_active) == 0

    expired = expire_stale_cart_reservations(now_override=res_row["created_at"] + 3601, db_path=db_path)
    assert len(expired) == 1

    listings_after = conn.execute(
        "SELECT synced_quantity FROM item_marketplace_listings WHERE item_id = ?",
        (item_id,),
    ).fetchall()
    assert all(lst["synced_quantity"] == 1 for lst in listings_after)


def test_pricing_rules_and_cycle_rejection(isolated_env, enable_primary_channels) -> None:
    db_path, _ = isolated_env
    enable_primary_channels()
    item_id = "item-strymon-bigsky"

    update_marketplace_pricing_rule(item_id, "reverb", pricing_mode="fixed", custom_price=380.00, db_path=db_path)
    update_marketplace_pricing_rule(
        item_id,
        "ebay",
        pricing_mode="percent_of_marketplace",
        ref_marketplace_id="reverb",
        percent_of_ref=105.0,
        db_path=db_path,
    )
    prices = resolve_all_marketplace_prices(item_id, db_path=db_path)
    assert prices["reverb"] == 380.00
    assert prices["ebay"] == 399.00
    assert prices["sweetwater"] == 365.00

    with pytest.raises(CircularPricingError):
        update_marketplace_pricing_rule(
            item_id,
            "reverb",
            pricing_mode="percent_of_marketplace",
            ref_marketplace_id="ebay",
            percent_of_ref=95.0,
            db_path=db_path,
        )


def test_attribute_bidirectional_poller_propagation(isolated_env, enable_primary_channels) -> None:
    db_path, _ = isolated_env
    enable_primary_channels()
    item_id = "item-princeton-reverb"
    conn = get_connection(db_path)
    _attach_remote_listing(conn, item_id, "reverb", "88112233")
    _attach_remote_listing(conn, item_id, "ebay", "3399887766")
    _attach_remote_listing(conn, item_id, "etsy", "4455667788")

    update_item_attributes(item_id, {"finish_color": "Blackface Tolex"}, source="app", db_path=db_path)
    rev_listing = conn.execute(
        "SELECT remote_snapshot_json FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'reverb'",
        (item_id,),
    ).fetchone()
    assert "Blackface Tolex" in rev_listing["remote_snapshot_json"]

    simulate_external_marketplace_edit(
        item_id,
        marketplace_id="ebay",
        updates={"condition": "Excellent", "finish_color": "Tweed Custom"},
        db_path=db_path,
    )
    detected = poll_marketplaces_for_attribute_changes(db_path=db_path)
    assert len(detected) == 1

    etsy_listing = conn.execute(
        "SELECT remote_snapshot_json FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'etsy'",
        (item_id,),
    ).fetchone()
    assert "Tweed Custom" in etsy_listing["remote_snapshot_json"]
    assert "Excellent" in etsy_listing["remote_snapshot_json"]


def test_shipping_optimizer_beats_marketplace_default_when_cheaper() -> None:
    res = compare_shipping_options(
        weight_lbs=19.5,
        length_in=45.0,
        width_in=17.5,
        height_in=6.0,
        origin_zip="37203",
        dest_zip="90210",
        marketplace_id="reverb",
        declared_value=1750.0,
    )
    assert res["used_marketplace_default"] is False
    assert res["savings_vs_marketplace_default"] > 0.0
    assert res["recommended"]["provider"] == "Pirate Ship (Estimated)"
    assert res["recommended"]["is_verified_live"] is False
    assert res["has_live_rates"] is False
    assert res["buy_label_url"] == "https://ship.pirateship.com/"


def test_order_completion_generates_pdfs_and_eml_receipt(isolated_env, enable_primary_channels) -> None:
    db_path, mats_dir = isolated_env
    enable_primary_channels()
    order = create_order_and_materials(
        {
            "item_id": "item-prophet-rev2",
            "marketplace_id": "reverb",
            "buyer_name": "Jordan Blake",
            "buyer_email": "jordan@studio.example",
            "ship_street": "101 Abbey Rd",
            "ship_city": "Austin",
            "ship_state": "TX",
            "ship_zip": "78701",
        },
        db_path=db_path,
        materials_dir=mats_dir,
    )
    for key in ("label_pdf_path", "insert_pdf_path", "receipt_pdf_path"):
        p = Path(order[key])
        assert p.is_file()
        assert p.read_bytes().startswith(b"%PDF-1.4")

    # Local placeholder tracking never masquerades as a carrier tracking number
    assert order["tracking_number"].startswith("REF-LOCAL-")

    # Buyer-facing receipt & EML must NOT leak private seller fee / net payout info
    eml = Path(order["email_eml_path"])
    assert eml.is_file()
    eml_text = eml.read_text(encoding="utf-8", errors="replace")
    assert "jordan@studio.example" in eml_text
    assert "Order Confirmation" in eml_text
    assert "Seller Net Payout" not in eml_text
    assert "Marketplace Fee" not in eml_text


def test_marketplace_import_requires_seller_auth_and_fetches_live_listings(
    isolated_env, enable_primary_channels
) -> None:
    db_path, _ = isolated_env
    with pytest.raises(PermissionError):
        preview_marketplace_import("reverb", db_path=db_path)

    enable_primary_channels()

    with pytest.raises(MarketplaceAuthError):
        preview_marketplace_import("reverb", db_path=db_path)

    def fake_urlopen(req, timeout=15.0, **kwargs):
        url = req.full_url
        assert req.headers.get("Authorization") == "Bearer rev_secret_token_7890"
        assert req.headers.get("Accept-version") == "3.0"
        if url.endswith("/my/account"):
            return MockHttpResponse(
                200,
                {"id": 42, "email": "alex@tonevault.io", "shop": {"id": 9001, "name": "Alex Gear Locker"}},
            )
        if "/my/listings" in url:
            return MockHttpResponse(
                200,
                {
                    "listings": [
                        {
                            "id": 1001,
                            "sku": "REV-STRAT-DUP",
                            "title": "1998 Fender American Vintage 62 Stratocaster",
                            "make": "Fender",
                            "model": "American Vintage '62 Stratocaster",
                            "serial_number": "V114892",
                            "condition": {"display_name": "Very Good"},
                            "price": {"amount": "1750.00"},
                            "inventory": 1,
                            "state": {"slug": "live"},
                        },
                        {
                            "id": 1002,
                            "sku": "PDL-BOSS-CE2-79",
                            "title": "1979 Boss CE-2 Chorus Pedal",
                            "make": "Boss",
                            "model": "CE-2",
                            "condition": {"display_name": "Very Good"},
                            "price": {"amount": "385.00"},
                            "inventory": 1,
                            "state": {"slug": "live"},
                        },
                        {
                            "id": 1003,
                            "sku": "SOLD-ITEM",
                            "title": "Already Sold Amp",
                            "price": {"amount": "900.00"},
                            "inventory": 1,
                            "state": {"slug": "ended"},
                        },
                    ]
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        auth_res = save_and_verify_credentials("reverb", {"access_token": "rev_secret_token_7890"}, db_path=db_path)
        assert auth_res["authenticated"] is True
        assert "Alex Gear Locker" in auth_res["account_label"]
        assert auth_res["masked_token"] == "rev...7890"

        preview = preview_marketplace_import("reverb", db_path=db_path)
        assert preview["total_remote_listings"] == 2
        assert preview["duplicates_flagged"] == 1
        assert preview["unique_items"] == 1

    decisions = [
        {
            "action": c["dedup"]["recommended_action"],
            "candidate": c,
            "target_item_id": c["dedup"]["matched_local_item"]["id"] if c["dedup"]["matched_local_item"] else None,
        }
        for c in preview["candidates"]
    ]
    commit_res = commit_marketplace_import("reverb", decisions, db_path=db_path)
    assert commit_res["imported"] == 1
    assert commit_res["skipped"] == 1

    conn = get_connection(db_path)
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 5

    with pytest.raises(MarketplaceAuthError):
        preview_marketplace_import("sweetwater", db_path=db_path)

    csv_export = "title,sku,price,quantity,condition\nFender '65 Princeton Reverb Reissue,SW-PR,975,1,Mint\n"
    sw_preview = preview_marketplace_import("sweetwater", raw_export_text=csv_export, db_path=db_path)
    assert sw_preview["duplicates_flagged"] == 1


def test_delete_sku_category_and_all_with_double_confirmation_and_order_preservation(
    isolated_env, enable_primary_channels
) -> None:
    db_path, mats_dir = isolated_env
    enable_primary_channels()
    create_order_and_materials(
        {
            "item_id": "item-prophet-rev2",
            "marketplace_id": "reverb",
            "buyer_name": "Sam Vega",
            "buyer_email": "sam@example.com",
        },
        db_path=db_path,
        materials_dir=mats_dir,
    )

    res_sku = delete_inventory(scope="sku", sku="PDL-STRY-BIGSKY-01", db_path=db_path)
    assert res_sku["deleted_count"] == 1

    with pytest.raises(PermissionError):
        delete_inventory(
            scope="category",
            category="Electric Guitars",
            confirm_acknowledged=True,
            confirm_phrase="WRONG",
            db_path=db_path,
        )

    res_cat = delete_inventory(
        scope="category",
        category="Electric Guitars",
        confirm_acknowledged=True,
        confirm_phrase="DELETE CATEGORY ELECTRIC GUITARS",
        db_path=db_path,
    )
    assert res_cat["deleted_count"] == 1

    with pytest.raises(PermissionError):
        delete_inventory(
            scope="all",
            confirm_acknowledged=False,
            confirm_phrase="DELETE ALL INVENTORY",
            db_path=db_path,
        )

    res_all = delete_inventory(
        scope="all",
        confirm_acknowledged=True,
        confirm_phrase="DELETE ALL INVENTORY",
        db_path=db_path,
    )
    assert res_all["deleted_count"] == 2

    conn = get_connection(db_path)
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
    ord_row = conn.execute("SELECT item_title_snapshot, item_sku_snapshot FROM orders").fetchone()
    assert ord_row["item_sku_snapshot"] == "SYN-SEQ-REV2-8V"


def test_channel_urls_listing_urls_bulk_edit_and_bulk_sku_delete(isolated_env, enable_primary_channels) -> None:
    db_path, _ = isolated_env
    enable_primary_channels()
    dash = build_dashboard_state(db_path=db_path)

    reverb_mp = next(m for m in dash["marketplaces"] if m["id"] == "reverb")
    assert "reverb.com" in reverb_mp["auth"]["store_url"]
    assert "api_settings" in reverb_mp["auth"]["api_portal_url"]

    strat = next(i for i in dash["items"] if i["id"] == "item-fender-strat-62")
    reverb_ch = next(c for c in strat["channels"] if c["marketplace_id"] == "reverb")
    # Unpublished channel has NO fabricated shadow listing
    assert reverb_ch["is_live_remote"] is False
    assert reverb_ch["status"] == "local_draft"
    assert reverb_ch["external_listing_id"] is None
    assert reverb_ch["listing_url"] == ""

    # Once linked to a real remote Reverb listing ID, is_live_remote=True and listing_url is populated
    conn_u = get_connection(db_path)
    _attach_remote_listing(conn_u, "item-fender-strat-62", "reverb", "76111042")
    dash_live = build_dashboard_state(db_path=db_path)
    strat_live = next(i for i in dash_live["items"] if i["id"] == "item-fender-strat-62")
    reverb_live = next(c for c in strat_live["channels"] if c["marketplace_id"] == "reverb")
    assert reverb_live["is_live_remote"] is True
    assert reverb_live["external_listing_id"] == "76111042"
    assert reverb_live["listing_url"] == "https://reverb.com/item/76111042"

    res_bulk = bulk_update_items(
        ["item-fender-strat-62", "item-princeton-reverb"],
        {"origin_zip": "10001", "brand": "Fender Custom"},
        db_path=db_path,
    )
    assert res_bulk["updated_count"] == 2
    conn = get_connection(db_path)
    for iid in ("item-fender-strat-62", "item-princeton-reverb"):
        row = conn.execute("SELECT origin_zip, brand FROM items WHERE id = ?", (iid,)).fetchone()
        assert row["origin_zip"] == "10001"
        assert row["brand"] == "Fender Custom"

    with pytest.raises(PermissionError):
        delete_inventory(
            scope="skus",
            skus=["GTR-FEND-1998-SB", "AMP-FEND-65PRRI"],
            confirm_acknowledged=False,
            confirm_phrase="DELETE SELECTED INVENTORY",
            db_path=db_path,
        )

    res_del = delete_inventory(
        scope="skus",
        skus=["GTR-FEND-1998-SB", "AMP-FEND-65PRRI"],
        confirm_acknowledged=True,
        confirm_phrase="DELETE SELECTED INVENTORY",
        db_path=db_path,
    )
    assert res_del["deleted_count"] == 2


def test_live_order_polling_awaiting_payment_and_outbound_put_sync(isolated_env, enable_primary_channels) -> None:
    db_path, mats_dir = isolated_env
    enable_primary_channels()
    conn = get_connection(db_path)
    item_id = "item-fender-strat-62"
    conn.execute("UPDATE items SET is_demo = 0 WHERE id = ?", (item_id,))

    _attach_remote_listing(conn, item_id, "reverb", "105273711")
    _attach_remote_listing(conn, item_id, "ebay", "335190812")
    _attach_remote_listing(conn, item_id, "etsy", "777888999")

    now = time.time()
    for mp_id, tok, key, shop in (
        ("reverb", "rev_tok", "", "9001"),
        ("ebay", "eb_tok", "", ""),
        ("etsy", "et_tok", "k:s", "555"),
    ):
        conn.execute(
            """
            INSERT INTO marketplace_credentials (
                marketplace_id, auth_mode, access_token, api_key, shop_or_user_id, account_label, verified_at
            ) VALUES (?, 'token', ?, ?, ?, ?, ?)
            """,
            (mp_id, tok, key, shop, f"{mp_id}-user", now),
        )

    outbound_calls = []
    ebay_payment_state = {"status": "PENDING"}

    def fake_urlopen(req, timeout=15.0, **kwargs):
        url = req.full_url
        method = req.get_method()
        body_str = req.data.decode("utf-8") if req.data else ""
        if method in ("PUT", "PATCH", "POST") and ("/listings/" in url or ("/ws/api.dll" in url and "GetOrders" not in body_str)):
            outbound_calls.append((method, url, body_str))
            return MockHttpResponse(200, {"ok": True})
        if "/my/orders/selling/all" in url:
            return MockHttpResponse(200, {"orders": []})
        if "/sell/fulfillment/v1/order" in url:
            return MockHttpResponse(
                200,
                {
                    "orders": [
                        {
                            "orderId": "EB-ORD-100",
                            "orderPaymentStatus": ebay_payment_state["status"],
                            "lineItems": [
                                {
                                    "lineItemId": "1",
                                    "legacyItemId": "335190812",
                                    "sku": "GTR-FEND-1998-SB",
                                    "lineItemCost": {"value": "1750.00"},
                                }
                            ],
                            "fulfillmentStartInstructions": [
                                {
                                    "shippingStep": {
                                        "shipTo": {
                                            "fullName": "Pat Lee",
                                            "contactAddress": {
                                                "addressLine1": "10 Main St",
                                                "city": "Denver",
                                                "stateOrProvince": "CO",
                                                "postalCode": "80202",
                                            },
                                        }
                                    }
                                }
                            ],
                        }
                    ]
                },
            )
        if "/ws/api.dll" in url and "GetOrders" in body_str:
            return MockHttpResponse(
                200, "<GetOrdersResponse xmlns='urn:ebay:apis:eBLBaseComponents'><OrderArray></OrderArray></GetOrdersResponse>"
            )
        if "/receipts" in url:
            return MockHttpResponse(200, {"results": []})
        return MockHttpResponse(200, {})

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        res1 = poll_live_marketplace_orders(db_path=db_path, materials_dir=mats_dir)
        assert len(res1["processed"]) == 1
        assert res1["processed"][0]["action"] == "held_awaiting_payment"

        # Verify awaiting_payment hold uses 96-hour (4-day) grace period instead of 60 minutes
        hold_row = conn.execute(
            "SELECT created_at, expires_at FROM cart_reservations WHERE item_id = ? AND status = 'active'",
            (item_id,),
        ).fetchone()
        assert hold_row is not None
        assert (float(hold_row["expires_at"]) - float(hold_row["created_at"])) >= (95 * 3600)

        put_urls = [u for _, u, _ in outbound_calls]
        assert any("api.reverb.com/api/listings/105273711" in u for u in put_urls)
        assert any(m == "PATCH" and "openapi.etsy.com/v3/application/shops/555/listings/777888999" in u for m, u, _ in outbound_calls)
        rev_call_body = next(b for _, u, b in outbound_calls if "105273711" in u)
        assert '"inventory": 0' in rev_call_body

        ebay_payment_state["status"] = "PAID"
        res2 = poll_live_marketplace_orders(db_path=db_path, materials_dir=mats_dir)
        assert res2["processed"][0]["action"] == "converted_awaiting_payment_to_sale"

    item_row = conn.execute("SELECT reserved_quantity, sold_quantity FROM items WHERE id = ?", (item_id,)).fetchone()
    assert item_row["reserved_quantity"] == 0
    assert item_row["sold_quantity"] == 1


def test_gross_sales_optimizer_and_reverb_ebay_offers(isolated_env, enable_primary_channels) -> None:
    db_path, _ = isolated_env
    enable_primary_channels()
    conn = get_connection(db_path)
    item_id = "item-princeton-reverb"
    conn.execute("UPDATE items SET is_demo = 0 WHERE id = ?", (item_id,))

    # Unpublished channels must NOT appear in Offers recommendations
    assert evaluate_gross_sales_recommendations(db_path=db_path) == []

    _attach_remote_listing(conn, item_id, "reverb", "99112233")
    _attach_remote_listing(conn, item_id, "ebay", "44556677")
    now = time.time()
    conn.execute(
        "INSERT INTO marketplace_credentials (marketplace_id, auth_mode, access_token, account_label, verified_at) VALUES ('reverb', 'token', 'rtok', 'ReverbUser', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO marketplace_credentials (marketplace_id, auth_mode, access_token, account_label, verified_at) VALUES ('ebay', 'token', 'etok', 'eBayUser', ?)",
        (now,),
    )

    orig_created_at = float(conn.execute("SELECT created_at FROM items WHERE id = ?", (item_id,)).fetchone()["created_at"])
    update_listing_engagement(
        item_id,
        "reverb",
        watchers_count=6,
        views_count=180,
        hours_since_price_change_override=48.0,
        db_path=db_path,
    )
    # update_listing_engagement must NOT mutate items.created_at
    after_created_at = float(conn.execute("SELECT created_at FROM items WHERE id = ?", (item_id,)).fetchone()["created_at"])
    assert after_created_at == pytest.approx(orig_created_at, abs=0.01)

    update_listing_engagement(
        item_id,
        "ebay",
        watchers_count=5,
        ebay_eligible_buyers=4,
        hours_since_price_change_override=48.0,
        db_path=db_path,
    )

    recs = evaluate_gross_sales_recommendations(now_override=now + 15 * 86400, db_path=db_path)
    rev_rec = next(r for r in recs if r["item_id"] == item_id and r["marketplace_id"] == "reverb")
    eb_rec = next(r for r in recs if r["item_id"] == item_id and r["marketplace_id"] == "ebay")
    assert rev_rec["should_prompt"] is True
    assert rev_rec["recommended"]["eligible_now"] is True
    assert "expected_gross_lift" not in rev_rec["recommended"]
    assert eb_rec["should_prompt"] is True
    assert eb_rec["recommended"]["action_type"] == "ebay_send_offer"

    with pytest.raises(ValueError):
        dispatch_offer_or_price_drop(item_id, "reverb", "reverb_price_drop", discount_pct=3.0, db_path=db_path)

    sent_requests = []

    def fake_urlopen(req, timeout=15.0, **kwargs):
        hdrs = {k.lower(): v for k, v in req.header_items()}
        sent_requests.append((req.get_method(), req.full_url, req.data.decode("utf-8") if req.data else "", hdrs))
        if "find_eligible_items" in req.full_url:
            return MockHttpResponse(200, {"eligibleItems": [{"listingId": "44556677"}]})
        return MockHttpResponse(200, {"offers": [{"offerId": "EBY-OFF-1"}]})

    from offers_engine import refresh_ebay_eligible_offers

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        ref_res = refresh_ebay_eligible_offers(db_path=db_path)
        assert ref_res["refreshed"] is True
        assert ref_res["matched_local_listings"] == 1
        elig_req = next(r for r in sent_requests if "find_eligible_items" in r[1])
        assert elig_req[3].get("x-ebay-c-marketplace-id") == "EBAY_US"

        res_drop = dispatch_offer_or_price_drop(
            item_id, "reverb", "reverb_price_drop", discount_pct=5.0, db_path=db_path
        )
        assert res_drop["remote_result"]["pushed"] is True
        assert res_drop["new_price"] == pytest.approx(926.25, abs=0.01)

        res_en = dispatch_offer_or_price_drop(
            item_id, "reverb", "reverb_enable_offers", discount_pct=0.0, db_path=db_path
        )
        assert res_en["remote_result"]["pushed"] is True
        assert res_en["remote_result"].get("offers_enabled_only") is True

        res_offer = dispatch_offer_or_price_drop(
            item_id, "ebay", "ebay_send_offer", discount_pct=10.0, db_path=db_path
        )
        assert res_offer["remote_result"]["pushed"] is True
        assert res_offer["remote_result"]["offers_sent_count"] == 1
        ebay_offer_req = next(r for r in sent_requests if "send_offer_to_interested_buyers" in r[1])
        assert ebay_offer_req[0] == "POST"
        assert ebay_offer_req[3].get("x-ebay-c-marketplace-id") == "EBAY_US"
        assert ebay_offer_req[3].get("content-language") == "en-US"
        offer_payload = json.loads(ebay_offer_req[2])
        assert offer_payload["offerDuration"] == {"unit": "DAY", "value": 4}
        assert offer_payload["allowCounterOffer"] is False
        assert offer_payload["offeredItems"] == [
            {
                "listingId": "44556677",
                "price": {"value": "877.50", "currency": "USD"},
                "quantity": 1,
            }
        ]
        # Eligible buyer count resets after live offer dispatch so seller isn't prompted to duplicate-send
        remaining_elig = int(
            conn.execute(
                "SELECT ebay_eligible_buyers FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'ebay'",
                (item_id,),
            ).fetchone()["ebay_eligible_buyers"]
        )
        assert remaining_elig == 0


def test_etsy_oauth_pkce_keystring_shared_secret_and_diagnostics(isolated_env) -> None:
    """Verify Etsy OAuth PKCE requires keystring+shared_secret, encodes scopes with %20, and surfaces actionable 403 hints."""
    import urllib.error
    import urllib.parse
    from io import BytesIO
    from marketplace_auth import build_oauth_authorize_url, exchange_oauth_code

    db_path, _ = isolated_env

    # Missing shared secret rejected before opening OAuth
    with pytest.raises(MarketplaceAuthError, match="Keystring and Shared Secret"):
        build_oauth_authorize_url("etsy", "onlykeystring", "", "https://tonevault.example.com/api/oauth/etsy/callback")

    # Separate keystring + shared_secret builds %20-encoded scope URL with bare keystring as client_id
    auth_url = build_oauth_authorize_url(
        "etsy", "mykeystring", "mysharedsecret", "https://tonevault.example.com/api/oauth/etsy/callback"
    )
    assert "client_id=mykeystring" in auth_url
    assert "mysharedsecret" not in auth_url
    assert "scope=listings_r%20listings_w%20shops_r%20shops_w%20transactions_r" in auth_url
    parsed_qs = urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)
    state_tok = parsed_qs["state"][0]

    captured_headers = {}

    def fake_etsy_ok(req, timeout=15.0, **kwargs):
        if "oauth/token" in req.full_url:
            return MockHttpResponse(200, {"access_token": "12345.et_tok", "refresh_token": "12345.et_ref"})
        if "users/me" in req.full_url:
            captured_headers["x-api-key"] = req.headers.get("X-api-key") or req.headers.get("x-api-key")
            return MockHttpResponse(200, {"user_id": 12345, "shop_id": 67890, "login_name": "ToneShop"})
        raise AssertionError(f"Unexpected Etsy URL: {req.full_url}")

    with patch("urllib.request.urlopen", side_effect=fake_etsy_ok):
        res = exchange_oauth_code(state_tok, "auth-code-123", db_path=db_path)
    assert captured_headers["x-api-key"] == "mykeystring:mysharedsecret"
    assert res["authenticated"] is True
    assert "67890" in res["account_label"]

    # Etsy 403 API key error includes actionable approval / keystring:shared_secret hint
    def fake_etsy_403(req, timeout=15.0, **kwargs):
        raise urllib.error.HTTPError(
            req.full_url,
            403,
            "Forbidden",
            hdrs={},
            fp=BytesIO(b'{"error":"API key not found or not active, or incorrect shared secret for API key."}'),
        )

    with patch("urllib.request.urlopen", side_effect=fake_etsy_403):
        with pytest.raises(MarketplaceAuthError, match="Approved/Active"):
            save_and_verify_credentials(
                "etsy",
                {"api_key": "mykeystring", "api_secret": "wrongsecret", "access_token": "12345.tok"},
                db_path=db_path,
            )


def test_export_sweetwater_gx_csv(isolated_env, enable_primary_channels) -> None:
    """Verify Sweetwater Gear Exchange Bulk Imports CSV columns, channel pricing, filtering, and formula escaping."""
    import csv
    import io
    from inventory_ops import export_sweetwater_gx_csv

    db_path, _ = isolated_env
    enable_primary_channels("reverb", "sweetwater")

    # Apply a custom Sweetwater price rule (95% of Reverb) and verify CSV uses resolved Sweetwater price
    update_marketplace_pricing_rule(
        "item-fender-strat-62",
        "sweetwater",
        pricing_mode="percent_of_marketplace",
        ref_marketplace_id="reverb",
        percent_of_ref=95.0,
        db_path=db_path,
    )
    # Mark one item as sold out and confirm default export excludes out-of-stock items
    conn = get_connection(db_path)
    conn.execute("UPDATE items SET sold_quantity = total_quantity WHERE id = 'item-princeton-reverb'")
    conn.execute("UPDATE items SET title = '=HYPERLINK(\"evil\")' WHERE id = 'item-strymon-bigsky'")
    conn.commit()

    res = export_sweetwater_gx_csv(db_path=db_path)
    assert res["exported_count"] == 3
    assert res["truncated"] is False
    assert res["filename"].startswith("sweetwater-gx-drafts-") and res["filename"].endswith(".csv")

    from category_matcher import SWEETWATER_GX_CATEGORIES
    from marketplace_auth import parse_seller_export_text

    rows = list(csv.DictReader(io.StringIO(res["csv_text"])))
    assert len(rows) == 3
    required_cols = {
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
    }
    assert required_cols.issubset(rows[0].keys())
    assert "category" not in rows[0].keys()
    for row in rows:
        top_cat = row["top_category"]
        sub_cat = row["sub_category"]
        assert top_cat in SWEETWATER_GX_CATEGORIES, f"Invalid Sweetwater top_category: {top_cat!r}"
        assert sub_cat in SWEETWATER_GX_CATEGORIES[top_cat], f"Invalid Sweetwater sub_category {sub_cat!r} for {top_cat!r}"

    strat = next(r for r in rows if r["sku"] == "GTR-FEND-1998-SB")
    assert strat["top_category"] == "guitars"
    assert strat["sub_category"] == "electric-guitars"
    assert strat["price"] == "1662.50"  # 95% of 1750.00
    assert strat["offers_enabled"] == "true"
    assert strat["delivery_method"] == "shipping"
    assert float(strat["shipping_price"]) > 0.0

    bigsky = next(r for r in rows if r["sku"] == "PDL-STRY-BIGSKY-01")
    assert bigsky["title"].startswith("'=HYPERLINK")
    assert bigsky["top_category"] == "effects-and-pedals"
    assert bigsky["sub_category"] == "reverb-and-delay-pedals"

    prophet = next(r for r in rows if r["sku"] == "SYN-SEQ-REV2-8V")
    assert prophet["top_category"] == "keyboards-and-synthesizers"
    assert prophet["sub_category"] == "synthesizers"

    # Re-importing the exported Sweetwater CSV recognizes top_category/sub_category
    reimported = parse_seller_export_text("sweetwater", res["csv_text"])
    assert len(reimported) == 3
    re_strat = next(r for r in reimported if r["sku"] == "GTR-FEND-1998-SB")
    assert re_strat["category"] == "Electric Guitars"

    # Filtered by explicit item_ids
    sub = export_sweetwater_gx_csv(item_ids=["item-fender-strat-62"], db_path=db_path)
    assert sub["exported_count"] == 1
    assert sub["skus"] == ["GTR-FEND-1998-SB"]


def test_auto_oauth_token_refresh_etsy_ebay_and_reverb(isolated_env) -> None:
    """Verify automatic proactive OAuth token refresh & rotation for Etsy, eBay, and Reverb."""
    from marketplace_auth import get_auth_status_for_marketplace, refresh_expiring_oauth_tokens

    db_path, _ = isolated_env
    conn = get_connection(db_path)
    stale_time = time.time() - 3500  # 58m ago -> inside 5m refresh window for Etsy (3600s TTL)

    # Seed Etsy (legacy NULL token_expires_at -> inferred from verified_at + 3600s),
    # eBay (explicitly expiring in 60s), and Reverb (OAuth refresh token expiring in 30s)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, refresh_token, api_key, api_secret,
            shop_or_user_id, account_label, use_sandbox, verified_at, token_expires_at
        ) VALUES
            ('etsy', 'oauth2_api_key', 'old_etsy_tok', 'old_etsy_ref', 'myks:mysec', 'mysec', '69605296', 'Etsy Shop', 0, ?, NULL),
            ('ebay', 'oauth2_or_token', 'old_ebay_tok', 'old_ebay_ref', 'eb_cid', 'eb_sec', 'ru_name', 'eBay User', 0, ?, ?),
            ('reverb', 'bearer_token', 'old_rev_tok', 'old_rev_ref', 'rev_cid', 'rev_sec', '999', 'Reverb Shop', 0, ?, ?)
        """,
        (stale_time, stale_time, time.time() + 60, stale_time, time.time() + 30),
    )
    conn.commit()

    calls = []

    def fake_refresh(req, timeout=15.0, **kwargs):
        body = req.data.decode("utf-8") if req.data else ""
        calls.append((req.full_url, body))
        if "api.etsy.com/v3/public/oauth/token" in req.full_url:
            assert "grant_type=refresh_token" in body
            assert "client_id=myks" in body
            assert "refresh_token=old_etsy_ref" in body
            return MockHttpResponse(200, {"access_token": "new_etsy_tok", "refresh_token": "new_etsy_ref", "expires_in": 3600})
        if "api.ebay.com/identity/v1/oauth2/token" in req.full_url:
            assert "grant_type=refresh_token" in body
            assert "refresh_token=old_ebay_ref" in body
            return MockHttpResponse(200, {"access_token": "new_ebay_tok", "expires_in": 7200})
        if "reverb.com/oauth/token" in req.full_url:
            assert "grant_type=refresh_token" in body
            assert "refresh_token=old_rev_ref" in body
            return MockHttpResponse(200, {"access_token": "new_rev_tok", "refresh_token": "new_rev_ref", "expires_in": 86400})
        raise AssertionError(f"Unexpected refresh URL: {req.full_url}")

    with patch("urllib.request.urlopen", side_effect=fake_refresh):
        res = refresh_expiring_oauth_tokens(db_path=db_path)

    assert set(res["refreshed"]) == {"etsy", "ebay", "reverb"}
    assert res["errors"] == []

    # Verify rotated tokens & updated expiry persisted
    etsy_row = conn.execute("SELECT * FROM marketplace_credentials WHERE marketplace_id = 'etsy'").fetchone()
    assert etsy_row["access_token"] == "new_etsy_tok"
    assert etsy_row["refresh_token"] == "new_etsy_ref"
    assert etsy_row["token_expires_at"] > time.time() + 3000

    ebay_row = conn.execute("SELECT * FROM marketplace_credentials WHERE marketplace_id = 'ebay'").fetchone()
    assert ebay_row["access_token"] == "new_ebay_tok"
    assert ebay_row["refresh_token"] == "old_ebay_ref"  # preserved when eBay omits new refresh_token
    assert ebay_row["token_expires_at"] > time.time() + 6000

    # Status payload exposes has_refresh_token=True without leaking raw refresh token
    st = get_auth_status_for_marketplace("etsy", db_path=db_path)
    assert st["has_refresh_token"] is True
    assert "new_etsy_ref" not in json.dumps(st)

    # Calling again immediately does NOT call upstream (tokens are fresh)
    with patch("urllib.request.urlopen", side_effect=AssertionError("Should not refresh fresh tokens")):
        res2 = refresh_expiring_oauth_tokens(db_path=db_path)
    assert res2["refreshed"] == []


def test_export_mercari_offerup_poshmark_depop_csv_and_json(isolated_env, enable_primary_channels) -> None:
    """Verify uploader-less exports (Mercari/OfferUp/Depop) are disabled, Poshmark CSV & Generic Backup CSV/JSON work, plus Depop 2026 fee math."""
    import csv
    import io
    from inventory_ops import export_marketplace_listings, get_export_channel_capabilities

    db_path, _ = isolated_env
    enable_primary_channels("mercari", "offerup", "poshmark", "depop")

    # Verify Depop 2026 US fee disclosure: 0% selling fee, 3.3% + $0.45 processing, optional 12% Boosted Listings
    depop_disc = get_marketplace_fee_disclosure("depop", sample_price=500.0, sample_shipping=20.0, db_path=db_path)
    assert depop_disc["sample_cash_breakdown"]["commission_fee"] == 0.0
    assert depop_disc["sample_cash_breakdown"]["processing_fee"] > 0.0
    assert depop_disc["alternate_scenario_breakdown"]["optional_ad_fee"] == pytest.approx(62.40, abs=0.05)  # 12% of 520

    # Channels with no bulk uploader must be disabled for both CSV and JSON
    caps = {c["id"]: c for c in get_export_channel_capabilities()}
    for disabled_mp in ("mercari", "offerup", "depop"):
        assert caps[disabled_mp]["csv_enabled"] is False
        assert caps[disabled_mp]["json_enabled"] is False
        assert caps[disabled_mp]["upload_disabled_reason"]
        with pytest.raises(ValueError):
            export_marketplace_listings(disabled_mp, fmt="csv", db_path=db_path)
        with pytest.raises(ValueError):
            export_marketplace_listings(disabled_mp, fmt="json", db_path=db_path)

    # Poshmark Bulk Upload CSV is enabled; JSON is disabled (no JSON uploader)
    assert caps["poshmark"]["csv_enabled"] is True
    assert caps["poshmark"]["json_enabled"] is False
    pm_csv = export_marketplace_listings("poshmark", fmt="csv", db_path=db_path)
    assert pm_csv["exported_count"] == 4
    assert pm_csv["filename"].endswith(".csv")
    pm_rows = list(csv.DictReader(io.StringIO(pm_csv["content_text"])))
    assert len(pm_rows) == 4
    strat = next(r for r in pm_rows if r["sku"] == "GTR-FEND-1998-SB")
    assert "10 lb" in strat["weight_warning"]
    with pytest.raises(ValueError):
        export_marketplace_listings("poshmark", fmt="json", db_path=db_path)

    # Generic Inventory Backup supports both CSV and JSON
    assert caps["generic"]["csv_enabled"] is True
    assert caps["generic"]["json_enabled"] is True
    gen_csv = export_marketplace_listings("generic", fmt="csv", db_path=db_path)
    gen_json = export_marketplace_listings("generic", fmt="json", db_path=db_path)
    assert gen_csv["exported_count"] == 4
    assert gen_json["exported_count"] == 4
    parsed = json.loads(gen_json["content_text"])
    assert parsed["marketplace_id"] == "generic"
    assert len(parsed["listings"]) == 4


def test_depop_partner_selling_api_oauth_refresh_sync_and_orders(isolated_env, enable_primary_channels) -> None:
    """Verify Depop Partner Selling API: OAuth PKCE + rotating refresh, Partner API key auth, listing fetch, mark-as-sold/PATCH, and live order polling."""
    import urllib.parse
    from live_sync import (
        poll_live_marketplace_orders,
        push_live_price_to_marketplace,
        push_live_quantity_to_marketplace,
    )
    from marketplace_auth import (
        build_oauth_authorize_url,
        exchange_oauth_code,
        fetch_my_for_sale_listings,
        refresh_expiring_oauth_tokens,
    )

    db_path, materials_dir = isolated_env
    enable_primary_channels("reverb", "depop")

    # 1. Depop OAuth 2.0 PKCE authorize URL requires Client ID + Secret and uses Depop's official endpoint + '+' joined scopes
    with pytest.raises(MarketplaceAuthError, match="Client ID and Client Secret"):
        build_oauth_authorize_url("depop", "dep_cid", "", "https://tonevault.example.com/api/oauth/depop/callback")

    auth_url = build_oauth_authorize_url(
        "depop",
        "dep_cid",
        "dep_csec",
        "https://tonevault.example.com/api/oauth/depop/callback",
        use_sandbox=True,
    )
    assert auth_url.startswith("https://www.depop.com/settings/oauth/apps/?")
    assert "scope=products_read%2Bproducts_write%2Borders_read%2Borders_write%2Bshop_read" in auth_url
    assert "code_challenge_method=S256" in auth_url
    state_tok = urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)["state"][0]

    # 2. OAuth code exchange + shop verification
    def fake_depop_oauth(req, timeout=15.0, **kwargs):
        body = req.data.decode("utf-8") if req.data else ""
        if "partnerapi-staging.depop.com/api/v1/oauth2/access-token/" in req.full_url:
            assert "grant_type=authorization_code" in body
            assert "client_id=dep_cid" in body
            assert "client_secret=dep_csec" in body
            assert "code_verifier=" in body
            return MockHttpResponse(
                200,
                {
                    "access_token": "pat_depop_1",
                    "refresh_token": "prt_depop_1",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                },
            )
        if "partnerapi-staging.depop.com/api/v1/shop/" in req.full_url:
            assert req.headers.get("Authorization") == "Bearer pat_depop_1"
            assert req.headers.get("User-agent") == "ToneVault-Crosslist/2.0"
            return MockHttpResponse(200, {"id": 97082934, "username": "tonevault_gear", "country_code": "US"})
        raise AssertionError(f"Unexpected Depop OAuth URL: {req.full_url}")

    with patch("urllib.request.urlopen", side_effect=fake_depop_oauth):
        auth_status = exchange_oauth_code(state_tok, "depop-code-99", db_path=db_path)

    assert auth_status["authenticated"] is True
    assert auth_status["has_refresh_token"] is True
    assert "@tonevault_gear" in auth_status["account_label"]
    assert auth_status["store_url"] == "https://www.depop.com/tonevault_gear/"

    # 3. Proactive rotating refresh token renewal when inside 5-min lead window
    conn = get_connection(db_path)
    conn.execute("UPDATE marketplace_credentials SET token_expires_at = ? WHERE marketplace_id = 'depop'", (time.time() + 60,))
    conn.commit()

    def fake_depop_refresh(req, timeout=15.0, **kwargs):
        body = req.data.decode("utf-8") if req.data else ""
        assert "partnerapi-staging.depop.com/api/v1/oauth2/access-token/" in req.full_url
        assert "grant_type=refresh_token" in body
        assert "refresh_token=prt_depop_1" in body
        return MockHttpResponse(
            200,
            {"access_token": "pat_depop_2", "refresh_token": "prt_depop_2", "expires_in": 3600, "token_type": "Bearer"},
        )

    with patch("urllib.request.urlopen", side_effect=fake_depop_refresh):
        ref_res = refresh_expiring_oauth_tokens(db_path=db_path)
    assert ref_res["refreshed"] == ["depop"]
    cred_row = conn.execute("SELECT access_token, refresh_token FROM marketplace_credentials WHERE marketplace_id = 'depop'").fetchone()
    assert cred_row["access_token"] == "pat_depop_2"
    assert cred_row["refresh_token"] == "prt_depop_2"

    # 4. Live for-sale listings import (paginated via meta.cursor)
    def fake_depop_listings(req, timeout=15.0, **kwargs):
        assert req.headers.get("Authorization") == "Bearer pat_depop_2"
        if "cursor=page2" in req.full_url:
            return MockHttpResponse(
                200,
                {
                    "meta": {"has_more": False},
                    "data": [
                        {
                            "product_id": 7021252,
                            "slug": "sold-item-7021252",
                            "status": "STATUS_PURCHASED",
                            "quantity": 0,
                            "description": "Already Sold Pedal",
                            "price_amount": "150.00",
                        }
                    ],
                },
            )
        return MockHttpResponse(
            200,
            {
                "meta": {"has_more": True, "cursor": "page2"},
                "data": [
                    {
                        "product_id": 7021251,
                        "slug": "boss-ce-2-chorus-7021251",
                        "sku": "PDL-BOSS-CE2",
                        "status": "STATUS_ONSALE",
                        "quantity": 1,
                        "description": "Vintage Boss CE-2 Chorus Pedal\nWorks great, MIJ black label.",
                        "price_amount": "295.00",
                        "brand_name": "Boss",
                        "product_type": "effects_pedal",
                        "condition": "used_like_new",
                        "colour": ["blue"],
                    }
                ],
            },
        )

    with patch("urllib.request.urlopen", side_effect=fake_depop_listings):
        listings = fetch_my_for_sale_listings("depop", db_path=db_path)
    assert len(listings) == 1
    assert listings[0]["remote_id"] == "7021251"
    assert listings[0]["sku"] == "PDL-BOSS-CE2"
    assert listings[0]["condition"] == "Excellent"
    assert listings[0]["price"] == 295.0
    assert listings[0]["url"] == "https://www.depop.com/products/boss-ce-2-chorus-7021251/"

    # 5. Outbound live sync: quantity=0 calls POST mark-as-sold, quantity>0 & price calls PATCH
    sync_calls = []

    def fake_depop_write(req, timeout=15.0, **kwargs):
        sync_calls.append((req.get_method(), req.full_url, req.data.decode("utf-8") if req.data else ""))
        return MockHttpResponse(200, {})

    with patch("urllib.request.urlopen", side_effect=fake_depop_write):
        r_sold = push_live_quantity_to_marketplace("depop", "7021251", "PDL-BOSS-CE2", 0, db_path=db_path)
        r_qty = push_live_quantity_to_marketplace("depop", "7021251", "PDL-BOSS-CE2", 2, db_path=db_path)
        r_price = push_live_price_to_marketplace(
            "depop", "7021251", "PDL-BOSS-CE2", 1600.0, auto_offer_pct=10.0, db_path=db_path
        )

    assert r_sold["pushed"] is True
    assert r_qty["pushed"] is True
    assert r_price["pushed"] is True
    assert sync_calls[0][0] == "POST" and "/by-product-id/7021251/mark-as-sold/" in sync_calls[0][1]
    assert sync_calls[1][0] == "PATCH" and json.loads(sync_calls[1][2]) == {"quantity": 2}
    assert sync_calls[2][0] == "PATCH" and json.loads(sync_calls[2][2]) == {
        "price_amount": "1600.00",
        "auto_send_offer_price": "1440.00",
    }

    # 6. Live Depop order polling triggers local sale commit & inventory decrement
    conn.execute(
        "UPDATE item_marketplace_listings SET external_listing_id = '7021251' WHERE item_id = 'item-strymon-bigsky' AND marketplace_id = 'depop'"
    )
    conn.commit()

    def fake_depop_orders(req, timeout=15.0, **kwargs):
        if "/api/v1/orders/" in req.full_url:
            return MockHttpResponse(
                200,
                {
                    "meta": {"has_more": False},
                    "data": [
                        {
                            "purchase_id": "435017619960",
                            "status": "SHIPPING_PENDING",
                            "currency": "USD",
                            "buyer_address": {
                                "name": "Taylor Depop",
                                "address": "500 Music Row",
                                "city": "Nashville",
                                "state": "TN",
                                "postal_code": "37203",
                                "country_code": "US",
                            },
                            "line_items": [
                                {
                                    "purchase_item_id": 2490660,
                                    "sku": "PDL-STRY-BIGSKY-01",
                                    "product_id": 7021251,
                                    "sold_price": "380.00",
                                }
                            ],
                        }
                    ],
                },
            )
        return MockHttpResponse(200, {})

    with patch("urllib.request.urlopen", side_effect=fake_depop_orders):
        poll_res = poll_live_marketplace_orders(db_path=db_path, materials_dir=materials_dir)

    assert any(p.get("action") == "committed_live_sale" and p.get("item_sku") == "PDL-STRY-BIGSKY-01" for p in poll_res["processed"])
    assert poll_res["errors"] == []


def test_demo_items_titled_flagged_and_gated_from_live_pushes(isolated_env, enable_primary_channels) -> None:
    """Verify seeded demo items carry [TEST/DEMO] titles + is_demo=True and are strictly blocked from live marketplace pushes."""
    from app import build_dashboard_state, create_item_record
    from db import init_db
    from live_sync import push_live_price_to_marketplace, push_live_quantity_to_marketplace
    from marketplaces import sync_item_across_enabled_marketplaces

    db_path, _ = isolated_env
    enable_primary_channels("reverb", "ebay", "etsy", "depop")
    conn = get_connection(db_path)

    # 1. All 4 seeded items have [TEST/DEMO] in title and is_demo=1 in DB + is_demo=True in dashboard state
    rows = conn.execute("SELECT id, sku, title, is_demo FROM items").fetchall()
    assert len(rows) == 4
    for r in rows:
        assert "[TEST/DEMO]" in r["title"]
        assert r["is_demo"] == 1

    dash = build_dashboard_state(db_path=db_path)
    assert all(it["is_demo"] is True and "[TEST/DEMO]" in it["title"] for it in dash["items"])

    # 2. Legacy migration test: strip prefix & clear is_demo, re-run init_db() -> automatically re-tagged
    conn.execute("UPDATE items SET title = 'Legacy Demo Title', is_demo = 0 WHERE id = 'item-fender-strat-62'")
    conn.commit()
    init_db(db_path)
    migrated = conn.execute("SELECT title, is_demo FROM items WHERE id = 'item-fender-strat-62'").fetchone()
    assert migrated["is_demo"] == 1
    assert migrated["title"] == "[TEST/DEMO] Legacy Demo Title"

    # 3. Even with authenticated channels & real numeric external listing IDs, demo items make ZERO outbound HTTP calls
    now = time.time()
    for mp_id, tok, key, shop in (
        ("reverb", "rev_tok", "", "9001"),
        ("ebay", "eb_tok", "", ""),
        ("etsy", "et_tok", "k:s", "555"),
        ("depop", "dp_tok", "", "777"),
    ):
        conn.execute(
            """
            INSERT INTO marketplace_credentials (
                marketplace_id, auth_mode, access_token, api_key, shop_or_user_id, account_label, verified_at
            ) VALUES (?, 'token', ?, ?, ?, ?, ?)
            """,
            (mp_id, tok, key, shop, f"Seller {mp_id}", now),
        )
        _attach_remote_listing(conn, "item-fender-strat-62", mp_id, "99887766")

    def forbid_network(*args, **kwargs):
        raise AssertionError("Outbound live marketplace HTTP call must NEVER happen for is_demo items!")

    with patch("urllib.request.urlopen", side_effect=forbid_network):
        # Direct quantity pushes across all 4 live-write channels (checked by item_id, external_listing_id, and sku)
        for mp_id in ("reverb", "ebay", "etsy", "depop"):
            res_q = push_live_quantity_to_marketplace(
                mp_id, "99887766", "GTR-FEND-1998-SB", 0, item_id="item-fender-strat-62", db_path=db_path
            )
            assert res_q == {"pushed": False, "reason": "demo_item_blocked"}

            # Even without passing item_id, lookup by external_listing_id / SKU still blocks it
            res_q_no_id = push_live_quantity_to_marketplace(mp_id, "99887766", "GTR-FEND-1998-SB", 1, db_path=db_path)
            assert res_q_no_id == {"pushed": False, "reason": "demo_item_blocked"}

            res_p = push_live_price_to_marketplace(
                mp_id, "99887766", "GTR-FEND-1998-SB", 1500.0, item_id="item-fender-strat-62", db_path=db_path
            )
            assert res_p == {"pushed": False, "reason": "demo_item_blocked"}

        # Offers engine (both Reverb price drop and eBay Negotiation API send_offer) blocked from hitting network
        off_rev = dispatch_offer_or_price_drop(
            "item-fender-strat-62", "reverb", "reverb_price_drop", discount_pct=10.0, db_path=db_path
        )
        assert off_rev["remote_result"] == {"pushed": False, "reason": "demo_item_blocked"}

        off_eb = dispatch_offer_or_price_drop(
            "item-fender-strat-62", "ebay", "ebay_send_offer", discount_pct=10.0, db_path=db_path
        )
        assert off_eb["remote_result"] == {"pushed": False, "reason": "demo_item_blocked"}

        # Syncing inventory change across all enabled marketplaces also never calls network for demo item
        conn.execute("UPDATE items SET reserved_quantity = 1 WHERE id = 'item-fender-strat-62'")
        sync_results = sync_item_across_enabled_marketplaces("item-fender-strat-62", db_path=db_path)
        assert all(r["live_push"].get("pushed") is False for r in sync_results)

    # 4. Real user-created items default to is_demo=False and CAN push live updates normally
    real_item = create_item_record(
        {
            "sku": "GTR-REAL-001",
            "title": "2019 Gibson ES-335 Figured",
            "brand": "Gibson",
            "model": "ES-335",
            "category": "Electric Guitars",
            "condition": "Excellent",
            "base_price": 2950.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    assert bool(real_item.get("is_demo")) is False
    _attach_remote_listing(conn, real_item["id"], "reverb", "55443322")
    with patch("urllib.request.urlopen", return_value=MockHttpResponse(200, {"ok": True})):
        live_ok = push_live_quantity_to_marketplace(
            "reverb", "55443322", "GTR-REAL-001", 0, item_id=real_item["id"], db_path=db_path
        )
    assert live_ok["pushed"] is True


def test_live_publish_to_etsy_facebook_depop_with_reverb_photo_backfill_and_demo_gate(
    isolated_env, enable_primary_channels
) -> None:
    """Verify real POST publish to Etsy (draft + multipart photo upload + Reverb backfill), Facebook Catalog, Depop, duplicate prevention, and is_demo blocking."""
    from app import build_dashboard_state, create_item_record
    from live_sync import bulk_publish_items_to_marketplace, publish_item_to_marketplace

    db_path, _ = isolated_env
    enable_primary_channels("reverb", "etsy", "facebook", "depop")
    conn = get_connection(db_path)
    now = time.time()

    for mp_id, tok, key, shop in (
        ("reverb", "rev_tok", "", "3876253"),
        ("etsy", "et_tok", "myks:mysec", "69605296"),
        ("facebook", "fb_tok", "", "1104382315959903"),
        ("depop", "dp_tok", "", "97082934"),
    ):
        conn.execute(
            """
            INSERT INTO marketplace_credentials (
                marketplace_id, auth_mode, access_token, api_key, shop_or_user_id, account_label, verified_at
            ) VALUES (?, 'token', ?, ?, ?, ?, ?)
            """,
            (mp_id, tok, key, shop, f"Seller {mp_id}", now),
        )

    # 1. Demo item is strictly blocked from publishing (ZERO HTTP calls)
    with patch("urllib.request.urlopen", side_effect=AssertionError("Must never hit network for demo item!")):
        with pytest.raises(PermissionError, match="is_demo=True"):
            publish_item_to_marketplace("item-fender-strat-62", "etsy", db_path=db_path)

    # 2. Create real item linked to Reverb (with empty image_urls_json -> tests automatic Reverb photo backfill!)
    real = create_item_record(
        {
            "sku": "REV-76111042",
            "title": "Yamaha CS2X Control Synthesizer 1999 - Silver",
            "description": "Classic 1999 Yamaha CS2X synth in great condition.",
            "brand": "Yamaha",
            "model": "CS2X",
            "category": "Synths & Keyboards",
            "condition": "Very Good",
            "year": "1999",
            "base_price": 425.00,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    _attach_remote_listing(
        conn,
        real["id"],
        "reverb",
        "76111042",
        listing_url="https://reverb.com/item/76111042-yamaha-cs2x",
    )

    class MockBytesResponse:
        def __init__(self, status: int, data: bytes, ctype: str = "application/json"):
            self.status = status
            self._data = data
            self.headers = {"Content-Type": ctype}

        def read(self, n: int = -1) -> bytes:
            return self._data if n < 0 else self._data[:n]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    calls = []

    def fake_publish_http(req, timeout=15.0, **kwargs):
        url = req.full_url
        method = req.get_method()
        calls.append((method, url))
        if "api.reverb.com/api/listings/76111042" in url:
            return MockHttpResponse(
                200,
                {
                    "id": 76111042,
                    "photos": [
                        {"_links": {"full": {"href": "https://rvb-img.reverb.com/cs2x-front.jpg"}}},
                        {"_links": {"full": {"href": "https://rvb-img.reverb.com/cs2x-back.jpg"}}},
                    ],
                },
            )
        if "rvb-img.reverb.com/" in url:
            return MockBytesResponse(200, b"\xff\xd8\xff\xe0FAKEJPEG", "image/jpeg")
        if "openapi.etsy.com/v3/application/seller-taxonomy/nodes" in url:
            return MockHttpResponse(
                200,
                {"results": [{"id": 1162, "name": "Musical Instruments", "children": [{"id": 2201, "name": "Synthesizers"}]}]},
            )
        if "shipping-profiles" in url and method == "GET":
            return MockHttpResponse(200, {"results": []})
        if "shipping-profiles" in url and method == "POST":
            sp_body = req.data.decode("utf-8")
            assert "origin_country_iso=US" in sp_body
            assert "destination_country_iso=US" in sp_body
            return MockHttpResponse(200, {"shipping_profile_id": 55501})
        if "readiness-state-definitions" in url and method == "GET":
            return MockHttpResponse(200, {"results": []})
        if "readiness-state-definitions" in url and method == "POST":
            rs_body = req.data.decode("utf-8")
            assert "readiness_state=ready_to_ship" in rs_body
            return MockHttpResponse(200, {"readiness_state_id": 88801})
        if "policies/return" in url and method == "GET":
            return MockHttpResponse(200, {"results": []})
        if "policies/return" in url and method == "POST":
            return MockHttpResponse(200, {"return_policy_id": 44401})
        if url.endswith("/shops/69605296/listings") and method == "POST":
            body = req.data.decode("utf-8")
            assert "taxonomy_id=2201" in body
            assert "shipping_profile_id=55501" in body
            assert "readiness_state_id=88801" in body
            assert "return_policy_id=44401" in body
            assert "when_made=1990s" in body
            assert "price=425.00" in body
            return MockHttpResponse(201, {"listing_id": 1888999000, "state": "draft"})
        if "/listings/1888999000/images" in url and method == "POST":
            assert b"FAKEJPEG" in req.data
            return MockHttpResponse(201, {"listing_image_id": 999111})
        if "graph.facebook.com/v20.0/1104382315959903/products" in url and method == "POST":
            body = req.data.decode("utf-8")
            assert "retailer_id=REV-76111042" in body
            assert "price=42500" in body
            assert "currency=USD" in body
            assert "cs2x-front.jpg" in body
            return MockHttpResponse(200, {"id": "990011223344"})
        if "partnerapi.depop.com/api/v1/products/" in url and method == "POST":
            payload = json.loads(req.data.decode("utf-8"))
            assert payload["price_amount"] == "425.00"
            assert len(payload["pictures"]) == 2
            return MockHttpResponse(201, {"product_id": 7711223, "slug": "yamaha-cs2x-7711223"})
        raise AssertionError(f"Unexpected publish HTTP call: {method} {url}")

    with patch("urllib.request.urlopen", side_effect=fake_publish_http):
        # Publish Etsy draft (backfills Reverb photos, uploads 2 photos via multipart, stays draft!)
        et_res = publish_item_to_marketplace(real["id"], "etsy", activate=False, db_path=db_path)
        assert et_res["published"] is True
        assert et_res["status"] == "draft"
        assert et_res["external_listing_id"] == "1888999000"
        assert et_res["uploaded_photos"] == 2

        # Second publish to Etsy does NOT duplicate
        et_dup = publish_item_to_marketplace(real["id"], "etsy", activate=False, db_path=db_path)
        assert et_dup["published"] is False
        assert et_dup["already_live"] is True

        # Publish to Facebook Catalog & Depop using the cached Reverb photo URLs
        fb_res = publish_item_to_marketplace(real["id"], "facebook", db_path=db_path)
        assert fb_res["published"] is True
        assert fb_res["external_listing_id"] == "990011223344"
        assert fb_res["status"] == "active"

        bulk_res = bulk_publish_items_to_marketplace(
            ["item-fender-strat-62", real["id"]], "depop", db_path=db_path
        )
        assert bulk_res["published_count"] == 1
        assert bulk_res["error_count"] == 1  # Demo item rejected!

    dash = build_dashboard_state(db_path=db_path)
    it_state = next(i for i in dash["items"] if i["id"] == real["id"])
    assert len(it_state["image_urls"]) == 2
    by_mp = {c["marketplace_id"]: c for c in it_state["channels"]}
    assert by_mp["etsy"]["is_live_remote"] is True and by_mp["etsy"]["status"] == "draft"
    assert by_mp["facebook"]["is_live_remote"] is True and by_mp["facebook"]["external_listing_id"] == "990011223344"
    assert by_mp["facebook"]["listing_url"] == "https://business.facebook.com/commerce/catalogs/1104382315959903/products/"
    assert by_mp["depop"]["is_live_remote"] is True and by_mp["depop"]["external_listing_id"] == "7711223"


def test_app_settings_persistence_existing_items_and_etsy_profile_sync(isolated_env) -> None:
    from app import create_item_record
    from db import get_app_settings, get_connection, update_app_settings
    from live_sync import sync_etsy_shipping_and_policies
    from marketplace_auth import save_and_verify_credentials

    db_path, _ = isolated_env

    # Validation checks
    with pytest.raises(ValueError, match="5-digit US postal code"):
        update_app_settings({"origin_zip": "abc"}, db_path=db_path)
    with pytest.raises(ValueError, match="Return deadline"):
        update_app_settings({"accepts_returns": True, "return_deadline_days": 10}, db_path=db_path)

    # Save 11218 + custom shipping & policy terms and apply to existing items
    saved = update_app_settings(
        {
            "origin_zip": "11218",
            "seller_name": "Brooklyn ToneVault",
            "seller_email": "alex@tonevault.local",
            "default_shipping_profile_title": "Brooklyn Gear Shipping",
            "default_shipping_primary_cost": 18.50,
            "default_shipping_secondary_cost": 6.00,
            "min_processing_days": 1,
            "max_processing_days": 2,
            "min_delivery_days": 2,
            "max_delivery_days": 5,
            "accepts_returns": True,
            "accepts_exchanges": True,
            "return_deadline_days": 30,
        },
        apply_to_existing_items=True,
        db_path=db_path,
    )
    assert saved["origin_zip"] == "11218"
    assert saved["updated_existing_items"] >= 4
    assert get_app_settings(db_path=db_path)["default_shipping_primary_cost"] == 18.50

    conn = get_connection(db_path)
    zips = {r["origin_zip"] for r in conn.execute("SELECT origin_zip FROM items").fetchall()}
    assert zips == {"11218"}

    # Newly created item inherits 11218 automatically when origin_zip omitted
    new_item = create_item_record({"title": "Boss CE-2W Chorus", "base_price": 175.0}, db_path=db_path)
    assert new_item["origin_zip"] == "11218"
    assert new_item["seller_name"] == "Brooklyn ToneVault"

    # Sync settings to live Etsy shop profiles via PUT endpoints
    toggle_marketplace("etsy", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    with patch("urllib.request.urlopen", return_value=MockHttpResponse(200, {"shop_id": 69605296, "shop_name": "ToneVault"})):
        save_and_verify_credentials(
            "etsy",
            {"access_token": "et-tok", "api_key": "etkey:etsec", "shop_or_user_id": "69605296"},
            db_path=db_path,
        )

    put_bodies = {}

    def fake_etsy_sync(req, timeout=15.0, **kwargs):
        url = req.full_url
        method = req.get_method()
        if url.endswith("/shipping-profiles") and method == "GET":
            return MockHttpResponse(200, {"results": [{"shipping_profile_id": 323402407570}]})
        if url.endswith("/readiness-state-definitions") and method == "GET":
            return MockHttpResponse(200, {"results": [{"readiness_state_id": 1541259977094}]})
        if url.endswith("/policies/return") and method == "GET":
            return MockHttpResponse(200, {"results": [{"return_policy_id": 1541259978448}]})
        if "/shipping-profiles/323402407570" in url and "/destinations/" not in url and method == "PUT":
            put_bodies["sp"] = req.data.decode("utf-8")
            return MockHttpResponse(
                200,
                {
                    "shipping_profile_id": 323402407570,
                    "shipping_profile_destinations": [{"shipping_profile_destination_id": 66249573692}],
                },
            )
        if "/destinations/66249573692" in url and method == "PUT":
            put_bodies["dest"] = req.data.decode("utf-8")
            return MockHttpResponse(200, {"shipping_profile_destination_id": 66249573692})
        if "/readiness-state-definitions/1541259977094" in url and method == "PUT":
            put_bodies["rs"] = req.data.decode("utf-8")
            return MockHttpResponse(200, {"readiness_state_id": 1541259977094})
        if "/policies/return/1541259978448" in url and method == "PUT":
            put_bodies["rp"] = req.data.decode("utf-8")
            return MockHttpResponse(200, {"return_policy_id": 1541259978448})
        raise AssertionError(f"Unexpected Etsy sync HTTP call: {method} {url}")

    with patch("urllib.request.urlopen", side_effect=fake_etsy_sync):
        res = sync_etsy_shipping_and_policies(db_path=db_path)

    assert res["synced"] is True
    assert "origin_postal_code=11218" in put_bodies["sp"]
    assert "primary_cost=18.50" in put_bodies["dest"]
    assert "secondary_cost=6.00" in put_bodies["dest"]
    assert "max_delivery_days=5" in put_bodies["dest"]
    assert "max_processing_time=2" in put_bodies["rs"]
    assert "return_deadline=30" in put_bodies["rp"]
    assert "accepts_exchanges=true" in put_bodies["rp"]


def test_etsy_calculated_shipping_profile_selection_preservation_and_reassignment(isolated_env) -> None:
    import io
    import urllib.error

    from app import create_item_record
    from db import get_connection, update_app_settings
    from live_sync import list_etsy_shipping_profiles, sync_etsy_shipping_and_policies
    from marketplace_auth import save_and_verify_credentials

    db_path, _ = isolated_env
    toggle_marketplace("etsy", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    with patch("urllib.request.urlopen", return_value=MockHttpResponse(200, {"shop_id": 69605296, "shop_name": "ToneVault"})):
        save_and_verify_credentials(
            "etsy",
            {"access_token": "et-tok", "api_key": "etkey:etsec", "shop_or_user_id": "69605296"},
            db_path=db_path,
        )

    # Create one real item with a real Etsy draft ID, and link a demo item to verify demo items are never patched
    real = create_item_record(
        {"title": "Yamaha CS2X Synth", "base_price": 425.0, "weight_lbs": 14.5, "length_in": 40.0, "width_in": 15.0, "height_in": 6.0},
        db_path=db_path,
    )
    conn = get_connection(db_path)
    _attach_remote_listing(conn, real["id"], "etsy", "4637463749", status="draft")
    _attach_remote_listing(conn, "item-fender-strat-62", "etsy", "9999999999", status="draft")

    two_profiles = {
        "results": [
            {
                "shipping_profile_id": 111001,
                "title": "ToneVault Standard US Shipping",
                "profile_type": "manual",
                "origin_postal_code": "11218",
                "origin_country_iso": "US",
                "is_deleted": False,
                "shipping_profile_destinations": [{"primary_cost": {"amount": 2500, "divisor": 100}}],
            },
            {
                "shipping_profile_id": 222002,
                "title": "USPS + FedEx Calculated (11218)",
                "profile_type": "calculated",
                "origin_postal_code": "11218",
                "origin_country_iso": "US",
                "is_deleted": False,
                "shipping_profile_destinations": [],
            },
        ]
    }

    patched_listings = {}

    def fake_calc_http(req, timeout=15.0, **kwargs):
        url = req.full_url
        method = req.get_method()
        if url.endswith("/shipping-profiles") and method == "GET":
            return MockHttpResponse(200, two_profiles)
        if "/shipping-profiles/" in url and method == "PUT":
            raise AssertionError("Calculated shipping profile must NEVER be overwritten with PUT!")
        if url.endswith("/readiness-state-definitions") and method == "GET":
            return MockHttpResponse(
                200,
                {
                    "results": [
                        {
                            "readiness_state_id": 88801,
                            "readiness_state": "ready_to_ship",
                            "min_processing_days": 1,
                            "max_processing_days": 3,
                        }
                    ]
                },
            )
        if "/readiness-state-definitions/88801" in url and method == "PUT":
            raise urllib.error.HTTPError(
                url,
                409,
                "Conflict",
                {},
                io.BytesIO(b'{"error":"There is an existing readiness state definition with the same values"}'),
            )
        if url.endswith("/policies/return") and method == "GET":
            return MockHttpResponse(200, {"results": [{"return_policy_id": 44401}]})
        if "/policies/return/44401" in url and method == "PUT":
            return MockHttpResponse(200, {"return_policy_id": 44401})
        if "/listings/" in url and method == "PATCH":
            lid = url.rsplit("/", 1)[-1]
            patched_listings[lid] = json.loads(req.data.decode("utf-8"))
            return MockHttpResponse(200, {"listing_id": int(lid)})
        raise AssertionError(f"Unexpected HTTP call: {method} {url}")

    with patch("urllib.request.urlopen", side_effect=fake_calc_http):
        listed = list_etsy_shipping_profiles(db_path=db_path)
        assert len(listed) == 2
        assert listed[1]["is_calculated"] is True and listed[1]["shipping_profile_id"] == "222002"

        # Auto mode (etsy_shipping_profile_id='') prefers Calculated profile 222002, preserves it, and reassigns only the real draft!
        update_app_settings({"origin_zip": "11218", "etsy_shipping_profile_id": ""}, db_path=db_path)
        res = sync_etsy_shipping_and_policies(db_path=db_path, apply_to_etsy_listings=True)

    assert res["synced"] is True
    assert res["shipping_profile_id"] == "222002"
    assert res["shipping_profile_type"] == "calculated"
    assert res["reassigned_listings_count"] == 1
    assert "4637463749" in patched_listings
    assert "9999999999" not in patched_listings  # Demo item strictly excluded!
    assert patched_listings["4637463749"]["shipping_profile_id"] == 222002
    assert patched_listings["4637463749"]["item_weight"] == 16.5  # 14.5 + 2.0 lbs boxed
    assert patched_listings["4637463749"]["item_length"] == 44  # round(40 * 1.10)
    assert patched_listings["4637463749"]["item_width"] == 17  # round(15 * 1.10 = 16.5 -> 17)
    assert patched_listings["4637463749"]["item_height"] == 7  # round(6 * 1.10 = 6.6 -> 7)


def test_fuzzy_category_matcher_all_channels_and_etsy_live_tree() -> None:
    """Verify fuzzy category matching across Meta/Facebook, Etsy live tree (blocking cross-domain traps), eBay, and export channels."""
    from category_matcher import match_channel_category

    # Facebook: Meta FPC + Google Product Category
    fb_pedal = match_channel_category(
        "facebook", "Effects Pedals", title="Joyo R-11 Baatsin Overdrive", brand="Joyo", model="R-11"
    )
    assert fb_pedal["category_name"] == "Musical Instruments > Pro Audio Equipment"
    assert fb_pedal["category_id"] == "133"
    assert "Musical Instrument" in fb_pedal["google_category_name"]
    assert fb_pedal["confidence"] >= 80

    fb_synth = match_channel_category(
        "facebook", "Synths & Keyboards", title="Yamaha CS2X Control Synthesizer", brand="Yamaha", model="CS2X"
    )
    assert fb_synth["category_name"] == "Musical Instruments > Pianos & Keyboard Instruments"
    assert "Synthesizers" in fb_synth["google_category_name"]

    fb_fuzzy = match_channel_category("facebook", "Overdrive Stompbox Pedal")
    assert fb_fuzzy["category_name"] == "Musical Instruments > Pro Audio Equipment"

    fb_gtr = match_channel_category("facebook", "Electric Guitars", title="1962 Stratocaster")
    assert fb_gtr["category_name"] == "Musical Instruments > Guitars & Basses"
    assert fb_gtr["google_category_name"].endswith("> Guitars")

    # Etsy live taxonomy tree with cross-domain traps (Bike Pedals / Hearing Amplifiers must NEVER win!)
    live_etsy_nodes = [
        {"id": 9001, "path": "Sporting Goods > Cycling > Bike Pedals"},
        {"id": 9002, "path": "Health & Personal Care > Hearing Amplifiers"},
        {"id": 1162, "path": "Books, Movies & Music > Music > Musical Instruments"},
        {"id": 1164, "path": "Books, Movies & Music > Music > Musical Instruments > Guitars"},
        {"id": 1165, "path": "Books, Movies & Music > Music > Musical Instruments > Synthesizers & Keyboards"},
        {"id": 1167, "path": "Books, Movies & Music > Music > Musical Instruments > Amplifiers & Effects"},
        {"id": 1168, "path": "Books, Movies & Music > Music > Musical Instruments > Sound & Audio Equipment"},
    ]
    et_pedal = match_channel_category("etsy", "Effects Pedals", title="DigiTech RP-20 Valve", live_nodes=live_etsy_nodes)
    assert et_pedal["category_id"] == "1167"
    assert "Amplifiers & Effects" in et_pedal["category_name"]
    assert et_pedal["method"] == "etsy_live_taxonomy_fuzzy"

    et_amp = match_channel_category("etsy", "Amplifiers", title="Fender Princeton Reverb", live_nodes=live_etsy_nodes)
    assert et_amp["category_id"] == "1167"

    et_synth = match_channel_category("etsy", "Synths & Keyboards", title="Yamaha CS2X", live_nodes=live_etsy_nodes)
    assert et_synth["category_id"] == "1165"

    # eBay & CSV export channels (all verified EBAY_US leaf categories)
    assert match_channel_category("ebay", "Effects Pedals")["category_id"] == "22669"
    assert match_channel_category("ebay", "Effects Pedals", title="Joyo R-11 Baatsin Overdrive")["category_id"] == "41416"
    assert match_channel_category("ebay", "Effects Pedals", title="DigiTech RP-20 Valve")["category_id"] == "41419"
    assert match_channel_category("ebay", "Pro Audio / Studio", title="Alesis Midiverb")["category_id"] == "23791"
    assert match_channel_category("ebay", "DJ Equipment", title="Gemini BPM 500")["category_id"] == "19699"
    from category_matcher import CHANNEL_TAXONOMIES, SWEETWATER_GX_CATEGORIES
    assert len(SWEETWATER_GX_CATEGORIES) == 13
    assert len(CHANNEL_TAXONOMIES["sweetwater"]) == sum(len(v) for v in SWEETWATER_GX_CATEGORIES.values())
    sw_generic = match_channel_category("sweetwater", "Effects Pedals")
    assert sw_generic["top_category"] == "effects-and-pedals"
    assert sw_generic["sub_category"] == "other-effects"
    sw_od = match_channel_category("sweetwater", "Effects Pedals", title="Joyo R-11 Baatsin Overdrive")
    assert (sw_od["top_category"], sw_od["sub_category"]) == ("effects-and-pedals", "distortion-overdrive-boost-and-fuzz-pedals")
    sw_mfx = match_channel_category("sweetwater", "Effects Pedals", title="DigiTech RP-20 Valve")
    assert (sw_mfx["top_category"], sw_mfx["sub_category"]) == ("effects-and-pedals", "multi-effects-pedals")
    sw_rack = match_channel_category("sweetwater", "Pro Audio / Studio", title="Alesis MidiVerb 4")
    assert (sw_rack["top_category"], sw_rack["sub_category"]) == ("studio-recording-gear", "signal-processors")
    sw_if = match_channel_category("sweetwater", "Pro Audio / Studio", title="Midiman Portman 4x4 Audio/MIDI Interface")
    assert (sw_if["top_category"], sw_if["sub_category"]) == ("studio-recording-gear", "audio-interfaces")
    sw_dj = match_channel_category("sweetwater", "DJ Equipment", title="Gemini BPM 500")
    assert (sw_dj["top_category"], sw_dj["sub_category"]) == ("dj-electronic", "dj-mixers")
    sw_amp = match_channel_category("sweetwater", "Amplifiers", title="Fender Princeton Reverb")
    assert (sw_amp["top_category"], sw_amp["sub_category"]) == ("amplifiers", "guitar-combo-amps")
    assert "effects pedals" in match_channel_category("mercari", "Effects Pedals")["category_name"].lower()
    assert match_channel_category("offerup", "Electric Guitars")["category_name"] == "Musical instruments"


def test_facebook_publish_and_live_sync_persist_categories_and_block_demo(isolated_env) -> None:
    """Verify Facebook publish + live update send fb_product_category/category/product_type and block demo items."""
    import urllib.parse

    from app import create_item_record
    from live_sync import publish_item_to_marketplace, push_live_attributes_to_marketplace, sync_item_live_channels
    from marketplaces import toggle_marketplace, update_item_attributes

    db_path, _ = isolated_env
    toggle_marketplace("facebook", enabled=True, accepted_fee_disclosure=True, db_path=db_path)

    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, shop_or_user_id, account_label, verified_at
        ) VALUES ('facebook', 'token', 'fb-tok-123', '9876543210', 'ToneVault Catalog', ?)
        """,
        (time.time(),),
    )
    real = create_item_record(
        {
            "sku": "REV-JOYO-11",
            "title": "Joyo R-Series R-11 Baatsin 2020 - Green",
            "brand": "Joyo",
            "model": "R-11 Baatsin",
            "category": "Effects Pedals",
            "condition": "Excellent",
            "base_price": 49.0,
            "total_quantity": 1,
            "image_urls": ["https://images.reverb.com/example-joyo.jpg"],
        },
        db_path=db_path,
    )
    conn.commit()

    captured_calls = []

    def fake_fb_http(req, timeout=15.0, **kwargs):
        url = req.full_url
        body = urllib.parse.parse_qs(req.data.decode("utf-8")) if req.data else {}
        captured_calls.append((req.get_method(), url, {k: v[0] for k, v in body.items()}))
        if url.endswith("/9876543210/products"):
            return MockHttpResponse(200, {"id": "40716160378029400"})
        if url.endswith("/40716160378029400"):
            return MockHttpResponse(200, {"success": True})
        raise AssertionError(f"Unexpected HTTP call: {url}")

    with patch("urllib.request.urlopen", side_effect=fake_fb_http):
        pub = publish_item_to_marketplace(real["id"], "facebook", db_path=db_path)
        assert pub["published"] is True
        assert pub["matched_category"]["category_name"] == "Musical Instruments > Pro Audio Equipment"

        # Verify POST /{catalog_id}/products included fb_product_category, category, and product_type
        _, pub_url, pub_fields = captured_calls[0]
        assert pub_url.endswith("/9876543210/products")
        assert pub_fields["fb_product_category"] == "Musical Instruments > Pro Audio Equipment"
        assert "Musical Instrument" in pub_fields["category"]
        assert pub_fields["product_type"] == "Effects Pedals"

        # Verify persisted in item_marketplace_listings
        lst_row = conn.execute(
            "SELECT matched_category_id, matched_category_name, matched_category_confidence FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'facebook'",
            (real["id"],),
        ).fetchone()
        assert lst_row["matched_category_id"] == "133"
        assert lst_row["matched_category_name"] == "Musical Instruments > Pro Audio Equipment"
        assert int(lst_row["matched_category_confidence"]) >= 80

        # Change category to Synths & Keyboards and sync live to Facebook -> updates existing ProductItem!
        update_item_attributes(real["id"], {"category": "Synths & Keyboards", "title": "Yamaha CS2X Synth"}, db_path=db_path)
        sync_res = sync_item_live_channels(real["id"], db_path=db_path)
        assert sync_res["synced_count"] == 1
        assert sync_res["error_count"] == 0
        assert sync_res["synced"][0]["matched_category"]["category_name"] == "Musical Instruments > Pianos & Keyboard Instruments"

        _, upd_url, upd_fields = captured_calls[1]
        assert upd_url.endswith("/40716160378029400")
        assert upd_fields["fb_product_category"] == "Musical Instruments > Pianos & Keyboard Instruments"
        assert "Synthesizers" in upd_fields["category"]
        assert upd_fields["product_type"] == "Synths & Keyboards"

        # Demo item MUST be blocked from live attribute/category sync
        blocked = push_live_attributes_to_marketplace("item-fender-strat-62", "facebook", db_path=db_path)
        assert blocked["pushed"] is False
        assert blocked["reason"] == "demo_item_blocked"
        assert len(captured_calls) == 2


def test_activate_etsy_draft_single_bulk_and_demo_gate(isolated_env) -> None:
    """Verify single and bulk Etsy draft activation PATCHes state=active, updates live URL, skips non-drafts, and blocks demo items."""
    from app import create_item_record
    from live_sync import activate_etsy_draft, bulk_activate_etsy_drafts
    from marketplaces import toggle_marketplace

    db_path, _ = isolated_env
    toggle_marketplace("etsy", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, api_key, shop_or_user_id, account_label, verified_at
        ) VALUES ('etsy', 'oauth', 'etsy-tok', 'etsy-key:sec', '555123', 'ToneVault Vintage', ?)
        """,
        (time.time(),),
    )

    it1 = create_item_record(
        {
            "sku": "REV-CS2X-99",
            "title": "Yamaha CS2X Control Synthesizer 1999",
            "brand": "Yamaha",
            "model": "CS2X",
            "category": "Synths & Keyboards",
            "condition": "Very Good",
            "year": "1999",
            "base_price": 420.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    it2 = create_item_record(
        {
            "sku": "REV-ZOOM-93",
            "title": "Zoom 9002Pro 1993",
            "brand": "Zoom",
            "model": "9002Pro",
            "category": "Effects Pedals",
            "condition": "Good",
            "year": "1993",
            "base_price": 185.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    it_nodraft = create_item_record(
        {
            "sku": "REV-JOYO-20",
            "title": "Joyo R-11 Baatsin 2020",
            "brand": "Joyo",
            "model": "R-11",
            "category": "Effects Pedals",
            "condition": "Excellent",
            "year": "2020",
            "base_price": 49.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    # Attach real remote Etsy drafts to it1 and it2, plus a fake draft on demo item
    _attach_remote_listing(
        conn,
        it1["id"],
        "etsy",
        "4637463749",
        status="draft",
        listing_url="https://www.etsy.com/your/shops/me/tools/listings/4637463749",
    )
    _attach_remote_listing(
        conn,
        it2["id"],
        "etsy",
        "4637462312",
        status="draft",
        listing_url="https://www.etsy.com/your/shops/me/tools/listings/4637462312",
    )
    _attach_remote_listing(conn, "item-fender-strat-62", "etsy", "999888777", status="draft")

    patched = []

    def fake_etsy_patch(req, timeout=15.0, **kwargs):
        lid = req.full_url.rsplit("/", 1)[-1]
        payload = json.loads(req.data.decode("utf-8"))
        patched.append((req.get_method(), lid, payload))
        return MockHttpResponse(200, {"listing_id": int(lid), "state": "active", "url": f"https://www.etsy.com/listing/{lid}/vintage-gear"})

    with patch("urllib.request.urlopen", side_effect=fake_etsy_patch):
        # 1. Single activation on it1
        r1 = activate_etsy_draft(it1["id"], db_path=db_path)
        assert r1["activated"] is True
        assert r1["status"] == "active"
        assert r1["listing_url"] == "https://www.etsy.com/listing/4637463749/vintage-gear"
        assert patched == [("PATCH", "4637463749", {"state": "active"})]

        # Re-activating already-active it1 is a safe no-op
        r1_again = activate_etsy_draft(it1["id"], db_path=db_path)
        assert r1_again["activated"] is False
        assert r1_again["already_active"] is True
        assert len(patched) == 1

        # 2. Demo item strictly blocked
        with pytest.raises(PermissionError):
            activate_etsy_draft("item-fender-strat-62", db_path=db_path)
        assert len(patched) == 1

        # 3. Bulk activation: activates it2, skips already-active it1 and no-draft it_nodraft, blocks demo item
        bulk = bulk_activate_etsy_drafts(
            [it1["id"], it2["id"], it_nodraft["id"], "item-fender-strat-62"],
            db_path=db_path,
        )
        assert bulk["activated_count"] == 1
        assert bulk["skipped_count"] == 2
        assert bulk["error_count"] == 1
        assert patched[-1] == ("PATCH", "4637462312", {"state": "active"})
        assert "999888777" not in [p[1] for p in patched]

    lst2 = conn.execute(
        "SELECT status, listing_url FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'etsy'",
        (it2["id"],),
    ).fetchone()
    assert lst2["status"] == "active"
    assert lst2["listing_url"] == "https://www.etsy.com/listing/4637462312/vintage-gear"


def test_compute_boxed_dimensions_and_dashboard_exposure(isolated_env) -> None:
    """Verify boxed shipping formula (+10% each dimension rounded up to nearest inch, +2 lbs weight) and state exposure."""
    from app import build_dashboard_state, create_item_record
    from shipping_optimizer import compute_boxed_dimensions

    # Ceiling rounding checks: 5*1.1=5.5->6, 4*1.1=4.4->5, 2*1.1=2.2->3, weight 1.5+2=3.5
    pedal_box = compute_boxed_dimensions(1.5, 5.0, 4.0, 2.0)
    assert pedal_box == {"weight_lbs": 3.5, "length_in": 6, "width_in": 5, "height_in": 3}

    # Exact-integer & larger item checks (including 290*1.1=319 exact with no float overshoot):
    # 15*1.1=16.5->17, 10*1.1=11.0->11, 6*1.1=6.6->7, weight 8.25+2=10.25
    rack_box = compute_boxed_dimensions(8.25, 15.0, 10.0, 6.0)
    assert rack_box == {"weight_lbs": 10.25, "length_in": 17, "width_in": 11, "height_in": 7}
    assert compute_boxed_dimensions(5.0, 290.0, 40.0, 1.0) == {
        "weight_lbs": 7.0,
        "length_in": 319,
        "width_in": 44,
        "height_in": 2,
    }

    db_path, _ = isolated_env
    created = create_item_record(
        {
            "sku": "BOX-TEST-01",
            "title": "Compact Overdrive Pedal",
            "brand": "Joyo",
            "model": "R-11",
            "category": "Effects Pedals",
            "condition": "Excellent",
            "base_price": 49.0,
            "total_quantity": 1,
            "weight_lbs": 1.5,
            "length_in": 5.0,
            "width_in": 4.0,
            "height_in": 2.0,
        },
        db_path=db_path,
    )
    state = build_dashboard_state(db_path=db_path)
    it = next(i for i in state["items"] if i["id"] == created["id"])
    assert it["boxed_dimensions"] == {"weight_lbs": 3.5, "length_in": 6, "width_in": 5, "height_in": 3}


def test_ebay_publish_retries_transient_500_25001_and_recognizes_reverb_sku_as_live(isolated_env) -> None:
    """Verify eBay PUT retries transient HTTP 500 errorId 25001, sends boxed dimensions, and treats REV-* SKUs as live on eBay."""
    import io
    import urllib.error

    from app import build_dashboard_state, create_item_record
    from live_sync import _is_synthetic_local_id, publish_item_to_marketplace, sync_item_live_channels
    from marketplaces import toggle_marketplace

    # Generated 10-hex placeholders are synthetic, while Reverb-imported SKUs on eBay are real remote IDs
    assert _is_synthetic_local_id("EBA-1E82A69515", marketplace_id="ebay") is True
    assert _is_synthetic_local_id("REV-105274144", marketplace_id="ebay") is False
    assert _is_synthetic_local_id("REV-1234567890", marketplace_id="ebay") is False
    assert _is_synthetic_local_id("REV-A1B2C3D4E5", marketplace_id="reverb") is True

    db_path, _ = isolated_env
    toggle_marketplace("ebay", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, account_label, verified_at
        ) VALUES ('ebay', 'token', 'ebay-tok', 'eBaySeller', ?)
        """,
        (time.time(),),
    )

    real = create_item_record(
        {
            "sku": "REV-105274144",
            "title": "Joyo R-Series R-11 Baatsin 2020 - Green",
            "brand": "Joyo",
            "model": "R-11 Baatsin",
            "category": "Effects Pedals",
            "condition": "Excellent",
            "base_price": 25.0,
            "total_quantity": 1,
            "weight_lbs": 1.25,
            "length_in": 5.0,
            "width_in": 3.0,
            "height_in": 2.0,
            "image_urls": ["https://images.reverb.com/joyo.jpg"],
        },
        db_path=db_path,
    )
    conn.commit()

    attempts = []

    def fake_ebay_flaky(req, timeout=15.0, **kwargs):
        body = json.loads(req.data.decode("utf-8")) if req.data else {}
        attempts.append((req.get_method(), req.full_url, body))
        if len(attempts) <= 2:
            raise urllib.error.HTTPError(
                req.full_url,
                500,
                "Internal Server Error",
                {},
                io.BytesIO(
                    b'{"errors":[{"errorId":25001,"domain":"API_INVENTORY","subdomain":"Selling","category":"Request","message":"A system error has occurred. Core Inventory Service internal error"}]}'
                ),
            )
        return MockHttpResponse(204, {})

    with patch("urllib.request.urlopen", side_effect=fake_ebay_flaky), patch("live_sync.time.sleep"):
        pub = publish_item_to_marketplace(real["id"], "ebay", db_path=db_path)

    assert pub["published"] is True
    assert pub["external_listing_id"] == "REV-105274144"
    assert len(attempts) == 3  # 2 transient 500/25001 failures + 1 successful retry
    sent_pkg = attempts[-1][2]["packageWeightAndSize"]
    assert sent_pkg["packageType"] == "PACKAGE_THICK_ENVELOPE"
    assert sent_pkg["weight"] == {"value": 3.25, "unit": "POUND"}
    assert sent_pkg["dimensions"] == {"length": 6, "width": 4, "height": 3, "unit": "INCH"}
    sent_prod = attempts[-1][2]["product"]
    assert sent_prod["brand"] == "Joyo"
    assert sent_prod["mpn"] == "R-11 Baatsin"
    sent_aspects = sent_prod["aspects"]
    assert sent_aspects["Brand"] == ["Joyo"]
    assert sent_aspects["MPN"] == ["R-11 Baatsin"]
    assert sent_aspects["Model"] == ["R-11 Baatsin"]

    # Dashboard state must truthfully recognize REV-105274144 on eBay as an API draft (no misleading Seller Hub active link)
    state = build_dashboard_state(db_path=db_path)
    it = next(i for i in state["items"] if i["id"] == real["id"])
    eb_ch = next(c for c in it["channels"] if c["marketplace_id"] == "ebay")
    assert eb_ch["is_live_remote"] is True
    assert eb_ch["status"] == "draft"
    assert eb_ch["external_listing_id"] == "REV-105274144"
    assert eb_ch["listing_url"] == ""

    # Re-publishing must skip cleanly as already_live without extra HTTP calls
    with patch("urllib.request.urlopen", side_effect=AssertionError("Should skip already_live")):
        second = publish_item_to_marketplace(real["id"], "ebay", db_path=db_path)
    assert second["published"] is False and second["already_live"] is True

    # Live attribute sync must include eBay and succeed
    sync_calls = []

    def fake_ebay_sync_ok(req, timeout=15.0, **kwargs):
        sync_calls.append(req.full_url)
        return MockHttpResponse(204, {})

    with patch("urllib.request.urlopen", side_effect=fake_ebay_sync_ok):
        sync_res = sync_item_live_channels(real["id"], db_path=db_path)
    assert sync_res["synced_count"] == 1
    assert sync_res["synced"][0]["marketplace_id"] == "ebay"
    assert sync_calls == [
        "https://api.ebay.com/sell/inventory/v1/inventory_item/REV-105274144",
        "https://api.ebay.com/sell/inventory/v1/offer?sku=REV-105274144",
    ]

    # Non-transient HTTP 400 must fail immediately without retrying
    bad_calls = []

    def fake_ebay_400(req, timeout=15.0, **kwargs):
        bad_calls.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"errors":[{"errorId":25004}]}'))

    bad_item = create_item_record(
        {"sku": "REV-BAD-400", "title": "Bad Test", "base_price": 10.0, "total_quantity": 1},
        db_path=db_path,
    )
    with patch("urllib.request.urlopen", side_effect=fake_ebay_400), patch("live_sync.time.sleep"):
        with pytest.raises(MarketplaceAuthError, match="HTTP 400"):
            publish_item_to_marketplace(bad_item["id"], "ebay", db_path=db_path)
    assert len(bad_calls) == 1


def test_activate_ebay_draft_business_policies_and_trading_fallback_and_demo_gate(isolated_env) -> None:
    """Verify eBay draft activation supports Sell Inventory Offers, automatic Trading API fallback on 20403, demo gate, and refresh scope fallback."""
    import io
    import urllib.error

    from app import create_item_record
    from db import update_app_settings
    from live_sync import activate_ebay_draft, bulk_activate_ebay_drafts
    from marketplace_auth import refresh_marketplace_token
    from marketplaces import toggle_marketplace

    db_path, _ = isolated_env
    toggle_marketplace("ebay", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    update_app_settings({"origin_zip": "11218", "max_processing_days": 2, "return_deadline_days": 30}, db_path=db_path)

    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, refresh_token, api_key, api_secret,
            account_label, verified_at, token_expires_at
        ) VALUES ('ebay', 'oauth', 'ebay-tok', 'ebay-ref', 'cid', 'csec', 'eBaySeller', ?, ?)
        """,
        (time.time(), time.time() + 3600),
    )

    it1 = create_item_record(
        {
            "sku": "REV-105274144",
            "title": "Joyo R-11 Baatsin Overdrive",
            "brand": "Joyo",
            "model": "R-11 Baatsin",
            "category": "Effects Pedals",
            "condition": "Excellent",
            "base_price": 25.0,
            "total_quantity": 1,
            "weight_lbs": 1.25,
            "length_in": 5.0,
            "width_in": 3.0,
            "height_in": 2.0,
            "image_urls": ["https://images.reverb.com/joyo.jpg"],
        },
        db_path=db_path,
    )
    it2 = create_item_record(
        {
            "sku": "REV-76111042",
            "title": "Yamaha CS2X Control Synthesizer",
            "brand": "Yamaha",
            "model": "CS2X",
            "category": "Synths & Keyboards",
            "condition": "Good",
            "base_price": 235.0,
            "total_quantity": 1,
            "weight_lbs": 14.5,
            "length_in": 40.0,
            "width_in": 15.0,
            "height_in": 6.0,
            "image_urls": ["https://images.reverb.com/cs2x.jpg"],
        },
        db_path=db_path,
    )
    _attach_remote_listing(conn, it1["id"], "ebay", "REV-105274144", status="draft", listing_url="https://www.ebay.com/sh/lst/active")
    _attach_remote_listing(conn, it2["id"], "ebay", "REV-76111042", status="draft", listing_url="https://www.ebay.com/sh/lst/active")
    _attach_remote_listing(conn, "item-fender-strat-62", "ebay", "REV-DEMO-99", status="draft")

    # 1. Path 1: Business Policies enabled -> Sell Inventory location + offer + publish
    inv_calls = []

    def fake_bp_enabled(req, timeout=15.0, **kwargs):
        url = req.full_url
        method = req.get_method()
        body_s = req.data.decode("utf-8") if req.data else ""
        inv_calls.append((method, url, body_s))
        if "fulfillment_policy" in url:
            return MockHttpResponse(200, {"fulfillmentPolicies": [{"fulfillmentPolicyId": "FP-1", "name": "Calc"}]})
        if "payment_policy" in url:
            return MockHttpResponse(200, {"paymentPolicies": [{"paymentPolicyId": "PP-1", "name": "Pay"}]})
        if "return_policy" in url:
            return MockHttpResponse(200, {"returnPolicies": [{"returnPolicyId": "RP-1", "name": "Ret30"}]})
        if "/inventory_item/" in url and method == "PUT":
            return MockHttpResponse(204, {})
        if "/location?limit=10" in url:
            return MockHttpResponse(200, {"locations": []})
        if "/location/tonevault-us-11218" in url and method == "POST":
            return MockHttpResponse(204, {})
        if "/offer?sku=" in url and method == "GET":
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b'{"errors":[{"errorId":25713}]}'))
        if url.endswith("/sell/inventory/v1/offer") and method == "POST":
            return MockHttpResponse(201, {"offerId": "OFF-555"})
        if url.endswith("/sell/inventory/v1/offer/OFF-555/publish") and method == "POST":
            return MockHttpResponse(200, {"listingId": "335900112233"})
        raise AssertionError(f"Unexpected eBay BP call: {method} {url}")

    with patch("urllib.request.urlopen", side_effect=fake_bp_enabled):
        r1 = activate_ebay_draft(it1["id"], db_path=db_path)

    assert r1["activated"] is True
    assert r1["publish_method"] == "sell_inventory_offer"
    assert r1["external_listing_id"] == "335900112233"
    assert r1["listing_url"] == "https://www.ebay.com/itm/335900112233"
    assert any("/location/tonevault-us-11218" in u for _, u, _ in inv_calls)
    offer_post = next(b for m, u, b in inv_calls if m == "POST" and u.endswith("/sell/inventory/v1/offer"))
    assert '"categoryId": "41416"' in offer_post and '"fulfillmentPolicyId": "FP-1"' in offer_post

    # Already-active no-op
    with patch("urllib.request.urlopen", side_effect=AssertionError("Should not call HTTP when already active")):
        r1_again = activate_ebay_draft(it1["id"], db_path=db_path)
    assert r1_again["activated"] is False and r1_again["already_active"] is True

    # Demo item strictly blocked
    with pytest.raises(PermissionError):
        activate_ebay_draft("item-fender-strat-62", db_path=db_path)

    # 2. Path 2: Account not eligible for Business Policy (20403) -> automatic Trading API AddFixedPriceItem fallback
    trading_xmls = []

    def fake_bp_20403_trading(req, timeout=15.0, **kwargs):
        url = req.full_url
        if "fulfillment_policy" in url:
            raise urllib.error.HTTPError(
                url,
                400,
                "Bad Request",
                {},
                io.BytesIO(b'{"errors":[{"errorId":20403,"longMessage":"User is not eligible for Business Policy."}]}'),
            )
        if "/ws/api.dll" in url:
            xml_s = req.data.decode("utf-8")
            trading_xmls.append(xml_s)
            return MockHttpResponse(
                200,
                "<AddFixedPriceItemResponse xmlns='urn:ebay:apis:eBLBaseComponents'><Ack>Success</Ack><ItemID>335900998877</ItemID></AddFixedPriceItemResponse>",
            )
        raise AssertionError(f"Unexpected Trading fallback call: {url}")

    with patch("urllib.request.urlopen", side_effect=fake_bp_20403_trading):
        bulk = bulk_activate_ebay_drafts([it1["id"], it2["id"], "item-fender-strat-62"], db_path=db_path)

    assert bulk["activated_count"] == 1
    assert bulk["skipped_count"] == 1
    assert bulk["error_count"] == 1
    assert len(trading_xmls) == 1
    assert "<CategoryID>38071</CategoryID>" in trading_xmls[0]
    assert "<PostalCode>11218</PostalCode>" in trading_xmls[0]
    assert "<ShippingPackage>PackageThickEnvelope</ShippingPackage>" in trading_xmls[0]
    assert "<PackageLength unit=\"inches\">44</PackageLength>" in trading_xmls[0]
    assert "<WeightMajor unit=\"lbs\">16</WeightMajor>" in trading_xmls[0]
    assert "<WeightMinor unit=\"oz\">8</WeightMinor>" in trading_xmls[0]
    assert "<ShippingService>UPSGround</ShippingService>" in trading_xmls[0]

    lst2 = conn.execute(
        "SELECT external_listing_id, status, listing_url FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'ebay'",
        (it2["id"],),
    ).fetchone()
    assert lst2["external_listing_id"] == "335900998877"
    assert lst2["status"] == "active"
    assert lst2["listing_url"] == "https://www.ebay.com/itm/335900998877"

    # 3. Verify backward-compatible eBay refresh_token fallback when stored token predates base api_scope
    conn.execute("UPDATE marketplace_credentials SET token_expires_at = ? WHERE marketplace_id = 'ebay'", (time.time() - 10,))
    conn.commit()
    ref_bodies = []

    def fake_refresh_fallback(req, timeout=15.0, **kwargs):
        b = req.data.decode("utf-8")
        ref_bodies.append(b)
        if len(ref_bodies) == 1:
            raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"error":"invalid_scope"}'))
        return MockHttpResponse(200, {"access_token": "refreshed-legacy-tok", "expires_in": 7200})

    with patch("urllib.request.urlopen", side_effect=fake_refresh_fallback):
        refreshed = refresh_marketplace_token("ebay", db_path=db_path)
    assert refreshed is not None and refreshed["access_token"] == "refreshed-legacy-tok"
    assert len(ref_bodies) == 2


def test_shipping_policy_compatibility_alerts_and_facebook_personal_export(isolated_env) -> None:
    """Verify sorted boxed dims (L>=W>=H for Etsy), proactive eBay shipping policy alerts, and Facebook Marketplace (Personal) export."""
    import csv
    import io

    from app import build_dashboard_state, create_item_record
    from inventory_ops import export_marketplace_listings
    from live_sync import activate_ebay_draft
    from marketplaces import toggle_marketplace
    from shipping_optimizer import (
        compute_boxed_dimensions,
        get_item_shipping_policy_warnings,
        validate_ebay_fulfillment_policy_for_item,
    )

    # 1. Boxed dimensions are always sorted L >= W >= H so Etsy never rejects width > length
    digitech_box = compute_boxed_dimensions(12.0, 9.0, 19.0, 1.75)
    assert digitech_box == {"weight_lbs": 14.0, "length_in": 21, "width_in": 10, "height_in": 2}
    gemini_box = compute_boxed_dimensions(10.2, 9.0, 19.0, 4.0)
    assert gemini_box == {"weight_lbs": 12.2, "length_in": 21, "width_in": 10, "height_in": 5}

    # 2. Proactive carrier/policy compatibility warnings
    heavy_warns = get_item_shipping_policy_warnings({"weight_lbs": 75.0, "length_in": 50, "width_in": 22, "height_in": 14})
    assert any("USPS domestic limits" in w for w in heavy_warns)
    assert any("exceeds 48" in w for w in heavy_warns)

    media_policy = {
        "name": "Bad Media Policy",
        "shippingOptions": [
            {"optionType": "DOMESTIC", "shippingServices": [{"shippingServiceCode": "USPSMedia"}, {"shippingServiceCode": "UPSGround"}]}
        ],
    }
    media_check = validate_ebay_fulfillment_policy_for_item(media_policy, digitech_box, "Effects Pedals")
    assert media_check["compatible"] is False
    assert any("USPSMedia" in e for e in media_check["blocking_errors"])

    first_class_only = {
        "name": "First Class Only",
        "shippingOptions": [{"optionType": "DOMESTIC", "shippingServices": [{"shippingServiceCode": "USPSFirstClass"}]}],
    }
    fc_check = validate_ebay_fulfillment_policy_for_item(first_class_only, digitech_box, "Effects Pedals")
    assert fc_check["compatible"] is False
    assert any("First Class Only" in e and "1 lb max" in e for e in fc_check["blocking_errors"])

    # 3. eBay draft activation blocks BEFORE publishOffer when policy contains USPSMedia
    db_path, _ = isolated_env
    toggle_marketplace("ebay", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    toggle_marketplace("facebook_personal", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, account_label, verified_at
        ) VALUES ('ebay', 'oauth', 'eb-tok', 'eBaySeller', ?)
        """,
        (time.time(),),
    )
    it = create_item_record(
        {
            "sku": "REV-POL-TEST",
            "title": "DigiTech RP-20 Valve",
            "brand": "DigiTech",
            "model": "RP-20",
            "category": "Effects Pedals",
            "condition": "Good",
            "description": "<p>Great <b>tube</b> multi-effects pedal!</p>",
            "base_price": 100.0,
            "total_quantity": 1,
            "weight_lbs": 12.0,
            "length_in": 9.0,
            "width_in": 19.0,
            "height_in": 1.75,
            "origin_zip": "11218",
            "image_urls": ["https://images.reverb.com/rp20.jpg"],
        },
        db_path=db_path,
    )
    _attach_remote_listing(conn, it["id"], "ebay", "REV-POL-TEST", status="draft")

    def fake_media_policy(req, timeout=15.0, **kwargs):
        url = req.full_url
        if "fulfillment_policy" in url:
            return MockHttpResponse(200, {"fulfillmentPolicies": [{"fulfillmentPolicyId": "FP-BAD", **media_policy}]})
        if "payment_policy" in url:
            return MockHttpResponse(200, {"paymentPolicies": [{"paymentPolicyId": "PP-1"}]})
        if "return_policy" in url:
            return MockHttpResponse(200, {"returnPolicies": [{"returnPolicyId": "RP-1"}]})
        raise AssertionError(f"Should have blocked before calling {url}")

    with patch("urllib.request.urlopen", side_effect=fake_media_policy):
        with pytest.raises(MarketplaceAuthError, match="Shipping policy incompatible.*USPSMedia"):
            activate_ebay_draft(it["id"], db_path=db_path)

    # 4. Facebook Marketplace (Personal) has no bulk CSV uploader (export disabled), while dashboard copy payload stays intact
    with pytest.raises(ValueError, match="has no CSV/JSON uploader"):
        export_marketplace_listings("facebook_personal", fmt="csv", item_ids=[it["id"]], db_path=db_path)

    state = build_dashboard_state(db_path=db_path)
    st_it = next(x for x in state["items"] if x["id"] == it["id"])
    assert st_it["fb_personal_listing"]["condition"] == "Used - Good"
    assert st_it["fb_personal_listing"]["description"] == "Great tube multi-effects pedal!"
    assert st_it["fb_personal_listing"]["boxed_dimensions"] == '14 lbs, 21x10x2"'


def test_facebook_personal_photo_zip_extension_bundle_and_mark_live(isolated_env) -> None:
    """Verify SSRF-safe photo ZIP, Chrome extension MV3 bundle, and FB Personal live URL tracking."""
    import io
    import json
    import zipfile
    from unittest.mock import patch

    from app import (
        _validate_safe_remote_image_url,
        build_dashboard_state,
        build_fb_autofill_extension_zip,
        build_item_photos_zip,
        create_item_record,
        mark_facebook_personal_listing,
    )
    from marketplaces import toggle_marketplace

    db_path, _ = isolated_env
    toggle_marketplace("facebook_personal", enabled=True, accepted_fee_disclosure=True, db_path=db_path)

    # 1. SSRF URL validator blocks non-HTTPS, localhost, metadata, and private IPs
    for bad_url in (
        "http://images.reverb.com/a.jpg",
        "file:///etc/passwd",
        "https://localhost/a.jpg",
        "https://127.0.0.1/a.jpg",
        "https://169.254.169.254/latest/meta-data/",
        "https://metadata.google.internal/computeMetadata/v1/",
    ):
        with pytest.raises(ValueError):
            _validate_safe_remote_image_url(bad_url)

    with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("10.0.0.5", 443))]):
        with pytest.raises(ValueError, match="non-global IP"):
            _validate_safe_remote_image_url("https://internal.example.com/pic.jpg")

    with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]):
        assert _validate_safe_remote_image_url("https://images.reverb.com/pic.jpg") == "https://images.reverb.com/pic.jpg"

    # 2. Item photos ZIP bundling
    it = create_item_record(
        {
            "sku": "FB-HELPER-01",
            "title": "Boss CE-2 Chorus",
            "brand": "Boss",
            "model": "CE-2",
            "category": "Effects Pedals",
            "condition": "Very Good",
            "base_price": 225.0,
            "total_quantity": 1,
            "image_urls": [
                "https://images.reverb.com/ce2-front.jpg",
                "https://images.reverb.com/ce2-back.png",
            ],
        },
        db_path=db_path,
    )

    def fake_fetch(url: str):
        if url.endswith(".png"):
            return b"\x89PNG\r\n\x1a\nFAKEPNG", ".png"
        return b"\xff\xd8\xffFAKEJPG", ".jpg"

    zres = build_item_photos_zip(it["id"], db_path=db_path, fetcher=fake_fetch)
    assert zres["photo_count"] == 2
    assert zres["failed_count"] == 0
    assert zres["filename"] == "FB-HELPER-01-fb-photos.zip"
    with zipfile.ZipFile(io.BytesIO(zres["zip_bytes"]), "r") as zf:
        names = zf.namelist()
        assert names == ["01_FB-HELPER-01.jpg", "02_FB-HELPER-01.png"]
        assert zf.read("01_FB-HELPER-01.jpg").startswith(b"\xff\xd8\xff")

    # 3. Chrome Extension ZIP bundle integrity & scoped permissions
    ext_bytes = build_fb_autofill_extension_zip()
    with zipfile.ZipFile(io.BytesIO(ext_bytes), "r") as zf:
        ext_names = set(zf.namelist())
        for expected in (
            "sellanything-extension/manifest.json",
            "sellanything-extension/content.js",
            "sellanything-extension/popup.html",
            "sellanything-extension/popup.css",
            "sellanything-extension/popup.js",
            "sellanything-extension/README.md",
        ):
            assert expected in ext_names
        manifest = json.loads(zf.read("sellanything-extension/manifest.json").decode("utf-8"))
        assert manifest["manifest_version"] == 3
        assert manifest["name"] == "SellAnything"
        assert manifest["host_permissions"] == [
            "https://www.facebook.com/marketplace/create/*",
            "https://www.facebook.com/marketplace/you/*",
            "https://www.facebook.com/marketplace/item/*",
            "https://m.facebook.com/marketplace/*",
            "https://www.facebook.com/groups/*",
            "https://www.facebook.com/messages/*",
            "https://ship.pirateship.com/*",
        ]

    # 4. Mark live & unlink Facebook Marketplace (Personal) listing URL
    with pytest.raises(ValueError, match="Demo items"):
        mark_facebook_personal_listing(
            "item-fender-strat-62",
            listing_url="https://www.facebook.com/marketplace/item/1234567890/",
            db_path=db_path,
        )

    for invalid_fb_url in (
        "http://www.facebook.com/marketplace/item/1234567890/",
        "https://evil.example.com/marketplace/item/1234567890/",
        "https://www.facebook.com/marketplace/you/selling",
    ):
        with pytest.raises(ValueError):
            mark_facebook_personal_listing(it["id"], listing_url=invalid_fb_url, db_path=db_path)

    linked = mark_facebook_personal_listing(
        it["id"],
        listing_url="https://m.facebook.com/marketplace/item/987654321098765/?ref=share&mibextid=abc",
        db_path=db_path,
    )
    assert linked["external_listing_id"] == "987654321098765"
    assert linked["listing_url"] == "https://www.facebook.com/marketplace/item/987654321098765/"

    st_live = build_dashboard_state(db_path=db_path)
    ch_live = next(
        ch
        for x in st_live["items"]
        if x["id"] == it["id"]
        for ch in x["channels"]
        if ch["marketplace_id"] == "facebook_personal"
    )
    assert ch_live["is_live_remote"] is True
    assert ch_live["status"] == "active"
    assert ch_live["listing_url"] == "https://www.facebook.com/marketplace/item/987654321098765/"

    cleared = mark_facebook_personal_listing(it["id"], clear=True, db_path=db_path)
    assert cleared["cleared"] is True
    st_after = build_dashboard_state(db_path=db_path)
    ch_after = next(
        ch
        for x in st_after["items"]
        if x["id"] == it["id"]
        for ch in x["channels"]
        if ch["marketplace_id"] == "facebook_personal"
    )
    assert ch_after["is_live_remote"] is False
    assert ch_after["listing_url"] == ""


def test_legacy_active_ebay_sku_rows_migrate_to_draft_and_suppress_broken_links(isolated_env) -> None:
    """Verify legacy eBay rows saved as active with SKU IDs / sh/lst URLs downgrade to draft and publish cleanly."""
    import time as _time
    from unittest.mock import patch

    from app import build_dashboard_state, create_item_record
    from db import get_connection, init_db
    from live_sync import activate_ebay_draft, bulk_activate_ebay_drafts
    from marketplaces import build_marketplace_listing_url, toggle_marketplace
    from tests.conftest import MockHttpResponse

    db_path, _ = isolated_env
    toggle_marketplace("ebay", enabled=True, accepted_fee_disclosure=True, db_path=db_path)

    # 1. URL builder never emits broken /sh/lst/ or /itm/<SKU> URLs
    assert build_marketplace_listing_url("ebay", "REV-103989055") == ""
    assert build_marketplace_listing_url("ebay", "REV-103989055", explicit_url="https://www.ebay.com/sh/lst/active") == ""
    assert build_marketplace_listing_url("ebay", "335900112233") == "https://www.ebay.com/itm/335900112233"

    it_legacy = create_item_record(
        {"sku": "REV-103989055", "title": "Alesis Midiverb II", "brand": "Alesis", "model": "Midiverb II", "category": "Pro Audio / Studio", "base_price": 165.0, "total_quantity": 1},
        db_path=db_path,
    )
    it_real_live = create_item_record(
        {"sku": "REV-LIVE-OK", "title": "Boss DD-3 Delay", "brand": "Boss", "model": "DD-3", "category": "Effects Pedals", "base_price": 95.0, "total_quantity": 1},
        db_path=db_path,
    )

    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, shop_or_user_id, account_label, verified_at
        ) VALUES ('ebay', 'oauth', 'ebay-tok', 'seller1', 'eBay Live', ?)
        """,
        (_time.time(),),
    )
    _attach_remote_listing(conn, it_legacy["id"], "ebay", "REV-103989055", status="active", listing_url="https://www.ebay.com/sh/lst/active")
    _attach_remote_listing(conn, it_real_live["id"], "ebay", "335900112233", status="active", listing_url="https://www.ebay.com/itm/335900112233")

    # 2. Even BEFORE init_db migration, build_dashboard_state suppresses broken link & reports draft
    st_pre = build_dashboard_state(db_path=db_path)
    ch_leg_pre = next(
        ch for it in st_pre["items"] if it["id"] == it_legacy["id"] for ch in it["channels"] if ch["marketplace_id"] == "ebay"
    )
    ch_live_pre = next(
        ch for it in st_pre["items"] if it["id"] == it_real_live["id"] for ch in it["channels"] if ch["marketplace_id"] == "ebay"
    )
    assert ch_leg_pre["status"] == "draft"
    assert ch_leg_pre["listing_url"] == ""
    assert ch_live_pre["status"] == "active"
    assert ch_live_pre["listing_url"] == "https://www.ebay.com/itm/335900112233"

    # 3. init_db migrates legacy row to draft in DB while keeping truly live numeric row active
    init_db(db_path=db_path)
    r_leg = conn.execute(
        "SELECT status, external_listing_id, listing_url FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'ebay'",
        (it_legacy["id"],),
    ).fetchone()
    r_live = conn.execute(
        "SELECT status, external_listing_id, listing_url FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'ebay'",
        (it_real_live["id"],),
    ).fetchone()
    assert r_leg["status"] == "draft"
    assert r_leg["listing_url"] == ""
    assert r_leg["external_listing_id"] == "REV-103989055"
    assert r_live["status"] == "active"
    assert r_live["listing_url"] == "https://www.ebay.com/itm/335900112233"

    # 4. Even if legacy row still had status='active' with SKU ID, activate/bulk_activate publishes it to real ItemID
    conn.execute(
        "UPDATE item_marketplace_listings SET status = 'active', listing_url = 'https://www.ebay.com/sh/lst/active' WHERE item_id = ? AND marketplace_id = 'ebay'",
        (it_legacy["id"],),
    )
    conn.commit()

    def fake_ebay_publish(req, timeout=15.0, **kwargs):
        url = req.full_url
        if "fulfillment_policy" in url:
            return MockHttpResponse(200, {"fulfillmentPolicies": [{"fulfillmentPolicyId": "FP-1", "name": "Std", "shippingOptions": []}]})
        if "payment_policy" in url:
            return MockHttpResponse(200, {"paymentPolicies": [{"paymentPolicyId": "PP-1"}]})
        if "return_policy" in url:
            return MockHttpResponse(200, {"returnPolicies": [{"returnPolicyId": "RP-1"}]})
        if "/sell/inventory/v1/inventory_item/" in url:
            return MockHttpResponse(204, "")
        if "/sell/inventory/v1/location" in url:
            return MockHttpResponse(200, {"locations": [{"merchantLocationKey": "loc-1"}]})
        if "/sell/inventory/v1/offer?" in url:
            return MockHttpResponse(200, {"offers": []})
        if url.endswith("/sell/inventory/v1/offer"):
            return MockHttpResponse(201, {"offerId": "OFF-999"})
        if url.endswith("/publish"):
            return MockHttpResponse(200, {"listingId": "335987654321"})
        raise AssertionError(f"Unexpected URL: {url}")

    with patch("urllib.request.urlopen", side_effect=fake_ebay_publish):
        bulk = bulk_activate_ebay_drafts([it_legacy["id"], it_real_live["id"]], db_path=db_path)
    assert bulk["activated_count"] == 1
    assert bulk["skipped_count"] == 1
    assert bulk["results"][0]["external_listing_id"] == "335987654321"
    assert bulk["results"][0]["listing_url"] == "https://www.ebay.com/itm/335987654321"


def test_bulk_sync_facebook_personal_listings_and_extension_v11(isolated_env) -> None:
    """Verify 1-to-1 fuzzy FB Marketplace link sync, demo gating, non-gear filtering, idempotency, and v1.1.0 extension bundle."""
    import io
    import json as _json
    import zipfile

    from app import (
        build_dashboard_state,
        build_fb_autofill_extension_zip,
        bulk_sync_facebook_personal_listings,
        create_item_record,
    )
    from marketplaces import toggle_marketplace

    db_path, _ = isolated_env
    toggle_marketplace("facebook_personal", enabled=True, accepted_fee_disclosure=True, db_path=db_path)

    # 1. Extension ZIP includes v1.1.0 manifest with /marketplace/you/* and /marketplace/item/* scanner support
    raw_zip = build_fb_autofill_extension_zip()
    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
        manifest = _json.loads(zf.read("sellanything-extension/manifest.json").decode("utf-8"))
        content_js = zf.read("sellanything-extension/content.js").decode("utf-8")
        assert manifest["version"] == "1.4.0"
        assert "https://www.facebook.com/marketplace/you/*" in manifest["host_permissions"]
        assert "https://www.facebook.com/marketplace/item/*" in manifest["host_permissions"]
        assert "https://www.facebook.com/groups/*" in manifest["host_permissions"]
        assert "https://www.facebook.com/messages/*" in manifest["host_permissions"]
        assert "https://ship.pirateship.com/*" in manifest["host_permissions"]
        assert "https://ship.pirateship.com/*" in manifest["content_scripts"][0]["matches"]
        assert "TONEVAULT_FB_SCAN_LISTINGS" in content_js
        assert "TONEVAULT_FB_SCAN_COMMUNITY_MESSAGES" in content_js
        assert "TONEVAULT_PIRATESHIP_AUTOFILL" in content_js
        assert "TONEVAULT_PIRATESHIP_SCAN_TRACKING" in content_js

    it_synth = create_item_record(
        {
            "sku": "REV-76111042",
            "title": "Yamaha CS2X Control Synthesizer 61-Key",
            "brand": "Yamaha",
            "model": "CS2X",
            "category": "Synths & Keyboards",
            "base_price": 495.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    it_pedal = create_item_record(
        {
            "sku": "REV-105274144",
            "title": "Joyo R-11 Baatsin 8-Mode Overdrive Pedal",
            "brand": "Joyo",
            "model": "R-11 Baatsin",
            "category": "Effects Pedals",
            "base_price": 58.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )

    scanned_batch = [
        # Exact/near match with mobile URL + query params
        {
            "listing_url": "https://m.facebook.com/marketplace/item/999111222333/?ref=selling",
            "title": "Yamaha CS2X Control Synthesizer",
            "price": 490,
            "status": "active",
        },
        # Fuzzy match on pedal
        {
            "listing_url": "https://www.facebook.com/marketplace/item/888444555666/",
            "title": "Joyo R-11 Baatsin Overdrive Guitar Pedal",
            "price": 55,
            "status": "active",
        },
        # Non-gear personal item -> must NOT match any gear SKU!
        {
            "listing_url": "https://www.facebook.com/marketplace/item/777111000222/",
            "title": "IKEA Mid-Century Wooden Coffee Table",
            "price": 80,
            "status": "active",
        },
        # Sold listing -> skipped
        {
            "listing_url": "https://www.facebook.com/marketplace/item/666111000222/",
            "title": "Yamaha CS2X Old Sold Listing",
            "price": 450,
            "status": "sold",
        },
        # Explicit attempt to link a demo item -> rejected in errors
        {
            "listing_url": "https://www.facebook.com/marketplace/item/555111000222/",
            "title": "Fender Stratocaster",
            "item_id": "item-fender-strat-62",
            "status": "active",
        },
        # Invalid external domain -> rejected in errors
        {
            "listing_url": "https://evil.example.com/marketplace/item/444111000222/",
            "title": "Bad Link",
            "status": "active",
        },
    ]

    # 2. Dry-run preview matches 2 gear SKUs without mutating DB
    preview = bulk_sync_facebook_personal_listings(scanned_batch, dry_run=True, db_path=db_path)
    assert preview["dry_run"] is True
    assert preview["matched_count"] == 2
    assert preview["linked_count"] == 0
    assert preview["unmatched_count"] == 1
    assert preview["skipped_count"] == 1
    assert preview["error_count"] == 2
    assert preview["unmatched"][0]["title"] == "IKEA Mid-Century Wooden Coffee Table"
    matched_map = {m["item_id"]: m for m in preview["matched"]}
    assert matched_map[it_synth["id"]]["listing_url"] == "https://www.facebook.com/marketplace/item/999111222333/"
    assert matched_map[it_pedal["id"]]["listing_url"] == "https://www.facebook.com/marketplace/item/888444555666/"

    # Confirm DB still unlinked after dry_run
    st_pre = build_dashboard_state(db_path=db_path)
    ch_pre = next(
        c for it in st_pre["items"] if it["id"] == it_synth["id"] for c in it["channels"] if c["marketplace_id"] == "facebook_personal"
    )
    assert ch_pre["is_live_remote"] is False

    # 3. Commit links both gear SKUs live
    commit = bulk_sync_facebook_personal_listings(scanned_batch, dry_run=False, db_path=db_path)
    assert commit["dry_run"] is False
    assert commit["linked_count"] == 2
    assert commit["already_linked_count"] == 0
    assert commit["unmatched_count"] == 1
    assert commit["error_count"] == 2

    st_live = build_dashboard_state(db_path=db_path)
    for iid, expected_url in [
        (it_synth["id"], "https://www.facebook.com/marketplace/item/999111222333/"),
        (it_pedal["id"], "https://www.facebook.com/marketplace/item/888444555666/"),
    ]:
        ch = next(c for it in st_live["items"] if it["id"] == iid for c in it["channels"] if c["marketplace_id"] == "facebook_personal")
        assert ch["is_live_remote"] is True
        assert ch["status"] == "active"
        assert ch["listing_url"] == expected_url

    # 4. Re-running same sync is idempotent (already_linked_count == 2, linked_count == 0)
    rerun = bulk_sync_facebook_personal_listings(scanned_batch, dry_run=False, db_path=db_path)
    assert rerun["linked_count"] == 0
    assert rerun["already_linked_count"] == 2


def test_delete_inventory_remote_delist_all_channels_demo_gate_and_manual_reminders(isolated_env) -> None:
    """Verify delete_inventory(delist_remote=True) ends live/draft API listings, tolerates 404, flags FB Personal manual reminders, and strictly blocks demo items."""
    import io
    import urllib.error

    from app import create_item_record
    from inventory_ops import delete_inventory
    from marketplaces import toggle_marketplace

    db_path, _ = isolated_env
    for mp in ("reverb", "ebay", "etsy", "facebook_personal"):
        toggle_marketplace(mp, enabled=True, accepted_fee_disclosure=True, db_path=db_path)

    conn = get_connection(db_path)
    now = time.time()
    conn.execute(
        "INSERT OR REPLACE INTO marketplace_credentials (marketplace_id, auth_mode, access_token, account_label, verified_at) VALUES ('reverb', 'token', 'rev-tok', 'RevShop', ?)",
        (now,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO marketplace_credentials (marketplace_id, auth_mode, access_token, account_label, verified_at) VALUES ('ebay', 'oauth', 'ebay-tok', 'eBayShop', ?)",
        (now,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO marketplace_credentials (marketplace_id, auth_mode, api_key, access_token, shop_or_user_id, account_label, verified_at) VALUES ('etsy', 'oauth', 'k:s', 'etsy-tok', '65588940', 'EtsyShop', ?)",
        (now,),
    )

    real_item = create_item_record(
        {
            "sku": "REV-DEL-01",
            "title": "Yamaha CS2X Synth",
            "brand": "Yamaha",
            "model": "CS2X",
            "category": "Synths & Keyboards",
            "base_price": 235.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    draft_item = create_item_record(
        {
            "sku": "REV-DEL-02",
            "title": "Gemini BPM 500 Mixer",
            "brand": "Gemini",
            "model": "BPM 500",
            "category": "Pro Audio / Studio",
            "base_price": 75.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )

    # Wire live external listing IDs for real_item across Reverb, eBay, Etsy, and FB Personal
    _attach_remote_listing(conn, real_item["id"], "reverb", "76111042", status="active", listing_url="https://reverb.com/item/76111042")
    _attach_remote_listing(conn, real_item["id"], "ebay", "900169119977", status="active", listing_url="https://www.ebay.com/itm/900169119977")
    _attach_remote_listing(conn, real_item["id"], "etsy", "4637463749", status="active", listing_url="https://www.etsy.com/listing/4637463749")
    _attach_remote_listing(conn, real_item["id"], "facebook_personal", "1914991896341895", status="active", listing_url="https://www.facebook.com/marketplace/item/1914991896341895/")

    # Wire draft_item with Etsy draft + Reverb already-ended 404
    _attach_remote_listing(conn, draft_item["id"], "etsy", "4637462468", status="draft", listing_url="https://www.etsy.com/listing/4637462468")
    _attach_remote_listing(conn, draft_item["id"], "reverb", "76075167", status="active", listing_url="https://reverb.com/item/76075167")
    # Give demo item a real-looking Reverb ID to prove demo safety gate still blocks outbound HTTP
    _attach_remote_listing(conn, "item-fender-strat-62", "reverb", "99988877", status="active", listing_url="https://reverb.com/item/99988877")

    calls = []

    def fake_delist_http(req, timeout=15.0, **kwargs):
        method = req.get_method()
        url = req.full_url
        body = req.data.decode("utf-8") if req.data else ""
        calls.append((method, url, body))
        if method == "PUT" and url.endswith("/api/my/listings/76111042/state/end"):
            return MockHttpResponse(200, {"message": "Listing ended"})
        if method == "PUT" and url.endswith("/api/my/listings/76075167/state/end"):
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b'{"message":"Not Found"}'))
        if method == "GET" and "/sell/inventory/v1/offer?sku=REV-DEL-01" in url:
            return MockHttpResponse(200, {"offers": [{"offerId": "412026437011", "status": "PUBLISHED"}]})
        if method == "POST" and url.endswith("/sell/inventory/v1/offer/412026437011/withdraw"):
            return MockHttpResponse(200, {"listingId": "900169119977"})
        if method == "DELETE" and url.endswith("/sell/inventory/v1/inventory_item/REV-DEL-01"):
            return MockHttpResponse(204, "")
        if method == "PATCH" and url.endswith("/v3/application/shops/65588940/listings/4637463749"):
            return MockHttpResponse(200, {"listing_id": 4637463749, "state": "inactive"})
        if method == "DELETE" and url.endswith("/v3/application/listings/4637462468"):
            return MockHttpResponse(204, "")
        raise AssertionError(f"Unexpected HTTP call during delist: {method} {url}")

    with patch("urllib.request.urlopen", side_effect=fake_delist_http):
        # 1. Deleting demo item with delist_remote=True makes ZERO outbound HTTP calls
        demo_res = delete_inventory(scope="sku", sku="GTR-FEND-1998-SB", delist_remote=True, db_path=db_path)
        assert demo_res["deleted_count"] == 1
        assert demo_res["remote_delist"]["ended_count"] == 0
        assert calls == []

        # 2. Deleting real_item ends Reverb, withdraws + deletes eBay, deactivates Etsy via PATCH, and returns FB Personal reminder
        res1 = delete_inventory(scope="sku", sku="REV-DEL-01", delist_remote=True, db_path=db_path)
        assert res1["deleted_count"] == 1
        rd1 = res1["remote_delist"]
        assert rd1["requested"] is True
        assert rd1["error_count"] == 0
        assert rd1["ended_count"] == 3
        ended_mps = {e["marketplace_id"] for e in rd1["ended"]}
        assert ended_mps == {"reverb", "ebay", "etsy"}
        assert rd1["manual_reminder_count"] == 1
        assert rd1["manual_reminders"][0]["marketplace_id"] == "facebook_personal"
        assert rd1["manual_reminders"][0]["listing_url"] == "https://www.facebook.com/marketplace/item/1914991896341895/"

        # Verify exact HTTP verbs & payloads sent
        assert any(m == "PUT" and u.endswith("/76111042/state/end") and '"not_sold"' in b for m, u, b in calls)
        assert any(m == "POST" and u.endswith("/offer/412026437011/withdraw") for m, u, _ in calls)
        assert any(m == "DELETE" and u.endswith("/inventory_item/REV-DEL-01") for m, u, _ in calls)
        assert any(m == "PATCH" and u.endswith("/shops/65588940/listings/4637463749") and '"inactive"' in b for m, u, b in calls)

        # 3. Deleting draft_item deletes Etsy draft via DELETE and treats Reverb 404 cleanly as already_ended
        res2 = delete_inventory(scope="sku", sku="REV-DEL-02", delist_remote=True, db_path=db_path)
        rd2 = res2["remote_delist"]
        assert rd2["error_count"] == 0
        assert rd2["ended_count"] == 2
        by_mp2 = {e["marketplace_id"]: e for e in rd2["ended"]}
        assert by_mp2["etsy"]["action"] == "deleted_draft"
        assert by_mp2["reverb"]["already_ended"] is True


def test_inventory_folders_crud_move_and_safe_delete(isolated_env) -> None:
    """Verify starter Musical Gear folder, creating Video Games & Fitness Equipment folders, moving items, and safe folder deletion without deleting SKUs."""
    from app import build_dashboard_state, create_item_record
    from db import init_db
    from inventory_ops import create_folder, delete_folder, list_folders, move_items_to_folder, update_folder

    db_path, _ = isolated_env

    # 1. Starter "Musical Gear" folder created automatically with all 4 seed items
    folders = list_folders(db_path=db_path)
    assert len(folders) == 1
    assert folders[0]["id"] == "folder-musical-gear"
    assert folders[0]["name"] == "Musical Gear"
    assert folders[0]["item_count"] == 4

    # 2. Create "Video Games" & "Fitness Equipment" folders + reject duplicate names case-insensitively
    vg = create_folder("Video Games", icon="sports_esports", color="#7c3aed", db_path=db_path)
    fit = create_folder("Fitness Equipment", icon="fitness_center", color="#d97706", db_path=db_path)
    assert vg["name"] == "Video Games"
    assert vg["icon"] == "sports_esports"
    assert vg["color"] == "#7c3aed"
    assert fit["name"] == "Fitness Equipment"

    with pytest.raises(ValueError, match="already exists"):
        create_folder("video games", db_path=db_path)

    # 3. Create items directly into specific folders
    it_vg = create_item_record(
        {
            "sku": "VG-SNES-01",
            "title": "Super Mario World SNES Cartridge",
            "brand": "Nintendo",
            "model": "SNES",
            "category": "Video Games & Consoles",
            "base_price": 45.0,
            "total_quantity": 1,
            "folder_id": vg["id"],
        },
        db_path=db_path,
    )
    it_fit = create_item_record(
        {
            "sku": "FIT-KB-35",
            "title": "Rogue 35lb Cast Iron Kettlebell",
            "brand": "Rogue",
            "model": "35lb Kettlebell",
            "category": "Fitness & Exercise Equipment",
            "base_price": 65.0,
            "total_quantity": 1,
            "folder_id": fit["id"],
        },
        db_path=db_path,
    )
    assert it_vg["folder_id"] == vg["id"]
    assert it_fit["folder_id"] == fit["id"]

    # 4. Rename folder & move items across folders
    renamed = update_folder(fit["id"], name="Home Gym & Fitness", color="#059669", db_path=db_path)
    assert renamed["name"] == "Home Gym & Fitness"
    assert renamed["color"] == "#059669"

    mv = move_items_to_folder([it_vg["id"]], fit["id"], db_path=db_path)
    assert mv["moved_count"] == 1
    assert mv["folder_name"] == "Home Gym & Fitness"

    st = build_dashboard_state(db_path=db_path)
    by_id = {f["id"]: f for f in st["folders"]}
    assert by_id[fit["id"]]["item_count"] == 2
    assert by_id[vg["id"]]["item_count"] == 0

    # 5. Deleting a folder NEVER deletes items — moves them cleanly to Unfiled (folder_id=None)
    del_res = delete_folder(fit["id"], db_path=db_path)
    assert del_res["deleted"] is True
    assert del_res["unfiled_count"] == 2
    st_after = build_dashboard_state(db_path=db_path)
    items_by_sku = {i["sku"]: i for i in st_after["items"]}
    assert "VG-SNES-01" in items_by_sku and items_by_sku["VG-SNES-01"]["folder_id"] is None
    assert "FIT-KB-35" in items_by_sku and items_by_sku["FIT-KB-35"]["folder_id"] is None

    # 6. Deleting starter folder + re-running init_db does NOT recreate starter folder
    delete_folder("folder-musical-gear", db_path=db_path)
    init_db(db_path=db_path)
    assert all(f["id"] != "folder-musical-gear" for f in list_folders(db_path=db_path))


def test_fb_pending_actions_delete_vs_mark_sold_on_sellout_and_demo_gate(isolated_env) -> None:
    """Verify deleted SKUs queue FB 'delete', sold-out SKUs queue FB 'mark_sold' (never delete), cart holds do not queue, and demo items never queue."""
    from app import create_item_record
    from inventory_ops import delete_inventory, list_fb_pending_actions, resolve_fb_pending_action
    from marketplaces import toggle_marketplace
    from paxos_consensus import commit_sale_consensus, reserve_cart_item

    db_path, _ = isolated_env
    for mp in ("reverb", "facebook_personal"):
        toggle_marketplace(mp, enabled=True, accepted_fee_disclosure=True, db_path=db_path)

    conn = get_connection(db_path)

    # Create 2 real SKUs with live FB Personal URLs
    sold_item = create_item_record(
        {
            "sku": "FB-SELLOUT-01",
            "title": "Alesis Midiverb II",
            "brand": "Alesis",
            "model": "Midiverb II",
            "category": "Pro Audio / Studio",
            "base_price": 185.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    del_item = create_item_record(
        {
            "sku": "FB-DELETE-01",
            "title": "Gemini BPM 500 Mixer",
            "brand": "Gemini",
            "model": "BPM 500",
            "category": "Pro Audio / Studio",
            "base_price": 75.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    _attach_remote_listing(conn, sold_item["id"], "facebook_personal", "2925002907452906", status="active", listing_url="https://www.facebook.com/marketplace/item/2925002907452906/")
    _attach_remote_listing(conn, del_item["id"], "facebook_personal", "1914991896341895", status="active", listing_url="https://www.facebook.com/marketplace/item/1914991896341895/")
    # Also attach an FB URL to a demo item to prove demo safety gate blocks queueing
    _attach_remote_listing(conn, "item-fender-strat-62", "facebook_personal", "7777888899990000", status="active", listing_url="https://www.facebook.com/marketplace/item/7777888899990000/")

    # 1. Temporary 60-min cart hold must NOT queue mark_sold
    resv = reserve_cart_item(sold_item["id"], "reverb", "buyer-1", quantity=1, db_path=db_path)
    assert list_fb_pending_actions(status="pending", db_path=db_path) == []

    # 2. Converting sale to SOLD OUT on Reverb queues 'mark_sold' (NEVER 'delete'!)
    commit_sale_consensus(sold_item["id"], "reverb", reservation_id=resv["reservation"]["id"], db_path=db_path)
    pending = list_fb_pending_actions(status="pending", db_path=db_path)
    assert len(pending) == 1
    assert pending[0]["sku"] == "FB-SELLOUT-01"
    assert pending[0]["action"] == "mark_sold"
    assert pending[0]["fb_item_id"] == "2925002907452906"

    # 3. Resolving mark_sold as completed updates item_marketplace_listings.status = 'sold'
    resolve_fb_pending_action(pending[0]["id"], status="completed", db_path=db_path)
    fb_row = conn.execute(
        "SELECT status FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = 'facebook_personal'",
        (sold_item["id"],),
    ).fetchone()
    assert fb_row["status"] == "sold"
    assert list_fb_pending_actions(status="pending", db_path=db_path) == []

    # 4. Deleting a real SKU with delist_remote=True queues 'delete'
    dres = delete_inventory(scope="sku", sku="FB-DELETE-01", delist_remote=True, db_path=db_path)
    assert dres["remote_delist"]["queued_fb_action_count"] == 1
    pending2 = list_fb_pending_actions(status="pending", db_path=db_path)
    assert len(pending2) == 1
    assert pending2[0]["sku"] == "FB-DELETE-01"
    assert pending2[0]["action"] == "delete"
    assert pending2[0]["fb_item_id"] == "1914991896341895"

    # 5. Demo item deletion never queues anything
    delete_inventory(scope="sku", sku="GTR-FEND-1998-SB", delist_remote=True, db_path=db_path)
    assert len(list_fb_pending_actions(status="pending", db_path=db_path)) == 1


def test_multi_user_tenant_isolation_encryption_jwt_invites_and_legacy_claim(isolated_env, monkeypatch) -> None:
    """Verify Fernet encryption, HS256/ES256 JWT verification, invite-only blocking, legacy data claim, strict tenant isolation, and revocable API tokens."""
    import jwt as pyjwt
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives.asymmetric import ec

    import auth as auth_mod
    from app import build_dashboard_state, create_item_record, create_order_and_materials
    from auth import (
        AuthRequiredError,
        InviteOnlyAccessError,
        add_invited_email,
        authenticate_api_token,
        create_user_api_token,
        decrypt_secret,
        encrypt_secret,
        ensure_invited_user,
        revoke_user_api_token,
        user_scope,
        verify_supabase_jwt,
    )
    from db import get_app_settings, update_app_settings
    from inventory_ops import create_folder, delete_folder, delete_inventory, list_folders
    from marketplace_auth import get_auth_status_for_marketplace, save_and_verify_credentials
    from marketplaces import toggle_marketplace, update_item_attributes

    db_path, materials_dir = isolated_env

    # 1. Fernet at-rest encryption + transparent legacy plaintext compatibility
    fkey = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("TONEVAULT_ENCRYPTION_KEY", fkey)
    ct = encrypt_secret("super-secret-oauth-token")
    assert ct.startswith("enc:v1:")
    assert "super-secret" not in ct
    assert decrypt_secret(ct) == "super-secret-oauth-token"
    assert decrypt_secret("legacy-plaintext-token") == "legacy-plaintext-token"

    # 2. HS256 & ES256 JWKS Supabase JWT verification
    monkeypatch.setenv("SUPABASE_URL", "https://demo-proj.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key-test")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", "unit-test-hs256-secret-key-32bytes!")
    monkeypatch.setenv("ADMIN_EMAILS", "admin@tonevault.test")

    now = time.time()
    hs_tok = pyjwt.encode(
        {
            "sub": "user-admin-uuid",
            "email": "admin@tonevault.test",
            "aud": "authenticated",
            "iss": "https://demo-proj.supabase.co/auth/v1",
            "exp": int(now + 3600),
            "user_metadata": {"full_name": "Alex Owner"},
        },
        "unit-test-hs256-secret-key-32bytes!",
        algorithm="HS256",
    )
    claims = verify_supabase_jwt(hs_tok)
    assert claims["sub"] == "user-admin-uuid"
    assert claims["email"] == "admin@tonevault.test"
    assert claims["display_name"] == "Alex Owner"

    # ES256 JWKS verification (modern Supabase Asymmetric Signing Keys)
    ec_priv = ec.generate_private_key(ec.SECP256R1())
    ec_pub = ec_priv.public_key()
    monkeypatch.setattr(auth_mod, "_fetch_supabase_jwks", lambda force_refresh=False: {"kid-es1": (ec_pub, "ES256")})
    es_tok = pyjwt.encode(
        {
            "sub": "user-bandmate-uuid",
            "email": "bandmate@tonevault.test",
            "aud": "authenticated",
            "iss": "https://demo-proj.supabase.co/auth/v1",
            "exp": int(now + 3600),
        },
        ec_priv,
        algorithm="ES256",
        headers={"kid": "kid-es1"},
    )
    es_claims = verify_supabase_jwt(es_tok)
    assert es_claims["sub"] == "user-bandmate-uuid"

    with pytest.raises(AuthRequiredError):
        verify_supabase_jwt("not.a.valid.jwt")

    # 3. Seed legacy default-owner real item + encrypted marketplace credential BEFORE first admin login
    toggle_marketplace("reverb", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    legacy_item = create_item_record(
        {"sku": "LEGACY-AMP-01", "title": "1966 Fender Deluxe Reverb", "base_price": 2400.0, "total_quantity": 1},
        db_path=db_path,
    )
    import marketplace_auth as ma_mod

    monkeypatch.setattr(
        ma_mod,
        "_http_request",
        lambda *a, **kw: (200, json.dumps({"shop": {"id": 42, "name": "OwnerShop"}, "email": "admin@tonevault.test"})),
    )
    save_and_verify_credentials("reverb", {"access_token": "live-reverb-secret-xyz"}, db_path=db_path)
    conn = get_connection(db_path)
    raw_db_tok = conn.execute(
        "SELECT access_token FROM marketplace_credentials WHERE marketplace_id = 'reverb'"
    ).fetchone()["access_token"]
    assert raw_db_tok.startswith("enc:v1:")
    assert "live-reverb-secret-xyz" not in raw_db_tok

    # 4. Uninvited user is blocked (InviteOnlyAccessError)
    with pytest.raises(InviteOnlyAccessError):
        ensure_invited_user(
            {"sub": "stranger-uuid", "email": "stranger@example.com"},
            db_path=db_path,
            materials_dir=materials_dir,
        )

    # 5. First Admin login claims legacy default-owner items & credentials atomically
    admin_user = ensure_invited_user(claims, db_path=db_path, materials_dir=materials_dir)
    assert admin_user["role"] == "admin"
    with user_scope(admin_user["id"]):
        st_admin = build_dashboard_state(db_path=db_path, current_user=admin_user)
        assert any(i["sku"] == "LEGACY-AMP-01" for i in st_admin["items"])
        assert get_auth_status_for_marketplace("reverb", db_path=db_path)["authenticated"] is True
        admin_folder = create_folder("Studio Outboard", db_path=db_path)
        admin_order = create_order_and_materials(
            {"item_id": legacy_item["id"], "marketplace_id": "reverb", "buyer_name": "Buyer A"},
            db_path=db_path,
            materials_dir=materials_dir,
        )
        assert admin_order["user_id"] == admin_user["id"]

    # 6. Invite Bandmate -> gets isolated workspace, zero visibility into Admin data, can reuse same SKU
    add_invited_email("bandmate@tonevault.test", role="user", invited_by="admin@tonevault.test", db_path=db_path)
    bandmate = ensure_invited_user(es_claims, db_path=db_path, materials_dir=materials_dir)
    assert bandmate["role"] == "user"

    with user_scope(bandmate["id"]):
        st_b = build_dashboard_state(db_path=db_path, current_user=bandmate)
        assert st_b["items"] == []
        assert st_b["orders"] == []
        assert len(list_folders(db_path=db_path)) == 1  # Starter "Musical Gear" folder
        assert get_auth_status_for_marketplace("reverb", db_path=db_path)["authenticated"] is False

        # Bandmate can create an item with the exact same SKU as Admin without collision
        b_item = create_item_record(
            {"sku": "LEGACY-AMP-01", "title": "Bandmate Boss DS-1", "base_price": 55.0, "total_quantity": 1},
            db_path=db_path,
        )
        assert b_item["user_id"] == bandmate["id"]
        update_app_settings({"origin_zip": "90210"}, db_path=db_path)
        assert get_app_settings(db_path=db_path)["origin_zip"] == "90210"

        # Cross-tenant mutation attempts fail cleanly
        with pytest.raises(ValueError):
            update_item_attributes(legacy_item["id"], {"title": "Hacked"}, db_path=db_path)
        with pytest.raises(ValueError):
            delete_folder(admin_folder["id"], db_path=db_path)
        with pytest.raises(ValueError):
            delete_inventory(scope="sku", sku="GTR-FEND-1998-SB", db_path=db_path)

        # Revocable API tokens work & isolate cleanly
        tok = create_user_api_token("Bandmate Ext", db_path=db_path)
        assert tok["token"].startswith("tv_pat_")
        authed = authenticate_api_token(tok["token"], db_path=db_path)
        assert authed["id"] == bandmate["id"]
        revoke_user_api_token(tok["id"], db_path=db_path)
        with pytest.raises(AuthRequiredError):
            authenticate_api_token(tok["token"], db_path=db_path)

    # Admin's origin_zip & items were completely untouched by Bandmate
    with user_scope(admin_user["id"]):
        assert get_app_settings(db_path=db_path)["origin_zip"] != "90210"
        st_admin_2 = build_dashboard_state(db_path=db_path, current_user=admin_user)
        assert not any(i["title"] == "Bandmate Boss DS-1" for i in st_admin_2["items"])


def test_intelligent_listing_spellcheck_ignores_brands_models_gear_and_persists_user_dictionary(isolated_env) -> None:
    """Verify domain-aware spellchecking ignores brands, models, SKUs, HTML, URLs, proper nouns, and isolates custom dictionaries per tenant user."""
    from auth import user_scope
    from spellcheck_engine import (
        add_user_dictionary_word,
        list_user_dictionary_words,
        remove_user_dictionary_word,
        spellcheck_listing_fields,
    )

    db_path, _ = isolated_env

    # 1. Clean gear listing with brands, models, specs, acronyms, HTML, URL, and email has ZERO issues
    clean = spellcheck_listing_fields(
        {
            "title": "1998 Fender American Vintage Stratocaster — 3-Color Sunburst",
            "description": "<p>Minty Stratocaster with Analogman mod, Strymon BigSky ready, 12AX7 friendly, 9V DC, USA MIJ/MIM compatible. Visit https://reverb.com/shop/test or email seller@example.com.</p>",
            "finish_color": "3-Color Sunburst",
        },
        context={"brand": "Fender", "model": "Stratocaster", "sku": "GTR-FEND-1998-SB"},
        db_path=db_path,
    )
    assert clean["engine_available"] is True
    assert clean["issue_count"] == 0
    assert clean["issues"] == []

    # 2. Real typos are caught with case-matched top suggestions while bespoke item brand/model & proper nouns are ignored
    typos = spellcheck_listing_fields(
        {
            "title": "2024 Xyzzotron Flangerbox Electrc Guitr",
            "description": "Excelent conditon! Inlcudes orignal hardshell case. Bought at Sam Ash in Brooklyn for my Xyzzotron Flangerbox.",
            "finish_color": "Sunbrst Nitro",
        },
        context={"brand": "Xyzzotron", "model": "Flangerbox", "sku": "PED-XYZ-01"},
        db_path=db_path,
    )
    by_word = {(i["field"], i["word"]): i["suggestions"] for i in typos["issues"]}
    assert ("title", "Electrc") in by_word and "Electric" in by_word[("title", "Electrc")]
    assert ("title", "Guitr") in by_word and by_word[("title", "Guitr")][0] == "Guitar"
    assert ("description", "Excelent") in by_word and by_word[("description", "Excelent")][0] == "Excellent"
    assert ("description", "conditon") in by_word and by_word[("description", "conditon")][0] == "condition"
    assert ("description", "orignal") in by_word and by_word[("description", "orignal")][0] == "original"
    assert ("finish_color", "Sunbrst") in by_word and by_word[("finish_color", "Sunbrst")][0] == "Sunburst"
    flagged_words_lower = {i["word"].lower() for i in typos["issues"]}
    for must_ignore in ("xyzzotron", "flangerbox", "sam", "ash", "brooklyn", "nitro", "hardshell"):
        assert must_ignore not in flagged_words_lower

    # 3. Per-user custom dictionary isolation: Alice ignores "bizzarogear", Bob still sees it flagged
    with user_scope("user-alice"):
        r_before = spellcheck_listing_fields({"description": "Custom bizzarogear wiring."}, db_path=db_path)
        assert any(i["normalized"] == "bizzarogear" for i in r_before["issues"])
        words = add_user_dictionary_word("bizzarogear", db_path=db_path)
        assert "bizzarogear" in words
        r_after = spellcheck_listing_fields({"description": "Custom bizzarogear wiring."}, db_path=db_path)
        assert r_after["issue_count"] == 0

    with user_scope("user-bob"):
        assert "bizzarogear" not in list_user_dictionary_words(db_path=db_path)
        r_bob = spellcheck_listing_fields({"description": "Custom bizzarogear wiring."}, db_path=db_path)
        assert any(i["normalized"] == "bizzarogear" for i in r_bob["issues"])

    with user_scope("user-alice"):
        rem = remove_user_dictionary_word("bizzarogear", db_path=db_path)
        assert "bizzarogear" not in rem


def test_ebay_save_and_propagate_updates_published_offer_and_trading_fallback(isolated_env) -> None:
    """Verify Save & Propagate pushes updated description, price, qty, and category to live eBay Offers (and falls back to ReviseFixedPriceItem for Trading listings)."""
    import io
    import json as _json
    import urllib.error
    from unittest.mock import patch

    from app import create_item_record
    from live_sync import sync_item_live_channels
    from marketplaces import toggle_marketplace, update_item_attributes

    db_path, _ = isolated_env
    toggle_marketplace("ebay", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, account_label, verified_at
        ) VALUES ('ebay', 'oauth', 'ebay-live-tok', 'eBaySeller', ?)
        """,
        (time.time(),),
    )

    it_offer = create_item_record(
        {
            "sku": "REV-105273411",
            "title": "DigiTech RP-20 Valve 2000s - Bronze",
            "description": "<p>Original stale description.</p>",
            "brand": "DigiTech",
            "model": "RP-20 Valve",
            "category": "Effects Pedals",
            "condition": "Good",
            "base_price": 100.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    _attach_remote_listing(conn, it_offer["id"], "ebay", "900169117436", status="active", listing_url="https://www.ebay.com/itm/900169117436")

    it_trading = create_item_record(
        {
            "sku": "REV-TRADING-01",
            "title": "Boss DD-3 Digital Delay",
            "description": "<p>Old trading description.</p>",
            "brand": "Boss",
            "model": "DD-3",
            "category": "Effects Pedals",
            "condition": "Very Good",
            "base_price": 95.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    _attach_remote_listing(conn, it_trading["id"], "ebay", "335700001122", status="active", listing_url="https://www.ebay.com/itm/335700001122")

    # Edit both items via update_item_attributes (same path as Save & Propagate)
    update_item_attributes(
        it_offer["id"],
        {
            "title": "DigiTech RP-20 Valve 2000s - Updated Title",
            "description": "<p>In good condition: comes with AC adapter.</p>",
            "base_price": 115.0,
        },
        source="app",
        db_path=db_path,
    )
    update_item_attributes(
        it_trading["id"],
        {
            "title": "Boss DD-3 Digital Delay MIJ",
            "description": "<p>Updated Trading API description &amp; specs.</p>",
            "base_price": 110.0,
        },
        source="app",
        db_path=db_path,
    )

    recorded_calls = []

    def fake_ebay_http(req, timeout=15.0, **kwargs):
        method = req.get_method()
        url = req.full_url
        body_text = req.data.decode("utf-8") if req.data else ""
        recorded_calls.append((method, url, body_text))

        if method == "PUT" and "/sell/inventory/v1/inventory_item/" in url:
            return MockHttpResponse(204, "")
        if method == "GET" and "/sell/inventory/v1/offer?sku=REV-105273411" in url:
            return MockHttpResponse(
                200,
                {
                    "offers": [
                        {
                            "offerId": "OFF-998877",
                            "sku": "REV-105273411",
                            "marketplaceId": "EBAY_US",
                            "format": "FIXED_PRICE",
                            "status": "PUBLISHED",
                            "listing": {"listingId": "900169117436", "listingStatus": "ACTIVE"},
                            "categoryId": "99999",
                            "listingDescription": "<p>Original stale description.</p>",
                            "availableQuantity": 1,
                            "merchantLocationKey": "tonevault-us-11218",
                            "pricingSummary": {"price": {"value": "100.00", "currency": "USD"}},
                            "listingPolicies": {
                                "fulfillmentPolicyId": "fp-1",
                                "paymentPolicyId": "pp-1",
                                "returnPolicyId": "rp-1",
                            },
                        }
                    ]
                },
            )
        if method == "PUT" and url.endswith("/sell/inventory/v1/offer/OFF-998877"):
            payload = _json.loads(body_text)
            # Simulate eBay rejecting category change on first PUT; accept fallback with existing categoryId
            if payload.get("categoryId") != "99999":
                raise urllib.error.HTTPError(
                    url,
                    400,
                    "Bad Request",
                    {},
                    io.BytesIO(b'{"errors":[{"errorId":25002,"message":"Category cannot be changed on active listing."}]}'),
                )
            return MockHttpResponse(204, "")
        if method == "GET" and "/sell/inventory/v1/offer?sku=REV-TRADING-01" in url:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b'{"errors":[{"errorId":25713}]}'))
        if method == "POST" and url.endswith("/ws/api.dll"):
            return MockHttpResponse(
                200,
                "<ReviseFixedPriceItemResponse xmlns='urn:ebay:apis:eBLBaseComponents'><Ack>Success</Ack><ItemID>335700001122</ItemID></ReviseFixedPriceItemResponse>",
            )
        raise AssertionError(f"Unexpected eBay HTTP call: {method} {url}")

    with patch("urllib.request.urlopen", side_effect=fake_ebay_http):
        res_offer = sync_item_live_channels(it_offer["id"], marketplace_id="ebay", db_path=db_path)
        assert res_offer["synced_count"] == 1
        assert res_offer["error_count"] == 0

        res_trading = sync_item_live_channels(it_trading["id"], marketplace_id="ebay", db_path=db_path)
        assert res_trading["synced_count"] == 1
        assert res_trading["error_count"] == 0

    # Verify Offer PUT updated listingDescription & price, stripped read-only keys, preserved listingPolicies, and retried category fallback
    offer_puts = [
        _json.loads(body)
        for m, u, body in recorded_calls
        if m == "PUT" and u.endswith("/sell/inventory/v1/offer/OFF-998877")
    ]
    assert len(offer_puts) == 2
    final_offer_put = offer_puts[-1]
    assert final_offer_put["listingDescription"] == "<p>In good condition: comes with AC adapter.</p>"
    assert final_offer_put["pricingSummary"]["price"]["value"] == "115.00"
    assert final_offer_put["availableQuantity"] == 1
    assert final_offer_put["listingPolicies"]["fulfillmentPolicyId"] == "fp-1"
    assert final_offer_put["merchantLocationKey"] == "tonevault-us-11218"
    assert final_offer_put["categoryId"] == "99999"
    for ro_key in ("offerId", "sku", "marketplaceId", "format", "status", "listing"):
        assert ro_key not in final_offer_put

    # Verify Trading API ReviseFixedPriceItem fallback sent updated Title, Description, StartPrice, Quantity
    trading_posts = [body for m, u, body in recorded_calls if m == "POST" and u.endswith("/ws/api.dll")]
    assert len(trading_posts) == 1
    assert "<ItemID>335700001122</ItemID>" in trading_posts[0]
    assert "<Title>Boss DD-3 Digital Delay MIJ</Title>" in trading_posts[0]
    assert "<StartPrice>110.00</StartPrice>" in trading_posts[0]
    assert "Updated Trading API description" in trading_posts[0]


def test_init_db_repairs_broken_items_legacy_foreign_keys_non_destructively(tmp_path) -> None:
    """Regression test: init_db() must automatically repair SQLite 3.26+ 'REFERENCES items_legacy' child FKs without losing any rows."""
    import sqlite3

    from app import create_item_record
    from db import close_connections, get_connection, init_db
    from marketplaces import update_item_attributes

    broken_db = tmp_path / "broken_legacy_fk.db"
    init_db(broken_db)
    it = create_item_record(
        {
            "sku": "FK-REPAIR-1",
            "title": "Ibanez TS9 Tube Screamer",
            "brand": "Ibanez",
            "model": "TS9",
            "category": "Effects Pedals",
            "base_price": 85.0,
            "total_quantity": 1,
        },
        db_path=broken_db,
    )
    close_connections()

    # Reproduce the exact SQLite 3.26+ corruption (renaming items -> items_legacy without legacy_alter_table=ON)
    raw = sqlite3.connect(str(broken_db))
    items_sql = raw.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='items'").fetchone()[0]
    raw.execute("PRAGMA foreign_keys=OFF;")
    raw.execute("PRAGMA legacy_alter_table=OFF;")
    raw.execute("ALTER TABLE items RENAME TO items_legacy;")
    raw.execute(items_sql)
    raw.execute("INSERT INTO items SELECT * FROM items_legacy;")
    raw.execute("DROP TABLE items_legacy;")
    raw.commit()

    # Confirm the corruption exists and causes 'no such table: main.items_legacy'
    bad_tables = raw.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE '%items_legacy%'"
    ).fetchall()
    assert len(bad_tables) >= 1
    raw.execute("PRAGMA foreign_keys=ON;")
    with pytest.raises(sqlite3.OperationalError, match="no such table: main.items_legacy"):
        raw.execute(
            "INSERT INTO cart_reservations (id, user_id, item_id, marketplace_id, buyer_session, quantity, status, fencing_token, created_at, expires_at) VALUES ('res-test', 'default-owner', ?, 'reverb', 'b', 1, 'active', 1, 0, 10)",
            (it["id"],),
        )
    raw.close()

    # Running init_db() must self-heal every broken table non-destructively
    init_db(broken_db)
    conn = get_connection(broken_db)
    remaining_bad = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='table' AND sql LIKE '%_legacy%'"
    ).fetchall()
    assert remaining_bad == []
    assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []

    # Verify original item & listings are preserved and FK-checked writes/updates succeed cleanly
    row = conn.execute("SELECT sku, title FROM items WHERE id = ?", (it["id"],)).fetchone()
    assert row is not None and row["sku"] == "FK-REPAIR-1"
    conn.execute(
        "INSERT INTO cart_reservations (id, user_id, item_id, marketplace_id, buyer_session, quantity, status, fencing_token, created_at, expires_at) VALUES ('res-test-after', 'default-owner', ?, 'reverb', 'b', 1, 'active', 1, 0, 10)",
        (it["id"],),
    )
    updated = update_item_attributes(it["id"], {"title": "Ibanez TS9 Repaired"}, source="app", db_path=broken_db)
    assert updated["title"] == "Ibanez TS9 Repaired"
    close_connections()


def test_gcp_deploy_scripts_syntax_and_autodeploy_timer_removed() -> None:
    """Verify deploy/gcp-e2-micro scripts pass bash -n, auto-deploy cron is removed, and update.sh cleans up legacy units."""
    import subprocess

    repo_root = Path(__file__).resolve().parent.parent
    deploy_dir = repo_root / "deploy" / "gcp-e2-micro"

    for removed in ("auto-deploy.sh", "tonevault-autodeploy.service", "tonevault-autodeploy.timer"):
        assert not (deploy_dir / removed).exists()

    for script_name in ("update.sh", "bootstrap.sh", "backup-db.sh", "supabase-keepalive.sh"):
        chk = subprocess.run(["bash", "-n", str(deploy_dir / script_name)], capture_output=True, text=True)
        assert chk.returncode == 0, f"bash -n failed for {script_name}: {chk.stderr}"

    update_txt = (deploy_dir / "update.sh").read_text(encoding="utf-8")
    bootstrap_txt = (deploy_dir / "bootstrap.sh").read_text(encoding="utf-8")
    assert "systemctl disable --now tonevault-autodeploy.timer" in update_txt
    assert "systemctl enable --now tonevault-autodeploy.timer" not in update_txt
    assert "tonevault-autodeploy" not in bootstrap_txt


def test_reverb_order_polling_product_id_links_pending_review_and_read_orders_scope_error(
    isolated_env, enable_primary_channels
) -> None:
    """Verify Reverb orders match via product_id/_links/REV-SKU/title, poll awaiting_shipment, and log 403 read_orders errors."""
    import io
    import urllib.error

    from app import create_item_record
    from live_sync import _POLL_ERROR_LAST_LOGGED, poll_live_marketplace_orders
    from marketplaces import toggle_marketplace

    db_path, mats_dir = isolated_env
    _POLL_ERROR_LAST_LOGGED.clear()
    enable_primary_channels("reverb", "ebay", "etsy")
    toggle_marketplace("facebook_personal", enabled=True, accepted_fee_disclosure=True, db_path=db_path)

    conn = get_connection(db_path)
    now = time.time()
    conn.execute(
        "INSERT INTO marketplace_credentials (marketplace_id, auth_mode, access_token, account_label, verified_at) VALUES ('reverb', 'token', 'rev-tok', 'ReverbShop', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO marketplace_credentials (marketplace_id, auth_mode, access_token, account_label, verified_at) VALUES ('ebay', 'token', 'eb-tok', 'eBayShop', ?)",
        (now,),
    )

    # 1. Joyo Baatsin imported from Reverb: synthesized SKU REV-88776655, Reverb external_listing_id = '88776655', no custom SKU on Reverb
    joyo = create_item_record(
        {
            "sku": "REV-88776655",
            "title": "Joyo R-Series R-11 Baatsin 2020 - Green",
            "brand": "Joyo",
            "model": "R-11 Baatsin",
            "category": "Effects Pedals",
            "condition": "Very Good",
            "base_price": 45.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    conn.execute("UPDATE items SET is_demo = 0 WHERE id = ?", (joyo["id"],))
    _attach_remote_listing(conn, joyo["id"], "reverb", "88776655", status="active")
    _attach_remote_listing(conn, joyo["id"], "ebay", "334455667788", status="active")
    _attach_remote_listing(conn, joyo["id"], "facebook_personal", "999111", status="active", listing_url="https://www.facebook.com/marketplace/item/999111/")

    # 2. Second item only returned via /my/orders/selling/awaiting_shipment with _links.web_listing.href (no product_id/sku)
    rack = create_item_record(
        {
            "sku": "RACK-ALESIS-MV4",
            "title": "Alesis MidiVerb 4 Dual Channel Processor",
            "brand": "Alesis",
            "model": "MidiVerb 4",
            "category": "Pro Audio / Studio",
            "condition": "Good",
            "base_price": 120.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    conn.execute("UPDATE items SET is_demo = 0 WHERE id = ?", (rack["id"],))
    _attach_remote_listing(conn, rack["id"], "reverb", "77665544", status="active")

    joyo_status = {"status": "pending_review"}
    awaiting_ship_enabled = {"enabled": False}
    outbound_urls = []

    def fake_urlopen(req, timeout=15.0, **kwargs):
        url = req.full_url
        method = req.get_method()
        if method in ("PUT", "POST", "PATCH") and "/ws/api.dll" not in url:
            outbound_urls.append((method, url))
        if "/my/orders/selling/all" in url:
            # Official Reverb v3.0 payload: uses product_id (NO listing_id, NO sku) + real USPS tracking + _links.web
            return MockHttpResponse(
                200,
                {
                    "orders": [
                        {
                            "order_number": "REV-ORD-JOYO-1",
                            "product_id": "88776655",
                            "status": joyo_status["status"],
                            "title": "Joyo R-Series R-11 Baatsin 2020 - Green",
                            "buyer_name": "Sam Guitarist",
                            "amount_product": {"amount": "45.00"},
                            "shipping": {"amount": "9.50"},
                            "shipping_provider": "USPS",
                            "shipping_code": "9205590416480800478251",
                            "shipping_address": {
                                "name": "Sam Guitarist",
                                "street_address": "123 Pedal Ln",
                                "locality": "Brooklyn",
                                "region": "NY",
                                "postal_code": "11218",
                            },
                            "_links": {
                                "web": {"href": "https://reverb.com/my/selling/orders/REV-ORD-JOYO-1"},
                                "listing": {"href": "https://reverb.com/api/listings/88776655"},
                                "web_listing": {"href": "https://reverb.com/item/88776655-joyo-r-11-baatsin"},
                            },
                        }
                    ]
                },
            )
        if "/my/orders/selling/awaiting_shipment" in url:
            if awaiting_ship_enabled["enabled"]:
                rack_order = {
                    "order_number": "REV-ORD-RACK-2",
                    "status": "paid",
                    "title": "Alesis MidiVerb 4 Dual Channel Processor",
                    "buyer_name": "Studio Buyer",
                    "amount_product": {"amount": "120.00"},
                    "_links": {
                        "web_listing": {"href": "https://reverb.com/item/77665544-alesis-midiverb-4"},
                    },
                }
                if awaiting_ship_enabled.get("tracking"):
                    rack_order["shipping_provider"] = "UPS"
                    rack_order["shipping_code"] = awaiting_ship_enabled["tracking"]
                return MockHttpResponse(200, {"orders": [rack_order]})
            return MockHttpResponse(200, {"orders": []})
        if "/my/orders/selling/unpaid" in url:
            return MockHttpResponse(200, {"orders": []})
        if "/sell/fulfillment/v1/order" in url:
            return MockHttpResponse(200, {"orders": []})
        if "/ws/api.dll" in url:
            return MockHttpResponse(
                200, "<GetOrdersResponse xmlns='urn:ebay:apis:eBLBaseComponents'><OrderArray></OrderArray></GetOrdersResponse>"
            )
        return MockHttpResponse(200, {})

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        # Step 1: pending_review -> holds stock via Paxos
        r1 = poll_live_marketplace_orders(db_path=db_path, materials_dir=mats_dir)
        assert r1["errors"] == []
        assert len(r1["processed"]) == 1
        assert r1["processed"][0]["action"] == "held_awaiting_payment"
        assert r1["processed"][0]["item_sku"] == "REV-88776655"

        # Step 2: transitions to paid + awaiting_shipment surfaces the MidiVerb order via _links.web_listing.href
        joyo_status["status"] = "paid"
        awaiting_ship_enabled["enabled"] = True
        r2 = poll_live_marketplace_orders(db_path=db_path, materials_dir=mats_dir)
        assert r2["errors"] == []
        actions = {(p["item_sku"], p["action"]) for p in r2["processed"]}
        assert ("REV-88776655", "converted_awaiting_payment_to_sale") in actions
        assert ("RACK-ALESIS-MV4", "committed_live_sale") in actions

        # Step 2b: Subsequent poll after label purchase backfills real UPS tracking onto existing MidiVerb order
        rack_ord_before = conn.execute(
            "SELECT tracking_is_real, external_order_url FROM orders WHERE item_id = ?", (rack["id"],)
        ).fetchone()
        assert int(rack_ord_before["tracking_is_real"]) == 0
        assert rack_ord_before["external_order_url"] == "https://reverb.com/my/selling/orders/REV-ORD-RACK-2"

        awaiting_ship_enabled["tracking"] = "1Z999AA10123456784"
        poll_live_marketplace_orders(db_path=db_path, materials_dir=mats_dir)
        rack_ord_after = conn.execute(
            "SELECT tracking_number, tracking_is_real, shipping_carrier FROM orders WHERE item_id = ?", (rack["id"],)
        ).fetchone()
        assert int(rack_ord_after["tracking_is_real"]) == 1
        assert rack_ord_after["tracking_number"] == "1Z999AA10123456784"
        assert rack_ord_after["shipping_carrier"] == "UPS"

    # Verify Joyo order real tracking, official Reverb URL, NOT VALID POSTAGE HTML label, and FB Personal mark_sold
    joyo_row = conn.execute("SELECT sold_quantity, reserved_quantity FROM items WHERE id = ?", (joyo["id"],)).fetchone()
    assert joyo_row["sold_quantity"] == 1
    assert joyo_row["reserved_quantity"] == 0
    joyo_ord = dict(
        conn.execute(
            "SELECT * FROM orders WHERE item_id = ?", (joyo["id"],)
        ).fetchone()
    )
    assert joyo_ord["marketplace_id"] == "reverb"
    assert joyo_ord["buyer_shipping_paid"] == pytest.approx(9.50, abs=0.01)
    assert joyo_ord["external_order_id"] == "REV-ORD-JOYO-1"
    assert joyo_ord["external_order_url"] == "https://reverb.com/my/selling/orders/REV-ORD-JOYO-1"
    assert joyo_ord["tracking_number"] == "9205590416480800478251"
    assert int(joyo_ord["tracking_is_real"]) == 1
    assert joyo_ord["shipping_carrier"] == "USPS"

    from materials import render_printable_html
    label_html = render_printable_html("label", joyo_ord, joyo, "Reverb")
    assert "NOT VALID POSTAGE" in label_html
    assert "https://reverb.com/my/selling/orders/REV-ORD-JOYO-1" in label_html
    assert "9205590416480800478251" in label_html

    # Verify init_db() non-destructive backfill restores external_order_url and tracking_is_real if cleared
    conn.execute(
        "UPDATE orders SET external_order_id = '', external_order_url = '', tracking_is_real = 0, tracking_number = 'REF-OLD' WHERE id = ?",
        (joyo_ord["id"],),
    )
    conn.commit()
    from db import init_db
    init_db(db_path)
    backfilled = conn.execute(
        "SELECT external_order_id, external_order_url, tracking_number, tracking_is_real FROM orders WHERE id = ?",
        (joyo_ord["id"],),
    ).fetchone()
    assert backfilled["external_order_id"] == "REV-ORD-JOYO-1"
    assert backfilled["external_order_url"] == "https://reverb.com/my/selling/orders/REV-ORD-JOYO-1"
    assert backfilled["tracking_number"] == "9205590416480800478251"
    assert int(backfilled["tracking_is_real"]) == 1

    fb_pending = conn.execute(
        "SELECT action, status FROM fb_pending_actions WHERE item_id = ?", (joyo["id"],)
    ).fetchone()
    assert fb_pending is not None and fb_pending["action"] == "mark_sold" and fb_pending["status"] == "pending"

    # Step 3: Reverb HTTP 403 missing read_orders scope returns actionable hint and logs live_order_poll_error
    def fake_403_urlopen(req, timeout=15.0, **kwargs):
        url = req.full_url
        if "/my/orders/selling/all" in url:
            raise urllib.error.HTTPError(
                url, 403, "Forbidden", hdrs=None, fp=io.BytesIO(b'{"message":"Missing required scope read_orders"}')
            )
        if "/sell/fulfillment/v1/order" in url:
            return MockHttpResponse(200, {"orders": []})
        if "/ws/api.dll" in url:
            return MockHttpResponse(
                200, "<GetOrdersResponse xmlns='urn:ebay:apis:eBLBaseComponents'><OrderArray></OrderArray></GetOrdersResponse>"
            )
        return MockHttpResponse(200, {})

    with patch("urllib.request.urlopen", side_effect=fake_403_urlopen):
        r3 = poll_live_marketplace_orders(db_path=db_path, materials_dir=mats_dir)
        assert any(e["marketplace_id"] == "reverb" and "read_orders" in e["error"] for e in r3["errors"])

    err_ev = conn.execute(
        "SELECT event_type, summary FROM sync_events WHERE event_type = 'live_order_poll_error' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert err_ev is not None and "read_orders" in err_ev["summary"]


def test_mark_order_shipped_and_push_live_tracking_all_channels(isolated_env) -> None:
    """Verify mark_order_shipped + push_live_shipment_tracking for Reverb, eBay (Fulfillment->Trading fallback), Etsy, manual channels, and demo gate."""
    import io
    import urllib.error

    from app import create_item_record, create_order_and_materials, mark_order_shipped
    from marketplaces import toggle_marketplace

    db_path, mats_dir = isolated_env
    for mp in ("reverb", "ebay", "etsy", "facebook_personal"):
        toggle_marketplace(mp, enabled=True, accepted_fee_disclosure=True, db_path=db_path)

    conn = get_connection(db_path)
    now = time.time()
    conn.execute(
        "INSERT INTO marketplace_credentials (marketplace_id, auth_mode, access_token, account_label, verified_at) VALUES ('reverb', 'token', 'rev-tok', 'ReverbShop', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO marketplace_credentials (marketplace_id, auth_mode, access_token, account_label, verified_at) VALUES ('ebay', 'oauth', 'eb-tok', 'eBayShop', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO marketplace_credentials (marketplace_id, auth_mode, api_key, access_token, shop_or_user_id, account_label, verified_at) VALUES ('etsy', 'oauth', 'et-key', 'et-tok', '55443322', 'EtsyShop', ?)",
        (now,),
    )
    conn.commit()

    def _make_real_order(sku: str, mp_id: str, ext_id: str, raw_json: dict | None = None):
        it = create_item_record(
            {
                "sku": sku,
                "title": f"Real Gear {sku}",
                "brand": "Boss",
                "model": "DD-7",
                "category": "Effects Pedals",
                "condition": "Excellent",
                "base_price": 120.0,
                "total_quantity": 1,
                "is_demo": False,
            },
            db_path=db_path,
        )
        ord_rec = create_order_and_materials(
            {
                "item_id": it["id"],
                "marketplace_id": mp_id,
                "external_order_id": ext_id,
                "buyer_name": "Jordan Buyer",
                "buyer_email": "jordan@example.com",
                "ship_street": "123 Tone Way",
                "ship_city": "Brooklyn",
                "ship_state": "NY",
                "ship_zip": "11218",
            },
            db_path=db_path,
            materials_dir=mats_dir,
        )
        if raw_json is not None:
            conn.execute(
                """
                INSERT INTO external_orders_processed (
                    id, user_id, marketplace_id, external_order_id, order_state, item_id,
                    local_order_id, raw_order_json, processed_at
                ) VALUES (?, 'default-owner', ?, ?, 'paid', ?, ?, ?, ?)
                """,
                (f"ext-{sku}", mp_id, ext_id, it["id"], ord_rec["id"], json.dumps(raw_json), now),
            )
            conn.commit()
        return ord_rec

    rev_order = _make_real_order("SHIP-REV-1", "reverb", "27068964")
    eb_order = _make_real_order(
        "SHIP-EB-1",
        "ebay",
        "12-15575-16432",
        raw_json={"orderId": "12-15575-16432", "lineItems": [{"lineItemId": "LI-99", "quantity": 1}]},
    )
    et_order = _make_real_order("SHIP-ET-1", "etsy", "3344556677", raw_json={"receipt_id": 3344556677})
    fb_order = _make_real_order("SHIP-FB-1", "facebook_personal", "")

    # 1. Reverb push succeeds + sends send_notification=True
    captured = []

    def fake_ship_http(req, timeout=15.0, **kwargs):
        url = req.full_url
        body_txt = req.data.decode("utf-8") if req.data else ""
        captured.append((req.get_method(), url, body_txt, dict(req.header_items())))
        if "/my/orders/selling/27068964/ship" in url:
            return MockHttpResponse(200, {"message": "Order marked as shipped"})
        if "/sell/fulfillment/v1/order/12-15575-16432/shipping_fulfillment" in url:
            raise urllib.error.HTTPError(url, 403, "Forbidden", hdrs=None, fp=io.BytesIO(b'{"errors":[{"message":"Missing sell.fulfillment scope"}]}'))
        if "/ws/api.dll" in url:
            return MockHttpResponse(
                200,
                "<CompleteSaleResponse xmlns='urn:ebay:apis:eBLBaseComponents'><Ack>Success</Ack></CompleteSaleResponse>",
            )
        if "/shops/55443322/receipts/3344556677/tracking" in url:
            return MockHttpResponse(200, {"receipt_id": 3344556677})
        raise AssertionError(f"Unexpected HTTP call: {url}")

    with patch("urllib.request.urlopen", side_effect=fake_ship_http):
        res_rev = mark_order_shipped(
            rev_order["id"],
            {"carrier": "USPS", "tracking_number": "9400111899223344556677", "push_to_marketplace": True},
            db_path=db_path,
            materials_dir=mats_dir,
        )
        assert res_rev["order"]["fulfillment_status"] == "shipped"
        assert res_rev["order"]["shipped_at"] is not None
        assert int(res_rev["order"]["tracking_is_real"]) == 1
        assert res_rev["remote_push"]["pushed"] is True
        assert res_rev["remote_push"]["method"] == "reverb_ship_api"
        rev_body = json.loads(captured[0][2])
        assert rev_body == {"provider": "USPS", "tracking_number": "9400111899223344556677", "send_notification": True}

        # 2. eBay Sell Fulfillment 403 -> automatic Trading API CompleteSale fallback
        res_eb = mark_order_shipped(
            eb_order["id"],
            {"carrier": "UPS", "tracking_number": "1Z999AA10123456784", "push_to_marketplace": True},
            db_path=db_path,
            materials_dir=mats_dir,
        )
        assert res_eb["order"]["fulfillment_status"] == "shipped"
        assert res_eb["remote_push"]["pushed"] is True
        assert res_eb["remote_push"]["method"] == "ebay_trading_complete_sale"
        xml_sent = captured[-1][2]
        assert "<OrderID>12-15575-16432</OrderID>" in xml_sent
        assert "<Shipped>true</Shipped>" in xml_sent
        assert "<ShipmentTrackingNumber>1Z999AA10123456784</ShipmentTrackingNumber>" in xml_sent
        assert "<ShippingCarrierUsed>UPS</ShippingCarrierUsed>" in xml_sent

        # 3. Etsy receipt tracking upload
        res_et = mark_order_shipped(
            et_order["id"],
            {"carrier": "FedEx", "tracking_number": "789012345678", "push_to_marketplace": True},
            db_path=db_path,
            materials_dir=mats_dir,
        )
        assert res_et["remote_push"]["pushed"] is True
        assert res_et["remote_push"]["method"] == "etsy_receipt_tracking_api"
        et_body = json.loads(captured[-1][2])
        assert et_body == {"tracking_code": "789012345678", "carrier_name": "fedex", "send_bcc": False}

        # 4. Manual channel (Facebook Marketplace Personal): local-only + updated .eml receipt with real tracking
        calls_before_fb = len(captured)
        res_fb = mark_order_shipped(
            fb_order["id"],
            {"carrier": "USPS", "tracking_number": "9205590416480800478251", "push_to_marketplace": True},
            db_path=db_path,
            materials_dir=mats_dir,
        )
        assert len(captured) == calls_before_fb
        assert res_fb["order"]["fulfillment_status"] == "shipped"
        assert int(res_fb["order"]["tracking_is_real"]) == 1
        assert res_fb["remote_push"]["pushed"] is False
        assert res_fb["remote_push"]["reason"] == "no_public_tracking_api"
        eml_text = Path(res_fb["order"]["email_eml_path"]).read_text(encoding="utf-8", errors="ignore")
        assert "9205590416480800478251" in eml_text

        # 5. Demo item order MUST be strictly blocked from pushing tracking live
        demo_order = create_order_and_materials(
            {
                "item_id": "item-fender-strat-62",
                "marketplace_id": "reverb",
                "external_order_id": "99999999",
                "buyer_name": "Demo Buyer",
                "buyer_email": "demo@example.com",
                "ship_street": "1 Demo Ln",
                "ship_city": "Nashville",
                "ship_state": "TN",
                "ship_zip": "37203",
            },
            db_path=db_path,
            materials_dir=mats_dir,
        )
        calls_before_demo = len(captured)
        res_demo = mark_order_shipped(
            demo_order["id"],
            {"carrier": "USPS", "tracking_number": "9400111899999999999999", "push_to_marketplace": True},
            db_path=db_path,
            materials_dir=mats_dir,
        )
        assert len(captured) == calls_before_demo
        assert res_demo["remote_push"]["pushed"] is False
        assert res_demo["remote_push"]["reason"] == "demo_item_blocked"

    # 6. Reverb HTTP 403 surfaces actionable write_orders scope hint
    def fake_rev_403(req, timeout=15.0, **kwargs):
        raise urllib.error.HTTPError(
            req.full_url, 403, "Forbidden", hdrs=None, fp=io.BytesIO(b'{"message":"Missing write_orders"}')
        )

    with patch("urllib.request.urlopen", side_effect=fake_rev_403):
        res_403 = mark_order_shipped(
            rev_order["id"],
            {"carrier": "USPS", "tracking_number": "9400111899223344556677", "push_to_marketplace": True},
            db_path=db_path,
            materials_dir=mats_dir,
        )
        assert res_403["remote_push"]["pushed"] is False
        assert "write_orders" in res_403["remote_push"]["error"]


def test_new_marketplaces_fees_exports_and_community_bst_workflow(isolated_env, monkeypatch) -> None:
    """Verify 7 new marketplaces (GOAT, Whatnot, StockX, Grailed, ThredUp, Vinted, Vestiaire), async BST discovery, custom groups, Reddit inbox sync, and Accept Offer -> 60m Paxos hold + prep."""
    from app import create_item_record, create_order_and_materials
    from community_bst import (
        accept_community_offer,
        add_custom_community_group,
        build_community_state,
        create_or_publish_community_post,
        decline_community_offer,
        discover_communities_for_category,
        ingest_community_message,
        list_community_groups_for_item,
        parse_offer_from_message,
        poll_reddit_bst_messages,
        trigger_category_discovery_async,
    )
    from inventory_ops import export_marketplace_listings
    from marketplaces import calculate_marketplace_fees, get_user_marketplace, toggle_marketplace

    db_path, mats_dir = isolated_env

    # 1. Verify exact 2026 fee calculators on all 7 new marketplaces + FB/Reddit BST
    goat_mp = get_user_marketplace("goat", db_path=db_path)
    goat_fee = calculate_marketplace_fees(goat_mp, item_price=200.0, shipping_charged_to_buyer=15.0)
    # 9.5% of 200 ($19) + $5 flat + 2.9% of $176 ($5.10) = $29.10
    assert goat_fee["commission_fee"] == 19.0
    assert goat_fee["per_order_fee"] == 5.0
    assert goat_fee["total_fees"] == 29.10

    vinted_mp = get_user_marketplace("vinted", db_path=db_path)
    vinted_fee = calculate_marketplace_fees(vinted_mp, item_price=150.0, shipping_charged_to_buyer=10.0)
    assert vinted_fee["total_fees"] == 0.0

    grailed_mp = get_user_marketplace("grailed", db_path=db_path)
    gr_low = calculate_marketplace_fees(grailed_mp, item_price=80.0, shipping_charged_to_buyer=10.0)
    gr_high = calculate_marketplace_fees(grailed_mp, item_price=200.0, shipping_charged_to_buyer=10.0)
    assert gr_low["commission_fee"] == 4.80  # 6% < $120
    assert gr_high["commission_fee"] == 18.0  # 9% >= $120

    thredup_mp = get_user_marketplace("thredup", db_path=db_path)
    assert calculate_marketplace_fees(thredup_mp, item_price=60.0, payout_mode="direct_listing")["total_fees"] == 0.0
    assert calculate_marketplace_fees(thredup_mp, item_price=60.0, payout_mode="clean_out_consignment")["total_fees"] > 30.0

    vest_mp = get_user_marketplace("vestiaire", db_path=db_path)
    vest_low = calculate_marketplace_fees(vest_mp, item_price=60.0)
    vest_mid = calculate_marketplace_fees(vest_mp, item_price=500.0)
    assert vest_low["commission_fee"] == 12.0 and vest_low["processing_fee"] == 3.0
    assert vest_mid["commission_fee"] == 85.0 and vest_mid["processing_fee"] == 15.0

    wn_mp = get_user_marketplace("whatnot", db_path=db_path)
    assert calculate_marketplace_fees(wn_mp, item_price=100.0, category="Electronics")["commission_fee"] == 5.0
    assert calculate_marketplace_fees(wn_mp, item_price=100.0, category="Sneakers")["commission_fee"] == 8.0

    sx_mp = get_user_marketplace("stockx", db_path=db_path)
    sx_fee = calculate_marketplace_fees(sx_mp, item_price=300.0)
    assert sx_fee["commission_fee"] == 27.0 and sx_fee["processing_fee"] == 9.0 and sx_fee["per_order_fee"] == 5.0

    # 2. Verify CSV export works for Whatnot (with valid weight-tier Shipping Profile) while uploader-less channels are disabled
    import csv as _csv
    import io as _io

    wn_csv = export_marketplace_listings("whatnot", fmt="csv", db_path=db_path)
    assert wn_csv["exported_count"] >= 1
    wn_rows = list(_csv.DictReader(_io.StringIO(wn_csv["content_text"])))
    assert all(r["Shipping Profile"] in ("0-1 oz", "4-7 oz", "8-11 oz", "12-15 oz", "1-2 lbs", "2-3 lbs", "3-4 lbs", "4-5 lbs", "5-10 lbs", "10-20 lbs", "20+ lbs") for r in wn_rows)
    with pytest.raises(ValueError):
        export_marketplace_listings("whatnot", fmt="json", db_path=db_path)

    for disabled_mp in ("goat", "stockx", "grailed", "thredup", "vinted", "vestiaire", "facebook_groups", "reddit_bst"):
        with pytest.raises(ValueError):
            export_marketplace_listings(disabled_mp, fmt="csv", db_path=db_path)
        with pytest.raises(ValueError):
            export_marketplace_listings(disabled_mp, fmt="json", db_path=db_path)

    # 3. Verify live Reddit subreddit discovery + honest FB search links (NOT fake groups in community_groups)
    monkeypatch.delenv("COMMUNITY_DISCOVERY_OFFLINE", raising=False)

    def fake_reddit_search(req, timeout=15.0, **kwargs):
        url = req.full_url
        if "reddit.com/subreddits/search.json" in url:
            return MockHttpResponse(
                200,
                {
                    "data": {
                        "children": [
                            {
                                "data": {
                                    "display_name": "SneakerSwapLive",
                                    "title": "Sneaker Buy Sell Trade",
                                    "public_description": "Buy sell and trade sneakers worldwide",
                                    "subscribers": 42000,
                                    "over18": False,
                                }
                            }
                        ]
                    }
                },
            )
        if "oauth.reddit.com/api/submit" in url:
            return MockHttpResponse(
                200,
                {"json": {"errors": [], "data": {"id": "abc999", "name": "t3_abc999", "url": "https://www.reddit.com/r/sneakermarket/comments/abc999/"}}},
            )
        if "oauth.reddit.com/message/inbox" in url:
            return MockHttpResponse(
                200,
                {
                    "data": {
                        "children": [
                            {
                                "kind": "t1",
                                "data": {
                                    "name": "t1_offer777",
                                    "id": "offer777",
                                    "author": "kicksbuyer",
                                    "subject": "comment reply",
                                    "link_title": "[WTS] [US-NY] [H] Jordan 1 Bred [W] $320",
                                    "body": "PM'd — would you take $290 shipped to 90210?",
                                    "context": "/r/sneakermarket/comments/abc999/wts/offer777/",
                                    "was_comment": True,
                                    "created_utc": time.time(),
                                },
                            }
                        ]
                    }
                },
            )
        if "oauth.reddit.com/api/comment" in url:
            return MockHttpResponse(200, {"json": {"errors": []}})
        raise AssertionError(f"Unexpected HTTP call: {url}")

    with patch("urllib.request.urlopen", side_effect=fake_reddit_search):
        disc = discover_communities_for_category("Sneakers", db_path=db_path)
        assert disc["status"] == "completed"
        assert disc["reddit_found"] >= 2  # r/SneakerSwapLive + r/sneakermarket
        assert disc["facebook_new"] == 0  # Fake /groups/search/ links are never stored as real FB groups
        assert len(disc["fb_search_links"]) >= 1

        # Trigger async background discovery for a brand-new category and wait briefly
        async_job = trigger_category_discovery_async("Video Games", db_path=db_path)
        assert async_job["queued"] is True
        deadline = time.time() + 5.0
        while time.time() < deadline:
            st = build_community_state(db_path=db_path)
            if any(g["handle_or_url"] == "r/GameSale" for g in st["groups"]):
                break
            time.sleep(0.05)
        st = build_community_state(db_path=db_path)
        assert any(g["handle_or_url"] == "r/GameSale" for g in st["groups"])
        assert not any("facebook.com/groups/search/" in str(g.get("handle_or_url") or "") for g in st["groups"])

        # 4. Custom groups attached to category AND to an individual item
        real_item = create_item_record(
            {
                "sku": "SNK-AJ1-BRED",
                "title": "Air Jordan 1 Retro High Bred",
                "brand": "Nike",
                "model": "Air Jordan 1",
                "category": "Sneakers",
                "condition": "Excellent",
                "base_price": 320.0,
                "total_quantity": 1,
                "is_demo": False,
            },
            db_path=db_path,
        )
        cat_grp = add_custom_community_group(
            {"platform": "facebook_group", "scope_type": "category", "category": "Sneakers", "handle_or_url": "https://www.facebook.com/groups/brooklyn-sneakers-bst/", "name": "Brooklyn Sneakers BST"},
            db_path=db_path,
        )
        item_grp = add_custom_community_group(
            {"platform": "reddit", "scope_type": "item", "item_id": real_item["id"], "handle_or_url": "r/JordanCollectorsBST"},
            db_path=db_path,
        )
        matched_groups = list_community_groups_for_item(real_item["id"], db_path=db_path)
        matched_ids = {g["id"] for g in matched_groups}
        assert cat_grp["id"] in matched_ids
        assert item_grp["id"] in matched_ids

        # 5. Live Reddit OAuth post submission blocks unedited timestamp placeholder, succeeds with real timestamp URL, and blocks demo items!
        toggle_marketplace("reddit_bst", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
        conn = get_connection(db_path)
        conn.execute(
            "INSERT INTO marketplace_credentials (marketplace_id, auth_mode, access_token, account_label, verified_at) VALUES ('reddit_bst', 'oauth', 'red-tok', 'Reddit u/seller', ?)",
            (time.time(),),
        )
        conn.commit()

        reddit_grp = next(g for g in matched_groups if g["handle_or_url"] == "r/sneakermarket")
        with pytest.raises(ValueError, match="timestamped photo URL"):
            create_or_publish_community_post(real_item["id"], reddit_grp["id"], {"submit_live": True}, db_path=db_path)

        posted = create_or_publish_community_post(
            real_item["id"],
            reddit_grp["id"],
            {"submit_live": True, "timestamp_photo_url": "https://imgur.com/a/realTimestamp99"},
            db_path=db_path,
        )
        assert posted["post"]["status"] == "posted"
        assert posted["post"]["external_post_id"] == "t3_abc999"

        with pytest.raises(PermissionError):
            create_or_publish_community_post(
                "item-fender-strat-62",
                reddit_grp["id"],
                {"submit_live": True, "timestamp_photo_url": "https://imgur.com/a/demo"},
                db_path=db_path,
            )

        # 6. Poll Reddit inbox -> auto-matches post abc999 to real_item and parses $290 offer!
        polled = poll_reddit_bst_messages(db_path=db_path)
        assert polled["ingested_count"] == 1
        offer_msg = polled["messages"][0]
        assert offer_msg["item_id"] == real_item["id"]
        assert int(offer_msg["is_offer"]) == 1
        assert offer_msg["detected_offer_amount"] == 290.0

        # Tightened offer parser rejects false positives like bare "PM'd" or "take 2 days"
        assert parse_offer_from_message("", "I'll take it!", asking_price=199.0)["detected_offer_amount"] == 199.0
        assert parse_offer_from_message("", "Just saying cool color!")["is_offer"] is False
        assert parse_offer_from_message("", "PM'd")["is_offer"] is False
        assert parse_offer_from_message("", "Will this take 2 days to arrive?")["is_offer"] is False

        # 7. Accept Offer -> creates 60-min Paxos Cart Hold + payment/shipping prep + sends Reddit reply
        acc = accept_community_offer(
            offer_msg["id"],
            {"accepted_price": 290.0, "buyer_zip": "90210", "send_reddit_reply": True},
            db_path=db_path,
        )
        assert acc["reservation"]["status"] == "active"
        assert acc["payment_prep"]["accepted_price"] == 290.0
        assert acc["payment_prep"]["recommended_shipping"]["cost"] > 0
        assert acc["payment_prep"]["reddit_reply"]["sent"] is True
        # Item is now held (0 available)
        it_after = conn.execute("SELECT total_quantity, reserved_quantity FROM items WHERE id = ?", (real_item["id"],)).fetchone()
        assert int(it_after["reserved_quantity"]) == 1

        # 8. Decline & release hold works cleanly, then re-accept without buyer_zip -> checkout_prefill.ship_zip is "" (never fake "90210")
        dec = decline_community_offer(offer_msg["id"], db_path=db_path)
        assert dec["released_hold"] is True
        it_released = conn.execute("SELECT reserved_quantity FROM items WHERE id = ?", (real_item["id"],)).fetchone()
        assert int(it_released["reserved_quantity"]) == 0

        acc2 = accept_community_offer(offer_msg["id"], {"accepted_price": 295.0}, db_path=db_path)
        assert acc2["payment_prep"]["checkout_prefill"]["ship_zip"] == ""
        ord_res = create_order_and_materials(
            {
                **acc2["payment_prep"]["checkout_prefill"],
                "buyer_email": "kicks@example.com",
                "ship_street": "100 Main St",
                "ship_city": "Beverly Hills",
                "ship_state": "CA",
                "ship_zip": "90210",
            },
            db_path=db_path,
            materials_dir=mats_dir,
        )
        assert ord_res["sale_price"] == 295.0
        msg_final = conn.execute("SELECT status FROM community_messages WHERE id = ?", (offer_msg["id"],)).fetchone()
        assert msg_final["status"] == "converted"

    # Also verify Facebook Group comment ingestion
    fb_ing = ingest_community_message(
        {
            "platform": "facebook_group",
            "source_type": "group_comment",
            "sender_handle": "Alex Drummer",
            "body": "Interested! Offer $1650 for the Fender Strat",
        },
        db_path=db_path,
    )
    assert fb_ing["ingested"] is True
    assert fb_ing["message"]["detected_offer_amount"] == 1650.0


def test_audit_fixes_qa_mode_haversine_pricing_stockx_bonanza_and_smtp(isolated_env, monkeypatch) -> None:
    """Verify admin-only QA mode, shadow-listing migration cleanup, Haversine USPS zones, EasyPost encryption, live pricing push + global rules, StockX/Bonanza live APIs, 50-state ZIP lookup, and fixed SMTP delivery."""
    from cryptography.fernet import Fernet

    from app import create_item_record
    from community_bst import _zip_to_us_state
    from db import (
        get_app_settings,
        get_decrypted_easypost_api_key,
        init_db,
        update_app_settings,
    )
    from live_sync import (
        delist_live_marketplace_listing,
        push_live_price_to_marketplace,
        push_live_quantity_to_marketplace,
    )
    from marketplace_auth import fetch_my_for_sale_listings
    from marketplaces import toggle_marketplace
    from materials import try_send_smtp_email
    from pricing import apply_global_channel_pricing_rule, update_marketplace_pricing_rule
    from shipping_optimizer import compare_shipping_options, estimate_usps_zone

    db_path, _ = isolated_env
    fkey = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("TONEVAULT_ENCRYPTION_KEY", fkey)

    # 1. QA/Debug Mode defaults OFF, requires admin role to toggle, and EasyPost key is encrypted write-only
    s0 = get_app_settings(db_path=db_path)
    assert s0["qa_debug_mode"] is False
    assert s0["easypost_configured"] is False
    assert "easypost_api_key" not in s0

    with pytest.raises(PermissionError, match="Only Administrators"):
        update_app_settings({"qa_debug_mode": True}, db_path=db_path, is_admin=False)

    s1 = update_app_settings({"qa_debug_mode": True, "easypost_api_key": "EZAK_test_secret_12345"}, db_path=db_path, is_admin=True)
    assert s1["qa_debug_mode"] is True
    assert s1["easypost_configured"] is True
    assert "easypost_api_key" not in s1
    assert "EZAK_test_secret_12345" not in json.dumps(s1)
    assert get_decrypted_easypost_api_key(db_path=db_path) == "EZAK_test_secret_12345"

    # Raw DB value is encrypted
    conn = get_connection(db_path)
    raw_ep = conn.execute("SELECT easypost_api_key FROM app_settings WHERE user_id = 'default-owner'").fetchone()["easypost_api_key"]
    assert raw_ep.startswith("enc:v1:")
    assert "EZAK_test_secret_12345" not in raw_ep

    s2 = update_app_settings({"clear_easypost_api_key": True, "qa_debug_mode": False}, db_path=db_path, is_admin=True)
    assert s2["easypost_configured"] is False
    assert s2["qa_debug_mode"] is False
    assert get_decrypted_easypost_api_key(db_path=db_path) == ""

    # 2. Shadow-listing startup migration converts synthetic active rows to not_listed while preserving real remote listings
    _attach_remote_listing(conn, "item-fender-strat-62", "poshmark", "POS-A1B2C3D4E5", status="active")
    _attach_remote_listing(conn, "item-fender-strat-62", "reverb", "88776655", status="active")
    init_db(db_path)
    r_pos = conn.execute(
        "SELECT status, external_listing_id, synced_quantity FROM item_marketplace_listings WHERE item_id = 'item-fender-strat-62' AND marketplace_id = 'poshmark'"
    ).fetchone()
    r_rev = conn.execute(
        "SELECT status, external_listing_id FROM item_marketplace_listings WHERE item_id = 'item-fender-strat-62' AND marketplace_id = 'reverb'"
    ).fetchone()
    assert r_pos["status"] == "not_listed" and r_pos["external_listing_id"] == "" and r_pos["synced_quantity"] == 0
    assert r_rev["status"] == "active" and r_rev["external_listing_id"] == "88776655"

    # 3. Haversine USPS Zone accuracy & 50-state ZIP lookup
    assert estimate_usps_zone("10001", "07030") == 1  # NYC -> Hoboken (~3 miles)
    assert estimate_usps_zone("98101", "99501") >= 6  # Seattle -> Anchorage (~1,440 miles; old broken math returned 1!)
    assert estimate_usps_zone("96813", "90001") == 8  # Honolulu -> LA (~2,560 miles)
    assert estimate_usps_zone("11218", "90210") == 8  # Brooklyn -> Beverly Hills (~2,460 miles)
    assert _zip_to_us_state("11218") == "NY"
    assert _zip_to_us_state("37203") == "TN"
    assert _zip_to_us_state("98101") == "WA"
    assert _zip_to_us_state("99501") == "AK"
    assert _zip_to_us_state("96813") == "HI"
    assert _zip_to_us_state("00901") == "PR"

    # Live EasyPost quotes mark is_verified_live=True when EasyPost API responds
    with patch(
        "urllib.request.urlopen",
        return_value=MockHttpResponse(200, {"rates": [{"carrier": "USPS", "service": "GroundAdvantage", "rate": "11.45", "delivery_days": 3}]}),
    ):
        ep_res = compare_shipping_options(5.0, 12.0, 10.0, 4.0, "11218", "90210", "reverb", easypost_api_key="EZAK_live_1")
    assert ep_res["has_live_rates"] is True
    assert any(q["is_verified_live"] is True and q["cost"] == 11.45 for q in ep_res["quotes"])

    # 4. StockX API v2 + Bonanza live APIs + Pricing percent_of_base + automatic live push + Global Channel Rule
    for mp in ("stockx", "bonanza", "reverb"):
        toggle_marketplace(mp, enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    now = time.time()
    conn.execute(
        "INSERT OR REPLACE INTO marketplace_credentials (marketplace_id, auth_mode, access_token, api_key, account_label, verified_at) VALUES ('stockx', 'oauth', 'sx-tok', 'sx-api-key', 'StockX Seller', ?)",
        (now,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO marketplace_credentials (marketplace_id, auth_mode, access_token, api_key, api_secret, account_label, verified_at) VALUES ('bonanza', 'token', 'bz-tok', 'bz-dev', 'bz-cert', 'Bonanza Seller', ?)",
        (now,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO marketplace_credentials (marketplace_id, auth_mode, access_token, account_label, verified_at) VALUES ('reverb', 'token', 'rv-tok', 'Reverb Seller', ?)",
        (now,),
    )
    conn.commit()

    real_it = create_item_record(
        {"sku": "LIVE-PR-01", "title": "Nike Dunk Low Panda", "brand": "Nike", "model": "Dunk Low", "category": "Sneakers", "base_price": 200.0, "total_quantity": 1},
        db_path=db_path,
    )
    _attach_remote_listing(conn, real_it["id"], "stockx", "sx-list-999", status="active")
    _attach_remote_listing(conn, real_it["id"], "bonanza", "77889900", status="active")
    _attach_remote_listing(conn, real_it["id"], "reverb", "55667788", status="active")

    live_calls = []

    def fake_live_http(req, timeout=15.0, **kwargs):
        url = req.full_url
        method = req.get_method()
        body = req.data.decode("utf-8") if req.data else ""
        live_calls.append((method, url, body))
        if "api.stockx.com/v2/selling/listings" in url and method == "GET":
            return MockHttpResponse(
                200,
                {
                    "hasNextPage": False,
                    "listings": [
                        {
                            "listingId": "sx-list-999",
                            "status": "ACTIVE",
                            "amount": "210",
                            "product": {"title": "Nike Dunk Low Panda", "brand": "Nike", "styleId": "DD1391-100", "urlKey": "nike-dunk-low-panda"},
                            "variant": {"variantValue": "10"},
                        }
                    ],
                },
            )
        if "api.stockx.com/v2/selling/listings/sx-list-999" in url:
            return MockHttpResponse(200, {"operationId": "op-1"})
        if "api.bonanza.com/api_requests/secure_request" in url:
            return MockHttpResponse(200, {"ack": "Success", "reviseFixedPriceItemResponse": {"itemID": "77889900"}})
        if "api.reverb.com/api/listings/55667788" in url:
            return MockHttpResponse(200, {"ok": True})
        raise AssertionError(f"Unexpected live call: {method} {url}")

    with patch("urllib.request.urlopen", side_effect=fake_live_http):
        sx_listings = fetch_my_for_sale_listings("stockx", db_path=db_path)
        assert len(sx_listings) == 1 and sx_listings[0]["remote_id"] == "sx-list-999" and sx_listings[0]["price"] == 210.0

        # Updating pricing rule with percent_of_base immediately pushes live price!
        pr_res = update_marketplace_pricing_rule(real_it["id"], "stockx", "percent_of_base", percent_of_ref=110.0, db_path=db_path)
        assert pr_res["resolved_prices"]["stockx"] == 220.0
        assert sum(1 for p in pr_res["live_price_pushes"] if p.get("pushed")) == 1
        assert any(m == "PATCH" and "api.stockx.com/v2/selling/listings/sx-list-999" in u and '"amount": "220"' in b for m, u, b in live_calls)

        # Global channel pricing rule applies across all items & pushes live to Bonanza
        glob = apply_global_channel_pricing_rule("bonanza", pricing_mode="percent_of_base", percent_of_ref=105.0, db_path=db_path)
        assert glob["updated_items"] >= 1
        assert glob["live_prices_pushed"] == 1
        assert any("reviseFixedPriceItemRequest" in b and "210.0" in b for _, u, b in live_calls if "bonanza" in u)

        # StockX & Bonanza delist / qty=0 live calls
        assert push_live_quantity_to_marketplace("stockx", "sx-list-999", "LIVE-PR-01", 0, item_id=real_it["id"], db_path=db_path)["pushed"] is True
        assert delist_live_marketplace_listing("bonanza", "77889900", "LIVE-PR-01", item_id=real_it["id"], db_path=db_path)["delisted"] is True
        assert any(m == "DELETE" and "sx-list-999" in u for m, u, _ in live_calls)
        assert any("endFixedPriceItemRequest" in b for _, u, b in live_calls if "bonanza" in u)

    # 5. Fixed SMTP delivery passes actual [to_addr] (never []) and skips invalid/.local addresses safely
    eml_path = db_path.parent / "test_receipt.eml"
    eml_path.write_text("From: orders@sell.test\r\nTo: buyer@realdomain.org\r\nSubject: Receipt\r\n\r\nHello", encoding="utf-8")
    sent_rcpts = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=10):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self):
            pass

        def login(self, u, p):
            pass

        def sendmail(self, frm, rcpts, raw):
            sent_rcpts.append((frm, rcpts))

    monkeypatch.setenv("SMTP_HOST", "smtp.test.internal")
    monkeypatch.setenv("SMTP_FROM", "orders@sell.test")
    with patch("smtplib.SMTP", FakeSMTP):
        assert try_send_smtp_email(eml_path)["sent"] is True
    assert sent_rcpts == [("orders@sell.test", ["buyer@realdomain.org"])]

    # Invalid / .example recipient skips cleanly without raising
    eml_bad = db_path.parent / "test_bad.eml"
    eml_bad.write_text("From: orders@sell.test\r\nTo: buyer@example.com\r\nSubject: Receipt\r\n\r\nHello", encoding="utf-8")
    with patch("smtplib.SMTP", side_effect=AssertionError("Should skip @example.com")):
        assert try_send_smtp_email(eml_bad)["sent"] is False


def test_custom_boxed_dimensions_not_overridden_only_inventory_dims_auto_padded(isolated_env) -> None:
    """Explicit boxed dimensions are preserved verbatim; +10%/+2 lbs applies ONLY to unboxed inventory dimensions."""
    from marketplaces import update_item_attributes
    from shipping_optimizer import compare_shipping_options, resolve_item_boxed_dimensions

    db_path, _ = isolated_env

    # 1. No custom boxed dimensions -> auto-derived from inventory dimensions (+10% ceil, +2 lbs)
    auto_res = resolve_item_boxed_dimensions(
        {"weight_lbs": 10.0, "length_in": 20.0, "width_in": 10.0, "height_in": 5.0}
    )
    assert auto_res["is_custom_boxed"] is False
    assert auto_res["weight_lbs"] == 12.0
    assert (auto_res["length_in"], auto_res["width_in"], auto_res["height_in"]) == (22, 11, 6)

    # 2. Explicit boxed dimensions -> preserved verbatim with ZERO +10% or +2 lbs override
    custom_res = resolve_item_boxed_dimensions(
        {
            "weight_lbs": 10.0,
            "length_in": 20.0,
            "width_in": 10.0,
            "height_in": 5.0,
            "boxed_weight_lbs": 11.2,
            "boxed_length_in": 21.5,
            "boxed_width_in": 12.0,
            "boxed_height_in": 7.0,
        }
    )
    assert custom_res["is_custom_boxed"] is True
    assert custom_res["weight_lbs"] == 11.2
    assert (custom_res["length_in"], custom_res["width_in"], custom_res["height_in"]) == (21.5, 12.0, 7.0)

    # 3. Updating item boxed dimensions persists exact values and clearing with None reverts to auto-padding
    updated = update_item_attributes(
        "item-fender-strat-62",
        {
            "boxed_weight_lbs": 18.4,
            "boxed_length_in": 43.0,
            "boxed_width_in": 16.0,
            "boxed_height_in": 5.5,
        },
        db_path=db_path,
    )
    resolved_saved = resolve_item_boxed_dimensions(updated)
    assert resolved_saved["is_custom_boxed"] is True
    assert resolved_saved["weight_lbs"] == 18.4
    assert (resolved_saved["length_in"], resolved_saved["width_in"], resolved_saved["height_in"]) == (43.0, 16.0, 5.5)

    cleared = update_item_attributes(
        "item-fender-strat-62",
        {
            "boxed_weight_lbs": None,
            "boxed_length_in": None,
            "boxed_width_in": None,
            "boxed_height_in": None,
        },
        db_path=db_path,
    )
    resolved_cleared = resolve_item_boxed_dimensions(cleared)
    assert resolved_cleared["is_custom_boxed"] is False
    assert resolved_cleared["weight_lbs"] == round(float(cleared["weight_lbs"]) + 2.0, 2)

    # 4. compare_shipping_options echoes the exact package dimensions compared
    cmp = compare_shipping_options(
        weight_lbs=11.2,
        length_in=21.5,
        width_in=12.0,
        height_in=7.0,
        origin_zip="11218",
        dest_zip="90210",
    )
    assert cmp["weight_lbs"] == 11.2
    assert cmp["length_in"] == 21.5
    assert cmp["width_in"] == 12.0
    assert cmp["height_in"] == 7.0


def test_carrier_tracking_urls_and_email_receipt_links(isolated_env) -> None:
    """Verify canonical carrier tracking URL generation, REF-LOCAL exclusion, and HTML/text email receipt links."""
    from pathlib import Path
    from materials import generate_order_materials, render_email_receipt_html
    from shipping_optimizer import build_carrier_tracking_url

    _, mats_dir = isolated_env

    # Empty & unpaid REF-LOCAL references return ""
    assert build_carrier_tracking_url("USPS", "") == ""
    assert build_carrier_tracking_url("USPS", None) == ""
    assert build_carrier_tracking_url("USPS", "REF-LOCAL-1A2B3C4D5E") == ""
    assert build_carrier_tracking_url("UPS", "ref-local-abcdef0123") == ""

    # Major carriers
    assert (
        build_carrier_tracking_url("USPS", "9400 1118 9922 3344 5566 77")
        == "https://tools.usps.com/go/TrackConfirmAction?tLabels=9400111899223344556677"
    )
    assert (
        build_carrier_tracking_url("UPS Ground", "1Z999AA10123456784")
        == "https://www.ups.com/track?tracknum=1Z999AA10123456784"
    )
    assert (
        build_carrier_tracking_url("FedEx Home Delivery", "794644790138")
        == "https://www.fedex.com/fedextrack/?trknbr=794644790138"
    )
    assert (
        build_carrier_tracking_url("DHL Express", "1234567890")
        == "https://www.dhl.com/us-en/home/tracking.html?tracking-id=1234567890"
    )
    assert (
        build_carrier_tracking_url("OnTrac", "C10999911320231")
        == "https://www.ontrac.com/tracking/?number=C10999911320231"
    )
    assert (
        build_carrier_tracking_url("Canada Post", "4006319546148302")
        == "https://www.canadapost-postescanada.ca/track-reperage/en#/search?searchFor=4006319546148302"
    )

    # Auto-detection from tracking number format when carrier is Other / Pirate Ship / combined
    assert (
        build_carrier_tracking_url("Other", "1Z999AA10123456784")
        == "https://www.ups.com/track?tracknum=1Z999AA10123456784"
    )
    assert (
        build_carrier_tracking_url("USPS / UPS", "1Z999AA10123456784")
        == "https://www.ups.com/track?tracknum=1Z999AA10123456784"
    )
    assert (
        build_carrier_tracking_url("Pirate Ship", "9400111899223344556677")
        == "https://tools.usps.com/go/TrackConfirmAction?tLabels=9400111899223344556677"
    )
    assert (
        build_carrier_tracking_url("Other", "EA123456789US")
        == "https://tools.usps.com/go/TrackConfirmAction?tLabels=EA123456789US"
    )

    # Generic fallback & URL-encoding safety
    assert (
        build_carrier_tracking_url("Other", "GLS-998877&foo=bar")
        == "https://parcelsapp.com/en/tracking/GLS-998877%26foo%3Dbar"
    )

    # HTML & plain-text email receipts include carrier link ONLY for real tracking numbers
    sample_item = {
        "sku": "TRK-TEST-1",
        "title": "Fender Telecaster",
        "brand": "Fender",
        "model": "Telecaster",
        "year": "2022",
        "finish_color": "Butterscotch",
        "condition": "Excellent",
        "category": "Electric Guitars",
        "serial_number": "US22012345",
        "weight_lbs": 8.0,
        "length_in": 42.0,
        "width_in": 15.0,
        "height_in": 5.0,
        "seller_name": "Studio Seller",
        "seller_email": "seller@tonevault.local",
        "origin_zip": "11218",
    }
    base_order = {
        "id": "ord-trk-1",
        "order_number": "ORD-TRK-1",
        "buyer_name": "Alex Buyer",
        "buyer_email": "buyer@example.com",
        "ship_street": "123 Main St",
        "ship_city": "Brooklyn",
        "ship_state": "NY",
        "ship_zip": "11218",
        "sale_price": 1200.0,
        "buyer_shipping_paid": 35.0,
        "estimated_tax": 0.0,
        "shipping_provider": "Pirate Ship",
        "shipping_carrier": "USPS",
        "shipping_service": "Priority Mail",
        "shipping_cost": 24.50,
        "created_at": time.time(),
    }

    unpaid_order = {**base_order, "tracking_number": "REF-LOCAL-1122334455", "tracking_is_real": 0}
    unpaid_html = render_email_receipt_html(unpaid_order, sample_item, "Reverb")
    assert "REF-LOCAL-1122334455" in unpaid_html
    assert "tools.usps.com" not in unpaid_html
    assert "<a " not in unpaid_html

    # Reject non-https tracking_url injection
    unsafe_order = {
        **base_order,
        "tracking_number": "9400111899223344556677",
        "tracking_is_real": 1,
        "tracking_url": "javascript:alert(1)",
    }
    unsafe_html = render_email_receipt_html(unsafe_order, sample_item, "Reverb")
    assert "javascript:" not in unsafe_html

    real_order = {**base_order, "tracking_number": "9400111899223344556677", "tracking_is_real": 1}
    mats = generate_order_materials(real_order, sample_item, "Reverb", base_dir=mats_dir)
    expected_url = "https://tools.usps.com/go/TrackConfirmAction?tLabels=9400111899223344556677"
    assert f'href="{expected_url}"' in mats["email_html"]

    from email.parser import BytesParser
    from email.policy import default as email_default_policy

    parsed_eml = BytesParser(policy=email_default_policy).parsebytes(Path(mats["email_eml_path"]).read_bytes())
    plain_part = parsed_eml.get_body(preferencelist=("plain",)).get_content()
    html_part = parsed_eml.get_body(preferencelist=("html",)).get_content()
    assert f"Track Shipment: {expected_url}" in plain_part
    assert f'href="{expected_url}"' in html_part


def test_spellcheck_low_memory_and_latency_on_long_description(isolated_env) -> None:
    """Guard against OOM regressions: long descriptions with many unknown <=8-char words must use <5MB peak RAM and stay fast."""
    import tracemalloc
    from spellcheck_engine import _get_spellchecker, _rank_candidates_cached, spellcheck_listing_fields

    db_path, _ = isolated_env
    # Warm singleton dictionary first so tracemalloc measures only per-request allocation
    _get_spellchecker()
    _rank_candidates_cached.cache_clear()

    long_desc = (
        "Vintage Zoom 9002Pro multi-effects processor with Wah, comp, chorus, flanger, and aux thru. "
        "Weighs approx 3 lbs and runs on 9vdc power with solid specs and dims. "
        "Includes several uncataloged tokens like zqxwvut, kjmnbvc, plokiju, yhgfdsa, wertyui, "
        "xcvbnmk, asdfghj, qazwsxe, edcrfvt, tgbyhnu, ujmikol, plus mid-sentence proper nouns "
        "like Bransford, Montpelier, KestrelAudio, and Veridian. "
        "Real typos: Excelent conditon and defintely seperate guittarr tone. "
    ) * 6

    tracemalloc.start()
    try:
        t0 = time.monotonic()
        res = spellcheck_listing_fields(
            {"title": "Zoom 9002Pro 1993 - 1997 - Black", "description": long_desc},
            {"brand": "Zoom", "model": "9002Pro", "sku": "REV-105273711"},
            db_path=db_path,
        )
        elapsed = time.monotonic() - t0
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    peak_mb = peak_bytes / 1_000_000.0
    assert peak_mb < 5.0, f"Spellcheck peak allocation too high ({peak_mb:.2f} MB) — edit_distance_2 OOM risk!"
    assert elapsed < 2.0, f"Spellcheck took too long ({elapsed:.2f}s)"

    by_word = {iss["word"].lower(): iss["suggestions"] for iss in res["issues"]}
    # Common gear/measurement terms must not be falsely flagged
    for ok_word in ("multi", "approx", "lbs", "wah", "comp", "aux", "thru", "specs", "dims"):
        assert ok_word not in by_word
    # Real 1-edit and 2-edit typos must still be caught with accurate suggestions
    assert "Excellent" in by_word["excelent"]
    assert "condition" in by_word["conditon"]
    assert "definitely" in by_word["defintely"]
    assert "separate" in by_word["seperate"]
    assert "guitar" in by_word["guittarr"]


def test_live_price_push_etsy_inventory_and_ebay_offer_and_trading_ack_check(isolated_env) -> None:
    """Verify Etsy price updates use updateListingInventory (no ImportError/502) and eBay updates Sell Inventory Offers first with Trading Ack validation."""
    from unittest.mock import patch
    from app import create_item_record
    from db import get_connection
    from live_sync import push_live_price_to_marketplace
    from marketplaces import toggle_marketplace
    from pricing import update_marketplace_pricing_rule

    db_path, _ = isolated_env
    toggle_marketplace("etsy", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    toggle_marketplace("ebay", enabled=True, accepted_fee_disclosure=True, db_path=db_path)

    conn = get_connection(db_path)
    now = time.time()
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, api_key, api_secret, shop_or_user_id, account_label, verified_at
        ) VALUES ('etsy', 'oauth', 'etsy-tok', 'etsykey123', 'etsysec456', '987654', 'My Etsy Shop', ?)
        """,
        (now,),
    )
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, account_label, verified_at
        ) VALUES ('ebay', 'oauth', 'ebay-tok', 'My eBay Store', ?)
        """,
        (now,),
    )
    conn.commit()

    real_item = create_item_record(
        {
            "sku": "REV-105273711",
            "title": "Zoom 9002Pro 1993 - 1997 - Black",
            "brand": "Zoom",
            "model": "9002Pro",
            "category": "Effects Pedals",
            "condition": "Very Good",
            "base_price": 170.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    _attach_remote_listing(conn, real_item["id"], "etsy", "4637462312", status="active")
    _attach_remote_listing(conn, real_item["id"], "ebay", "900169118082", status="active")
    conn.commit()

    # 1. Etsy pricing rule update -> GET + PUT /v3/application/listings/4637462312/inventory (no ImportError!)
    etsy_calls = []

    def fake_etsy_urlopen(req, timeout=15.0, **kwargs):
        hdrs = {k.lower(): v for k, v in req.header_items()}
        body_txt = req.data.decode("utf-8") if req.data else ""
        etsy_calls.append((req.get_method(), req.full_url, body_txt, hdrs))
        if req.get_method() == "GET" and "/listings/4637462312/inventory" in req.full_url:
            return MockHttpResponse(
                200,
                {
                    "products": [
                        {
                            "product_id": 36404812583,
                            "sku": "REV-105273711",
                            "is_deleted": False,
                            "offerings": [
                                {
                                    "offering_id": 36714344406,
                                    "quantity": 1,
                                    "is_enabled": True,
                                    "is_deleted": False,
                                    "price": {"amount": 20000, "divisor": 100, "currency_code": "USD"},
                                    "readiness_state_id": 1541259977094,
                                }
                            ],
                            "property_values": [],
                        }
                    ],
                    "price_on_property": [],
                    "quantity_on_property": [],
                    "sku_on_property": [],
                    "readiness_state_on_property": [],
                },
            )
        return MockHttpResponse(200, {"products": []})

    with patch("urllib.request.urlopen", side_effect=fake_etsy_urlopen):
        pr_etsy = update_marketplace_pricing_rule(
            item_id=real_item["id"],
            marketplace_id="etsy",
            pricing_mode="fixed",
            custom_price=150.0,
            push_live=True,
            db_path=db_path,
        )
    etsy_push = next(p for p in pr_etsy["live_price_pushes"] if p["marketplace_id"] == "etsy")
    assert etsy_push["pushed"] is True
    assert etsy_push["new_price"] == 150.0
    put_call = next(c for c in etsy_calls if c[0] == "PUT" and "/listings/4637462312/inventory" in c[1])
    assert put_call[3].get("x-api-key") == "etsykey123:etsysec456"
    put_body = json.loads(put_call[2])
    assert len(put_body["products"]) == 1
    assert "product_id" not in put_body["products"][0]
    off0 = put_body["products"][0]["offerings"][0]
    assert off0 == {
        "price": 150.0,
        "quantity": 1,
        "is_enabled": True,
        "readiness_state_id": 1541259977094,
    }

    # 2. eBay live price push on a numeric listingId backed by a Sell Inventory Offer -> MUST update Offer via PUT!
    ebay_calls = []

    def fake_ebay_offer_urlopen(req, timeout=15.0, **kwargs):
        hdrs = {k.lower(): v for k, v in req.header_items()}
        body_txt = req.data.decode("utf-8") if req.data else ""
        ebay_calls.append((req.get_method(), req.full_url, body_txt, hdrs))
        if req.get_method() == "GET" and "/sell/inventory/v1/offer?sku=" in req.full_url:
            return MockHttpResponse(
                200,
                {
                    "offers": [
                        {
                            "offerId": "412026356011",
                            "sku": "REV-105273711",
                            "marketplaceId": "EBAY_US",
                            "format": "FIXED_PRICE",
                            "status": "PUBLISHED",
                            "availableQuantity": 1,
                            "categoryId": "41416",
                            "listingDescription": "Great unit",
                            "pricingSummary": {"price": {"value": "170.0", "currency": "USD"}},
                            "listing": {"listingId": "900169118082", "listingStatus": "ACTIVE"},
                        }
                    ]
                },
            )
        return MockHttpResponse(204, "")

    with patch("urllib.request.urlopen", side_effect=fake_ebay_offer_urlopen):
        res_eb = push_live_price_to_marketplace(
            "ebay", "900169118082", "REV-105273711", 150.0, item_id=real_item["id"], db_path=db_path
        )
    assert res_eb["pushed"] is True
    assert res_eb["updated_offers"] == 1
    assert not any("/ws/api.dll" in c[1] for c in ebay_calls)
    offer_put = next(c for c in ebay_calls if c[0] == "PUT" and "/sell/inventory/v1/offer/412026356011" in c[1])
    assert offer_put[3].get("content-language") == "en-US"
    offer_body = json.loads(offer_put[2])
    assert offer_body["pricingSummary"]["price"] == {"value": "150.00", "currency": "USD"}
    assert "offerId" not in offer_body and "listing" not in offer_body

    # 3. eBay Trading API fallback MUST inspect <Ack>Failure</Ack> on HTTP 200 instead of falsely claiming pushed=True!
    def fake_ebay_trading_fail(req, timeout=15.0, **kwargs):
        if "/sell/inventory/v1/offer?sku=" in req.full_url:
            return MockHttpResponse(200, {"offers": []})
        return MockHttpResponse(
            200,
            '<?xml version="1.0"?><ReviseFixedPriceItemResponse><Ack>Failure</Ack>'
            '<Errors><LongMessage>Inventory API items cannot be revised via Trading API.</LongMessage></Errors>'
            '</ReviseFixedPriceItemResponse>',
        )

    with patch("urllib.request.urlopen", side_effect=fake_ebay_trading_fail):
        res_fail = push_live_price_to_marketplace(
            "ebay", "900169118082", "REV-105273711", 150.0, item_id=real_item["id"], db_path=db_path
        )
    assert res_fail["pushed"] is False
    assert "Inventory API items cannot be revised via Trading API" in res_fail["error"]



