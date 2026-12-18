"""Real seller authentication, OAuth 2.0 helpers, and live for-sale listing fetchers."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
import secrets
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from auth import decrypt_secret, encrypt_secret, get_active_user_id, user_scope
from db import get_connection, log_sync_event, row_to_dict


class MarketplaceAuthError(PermissionError):
    """Raised when seller credentials are missing, invalid, or rejected upstream."""


# Fallback in-memory PKCE/OAuth state store (primary storage is the DB oauth_states table)
_OAUTH_STATES: Dict[str, Dict[str, Any]] = {}
_OAUTH_STATE_TTL_SECONDS = 1200.0

# Standard OAuth access-token lifetimes for marketplaces requiring periodic refresh
_DEFAULT_TOKEN_TTL_SECONDS: Dict[str, int] = {
    "etsy": 3600,  # Etsy OAuth access tokens expire after 1 hour; refresh tokens rotate (90d)
    "ebay": 7200,  # eBay OAuth user access tokens expire after 2 hours; refresh tokens last ~18m
    "depop": 3600,  # Depop OAuth access tokens expire after 1 hour; refresh tokens rotate (1y)
    "reddit_bst": 3600,  # Reddit OAuth access tokens expire after 1 hour; permanent refresh token rotates automatically
}
_EBAY_OAUTH_SCOPES_BASE = (
    "https://api.ebay.com/oauth/api_scope/sell.inventory "
    "https://api.ebay.com/oauth/api_scope/sell.account.readonly"
)
_EBAY_OAUTH_SCOPES = (
    "https://api.ebay.com/oauth/api_scope "
    "https://api.ebay.com/oauth/api_scope/sell.inventory "
    "https://api.ebay.com/oauth/api_scope/sell.account.readonly"
)
_DEPOP_OAUTH_SCOPES = "products_read+products_write+orders_read+orders_write+shop_read"
_REFRESH_LOCKS_GUARD = threading.Lock()
_REFRESH_LOCKS: Dict[Tuple[str, str], threading.Lock] = {}


def _get_refresh_lock(marketplace_id: str, user_id: Optional[str] = None) -> threading.Lock:
    key = (get_active_user_id(user_id), marketplace_id)
    with _REFRESH_LOCKS_GUARD:
        lock = _REFRESH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _REFRESH_LOCKS[key] = lock
        return lock


def _decrypt_cred_dict(cred: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy of a marketplace_credentials row with sensitive tokens decrypted."""
    out = dict(cred)
    for field in ("access_token", "refresh_token", "api_secret"):
        if out.get(field):
            out[field] = decrypt_secret(out[field])
    return out


