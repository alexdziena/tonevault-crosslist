"""Marketplace catalog, full fee & hidden-fee calculator, and channel adapters."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from auth import get_active_user_id
from db import get_connection, log_sync_event, row_to_dict


MARKETPLACE_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "reverb",
        "name": "Reverb",
        "domain": "reverb.com",
        "is_primary": True,
        "supports_shipping": True,
        "supports_local_pickup": True,
        "listing_fee_flat": 0.00,
        "commission_pct": 5.0,
        "payment_processing_pct": 3.19,
        "payment_processing_flat": 0.49,
        "per_order_fee": 0.00,
        "commission_cap": 500.00,
        "fee_on_shipping": True,
        "fee_on_tax": True,  # Payment processing applies to order total including tax
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Reverb webhooks support listings/update and order creation only. Public API does not expose "
            "other buyers' carts; use order-created hooks or simulated/storefront cart webhooks."
        ),
        "hidden_fees": [
            "5% selling fee applies to item price PLUS shipping charged to buyer (capped at $500).",
            "3.19% + $0.49 Reverb Payments processing fee applies to total INCLUDING buyer sales tax (~2.99% for Preferred Sellers).",
            "Optional Reverb Bump ad boost adds daily/sale percentage if enabled.",
            "Cross-border bank (+1.0%) and currency conversion (+2.5%) fees apply on international payouts.",
            "Security payout holds can occur on single orders over $2,500.",
        ],
        "extra_config": {"preferred_seller": False, "bump_pct": 0.0},
    },
    {
        "id": "sweetwater",
        "name": "Sweetwater Gear Exchange",
        "domain": "sweetwater.com",
        "is_primary": True,
        "supports_shipping": True,
        "supports_local_pickup": True,
        "listing_fee_flat": 0.00,
        "commission_pct": 5.0,
        "payment_processing_pct": 2.5,
        "payment_processing_flat": 0.00,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": True,
        "fee_on_tax": False,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Sweetwater Gear Exchange does not publish a public buyer-cart webhook. "
            "Sync relies on order/listing polling plus local/simulated cart holds."
        ),
        "hidden_fees": [
            "Cash payout (ACH/PayPal/Venmo) charges 7.5% combined (5.0% seller fee + 2.5% transaction fee) on item + shipping.",
            "Gift Card Loop: Choosing Sweetwater Gift Card payout waives 100% of fees (0% total commission).",
            "Niche modular synth / boutique gear liquidity may be lower than Reverb.",
        ],
        "extra_config": {"gift_card_payout_pct": 0.0},
    },
    {
        "id": "ebay",
        "name": "eBay",
        "domain": "ebay.com",
        "is_primary": True,
        "supports_shipping": True,
        "supports_local_pickup": True,
        "listing_fee_flat": 0.00,  # Free up to 250 listings/mo, $0.35 after
        "commission_pct": 6.7,     # 6.7% Guitars & Basses; 13.6% other musical gear
        "payment_processing_pct": 0.0,  # Bundled into eBay Managed Payments FVF
        "payment_processing_flat": 0.0,
        "per_order_fee": 0.40,     # $0.40 for orders > $10 ($0.30 <= $10)
        "commission_cap": None,
        "fee_on_shipping": True,
        "fee_on_tax": True,
        "default_payout_mode": "cash",
        "cart_feasibility": "checkout_hold_only",
        "cart_feasibility_note": (
            "eBay Notification API does not fire on anonymous cart additions. It supports checkout/unpaid "
            "order holds and exposes WatchCount (non-exclusive interest metric)."
        ),
        "hidden_fees": [
            "Category Trap: 6.7% FVF applies ONLY to Guitars & Basses (up to $7,500, 2.35% above). Amps, pedals, synths & drums pay 13.6%!",
            "Final Value Fee + $0.40 per-order fee are charged on TOTAL order amount INCLUDING buyer shipping AND buyer sales tax.",
            "First 250 listings/month are free; $0.35 insertion fee per listing thereafter.",
            "Promoted Listings Standard charges an extra ad % if buyer clicks a promoted ad within 30 days.",
        ],
        "extra_config": {"guitar_fvf_pct": 6.7, "other_gear_fvf_pct": 13.6, "tier_threshold": 7500.0, "tier_above_pct": 2.35},
    },
    {
        "id": "etsy",
        "name": "Etsy",
        "domain": "etsy.com",
        "is_primary": True,
        "supports_shipping": True,
        "supports_local_pickup": False,
        "listing_fee_flat": 0.20,  # $0.20 listing/renewal fee every 4 months or per sale
        "commission_pct": 6.5,
        "payment_processing_pct": 3.0,
        "payment_processing_flat": 0.25,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": True,
        "fee_on_tax": True,
        "default_payout_mode": "cash",
        "cart_feasibility": "watcher_proxy_only",
        "cart_feasibility_note": (
            "Etsy Open API v3 offers order & listing webhooks only (no cart webhook). Storefront listings "
            "display 'In X carts' count publicly as a heuristic proxy, not an API webhook."
        ),
        "hidden_fees": [
            "$0.20 listing fee is NOT free—charged per listing and auto-renews every 4 months or per sold unit.",
            "6.5% transaction fee applies to item price + shipping + gift wrap.",
            "3.0% + $0.25 Etsy Payments processing fee applies to total INCLUDING buyer sales tax.",
            "Offsite Ads Trap: 15% extra fee (12% mandatory if shop exceeds $10k/yr revenue) when buyer clicks an offsite Google/Meta ad.",
        ],
        "extra_config": {"offsite_ads_risk_pct": 15.0},
    },
    {
        "id": "mercari",
        "name": "Mercari",
        "domain": "mercari.com",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": False,
        "listing_fee_flat": 0.00,
        "commission_pct": 10.0,
        "payment_processing_pct": 0.0,
        "payment_processing_flat": 0.0,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": True,
        "fee_on_tax": False,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Mercari does not provide public cart-add webhooks. Inventory sync relies on order creation "
            "or simulated webhook triggers."
        ),
        "hidden_fees": [
            "10% flat selling fee applies to item price PLUS buyer-paid shipping (0% if seller pays shipping, though seller absorbs label cost).",
            "Instant Pay withdrawal charges $2-$3 per transfer (standard ACH direct deposit is free).",
            "Carrier dimensional-weight overage adjustments are deducted from seller balance if box size exceeds label specs.",
        ],
        "extra_config": {},
    },
    {
        "id": "facebook",
        "name": "Meta Business Commerce Catalog (Shops/Ads)",
        "domain": "business.facebook.com/commerce",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": True,
        "listing_fee_flat": 0.00,
        "commission_pct": 10.0,  # 10% min $0.80 shipped; 0% local pickup
        "payment_processing_pct": 0.0,
        "payment_processing_flat": 0.0,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": True,
        "fee_on_tax": True,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Business-only Shops/Ads Catalog API — does NOT post to personal Facebook Marketplace. For personal selling, enable Facebook Marketplace (Personal)."
        ),
        "hidden_fees": [
            "For registered Meta Business Manager Shops & Catalog Ads ONLY — does NOT list on personal facebook.com/marketplace/you/selling.",
            "Shipped orders via Meta Checkout charge 10% (minimum $0.80) on item + shipping + buyer sales tax.",
            "Shipped payouts are held up to 5 days after delivery confirmation.",
        ],
        "extra_config": {"min_shipped_fee": 0.80, "local_fee_pct": 0.0, "business_catalog_only": True},
    },
    {
        "id": "facebook_personal",
        "name": "Facebook Marketplace (Personal)",
        "domain": "facebook.com/marketplace/you/selling",
        "is_primary": True,
        "supports_shipping": True,
        "supports_local_pickup": True,
        "listing_fee_flat": 0.00,
        "commission_pct": 0.0,  # 0% local pickup cash/Venmo/Zelle; 10% if shipped via FB Checkout
        "payment_processing_pct": 0.0,
        "payment_processing_flat": 0.0,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": False,
        "fee_on_tax": False,
        "default_payout_mode": "local_cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Meta offers no public API for personal facebook.com/marketplace/you/selling — use SellEverything's Chrome Extension Auto-Fill & 1-click Copy Listing helper."
        ),
        "hidden_fees": [
            "0% fee for local pickup sales (cash/Venmo/Zelle).",
            "If you enable shipping on a personal Marketplace listing, Facebook charges 10% (min $0.80) selling fee.",
            "Use the Chrome Extension Auto-Fill & Sync Links tool (no CSV bulk uploader exists on personal FB Marketplace).",
        ],
        "extra_config": {"min_shipped_fee": 0.80, "local_fee_pct": 0.0},
    },
    {
        "id": "bonanza",
        "name": "Bonanza",
        "domain": "bonanza.com",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": False,
        "listing_fee_flat": 0.00,
        "commission_pct": 11.0,
        "payment_processing_pct": 3.49,
        "payment_processing_flat": 0.49,
        "per_order_fee": 0.25,
        "commission_cap": None,
        "fee_on_shipping": True,  # Shipping portion over $10
        "fee_on_tax": False,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Bonanza API supports live booth import, addFixedPriceItem publish, reviseFixedPriceItem price/qty sync, and endFixedPriceItem delist."
        ),
        "hidden_fees": [
            "11% base Final Value Fee on item + shipping portion over $10, plus $0.25 transaction fee.",
            "External Stripe/PayPal processing adds ~3.49% + $0.49 per order.",
            "Opting into Bonanza Advertising / Google Shopping increases commission to 14%–30%.",
        ],
        "extra_config": {"shipping_free_allowance": 10.0},
    },
    {
        "id": "poshmark",
        "name": "Poshmark",
        "domain": "poshmark.com",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": False,
        "listing_fee_flat": 0.00,
        "commission_pct": 20.0,  # 20% >= $15; $2.95 flat < $15
        "payment_processing_pct": 0.0,
        "payment_processing_flat": 0.0,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": False,
        "fee_on_tax": False,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Poshmark offers no public seller cart webhook; best suited for pedals, cables & studio accessories under 5 lbs."
        ),
        "hidden_fees": [
            "20% flat commission on item price ($2.95 flat under $15) — best kept for small pedals/accessories.",
            "Flat-rate USPS label covers up to 5 lbs ONLY; packages 6–10 lbs incur $4.50–$22.50+ seller-paid weight upgrades.",
            "Does not support items over 10 lbs (unusable for heavy amps/guitars).",
        ],
        "extra_config": {"small_item_threshold": 15.0, "small_item_flat": 2.95, "max_weight_lbs": 10.0},
    },
    {
        "id": "offerup",
        "name": "OfferUp (Local Pickup)",
        "domain": "offerup.com",
        "is_primary": False,
        "supports_shipping": False,
        "supports_local_pickup": True,
        "listing_fee_flat": 0.00,
        "commission_pct": 0.0,
        "payment_processing_pct": 0.0,
        "payment_processing_flat": 0.0,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": False,
        "fee_on_tax": False,
        "default_payout_mode": "local_cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "OfferUp discontinued nationwide shipping; local in-person pickup only with no public cart API."
        ),
        "hidden_fees": [
            "0% commission on local in-person cash/peer-to-peer meetups.",
            "Nationwide shipping was discontinued by OfferUp — local pickup only.",
            "Optional Promote Plus / bump boosts charge extra if manually purchased.",
        ],
        "extra_config": {},
    },
    {
        "id": "depop",
        "name": "Depop",
        "domain": "depop.com",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": False,
        "listing_fee_flat": 0.00,
        "commission_pct": 0.0,
        "payment_processing_pct": 3.3,
        "payment_processing_flat": 0.45,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": True,
        "fee_on_tax": True,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Depop's official Partner Selling API (partnerapi.depop.com) provides live inventory sync, "
            "order polling, real-time order/product webhooks, and mark-as-sold auto-delist (no buyer cart-add webhook; "
            "partner access via business@depop.com; CSV/JSON export also supported)."
        ),
        "hidden_fees": [
            "0% selling fee for US sellers (removed July 2024; non-US/UK/AUS markets still pay 10%).",
            "3.3% + $0.45 Depop Payments (Stripe) processing fee applies to item price + shipping + buyer sales tax.",
            "Boosted Listings Trap: optional promotion charges 12% on US sales (raised from 8% in March 2026) within 28 days of a boosted view, including shipping when using your own label.",
            "Buyers pay an extra Marketplace fee (up to 5% + $1) at checkout; tracked payouts release ~2 business days after delivery.",
        ],
        "extra_config": {"boosted_listing_fee_pct": 12.0},
    },
    {
        "id": "goat",
        "name": "GOAT",
        "domain": "goat.com",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": False,
        "listing_fee_flat": 0.00,
        "commission_pct": 9.5,
        "payment_processing_pct": 2.9,  # 2.9% cash-out fee on payout
        "payment_processing_flat": 0.00,
        "per_order_fee": 5.00,  # $5 US flat seller fee
        "commission_cap": None,
        "fee_on_shipping": False,
        "fee_on_tax": False,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "GOAT / Alias does not expose a public buyer-cart webhook. Crosslist via CSV/JSON export and update inventory upon sale."
        ),
        "hidden_fees": [
            "9.5% base commission at Seller Rating 90+ (rises to 15%–25% if rating drops due to cancellations).",
            "$5.00 flat US seller fee per item (higher for international locations, $0 for approved drop-off).",
            "2.9% cash-out fee applies when transferring GOAT/Alias earnings to bank or PayPal.",
        ],
        "extra_config": {"seller_rating_tier": "90+", "cashout_fee_pct": 2.9},
    },
    {
        "id": "whatnot",
        "name": "Whatnot",
        "domain": "whatnot.com",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": False,
        "listing_fee_flat": 0.00,
        "commission_pct": 8.0,  # 8% standard US (5% electronics; tiered lower for high-volume sellers)
        "payment_processing_pct": 2.9,
        "payment_processing_flat": 0.30,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": False,
        "fee_on_tax": True,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Whatnot supports bulk CSV inventory upload for Buy-It-Now & live show listings, with no public buyer-cart webhook."
        ),
        "hidden_fees": [
            "8% commission on sold item price for most categories (5% for Electronics; 2026 volume tiers drop as low as 3%).",
            "2.9% + $0.30 payment processing fee applies to total order INCLUDING shipping and buyer sales tax.",
            "Optional show/listing Promote Tools charge additional ad fees if enabled.",
        ],
        "extra_config": {"electronics_commission_pct": 5.0},
    },
    {
        "id": "stockx",
        "name": "StockX",
        "domain": "stockx.com",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": False,
        "listing_fee_flat": 0.00,
        "commission_pct": 9.0,  # Level 1 seller transaction fee (min $5)
        "payment_processing_pct": 3.0,
        "payment_processing_flat": 0.00,
        "per_order_fee": 5.00,  # ~$5 US single-item seller shipping deduction
        "commission_cap": None,
        "fee_on_shipping": False,
        "fee_on_tax": False,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "StockX operates a live Bid/Ask exchange via official Public API v2 (OAuth2 + x-api-key) with batch listings & order tracking (no buyer cart hold)."
        ),
        "hidden_fees": [
            "9% Level 1 transaction fee (minimum $5.00 per item; decreases at higher seller levels).",
            "3% payment processing fee applies to every sale.",
            "~$5.00 US seller shipping deduction per single-item shipment to StockX verification center.",
        ],
        "extra_config": {"min_commission": 5.0, "seller_level": 1},
    },
    {
        "id": "grailed",
        "name": "Grailed",
        "domain": "grailed.com",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": False,
        "listing_fee_flat": 0.00,
        "commission_pct": 9.0,  # 9% >= $120; 6% (min $1.99) < $120 (May 2026 tiered schedule)
        "payment_processing_pct": 3.49,
        "payment_processing_flat": 0.49,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": True,
        "fee_on_tax": False,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Grailed does not publish a public seller REST or cart webhook API; use CSV/JSON export & Guided Copy."
        ),
        "hidden_fees": [
            "Tiered commission (May 2026): 9% on sales $120+, or 6% (min $1.99) on sales under $120.",
            "3.49% + $0.49 domestic Stripe/PayPal payment processing applies to item price + shipping (4.99% + $0.49 international).",
            "Payouts release ~3 days after carrier delivery confirmation.",
        ],
        "extra_config": {"low_tier_threshold": 120.0, "low_tier_pct": 6.0, "low_tier_min": 1.99},
    },
    {
        "id": "thredup",
        "name": "ThredUp",
        "domain": "thredup.com",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": False,
        "listing_fee_flat": 0.00,
        "commission_pct": 0.0,  # 0% on Direct Listing ($20+); Clean Out consignment uses sliding scale
        "payment_processing_pct": 0.0,
        "payment_processing_flat": 0.00,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": False,
        "fee_on_tax": False,
        "default_payout_mode": "direct_listing",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "ThredUp supports Direct Listings (0% seller fee on items $20+) and Clean Out consignment bags; no public seller API."
        ),
        "hidden_fees": [
            "Direct Listing ($20 minimum): 0% seller fee — buyer pays ThredUp service fee instead.",
            "Clean Out Kit Consignment: sliding consignment commission takes 20%–85% depending on sale price PLUS $14.99 Standard ($34.99 Premium) bag processing fee.",
            "Optional Clean Out Return Assurance costs $10.99 if you want unaccepted/unsold items returned.",
        ],
        "extra_config": {"clean_out_bag_fee": 14.99, "direct_listing_min_price": 20.0},
    },
    {
        "id": "vinted",
        "name": "Vinted",
        "domain": "vinted.com",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": False,
        "listing_fee_flat": 0.00,
        "commission_pct": 0.0,
        "payment_processing_pct": 0.0,
        "payment_processing_flat": 0.00,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": False,
        "fee_on_tax": False,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Vinted charges 0% seller fees (buyer pays Buyer Protection & shipping) and does not expose a public seller API."
        ),
        "hidden_fees": [
            "0% selling fee and 0% payment processing fee for sellers — you keep 100% of the sold item price.",
            "Buyer pays Vinted's Buyer Protection fee and prepaid shipping label directly at checkout.",
            "Optional Bump / Wardrobe Spotlight promotions cost extra only if manually purchased.",
        ],
        "extra_config": {},
    },
    {
        "id": "vestiaire",
        "name": "Vestiaire Collective",
        "domain": "vestiairecollective.com",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": False,
        "listing_fee_flat": 0.00,
        "commission_pct": 17.0,  # Oct 15, 2026 US schedule: 17% ($75-$15,000), $12 flat <$75, $2,500 flat >$15,000
        "payment_processing_pct": 3.0,  # 3% min $3
        "payment_processing_flat": 0.00,
        "per_order_fee": 0.00,
        "commission_cap": 2500.00,
        "fee_on_shipping": False,
        "fee_on_tax": False,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Vestiaire Collective restricts API integration to Professional Sellers; individual sellers crosslist via CSV/JSON export."
        ),
        "hidden_fees": [
            "US Selling Fee (Oct 2026): 17% on items $75–$15,000, flat $12 under $75, flat $2,500 above $15,000 (minimum listing price $18 USD).",
            "3% payment processing fee (minimum $3.00) applies to every sale.",
            "Items failing physical authentication may be returned at seller's expense.",
        ],
        "extra_config": {"flat_below_75": 12.0, "flat_above_15000": 2500.0, "min_processing_fee": 3.0},
    },
    {
        "id": "facebook_groups",
        "name": "Facebook Buy/Sell/Trade Groups",
        "domain": "facebook.com/groups",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": True,
        "listing_fee_flat": 0.00,
        "commission_pct": 0.0,
        "payment_processing_pct": 3.49,  # PayPal G&S when shipped (0% for local cash)
        "payment_processing_flat": 0.49,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": True,
        "fee_on_tax": False,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Meta deprecated public Groups posting APIs; post via SellEverything's Community BST tab & Chrome Extension, then accept offers to trigger a 60-minute Paxos cart hold."
        ),
        "hidden_fees": [
            "0% platform commission — Facebook Groups charge no selling fees.",
            "Shipped sales paid via PayPal Goods & Services incur 3.49% + $0.49 buyer-protection processing fee (0% for local cash/Zelle).",
            "Always ship to the verified PayPal address and keep tracking via SellEverything Orders.",
        ],
        "extra_config": {"local_fee_pct": 0.0},
    },
    {
        "id": "reddit_bst",
        "name": "Reddit Buy/Sell/Trade Subreddits",
        "domain": "reddit.com",
        "is_primary": False,
        "supports_shipping": True,
        "supports_local_pickup": True,
        "listing_fee_flat": 0.00,
        "commission_pct": 0.0,
        "payment_processing_pct": 3.49,  # PayPal Goods & Services (standard requirement on BST subreddits)
        "payment_processing_flat": 0.49,
        "per_order_fee": 0.00,
        "commission_cap": None,
        "fee_on_shipping": True,
        "fee_on_tax": False,
        "default_payout_mode": "cash",
        "cart_feasibility": "unsupported_by_public_api",
        "cart_feasibility_note": (
            "Reddit OAuth2 supports live [WTS] post submission & automated inbox/comment offer polling; accepting an offer in SellEverything automatically creates a 60-minute Paxos cart hold."
        ),
        "hidden_fees": [
            "0% Reddit platform fee — BST subreddits (r/Gear4Sale, r/hardwareswap, r/GameSale, r/sneakermarket, etc.) are community-run.",
            "Most BST subreddits require PayPal Goods & Services (3.49% + $0.49) for buyer/seller protection on shipped sales (0% for local cash).",
            "Check each subreddit's timestamp photo and karma/account-age posting rules before submitting.",
        ],
        "extra_config": {"local_fee_pct": 0.0},
    },
]


def _catalog_entry(marketplace_id: str) -> Dict[str, Any]:
    for entry in MARKETPLACE_CATALOG:
        if entry["id"] == marketplace_id:
            return entry
    return {}


def calculate_marketplace_fees(
    marketplace_row: Dict[str, Any],
    item_price: float,
    shipping_charged_to_buyer: float = 0.0,
    estimated_tax_rate: float = 0.075,
    category: str = "Electric Guitars",
    payout_mode: Optional[str] = None,
    include_optional_ad_risk: bool = False,
) -> Dict[str, Any]:
    """Compute exact itemized marketplace commission & hidden fees."""
    mp_id = marketplace_row["id"]
    catalog = _catalog_entry(mp_id)
    extra = json.loads(marketplace_row.get("config_json") or "{}")
    mode = payout_mode or marketplace_row.get("payout_mode") or "cash"

    item_price = max(0.0, float(item_price))
    shipping_charged = max(0.0, float(shipping_charged_to_buyer))
    est_tax = round(item_price * max(0.0, estimated_tax_rate), 2)

    listing_fee = float(marketplace_row.get("listing_fee_flat", 0.0))
    commission_fee = 0.0
    processing_fee = 0.0
    per_order_fee = float(marketplace_row.get("per_order_fee", 0.0))
    optional_ad_fee = 0.0
    notes: List[str] = []

    if mp_id == "sweetwater" and mode == "gift_card":
        notes.append("Sweetwater Gift Card payout selected: 0% seller & transaction fees.")
        return {
            "marketplace_id": mp_id,
            "payout_mode": mode,
            "item_price": round(item_price, 2),
            "shipping_charged": round(shipping_charged, 2),
            "estimated_tax": est_tax,
            "listing_fee": 0.0,
            "commission_fee": 0.0,
            "processing_fee": 0.0,
            "per_order_fee": 0.0,
            "optional_ad_fee": 0.0,
            "total_fees": 0.0,
            "effective_fee_pct": 0.0,
            "net_before_shipping_cost": round(item_price + shipping_charged, 2),
            "hidden_fees": catalog.get("hidden_fees", []),
            "notes": notes,
        }

    if mp_id in ("offerup", "vinted") or (mp_id in ("facebook", "facebook_personal", "facebook_groups", "reddit_bst") and mode == "local_cash"):
        notes.append(
            "Vinted charges 0% seller fees (buyer covers Buyer Protection & shipping)."
            if mp_id == "vinted"
            else "Local cash pickup selected: 0% marketplace commission."
        )
        return {
            "marketplace_id": mp_id,
            "payout_mode": "cash" if mp_id == "vinted" else "local_cash",
            "item_price": round(item_price, 2),
            "shipping_charged": round(shipping_charged, 2) if mp_id == "vinted" else 0.0,
            "estimated_tax": 0.0,
            "listing_fee": 0.0,
            "commission_fee": 0.0,
            "processing_fee": 0.0,
            "per_order_fee": 0.0,
            "optional_ad_fee": 0.0,
            "total_fees": 0.0,
            "effective_fee_pct": 0.0,
            "net_before_shipping_cost": round(item_price + (shipping_charged if mp_id == "vinted" else 0.0), 2),
            "hidden_fees": catalog.get("hidden_fees", []),
            "notes": notes,
        }

    if mp_id == "thredup":
        if mode == "clean_out_consignment":
            if item_price < 20.0:
                consign_pct = 85.0
            elif item_price < 50.0:
                consign_pct = 70.0
            elif item_price < 100.0:
                consign_pct = 50.0
            elif item_price < 200.0:
                consign_pct = 35.0
            else:
                consign_pct = 20.0
            commission_fee = item_price * (consign_pct / 100.0)
            per_order_fee = float(extra.get("clean_out_bag_fee", 14.99))
            notes.append(
                f"ThredUp Clean Out consignment (~{consign_pct:.0f}% commission tier) + ${per_order_fee:.2f} standard bag service fee."
            )
        else:
            commission_fee = 0.0
            per_order_fee = 0.0
            notes.append("ThredUp Direct Listing ($20+ items): 0% seller fee (buyer covers service fee).")
    elif mp_id == "goat":
        commission_fee = item_price * (float(marketplace_row["commission_pct"]) / 100.0)
        per_order_fee = float(marketplace_row.get("per_order_fee", 5.0))
        cashout_base = max(0.0, item_price - commission_fee - per_order_fee)
        processing_fee = cashout_base * (float(extra.get("cashout_fee_pct", 2.9)) / 100.0)
        notes.append("GOAT 9.5% commission (90+ rating) + $5.00 US seller fee + 2.9% payout cash-out fee.")
    elif mp_id == "whatnot":
        cat_low = (category or "").lower()
        is_elec = any(k in cat_low for k in ("electronic", "gaming", "video game", "console", "computer", "camera", "audio", "synth", "pedal", "dj"))
        rate = float(extra.get("electronics_commission_pct", 5.0) if is_elec else marketplace_row.get("commission_pct", 8.0))
        commission_fee = item_price * (rate / 100.0)
        proc_base = item_price + shipping_charged + est_tax
        processing_fee = proc_base * (float(marketplace_row["payment_processing_pct"]) / 100.0) + float(
            marketplace_row["payment_processing_flat"]
        )
        notes.append(f"Whatnot {rate:.0f}% commission on item price + 2.9%+$0.30 processing on tax-inclusive total.")
    elif mp_id == "stockx":
        commission_fee = max(
            float(extra.get("min_commission", 5.0)),
            item_price * (float(marketplace_row["commission_pct"]) / 100.0),
        )
        processing_fee = item_price * (float(marketplace_row["payment_processing_pct"]) / 100.0)
        per_order_fee = float(marketplace_row.get("per_order_fee", 5.0))
        notes.append("StockX Level 1: 9% transaction fee ($5 min) + 3% processing + ~$5 US verification shipping deduction.")
    elif mp_id == "grailed":
        low_thr = float(extra.get("low_tier_threshold", 120.0))
        if item_price < low_thr:
            commission_fee = max(float(extra.get("low_tier_min", 1.99)), item_price * (float(extra.get("low_tier_pct", 6.0)) / 100.0))
            notes.append("Grailed <$120 tier: 6% commission ($1.99 min) + 3.49%+$0.49 domestic processing.")
        else:
            commission_fee = item_price * (float(marketplace_row["commission_pct"]) / 100.0)
            notes.append("Grailed $120+ tier: 9% commission + 3.49%+$0.49 domestic processing.")
        proc_base = item_price + shipping_charged
        processing_fee = proc_base * (float(marketplace_row["payment_processing_pct"]) / 100.0) + float(
            marketplace_row["payment_processing_flat"]
        )
    elif mp_id == "vestiaire":
        if item_price < 75.0:
            commission_fee = float(extra.get("flat_below_75", 12.0))
        elif item_price > 15000.0:
            commission_fee = float(extra.get("flat_above_15000", 2500.0))
        else:
            commission_fee = item_price * (float(marketplace_row["commission_pct"]) / 100.0)
        processing_fee = max(
            float(extra.get("min_processing_fee", 3.0)),
            item_price * (float(marketplace_row["payment_processing_pct"]) / 100.0),
        )
        notes.append("Vestiaire Collective US (Oct 2026): 17% selling fee ($12 flat <$75, $2,500 >$15k) + 3% processing ($3 min).")
    elif mp_id == "ebay":
        # Guitars & Basses get discounted 6.7% up to $7,500; other gear pays 13.6%
        is_guitar = category in ("Electric Guitars", "Acoustic Guitars", "Basses", "Guitars & Basses")
        rate = float(extra.get("guitar_fvf_pct", 6.7) if is_guitar else extra.get("other_gear_fvf_pct", 13.6))
        threshold = float(extra.get("tier_threshold", 7500.0))
        above_rate = float(extra.get("tier_above_pct", 2.35))
        fee_base = item_price + shipping_charged + est_tax
        if fee_base <= threshold:
            commission_fee = fee_base * (rate / 100.0)
        else:
            commission_fee = threshold * (rate / 100.0) + (fee_base - threshold) * (above_rate / 100.0)
        per_order_fee = 0.40 if (item_price + shipping_charged) > 10.0 else 0.30
        notes.append(
            f"eBay {'Guitars & Basses' if is_guitar else 'General Gear'} rate {rate:.1f}% applied to "
            f"item + shipping + est. tax (${fee_base:.2f})."
        )
    elif mp_id == "poshmark":
        if item_price < 15.0:
            commission_fee = 2.95
            notes.append("Poshmark flat $2.95 fee for items under $15.")
        else:
            commission_fee = item_price * 0.20
            notes.append("Poshmark 20% fee on item price only (shipping excluded).")
    elif mp_id == "bonanza":
        shipping_over_10 = max(0.0, shipping_charged - float(extra.get("shipping_free_allowance", 10.0)))
        fee_base = item_price + shipping_over_10
        commission_fee = fee_base * (float(marketplace_row["commission_pct"]) / 100.0)
        processing_base = item_price + shipping_charged
        processing_fee = (
            processing_base * (float(marketplace_row["payment_processing_pct"]) / 100.0)
            + float(marketplace_row["payment_processing_flat"])
        )
        notes.append("Bonanza 11% FVF on item + shipping over $10, plus $0.25 + external processor fee.")
    else:
        comm_base = item_price + (shipping_charged if marketplace_row.get("fee_on_shipping") else 0.0)
        if mp_id == "facebook":
            comm_base += est_tax
        commission_fee = comm_base * (float(marketplace_row["commission_pct"]) / 100.0)
        cap = marketplace_row.get("commission_cap")
        if cap is not None:
            commission_fee = min(commission_fee, float(cap))
        if mp_id == "facebook":
            commission_fee = max(commission_fee, float(extra.get("min_shipped_fee", 0.80)))

        proc_pct = float(marketplace_row.get("payment_processing_pct", 0.0))
        proc_flat = float(marketplace_row.get("payment_processing_flat", 0.0))
        if proc_pct > 0 or proc_flat > 0:
            proc_base = item_price + (shipping_charged if marketplace_row.get("fee_on_shipping") else 0.0)
            if marketplace_row.get("fee_on_tax"):
                proc_base += est_tax
            processing_fee = proc_base * (proc_pct / 100.0) + proc_flat

        if mp_id == "etsy":
            notes.append("Includes $0.20 listing fee + 6.5% transaction fee + 3%+$0.25 Etsy Payments on tax-inclusive total.")
            if include_optional_ad_risk:
                optional_ad_fee = (item_price + shipping_charged) * 0.15
                notes.append("Includes 15% Etsy Offsite Ads worst-case trigger.")
        elif mp_id == "depop":
            notes.append("0% US selling fee; 3.3% + $0.45 Depop Payments processing applies to item + shipping + est. tax.")
            if include_optional_ad_risk:
                optional_ad_fee = (item_price + shipping_charged) * 0.12
                notes.append("Includes 12% optional Depop Boosted Listings fee.")
        elif mp_id in ("facebook_groups", "reddit_bst"):
            notes.append("0% platform fee; PayPal Goods & Services (3.49% + $0.49) estimated for shipped buyer protection.")

    commission_fee = round(commission_fee, 2)
    processing_fee = round(processing_fee, 2)
    per_order_fee = round(per_order_fee, 2)
    listing_fee = round(listing_fee, 2)
    optional_ad_fee = round(optional_ad_fee, 2)
    total_fees = round(listing_fee + commission_fee + processing_fee + per_order_fee + optional_ad_fee, 2)
    gross = item_price + shipping_charged
    effective_pct = round((total_fees / gross) * 100.0, 2) if gross > 0 else 0.0

    return {
        "marketplace_id": mp_id,
        "payout_mode": mode,
        "item_price": round(item_price, 2),
        "shipping_charged": round(shipping_charged, 2),
        "estimated_tax": est_tax,
        "listing_fee": listing_fee,
        "commission_fee": commission_fee,
        "processing_fee": processing_fee,
        "per_order_fee": per_order_fee,
        "optional_ad_fee": optional_ad_fee,
        "total_fees": total_fees,
        "effective_fee_pct": effective_pct,
        "net_before_shipping_cost": round(gross - total_fees, 2),
        "hidden_fees": catalog.get("hidden_fees", []),
        "notes": notes,
    }


def get_user_marketplaces(
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
    enabled_only: bool = False,
) -> List[Dict[str, Any]]:
    """Return marketplace catalog merged with per-user enabled, disclosure, payout, and polling state."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    sql = """
        SELECT
            m.id, m.name, m.domain, m.is_primary,
            COALESCE(um.enabled, 0) AS enabled,
            COALESCE(um.fee_disclosure_accepted, 0) AS fee_disclosure_accepted,
            m.supports_shipping, m.supports_local_pickup,
            m.listing_fee_flat, m.commission_pct, m.payment_processing_pct,
            m.payment_processing_flat, m.per_order_fee, m.commission_cap,
            m.fee_on_shipping, m.fee_on_tax,
            COALESCE(um.payout_mode, m.payout_mode) AS payout_mode,
            m.cart_feasibility, m.cart_feasibility_note,
            um.last_polled_at AS last_polled_at,
            m.config_json
        FROM marketplaces m
        LEFT JOIN user_marketplaces um
            ON um.marketplace_id = m.id AND um.user_id = ?
    """
    if enabled_only:
        sql += " WHERE COALESCE(um.enabled, 0) = 1"
    sql += " ORDER BY m.is_primary DESC, m.name ASC"
    return [row_to_dict(r) for r in conn.execute(sql, (uid,)).fetchall()]


def get_user_marketplace(
    marketplace_id: str,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Return a single marketplace row merged with per-user enabled/disclosure/payout state."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    row = conn.execute(
        """
        SELECT
            m.id, m.name, m.domain, m.is_primary,
            COALESCE(um.enabled, 0) AS enabled,
            COALESCE(um.fee_disclosure_accepted, 0) AS fee_disclosure_accepted,
            m.supports_shipping, m.supports_local_pickup,
            m.listing_fee_flat, m.commission_pct, m.payment_processing_pct,
            m.payment_processing_flat, m.per_order_fee, m.commission_cap,
            m.fee_on_shipping, m.fee_on_tax,
            COALESCE(um.payout_mode, m.payout_mode) AS payout_mode,
            m.cart_feasibility, m.cart_feasibility_note,
            um.last_polled_at AS last_polled_at,
            m.config_json
        FROM marketplaces m
        LEFT JOIN user_marketplaces um
            ON um.marketplace_id = m.id AND um.user_id = ?
        WHERE m.id = ?
        """,
        (uid, marketplace_id),
    ).fetchone()
    return row_to_dict(row) if row else None


def get_marketplace_fee_disclosure(
    marketplace_id: str,
    sample_price: float = 500.0,
    sample_shipping: float = 35.0,
    category: str = "Electric Guitars",
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build complete pre-enablement commission + hidden fee disclosure payload."""
    mp = get_user_marketplace(marketplace_id, db_path=db_path)
    if not mp:
        raise ValueError(f"Unknown marketplace: {marketplace_id}")
    cash_calc = calculate_marketplace_fees(
        mp,
        item_price=sample_price,
        shipping_charged_to_buyer=sample_shipping,
        category=category,
        payout_mode="cash",
    )
    alt_calc = None
    if marketplace_id == "sweetwater":
        alt_calc = calculate_marketplace_fees(
            mp,
            item_price=sample_price,
            shipping_charged_to_buyer=sample_shipping,
            category=category,
            payout_mode="gift_card",
        )
    elif marketplace_id == "facebook":
        alt_calc = calculate_marketplace_fees(
            mp,
            item_price=sample_price,
            shipping_charged_to_buyer=0.0,
            category=category,
            payout_mode="local_cash",
        )
    elif marketplace_id == "ebay":
        alt_calc = calculate_marketplace_fees(
            mp,
            item_price=sample_price,
            shipping_charged_to_buyer=sample_shipping,
            category="Amplifiers",
            payout_mode="cash",
        )
    elif marketplace_id in ("etsy", "depop"):
        alt_calc = calculate_marketplace_fees(
            mp,
            item_price=sample_price,
            shipping_charged_to_buyer=sample_shipping,
            category=category,
            payout_mode="cash",
            include_optional_ad_risk=True,
        )
    elif marketplace_id == "thredup":
        alt_calc = calculate_marketplace_fees(
            mp,
            item_price=sample_price,
            shipping_charged_to_buyer=sample_shipping,
            category=category,
            payout_mode="clean_out_consignment",
        )
    elif marketplace_id == "whatnot":
        alt_calc = calculate_marketplace_fees(
            mp,
            item_price=sample_price,
            shipping_charged_to_buyer=sample_shipping,
            category="Electronics",
            payout_mode="cash",
        )
    elif marketplace_id in ("facebook_groups", "reddit_bst"):
        alt_calc = calculate_marketplace_fees(
            mp,
            item_price=sample_price,
            shipping_charged_to_buyer=0.0,
            category=category,
            payout_mode="local_cash",
        )

    return {
        "marketplace": mp,
        "sample_cash_breakdown": cash_calc,
        "alternate_scenario_breakdown": alt_calc,
    }


