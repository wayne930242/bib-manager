"""Private source-asset metadata rows: create, list, and status changes.

The table definition lives with the rest of the schema in `services.database`;
the engine is read from that module at call time so `configure_database`
applies here too.
"""

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import case, insert, select, update
from sqlalchemy.engine import RowMapping

from services import database as db
from services.database import SOURCE_ASSET_KINDS, source_assets_table


def _source_asset_to_dict(row: RowMapping) -> dict[str, Any]:
    return {
        "id": row["id"],
        "entry_key": row["entry_key"],
        "kind": row["kind"],
        "filename": row["filename"],
        "media_type": row["media_type"],
        "byte_size": row["byte_size"],
        "sha256": row["sha256"],
        "storage_key": row["storage_key"],
        "source_url": row["source_url"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def create_source_asset(
    *,
    asset_id: str | None = None,
    entry_key: str,
    kind: str,
    filename: str,
    media_type: str,
    byte_size: int,
    sha256: str,
    storage_key: str,
    source_url: str | None = None,
) -> dict[str, Any]:
    """Create one pending private asset, deduplicated within its entry."""
    if kind not in SOURCE_ASSET_KINDS:
        raise ValueError(f"Unsupported source asset kind: {kind}")
    if not filename.strip():
        raise ValueError("Source asset filename is required")
    if byte_size <= 0:
        raise ValueError("Source asset byte size must be positive")
    normalized_sha256 = sha256.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", normalized_sha256):
        raise ValueError("Source asset SHA-256 must be 64 lowercase hex characters")
    now = datetime.now(UTC)
    with db.engine.begin() as connection:
        db.require_entry_keys(connection, {entry_key})
        existing = (
            connection.execute(
                select(source_assets_table).where(
                    source_assets_table.c.entry_key == entry_key,
                    source_assets_table.c.sha256 == normalized_sha256,
                )
            )
            .mappings()
            .first()
        )
        if existing:
            return _source_asset_to_dict(existing)
        asset_id = asset_id or str(uuid.uuid4())
        connection.execute(
            insert(source_assets_table).values(
                id=asset_id,
                entry_key=entry_key,
                kind=kind,
                filename=filename.strip(),
                media_type=media_type.strip() or "application/octet-stream",
                byte_size=byte_size,
                sha256=normalized_sha256,
                storage_key=storage_key,
                source_url=source_url,
                status="pending",
                created_at=now,
                updated_at=now,
            )
        )
        row = (
            connection.execute(
                select(source_assets_table).where(source_assets_table.c.id == asset_id)
            )
            .mappings()
            .one()
        )
    return _source_asset_to_dict(row)


def get_source_assets(entry_key: str) -> list[dict[str, Any]]:
    with db.engine.connect() as connection:
        rows = (
            connection.execute(
                select(source_assets_table)
                .where(source_assets_table.c.entry_key == entry_key)
                .order_by(source_assets_table.c.created_at, source_assets_table.c.id)
            )
            .mappings()
            .all()
        )
    return [_source_asset_to_dict(row) for row in rows]


def get_source_asset(asset_id: str) -> dict[str, Any] | None:
    with db.engine.connect() as connection:
        row = (
            connection.execute(
                select(source_assets_table).where(source_assets_table.c.id == asset_id)
            )
            .mappings()
            .first()
        )
    return _source_asset_to_dict(row) if row else None


def mark_source_asset_ready(asset_id: str) -> dict[str, Any]:
    now = datetime.now(UTC)
    with db.engine.begin() as connection:
        result = connection.execute(
            update(source_assets_table)
            .where(source_assets_table.c.id == asset_id)
            .values(status="ready", updated_at=now)
        )
        if result.rowcount == 0:
            raise KeyError(f"Unknown source asset: {asset_id}")
        row = (
            connection.execute(
                select(source_assets_table).where(source_assets_table.c.id == asset_id)
            )
            .mappings()
            .one()
        )
    return _source_asset_to_dict(row)


def mark_source_asset_failed(asset_id: str) -> dict[str, Any]:
    now = datetime.now(UTC)
    with db.engine.begin() as connection:
        result = connection.execute(
            update(source_assets_table)
            .where(source_assets_table.c.id == asset_id)
            .values(status="failed", updated_at=now)
        )
        if result.rowcount == 0:
            raise KeyError(f"Unknown source asset: {asset_id}")
        row = (
            connection.execute(
                select(source_assets_table).where(source_assets_table.c.id == asset_id)
            )
            .mappings()
            .one()
        )
    return _source_asset_to_dict(row)


def mark_source_asset_pending(asset_id: str) -> dict[str, Any]:
    now = datetime.now(UTC)
    with db.engine.begin() as connection:
        result = connection.execute(
            update(source_assets_table)
            .where(source_assets_table.c.id == asset_id)
            .values(status="pending", updated_at=now)
        )
        if result.rowcount == 0:
            raise KeyError(f"Unknown source asset: {asset_id}")
        row = (
            connection.execute(
                select(source_assets_table).where(source_assets_table.c.id == asset_id)
            )
            .mappings()
            .one()
        )
    return _source_asset_to_dict(row)


def get_preferred_pdf(entry_key: str) -> dict[str, Any] | None:
    priority = case(
        (source_assets_table.c.kind == "published-pdf", 0),
        (source_assets_table.c.kind == "author-manuscript-pdf", 1),
        else_=2,
    )
    with db.engine.connect() as connection:
        row = (
            connection.execute(
                select(source_assets_table)
                .where(
                    source_assets_table.c.entry_key == entry_key,
                    source_assets_table.c.status == "ready",
                    source_assets_table.c.media_type == "application/pdf",
                )
                .order_by(priority, source_assets_table.c.created_at)
                .limit(1)
            )
            .mappings()
            .first()
        )
    return _source_asset_to_dict(row) if row else None
