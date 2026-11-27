import json
import os
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError

import main
from models.entry import EntryUpsert, normalize_tags
from services import database as db
from services.bibtex_lists import render_list_field, split_list_field


def entry(key: str, **values) -> dict:
    return {
        "key": key,
        "entry_type": "article",
        "academic_fields": ["philosophy"],
        "title": key.title(),
        **values,
    }


class TagNormalizationTests(unittest.TestCase):
    def test_trims_collapses_and_drops_repeats_keeping_first_spelling(self) -> None:
        self.assertEqual(
            normalize_tags(["  形上學 ", "AI  倫理", "", "ai 倫理", "Grounding", "grounding"]),
            ["形上學", "AI 倫理", "Grounding"],
        )

    def test_rejects_non_lists_braces_and_long_tags(self) -> None:
        for value in ("形上學", ["a{b"], ["back\\slash"], ["x" * 101], [1]):
            with self.assertRaises(ValueError, msg=repr(value)):
                normalize_tags(value)

    def test_models_normalize_and_reject(self) -> None:
        upsert = EntryUpsert(key="a", academic_fields=["philosophy"], tags=[" 立基", "立基"])
        self.assertEqual(upsert.tags, ["立基"])
        self.assertIsNone(EntryUpsert(key="a", academic_fields=["philosophy"]).tags)
        with self.assertRaises(ValidationError):
            EntryUpsert(key="a", academic_fields=["philosophy"], tags=["{bad}"])

    def test_bibtex_list_round_trip_keeps_commas_inside_items(self) -> None:
        items = ["形上學", "van Dalen, Logic and Structure", "AI 倫理"]
        rendered = render_list_field(items)
        self.assertEqual(rendered, "形上學, {van Dalen, Logic and Structure}, AI 倫理")
        self.assertEqual(split_list_field(rendered), items)
        self.assertEqual(split_list_field(r" G{\"o}del , , logic "), ["Gödel", "logic"])


class EntryTagStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.original_database_url = db.DATABASE_URL
        self.original_paths = (db.BIB_PATH, db.LEGACY_NOTES_PATH)
        db.configure_database(f"sqlite:///{self.root / 'library.sqlite3'}")
        db.BIB_PATH = self.root / "bibliography.bib"
        db.LEGACY_NOTES_PATH = self.root / "legacy-notes.toon"

    def tearDown(self) -> None:
        db.BIB_PATH, db.LEGACY_NOTES_PATH = self.original_paths
        db.configure_database(self.original_database_url)
        self.temporary_directory.cleanup()

    def test_tags_are_stored_kept_on_upsert_and_replaced_or_cleared(self) -> None:
        db.init_db()
        saved = db.upsert_entry(entry("alpha", tags=["形上學", " 立基 ", "形上學"]))
        self.assertEqual(saved["tags"], ["形上學", "立基"])
        self.assertEqual(db.upsert_entry(entry("alpha", title="New"))["tags"], ["形上學", "立基"])
        self.assertEqual(db.upsert_entry(entry("beta"))["tags"], [])

        updated = db.update_entry("alpha", tags=["知識論"])
        self.assertEqual(updated["tags"], ["知識論"])
        self.assertEqual(db.update_entry("alpha", tags=[])["tags"], [])
        self.assertEqual(db.get_entry("alpha")["title"], "New")

    def test_tag_fields_cannot_be_smuggled_in_as_bibtex_fields(self) -> None:
        db.init_db()
        with self.assertRaisesRegex(ValueError, "keywords"):
            db.upsert_entry(entry("alpha", fields={"keywords": "a, b"}))
        db.upsert_entry(entry("alpha"))
        for name in ("keywords", "tags", "academicfields"):
            with self.assertRaisesRegex(ValueError, "cannot be set through fields"):
                db.update_entry("alpha", fields={name: "x"})

    def test_tag_filter_and_counts(self) -> None:
        db.init_db()
        db.upsert_entries(
            [
                entry("one", tags=["形上學", "立基"]),
                entry("two", tags=["形上學"]),
                entry("three", tags=["Logic"]),
                entry("four"),
            ]
        )
        page, total = db.get_entries_window(tags=["形上學"])
        self.assertEqual(([e["key"] for e in page], total), (["one", "two"], 2))
        page, total = db.get_entries_window(tags=["形上學", "立基"])
        self.assertEqual(([e["key"] for e in page], total), (["one"], 1))
        page, total = db.get_entries_window(limit=1, offset=1, tags=["形上學"])
        self.assertEqual(([e["key"] for e in page], total), (["two"], 2))
        self.assertEqual([e["key"] for e in db.get_entries_window(tags=["logic"])[0]], ["three"])
        self.assertEqual(db.get_entries_window()[1], 4)
        self.assertEqual(
            db.get_tag_counts(),
            [
                {"tag": "形上學", "count": 2},
                {"tag": "Logic", "count": 1},
                {"tag": "立基", "count": 1},
            ],
        )
        self.assertEqual([e["key"] for e in db.search_entries("立基")], ["one"])

    def test_export_writes_keywords_and_academic_fields_and_import_reads_them(self) -> None:
        db.init_db()
        db.upsert_entry(
            entry(
                "alpha",
                academic_fields=["philosophy", "logic"],
                tags=["邏輯學", "van Dalen, Logic and Structure"],
            )
        )
        db.upsert_entry(entry("beta"))
        rendered = db.export_bibtex(output_path=db.BIB_PATH)
        self.assertIn(
            "  keywords = {邏輯學, {van Dalen, Logic and Structure}},", rendered
        )
        self.assertIn("  academicfields = {philosophy, logic},", rendered)
        self.assertEqual(db.get_entry("alpha")["content"].count("keywords"), 1)
        beta = db.get_entry("beta")["content"]
        self.assertNotIn("keywords", beta)
        self.assertIn("academicfields = {philosophy}", beta)

        db.update_entry("alpha", tags=[], academic_fields=["law"])
        self.assertEqual(db.import_bibtex(db.BIB_PATH, replace=True), 2)
        alpha = db.get_entry("alpha")
        self.assertEqual(alpha["tags"], ["邏輯學", "van Dalen, Logic and Structure"])
        self.assertEqual(alpha["academic_fields"], ["philosophy", "logic"])
        self.assertNotIn("keywords", alpha["fields"])
        self.assertNotIn("academicfields", alpha["fields"])
        self.assertEqual(db.export_bibtex(), rendered)

    def test_import_without_academic_fields_fails_unless_given_explicitly(self) -> None:
        db.init_db()
        db.BIB_PATH.write_text(
            "@article{classified,\n  title = {A},\n  academicfields = {law},\n}\n"
            "@article{bare,\n  title = {B},\n  keywords = {法哲學},\n}\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "without an academicfields field: bare"):
            db.import_bibtex(db.BIB_PATH)
        self.assertIsNone(db.get_entry("classified"))

        self.assertEqual(
            db.import_bibtex(db.BIB_PATH, academic_fields=["computer-science"]), 2
        )
        self.assertEqual(db.get_entry("classified")["academic_fields"], ["law"])
        bare = db.get_entry("bare")
        self.assertEqual(bare["academic_fields"], ["computer-science"])
        self.assertEqual(bare["tags"], ["法哲學"])

    def test_bootstrap_of_unclassified_legacy_file_fails_loudly(self) -> None:
        db.BIB_PATH.write_text("@misc{plain,\n  title = {Plain},\n}\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "academicfields"):
            db.init_db()
        self.assertIsNone(db.get_entry("plain"))

    def test_tags_migration_upgrades_existing_rows_and_downgrades(self) -> None:
        config = Config(str(db.API_ROOT / "alembic.ini"))
        command.upgrade(config, "20261120_04")
        now = datetime.now(UTC).isoformat()
        with db.engine.begin() as connection:
            connection.exec_driver_sql(
                """
                INSERT INTO entries (
                    key, entry_type, academic_fields, title, author, year, journal,
                    publisher, fields, notes, sort_order, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("old", "article", '["law"]', "Old", "", "", "", "", "{}", "", 0, now, now),
            )
        command.upgrade(config, "head")
        with db.engine.connect() as connection:
            tags = connection.exec_driver_sql(
                "SELECT tags FROM entries WHERE key = 'old'"
            ).scalar_one()
        self.assertEqual(json.loads(tags) if isinstance(tags, str) else tags, [])
        self.assertEqual(db.get_entry("old")["tags"], [])

        command.downgrade(config, "20261120_04")
        with db.engine.connect() as connection:
            columns = [
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(entries)")
            ]
            kept = connection.exec_driver_sql(
                "SELECT academic_fields FROM entries WHERE key = 'old'"
            ).scalar_one()
        self.assertNotIn("tags", columns)
        self.assertEqual(json.loads(kept), ["law"])


class EntryTagApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        root = Path(self.temporary_directory.name)
        self.original_database_url = db.DATABASE_URL
        self.original_paths = (db.BIB_PATH, db.LEGACY_NOTES_PATH)
        self.original_environment = {
            name: os.environ.get(name) for name in ("BIB_ADMIN_TOKEN", "BIB_SESSION_SECRET")
        }
        # Test-only fixture credentials.
        os.environ["BIB_ADMIN_TOKEN"] = "test-admin-password"  # noqa: S105
        os.environ["BIB_SESSION_SECRET"] = "test-session-secret-with-32-bytes"  # noqa: S105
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
            "/api/admin/session", json={"credential": "test-admin-password"}
        ).json()
        return {"Authorization": f"Bearer {session['token']}"}

    def test_save_filter_count_and_patch_tags(self) -> None:
        headers = self.admin_headers()
        saved = self.client.post(
            "/api/entries",
            headers=headers,
            json=entry("one", tags=["形上學", " 立基", "形上學"]),
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["tags"], ["形上學", "立基"])
        self.client.post(
            "/api/entries/batch",
            headers=headers,
            json={"entries": [entry("two", tags=["形上學"]), entry("three")]},
        ).raise_for_status()
        self.assertEqual(self.client.get("/api/entries/three").json()["tags"], [])

        listed = self.client.get("/api/entries", params={"tag": "形上學", "per_page": 1})
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["total"], 2)
        self.assertEqual([e["key"] for e in listed.json()["entries"]], ["one"])
        both = self.client.get("/api/entries", params=[("tag", "形上學"), ("tag", "立基")])
        self.assertEqual([e["key"] for e in both.json()["entries"]], ["one"])
        self.assertEqual(self.client.get("/api/entries").json()["total"], 3)
        self.assertEqual(
            self.client.get("/api/entries/tags").json(),
            {"tags": [{"tag": "形上學", "count": 2}, {"tag": "立基", "count": 1}]},
        )

        anonymous = self.client.patch("/api/entries/three", json={"tags": ["x"]})
        self.assertEqual(anonymous.status_code, 401)
        patched = self.client.patch(
            "/api/entries/three",
            headers=headers,
            json={"tags": ["知識論", "知識論 "], "academic_fields": ["philosophy", "law"]},
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertEqual(patched.json()["tags"], ["知識論"])
        self.assertEqual(patched.json()["academic_fields"], ["philosophy", "law"])
        self.assertEqual(patched.json()["title"], "Three")

        missing = self.client.patch("/api/entries/none", headers=headers, json={"tags": []})
        self.assertEqual(missing.status_code, 404)
        for body in ({}, {"tags": ["{x}"]}, {"academic_fields": []}, {"fields": {"keywords": "a"}}):
            response = self.client.patch("/api/entries/three", headers=headers, json=body)
            self.assertEqual(response.status_code, 422, body)
        self.assertEqual(db.get_entry("three")["tags"], ["知識論"])

    def test_import_legacy_takes_explicit_fields_for_unclassified_entries(self) -> None:
        db.BIB_PATH.write_text("@misc{plain,\n  title = {Plain},\n}\n", encoding="utf-8")
        headers = self.admin_headers()
        refused = self.client.post("/api/cli/import-legacy", headers=headers)
        self.assertEqual(refused.status_code, 400)
        self.assertIn("academicfields", refused.json()["detail"])
        imported = self.client.post(
            "/api/cli/import-legacy",
            headers=headers,
            params={"academic_fields": "law"},
        )
        self.assertEqual(imported.status_code, 200, imported.text)
        self.assertEqual(db.get_entry("plain")["academic_fields"], ["law"])