def _map_condition_to_channel(marketplace_id: str, condition: str) -> str:
    reverb_map = {
        "Mint": "Mint (reverb:mint)",
        "Excellent": "Excellent (reverb:excellent)",
        "Very Good": "Very Good (reverb:very-good)",
        "Good": "Good (reverb:good)",
        "Fair": "Fair (reverb:fair)",
        "Poor": "Poor (reverb:poor)",
    }
    ebay_map = {
        "Mint": "Open box / Mint (ebay:1500)",
        "Excellent": "Used - Like New (ebay:2750)",
        "Very Good": "Used - Very Good (ebay:3000)",
        "Good": "Used - Good (ebay:4000)",
        "Fair": "Used - Acceptable (ebay:5000)",
        "Poor": "For parts or not working (ebay:7000)",
    }
    if marketplace_id == "reverb":
        return reverb_map.get(condition, condition)
    if marketplace_id == "ebay":
        return ebay_map.get(condition, condition)
    return condition


def _snapshot_for_item(item: Dict[str, Any], marketplace_id: str, qty: int, price: float) -> Dict[str, Any]:
    return {
        "title": item["title"],
        "description": item["description"],
        "brand": item["brand"],
        "model": item["model"],
        "category": item["category"],
        "condition": item["condition"],
        "channel_condition": _map_condition_to_channel(marketplace_id, item["condition"]),
        "year": item["year"],
        "finish_color": item["finish_color"],
        "serial_number": item["serial_number"],
        "quantity": max(0, int(qty)),
        "price": round(float(price), 2),
    }


