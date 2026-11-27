import re
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field, field_validator

ACADEMIC_FIELD_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_TAG_LENGTH = 100
# Braces would unbalance the BibTeX `keywords` field the tags are exported to.
_FORBIDDEN_TAG_CHARACTERS = frozenset("{}\\")


def normalize_tags(value: object) -> list[str]:
    """Trim tags, collapse inner whitespace, and drop empty and repeated ones.

    Tags keep their case and script (中文 or English); two tags that differ
    only in letter case count as one, and the first spelling wins.
    """
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ValueError("Tags must be a list of strings")
    tags: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError("Tags must be a list of strings")
        tag = " ".join(item.split())
        if not tag:
            continue
        if len(tag) > MAX_TAG_LENGTH:
            raise ValueError(f"Tags must be at most {MAX_TAG_LENGTH} characters")
        if _FORBIDDEN_TAG_CHARACTERS.intersection(tag):
            raise ValueError("Tags may not contain braces or backslashes")
        folded = tag.casefold()
        if folded not in seen:
            seen.add(folded)
            tags.append(tag)
    return tags


def _validate_academic_fields(value: list[str]) -> list[str]:
    normalized = list(dict.fromkeys(field.strip() for field in value))
    if not normalized:
        raise ValueError("At least one academic field is required")
    invalid = [
        field for field in normalized if not ACADEMIC_FIELD_PATTERN.fullmatch(field)
    ]
    if invalid:
        raise ValueError("Academic fields must be lowercase kebab-case slugs")
    return normalized


class RelatedBlogPost(BaseModel):
    slug: str
    title: str
    url: str
    published_at: Optional[datetime] = None
    relation_type: str


class EntryBase(BaseModel):
    key: str
    entry_type: str
    academic_fields: list[str] = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)
    title: Optional[str] = None
    author: Optional[str] = None
    year: Optional[str] = None
    journal: Optional[str] = None
    publisher: Optional[str] = None
    fields: dict[str, str] = Field(default_factory=dict)
    content: str

    _normalize_academic_fields = field_validator("academic_fields")(
        _validate_academic_fields
    )
    _normalize_tags = field_validator("tags", mode="before")(normalize_tags)


class Entry(EntryBase):
    notes: Optional[str] = None
    has_pdf: bool = False
    blog_posts: list[RelatedBlogPost] = Field(default_factory=list)
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class EntryList(BaseModel):
    entries: list[Entry]
    total: int
    page: int
    per_page: int


class TagCount(BaseModel):
    tag: str
    count: int


class TagCounts(BaseModel):
    tags: list[TagCount]


class EntryPatch(BaseModel):
    """A partial edit: only the given parts change, the key is immutable."""

    entry_type: Optional[str] = Field(default=None, min_length=1)
    academic_fields: Optional[list[str]] = Field(default=None, min_length=1)
    tags: Optional[list[str]] = None
    fields: Optional[dict[str, Optional[str]]] = None
    notes: Optional[str] = None

    @field_validator("academic_fields")
    @classmethod
    def _normalize_academic_fields(
        cls, value: Optional[list[str]]
    ) -> Optional[list[str]]:
        return None if value is None else _validate_academic_fields(value)

    @field_validator("tags", mode="before")
    @classmethod
    def _normalize_tags(cls, value: object) -> Optional[list[str]]:
        return None if value is None else normalize_tags(value)


class NoteUpdate(BaseModel):
    notes: str


class EntryUpsert(BaseModel):
    key: str
    entry_type: str = "misc"
    academic_fields: list[str] = Field(min_length=1)
    fields: dict[str, str] = Field(default_factory=dict)
    title: Optional[str] = None
    author: Optional[str] = None
    year: Optional[str] = None
    journal: Optional[str] = None
    publisher: Optional[str] = None
    notes: Optional[str] = None
    # Omitted keeps the stored tags on update; an empty list clears them.
    tags: Optional[list[str]] = None

    _normalize_academic_fields = field_validator("academic_fields")(
        _validate_academic_fields
    )

    @field_validator("tags", mode="before")
    @classmethod
    def _normalize_tags(cls, value: object) -> Optional[list[str]]:
        return None if value is None else normalize_tags(value)


class EntryBatchUpsert(BaseModel):
    entries: list[EntryUpsert]


class BlogPostUpsert(BaseModel):
    slug: str
    title: str
    url: str
    source_path: str
    published_at: Optional[datetime] = None
    bib_keys: list[str] = Field(min_length=1)


class BlogPostSync(BaseModel):
    posts: list[BlogPostUpsert]


class BibExportRequest(BaseModel):
    keys: Optional[list[str]] = None


class CiteFormat(BaseModel):
    typst: str  # @key
    bibtex: str  # full entry
    apa: Optional[str] = None


class Stats(BaseModel):
    total_entries: int
    entries_with_notes: int
    entry_types: dict[str, int]
    duplicate_keys: dict[str, int] = Field(default_factory=dict)
    duplicate_count: int = 0
