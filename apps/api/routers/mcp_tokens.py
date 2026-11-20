"""Admin management of the bearer tokens that authorize the remote MCP endpoint."""

from fastapi import APIRouter, Depends, HTTPException, status

from models.mcp_token import McpToken, McpTokenCreate, McpTokenCreated, McpTokenList
from routers.dependencies import require_admin_session
from services import mcp_tokens

router = APIRouter(
    prefix="/admin/mcp-tokens",
    tags=["remote MCP tokens"],
    dependencies=[Depends(require_admin_session)],
)


@router.post("", response_model=McpTokenCreated, status_code=status.HTTP_201_CREATED)
def create_mcp_token(payload: McpTokenCreate):
    """Mint a token; the response is the only place its value ever appears."""
    try:
        token, value = mcp_tokens.mint_token(payload.label)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return McpTokenCreated(
        id=token["id"],
        label=token["label"],
        prefix=token["prefix"],
        created_at=token["created_at"],
        token=value,
    )


@router.get("", response_model=McpTokenList)
def list_mcp_tokens():
    return McpTokenList(tokens=[McpToken(**token) for token in mcp_tokens.list_tokens()])


@router.delete("/{token_id}", response_model=McpToken)
def revoke_mcp_token(token_id: str):
    try:
        return McpToken(**mcp_tokens.revoke_token(token_id))
    except mcp_tokens.McpTokenNotFoundError as error:
        raise HTTPException(status_code=404, detail="MCP token not found") from error