def build_marketplace_listing_url(
    marketplace_id: str,
    external_listing_id: str,
    explicit_url: str = "",
) -> str:
    """Return the live listing URL on a given marketplace."""
    if explicit_url and explicit_url.strip():
        clean_explicit = explicit_url.strip()
        if marketplace_id == "ebay" and "/sh/lst/" in clean_explicit.lower():
            return ""
        return clean_explicit
    ext = (external_listing_id or "").strip()
    if not ext or ext.endswith("-PENDING"):
        return ""
    if marketplace_id == "ebay" and not re.fullmatch(r"\d{8,20}", ext):
        return ""
    templates = {
        "reverb": f"https://reverb.com/item/{ext}",
        "ebay": f"https://www.ebay.com/itm/{ext}",
        "etsy": f"https://www.etsy.com/listing/{ext}",
        "sweetwater": f"https://www.sweetwater.com/used/listings/{ext}",
        "mercari": f"https://www.mercari.com/us/item/{ext}/",
        "facebook": f"https://www.facebook.com/marketplace/item/{ext}/",
        "facebook_personal": "https://www.facebook.com/marketplace/you/selling",
        "facebook_groups": "https://www.facebook.com/groups/feed/",
        "reddit_bst": f"https://www.reddit.com/comments/{ext}/",
        "bonanza": f"https://www.bonanza.com/listings/{ext}",
        "poshmark": f"https://poshmark.com/listing/{ext}",
        "offerup": f"https://offerup.com/item/detail/{ext}",
        "depop": f"https://www.depop.com/products/{ext}/",
        "goat": f"https://www.goat.com/sneakers/{ext}",
        "whatnot": f"https://www.whatnot.com/listing/{ext}",
        "stockx": f"https://stockx.com/{ext}",
        "grailed": f"https://www.grailed.com/listings/{ext}",
        "thredup": f"https://www.thredup.com/product/{ext}",
        "vinted": f"https://www.vinted.com/items/{ext}",
        "vestiaire": f"https://www.vestiairecollective.com/items/{ext}.shtml",
    }
    return templates.get(marketplace_id, "")


