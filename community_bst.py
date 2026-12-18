"""Community Buy/Sell/Trade (Reddit Subreddits & Facebook BST Groups):
- Asynchronous background auto-discovery by category (live Reddit search + curated BST directory + FB Group links)
- Custom category-level and per-item Reddit/Facebook group management
- Formatted [WTS] post drafts + optional live Reddit OAuth2 submission (demo-item gated)
- Inbound DM / group-comment message ingestion & live Reddit inbox/comment polling
- Intelligent offer extraction + 1-click Accept Offer -> 60-min Paxos Cart Hold + payment & shipping prep
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from auth import get_active_user_id, user_scope
from db import get_app_settings, get_connection, log_sync_event, row_to_dict
from live_sync import _get_live_cred, is_demo_item
from marketplace_auth import _get_ssl_context
from marketplaces import calculate_marketplace_fees, get_user_marketplace
from paxos_consensus import (
    InsufficientInventoryError,
    ReservationStateError,
    release_cart_reservation,
    reserve_cart_item,
)
from pricing import resolve_all_marketplace_prices
from shipping_optimizer import compare_shipping_options, compute_boxed_dimensions

_REDDIT_USER_AGENT = "SellEverything-Crosslist/2.0 (by /u/selleverything)"

_DISCOVERY_LOCK = threading.Lock()
_INFLIGHT_DISCOVERIES: set[Tuple[str, str]] = set()

# Curated verified Buy/Sell/Trade communities by vertical keywords
_CURATED_BST_COMMUNITIES: List[Dict[str, Any]] = [
    {
        "keywords": ("guitar", "guitars", "electric guitar", "acoustic guitar", "bass", "basses", "amp", "amplifier", "amplifiers", "drums", "percussion", "musical", "instrument", "music gear"),
        "reddit": [
            {"name": "r/Gear4Sale", "handle": "r/Gear4Sale", "description": "Active community for buying, selling, and trading guitars, amps, pedals, and music gear.", "rules": "Use [WTS] [WTT] title tags and timestamped verification photos."},
            {"name": "r/letstradepedals", "handle": "r/letstradepedals", "description": "Guitar pedals & music gear trading/selling community with verified flair.", "rules": "Include [WTT]/[WTS], condition, and timestamped photo."},
            {"name": "r/Synths4Sale", "handle": "r/Synths4Sale", "description": "Synthesizers, drum machines, samplers, and studio hardware BST.", "rules": "Include [WTS]/[WTT], location, price, and handwritten timestamp."},
        ],
        "facebook": [
            {"name": "Musical Gear Buy / Sell / Trade (US)", "query": "guitar pedals music gear buy sell trade", "description": "Musician-run Facebook Buy/Sell/Trade group for guitars, amps, and pedals.", "rules": "Include asking price, location ZIP, and shipping availability."},
            {"name": "Guitar & Amp Gear Exchange", "query": "guitar amp exchange buy sell trade", "description": "Dedicated Facebook BST group for guitars, tube amps, and effects.", "rules": "No auctions; state PayPal G&S or local pickup terms."},
        ],
    },
    {
        "keywords": ("pedal", "pedals", "effects", "stompbox", "overdrive", "delay", "reverb", "fuzz"),
        "reddit": [
            {"name": "r/letstradepedals", "handle": "r/letstradepedals", "description": "Dedicated effects pedals trading & selling subreddit.", "rules": "Timestamped photo + [WTS]/[WTT] tag required."},
            {"name": "r/Gear4Sale", "handle": "r/Gear4Sale", "description": "Broad guitar/pedal/studio gear buy/sell/trade subreddit.", "rules": "Include [WTS], location, and asking price."},
        ],
        "facebook": [
            {"name": "Guitar Pedals Buy / Sell / Trade", "query": "guitar pedals buy sell trade", "description": "Effects pedal BST group for boutique and vintage stompboxes.", "rules": "Post clear photos, price, and PayPal G&S info."},
        ],
    },
    {
        "keywords": ("synth", "synths", "synthesizer", "keyboard", "keyboards", "eurorack", "modular", "pro audio", "studio", "microphone", "audio", "dj", "headphones", "headphone"),
        "reddit": [
            {"name": "r/Synths4Sale", "handle": "r/Synths4Sale", "description": "Synthesizers, Eurorack modules, grooveboxes, and studio hardware BST.", "rules": "Use [WTS] [US-XX] format with timestamped photos."},
            {"name": "r/AVexchange", "handle": "r/AVexchange", "description": "Audio, studio monitors, microphones, DACs, amps, and headphones BST.", "rules": "Use [WTS] [USA-XX] [H] Item [W] PayPal format."},
            {"name": "r/Gear4Sale", "handle": "r/Gear4Sale", "description": "General pro audio and music gear BST subreddit.", "rules": "Include [WTS] tag and asking price."},
        ],
        "facebook": [
            {"name": "Synthesizers & Modular Gear Buy/Sell/Trade", "query": "synthesizer eurorack studio gear buy sell trade", "description": "Facebook BST community for synths, samplers, and studio rack gear.", "rules": "State price, shipping cost, and PayPal G&S terms."},
        ],
    },
    {
        "keywords": ("video game", "video games", "gaming", "console", "nintendo", "playstation", "xbox", "switch", "retro", "game"),
        "reddit": [
            {"name": "r/GameSale", "handle": "r/GameSale", "description": "Premier Reddit marketplace for consoles, cartridges, discs, and gaming accessories.", "rules": "Use [USA-XX] [H] Item [W] PayPal format; all negotiations public in comments."},
            {"name": "r/gameswap", "handle": "r/gameswap", "description": "Video game swapping and trade community with confirmed trade flair.", "rules": "Use [USA] [H] ... [W] ... title format."},
            {"name": "r/hardwareswap", "handle": "r/hardwareswap", "description": "High-volume PC, console, and electronics BST subreddit.", "rules": "Handwritten timestamp photo with username & date required."},
        ],
        "facebook": [
            {"name": "Video Games & Consoles Buy/Sell/Trade", "query": "video games retro consoles buy sell trade", "description": "Facebook BST group for Nintendo, PlayStation, Xbox, and retro games.", "rules": "List CIB/loose condition, price, and shipping."},
        ],
    },
    {
        "keywords": ("sneaker", "sneakers", "shoes", "jordan", "nike", "yeezy", "footwear", "streetwear", "dunk"),
        "reddit": [
            {"name": "r/sneakermarket", "handle": "r/sneakermarket", "description": "Sneaker buy/sell/trade marketplace with tagged photo verification.", "rules": "Include [WTS], size, condition, price, and tagged photo."},
            {"name": "r/MaleFashionMarket", "handle": "r/MaleFashionMarket", "description": "Menswear, boots, sneakers, and designer apparel BST.", "rules": "Include [SELL], brand, size, and asking price."},
        ],
        "facebook": [
            {"name": "Sneakers & Streetwear Buy/Sell/Trade", "query": "sneakers streetwear buy sell trade", "description": "Facebook BST group for deadstock and gently used sneakers & streetwear.", "rules": "Include size, box condition, tagged photo, and price."},
        ],
    },
    {
        "keywords": ("clothing", "apparel", "fashion", "designer", "vintage", "jacket", "shirt", "hoodie", "handbag", "bag", "luxury", "menswear", "womenswear", "dress"),
        "reddit": [
            {"name": "r/MaleFashionMarket", "handle": "r/MaleFashionMarket", "description": "Curated menswear, denim, outerwear, and footwear buy/sell/trade.", "rules": "Include [SELL], sizing measurements, condition, and price."},
            {"name": "r/wardrobepurge", "handle": "r/wardrobepurge", "description": "Apparel, shoes, and accessories buy/sell community.", "rules": "Include verification photo, sizes, and shipping details."},
        ],
        "facebook": [
            {"name": "Designer & Vintage Clothing Buy/Sell/Trade", "query": "designer vintage clothing fashion buy sell trade", "description": "Facebook BST group for designer apparel, handbags, and vintage pieces.", "rules": "Include brand, measurements, condition, and price."},
        ],
    },
    {
        "keywords": ("fitness", "gym", "weights", "dumbbell", "kettlebell", "treadmill", "bike", "cycling", "outdoor", "camping", "hiking", "sports"),
        "reddit": [
            {"name": "r/GearTrade", "handle": "r/GearTrade", "description": "Outdoor, fitness, hiking, and technical gear buy/sell/trade.", "rules": "Use [WTS] + weight/specs + verification photo."},
            {"name": "r/BikeShop", "handle": "r/BikeShop", "description": "Bicycles, cycling frames, and components BST.", "rules": "Use [WTS] [USA-XX] format with asking price."},
        ],
        "facebook": [
            {"name": "Home Gym & Fitness Equipment Buy/Sell/Trade", "query": "home gym fitness equipment buy sell trade", "description": "Local and regional Facebook BST group for weights, racks, and cardio gear.", "rules": "List pickup ZIP, dimensions/weight, and price."},
        ],
    },
    {
        "keywords": ("computer", "pc", "gpu", "laptop", "apple", "macbook", "iphone", "ipad", "electronics", "keyboard", "mechanical", "hardware", "tech"),
        "reddit": [
            {"name": "r/hardwareswap", "handle": "r/hardwareswap", "description": "Largest Reddit PC hardware and electronics BST community.", "rules": "Use [USA-XX] [H] Item [W] PayPal; timestamped photos required."},
            {"name": "r/appleswap", "handle": "r/appleswap", "description": "Apple MacBooks, iPhones, iPads, and accessories BST.", "rules": "Include battery health/specs, [USA-XX] tag, and timestamps."},
            {"name": "r/mechmarket", "handle": "r/mechmarket", "description": "Mechanical keyboards, keycaps, switches, and desk gear BST.", "rules": "Use [US-XX] [H] ... [W] PayPal with timestamps."},
        ],
        "facebook": [
            {"name": "PC Hardware & Tech Buy/Sell/Trade", "query": "pc hardware electronics buy sell trade", "description": "Facebook BST group for GPUs, laptops, and electronics.", "rules": "Include specs, timestamp photo, and price."},
        ],
    },
    {
        "keywords": ("camera", "lens", "photography", "canon", "sony", "nikon", "fuji", "leica", "video"),
        "reddit": [
            {"name": "r/photomarket", "handle": "r/photomarket", "description": "Cameras, lenses, lighting, and film photography BST.", "rules": "Use [S] [USA-XX] title tag with timestamped photos."},
        ],
        "facebook": [
            {"name": "Camera & Lens Gear Buy/Sell/Trade", "query": "camera lens photography gear buy sell trade", "description": "Facebook BST group for mirrorless, DSLR, film cameras, and lenses.", "rules": "Include shutter count/glass condition and PayPal G&S price."},
        ],
    },
    {
        "keywords": ("watch", "watches", "rolex", "seiko", "omega", "edc", "knife", "jewelry", "accessories"),
        "reddit": [
            {"name": "r/Watchexchange", "handle": "r/Watchexchange", "description": "Verified watch buy/sell/trade marketplace.", "rules": "Include [WTS], reference number, timestamp, and price."},
            {"name": "r/EDCexchange", "handle": "r/EDCexchange", "description": "Everyday carry, flashlights, pens, wallets, and accessories BST.", "rules": "Use [WTS] + letter grade condition + timestamp."},
        ],
        "facebook": [
            {"name": "Watches & Accessories Buy/Sell/Trade", "query": "watches buy sell trade exchange", "description": "Collector Facebook BST group for watches and luxury accessories.", "rules": "Include reference, box/papers status, timestamp, and price."},
        ],
    },
    {
        "keywords": ("vinyl", "record", "records", "card", "cards", "pokemon", "magic", "mtg", "collectible", "collectibles", "comic", "comics", "toy", "lego"),
        "reddit": [
            {"name": "r/VinylCollectors", "handle": "r/VinylCollectors", "description": "Vinyl records buy/sell/trade community with grading standards.", "rules": "Use [For Sale] with Discogs grading and shipping cost."},
            {"name": "r/pkmntcgtrades", "handle": "r/pkmntcgtrades", "description": "Pokemon TCG singles and sealed products buy/sell/trade.", "rules": "Use [US,US] [H] ... [W] PayPal with timestamps."},
        ],
        "facebook": [
            {"name": "Collectibles, Vinyl & Trading Cards Buy/Sell/Trade", "query": "collectibles vinyl trading cards buy sell trade", "description": "Facebook BST group for collectibles, vinyl, and cards.", "rules": "Include grading/condition, timestamp, and shipped price."},
        ],
    },
]

_BST_SUBREDDIT_RE = re.compile(
    r"(trade|sale|swap|exchange|market|bst|classified|4sale|forsale|sell|purge|shop|gear)",
    flags=re.IGNORECASE,
)

# Complete 3-digit USPS ZIP prefix -> 2-letter US State / Territory ranges
_ZIP3_STATE_RANGES: List[Tuple[int, int, str]] = [
    (6, 9, "PR"),
    (10, 27, "MA"),
    (28, 29, "RI"),
    (30, 38, "NH"),
    (39, 49, "ME"),
    (50, 59, "VT"),
    (60, 69, "CT"),
    (70, 89, "NJ"),
    (100, 149, "NY"),
    (150, 196, "PA"),
    (197, 199, "DE"),
    (200, 200, "DC"),
    (201, 201, "VA"),
    (202, 205, "DC"),
    (206, 219, "MD"),
    (220, 246, "VA"),
    (247, 268, "WV"),
    (270, 289, "NC"),
    (290, 299, "SC"),
    (300, 319, "GA"),
    (320, 349, "FL"),
    (350, 369, "AL"),
    (370, 385, "TN"),
    (386, 397, "MS"),
    (398, 399, "GA"),
    (400, 427, "KY"),
    (430, 459, "OH"),
    (460, 479, "IN"),
    (480, 499, "MI"),
    (500, 528, "IA"),
    (530, 549, "WI"),
    (550, 567, "MN"),
    (570, 577, "SD"),
    (580, 588, "ND"),
    (590, 599, "MT"),
    (600, 629, "IL"),
    (630, 658, "MO"),
    (660, 679, "KS"),
    (680, 693, "NE"),
    (700, 714, "LA"),
    (716, 729, "AR"),
    (730, 731, "OK"),
    (733, 733, "TX"),
    (734, 749, "OK"),
    (750, 799, "TX"),
    (800, 816, "CO"),
    (820, 831, "WY"),
    (832, 838, "ID"),
    (840, 847, "UT"),
    (850, 865, "AZ"),
    (870, 884, "NM"),
    (885, 885, "TX"),
    (889, 898, "NV"),
    (900, 961, "CA"),
    (967, 968, "HI"),
    (970, 979, "OR"),
    (980, 994, "WA"),
    (995, 999, "AK"),
]


def _zip_to_us_state(zip_code: str) -> str:
    digits = "".join(ch for ch in str(zip_code or "") if ch.isdigit())
    if len(digits) < 3:
        return "US"
    z3 = int(digits[:3])
    for lo, hi, st in _ZIP3_STATE_RANGES:
        if lo <= z3 <= hi:
            return st
    return "US"


def normalize_reddit_handle(raw: str) -> str:
    """Normalize subreddit input ('Gear4Sale', '/r/Gear4Sale/', full URL) to 'r/Gear4Sale'."""
    val = str(raw or "").strip()
    if not val:
        return ""
    m = re.search(r"reddit\.com/r/([A-Za-z0-9_]{2,32})", val, flags=re.IGNORECASE)
    if m:
        return f"r/{m.group(1)}"
    val = re.sub(r"^/?r/", "", val, flags=re.IGNORECASE).strip("/ ")
    val = re.sub(r"[^A-Za-z0-9_]", "", val)[:32]
    return f"r/{val}" if val else ""


def normalize_facebook_group_url(raw: str) -> str:
    """Normalize Facebook Group URL or slug/ID to a safe https://www.facebook.com/groups/... URL."""
    val = str(raw or "").strip()
    if not val:
        return ""
    if val.lower().startswith(("javascript:", "data:", "vbscript:")):
        raise ValueError("Invalid Facebook Group URL scheme.")
    if val.startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(val)
        host = (parsed.hostname or "").lower()
        if not (host == "facebook.com" or host.endswith(".facebook.com") or host == "fb.com"):
            raise ValueError("Facebook Group URL must be on facebook.com.")
        return val
    slug = re.sub(r"^/?groups/", "", val, flags=re.IGNORECASE).strip("/ ")
    if not slug:
        return "https://www.facebook.com/groups/feed/"
    return f"https://www.facebook.com/groups/{urllib.parse.quote(slug, safe='')}/"


