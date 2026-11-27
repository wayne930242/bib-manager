import hashlib
import json
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

import main
from services import database as db
from services import mcp_tokens
from services import source_asset_records as source_assets

ADMIN_CREDENTIAL = "test-admin-password"
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


class RemoteMcpTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        root = Path(self.temporary_directory.name)
        self.original_database_url = db.DATABASE_URL
        self.original_paths = (db.BIB_PATH, db.LEGACY_NOTES_PATH)
        self.original_environment = {
            name: os.environ.get(name) for name in ("BIB_ADMIN_TOKEN", "BIB_SESSION_SECRET")
        }
        os.environ["BIB_ADMIN_TOKEN"] = ADMIN_CREDENTIAL
        os.environ["BIB_SESSION_SECRET"] = "test-session-secret-with-32-bytes"
        db.configure_database(f"sqlite:///{root / 'library.sqlite3'}")
        db.BIB_PATH = root / "bibliography.bib"
        db.LEGACY_NOTES_PATH = root / "notes.toon"
        self.client_context = TestClient(main.app)
        self.client = self.client_context.__enter__()

    def tearDown(self) -> None:
        self.client_context.__exit__(None, None, None)
        db.BIB_PATH, db.LEGACY_NOTES_PATH = self.original_paths
        db.configure_database(self.original_database_url)
        for name, value in self.original_environment.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self.temporary_directory.cleanup()

    def admin_headers(self) -> dict[str, str]:
        session = self.client.post(
            "/api/admin/session", json={"credential": ADMIN_CREDENTIAL}
        ).json()
        return {"Authorization": f"Bearer {session['token']}"}

    def mint(self, label: str = "grok bot") -> dict[str, Any]:
        response = self.client.post(
            "/api/admin/mcp-tokens", json={"label": label}, headers=self.admin_headers()
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        token: str | None,
        headers: dict[str, str] | None = None,
    ):
        request_headers = dict(MCP_HEADERS)
        if token is not None:
            request_headers["Authorization"] = f"Bearer {token}"
        request_headers.update(headers or {})
        return self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
            headers=request_headers,
        )


class McpTokenAdminTests(RemoteMcpTestCase):
    def test_token_routes_require_admin_session(self) -> None:
        for headers in ({}, {"Authorization": "Bearer not-a-session"}):
            self.assertEqual(
                self.client.post(
                    "/api/admin/mcp-tokens", json={"label": "x"}, headers=headers
                ).status_code,
                401,
            )
            self.assertEqual(
                self.client.get("/api/admin/mcp-tokens", headers=headers).status_code,
                401,
            )
            self.assertEqual(
                self.client.delete(
                    "/api/admin/mcp-tokens/some-id", headers=headers
                ).status_code,
                401,
            )
        with db.engine.connect() as connection:
            self.assertEqual(connection.execute(select(db.mcp_tokens_table)).all(), [])

    def test_mint_returns_plaintext_once_and_stores_only_its_hash(self) -> None:
        created = self.mint("  grok   bot ")
        token = created["token"]
        self.assertTrue(token.startswith("bibmcp_"))
        self.assertGreaterEqual(len(token), len("bibmcp_") + 43)
        self.assertEqual(created["label"], "grok bot")
        self.assertEqual(created["prefix"], token[:11])
        self.assertEqual(
            set(created), {"id", "label", "prefix", "created_at", "token"}
        )

        with db.engine.connect() as connection:
            row = connection.execute(select(db.mcp_tokens_table)).mappings().one()
        self.assertEqual(row["token_hash"], hashlib.sha256(token.encode()).hexdigest())
        self.assertNotIn(token, json.dumps({k: str(v) for k, v in row.items()}))

        listed = self.client.get("/api/admin/mcp-tokens", headers=self.admin_headers())
        self.assertEqual(listed.status_code, 200)
        self.assertNotIn(token, listed.text)
        self.assertNotIn(row["token_hash"], listed.text)
        self.assertEqual(
            listed.json(),
            {
                "tokens": [
                    {
                        "id": created["id"],
                        "label": "grok bot",
                        "prefix": created["prefix"],
                        "created_at": created["created_at"],
                        "last_used_at": None,
                        "revoked_at": None,
                    }
                ]
            },
        )

    def test_mint_rejects_blank_or_long_labels(self) -> None:
        for label in ("", "   ", "x" * 101):
            response = self.client.post(
                "/api/admin/mcp-tokens", json={"label": label}, headers=self.admin_headers()
            )
            self.assertEqual(response.status_code, 422, label)

    def test_revoke_is_soft_and_keeps_first_revocation_time(self) -> None:
        created = self.mint()
        first = self.client.delete(
            f"/api/admin/mcp-tokens/{created['id']}", headers=self.admin_headers()
        )
        self.assertEqual(first.status_code, 200)
        self.assertIsNotNone(first.json()["revoked_at"])
        self.assertNotIn("token", first.json())
        again = self.client.delete(
            f"/api/admin/mcp-tokens/{created['id']}", headers=self.admin_headers()
        )
        self.assertEqual(again.json()["revoked_at"], first.json()["revoked_at"])
        listed = self.client.get(
            "/api/admin/mcp-tokens", headers=self.admin_headers()
        ).json()["tokens"]
        self.assertEqual([token["id"] for token in listed], [created["id"]])
        self.assertEqual(listed[0]["revoked_at"], first.json()["revoked_at"])

        missing = self.client.delete(
            "/api/admin/mcp-tokens/unknown", headers=self.admin_headers()
        )
        self.assertEqual(missing.status_code, 404)


