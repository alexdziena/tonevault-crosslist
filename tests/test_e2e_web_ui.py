"""End-to-end Playwright tests for the Material Design 3 web interface."""

from __future__ import annotations

import re
import time

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


def _fill_md(page: Page, field_id: str, value: str) -> None:
    """Fill a Material Web <md-outlined-text-field> via its inner Shadow DOM input/textarea."""
    loc = page.locator(f"#{field_id}").locator("input, textarea").first
    loc.fill(value)


def _enable_channel_via_ui(page: Page, mp_id: str) -> None:
    """Toggle a marketplace switch ON and accept its mandatory fee disclosure dialog."""
    page.locator(f"md-switch.mp-toggle[data-mp='{mp_id}']").click()
    dialog = page.locator("#fee-disclosure-dialog")
    expect(dialog).to_be_visible()
    page.locator("#btn-disclosure-confirm").click()
    expect(dialog).not_to_be_visible()


def _toggle_qa_mode_via_ui(page: Page, enabled: bool) -> None:
    """Toggle Administrator QA / Testing / Debug Mode via Settings UI."""
    page.locator("button.rail-item[data-tab='settings']").click()
    expect(page.locator("#admin-qa-mode-card")).to_be_visible()
    cb = page.locator("#set-qa-debug-mode")
    if enabled and not cb.is_checked():
        cb.check()
    elif not enabled and cb.is_checked():
        cb.uncheck()
    if enabled:
        expect(page.locator("#nav-tab-consistency")).to_be_visible()
    else:
        expect(page.locator("#nav-tab-consistency")).to_be_hidden()


def _attach_remote_listing(
    conn,
    item_id: str,
    marketplace_id: str,
    external_listing_id: str,
    status: str = "active",
    listing_url: str = "",
) -> None:
    """Attach a real remote listing row in item_marketplace_listings."""
    row = conn.execute("SELECT base_price, attribute_revision FROM items WHERE id = ?", (item_id,)).fetchone()
    base_price = float(row["base_price"]) if row else 100.0
    attr_rev = int(row["attribute_revision"]) if row else 1
    now = time.time()
    conn.execute(
        """
        INSERT INTO item_marketplace_listings (
            id, item_id, marketplace_id, external_listing_id, listing_url, status,
            pricing_mode, resolved_price, synced_quantity, synced_attribute_revision,
            last_fencing_token, remote_snapshot_json, last_synced_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'match_base', ?, 1, ?, 0, '{}', ?)
        ON CONFLICT(item_id, marketplace_id) DO UPDATE SET
            external_listing_id = excluded.external_listing_id,
            listing_url = excluded.listing_url,
            status = excluded.status,
            last_synced_at = excluded.last_synced_at
        """,
        (
            f"lst-{item_id[:8]}-{marketplace_id[:6]}-{int(now * 1000) % 100000}",
            item_id,
            marketplace_id,
            external_listing_id,
            listing_url,
            status,
            base_price,
            attr_rev,
            now,
        ),
    )
    conn.commit()


def test_e2e_channels_store_api_links_fee_disclosure_and_theme(ui_page: Page) -> None:
    page = ui_page
    expect(page.locator("#page-title")).to_contain_text("Marketplaces")

    # All 11 marketplaces appear with Store Homepage & API portal links (including Depop & Facebook Marketplace Personal)
    expect(page.locator("#panel-marketplaces .m3-card")).to_have_count(20)
    expect(page.locator("#panel-marketplaces")).to_contain_text("Depop")
    expect(page.locator("#panel-marketplaces")).to_contain_text("Facebook Marketplace (Personal)")
    reverb_store = page.locator("#panel-marketplaces a[href*='reverb.com/my/selling']")
    reverb_api = page.locator("#panel-marketplaces a[href*='reverb.com/my/api_settings']")
    expect(reverb_store).to_be_visible()
    expect(reverb_api).to_be_visible()

    # Open Fee Disclosure via Simulate Fees and test recalculation
    page.locator("md-outlined-button.btn-inspect-fees[data-mp='ebay']").click()
    expect(page.locator("#fee-disclosure-dialog")).to_be_visible()
    _fill_md(page, "sim-fee-price", "1000")
    page.locator("#sim-fee-cat").select_option("Amplifiers")
    page.locator("#btn-recalc-disclosure").click()
    expect(page.locator("#disclosure-body")).to_contain_text("13.6%")
    page.locator("#btn-disclosure-cancel").click()

    # Enable Reverb & eBay via switch -> Fee Disclosure acceptance
    _enable_channel_via_ui(page, "reverb")
    _enable_channel_via_ui(page, "ebay")
    expect(page.locator("#kpi-strip")).to_contain_text("2 / 20")

    # Toggle Supabase Studio Dark (default) / Light theme
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    page.locator("#btn-theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    page.locator("#btn-theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")


def test_e2e_inventory_crud_pricing_bulk_edit_and_live_links(ui_page: Page) -> None:
    page = ui_page
    _enable_channel_via_ui(page, "reverb")
    _enable_channel_via_ui(page, "ebay")
    _enable_channel_via_ui(page, "facebook_personal")

    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator("#panel-inventory .item-card")).to_have_count(4)
    expect(page.locator(".btn-copy-fb-personal")).to_have_count(4)
    expect(page.locator("#export-channel-select option[value='facebook_personal']")).to_have_count(1)

    # Create new gear item via Add Gear modal
    page.locator("#btn-open-new-item").click()
    expect(page.locator("#item-dialog")).to_be_visible()
    _fill_md(page, "f-title", "Boss DM-2W Waza Craft Analog Delay")
    _fill_md(page, "f-sku", "PDL-BOSS-DM2W")
    _fill_md(page, "f-brand", "Boss")
    _fill_md(page, "f-model", "DM-2W")
    page.locator("#f-category").select_option("Effects Pedals")
    page.locator("#f-condition").select_option("Mint")
    _fill_md(page, "f-price", "140")
    _fill_md(page, "f-qty", "2")
    page.locator("#btn-item-save").click()
    expect(page.locator("#item-dialog")).not_to_be_visible()
    expect(page.locator("#panel-inventory .item-card")).to_have_count(5)

    # Regression: entering text in one field then drag-selecting text in another (even past dialog edges) must NOT close Edit Attributes
    first_card = page.locator("#panel-inventory .item-card").first
    first_card.locator(".btn-edit-item").click()
    expect(page.locator("#item-dialog")).to_be_visible()
    _fill_md(page, "f-weight", "2.5")
    len_box = page.locator("#f-length input").bounding_box()
    wt_box = page.locator("#f-weight input").bounding_box()
    assert len_box and wt_box
    # Drag right in Item Length past the right edge of the dialog
    page.mouse.move(len_box["x"] + 8, len_box["y"] + len_box["height"] / 2)
    page.mouse.down()
    page.mouse.move(len_box["x"] + len_box["width"] + 90, len_box["y"] + len_box["height"] / 2, steps=8)
    page.mouse.up()
    expect(page.locator("#item-dialog")).to_be_visible()
    # Drag left in Item Weight past the left edge of the dialog
    page.mouse.move(wt_box["x"] + 40, wt_box["y"] + wt_box["height"] / 2)
    page.mouse.down()
    page.mouse.move(wt_box["x"] - 90, wt_box["y"] + wt_box["height"] / 2, steps=8)
    page.mouse.up()
    expect(page.locator("#item-dialog")).to_be_visible()
    assert page.locator("#f-weight input").input_value() == "2.5"

    # Verify Save & Propagate shows a spinning circle and disables while saving
    def _delay_patch(route):
        if route.request.method == "PATCH":
            time.sleep(0.6)
        route.continue_()

    page.route("**/api/items/*", _delay_patch)
    try:
        page.locator("#btn-item-save").click()
        expect(page.locator("#btn-item-save-spinner")).to_be_visible()
        save_busy = page.evaluate(
            """() => {
              const btn = document.querySelector('#btn-item-save');
              const innerBtn = btn?.shadowRoot?.querySelector('button');
              const spinner = document.querySelector('#btn-item-save-spinner');
              const label = document.querySelector('#btn-item-save-label');
              return {
                disabled: Boolean(btn?.disabled || innerBtn?.disabled),
                spinnerVisible: Boolean(spinner && !spinner.hidden),
                label: (label?.textContent || '').trim(),
              };
            }"""
        )
        assert save_busy == {
            "disabled": True,
            "spinnerVisible": True,
            "label": "Saving & Propagating...",
        }
        expect(page.locator("#item-dialog")).not_to_be_visible()
        expect(page.locator("#btn-item-save-spinner")).to_be_hidden()
        expect(page.locator("#btn-item-save button")).to_be_enabled()
    finally:
        page.unroute("**/api/items/*", _delay_patch)

    # Newly created local items have NOT been published remotely -> show Not Published (Local Draft) and 0 fake Live Listing links
    expect(first_card.locator("a.listing-link")).to_have_count(0)
    expect(first_card).to_contain_text("Not Published (Local Draft)")
    expect(page.locator("#btn-export-sweetwater-csv")).to_have_count(0)

    # Configure % of Another Marketplace pricing on the newly created item
    first_card.locator(".btn-config-pricing").click()
    expect(page.locator("#pricing-dialog")).to_be_visible()
    page.locator(".pr-mode[data-mp='ebay']").select_option("percent_of_marketplace")
    page.locator(".pr-ref[data-mp='ebay']").select_option("reverb")
    page.locator(".pr-pct[data-mp='ebay']").fill("110")
    page.locator(".btn-save-pr[data-mp='ebay']").click()
    expect(page.locator("#pricing-dialog")).to_contain_text("$154.00")
    page.locator("#btn-pricing-close").click()

    # Select All & Deselect All, then select 2 items for Bulk Edit
    page.locator("#btn-select-all").click()
    expect(page.locator("#selected-count-badge")).to_contain_text("5 SKUs selected")
    page.locator("#btn-select-all").click()
    expect(page.locator("#selected-count-badge")).to_contain_text("0 SKUs selected")

    page.locator("md-checkbox.sku-select-cb").nth(0).click()
    page.locator("md-checkbox.sku-select-cb").nth(1).click()
    expect(page.locator("#selected-count-badge")).to_contain_text("2 SKUs selected")

    page.locator("#btn-bulk-edit").click()
    expect(page.locator("#bulk-edit-dialog")).to_be_visible()
    expect(page.locator("#be-origin-zip")).to_have_value("37203")
    page.locator("#be-origin-zip").fill("10001")
    page.locator("#btn-bulk-edit-save").click()
    expect(page.locator("#bulk-edit-dialog")).not_to_be_visible()
    expect(page.locator("#panel-inventory .item-card").nth(0)).to_contain_text("Origin: 10001")
    expect(page.locator("#panel-inventory .item-card").nth(1)).to_contain_text("Origin: 10001")

    # Export selected 2 SKUs to Sweetwater Gear Exchange Bulk Imports CSV via unified dropdown
    page.locator("#export-channel-select").select_option("sweetwater")
    expect(page.locator("#btn-export-channel-csv")).to_contain_text("Export CSV (2)")
    expect(page.locator("#btn-export-channel-json")).to_have_attribute("disabled", "")
    expect(page.locator("#btn-export-channel-json button")).to_be_disabled()
    expect(page.locator("#export-json-btn-wrap")).to_have_attribute(
        "title",
        "Sweetwater Gear Exchange only supports CSV bulk imports — JSON export is not supported.",
    )
    expect(page.locator("#export-json-btn-wrap")).to_have_attribute(
        "data-tooltip",
        "Sweetwater Gear Exchange only supports CSV bulk imports — JSON export is not supported.",
    )
    with page.expect_download() as dl_info:
        page.locator("#btn-export-channel-csv").click()
    dl = dl_info.value
    assert dl.suggested_filename.startswith("sweetwater-gx-drafts-")
    assert dl.suggested_filename.endswith(".csv")
    csv_text = dl.path().read_text(encoding="utf-8")
    csv_lines = csv_text.strip().splitlines()
    assert len(csv_lines) == 3  # header + 2 selected SKUs
    assert "top_category,sub_category,offers_enabled,delivery_method,shipping_price" in csv_lines[0]
    import csv as _csv
    import io as _io
    from category_matcher import SWEETWATER_GX_CATEGORIES
    gx_rows = list(_csv.DictReader(_io.StringIO(csv_text)))
    assert len(gx_rows) == 2
    for gx_row in gx_rows:
        assert gx_row["top_category"] in SWEETWATER_GX_CATEGORIES
        assert gx_row["sub_category"] in SWEETWATER_GX_CATEGORIES[gx_row["top_category"]]

    # Selecting a channel without a bulk uploader (Depop) disables BOTH CSV and JSON with clear tooltip reasons
    page.locator("#export-channel-select").select_option("depop")
    expect(page.locator("#btn-export-channel-csv button")).to_be_disabled()
    expect(page.locator("#btn-export-channel-json button")).to_be_disabled()
    expect(page.locator("#export-csv-btn-wrap")).to_have_attribute("data-tooltip", re.compile(r"Depop"))

    # Selecting Generic Inventory Backup re-enables both CSV and JSON export and downloads valid JSON backup
    page.locator("#export-channel-select").select_option("generic")
    expect(page.locator("#btn-export-channel-json")).not_to_have_attribute("disabled", "")
    expect(page.locator("#btn-export-channel-json button")).to_be_enabled()
    expect(page.locator("#export-json-btn-wrap")).to_have_attribute("data-tooltip", "")
    with page.expect_download() as dl_json_info:
        page.locator("#btn-export-channel-json").click()
    dl_json = dl_json_info.value
    assert dl_json.suggested_filename.startswith("selleverything-inventory-backup-")
    assert dl_json.suggested_filename.endswith(".json")
    import json as _json
    backup_payload = _json.loads(dl_json.path().read_text(encoding="utf-8"))
    assert backup_payload["marketplace_id"] == "generic"
    assert backup_payload["exported_count"] == 2

    # Reloading stays on the last visited application page (Inventory), not Channels
    page.reload()
    expect(page.locator("#panel-inventory")).to_be_visible()
    expect(page.locator("#panel-marketplaces")).not_to_be_visible()
    expect(page.locator("#page-title")).to_contain_text("Inventory")

    # Even navigating back to bare root URL without hash restores Inventory from localStorage
    base_root = page.url.split("#")[0]
    page.goto(base_root)
    expect(page.locator("#panel-inventory")).to_be_visible()
    expect(page.locator("#page-title")).to_contain_text("Inventory")

    # Configure Origin ZIP (11218) and shipping settings on the Settings tab
    page.locator("button.rail-item[data-tab='settings']").click()
    expect(page.locator("#panel-settings")).to_be_visible()
    page.locator("#set-origin-zip").fill("11218")
    page.locator("#set-sp-primary").fill("22.50")
    page.locator("#btn-save-settings").click()
    expect(page.locator("#snackbar")).to_contain_text("Origin ZIP 11218")

    # Reload stays on Settings with saved value persisted, and Inventory shows Origin: 11218
    page.reload()
    expect(page.locator("#panel-settings")).to_be_visible()
    expect(page.locator("#set-origin-zip")).to_have_value("11218")
    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator("#panel-inventory")).to_contain_text("Origin: 11218")