def _search_reddit_subreddits_live(category: str, timeout: float = 5.0) -> List[Dict[str, Any]]:
    """Query Reddit's public JSON subreddit search API for buy/sell/trade communities matching a category."""
    if os.environ.get("COMMUNITY_DISCOVERY_OFFLINE") == "1":
        return []
    clean_cat = re.sub(r"[^A-Za-z0-9\s]+", " ", str(category or "")).strip()
    if not clean_cat:
        return []
    found: Dict[str, Dict[str, Any]] = {}
    queries = (f"{clean_cat} buy sell trade", f"{clean_cat} swap exchange")
    for q in queries:
        url = (
            "https://www.reddit.com/subreddits/search.json?"
            + urllib.parse.urlencode({"q": q, "limit": 8, "sort": "relevance"})
        )
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": _REDDIT_USER_AGENT,
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_get_ssl_context()) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
            children = (data.get("data") or {}).get("children") or []
            for ch in children:
                sub = ch.get("data") or {}
                if sub.get("over18"):
                    continue
                disp = str(sub.get("display_name") or "").strip()
                title = str(sub.get("title") or "").strip()
                desc = str(sub.get("public_description") or "").strip()
                if not disp:
                    continue
                combined = f"{disp} {title} {desc}"
                if not _BST_SUBREDDIT_RE.search(combined):
                    continue
                handle = f"r/{disp}"
                key = handle.lower()
                if key not in found:
                    found[key] = {
                        "name": handle,
                        "handle_or_url": handle,
                        "description": (desc or title or f"Reddit BST community {handle}")[:240],
                        "member_count": int(sub.get("subscribers") or 0),
                        "posting_rules": "Check subreddit sidebar for [WTS]/timestamp rules before posting.",
                        "source": "auto_discovered",
                    }
        except Exception:
            continue
    return list(found.values())[:6]