class McpAuthTests(RemoteMcpTestCase):
    def test_missing_wrong_and_revoked_tokens_are_rejected(self) -> None:
        created = self.mint()
        token = created["token"]
        cases = {
            "missing": None,
            "wrong": token[:-4] + "AAAA",
            "unprefixed": "not-a-bibmcp-token",
        }
        for name, candidate in cases.items():
            response = self.rpc("tools/list", token=candidate)
            self.assertEqual(response.status_code, 401, name)
            self.assertEqual(response.headers["www-authenticate"], "Bearer")
            self.assertNotIn(token, response.text)
        basic = self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={**MCP_HEADERS, "Authorization": f"Basic {token}"},
        )
        self.assertEqual(basic.status_code, 401)

        self.assertEqual(self.rpc("tools/list", token=token).status_code, 200)
        slash = self.client.post(
            "/mcp/",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"},
            follow_redirects=False,
        )
        self.assertEqual(slash.status_code, 200)
        unauth_slash = self.client.post(
            "/mcp/",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers=MCP_HEADERS,
            follow_redirects=False,
        )
        self.assertEqual(unauth_slash.status_code, 401)
        in_url = self.client.post(
            f"/mcp/{token}",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers=MCP_HEADERS,
            follow_redirects=False,
        )
        self.assertEqual(in_url.status_code, 200)
        wrong_url = self.client.post(
            f"/mcp/{token[:-4]}AAAA",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers=MCP_HEADERS,
            follow_redirects=False,
        )
        self.assertEqual(wrong_url.status_code, 401)
        self.assertNotIn(token, wrong_url.text)
        self.client.delete(
            f"/api/admin/mcp-tokens/{created['id']}", headers=self.admin_headers()
        ).raise_for_status()
        revoked = self.rpc("tools/list", token=token)
        self.assertEqual(revoked.status_code, 401)
        revoked_url = self.client.post(
            f"/mcp/{token}",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers=MCP_HEADERS,
        )
        self.assertEqual(revoked_url.status_code, 401)

    def test_token_check_failure_answers_503_without_details(self) -> None:
        token = self.mint()["token"]

        def broken(_: str) -> bool:
            raise RuntimeError(f"connection failed for {token}")

        with (
            unittest.mock.patch.object(mcp_tokens, "verify_token", broken),
            self.assertLogs("routers.remote_mcp", level="ERROR") as logs,
        ):
            response = self.rpc("tools/list", token=token)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(token, response.text)
        self.assertNotIn(token, "\n".join(logs.output))

    def test_admin_session_is_not_an_mcp_token(self) -> None:
        session = self.admin_headers()["Authorization"].removeprefix("Bearer ")
        self.assertEqual(self.rpc("tools/list", token=session).status_code, 401)

    def test_use_records_last_used_at(self) -> None:
        created = self.mint()
        self.assertTrue(mcp_tokens.verify_token(created["token"]))
        self.rpc("tools/list", token=created["token"]).raise_for_status()
        listed = self.client.get(
            "/api/admin/mcp-tokens", headers=self.admin_headers()
        ).json()["tokens"]
        self.assertIsNotNone(listed[0]["last_used_at"])

    def test_initialize_and_list_tools(self) -> None:
        token = self.mint()["token"]
        initialized = self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
            token=token,
        )
        self.assertEqual(initialized.status_code, 200, initialized.text)
        self.assertEqual(initialized.json()["result"]["serverInfo"]["name"], "bib-manager")
        self.assertNotIn("mcp-session-id", initialized.headers)

        listed = self.rpc(
            "tools/list", token=token, headers={"MCP-Protocol-Version": "2025-06-18"}
        )
        tools = {tool["name"]: tool for tool in listed.json()["result"]["tools"]}
        self.assertEqual(
            set(tools),
            {
                "search_entries",
                "list_entries",
                "get_entry",
                "cite_entry",
                "create_entry",
                "update_entry",
                "delete_entry",
            },
        )
        hints = {name: tool["annotations"] for name, tool in tools.items()}
        for name in ("search_entries", "list_entries", "get_entry", "cite_entry"):
            self.assertTrue(hints[name]["readOnlyHint"], name)
        for name in ("create_entry", "update_entry", "delete_entry"):
            self.assertFalse(hints[name]["readOnlyHint"], name)
        self.assertFalse(hints["create_entry"]["destructiveHint"])
        self.assertTrue(hints["update_entry"]["destructiveHint"])
        self.assertTrue(hints["delete_entry"]["destructiveHint"])
        self.assertTrue(hints["update_entry"]["idempotentHint"])
        self.assertFalse(hints["create_entry"]["idempotentHint"])
        for name, hint in hints.items():
            self.assertFalse(hint["openWorldHint"], name)
            self.assertTrue(hint["title"], name)
        self.assertEqual(tools["get_entry"]["inputSchema"]["required"], ["key"])


