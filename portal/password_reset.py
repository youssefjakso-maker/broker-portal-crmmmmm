"""Broker Portal — password-reset tokens.

Token layer for the forgot-password / reset routes (Task 3 wires this to
mail.py). Only the SHA-256 hash of a token is ever stored; the raw token
is returned once to the caller (it goes into the reset link) and is never
written to the database or to logs.
"""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from .utils import utc_now_naive, utc_now_sql

TOKEN_TTL = timedelta(minutes=60)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode()).hexdigest()


def _find_row(conn, raw_token: str):
    """Return the stored row for a raw token, or None.

    The row is looked up by its hash, then the stored hash is re-checked
    with hmac.compare_digest so acceptance never depends on a plain
    equality comparison of a secret value.
    """
    digest = _hash_token(raw_token)
    row = conn.execute(
        "SELECT * FROM password_resets WHERE token_hash=?", (digest,)
    ).fetchone()
    if row is None:
        return None
    if not hmac.compare_digest(row["token_hash"], digest):
        return None
    return row


def _is_usable(row, now: datetime) -> bool:
    if row["used_at"]:
        return False
    try:
        expires_at = datetime.fromisoformat(row["expires_at"])
    except (TypeError, ValueError):
        return False
    return expires_at > now


def create_reset_token(conn, user_id: int) -> str:
    """Create a reset token for a user; return the raw token (once only).

    Stores only the SHA-256 hash, with expires_at = now + 60 minutes.
    Any previous unused tokens for the same user are invalidated first.
    """
    now = utc_now_naive()
    now_sql = now.strftime("%Y-%m-%d %H:%M:%S")
    raw_token = secrets.token_urlsafe(32)
    conn.execute(
        "UPDATE password_resets SET used_at=? WHERE user_id=? AND used_at IS NULL",
        (now_sql, user_id),
    )
    conn.execute(
        "INSERT INTO password_resets(user_id, token_hash, expires_at, used_at, created_at)"
        " VALUES(?,?,?,?,?)",
        (
            user_id,
            _hash_token(raw_token),
            (now + TOKEN_TTL).strftime("%Y-%m-%d %H:%M:%S"),
            None,
            now_sql,
        ),
    )
    conn.commit()
    return raw_token


def verify_reset_token(conn, raw_token: str) -> int | None:
    """Return the user_id for a valid token, else None.

    None covers: unknown token, expired token, already-used token.
    Verification never mutates anything.
    """
    row = _find_row(conn, raw_token)
    if row is None or not _is_usable(row, utc_now_naive()):
        return None
    return row["user_id"]


def consume_reset_token(conn, raw_token: str) -> int | None:
    """Verify a token and mark it used in the same transaction.

    Returns the user_id on success, else None. The UPDATE is guarded by
    `used_at IS NULL`, so a token can only ever be consumed once.
    """
    row = _find_row(conn, raw_token)
    if row is None or not _is_usable(row, utc_now_naive()):
        return None
    cur = conn.execute(
        "UPDATE password_resets SET used_at=? WHERE id=? AND used_at IS NULL",
        (utc_now_sql(), row["id"]),
    )
    if cur.rowcount != 1:
        conn.rollback()
        return None
    conn.commit()
    return row["user_id"]