def test_e2e_import_dedup_and_intense_double_confirm_delete(ui_page: Page) -> None:
    page = ui_page
    # Verify Sim Edit is hidden when QA Mode is OFF, appears when Admin toggles QA Mode ON,
    # and error snackbar does not auto-hide and can be closed manually
    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator(".btn-sim-ext-edit")).to_have_count(0)
    _toggle_qa_mode_via_ui(page, True)
    page.locator("button.rail-item[data-tab='inventory']").click()
    page.locator(".btn-sim-ext-edit").first.click()
    snackbar = page.locator("#snackbar")
    expect(snackbar).to_have_class(re.compile(r"\bshow\b"))
    expect(snackbar).to_have_class(re.compile(r"\bsnackbar-error\b"))
    expect(snackbar).to_contain_text("Enable at least one marketplace first")
    page.wait_for_timeout(4600)
    expect(snackbar).to_have_class(re.compile(r"\bshow\b"))
    page.locator("#btn-snackbar-close").click()
    expect(snackbar).not_to_have_class(re.compile(r"\bshow\b"))

    page.locator("button.rail-item[data-tab='marketplaces']").click()
    _enable_channel_via_ui(page, "reverb")
    _enable_channel_via_ui(page, "sweetwater")

    page.locator("button.rail-item[data-tab='inventory']").click()
    page.locator("#btn-open-import").click()
    expect(page.locator("#import-dialog")).to_be_visible()

    # Reverb requires auth first (scan button disabled until authenticated)
    expect(page.locator("#btn-import-scan").locator("button")).to_be_disabled()

    # Switch to Sweetwater CSV export -> paste duplicate + unique item
    page.locator("#imp-marketplace-id").select_option("sweetwater")
    expect(page.locator("#btn-import-scan").locator("button")).to_be_enabled()
    csv_text = (
        "title,sku,price,quantity,condition,serial_number\n"
        "Fender '65 Princeton Reverb Reissue,SW-DUP-PR,975,1,Mint,\n"
        "EarthQuaker Devices Plumes Overdrive,EQD-PLUMES-01,89,1,Excellent,PL-104\n"
    )
    page.locator("#impauth-export-text").fill(csv_text)
    page.locator("#btn-import-scan").click()
    expect(page.locator("#import-preview-container")).to_contain_text("Duplicates Flagged: 1")
    expect(page.locator("#import-preview-container")).to_contain_text("Unique Ready: 1")

    page.locator("#btn-import-commit").click()
    expect(page.locator("#import-dialog")).not_to_be_visible()
    expect(page.locator("#panel-inventory .item-card")).to_have_count(5)

    # Test Bulk Delete intense red-lettered double-confirmation gating
    page.locator("md-checkbox.sku-select-cb").nth(0).click()
    page.locator("md-checkbox.sku-select-cb").nth(1).click()
    page.locator("#btn-bulk-delete").click()
    expect(page.locator("#intense-delete-dialog")).to_be_visible()
    expect(page.locator("#btn-intense-del-confirm")).to_be_disabled()
    expect(page.locator("#intense-phrase-input")).to_be_disabled()

    page.locator("#intense-ack-checkbox").check()
    expect(page.locator("#intense-phrase-input")).to_be_enabled()
    page.locator("#intense-phrase-input").fill("DELETE SELECTED INVENTORY")
    expect(page.locator("#btn-intense-del-confirm")).to_be_enabled()
    page.locator("#btn-intense-del-confirm").click()
    expect(page.locator("#intense-delete-dialog")).not_to_be_visible()
    expect(page.locator("#panel-inventory .item-card")).to_have_count(3)

    # Test DELETE ALL INVENTORY intense red-lettered confirmation
    page.locator("#btn-delete-all").click()
    expect(page.locator("#intense-delete-dialog")).to_be_visible()
    page.locator("#intense-ack-checkbox").check()
    page.locator("#intense-phrase-input").fill("DELETE ALL INVENTORY")
    page.locator("#btn-intense-del-confirm").click()
    expect(page.locator("#panel-inventory")).to_contain_text("Nothing in this universe yet.")


@pytest.mark.allow_409_console
def test_e2e_paxos_cart_hold_shipping_offers_and_orders(ui_page: Page) -> None:
    from db import get_connection

    page = ui_page
    _enable_channel_via_ui(page, "reverb")
    _enable_channel_via_ui(page, "ebay")

    # 0. Verify QA/Debug Mode defaults OFF: Paxos tab, quorum pill, Sim Edit, and QA KPI are hidden
    expect(page.locator("#nav-tab-consistency")).to_be_hidden()
    expect(page.locator("#quorum-pill")).to_be_hidden()
    expect(page.locator("#kpi-strip")).to_contain_text("Awaiting Shipment")
    expect(page.locator("#kpi-strip")).not_to_contain_text("Active 60-Min Cart Holds")

    # 1. Enable Admin QA/Debug Mode -> Paxos tab & quorum pill appear; test 60-min cart hold & expiry
    _toggle_qa_mode_via_ui(page, True)
    expect(page.locator("#quorum-pill")).to_be_visible()
    page.locator("button.rail-item[data-tab='consistency']").click()
    page.locator("#hold-item-id").select_option("item-fender-strat-62")
    page.locator("#hold-mp-id").select_option("reverb")
    page.locator("#btn-trigger-cart-hold").click()

    expect(page.locator("#panel-consistency")).to_contain_text("active")
    expect(page.locator("#kpi-strip")).to_contain_text("Active 60-Min Cart Holds")
    page.locator(".btn-ff-hold").first.click()
    expect(page.locator("#panel-consistency")).to_contain_text("expired")

    # Concurrent 2-buyer race on 1-unit item -> 1 allowed, 1 blocked
    page.locator("#btn-concurrent-race").click()
    expect(page.locator("#snackbar")).to_contain_text("1 succeeded, 1 blocked")

    # 2. Shipping Optimizer shows honest ESTIMATED (Offline) badges & Pirate Ship buy-label CTA (never fake LOWEST VERIFIED)
    page.locator("button.rail-item[data-tab='shipping']").click()
    page.locator("#btn-compare-shipping").click()
    expect(page.locator("#panel-shipping")).to_contain_text("ESTIMATED (Offline)")
    expect(page.locator("#panel-shipping")).not_to_contain_text("LOWEST VERIFIED")
    expect(page.locator("#panel-shipping")).to_contain_text("Buy Label on Pirate Ship")
    expect(page.locator("#panel-shipping")).to_contain_text("Pirate Ship")

    # 3. Offers shows only genuine published remote Reverb/eBay listings (attach real listing row & reload)
    conn_e2e = get_connection()
    _attach_remote_listing(conn_e2e, "item-princeton-reverb", "reverb", "99112233", status="active")
    conn_e2e.execute("UPDATE items SET created_at = ? WHERE id = 'item-princeton-reverb'", (time.time() - 16 * 86400,))
    conn_e2e.commit()
    page.reload(wait_until="networkidle")

    page.locator("button.rail-item[data-tab='offers']").click()
    page.locator(".btn-edit-eng[data-item='item-princeton-reverb'][data-mp='reverb']").click()
    expect(page.locator("#engagement-dialog")).to_be_visible()
    _fill_md(page, "eng-watchers", "6")
    _fill_md(page, "eng-hours", "48")
    page.locator("#btn-eng-save").click()
    expect(page.locator("#engagement-dialog")).not_to_be_visible()
    expect(page.locator("#panel-offers")).to_contain_text("Enable Buyer Offers on Reverb")
    expect(page.locator("#panel-offers")).to_contain_text("Reverb Seller Dashboard")
    expect(page.locator("#panel-offers")).not_to_contain_text("STATISTICALLY OPTIMAL")
    # Cross-tab nag banner is permanently removed
    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator("#offer-prompt-banner")).to_be_hidden()

    # 4. Orders & Printable Materials + QA Email Receipt Preview / Ref Label (and NO hardcoded Alex Mercer defaults!)
    page.locator("button.rail-item[data-tab='orders']").click()
    page.locator("#btn-new-order").click()
    expect(page.locator("#checkout-dialog")).to_be_visible()
    assert page.locator("#chk-buyer-name input").input_value() == ""
    _fill_md(page, "chk-buyer-name", "Jordan Taylor")
    _fill_md(page, "chk-buyer-email", "jordan@studio.org")
    page.locator("#chk-item-id").select_option("item-prophet-rev2")
    page.locator("#chk-marketplace-id").select_option("reverb")
    page.locator("#btn-chk-submit").click()
    expect(page.locator("#checkout-dialog")).not_to_be_visible()
    # With QA Mode ON, Ref Label PDF and Preview Email Receipt are visible alongside Insert PDF & Receipt PDF
    expect(page.locator("#panel-orders")).to_contain_text("Ref Label PDF (Not Postage)")
    expect(page.locator("#panel-orders")).to_contain_text("Insert PDF")
    expect(page.locator("#panel-orders")).to_contain_text("Receipt PDF")
    expect(page.locator("#panel-orders")).to_contain_text("Preview Email Receipt")
    # Unpaid local REF-LOCAL-... reference must NOT be rendered as a clickable carrier tracking link
    assert page.locator("#panel-orders a.order-tracking-link").count() == 0

    # Verify synced external order renders the 1-click official marketplace label CTA & Verified tracking link
    conn_e2e.execute(
        """
        UPDATE orders
        SET external_order_id = '27068964',
            external_order_url = 'https://reverb.com/my/selling/orders/27068964',
            tracking_number = '9205590416480800478251',
            tracking_is_real = 1,
            shipping_carrier = 'USPS'
        """
    )
    conn_e2e.commit()
    page.reload(wait_until="networkidle")
    page.locator("button.rail-item[data-tab='orders']").click()
    expect(page.locator("#panel-orders")).to_contain_text("Open Order & Get Label on Reverb")
    expect(page.locator("#panel-orders")).to_contain_text("9205590416480800478251")
    expect(page.locator("#panel-orders")).to_contain_text("Verified from Reverb")
    expect(page.locator("#panel-orders")).to_contain_text("Awaiting Shipment")
    expect(page.locator("#panel-orders")).to_contain_text("Copy Tracking")
    expect(page.locator("#panel-orders a[href='https://reverb.com/my/selling/orders/27068964']")).to_be_visible()
    usps_link = page.locator("#panel-orders a.order-tracking-link").first
    expect(usps_link).to_be_visible()
    expect(usps_link).to_have_attribute(
        "href",
        "https://tools.usps.com/go/TrackConfirmAction?tLabels=9205590416480800478251",
    )
    expect(usps_link).to_have_attribute("target", "_blank")

    # Open Mark Shipped & Push Tracking dialog, enter real tracking, and submit
    page.locator(".btn-ship-order").first.click()
    expect(page.locator("#ship-order-dialog")).to_be_visible()
    page.locator("#ship-carrier-select").select_option("UPS")
    _fill_md(page, "ship-tracking-input", "1Z999AA10123456784")
    # Uncheck remote push so test does not hit live Reverb API (demo item would also be blocked)
    page.locator("#ship-push-channel").uncheck()
    page.locator("#btn-ship-submit").click()
    expect(page.locator("#ship-order-dialog")).not_to_be_visible()
    expect(page.locator("#panel-orders")).to_contain_text("Shipped")
    expect(page.locator("#panel-orders")).to_contain_text("1Z999AA10123456784")
    expect(page.locator("#panel-orders")).to_contain_text("Update Tracking")
    expect(page.locator(".btn-copy-tracking").first).to_be_visible()
    ups_link = page.locator("#panel-orders a.order-tracking-link").first
    expect(ups_link).to_be_visible()
    expect(ups_link).to_have_attribute("href", "https://www.ups.com/track?tracknum=1Z999AA10123456784")
    expect(ups_link).to_have_attribute("target", "_blank")

    page.locator(".btn-preview-email").first.click()
    expect(page.locator("#email-preview-dialog")).to_be_visible()
    email_frame = page.frame_locator("#email-preview-body iframe")
    expect(email_frame.locator("body")).to_contain_text("Order Confirmation")
    expect(email_frame.locator("body")).to_contain_text("1Z999AA10123456784")
    expect(email_frame.locator("a[href='https://www.ups.com/track?tracknum=1Z999AA10123456784']")).to_be_visible()
    expect(email_frame.locator("body")).not_to_contain_text("Seller Net Payout")
    page.locator("#btn-email-close").click()

    # Turning QA Mode back OFF hides Ref Label PDF, Preview Email Receipt, and .EML on Orders
    _toggle_qa_mode_via_ui(page, False)
    page.locator("button.rail-item[data-tab='orders']").click()
    expect(page.locator("#panel-orders")).not_to_contain_text("Ref Label PDF (Not Postage)")
    expect(page.locator("#panel-orders")).not_to_contain_text("Preview Email Receipt")
    expect(page.locator("#panel-orders")).to_contain_text("Insert PDF")
    expect(page.locator("#panel-orders")).to_contain_text("Receipt PDF")


