#!/usr/bin/env python3
"""Apply a reviewed tags and academic-fields proposal to the bibliography API.

The proposal is a JSON object keyed by citation key; each value carries
`current_fields`, `current_tags`, `proposed_fields`, and `proposed_tags`
(the extra review columns are ignored). By default the script only compares
the proposal with the live entries and prints what would change.

With `--apply` it exchanges the management password in `BIB_ADMIN_TOKEN`
(environment, or `BIB_ENV_FILE` / `.env.local`) for an admin session and sends
one `PATCH /api/entries/{key}` per changed entry. An entry whose live fields or
tags no longer match the proposal's `current_*` values was edited after the
proposal was made; it is skipped unless `--overwrite-drift` is given.

    python3 scripts/backfill_tags_fields.py /tmp/bibtags/proposal.json
    python3 scripts/backfill_tags_fields.py /tmp/bibtags/proposal.json --apply
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

DEFAULT_API = "https://bib-manager-api.vercel.app"
REPO_ROOT = Path(__file__).resolve().parent.parent
PER_PAGE = 200


class Transport(Protocol):
    def request(
        self, method: str, path: str, body: dict[str, Any] | None = None, token: str | None = None
    ) -> tuple[int, Any]: ...


class HttpTransport:
    """Plain urllib calls, so the script runs without the API's dependencies."""

    def __init__(self, base_url: str, timeout: float = 60) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def request(
        self, method: str, path: str, body: dict[str, Any] | None = None, token: str | None = None
    ) -> tuple[int, Any]:
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            self.base_url + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            payload = error.read()
            try:
                detail = json.loads(payload)
            except ValueError:
                detail = payload.decode(errors="replace")
            return error.code, detail


@dataclass
class Change:
    key: str
    fields: tuple[list[str], list[str]] | None = None
    tags: tuple[list[str], list[str]] | None = None

    def patch(self) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if self.fields:
            body["academic_fields"] = self.fields[1]
        if self.tags:
            body["tags"] = self.tags[1]
        return body


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    drifted: list[str] = field(default_factory=list)
    missing_live: list[str] = field(default_factory=list)
    not_in_proposal: list[str] = field(default_factory=list)