def push_listing_to_marketplace(
    item: Dict[str, Any],
    marketplace_id: str,
    available_qty: int,
    resolved_price: float,
    fencing_token: int,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Push inventory + attribute state to a marketplace adapter respecting fencing tokens.

    Never fabricates shadow 'active' listings or synthetic SHA-1 external IDs for channels
    where the item has not actually been published or imported.
    """
    from live_sync import _is_synthetic_local_id

    conn = get_connection(db_path)
    existing = conn.execute(
        "SELECT * FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = ?",
        (item["id"], marketplace_id),
    ).fetchone()

    now = time.time()
    qty_to_publish = max(0, int(available_qty))

    if not existing:
        return {
            "status": "not_listed",
            "listing": None,
            "live_push": {"pushed": False, "reason": "not_listed_remotely"},
        }

    existing_dict = row_to_dict(existing)
    if fencing_token < existing_dict["last_fencing_token"]:
        log_sync_event(
            "fencing_reject",
            f"Rejected stale sync (token {fencing_token} < {existing_dict['last_fencing_token']}) on {marketplace_id}",
            item_id=item["id"],
            marketplace_id=marketplace_id,
            fencing_token=fencing_token,
            db_path=db_path,
        )
        return {"status": "rejected_stale_token", "listing": existing_dict}

    existing_ext = str(existing_dict.get("external_listing_id") or "").strip()
    has_real_remote = bool(existing_ext) and not _is_synthetic_local_id(existing_ext, marketplace_id=marketplace_id)
    prev_status = str(existing_dict.get("status") or "not_listed")
    snapshot = _snapshot_for_item(item, marketplace_id, qty_to_publish if has_real_remote else 0, resolved_price)

    if not has_real_remote:
        # Preserve pricing rule row without inventing an active remote listing or fake external ID
        keep_status = "channel_disabled" if prev_status == "channel_disabled" else "not_listed"
        conn.execute(
            """
            UPDATE item_marketplace_listings
            SET status = ?, external_listing_id = '', resolved_price = ?, synced_quantity = 0,
                synced_attribute_revision = ?, last_fencing_token = ?,
                listing_url = '', remote_snapshot_json = ?, last_synced_at = ?
            WHERE id = ?
            """,
            (
                keep_status,
                round(resolved_price, 2),
                item["attribute_revision"],
                fencing_token,
                json.dumps(snapshot),
                now,
                existing_dict["id"],
            ),
        )
        updated = conn.execute(
            "SELECT * FROM item_marketplace_listings WHERE id = ?",
            (existing_dict["id"],),
        ).fetchone()
        return {
            "status": keep_status,
            "listing": row_to_dict(updated),
            "live_push": {"pushed": False, "reason": "not_listed_remotely"},
        }

    # Genuine remote listing (active, draft, or out_of_stock_held)
    if prev_status in ("draft", "sold", "ended", "deleted"):
        status = prev_status
    else:
        status = "active" if qty_to_publish > 0 else "out_of_stock_held"
    listing_url = existing_dict.get("listing_url") or build_marketplace_listing_url(marketplace_id, existing_ext)
    conn.execute(
        """
        UPDATE item_marketplace_listings
        SET status = ?, resolved_price = ?, synced_quantity = ?,
            synced_attribute_revision = ?, last_fencing_token = ?,
            listing_url = ?, remote_snapshot_json = ?, last_synced_at = ?
        WHERE id = ?
        """,
        (
            status,
            round(resolved_price, 2),
            qty_to_publish if status in ("active", "out_of_stock_held") else int(existing_dict.get("synced_quantity") or 0),
            item["attribute_revision"],
            fencing_token,
            listing_url,
            json.dumps(snapshot),
            now,
            existing_dict["id"],
        ),
    )

    updated = conn.execute(
        "SELECT * FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = ?",
        (item["id"], marketplace_id),
    ).fetchone()
    updated_dict = row_to_dict(updated)

    # Trigger live outbound PUT/POST inventory quantity sync when quantity changes on an authenticated live listing
    if status in ("active", "out_of_stock_held") and int(existing_dict.get("synced_quantity", -1)) != qty_to_publish:
        from live_sync import push_live_quantity_to_marketplace

        push_res = push_live_quantity_to_marketplace(
            marketplace_id=marketplace_id,
            external_listing_id=updated_dict.get("external_listing_id", ""),
            sku=item["sku"],
            quantity=qty_to_publish,
            item_id=item["id"],
            db_path=db_path,
        )
    else:
        push_res = {"pushed": False, "reason": "initial_or_unchanged"}

    return {"status": "synced", "listing": updated_dict, "live_push": push_res}


def sync_item_across_enabled_marketplaces(
    item_id: str,
    fencing_token: Optional[int] = None,
    reason: str = "sync",
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Recompute prices & available inventory and propagate to genuinely listed enabled marketplaces."""
    from pricing import resolve_all_marketplace_prices

    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    item_row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not item_row:
        return []
    item = row_to_dict(item_row)
    available_qty = max(0, int(item["total_quantity"]) - int(item["reserved_quantity"]) - int(item["sold_quantity"]))

    existing_rows = {
        r["marketplace_id"]: row_to_dict(r)
        for r in conn.execute("SELECT * FROM item_marketplace_listings WHERE item_id = ?", (item_id,)).fetchall()
    }
    enabled_mps = get_user_marketplaces(db_path=db_path, user_id=uid, enabled_only=True)
    target_mps = [mp for mp in enabled_mps if mp["id"] in existing_rows]

    if fencing_token is None and target_mps:
        cur = conn.execute(
            """
            INSERT INTO paxos_log (user_id, ballot, operation, item_id, payload_json, quorum_votes, status, created_at)
            VALUES (?, 0, ?, ?, ?, 3, 'sync_token', ?)
            """,
            (uid, f"SYNC:{reason}", item_id, json.dumps({"reason": reason}), time.time()),
        )
        fencing_token = int(cur.lastrowid)
    elif fencing_token is None:
        fencing_token = 0

    prices = resolve_all_marketplace_prices(item_id, db_path=db_path)
    results = []
    synced_live_channels = []
    for mp in target_mps:
        mp_id = mp["id"]
        price = prices.get(mp_id, item["base_price"])
        res = push_listing_to_marketplace(
            item=item,
            marketplace_id=mp_id,
            available_qty=available_qty,
            resolved_price=price,
            fencing_token=fencing_token,
            db_path=db_path,
        )
        if res.get("status") == "synced":
            synced_live_channels.append(mp_id)
            results.append({"marketplace_id": mp_id, "marketplace_name": mp["name"], **res})

    # If a non-demo item is genuinely sold out (all units sold, not just cart-held),
    # queue a 'mark_sold' action (NEVER delete!) for the Chrome extension on Facebook Marketplace Personal.
    total_qty = int(item.get("total_quantity") or 0)
    sold_qty = int(item.get("sold_quantity") or 0)
    if (
        available_qty == 0
        and total_qty > 0
        and sold_qty >= total_qty
        and not int(item.get("is_demo") or 0)
        and reason != "sale_committed_facebook_personal"
    ):
        fbp_row = conn.execute(
            """
            SELECT external_listing_id, listing_url, status
            FROM item_marketplace_listings
            WHERE item_id = ? AND marketplace_id = 'facebook_personal'
            """,
            (item_id,),
        ).fetchone()
        if (
            fbp_row
            and str(fbp_row["external_listing_id"] or "").strip()
            and str(fbp_row["status"] or "") not in ("sold", "ended", "deleted", "local_draft", "not_listed")
        ):
            from inventory_ops import queue_facebook_personal_action

            queue_facebook_personal_action(
                sku=str(item.get("sku") or ""),
                item_title=str(item.get("title") or ""),
                fb_item_id=str(fbp_row["external_listing_id"] or ""),
                listing_url=str(fbp_row["listing_url"] or ""),
                action="mark_sold",
                reason=f"sold_out:{reason}",
                item_id=item_id,
                is_demo=bool(item.get("is_demo")),
                db_path=db_path,
            )

    if synced_live_channels:
        log_sync_event(
            "cross_marketplace_sync",
            f"Propagated qty={available_qty}, rev={item['attribute_revision']} to {len(synced_live_channels)} live listing(s) ({reason})",
            item_id=item_id,
            fencing_token=fencing_token,
            details={"available_qty": available_qty, "reason": reason, "channels": synced_live_channels},
            db_path=db_path,
            user_id=uid,
        )
    return results


def toggle_marketplace(
    marketplace_id: str,
    enabled: bool,
    accepted_fee_disclosure: bool = False,
    payout_mode: Optional[str] = None,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Enable or disable a marketplace for the active user; enabling requires explicit fee disclosure acknowledgment."""
    from live_sync import _is_synthetic_local_id

    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    mp = get_user_marketplace(marketplace_id, db_path=db_path, user_id=uid)
    if not mp:
        raise ValueError(f"Unknown marketplace: {marketplace_id}")

    if enabled and not accepted_fee_disclosure and not mp["fee_disclosure_accepted"]:
        raise PermissionError(
            "Fee disclosure must be reviewed and acknowledged before enabling this marketplace."
        )

    new_payout = payout_mode or mp["payout_mode"]
    conn.execute(
        """
        INSERT INTO user_marketplaces (user_id, marketplace_id, enabled, fee_disclosure_accepted, payout_mode)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(user_id, marketplace_id) DO UPDATE SET
            enabled = excluded.enabled,
            fee_disclosure_accepted = CASE WHEN excluded.fee_disclosure_accepted = 1 THEN 1 ELSE user_marketplaces.fee_disclosure_accepted END,
            payout_mode = excluded.payout_mode
        """,
        (uid, marketplace_id, 1 if enabled else 0, 1 if accepted_fee_disclosure else 0, new_payout),
    )

    if enabled:
        # Only re-sync items that already have a real remote listing on this marketplace (never fabricate shadow rows)
        real_rows = conn.execute(
            """
            SELECT l.item_id, l.external_listing_id
            FROM item_marketplace_listings l
            JOIN items i ON i.id = l.item_id
            WHERE i.user_id = ? AND l.marketplace_id = ? AND COALESCE(l.external_listing_id, '') != ''
            """,
            (uid, marketplace_id),
        ).fetchall()
        for rrow in real_rows:
            if not _is_synthetic_local_id(str(rrow["external_listing_id"] or ""), marketplace_id=marketplace_id):
                sync_item_across_enabled_marketplaces(
                    rrow["item_id"],
                    reason=f"enabled_{marketplace_id}",
                    db_path=db_path,
                    user_id=uid,
                )
    else:
        conn.execute(
            """
            UPDATE item_marketplace_listings
            SET status = 'channel_disabled', synced_quantity = 0
            WHERE marketplace_id = ?
              AND item_id IN (SELECT id FROM items WHERE user_id = ?)
            """,
            (marketplace_id, uid),
        )

    log_sync_event(
        "marketplace_toggle",
        f"{'Enabled' if enabled else 'Disabled'} {mp['name']} (payout={new_payout})",
        marketplace_id=marketplace_id,
        details={"enabled": enabled, "payout_mode": new_payout},
        db_path=db_path,
        user_id=uid,
    )
    updated = get_user_marketplace(marketplace_id, db_path=db_path, user_id=uid)
    return updated or mp


SYNCABLE_ATTRIBUTES = (
    "title",
    "description",
    "brand",
    "model",
    "category",
    "condition",
    "year",
    "finish_color",
    "serial_number",
    "weight_lbs",
    "length_in",
    "width_in",
    "height_in",
    "base_price",
    "total_quantity",
    "origin_zip",
    "seller_name",
    "seller_email",
)

NULLABLE_BOXED_ATTRIBUTES = (
    "boxed_weight_lbs",
    "boxed_length_in",
    "boxed_width_in",
    "boxed_height_in",
)


def _parse_optional_boxed_float(raw: Any, field_name: str) -> Optional[float]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a positive number or blank.") from exc
    if not math.isfinite(val) or val <= 0:
        raise ValueError(f"{field_name} must be > 0 (or leave blank to auto-calculate from item dimensions).")
    return round(val, 2)


def update_item_attributes(
    item_id: str,
    updates: Dict[str, Any],
    source: str = "app",
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Update canonical item attributes for the active user and propagate changes across all listed marketplaces."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not row:
        raise ValueError(f"Item not found: {item_id}")
    item = row_to_dict(row)

    filtered: Dict[str, Any] = {}
    for key in SYNCABLE_ATTRIBUTES:
        if key in updates and updates[key] is not None:
            filtered[key] = updates[key]
    for bkey in NULLABLE_BOXED_ATTRIBUTES:
        if bkey in updates:
            filtered[bkey] = _parse_optional_boxed_float(updates[bkey], bkey)

    has_folder_update = "folder_id" in updates
    folder_val: Optional[str] = None
    if has_folder_update:
        raw_fid = str(updates.get("folder_id") or "").strip()
        if raw_fid:
            frow = conn.execute(
                "SELECT id FROM inventory_folders WHERE id = ? AND user_id = ?",
                (raw_fid, uid),
            ).fetchone()
            if not frow:
                raise ValueError(f"Folder not found: {raw_fid}")
            folder_val = raw_fid
        else:
            folder_val = None

    if "total_quantity" in filtered:
        min_required = int(item["reserved_quantity"]) + int(item["sold_quantity"])
        if int(filtered["total_quantity"]) < min_required:
            raise ValueError(
                f"Cannot reduce total_quantity below active reserved+sold ({min_required})."
            )

    if not filtered and not has_folder_update:
        return item

    now = time.time()
    if filtered:
        new_rev = int(item["attribute_revision"]) + 1
        set_clauses = [f"{k} = ?" for k in filtered] + ["attribute_revision = ?", "updated_at = ?"]
        values = list(filtered.values()) + [new_rev, now]
        if has_folder_update:
            set_clauses.append("folder_id = ?")
            values.append(folder_val)
        values.extend([item_id, uid])
        conn.execute(f"UPDATE items SET {', '.join(set_clauses)} WHERE id = ? AND user_id = ?", values)

        log_sync_event(
            "attribute_update",
            f"Updated {', '.join(filtered.keys())} from {source} (rev {new_rev})",
            item_id=item_id,
            marketplace_id=None if source == "app" else source,
            details={"source": source, "fields": filtered, "revision": new_rev},
            db_path=db_path,
            user_id=uid,
        )

        sync_item_across_enabled_marketplaces(item_id, reason=f"attr_update_{source}", db_path=db_path, user_id=uid)
    elif has_folder_update:
        conn.execute(
            "UPDATE items SET folder_id = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (folder_val, now, item_id, uid),
        )
    updated_row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    return row_to_dict(updated_row)


def simulate_external_marketplace_edit(
    item_id: str,
    marketplace_id: str,
    updates: Dict[str, Any],
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """QA/Debug Mode only: simulate an external edit made on a marketplace so the poller picks it up."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    owner_row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not owner_row:
        raise ValueError(f"Item not found: {item_id}")
    mp = get_user_marketplace(marketplace_id, db_path=db_path, user_id=uid)
    if not mp or not mp["enabled"]:
        raise ValueError(f"Marketplace {marketplace_id} is not enabled. Enable the marketplace first.")
    listing = conn.execute(
        "SELECT * FROM item_marketplace_listings WHERE item_id = ? AND marketplace_id = ?",
        (item_id, marketplace_id),
    ).fetchone()
    if not listing:
        item_dict = row_to_dict(owner_row)
        init_snap = _snapshot_for_item(item_dict, marketplace_id, 0, float(item_dict["base_price"]))
        lid = f"lst-{marketplace_id}-{item_id}"
        conn.execute(
            """
            INSERT INTO item_marketplace_listings (
                id, item_id, marketplace_id, external_listing_id, status,
                pricing_mode, resolved_price, synced_quantity,
                synced_attribute_revision, last_fencing_token,
                listing_url, remote_snapshot_json, last_synced_at
            ) VALUES (?, ?, ?, '', 'not_listed', 'match_base', ?, 0, ?, 0, '', ?, ?)
            """,
            (lid, item_id, marketplace_id, float(item_dict["base_price"]), int(item_dict["attribute_revision"]), json.dumps(init_snap), time.time()),
        )
        listing = conn.execute("SELECT * FROM item_marketplace_listings WHERE id = ?", (lid,)).fetchone()

    snapshot = json.loads(listing["remote_snapshot_json"] or "{}")
    for key in ("title", "description", "condition", "finish_color", "brand", "model", "year"):
        if key in updates and updates[key] is not None:
            snapshot[key] = updates[key]
    snapshot["_external_dirty"] = True
    snapshot["_external_edited_at"] = time.time()

    conn.execute(
        "UPDATE item_marketplace_listings SET remote_snapshot_json = ? WHERE id = ?",
        (json.dumps(snapshot), listing["id"]),
    )
    log_sync_event(
        "external_marketplace_change_queued",
        f"QA simulated external edit queued on {marketplace_id}; awaiting poller sweep",
        item_id=item_id,
        marketplace_id=marketplace_id,
        details={"updates": updates},
        db_path=db_path,
        user_id=uid,
    )
    return {"queued": True, "snapshot": snapshot}


def poll_marketplaces_for_attribute_changes(
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Poll enabled marketplaces for the active user for external attribute changes and propagate them globally."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    now = time.time()
    enabled_mps = get_user_marketplaces(db_path=db_path, user_id=uid, enabled_only=True)
    detected: List[Dict[str, Any]] = []

    for mp in enabled_mps:
        mp_id = mp["id"]
        conn.execute(
            "UPDATE user_marketplaces SET last_polled_at = ? WHERE user_id = ? AND marketplace_id = ?",
            (now, uid, mp_id),
        )
        listings = conn.execute(
            """
            SELECT l.*
            FROM item_marketplace_listings l
            JOIN items i ON i.id = l.item_id
            WHERE i.user_id = ? AND l.marketplace_id = ? AND l.status != 'channel_disabled'
            """,
            (uid, mp_id),
        ).fetchall()
        for lst in listings:
            snapshot = json.loads(lst["remote_snapshot_json"] or "{}")
            if not snapshot.get("_external_dirty"):
                continue

            item_row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (lst["item_id"], uid)).fetchone()
            if not item_row:
                continue
            item = row_to_dict(item_row)
            diffs: Dict[str, Any] = {}
            for key in ("title", "description", "condition", "finish_color", "brand", "model", "year"):
                if key in snapshot and snapshot[key] != item[key]:
                    diffs[key] = snapshot[key]

            snapshot.pop("_external_dirty", None)
            conn.execute(
                "UPDATE item_marketplace_listings SET remote_snapshot_json = ? WHERE id = ?",
                (json.dumps(snapshot), lst["id"]),
            )
            if diffs:
                update_item_attributes(item["id"], diffs, source=mp_id, db_path=db_path, user_id=uid)
                detected.append(
                    {
                        "item_id": item["id"],
                        "source_marketplace": mp_id,
                        "propagated_fields": diffs,
                    }
                )

    return detected