def test_e2e_etsy_draft_publish_row_and_bulk_button(ui_page: Page, isolated_env) -> None:
    """Verify per-row Publish Draft button next to View Draft and bulk Publish Etsy Drafts enablement & action."""
    import time as _time
    from unittest.mock import patch

    from app import create_item_record
    from db import get_connection
    from marketplaces import toggle_marketplace
    from tests.conftest import MockHttpResponse

    db_path, _ = isolated_env
    toggle_marketplace("etsy", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, api_key, shop_or_user_id, account_label, verified_at
        ) VALUES ('etsy', 'oauth', 'etsy-tok', 'etsy-key:sec', '555123', 'ToneVault Vintage', ?)
        """,
        (_time.time(),),
    )
    it_d1 = create_item_record(
        {
            "sku": "ET-UI-1",
            "title": "Alesis Midiverb 1986",
            "brand": "Alesis",
            "model": "Midiverb",
            "category": "Pro Audio / Studio",
            "condition": "Good",
            "year": "1986",
            "base_price": 175.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    it_d2 = create_item_record(
        {
            "sku": "ET-UI-2",
            "title": "Yamaha CS2X 1999",
            "brand": "Yamaha",
            "model": "CS2X",
            "category": "Synths & Keyboards",
            "condition": "Very Good",
            "year": "1999",
            "base_price": 410.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    _attach_remote_listing(conn, it_d1["id"], "etsy", "46371111", status="draft", listing_url="https://www.etsy.com/your/shops/me/tools/listings/46371111")
    _attach_remote_listing(conn, it_d2["id"], "etsy", "46372222", status="draft", listing_url="https://www.etsy.com/your/shops/me/tools/listings/46372222")

    page = ui_page
    page.reload(wait_until="networkidle")
    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator("#panel-inventory")).to_be_visible()

    # 1. Both Etsy draft rows show Publish Draft right next to View Draft
    expect(page.locator(".btn-activate-etsy-draft")).to_have_count(2)

    # 2. Bulk Publish Etsy Drafts starts disabled with (0)
    bulk_btn = page.locator("#btn-bulk-activate-etsy-drafts")
    expect(bulk_btn).to_be_visible()
    expect(bulk_btn.locator("button")).to_be_disabled()
    expect(bulk_btn).to_contain_text("Publish Etsy Drafts (0)")

    # Selecting a demo SKU keeps bulk Publish Etsy Drafts disabled
    page.locator("md-checkbox.sku-select-cb[data-item-id='item-fender-strat-62']").click()
    expect(bulk_btn.locator("button")).to_be_disabled()
    expect(bulk_btn).to_contain_text("Publish Etsy Drafts (0)")

    # Selecting it_d2 (which has an unpublished Etsy draft) enables bulk Publish Etsy Drafts (1)
    page.locator(f"md-checkbox.sku-select-cb[data-item-id='{it_d2['id']}']").click()
    expect(bulk_btn.locator("button")).to_be_enabled()
    expect(bulk_btn).to_contain_text("Publish Etsy Drafts (1)")

    def fake_etsy_http(req, timeout=15.0, **kwargs):
        lid = req.full_url.rsplit("/", 1)[-1]
        return MockHttpResponse(200, {"listing_id": int(lid), "state": "active", "url": f"https://www.etsy.com/listing/{lid}"})

    with patch("urllib.request.urlopen", side_effect=fake_etsy_http):
        # 3. Click per-row Publish Draft on it_d1
        page.locator(f".btn-activate-etsy-draft[data-item='{it_d1['id']}']").click()
        expect(page.locator("#snackbar")).to_contain_text("Published Etsy draft live (ID: 46371111)")
        expect(page.locator(".btn-activate-etsy-draft")).to_have_count(1)

        # 4. Click bulk Publish Etsy Drafts (1) to publish it_d2
        bulk_btn.click()
        expect(page.locator("#snackbar")).to_contain_text("Published 1 Etsy draft(s) live")
        expect(page.locator(".btn-activate-etsy-draft")).to_have_count(0)
        expect(bulk_btn.locator("button")).to_be_disabled()
        expect(bulk_btn).to_contain_text("Publish Etsy Drafts (0)")


def test_e2e_ebay_draft_publish_row_and_bulk_button(ui_page: Page, isolated_env) -> None:
    """Verify per-row Publish Draft on eBay draft rows and bulk Publish eBay Drafts enablement and execution."""
    import io
    import urllib.error
    from unittest.mock import patch

    from app import create_item_record
    from db import get_connection
    from marketplaces import toggle_marketplace
    from test_unit_core import MockHttpResponse

    db_path, _ = isolated_env
    toggle_marketplace("ebay", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, account_label, verified_at
        ) VALUES ('ebay', 'oauth', 'ebay-tok', 'eBaySeller', ?)
        """,
        (time.time(),),
    )
    it_e1 = create_item_record(
        {"sku": "REV-EB-UI1", "title": "Joyo R-11 Pedal", "category": "Effects Pedals", "base_price": 45.0, "total_quantity": 1},
        db_path=db_path,
    )
    it_e2 = create_item_record(
        {"sku": "REV-EB-UI2", "title": "Yamaha CS2X Synth", "category": "Synths & Keyboards", "base_price": 235.0, "total_quantity": 1},
        db_path=db_path,
    )
    _attach_remote_listing(conn, it_e1["id"], "ebay", "REV-EB-UI1", status="draft", listing_url="https://www.ebay.com/sh/lst/active")
    _attach_remote_listing(conn, it_e2["id"], "ebay", "REV-EB-UI2", status="draft", listing_url="https://www.ebay.com/sh/lst/active")

    page = ui_page
    page.reload(wait_until="networkidle")
    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator("#panel-inventory")).to_be_visible()

    expect(page.locator(".btn-activate-ebay-draft")).to_have_count(2)
    bulk_btn = page.locator("#btn-bulk-activate-ebay-drafts")
    expect(bulk_btn).to_be_visible()
    expect(bulk_btn.locator("button")).to_be_disabled()
    expect(bulk_btn).to_contain_text("Publish eBay Drafts (0)")

    page.locator(f"md-checkbox.sku-select-cb[data-item-id='{it_e2['id']}']").click()
    expect(bulk_btn.locator("button")).to_be_enabled()
    expect(bulk_btn).to_contain_text("Publish eBay Drafts (1)")

    seq = {"n": 0}

    def fake_ebay_http(req, timeout=15.0, **kwargs):
        if "fulfillment_policy" in req.full_url:
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                {},
                io.BytesIO(b'{"errors":[{"errorId":20403,"longMessage":"User is not eligible for Business Policy."}]}'),
            )
        seq["n"] += 1
        lid = f"335700000{seq['n']}"
        return MockHttpResponse(
            200,
            f"<AddFixedPriceItemResponse xmlns='urn:ebay:apis:eBLBaseComponents'><Ack>Success</Ack><ItemID>{lid}</ItemID></AddFixedPriceItemResponse>",
        )

    with patch("urllib.request.urlopen", side_effect=fake_ebay_http):
        page.locator(f".btn-activate-ebay-draft[data-item='{it_e1['id']}']").click()
        expect(page.locator("#snackbar")).to_contain_text("Published eBay draft live (Item ID: 3357000001)")
        expect(page.locator(".btn-activate-ebay-draft")).to_have_count(1)

        bulk_btn.click()
        expect(page.locator("#snackbar")).to_contain_text("Published 1 eBay draft(s) live")
        expect(page.locator(".btn-activate-ebay-draft")).to_have_count(0)
        expect(bulk_btn.locator("button")).to_be_disabled()
        expect(bulk_btn).to_contain_text("Publish eBay Drafts (0)")