AUTH_SPECS: Dict[str, Dict[str, Any]] = {
    "reverb": {
        "supports_live_api": True,
        "supports_oauth": True,
        "supports_sandbox": True,
        "auth_type": "bearer_token",
        "default_store_url": "https://reverb.com/my/selling",
        "api_portal_url": "https://reverb.com/my/api_settings",
        "api_portal_label": "Reverb API & Tokens",
        "title": "Reverb Personal Access Token or OAuth2",
        "instructions": (
            "Generate a Personal Access Token in Reverb -> Account -> API & Integrations "
            "(scopes: read_listings, write_listings, read_profile, read_orders, write_orders), or enter OAuth2 Client credentials."
        ),
        "fields": [
            {"key": "access_token", "label": "Reverb Personal Access Token / Bearer Token", "secret": True, "required": True},
            {"key": "use_sandbox", "label": "Use Reverb Sandbox (sandbox.reverb.com)", "type": "boolean"},
        ],
    },
    "ebay": {
        "supports_live_api": True,
        "supports_oauth": True,
        "supports_sandbox": True,
        "auth_type": "oauth2_or_token",
        "default_store_url": "https://www.ebay.com/sh/ovw",
        "api_portal_url": "https://developer.ebay.com/my/keys",
        "api_portal_label": "eBay Developer Keys",
        "title": "eBay OAuth 2.0 User Access Token",
        "instructions": (
            "Sign in via eBay OAuth (Client ID + Client Secret + RuName) OR paste an eBay OAuth User Access Token "
            "with scope https://api.ebay.com/oauth/api_scope/sell.inventory (and/or Trading API access)."
        ),
        "fields": [
            {"key": "access_token", "label": "eBay User Access Token (OAuth Bearer)", "secret": True, "required": False},
            {"key": "api_key", "label": "eBay Client ID (App ID — for OAuth sign-in)", "secret": False, "required": False},
            {"key": "api_secret", "label": "eBay Client Secret (Cert ID — for OAuth sign-in)", "secret": True, "required": False},
            {"key": "shop_or_user_id", "label": "eBay Redirect RuName (for OAuth sign-in)", "secret": False, "required": False},
            {"key": "use_sandbox", "label": "Use eBay Sandbox (api.sandbox.ebay.com)", "type": "boolean"},
        ],
    },
    "etsy": {
        "supports_live_api": True,
        "supports_oauth": True,
        "supports_sandbox": False,
        "auth_type": "oauth2_api_key",
        "default_store_url": "https://www.etsy.com/your/shops/me/dashboard",
        "api_portal_url": "https://www.etsy.com/developers/your-apps",
        "api_portal_label": "Etsy Developer Apps",
        "title": "Etsy Open API v3 (OAuth2 PKCE + Keystring & Shared Secret)",
        "instructions": (
            "Enter your Etsy App Keystring and Shared Secret from Etsy Developer Portal (Your Apps). "
            "Register the Callback URL shown below in your Etsy app settings, make sure your app status is Approved/Active, "
            "then click Sign in via Etsy OAuth Browser (or paste an existing OAuth2 Bearer token)."
        ),
        "fields": [
            {"key": "api_key", "label": "Etsy Keystring (Client ID)", "secret": False, "required": True},
            {"key": "api_secret", "label": "Etsy Shared Secret (required for x-api-key)", "secret": True, "required": True},
            {"key": "access_token", "label": "Etsy OAuth2 Access Token (Bearer — auto-filled by OAuth)", "secret": True, "required": False},
            {"key": "shop_or_user_id", "label": "Etsy Shop ID (auto-detected if blank)", "secret": False, "required": False},
        ],
    },
    "bonanza": {
        "supports_live_api": True,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "api_key_pair",
        "default_store_url": "https://www.bonanza.com/sell",
        "api_portal_url": "https://api.bonanza.com/",
        "api_portal_label": "Bonanza API Portal",
        "title": "Bonanza Developer & Booth Credentials",
        "instructions": "Enter your Bonanza Dev Name, Cert Name, and your Booth Name to fetch your active for-sale items.",
        "fields": [
            {"key": "api_key", "label": "X-BONANZLE-API-DEV-NAME", "secret": False, "required": True},
            {"key": "api_secret", "label": "X-BONANZLE-API-CERT-NAME", "secret": True, "required": True},
            {"key": "shop_or_user_id", "label": "Bonanza Booth Name (Username)", "secret": False, "required": True},
        ],
    },
    "facebook": {
        "supports_live_api": True,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "graph_token",
        "default_store_url": "https://business.facebook.com/commerce/",
        "api_portal_url": "https://developers.facebook.com/apps/",
        "api_portal_label": "Meta Developer Apps",
        "title": "Meta Commerce Catalog Token (Business Manager — not personal Marketplace)",
        "instructions": (
            "Enter a Meta System User Access Token with BOTH catalog_management + business_management permissions "
            "(assigned Full Control / Manage Catalog on the catalog) and your Commerce Catalog ID. "
            "Note: Meta provides no public API for personal facebook.com/marketplace/you/selling listings — "
            "this API publishes to your Facebook Business Commerce Catalog / Facebook Shop."
        ),
        "fields": [
            {"key": "access_token", "label": "Meta Graph API Access Token", "secret": True, "required": True},
            {"key": "shop_or_user_id", "label": "Meta Commerce Catalog ID", "secret": False, "required": True},
        ],
    },
    "facebook_personal": {
        "supports_live_api": False,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "csv_only",
        "default_store_url": "https://www.facebook.com/marketplace/you/selling",
        "api_portal_url": "https://www.facebook.com/marketplace/create/item",
        "api_portal_label": "Create Personal FB Listing",
        "title": "Facebook Marketplace (Personal — Copy Listing & CSV/JSON Export)",
        "instructions": (
            "Meta does not expose a public API for personal facebook.com/marketplace/you/selling listings. "
            "Use the 1-click Copy Listing buttons on Inventory rows or Export Channel CSV/JSON to post quickly."
        ),
        "fields": [],
    },
    "sweetwater": {
        "supports_live_api": False,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "csv_only",
        "default_store_url": "https://www.sweetwater.com/used/selling",
        "api_portal_url": "https://www.sweetwater.com/gear-exchange/",
        "api_portal_label": "Gear Exchange / GX Info",
        "title": "Sweetwater Gear Exchange (No Public Seller API)",
        "instructions": (
            "Sweetwater Gear Exchange does not expose a standalone public seller API (only a private Shopify GX integration). "
            "Upload or paste your exported listings CSV/JSON below to verify duplicates and import."
        ),
        "fields": [],
    },
    "mercari": {
        "supports_live_api": False,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "csv_only",
        "default_store_url": "https://www.mercari.com/mypage/",
        "api_portal_url": "https://www.mercari.com/mypage/",
        "api_portal_label": "Mercari Seller Account",
        "title": "Mercari (No Public Seller API)",
        "instructions": (
            "Mercari restricts API access to enterprise partners. Upload or paste your seller CSV/JSON export to import safely."
        ),
        "fields": [],
    },
    "poshmark": {
        "supports_live_api": False,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "csv_only",
        "default_store_url": "https://poshmark.com/feed",
        "api_portal_url": "https://poshmark.com/seller-tools",
        "api_portal_label": "Poshmark Seller Tools",
        "title": "Poshmark (No Public Seller API)",
        "instructions": (
            "Poshmark provides an Inventory Report CSV from Seller Tools but no public listing REST API. "
            "Upload your Inventory Report CSV/JSON below to check duplicates and import."
        ),
        "fields": [],
    },
    "offerup": {
        "supports_live_api": False,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "csv_only",
        "default_store_url": "https://offerup.com/selling",
        "api_portal_url": "https://offerup.com/selling",
        "api_portal_label": "OfferUp Seller Page",
        "title": "OfferUp Local Pickup (No Public Seller API)",
        "instructions": "OfferUp does not expose a public seller API. Paste or upload a CSV/JSON list of your active local items.",
        "fields": [],
    },
    "depop": {
        "supports_live_api": True,
        "supports_oauth": True,
        "supports_sandbox": True,
        "auth_type": "oauth2_or_token",
        "default_store_url": "https://www.depop.com/sellinghub/",
        "api_portal_url": "https://partnerapi.depop.com/api-docs/",
        "api_portal_label": "Depop Selling API Docs",
        "title": "Depop Selling API (Partner API Key or OAuth 2.0 PKCE)",
        "instructions": (
            "Paste your Depop Partner API Key (pak_...) for direct shop access, OR enter your Depop OAuth Client ID + "
            "Client Secret and click Sign in via Depop OAuth Browser (PKCE + auto-refreshing 1h tokens). "
            "Partner Selling API credentials are provisioned via business@depop.com; CSV/JSON export also remains available."
        ),
        "fields": [
            {"key": "access_token", "label": "Depop Partner API Key or OAuth Access Token (Bearer)", "secret": True, "required": False},
            {"key": "api_key", "label": "Depop OAuth Client ID (for OAuth sign-in)", "secret": False, "required": False},
            {"key": "api_secret", "label": "Depop OAuth Client Secret (for OAuth sign-in)", "secret": True, "required": False},
            {"key": "use_sandbox", "label": "Use Depop Staging (partnerapi-staging.depop.com)", "type": "boolean"},
        ],
    },
    "goat": {
        "supports_live_api": False,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "csv_only",
        "default_store_url": "https://www.goat.com/selling",
        "api_portal_url": "https://www.alias.org/",
        "api_portal_label": "GOAT / Alias Seller Portal",
        "title": "GOAT / Alias (CSV/JSON Export)",
        "instructions": (
            "GOAT / Alias restricts API access to enterprise partners. Use SellEverything's Export Channel CSV/JSON "
            "or paste/upload an inventory CSV/JSON to sync listings."
        ),
        "fields": [],
    },
    "whatnot": {
        "supports_live_api": False,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "csv_only",
        "default_store_url": "https://www.whatnot.com/dashboard",
        "api_portal_url": "https://www.whatnot.com/seller",
        "api_portal_label": "Whatnot Seller Hub",
        "title": "Whatnot (Bulk CSV Upload & JSON Export)",
        "instructions": (
            "Whatnot supports bulk CSV import directly in Seller Hub for Buy-It-Now and live show inventory. "
            "Export Whatnot CSV from the Inventory tab to upload in seconds."
        ),
        "fields": [],
    },
    "stockx": {
        "supports_live_api": True,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "api_key_and_token",
        "default_store_url": "https://stockx.com/selling",
        "api_portal_url": "https://developer.stockx.com/portal/api-introduction",
        "api_portal_label": "StockX Developer Portal",
        "title": "StockX Public API v2 (API Key + OAuth2 Bearer Token)",
        "instructions": (
            "Enter your StockX x-api-key and OAuth2 Bearer access token from the StockX Developer Portal "
            "to verify your seller account, or use Export Channel CSV/JSON."
        ),
        "fields": [
            {"key": "api_key", "label": "StockX x-api-key", "secret": False, "required": True},
            {"key": "access_token", "label": "StockX OAuth2 Bearer Access Token", "secret": True, "required": True},
        ],
    },
    "grailed": {
        "supports_live_api": False,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "csv_only",
        "default_store_url": "https://www.grailed.com/sell",
        "api_portal_url": "https://www.grailed.com/sell",
        "api_portal_label": "Grailed Seller Dashboard",
        "title": "Grailed (CSV/JSON Export)",
        "instructions": (
            "Grailed does not publish a public seller REST API. Export formatted CSV/JSON listings from Inventory "
            "or upload an existing catalog export."
        ),
        "fields": [],
    },
    "thredup": {
        "supports_live_api": False,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "csv_only",
        "default_store_url": "https://www.thredup.com/cleanout",
        "api_portal_url": "https://www.thredup.com/cleanout",
        "api_portal_label": "ThredUp Selling Portal",
        "title": "ThredUp (Direct Listings & Clean Out Export)",
        "instructions": (
            "ThredUp does not expose a public seller API. Export formatted CSV/JSON inventory lists for Direct Listings "
            "($20+ at 0% seller fee) or Clean Out tracking."
        ),
        "fields": [],
    },
    "vinted": {
        "supports_live_api": False,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "csv_only",
        "default_store_url": "https://www.vinted.com/items/new",
        "api_portal_url": "https://www.vinted.com/items/new",
        "api_portal_label": "Vinted Sell Item",
        "title": "Vinted (0% Seller Fee — CSV/JSON Export)",
        "instructions": (
            "Vinted does not provide a public seller API. Use SellEverything's Export Channel CSV/JSON to manage "
            "your 0%-commission Vinted listings."
        ),
        "fields": [],
    },
    "vestiaire": {
        "supports_live_api": False,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "csv_only",
        "default_store_url": "https://www.vestiairecollective.com/sell/",
        "api_portal_url": "https://www.vestiairecollective.com/sell/",
        "api_portal_label": "Vestiaire Collective Sell",
        "title": "Vestiaire Collective (CSV/JSON Export)",
        "instructions": (
            "Vestiaire Collective limits API access to approved Professional Sellers. Use Export Channel CSV/JSON "
            "to prepare designer listings with accurate 2026 fee calculations."
        ),
        "fields": [],
    },
    "facebook_groups": {
        "supports_live_api": False,
        "supports_oauth": False,
        "supports_sandbox": False,
        "auth_type": "csv_only",
        "default_store_url": "https://www.facebook.com/groups/feed/",
        "api_portal_url": "https://www.facebook.com/groups/feed/",
        "api_portal_label": "Facebook Groups Feed",
        "title": "Facebook Buy/Sell/Trade Groups (Community BST Tab & Extension)",
        "instructions": (
            "Meta deprecated public Groups posting APIs. Manage auto-discovered & custom Facebook BST groups, "
            "post templates, and inbound buyer offers directly on SellEverything's Community BST & Inbox tab "
            "(with Chrome Extension v1.3.0 comment/Messenger offer sync)."
        ),
        "fields": [],
    },
    "reddit_bst": {
        "supports_live_api": True,
        "supports_oauth": True,
        "supports_sandbox": False,
        "auth_type": "oauth2_or_token",
        "default_store_url": "https://www.reddit.com/message/inbox/",
        "api_portal_url": "https://www.reddit.com/prefs/apps",
        "api_portal_label": "Reddit Apps & OAuth2",
        "title": "Reddit Buy/Sell/Trade OAuth2 (Auto-Post [WTS] + Live DM/Comment Offer Sync)",
        "instructions": (
            "Create a 'web app' at reddit.com/prefs/apps with the Callback URL below, enter your Client ID & Client Secret, "
            "and click Sign in via Reddit OAuth Browser (scopes: identity, read, submit, privatemessages) to auto-post [WTS] "
            "listings and pull buyer offers into SellEverything's Inbox automatically. (Or use 1-click prefilled Reddit Submit links without OAuth.)"
        ),
        "fields": [
            {"key": "api_key", "label": "Reddit App Client ID", "secret": False, "required": False},
            {"key": "api_secret", "label": "Reddit App Client Secret", "secret": True, "required": False},
            {"key": "access_token", "label": "Reddit OAuth2 Bearer Access Token (auto-filled by OAuth)", "secret": True, "required": False},
        ],
    },
}


_SSL_CONTEXT: Optional[ssl.SSLContext] = None


def _get_ssl_context() -> ssl.SSLContext:
    """Build a strict SSLContext using macOS System Roots, certifi, and env CA bundles."""
    global _SSL_CONTEXT
    if _SSL_CONTEXT is not None:
        return _SSL_CONTEXT

    ctx = ssl.create_default_context()
    for env_key in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        ca_path = os.environ.get(env_key, "").strip()
        if ca_path and os.path.isfile(ca_path):
            try:
                ctx.load_verify_locations(cafile=ca_path)
            except Exception:
                pass

    try:
        import certifi  # type: ignore

        if os.path.isfile(certifi.where()):
            ctx.load_verify_locations(cafile=certifi.where())
    except Exception:
        pass

    if os.path.isfile("/etc/ssl/cert.pem"):
        try:
            ctx.load_verify_locations(cafile="/etc/ssl/cert.pem")
        except Exception:
            pass

    if sys.platform == "darwin":
        try:
            pem = subprocess.check_output(
                [
                    "/usr/bin/security",
                    "find-certificate",
                    "-a",
                    "-p",
                    "/System/Library/Keychains/SystemRootCertificates.keychain",
                ],
                text=True,
                timeout=5.0,
            )
            if pem.strip():
                ctx.load_verify_locations(cadata=pem)
        except Exception:
            pass

    _SSL_CONTEXT = ctx
    return ctx


