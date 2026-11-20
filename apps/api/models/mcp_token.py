from datetime import datetime

from pydantic import BaseModel, Field


class McpTokenCreate(BaseModel):
    label: str = Field(min_length=1, max_length=100)


class McpToken(BaseModel):
    id: str
    label: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


class McpTokenCreated(BaseModel):
    """The only response that ever carries a token's plaintext value."""

    id: str
    label: str
    prefix: str
    created_at: datetime
    token: str


class McpTokenList(BaseModel):
    tokens: list[McpToken]