def test_e2e_facebook_personal_post_helper_modal_and_extension_autofill(ui_page: Page, isolated_env) -> None:
    """Verify Guided FB Post Helper modal field copy + live URL linking + Chrome extension content.js autofill."""
    from pathlib import Path

    from app import create_item_record
    from marketplaces import toggle_marketplace

    db_path, _ = isolated_env
    toggle_marketplace("facebook_personal", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    it = create_item_record(
        {
            "sku": "FB-UI-PEDAL-1",
            "title": "Ibanez TS9 Tube Screamer",
            "brand": "Ibanez",
            "model": "TS9",
            "category": "Effects Pedals",
            "condition": "Excellent",
            "description": "<p>Classic green overdrive pedal in minty shape.</p>",
            "base_price": 85.0,
            "total_quantity": 1,
            "origin_zip": "11218",
        },
        db_path=db_path,
    )

    page = ui_page
    page.reload(wait_until="networkidle")
    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator("#panel-inventory")).to_be_visible()

    # Open Guided Post to FB modal
    page.locator(f".btn-copy-fb-personal[data-item='{it['id']}']").click()
    dlg = page.locator("#fb-personal-dialog")
    expect(dlg).to_be_visible()
    expect(dlg).to_contain_text("Post to Facebook Marketplace (Personal) — FB-UI-PEDAL-1")
    expect(dlg).to_contain_text("Download SellAnything Extension (.zip)")
    expect(dlg).to_contain_text("Musical Instruments")
    expect(dlg).to_contain_text("Used - Like New")
    expect(dlg).to_contain_text("Classic green overdrive pedal in minty shape.")

    # Copy Title and Price fields individually and verify checkmark copied state
    page.locator(".btn-fb-copy-field[data-fb-field='title']").click()
    expect(page.locator(".fb-helper-field-row[data-fb-row='title']")).to_have_class(re.compile(r"\bcopied\b"))
    expect(page.locator(".btn-fb-copy-field[data-fb-field='title']")).to_contain_text("Copied")

    page.locator(".btn-fb-copy-field[data-fb-field='price']").click()
    expect(page.locator(".fb-helper-field-row[data-fb-row='price']")).to_have_class(re.compile(r"\bcopied\b"))

    # Copy Chrome Extension JSON payload
    page.locator("#btn-fb-copy-ext-payload").click()
    expect(page.locator("#btn-fb-copy-ext-payload")).to_contain_text("Payload Copied")

    # Save Live FB Listing URL and verify Unlink + Live Listing link appear
    _fill_md(page, "fb-live-url-input", "https://www.facebook.com/marketplace/item/777888999000/?ref=share")
    page.locator("#btn-fb-save-live-url").click()
    expect(page.locator("#snackbar")).to_contain_text("Linked live Facebook Marketplace (Personal) listing")
    expect(page.locator("#btn-fb-clear-live-url")).to_be_visible()

    # Close modal and verify Live Listing link appears on the SKU row
    page.locator("#btn-fb-personal-close").click()
    expect(dlg).not_to_be_visible()
    live_link = page.locator("a.listing-link[href='https://www.facebook.com/marketplace/item/777888999000/']")
    expect(live_link).to_have_count(1)

    # Verify Chrome Extension content.js fills a Facebook Marketplace Create Item DOM cleanly
    ext_content_js = (
        Path(__file__).resolve().parent.parent
        / "chrome_extension"
        / "fb_marketplace_autofill"
        / "content.js"
    ).read_text(encoding="utf-8")

    fb_page = page.context.new_page()
    try:
        fb_page.set_content(
            """
            <!doctype html>
            <html><body>
              <form>
                <label><span>Title</span><input id="fb-title" type="text" /></label>
                <label><span>Price</span><input id="fb-price" type="text" /></label>
                <label><span>Description</span><textarea id="fb-desc"></textarea></label>
                <label><span>Brand</span><input id="fb-brand" type="text" /></label>
                <div role="combobox" aria-label="Category" id="fb-cat-btn" onclick="document.getElementById('cat-menu').style.display='block'">Category</div>
                <div id="cat-menu" role="listbox" style="display:none;">
                  <div role="option" onclick="window.__pickedCat=this.textContent;document.getElementById('cat-menu').style.display='none'">Musical Instruments</div>
                </div>
                <div role="combobox" aria-label="Condition" id="fb-cond-btn" onclick="document.getElementById('cond-menu').style.display='block'">Condition</div>
                <div id="cond-menu" role="listbox" style="display:none;">
                  <div role="option" onclick="window.__pickedCond=this.textContent;document.getElementById('cond-menu').style.display='none'">Used - Like New</div>
                </div>
              </form>
            </body></html>
            """
        )
        fb_page.evaluate(
            """(scriptSrc) => {
                window.__tvListeners = [];
                window.chrome = {
                  runtime: {
                    onMessage: { addListener: (fn) => window.__tvListeners.push(fn) }
                  }
                };
                (0, eval)(scriptSrc);
            }""",
            ext_content_js,
        )
        result = fb_page.evaluate(
            """() => new Promise((resolve) => {
                window.__tvListeners[0](
                  {
                    type: 'TONEVAULT_FB_AUTOFILL',
                    payload: {
                      __tonevault_fb: 1,
                      title: 'Ibanez TS9 Tube Screamer',
                      price: 85.0,
                      description: 'Classic green overdrive pedal in minty shape.',
                      brand: 'Ibanez',
                      category: 'Musical Instruments',
                      condition: 'Used - Like New'
                    }
                  },
                  {},
                  resolve
                );
            })"""
        )
        assert result["ok"] is True
        assert "Title" in result["filled"]
        assert "Price ($85)" in result["filled"]
        assert "Description" in result["filled"]
        assert "Brand" in result["filled"]
        assert "Category (Musical Instruments)" in result["filled"]
        assert "Condition (Used - Like New)" in result["filled"]
        assert fb_page.locator("#fb-title").input_value() == "Ibanez TS9 Tube Screamer"
        assert fb_page.locator("#fb-price").input_value() == "85"
        assert fb_page.locator("#fb-desc").input_value() == "Classic green overdrive pedal in minty shape."
        assert fb_page.locator("#fb-brand").input_value() == "Ibanez"
        assert fb_page.evaluate("() => window.__pickedCat") == "Musical Instruments"
        assert fb_page.evaluate("() => window.__pickedCond") == "Used - Like New"
    finally:
        fb_page.close()


