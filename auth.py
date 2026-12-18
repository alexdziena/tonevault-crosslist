"""Multi-user authentication (Supabase Auth JWT/JWKS), invite-only allowlist, API tokens, and at-rest secret encryption."""

from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import jwt
from cryptography.fernet import Fernet, InvalidToken

DEFAULT_USER_ID = "default-owner"
_CURRENT_USER_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "tonevault_current_user_id",
    default=DEFAULT_USER_ID,
)

_JWKS_CACHE_LOCK = threading.Lock()
_JWKS_CACHE: Dict[str, Any] = {"url": "", "keys": {}, "fetched_at": 0.0}
_JWKS_TTL_SECONDS = 600.0
_ENC_PREFIX = "enc:v1:"
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AuthRequiredError(Exception):
    """Raised when a request lacks valid authentication credentials (HTTP 401)."""


class InviteOnlyAccessError(Exception):
    """Raised when an authenticated user's email is not on the invite-only allowlist (HTTP 403)."""


class AdminRequiredError(Exception):
    """Raised when a non-admin attempts an admin-only operation (HTTP 403)."""


def get_active_user_id(user_id: Optional[str] = None) -> str:
    """Return explicit user_id if given, otherwise the active request/task tenant user_id."""
    if user_id and str(user_id).strip():
        return str(user_id).strip()
    return _CURRENT_USER_ID.get() or DEFAULT_USER_ID


@contextlib.contextmanager
def user_scope(user_id: str) -> Iterator[str]:
    """Bind the active tenant user_id for the duration of a request or background worker iteration."""
    clean_uid = str(user_id or DEFAULT_USER_ID).strip() or DEFAULT_USER_ID
    tok = _CURRENT_USER_ID.set(clean_uid)
    try:
        yield clean_uid
    finally:
        _CURRENT_USER_ID.reset(tok)


def is_supabase_auth_enabled() -> bool:
    """Return True when Supabase Auth environment variables are configured."""
    url = os.environ.get("SUPABASE_URL", "").strip()
    anon = os.environ.get("SUPABASE_ANON_KEY", "").strip()
    return bool(url and anon)


def get_supabase_url() -> str:
    return os.environ.get("SUPABASE_URL", "").strip().rstrip("/")


def get_supabase_anon_key() -> str:
    return os.environ.get("SUPABASE_ANON_KEY", "").strip()


def get_admin_emails() -> List[str]:
    raw = os.environ.get("ADMIN_EMAILS", "").strip()
    if not raw:
        raw = os.environ.get("REQUIRE_CF_ACCESS_EMAIL", "").strip()
    out: List[str] = []
    for part in raw.split(","):
        em = part.strip().lower()
        if em and _EMAIL_RE.fullmatch(em) and em not in out:
            out.append(em)
    return out


def get_public_auth_config() -> Dict[str, Any]:
    """Return safe public auth configuration consumed by the browser SPA."""
    enabled = is_supabase_auth_enabled()
    providers_raw = os.environ.get("SUPABASE_SOCIAL_PROVIDERS", "google,facebook").strip()
    social_providers = [p.strip().lower() for p in providers_raw.split(",") if p.strip()]
    return {
        "enabled": enabled,
        "provider": "supabase" if enabled else "local",
        "supabase_url": get_supabase_url() if enabled else "",
        "supabase_anon_key": get_supabase_anon_key() if enabled else "",
        "invite_only": True,
        "social_providers": social_providers,
        "passkeys_enabled": os.environ.get("SUPABASE_PASSKEYS_ENABLED", "1").strip().lower() not in ("0", "false", "no"),
    }


def _get_fernet() -> Optional[Fernet]:
    raw_key = os.environ.get("TONEVAULT_ENCRYPTION_KEY", "").strip()
    if not raw_key:
        return None
    # Accept either a standard 44-char urlsafe base64 Fernet key or derive one deterministically via SHA-256
    try:
        return Fernet(raw_key.encode("utf-8"))
    except Exception:
        derived = base64.urlsafe_b64encode(hashlib.sha256(raw_key.encode("utf-8")).digest())
        return Fernet(derived)


