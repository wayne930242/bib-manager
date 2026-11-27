import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

import main
from services import database as db

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "backfill_tags_fields.py"
spec = importlib.util.spec_from_file_location("backfill_tags_fields", SCRIPT)
backfill = importlib.util.module_from_spec(spec)
# Dataclasses resolve their module through sys.modules while the class is built.
sys.modules[spec.name] = backfill
spec.loader.exec_module(backfill)


class ClientTransport:
    """Send the script's requests to the in-process API."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.calls: list[tuple[str, str]] = []

    def request(
        self, method: str, path: str, body: dict[str, Any] | None = None, token: str | None = None
    ) -> tuple[int, Any]:
        self.calls.append((method, path))
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        response = self.client.request(method, path, json=body, headers=headers)
        return response.status_code, response.json()


class BackfillScriptTests(unittest.TestCase):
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
        self.transport = ClientTransport(self.client_context.__enter__())
        for key in ("alpha", "beta", "gamma", "edited"):
            db.upsert_entry({"key": key, "academic_fields": ["philosophy"], "title": key})
        db.update_entry("edited", tags=["changed by hand"])
        self.proposal = {
            "alpha": {
                "current_fields": ["philosophy"],
                "current_tags": [],
                "proposed_fields": ["philosophy", "metaphysics"],
                "proposed_tags": ["形上學", "立基"],
            },
            "beta": {
                "current_fields": ["philosophy"],
                "current_tags": [],
                "proposed_fields": ["philosophy"],
                "proposed_tags": ["知識論"],
            },
            "gamma": {
                "current_fields": ["philosophy"],
                "current_tags": [],
                "proposed_fields": ["philosophy"],
                "proposed_tags": [],
            },
            "edited": {
                "current_fields": ["philosophy"],
                "current_tags": [],
                "proposed_fields": ["law"],
                "proposed_tags": ["判例"],
            },
            "absent": {
                "current_fields": ["philosophy"],
                "current_tags": [],
                "proposed_fields": ["philosophy"],
                "proposed_tags": ["x"],
            },
        }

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

    def plan(self, **options):
        live = backfill.fetch_entries(self.transport)
        return backfill.plan_changes(
            backfill.validate_proposal(self.proposal), live, **options
        )

    def test_dry_run_plan_writes_nothing(self) -> None:
        plan = self.plan()
        self.assertEqual([c.key for c in plan.changes], ["alpha", "beta"])
        self.assertEqual(plan.changes[1].fields, None)
        self.assertEqual(plan.unchanged, ["gamma"])
        self.assertEqual(plan.drifted, ["edited"])
        self.assertEqual(plan.missing_live, ["absent"])
        out = io.StringIO()
        backfill.report(plan, len(self.proposal), out)
        self.assertIn("Entries to update: 2 (fields 1, tags 2)", out.getvalue())
        self.assertTrue(all(method == "GET" for method, _ in self.transport.calls))
        self.assertEqual(db.get_entry("alpha")["tags"], [])

    def test_apply_patches_changed_entries_and_skips_drift(self) -> None:
        plan = self.plan()
        failures = backfill.apply_plan(
            plan, self.transport, "test-admin-password", io.StringIO()
        )
        self.assertEqual(failures, 0)
        alpha = db.get_entry("alpha")
        self.assertEqual(alpha["academic_fields"], ["philosophy", "metaphysics"])
        self.assertEqual(alpha["tags"], ["形上學", "立基"])
        self.assertEqual(db.get_entry("beta")["tags"], ["知識論"])
        self.assertEqual(db.get_entry("edited")["tags"], ["changed by hand"])
        self.assertEqual(self.plan().changes, [])

        forced = self.plan(overwrite_drift=True)
        self.assertEqual([c.key for c in forced.changes], ["edited"])

    def test_apply_refuses_a_wrong_credential(self) -> None:
        with self.assertRaises(SystemExit):
            backfill.apply_plan(self.plan(), self.transport, "wrong", io.StringIO())
        self.assertEqual(db.get_entry("alpha")["tags"], [])

    def test_rejects_malformed_proposals(self) -> None:
        for proposal in ({}, {"a": {"proposed_fields": [], "proposed_tags": [], "current_fields": []}}):
            with self.assertRaises(SystemExit):
                backfill.validate_proposal(json.loads(json.dumps(proposal)))
