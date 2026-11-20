"""Bearer tokens that authorize the remote MCP endpoint.

A token is shown once, when it is minted; the database keeps only its SHA-256
hex digest and a short display prefix. Tokens carry 256 random bits, so a
lookup by digest equality leaks nothing useful through timing, and the stored
digest is compared again with `hmac.compare_digest`.
"""

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import insert, select, update
from sqlalchemy.engine import RowMapping

from services import database as db

TOKEN_PREFIX = "bibmcp_"
# `bibmcp_` plus four random characters: enough to tell tokens apart on the
# admin page, far too little to help guess one.
DISPLAY_PREFIX_LENGTH = len(TOKEN_PREFIX) + 4
LABEL_MAX_LENGTH = 100
# last_used_at is a coarse activity signal; writing it on every MCP request
# would turn each read into a write.
LAST_USED_RESOLUTION = timedelta(minutes=1)


class McpTokenNotFoundError(LookupError):
    pass


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _as_utc(value: datetime | None) -> datetime | None:
    # SQLite returns naive datetimes for timezone-aware columns; they were
    # written in UTC.
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _to_dict(row: RowMapping) -> dict[str, Any]:
    return {
        "id": row["id"],
        "label": row["label"],
        "prefix": row["prefix"],
        "created_at": _as_utc(row["created_at"]),
        "last_used_at": _as_utc(row["last_used_at"]),
        "revoked_at": _as_utc(row["revoked_at"]),
    }


def _normalise_label(label: str) -> str:
    normalised = " ".join(label.split())
    if not normalised:
        raise ValueError("Token label is required")
    if len(normalised) > LABEL_MAX_LENGTH:
        raise ValueError(f"Token label must be at most {LABEL_MAX_LENGTH} characters")
    return normalised


def mint_token(label: str) -> tuple[dict[str, Any], str]:
    """Create a token and return its metadata and the only copy of its value."""
    normalised_label = _normalise_label(label)
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    token_id = str(uuid.uuid4())
    with db.engine.begin() as connection:
        connection.execute(
            insert(db.mcp_tokens_table).values(
                id=token_id,
                label=normalised_label,
                token_hash=hash_token(token),
                prefix=token[:DISPLAY_PREFIX_LENGTH],
                created_at=datetime.now(UTC),
                last_used_at=None,
                revoked_at=None,
            )
        )
        row = (
            connection.execute(
                select(db.mcp_tokens_table).where(db.mcp_tokens_table.c.id == token_id)
            )
            .mappings()
            .one()
        )
    return _to_dict(row), token


def list_tokens() -> list[dict[str, Any]]:
    """Return every token's metadata, newest first, revoked ones included."""
    with db.engine.connect() as connection:
        rows = (
            connection.execute(
                select(db.mcp_tokens_table).order_by(
                    db.mcp_tokens_table.c.created_at.desc(), db.mcp_tokens_table.c.id
                )
            )
            .mappings()
            .all()
        )
    return [_to_dict(row) for row in rows]


def revoke_token(token_id: str) -> dict[str, Any]:
    """Revoke one token; revoking an already revoked token keeps its first time."""
    table = db.mcp_tokens_table
    with db.engine.begin() as connection:
        connection.execute(
            update(table)
            .where(table.c.id == token_id, table.c.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        )
        row = (
            connection.execute(select(table).where(table.c.id == token_id))
            .mappings()
            .first()
        )
    if row is None:
        raise McpTokenNotFoundError(f"MCP token {token_id} not found")
    return _to_dict(row)


def verify_token(token: str) -> bool:
    """Accept an unrevoked token and record, at coarse resolution, that it was used."""
    if not token.startswith(TOKEN_PREFIX):
        return False
    digest = hash_token(token)
    table = db.mcp_tokens_table
    with db.engine.connect() as connection:
        row = (
            connection.execute(
                select(
                    table.c.id, table.c.token_hash, table.c.revoked_at, table.c.last_used_at
                ).where(table.c.token_hash == digest)
            )
            .mappings()
            .first()
        )
    if row is None or not hmac.compare_digest(row["token_hash"], digest):
        return False
    if row["revoked_at"] is not None:
        return False
    now = datetime.now(UTC)
    last_used = _as_utc(row["last_used_at"])
    if last_used is None or now - last_used >= LAST_USED_RESOLUTION:
        cutoff = now - LAST_USED_RESOLUTION
        with db.engine.begin() as connection:
            connection.execute(
                update(table)
                .where(
                    table.c.id == row["id"],
                    (table.c.last_used_at.is_(None)) | (table.c.last_used_at < cutoff),
                )
                .values(last_used_at=now)
            )
    return True