def _http_request(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    body: Optional[bytes] = None,
    timeout: float = 15.0,
) -> Tuple[int, str]:
    req_headers = dict(headers or {})
    if not any(k.lower() == "user-agent" for k in req_headers):
        req_headers["User-Agent"] = "ToneVault-Crosslist/2.0"
    req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_get_ssl_context()) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace") if err.fp else str(err)
        raise MarketplaceAuthError(f"Upstream HTTP {err.code} from {urllib.parse.urlparse(url).netloc}: {err_body[:300]}")
    except urllib.error.URLError as err:
        raise MarketplaceAuthError(f"Network error contacting {urllib.parse.urlparse(url).netloc}: {err.reason}")


def _mask_secret(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 6:
        return "*" * len(val)
    return f"{val[:3]}...{val[-4:]}"


def _resolve_store_and_api_urls(
    marketplace_id: str,
    spec: Dict[str, Any],
    cred: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str]:
    store_url = spec.get("default_store_url") or "#"
    api_url = spec.get("api_portal_url") or "#"
    if not cred:
        return store_url, api_url

    use_sandbox = bool(cred.get("use_sandbox"))
    profile = json.loads(cred.get("raw_profile_json") or "{}")
    if marketplace_id == "reverb":
        if use_sandbox:
            api_url = "https://sandbox.reverb.com/my/api_settings"
            store_url = "https://sandbox.reverb.com/my/selling"
        shop = profile.get("shop") or {}
        shop_web = ((shop.get("_links") or {}).get("web") or {}).get("href")
        if shop_web:
            store_url = shop_web
        elif shop.get("slug"):
            host = "sandbox.reverb.com" if use_sandbox else "reverb.com"
            store_url = f"https://{host}/shop/{shop['slug']}"
    elif marketplace_id == "ebay":
        if profile.get("UserID"):
            host = "sandbox.ebay.com" if use_sandbox else "www.ebay.com"
            store_url = f"https://{host}/usr/{urllib.parse.quote(str(profile['UserID']))}"
    elif marketplace_id == "etsy":
        if profile.get("shop_name"):
            store_url = f"https://www.etsy.com/shop/{urllib.parse.quote(str(profile['shop_name']))}"
    elif marketplace_id == "bonanza":
        if cred.get("shop_or_user_id"):
            store_url = f"https://www.bonanza.com/booths/{urllib.parse.quote(str(cred['shop_or_user_id']))}"
    elif marketplace_id == "depop":
        if profile.get("username"):
            store_url = f"https://www.depop.com/{urllib.parse.quote(str(profile['username']))}/"
    elif marketplace_id == "reddit_bst":
        if profile.get("name"):
            store_url = f"https://www.reddit.com/user/{urllib.parse.quote(str(profile['name']))}/"
    return store_url, api_url


def get_auth_status_for_marketplace(
    marketplace_id: str,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Return masked authentication status + spec for UI display (never leaks full tokens)."""
    uid = get_active_user_id(user_id)
    spec = AUTH_SPECS.get(marketplace_id, {"supports_live_api": False, "fields": []})
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT * FROM marketplace_credentials WHERE user_id = ? AND marketplace_id = ?",
        (uid, marketplace_id),
    ).fetchone()
    if not row:
        store_url, api_url = _resolve_store_and_api_urls(marketplace_id, spec, None)
        return {
            "marketplace_id": marketplace_id,
            "authenticated": False,
            "account_label": "",
            "verified_at": None,
            "token_expires_at": None,
            "has_refresh_token": False,
            "use_sandbox": False,
            "masked_token": "",
            "masked_api_key": "",
            "shop_or_user_id": "",
            "store_url": store_url,
            "api_portal_url": api_url,
            "spec": spec,
        }
    cred = _decrypt_cred_dict(row_to_dict(row))
    store_url, api_url = _resolve_store_and_api_urls(marketplace_id, spec, cred)
    return {
        "marketplace_id": marketplace_id,
        "authenticated": bool(cred["verified_at"]) and bool(cred["access_token"] or cred["api_key"]),
        "account_label": cred["account_label"],
        "verified_at": cred["verified_at"],
        "token_expires_at": cred.get("token_expires_at"),
        "has_refresh_token": bool(cred.get("refresh_token")),
        "use_sandbox": bool(cred["use_sandbox"]),
        "masked_token": _mask_secret(cred["access_token"]),
        "masked_api_key": _mask_secret(cred["api_key"]),
        "shop_or_user_id": cred["shop_or_user_id"],
        "store_url": store_url,
        "api_portal_url": api_url,
        "spec": spec,
    }


def clear_marketplace_credentials(
    marketplace_id: str,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> None:
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    conn.execute(
        "DELETE FROM marketplace_credentials WHERE user_id = ? AND marketplace_id = ?",
        (uid, marketplace_id),
    )
    log_sync_event(
        "marketplace_disconnected_auth",
        f"Cleared saved seller authentication credentials for {marketplace_id}",
        marketplace_id=marketplace_id,
        db_path=db_path,
        user_id=uid,
    )


def save_and_verify_credentials(
    marketplace_id: str,
    payload: Dict[str, Any],
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Authenticate against the live marketplace API as the seller and persist verified tokens."""
    spec = AUTH_SPECS.get(marketplace_id)
    if not spec or not spec.get("supports_live_api"):
        raise ValueError(
            f"{marketplace_id} does not offer a public seller API; use CSV/JSON Seller Export import instead."
        )

    access_token = str(payload.get("access_token") or "").strip()
    refresh_token = str(payload.get("refresh_token") or "").strip()
    api_key = str(payload.get("api_key") or "").strip()
    api_secret = str(payload.get("api_secret") or "").strip()
    shop_or_user_id = str(payload.get("shop_or_user_id") or "").strip()
    use_sandbox = bool(payload.get("use_sandbox", False))

    profile: Dict[str, Any] = {}
    account_label = ""

    if marketplace_id == "reverb":
        if not access_token:
            raise MarketplaceAuthError("Reverb Personal Access Token (or OAuth Bearer token) is required.")
        base = "https://sandbox.reverb.com/api" if use_sandbox else "https://api.reverb.com/api"
        _, raw = _http_request(
            f"{base}/my/account",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept-Version": "3.0",
                "Accept": "application/hal+json",
            },
        )
        profile = json.loads(raw)
        shop_name = (profile.get("shop") or {}).get("name") or profile.get("full_name") or profile.get("email") or "Reverb Seller"
        shop_or_user_id = str((profile.get("shop") or {}).get("id") or profile.get("id") or "")
        account_label = f"{shop_name} ({profile.get('email') or 'Reverb Verified'})"

    elif marketplace_id == "ebay":
        if not access_token:
            raise MarketplaceAuthError(
                "eBay User Access Token is required (or click 'Sign in with eBay OAuth' using Client ID + Secret + RuName)."
            )
        base = "https://api.sandbox.ebay.com" if use_sandbox else "https://api.ebay.com"
        # Verify token against Sell Inventory API (and/or Trading API GetUser)
        try:
            _, raw = _http_request(
                f"{base}/sell/inventory/v1/inventory_item?limit=1",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
            )
            profile = json.loads(raw)
            account_label = "eBay Seller (OAuth Verified)"
        except MarketplaceAuthError:
            # Try Trading API GetUser if token was minted for XML Trading scope
            xml_body = (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<GetUserRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
                "</GetUserRequest>"
            ).encode("utf-8")
            _, raw_xml = _http_request(
                f"{base}/ws/api.dll",
                method="POST",
                headers={
                    "X-EBAY-API-CALL-NAME": "GetUser",
                    "X-EBAY-API-SITEID": "0",
                    "X-EBAY-API-COMPATIBILITY-LEVEL": "1271",
                    "X-EBAY-API-IAF-TOKEN": access_token,
                    "Content-Type": "text/xml",
                },
                body=xml_body,
            )
            root = ET.fromstring(raw_xml)
            ns = {"e": "urn:ebay:apis:eBLBaseComponents"}
            ack = root.findtext("e:Ack", default="", namespaces=ns)
            if ack not in ("Success", "Warning"):
                err_msg = root.findtext(".//e:LongMessage", default="eBay authentication rejected", namespaces=ns)
                raise MarketplaceAuthError(err_msg)
            user_id = root.findtext(".//e:UserID", default="eBay Seller", namespaces=ns)
            account_label = f"eBay User: {user_id}"
            profile = {"UserID": user_id}

    elif marketplace_id == "etsy":
        keystring, shared_secret, full_x_api_key = _normalize_etsy_api_key(api_key, api_secret)
        if not keystring or not shared_secret:
            raise MarketplaceAuthError(
                "Etsy requires both your Keystring and Shared Secret (as of Feb 2026, Etsy requires x-api-key in keystring:shared_secret format)."
            )
        if not access_token:
            raise MarketplaceAuthError(
                "Etsy requires an OAuth2 Bearer access token. Click 'Sign in via Etsy OAuth Browser' after entering your Keystring and Shared Secret."
            )
        api_key = full_x_api_key
        api_secret = shared_secret
        try:
            _, raw_me = _http_request(
                "https://openapi.etsy.com/v3/application/users/me",
                headers={
                    "x-api-key": api_key,
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/json",
                },
            )
        except MarketplaceAuthError as exc:
            msg = str(exc)
            if "API key not found" in msg or "incorrect shared secret" in msg or "HTTP 403" in msg:
                raise MarketplaceAuthError(
                    f"{msg} — Verify: (1) Keystring and Shared Secret are copied from the same app in Etsy Developer Portal with no extra spaces, "
                    "and (2) your Etsy app status is Approved/Active (newly created or Pending apps return this 403 until Etsy finishes provisioning them)."
                ) from exc
            raise
        me = json.loads(raw_me)
        user_id = me.get("user_id")
        if not shop_or_user_id and me.get("shop_id"):
            shop_or_user_id = str(me["shop_id"])
        elif not shop_or_user_id and user_id:
            _, raw_shops = _http_request(
                f"https://openapi.etsy.com/v3/application/users/{user_id}/shops",
                headers={
                    "x-api-key": api_key,
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/json",
                },
            )
            shops_data = json.loads(raw_shops)
            shop_list = shops_data.get("results") or ([shops_data] if shops_data.get("shop_id") else [])
            if shop_list:
                shop_or_user_id = str(shop_list[0].get("shop_id", ""))
                me["shop_name"] = shop_list[0].get("shop_name", "")
        profile = me
        account_label = f"Etsy Shop #{shop_or_user_id or user_id} ({me.get('shop_name') or me.get('login_name') or 'Verified'})"

    elif marketplace_id == "bonanza":
        if not api_key or not api_secret or not shop_or_user_id:
            raise MarketplaceAuthError("Bonanza requires Dev Name, Cert Name, and Booth Name.")
        form_data = urllib.parse.urlencode(
            {
                "getBoothItemsRequest": json.dumps(
                    {"boothName": shop_or_user_id, "boothItemStatus": ["for_sale"], "resultsPerPage": 1}
                )
            }
        ).encode("utf-8")
        _, raw = _http_request(
            "https://api.bonanza.com/api_requests/secure_request",
            method="POST",
            headers={
                "X-BONANZLE-API-DEV-NAME": api_key,
                "X-BONANZLE-API-CERT-NAME": api_secret,
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            },
            body=form_data,
        )
        profile = json.loads(raw)
        if profile.get("ack") not in ("Success", "Warning"):
            raise MarketplaceAuthError(profile.get("errorMessage", {}).get("message", "Bonanza verification failed"))
        account_label = f"Bonanza Booth: {shop_or_user_id}"

    elif marketplace_id == "facebook":
        if not access_token or not shop_or_user_id:
            raise MarketplaceAuthError("Facebook requires Meta Graph API Access Token and Commerce Catalog ID.")
        _, raw = _http_request(
            f"https://graph.facebook.com/v20.0/me?fields=id,name&access_token={urllib.parse.quote(access_token)}",
            headers={"Accept": "application/json"},
        )
        profile = json.loads(raw)
        account_label = f"{profile.get('name', 'Meta User')} (Catalog {shop_or_user_id})"

    elif marketplace_id == "depop":
        if not access_token:
            raise MarketplaceAuthError(
                "Depop Partner API Key or OAuth Access Token is required (or click 'Sign in via Depop OAuth Browser' using Client ID + Client Secret)."
            )
        base = "https://partnerapi-staging.depop.com" if use_sandbox else "https://partnerapi.depop.com"
        headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
        try:
            _, raw = _http_request(f"{base}/api/v1/shop/", headers=headers)
            profile = json.loads(raw)
            shop_or_user_id = str(profile.get("id") or shop_or_user_id or "")
            uname = profile.get("username") or ""
            country = profile.get("country_code") or "US"
            account_label = f"Depop @{uname} ({country})" if uname else "Depop Seller (Verified)"
        except MarketplaceAuthError as exc:
            # Allow products_read-only OAuth tokens (403 insufficient_scope on /api/v1/shop/) to verify cleanly
            if "HTTP 403" in str(exc) and "insufficient_scope" in str(exc):
                _, raw = _http_request(f"{base}/api/v1/products/?limit=1", headers=headers)
                profile = json.loads(raw)
                account_label = "Depop Seller (Products Scope Verified)"
            else:
                raise

    elif marketplace_id == "stockx":
        if not access_token or not api_key:
            raise MarketplaceAuthError("StockX requires both x-api-key and OAuth2 Bearer access_token.")
        headers = {
            "Authorization": f"Bearer {access_token}",
            "x-api-key": api_key,
            "Accept": "application/json",
        }
        _, raw = _http_request("https://api.stockx.com/v2/selling/listings?pageSize=1", headers=headers)
        profile = json.loads(raw) if raw.strip().startswith("{") else {}
        account_label = "StockX Seller (API v2 Verified)"

    elif marketplace_id == "reddit_bst":
        if not access_token:
            raise MarketplaceAuthError(
                "Reddit OAuth2 access_token is required (click 'Sign in via Reddit OAuth Browser' using Client ID + Secret)."
            )
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": "SellEverything-Crosslist/2.0 (by /u/selleverything)",
        }
        _, raw = _http_request("https://oauth.reddit.com/api/v1/me", headers=headers)
        profile = json.loads(raw)
        r_name = str(profile.get("name") or "").strip()
        shop_or_user_id = str(profile.get("id") or shop_or_user_id or r_name)
        account_label = f"Reddit u/{r_name}" if r_name else "Reddit Seller (Verified)"

    now = time.time()
    token_expires_at: Optional[float] = None
    if payload.get("token_expires_at") not in (None, ""):
        token_expires_at = float(payload["token_expires_at"])
    elif payload.get("expires_in") not in (None, ""):
        token_expires_at = now + max(60.0, float(payload["expires_in"]))
    elif refresh_token and marketplace_id in _DEFAULT_TOKEN_TTL_SECONDS:
        token_expires_at = now + _DEFAULT_TOKEN_TTL_SECONDS[marketplace_id]

    uid = get_active_user_id()
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO marketplace_credentials (
            user_id, marketplace_id, auth_mode, access_token, refresh_token, api_key, api_secret,
            shop_or_user_id, account_label, use_sandbox, verified_at, token_expires_at, raw_profile_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, marketplace_id) DO UPDATE SET
            auth_mode = excluded.auth_mode,
            access_token = excluded.access_token,
            refresh_token = CASE WHEN excluded.refresh_token != '' THEN excluded.refresh_token ELSE marketplace_credentials.refresh_token END,
            api_key = excluded.api_key,
            api_secret = excluded.api_secret,
            shop_or_user_id = excluded.shop_or_user_id,
            account_label = excluded.account_label,
            use_sandbox = excluded.use_sandbox,
            verified_at = excluded.verified_at,
            token_expires_at = COALESCE(excluded.token_expires_at, marketplace_credentials.token_expires_at),
            raw_profile_json = excluded.raw_profile_json
        """,
        (
            uid,
            marketplace_id,
            spec["auth_type"],
            encrypt_secret(access_token),
            encrypt_secret(refresh_token),
            api_key,
            encrypt_secret(api_secret),
            shop_or_user_id,
            account_label,
            1 if use_sandbox else 0,
            now,
            token_expires_at,
            json.dumps(profile),
        ),
    )
    log_sync_event(
        "marketplace_authenticated",
        f"Authenticated seller account on {marketplace_id}: {account_label}",
        marketplace_id=marketplace_id,
        details={"account_label": account_label, "use_sandbox": use_sandbox, "has_refresh_token": bool(refresh_token)},
        db_path=db_path,
        user_id=uid,
    )
    return get_auth_status_for_marketplace(marketplace_id, db_path=db_path, user_id=uid)


def _normalize_etsy_api_key(api_key: str, api_secret: str = "") -> Tuple[str, str, str]:
    """Normalize Etsy keystring + shared_secret into (keystring, shared_secret, 'keystring:shared_secret')."""
    raw_key = (api_key or "").strip()
    raw_secret = (api_secret or "").strip()
    if ":" in raw_key:
        ks, embedded_secret = [p.strip() for p in raw_key.split(":", 1)]
        secret = raw_secret or embedded_secret
    else:
        ks = raw_key
        secret = raw_secret
    full = f"{ks}:{secret}" if (ks and secret) else ks
    return ks, secret, full


def build_oauth_authorize_url(
    marketplace_id: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    use_sandbox: bool = False,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> str:
    """Create an OAuth 2.0 (+ PKCE where supported) authorization URL for browser sign-in."""
    uid = get_active_user_id(user_id)
    state_tok = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")

    stored_client_id = client_id.strip()
    stored_client_secret = client_secret.strip()

    if marketplace_id == "etsy":
        ks, secret, full_key = _normalize_etsy_api_key(stored_client_id, stored_client_secret)
        if not ks or not secret:
            raise MarketplaceAuthError(
                "Etsy requires both your Keystring and Shared Secret before starting OAuth (x-api-key must be keystring:shared_secret)."
            )
        stored_client_id = full_key
        stored_client_secret = secret

    now = time.time()
    sess_payload = {
        "user_id": uid,
        "marketplace_id": marketplace_id,
        "client_id": stored_client_id,
        "client_secret": stored_client_secret,
        "redirect_uri": redirect_uri,
        "verifier": verifier,
        "use_sandbox": use_sandbox,
        "created_at": now,
    }
    _OAUTH_STATES[state_tok] = sess_payload
    try:
        conn = get_connection(db_path)
        conn.execute("DELETE FROM oauth_states WHERE expires_at < ?", (now,))
        db_payload = dict(sess_payload)
        db_payload["client_secret"] = encrypt_secret(stored_client_secret)
        conn.execute(
            """
            INSERT OR REPLACE INTO oauth_states (state_token, user_id, marketplace_id, payload_json, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (state_tok, uid, marketplace_id, json.dumps(db_payload), now, now + _OAUTH_STATE_TTL_SECONDS),
        )
    except Exception:
        pass

    if marketplace_id == "reverb":
        host = "sandbox.reverb.com" if use_sandbox else "reverb.com"
        q = urllib.parse.urlencode(
            {
                "client_id": stored_client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "read_listings write_listings read_profile read_orders write_orders",
                "state": state_tok,
            },
            quote_via=urllib.parse.quote,
        )
        return f"https://{host}/oauth/authorize?{q}"

    if marketplace_id == "ebay":
        host = "auth.sandbox.ebay.com" if use_sandbox else "auth.ebay.com"
        q = urllib.parse.urlencode(
            {
                "client_id": stored_client_id,
                "redirect_uri": redirect_uri,  # eBay RuName
                "response_type": "code",
                "scope": _EBAY_OAUTH_SCOPES,
                "state": state_tok,
            },
            quote_via=urllib.parse.quote,
        )
        return f"https://{host}/oauth2/authorize?{q}"

    if marketplace_id == "etsy":
        ks, _, _ = _normalize_etsy_api_key(stored_client_id, stored_client_secret)
        q = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": ks,
                "redirect_uri": redirect_uri,
                "scope": "listings_r listings_w shops_r shops_w transactions_r",
                "state": state_tok,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
            quote_via=urllib.parse.quote,
        )
        return f"https://www.etsy.com/oauth/connect?{q}"

    if marketplace_id == "depop":
        if not stored_client_id or not stored_client_secret:
            raise MarketplaceAuthError(
                "Depop OAuth requires both Client ID and Client Secret before starting authorization."
            )
        q = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": stored_client_id,
                "redirect_uri": redirect_uri,
                "state": state_tok,
                "scope": _DEPOP_OAUTH_SCOPES,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
            quote_via=urllib.parse.quote,
        )
        return f"https://www.depop.com/settings/oauth/apps/?{q}"

    if marketplace_id == "reddit_bst":
        if not stored_client_id or not stored_client_secret:
            raise MarketplaceAuthError(
                "Reddit OAuth requires both Client ID and Client Secret (create a 'web app' at reddit.com/prefs/apps)."
            )
        q = urllib.parse.urlencode(
            {
                "client_id": stored_client_id,
                "response_type": "code",
                "state": state_tok,
                "redirect_uri": redirect_uri,
                "duration": "permanent",
                "scope": "identity read submit privatemessages",
            },
            quote_via=urllib.parse.quote,
        )
        return f"https://www.reddit.com/api/v1/authorize?{q}"

    raise ValueError(f"OAuth2 redirect flow is not configured for {marketplace_id}")