def _curated_matches_for_category(category: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Return curated Reddit BST subreddits & honest Facebook BST Group search suggestions for a category."""
    cat_low = str(category or "").strip().lower()
    cat_tokens = set(re.findall(r"[a-z0-9]+", cat_low))
    reddit_out: Dict[str, Dict[str, Any]] = {}
    fb_search_out: Dict[str, Dict[str, Any]] = {}

    for entry in _CURATED_BST_COMMUNITIES:
        matched = False
        for kw in entry["keywords"]:
            if kw in cat_low or (len(kw) >= 3 and kw in cat_tokens):
                matched = True
                break
        if not matched:
            continue
        for r in entry["reddit"]:
            k = r["handle"].lower()
            if k not in reddit_out:
                reddit_out[k] = {
                    "name": r["name"],
                    "handle_or_url": r["handle"],
                    "description": r["description"],
                    "member_count": 0,
                    "posting_rules": r["rules"],
                    "source": "curated",
                }
        for fb in entry["facebook"]:
            url = (
                "https://www.facebook.com/groups/search/groups/?"
                + urllib.parse.urlencode({"q": fb["query"]})
            )
            k = fb["name"].lower()
            if k not in fb_search_out:
                fb_search_out[k] = {
                    "category": str(category or "").strip(),
                    "name": fb["name"],
                    "search_url": url,
                    "description": fb["description"],
                    "posting_rules": fb["rules"],
                }

    clean_label = str(category or "General").strip() or "General"
    if not fb_search_out:
        search_url = (
            "https://www.facebook.com/groups/search/groups/?"
            + urllib.parse.urlencode({"q": f"{clean_label} buy sell trade"})
        )
        fb_search_out[f"{clean_label.lower()}-bst"] = {
            "category": clean_label,
            "name": f"Search Facebook for '{clean_label} Buy / Sell / Trade' groups",
            "search_url": search_url,
            "description": f"Facebook provides no public group discovery API. Open this search, join your preferred {clean_label} BST group, and paste its exact group URL under Add Custom Group.",
            "posting_rules": "Include asking price, photos, condition, and PayPal G&S / local pickup terms.",
        }
    return list(reddit_out.values()), list(fb_search_out.values())


def discover_communities_for_category(
    category: str,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
    job_id: Optional[str] = None,
    allow_live_reddit_search: bool = True,
) -> Dict[str, Any]:
    """Synchronously run Reddit BST subreddit discovery & prepare Facebook group search suggestions."""
    uid = get_active_user_id(user_id)
    clean_cat = str(category or "").strip()
    if not clean_cat:
        raise ValueError("Category name is required for community discovery.")

    conn = get_connection(db_path)
    now = time.time()
    jid = job_id or f"cjob-{uuid.uuid4().hex[:10]}"
    existing_job = conn.execute(
        "SELECT id FROM community_discovery_jobs WHERE id = ? AND user_id = ?",
        (jid, uid),
    ).fetchone()
    if existing_job:
        conn.execute(
            "UPDATE community_discovery_jobs SET status = 'running' WHERE id = ? AND user_id = ?",
            (jid, uid),
        )
    else:
        conn.execute(
            """
            INSERT INTO community_discovery_jobs (id, user_id, category, status, started_at)
            VALUES (?, ?, ?, 'running', ?)
            """,
            (jid, uid, clean_cat, now),
        )

    try:
        curated_reddit, fb_search_links = _curated_matches_for_category(clean_cat)
        live_reddit = _search_reddit_subreddits_live(clean_cat) if allow_live_reddit_search else []

        # Merge live Reddit results + curated Reddit results deduplicated by normalized handle
        merged_reddit: Dict[str, Dict[str, Any]] = {}
        for rec in (*live_reddit, *curated_reddit):
            handle = normalize_reddit_handle(rec["handle_or_url"])
            if not handle:
                continue
            key = handle.lower()
            if key not in merged_reddit:
                merged_reddit[key] = {**rec, "handle_or_url": handle, "name": handle}
            elif rec.get("member_count", 0) > merged_reddit[key].get("member_count", 0):
                merged_reddit[key]["member_count"] = rec["member_count"]

        reddit_inserted = 0
        for rec in merged_reddit.values():
            gid = f"cgrp-{uuid.uuid4().hex[:10]}"
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO community_groups (
                    id, user_id, platform, scope_type, category, item_id, item_id_key,
                    name, handle_or_url, description, member_count, posting_rules, source, enabled, created_at
                ) VALUES (?, ?, 'reddit', 'category', ?, NULL, '', ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    gid,
                    uid,
                    clean_cat,
                    rec["name"],
                    rec["handle_or_url"],
                    rec.get("description") or "",
                    int(rec.get("member_count") or 0),
                    rec.get("posting_rules") or "",
                    rec.get("source") or "auto_discovered",
                    now,
                ),
            )
            if cur.rowcount > 0:
                reddit_inserted += 1

        # Never insert fake facebook.com/groups/search/ URLs into community_groups!
        # Facebook group search links are returned honestly as fb_search_links for the user to join & add exact URLs.
        total_reddit = len(merged_reddit)
        total_fb_searches = len(fb_search_links)
        done_ts = time.time()
        msg = (
            f"Discovered {total_reddit} Reddit BST subreddit(s) for '{clean_cat}' "
            f"(+ {total_fb_searches} Facebook Group search link(s) — add exact FB group URLs as Custom Groups)."
        )
        conn.execute(
            """
            UPDATE community_discovery_jobs
            SET status = 'completed', reddit_found = ?, facebook_found = ?, message = ?, completed_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (total_reddit, total_fb_searches, msg, done_ts, jid, uid),
        )
        log_sync_event(
            "community_discovery_completed",
            msg,
            details={
                "job_id": jid,
                "category": clean_cat,
                "reddit_found": total_reddit,
                "facebook_search_links": total_fb_searches,
                "reddit_new": reddit_inserted,
            },
            db_path=db_path,
            user_id=uid,
        )
        return {
            "job_id": jid,
            "category": clean_cat,
            "status": "completed",
            "reddit_found": total_reddit,
            "facebook_found": total_fb_searches,
            "reddit_new": reddit_inserted,
            "facebook_new": 0,
            "fb_search_links": fb_search_links,
            "message": msg,
        }
    except Exception as exc:
        conn.execute(
            """
            UPDATE community_discovery_jobs
            SET status = 'error', message = ?, completed_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (str(exc)[:300], time.time(), jid, uid),
        )
        return {"job_id": jid, "category": clean_cat, "status": "error", "error": str(exc)}


def trigger_category_discovery_async(
    category: str,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """Queue asynchronous background discovery of Reddit & Facebook BST groups for a category."""
    uid = get_active_user_id(user_id)
    clean_cat = str(category or "").strip()
    if not clean_cat:
        return {"queued": False, "reason": "empty_category"}

    conn = get_connection(db_path)
    if not force:
        existing_cnt = int(
            conn.execute(
                """
                SELECT COUNT(*) AS c FROM community_groups
                WHERE user_id = ? AND scope_type = 'category' AND LOWER(category) = LOWER(?)
                """,
                (uid, clean_cat),
            ).fetchone()["c"]
        )
        if existing_cnt > 0:
            return {"queued": False, "reason": "already_discovered", "category": clean_cat, "existing_count": existing_cnt}

    key = (uid, clean_cat.lower())
    with _DISCOVERY_LOCK:
        if key in _INFLIGHT_DISCOVERIES:
            return {"queued": False, "reason": "already_in_progress", "category": clean_cat}
        _INFLIGHT_DISCOVERIES.add(key)

    jid = f"cjob-{uuid.uuid4().hex[:10]}"
    conn.execute(
        """
        INSERT INTO community_discovery_jobs (id, user_id, category, status, message, started_at)
        VALUES (?, ?, ?, 'queued', ?, ?)
        """,
        (jid, uid, clean_cat, f"Discovering Reddit & Facebook BST groups for '{clean_cat}' in background...", time.time()),
    )

    def _worker() -> None:
        try:
            with user_scope(uid):
                discover_communities_for_category(clean_cat, db_path=db_path, user_id=uid, job_id=jid)
        except Exception:
            pass
        finally:
            with _DISCOVERY_LOCK:
                _INFLIGHT_DISCOVERIES.discard(key)

    t = threading.Thread(target=_worker, name=f"bst-discover-{clean_cat[:20]}", daemon=True)
    t.start()
    return {"queued": True, "job_id": jid, "category": clean_cat, "status": "queued"}


def add_custom_community_group(
    payload: Dict[str, Any],
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Add a custom Reddit subreddit or Facebook BST Group attached to either a category or a specific item."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)

    platform = str(payload.get("platform") or "").strip().lower()
    if platform in ("fb", "facebook", "facebook_groups"):
        platform = "facebook_group"
    elif platform in ("reddit_bst", "subreddit"):
        platform = "reddit"
    if platform not in ("reddit", "facebook_group"):
        raise ValueError("platform must be 'reddit' or 'facebook_group'.")

    scope_type = str(payload.get("scope_type") or "").strip().lower()
    item_id = str(payload.get("item_id") or "").strip() or None
    category = str(payload.get("category") or "").strip()
    if not scope_type:
        scope_type = "item" if item_id else "category"
    if scope_type not in ("category", "item"):
        raise ValueError("scope_type must be 'category' or 'item'.")

    if scope_type == "item":
        if not item_id:
            raise ValueError("item_id is required when adding a custom group to an individual item.")
        irow = conn.execute("SELECT id, category, title FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
        if not irow:
            raise LookupError(f"Item {item_id} not found.")
        category = category or str(irow["category"] or "")
    else:
        item_id = None
        if not category:
            raise ValueError("category is required when adding a custom group to a category.")

    raw_target = str(payload.get("handle_or_url") or payload.get("url") or payload.get("handle") or "").strip()
    if not raw_target:
        raise ValueError("Subreddit handle (e.g. r/Gear4Sale) or Facebook Group URL is required.")

    if platform == "reddit":
        handle_or_url = normalize_reddit_handle(raw_target)
        if not handle_or_url:
            raise ValueError("Enter a valid Reddit subreddit name or URL (e.g. r/Gear4Sale).")
        name = str(payload.get("name") or handle_or_url).strip()[:100]
    else:
        handle_or_url = normalize_facebook_group_url(raw_target)
        name = str(payload.get("name") or "").strip()[:100]
        if not name:
            # Derive readable name from slug if omitted
            m_slug = re.search(r"/groups/([^/?#]+)", handle_or_url)
            name = (urllib.parse.unquote(m_slug.group(1)).replace("-", " ").replace("_", " ").title() if m_slug else "Custom Facebook BST Group")

    desc = str(payload.get("description") or "").strip()[:300]
    rules = str(payload.get("posting_rules") or "").strip()[:300]
    now = time.time()
    gid = f"cgrp-{uuid.uuid4().hex[:10]}"
    item_id_key = item_id or ""

    existing = conn.execute(
        """
        SELECT * FROM community_groups
        WHERE user_id = ? AND platform = ? AND scope_type = ? AND category = ? AND item_id_key = ? AND handle_or_url = ?
        """,
        (uid, platform, scope_type, category, item_id_key, handle_or_url),
    ).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE community_groups
            SET name = ?, description = ?, posting_rules = ?, enabled = 1, source = 'custom'
            WHERE id = ? AND user_id = ?
            """,
            (name, desc or existing["description"], rules or existing["posting_rules"], existing["id"], uid),
        )
        return row_to_dict(conn.execute("SELECT * FROM community_groups WHERE id = ? AND user_id = ?", (existing["id"], uid)).fetchone())

    conn.execute(
        """
        INSERT INTO community_groups (
            id, user_id, platform, scope_type, category, item_id, item_id_key,
            name, handle_or_url, description, member_count, posting_rules, source, enabled, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 'custom', 1, ?)
        """,
        (gid, uid, platform, scope_type, category, item_id, item_id_key, name, handle_or_url, desc, rules, now),
    )
    log_sync_event(
        "community_group_added",
        f"Added custom {platform} group '{name}' ({handle_or_url}) to {scope_type} '{item_id or category}'.",
        item_id=item_id,
        marketplace_id="reddit_bst" if platform == "reddit" else "facebook_groups",
        db_path=db_path,
        user_id=uid,
    )
    return row_to_dict(conn.execute("SELECT * FROM community_groups WHERE id = ? AND user_id = ?", (gid, uid)).fetchone())