def test_e2e_inventory_ux_channel_filtering_search_banner_and_error_formatting(ui_page: Page, isolated_env) -> None:
    """Verify connected-channel filtering, incremental search + scoped Select All, inline banner, formatApiError, and theme persistence."""
    from unittest.mock import patch

    from app import create_item_record
    from db import get_connection
    from marketplaces import toggle_marketplace
    from test_unit_core import MockHttpResponse

    db_path, _ = isolated_env
    for mp_id in ("reverb", "etsy", "facebook_personal", "mercari", "offerup", "poshmark"):
        toggle_marketplace(mp_id, enabled=True, accepted_fee_disclosure=True, db_path=db_path)

    conn = get_connection(db_path)
    now = time.time()
    for mp_id, label, api_key, shop_id in [
        ("reverb", "ReverbShop", "", ""),
        ("etsy", "EtsyShop", "etsy-test-key", "777888"),
    ]:
        conn.execute(
            """
            INSERT INTO marketplace_credentials (
                marketplace_id, auth_mode, access_token, api_key, shop_or_user_id, account_label, verified_at
            ) VALUES (?, 'oauth', 'tok', ?, ?, ?, ?)
            """,
            (mp_id, api_key, shop_id, label, now),
        )
    it = create_item_record(
        {
            "sku": "UX-SYNTH-99",
            "title": "Roland Juno-106 Analog Poly Synth",
            "brand": "Roland",
            "model": "Juno-106",
            "category": "Synths & Keyboards",
            "condition": "Very Good",
            "base_price": 1450.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    _attach_remote_listing(conn, it["id"], "etsy", "99112233", status="draft", listing_url="https://www.etsy.com/listing/99112233")

    page = ui_page
    page.reload(wait_until="networkidle")
    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator("#panel-inventory")).to_be_visible()

    # 1. Default view hides unconnected channels (Mercari/OfferUp/Poshmark) on each card, showing 3 primary channels (Reverb, Etsy, FB Personal)
    first_card = page.locator("#panel-inventory .item-card").first
    expect(first_card.locator("tbody tr")).to_have_count(3)
    expand_btn = first_card.locator(".btn-expand-channels")
    expect(expand_btn).to_contain_text("Show 3 unconnected channels")
    expand_btn.click()
    expect(first_card.locator("tbody tr")).to_have_count(6)
    expect(first_card.locator(".btn-expand-channels")).to_contain_text("Hide 3 unconnected channels")
    first_card.locator(".btn-expand-channels").click()
    expect(first_card.locator("tbody tr")).to_have_count(3)

    # Global toggle reveals all 6 channels on every card
    toggle_all_btn = page.locator("#btn-toggle-all-channels")
    expect(toggle_all_btn).to_have_attribute("aria-pressed", "true")
    toggle_all_btn.click()
    expect(first_card.locator("tbody tr")).to_have_count(6)
    expect(page.locator("#btn-toggle-all-channels")).to_have_attribute("aria-pressed", "false")
    page.locator("#btn-toggle-all-channels").click()
    expect(first_card.locator("tbody tr")).to_have_count(3)

    # 2. Live incremental search keeps input focus and scopes Select All strictly to visible filtered SKUs
    search_input = page.locator("#inv-search-input")
    search_input.focus()
    search_input.fill("Juno-106")
    expect(page.locator("#inv-items-container .item-card")).to_have_count(1)
    assert page.evaluate("() => document.activeElement && document.activeElement.id") == "inv-search-input"

    page.locator("#btn-select-all").click()
    expect(page.locator("#selected-count-badge")).to_contain_text("1 SKU selected")
    # Clear search -> only the 1 searched SKU remains selected (not hidden SKUs)
    page.locator("#inv-search-input").fill("")
    expect(page.locator("#inv-items-container .item-card")).to_have_count(5)
    expect(page.locator("#selected-count-badge")).to_contain_text("1 SKU selected")

    # 3. Publishing an Etsy draft displays the dismissible inline #inventory-action-banner with a live link
    def fake_etsy_activate(req, timeout=15.0, **kwargs):
        return MockHttpResponse(200, {"listing_id": 99112233, "state": "active", "url": "https://www.etsy.com/listing/99112233"})

    with patch("urllib.request.urlopen", side_effect=fake_etsy_activate):
        page.locator(f".btn-activate-etsy-draft[data-item='{it['id']}']").click()
        banner = page.locator("#inventory-action-banner")
        expect(banner).to_be_visible()
        expect(banner).to_contain_text("Published Etsy draft live")
        expect(banner.locator("a.listing-link[href='https://www.etsy.com/listing/99112233']")).to_have_count(1)
        page.locator("#btn-close-inv-banner").click()
        expect(page.locator("#inventory-action-banner")).to_have_count(0)

    # 4. formatApiError parses both standard and bracket-prefixed upstream JSON errors cleanly
    err_std = page.evaluate(
        """() => formatApiError('Upstream HTTP 400 from api.ebay.com: {"errors":[{"errorId":25101,"longMessage":"Shipping package invalid"}]}')"""
    )
    assert "Error 25101" in err_std and "Shipping package invalid" in err_std
    err_bracket = page.evaluate(
        """() => formatApiError('eBay [US] error: {"errors":[{"errorId":25002,"message":"BrandMPN missing"}]}')"""
    )
    assert "Error 25002" in err_bracket and "BrandMPN missing" in err_bracket

    # 5. Theme toggle persists across reload via localStorage (Supabase Dark default -> Light -> Dark)
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    page.locator("#btn-theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    page.reload(wait_until="networkidle")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    page.locator("#btn-theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")


def test_e2e_chrome_extension_fb_scanner_and_bulk_sync_modal(ui_page: Page, isolated_env) -> None:
    """Verify Chrome extension v1.1 content.js DOM scanner on facebook.com/marketplace/you/selling and ToneVault Sync FB Links modal."""
    import json as _json
    from pathlib import Path

    from app import create_item_record
    from marketplaces import toggle_marketplace

    db_path, _ = isolated_env
    toggle_marketplace("facebook_personal", enabled=True, accepted_fee_disclosure=True, db_path=db_path)
    it1 = create_item_record(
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
    it2 = create_item_record(
        {
            "sku": "REV-103989055",
            "title": "Alesis Midiverb II Vintage Digital Reverb Rack",
            "brand": "Alesis",
            "model": "Midiverb II",
            "category": "Pro Audio / Studio",
            "base_price": 185.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )

    # 1. Verify Chrome extension content.js TONEVAULT_FB_SCAN_LISTINGS on simulated FB "Your Listings" DOM
    ext_content_js = (
        Path(__file__).resolve().parent.parent
        / "chrome_extension"
        / "fb_marketplace_autofill"
        / "content.js"
    ).read_text(encoding="utf-8")

    fb_selling_page = ui_page.context.new_page()
    try:
        fb_selling_page.set_content(
            """
            <!doctype html>
            <html><body>
              <div role="main">
                <div role="listitem">
                  <a href="/marketplace/item/900111222333/?ref=your_listings">
                    <span>Yamaha CS2X Control Synthesizer 61-Key</span>
                    <span>$495</span>
                  </a>
                  <span>Active</span>
                  <span>14 clicks on listing</span>
                  <button>Mark as sold</button>
                  <button>Boost listing</button>
                </div>
                <div role="listitem">
                  <a href="/marketplace/item/900444555666/">
                    <span>Alesis Midiverb II Digital Reverb Rack</span>
                    <span>$185</span>
                  </a>
                  <span>Active</span>
                  <button>Mark as sold</button>
                </div>
                <div role="listitem">
                  <a href="/marketplace/item/900777888999/">
                    <span>Leather Sectional Sofa</span>
                    <span>$300</span>
                  </a>
                  <span>Active</span>
                </div>
                <div role="listitem">
                  <a href="/marketplace/item/900000111222/">
                    <span>Boss DS-1 Distortion Pedal</span>
                    <span>$45</span>
                  </a>
                  <span>Sold</span>
                </div>
              </div>
            </body></html>
            """
        )
        fb_selling_page.evaluate(
            """() => {
              window.__fbListener = null;
              window.chrome = {
                runtime: {
                  onMessage: { addListener: (fn) => { window.__fbListener = fn; } }
                }
              };
            }"""
        )
        fb_selling_page.add_script_tag(content=ext_content_js)
        scan_result = fb_selling_page.evaluate(
            """() => new Promise((resolve) => {
              window.__fbListener({ type: 'TONEVAULT_FB_SCAN_LISTINGS' }, {}, resolve);
            })"""
        )
        assert scan_result["ok"] is True
        assert scan_result["count"] == 4
        by_id = {l["fb_item_id"]: l for l in scan_result["listings"]}
        assert by_id["900111222333"]["title"] == "Yamaha CS2X Control Synthesizer 61-Key"
        assert by_id["900111222333"]["price"] == 495
        assert by_id["900111222333"]["status"] == "active"
        assert by_id["900444555666"]["title"] == "Alesis Midiverb II Digital Reverb Rack"
        assert by_id["900444555666"]["status"] == "active"
        assert by_id["900000111222"]["status"] == "sold"
    finally:
        fb_selling_page.close()

    # 2. Feed scanned extension JSON into ToneVault's Sync FB Links modal and commit live links
    page = ui_page
    page.reload(wait_until="networkidle")
    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator("#panel-inventory")).to_be_visible()

    page.locator("#btn-open-fb-sync").click()
    dlg = page.locator("#fb-sync-links-dialog")
    expect(dlg).to_be_visible()

    sync_payload = _json.dumps(
        {
            "__tonevault_fb_sync": 1,
            "source": "chrome_extension",
            "listings": scan_result["listings"],
        }
    )
    page.locator("#fb-sync-input").fill(sync_payload)
    page.locator("#btn-fb-sync-preview").click()

    # 2 gear SKUs auto-matched, 1 non-gear sofa left on Manual pick / Skip, 1 sold skipped
    expect(page.locator("#fb-sync-preview-area")).to_contain_text("REV-76111042")
    expect(page.locator("#fb-sync-preview-area")).to_contain_text("REV-103989055")
    expect(page.locator("#fb-sync-preview-area")).to_contain_text("Manual pick")
    expect(page.locator("#fb-sync-preview-area")).to_contain_text("Skipped 1 inactive/duplicate")
    expect(page.locator("#btn-fb-sync-commit")).to_contain_text("Link 2 Matched SKUs")

    page.locator("#btn-fb-sync-commit").click()
    expect(dlg).not_to_be_visible()
    expect(page.locator("#inventory-action-banner")).to_contain_text("2 newly linked")
    expect(page.locator("a.listing-link[href='https://www.facebook.com/marketplace/item/900111222333/']")).to_have_count(2)  # banner + item row
    expect(page.locator("a.listing-link[href='https://www.facebook.com/marketplace/item/900444555666/']")).to_have_count(2)
    assert it1["id"] and it2["id"]


def test_e2e_delete_sku_remote_delist_checkbox_and_manual_reminder_banner(ui_page: Page, isolated_env) -> None:
    """Verify single-SKU delete modal defaults remote delist checked for real items, sends remote end calls, and renders FB Personal manual delete link in #inventory-action-banner."""
    import time
    from unittest.mock import patch

    from app import create_item_record
    from db import get_connection
    from marketplaces import toggle_marketplace
    from tests.test_unit_core import MockHttpResponse

    db_path, _ = isolated_env
    for mp in ("reverb", "etsy", "facebook_personal"):
        toggle_marketplace(mp, enabled=True, accepted_fee_disclosure=True, db_path=db_path)

    conn = get_connection(db_path)
    now = time.time()
    conn.execute(
        "INSERT OR REPLACE INTO marketplace_credentials (marketplace_id, auth_mode, access_token, account_label, verified_at) VALUES ('reverb', 'token', 'rev-tok', 'RevShop', ?)",
        (now,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO marketplace_credentials (marketplace_id, auth_mode, api_key, access_token, shop_or_user_id, account_label, verified_at) VALUES ('etsy', 'oauth', 'k:s', 'etsy-tok', '65588940', 'EtsyShop', ?)",
        (now,),
    )
    it = create_item_record(
        {
            "sku": "REV-E2E-DEL1",
            "title": "Roland Juno-60 Synthesizer",
            "brand": "Roland",
            "model": "Juno-60",
            "category": "Synths & Keyboards",
            "base_price": 2400.0,
            "total_quantity": 1,
        },
        db_path=db_path,
    )
    _attach_remote_listing(conn, it["id"], "reverb", "77112233", status="active", listing_url="https://reverb.com/item/77112233")
    _attach_remote_listing(conn, it["id"], "etsy", "4455667788", status="active", listing_url="https://www.etsy.com/listing/4455667788")
    _attach_remote_listing(conn, it["id"], "facebook_personal", "1914991896341895", status="active", listing_url="https://www.facebook.com/marketplace/item/1914991896341895/")

    page = ui_page
    page.reload(wait_until="networkidle")
    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator("#panel-inventory")).to_be_visible()

    # 1. Demo SKU delete dialog shows demo safety gate and NO remote delist checkbox
    page.locator(".btn-delete-sku[data-sku='GTR-FEND-1998-SB']").click()
    dlg = page.locator("#sku-delete-dialog")
    expect(dlg).to_be_visible()
    expect(dlg).to_contain_text("Demo item safety gate")
    expect(page.locator("#sku-delist-remote-cb")).to_have_count(0)
    page.locator("#btn-sku-del-cancel").click()
    expect(dlg).not_to_be_visible()

    # 2. Real SKU delete dialog defaults #sku-delist-remote-cb checked and shows connected channels + FB Personal hint
    page.locator(".btn-delete-sku[data-sku='REV-E2E-DEL1']").click()
    expect(dlg).to_be_visible()
    cb = page.locator("#sku-delist-remote-cb")
    expect(cb).to_be_checked()
    expect(dlg).to_contain_text("Reverb")
    expect(dlg).to_contain_text("Etsy")
    expect(dlg).to_contain_text("Manual channel reminder")

    def fake_delist(req, timeout=15.0, **kwargs):
        if req.get_method() == "PUT" and req.full_url.endswith("/api/my/listings/77112233/state/end"):
            return MockHttpResponse(200, {"message": "Ended"})
        if req.get_method() == "PATCH" and req.full_url.endswith("/v3/application/shops/65588940/listings/4455667788"):
            return MockHttpResponse(200, {"listing_id": 4455667788, "state": "inactive"})
        raise AssertionError(f"Unexpected HTTP call: {req.get_method()} {req.full_url}")

    with patch("urllib.request.urlopen", side_effect=fake_delist):
        page.locator("#btn-sku-del-confirm").click()
        expect(dlg).not_to_be_visible()

    # 3. Item removed and #inventory-action-banner reports remote ends + clickable FB Marketplace delete link
    expect(page.locator(".btn-delete-sku[data-sku='REV-E2E-DEL1']")).to_have_count(0)
    banner = page.locator("#inventory-action-banner")
    expect(banner).to_be_visible()
    expect(banner).to_contain_text("2 remote listing(s) ended")
    expect(banner).to_contain_text("1 manual delete reminder(s)")
    expect(banner.locator("a.listing-link[href='https://www.facebook.com/marketplace/item/1914991896341895/']")).to_have_count(1)


def test_e2e_inventory_folders_create_filter_move_and_safe_delete(ui_page: Page) -> None:
    """Verify Inventory Folders strip: starter Musical Gear folder, creating Video Games & Fitness Equipment folders, creating & moving items, persistence across reload, and safe folder deletion."""
    page = ui_page
    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator("#panel-inventory")).to_be_visible()

    # 1. Starter "Musical Gear" folder pill appears with all 4 demo items
    strip = page.locator("#inv-folder-strip")
    expect(strip).to_be_visible()
    expect(strip.locator(".folder-pill-btn[data-folder='all']")).to_contain_text("All Items")
    expect(strip.locator(".folder-pill-btn[data-folder='folder-musical-gear']")).to_contain_text("Musical Gear")
    expect(strip.locator(".folder-pill-btn[data-folder='folder-musical-gear'] .folder-count-badge")).to_have_text("4")

    # 2. Create "Video Games" folder using preset chip
    page.locator("#btn-new-folder").click()
    fdlg = page.locator("#folder-dialog")
    expect(fdlg).to_be_visible()
    fdlg.locator(".folder-preset-chip[data-preset-name='Video Games']").click()
    expect(page.locator("#folder-name-input")).to_have_value("Video Games")
    page.locator("#btn-folder-save").click()
    expect(fdlg).not_to_be_visible()

    # Active folder automatically switches to new empty "Video Games" folder
    expect(page.locator("#inv-items-container")).to_contain_text("Video Games has no items yet")

    # 3. Click Add Gear -> Folder dropdown auto-preselects "Video Games"
    page.locator("#btn-open-new-item").click()
    idlg = page.locator("#item-dialog")
    expect(idlg).to_be_visible()
    selected_folder_text = page.locator("#f-folder option:checked").inner_text()
    assert selected_folder_text == "Video Games"

    page.locator("#f-title input").fill("Chrono Trigger SNES")
    page.locator("#f-sku input").fill("VG-CHRONO-95")
    page.locator("#f-brand input").fill("Square")
    page.locator("#f-model input").fill("SNES")
    page.locator("#f-category").select_option("Video Games & Consoles")
    page.locator("#f-price input").fill("220")
    page.locator("#f-qty input").fill("1")
    page.locator("#btn-item-save").click()
    expect(idlg).not_to_be_visible()

    # Video Games folder now shows 1 item and persists across reload!
    expect(page.locator("#inv-items-container .item-card")).to_have_count(1)
    expect(page.locator("#inv-items-container")).to_contain_text("Chrono Trigger SNES")
    page.reload(wait_until="networkidle")
    expect(page.locator("#inv-items-container .item-card")).to_have_count(1)
    expect(page.locator("#inv-items-container")).to_contain_text("Chrono Trigger SNES")

    # 4. Create "Fitness Equipment" folder, switch to All Items, and move Chrono Trigger via per-card dropdown
    page.locator("#btn-new-folder").click()
    expect(fdlg).to_be_visible()
    page.locator("#folder-name-input").fill("Fitness Equipment")
    page.locator("#btn-folder-save").click()
    expect(fdlg).not_to_be_visible()

    page.locator("#inv-folder-strip .folder-pill-btn[data-folder='all']").click()
    expect(page.locator("#inv-items-container .item-card")).to_have_count(5)

    vg_select = page.locator("select.item-folder-select[aria-label='Folder for VG-CHRONO-95']")
    vg_select.select_option(label="Fitness Equipment")
    expect(page.locator("#inv-folder-strip")).to_contain_text("Fitness Equipment")

    # Filter to Fitness Equipment -> contains Chrono Trigger
    fit_tab = page.locator("#inv-folder-strip .folder-pill-btn", has_text="Fitness Equipment")
    fit_tab.click()
    expect(page.locator("#inv-items-container .item-card")).to_have_count(1)
    expect(page.locator("#inv-items-container")).to_contain_text("Chrono Trigger SNES")

    # 5. Delete "Fitness Equipment" folder -> confirms item is NOT deleted and moves to Unfiled
    page.locator("button.btn-delete-folder[aria-label='Delete folder Fitness Equipment']").click()
    del_dlg = page.locator("#folder-delete-dialog")
    expect(del_dlg).to_be_visible()
    expect(del_dlg).to_contain_text("will NOT be deleted")
    page.locator("#btn-folder-del-confirm").click()
    expect(del_dlg).not_to_be_visible()

    # Unfiled tab appears with count 1 and still holds Chrono Trigger SNES
    unfiled_tab = page.locator("#inv-folder-strip .folder-pill-btn[data-folder='unfiled']")
    expect(unfiled_tab).to_be_visible()
    unfiled_tab.click()
    expect(page.locator("#inv-items-container .item-card")).to_have_count(1)
    expect(page.locator("#inv-items-container")).to_contain_text("Chrono Trigger SNES")


def test_e2e_chrome_extension_v12_option1_pending_delete_and_mark_sold(ui_page: Page) -> None:
    """Verify Chrome extension v1.2 content.js Option-1 banner: never auto-runs on page load, deletes deleted SKUs, marks sold-out SKUs as Sold without deleting, and leaves unrelated FB listings untouched."""
    from pathlib import Path

    ext_content_js = (
        Path(__file__).resolve().parent.parent
        / "chrome_extension"
        / "fb_marketplace_autofill"
        / "content.js"
    ).read_text(encoding="utf-8")

    fb_page = ui_page.context.new_page()
    try:
        fb_page.set_content(
            """
            <!doctype html>
            <html><body>
              <div role="main">
                <div role="listitem" id="card-del">
                  <a href="/marketplace/item/1914991896341895/">
                    <span>Gemini BPM 500 DJ Mixer</span>
                    <span>$75</span>
                  </a>
                  <span class="st">Active</span>
                  <button type="button" class="btn-mark-sold">Mark as sold</button>
                  <button type="button" aria-label="More options" class="btn-more">...</button>
                </div>

                <div role="listitem" id="card-sold">
                  <a href="/marketplace/item/2925002907452906/">
                    <span>Alesis Midiverb II Digital Reverb</span>
                    <span>$185</span>
                  </a>
                  <span class="st">Active</span>
                  <button type="button" class="btn-mark-sold">Mark as sold</button>
                  <button type="button" aria-label="More options" class="btn-more">...</button>
                </div>

                <div role="listitem" id="card-other">
                  <a href="/marketplace/item/9999998888887777/">
                    <span>Leather Sectional Sofa</span>
                    <span>$300</span>
                  </a>
                  <span class="st">Active</span>
                  <button type="button" class="btn-mark-sold">Mark as sold</button>
                  <button type="button" aria-label="More options" class="btn-more">...</button>
                </div>
              </div>
              <div id="portal-root"></div>
              <script>
                window.__events = [];
                window.__resolved = [];
                const portal = document.getElementById('portal-root');

                function wireCard(cardId) {
                  const card = document.getElementById(cardId);
                  card.querySelector('.btn-mark-sold').addEventListener('click', () => {
                    window.__events.push(cardId + ':mark_sold_clicked');
                    portal.innerHTML = `
                      <div role="dialog" id="dlg-sold">
                        <p>Did you sell this item on Facebook?</p>
                        <button type="button" id="btn-sold-elsewhere">No, sold elsewhere</button>
                      </div>
                    `;
                    document.getElementById('btn-sold-elsewhere').addEventListener('click', () => {
                      window.__events.push(cardId + ':sold_elsewhere_confirmed');
                      card.querySelector('.st').textContent = 'Sold';
                      card.querySelector('.btn-mark-sold').textContent = 'Mark as available';
                      portal.innerHTML = '';
                    });
                  });

                  card.querySelector('.btn-more').addEventListener('click', () => {
                    window.__events.push(cardId + ':more_clicked');
                    portal.innerHTML = `
                      <div role="menu">
                        <div role="menuitem" id="mi-del">Delete listing</div>
                      </div>
                    `;
                    document.getElementById('mi-del').addEventListener('click', () => {
                      window.__events.push(cardId + ':delete_menu_clicked');
                      portal.innerHTML = `
                        <div role="dialog" id="dlg-del">
                          <p>Delete listing?</p>
                          <button type="button" id="btn-confirm-del">Delete</button>
                        </div>
                      `;
                      document.getElementById('btn-confirm-del').addEventListener('click', () => {
                        window.__events.push(cardId + ':delete_confirmed');
                        card.remove();
                        portal.innerHTML = '';
                      });
                    });
                  });
                }
                wireCard('card-del');
                wireCard('card-sold');
                wireCard('card-other');

                window.__fbListener = null;
                window.chrome = {
                  runtime: {
                    lastError: null,
                    onMessage: { addListener: (fn) => { window.__fbListener = fn; } },
                    sendMessage: (msg, cb) => {
                      if (msg && msg.type === 'TONEVAULT_RESOLVE_PENDING_ACTION') {
                        window.__resolved.push({ id: msg.action_id, status: msg.status });
                        if (cb) cb({ ok: true, actions: [] });
                      } else if (cb) {
                        cb({ ok: true, actions: [] });
                      }
                    }
                  }
                };
              </script>
            </body></html>
            """
        )
        fb_page.add_script_tag(content=ext_content_js)

        # 1. Trigger Option-1 floating banner with 1 DELETE + 1 MARK_SOLD pending action
        fb_page.evaluate(
            """() => new Promise((resolve) => {
              window.__fbListener({
                type: 'TONEVAULT_FB_INIT_PENDING_BANNER',
                actions: [
                  {
                    id: 'fbact-del-1',
                    sku: 'REV-76075167',
                    item_title: 'Gemini BPM 500 DJ Mixer',
                    fb_item_id: '1914991896341895',
                    listing_url: 'https://www.facebook.com/marketplace/item/1914991896341895/',
                    action: 'delete'
                  },
                  {
                    id: 'fbact-sold-1',
                    sku: 'REV-103989055',
                    item_title: 'Alesis Midiverb II Digital Reverb',
                    fb_item_id: '2925002907452906',
                    listing_url: 'https://www.facebook.com/marketplace/item/2925002907452906/',
                    action: 'mark_sold'
                  }
                ]
              }, {}, resolve);
            })"""
        )

        # Option 1 invariant: Banner is visible with DELETE & MARK AS SOLD pills, and ZERO actions ran automatically!
        banner = fb_page.locator("#tonevault-pending-banner")
        expect(banner).to_be_visible()
        expect(banner).to_contain_text("DELETE")
        expect(banner).to_contain_text("MARK AS SOLD")
        expect(banner.locator("#tv-pa-run-all")).to_contain_text("Run 2 Actions on Page")
        assert fb_page.evaluate("() => window.__events") == []
        expect(fb_page.locator("#card-del")).to_have_count(1)
        expect(fb_page.locator("#card-sold")).to_have_count(1)

        # 2. Click 1-click "Run 2 Actions on Page" button
        banner.locator("#tv-pa-run-all").click()

        # Card 1 (deleted SKU) is deleted from DOM; Card 2 (sold-out SKU) is marked Sold and NOT deleted; Card 3 untouched!
        expect(fb_page.locator("#card-del")).to_have_count(0)
        expect(fb_page.locator("#card-sold")).to_have_count(1)
        expect(fb_page.locator("#card-sold .st")).to_have_text("Sold")
        expect(fb_page.locator("#card-other")).to_have_count(1)
        expect(fb_page.locator("#card-other .st")).to_have_text("Active")

        expect(banner.locator("#tv-pa-status")).to_contain_text("Done! Completed 2 action(s)")

        events = fb_page.evaluate("() => window.__events")
        assert "card-del:delete_confirmed" in events
        assert "card-sold:mark_sold_clicked" in events
        assert "card-sold:sold_elsewhere_confirmed" in events
        assert all("card-sold:delete" not in e for e in events)
        assert all("card-other:" not in e for e in events)

        resolved = fb_page.evaluate("() => window.__resolved")
        assert {"id": "fbact-del-1", "status": "completed"} in resolved
        assert {"id": "fbact-sold-1", "status": "completed"} in resolved
    finally:
        fb_page.close()


def test_e2e_settings_invite_only_beta_admin_and_api_tokens(ui_page: Page) -> None:
    """Verify Settings renders Invite-Only Private Beta Access (add & revoke invite) and Chrome Extension API Tokens (generate & revoke) with zero console/page errors."""
    page = ui_page
    page.locator(".rail-item[data-tab='settings']").click()
    expect(page.locator("#admin-invites-card")).to_be_visible()
    expect(page.locator("#api-tokens-card")).to_be_visible()

    # 1. Invite a bandmate & verify row appears, then revoke
    page.locator("#invite-email-input").fill("drummer@band.test")
    page.locator("#invite-note-input").fill("Band drummer")
    page.locator("#btn-add-invite").click()
    expect(page.locator("#admin-invites-list")).to_contain_text("drummer@band.test")
    expect(page.locator("#admin-invites-list")).to_contain_text("Band drummer")

    page.locator("#admin-invites-list .btn-revoke-invite[data-email='drummer@band.test']").click()
    expect(page.locator("#admin-invites-list")).not_to_contain_text("drummer@band.test")

    # 2. Generate Chrome Extension API token -> verify one-time reveal box & revoke
    page.locator("#api-token-label-input").fill("Studio MacBook")
    page.locator("#btn-create-api-token").click()
    expect(page.locator("#new-api-token-banner")).to_be_visible()
    expect(page.locator("#new-api-token-banner")).to_contain_text("tv_pat_")
    expect(page.locator("#api-tokens-list")).to_contain_text("Studio MacBook")

    page.locator("#api-tokens-list .btn-revoke-api-token").first.click()
    expect(page.locator("#api-tokens-list")).not_to_contain_text("Studio MacBook")


def test_e2e_oauth_callback_hash_and_code_preserved_on_load(ui_page: Page, live_server_url: str) -> None:
    """Regression test: initial tab hydration must never clobber Supabase OAuth #access_token or ?code callbacks."""
    page = ui_page

    # 1. Implicit OAuth callback hash (#access_token=...) must remain intact for Supabase JS detectSessionInUrl
    implicit_hash = "#access_token=fake-tok&refresh_token=fake-ref&token_type=bearer"
    page.goto(f"{live_server_url}/{implicit_hash}", wait_until="networkidle")
    expect(page.locator("#page-title")).to_be_visible()
    assert page.evaluate("() => window.location.hash") == implicit_hash

    # 2. PKCE OAuth callback query (?code=...) must remain intact and not be overwritten with a tab hash
    page.goto(f"{live_server_url}/?code=fake-pkce-code", wait_until="networkidle")
    expect(page.locator("#page-title")).to_be_visible()
    assert page.evaluate("() => window.location.search") == "?code=fake-pkce-code"
    assert page.evaluate("() => window.location.hash") == ""

    # 3. OAuth error callback hash is preserved and surfaced on the auth screen when Supabase Auth is enabled
    def _mock_auth_cfg(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body='{"enabled":true,"provider":"supabase","supabase_url":"https://mock.supabase.co","supabase_anon_key":"sb_publishable_test","social_providers":["google"],"passkeys_enabled":false}',
        )

    def _mock_supabase_esm(route):
        route.fulfill(
            status=200,
            content_type="application/javascript",
            body=(
                "export function createClient() {"
                "  return { auth: {"
                "    onAuthStateChange() { return { data: { subscription: { unsubscribe() {} } } }; },"
                "    async getSession() { return { data: { session: null }, error: null }; },"
                "  } };"
                "}"
            ),
        )

    page.route("**/api/auth/config", _mock_auth_cfg)
    page.route("https://esm.sh/@supabase/supabase-js@2", _mock_supabase_esm)
    try:
        err_hash = "#error=access_denied&error_description=User+cancelled+login"
        page.goto(f"{live_server_url}/{err_hash}", wait_until="networkidle")
        expect(page.locator("#auth-screen")).to_be_visible()
        expect(page.locator("#auth-alert")).to_contain_text("Sign-in error: User cancelled login")
        assert page.evaluate("() => window.location.hash") == err_hash
    finally:
        page.unroute("**/api/auth/config", _mock_auth_cfg)
        page.unroute("https://esm.sh/@supabase/supabase-js@2", _mock_supabase_esm)

    # 4. Normal navigation without OAuth params still updates the URL hash to the active tab
    page.goto(f"{live_server_url}/", wait_until="networkidle")
    expect(page.locator("#page-title")).to_be_visible()
    assert page.evaluate("() => window.location.hash") == "#marketplaces"


def test_e2e_supabase_passkey_beta_sdk_and_studio_theme(ui_page: Page, live_server_url: str) -> None:
    """Verify Supabase Studio dark theme + Passkeys Beta SDK (experimental.passkey, signInWithPasskey, registerPasskey, passkey.list/delete)."""
    page = ui_page

    # 1. SellEverything Studio dark theme defaults, Orbital Ring SVG logo, sidebar counts & shortcuts
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    assert "SellEverything" in page.title()
    expect(page.locator(".crumb-strong")).to_have_text("SellEverything")
    expect(page.locator(".top-app-bar .brand-orbital-svg ellipse")).to_have_count(3)
    logo_resp = page.request.get(f"{live_server_url}/logo.svg")
    assert logo_resp.status == 200
    assert "image/svg+xml" in (logo_resp.headers.get("content-type") or "")
    body_bg = page.evaluate("() => getComputedStyle(document.body).backgroundColor")
    assert body_bg == "rgb(18, 18, 18)"
    expect(page.locator("#topbar-section-name")).to_have_text("Channels")
    expect(page.locator("#nav-count-inventory")).to_be_visible()
    # Pressing `/` switches to Inventory and focuses the search bar
    page.keyboard.press("/")
    expect(page.locator("#topbar-section-name")).to_have_text("Inventory")
    expect(page.locator("#inv-search-input")).to_be_focused()
    page.locator("#inv-search-input").blur()
    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator("#topbar-section-name")).to_have_text("Inventory")

    # 2. Verify Passkeys Beta SDK opt-in + signInWithPasskey + Security modal registerPasskey/list/delete
    def _mock_auth_cfg(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body='{"enabled":true,"provider":"supabase","supabase_url":"https://mock.supabase.co","supabase_anon_key":"sb_publishable_test","social_providers":["google"],"passkeys_enabled":true}',
        )

    def _mock_supabase_passkey_esm(route):
        route.fulfill(
            status=200,
            content_type="application/javascript",
            body="""
export function createClient(url, key, opts) {
  window.__sbCreateOpts = opts;
  window.__sbPasskeys = [];
  window.__sbCalls = [];
  return {
    auth: {
      onAuthStateChange() { return { data: { subscription: { unsubscribe() {} } } }; },
      async getSession() { return { data: { session: null }, error: null }; },
      async signInWithPasskey() {
        window.__sbCalls.push('signInWithPasskey');
        return { data: { session: { access_token: 'mock-pk-jwt' } }, error: null };
      },
      async registerPasskey() {
        window.__sbCalls.push('registerPasskey');
        const pk = { id: 'pk-uuid-1', friendly_name: 'iCloud Keychain', created_at: '2026-12-15T00:00:00Z' };
        window.__sbPasskeys.push(pk);
        return { data: pk, error: null };
      },
      passkey: {
        async list() {
          window.__sbCalls.push('passkey.list');
          return { data: [...window.__sbPasskeys], error: null };
        },
        async update({ passkeyId, friendlyName }) {
          window.__sbCalls.push('passkey.update');
          const row = window.__sbPasskeys.find((p) => p.id === passkeyId);
          if (row) row.friendly_name = friendlyName;
          return { data: row, error: null };
        },
        async delete({ passkeyId }) {
          window.__sbCalls.push('passkey.delete');
          window.__sbPasskeys = window.__sbPasskeys.filter((p) => p.id !== passkeyId);
          return { data: null, error: null };
        },
      },
      mfa: {
        async getAuthenticatorAssuranceLevel() { return { data: { currentLevel: 'aal1', nextLevel: 'aal1' }, error: null }; },
        async listFactors() { return { data: { totp: [], webauthn: [] }, error: null }; },
        async enroll() {
          window.__sbCalls.push('mfa.enroll_SHOULD_NOT_BE_CALLED');
          return { data: null, error: { message: 'MFA enroll is disabled for WebAuthn' } };
        },
      },
    },
  };
}
""",
        )

    def _mock_session_cookie(route):
        route.fulfill(status=200, content_type="application/json", body='{"ok":true}')

    def _mock_state_with_user(route):
        resp = route.fetch()
        import json as _json
        payload = _json.loads(resp.text())
        payload["auth"] = {"enabled": True, "provider": "supabase"}
        payload["current_user"] = {"id": "u-test", "email": "alex@tonevault.test", "role": "admin"}
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(payload))

    page.route("**/api/auth/config", _mock_auth_cfg)
    page.route("https://esm.sh/@supabase/supabase-js@2", _mock_supabase_passkey_esm)
    page.route("**/api/auth/session-cookie", _mock_session_cookie)
    page.route("**/api/state", _mock_state_with_user)
    try:
        page.goto(f"{live_server_url}/", wait_until="networkidle")
        expect(page.locator("#auth-screen")).to_be_visible()

        # Verify createClient opted into experimental.passkey
        assert page.evaluate("() => Boolean(window.__sbCreateOpts?.auth?.experimental?.passkey)") is True

        # Sign in via Passkey button -> calls signInWithPasskey() and unlocks studio
        page.locator("#btn-auth-passkey").click()
        expect(page.locator("#auth-screen")).to_be_hidden()
        expect(page.locator("#user-account-bar")).to_be_visible()

        # Open Security modal -> register Passkey -> verify it appears and NEVER calls mfa.enroll
        page.locator("#btn-open-security").click()
        dlg = page.locator("#security-dialog")
        expect(dlg).to_be_visible()
        expect(dlg).to_contain_text("No passkeys registered yet.")

        page.locator("#btn-enroll-passkey").click()
        expect(dlg).to_contain_text("iCloud Keychain")
        expect(page.locator("#snackbar")).to_contain_text('Passkey "iCloud Keychain" added')

        # Delete the registered passkey via auth.passkey.delete()
        page.locator(".btn-delete-passkey[data-pkid='pk-uuid-1']").click()
        expect(dlg).to_contain_text("No passkeys registered yet.")

        calls = page.evaluate("() => window.__sbCalls")
        assert "signInWithPasskey" in calls
        assert "registerPasskey" in calls
        assert "passkey.list" in calls
        assert "passkey.delete" in calls
        assert "mfa.enroll_SHOULD_NOT_BE_CALLED" not in calls
    finally:
        page.unroute("**/api/auth/config", _mock_auth_cfg)
        page.unroute("https://esm.sh/@supabase/supabase-js@2", _mock_supabase_passkey_esm)
        page.unroute("**/api/auth/session-cookie", _mock_session_cookie)
        page.unroute("**/api/state", _mock_state_with_user)