def encrypt_secret(plaintext: Optional[str]) -> str:
    """Encrypt a sensitive credential field at rest when TONEVAULT_ENCRYPTION_KEY is configured."""
    val = str(plaintext or "")
    if not val:
        return ""
    if val.startswith(_ENC_PREFIX):
        return val
    f = _get_fernet()
    if not f:
        return val
    token = f.encrypt(val.encode("utf-8")).decode("ascii")
    return f"{_ENC_PREFIX}{token}"


def decrypt_secret(ciphertext: Optional[str]) -> str:
    """Decrypt a stored credential field; transparently handles legacy plaintext values."""
    val = str(ciphertext or "")
    if not val:
        return ""
    if not val.startswith(_ENC_PREFIX):
        return val
    f = _get_fernet()
    if not f:
        raise RuntimeError(
            "TONEVAULT_ENCRYPTION_KEY is required to decrypt stored marketplace credentials."
        )
    raw_tok = val[len(_ENC_PREFIX):].encode("ascii")
    try:
        return f.decrypt(raw_tok).decode("utf-8")
    except InvalidToken as exc:
        raise RuntimeError("Failed to decrypt stored marketplace credential: invalid encryption key.") from exc


def _fetch_supabase_jwks(force_refresh: bool = False) -> Dict[str, Any]:
    """Fetch and cache Supabase Auth JWKS public keys via strict TLS."""
    sb_url = get_supabase_url()
    if not sb_url:
        return {}
    jwks_url = f"{sb_url}/auth/v1/.well-known/jwks.json"
    now = time.time()
    with _JWKS_CACHE_LOCK:
        if (
            not force_refresh
            and _JWKS_CACHE["url"] == jwks_url
            and _JWKS_CACHE["keys"]
            and (now - _JWKS_CACHE["fetched_at"]) < _JWKS_TTL_SECONDS
        ):
            return dict(_JWKS_CACHE["keys"])

    from marketplace_auth import _get_ssl_context

    req = urllib.request.Request(
        jwks_url,
        headers={"Accept": "application/json", "User-Agent": "ToneVault-Auth/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0, context=_get_ssl_context()) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        raise AuthRequiredError(f"Unable to fetch Supabase JWKS keys: {exc}") from exc

    keys_by_kid: Dict[str, Any] = {}
    for jwk_obj in payload.get("keys") or []:
        kid = str(jwk_obj.get("kid") or "").strip()
        kty = str(jwk_obj.get("kty") or "").upper()
        alg = str(jwk_obj.get("alg") or "").upper()
        try:
            if kty == "EC" or alg.startswith("ES"):
                pub = jwt.algorithms.ECAlgorithm.from_jwk(json.dumps(jwk_obj))
            elif kty == "RSA" or alg.startswith("RS"):
                pub = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwk_obj))
            else:
                continue
            keys_by_kid[kid or "__default__"] = (pub, alg or ("ES256" if kty == "EC" else "RS256"))
        except Exception:
            continue

    with _JWKS_CACHE_LOCK:
        _JWKS_CACHE["url"] = jwks_url
        _JWKS_CACHE["keys"] = keys_by_kid
        _JWKS_CACHE["fetched_at"] = now
    return dict(keys_by_kid)