def _pop_oauth_state(state_tok: str, db_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    now = time.time()
    sess = _OAUTH_STATES.pop(state_tok, None)
    try:
        conn = get_connection(db_path)
        row = conn.execute("SELECT * FROM oauth_states WHERE state_token = ?", (state_tok,)).fetchone()
        conn.execute("DELETE FROM oauth_states WHERE state_token = ? OR expires_at < ?", (state_tok, now))
        if row:
            if float(row["expires_at"]) < now:
                return None
            payload = json.loads(row["payload_json"] or "{}")
            payload["user_id"] = row["user_id"]
            payload["marketplace_id"] = row["marketplace_id"]
            if payload.get("client_secret"):
                payload["client_secret"] = decrypt_secret(payload["client_secret"])
            return payload
    except Exception:
        pass
    if sess and (now - float(sess.get("created_at") or now)) <= _OAUTH_STATE_TTL_SECONDS:
        return sess
    return None


def exchange_oauth_code(state_tok: str, code: str, db_path: Optional[Path] = None) -> Dict[str, Any]:
    """Exchange OAuth authorization code for a live access token and verify identity under originating user_id."""
    sess = _pop_oauth_state(state_tok, db_path=db_path)
    if not sess:
        raise MarketplaceAuthError("Invalid or expired OAuth state token.")

    sess_uid = str(sess.get("user_id") or get_active_user_id())
    with user_scope(sess_uid):
        return _exchange_oauth_code_scoped(sess, code, db_path=db_path)


def _exchange_oauth_code_scoped(sess: Dict[str, Any], code: str, db_path: Optional[Path] = None) -> Dict[str, Any]:
    mp_id = sess["marketplace_id"]
    use_sandbox = bool(sess["use_sandbox"])
    client_id = sess["client_id"]
    client_secret = sess["client_secret"]
    redirect_uri = sess["redirect_uri"]

    if mp_id == "reverb":
        host = "sandbox.reverb.com" if use_sandbox else "reverb.com"
        body = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "client_id": client_id,
                "client_secret": client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
            }
        ).encode()
        _, raw = _http_request(
            f"https://{host}/oauth/token",
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            body=body,
        )
        tok = json.loads(raw)
        return save_and_verify_credentials(
            mp_id,
            {
                "access_token": tok["access_token"],
                "refresh_token": tok.get("refresh_token", ""),
                "api_key": client_id,
                "api_secret": client_secret,
                "expires_in": tok.get("expires_in"),
                "use_sandbox": use_sandbox,
            },
            db_path=db_path,
        )

    if mp_id == "ebay":
        host = "api.sandbox.ebay.com" if use_sandbox else "api.ebay.com"
        basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        body = urllib.parse.urlencode(
            {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}
        ).encode()
        _, raw = _http_request(
            f"https://{host}/identity/v1/oauth2/token",
            method="POST",
            headers={
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            body=body,
        )
        tok = json.loads(raw)
        return save_and_verify_credentials(
            mp_id,
            {
                "access_token": tok["access_token"],
                "refresh_token": tok.get("refresh_token", ""),
                "api_key": client_id,
                "api_secret": client_secret,
                "shop_or_user_id": redirect_uri,
                "expires_in": tok.get("expires_in", _DEFAULT_TOKEN_TTL_SECONDS["ebay"]),
                "use_sandbox": use_sandbox,
            },
            db_path=db_path,
        )

    if mp_id == "etsy":
        keystring, shared_secret, full_key = _normalize_etsy_api_key(client_id, client_secret)
        body = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "client_id": keystring,
                "redirect_uri": redirect_uri,
                "code": code,
                "code_verifier": sess["verifier"],
            }
        ).encode()
        _, raw = _http_request(
            "https://api.etsy.com/v3/public/oauth/token",
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            body=body,
        )
        tok = json.loads(raw)
        return save_and_verify_credentials(
            mp_id,
            {
                "access_token": tok["access_token"],
                "refresh_token": tok.get("refresh_token", ""),
                "api_key": full_key,
                "api_secret": shared_secret,
                "expires_in": tok.get("expires_in", _DEFAULT_TOKEN_TTL_SECONDS["etsy"]),
            },
            db_path=db_path,
        )

    if mp_id == "depop":
        base = "https://partnerapi-staging.depop.com" if use_sandbox else "https://partnerapi.depop.com"
        body = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": sess["verifier"],
            }
        ).encode()
        _, raw = _http_request(
            f"{base}/api/v1/oauth2/access-token/",
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            body=body,
        )
        tok = json.loads(raw)
        return save_and_verify_credentials(
            mp_id,
            {
                "access_token": tok["access_token"],
                "refresh_token": tok.get("refresh_token", ""),
                "api_key": client_id,
                "api_secret": client_secret,
                "expires_in": tok.get("expires_in", _DEFAULT_TOKEN_TTL_SECONDS["depop"]),
                "use_sandbox": use_sandbox,
            },
            db_path=db_path,
        )

    if mp_id == "reddit_bst":
        basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        body = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
            }
        ).encode()
        _, raw = _http_request(
            "https://www.reddit.com/api/v1/access_token",
            method="POST",
            headers={
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "User-Agent": "SellEverything-Crosslist/2.0 (by /u/selleverything)",
            },
            body=body,
        )
        tok = json.loads(raw)
        if not tok.get("access_token"):
            raise MarketplaceAuthError(f"Reddit OAuth token exchange failed: {tok}")
        return save_and_verify_credentials(
            mp_id,
            {
                "access_token": tok["access_token"],
                "refresh_token": tok.get("refresh_token", ""),
                "api_key": client_id,
                "api_secret": client_secret,
                "expires_in": tok.get("expires_in", _DEFAULT_TOKEN_TTL_SECONDS["reddit_bst"]),
            },
            db_path=db_path,
        )

    raise ValueError(f"Unsupported OAuth marketplace: {mp_id}")