def test_e2e_listing_create_edit_smart_spellcheck_and_custom_dictionary(ui_page: Page) -> None:
    """Verify live intelligent spellcheck on Create/Edit (ignoring brand/model/gear terms, +Dictionary, Fix All & Save) and Settings Custom Dictionary."""
    page = ui_page
    page.locator("button.rail-item[data-tab='inventory']").click()
    expect(page.locator("#panel-inventory")).to_be_visible()

    # Open Add Gear modal & enter brand/model/gear terms alongside real typos + a custom shop term
    page.locator("#btn-open-new-item").click()
    expect(page.locator("#item-dialog")).to_be_visible()
    _fill_md(page, "f-brand", "Fender")
    _fill_md(page, "f-model", "Stratocaster")
    _fill_md(page, "f-sku", "SC-TEST-01")
    _fill_md(page, "f-title", "1998 Fender Stratocastr Guitr")
    _fill_md(page, "f-finish", "Sunbrst")
    _fill_md(page, "f-description", "Excelent conditon with Analogman mod and custom bizzarogear wiring.")

    # Click Check Spelling and verify smart brand/gear ignore + real typo detection
    page.locator("#btn-item-spellcheck").click()
    panel = page.locator("#item-spellcheck-panel")
    expect(panel).to_be_visible()
    expect(panel).to_contain_text("Stratocastr")
    expect(panel).to_contain_text("Guitr")
    expect(panel).to_contain_text("Excelent")
    expect(panel).to_contain_text("conditon")
    expect(panel).to_contain_text("Sunbrst")
    expect(panel).to_contain_text("bizzarogear")
    expect(panel).not_to_contain_text("Analogman")

    # Add custom term to persistent user dictionary -> shows loading spinner while saving, then clears from spellcheck panel
    def _delay_dict_add(route):
        if route.request.method == "POST":
            time.sleep(0.6)
        route.continue_()

    page.route("**/api/spellcheck/dictionary", _delay_dict_add)
    try:
        dict_btn = panel.locator(".btn-spellcheck-add-dict[data-word='bizzarogear']")
        dict_btn.click()
        expect(dict_btn.locator(".btn-spinner")).to_be_visible()
        busy_state = dict_btn.evaluate(
            "(el) => ({ disabled: el.disabled, ariaBusy: el.getAttribute('aria-busy'), text: el.textContent.trim(), hasSpinner: Boolean(el.querySelector('.btn-spinner')) })"
        )
        assert busy_state == {
            "disabled": True,
            "ariaBusy": "true",
            "text": "Adding…",
            "hasSpinner": True,
        }
        expect(panel).not_to_contain_text("bizzarogear")
    finally:
        page.unroute("**/api/spellcheck/dictionary", _delay_dict_add)

    # Click Fix All & Save -> corrects every remaining typo and creates the item cleanly
    panel.locator(".btn-spellcheck-fix-save").click()
    expect(page.locator("#item-dialog")).not_to_be_visible()
    expect(page.locator("#panel-inventory")).to_contain_text("1998 Fender Stratocaster Guitar")

    # Verify custom dictionary word appears in Settings and can be removed cleanly
    page.locator("button.rail-item[data-tab='settings']").click()
    expect(page.locator("#spellcheck-dict-card")).to_be_visible()
    expect(page.locator("#spellcheck-dict-list")).to_contain_text("bizzarogear")
    page.locator("#spellcheck-dict-list .dict-word-remove[data-word='bizzarogear']").click()
    expect(page.locator("#spellcheck-dict-list")).not_to_contain_text("bizzarogear")