def verify_supabase_jwt(token: str) -> Dict[str, Any]:
    """Verify a Supabase Auth access JWT using ES256/RS256 JWKS or HS256 JWT secret."""
    raw = str(token or "").strip()
    if not raw:
        raise AuthRequiredError("Missing access token.")

    try:
        header = jwt.get_unverified_header(raw)
    except Exception as exc:
        raise AuthRequiredError(f"Malformed session token: {exc}") from exc

    alg = str(header.get("alg") or "").upper()
    kid = str(header.get("kid") or "").strip()
    sb_url = get_supabase_url()
    expected_iss = f"{sb_url}/auth/v1" if sb_url else None
    verify_opts = {"verify_aud": True, "verify_exp": True, "verify_iss": bool(expected_iss)}

    if alg == "HS256":
        secret = os.environ.get("SUPABASE_JWT_SECRET", "").strip()
        if not secret:
            raise AuthRequiredError("SUPABASE_JWT_SECRET is not configured for HS256 JWT verification.")
        try:
            claims = jwt.decode(
                raw,
                secret,
                algorithms=["HS256"],
                audience="authenticated",
                issuer=expected_iss,
                options=verify_opts,
            )
        except jwt.PyJWTError as exc:
            raise AuthRequiredError(f"Invalid or expired session token: {exc}") from exc
    elif alg in ("ES256", "ES384", "RS256", "RS384"):
        keys = _fetch_supabase_jwks(force_refresh=False)
        entry = keys.get(kid) or keys.get("__default__")
        if not entry:
            keys = _fetch_supabase_jwks(force_refresh=True)
            entry = keys.get(kid) or keys.get("__default__")
        if not entry:
            raise AuthRequiredError("Signing key not found in Supabase JWKS.")
        pub_key, key_alg = entry
        try:
            claims = jwt.decode(
                raw,
                pub_key,
                algorithms=[alg or key_alg],
                audience="authenticated",
                issuer=expected_iss,
                options=verify_opts,
            )
        except jwt.PyJWTError as exc:
            raise AuthRequiredError(f"Invalid or expired session token: {exc}") from exc
    else:
        raise AuthRequiredError(f"Unsupported JWT signing algorithm: {alg or 'none'}")

    sub = str(claims.get("sub") or "").strip()
    email = str(claims.get("email") or "").strip().lower()
    if not sub or not email:
        raise AuthRequiredError("Session token is missing user identity (sub/email).")

    meta = claims.get("user_metadata") if isinstance(claims.get("user_metadata"), dict) else {}
    display_name = str(
        meta.get("full_name") or meta.get("name") or email.split("@")[0]
    ).strip()
    return {
        "sub": sub,
        "email": email,
        "display_name": display_name,
        "aal": str(claims.get("aal") or "aal1"),
        "exp": claims.get("exp"),
    }


def seed_admin_invites(db_path: Optional[Path] = None) -> None:
    """Ensure every email in ADMIN_EMAILS is present in invited_emails as admin."""
    from db import get_connection

    admins = get_admin_emails()
    if not admins:
        return
    conn = get_connection(db_path)
    now = time.time()
    for em in admins:
        conn.execute(
            """
            INSERT INTO invited_emails (email, role, invited_by, note, created_at)
            VALUES (?, 'admin', 'system', 'Configured via ADMIN_EMAILS', ?)
            ON CONFLICT(email) DO UPDATE SET role = 'admin'
            """,
            (em, now),
        )


