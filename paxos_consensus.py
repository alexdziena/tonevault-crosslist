"""3-Acceptor Multi-Paxos + Fencing Token inventory consistency engine.

Guarantees zero overselling under concurrent cart additions or checkouts across
marketplaces, enforces a 60-minute (3600s) cart reservation lease, and issues
strictly monotonic fencing tokens so out-of-order channel syncs are rejected.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from auth import get_active_user_id, user_scope
from db import get_connection, log_sync_event, row_to_dict
from marketplaces import sync_item_across_enabled_marketplaces

CART_GRACE_PERIOD_SECONDS = 3600  # 60 minutes

_CONSENSUS_LOCK = threading.RLock()


class InsufficientInventoryError(Exception):
    """Raised when Paxos consensus rejects a reservation/sale due to zero available stock."""


class ReservationStateError(Exception):
    """Raised when a reservation cannot transition (already expired/converted)."""


def _run_paxos_round(
    conn: sqlite3.Connection,
    operation: str,
    item_id: str,
    payload: Dict[str, Any],
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute Phase 1 (Prepare/Promise) & Phase 2 (Accept/Accepted) over 3 durable acceptors."""
    uid = get_active_user_id(user_id)
    acceptors = conn.execute("SELECT * FROM paxos_acceptors ORDER BY acceptor_id").fetchall()
    max_promised = max((int(a["promised_ballot"]) for a in acceptors), default=0)
    ballot = max_promised + 1

    # Phase 1: Prepare(ballot) -> Promise from quorum (>= 2 of 3)
    promises = 0
    for acc in acceptors:
        if ballot > int(acc["promised_ballot"]):
            conn.execute(
                "UPDATE paxos_acceptors SET promised_ballot = ? WHERE acceptor_id = ?",
                (ballot, acc["acceptor_id"]),
            )
            promises += 1

    if promises < 2:
        raise RuntimeError(f"Paxos Phase 1 failed to reach quorum ({promises}/3)")

    # Phase 2: Accept(ballot, value) -> Accepted from quorum (>= 2 of 3)
    value_json = json.dumps({"operation": operation, "item_id": item_id, **payload})
    accepted_votes = 0
    for acc in acceptors:
        conn.execute(
            """
            UPDATE paxos_acceptors
            SET accepted_ballot = ?, accepted_value_json = ?
            WHERE acceptor_id = ? AND promised_ballot <= ?
            """,
            (ballot, value_json, acc["acceptor_id"], ballot),
        )
        if conn.execute("SELECT changes()").fetchone()[0] > 0:
            accepted_votes += 1

    if accepted_votes < 2:
        raise RuntimeError(f"Paxos Phase 2 failed to reach quorum ({accepted_votes}/3)")

    now = time.time()
    cur = conn.execute(
        """
        INSERT INTO paxos_log (user_id, ballot, operation, item_id, payload_json, quorum_votes, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 'committed', ?)
        """,
        (uid, ballot, operation, item_id, value_json, accepted_votes, now),
    )
    fencing_token = int(cur.lastrowid)
    return {
        "ballot": ballot,
        "fencing_token": fencing_token,
        "quorum_votes": accepted_votes,
        "committed_at": now,
    }