def test_e2e_new_marketplaces_and_community_bst_offer_accept_workflow(ui_page: Page) -> None:
    """Verify all 7 new marketplaces + Community BST tab: async discovery, custom category/item groups, inbound offer -> Accept Offer (60m Paxos hold + payment/shipping prep) -> Complete Sale."""
    page = ui_page

    # 1. Verify all 7 requested marketplaces + Community BST channels appear on Channels tab
    expect(page.locator("#panel-marketplaces")).to_contain_text("GOAT")
    expect(page.locator("#panel-marketplaces")).to_contain_text("Whatnot")
    expect(page.locator("#panel-marketplaces")).to_contain_text("StockX")
    expect(page.locator("#panel-marketplaces")).to_contain_text("Grailed")
    expect(page.locator("#panel-marketplaces")).to_contain_text("ThredUp")
    expect(page.locator("#panel-marketplaces")).to_contain_text("Vinted")
    expect(page.locator("#panel-marketplaces")).to_contain_text("Vestiaire Collective")
    expect(page.locator("#panel-marketplaces")).to_contain_text("Facebook Buy/Sell/Trade Groups")
    expect(page.locator("#panel-marketplaces")).to_contain_text("Reddit Buy/Sell/Trade Subreddits")

    # 2. Switch to Community BST tab & trigger async discovery for Effects Pedals
    page.locator("button.rail-item[data-tab='community']").click()
    expect(page.locator("#panel-community")).to_be_visible()
    page.locator("#comm-discover-cat").fill("Effects Pedals")
    page.locator("#btn-comm-discover").click()
    expect(page.locator("#panel-community")).to_contain_text("r/letstradepedals", timeout=8000)

    # 3. Add a custom Facebook BST Group attached to an individual item (SKU)
    page.locator("#cgrp-platform").select_option("facebook_group")
    page.locator("#cgrp-scope").select_option("item")
    page.locator("#cgrp-target").fill("https://www.facebook.com/groups/nyc-gear-bst/")
    page.locator("#cgrp-name").fill("NYC Gear BST")
    page.locator("#btn-add-cgroup").click()
    expect(page.locator("#panel-community")).to_contain_text("NYC Gear BST")
    expect(page.locator("#panel-community")).to_contain_text("Custom")

    # 4. Log an inbound buyer offer message -> verify offer amount detected
    page.locator("#btn-open-log-cmsg").click()
    expect(page.locator("#community-log-msg-dialog")).to_be_visible()
    page.locator("#cmsg-platform").select_option("reddit")
    page.locator("#cmsg-source-type").select_option("dm")
    _fill_md(page, "cmsg-sender", "u/tonehunter42")
    _fill_md(page, "cmsg-body", "Hey! Would you take $1550 shipped for the Fender Strat?")
    page.locator("#cmsg-item-id").select_option("item-fender-strat-62")
    page.locator("#btn-cmsg-submit").click()
    expect(page.locator("#community-log-msg-dialog")).not_to_be_visible()
    expect(page.locator("#panel-community")).to_contain_text("u/tonehunter42")
    expect(page.locator("#panel-community")).to_contain_text("Offer: $1550.00")

    # 5. Accept Offer -> creates 60-min Paxos Cart Hold + Payment & Shipping Prep box
    page.locator(".btn-accept-offer").first.click()
    expect(page.locator("#community-accept-offer-dialog")).to_be_visible()
    page.locator("#btn-cacc-submit").click()
    expect(page.locator("#community-accept-offer-dialog")).not_to_be_visible()
    expect(page.locator("#panel-community")).to_contain_text("Offer Accepted")
    expect(page.locator("#panel-community")).to_contain_text("Payment & Shipping Prep Ready")
    expect(page.locator("#panel-community")).to_contain_text("Copy Buyer Reply")

    # 5b. Honest Facebook BST Group Search Links card is displayed cleanly
    expect(page.locator("#panel-community")).to_contain_text("Find Facebook BST Groups (Search Links)")

    # 6. Enable QA Mode to inspect Paxos & Carts tab -> reflects the active 60-minute cart hold
    _toggle_qa_mode_via_ui(page, True)
    page.locator("button.rail-item[data-tab='consistency']").click()
    expect(page.locator("#panel-consistency")).to_contain_text("u/tonehunter42")

    # 7. Return to Community BST and click Payment Received -> Complete Sale & Ship -> creates Order
    page.locator("button.rail-item[data-tab='community']").click()
    page.locator(".btn-complete-community-sale").first.click()
    expect(page.locator("#checkout-dialog")).to_be_visible()
    page.locator("#btn-chk-submit").click()
    expect(page.locator("#checkout-dialog")).not_to_be_visible()
    expect(page.locator("#panel-orders")).to_be_visible()
    expect(page.locator("#panel-orders")).to_contain_text("$1550.00")
    expect(page.locator("#btn-download-ext-orders")).to_be_visible()
    expect(page.locator("#btn-download-ext-orders")).to_have_attribute(
        "href", "/api/extensions/sellanything-extension.zip"
    )
    expect(page.locator("#panel-orders .btn-order-pirateship").first).to_be_visible()
    expect(page.locator("#panel-orders .btn-order-pirateship").first).to_have_attribute(
        "href", "https://ship.pirateship.com/"
    )