def claim_legacy_default_owner_data(
    target_user_id: str,
    db_path: Optional[Path] = None,
    materials_dir: Optional[Path] = None,
) -> bool:
    """Atomically migrate pre-multi-user 'default-owner' production data to the first signed-in admin."""
    from db import get_connection

    if not target_user_id or target_user_id == DEFAULT_USER_ID:
        return False

    conn = get_connection(db_path)
    # Only claim if default-owner still has real (non-demo) items OR marketplace credentials OR orders
    has_real_items = conn.execute(
        "SELECT COUNT(*) FROM items WHERE user_id = ? AND is_demo = 0",
        (DEFAULT_USER_ID,),
    ).fetchone()[0]
    has_creds = conn.execute(
        "SELECT COUNT(*) FROM marketplace_credentials WHERE user_id = ?",
        (DEFAULT_USER_ID,),
    ).fetchone()[0]
    has_orders = conn.execute(
        "SELECT COUNT(*) FROM orders WHERE user_id = ?",
        (DEFAULT_USER_ID,),
    ).fetchone()[0]
    if not (has_real_items or has_creds or has_orders):
        return False

    # Do not overwrite if target user already has their own non-demo data
    target_has_data = conn.execute(
        "SELECT COUNT(*) FROM items WHERE user_id = ?",
        (target_user_id,),
    ).fetchone()[0]
    if target_has_data:
        return False

    conn.execute("BEGIN IMMEDIATE")
    try:
        # Remove freshly provisioned empty workspace rows for target_user_id before transferring default-owner rows
        conn.execute("DELETE FROM inventory_folders WHERE user_id = ?", (target_user_id,))
        conn.execute("DELETE FROM user_marketplaces WHERE user_id = ?", (target_user_id,))
        conn.execute("DELETE FROM app_settings WHERE user_id = ?", (target_user_id,))

        for table in (
            "inventory_folders",
            "items",
            "user_marketplaces",
            "marketplace_credentials",
            "app_settings",
            "orders",
            "sync_events",
            "cart_reservations",
            "paxos_log",
            "external_orders_processed",
            "offer_campaigns",
            "fb_pending_actions",
            "oauth_states",
            "community_groups",
            "community_discovery_jobs",
            "community_posts",
            "community_messages",
        ):
            conn.execute(
                f"UPDATE {table} SET user_id = ? WHERE user_id = ?",
                (target_user_id, DEFAULT_USER_ID),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    # Also move any legacy generated materials files into the user's namespace directory
    if materials_dir is not None:
        try:
            mdir = Path(materials_dir)
            if mdir.is_dir():
                safe_uid = re.sub(r"[^A-Za-z0-9_.-]+", "_", target_user_id)[:80]
                udir = mdir / safe_uid
                udir.mkdir(parents=True, exist_ok=True)
                for p in mdir.iterdir():
                    if p.is_file():
                        dest = udir / p.name
                        if not dest.exists():
                            p.rename(dest)
        except Exception:
            pass
    return True


def ensure_invited_user(
    claims: Dict[str, Any],
    db_path: Optional[Path] = None,
    materials_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Enforce invite-only allowlist, provision workspace on first login, and return user record."""
    from db import get_connection, provision_user_workspace, row_to_dict

    sub = str(claims["sub"]).strip()
    email = str(claims["email"]).strip().lower()
    display_name = str(claims.get("display_name") or email.split("@")[0]).strip()
    now = time.time()

    seed_admin_invites(db_path=db_path)
    conn = get_connection(db_path)

    admin_set = set(get_admin_emails())
    user_row = conn.execute("SELECT * FROM users WHERE id = ?", (sub,)).fetchone()
    invite_row = conn.execute("SELECT * FROM invited_emails WHERE LOWER(email) = LOWER(?)", (email,)).fetchone()

    if user_row:
        u = row_to_dict(user_row)
        if not int(u.get("is_active") or 0):
            raise InviteOnlyAccessError("Your ToneVault account has been disabled by the administrator.")
        # If email is in ADMIN_EMAILS, keep admin role synced
        new_role = "admin" if email in admin_set else u["role"]
        conn.execute(
            "UPDATE users SET email = ?, display_name = ?, role = ?, last_login_at = ? WHERE id = ?",
            (email, display_name or u["display_name"], new_role, now, sub),
        )
        if new_role == "admin":
            claim_legacy_default_owner_data(sub, db_path=db_path, materials_dir=materials_dir)
        return row_to_dict(conn.execute("SELECT * FROM users WHERE id = ?", (sub,)).fetchone())

    if not invite_row and email not in admin_set:
        raise InviteOnlyAccessError(
            "ToneVault is currently in invite-only private beta. Ask the administrator to add your email to the invite allowlist."
        )

    role = "admin" if (email in admin_set or (invite_row and invite_row["role"] == "admin")) else "user"
    conn.execute(
        """
        INSERT INTO users (id, email, display_name, role, is_active, created_at, last_login_at)
        VALUES (?, ?, ?, ?, 1, ?, ?)
        """,
        (sub, email, display_name, role, now, now),
    )

    claimed = False
    if role == "admin":
        claimed = claim_legacy_default_owner_data(sub, db_path=db_path, materials_dir=materials_dir)
    if not claimed:
        provision_user_workspace(sub, seller_name=display_name or "ToneVault Seller", seller_email=email, db_path=db_path)

    return row_to_dict(conn.execute("SELECT * FROM users WHERE id = ?", (sub,)).fetchone())


# --- Admin Invite-Only Allowlist Management ---

def list_invited_emails(db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    from db import get_connection, row_to_dict

    seed_admin_invites(db_path=db_path)
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT * FROM invited_emails ORDER BY role ASC, created_at DESC"
    ).fetchall()
    return [row_to_dict(r) for r in rows]


def add_invited_email(
    email: str,
    role: str = "user",
    invited_by: str = "",
    note: str = "",
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    from db import get_connection, log_sync_event, row_to_dict

    clean_email = str(email or "").strip().lower()
    if not _EMAIL_RE.fullmatch(clean_email):
        raise ValueError("Enter a valid email address to invite.")
    clean_role = "admin" if str(role or "").strip().lower() == "admin" else "user"
    clean_note = str(note or "").strip()[:140]
    conn = get_connection(db_path)
    now = time.time()
    conn.execute(
        """
        INSERT INTO invited_emails (email, role, invited_by, note, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(email) DO UPDATE SET role = excluded.role, note = excluded.note
        """,
        (clean_email, clean_role, invited_by, clean_note, now),
    )
    # If the user already exists, sync role and re-enable
    conn.execute(
        "UPDATE users SET role = ?, is_active = 1 WHERE LOWER(email) = LOWER(?)",
        (clean_role, clean_email),
    )
    log_sync_event(
        "beta_invite_added",
        f"Invited {clean_email} ({clean_role}) to private beta",
        details={"email": clean_email, "role": clean_role, "note": clean_note},
        db_path=db_path,
    )
    return row_to_dict(conn.execute("SELECT * FROM invited_emails WHERE LOWER(email) = LOWER(?)", (clean_email,)).fetchone())


def remove_invited_email(email: str, acting_email: str = "", db_path: Optional[Path] = None) -> Dict[str, Any]:
    from db import get_connection, log_sync_event

    clean_email = str(email or "").strip().lower()
    if not clean_email:
        raise ValueError("Email is required.")
    if clean_email == str(acting_email or "").strip().lower():
        raise ValueError("You cannot remove your own admin invite.")
    if clean_email in set(get_admin_emails()):
        raise ValueError("Cannot remove an email locked in the server ADMIN_EMAILS environment variable.")

    conn = get_connection(db_path)
    conn.execute("DELETE FROM invited_emails WHERE LOWER(email) = LOWER(?)", (clean_email,))
    conn.execute("UPDATE users SET is_active = 0 WHERE LOWER(email) = LOWER(?)", (clean_email,))
    log_sync_event(
        "beta_invite_removed",
        f"Removed invite and deactivated {clean_email}",
        details={"email": clean_email},
        db_path=db_path,
    )
    return {"removed": True, "email": clean_email}


def list_registered_users(db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    from db import get_connection, row_to_dict

    conn = get_connection(db_path)
    rows = conn.execute(
        """
        SELECT u.*,
               (SELECT COUNT(*) FROM items i WHERE i.user_id = u.id) AS item_count,
               (SELECT COUNT(*) FROM orders o WHERE o.user_id = u.id) AS order_count
        FROM users u
        ORDER BY u.role ASC, u.created_at ASC
        """
    ).fetchall()
    return [row_to_dict(r) for r in rows]


def update_registered_user(
    target_user_id: str,
    role: Optional[str] = None,
    is_active: Optional[bool] = None,
    acting_user_id: str = "",
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    from db import get_connection, row_to_dict

    conn = get_connection(db_path)
    row = conn.execute("SELECT * FROM users WHERE id = ?", (target_user_id,)).fetchone()
    if not row:
        raise ValueError(f"User not found: {target_user_id}")
    u = row_to_dict(row)
    if target_user_id == acting_user_id and (is_active is False or role == "user"):
        raise ValueError("You cannot deactivate or demote your own admin account.")

    new_role = u["role"]
    if role is not None:
        new_role = "admin" if str(role).strip().lower() == "admin" else "user"
    new_active = int(u["is_active"]) if is_active is None else (1 if is_active else 0)
    conn.execute(
        "UPDATE users SET role = ?, is_active = ? WHERE id = ?",
        (new_role, new_active, target_user_id),
    )
    return row_to_dict(conn.execute("SELECT * FROM users WHERE id = ?", (target_user_id,)).fetchone())


# --- Per-User Revocable API Tokens (for Chrome Extension in multi-user mode) ---

def _hash_api_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_user_api_token(
    label: str = "Chrome Extension",
    user_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    from db import get_connection, row_to_dict

    uid = get_active_user_id(user_id)
    clean_label = str(label or "Chrome Extension").strip()[:60] or "Chrome Extension"
    raw_token = f"tv_pat_{secrets.token_urlsafe(32)}"
    tok_id = f"tok-{uuid.uuid4().hex[:10]}"
    now = time.time()
    conn = get_connection(db_path)
    conn.execute(
        """
        INSERT INTO user_api_tokens (id, user_id, label, token_prefix, token_hash, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (tok_id, uid, clean_label, raw_token[:14], _hash_api_token(raw_token), now),
    )
    rec = row_to_dict(
        conn.execute(
            "SELECT id, user_id, label, token_prefix, created_at, last_used_at FROM user_api_tokens WHERE id = ?",
            (tok_id,),
        ).fetchone()
    )
    # Return plaintext token ONCE on creation
    return {**rec, "token": raw_token}


def list_user_api_tokens(
    user_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    from db import get_connection, row_to_dict

    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT id, user_id, label, token_prefix, created_at, last_used_at FROM user_api_tokens WHERE user_id = ? ORDER BY created_at DESC",
        (uid,),
    ).fetchall()
    return [row_to_dict(r) for r in rows]


def revoke_user_api_token(
    token_id: str,
    user_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    from db import get_connection

    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    cur = conn.execute(
        "DELETE FROM user_api_tokens WHERE id = ? AND user_id = ?",
        (token_id, uid),
    )
    if cur.rowcount == 0:
        raise ValueError("API token not found.")
    return {"revoked": True, "id": token_id}


def authenticate_api_token(raw_token: str, db_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    from db import get_connection, row_to_dict

    if not raw_token.startswith("tv_pat_"):
        return None
    conn = get_connection(db_path)
    thash = _hash_api_token(raw_token)
    trow = conn.execute("SELECT * FROM user_api_tokens WHERE token_hash = ?", (thash,)).fetchone()
    if not trow:
        raise AuthRequiredError("Invalid or revoked ToneVault API token.")
    uid = trow["user_id"]
    conn.execute("UPDATE user_api_tokens SET last_used_at = ? WHERE id = ?", (time.time(), trow["id"]))
    if uid == DEFAULT_USER_ID:
        return {"id": DEFAULT_USER_ID, "email": "local@tonevault.local", "display_name": "Local Owner", "role": "admin"}
    urow = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if not urow or not int(urow["is_active"] or 0):
        raise InviteOnlyAccessError("Account associated with this API token is inactive.")
    return row_to_dict(urow)


def _extract_cookie(headers: Any, name: str) -> str:
    raw = str(headers.get("Cookie") or "") if headers else ""
    for part in raw.split(";"):
        k, _, v = part.strip().partition("=")
        if k.strip() == name:
            return v.strip()
    return ""


def extract_bearer_or_cookie_token(headers: Any) -> str:
    if not headers:
        return ""
    auth_hdr = str(headers.get("Authorization") or "").strip()
    if auth_hdr.lower().startswith("bearer "):
        return auth_hdr[7:].strip()
    return _extract_cookie(headers, "tv_access_token")


def authenticate_request(
    headers: Any,
    db_path: Optional[Path] = None,
    materials_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Authenticate an HTTP request and return the active user dict (or raise 401/403 errors)."""
    if not is_supabase_auth_enabled():
        # Legacy single-user mode: preserve optional Cloudflare Access email check
        allowed_raw = os.environ.get("REQUIRE_CF_ACCESS_EMAIL", "").strip()
        if allowed_raw:
            allowed_emails = {e.strip().lower() for e in allowed_raw.split(",") if e.strip()}
            email = (headers.get("Cf-Access-Authenticated-User-Email") or "").strip().lower() if headers else ""
            jwt_assertion = (headers.get("Cf-Access-Jwt-Assertion") or "").strip() if headers else ""
            if not (jwt_assertion and email in allowed_emails):
                raise AuthRequiredError("Cloudflare Access authentication required.")
            return {"id": DEFAULT_USER_ID, "email": email, "display_name": email.split("@")[0], "role": "admin"}
        return {"id": DEFAULT_USER_ID, "email": "local@tonevault.local", "display_name": "Local Owner", "role": "admin"}

    token = extract_bearer_or_cookie_token(headers)
    if not token:
        raise AuthRequiredError("Sign in with ToneVault to continue.")

    if token.startswith("tv_pat_"):
        user = authenticate_api_token(token, db_path=db_path)
        if not user:
            raise AuthRequiredError("Invalid API token.")
        return user

    claims = verify_supabase_jwt(token)
    return ensure_invited_user(claims, db_path=db_path, materials_dir=materials_dir)
