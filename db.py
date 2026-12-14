"""SQLite persistence layer with WAL mode and strict consistency tables."""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_DB_PATH = Path(os.environ.get("CROSSLIST_DB_PATH") or (Path(__file__).resolve().parent / "gear_crosslist.db"))

_LOCAL = threading.local()


def get_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """Return a thread-local SQLite connection configured for strict concurrency."""
    target = str(db_path or DEFAULT_DB_PATH)
    cache: Dict[str, sqlite3.Connection] = getattr(_LOCAL, "conns", {})
    conn = cache.get(target)
    if conn is None:
        conn = sqlite3.connect(target, timeout=30.0, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        cache[target] = conn
        _LOCAL.conns = cache
    return conn


def close_connections() -> None:
    """Close any thread-local connections (primarily for test teardown)."""
    cache: Dict[str, sqlite3.Connection] = getattr(_LOCAL, "conns", {})
    for conn in cache.values():
        try:
            conn.close()
        except Exception:
            pass
    _LOCAL.conns = {}


def init_db(db_path: Optional[Path] = None) -> None:
    """Create schema and seed realistic musical gear inventory + marketplaces."""
    conn = get_connection(db_path)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS marketplaces (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            domain TEXT NOT NULL,
            is_primary INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 0,
            fee_disclosure_accepted INTEGER NOT NULL DEFAULT 0,
            supports_shipping INTEGER NOT NULL DEFAULT 1,
            supports_local_pickup INTEGER NOT NULL DEFAULT 0,
            listing_fee_flat REAL NOT NULL DEFAULT 0.0,
            commission_pct REAL NOT NULL DEFAULT 0.0,
            payment_processing_pct REAL NOT NULL DEFAULT 0.0,
            payment_processing_flat REAL NOT NULL DEFAULT 0.0,
            per_order_fee REAL NOT NULL DEFAULT 0.0,
            commission_cap REAL,
            fee_on_shipping INTEGER NOT NULL DEFAULT 1,
            fee_on_tax INTEGER NOT NULL DEFAULT 0,
            payout_mode TEXT NOT NULL DEFAULT 'cash',
            cart_feasibility TEXT NOT NULL,
            cart_feasibility_note TEXT NOT NULL,
            poll_interval_sec INTEGER NOT NULL DEFAULT 30,
            last_polled_at REAL,
            config_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS inventory_folders (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            icon TEXT NOT NULL DEFAULT 'folder',
            color TEXT NOT NULL DEFAULT '#0f766e',
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS items (
            id TEXT PRIMARY KEY,
            sku TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            brand TEXT NOT NULL,
            model TEXT NOT NULL,
            category TEXT NOT NULL,
            condition TEXT NOT NULL,
            year TEXT NOT NULL DEFAULT '',
            finish_color TEXT NOT NULL DEFAULT '',
            serial_number TEXT NOT NULL DEFAULT '',
            weight_lbs REAL NOT NULL DEFAULT 10.0,
            length_in REAL NOT NULL DEFAULT 44.0,
            width_in REAL NOT NULL DEFAULT 17.0,
            height_in REAL NOT NULL DEFAULT 6.0,
            base_price REAL NOT NULL,
            total_quantity INTEGER NOT NULL CHECK(total_quantity >= 0),
            reserved_quantity INTEGER NOT NULL DEFAULT 0 CHECK(reserved_quantity >= 0),
            sold_quantity INTEGER NOT NULL DEFAULT 0 CHECK(sold_quantity >= 0),
            attribute_revision INTEGER NOT NULL DEFAULT 1,
            origin_zip TEXT NOT NULL DEFAULT '37203',
            seller_name TEXT NOT NULL DEFAULT 'ToneVault Used Gear',
            seller_email TEXT NOT NULL DEFAULT 'orders@tonevaultgear.local',
            is_demo INTEGER NOT NULL DEFAULT 0,
            image_urls_json TEXT NOT NULL DEFAULT '[]',
            folder_id TEXT REFERENCES inventory_folders(id) ON DELETE SET NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS item_marketplace_listings (
            id TEXT PRIMARY KEY,
            item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
            marketplace_id TEXT NOT NULL REFERENCES marketplaces(id) ON DELETE CASCADE,
            external_listing_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            pricing_mode TEXT NOT NULL DEFAULT 'match_base',
            custom_price REAL,
            ref_marketplace_id TEXT,
            percent_of_ref REAL DEFAULT 100.0,
            resolved_price REAL NOT NULL,
            synced_quantity INTEGER NOT NULL DEFAULT 0,
            synced_attribute_revision INTEGER NOT NULL DEFAULT 0,
            last_fencing_token INTEGER NOT NULL DEFAULT 0,
            listing_url TEXT NOT NULL DEFAULT '',
            watchers_count INTEGER NOT NULL DEFAULT 0,
            views_count INTEGER NOT NULL DEFAULT 0,
            ebay_eligible_buyers INTEGER NOT NULL DEFAULT 0,
            auto_offer_pct REAL NOT NULL DEFAULT 0.0,
            last_price_changed_at REAL,
            matched_category_id TEXT NOT NULL DEFAULT '',
            matched_category_name TEXT NOT NULL DEFAULT '',
            matched_category_confidence INTEGER NOT NULL DEFAULT 0,
            remote_snapshot_json TEXT NOT NULL DEFAULT '{}',
            last_synced_at REAL,
            UNIQUE(item_id, marketplace_id)
        );

        CREATE TABLE IF NOT EXISTS cart_reservations (
            id TEXT PRIMARY KEY,
            item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
            marketplace_id TEXT NOT NULL REFERENCES marketplaces(id),
            buyer_session TEXT NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'active', -- active | converted | expired | released
            fencing_token INTEGER NOT NULL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            resolved_at REAL
        );

        CREATE TABLE IF NOT EXISTS paxos_acceptors (
            acceptor_id TEXT PRIMARY KEY,
            promised_ballot INTEGER NOT NULL DEFAULT 0,
            accepted_ballot INTEGER NOT NULL DEFAULT 0,
            accepted_value_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS paxos_log (
            log_index INTEGER PRIMARY KEY AUTOINCREMENT,
            ballot INTEGER NOT NULL,
            operation TEXT NOT NULL,
            item_id TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            quorum_votes INTEGER NOT NULL,
            status TEXT NOT NULL,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS sync_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            item_id TEXT,
            marketplace_id TEXT,
            fencing_token INTEGER,
            summary TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY,
            order_number TEXT NOT NULL UNIQUE,
            item_id TEXT REFERENCES items(id) ON DELETE SET NULL,
            item_title_snapshot TEXT NOT NULL DEFAULT '',
            item_sku_snapshot TEXT NOT NULL DEFAULT '',
            item_snapshot_json TEXT NOT NULL DEFAULT '{}',
            marketplace_id TEXT NOT NULL REFERENCES marketplaces(id),
            buyer_name TEXT NOT NULL,
            buyer_email TEXT NOT NULL,
            ship_street TEXT NOT NULL,
            ship_city TEXT NOT NULL,
            ship_state TEXT NOT NULL,
            ship_zip TEXT NOT NULL,
            sale_price REAL NOT NULL,
            buyer_shipping_paid REAL NOT NULL,
            estimated_tax REAL NOT NULL DEFAULT 0.0,
            marketplace_fee_total REAL NOT NULL,
            marketplace_fee_breakdown_json TEXT NOT NULL,
            shipping_carrier TEXT NOT NULL,
            shipping_service TEXT NOT NULL,
            shipping_provider TEXT NOT NULL,
            shipping_cost REAL NOT NULL,
            shipping_savings_vs_default REAL NOT NULL DEFAULT 0.0,
            tracking_number TEXT NOT NULL,
            net_payout REAL NOT NULL,
            label_pdf_path TEXT NOT NULL,
            insert_pdf_path TEXT NOT NULL,
            receipt_pdf_path TEXT NOT NULL,
            email_eml_path TEXT NOT NULL,
            email_sent INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS marketplace_credentials (
            marketplace_id TEXT PRIMARY KEY REFERENCES marketplaces(id) ON DELETE CASCADE,
            auth_mode TEXT NOT NULL DEFAULT 'token',
            access_token TEXT NOT NULL DEFAULT '',
            refresh_token TEXT NOT NULL DEFAULT '',
            api_key TEXT NOT NULL DEFAULT '',
            api_secret TEXT NOT NULL DEFAULT '',
            shop_or_user_id TEXT NOT NULL DEFAULT '',
            account_label TEXT NOT NULL DEFAULT '',
            use_sandbox INTEGER NOT NULL DEFAULT 0,
            verified_at REAL,
            token_expires_at REAL,
            raw_profile_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS external_orders_processed (
            id TEXT PRIMARY KEY,
            marketplace_id TEXT NOT NULL REFERENCES marketplaces(id) ON DELETE CASCADE,
            external_order_id TEXT NOT NULL,
            order_state TEXT NOT NULL,
            item_id TEXT REFERENCES items(id) ON DELETE SET NULL,
            reservation_id TEXT,
            local_order_id TEXT,
            raw_order_json TEXT NOT NULL DEFAULT '{}',
            processed_at REAL NOT NULL,
            UNIQUE(marketplace_id, external_order_id)
        );

        CREATE TABLE IF NOT EXISTS offer_campaigns (
            id TEXT PRIMARY KEY,
            item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
            marketplace_id TEXT NOT NULL REFERENCES marketplaces(id) ON DELETE CASCADE,
            action_type TEXT NOT NULL, -- reverb_price_drop | reverb_direct_offer | ebay_send_offer | ebay_price_drop
            old_price REAL NOT NULL,
            new_price REAL NOT NULL,
            discount_pct REAL NOT NULL,
            expected_gross_lift REAL NOT NULL DEFAULT 0.0,
            status TEXT NOT NULL DEFAULT 'dispatched',
            remote_response_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS app_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            origin_zip TEXT NOT NULL DEFAULT '37203',
            origin_country_iso TEXT NOT NULL DEFAULT 'US',
            seller_name TEXT NOT NULL DEFAULT 'ToneVault Used Gear',
            seller_email TEXT NOT NULL DEFAULT 'orders@tonevaultgear.local',
            default_shipping_profile_title TEXT NOT NULL DEFAULT 'ToneVault Standard US Shipping',
            default_shipping_primary_cost REAL NOT NULL DEFAULT 25.0,
            default_shipping_secondary_cost REAL NOT NULL DEFAULT 10.0,
            min_processing_days INTEGER NOT NULL DEFAULT 1,
            max_processing_days INTEGER NOT NULL DEFAULT 3,
            min_delivery_days INTEGER NOT NULL DEFAULT 3,
            max_delivery_days INTEGER NOT NULL DEFAULT 7,
            accepts_returns INTEGER NOT NULL DEFAULT 1,
            accepts_exchanges INTEGER NOT NULL DEFAULT 0,
            return_deadline_days INTEGER NOT NULL DEFAULT 14,
            etsy_shipping_profile_id TEXT NOT NULL DEFAULT '',
            ebay_verification_token TEXT NOT NULL DEFAULT '',
            folders_initialized INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS fb_pending_actions (
            id TEXT PRIMARY KEY,
            item_id TEXT,
            sku TEXT NOT NULL,
            item_title TEXT NOT NULL,
            fb_item_id TEXT NOT NULL,
            listing_url TEXT NOT NULL,
            action TEXT NOT NULL CHECK(action IN ('delete', 'mark_sold')),
            reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'completed', 'dismissed')),
            created_at REAL NOT NULL,
            resolved_at REAL
        );
        """
    )

    conn.execute("INSERT OR IGNORE INTO app_settings (id, updated_at) VALUES (1, ?)", (time.time(),))
    settings_cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(app_settings)").fetchall()}
    if "etsy_shipping_profile_id" not in settings_cols:
        conn.execute("ALTER TABLE app_settings ADD COLUMN etsy_shipping_profile_id TEXT NOT NULL DEFAULT '';")
    if "ebay_verification_token" not in settings_cols:
        conn.execute("ALTER TABLE app_settings ADD COLUMN ebay_verification_token TEXT NOT NULL DEFAULT '';")
    if "folders_initialized" not in settings_cols:
        conn.execute("ALTER TABLE app_settings ADD COLUMN folders_initialized INTEGER NOT NULL DEFAULT 0;")
    tok_row = conn.execute("SELECT ebay_verification_token FROM app_settings WHERE id = 1").fetchone()
    if not tok_row or not str(tok_row["ebay_verification_token"] or "").strip():
        env_tok = os.environ.get("EBAY_VERIFICATION_TOKEN", "").strip()
        initial_tok = (
            env_tok
            if re.fullmatch(r"[A-Za-z0-9_-]{32,80}", env_tok)
            else secrets.token_urlsafe(36)
        )
        conn.execute("UPDATE app_settings SET ebay_verification_token = ? WHERE id = 1", (initial_tok,))

    # Migrate legacy items columns & tag pre-existing built-in demo seed items
    item_cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(items)").fetchall()}
    if "is_demo" not in item_cols:
        conn.execute("ALTER TABLE items ADD COLUMN is_demo INTEGER NOT NULL DEFAULT 0;")
    if "image_urls_json" not in item_cols:
        conn.execute("ALTER TABLE items ADD COLUMN image_urls_json TEXT NOT NULL DEFAULT '[]';")
    if "folder_id" not in item_cols:
        conn.execute("ALTER TABLE items ADD COLUMN folder_id TEXT;")
    for demo_id in ("item-fender-strat-62", "item-strymon-bigsky", "item-princeton-reverb", "item-prophet-rev2"):
        row = conn.execute("SELECT title, is_demo FROM items WHERE id = ?", (demo_id,)).fetchone()
        if row:
            cur_title = str(row["title"] or "")
            new_title = cur_title if "[TEST/DEMO]" in cur_title else f"[TEST/DEMO] {cur_title}"
            if not row["is_demo"] or new_title != cur_title:
                conn.execute(
                    "UPDATE items SET is_demo = 1, title = ? WHERE id = ?",
                    (new_title, demo_id),
                )

    # Migrate legacy marketplace_credentials columns
    cred_cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(marketplace_credentials)").fetchall()}
    if "token_expires_at" not in cred_cols:
        conn.execute("ALTER TABLE marketplace_credentials ADD COLUMN token_expires_at REAL;")

    # Migrate legacy item_marketplace_listings table columns
    lst_cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(item_marketplace_listings)").fetchall()}
    for col_name, col_def in (
        ("listing_url", "TEXT NOT NULL DEFAULT ''"),
        ("watchers_count", "INTEGER NOT NULL DEFAULT 0"),
        ("views_count", "INTEGER NOT NULL DEFAULT 0"),
        ("ebay_eligible_buyers", "INTEGER NOT NULL DEFAULT 0"),
        ("auto_offer_pct", "REAL NOT NULL DEFAULT 0.0"),
        ("last_price_changed_at", "REAL"),
        ("matched_category_id", "TEXT NOT NULL DEFAULT ''"),
        ("matched_category_name", "TEXT NOT NULL DEFAULT ''"),
        ("matched_category_confidence", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if col_name not in lst_cols:
            conn.execute(f"ALTER TABLE item_marketplace_listings ADD COLUMN {col_name} {col_def};")

    # Migrate legacy eBay rows saved as 'active' with unpublished SKU IDs or /sh/lst/ Seller Hub URLs to 'draft'
    ebay_legacy_rows = conn.execute(
        """
        SELECT id, external_listing_id, listing_url
        FROM item_marketplace_listings
        WHERE marketplace_id = 'ebay' AND status = 'active'
        """
    ).fetchall()
    for erow in ebay_legacy_rows:
        e_ext = str(erow["external_listing_id"] or "").strip()
        e_url = str(erow["listing_url"] or "").strip()
        # Skip synthetic local placeholders (EBA-/EBY-<10-hex> or *-PENDING)
        if not e_ext or e_ext.upper().endswith("-PENDING") or re.fullmatch(r"(?:EBA|EBY)-[0-9A-F]{10}", e_ext.upper()):
            continue
        if not re.fullmatch(r"\d{8,20}", e_ext) or "/sh/lst/" in e_url.lower():
            conn.execute(
                "UPDATE item_marketplace_listings SET status = 'draft', listing_url = '' WHERE id = ?",
                (erow["id"],),
            )

    # Migrate legacy orders table (where item_id was NOT NULL without ON DELETE SET NULL)
    ord_cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(orders)").fetchall()}
    if "item_title_snapshot" not in ord_cols:
        conn.execute("PRAGMA foreign_keys=OFF;")
        conn.executescript(
            """
            ALTER TABLE orders RENAME TO orders_legacy;
            CREATE TABLE orders (
                id TEXT PRIMARY KEY,
                order_number TEXT NOT NULL UNIQUE,
                item_id TEXT REFERENCES items(id) ON DELETE SET NULL,
                item_title_snapshot TEXT NOT NULL DEFAULT '',
                item_sku_snapshot TEXT NOT NULL DEFAULT '',
                item_snapshot_json TEXT NOT NULL DEFAULT '{}',
                marketplace_id TEXT NOT NULL REFERENCES marketplaces(id),
                buyer_name TEXT NOT NULL,
                buyer_email TEXT NOT NULL,
                ship_street TEXT NOT NULL,
                ship_city TEXT NOT NULL,
                ship_state TEXT NOT NULL,
                ship_zip TEXT NOT NULL,
                sale_price REAL NOT NULL,
                buyer_shipping_paid REAL NOT NULL,
                estimated_tax REAL NOT NULL DEFAULT 0.0,
                marketplace_fee_total REAL NOT NULL,
                marketplace_fee_breakdown_json TEXT NOT NULL,
                shipping_carrier TEXT NOT NULL,
                shipping_service TEXT NOT NULL,
                shipping_provider TEXT NOT NULL,
                shipping_cost REAL NOT NULL,
                shipping_savings_vs_default REAL NOT NULL DEFAULT 0.0,
                tracking_number TEXT NOT NULL,
                net_payout REAL NOT NULL,
                label_pdf_path TEXT NOT NULL,
                insert_pdf_path TEXT NOT NULL,
                receipt_pdf_path TEXT NOT NULL,
                email_eml_path TEXT NOT NULL,
                email_sent INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );
            INSERT INTO orders (
                id, order_number, item_id, item_title_snapshot, item_sku_snapshot, item_snapshot_json,
                marketplace_id, buyer_name, buyer_email, ship_street, ship_city, ship_state, ship_zip,
                sale_price, buyer_shipping_paid, estimated_tax, marketplace_fee_total, marketplace_fee_breakdown_json,
                shipping_carrier, shipping_service, shipping_provider, shipping_cost, shipping_savings_vs_default,
                tracking_number, net_payout, label_pdf_path, insert_pdf_path, receipt_pdf_path, email_eml_path,
                email_sent, created_at
            )
            SELECT
                o.id, o.order_number, o.item_id,
                COALESCE(i.title, ''), COALESCE(i.sku, ''), '{}',
                o.marketplace_id, o.buyer_name, o.buyer_email, o.ship_street, o.ship_city, o.ship_state, o.ship_zip,
                o.sale_price, o.buyer_shipping_paid, o.estimated_tax, o.marketplace_fee_total, o.marketplace_fee_breakdown_json,
                o.shipping_carrier, o.shipping_service, o.shipping_provider, o.shipping_cost, o.shipping_savings_vs_default,
                o.tracking_number, o.net_payout, o.label_pdf_path, o.insert_pdf_path, o.receipt_pdf_path, o.email_eml_path,
                o.email_sent, o.created_at
            FROM orders_legacy o
            LEFT JOIN items i ON i.id = o.item_id;
            DROP TABLE orders_legacy;
            """
        )
        conn.execute("PRAGMA foreign_keys=ON;")

    from marketplaces import MARKETPLACE_CATALOG

    now = time.time()
    # Seed 3 Paxos acceptors for durable 2-of-3 quorum consensus
    for acc_id in ("acceptor-a", "acceptor-b", "acceptor-c"):
        conn.execute(
            "INSERT OR IGNORE INTO paxos_acceptors (acceptor_id) VALUES (?)",
            (acc_id,),
        )

    # Seed marketplaces (all start disabled so user sees fees & toggles ON explicitly)
    for mp in MARKETPLACE_CATALOG:
        conn.execute(
            """
            INSERT OR IGNORE INTO marketplaces (
                id, name, domain, is_primary, enabled, fee_disclosure_accepted,
                supports_shipping, supports_local_pickup,
                listing_fee_flat, commission_pct, payment_processing_pct,
                payment_processing_flat, per_order_fee, commission_cap,
                fee_on_shipping, fee_on_tax, payout_mode,
                cart_feasibility, cart_feasibility_note, config_json
            ) VALUES (?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mp["id"],
                mp["name"],
                mp["domain"],
                1 if mp["is_primary"] else 0,
                1 if mp["supports_shipping"] else 0,
                1 if mp["supports_local_pickup"] else 0,
                mp["listing_fee_flat"],
                mp["commission_pct"],
                mp["payment_processing_pct"],
                mp["payment_processing_flat"],
                mp["per_order_fee"],
                mp.get("commission_cap"),
                1 if mp["fee_on_shipping"] else 0,
                1 if mp["fee_on_tax"] else 0,
                mp.get("default_payout_mode", "cash"),
                mp["cart_feasibility"],
                mp["cart_feasibility_note"],
                json.dumps(mp.get("extra_config", {})),
            ),
        )
        if mp["id"] == "depop":
            conn.execute(
                "UPDATE marketplaces SET cart_feasibility_note = ? WHERE id = 'depop' AND cart_feasibility_note LIKE '%does not provide a public personal seller API%'",
                (mp["cart_feasibility_note"],),
            )
        if mp["id"] == "facebook":
            conn.execute(
                "UPDATE marketplaces SET name = ?, domain = ?, cart_feasibility_note = ? WHERE id = 'facebook' AND name = 'Facebook Marketplace'",
                (mp["name"], mp["domain"], mp["cart_feasibility_note"]),
            )

    # Seed sample musical gear if items table is empty
    count = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    if count == 0:
        sample_items = [
            {
                "id": "item-fender-strat-62",
                "sku": "GTR-FEND-1998-SB",
                "title": "[TEST/DEMO] 1998 Fender American Vintage '62 Stratocaster - 3-Color Sunburst",
                "description": (
                    "Clean 1998 Fender AVRI '62 Stratocaster in 3-Color Sunburst. "
                    "Alder body, slim C maple neck with rosewood slab fretboard, original 57/62 pickups. "
                    "Includes original brown G&G hardshell case and tremolo arm."
                ),
                "brand": "Fender",
                "model": "American Vintage '62 Stratocaster",
                "category": "Electric Guitars",
                "condition": "Very Good",
                "year": "1998",
                "finish_color": "3-Color Sunburst",
                "serial_number": "V114892",
                "weight_lbs": 19.5,
                "length_in": 45.0,
                "width_in": 17.5,
                "height_in": 6.0,
                "base_price": 1750.00,
                "total_quantity": 1,
                "is_demo": 1,
            },
            {
                "id": "item-strymon-bigsky",
                "sku": "PDL-STRY-BIGSKY-01",
                "title": "[TEST/DEMO] Strymon BigSky Multidimensional Reverberator Pedal w/ Box",
                "description": (
                    "Studio-grade 12-machine reverb workstation with MIDI, stereo I/O, and SHARC DSP. "
                    "Velcro neatly removed from baseplate. Includes original box and 9V power supply."
                ),
                "brand": "Strymon",
                "model": "BigSky",
                "category": "Effects Pedals",
                "condition": "Excellent",
                "year": "2022",
                "finish_color": "Blue",
                "serial_number": "S22-88410",
                "weight_lbs": 2.8,
                "length_in": 10.0,
                "width_in": 7.5,
                "height_in": 4.0,
                "base_price": 365.00,
                "total_quantity": 2,
                "is_demo": 1,
            },
            {
                "id": "item-princeton-reverb",
                "sku": "AMP-FEND-65PRRI",
                "title": "[TEST/DEMO] Fender '65 Princeton Reverb Reissue 15W 1x10 Tube Combo Amp",
                "description": (
                    "Classic blackface 15W all-tube combo with Jensen C10R speaker, tube-driven spring reverb "
                    "and vibrato. Freshly biased JJ 6V6GT power tubes. Two-button footswitch included."
                ),
                "brand": "Fender",
                "model": "'65 Princeton Reverb Reissue",
                "category": "Amplifiers",
                "condition": "Mint",
                "year": "2023",
                "finish_color": "Black Tolex",
                "serial_number": "B-792044",
                "weight_lbs": 38.0,
                "length_in": 23.5,
                "width_in": 20.0,
                "height_in": 13.5,
                "base_price": 975.00,
                "total_quantity": 1,
                "is_demo": 1,
            },
            {
                "id": "item-prophet-rev2",
                "sku": "SYN-SEQ-REV2-8V",
                "title": "[TEST/DEMO] Sequential Prophet Rev2 8-Voice Polyphonic Analog Synthesizer",
                "description": (
                    "8-voice analog polysynth with 61 semi-weighted keys, Curtis filters, and dual-layer split/stack. "
                    "Home studio use only in smoke-free room."
                ),
                "brand": "Sequential",
                "model": "Prophet Rev2 8-Voice",
                "category": "Synths & Keyboards",
                "condition": "Excellent",
                "year": "2021",
                "finish_color": "Black / Walnut",
                "serial_number": "REV2-04192",
                "weight_lbs": 27.0,
                "length_in": 40.0,
                "width_in": 17.0,
                "height_in": 7.5,
                "base_price": 1495.00,
                "total_quantity": 1,
                "is_demo": 1,
            },
        ]

        for item in sample_items:
            conn.execute(
                """
                INSERT INTO items (
                    id, sku, title, description, brand, model, category, condition,
                    year, finish_color, serial_number, weight_lbs, length_in, width_in, height_in,
                    base_price, total_quantity, reserved_quantity, sold_quantity,
                    attribute_revision, is_demo, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 1, ?, ?, ?)
                """,
                (
                    item["id"],
                    item["sku"],
                    item["title"],
                    item["description"],
                    item["brand"],
                    item["model"],
                    item["category"],
                    item["condition"],
                    item["year"],
                    item["finish_color"],
                    item["serial_number"],
                    item["weight_lbs"],
                    item["length_in"],
                    item["width_in"],
                    item["height_in"],
                    item["base_price"],
                    item["total_quantity"],
                    int(item.get("is_demo", 1)),
                    now,
                    now,
                ),
            )

        conn.execute(
            """
            INSERT INTO sync_events (event_type, summary, details_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                "system_init",
                "Initialized ToneVault Gear Crosslister with 3-Acceptor Paxos Inventory Quorum & 9 Marketplaces",
                json.dumps({"acceptors": 3, "quorum": 2}),
                now,
            ),
        )

    # One-time starter folder initialization: place pre-existing musical gear into "Musical Gear"
    f_init_row = conn.execute("SELECT folders_initialized FROM app_settings WHERE id = 1").fetchone()
    if not f_init_row or not int(f_init_row["folders_initialized"] or 0):
        conn.execute(
            """
            INSERT OR IGNORE INTO inventory_folders (id, name, icon, color, sort_order, created_at)
            VALUES ('folder-musical-gear', 'Musical Gear', 'music_note', '#0f766e', 0, ?)
            """,
            (now,),
        )
        conn.execute(
            "UPDATE items SET folder_id = 'folder-musical-gear' WHERE folder_id IS NULL OR folder_id = ''"
        )
        conn.execute("UPDATE app_settings SET folders_initialized = 1 WHERE id = 1")


def log_sync_event(
    event_type: str,
    summary: str,
    item_id: Optional[str] = None,
    marketplace_id: Optional[str] = None,
    fencing_token: Optional[int] = None,
    details: Optional[Dict[str, Any]] = None,
    db_path: Optional[Path] = None,
) -> None:
    """Record an auditable sync, consensus, or polling event."""
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO sync_events (event_type, item_id, marketplace_id, fencing_token, summary, details_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_type,
            item_id,
            marketplace_id,
            fencing_token,
            summary,
            json.dumps(details or {}),
            time.time(),
        ),
    )


VALID_RETURN_DEADLINES = (7, 14, 21, 30, 45, 60, 90)


def get_app_settings(db_path: Optional[Path] = None) -> Dict[str, Any]:
    """Return global store, shipping origin, default rates, and return policy settings."""
    conn = get_connection(db_path)
    row = conn.execute("SELECT * FROM app_settings WHERE id = 1").fetchone()
    if not row:
        conn.execute("INSERT OR IGNORE INTO app_settings (id, updated_at) VALUES (1, ?)", (time.time(),))
        row = conn.execute("SELECT * FROM app_settings WHERE id = 1").fetchone()
    d = dict(row)
    d.pop("id", None)
    d["accepts_returns"] = bool(d.get("accepts_returns"))
    d["accepts_exchanges"] = bool(d.get("accepts_exchanges"))
    d["default_shipping_primary_cost"] = round(float(d.get("default_shipping_primary_cost") or 0.0), 2)
    d["default_shipping_secondary_cost"] = round(float(d.get("default_shipping_secondary_cost") or 0.0), 2)
    d["min_processing_days"] = int(d.get("min_processing_days") or 1)
    d["max_processing_days"] = int(d.get("max_processing_days") or 3)
    d["min_delivery_days"] = int(d.get("min_delivery_days") or 3)
    d["max_delivery_days"] = int(d.get("max_delivery_days") or 7)
    d["return_deadline_days"] = int(d.get("return_deadline_days") or 14)
    d["etsy_shipping_profile_id"] = str(d.get("etsy_shipping_profile_id") or "").strip()
    env_ebay_tok = os.environ.get("EBAY_VERIFICATION_TOKEN", "").strip()
    stored_ebay_tok = str(d.get("ebay_verification_token") or "").strip()
    if not stored_ebay_tok:
        stored_ebay_tok = (
            env_ebay_tok
            if re.fullmatch(r"[A-Za-z0-9_-]{32,80}", env_ebay_tok)
            else secrets.token_urlsafe(36)
        )
        conn.execute("UPDATE app_settings SET ebay_verification_token = ? WHERE id = 1", (stored_ebay_tok,))
    d["ebay_verification_token"] = (
        env_ebay_tok if re.fullmatch(r"[A-Za-z0-9_-]{32,80}", env_ebay_tok) else stored_ebay_tok
    )
    return d


def update_app_settings(
    updates: Dict[str, Any],
    apply_to_existing_items: bool = False,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Validate and save global shipping/policy settings; optionally update origin ZIP & seller fields on all existing items."""
    cur = get_app_settings(db_path=db_path)

    raw_zip = str(updates.get("origin_zip", cur["origin_zip"])).strip()
    clean_zip = "".join(ch for ch in raw_zip if ch.isdigit())[:5]
    if len(clean_zip) != 5:
        raise ValueError("Origin ZIP must be a valid 5-digit US postal code (e.g. 11218).")

    origin_country = str(updates.get("origin_country_iso", cur["origin_country_iso"]) or "US").strip().upper()[:2] or "US"
    seller_name = str(updates.get("seller_name", cur["seller_name"]) or "").strip() or "ToneVault Used Gear"
    seller_email = str(updates.get("seller_email", cur["seller_email"]) or "").strip() or "orders@tonevaultgear.local"
    profile_title = (
        str(updates.get("default_shipping_profile_title", cur["default_shipping_profile_title"]) or "").strip()
        or "ToneVault Standard US Shipping"
    )[:100]

    primary_cost = round(float(updates.get("default_shipping_primary_cost", cur["default_shipping_primary_cost"])), 2)
    secondary_cost = round(float(updates.get("default_shipping_secondary_cost", cur["default_shipping_secondary_cost"])), 2)
    if primary_cost < 0 or secondary_cost < 0:
        raise ValueError("Shipping costs must be >= $0.00.")

    min_proc = int(updates.get("min_processing_days", cur["min_processing_days"]))
    max_proc = int(updates.get("max_processing_days", cur["max_processing_days"]))
    if not (1 <= min_proc <= max_proc <= 10):
        raise ValueError("Processing time must be between 1 and 10 business days (min <= max).")

    min_del = int(updates.get("min_delivery_days", cur["min_delivery_days"]))
    max_del = int(updates.get("max_delivery_days", cur["max_delivery_days"]))
    if not (1 <= min_del <= max_del <= 45):
        raise ValueError("Delivery estimate must be between 1 and 45 business days (min <= max).")

    accepts_returns = bool(updates.get("accepts_returns", cur["accepts_returns"]))
    accepts_exchanges = bool(updates.get("accepts_exchanges", cur["accepts_exchanges"]))
    return_deadline = int(updates.get("return_deadline_days", cur["return_deadline_days"]))
    if (accepts_returns or accepts_exchanges) and return_deadline not in VALID_RETURN_DEADLINES:
        raise ValueError(f"Return deadline must be one of {VALID_RETURN_DEADLINES} days (Etsy policy requirement).")

    raw_etsy_sp = str(updates.get("etsy_shipping_profile_id", cur.get("etsy_shipping_profile_id", "")) or "").strip()
    if raw_etsy_sp and not raw_etsy_sp.isdigit():
        raise ValueError("Etsy Shipping Profile ID must be numeric (or blank for Auto).")

    raw_ebay_tok = str(updates.get("ebay_verification_token", cur.get("ebay_verification_token", "")) or "").strip()
    if raw_ebay_tok and not re.fullmatch(r"[A-Za-z0-9_-]{32,80}", raw_ebay_tok):
        raise ValueError(
            "eBay Verification Token must be 32–80 characters using only letters, digits, underscores (_), and hyphens (-)."
        )
    final_ebay_tok = raw_ebay_tok or cur.get("ebay_verification_token") or secrets.token_urlsafe(36)

    now = time.time()
    conn = get_connection(db_path)
    conn.execute(
        """
        UPDATE app_settings
        SET origin_zip = ?, origin_country_iso = ?, seller_name = ?, seller_email = ?,
            default_shipping_profile_title = ?, default_shipping_primary_cost = ?,
            default_shipping_secondary_cost = ?, min_processing_days = ?, max_processing_days = ?,
            min_delivery_days = ?, max_delivery_days = ?, accepts_returns = ?,
            accepts_exchanges = ?, return_deadline_days = ?, etsy_shipping_profile_id = ?,
            ebay_verification_token = ?, updated_at = ?
        WHERE id = 1
        """,
        (
            clean_zip,
            origin_country,
            seller_name,
            seller_email,
            profile_title,
            primary_cost,
            secondary_cost,
            min_proc,
            max_proc,
            min_del,
            max_del,
            1 if accepts_returns else 0,
            1 if accepts_exchanges else 0,
            return_deadline,
            raw_etsy_sp,
            final_ebay_tok,
            now,
        ),
    )

    updated_items = 0
    if apply_to_existing_items:
        cur_res = conn.execute(
            "UPDATE items SET origin_zip = ?, seller_name = ?, seller_email = ?, updated_at = ?",
            (clean_zip, seller_name, seller_email, now),
        )
        updated_items = cur_res.rowcount

    log_sync_event(
        "settings_updated",
        f"Updated store settings: origin ZIP {clean_zip}, shipping ${primary_cost:.2f}/${secondary_cost:.2f}, "
        f"processing {min_proc}-{max_proc}d, delivery {min_del}-{max_del}d, returns={'yes' if accepts_returns else 'no'} ({return_deadline}d)"
        + (f"; updated {updated_items} existing item(s)." if apply_to_existing_items else "."),
        details={"origin_zip": clean_zip, "updated_items": updated_items},
        db_path=db_path,
    )
    saved = get_app_settings(db_path=db_path)
    saved["updated_existing_items"] = updated_items
    return saved


def row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return dict(row) if row is not None else {}