def test_e2e_shipping_tab_preserves_and_saves_custom_boxed_dimensions(ui_page: Page) -> None:
    """Verify editing Boxed Weight/Length/Width/Height on the Shipping tab is NOT overridden on Compare Independent Rates, and Save persists exact values."""
    page = ui_page
    page.locator("button.rail-item[data-tab='shipping']").click()
    expect(page.locator("#panel-shipping")).to_be_visible()
    expect(page.locator("#btn-download-ext-shipping")).to_be_visible()
    expect(page.locator("#btn-download-ext-shipping")).to_have_attribute(
        "href", "/api/extensions/sellanything-extension.zip"
    )
    expect(page.locator("#btn-pirateship-header")).to_be_visible()
    expect(page.locator("#btn-pirateship-header")).to_have_attribute("href", "https://ship.pirateship.com/")
    expect(page.locator("#btn-pirateship-action")).to_be_visible()
    expect(page.locator("#btn-pirateship-action")).to_have_attribute("href", "https://ship.pirateship.com/")

    # Edit boxed dimensions to exact custom box values and compare rates
    _fill_md(page, "ship-w", "14.5")
    _fill_md(page, "ship-l", "23.5")
    _fill_md(page, "ship-wi", "15")
    _fill_md(page, "ship-h", "8.5")
    _fill_md(page, "ship-dest", "10001")
    page.locator("#btn-compare-shipping").click()

    # Wait for comparison update and verify user-entered boxed dimensions were NOT overwritten
    expect(page.locator("#panel-shipping")).to_contain_text("Custom Boxed Dimensions (Edited)")
    expect(page.locator("#ship-w input")).to_have_value("14.5")
    expect(page.locator("#ship-l input")).to_have_value("23.5")
    expect(page.locator("#ship-wi input")).to_have_value("15")
    expect(page.locator("#ship-h input")).to_have_value("8.5")
    expect(page.locator("#ship-dest input")).to_have_value("10001")

    # Save exact boxed dimensions to the item -> persists across reload with zero +10%/+2 lbs auto-padding
    page.locator("#btn-save-boxed-dims").click()
    expect(page.locator("#panel-shipping")).to_contain_text("Saved Custom Boxed Dimensions")
    page.reload(wait_until="networkidle")
    page.locator("button.rail-item[data-tab='shipping']").click()
    expect(page.locator("#panel-shipping")).to_contain_text("Saved Custom Boxed Dimensions")
    expect(page.locator("#ship-w input")).to_have_value("14.5")
    expect(page.locator("#ship-l input")).to_have_value("23.5")
    expect(page.locator("#ship-wi input")).to_have_value("15")
    expect(page.locator("#ship-h input")).to_have_value("8.5")


def test_e2e_chrome_extension_v14_pirateship_autofill_and_tracking_sync(ui_page: Page) -> None:
    """Verify Chrome extension v1.4 content.js fills Pirate Ship Single Label fields without touching Ship-From and detects USPS/UPS tracking numbers."""
    from pathlib import Path

    ext_content_js = (
        Path(__file__).resolve().parent.parent
        / "chrome_extension"
        / "fb_marketplace_autofill"
        / "content.js"
    ).read_text(encoding="utf-8")

    ps_page = ui_page.context.new_page()
    try:
        ps_page.set_content(
            """
            <!doctype html>
            <html>
              <body>
                <form id="ship-from-section" class="ship-from-address">
                  <label for="from-name">Name</label>
                  <input id="from-name" name="from_name" value="My Studio Return" />
                  <label for="from-zip">ZIP</label>
                  <input id="from-zip" name="from_zip" value="11218" />
                </form>

                <form id="single-label-form">
                  <div><label for="to-email">Email</label><input id="to-email" name="to_email" type="email" /></div>
                  <div><label for="to-name">Name</label><input id="to-name" name="to_name" /></div>
                  <div><label for="to-addr1">Address</label><input id="to-addr1" name="to_address1" /></div>
                  <div><label for="to-city">City</label><input id="to-city" name="to_city" /></div>
                  <div>
                    <label for="to-state">State</label>
                    <select id="to-state" name="to_state">
                      <option value="">Select state</option>
                      <option value="NY">New York</option>
                      <option value="CA">California</option>
                    </select>
                  </div>
                  <div><label for="to-zip">Zipcode</label><input id="to-zip" name="to_zip" /></div>
                  <div>
                    <label for="pkg-type">Type of Packaging</label>
                    <select id="pkg-type" name="packaging_type">
                      <option value="envelope">Envelope / Poly Mailer</option>
                      <option value="box">Box or Rigid Packaging</option>
                    </select>
                  </div>
                  <div><label for="pkg-l">Length</label><input id="pkg-l" name="length" /></div>
                  <div><label for="pkg-w">Width</label><input id="pkg-w" name="width" /></div>
                  <div><label for="pkg-h">Height</label><input id="pkg-h" name="height" /></div>
                  <div><label for="pkg-lbs">Pounds</label><input id="pkg-lbs" name="pounds" /></div>
                  <div><label for="pkg-oz">Ounces</label><input id="pkg-oz" name="ounces" /></div>
                </form>

                <div id="purchased-label-summary">
                  Tracking: <a href="https://tools.usps.com/go/TrackConfirmAction?tLabels=9400111899562012345678">9400 1118 9956 2012 3456 78</a>
                </div>
              </body>
            </html>
            """
        )

        result = ps_page.evaluate(
            """async (src) => {
              let listener = null;
              window.chrome = {
                runtime: {
                  onMessage: { addListener: (fn) => { listener = fn; } },
                  sendMessage: (_m, cb) => cb && cb({ ok: true }),
                },
                storage: { local: { set: () => {}, get: (_k, cb) => cb && cb({}) } },
              };
              eval(src);

              const sendMsg = (msg) => new Promise((resolve) => listener(msg, {}, resolve));
              const fillRes = await sendMsg({
                type: 'TONEVAULT_PIRATESHIP_AUTOFILL',
                payload: {
                  __tonevault_pirateship: 1,
                  order_id: 'ord-ps-1',
                  order_number: 'ORD-PS-1',
                  buyer_name: 'Jordan Rivera',
                  buyer_email: 'jordan@buyer.test',
                  ship_street: '880 Market St',
                  ship_city: 'San Francisco',
                  ship_state: 'CA',
                  ship_zip: '94102',
                  weight_lbs: 14.5,
                  length_in: 23.5,
                  width_in: 15,
                  height_in: 8.5,
                },
              });

              const trackUsps = await sendMsg({ type: 'TONEVAULT_PIRATESHIP_SCAN_TRACKING' });

              // Swap tracking link to UPS and verify UPS detection
              document.getElementById('purchased-label-summary').innerHTML =
                '<a href="https://www.ups.com/track?tracknum=1Z999AA10123456784">1Z999AA10123456784</a>';
              const trackUps = await sendMsg({ type: 'TONEVAULT_PIRATESHIP_SCAN_TRACKING' });

              return {
                fillRes,
                trackUsps,
                trackUps,
                values: {
                  from_name: document.getElementById('from-name').value,
                  from_zip: document.getElementById('from-zip').value,
                  email: document.getElementById('to-email').value,
                  name: document.getElementById('to-name').value,
                  addr: document.getElementById('to-addr1').value,
                  city: document.getElementById('to-city').value,
                  state: document.getElementById('to-state').value,
                  zip: document.getElementById('to-zip').value,
                  pkg: document.getElementById('pkg-type').value,
                  length: document.getElementById('pkg-l').value,
                  width: document.getElementById('pkg-w').value,
                  height: document.getElementById('pkg-h').value,
                  lbs: document.getElementById('pkg-lbs').value,
                  oz: document.getElementById('pkg-oz').value,
                },
              };
            }""",
            ext_content_js,
        )

        assert result["fillRes"]["ok"] is True
        vals = result["values"]
        # Ship-From untouched
        assert vals["from_name"] == "My Studio Return"
        assert vals["from_zip"] == "11218"
        # Ship-To & exact box dimensions/weight filled
        assert vals["email"] == "jordan@buyer.test"
        assert vals["name"] == "Jordan Rivera"
        assert vals["addr"] == "880 Market St"
        assert vals["city"] == "San Francisco"
        assert vals["state"] == "CA"
        assert vals["zip"] == "94102"
        assert vals["pkg"] == "box"
        assert vals["length"] == "23.5"
        assert vals["width"] == "15"
        assert vals["height"] == "8.5"
        assert vals["lbs"] == "14"
        assert vals["oz"] == "8"
        # Tracking detection
        assert result["trackUsps"] == {
            "ok": True,
            "carrier": "USPS",
            "tracking_number": "9400111899562012345678",
        }
        assert result["trackUps"] == {
            "ok": True,
            "carrier": "UPS",
            "tracking_number": "1Z999AA10123456784",
        }
    finally:
        ps_page.close()

