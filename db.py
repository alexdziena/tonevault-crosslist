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
from typing import Any, Dict, List, Optional

from auth import DEFAULT_USER_ID, get_active_user_id, user_scope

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

        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            display_name TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('admin', 'user')),
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL,
            last_login_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS invited_emails (
            email TEXT PRIMARY KEY COLLATE NOCASE,
            role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('admin', 'user')),
            invited_by TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS user_api_tokens (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT 'Chrome Extension',
            token_prefix TEXT NOT NULL DEFAULT '',
            token_hash TEXT NOT NULL UNIQUE,
            created_at REAL NOT NULL,
            last_used_at REAL
        );

        CREATE TABLE IF NOT EXISTS oauth_states (
            state_token TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            marketplace_id TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            expires_at REAL NOT NULL,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS user_dictionary_words (
            user_id TEXT NOT NULL,
            word TEXT NOT NULL COLLATE NOCASE,
            created_at REAL NOT NULL,
            PRIMARY KEY (user_id, word)
        );

        CREATE TABLE IF NOT EXISTS user_marketplaces (
            user_id TEXT NOT NULL,
            marketplace_id TEXT NOT NULL REFERENCES marketplaces(id) ON DELETE CASCADE,
            enabled INTEGER NOT NULL DEFAULT 0,
            fee_disclosure_accepted INTEGER NOT NULL DEFAULT 0,
            payout_mode TEXT NOT NULL DEFAULT 'cash',
            last_polled_at REAL,
            PRIMARY KEY (user_id, marketplace_id)
        );

        CREATE TABLE IF NOT EXISTS inventory_folders (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'default-owner',
            name TEXT NOT NULL COLLATE NOCASE,
            icon TEXT NOT NULL DEFAULT 'folder',
            color TEXT NOT NULL DEFAULT '#0f766e',
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            UNIQUE(user_id, name COLLATE NOCASE)
        );

        CREATE TABLE IF NOT EXISTS items (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'default-owner',
            sku TEXT NOT NULL,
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
            boxed_weight_lbs REAL,
            boxed_length_in REAL,
            boxed_width_in REAL,
            boxed_height_in REAL,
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
            updated_at REAL NOT NULL,
            UNIQUE(user_id, sku)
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
            user_id TEXT NOT NULL DEFAULT 'default-owner',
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
            user_id TEXT NOT NULL DEFAULT 'default-owner',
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
            user_id TEXT NOT NULL DEFAULT 'default-owner',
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
            user_id TEXT NOT NULL DEFAULT 'default-owner',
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
            tracking_is_real INTEGER NOT NULL DEFAULT 0,
            external_order_id TEXT NOT NULL DEFAULT '',
            external_order_url TEXT NOT NULL DEFAULT '',
            fulfillment_status TEXT NOT NULL DEFAULT 'unshipped',
            shipped_at REAL,
            net_payout REAL NOT NULL,
            label_pdf_path TEXT NOT NULL,
            insert_pdf_path TEXT NOT NULL,
            receipt_pdf_path TEXT NOT NULL,
            email_eml_path TEXT NOT NULL,
            email_sent INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS marketplace_credentials (
            user_id TEXT NOT NULL DEFAULT 'default-owner',
            marketplace_id TEXT NOT NULL REFERENCES marketplaces(id) ON DELETE CASCADE,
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
            raw_profile_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY (user_id, marketplace_id)
        );

        CREATE TABLE IF NOT EXISTS external_orders_processed (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'default-owner',
            marketplace_id TEXT NOT NULL REFERENCES marketplaces(id) ON DELETE CASCADE,
            external_order_id TEXT NOT NULL,
            order_state TEXT NOT NULL,
            item_id TEXT REFERENCES items(id) ON DELETE SET NULL,
            reservation_id TEXT,
            local_order_id TEXT,
            raw_order_json TEXT NOT NULL DEFAULT '{}',
            processed_at REAL NOT NULL,
            UNIQUE(user_id, marketplace_id, external_order_id)
        );

        CREATE TABLE IF NOT EXISTS offer_campaigns (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'default-owner',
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
            user_id TEXT PRIMARY KEY DEFAULT 'default-owner',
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
            qa_debug_mode INTEGER NOT NULL DEFAULT 0,
            easypost_api_key TEXT NOT NULL DEFAULT '',
            updated_at REAL NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS fb_pending_actions (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'default-owner',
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

        CREATE TABLE IF NOT EXISTS community_groups (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'default-owner',
            platform TEXT NOT NULL CHECK(platform IN ('reddit', 'facebook_group')),
            scope_type TEXT NOT NULL DEFAULT 'category' CHECK(scope_type IN ('category', 'item')),
            category TEXT NOT NULL DEFAULT '',
            item_id TEXT REFERENCES items(id) ON DELETE CASCADE,
            item_id_key TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL,
            handle_or_url TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            member_count INTEGER NOT NULL DEFAULT 0,
            posting_rules TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'auto_discovered' CHECK(source IN ('auto_discovered', 'curated', 'custom')),
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL,
            UNIQUE(user_id, platform, scope_type, category, item_id_key, handle_or_url)
        );

        CREATE TABLE IF NOT EXISTS community_discovery_jobs (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'default-owner',
            category TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued', 'running', 'completed', 'error')),
            reddit_found INTEGER NOT NULL DEFAULT 0,
            facebook_found INTEGER NOT NULL DEFAULT 0,
            message TEXT NOT NULL DEFAULT '',
            started_at REAL NOT NULL,
            completed_at REAL
        );

        CREATE TABLE IF NOT EXISTS community_posts (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'default-owner',
            item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
            group_id TEXT NOT NULL REFERENCES community_groups(id) ON DELETE CASCADE,
            platform TEXT NOT NULL CHECK(platform IN ('reddit', 'facebook_group')),
            external_post_id TEXT NOT NULL DEFAULT '',
            external_post_url TEXT NOT NULL DEFAULT '',
            post_title TEXT NOT NULL,
            post_body TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft', 'posted', 'sold', 'removed')),
            posted_at REAL,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS community_messages (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'default-owner',
            platform TEXT NOT NULL CHECK(platform IN ('reddit', 'facebook_group')),
            source_type TEXT NOT NULL DEFAULT 'dm' CHECK(source_type IN ('dm', 'group_comment', 'post_reply')),
            external_message_id TEXT NOT NULL,
            group_id TEXT REFERENCES community_groups(id) ON DELETE SET NULL,
            post_id TEXT REFERENCES community_posts(id) ON DELETE SET NULL,
            item_id TEXT REFERENCES items(id) ON DELETE SET NULL,
            sender_handle TEXT NOT NULL,
            sender_name TEXT NOT NULL DEFAULT '',
            subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL,
            thread_url TEXT NOT NULL DEFAULT '',
            is_offer INTEGER NOT NULL DEFAULT 0,
            detected_offer_amount REAL,
            offer_currency TEXT NOT NULL DEFAULT 'USD',
            status TEXT NOT NULL DEFAULT 'unread' CHECK(status IN ('unread', 'read', 'accepted', 'declined', 'converted')),
            reservation_id TEXT,
            accepted_price REAL,
            payment_prep_json TEXT NOT NULL DEFAULT '{}',
            received_at REAL NOT NULL,
            created_at REAL NOT NULL,
            UNIQUE(user_id, platform, external_message_id)
        );
        """
    )

    # --- Non-destructive Legacy Single-User -> Multi-Tenant Migrations ---
    def _table_cols(tname: str) -> Dict[str, Any]:
        return {r["name"]: r for r in conn.execute(f"PRAGMA table_info({tname})").fetchall()}

    # 1. Migrate legacy app_settings (id=1 -> user_id PK)
    settings_cols = _table_cols("app_settings")
    if "user_id" not in settings_cols:
        if "etsy_shipping_profile_id" not in settings_cols:
            conn.execute("ALTER TABLE app_settings ADD COLUMN etsy_shipping_profile_id TEXT NOT NULL DEFAULT '';")
        if "ebay_verification_token" not in settings_cols:
            conn.execute("ALTER TABLE app_settings ADD COLUMN ebay_verification_token TEXT NOT NULL DEFAULT '';")
        if "folders_initialized" not in settings_cols:
            conn.execute("ALTER TABLE app_settings ADD COLUMN folders_initialized INTEGER NOT NULL DEFAULT 0;")
        conn.execute("PRAGMA legacy_alter_table=ON;")
        conn.execute("PRAGMA foreign_keys=OFF;")
        conn.executescript(
            """
            ALTER TABLE app_settings RENAME TO app_settings_legacy;
            CREATE TABLE app_settings (
                user_id TEXT PRIMARY KEY DEFAULT 'default-owner',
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
            INSERT OR REPLACE INTO app_settings (
                user_id, origin_zip, origin_country_iso, seller_name, seller_email,
                default_shipping_profile_title, default_shipping_primary_cost,
                default_shipping_secondary_cost, min_processing_days, max_processing_days,
                min_delivery_days, max_delivery_days, accepts_returns, accepts_exchanges,
                return_deadline_days, etsy_shipping_profile_id, ebay_verification_token,
                folders_initialized, updated_at
            )
            SELECT
                'default-owner', origin_zip, origin_country_iso, seller_name, seller_email,
                default_shipping_profile_title, default_shipping_primary_cost,
                default_shipping_secondary_cost, min_processing_days, max_processing_days,
                min_delivery_days, max_delivery_days, accepts_returns, accepts_exchanges,
                return_deadline_days, etsy_shipping_profile_id, ebay_verification_token,
                folders_initialized, updated_at
            FROM app_settings_legacy;
            DROP TABLE app_settings_legacy;
            """
        )
        conn.execute("PRAGMA legacy_alter_table=OFF;")
        conn.execute("PRAGMA foreign_keys=ON;")

    # 2. Migrate legacy inventory_folders (global UNIQUE(name) -> UNIQUE(user_id, name))
    folder_cols = _table_cols("inventory_folders")
    if "user_id" not in folder_cols:
        conn.execute("PRAGMA legacy_alter_table=ON;")
        conn.execute("PRAGMA foreign_keys=OFF;")
        conn.executescript(
            """
            ALTER TABLE inventory_folders RENAME TO inventory_folders_legacy;
            CREATE TABLE inventory_folders (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT 'default-owner',
                name TEXT NOT NULL COLLATE NOCASE,
                icon TEXT NOT NULL DEFAULT 'folder',
                color TEXT NOT NULL DEFAULT '#0f766e',
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                UNIQUE(user_id, name COLLATE NOCASE)
            );
            INSERT INTO inventory_folders (id, user_id, name, icon, color, sort_order, created_at)
            SELECT id, 'default-owner', name, icon, color, sort_order, created_at
            FROM inventory_folders_legacy;
            DROP TABLE inventory_folders_legacy;
            """
        )
        conn.execute("PRAGMA legacy_alter_table=OFF;")
        conn.execute("PRAGMA foreign_keys=ON;")

    # 3. Migrate legacy items (global UNIQUE(sku) -> UNIQUE(user_id, sku) + user_id/is_demo/image_urls_json/folder_id)
    item_cols = _table_cols("items")
    if "is_demo" not in item_cols:
        conn.execute("ALTER TABLE items ADD COLUMN is_demo INTEGER NOT NULL DEFAULT 0;")
    if "image_urls_json" not in item_cols:
        conn.execute("ALTER TABLE items ADD COLUMN image_urls_json TEXT NOT NULL DEFAULT '[]';")
    if "folder_id" not in item_cols:
        conn.execute("ALTER TABLE items ADD COLUMN folder_id TEXT;")
    if "user_id" not in item_cols:
        conn.execute("PRAGMA legacy_alter_table=ON;")
        conn.execute("PRAGMA foreign_keys=OFF;")
        conn.executescript(
            """
            ALTER TABLE items RENAME TO items_legacy;
            CREATE TABLE items (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT 'default-owner',
                sku TEXT NOT NULL,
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
                updated_at REAL NOT NULL,
                UNIQUE(user_id, sku)
            );
            INSERT INTO items (
                id, user_id, sku, title, description, brand, model, category, condition,
                year, finish_color, serial_number, weight_lbs, length_in, width_in, height_in,
                base_price, total_quantity, reserved_quantity, sold_quantity,
                attribute_revision, origin_zip, seller_name, seller_email, is_demo,
                image_urls_json, folder_id, created_at, updated_at
            )
            SELECT
                id, 'default-owner', sku, title, description, brand, model, category, condition,
                year, finish_color, serial_number, weight_lbs, length_in, width_in, height_in,
                base_price, total_quantity, reserved_quantity, sold_quantity,
                attribute_revision, origin_zip, seller_name, seller_email, is_demo,
                image_urls_json, folder_id, created_at, updated_at
            FROM items_legacy;
            DROP TABLE items_legacy;
            """
        )
        conn.execute("PRAGMA legacy_alter_table=OFF;")
        conn.execute("PRAGMA foreign_keys=ON;")
    item_cols = _table_cols("items")
    for bcol in ("boxed_weight_lbs", "boxed_length_in", "boxed_width_in", "boxed_height_in"):
        if bcol not in item_cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {bcol} REAL;")

    # 4. Migrate legacy marketplace_credentials (PK marketplace_id -> PK (user_id, marketplace_id))
    cred_cols = _table_cols("marketplace_credentials")
    if "token_expires_at" not in cred_cols:
        conn.execute("ALTER TABLE marketplace_credentials ADD COLUMN token_expires_at REAL;")
    if "user_id" not in cred_cols:
        conn.execute("PRAGMA legacy_alter_table=ON;")
        conn.execute("PRAGMA foreign_keys=OFF;")
        conn.executescript(
            """
            ALTER TABLE marketplace_credentials RENAME TO marketplace_credentials_legacy;
            CREATE TABLE marketplace_credentials (
                user_id TEXT NOT NULL DEFAULT 'default-owner',
                marketplace_id TEXT NOT NULL REFERENCES marketplaces(id) ON DELETE CASCADE,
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
                raw_profile_json TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (user_id, marketplace_id)
            );
            INSERT INTO marketplace_credentials (
                user_id, marketplace_id, auth_mode, access_token, refresh_token,
                api_key, api_secret, shop_or_user_id, account_label, use_sandbox,
                verified_at, token_expires_at, raw_profile_json
            )
            SELECT
                'default-owner', marketplace_id, auth_mode, access_token, refresh_token,
                api_key, api_secret, shop_or_user_id, account_label, use_sandbox,
                verified_at, token_expires_at, raw_profile_json
            FROM marketplace_credentials_legacy;
            DROP TABLE marketplace_credentials_legacy;
            """
        )
        conn.execute("PRAGMA legacy_alter_table=OFF;")
        conn.execute("PRAGMA foreign_keys=ON;")

    # 5. Migrate legacy external_orders_processed (UNIQUE(mp, ext) -> UNIQUE(user_id, mp, ext))
    ext_ord_cols = _table_cols("external_orders_processed")
    if "user_id" not in ext_ord_cols:
        conn.execute("PRAGMA legacy_alter_table=ON;")
        conn.execute("PRAGMA foreign_keys=OFF;")
        conn.executescript(
            """
            ALTER TABLE external_orders_processed RENAME TO external_orders_processed_legacy;
            CREATE TABLE external_orders_processed (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT 'default-owner',
                marketplace_id TEXT NOT NULL REFERENCES marketplaces(id) ON DELETE CASCADE,
                external_order_id TEXT NOT NULL,
                order_state TEXT NOT NULL,
                item_id TEXT REFERENCES items(id) ON DELETE SET NULL,
                reservation_id TEXT,
                local_order_id TEXT,
                raw_order_json TEXT NOT NULL DEFAULT '{}',
                processed_at REAL NOT NULL,
                UNIQUE(user_id, marketplace_id, external_order_id)
            );
            INSERT INTO external_orders_processed (
                id, user_id, marketplace_id, external_order_id, order_state,
                item_id, reservation_id, local_order_id, raw_order_json, processed_at
            )
            SELECT
                id, 'default-owner', marketplace_id, external_order_id, order_state,
                item_id, reservation_id, local_order_id, raw_order_json, processed_at
            FROM external_orders_processed_legacy;
            DROP TABLE external_orders_processed_legacy;
            """
        )
        conn.execute("PRAGMA legacy_alter_table=OFF;")
        conn.execute("PRAGMA foreign_keys=ON;")

    # 6. Add user_id column to remaining tenant tables
    for tname in ("cart_reservations", "paxos_log", "sync_events", "orders", "offer_campaigns", "fb_pending_actions"):
        if "user_id" not in _table_cols(tname):
            conn.execute(f"ALTER TABLE {tname} ADD COLUMN user_id TEXT NOT NULL DEFAULT 'default-owner';")

    # Tenant indexes for fast isolated lookups
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_items_user_id ON items(user_id);
        CREATE INDEX IF NOT EXISTS idx_folders_user_id ON inventory_folders(user_id);
        CREATE INDEX IF NOT EXISTS idx_orders_user_id ON orders(user_id);
        CREATE INDEX IF NOT EXISTS idx_sync_events_user_id ON sync_events(user_id);
        CREATE INDEX IF NOT EXISTS idx_cart_res_user_id ON cart_reservations(user_id);
        CREATE INDEX IF NOT EXISTS idx_paxos_log_user_id ON paxos_log(user_id);
        CREATE INDEX IF NOT EXISTS idx_offer_campaigns_user_id ON offer_campaigns(user_id);
        CREATE INDEX IF NOT EXISTS idx_fb_pending_user_id ON fb_pending_actions(user_id);
        CREATE INDEX IF NOT EXISTS idx_user_api_tokens_user_id ON user_api_tokens(user_id);
        """
    )

    # Ensure app_settings has latest columns on existing databases
    as_cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(app_settings)").fetchall()}
    if "qa_debug_mode" not in as_cols:
        conn.execute("ALTER TABLE app_settings ADD COLUMN qa_debug_mode INTEGER NOT NULL DEFAULT 0;")
    if "easypost_api_key" not in as_cols:
        conn.execute("ALTER TABLE app_settings ADD COLUMN easypost_api_key TEXT NOT NULL DEFAULT '';")

    # Ensure default-owner app_settings row & verification token exist
    conn.execute(
        "INSERT OR IGNORE INTO app_settings (user_id, updated_at) VALUES (?, ?)",
        (DEFAULT_USER_ID, time.time()),
    )
    tok_row = conn.execute(
        "SELECT ebay_verification_token FROM app_settings WHERE user_id = ?",
        (DEFAULT_USER_ID,),
    ).fetchone()
    if not tok_row or not str(tok_row["ebay_verification_token"] or "").strip():
        env_tok = os.environ.get("EBAY_VERIFICATION_TOKEN", "").strip()
        initial_tok = (
            env_tok
            if re.fullmatch(r"[A-Za-z0-9_-]{32,80}", env_tok)
            else secrets.token_urlsafe(36)
        )
        conn.execute(
            "UPDATE app_settings SET ebay_verification_token = ? WHERE user_id = ?",
            (initial_tok, DEFAULT_USER_ID),
        )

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

    # Self-healing repair: SQLite 3.26+ rewrites child FOREIGN KEY clauses to "*_legacy" when
    # a parent table is renamed without PRAGMA legacy_alter_table=ON. Repair any affected tables
    # non-destructively BEFORE running any UPDATE/DELETE queries on child tables so existing
    # migrated databases never hit "no such table: main.items_legacy".
    _legacy_fk_re = re.compile(
        r'\bREFERENCES\s+["`\[]?(items|inventory_folders|orders|app_settings|marketplace_credentials|external_orders_processed)_legacy["`\]]?',
        flags=re.IGNORECASE,
    )
    broken_fk_tables = [
        (str(r["name"]), str(r["sql"]))
        for r in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND sql IS NOT NULL AND sql LIKE '%_legacy%'"
        ).fetchall()
        if _legacy_fk_re.search(str(r["sql"]))
    ]
    if broken_fk_tables:
        conn.execute("PRAGMA legacy_alter_table=ON;")
        conn.execute("PRAGMA foreign_keys=OFF;")
        try:
            conn.execute("BEGIN IMMEDIATE;")
            for tbl_name, tbl_sql in broken_fk_tables:
                repaired_sql = _legacy_fk_re.sub(r"REFERENCES \1", tbl_sql)
                saved_indexes = [
                    str(idx["sql"])
                    for idx in conn.execute(
                        "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? AND sql IS NOT NULL",
                        (tbl_name,),
                    ).fetchall()
                ]
                col_names = [str(c["name"]) for c in conn.execute(f'PRAGMA table_info("{tbl_name}")').fetchall()]
                quoted_cols = ", ".join(f'"{c}"' for c in col_names)
                tmp_name = f"{tbl_name}__fk_repair_tmp"
                conn.execute(f'DROP TABLE IF EXISTS "{tmp_name}"')
                conn.execute(f'ALTER TABLE "{tbl_name}" RENAME TO "{tmp_name}"')
                conn.execute(repaired_sql)
                conn.execute(f'INSERT INTO "{tbl_name}" ({quoted_cols}) SELECT {quoted_cols} FROM "{tmp_name}"')
                conn.execute(f'DROP TABLE "{tmp_name}"')
                for idx_sql in saved_indexes:
                    conn.execute(idx_sql)
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.execute("PRAGMA legacy_alter_table=OFF;")
            conn.execute("PRAGMA foreign_keys=ON;")

    # Remove legacy local shadow-listing illusion: convert fabricated SHA-1 / *-PENDING rows
    # from status='active' to status='not_listed' with empty external_listing_id while preserving
    # real remote listings and any custom pricing rules.
    _synth_re = re.compile(r"^[A-Z]{3}-[0-9A-F]{10}$")
    shadow_rows = conn.execute(
        "SELECT id, external_listing_id, status FROM item_marketplace_listings WHERE status IN ('active', 'out_of_stock_held', 'channel_disabled')"
    ).fetchall()
    for srow in shadow_rows:
        sext = str(srow["external_listing_id"] or "").strip()
        sup = sext.upper()
        if not sext or sup.endswith("-PENDING") or _synth_re.fullmatch(sup):
            new_status = "not_listed" if srow["status"] in ("active", "out_of_stock_held") else srow["status"]
            conn.execute(
                "UPDATE item_marketplace_listings SET status = ?, external_listing_id = '', listing_url = '', synced_quantity = 0 WHERE id = ?",
                (new_status, srow["id"]),
            )

    # Clean up legacy fake Facebook Group search URL rows previously stored in community_groups
    conn.execute(
        "DELETE FROM community_groups WHERE platform = 'facebook_group' AND source != 'custom' AND handle_or_url LIKE '%facebook.com/groups/search/%'"
    )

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
        conn.execute("PRAGMA legacy_alter_table=ON;")
        conn.execute("PRAGMA foreign_keys=OFF;")
        conn.executescript(
            """
            ALTER TABLE orders RENAME TO orders_legacy;
            CREATE TABLE orders (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT 'default-owner',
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
                id, user_id, order_number, item_id, item_title_snapshot, item_sku_snapshot, item_snapshot_json,
                marketplace_id, buyer_name, buyer_email, ship_street, ship_city, ship_state, ship_zip,
                sale_price, buyer_shipping_paid, estimated_tax, marketplace_fee_total, marketplace_fee_breakdown_json,
                shipping_carrier, shipping_service, shipping_provider, shipping_cost, shipping_savings_vs_default,
                tracking_number, net_payout, label_pdf_path, insert_pdf_path, receipt_pdf_path, email_eml_path,
                email_sent, created_at
            )
            SELECT
                o.id, 'default-owner', o.order_number, o.item_id,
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
        conn.execute("PRAGMA legacy_alter_table=OFF;")
        conn.execute("PRAGMA foreign_keys=ON;")

    ord_cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(orders)").fetchall()}
    if "tracking_is_real" not in ord_cols:
        conn.execute("ALTER TABLE orders ADD COLUMN tracking_is_real INTEGER NOT NULL DEFAULT 0")
    if "external_order_id" not in ord_cols:
        conn.execute("ALTER TABLE orders ADD COLUMN external_order_id TEXT NOT NULL DEFAULT ''")
    if "external_order_url" not in ord_cols:
        conn.execute("ALTER TABLE orders ADD COLUMN external_order_url TEXT NOT NULL DEFAULT ''")
    if "fulfillment_status" not in ord_cols:
        conn.execute("ALTER TABLE orders ADD COLUMN fulfillment_status TEXT NOT NULL DEFAULT 'unshipped'")
    if "shipped_at" not in ord_cols:
        conn.execute("ALTER TABLE orders ADD COLUMN shipped_at REAL")

    # Non-destructive backfill for previously synced live marketplace orders
    ext_linked = conn.execute(
        """
        SELECT e.marketplace_id, e.external_order_id, e.local_order_id, e.raw_order_json,
               o.external_order_id AS ord_ext_id, o.external_order_url AS ord_ext_url,
               o.tracking_is_real, o.fulfillment_status, o.shipped_at, o.created_at
        FROM external_orders_processed e
        JOIN orders o ON o.id = e.local_order_id
        WHERE e.local_order_id IS NOT NULL
          AND (
              COALESCE(o.external_order_id, '') = ''
              OR COALESCE(o.external_order_url, '') = ''
              OR COALESCE(o.tracking_is_real, 0) = 0
              OR COALESCE(o.fulfillment_status, 'unshipped') != 'shipped'
          )
        """
    ).fetchall()
    for er in ext_linked:
        mp_id = str(er["marketplace_id"] or "").lower()
        raw_ext_id = str(er["external_order_id"] or "").strip()
        try:
            raw_obj = json.loads(er["raw_order_json"] or "{}")
        except Exception:
            raw_obj = {}
        clean_ext_id = raw_ext_id
        ext_url = ""
        real_trk = ""
        real_carrier = ""
        remote_shipped = False
        if mp_id == "reverb":
            links = raw_obj.get("_links") or {}
            cand_url = str(
                (links.get("purchase_shipping_label") or {}).get("href")
                or (links.get("web") or {}).get("href")
                or ""
            ).strip()
            ext_url = cand_url if cand_url.startswith(("http://", "https://")) else (
                f"https://reverb.com/my/selling/orders/{clean_ext_id}" if clean_ext_id else ""
            )
            real_trk = str(raw_obj.get("shipping_code") or "").strip()
            real_carrier = str(raw_obj.get("shipping_provider") or "").strip()
            rev_st = str(raw_obj.get("status") or "").lower().strip()
            remote_shipped = rev_st in ("shipped", "picked_up", "received") or bool(raw_obj.get("shipped_at"))
        elif mp_id == "ebay":
            base_oid = str(raw_obj.get("orderId") or raw_obj.get("OrderID") or "").strip()
            if not base_oid and clean_ext_id:
                base_oid = clean_ext_id
            clean_ext_id = base_oid
            ext_url = f"https://www.ebay.com/sh/ord/details?orderid={base_oid}" if base_oid else "https://www.ebay.com/sh/ord/?filter=status:AWAITING_SHIPMENT"
            real_trk = str(raw_obj.get("tracking_number") or "").strip()
            real_carrier = str(raw_obj.get("shipping_carrier") or "").strip()
            remote_shipped = (
                str(raw_obj.get("orderFulfillmentStatus") or "").upper() == "FULFILLED"
                or bool(raw_obj.get("ShippedTime"))
                or bool(real_trk)
            )
        elif mp_id == "etsy":
            receipt_id = str(raw_obj.get("receipt_id") or clean_ext_id.split("-", 1)[0]).strip()
            clean_ext_id = receipt_id
            ext_url = f"https://www.etsy.com/your/orders/sold?order_id={receipt_id}" if receipt_id else "https://www.etsy.com/your/orders/sold"
            for sh in raw_obj.get("shipments") or []:
                if sh.get("tracking_code"):
                    real_trk = str(sh["tracking_code"]).strip()
                    real_carrier = str(sh.get("carrier_name") or "").strip()
                    break
            remote_shipped = bool(raw_obj.get("is_shipped")) or bool(real_trk)
        elif mp_id == "depop":
            ext_url = "https://www.depop.com/sellinghub/sold-items/"
            real_trk = str(raw_obj.get("tracking_number") or "").strip()
            real_carrier = str(raw_obj.get("shipping_provider") or "").strip()
            remote_shipped = str(raw_obj.get("status") or "").upper() in ("SHIPPED", "DELIVERED")

        updates: List[str] = []
        params: List[Any] = []
        if clean_ext_id and not str(er["ord_ext_id"] or "").strip():
            updates.append("external_order_id = ?")
            params.append(clean_ext_id)
        if ext_url and not str(er["ord_ext_url"] or "").strip():
            updates.append("external_order_url = ?")
            params.append(ext_url)
        if real_trk and not int(er["tracking_is_real"] or 0):
            updates.append("tracking_number = ?")
            params.append(real_trk)
            updates.append("tracking_is_real = 1")
            if real_carrier:
                updates.append("shipping_carrier = ?")
                params.append(real_carrier)
        if remote_shipped and str(er["fulfillment_status"] or "unshipped") != "shipped":
            updates.append("fulfillment_status = 'shipped'")
            if not er["shipped_at"]:
                updates.append("shipped_at = ?")
                params.append(float(er["created_at"] or time.time()))
        if updates:
            params.append(er["local_order_id"])
            conn.execute(f"UPDATE orders SET {', '.join(updates)} WHERE id = ?", params)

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
        if mp["id"] in ("facebook", "facebook_personal", "bonanza", "stockx"):
            conn.execute(
                "UPDATE marketplaces SET name = ?, domain = ?, is_primary = ?, cart_feasibility_note = ?, config_json = ? WHERE id = ?",
                (
                    mp["name"],
                    mp["domain"],
                    1 if mp["is_primary"] else 0,
                    mp["cart_feasibility_note"],
                    json.dumps(mp.get("extra_config", {})),
                    mp["id"],
                ),
            )

    # Backfill per-user marketplace state for default-owner from existing global marketplaces table (non-destructive)
    conn.execute(
        """
        INSERT OR IGNORE INTO user_marketplaces (
            user_id, marketplace_id, enabled, fee_disclosure_accepted, payout_mode, last_polled_at
        )
        SELECT ?, id, enabled, fee_disclosure_accepted, payout_mode, last_polled_at
        FROM marketplaces
        """,
        (DEFAULT_USER_ID,),
    )

    # Seed sample musical gear if items table is completely empty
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
                    id, user_id, sku, title, description, brand, model, category, condition,
                    year, finish_color, serial_number, weight_lbs, length_in, width_in, height_in,
                    base_price, total_quantity, reserved_quantity, sold_quantity,
                    attribute_revision, is_demo, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 1, ?, ?, ?)
                """,
                (
                    item["id"],
                    DEFAULT_USER_ID,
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
            INSERT INTO sync_events (user_id, event_type, summary, details_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                DEFAULT_USER_ID,
                "system_init",
                "Initialized ToneVault Gear Crosslister with 3-Acceptor Paxos Inventory Quorum & 11 Marketplaces",
                json.dumps({"acceptors": 3, "quorum": 2}),
                now,
            ),
        )

    # One-time starter folder initialization for default-owner: place pre-existing musical gear into "Musical Gear"
    f_init_row = conn.execute(
        "SELECT folders_initialized FROM app_settings WHERE user_id = ?",
        (DEFAULT_USER_ID,),
    ).fetchone()
    if not f_init_row or not int(f_init_row["folders_initialized"] or 0):
        conn.execute(
            """
            INSERT OR IGNORE INTO inventory_folders (id, user_id, name, icon, color, sort_order, created_at)
            VALUES ('folder-musical-gear', ?, 'Musical Gear', 'music_note', '#0f766e', 0, ?)
            """,
            (DEFAULT_USER_ID, now),
        )
        conn.execute(
            "UPDATE items SET folder_id = 'folder-musical-gear' WHERE user_id = ? AND (folder_id IS NULL OR folder_id = '')",
            (DEFAULT_USER_ID,),
        )
        conn.execute(
            "UPDATE app_settings SET folders_initialized = 1 WHERE user_id = ?",
            (DEFAULT_USER_ID,),
        )


def provision_user_workspace(
    user_id: str,
    seller_name: str = "ToneVault Seller",
    seller_email: str = "orders@tonevaultgear.local",
    db_path: Optional[Path] = None,
) -> None:
    """Create initial isolated workspace settings, disabled marketplaces, and starter folder for a new user."""
    conn = get_connection(db_path)
    now = time.time()
    clean_uid = str(user_id or "").strip()
    if not clean_uid:
        raise ValueError("user_id is required to provision a workspace.")

    # 1. Per-user app_settings with unique eBay verification token
    conn.execute(
        """
        INSERT OR IGNORE INTO app_settings (
            user_id, seller_name, seller_email, ebay_verification_token, folders_initialized, updated_at
        ) VALUES (?, ?, ?, ?, 1, ?)
        """,
        (clean_uid, seller_name or "ToneVault Seller", seller_email or "orders@tonevaultgear.local", secrets.token_urlsafe(36), now),
    )

    # 2. Seed all catalog marketplaces as disabled for the new user
    conn.execute(
        """
        INSERT OR IGNORE INTO user_marketplaces (
            user_id, marketplace_id, enabled, fee_disclosure_accepted, payout_mode, last_polled_at
        )
        SELECT ?, id, 0, 0, payout_mode, NULL
        FROM marketplaces
        """,
        (clean_uid,),
    )

    # 3. Create starter "Musical Gear" folder if user has no folders yet
    existing_f = conn.execute(
        "SELECT COUNT(*) FROM inventory_folders WHERE user_id = ?",
        (clean_uid,),
    ).fetchone()[0]
    if existing_f == 0:
        folder_id = f"folder-{secrets.token_hex(5)}"
        conn.execute(
            """
            INSERT OR IGNORE INTO inventory_folders (id, user_id, name, icon, color, sort_order, created_at)
            VALUES (?, ?, 'Musical Gear', 'music_note', '#0f766e', 0, ?)
            """,
            (folder_id, clean_uid, now),
        )


def list_active_tenant_user_ids(db_path: Optional[Path] = None) -> List[str]:
    """Return all active user_ids that have workspaces/credentials for background sync jobs."""
    conn = get_connection(db_path)
    uids: List[str] = []
    seen = set()
    # Active registered users first
    for r in conn.execute("SELECT id FROM users WHERE is_active = 1 ORDER BY created_at ASC").fetchall():
        uid = str(r["id"])
        if uid not in seen:
            seen.add(uid)
            uids.append(uid)
    # Include default-owner if it still owns credentials, enabled marketplaces, or active items
    for tbl in ("marketplace_credentials", "items", "cart_reservations"):
        row = conn.execute(f"SELECT 1 FROM {tbl} WHERE user_id = ? LIMIT 1", (DEFAULT_USER_ID,)).fetchone()
        if row and DEFAULT_USER_ID not in seen:
            seen.add(DEFAULT_USER_ID)
            uids.append(DEFAULT_USER_ID)
            break
    if not uids:
        uids.append(DEFAULT_USER_ID)
    return uids


def log_sync_event(
    event_type: str,
    summary: str,
    item_id: Optional[str] = None,
    marketplace_id: Optional[str] = None,
    fencing_token: Optional[int] = None,
    details: Optional[Dict[str, Any]] = None,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> None:
    """Record an auditable sync, consensus, or polling event scoped to the active tenant."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO sync_events (user_id, event_type, item_id, marketplace_id, fencing_token, summary, details_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            uid,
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


def get_app_settings(db_path: Optional[Path] = None, user_id: Optional[str] = None) -> Dict[str, Any]:
    """Return per-user store, shipping origin, default rates, and return policy settings."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    row = conn.execute("SELECT * FROM app_settings WHERE user_id = ?", (uid,)).fetchone()
    if not row:
        conn.execute(
            "INSERT OR IGNORE INTO app_settings (user_id, ebay_verification_token, updated_at) VALUES (?, ?, ?)",
            (uid, secrets.token_urlsafe(36), time.time()),
        )
        row = conn.execute("SELECT * FROM app_settings WHERE user_id = ?", (uid,)).fetchone()
    d = dict(row)
    d.pop("id", None)
    d.pop("user_id", None)
    d["accepts_returns"] = bool(d.get("accepts_returns"))
    d["accepts_exchanges"] = bool(d.get("accepts_exchanges"))
    d["qa_debug_mode"] = bool(d.get("qa_debug_mode"))
    raw_ep = str(d.pop("easypost_api_key", "") or "").strip()
    d["easypost_configured"] = bool(raw_ep or os.environ.get("EASYPOST_API_KEY", "").strip())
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
        conn.execute(
            "UPDATE app_settings SET ebay_verification_token = ? WHERE user_id = ?",
            (stored_ebay_tok, uid),
        )
    d["ebay_verification_token"] = (
        env_ebay_tok if re.fullmatch(r"[A-Za-z0-9_-]{32,80}", env_ebay_tok) else stored_ebay_tok
    )
    return d


def get_decrypted_easypost_api_key(db_path: Optional[Path] = None, user_id: Optional[str] = None) -> str:
    """Return the active user's decrypted EasyPost API key (backend-only; never serialized to API responses)."""
    from auth import decrypt_secret

    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    row = conn.execute("SELECT easypost_api_key FROM app_settings WHERE user_id = ?", (uid,)).fetchone()
    raw = str(row["easypost_api_key"] or "").strip() if row else ""
    if raw:
        return decrypt_secret(raw).strip()
    return os.environ.get("EASYPOST_API_KEY", "").strip()


def update_app_settings(
    updates: Dict[str, Any],
    apply_to_existing_items: bool = False,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
    is_admin: bool = True,
) -> Dict[str, Any]:
    """Validate and save per-user shipping/policy settings; optionally update origin ZIP & seller fields on user's items."""
    from auth import encrypt_secret

    uid = get_active_user_id(user_id)
    cur = get_app_settings(db_path=db_path, user_id=uid)

    if "qa_debug_mode" in updates:
        requested_qa = bool(updates.get("qa_debug_mode"))
        if requested_qa != bool(cur.get("qa_debug_mode")) and not is_admin:
            raise PermissionError("Only Administrators can toggle QA / Testing / Debug Mode.")
        qa_debug_mode = requested_qa
    else:
        qa_debug_mode = bool(cur.get("qa_debug_mode"))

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

    conn = get_connection(db_path)
    existing_ep_row = conn.execute("SELECT easypost_api_key FROM app_settings WHERE user_id = ?", (uid,)).fetchone()
    final_easypost_enc = str(existing_ep_row["easypost_api_key"] or "") if existing_ep_row else ""
    if "easypost_api_key" in updates:
        ep_in = str(updates.get("easypost_api_key") or "").strip()
        if updates.get("clear_easypost_api_key"):
            final_easypost_enc = ""
        elif ep_in:
            final_easypost_enc = encrypt_secret(ep_in)
    elif updates.get("clear_easypost_api_key"):
        final_easypost_enc = ""

    now = time.time()
    conn.execute(
        """
        UPDATE app_settings
        SET origin_zip = ?, origin_country_iso = ?, seller_name = ?, seller_email = ?,
            default_shipping_profile_title = ?, default_shipping_primary_cost = ?,
            default_shipping_secondary_cost = ?, min_processing_days = ?, max_processing_days = ?,
            min_delivery_days = ?, max_delivery_days = ?, accepts_returns = ?,
            accepts_exchanges = ?, return_deadline_days = ?, etsy_shipping_profile_id = ?,
            ebay_verification_token = ?, qa_debug_mode = ?, easypost_api_key = ?, updated_at = ?
        WHERE user_id = ?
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
            1 if qa_debug_mode else 0,
            final_easypost_enc,
            now,
            uid,
        ),
    )

    updated_items = 0
    if apply_to_existing_items:
        cur_res = conn.execute(
            "UPDATE items SET origin_zip = ?, seller_name = ?, seller_email = ?, updated_at = ? WHERE user_id = ?",
            (clean_zip, seller_name, seller_email, now, uid),
        )
        updated_items = cur_res.rowcount

    log_sync_event(
        "settings_updated",
        f"Updated store settings: origin ZIP {clean_zip}, shipping ${primary_cost:.2f}/${secondary_cost:.2f}, "
        f"processing {min_proc}-{max_proc}d, delivery {min_del}-{max_del}d, returns={'yes' if accepts_returns else 'no'} ({return_deadline}d), "
        f"qa_debug_mode={'on' if qa_debug_mode else 'off'}"
        + (f"; updated {updated_items} existing item(s)." if apply_to_existing_items else "."),
        details={"origin_zip": clean_zip, "updated_items": updated_items, "qa_debug_mode": qa_debug_mode},
        db_path=db_path,
        user_id=uid,
    )
    saved = get_app_settings(db_path=db_path, user_id=uid)
    saved["updated_existing_items"] = updated_items
    return saved


def row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return dict(row) if row is not None else {}
