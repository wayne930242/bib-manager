# Bibliography manager

The bibliography is **database-first**:

- The canonical library is a SQL database. Production uses managed
  PostgreSQL; local development can fall back to SQLite.
- `literature/references/bibliography.bib` is a generated Typst/interchange
  artifact, never an input during normal operation.
- Importing a `.bib` file is an explicit migration operation.
- Discovery results are saved to the DB only when selected; searches do not
  automatically pollute the library.

## Database and Windows/WSL

Set `DATABASE_URL` to a pooled PostgreSQL connection string in every deployed
or shared environment (`BIB_DATABASE_URL` remains an optional override). The implementation is provider-neutral; Neon is the
recommended free hosted default without making its SDK part of the app.

If `BIB_DATABASE_URL` is unset, development uses
`~/.local/share/knowledge-base/library.sqlite3`. Keep that fallback file on the
WSL Linux filesystem: do not place it under `/mnt/c`, an Obsidian vault,
OneDrive, Syncthing, or another file-sync/network mount while it is live.
Windows and mobile clients use the HTTP API rather than opening DB files.

Database files and credentials are intentionally excluded from Git.
Set `BIB_CORS_ORIGINS` to the deployed Bib Manager and Blog origins. Public
entry routes expose citation metadata; private source-asset routes require a
separate short-lived management session.

Schema changes are versioned in `apps/api/migrations`. Use the unpooled direct
connection for migrations:

```bash
uv run --project apps/api --directory apps/api alembic upgrade head
```

## Data flow

```text
paper discovery -> explicit save -> PostgreSQL -> selected/full export -> .bib -> Typst
legacy .bib ------------------------^ (one-time or explicit import only)
```

API operations:

- `POST /api/entries` and `/api/entries/batch`: canonical DB writes.
- `POST /api/entries/export`: render selected keys without writing a file.
- `POST /api/cli/export`: regenerate the shared `bibliography.bib` from DB.
- `POST /api/cli/import-legacy`: explicit one-way legacy import.
- `POST /api/sync/blog-posts`: replace bibliography-linked public posts.
- `POST /api/admin/session`: exchange the independent management password for
  a short-lived source-asset session.
- `/api/admin/entries/{key}/assets` and `/api/admin/assets/{id}`: list, upload,
  verify, preview, and download private source assets.

Source files live in a private Cloudflare R2 bucket with `r2.dev` and public
custom-domain access disabled. Neon stores only `source_assets` metadata. The
API issues presigned R2 PUT/GET URLs so file bodies do not pass through Vercel.
Configure `BIB_ADMIN_TOKEN`, `BIB_SESSION_SECRET`, and the `BIB_R2_*` variables
from `.env.example`; never reuse `BIB_SYNC_TOKEN`. Web clients keep the issued
session in `sessionStorage` and never persist the entered credential.

The sync endpoint requires `Authorization: Bearer $BIB_SYNC_TOKEN`. The `blog`
repository runs its sync workflow after related content reaches `main`; it uses
a GitHub variable named
`BIB_MANAGER_API_URL` and a GitHub secret named `BIB_SYNC_TOKEN`.

For a repeatable Vercel deployment, set `BIB_SYNC_TOKEN` alongside the Neon
variables in `.env.local`, authenticate `vercel` and `gh`, then run:

```bash
pnpm deploy:api
```

The script configures encrypted Production/Preview variables, synchronizes the
shared GitHub secret, and deploys `apps/api`. Local development continues to
read `.env.local`; Vercel does not accept Sensitive variables for Development.

## Remote MCP

The API serves a Model Context Protocol endpoint at
`https://bib-manager-api.vercel.app/mcp` (Streamable HTTP, stateless, JSON
responses), so a remote agent can read and edit the library.

Every request needs the token, either as `Authorization: Bearer <token>` or in
the connector URL `https://bib-manager-api.vercel.app/mcp/<token>` for clients
that take only a URL (treat that URL as the secret). Tokens start with
`bibmcp_`; the database keeps only their SHA-256 and an 11-character display
prefix. Mint, list, and revoke them from the Blog admin page, which calls these
admin-session routes server to server:

- `POST /api/admin/mcp-tokens` with `{"label": "grok bot"}` returns `201`
  and the token value, the only time it is shown.
- `GET /api/admin/mcp-tokens` lists every token's `id`, `label`, `prefix`,
  `created_at`, `last_used_at` (updated at most once a minute), and
  `revoked_at`.
- `DELETE /api/admin/mcp-tokens/{id}` revokes the token; the next MCP request
  with it gets `401`.

Tools:

| Tool | Effect |
| --- | --- |
| `search_entries(query, limit)` | Fuzzy search over key, title, author, notes |
| `list_entries(limit, offset)` | One page of entries in library order, with `total` |
| `get_entry(key)` | One entry with its fields, BibTeX, notes, and linked posts |
| `cite_entry(key, style)` | `typst`, `bibtex`, `apa`, or `all` |
| `create_entry(entry)` | Add an entry; refused when the key exists |
| `update_entry(key, fields, entry_type, academic_fields, notes)` | Change only the given parts; `null` removes a field; keys cannot be renamed |
| `delete_entry(key)` | Delete an entry; refused while it has private source assets, summaries, or linked blog posts |

The tools return public bibliography metadata only: no storage keys or
presigned asset URLs. A client configuration looks like this (the token is a
placeholder):

```json
{
  "mcpServers": {
    "bibliography": {
      "type": "http",
      "url": "https://bib-manager-api.vercel.app/mcp",
      "headers": {
        "Authorization": "Bearer bibmcp_EXAMPLE-not-a-real-token"
      }
    }
  }
}
```
