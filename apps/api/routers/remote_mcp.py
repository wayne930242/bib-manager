"""Remote MCP endpoint over stateless Streamable HTTP.

Every request is authorized by a bearer token minted at
`POST /api/admin/mcp-tokens` and handled by a fresh, session-less transport,
so the endpoint keeps no state between requests and runs on serverless hosts.
Tools expose public bibliography metadata and entry edits; private source
assets (storage keys, presigned URLs) never appear here.
"""

import logging
from typing import Annotated, Any, Literal

import anyio.to_thread
from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from models.entry import Entry, EntryUpsert, normalize_tags
from services import database as db
from services import mcp_tokens
from services.citation import citation_formats

logger = logging.getLogger(__name__)

MCP_PATH = "/mcp"
MAX_LIMIT = 200

server = MCPServer(
    name="bib-manager",
    title="Bibliography Manager",
    instructions=(
        "Read and edit Wei-Hung's research bibliography. Entries are BibTeX "
        "records identified by a citation key such as fine1994essence. Search "
        "or list before creating, so you do not duplicate an entry under a new key."
    ),
    log_level="WARNING",
)


def _public_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return Entry(**entry).model_dump(mode="json")


def _require_entry(key: str) -> dict[str, Any]:
    entry = db.get_entry(key)
    if entry is None:
        raise ToolError(f"Entry {key} not found")
    return entry


def _read_only(title: str) -> ToolAnnotations:
    return ToolAnnotations(title=title, read_only_hint=True, open_world_hint=False)
Key = Annotated[str, Field(min_length=1, description="Citation key, e.g. fine1994essence")]


@server.tool(annotations=_read_only("Search bibliography"))
def search_entries(
    query: Annotated[
        str,
        Field(
            min_length=1,
            description="Words to match against key, title, author, notes, and tags",
        ),
    ],
    limit: Annotated[int, Field(ge=1, le=MAX_LIMIT, description="Maximum entries to return")] = 20,
) -> dict[str, Any]:
    """Fuzzy-search the bibliography by citation key, title, author, notes, and tags.

    Returns the best matches first, each with its BibTeX fields, rendered BibTeX
    (`content`), notes, academic fields, tags, and linked public blog posts.
    """
    entries = db.search_entries(query, limit)
    return {"query": query, "entries": [_public_entry(entry) for entry in entries]}