def refresh_marketplace_token(
    marketplace_id: str,
    db_path: Optional[Path] = None,
    force: bool = False,
    lead_seconds: float = 300.0,
    user_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Proactively refresh expiring OAuth access tokens (Etsy, eBay, Reverb, Depop) with per-user+channel locking."""
    uid = get_active_user_id(user_id)
    lock = _get_refresh_lock(marketplace_id, user_id=uid)
    with lock:
        conn = get_connection(db_path)
        row = conn.execute(
            "SELECT * FROM marketplace_credentials WHERE user_id = ? AND marketplace_id = ?",
            (uid, marketplace_id),
        ).fetchone()
        if not row:
            return None
        cred = _decrypt_cred_dict(row_to_dict(row))
        refresh_tok = (cred.get("refresh_token") or "").strip()
        if not refresh_tok:
            return cred

        now = time.time()
        expires_at = cred.get("token_expires_at")
        if expires_at is None and marketplace_id in _DEFAULT_TOKEN_TTL_SECONDS and cred.get("verified_at"):
            expires_at = float(cred["verified_at"]) + _DEFAULT_TOKEN_TTL_SECONDS[marketplace_id]

        if not force:
            if expires_at is None or now < (float(expires_at) - float(lead_seconds)):
                return cred

        use_sandbox = bool(cred.get("use_sandbox"))
        new_access = ""
        new_refresh = refresh_tok
        new_expires_in: Optional[float] = None

        if marketplace_id == "etsy":
            keystring, _, _ = _normalize_etsy_api_key(cred.get("api_key", ""), cred.get("api_secret", ""))
            if not keystring:
                return cred
            body = urllib.parse.urlencode(
                {
                    "grant_type": "refresh_token",
                    "client_id": keystring,
                    "refresh_token": refresh_tok,
                }
            ).encode()
            _, raw = _http_request(
                "https://api.etsy.com/v3/public/oauth/token",
                method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                body=body,
            )
            tok = json.loads(raw)
            new_access = str(tok.get("access_token") or "").strip()
            if tok.get("refresh_token"):
                new_refresh = str(tok["refresh_token"]).strip()
            new_expires_in = float(tok.get("expires_in") or _DEFAULT_TOKEN_TTL_SECONDS["etsy"])

        elif marketplace_id == "ebay":
            client_id = (cred.get("api_key") or "").strip()
            client_secret = (cred.get("api_secret") or "").strip()
            if not client_id or not client_secret:
                return cred
            host = "api.sandbox.ebay.com" if use_sandbox else "api.ebay.com"
            basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
            def _refresh_ebay(scope_str: str) -> str:
                req_body = urllib.parse.urlencode(
                    {
                        "grant_type": "refresh_token",
                        "refresh_token": refresh_tok,
                        "scope": scope_str,
                    }
                ).encode()
                _, resp_raw = _http_request(
                    f"https://{host}/identity/v1/oauth2/token",
                    method="POST",
                    headers={
                        "Authorization": f"Basic {basic}",
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Accept": "application/json",
                    },
                    body=req_body,
                )
                return resp_raw

            try:
                raw = _refresh_ebay(_EBAY_OAUTH_SCOPES)
            except MarketplaceAuthError as exc:
                if "invalid_scope" in str(exc).lower():
                    raw = _refresh_ebay(_EBAY_OAUTH_SCOPES_BASE)
                else:
                    raise
            tok = json.loads(raw)
            new_access = str(tok.get("access_token") or "").strip()
            if tok.get("refresh_token"):
                new_refresh = str(tok["refresh_token"]).strip()
            new_expires_in = float(tok.get("expires_in") or _DEFAULT_TOKEN_TTL_SECONDS["ebay"])

        elif marketplace_id == "reverb":
            client_id = (cred.get("api_key") or "").strip()
            client_secret = (cred.get("api_secret") or "").strip()
            if not client_id or not client_secret:
                return cred
            host = "sandbox.reverb.com" if use_sandbox else "reverb.com"
            body = urllib.parse.urlencode(
                {
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_tok,
                }
            ).encode()
            _, raw = _http_request(
                f"https://{host}/oauth/token",
                method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                body=body,
            )
            tok = json.loads(raw)
            new_access = str(tok.get("access_token") or "").strip()
            if tok.get("refresh_token"):
                new_refresh = str(tok["refresh_token"]).strip()
            if tok.get("expires_in"):
                new_expires_in = float(tok["expires_in"])

        elif marketplace_id == "depop":
            client_id = (cred.get("api_key") or "").strip()
            client_secret = (cred.get("api_secret") or "").strip()
            if not client_id or not client_secret:
                return cred
            base = "https://partnerapi-staging.depop.com" if use_sandbox else "https://partnerapi.depop.com"
            body = urllib.parse.urlencode(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_tok,
                    "client_id": client_id,
                    "client_secret": client_secret,
                }
            ).encode()
            _, raw = _http_request(
                f"{base}/api/v1/oauth2/access-token/",
                method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                body=body,
            )
            tok = json.loads(raw)
            new_access = str(tok.get("access_token") or "").strip()
            if tok.get("refresh_token"):
                new_refresh = str(tok["refresh_token"]).strip()
            new_expires_in = float(tok.get("expires_in") or _DEFAULT_TOKEN_TTL_SECONDS["depop"])
        elif marketplace_id == "reddit_bst":
            client_id = (cred.get("api_key") or "").strip()
            client_secret = (cred.get("api_secret") or "").strip()
            if not client_id or not client_secret:
                return cred
            basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
            body = urllib.parse.urlencode(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_tok,
                }
            ).encode()
            _, raw = _http_request(
                "https://www.reddit.com/api/v1/access_token",
                method="POST",
                headers={
                    "Authorization": f"Basic {basic}",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                    "User-Agent": "SellEverything-Crosslist/2.0 (by /u/selleverything)",
                },
                body=body,
            )
            tok = json.loads(raw)
            new_access = str(tok.get("access_token") or "").strip()
            if tok.get("refresh_token"):
                new_refresh = str(tok["refresh_token"]).strip()
            new_expires_in = float(tok.get("expires_in") or _DEFAULT_TOKEN_TTL_SECONDS["reddit_bst"])
        else:
            return cred

        if not new_access:
            raise MarketplaceAuthError(f"OAuth token refresh for {marketplace_id} did not return an access_token.")

        refreshed_now = time.time()
        new_expires_at = (refreshed_now + max(60.0, new_expires_in)) if new_expires_in else None
        conn.execute(
            """
            UPDATE marketplace_credentials
            SET access_token = ?, refresh_token = ?, verified_at = ?, token_expires_at = ?
            WHERE user_id = ? AND marketplace_id = ?
            """,
            (encrypt_secret(new_access), encrypt_secret(new_refresh), refreshed_now, new_expires_at, uid, marketplace_id),
        )
        log_sync_event(
            "oauth_token_refreshed",
            f"Automatically refreshed OAuth access token for {marketplace_id}"
            + (f" (next expiry in {int(new_expires_in)}s)" if new_expires_in else ""),
            marketplace_id=marketplace_id,
            details={"expires_in": int(new_expires_in) if new_expires_in else None, "rotated_refresh": new_refresh != refresh_tok},
            db_path=db_path,
            user_id=uid,
        )
        cred["access_token"] = new_access
        cred["refresh_token"] = new_refresh
        cred["verified_at"] = refreshed_now
        cred["token_expires_at"] = new_expires_at
        return cred


def refresh_expiring_oauth_tokens(
    db_path: Optional[Path] = None,
    lead_seconds: float = 300.0,
) -> Dict[str, Any]:
    """Scan all authenticated channels across all users with refresh_tokens and proactively renew expiring tokens."""
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT user_id, marketplace_id, verified_at, token_expires_at FROM marketplace_credentials WHERE refresh_token != ''"
    ).fetchall()
    refreshed: List[str] = []
    errors: List[Dict[str, str]] = []
    for row in rows:
        uid = row["user_id"]
        mp_id = row["marketplace_id"]
        old_verified = row["verified_at"]
        with user_scope(uid):
            try:
                updated = refresh_marketplace_token(mp_id, db_path=db_path, force=False, lead_seconds=lead_seconds, user_id=uid)
                if updated and updated.get("verified_at") != old_verified:
                    refreshed.append(mp_id)
            except Exception as exc:
                err_msg = str(exc)
                errors.append({"user_id": uid, "marketplace_id": mp_id, "error": err_msg})
                log_sync_event(
                    "oauth_token_refresh_error",
                    f"Failed to auto-refresh OAuth token for {mp_id}: {err_msg}",
                    marketplace_id=mp_id,
                    db_path=db_path,
                    user_id=uid,
                )
    return {"refreshed": refreshed, "errors": errors}


def _map_category(raw_cat: str) -> str:
    low = (raw_cat or "").lower()
    if "acoustic" in low:
        return "Acoustic Guitars"
    if "bass" in low:
        return "Basses"
    if "amp" in low or "cabinet" in low:
        return "Amplifiers"
    if "pedal" in low or "effect" in low or "stomp" in low:
        return "Effects Pedals"
    if "synth" in low or "keyboard" in low or "piano" in low:
        return "Synths & Keyboards"
    if "drum" in low or "percussion" in low or "cymbal" in low:
        return "Drums & Percussion"
    if "mic" in low or "studio" in low or "audio" in low or "interface" in low or "mixer" in low:
        return "Pro Audio / Studio"
    return "Electric Guitars"


def _map_condition(raw_cond: str) -> str:
    low = (raw_cond or "").lower()
    if "like new" in low or "like_new" in low or "excellent" in low or "2750" in low:
        return "Excellent"
    if "mint" in low or "new" in low or "1500" in low or "1000" in low:
        return "Mint"
    if "very good" in low or "3000" in low:
        return "Very Good"
    if "good" in low or "4000" in low:
        return "Good"
    if "fair" in low or "acceptable" in low or "5000" in low:
        return "Fair"
    if "poor" in low or "parts" in low or "7000" in low:
        return "Poor"
    return "Very Good"


def fetch_my_for_sale_listings(marketplace_id: str, db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Authenticate as the seller using saved credentials and fetch ONLY their live for-sale listings."""
    cred = refresh_marketplace_token(marketplace_id, db_path=db_path)
    if not cred:
        raise MarketplaceAuthError(
            f"You are not authenticated on {marketplace_id}. Authenticate your seller account first to fetch your live for-sale listings."
        )
    use_sandbox = bool(cred["use_sandbox"])

    if marketplace_id == "reverb":
        return _fetch_reverb_live_listings(cred["access_token"], use_sandbox)
    if marketplace_id == "ebay":
        return _fetch_ebay_live_listings(cred["access_token"], use_sandbox)
    if marketplace_id == "etsy":
        return _fetch_etsy_live_listings(cred["api_key"], cred["access_token"], cred["shop_or_user_id"])
    if marketplace_id == "bonanza":
        return _fetch_bonanza_live_listings(cred["api_key"], cred["api_secret"], cred["shop_or_user_id"])
    if marketplace_id == "facebook":
        return _fetch_facebook_live_listings(cred["access_token"], cred["shop_or_user_id"])
    if marketplace_id == "depop":
        return _fetch_depop_live_listings(cred["access_token"], use_sandbox)
    if marketplace_id == "stockx":
        return _fetch_stockx_live_listings(cred["api_key"], cred["access_token"])

    raise MarketplaceAuthError(f"{marketplace_id} has no live public seller listing API.")


def _fetch_reverb_live_listings(access_token: str, use_sandbox: bool) -> List[Dict[str, Any]]:
    base = "https://sandbox.reverb.com/api" if use_sandbox else "https://api.reverb.com/api"
    next_url: Optional[str] = f"{base}/my/listings?state=live&per_page=50"
    results: List[Dict[str, Any]] = []
    pages = 0

    while next_url and pages < 20:
        pages += 1
        _, raw = _http_request(
            next_url,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept-Version": "3.0",
                "Accept": "application/hal+json",
            },
        )
        data = json.loads(raw)
        listings = data.get("listings") or (data.get("_embedded") or {}).get("listings") or []
        for l in listings:
            state_slug = (l.get("state") or {}).get("slug", "live")
            if state_slug not in ("live", "published", "for_sale"):
                continue
            qty = int(l.get("inventory") if l.get("inventory") is not None else 1)
            if qty < 1:
                continue
            cats = l.get("categories") or []
            cat_name = cats[0].get("full_name", "") if cats else ""
            stats = l.get("stats") or {}
            photo_urls: List[str] = []
            for ph in l.get("photos") or []:
                ph_links = ph.get("_links") or {}
                for size_key in ("full", "large_crop", "small_crop", "thumbnail"):
                    href = (ph_links.get(size_key) or {}).get("href")
                    if href:
                        photo_urls.append(str(href))
                        break
            results.append(
                {
                    "remote_id": str(l["id"]),
                    "sku": str(l.get("sku") or f"REV-{l['id']}"),
                    "title": str(l.get("title") or "").strip(),
                    "description": str(l.get("description") or "").strip(),
                    "brand": str(l.get("make") or "Unknown"),
                    "model": str(l.get("model") or "Standard"),
                    "category": _map_category(cat_name or l.get("title", "")),
                    "condition": _map_condition((l.get("condition") or {}).get("display_name", "")),
                    "year": str(l.get("year") or ""),
                    "finish_color": str(l.get("finish") or ""),
                    "serial_number": str(l.get("serial_number") or ""),
                    "price": float((l.get("price") or {}).get("amount") or 0.0),
                    "quantity": qty,
                    "watchers_count": int(stats.get("watches") or l.get("watches_count") or 0),
                    "views_count": int(stats.get("views") or 0),
                    "url": ((l.get("_links") or {}).get("web") or {}).get("href", ""),
                    "image_urls": photo_urls[:10],
                }
            )
        nxt = ((data.get("_links") or {}).get("next") or {}).get("href")
        next_url = nxt if nxt and nxt != next_url else None
    return results


