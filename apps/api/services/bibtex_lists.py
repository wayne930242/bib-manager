"""BibTeX list fields that map to entry columns instead of `fields`.

`keywords` carries an entry's tags and `academicfields` its academic field
slugs. Both are comma-separated; an item that itself contains a comma is
wrapped in braces, as biblatex reads `keywords = {a, {b, c}}` as two items.
"""

from collections.abc import Iterable

from bibtexparser.latexenc import latex_to_unicode

TAGS_FIELD = "keywords"
ACADEMIC_FIELDS_FIELD = "academicfields"
LIST_FIELDS = frozenset({TAGS_FIELD, ACADEMIC_FIELDS_FIELD})


def split_list_field(raw: str) -> list[str]:
    """Split a raw (brace-preserving) BibTeX list value at top-level commas."""
    items: list[str] = []
    depth = 0
    current: list[str] = []
    for character in raw:
        if character == "{":
            depth += 1
        elif character == "}":
            depth = max(depth - 1, 0)
        if character == "," and depth == 0:
            items.append("".join(current))
            current = []
        else:
            current.append(character)
    items.append("".join(current))
    parsed = []
    for item in items:
        item = item.strip()
        if item.startswith("{") and item.endswith("}"):
            item = item[1:-1]
        item = latex_to_unicode(item).replace("{", "").replace("}", "").strip()
        if item:
            parsed.append(item)
    return parsed


def render_list_field(items: Iterable[str]) -> str:
    """Render items as one BibTeX list value, bracing items with commas."""
    return ", ".join(f"{{{item}}}" if "," in item else item for item in items)