def fetch_entries(transport: Transport) -> dict[str, dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    page = 1
    while True:
        status, payload = transport.request(
            "GET", f"/api/entries?{urllib.parse.urlencode({'page': page, 'per_page': PER_PAGE})}"
        )
        if status != 200:
            raise SystemExit(f"Listing entries failed with {status}: {payload}")
        for entry in payload["entries"]:
            entries[entry["key"]] = entry
        if not payload["entries"] or len(entries) >= payload["total"]:
            return entries
        page += 1


def validate_proposal(proposal: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(proposal, dict) or not proposal:
        raise SystemExit("The proposal must be a non-empty JSON object keyed by citation key")
    for key, item in proposal.items():
        for name in ("proposed_fields", "proposed_tags", "current_fields"):
            value = item.get(name)
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise SystemExit(f"{key}: {name} must be a list of strings")
        if not item["proposed_fields"]:
            raise SystemExit(f"{key}: proposed_fields must name at least one academic field")
    return proposal


def plan_changes(
    proposal: dict[str, dict[str, Any]],
    live: dict[str, dict[str, Any]],
    *,
    overwrite_drift: bool = False,
) -> Plan:
    plan = Plan(not_in_proposal=sorted(set(live) - set(proposal)))
    for key, item in proposal.items():
        entry = live.get(key)
        if entry is None:
            plan.missing_live.append(key)
            continue
        live_fields = list(entry["academic_fields"])
        live_tags = list(entry.get("tags") or [])
        expected_tags = list(item.get("current_tags") or [])
        if (live_fields != item["current_fields"] or live_tags != expected_tags) and not (
            overwrite_drift
        ):
            plan.drifted.append(key)
            continue
        change = Change(key)
        if live_fields != item["proposed_fields"]:
            change.fields = (live_fields, item["proposed_fields"])
        if live_tags != item["proposed_tags"]:
            change.tags = (live_tags, item["proposed_tags"])
        if change.fields or change.tags:
            plan.changes.append(change)
        else:
            plan.unchanged.append(key)
    return plan


def report(plan: Plan, total: int, out=sys.stdout) -> None:
    def line(text: str = "") -> None:
        print(text, file=out)

    field_changes = sum(1 for c in plan.changes if c.fields)
    tag_changes = sum(1 for c in plan.changes if c.tags)
    line(f"Proposal entries: {total}")
    line(f"Entries to update: {len(plan.changes)} (fields {field_changes}, tags {tag_changes})")
    line(f"Already as proposed: {len(plan.unchanged)}")
    line(f"Skipped, edited since the proposal: {len(plan.drifted)}")
    line(f"Missing from the library: {len(plan.missing_live)}")
    line(f"In the library but not in the proposal: {len(plan.not_in_proposal)}")
    for label, keys in (
        ("drifted", plan.drifted),
        ("missing", plan.missing_live),
        ("not in proposal", plan.not_in_proposal),
    ):
        if keys:
            line(f"  {label}: {', '.join(keys)}")
    line()
    for change in plan.changes:
        parts = []
        if change.fields:
            parts.append(f"fields {change.fields[0]} -> {change.fields[1]}")
        if change.tags:
            parts.append(f"tags {change.tags[0]} -> {change.tags[1]}")
        line(f"{change.key}: " + "; ".join(parts))


def admin_credential(env_file: Path) -> str:
    credential = os.environ.get("BIB_ADMIN_TOKEN", "")
    if not credential and env_file.is_file():
        for raw in env_file.read_text(encoding="utf-8").splitlines():
            name, separator, value = raw.strip().partition("=")
            if separator and name.removeprefix("export ").strip() == "BIB_ADMIN_TOKEN":
                credential = value.strip().strip("'\"")
    if not credential:
        raise SystemExit(f"BIB_ADMIN_TOKEN is required (environment or {env_file})")
    return credential


def apply_plan(plan: Plan, transport: Transport, credential: str, out=sys.stdout) -> int:
    status, session = transport.request(
        "POST", "/api/admin/session", {"credential": credential}
    )
    if status != 200:
        raise SystemExit(f"Admin session refused with {status}")
    token = session["token"]
    failures = 0
    for change in plan.changes:
        status, payload = transport.request(
            "PATCH", f"/api/entries/{urllib.parse.quote(change.key, safe='')}", change.patch(), token
        )
        if status == 200:
            print(f"updated {change.key}", file=out)
        else:
            failures += 1
            print(f"FAILED {change.key}: {status} {payload}", file=out)
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("proposal", type=Path, help="Reviewed proposal.json")
    parser.add_argument("--api", default=os.environ.get("BIB_MANAGER_API_URL", DEFAULT_API))
    parser.add_argument("--apply", action="store_true", help="Write the changes")
    parser.add_argument(
        "--overwrite-drift",
        action="store_true",
        help="Also update entries edited since the proposal was made",
    )
    args = parser.parse_args(argv)

    proposal = validate_proposal(json.loads(args.proposal.read_text(encoding="utf-8")))
    transport = HttpTransport(args.api)
    live = fetch_entries(transport)
    if args.apply and any("tags" not in entry for entry in live.values()):
        raise SystemExit(f"{args.api} does not serve entry tags yet; deploy the API first")
    plan = plan_changes(proposal, live, overwrite_drift=args.overwrite_drift)
    report(plan, len(proposal))
    if not args.apply:
        print("\nDry run: nothing was written. Re-run with --apply to write.")
        return 0
    env_file = Path(os.environ.get("BIB_ENV_FILE", REPO_ROOT / ".env.local"))
    failures = apply_plan(plan, transport, admin_credential(env_file))
    print(f"\nUpdated {len(plan.changes) - failures} of {len(plan.changes)} entries")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
