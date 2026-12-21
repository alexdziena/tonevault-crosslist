"""REST API integration tests against a live isolated HTTP server."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
import requests

from tests.conftest import MockHttpResponse

pytestmark = pytest.mark.integration


def _enable_channel(api_client: requests.Session, base_url: str, mp_id: str) -> dict:
    resp = api_client.post(
        f"{base_url}/api/marketplaces/{mp_id}/toggle",
        json={"enabled": True, "accepted_fee_disclosure": True},
    )
    assert resp.status_code == 200
    return resp.json()


def _set_qa_mode(api_client: requests.Session, base_url: str, enabled: bool) -> dict:
    resp = api_client.put(f"{base_url}/api/settings", json={"qa_debug_mode": enabled})
    assert resp.status_code == 200
    return resp.json()


def _attach_remote_listing(
    conn,
    item_id: str,
    marketplace_id: str,
    external_listing_id: str,
    status: str = "active",
    listing_url: str = "",
) -> None:
    import time as _t

    row = conn.execute("SELECT base_price, attribute_revision FROM items WHERE id = ?", (item_id,)).fetchone()
    base_price = float(row["base_price"]) if row else 100.0
    attr_rev = int(row["attribute_revision"]) if row else 1
    now = _t.time()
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


def test_state_and_fee_disclosure_gate(api_client: requests.Session, live_server_url: str) -> None:
    state_resp = api_client.get(f"{live_server_url}/api/state")
    assert state_resp.status_code == 200
    data = state_resp.json()
    assert len(data["marketplaces"]) == 20
    assert data["settings"]["qa_debug_mode"] is False
    assert "export_channels" in data
    mp_ids = {m["id"] for m in data["marketplaces"]}
    for expected_mp in ("depop", "facebook_personal", "goat", "whatnot", "stockx", "grailed", "thredup", "vinted", "vestiaire", "facebook_groups", "reddit_bst"):
        assert expected_mp in mp_ids
    # Facebook Marketplace (Personal) has no bulk uploader -> export disabled (400), while Whatnot/Poshmark/Sweetwater/Generic work
    fbp_csv = api_client.get(f"{live_server_url}/api/export/facebook_personal.csv")
    assert fbp_csv.status_code == 400
    gen_csv = api_client.get(f"{live_server_url}/api/export/generic.csv")
    assert gen_csv.status_code == 200
    assert "boxed_dimensions" in gen_csv.text
    assert len(data["items"]) == 4
    assert all(it["is_demo"] is True and "[TEST/DEMO]" in it["title"] for it in data["items"])

    disc = api_client.get(f"{live_server_url}/api/marketplaces/ebay/disclosure?price=1000&shipping=40&category=Amplifiers")
    assert disc.status_code == 200
    assert disc.json()["sample_cash_breakdown"]["total_fees"] > 100.0

    # Must fail with 428 Precondition Required if fee disclosure not accepted
    blocked = api_client.post(
        f"{live_server_url}/api/marketplaces/reverb/toggle",
        json={"enabled": True, "accepted_fee_disclosure": False},
    )
    assert blocked.status_code == 428

    enabled = _enable_channel(api_client, live_server_url, "reverb")
    assert enabled["marketplace"]["enabled"] == 1


def test_crud_pricing_rules_and_bidirectional_poller_api(api_client: requests.Session, live_server_url: str) -> None:
    _enable_channel(api_client, live_server_url, "reverb")
    _enable_channel(api_client, live_server_url, "ebay")

    # Create new item
    created = api_client.post(
        f"{live_server_url}/api/items",
        json={
            "title": "MXR Phase 90 Script Logo Pedal",
            "sku": "PDL-MXR-PH90",
            "brand": "MXR",
            "model": "Phase 90",
            "category": "Effects Pedals",
            "condition": "Very Good",
            "base_price": 195.0,
            "total_quantity": 1,
        },
    )
    assert created.status_code == 201
    item_id = created.json()["item"]["id"]

    # Patch attribute in app -> propagates to Reverb & eBay
    patched = api_client.patch(f"{live_server_url}/api/items/{item_id}", json={"finish_color": "Script Orange"})
    assert patched.status_code == 200
    assert patched.json()["item"]["finish_color"] == "Script Orange"

    # Put per-marketplace pricing rule (eBay = 110% of Reverb) + reject circular rule + global channel rule
    put_ok = api_client.put(
        f"{live_server_url}/api/items/{item_id}/pricing/ebay",
        json={"pricing_mode": "percent_of_marketplace", "ref_marketplace_id": "reverb", "percent_of_ref": 110.0},
    )
    assert put_ok.status_code == 200
    assert put_ok.json()["resolved_prices"]["ebay"] == pytest.approx(214.50, abs=0.01)

    put_cycle = api_client.put(
        f"{live_server_url}/api/items/{item_id}/pricing/reverb",
        json={"pricing_mode": "percent_of_marketplace", "ref_marketplace_id": "ebay", "percent_of_ref": 95.0},
    )
    assert put_cycle.status_code == 400

    glob = api_client.post(
        f"{live_server_url}/api/pricing/global-channel",
        json={"marketplace_id": "ebay", "pricing_mode": "percent_of_base", "percent_of_ref": 108.0, "push_live": False},
    )
    assert glob.status_code == 200
    assert glob.json()["updated_items"] >= 1

    # Simulate external edit is gated (403) when QA/Debug Mode is OFF
    sim_blocked = api_client.post(
        f"{live_server_url}/api/items/{item_id}/simulate-external-edit",
        json={"marketplace_id": "ebay", "poll_immediately": True, "updates": {"condition": "Excellent"}},
    )
    assert sim_blocked.status_code == 403

    # Enable QA/Debug Mode -> simulate external edit succeeds & poller propagates
    _set_qa_mode(api_client, live_server_url, True)
    sim = api_client.post(
        f"{live_server_url}/api/items/{item_id}/simulate-external-edit",
        json={"marketplace_id": "ebay", "poll_immediately": True, "updates": {"condition": "Excellent"}},
    )
    assert sim.status_code == 200
    assert len(sim.json()["polled"]) == 1
    refreshed_item = next(i for i in sim.json()["state"]["items"] if i["id"] == item_id)
    assert refreshed_item["condition"] == "Excellent"


def test_http_concurrent_cart_hold_and_60_minute_expiry_api(api_client: requests.Session, live_server_url: str) -> None:
    _enable_channel(api_client, live_server_url, "reverb")
    _enable_channel(api_client, live_server_url, "ebay")
    item_id = "item-fender-strat-62"

    def send_hold(idx: int) -> int:
        s = requests.Session()
        s.trust_env = False
        r = s.post(
            f"{live_server_url}/api/inventory/cart-hold",
            json={"item_id": item_id, "marketplace_id": "reverb" if idx % 2 == 0 else "ebay", "buyer_session": f"s-{idx}"},
        )
        return r.status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = list(pool.map(send_hold, range(6)))

    assert codes.count(200) == 1
    assert codes.count(409) == 5

    state = api_client.get(f"{live_server_url}/api/state").json()
    active_hold = next(r for r in state["paxos"]["reservations"] if r["status"] == "active")

    # Fast-forward 60m expiry is gated (403) when QA/Debug Mode is OFF
    ff_blocked = api_client.post(
        f"{live_server_url}/api/inventory/cart-hold/{active_hold['id']}/fast-forward",
        json={"seconds": 3600},
    )
    assert ff_blocked.status_code == 403

    # Enable QA/Debug Mode -> fast-forward 60m expiry restores +1
    _set_qa_mode(api_client, live_server_url, True)
    ff = api_client.post(
        f"{live_server_url}/api/inventory/cart-hold/{active_hold['id']}/fast-forward",
        json={"seconds": 3600},
    )
    assert ff.status_code == 200
    strat = next(i for i in ff.json()["state"]["items"] if i["id"] == item_id)
    assert strat["available_quantity"] == 1


def test_auth_oauth_import_bulk_ops_and_delete_api(api_client: requests.Session, live_server_url: str) -> None:
    _enable_channel(api_client, live_server_url, "reverb")
    _enable_channel(api_client, live_server_url, "sweetwater")

    # Unauthenticated Reverb import returns 401
    unauth = api_client.post(f"{live_server_url}/api/import/preview", json={"marketplace_id": "reverb"})
    assert unauth.status_code == 401

    # Mock Reverb auth + live listings + OAuth exchange
    def fake_urlopen(req, timeout=15.0, **kwargs):
        if "/oauth/token" in req.full_url:
            return MockHttpResponse(200, {"access_token": "oauth_tok_1234", "refresh_token": "ref_1234"})
        if req.full_url.endswith("/my/account"):
            return MockHttpResponse(
                200, {"id": 9, "email": "seller@tonevault.io", "shop": {"id": 88, "name": "Vault Guitars", "slug": "vault-guitars"}}
            )
        if "/my/listings" in req.full_url:
            return MockHttpResponse(
                200,
                {
                    "listings": [
                        {
                            "id": 555001,
                            "sku": "REV-CUSTOM-1",
                            "title": "1974 Gibson SG Standard Walnut",
                            "make": "Gibson",
                            "model": "SG Standard",
                            "condition": {"display_name": "Good"},
                            "price": {"amount": "1850.00"},
                            "inventory": 1,
                            "state": {"slug": "live"},
                        }
                    ]
                },
            )
        return MockHttpResponse(200, {})

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        oauth_start = api_client.post(
            f"{live_server_url}/api/oauth/reverb/start",
            json={"client_id": "cid", "client_secret": "csec"},
        )
        assert oauth_start.status_code == 200
        auth_url = oauth_start.json()["authorize_url"]
        state_tok = auth_url.split("state=")[1].split("&")[0]

        cb = api_client.get(f"{live_server_url}/api/oauth/reverb/callback?code=authcode&state={state_tok}")
        assert cb.status_code == 200
        assert "Vault Guitars" in cb.text

        prev = api_client.post(f"{live_server_url}/api/import/preview", json={"marketplace_id": "reverb"})
        assert prev.status_code == 200
        cand = prev.json()["candidates"][0]
        commit = api_client.post(
            f"{live_server_url}/api/import/commit",
            json={"marketplace_id": "reverb", "decisions": [{"action": "import_as_new", "candidate": cand}]},
        )
        assert commit.status_code == 200
        assert commit.json()["imported"] == 1

    # Clear auth
    del_auth = api_client.delete(f"{live_server_url}/api/marketplaces/reverb/auth")
    assert del_auth.status_code == 200

    # Bulk edit two items
    bulk = api_client.post(
        f"{live_server_url}/api/inventory/bulk-edit",
        json={"item_ids": ["item-fender-strat-62", "item-princeton-reverb"], "updates": {"origin_zip": "37212"}},
    )
    assert bulk.status_code == 200
    assert bulk.json()["updated_count"] == 2

    # Bulk delete requires double confirmation (428 without phrase, 200 with phrase)
    del_fail = api_client.post(
        f"{live_server_url}/api/inventory/delete",
        json={"scope": "skus", "skus": ["GTR-FEND-1998-SB", "AMP-FEND-65PRRI"], "confirm_acknowledged": True, "confirm_phrase": "NOPE"},
    )
    assert del_fail.status_code == 428

    del_ok = api_client.post(
        f"{live_server_url}/api/inventory/delete",
        json={
            "scope": "skus",
            "skus": ["GTR-FEND-1998-SB", "AMP-FEND-65PRRI"],
            "confirm_acknowledged": True,
            "confirm_phrase": "DELETE SELECTED INVENTORY",
        },
    )
    assert del_ok.status_code == 200
    assert del_ok.json()["deleted_count"] == 2


def test_shipping_offers_and_order_materials_endpoints(
    api_client: requests.Session, live_server_url: str, isolated_env
) -> None:
    import time as _t
    from db import get_connection

    db_path, _ = isolated_env
    _enable_channel(api_client, live_server_url, "reverb")
    conn = get_connection(db_path)
    _attach_remote_listing(conn, "item-prophet-rev2", "reverb", "88990011", status="active")
    conn.execute("UPDATE items SET created_at = ? WHERE id = 'item-prophet-rev2'", (_t.time() - 16 * 86400,))
    conn.commit()

    # Shipping compare
    ship = api_client.post(
        f"{live_server_url}/api/shipping/compare",
        json={
            "weight_lbs": 19.5,
            "length_in": 45.0,
            "width_in": 17.5,
            "height_in": 6.0,
            "origin_zip": "37203",
            "dest_zip": "90210",
            "marketplace_id": "reverb",
            "declared_value": 1750.0,
        },
    )
    assert ship.status_code == 200
    assert ship.json()["recommended"]["cost"] < ship.json()["marketplace_default"]["cost"]
    assert ship.json()["recommended"]["is_verified_live"] is False

    # Engagement override is gated (403) when QA/Debug Mode is OFF
    eng_blocked = api_client.post(
        f"{live_server_url}/api/offers/engagement",
        json={
            "item_id": "item-prophet-rev2",
            "marketplace_id": "reverb",
            "watchers_count": 7,
            "hours_since_price_change_override": 48,
        },
    )
    assert eng_blocked.status_code == 403

    _set_qa_mode(api_client, live_server_url, True)
    eng = api_client.post(
        f"{live_server_url}/api/offers/engagement",
        json={
            "item_id": "item-prophet-rev2",
            "marketplace_id": "reverb",
            "watchers_count": 7,
            "hours_since_price_change_override": 48,
        },
    )
    assert eng.status_code == 200
    rec = next(
        r
        for r in eng.json()["state"]["offer_recommendations"]
        if r["item_id"] == "item-prophet-rev2" and r["marketplace_id"] == "reverb"
    )
    assert rec["should_prompt"] is True

    off = api_client.post(
        f"{live_server_url}/api/offers/dispatch",
        json={"item_id": "item-prophet-rev2", "marketplace_id": "reverb", "action_type": "reverb_price_drop", "discount_pct": 5},
    )
    assert off.status_code == 200
    assert off.json()["discount_pct"] == 5.0

    # Complete sale -> verify PDF, HTML, and .EML downloads (and no private seller fee leak or fake carrier tracking)
    ord_resp = api_client.post(
        f"{live_server_url}/api/orders",
        json={
            "item_id": "item-prophet-rev2",
            "marketplace_id": "reverb",
            "buyer_name": "Casey Studio",
            "buyer_email": "casey@example.com",
            "ship_street": "200 Broadway",
            "ship_city": "Nashville",
            "ship_state": "TN",
            "ship_zip": "37201",
        },
    )
    assert ord_resp.status_code == 201
    assert ord_resp.json()["order"]["tracking_number"].startswith("REF-LOCAL-")
    order_id = ord_resp.json()["order"]["id"]

    for kind in ("label", "insert", "receipt"):
        pdf = api_client.get(f"{live_server_url}/api/orders/{order_id}/materials/{kind}.pdf")
        assert pdf.status_code == 200
        assert pdf.headers["Content-Type"] == "application/pdf"
        assert pdf.content.startswith(b"%PDF-1.4")

    eml = api_client.get(f"{live_server_url}/api/orders/{order_id}/materials/email.eml")
    assert eml.status_code == 200
    assert b"casey@example.com" in eml.content
    assert b"Seller Net Payout" not in eml.content

    email_html = api_client.get(f"{live_server_url}/api/orders/{order_id}/materials/email.html")
    assert email_html.status_code == 200
    assert "Casey Studio" in email_html.text
    assert "Seller Net Payout" not in email_html.text

    # Mark order shipped & add real carrier tracking via API
    bad_ship = api_client.post(f"{live_server_url}/api/orders/{order_id}/ship", json={"carrier": "UPS", "tracking_number": ""})
    assert bad_ship.status_code == 400
    missing_ship = api_client.post(f"{live_server_url}/api/orders/ord-nonexistent/ship", json={"carrier": "UPS", "tracking_number": "1Z999"})
    assert missing_ship.status_code == 404

    ship_ok = api_client.post(
        f"{live_server_url}/api/orders/{order_id}/ship",
        json={"carrier": "UPS", "tracking_number": "1Z999AA10123456784", "push_to_marketplace": True},
    )
    assert ship_ok.status_code == 200
    ship_body = ship_ok.json()
    assert ship_body["order"]["fulfillment_status"] == "shipped"
    assert ship_body["order"]["shipped_at"] is not None
    assert int(ship_body["order"]["tracking_is_real"]) == 1
    assert ship_body["order"]["shipping_carrier"] == "UPS"
    assert ship_body["order"]["tracking_number"] == "1Z999AA10123456784"
    email_html_shipped = api_client.get(f"{live_server_url}/api/orders/{order_id}/materials/email.html")
    assert email_html_shipped.status_code == 200
    assert "1Z999AA10123456784" in email_html_shipped.text

    # Delete the sold item and verify order PDFs/receipts remain accessible (and can still update tracking!)
    api_client.post(f"{live_server_url}/api/inventory/delete", json={"scope": "sku", "sku": "SYN-SEQ-REV2-8V"})
    pdf_after = api_client.get(f"{live_server_url}/api/orders/{order_id}/materials/receipt.pdf")
    assert pdf_after.status_code == 200
    html_after = api_client.get(f"{live_server_url}/api/orders/{order_id}/materials/insert.html")
    assert html_after.status_code == 200
    ship_after_del = api_client.post(
        f"{live_server_url}/api/orders/{order_id}/ship",
        json={"carrier": "FedEx", "tracking_number": "789012345678", "push_to_marketplace": False},
    )
    assert ship_after_del.status_code == 200
    assert ship_after_del.json()["order"]["tracking_number"] == "789012345678"


@pytest.mark.integration
def test_deployment_healthz_proxy_oauth_and_cf_access_gate(
    live_server_url: str,
    api_client: requests.Session,
    monkeypatch: pytest.MonkeyPatch,
):
    """Verify /healthz, proxy/PUBLIC_BASE_URL OAuth callback URLs, XSS escaping, and Cloudflare Access gate."""
    # 1. /healthz works with no auth headers
    hz = api_client.get(f"{live_server_url}/healthz")
    assert hz.status_code == 200
    assert hz.json() == {"status": "ok"}

    # 1b. Supported bulk uploader CSV exports & Generic Backup CSV/JSON succeed; uploader-less channels return 400
    csv_resp = api_client.get(f"{live_server_url}/api/export/sweetwater-gx.csv?item_ids=item-fender-strat-62")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["Content-Type"]
    assert "attachment; filename=" in csv_resp.headers["Content-Disposition"]
    assert csv_resp.headers["X-Export-Count"] == "1"
    assert "title,condition,brand,description,price,top_category,sub_category,offers_enabled,delivery_method,shipping_price" in csv_resp.text
    assert ",guitars,electric-guitars," in csv_resp.text
    assert "GTR-FEND-1998-SB" in csv_resp.text

    for supported_csv in ("poshmark", "whatnot", "generic"):
        r_csv = api_client.get(f"{live_server_url}/api/export/{supported_csv}.csv?item_ids=item-fender-strat-62")
        assert r_csv.status_code == 200
        assert "text/csv" in r_csv.headers["Content-Type"]
        assert "GTR-FEND-1998-SB" in r_csv.text

    r_gen_json = api_client.get(f"{live_server_url}/api/export/generic.json?item_ids=item-fender-strat-62")
    assert r_gen_json.status_code == 200
    assert "application/json" in r_gen_json.headers["Content-Type"]
    assert r_gen_json.json()["marketplace_id"] == "generic"
    assert r_gen_json.json()["exported_count"] == 1
    assert r_gen_json.json()["listings"][0]["sku"] == "GTR-FEND-1998-SB"

    for disabled_mp in ("mercari", "offerup", "depop"):
        assert api_client.get(f"{live_server_url}/api/export/{disabled_mp}.csv?item_ids=item-fender-strat-62").status_code == 400
        assert api_client.get(f"{live_server_url}/api/export/{disabled_mp}.json?item_ids=item-fender-strat-62").status_code == 400

    # 2. OAuth callback respects X-Forwarded-Proto: https behind Cloudflare Tunnel
    r_fwd = api_client.post(
        f"{live_server_url}/api/oauth/reverb/start",
        headers={"X-Forwarded-Proto": "https", "Host": "tonevault.example.com"},
        json={"client_id": "cid-1"},
    )
    assert r_fwd.status_code == 200
    assert "redirect_uri=https%3A%2F%2Ftonevault.example.com%2Fapi%2Foauth%2Freverb%2Fcallback" in r_fwd.json()["authorize_url"]

    r_depop = api_client.post(
        f"{live_server_url}/api/oauth/depop/start",
        headers={"X-Forwarded-Proto": "https", "Host": "tonevault.example.com"},
        json={"client_id": "dep-cid-1", "client_secret": "dep-csec-1"},
    )
    assert r_depop.status_code == 200
    assert r_depop.json()["authorize_url"].startswith("https://www.depop.com/settings/oauth/apps/?")
    assert "redirect_uri=https%3A%2F%2Ftonevault.example.com%2Fapi%2Foauth%2Fdepop%2Fcallback" in r_depop.json()["authorize_url"]

    # 2b. Live publish endpoint rejects demo items with HTTP 428
    r_demo_pub = api_client.post(f"{live_server_url}/api/items/item-fender-strat-62/publish/etsy", json={"activate": False})
    assert r_demo_pub.status_code == 428
    assert "is_demo=True" in r_demo_pub.json()["error"]

    # 3. PUBLIC_BASE_URL overrides forwarded headers
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://gear.myshop.io/")
    r_pub = api_client.post(
        f"{live_server_url}/api/oauth/reverb/start",
        headers={"X-Forwarded-Proto": "http", "Host": "spoofed.evil.test"},
        json={"client_id": "cid-2"},
    )
    assert r_pub.status_code == 200
    assert "redirect_uri=https%3A%2F%2Fgear.myshop.io%2Fapi%2Foauth%2Freverb%2Fcallback" in r_pub.json()["authorize_url"]
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)

    # 4. OAuth error callback escapes HTML to prevent reflected XSS
    xss = api_client.get(f"{live_server_url}/api/oauth/reverb/callback?error=%3Cscript%3Ealert(1)%3C/script%3E")
    assert xss.status_code == 400
    assert "<script>" not in xss.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in xss.text

    # 5. REQUIRE_CF_ACCESS_EMAIL blocks requests lacking valid Cloudflare Access headers across verbs
    monkeypatch.setenv("REQUIRE_CF_ACCESS_EMAIL", "owner@example.com")
    assert api_client.get(f"{live_server_url}/healthz").status_code == 200
    assert api_client.get(f"{live_server_url}/api/state").status_code == 403
    assert api_client.post(f"{live_server_url}/api/poller/run", json={}).status_code == 403
    assert api_client.patch(f"{live_server_url}/api/items/item-fender-strat", json={"title": "x"}).status_code == 403
    assert api_client.put(f"{live_server_url}/api/items/item-fender-strat/pricing/reverb", json={}).status_code == 403
    assert api_client.delete(f"{live_server_url}/api/marketplaces/reverb/auth").status_code == 403

    # Missing JWT or wrong email still rejected
    assert (
        api_client.get(
            f"{live_server_url}/api/state",
            headers={"Cf-Access-Authenticated-User-Email": "owner@example.com"},
        ).status_code
        == 403
    )
    assert (
        api_client.get(
            f"{live_server_url}/api/state",
            headers={
                "Cf-Access-Authenticated-User-Email": "intruder@example.com",
                "Cf-Access-Jwt-Assertion": "eyJ.fake.jwt",
            },
        ).status_code
        == 403
    )

    # Matching email (case-insensitive) + JWT assertion succeeds
    ok = api_client.get(
        f"{live_server_url}/api/state",
        headers={
            "Cf-Access-Authenticated-User-Email": "Owner@Example.com",
            "Cf-Access-Jwt-Assertion": "eyJ.valid-at-edge.jwt",
        },
    )
    assert ok.status_code == 200
    assert "marketplaces" in ok.json()

    # 6. Static index.html injects content-hash cache-busting query params and sends no-store headers
    monkeypatch.delenv("REQUIRE_CF_ACCESS_EMAIL", raising=False)
    idx = api_client.get(f"{live_server_url}/")
    assert idx.status_code == 200
    assert "no-store" in idx.headers.get("Cache-Control", "")
    assert "/app.js?v=" in idx.text
    assert "/styles.css?v=" in idx.text
    js_match = idx.text.split('"/app.js?v=')[1].split('"')[0]
    js_res = api_client.get(f"{live_server_url}/app.js?v={js_match}")
    assert js_res.status_code == 200
    assert "no-store" in js_res.headers.get("Cache-Control", "")
    assert "btn-publish-channel" in js_res.text

    # 7. Store & shipping settings API persists origin ZIP + updates existing items
    gs = api_client.get(f"{live_server_url}/api/settings")
    assert gs.status_code == 200
    assert gs.json()["settings"]["origin_zip"] == "37203"

    ps = api_client.put(
        f"{live_server_url}/api/settings",
        json={
            "origin_zip": "11218",
            "default_shipping_primary_cost": 19.00,
            "apply_to_existing_items": True,
        },
    )
    assert ps.status_code == 200
    assert ps.json()["settings"]["origin_zip"] == "11218"
    assert ps.json()["settings"]["default_shipping_primary_cost"] == 19.0
    assert all(it["origin_zip"] == "11218" for it in ps.json()["state"]["items"])

    ep = api_client.get(f"{live_server_url}/api/settings/etsy-profiles")
    assert ep.status_code == 200
    assert ep.json()["profiles"] == []
    ps2 = api_client.put(
        f"{live_server_url}/api/settings",
        json={"etsy_shipping_profile_id": "222002"},
    )
    assert ps2.status_code == 200
    assert ps2.json()["settings"]["etsy_shipping_profile_id"] == "222002"


def test_fuzzy_category_publish_sync_and_export_headers_api(api_client: requests.Session, live_server_url: str) -> None:
    """Verify live publish, 1-click sync-live, PATCH auto-sync, /api/state, and CSV export matched categories."""
    _enable_channel(api_client, live_server_url, "facebook")

    def fake_http(req, timeout=15.0, **kwargs):
        url = req.full_url
        if "graph.facebook.com" in url and "/products" in url:
            return MockHttpResponse(200, {"id": "555000999"})
        if "graph.facebook.com" in url and "/555000999" in url:
            return MockHttpResponse(200, {"success": True})
        if "graph.facebook.com" in url:
            return MockHttpResponse(200, {"id": "777001", "name": "ToneVault FB Catalog"})
        return MockHttpResponse(200, {})

    with patch("urllib.request.urlopen", side_effect=fake_http):
        auth_resp = api_client.post(
            f"{live_server_url}/api/marketplaces/facebook/auth",
            json={"access_token": "fb-live-tok", "shop_or_user_id": "777001"},
        )
        assert auth_resp.status_code == 200

        created = api_client.post(
            f"{live_server_url}/api/items",
            json={
                "sku": "SYN-YAM-CS2X",
                "title": "Yamaha CS2X Control Synthesizer 1999",
                "brand": "Yamaha",
                "model": "CS2X",
                "category": "Synths & Keyboards",
                "condition": "Very Good",
                "base_price": 420.0,
                "total_quantity": 1,
                "image_urls": ["https://images.reverb.com/cs2x.jpg"],
            },
        )
        assert created.status_code == 201
        item_id = created.json()["item"]["id"]

        pub = api_client.post(f"{live_server_url}/api/items/{item_id}/publish/facebook", json={})
        assert pub.status_code == 200
        pub_data = pub.json()
        assert pub_data["result"]["matched_category"]["category_name"] == "Musical Instruments > Pianos & Keyboard Instruments"

        # State exposes matched_category_name on the Facebook channel row
        fb_ch = next(
            ch
            for it in pub_data["state"]["items"]
            if it["id"] == item_id
            for ch in it["channels"]
            if ch["marketplace_id"] == "facebook"
        )
        assert fb_ch["matched_category_name"] == "Musical Instruments > Pianos & Keyboard Instruments"
        assert fb_ch["matched_category_confidence"] >= 80

        # 1-click /sync-live/facebook pushes category & attributes
        sync_resp = api_client.post(f"{live_server_url}/api/items/{item_id}/sync-live/facebook", json={})
        assert sync_resp.status_code == 200
        assert sync_resp.json()["live_sync"]["synced_count"] == 1
        assert (
            sync_resp.json()["live_sync"]["synced"][0]["matched_category"]["category_name"]
            == "Musical Instruments > Pianos & Keyboard Instruments"
        )

        # PATCH /api/items/<id> changing category auto-syncs live Facebook listing with new fuzzy category
        patch_resp = api_client.patch(
            f"{live_server_url}/api/items/{item_id}",
            json={"category": "Effects Pedals"},
        )
        assert patch_resp.status_code == 200
        ls = patch_resp.json()["live_sync"]
        assert ls["synced_count"] == 1
        assert ls["synced"][0]["matched_category"]["category_name"] == "Musical Instruments > Pro Audio Equipment"

    # Disabled Mercari export returns 400; supported Sweetwater GX CSV includes X-Matched-Categories header
    exp_disabled = api_client.get(f"{live_server_url}/api/export/mercari.csv?item_ids={item_id}")
    assert exp_disabled.status_code == 400
    exp = api_client.get(f"{live_server_url}/api/export/sweetwater-gx.csv?item_ids={item_id}")
    assert exp.status_code == 200
    assert exp.headers.get("X-Matched-Categories")
    assert "pedals" in exp.text.lower()


def test_etsy_draft_activation_single_and_bulk_api(api_client: requests.Session, live_server_url: str, isolated_env) -> None:
    """Verify POST /api/items/<id>/activate/etsy and POST /api/inventory/activate-etsy-drafts."""
    import time as _time
    from db import get_connection

    db_path, _ = isolated_env
    _enable_channel(api_client, live_server_url, "etsy")
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, api_key, shop_or_user_id, account_label, verified_at
        ) VALUES ('etsy', 'oauth', 'etsy-tok', 'etsy-key:sec', '555123', 'ToneVault Vintage', ?)
        """,
        (_time.time(),),
    )

    c1 = api_client.post(
        f"{live_server_url}/api/items",
        json={"sku": "ET-DR-1", "title": "Alesis Midiverb 1986", "brand": "Alesis", "model": "Midiverb", "category": "Pro Audio / Studio", "condition": "Good", "year": "1986", "base_price": 175.0, "total_quantity": 1},
    ).json()["item"]
    c2 = api_client.post(
        f"{live_server_url}/api/items",
        json={"sku": "ET-DR-2", "title": "Yamaha CS2X 1999", "brand": "Yamaha", "model": "CS2X", "category": "Synths & Keyboards", "condition": "Very Good", "year": "1999", "base_price": 410.0, "total_quantity": 1},
    ).json()["item"]
    _attach_remote_listing(conn, c1["id"], "etsy", "46370001", status="draft", listing_url="https://www.etsy.com/your/shops/me/tools/listings/46370001")
    _attach_remote_listing(conn, c2["id"], "etsy", "46370002", status="draft", listing_url="https://www.etsy.com/your/shops/me/tools/listings/46370002")

    def fake_etsy(req, timeout=15.0, **kwargs):
        lid = req.full_url.rsplit("/", 1)[-1]
        return MockHttpResponse(200, {"listing_id": int(lid), "state": "active", "url": f"https://www.etsy.com/listing/{lid}"})

    with patch("urllib.request.urlopen", side_effect=fake_etsy):
        # Single endpoint publishes c1 draft live
        r_single = api_client.post(f"{live_server_url}/api/items/{c1['id']}/activate/etsy", json={})
        assert r_single.status_code == 200
        assert r_single.json()["result"]["activated"] is True
        assert r_single.json()["result"]["status"] == "active"

        # Demo item blocked with 428 Precondition Required
        r_demo = api_client.post(f"{live_server_url}/api/items/item-fender-strat-62/activate/etsy", json={})
        assert r_demo.status_code == 428

        # Bulk endpoint publishes remaining c2 draft and skips already-active c1
        r_bulk = api_client.post(
            f"{live_server_url}/api/inventory/activate-etsy-drafts",
            json={"item_ids": [c1["id"], c2["id"]]},
        )
        assert r_bulk.status_code == 200
        assert r_bulk.json()["activated_count"] == 1
        assert r_bulk.json()["skipped_count"] == 1
        ch2 = next(
            ch
            for it in r_bulk.json()["state"]["items"]
            if it["id"] == c2["id"]
            for ch in it["channels"]
            if ch["marketplace_id"] == "etsy"
        )
        assert ch2["status"] == "active"
        assert ch2["listing_url"] == "https://www.etsy.com/listing/46370002"