def reserve_cart_item(
    item_id: str,
    marketplace_id: str,
    buyer_session: str = "buyer-anon",
    quantity: int = 1,
    grace_seconds: int = CART_GRACE_PERIOD_SECONDS,
    now_override: Optional[float] = None,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Atomically reserve 1 unit in a buyer's cart for 60 minutes via Paxos quorum."""
    if quantity < 1:
        raise ValueError("Quantity must be >= 1")

    uid = get_active_user_id(user_id)
    with _CONSENSUS_LOCK:
        conn = get_connection(db_path)
        now = float(now_override if now_override is not None else time.time())
        conn.execute("BEGIN IMMEDIATE")
        try:
            item_row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
            if not item_row:
                raise ValueError(f"Item not found: {item_id}")

            mp_row = conn.execute("SELECT * FROM marketplaces WHERE id = ?", (marketplace_id,)).fetchone()
            if not mp_row:
                raise ValueError(f"Marketplace not found: {marketplace_id}")

            available = (
                int(item_row["total_quantity"])
                - int(item_row["reserved_quantity"])
                - int(item_row["sold_quantity"])
            )
            if available < quantity:
                raise InsufficientInventoryError(
                    f"Zero available stock for {item_row['sku']} (total={item_row['total_quantity']}, "
                    f"reserved={item_row['reserved_quantity']}, sold={item_row['sold_quantity']})"
                )

            reservation_id = f"res-{uuid.uuid4().hex[:12]}"
            expires_at = now + float(grace_seconds)
            consensus = _run_paxos_round(
                conn,
                operation="RESERVE_CART",
                item_id=item_id,
                payload={
                    "reservation_id": reservation_id,
                    "marketplace_id": marketplace_id,
                    "quantity": quantity,
                    "expires_at": expires_at,
                },
                user_id=uid,
            )
            fencing_token = consensus["fencing_token"]

            conn.execute(
                """
                UPDATE items
                SET reserved_quantity = reserved_quantity + ?, updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (quantity, now, item_id, uid),
            )
            conn.execute(
                """
                INSERT INTO cart_reservations (
                    id, user_id, item_id, marketplace_id, buyer_session, quantity,
                    status, fencing_token, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)
                """,
                (
                    reservation_id,
                    uid,
                    item_id,
                    marketplace_id,
                    buyer_session,
                    quantity,
                    fencing_token,
                    now,
                    expires_at,
                ),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

        sync_results = sync_item_across_enabled_marketplaces(
            item_id=item_id,
            fencing_token=fencing_token,
            reason=f"cart_hold_{marketplace_id}",
            db_path=db_path,
            user_id=uid,
        )
        log_sync_event(
            "cart_reserved",
            (
                f"Paxos ballot #{consensus['ballot']} (quorum {consensus['quorum_votes']}/3, token {fencing_token}): "
                f"Buyer added {quantity} unit on {mp_row['name']}. Decremented other marketplaces (-{quantity}) for 60 min."
            ),
            item_id=item_id,
            marketplace_id=marketplace_id,
            fencing_token=fencing_token,
            details={"reservation_id": reservation_id, "expires_at": expires_at, "grace_seconds": grace_seconds},
            db_path=db_path,
            user_id=uid,
        )

        res_row = conn.execute(
            "SELECT * FROM cart_reservations WHERE id = ? AND user_id = ?",
            (reservation_id, uid),
        ).fetchone()
        return {
            "reservation": row_to_dict(res_row),
            "consensus": consensus,
            "sync_results": sync_results,
        }


def release_cart_reservation(
    reservation_id: str,
    reason: str = "released",
    now_override: Optional[float] = None,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Release an active cart reservation and restore +1 inventory across marketplaces."""
    if reason not in ("released", "expired"):
        reason = "released"

    uid = get_active_user_id(user_id)
    with _CONSENSUS_LOCK:
        conn = get_connection(db_path)
        now = float(now_override if now_override is not None else time.time())
        conn.execute("BEGIN IMMEDIATE")
        try:
            res_row = conn.execute(
                "SELECT * FROM cart_reservations WHERE id = ? AND user_id = ?",
                (reservation_id, uid),
            ).fetchone()
            if not res_row:
                raise ValueError(f"Reservation not found: {reservation_id}")
            if res_row["status"] != "active":
                raise ReservationStateError(f"Reservation {reservation_id} is already {res_row['status']}")

            item_id = res_row["item_id"]
            qty = int(res_row["quantity"])
            op_name = "EXPIRE_CART_HOLD" if reason == "expired" else "RELEASE_CART"
            consensus = _run_paxos_round(
                conn,
                operation=op_name,
                item_id=item_id,
                payload={"reservation_id": reservation_id, "quantity": qty, "reason": reason},
                user_id=uid,
            )
            fencing_token = consensus["fencing_token"]

            conn.execute(
                """
                UPDATE cart_reservations
                SET status = ?, resolved_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (reason, now, reservation_id, uid),
            )
            conn.execute(
                """
                UPDATE items
                SET reserved_quantity = MAX(0, reserved_quantity - ?), updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (qty, now, item_id, uid),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

        sync_results = sync_item_across_enabled_marketplaces(
            item_id=item_id,
            fencing_token=fencing_token,
            reason=f"cart_{reason}",
            db_path=db_path,
            user_id=uid,
        )
        log_sync_event(
            f"cart_{reason}",
            (
                f"Paxos ballot #{consensus['ballot']} (token {fencing_token}): "
                f"60-min cart hold {reservation_id} {reason}. Restored +{qty} inventory across marketplaces."
            ),
            item_id=item_id,
            marketplace_id=res_row["marketplace_id"],
            fencing_token=fencing_token,
            details={"reservation_id": reservation_id, "restored_qty": qty},
            db_path=db_path,
            user_id=uid,
        )
        return {"reservation_id": reservation_id, "status": reason, "consensus": consensus, "sync_results": sync_results}


def commit_sale_consensus(
    item_id: str,
    marketplace_id: str,
    quantity: int = 1,
    reservation_id: Optional[str] = None,
    now_override: Optional[float] = None,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Commit a sale atomically via Paxos, either converting an active cart hold or direct checkout."""
    uid = get_active_user_id(user_id)
    with _CONSENSUS_LOCK:
        conn = get_connection(db_path)
        now = float(now_override if now_override is not None else time.time())
        conn.execute("BEGIN IMMEDIATE")
        try:
            item_row = conn.execute("SELECT * FROM items WHERE id = ? AND user_id = ?", (item_id, uid)).fetchone()
            if not item_row:
                raise ValueError(f"Item not found: {item_id}")

            if reservation_id:
                res_row = conn.execute(
                    "SELECT * FROM cart_reservations WHERE id = ? AND user_id = ?",
                    (reservation_id, uid),
                ).fetchone()
                if not res_row:
                    raise ValueError(f"Reservation not found: {reservation_id}")
                if res_row["status"] != "active":
                    raise ReservationStateError(f"Reservation {reservation_id} is {res_row['status']}, cannot checkout.")
                if res_row["item_id"] != item_id:
                    raise ValueError("Reservation does not match item.")
                qty = int(res_row["quantity"])
                consensus = _run_paxos_round(
                    conn,
                    operation="COMMIT_SALE_FROM_CART",
                    item_id=item_id,
                    payload={"reservation_id": reservation_id, "marketplace_id": marketplace_id, "quantity": qty},
                    user_id=uid,
                )
                conn.execute(
                    "UPDATE cart_reservations SET status = 'converted', resolved_at = ? WHERE id = ? AND user_id = ?",
                    (now, reservation_id, uid),
                )
                conn.execute(
                    """
                    UPDATE items
                    SET reserved_quantity = MAX(0, reserved_quantity - ?),
                        sold_quantity = sold_quantity + ?,
                        updated_at = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (qty, qty, now, item_id, uid),
                )
            else:
                available = (
                    int(item_row["total_quantity"])
                    - int(item_row["reserved_quantity"])
                    - int(item_row["sold_quantity"])
                )
                if available < quantity:
                    raise InsufficientInventoryError(
                        f"Cannot complete sale: {item_row['sku']} has 0 unreserved stock available."
                    )
                consensus = _run_paxos_round(
                    conn,
                    operation="COMMIT_DIRECT_SALE",
                    item_id=item_id,
                    payload={"marketplace_id": marketplace_id, "quantity": quantity},
                    user_id=uid,
                )
                conn.execute(
                    """
                    UPDATE items
                    SET sold_quantity = sold_quantity + ?, updated_at = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (quantity, now, item_id, uid),
                )

            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

        fencing_token = consensus["fencing_token"]
        sync_results = sync_item_across_enabled_marketplaces(
            item_id=item_id,
            fencing_token=fencing_token,
            reason=f"sale_committed_{marketplace_id}",
            db_path=db_path,
            user_id=uid,
        )
        log_sync_event(
            "sale_committed",
            f"Paxos ballot #{consensus['ballot']} (token {fencing_token}): Sale committed on {marketplace_id}.",
            item_id=item_id,
            marketplace_id=marketplace_id,
            fencing_token=fencing_token,
            details={"reservation_id": reservation_id, "quantity": quantity},
            db_path=db_path,
            user_id=uid,
        )
        return {"consensus": consensus, "sync_results": sync_results}


def expire_stale_cart_reservations(
    now_override: Optional[float] = None,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Sweep all cart reservations across all tenants whose 60-minute grace period has elapsed."""
    now = float(now_override if now_override is not None else time.time())
    conn = get_connection(db_path)
    expired_rows = conn.execute(
        "SELECT id, user_id FROM cart_reservations WHERE status = 'active' AND expires_at <= ?",
        (now,),
    ).fetchall()
    results = []
    for row in expired_rows:
        uid = row["user_id"]
        with user_scope(uid):
            try:
                res = release_cart_reservation(
                    row["id"],
                    reason="expired",
                    now_override=now,
                    db_path=db_path,
                    user_id=uid,
                )
                results.append(res)
            except ReservationStateError:
                continue
    return results


def fast_forward_reservation(
    reservation_id: str,
    seconds: int = 3600,
    db_path: Optional[Path] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Shift a reservation's expires_at earlier (for testing/demoing the 60-minute grace expiry)."""
    uid = get_active_user_id(user_id)
    with _CONSENSUS_LOCK:
        conn = get_connection(db_path)
        row = conn.execute(
            "SELECT * FROM cart_reservations WHERE id = ? AND user_id = ?",
            (reservation_id, uid),
        ).fetchone()
        if not row:
            raise ValueError(f"Reservation not found: {reservation_id}")
        new_exp = float(row["expires_at"]) - float(seconds)
        conn.execute(
            "UPDATE cart_reservations SET expires_at = ? WHERE id = ? AND user_id = ?",
            (new_exp, reservation_id, uid),
        )
    expired = expire_stale_cart_reservations(db_path=db_path)
    return {"fast_forwarded_seconds": seconds, "expired_now": expired}


def get_paxos_status(db_path: Optional[Path] = None, user_id: Optional[str] = None) -> Dict[str, Any]:
    """Return acceptor state, recent Paxos decrees, and active cart holds for the active user."""
    uid = get_active_user_id(user_id)
    conn = get_connection(db_path)
    acceptors = [row_to_dict(r) for r in conn.execute("SELECT * FROM paxos_acceptors ORDER BY acceptor_id").fetchall()]
    logs = [
        row_to_dict(r)
        for r in conn.execute(
            "SELECT * FROM paxos_log WHERE user_id = ? ORDER BY log_index DESC LIMIT 30",
            (uid,),
        ).fetchall()
    ]
    active_holds = [
        row_to_dict(r)
        for r in conn.execute(
            """
            SELECT cr.*, i.sku, i.title, m.name AS marketplace_name
            FROM cart_reservations cr
            JOIN items i ON i.id = cr.item_id
            JOIN marketplaces m ON m.id = cr.marketplace_id
            WHERE cr.user_id = ?
            ORDER BY cr.created_at DESC LIMIT 30
            """,
            (uid,),
        ).fetchall()
    ]
    return {"acceptors": acceptors, "recent_decrees": logs, "reservations": active_holds}