@server.tool(annotations=_read_only("List bibliography entries"))
def list_entries(
    limit: Annotated[int, Field(ge=1, le=MAX_LIMIT, description="Page size")] = 50,
    offset: Annotated[int, Field(ge=0, description="Entries to skip")] = 0,
    tags: Annotated[
        list[str] | None,
        Field(description="Only entries carrying every one of these tags (case-insensitive)"),
    ] = None,
) -> dict[str, Any]:
    """List entries in library order, one page at a time.

    `total` is the number of matching entries; request the next page with
    `offset` increased by `limit` until `offset` reaches `total`.
    """
    try:
        entries, total = db.get_entries_window(limit=limit, offset=offset, tags=tags or ())
    except ValueError as error:
        raise ToolError(str(error)) from error
    return {
        "entries": [_public_entry(entry) for entry in entries],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@server.tool(annotations=_read_only("Get bibliography entry"))
def get_entry(key: Key) -> dict[str, Any]:
    """Return one entry by citation key, or an error when the key is unknown."""
    return _public_entry(_require_entry(key))


@server.tool(annotations=_read_only("Cite bibliography entry"))
def cite_entry(
    key: Key,
    style: Annotated[
        Literal["all", "typst", "bibtex", "apa"],
        Field(description="Citation form to return; `all` returns every form"),
    ] = "all",
) -> dict[str, Any]:
    """Render a citation for one entry.

    Forms: `typst` is the in-text reference (`@key`), `bibtex` the full BibTeX
    record, and `apa` a simple author-year-title line.
    """
    formats = citation_formats(key, _require_entry(key))
    if style == "all":
        return {"key": key, **formats}
    return {"key": key, style: formats[style]}


@server.tool(
    annotations=ToolAnnotations(
        title="Create bibliography entry",
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    )
)
def create_entry(entry: EntryUpsert) -> dict[str, Any]:
    """Add a new entry. Fails when the citation key already exists.

    `key` follows {author}{year}{keyword}, e.g. fine1994essence. `entry_type`
    is a BibTeX type (article, book, incollection, ...). `academic_fields`
    lists at least one lowercase kebab-case slug such as philosophy. `tags`
    is an optional list of free-form topic tags, e.g. ["形上學", "立基"].
    `fields` holds the other BibTeX fields (booktitle, volume, pages, doi,
    url, ...); title, author, year, journal, and publisher may be given either
    there or as top-level properties. `notes` is free text.
    """
    try:
        return _public_entry(db.create_entry(entry.model_dump(exclude_none=True)))
    except ValueError as error:
        raise ToolError(str(error)) from error


@server.tool(
    annotations=ToolAnnotations(
        title="Update bibliography entry",
        read_only_hint=False,
        # Overwrites or removes existing fields, so it counts as destructive.
        destructive_hint=True,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def update_entry(
    key: Key,
    fields: Annotated[
        dict[str, str | None] | None,
        Field(
            description=(
                "BibTeX fields to change, e.g. {\"title\": \"...\", \"pages\": \"1--16\"}. "
                "A string sets the field, null or an empty string removes it, and "
                "fields not named here stay as they are. The key cannot be renamed."
            )
        ),
    ] = None,
    entry_type: Annotated[
        str | None, Field(min_length=1, description="New BibTeX entry type, e.g. article")
    ] = None,
    academic_fields: Annotated[
        list[str] | None,
        Field(
            min_length=1,
            description="Replacement list of lowercase kebab-case academic field slugs",
        ),
    ] = None,
    notes: Annotated[
        str | None, Field(description="Replacement notes text; an empty string clears them")
    ] = None,
    tags: Annotated[
        list[str] | None,
        Field(description="Replacement list of topic tags; an empty list clears them"),
    ] = None,
) -> dict[str, Any]:
    """Change part of an existing entry and return the updated entry.

    Only the arguments you pass change; everything else stays as stored. Fails
    when the key is unknown or when nothing to change is given.
    """
    try:
        return _public_entry(
            db.update_entry(
                key,
                entry_type=entry_type,
                academic_fields=academic_fields,
                fields=fields,
                notes=notes,
                tags=None if tags is None else normalize_tags(tags),
            )
        )
    except (ValueError, LookupError) as error:
        raise ToolError(str(error)) from error


@server.tool(
    annotations=ToolAnnotations(
        title="Delete bibliography entry",
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def delete_entry(key: Key) -> dict[str, Any]:
    """Permanently delete an entry.

    Refused when the entry has private source files, summaries, or linked blog
    posts, since deleting it would discard or orphan them; those must be
    handled in Bib Manager first.
    """
    try:
        db.delete_entry(key)
    except (ValueError, LookupError) as error:
        raise ToolError(str(error)) from error
    return {"key": key, "deleted": True}


def _bearer_token(scope: Scope) -> str | None:
    for name, value in scope.get("headers", ()):
        if name == b"authorization":
            scheme, _, token = value.decode("latin-1").partition(" ")
            token = token.strip()
            if scheme.lower() == "bearer" and token:
                return token
            return None
    return None


class RemoteMcpEndpoint:
    """ASGI endpoint: check the bearer token, then serve one stateless request."""

    def __init__(self, mcp_server: MCPServer) -> None:
        self._server = mcp_server
        self._transport_security = TransportSecuritySettings(
            # Bearer tokens, not the Host header, protect this public endpoint;
            # a DNS-rebinding page cannot attach a token it does not have.
            enable_dns_rebinding_protection=False,
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # A connector URL carries its token in the path (/mcp/<token>) for clients that take only a URL.
        path_token = scope.get("path_params", {}).get("token")
        token = path_token if path_token else _bearer_token(scope)
        try:
            authorized = token is not None and await anyio.to_thread.run_sync(
                mcp_tokens.verify_token, token
            )
        except Exception as error:  # noqa: BLE001 - answer 503, log only the class
            # Database errors can echo bound parameters; log only the type.
            logger.error("MCP token check failed: %s", type(error).__name__)
            await JSONResponse(
                {"detail": "Token check unavailable"}, status_code=503
            )(scope, receive, send)
            return
        if not authorized:
            await JSONResponse(
                {"detail": "Valid MCP bearer token required"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )(scope, receive, send)
            return
        # A session manager runs once, so each request gets its own; stateless
        # mode keeps nothing between requests, which suits serverless hosts.
        self._server.streamable_http_app(
            streamable_http_path=MCP_PATH,
            stateless_http=True,
            json_response=True,
            transport_security=self._transport_security,
        )
        manager = self._server.session_manager
        async with manager.run():
            await manager.handle_request(scope, receive, send)


def install(app: FastAPI) -> None:
    """Serve the MCP endpoint at /mcp on the given app."""
    endpoint = RemoteMcpEndpoint(server)
    # Serve /mcp/ too instead of redirecting: some clients drop Authorization on a redirect.
    for path in (MCP_PATH, f"{MCP_PATH}/", f"{MCP_PATH}/{{token}}"):
        app.router.routes.append(Route(path, endpoint=endpoint, include_in_schema=False))