def test_ebay_marketplace_account_deletion_webhook_and_cf_bypass_api(
    api_client: requests.Session,
    live_server_url: str,
    monkeypatch,
) -> None:
    """Verify eBay account deletion GET SHA-256 challenge, POST redaction, token rules, and CF Access bypass."""
    import hashlib
    import re

    # 1. Settings auto-generates a compliant 32-80 char [A-Za-z0-9_-] token
    s0 = api_client.get(f"{live_server_url}/api/settings").json()["settings"]
    tok = s0["ebay_verification_token"]
    assert re.fullmatch(r"[A-Za-z0-9_-]{32,80}", tok)

    # Invalid tokens rejected with 400
    bad_short = api_client.put(f"{live_server_url}/api/settings", json={"ebay_verification_token": "too_short"})
    assert bad_short.status_code == 400
    bad_chars = api_client.put(f"{live_server_url}/api/settings", json={"ebay_verification_token": "a" * 35 + "!@#"})
    assert bad_chars.status_code == 400

    # Save a known custom token
    custom_tok = "ToneVault_eBay_Verify_Token_2026_Production_99"
    upd = api_client.put(f"{live_server_url}/api/settings", json={"ebay_verification_token": custom_tok})
    assert upd.status_code == 200
    assert upd.json()["settings"]["ebay_verification_token"] == custom_tok

    # Create an eBay order so we can verify POST deletion redacts buyer PII
    _enable_channel(api_client, live_server_url, "ebay")
    ord_resp = api_client.post(
        f"{live_server_url}/api/orders",
        json={
            "item_id": "item-strymon-bigsky",
            "marketplace_id": "ebay",
            "buyer_name": "ebay_user_to_delete",
            "buyer_email": "delete.me@example.com",
            "ship_street": "123 Private Ln",
            "ship_city": "Brooklyn",
            "ship_state": "NY",
            "ship_zip": "11218",
        },
    )
    assert ord_resp.status_code == 201

    # 2. Enforce REQUIRE_CF_ACCESS_EMAIL & PUBLIC_BASE_URL (production config)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_EMAIL", "owner@example.com")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://tonevault.alexdziena.com")

    # Normal endpoints stay blocked (403)
    assert api_client.get(f"{live_server_url}/api/state").status_code == 403

    # Missing challenge_code -> 400
    assert api_client.get(f"{live_server_url}/api/webhooks/ebay/account-deletion").status_code == 400

    # Valid GET challenge -> exact SHA-256(challenge_code + verification_token + endpoint)
    challenge = "eBay_Challenge_Code_ABC123"
    endpoint = "https://tonevault.alexdziena.com/api/webhooks/ebay/account-deletion"
    expected_hash = hashlib.sha256(f"{challenge}{custom_tok}{endpoint}".encode("utf-8")).hexdigest()

    ch_resp = api_client.get(f"{live_server_url}/api/webhooks/ebay/account-deletion?challenge_code={challenge}")
    assert ch_resp.status_code == 200
    assert "application/json" in ch_resp.headers.get("Content-Type", "")
    assert not ch_resp.content.startswith(b"\xef\xbb\xbf")  # Must not contain UTF-8 BOM
    assert ch_resp.json() == {"challengeResponse": expected_hash}

    # 3. POST account deletion notification succeeds without CF headers and redacts matching eBay buyer PII
    post_resp = api_client.post(
        f"{live_server_url}/api/webhooks/ebay/account-deletion",
        json={
            "metadata": {"topic": "MARKETPLACE_ACCOUNT_DELETION", "schemaVersion": "1.0"},
            "notification": {
                "notificationId": "notif-ebay-001",
                "data": {"username": "ebay_user_to_delete", "userId": "u-999", "eiasToken": "eias-1"},
            },
        },
    )
    assert post_resp.status_code == 200
    assert post_resp.json()["status"] == "acknowledged"
    assert post_resp.json()["redacted_orders"] == 1

    # Verify PII was scrubbed from orders and never written to sync_events
    monkeypatch.delenv("REQUIRE_CF_ACCESS_EMAIL", raising=False)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    st = api_client.get(f"{live_server_url}/api/state").json()
    ebay_ord = next(o for o in st["orders"] if o["marketplace_id"] == "ebay")
    assert ebay_ord["buyer_name"] == "[REDACTED]"
    assert ebay_ord["buyer_email"] == "redacted@deleted.local"
    assert ebay_ord["ship_street"] == "[REDACTED]"
    assert all("ebay_user_to_delete" not in ev["summary"] for ev in st["sync_events"])
    assert all(custom_tok not in ev["summary"] for ev in st["sync_events"])