def update_community_group(
    group_id: str,
    payload: Dict[str, Any],
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Update enabled state, name, or posting rules for a community group."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    row = conn.execute("SELECT * FROM community_groups WHERE id = ? AND user_id = ?", (group_id, uid)).fetchone()
    if not row:
        raise LookupError(f"Community group {group_id} not found.")
    updates: List[str] = []
    params: List[Any] = []
    if "enabled" in payload:
        updates.append("enabled = ?")
        params.append(1 if payload["enabled"] else 0)
    if "name" in payload and str(payload["name"]).strip():
        updates.append("name = ?")
        params.append(str(payload["name"]).strip()[:100])
    if "posting_rules" in payload:
        updates.append("posting_rules = ?")
        params.append(str(payload["posting_rules"] or "").strip()[:300])
    if updates:
        params.extend([group_id, uid])
        conn.execute(f"UPDATE community_groups SET {', '.join(updates)} WHERE id = ? AND user_id = ?", params)
    return row_to_dict(conn.execute("SELECT * FROM community_groups WHERE id = ? AND user_id = ?", (group_id, uid)).fetchone())


def delete_community_group(
    group_id: str,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    row = conn.execute("SELECT * FROM community_groups WHERE id = ? AND user_id = ?", (group_id, uid)).fetchone()
    if not row:
        raise LookupError(f"Community group {group_id} not found.")
    conn.execute("DELETE FROM community_groups WHERE id = ? AND user_id = ?", (group_id, uid))
    return {"deleted": True, "id": group_id}


def list_community_groups_for_item(
    item_id: str,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return all enabled community groups targeting either this specific item or its category."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    irow = conn.execute("SELECT id, category FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not irow:
        raise LookupError(f"Item {item_id} not found.")
    cat = str(irow["category"] or "").strip()
    rows = conn.execute(
        """
        SELECT * FROM community_groups
        WHERE user_id = ? AND enabled = 1
          AND (
              (scope_type = 'item' AND item_id = ?)
              OR (scope_type = 'category' AND LOWER(category) = LOWER(?))
          )
        ORDER BY CASE WHEN scope_type = 'item' THEN 0 ELSE 1 END, platform ASC, name ASC
        """,
        (uid, item_id, cat),
    ).fetchall()
    return [row_to_dict(r) for r in rows]


def build_community_post_draft(
    item: Dict[str, Any],
    group: Dict[str, Any],
    price: float,
    origin_zip: str = "",
    timestamp_photo_url: str = "",
) -> Dict[str, Any]:
    """Generate a channel-formatted Reddit [WTS] or Facebook BST Group post draft + quick submit URL."""
    from inventory_ops import _strip_html_plain

    clean_desc = _strip_html_plain(item.get("description") or item["title"])
    zip_val = str(origin_zip or item.get("origin_zip") or "37203").strip()
    state_code = _zip_to_us_state(zip_val)
    boxed = compute_boxed_dimensions(
        float(item.get("weight_lbs") or 5.0),
        float(item.get("length_in") or 12.0),
        float(item.get("width_in") or 10.0),
        float(item.get("height_in") or 6.0),
    )
    ts_url = str(timestamp_photo_url or "").strip()
    ts_line = (
        f"**Timestamp Photo:** {ts_url}"
        if ts_url.startswith(("http://", "https://"))
        else "**Timestamp Photo:** [Add your handwritten username + date photo link here]"
    )
    platform = group["platform"]
    if platform == "reddit":
        sub_name = re.sub(r"^r/", "", str(group["handle_or_url"]), flags=re.IGNORECASE)
        post_title = f"[WTS] [US-{state_code}] [H] {item['title']} [W] ${price:.0f} PayPal G&S"[:295]
        post_body = (
            f"**{item['title']}**\n\n"
            f"- **Price:** ${price:.2f} (PayPal Goods & Services)\n"
            f"- **Condition:** {item.get('condition') or 'Used'}\n"
            f"- **Brand / Model:** {item.get('brand') or ''} {item.get('model') or ''}\n"
            f"- **Location:** ZIP {zip_val} (US-{state_code})\n"
            f"- **Boxed Shipping Specs:** {boxed['weight_lbs']:g} lbs ({boxed['length_in']}x{boxed['width_in']}x{boxed['height_in']}\")\n"
            f"- **SKU Ref:** `{item['sku']}`\n\n"
            f"{clean_desc}\n\n"
            f"{ts_line}\n\n"
            "Please comment before PM/chat. Thanks!"
        )
        submit_url = (
            f"https://www.reddit.com/r/{urllib.parse.quote(sub_name, safe='')}/submit?"
            + urllib.parse.urlencode({"selftext": "true", "title": post_title, "text": post_body})
        )
    else:
        post_title = f"{item['title']} — ${price:.0f}"
        post_body = (
            f"FOR SALE: {item['title']}\n"
            f"Price: ${price:.2f} (Local pickup near {zip_val} or insured shipping via PayPal G&S)\n"
            f"Condition: {item.get('condition') or 'Used'}\n"
            f"Brand / Model: {item.get('brand') or ''} {item.get('model') or ''}\n\n"
            f"{clean_desc}\n\n"
            f"Ref SKU: {item['sku']}\n"
            "Comment or DM with your offer or ZIP code for a quick shipping quote!"
        )
        submit_url = str(group["handle_or_url"])

    return {
        "platform": platform,
        "group_id": group["id"],
        "group_name": group["name"],
        "handle_or_url": group["handle_or_url"],
        "post_title": post_title,
        "post_body": post_body,
        "submit_url": submit_url,
        "price": round(float(price), 2),
    }


def create_or_publish_community_post(
    item_id: str,
    group_id: str,
    payload: Optional[Dict[str, Any]] = None,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a tracked community post (draft, linked live URL, or live Reddit API submit)."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    body = payload or {}

    irow = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not irow:
        raise LookupError(f"Item {item_id} not found.")
    item = row_to_dict(irow)

    grow = conn.execute("SELECT * FROM community_groups WHERE id = ? AND user_id = ?", (group_id, uid)).fetchone()
    if not grow:
        raise LookupError(f"Community group {group_id} not found.")
    group = row_to_dict(grow)

    mp_id = "reddit_bst" if group["platform"] == "reddit" else "facebook_groups"
    resolved = resolve_all_marketplace_prices(item_id, db_path=db_path)
    price = float(body.get("price") or resolved.get(mp_id) or item["base_price"])
    app_cfg = get_app_settings(db_path=db_path, user_id=uid)
    ts_photo_url = str(body.get("timestamp_photo_url") or "").strip()
    if ts_photo_url and not ts_photo_url.startswith(("http://", "https://")):
        raise ValueError("timestamp_photo_url must start with http:// or https://")
    draft = build_community_post_draft(
        item,
        group,
        price,
        origin_zip=item.get("origin_zip") or app_cfg.get("origin_zip") or "",
        timestamp_photo_url=ts_photo_url,
    )

    post_title = str(body.get("post_title") or draft["post_title"]).strip()
    post_body = str(body.get("post_body") or draft["post_body"]).strip()
    ext_url = str(body.get("external_post_url") or "").strip()
    ext_id = str(body.get("external_post_id") or "").strip()
    submit_live = bool(body.get("submit_live", False))

    if ext_url and not ext_url.startswith(("http://", "https://")):
        raise ValueError("external_post_url must start with http:// or https://")

    status = "posted" if ext_url else "draft"
    posted_at: Optional[float] = time.time() if ext_url else None
    remote_result: Dict[str, Any] = {"submitted_live": False}

    if submit_live and group["platform"] == "reddit":
        if is_demo_item(item_id=item_id, sku=item["sku"], db_path=db_path):
            raise PermissionError(
                f"Demo item '{item['title']}' (is_demo=True) is strictly blocked from posting live to Reddit."
            )
        if "[Add your handwritten username" in post_body:
            raise ValueError(
                "Add a valid timestamped photo URL (e.g. Imgur link showing handwritten username + today's date) "
                "before submitting live to Reddit so AutoModerator does not immediately remove your post."
            )
        cred = _get_live_cred("reddit_bst", db_path=db_path)
        if not cred:
            raise PermissionError(
                "Authenticate Reddit BST (OAuth2) on the Channels tab to auto-submit posts, or use 'Open Reddit Submit' to post in your browser."
            )
        sub_name = re.sub(r"^r/", "", str(group["handle_or_url"]), flags=re.IGNORECASE)
        form = urllib.parse.urlencode(
            {
                "api_type": "json",
                "kind": "self",
                "sr": sub_name,
                "title": post_title[:300],
                "text": post_body,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://oauth.reddit.com/api/submit",
            method="POST",
            headers={
                "Authorization": f"Bearer {cred['access_token']}",
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "User-Agent": _REDDIT_USER_AGENT,
            },
            data=form,
        )
        with urllib.request.urlopen(req, timeout=15.0, context=_get_ssl_context()) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        j = parsed.get("json") or {}
        errs = j.get("errors") or []
        if errs:
            raise ValueError(f"Reddit rejected post submission: {errs}")
        pdata = j.get("data") or {}
        ext_id = str(pdata.get("name") or pdata.get("id") or "")
        ext_url = str(pdata.get("url") or (f"https://www.reddit.com/comments/{pdata.get('id')}/" if pdata.get("id") else ""))
        status = "posted"
        posted_at = time.time()
        remote_result = {"submitted_live": True, "external_post_id": ext_id, "external_post_url": ext_url}

    if ext_url and not ext_id and group["platform"] == "reddit":
        m_rid = re.search(r"/comments/([A-Za-z0-9]+)", ext_url)
        if m_rid:
            ext_id = f"t3_{m_rid.group(1)}"

    pid = f"cpost-{uuid.uuid4().hex[:10]}"
    now = time.time()
    conn.execute(
        """
        INSERT INTO community_posts (
            id, user_id, item_id, group_id, platform, external_post_id, external_post_url,
            post_title, post_body, status, posted_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (pid, uid, item_id, group_id, group["platform"], ext_id, ext_url, post_title, post_body, status, posted_at, now),
    )
    log_sync_event(
        "community_post_created",
        f"{'Published' if status == 'posted' else 'Prepared'} {group['platform']} post for {item['sku']} in {group['name']}.",
        item_id=item_id,
        marketplace_id=mp_id,
        details={"post_id": pid, "group_id": group_id, "status": status, "external_post_url": ext_url},
        db_path=db_path,
        user_id=uid,
    )
    saved = row_to_dict(conn.execute("SELECT * FROM community_posts WHERE id = ? AND user_id = ?", (pid, uid)).fetchone())
    return {
        "post": saved,
        "draft": draft,
        "remote_result": remote_result,
    }


def parse_offer_from_message(
    subject: str,
    body: str,
    asking_price: Optional[float] = None,
) -> Dict[str, Any]:
    """Detect whether an inbound community DM/comment contains a real purchase offer and extract the USD amount."""
    combined = f"{subject or ''}\n{body or ''}".strip()
    low = combined.lower()

    # 1. Explicit dollar sign amounts (e.g. "$180", "$1,250.00", "$45 shipped")
    dollar_matches = [
        float(m.group(1).replace(",", ""))
        for m in re.finditer(r"\$\s*(\d{1,5}(?:,\d{3})*(?:\.\d{1,2})?)", combined)
    ]
    valid_dollars = [v for v in dollar_matches if 1.0 <= v <= 50000.0]

    # 2. Contextual offer keywords without "$" — require >= $10 (or decimals / explicit "$") so phrases like
    #    "take 2 days" or "do 2 photos" are never misclassified as $2.00 offers.
    valid_kw_amounts: List[float] = []
    for m in re.finditer(
        r"\b(?:offer(?:ing)?|take|pay|do|give|bid|buy\s+(?:it\s+)?for)\s+(?:you\s+)?(\$?)\s*(\d{1,5}(?:,\d{3})*(?:\.\d{1,2})?)\b(?!\s*(?:days?|hours?|mins?|minutes?|weeks?|photos?|pics?|pictures?|times?|items?|units?))",
        low,
    ):
        has_dollar = bool(m.group(1))
        raw_num = m.group(2)
        val = float(raw_num.replace(",", ""))
        if 1.0 <= val <= 50000.0 and (has_dollar or "." in raw_num or val >= 10.0):
            valid_kw_amounts.append(val)

    # 3. Explicit full-price commitment only (do NOT misclassify casual "pm'd" / "interested" comments as offers!)
    buy_intent = bool(
        re.search(
            r"\b(i'?ll\s+take\s+it|ill\s+take\s+it|dibs|bin\b|buy\s+it\s+now|pay\s+asking|at\s+asking|i\s+want\s+to\s+buy\s+it)\b",
            low,
        )
    )

    detected_amount: Optional[float] = None
    if valid_kw_amounts:
        detected_amount = round(valid_kw_amounts[-1], 2)
    elif valid_dollars:
        detected_amount = round(valid_dollars[-1], 2)
    elif buy_intent and asking_price is not None and float(asking_price) > 0:
        detected_amount = round(float(asking_price), 2)

    is_offer = detected_amount is not None or buy_intent
    return {
        "is_offer": is_offer,
        "detected_offer_amount": detected_amount,
        "buy_intent": buy_intent,
    }


def _match_message_to_item(
    conn,
    uid: str,
    subject: str,
    body: str,
    explicit_item_id: Optional[str] = None,
    post_id: Optional[str] = None,
    external_post_id: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str], Optional[str]]:
    """Resolve (item_dict, resolved_post_id, resolved_group_id) for an inbound community message."""
    resolved_post_id = post_id
    resolved_group_id: Optional[str] = None

    if explicit_item_id:
        irow = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (explicit_item_id, uid)).fetchone()
        if irow:
            return row_to_dict(irow), resolved_post_id, resolved_group_id

    if post_id:
        prow = conn.execute("SELECT * FROM community_posts WHERE id = ? AND user_id = ?", (post_id, uid)).fetchone()
        if prow:
            resolved_group_id = prow["group_id"]
            irow = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (prow["item_id"], uid)).fetchone()
            if irow:
                return row_to_dict(irow), prow["id"], resolved_group_id

    if external_post_id:
        clean_ep = str(external_post_id).strip()
        prow = conn.execute(
            """
            SELECT * FROM community_posts
            WHERE user_id = ? AND (external_post_id = ? OR external_post_id = ? OR external_post_url LIKE ?)
            ORDER BY created_at DESC LIMIT 1
            """,
            (uid, clean_ep, f"t3_{clean_ep}", f"%{clean_ep}%"),
        ).fetchone()
        if prow:
            resolved_post_id = prow["id"]
            resolved_group_id = prow["group_id"]
            irow = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (prow["item_id"], uid)).fetchone()
            if irow:
                return row_to_dict(irow), resolved_post_id, resolved_group_id

    # Fallback: match SKU or fuzzy brand/model/title tokens in subject + body
    haystack = f"{subject or ''} {body or ''}".lower()
    items = [
        row_to_dict(r)
        for r in conn.execute("SELECT * FROM items WHERE user_id = ? ORDER BY updated_at DESC", (uid,)).fetchall()
    ]
    for it in items:
        sku_low = str(it.get("sku") or "").strip().lower()
        if sku_low and len(sku_low) >= 4 and sku_low in haystack:
            return it, resolved_post_id, resolved_group_id

    best_item: Optional[Dict[str, Any]] = None
    best_score = 0
    for it in items:
        tokens = [
            t
            for t in re.findall(r"[a-z0-9]{3,}", f"{it.get('brand', '')} {it.get('model', '')} {it.get('title', '')}".lower())
            if t not in ("test", "demo", "used", "very", "good", "mint", "with", "the", "and", "for")
        ]
        unique_toks = set(tokens)
        hits = sum(1 for t in unique_toks if t in haystack)
        if hits >= 2 and hits > best_score:
            best_score = hits
            best_item = it
    return best_item, resolved_post_id, resolved_group_id


def ingest_community_message(
    payload: Dict[str, Any],
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Idempotently ingest an inbound Reddit or Facebook Group/Messenger message and parse offers."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)

    platform = str(payload.get("platform") or "").strip().lower()
    if platform in ("fb", "facebook", "facebook_groups", "facebook_messenger"):
        platform = "facebook_group"
    elif platform in ("reddit_bst",):
        platform = "reddit"
    if platform not in ("reddit", "facebook_group"):
        raise ValueError("platform must be 'reddit' or 'facebook_group'.")

    source_type = str(payload.get("source_type") or "dm").strip().lower()
    if source_type not in ("dm", "group_comment", "post_reply"):
        source_type = "dm"

    sender_handle = str(payload.get("sender_handle") or payload.get("sender_name") or "buyer").strip()[:100]
    sender_name = str(payload.get("sender_name") or sender_handle).strip()[:100]
    subject = str(payload.get("subject") or "").strip()[:240]
    body = str(payload.get("body") or "").strip()
    if not body:
        raise ValueError("Message body is required.")

    thread_url = str(payload.get("thread_url") or "").strip()
    if thread_url and not thread_url.startswith(("http://", "https://")):
        thread_url = ""

    ext_msg_id = str(payload.get("external_message_id") or "").strip() or f"local-{uuid.uuid4().hex[:12]}"
    existing = conn.execute(
        "SELECT * FROM community_messages WHERE user_id = ? AND platform = ? AND external_message_id = ?",
        (uid, platform, ext_msg_id),
    ).fetchone()
    if existing:
        return {"ingested": False, "duplicate": True, "message": row_to_dict(existing)}

    matched_item, resolved_post_id, resolved_group_id = _match_message_to_item(
        conn,
        uid,
        subject=subject,
        body=body,
        explicit_item_id=str(payload.get("item_id") or "").strip() or None,
        post_id=str(payload.get("post_id") or "").strip() or None,
        external_post_id=str(payload.get("external_post_id") or "").strip(),
    )
    group_id = str(payload.get("group_id") or "").strip() or resolved_group_id
    if group_id:
        gcheck = conn.execute("SELECT id FROM community_groups WHERE id = ? AND user_id = ?", (group_id, uid)).fetchone()
        if not gcheck:
            group_id = None

    asking_price = float(matched_item["base_price"]) if matched_item else None
    parsed_offer = parse_offer_from_message(subject, body, asking_price=asking_price)
    explicit_offer_amt = payload.get("detected_offer_amount")
    if explicit_offer_amt not in (None, ""):
        try:
            parsed_offer["detected_offer_amount"] = round(float(explicit_offer_amt), 2)
            parsed_offer["is_offer"] = True
        except (TypeError, ValueError):
            pass

    now = time.time()
    received_at = float(payload.get("received_at") or now)
    mid = f"cmsg-{uuid.uuid4().hex[:10]}"
    conn.execute(
        """
        INSERT INTO community_messages (
            id, user_id, platform, source_type, external_message_id, group_id, post_id, item_id,
            sender_handle, sender_name, subject, body, thread_url,
            is_offer, detected_offer_amount, offer_currency, status, received_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'USD', 'unread', ?, ?)
        """,
        (
            mid,
            uid,
            platform,
            source_type,
            ext_msg_id,
            group_id,
            resolved_post_id,
            matched_item["id"] if matched_item else None,
            sender_handle,
            sender_name,
            subject,
            body,
            thread_url,
            1 if parsed_offer["is_offer"] else 0,
            parsed_offer["detected_offer_amount"],
            received_at,
            now,
        ),
    )

    if parsed_offer["is_offer"]:
        amt_str = f" (${parsed_offer['detected_offer_amount']:.2f})" if parsed_offer["detected_offer_amount"] else ""
        log_sync_event(
            "community_offer_received",
            f"Inbound {platform} offer{amt_str} from {sender_handle}"
            + (f" for {matched_item['sku']}" if matched_item else ""),
            item_id=matched_item["id"] if matched_item else None,
            marketplace_id="reddit_bst" if platform == "reddit" else "facebook_groups",
            details={"message_id": mid, "detected_offer_amount": parsed_offer["detected_offer_amount"]},
            db_path=db_path,
            user_id=uid,
        )

    saved = row_to_dict(conn.execute("SELECT * FROM community_messages WHERE id = ? AND user_id = ?", (mid, uid)).fetchone())
    return {"ingested": True, "duplicate": False, "message": saved}


def poll_reddit_bst_messages(
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Poll authenticated Reddit OAuth2 inbox (DMs + post replies) for inbound buyer messages & offers."""
    uid = get_active_user_id(user_id)
    cred = _get_live_cred("reddit_bst", db_path=db_path)
    if not cred:
        return {"polled": False, "ingested_count": 0, "reason": "reddit_not_authenticated"}

    headers = {
        "Authorization": f"Bearer {cred['access_token']}",
        "Accept": "application/json",
        "User-Agent": _REDDIT_USER_AGENT,
    }
    ingested: List[Dict[str, Any]] = []
    errors: List[str] = []

    try:
        req = urllib.request.Request("https://oauth.reddit.com/message/inbox?limit=25", headers=headers)
        with urllib.request.urlopen(req, timeout=12.0, context=_get_ssl_context()) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        children = ((json.loads(raw).get("data") or {}).get("children") or [])
        for ch in children:
            kind = str(ch.get("kind") or "")
            d = ch.get("data") or {}
            author = str(d.get("author") or "").strip()
            body_txt = str(d.get("body") or "").strip()
            if not body_txt or author.lower() in ("automoderator", "reddit", "[deleted]"):
                continue
            ext_id = str(d.get("name") or d.get("id") or "")
            if not ext_id:
                continue
            src_type = "post_reply" if (kind == "t1" or d.get("was_comment")) else "dm"
            ctx = str(d.get("context") or "").strip()
            t_url = (
                f"https://www.reddit.com{ctx}"
                if ctx.startswith("/")
                else f"https://www.reddit.com/message/messages/{d.get('id', '')}"
            )
            parent_post = ""
            m_p = re.search(r"/comments/([A-Za-z0-9]+)", ctx)
            if m_p:
                parent_post = f"t3_{m_p.group(1)}"
            res = ingest_community_message(
                {
                    "platform": "reddit",
                    "source_type": src_type,
                    "external_message_id": ext_id,
                    "external_post_id": parent_post,
                    "sender_handle": f"u/{author}" if author and not author.startswith("u/") else (author or "u/buyer"),
                    "sender_name": author,
                    "subject": str(d.get("link_title") or d.get("subject") or ""),
                    "body": body_txt,
                    "thread_url": t_url,
                    "received_at": float(d.get("created_utc") or time.time()),
                },
                db_path=db_path,
                user_id=uid,
            )
            if res.get("ingested"):
                ingested.append(res["message"])
    except Exception as exc:
        errors.append(str(exc))

    return {"polled": True, "ingested_count": len(ingested), "messages": ingested, "errors": errors}


def accept_community_offer(
    message_id: str,
    payload: Optional[Dict[str, Any]] = None,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Accept an inbound offer: atomically create a 60-min Paxos cart hold + prep payment & shipping package."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    body = payload or {}

    mrow = conn.execute(
        "SELECT * FROM community_messages WHERE id = ? AND user_id = ?",
        (message_id, uid),
    ).fetchone()
    if not mrow:
        raise LookupError(f"Community message {message_id} not found.")
    msg = row_to_dict(mrow)

    item_id = str(body.get("item_id") or msg.get("item_id") or "").strip()
    if not item_id:
        raise ValueError("Select an inventory item to link before accepting this offer.")

    irow = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
    if not irow:
        raise LookupError(f"Item {item_id} not found.")
    item = row_to_dict(irow)

    raw_price = body.get("accepted_price")
    if raw_price in (None, ""):
        raw_price = msg.get("detected_offer_amount") or item["base_price"]
    accepted_price = round(float(raw_price), 2)
    if accepted_price <= 0:
        raise ValueError("accepted_price must be > 0.")

    mp_id = "reddit_bst" if msg["platform"] == "reddit" else "facebook_groups"
    raw_buyer_zip = str(body.get("buyer_zip") or "").strip()
    buyer_zip = raw_buyer_zip or "60601"  # National-midpoint Zone 5 fallback for estimate only when buyer ZIP not provided
    payout_mode = str(body.get("payout_mode") or "cash").strip() or "cash"

    # 1. Atomic 60-minute Cart Hold (syncs -1 outbound to live Reverb/eBay/Etsy/Depop listings + FB queue)
    hold_res = reserve_cart_item(
        item_id=item_id,
        marketplace_id=mp_id,
        buyer_session=f"{msg['platform']}:{msg['sender_handle']}:{message_id}",
        quantity=1,
        db_path=db_path,
        user_id=uid,
    )
    reservation = hold_res["reservation"]

    # 2. Prep shipping quote & fee/payout breakdown
    app_cfg = get_app_settings(db_path=db_path, user_id=uid)
    origin_zip = str(item.get("origin_zip") or app_cfg.get("origin_zip") or "37203")
    boxed = compute_boxed_dimensions(
        float(item.get("weight_lbs") or 5.0),
        float(item.get("length_in") or 12.0),
        float(item.get("width_in") or 10.0),
        float(item.get("height_in") or 6.0),
    )
    ship_opt = compare_shipping_options(
        weight_lbs=boxed["weight_lbs"],
        length_in=boxed["length_in"],
        width_in=boxed["width_in"],
        height_in=boxed["height_in"],
        origin_zip=origin_zip,
        dest_zip=buyer_zip,
        marketplace_id=mp_id,
        declared_value=accepted_price,
    )
    best_ship = ship_opt["recommended"]
    mp_row = get_user_marketplace(mp_id, db_path=db_path, user_id=uid)
    fee_calc = (
        calculate_marketplace_fees(
            mp_row,
            item_price=accepted_price,
            shipping_charged_to_buyer=0.0 if payout_mode == "local_cash" else best_ship["cost"],
            category=item.get("category") or "General",
            payout_mode=payout_mode,
        )
        if mp_row
        else {"total_fees": 0.0, "effective_fee_pct": 0.0}
    )

    seller_email = str(app_cfg.get("seller_email") or "orders@selleverything.local")
    payment_method_text = (
        "cash / Venmo / Zelle at local meetup"
        if payout_mode == "local_cash"
        else f"PayPal Goods & Services (reply with your PayPal email so I can send an invoice from {seller_email})"
    )
    shipping_line = (
        f"Local pickup near ZIP {origin_zip}."
        if payout_mode == "local_cash"
        else f"Est. insured shipping ({best_ship['provider']} {best_ship['service']}): ${best_ship['cost']:.2f} (boxed {boxed['weight_lbs']:g} lbs, {boxed['length_in']}x{boxed['width_in']}x{boxed['height_in']}\")."
    )
    reply_text = (
        f"Deal! I accept your ${accepted_price:.2f} offer for the {item['title']}. "
        f"I've placed a 60-minute hold on it across all my listings so nobody else can buy it while we wrap up. "
        f"Payment: {payment_method_text}. {shipping_line} "
        "Please reply with your shipping address (or preferred pickup time) and I'll get it packed up!"
    )

    # 3. Optional live Reddit reply when requested & authenticated (demo-item gated)
    reddit_reply_res: Dict[str, Any] = {"sent": False}
    if bool(body.get("send_reddit_reply", False)) and msg["platform"] == "reddit":
        if is_demo_item(item_id=item_id, sku=item["sku"], db_path=db_path):
            reddit_reply_res = {"sent": False, "reason": "demo_item_blocked"}
        else:
            cred = _get_live_cred("reddit_bst", db_path=db_path)
            if cred and str(msg.get("external_message_id") or "").startswith(("t1_", "t4_")):
                try:
                    form = urllib.parse.urlencode(
                        {"api_type": "json", "thing_id": msg["external_message_id"], "text": reply_text}
                    ).encode("utf-8")
                    req = urllib.request.Request(
                        "https://oauth.reddit.com/api/comment",
                        method="POST",
                        headers={
                            "Authorization": f"Bearer {cred['access_token']}",
                            "Content-Type": "application/x-www-form-urlencoded",
                            "Accept": "application/json",
                            "User-Agent": _REDDIT_USER_AGENT,
                        },
                        data=form,
                    )
                    with urllib.request.urlopen(req, timeout=12.0, context=_get_ssl_context()) as resp:
                        resp.read()
                    reddit_reply_res = {"sent": True, "thing_id": msg["external_message_id"]}
                except Exception as exc:
                    reddit_reply_res = {"sent": False, "error": str(exc)}

    payment_prep = {
        "accepted_price": accepted_price,
        "payout_mode": payout_mode,
        "buyer_zip": buyer_zip,
        "origin_zip": origin_zip,
        "boxed_dimensions": boxed,
        "recommended_shipping": best_ship,
        "estimated_fees": fee_calc,
        "estimated_net_payout": round(
            accepted_price - float(fee_calc.get("total_fees") or 0.0) - (0.0 if payout_mode == "local_cash" else float(best_ship["cost"])),
            2,
        ),
        "reservation_id": reservation["id"],
        "hold_expires_at": reservation["expires_at"],
        "reply_text": reply_text,
        "reddit_reply": reddit_reply_res,
        "checkout_prefill": {
            "item_id": item_id,
            "marketplace_id": mp_id,
            "reservation_id": reservation["id"],
            "sale_price": accepted_price,
            "buyer_name": msg.get("sender_name") or msg.get("sender_handle") or "Community Buyer",
            "ship_zip": raw_buyer_zip,
            "payout_mode": payout_mode,
        },
    }

    conn.execute(
        """
        UPDATE community_messages
        SET item_id = ?,
            status = 'accepted',
            reservation_id = ?,
            accepted_price = ?,
            payment_prep_json = ?
        WHERE id = ? AND user_id = ?
        """,
        (item_id, reservation["id"], accepted_price, json.dumps(payment_prep), message_id, uid),
    )

    log_sync_event(
        "community_offer_accepted",
        (
            f"Accepted {msg['platform']} offer of ${accepted_price:.2f} from {msg['sender_handle']} for {item['sku']}: "
            f"created 60-min Paxos hold {reservation['id']} & prepped shipping ({best_ship['provider']} ${best_ship['cost']:.2f})."
        ),
        item_id=item_id,
        marketplace_id=mp_id,
        fencing_token=hold_res.get("fencing_token"),
        details={
            "message_id": message_id,
            "reservation_id": reservation["id"],
            "accepted_price": accepted_price,
            "recommended_shipping": best_ship,
        },
        db_path=db_path,
        user_id=uid,
    )

    updated_msg = row_to_dict(
        conn.execute("SELECT * FROM community_messages WHERE id = ? AND user_id = ?", (message_id, uid)).fetchone()
    )
    updated_msg["payment_prep"] = payment_prep
    return {
        "message": updated_msg,
        "reservation": reservation,
        "fencing_token": hold_res.get("fencing_token"),
        "payment_prep": payment_prep,
    }


def decline_community_offer(
    message_id: str,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Decline an offer (and release its active Paxos cart hold if one was previously created)."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    mrow = conn.execute(
        "SELECT * FROM community_messages WHERE id = ? AND user_id = ?",
        (message_id, uid),
    ).fetchone()
    if not mrow:
        raise LookupError(f"Community message {message_id} not found.")
    msg = row_to_dict(mrow)

    released_hold = False
    if msg.get("reservation_id"):
        try:
            release_cart_reservation(msg["reservation_id"], reason="released", db_path=db_path, user_id=uid)
            released_hold = True
        except ReservationStateError:
            pass

    conn.execute(
        "UPDATE community_messages SET status = 'declined' WHERE id = ? AND user_id = ?",
        (message_id, uid),
    )
    updated = row_to_dict(
        conn.execute("SELECT * FROM community_messages WHERE id = ? AND user_id = ?", (message_id, uid)).fetchone()
    )
    return {"message": updated, "released_hold": released_hold}


def build_community_state(
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Return full tenant-scoped Community BST state (groups, discovery jobs, posts, messages, unread offer count)."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)

    groups = [
        row_to_dict(r)
        for r in conn.execute(
            """
            SELECT g.*, i.title AS item_title, i.sku AS item_sku
            FROM community_groups g
            LEFT JOIN items i ON i.id = g.item_id
            WHERE g.user_id = ?
            ORDER BY g.scope_type ASC, g.category ASC, g.platform ASC, g.name ASC
            """,
            (uid,),
        ).fetchall()
    ]
    jobs = [
        row_to_dict(r)
        for r in conn.execute(
            "SELECT * FROM community_discovery_jobs WHERE user_id = ? ORDER BY started_at DESC LIMIT 20",
            (uid,),
        ).fetchall()
    ]
    posts = [
        row_to_dict(r)
        for r in conn.execute(
            """
            SELECT p.*, i.title AS item_title, i.sku AS item_sku, g.name AS group_name, g.handle_or_url AS group_target
            FROM community_posts p
            JOIN items i ON i.id = p.item_id
            JOIN community_groups g ON g.id = p.group_id
            WHERE p.user_id = ?
            ORDER BY p.created_at DESC LIMIT 60
            """,
            (uid,),
        ).fetchall()
    ]
    messages = [
        row_to_dict(r)
        for r in conn.execute(
            """
            SELECT m.*, i.title AS item_title, i.sku AS item_sku, i.base_price AS item_base_price,
                   g.name AS group_name, cr.status AS reservation_status, cr.expires_at AS reservation_expires_at
            FROM community_messages m
            LEFT JOIN items i ON i.id = m.item_id
            LEFT JOIN community_groups g ON g.id = m.group_id
            LEFT JOIN cart_reservations cr ON cr.id = m.reservation_id
            WHERE m.user_id = ?
            ORDER BY m.received_at DESC LIMIT 100
            """,
            (uid,),
        ).fetchall()
    ]
    for m in messages:
        try:
            m["payment_prep"] = json.loads(m.pop("payment_prep_json") or "{}")
        except Exception:
            m["payment_prep"] = {}
        m["is_offer"] = bool(m.get("is_offer"))

    unread_offers = sum(1 for m in messages if m["is_offer"] and m["status"] == "unread")
    accepted_holds = sum(1 for m in messages if m["status"] == "accepted")
    categories = sorted(
        {
            str(r["category"]).strip()
            for r in conn.execute(
                "SELECT DISTINCT category FROM items WHERE user_id = ? AND TRIM(category) != ''",
                (uid,),
            ).fetchall()
        }
        | {str(g["category"]).strip() for g in groups if str(g.get("category") or "").strip()}
    )

    fb_group_search_links: List[Dict[str, Any]] = []
    seen_fb_urls: set[str] = set()
    for cat in categories:
        _, fb_links = _curated_matches_for_category(cat)
        for fl in fb_links:
            u = fl["search_url"]
            if u not in seen_fb_urls:
                seen_fb_urls.add(u)
                fb_group_search_links.append(fl)

    return {
        "groups": groups,
        "fb_group_search_links": fb_group_search_links,
        "discovery_jobs": jobs,
        "posts": posts,
        "messages": messages,
        "categories": categories,
        "unread_offer_count": unread_offers,
        "accepted_hold_count": accepted_holds,
    }