class McpToolTests(RemoteMcpTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.token = self.mint()["token"]
        db.upsert_entry(
            {
                "key": "fine1994essence",
                "entry_type": "article",
                "academic_fields": ["philosophy"],
                "fields": {
                    "title": "Essence and Modality",
                    "author": "Fine, Kit",
                    "year": "1994",
                    "journal": "Philosophical Perspectives",
                    "pages": "1--16",
                },
                "notes": "Counterexamples to modal essentialism",
            }
        )
        db.upsert_entry(
            {
                "key": "quine1948what",
                "entry_type": "article",
                "academic_fields": ["philosophy"],
                "fields": {"title": "On What There Is", "author": "Quine, W. V. O.", "year": "1948"},
            }
        )

    def call(self, name: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        response = self.rpc(
            "tools/call", {"name": name, "arguments": arguments}, token=self.token
        )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        text = result["content"][0]["text"]
        if result.get("isError"):
            return True, text
        return False, result.get("structuredContent", json.loads(text))

    def test_search_list_get_and_cite(self) -> None:
        failed, found = self.call("search_entries", {"query": "essence", "limit": 5})
        self.assertFalse(failed)
        self.assertEqual([entry["key"] for entry in found["entries"]], ["fine1994essence"])

        failed, page = self.call("list_entries", {"limit": 1, "offset": 1})
        self.assertFalse(failed)
        self.assertEqual(page["total"], 2)
        self.assertEqual([entry["key"] for entry in page["entries"]], ["quine1948what"])

        failed, entry = self.call("get_entry", {"key": "fine1994essence"})
        self.assertFalse(failed)
        self.assertEqual(entry["fields"]["pages"], "1--16")
        self.assertIn("@article{fine1994essence,", entry["content"])

        failed, cite = self.call("cite_entry", {"key": "fine1994essence"})
        self.assertFalse(failed)
        self.assertEqual(cite["typst"], "@fine1994essence")
        self.assertEqual(cite["apa"], "Fine, Kit (1994). Essence and Modality.")
        failed, typst = self.call("cite_entry", {"key": "fine1994essence", "style": "typst"})
        self.assertEqual(typst, {"key": "fine1994essence", "typst": "@fine1994essence"})

    def test_read_tools_report_missing_keys_and_bad_arguments(self) -> None:
        for name in ("get_entry", "cite_entry"):
            failed, message = self.call(name, {"key": "missing2000key"})
            self.assertTrue(failed)
            self.assertIn("Entry missing2000key not found", message)
        failed, _ = self.call("list_entries", {"limit": 500})
        self.assertTrue(failed)

    def test_entry_with_private_asset_exposes_no_storage_details(self) -> None:
        source_assets.create_source_asset(
            entry_key="fine1994essence",
            kind="published-pdf",
            filename="fine.pdf",
            media_type="application/pdf",
            byte_size=10,
            sha256="b" * 64,
            storage_key="bibliography/fine1994essence/asset/fine.pdf",
        )
        _, entry = self.call("get_entry", {"key": "fine1994essence"})
        serialized = json.dumps(entry)
        self.assertNotIn("bibliography/fine1994essence/asset", serialized)
        self.assertNotIn("sha256", serialized)

    def test_create_entry_and_refuse_existing_key(self) -> None:
        new_entry = {
            "key": "lewis1986plurality",
            "entry_type": "book",
            "academic_fields": ["philosophy", "metaphysics"],
            "title": "On the Plurality of Worlds",
            "author": "Lewis, David",
            "year": "1986",
            "fields": {"publisher": "Blackwell"},
            "notes": "Modal realism",
        }
        failed, created = self.call("create_entry", {"entry": new_entry})
        self.assertFalse(failed, created)
        self.assertEqual(created["publisher"], "Blackwell")
        self.assertEqual(db.get_entry("lewis1986plurality")["notes"], "Modal realism")

        failed, message = self.call(
            "create_entry",
            {"entry": {**new_entry, "key": "fine1994essence", "title": "Overwrite"}},
        )
        self.assertTrue(failed)
        self.assertIn("Entry fine1994essence already exists", message)
        self.assertEqual(db.get_entry("fine1994essence")["title"], "Essence and Modality")

        failed, _ = self.call(
            "create_entry",
            {"entry": {"key": "bad2000slug", "academic_fields": ["Not A Slug"]}},
        )
        self.assertTrue(failed)
        self.assertIsNone(db.get_entry("bad2000slug"))

    def test_update_entry_changes_only_the_given_parts(self) -> None:
        failed, updated = self.call(
            "update_entry",
            {
                "key": "fine1994essence",
                "fields": {"pages": "1--17", "volume": "8", "journal": None},
                "notes": "Revised note",
            },
        )
        self.assertFalse(failed, updated)
        stored = db.get_entry("fine1994essence")
        self.assertEqual(
            stored["fields"],
            {
                "title": "Essence and Modality",
                "author": "Fine, Kit",
                "year": "1994",
                "pages": "1--17",
                "volume": "8",
            },
        )
        self.assertEqual(stored["journal"], "")
        self.assertEqual(stored["notes"], "Revised note")
        self.assertEqual(stored["entry_type"], "article")
        self.assertEqual(stored["academic_fields"], ["philosophy"])
        self.assertEqual(updated["fields"], stored["fields"])

        failed, _ = self.call(
            "update_entry", {"key": "fine1994essence", "entry_type": "incollection"}
        )
        self.assertFalse(failed)
        stored = db.get_entry("fine1994essence")
        self.assertEqual(stored["entry_type"], "incollection")
        self.assertEqual(stored["notes"], "Revised note")
        self.assertEqual(stored["fields"]["pages"], "1--17")

    def test_tags_through_create_update_list_and_search(self) -> None:
        failed, created = self.call(
            "create_entry",
            {
                "entry": {
                    "key": "lewis1986plurality",
                    "academic_fields": ["philosophy"],
                    "title": "On the Plurality of Worlds",
                    "tags": ["形上學", " 模態 ", "形上學"],
                }
            },
        )
        self.assertFalse(failed, created)
        self.assertEqual(created["tags"], ["形上學", "模態"])

        failed, updated = self.call(
            "update_entry", {"key": "fine1994essence", "tags": ["形上學", "本質"]}
        )
        self.assertFalse(failed, updated)
        self.assertEqual(updated["tags"], ["形上學", "本質"])
        self.assertEqual(db.get_entry("fine1994essence")["notes"], "Counterexamples to modal essentialism")

        failed, page = self.call("list_entries", {"tags": ["形上學"]})
        self.assertFalse(failed, page)
        self.assertEqual(page["total"], 2)
        self.assertEqual(
            [entry["key"] for entry in page["entries"]],
            ["fine1994essence", "lewis1986plurality"],
        )
        failed, found = self.call("search_entries", {"query": "本質"})
        self.assertEqual([entry["key"] for entry in found["entries"]], ["fine1994essence"])

        failed, cleared = self.call("update_entry", {"key": "fine1994essence", "tags": []})
        self.assertFalse(failed, cleared)
        self.assertEqual(db.get_entry("fine1994essence")["tags"], [])
        failed, message = self.call(
            "update_entry", {"key": "fine1994essence", "tags": ["{bad}"]}
        )
        self.assertTrue(failed)
        self.assertIn("braces", message)

    def test_update_entry_refusals(self) -> None:
        cases = [
            ({"key": "missing2000key", "notes": "x"}, "Entry missing2000key not found"),
            ({"key": "fine1994essence"}, "No changes given"),
            (
                {"key": "fine1994essence", "fields": {"key": "renamed2000key"}},
                "cannot be set through fields",
            ),
            (
                {"key": "fine1994essence", "academic_fields": ["Bad Slug"]},
                "kebab-case",
            ),
        ]
        for arguments, expected in cases:
            failed, message = self.call("update_entry", arguments)
            self.assertTrue(failed, arguments)
            self.assertIn(expected, message)
        self.assertIsNone(db.get_entry("renamed2000key"))
        self.assertEqual(db.get_entry("fine1994essence")["fields"]["pages"], "1--16")

    def test_delete_entry(self) -> None:
        failed, result = self.call("delete_entry", {"key": "quine1948what"})
        self.assertFalse(failed)
        self.assertEqual(result, {"key": "quine1948what", "deleted": True})
        self.assertIsNone(db.get_entry("quine1948what"))

        failed, message = self.call("delete_entry", {"key": "quine1948what"})
        self.assertTrue(failed)
        self.assertIn("Entry quine1948what not found", message)

    def test_delete_entry_refuses_when_dependents_exist(self) -> None:
        source_assets.create_source_asset(
            entry_key="fine1994essence",
            kind="published-pdf",
            filename="fine.pdf",
            media_type="application/pdf",
            byte_size=10,
            sha256="c" * 64,
            storage_key="bibliography/fine1994essence/asset/fine.pdf",
        )
        failed, message = self.call("delete_entry", {"key": "fine1994essence"})
        self.assertTrue(failed)
        self.assertIn("1 private source assets", message)
        self.assertIsNotNone(db.get_entry("fine1994essence"))
        self.assertEqual(len(source_assets.get_source_assets("fine1994essence")), 1)

        db.sync_blog_posts(
            [
                {
                    "slug": "on-quine",
                    "title": "On Quine",
                    "url": "https://example.test/on-quine",
                    "source_path": "posts/on-quine.md",
                    "bib_keys": ["quine1948what"],
                }
            ]
        )
        failed, message = self.call("delete_entry", {"key": "quine1948what"})
        self.assertTrue(failed)
        self.assertIn("1 linked blog posts", message)
        self.assertIsNotNone(db.get_entry("quine1948what"))


if __name__ == "__main__":
    unittest.main()