def test_ebay_draft_activation_single_and_bulk_api(
    api_client: requests.Session,
    live_server_url: str,
    isolated_env,
) -> None:
    """Verify POST /api/items/<id>/activate/ebay and POST /api/inventory/activate-ebay-drafts."""
    import io
    import time
    import urllib.error
    from unittest.mock import patch

    from db import get_connection
    from test_unit_core import MockHttpResponse

    db_path, _ = isolated_env
    _enable_channel(api_client, live_server_url, "ebay")
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            marketplace_id, auth_mode, access_token, account_label, verified_at
        ) VALUES ('ebay', 'oauth', 'ebay-tok', 'eBaySeller', ?)
        """,
        (time.time(),),
    )
    conn.commit()

    c1 = api_client.post(
        f"{live_server_url}/api/items",
        json={"sku": "REV-EB-ACT1", "title": "Joyo R-11 Pedal", "category": "Effects Pedals", "base_price": 45.0, "total_quantity": 1},
    ).json()["item"]
    c2 = api_client.post(
        f"{live_server_url}/api/items",
        json={"sku": "REV-EB-ACT2", "title": "Yamaha CS2X Synth", "category": "Synths & Keyboards", "base_price": 235.0, "total_quantity": 1},
    ).json()["item"]

    _attach_remote_listing(conn, c1["id"], "ebay", "REV-EB-ACT1", status="draft", listing_url="https://www.ebay.com/sh/lst/active")
    _attach_remote_listing(conn, c2["id"], "ebay", "REV-EB-ACT2", status="draft", listing_url="https://www.ebay.com/sh/lst/active")

    seq = {"n": 0}

    def fake_ebay_trading(req, timeout=15.0, **kwargs):
        if "fulfillment_policy" in req.full_url:
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                {},
                io.BytesIO(b'{"errors":[{"errorId":20403,"longMessage":"User is not eligible for Business Policy."}]}'),
            )
        if "/ws/api.dll" in req.full_url:
            seq["n"] += 1
            lid = f"335800000{seq['n']}"
            return MockHttpResponse(
                200,
                f"<AddFixedPriceItemResponse xmlns='urn:ebay:apis:eBLBaseComponents'><Ack>Success</Ack><ItemID>{lid}</ItemID></AddFixedPriceItemResponse>",
            )
        raise AssertionError(f"Unexpected eBay URL: {req.full_url}")

    with patch("urllib.request.urlopen", side_effect=fake_ebay_trading):
        r_single = api_client.post(f"{live_server_url}/api/items/{c1['id']}/activate/ebay", json={})
        assert r_single.status_code == 200
        assert r_single.json()["result"]["activated"] is True
        assert r_single.json()["result"]["external_listing_id"] == "3358000001"
        assert r_single.json()["result"]["listing_url"] == "https://www.ebay.com/itm/3358000001"

        r_demo = api_client.post(f"{live_server_url}/api/items/item-fender-strat-62/activate/ebay", json={})
        assert r_demo.status_code == 428

        r_bulk = api_client.post(
            f"{live_server_url}/api/inventory/activate-ebay-drafts",
            json={"item_ids": [c1["id"], c2["id"]]},
        )
        assert r_bulk.status_code == 200
        assert r_bulk.json()["activated_count"] == 1
        assert r_bulk.json()["skipped_count"] == 1
        ch2 = next(
            ch
            for it in r_bulk.json()["state"]["items"]
            if it["id"] == c2["id"]
            for ch in it["channels"]
            if ch["marketplace_id"] == "ebay"
        )
        assert ch2["status"] == "active"
        assert ch2["listing_url"] == "https://www.ebay.com/itm/3358000002"


def test_facebook_personal_helper_endpoints(live_server_url: str, api_client: requests.Session) -> None:
    """Verify Chrome extension ZIP download, item photos ZIP endpoint, and FB Personal live URL endpoints."""
    import io
    import zipfile
    from unittest.mock import patch

    # 1. Chrome Extension ZIP download
    ext_resp = api_client.get(f"{live_server_url}/api/extensions/sellanything-extension.zip")
    assert ext_resp.status_code == 200
    assert ext_resp.headers["Content-Type"] == "application/zip"
    assert 'filename="sellanything-extension.zip"' in ext_resp.headers.get("Content-Disposition", "")
    with zipfile.ZipFile(io.BytesIO(ext_resp.content), "r") as zf:
        assert "sellanything-extension/manifest.json" in zf.namelist()
        assert "sellanything-extension/content.js" in zf.namelist()

    # 2. Enable Facebook Marketplace (Personal) & create real SKU with photos
    api_client.post(
        f"{live_server_url}/api/marketplaces/facebook_personal/toggle",
        json={"enabled": True, "accepted_fee_disclosure": True},
    )
    created = api_client.post(
        f"{live_server_url}/api/items",
        json={
            "sku": "FB-API-01",
            "title": "MXR Phase 90 Script",
            "brand": "MXR",
            "model": "Phase 90",
            "category": "Effects Pedals",
            "condition": "Excellent",
            "base_price": 120.0,
            "total_quantity": 1,
            "image_urls": ["https://images.reverb.com/mxr-1.jpg"],
        },
    ).json()["item"]

    # 3. Item photos ZIP endpoint (mocking safe remote image download)
    with patch("app._download_safe_remote_image", return_value=(b"\xff\xd8\xffJPEGDATA", ".jpg")):
        zresp = api_client.get(f"{live_server_url}/api/items/{created['id']}/photos.zip")
        assert zresp.status_code == 200
        assert zresp.headers["Content-Type"] == "application/zip"
        assert zresp.headers["X-Photo-Count"] == "1"
        with zipfile.ZipFile(io.BytesIO(zresp.content), "r") as zf:
            assert zf.namelist() == ["01_FB-API-01.jpg"]

    # 4. Demo item blocked from mark-live
    demo_mark = api_client.post(
        f"{live_server_url}/api/items/item-fender-strat-62/facebook-personal/mark-live",
        json={"listing_url": "https://www.facebook.com/marketplace/item/1234567890/"},
    )
    assert demo_mark.status_code == 400

    # 5. Invalid domain blocked
    bad_mark = api_client.post(
        f"{live_server_url}/api/items/{created['id']}/facebook-personal/mark-live",
        json={"listing_url": "https://example.com/marketplace/item/1234567890/"},
    )
    assert bad_mark.status_code == 400

    # 6. Valid FB Marketplace URL persists live state & unlink clears it
    ok_mark = api_client.post(
        f"{live_server_url}/api/items/{created['id']}/facebook-personal/mark-live",
        json={"listing_url": "https://www.facebook.com/marketplace/item/112233445566/?ref=search"},
    )
    assert ok_mark.status_code == 200
    assert ok_mark.json()["result"]["listing_url"] == "https://www.facebook.com/marketplace/item/112233445566/"
    ch = next(
        c
        for it in ok_mark.json()["state"]["items"]
        if it["id"] == created["id"]
        for c in it["channels"]
        if c["marketplace_id"] == "facebook_personal"
    )
    assert ch["is_live_remote"] is True
    assert ch["status"] == "active"

    cleared = api_client.post(
        f"{live_server_url}/api/items/{created['id']}/facebook-personal/mark-live",
        json={"clear": True},
    )
    assert cleared.status_code == 200
    ch_cleared = next(
        c
        for it in cleared.json()["state"]["items"]
        if it["id"] == created["id"]
        for c in it["channels"]
        if c["marketplace_id"] == "facebook_personal"
    )
    assert ch_cleared["is_live_remote"] is False

    # 7. Bulk sync links endpoint (dry_run preview + live commit + non-gear exclusion)
    bulk_preview = api_client.post(
        f"{live_server_url}/api/facebook-personal/bulk-sync-links",
        json={
            "dry_run": True,
            "listings": [
                {
                    "listing_url": "https://www.facebook.com/marketplace/item/554433221100/?ref=your_listings",
                    "title": "MXR Phase 90 Script Phaser Pedal",
                    "price": 120,
                    "status": "active",
                },
                {
                    "listing_url": "https://www.facebook.com/marketplace/item/998877665544/",
                    "title": "Vintage Oak Dining Chair",
                    "price": 40,
                    "status": "active",
                },
            ],
        },
    )
    assert bulk_preview.status_code == 200
    pr = bulk_preview.json()["result"]
    assert pr["matched_count"] == 1
    assert pr["unmatched_count"] == 1
    assert pr["matched"][0]["item_id"] == created["id"]
    assert pr["matched"][0]["listing_url"] == "https://www.facebook.com/marketplace/item/554433221100/"
    assert "state" not in bulk_preview.json()

    bulk_commit = api_client.post(
        f"{live_server_url}/api/facebook-personal/bulk-sync-links",
        json={
            "dry_run": False,
            "listings": [
                {
                    "listing_url": "https://www.facebook.com/marketplace/item/554433221100/",
                    "title": "MXR Phase 90 Script Phaser Pedal",
                    "price": 120,
                    "status": "active",
                },
            ],
        },
    )
    assert bulk_commit.status_code == 200
    cr = bulk_commit.json()["result"]
    assert cr["linked_count"] == 1
    ch_synced = next(
        c
        for it in bulk_commit.json()["state"]["items"]
        if it["id"] == created["id"]
        for c in it["channels"]
        if c["marketplace_id"] == "facebook_personal"
    )
    assert ch_synced["is_live_remote"] is True
    assert ch_synced["listing_url"] == "https://www.facebook.com/marketplace/item/554433221100/"


def test_api_inventory_delete_remote_delist_and_manual_reminders(
    live_server_url: str, api_client: requests.Session, isolated_env
) -> None:
    """Verify POST /api/inventory/delete supports delist_remote=True, ends connected channels, and surfaces FB Personal reminders."""
    import time
    from unittest.mock import patch

    from db import get_connection
    from tests.test_unit_core import MockHttpResponse

    db_path, _ = isolated_env
    for mp in ("reverb", "etsy", "facebook_personal"):
        api_client.post(
            f"{live_server_url}/api/marketplaces/{mp}/toggle",
            json={"enabled": True, "accepted_fee_disclosure": True},
        )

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
    conn.commit()

    created = api_client.post(
        f"{live_server_url}/api/items",
        json={
            "sku": "REV-API-DEL1",
            "title": "Korg Minilogue XD",
            "brand": "Korg",
            "model": "Minilogue XD",
            "category": "Synths & Keyboards",
            "base_price": 450.0,
            "total_quantity": 1,
        },
    ).json()["item"]

    _attach_remote_listing(conn, created["id"], "reverb", "81001122", status="active", listing_url="https://reverb.com/item/81001122")
    _attach_remote_listing(conn, created["id"], "etsy", "5566778899", status="active", listing_url="https://www.etsy.com/listing/5566778899")
    _attach_remote_listing(conn, created["id"], "facebook_personal", "334455667788", status="active", listing_url="https://www.facebook.com/marketplace/item/334455667788/")

    def fake_http(req, timeout=15.0, **kwargs):
        if req.get_method() == "PUT" and req.full_url.endswith("/api/my/listings/81001122/state/end"):
            return MockHttpResponse(200, {"message": "Ended"})
        if req.get_method() == "PATCH" and req.full_url.endswith("/v3/application/shops/65588940/listings/5566778899"):
            return MockHttpResponse(200, {"listing_id": 5566778899, "state": "inactive"})
        raise AssertionError(f"Unexpected HTTP call: {req.get_method()} {req.full_url}")

    with patch("urllib.request.urlopen", side_effect=fake_http):
        resp = api_client.post(
            f"{live_server_url}/api/inventory/delete",
            json={"scope": "sku", "sku": "REV-API-DEL1", "delist_remote": True},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted_count"] == 1
    assert body["remote_delist"]["requested"] is True
    assert body["remote_delist"]["ended_count"] == 2
    assert body["remote_delist"]["error_count"] == 0
    assert body["remote_delist"]["manual_reminder_count"] == 1
    assert body["remote_delist"]["manual_reminders"][0]["listing_url"] == "https://www.facebook.com/marketplace/item/334455667788/"
    assert all(i["sku"] != "REV-API-DEL1" for i in body["state"]["items"])


def test_inventory_folders_api_crud_and_bulk_move(live_server_url: str, api_client: requests.Session) -> None:
    """Verify GET/POST/PATCH/DELETE /api/folders and POST /api/inventory/move-folder endpoints."""
    # 1. Starter folder exists
    r_list = api_client.get(f"{live_server_url}/api/folders")
    assert r_list.status_code == 200
    assert any(f["name"] == "Musical Gear" for f in r_list.json()["folders"])

    # 2. Create Video Games & Fitness Equipment folders + duplicate rejected with 400
    r_vg = api_client.post(
        f"{live_server_url}/api/folders",
        json={"name": "Video Games", "icon": "sports_esports", "color": "#7c3aed"},
    )
    assert r_vg.status_code == 201
    vg_id = r_vg.json()["folder"]["id"]

    r_dup = api_client.post(f"{live_server_url}/api/folders", json={"name": "video games"})
    assert r_dup.status_code == 400

    r_fit = api_client.post(
        f"{live_server_url}/api/folders",
        json={"name": "Fitness Equipment", "icon": "fitness_center", "color": "#d97706"},
    )
    assert r_fit.status_code == 201
    fit_id = r_fit.json()["folder"]["id"]

    # 3. Create item in Video Games folder
    r_item = api_client.post(
        f"{live_server_url}/api/items",
        json={
            "sku": "VG-PS5-01",
            "title": "Elden Ring PS5",
            "brand": "Bandai Namco",
            "model": "PS5",
            "category": "Video Games & Consoles",
            "base_price": 39.0,
            "total_quantity": 1,
            "folder_id": vg_id,
        },
    )
    assert r_item.status_code == 201
    item_id = r_item.json()["item"]["id"]
    assert r_item.json()["item"]["folder_id"] == vg_id

    # 4. Move item to Fitness Equipment folder via /api/inventory/move-folder
    r_mv = api_client.post(
        f"{live_server_url}/api/inventory/move-folder",
        json={"item_ids": [item_id], "folder_id": fit_id},
    )
    assert r_mv.status_code == 200
    assert r_mv.json()["moved_count"] == 1
    assert any(i["id"] == item_id and i["folder_id"] == fit_id for i in r_mv.json()["state"]["items"])

    # 5. Rename folder via PATCH /api/folders/<id>
    r_ren = api_client.patch(f"{live_server_url}/api/folders/{fit_id}", json={"name": "Fitness & Gym"})
    assert r_ren.status_code == 200
    assert r_ren.json()["folder"]["name"] == "Fitness & Gym"

    # 6. Delete folder via DELETE /api/folders/<id> -> item safely unfiled, NOT deleted
    r_del = api_client.delete(f"{live_server_url}/api/folders/{fit_id}")
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True
    assert r_del.json()["unfiled_count"] == 1
    assert any(i["id"] == item_id and i["folder_id"] is None for i in r_del.json()["state"]["items"])


def test_fb_pending_actions_api_and_extension_v12_zip(
    live_server_url: str, api_client: requests.Session, isolated_env
) -> None:
    """Verify GET/POST pending FB actions endpoints and v1.2 Chrome extension ZIP packaging."""
    import io
    import json as _json
    import zipfile

    from db import get_connection

    db_path, _ = isolated_env

    # 1. Legacy extension ZIP alias also serves SellAnything v1.4.0 bundle
    zresp = api_client.get(f"{live_server_url}/api/extensions/fb-marketplace-autofill.zip")
    assert zresp.status_code == 200
    assert 'filename="sellanything-extension.zip"' in zresp.headers.get("Content-Disposition", "")
    with zipfile.ZipFile(io.BytesIO(zresp.content), "r") as zf:
        names = set(zf.namelist())
        assert "sellanything-extension/background.js" in names
        manifest = _json.loads(zf.read("sellanything-extension/manifest.json").decode("utf-8"))
        assert manifest["name"] == "SellAnything"
        assert manifest["version"] == "1.4.0"
        assert manifest["background"]["service_worker"] == "background.js"
        assert "https://ship.pirateship.com/*" in manifest["host_permissions"]

    # 2. Enable reverb & facebook_personal, create 2 SKUs with live FB links
    for mp in ("reverb", "facebook_personal"):
        api_client.post(
            f"{live_server_url}/api/marketplaces/{mp}/toggle",
            json={"enabled": True, "accepted_fee_disclosure": True},
        )

    i_sold = api_client.post(
        f"{live_server_url}/api/items",
        json={"sku": "API-FB-SOLD", "title": "DigiTech RP-20", "brand": "DigiTech", "model": "RP-20", "category": "Effects Pedals", "base_price": 175.0, "total_quantity": 1},
    ).json()["item"]
    i_del = api_client.post(
        f"{live_server_url}/api/items",
        json={"sku": "API-FB-DEL", "title": "Zoom 9002Pro", "brand": "Zoom", "model": "9002Pro", "category": "Effects Pedals", "base_price": 150.0, "total_quantity": 1},
    ).json()["item"]

    conn = get_connection(db_path)
    _attach_remote_listing(conn, i_sold["id"], "facebook_personal", "5111222333444", status="active", listing_url="https://www.facebook.com/marketplace/item/5111222333444/")
    _attach_remote_listing(conn, i_del["id"], "facebook_personal", "6111222333444", status="active", listing_url="https://www.facebook.com/marketplace/item/6111222333444/")

    # 3. Sell out i_sold on Reverb -> queues 'mark_sold'; delete i_del -> queues 'delete'
    r_ord = api_client.post(
        f"{live_server_url}/api/orders",
        json={"item_id": i_sold["id"], "marketplace_id": "reverb", "buyer_name": "Sam", "buyer_email": "sam@example.com"},
    )
    assert r_ord.status_code == 201

    r_del_sku = api_client.post(
        f"{live_server_url}/api/inventory/delete",
        json={"scope": "sku", "sku": "API-FB-DEL", "delist_remote": True},
    )
    assert r_del_sku.status_code == 200
    assert r_del_sku.json()["remote_delist"]["queued_fb_action_count"] == 1

    # 4. GET /api/facebook-personal/pending-actions returns both with exact actions
    r_pend = api_client.get(f"{live_server_url}/api/facebook-personal/pending-actions")
    assert r_pend.status_code == 200
    actions = r_pend.json()["actions"]
    assert len(actions) == 2
    by_fb = {a["fb_item_id"]: a for a in actions}
    assert by_fb["5111222333444"]["action"] == "mark_sold"
    assert by_fb["6111222333444"]["action"] == "delete"

    # 5. Resolve via single resolve + batch resolve clears the queue
    r_res1 = api_client.post(
        f"{live_server_url}/api/facebook-personal/pending-actions/{by_fb['5111222333444']['id']}/resolve",
        json={"status": "completed"},
    )
    assert r_res1.status_code == 200
    assert r_res1.json()["action"]["status"] == "completed"

    r_res2 = api_client.post(
        f"{live_server_url}/api/facebook-personal/pending-actions/resolve-batch",
        json={"ids": [by_fb["6111222333444"]["id"]], "status": "completed"},
    )
    assert r_res2.status_code == 200
    assert r_res2.json()["resolved_count"] == 1
    assert api_client.get(f"{live_server_url}/api/facebook-personal/pending-actions").json()["count"] == 0


def test_supabase_multi_user_auth_invite_only_idor_and_api_tokens_api(live_server_url: str, api_client, monkeypatch) -> None:
    """Verify full HTTP multi-user Supabase Auth lifecycle: public routes, 401 unauth, 403 invite-only, admin invite CRUD, User A vs User B IDOR prevention, session cookies, and API tokens."""
    import time
    import jwt as pyjwt

    secret = "api-integration-hs256-secret-32bytes!"
    monkeypatch.setenv("SUPABASE_URL", "https://api-test.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-api-test-key")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", secret)
    monkeypatch.setenv("ADMIN_EMAILS", "owner@tonevault.test")

    def _make_jwt(sub: str, email: str, name: str = "User") -> str:
        return pyjwt.encode(
            {
                "sub": sub,
                "email": email,
                "aud": "authenticated",
                "iss": "https://api-test.supabase.co/auth/v1",
                "exp": int(time.time() + 3600),
                "user_metadata": {"full_name": name},
            },
            secret,
            algorithm="HS256",
        )

    # 1. Public routes remain accessible without auth
    assert api_client.get(f"{live_server_url}/healthz").status_code == 200
    assert api_client.get(f"{live_server_url}/privacy").status_code == 200
    assert api_client.get(f"{live_server_url}/terms").status_code == 200
    cfg = api_client.get(f"{live_server_url}/api/auth/config").json()
    assert cfg["enabled"] is True
    assert cfg["provider"] == "supabase"
    fb_del = api_client.post(f"{live_server_url}/api/webhooks/facebook/data-deletion", json={})
    assert fb_del.status_code == 200 and fb_del.json()["confirmation_code"].startswith("tv-fbdel-")

    # 2. Protected routes reject unauthenticated requests (401) and non-invited users (403 invite_only)
    r_unauth = api_client.get(f"{live_server_url}/api/state")
    assert r_unauth.status_code == 401
    assert r_unauth.json()["code"] == "auth_required"

    stranger_tok = _make_jwt("sub-stranger", "uninvited@example.com")
    r_stranger = api_client.get(
        f"{live_server_url}/api/state",
        headers={"Authorization": f"Bearer {stranger_tok}"},
    )
    assert r_stranger.status_code == 403
    assert r_stranger.json()["code"] == "invite_only"

    # 3. Admin signs in, creates an item, folder, and order, and invites a friend
    admin_tok = _make_jwt("sub-owner-1", "owner@tonevault.test", "Owner Admin")
    h_admin = {"Authorization": f"Bearer {admin_tok}"}

    r_me = api_client.get(f"{live_server_url}/api/auth/me", headers=h_admin)
    assert r_me.status_code == 200
    assert r_me.json()["user"]["role"] == "admin"

    assert api_client.post(
        f"{live_server_url}/api/marketplaces/reverb/toggle",
        headers=h_admin,
        json={"enabled": True, "accepted_fee_disclosure": True},
    ).status_code == 200

    r_folder = api_client.post(f"{live_server_url}/api/folders", headers=h_admin, json={"name": "Owner Vault"})
    assert r_folder.status_code == 201
    admin_folder_id = r_folder.json()["folder"]["id"]

    r_item = api_client.post(
        f"{live_server_url}/api/items",
        headers=h_admin,
        json={"sku": "OWNER-ONLY-01", "title": "Owner Secret Guitar", "base_price": 1200.0, "folder_id": admin_folder_id},
    )
    assert r_item.status_code == 201
    admin_item_id = r_item.json()["item"]["id"]

    r_order = api_client.post(
        f"{live_server_url}/api/orders",
        headers=h_admin,
        json={"item_id": admin_item_id, "marketplace_id": "reverb", "buyer_name": "Secret Buyer"},
    )
    assert r_order.status_code == 201
    admin_order_id = r_order.json()["order"]["id"]

    r_inv = api_client.post(
        f"{live_server_url}/api/admin/invites",
        headers=h_admin,
        json={"email": "friend@band.test", "role": "user", "note": "Bassist"},
    )
    assert r_inv.status_code == 201
    assert any(i["email"] == "friend@band.test" for i in r_inv.json()["invites"])

    # 4. Invited Friend signs in -> sees empty isolated inventory, blocked from Admin APIs & Admin resources (IDOR!)
    friend_tok = _make_jwt("sub-friend-2", "friend@band.test", "Band Friend")
    h_friend = {"Authorization": f"Bearer {friend_tok}"}

    r_fstate = api_client.get(f"{live_server_url}/api/state", headers=h_friend)
    assert r_fstate.status_code == 200
    assert r_fstate.json()["items"] == []
    assert r_fstate.json()["orders"] == []
    assert r_fstate.json()["current_user"]["role"] == "user"

    # Non-admin blocked from admin endpoints and QA/Debug mode toggle (403)
    assert api_client.get(f"{live_server_url}/api/admin/invites", headers=h_friend).status_code == 403
    assert api_client.post(
        f"{live_server_url}/api/admin/invites",
        headers=h_friend,
        json={"email": "hacker@bad.test"},
    ).status_code == 403
    assert api_client.put(
        f"{live_server_url}/api/settings",
        headers=h_friend,
        json={"qa_debug_mode": True},
    ).status_code == 403
    assert api_client.put(
        f"{live_server_url}/api/settings",
        headers=h_admin,
        json={"qa_debug_mode": True},
    ).status_code == 200
    assert api_client.put(
        f"{live_server_url}/api/settings",
        headers=h_admin,
        json={"qa_debug_mode": False},
    ).status_code == 200

    # Strict IDOR prevention: Friend cannot PATCH/DELETE/download Admin's item, folder, photos, or order PDF
    assert api_client.patch(
        f"{live_server_url}/api/items/{admin_item_id}",
        headers=h_friend,
        json={"title": "Pwned"},
    ).status_code == 400
    assert api_client.delete(f"{live_server_url}/api/folders/{admin_folder_id}", headers=h_friend).status_code == 400
    assert api_client.get(f"{live_server_url}/api/items/{admin_item_id}/photos.zip", headers=h_friend).status_code == 404
    assert api_client.get(
        f"{live_server_url}/api/orders/{admin_order_id}/materials/label.pdf",
        headers=h_friend,
    ).status_code == 404

    # 5. Session cookie endpoint enables cookie-based PDF downloads for Admin's own order
    r_cookie = api_client.post(
        f"{live_server_url}/api/auth/session-cookie",
        json={"access_token": admin_tok},
    )
    assert r_cookie.status_code == 200
    assert "tv_access_token=" in r_cookie.headers.get("Set-Cookie", "")
    r_pdf = api_client.get(
        f"{live_server_url}/api/orders/{admin_order_id}/materials/label.pdf",
        headers={"Cookie": f"tv_access_token={admin_tok}"},
    )
    assert r_pdf.status_code == 200
    assert r_pdf.content.startswith(b"%PDF")

    # 6. Friend creates & revokes a personal API token (Chrome Extension multi-user auth)
    r_tok = api_client.post(
        f"{live_server_url}/api/auth/tokens",
        headers=h_friend,
        json={"label": "Friend Chrome Ext"},
    )
    assert r_tok.status_code == 201
    pat = r_tok.json()["token"]["token"]
    tok_id = r_tok.json()["token"]["id"]
    assert pat.startswith("tv_pat_")

    r_pat_ok = api_client.get(
        f"{live_server_url}/api/facebook-personal/pending-actions",
        headers={"Authorization": f"Bearer {pat}"},
    )
    assert r_pat_ok.status_code == 200

    assert api_client.delete(f"{live_server_url}/api/auth/tokens/{tok_id}", headers=h_friend).status_code == 200
    assert api_client.get(
        f"{live_server_url}/api/facebook-personal/pending-actions",
        headers={"Authorization": f"Bearer {pat}"},
    ).status_code == 401


def test_spellcheck_and_custom_dictionary_api(live_server_url: str, api_client: requests.Session) -> None:
    """Verify POST /api/spellcheck and GET/POST/DELETE /api/spellcheck/dictionary endpoints."""
    r_sc = api_client.post(
        f"{live_server_url}/api/spellcheck",
        json={
            "fields": {
                "title": "1998 Fender Stratocastr Guitr",
                "description": "Excelent conditon with custom qzmodz circuit and Strymon BigSky ready.",
                "finish_color": "Sunbrst",
            },
            "context": {"brand": "Fender", "model": "Stratocaster", "sku": "GTR-98"},
        },
    )
    assert r_sc.status_code == 200
    data = r_sc.json()
    assert data["ok"] is True
    flagged = {(i["field"], i["word"]) for i in data["issues"]}
    assert ("title", "Stratocastr") in flagged
    assert ("title", "Guitr") in flagged
    assert ("description", "Excelent") in flagged
    assert ("description", "conditon") in flagged
    assert ("description", "qzmodz") in flagged
    assert ("finish_color", "Sunbrst") in flagged
    assert all(w.lower() not in {"fender", "strymon", "bigsky"} for _, w in flagged)

    # Add custom word -> verify persisted & ignored on re-check
    r_add = api_client.post(f"{live_server_url}/api/spellcheck/dictionary", json={"word": "qzmodz"})
    assert r_add.status_code == 201
    assert "qzmodz" in r_add.json()["words"]

    r_list = api_client.get(f"{live_server_url}/api/spellcheck/dictionary")
    assert r_list.status_code == 200
    assert "qzmodz" in r_list.json()["words"]

    r_sc2 = api_client.post(
        f"{live_server_url}/api/spellcheck",
        json={"fields": {"description": "Clean qzmodz circuit."}},
    )
    assert r_sc2.status_code == 200
    assert r_sc2.json()["issue_count"] == 0

    # Remove custom word -> flagged again
    r_del = api_client.delete(f"{live_server_url}/api/spellcheck/dictionary/qzmodz")
    assert r_del.status_code == 200
    assert "qzmodz" not in r_del.json()["words"]


def test_new_marketplaces_exports_and_community_bst_api_workflow(
    api_client: requests.Session, live_server_url: str
) -> None:
    """End-to-end REST API test for 7 new marketplaces + Community BST discovery, custom groups, message ingest, Accept Offer (Paxos hold), and order conversion."""
    # 1. Whatnot CSV uploader succeeds; Whatnot JSON and uploader-less new channels return 400
    r_wn_csv = api_client.get(f"{live_server_url}/api/export/whatnot.csv")
    assert r_wn_csv.status_code == 200
    assert "Shipping Profile" in r_wn_csv.text
    assert api_client.get(f"{live_server_url}/api/export/whatnot.json").status_code == 400
    for mp_id in ("goat", "stockx", "grailed", "thredup", "vinted", "vestiaire", "facebook_groups", "reddit_bst"):
        assert api_client.get(f"{live_server_url}/api/export/{mp_id}.csv").status_code == 400
        assert api_client.get(f"{live_server_url}/api/export/{mp_id}.json").status_code == 400

    # 2. Trigger synchronous discovery for a category -> finds Reddit BST groups & returns honest FB search links (never stores fake search URLs as real groups)
    r_disc = api_client.post(f"{live_server_url}/api/community/discover", json={"category": "Effects Pedals", "sync": True})
    assert r_disc.status_code == 200
    assert r_disc.json()["reddit_found"] >= 1
    assert r_disc.json()["facebook_new"] == 0
    assert len(r_disc.json()["fb_search_links"]) >= 1

    # 3. Add custom category-level Reddit group & custom item-level Facebook BST group
    r_cg1 = api_client.post(
        f"{live_server_url}/api/community/groups",
        json={"platform": "reddit", "scope_type": "category", "category": "Electric Guitars", "handle_or_url": "r/CustomGuitarBST"},
    )
    assert r_cg1.status_code == 201
    assert r_cg1.json()["group"]["handle_or_url"] == "r/CustomGuitarBST"

    r_cg2 = api_client.post(
        f"{live_server_url}/api/community/groups",
        json={
            "platform": "facebook_group",
            "scope_type": "item",
            "item_id": "item-fender-strat-62",
            "handle_or_url": "https://www.facebook.com/groups/vintage-fender-bst/",
            "name": "Vintage Fender BST",
        },
    )
    assert r_cg2.status_code == 201
    g2_id = r_cg2.json()["group"]["id"]

    # Per-item groups + formatted post drafts
    r_ig = api_client.get(f"{live_server_url}/api/community/items/item-fender-strat-62/groups")
    assert r_ig.status_code == 200
    assert any(g["id"] == g2_id for g in r_ig.json()["groups"])
    assert len(r_ig.json()["drafts"]) >= 2

    # 4. Ingest batch of FB Group comments (Chrome extension v1.3.0 payload format)
    r_ing = api_client.post(
        f"{live_server_url}/api/community/messages/ingest",
        json={
            "messages": [
                {
                    "platform": "facebook_group",
                    "source_type": "group_comment",
                    "external_message_id": "fbext-strat-offer-1",
                    "item_id": "item-fender-strat-62",
                    "sender_handle": "Sam Tone",
                    "body": "Would you take $1525 shipped to 10001?",
                }
            ]
        },
    )
    assert r_ing.status_code == 200
    assert r_ing.json()["ingested_count"] == 1
    msg_id = r_ing.json()["results"][0]["message"]["id"]
    assert r_ing.json()["results"][0]["message"]["detected_offer_amount"] == 1525.0

    # 5. Accept Offer -> creates 60-min Paxos Cart Hold + Payment/Shipping Prep
    r_acc = api_client.post(
        f"{live_server_url}/api/community/messages/{msg_id}/accept-offer",
        json={"accepted_price": 1525.0, "buyer_zip": "10001"},
    )
    assert r_acc.status_code == 200
    acc_data = r_acc.json()
    assert acc_data["reservation"]["status"] == "active"
    assert acc_data["payment_prep"]["recommended_shipping"]["cost"] > 0
    assert "$1525.00" in acc_data["payment_prep"]["reply_text"]

    # 6. Convert accepted hold into completed order
    r_ord = api_client.post(
        f"{live_server_url}/api/orders",
        json={
            **acc_data["payment_prep"]["checkout_prefill"],
            "buyer_email": "sam@example.com",
            "ship_street": "500 5th Ave",
            "ship_city": "New York",
            "ship_state": "NY",
        },
    )
    assert r_ord.status_code == 201
    assert r_ord.json()["order"]["sale_price"] == 1525.0
    st_comm = api_client.get(f"{live_server_url}/api/community/state").json()
    assert next(m for m in st_comm["messages"] if m["id"] == msg_id)["status"] == "converted"

    # Toggle & Delete custom group
    assert api_client.patch(f"{live_server_url}/api/community/groups/{g2_id}", json={"enabled": False}).status_code == 200
    assert api_client.delete(f"{live_server_url}/api/community/groups/{g2_id}").status_code == 200


def test_api_custom_boxed_dimensions_and_shipping_compare(
    live_server_url: str, api_client: requests.Session
) -> None:
    """Verify explicit boxed dimensions on create/PATCH are never auto-padded and /api/shipping/compare echoes exact inputs."""
    r_create = api_client.post(
        f"{live_server_url}/api/items",
        json={
            "sku": "BOX-EXACT-01",
            "title": "Boss DD-7 Delay Pedal",
            "brand": "Boss",
            "model": "DD-7",
            "category": "Effects Pedals",
            "condition": "Excellent",
            "base_price": 135.0,
            "total_quantity": 1,
            "weight_lbs": 1.0,
            "length_in": 5.0,
            "width_in": 3.0,
            "height_in": 2.0,
            "boxed_weight_lbs": 2.4,
            "boxed_length_in": 8.0,
            "boxed_width_in": 6.0,
            "boxed_height_in": 4.0,
        },
    )
    assert r_create.status_code == 201
    created_id = r_create.json()["item"]["id"]
    item_state = next(i for i in r_create.json()["state"]["items"] if i["id"] == created_id)
    assert item_state["has_custom_boxed_dimensions"] is True
    assert item_state["boxed_dimensions"] == {
        "weight_lbs": 2.4,
        "length_in": 8.0,
        "width_in": 6.0,
        "height_in": 4.0,
    }

    # Clear custom boxed dimensions -> reverts to +10% / +2 lbs on inventory dimensions
    r_clear = api_client.patch(
        f"{live_server_url}/api/items/{created_id}",
        json={
            "boxed_weight_lbs": None,
            "boxed_length_in": None,
            "boxed_width_in": None,
            "boxed_height_in": None,
        },
    )
    assert r_clear.status_code == 200
    item_auto = next(i for i in r_clear.json()["state"]["items"] if i["id"] == created_id)
    assert item_auto["has_custom_boxed_dimensions"] is False
    assert item_auto["boxed_dimensions"] == {
        "weight_lbs": 3.0,
        "length_in": 6,
        "width_in": 4,
        "height_in": 3,
    }

    # /api/shipping/compare preserves exact boxed inputs
    r_cmp = api_client.post(
        f"{live_server_url}/api/shipping/compare",
        json={
            "weight_lbs": 14.3,
            "length_in": 20.5,
            "width_in": 15.0,
            "height_in": 8.5,
            "origin_zip": "11218",
            "dest_zip": "94107",
            "marketplace_id": "reverb",
        },
    )
    assert r_cmp.status_code == 200
    body = r_cmp.json()
    assert body["weight_lbs"] == 14.3
    assert body["length_in"] == 20.5
    assert body["width_in"] == 15.0
    assert body["height_in"] == 8.5


def test_api_order_tracking_url_lifecycle(
    live_server_url: str, api_client: requests.Session
) -> None:
    """Verify orders omit tracking_url for local REF-LOCAL refs and return canonical carrier URLs once shipped."""
    # Enable reverb first so we can create an order
    r_mp = api_client.post(
        f"{live_server_url}/api/marketplaces/reverb/toggle",
        json={"enabled": True, "accepted_fee_disclosure": True},
    )
    assert r_mp.status_code == 200

    # Create an order -> starts with REF-LOCAL-... and empty tracking_url
    r_ord = api_client.post(
        f"{live_server_url}/api/orders",
        json={
            "item_id": "item-fender-strat-62",
            "marketplace_id": "reverb",
            "buyer_name": "Tracking Tester",
            "buyer_email": "track@example.com",
            "ship_street": "742 Evergreen Terrace",
            "ship_city": "Brooklyn",
            "ship_state": "NY",
            "ship_zip": "11218",
        },
    )
    assert r_ord.status_code == 201
    order = r_ord.json()["order"]
    order_id = order["id"]
    assert order["tracking_url"] == ""
    assert order["tracking_number"].startswith("REF-LOCAL-")

    # Mark shipped with FedEx tracking -> returns canonical FedEx tracking_url in ship response & /api/state
    r_ship = api_client.post(
        f"{live_server_url}/api/orders/{order_id}/ship",
        json={
            "carrier": "FedEx",
            "tracking_number": "794644790138",
            "push_to_marketplace": False,
        },
    )
    assert r_ship.status_code == 200
    shipped = r_ship.json()["order"]
    expected_fedex_url = "https://www.fedex.com/fedextrack/?trknbr=794644790138"
    assert shipped["tracking_url"] == expected_fedex_url

    r_state = api_client.get(f"{live_server_url}/api/state")
    assert r_state.status_code == 200
    state_order = next(o for o in r_state.json()["orders"] if o["id"] == order_id)
    assert state_order["tracking_url"] == expected_fedex_url