def _fetch_ebay_live_listings(access_token: str, use_sandbox: bool) -> List[Dict[str, Any]]:
    base = "https://api.sandbox.ebay.com" if use_sandbox else "https://api.ebay.com"
    results: List[Dict[str, Any]] = []

    # 1. Try modern Sell Inventory REST API first
    try:
        _, raw = _http_request(
            f"{base}/sell/inventory/v1/inventory_item?limit=100",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
        )
        inv_data = json.loads(raw)
        for item in inv_data.get("inventoryItems", []):
            sku = item.get("sku", "")
            avail = int(((item.get("availability") or {}).get("shipToLocationAvailability") or {}).get("quantity") or 0)
            if avail < 1:
                continue
            prod = item.get("product") or {}
            aspects = prod.get("aspects") or {}
            brand = (aspects.get("Brand") or [prod.get("brand") or "Unknown"])[0]
            model = (aspects.get("Model") or ["Standard"])[0]
            # Look up published offer for price & listingId
            price = 0.0
            listing_id = sku
            try:
                _, offer_raw = _http_request(
                    f"{base}/sell/inventory/v1/offer?sku={urllib.parse.quote(sku)}",
                    headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
                )
                offers = json.loads(offer_raw).get("offers", [])
                pub = next((o for o in offers if o.get("status") == "PUBLISHED"), None)
                if not pub:
                    continue
                price = float(((pub.get("pricingSummary") or {}).get("price") or {}).get("value") or 0.0)
                listing_id = str((pub.get("listing") or {}).get("listingId") or pub.get("offerId") or sku)
            except MarketplaceAuthError:
                pass
            results.append(
                {
                    "remote_id": listing_id,
                    "sku": sku,
                    "title": str(prod.get("title") or sku),
                    "description": str(prod.get("description") or ""),
                    "brand": str(brand),
                    "model": str(model),
                    "category": _map_category(prod.get("title", "")),
                    "condition": _map_condition(item.get("condition", "")),
                    "year": str((aspects.get("Model Year") or [""])[0]),
                    "finish_color": str((aspects.get("Color") or aspects.get("Body Color") or [""])[0]),
                    "serial_number": "",
                    "price": price if price > 0 else 100.0,
                    "quantity": avail,
                }
            )
    except MarketplaceAuthError:
        pass

    if results:
        return results

    # 2. Fallback / web-created listings via Trading API GetMyeBaySelling
    xml_body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<GetMyeBaySellingRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
        "<ActiveList><Include>true</Include><Pagination><EntriesPerPage>100</EntriesPerPage><PageNumber>1</PageNumber></Pagination></ActiveList>"
        "<DetailLevel>ReturnAll</DetailLevel>"
        "</GetMyeBaySellingRequest>"
    ).encode("utf-8")
    _, raw_xml = _http_request(
        f"{base}/ws/api.dll",
        method="POST",
        headers={
            "X-EBAY-API-CALL-NAME": "GetMyeBaySelling",
            "X-EBAY-API-SITEID": "0",
            "X-EBAY-API-COMPATIBILITY-LEVEL": "1271",
            "X-EBAY-API-IAF-TOKEN": access_token,
            "Content-Type": "text/xml",
        },
        body=xml_body,
    )
    root = ET.fromstring(raw_xml)
    ns = {"e": "urn:ebay:apis:eBLBaseComponents"}
    for it in root.findall(".//e:ActiveList/e:ItemArray/e:Item", namespaces=ns):
        item_id = it.findtext("e:ItemID", default="", namespaces=ns)
        title = it.findtext("e:Title", default="", namespaces=ns)
        sku = it.findtext("e:SKU", default=f"EBY-{item_id}", namespaces=ns)
        qty_avail = int(it.findtext("e:QuantityAvailable", default="1", namespaces=ns) or 1)
        price_txt = it.findtext(".//e:SellingStatus/e:CurrentPrice", default="0", namespaces=ns) or "0"
        cond_txt = it.findtext("e:ConditionDisplayName", default="Very Good", namespaces=ns)
        cat_txt = it.findtext(".//e:PrimaryCategory/e:CategoryName", default="", namespaces=ns)
        if qty_avail < 1:
            continue
        results.append(
            {
                "remote_id": item_id,
                "sku": sku or f"EBY-{item_id}",
                "title": title,
                "description": title,
                "brand": title.split()[0] if title else "Custom",
                "model": " ".join(title.split()[1:3]) if len(title.split()) > 1 else "Standard",
                "category": _map_category(cat_txt or title),
                "condition": _map_condition(cond_txt),
                "year": "",
                "finish_color": "",
                "serial_number": "",
                "price": float(price_txt),
                "quantity": qty_avail,
                "url": it.findtext(".//e:ListingDetails/e:ViewItemURL", default="", namespaces=ns),
            }
        )
    return results


