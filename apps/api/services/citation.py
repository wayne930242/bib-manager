"""Citation renderings shared by the REST API and the remote MCP endpoint."""

from collections.abc import Mapping
from typing import Any


def citation_formats(key: str, entry: Mapping[str, Any]) -> dict[str, str]:
    """Return the Typst reference, stored BibTeX, and a simple APA line."""
    author = entry.get("author", "Unknown")
    year = entry.get("year", "n.d.")
    title = entry.get("title", "Untitled")
    return {
        "typst": f"@{key}",
        "bibtex": entry["content"],
        "apa": f"{author} ({year}). {title}.",
    }