def _fetch_etsy_live_listings(api_key: str, access_token: str, shop_id: str) -> List[Dict[str, Any]]:
    if not shop_id:
        raise MarketplaceAuthError("Etsy Shop ID is required. Re-authenticate Etsy to auto-detect your Shop ID.")
    results: List[Dict[str, Any]] = []
    offset = 0
    limit = 100
    while True:
        _, raw = _http_request(
            f"https://openapi.etsy.com/v3/application/shops/{urllib.parse.quote(shop_id)}/listings/active?limit={limit}&offset={offset}",
            headers={
                "x-api-key": api_key,
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
        )
        data = json.loads(raw)
        rows = data.get("results") or []
        if not rows:
            break
        for l in rows:
            qty = int(l.get("quantity") or 0)
            if qty < 1:
                continue
            p_obj = l.get("price") or {}
            divisor = float(p_obj.get("divisor") or 100.0)
            amount = float(p_obj.get("amount") or 0.0) / divisor
            skus = l.get("skus") or []
            results.append(
                {
                    "remote_id": str(l["listing_id"]),
                    "sku": str(skus[0] if skus else f"ETS-{l['listing_id']}"),
                    "title": str(l.get("title") or "").strip(),
                    "description": str(l.get("description") or "").strip(),
                    "brand": str(l.get("shop_section_id") or "Etsy"),
                    "model": "Vintage / Boutique",
                    "category": _map_category(l.get("title", "")),
                    "condition": "Very Good",
                    "year": str(l.get("when_made") or ""),
                    "finish_color": "",
                    "serial_number": "",
                    "price": round(amount, 2),
                    "quantity": qty,
                    "url": str(l.get("url") or ""),
                }
            )
        offset += len(rows)
        if offset >= int(data.get("count") or 0):
            break
    return results


def _fetch_bonanza_live_listings(dev_name: str, cert_name: str, booth_name: str) -> List[Dict[str, Any]]:
    form_data = urllib.parse.urlencode(
        {
            "getBoothItemsRequest": json.dumps(
                {"boothName": booth_name, "boothItemStatus": ["for_sale"], "resultsPerPage": 100}
            )
        }
    ).encode("utf-8")
    _, raw = _http_request(
        "https://api.bonanza.com/api_requests/secure_request",
        method="POST",
        headers={
            "X-BONANZLE-API-DEV-NAME": dev_name,
            "X-BONANZLE-API-CERT-NAME": cert_name,
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        },
        body=form_data,
    )
    data = json.loads(raw)
    items = ((data.get("getBoothItemsResponse") or {}).get("items")) or []
    results: List[Dict[str, Any]] = []
    for it in items:
        qty = int(it.get("quantity") or 1)
        if qty < 1:
            continue
        results.append(
            {
                "remote_id": str(it.get("itemID") or ""),
                "sku": str(it.get("sku") or f"BON-{it.get('itemID')}"),
                "title": str(it.get("title") or ""),
                "description": str(it.get("description") or ""),
                "brand": "Unknown",
                "model": "Standard",
                "category": _map_category(it.get("title", "")),
                "condition": _map_condition(it.get("condition") or ""),
                "year": "",
                "finish_color": "",
                "serial_number": "",
                "price": float(it.get("price") or 0.0),
                "quantity": qty,
                "url": str(it.get("viewItemURL") or ""),
            }
        )
    return results


def _fetch_facebook_live_listings(access_token: str, catalog_id: str) -> List[Dict[str, Any]]:
    _, raw = _http_request(
        f"https://graph.facebook.com/v20.0/{urllib.parse.quote(catalog_id)}/products"
        f"?fields=id,retailer_id,name,description,brand,condition,price,availability,inventory,image_url,url&limit=100"
        f"&access_token={urllib.parse.quote(access_token)}",
        headers={"Accept": "application/json"},
    )
    data = json.loads(raw)
    results: List[Dict[str, Any]] = []
    for p in data.get("data", []):
        if p.get("availability") not in ("in stock", "available for order", None):
            continue
        qty = int(p.get("inventory") if p.get("inventory") is not None else 1)
        if qty < 1:
            continue
        price_str = str(p.get("price") or "0").replace("$", "").replace(",", "").split()[0]
        img_url = str(p.get("image_url") or "").strip()
        results.append(
            {
                "remote_id": str(p["id"]),
                "sku": str(p.get("retailer_id") or f"FB-{p['id']}"),
                "title": str(p.get("name") or ""),
                "description": str(p.get("description") or ""),
                "brand": str(p.get("brand") or "Unknown"),
                "model": "Standard",
                "category": _map_category(p.get("name", "")),
                "condition": _map_condition(p.get("condition", "")),
                "year": "",
                "finish_color": "",
                "serial_number": "",
                "price": float(price_str or 0.0),
                "quantity": qty,
                "url": str(p.get("url") or ""),
                "image_urls": [img_url] if img_url else [],
            }
        )
    return results


def _fetch_depop_live_listings(access_token: str, use_sandbox: bool) -> List[Dict[str, Any]]:
    base = "https://partnerapi-staging.depop.com" if use_sandbox else "https://partnerapi.depop.com"
    results: List[Dict[str, Any]] = []
    cursor: Optional[str] = None
    pages = 0

    while pages < 20:
        pages += 1
        params: Dict[str, str] = {"state": "selling", "limit": "100", "sort_by": "created_date_desc"}
        if cursor:
            params["cursor"] = cursor
        q = urllib.parse.urlencode(params)
        _, raw = _http_request(
            f"{base}/api/v1/products/?{q}",
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
        data = json.loads(raw)
        products = data.get("data") or []
        for p in products:
            status_val = str(p.get("status") or "STATUS_ONSALE").upper()
            if status_val not in ("STATUS_ONSALE", "ONSALE", "SELLING", ""):
                continue
            qty = int(p.get("quantity") if p.get("quantity") is not None else 1)
            if qty < 1:
                continue
            pid = str(p.get("product_id") or "")
            slug = str(p.get("slug") or "")
            sku = str(p.get("sku") or (f"DEP-{pid}" if pid else f"DEP-{slug}"))
            desc = str(p.get("description") or "").strip()
            first_line = next((ln.strip() for ln in desc.splitlines() if ln.strip()), "")
            brand = str(p.get("brand_name") or p.get("brand") or "Unknown").strip() or "Unknown"
            title = (first_line[:110] if first_line else f"{brand} {p.get('product_type') or 'Item'}").strip()
            price_raw = p.get("current_price") or p.get("price_amount") or "0"
            try:
                price = float(str(price_raw).replace("$", "").replace(",", "").strip() or 0.0)
            except ValueError:
                price = 0.0
            colours = p.get("colour") or []
            finish = ", ".join(str(c) for c in colours) if isinstance(colours, list) else str(colours or "")
            pic_urls = [
                str(pic.get("url")).strip()
                for pic in (p.get("pictures") or [])
                if isinstance(pic, dict) and pic.get("url")
            ]
            results.append(
                {
                    "remote_id": pid or slug,
                    "sku": sku,
                    "title": title,
                    "description": desc,
                    "brand": brand,
                    "model": str(p.get("product_type") or "Standard"),
                    "category": _map_category(f"{title} {p.get('product_type') or ''}"),
                    "condition": _map_condition(str(p.get("condition") or "Very Good")),
                    "year": "",
                    "finish_color": finish,
                    "serial_number": "",
                    "price": round(price, 2),
                    "quantity": qty,
                    "url": f"https://www.depop.com/products/{urllib.parse.quote(slug or pid)}/" if (slug or pid) else "",
                    "image_urls": pic_urls[:10],
                }
            )
        meta = data.get("meta") or {}
        next_cursor = meta.get("cursor")
        if not meta.get("has_more") or not next_cursor or next_cursor == cursor:
            break
        cursor = str(next_cursor)

    return results


def _fetch_stockx_live_listings(api_key: str, access_token: str) -> List[Dict[str, Any]]:
    """Fetch active StockX seller Ask listings via StockX Public API v2."""
    results: List[Dict[str, Any]] = []
    page_num = 1
    while page_num <= 10:
        _, raw = _http_request(
            f"https://api.stockx.com/v2/selling/listings?pageNumber={page_num}&pageSize=50&listingStatuses=ACTIVE",
            headers={
                "x-api-key": api_key,
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
        )
        data = json.loads(raw or "{}")
        listings = data.get("listings") or []
        for lst in listings:
            status_val = str(lst.get("status") or "ACTIVE").upper()
            if status_val not in ("ACTIVE", ""):
                continue
            lid = str(lst.get("listingId") or lst.get("id") or "").strip()
            if not lid:
                continue
            prod = lst.get("product") or {}
            variant = lst.get("variant") or {}
            title = str(prod.get("productName") or prod.get("title") or f"StockX Listing {lid}").strip()
            style_id = str(prod.get("styleId") or lst.get("sku") or f"STX-{lid[:8]}").strip()
            brand = str(prod.get("brand") or "Unknown").strip() or "Unknown"
            size_val = str(variant.get("variantValue") or "").strip()
            amt = lst.get("amount") or (lst.get("ask") or {}).get("amount") or "0"
            try:
                price = float(str(amt).replace("$", "").replace(",", "").strip() or 0.0)
            except ValueError:
                price = 0.0
            if size_val and size_val.lower() not in title.lower():
                title = f"{title} (Size {size_val})"
            results.append(
                {
                    "remote_id": lid,
                    "sku": style_id,
                    "title": title,
                    "description": f"{title} — StockX Authenticated Deadstock Ask (Style: {style_id}).",
                    "brand": brand,
                    "model": style_id,
                    "category": _map_category(f"{title} {prod.get('productType') or 'Sneakers'}"),
                    "condition": "Brand New",
                    "year": "",
                    "finish_color": str(prod.get("colorway") or ""),
                    "serial_number": "",
                    "price": round(price, 2),
                    "quantity": 1,
                    "url": f"https://stockx.com/search?s={urllib.parse.quote(style_id)}",
                    "image_urls": [],
                }
            )
        if not data.get("hasNextPage") or not listings:
            break
        page_num += 1
    return results


def parse_seller_export_text(marketplace_id: str, raw_text: str) -> List[Dict[str, Any]]:
    """Parse a user-supplied JSON or CSV seller export file for marketplaces without public APIs."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Provide a CSV or JSON export of your for-sale listings.")

    rows: List[Dict[str, Any]] = []
    if text.startswith("[") or text.startswith("{"):
        parsed = json.loads(text)
        raw_list = parsed if isinstance(parsed, list) else parsed.get("listings") or parsed.get("items") or []
        for idx, entry in enumerate(raw_list):
            rows.append(_normalize_export_row(marketplace_id, entry, idx))
    else:
        reader = csv.DictReader(io.StringIO(text))
        for idx, entry in enumerate(reader):
            rows.append(_normalize_export_row(marketplace_id, entry, idx))

    if not rows:
        raise ValueError("No valid for-sale listings found in the uploaded CSV/JSON export.")
    return rows


def _normalize_export_row(marketplace_id: str, entry: Dict[str, Any], idx: int) -> Dict[str, Any]:
    lower = {str(k).strip().lower(): v for k, v in entry.items() if k is not None}
    title = str(lower.get("title") or lower.get("item title") or lower.get("name") or "").strip()
    if not title:
        raise ValueError(f"Export row {idx + 1} is missing a 'title' column.")
    raw_price = str(lower.get("price") or lower.get("listing price") or lower.get("amount") or "0")
    price = float(raw_price.replace("$", "").replace(",", "").strip() or 0.0)
    qty = int(float(str(lower.get("quantity") or lower.get("qty") or lower.get("inventory") or "1").strip() or 1))
    return {
        "remote_id": str(lower.get("remote_id") or lower.get("listing_id") or lower.get("id") or f"{marketplace_id[:3].upper()}-EXP-{idx + 1}"),
        "sku": str(lower.get("sku") or f"{marketplace_id[:3].upper()}-{idx + 1:03d}"),
        "title": title,
        "description": str(lower.get("description") or f"Imported from {marketplace_id} seller export"),
        "brand": str(lower.get("brand") or lower.get("make") or "Unknown"),
        "model": str(lower.get("model") or "Standard"),
        "category": _map_category(
            " ".join(
                part
                for part in (
                    str(lower.get("category") or "").strip(),
                    str(lower.get("top_category") or "").strip().replace("-", " "),
                    str(lower.get("sub_category") or "").strip().replace("-", " "),
                )
                if part
            )
            or title
        ),
        "condition": _map_condition(str(lower.get("condition") or "Very Good")),
        "year": str(lower.get("year") or ""),
        "finish_color": str(lower.get("finish_color") or lower.get("color") or lower.get("finish") or ""),
        "serial_number": str(lower.get("serial_number") or lower.get("serial") or ""),
        "price": price,
        "quantity": max(1, qty),
    }
