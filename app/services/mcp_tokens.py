"""MCP token management service."""

import hashlib
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import List, Optional
from uuid import UUID, uuid4

from jose import JWTError, jwt
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.database import AdminUser, MCPRefreshToken, MCPToken
from app.utils.time import utcnow

MCP_TOKEN_TYPE = "mcp"
MCP_ACCESS_TOKEN_TYPE = "mcp_access"
MCP_REFRESH_TOKEN_TYPE = "mcp_refresh"


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _token_prefix(token: str, length: int = 8) -> str:
    return token[:length]


async def create_mcp_token(
    db: AsyncSession,
    admin_user_id: int,
    name: Optional[str] = None,
    expires_in_days: Optional[int] = None,
) -> tuple[MCPToken, str]:
    """Create a new MCP token and return (record, plaintext token)."""
    now = utcnow()
    expires_at = None
    if expires_in_days and expires_in_days > 0:
        expires_at = now + timedelta(days=expires_in_days)

    payload = {
        "sub": str(admin_user_id),
        "type": MCP_TOKEN_TYPE,
        "jti": str(uuid4()),
        "iat": now,
    }
    if expires_at:
        payload["exp"] = expires_at

    token = jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    token_hash = _hash_token(token)
    prefix = _token_prefix(token)

    record = MCPToken(
        admin_user_id=admin_user_id,
        name=name,
        token_hash=token_hash,
        token_prefix=prefix,
        created_at=utcnow(),
        expires_at=expires_at,
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)
    return record, token


def _utcnow() -> datetime:
    return utcnow()


async def is_active_admin(db: AsyncSession, admin_user_id: int) -> bool:
    """A disabled or deleted admin keeps no access, whatever tokens they hold."""
    result = await db.execute(select(AdminUser.is_active).where(AdminUser.id == admin_user_id))
    return bool(result.scalar_one_or_none())


def create_mcp_access_token(
    admin_id: int,
    expires_in_minutes: Optional[int] = None,
    *,
    resource: str,
    family_id: str,
) -> tuple[str, int]:
    if expires_in_minutes is None:
        raise ValueError("MCP access token TTL is not configured")
    ttl_minutes = expires_in_minutes
    expires = _utcnow() + timedelta(minutes=ttl_minutes)
    payload = {
        "sub": str(admin_id),
        "type": MCP_ACCESS_TOKEN_TYPE,
        "aud": resource,
        "fam": family_id,
        "jti": str(uuid4()),
        "exp": expires,
        "iat": _utcnow(),
    }
    token = jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return token, ttl_minutes * 60


def create_mcp_refresh_token(
    admin_id: int, expires_in_days: Optional[int] = None
) -> tuple[str, str, datetime]:
    jti = str(uuid4())
    if expires_in_days is None:
        raise ValueError("MCP refresh token TTL is not configured")
    ttl_days = expires_in_days
    expires = _utcnow() + timedelta(days=ttl_days)
    payload = {
        "sub": str(admin_id),
        "type": MCP_REFRESH_TOKEN_TYPE,
        "jti": jti,
        "exp": expires,
        "iat": _utcnow(),
    }
    token = jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return token, jti, expires


async def list_mcp_tokens(db: AsyncSession, admin_user_id: int) -> List[MCPToken]:
    result = await db.execute(
        select(MCPToken)
        .where(MCPToken.admin_user_id == admin_user_id)
        .order_by(MCPToken.created_at.desc())
    )
    return list(result.scalars().all())


async def list_mcp_refresh_tokens(db: AsyncSession, admin_user_id: int) -> List[MCPRefreshToken]:
    """The admin's live grants: one unrevoked, unexpired refresh token each."""
    result = await db.execute(
        select(MCPRefreshToken)
        .where(
            MCPRefreshToken.admin_user_id == admin_user_id,
            MCPRefreshToken.revoked_at.is_(None),
            MCPRefreshToken.expires_at > utcnow(),
        )
        .order_by(MCPRefreshToken.created_at.desc())
    )
    return list(result.scalars().all())


async def revoke_mcp_token(db: AsyncSession, token_id: UUID, admin_user_id: int) -> bool:
    result = await db.execute(select(MCPToken).where(MCPToken.id == token_id))
    token = result.scalar_one_or_none()
    if not token or token.admin_user_id != admin_user_id:
        return False
    if token.revoked_at is None:
        token.revoked_at = utcnow()
        await db.commit()
    return True


async def delete_mcp_token(db: AsyncSession, token_id: UUID, admin_user_id: int) -> bool:
    result = await db.execute(select(MCPToken).where(MCPToken.id == token_id))
    token = result.scalar_one_or_none()
    if not token or token.admin_user_id != admin_user_id:
        return False
    await db.delete(token)
    await db.commit()
    return True


async def verify_mcp_token(db: AsyncSession, token: str) -> Optional[MCPToken]:
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        token_type = payload.get("type")
        if token_type != MCP_TOKEN_TYPE:
            return None
    except JWTError:
        return None

    token_hash = _hash_token(token)
    result = await db.execute(select(MCPToken).where(MCPToken.token_hash == token_hash))
    record = result.scalar_one_or_none()
    if not record:
        return None
    if record.revoked_at is not None:
        return None
    if record.expires_at and record.expires_at <= utcnow():
        return None
    if not await is_active_admin(db, record.admin_user_id):
        return None
    record.last_used_at = utcnow()
    await db.commit()
    return record


async def verify_mcp_access_token(
    db: AsyncSession, token: str, resource: str
) -> Optional[SimpleNamespace]:
    """An OAuth access token: issued for this server, its grant still alive."""
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
            audience=resource,
            options={"require_aud": True, "require_exp": True},
        )
    except JWTError:
        return None
    admin_id, family_id = payload.get("sub"), payload.get("fam")
    if payload.get("type") != MCP_ACCESS_TOKEN_TYPE or not admin_id or not family_id:
        return None
    # The grant lives as long as it has a refresh token that was not revoked.
    alive = await db.execute(
        select(MCPRefreshToken.id)
        .where(MCPRefreshToken.family_id == family_id, MCPRefreshToken.revoked_at.is_(None))
        .limit(1)
    )
    if alive.scalar_one_or_none() is None or not await is_active_admin(db, int(admin_id)):
        return None
    return SimpleNamespace(admin_user_id=int(admin_id))


async def store_mcp_refresh_token(
    db: AsyncSession,
    admin_user_id: int,
    jti: str,
    expires_at: datetime,
    *,
    client_id: str,
    resource: str,
    family_id: str,
) -> MCPRefreshToken:
    record = MCPRefreshToken(
        admin_user_id=admin_user_id,
        jti=jti,
        client_id=client_id,
        resource=resource,
        family_id=family_id,
        expires_at=expires_at,
        created_at=_utcnow(),
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)
    return record


async def revoke_mcp_refresh_token(
    db: AsyncSession, jti: str, admin_user_id: Optional[int] = None
) -> bool:
    result = await db.execute(select(MCPRefreshToken).where(MCPRefreshToken.jti == jti))
    token = result.scalar_one_or_none()
    if not token or (admin_user_id is not None and token.admin_user_id != admin_user_id):
        return False
    if token.revoked_at is None:
        token.revoked_at = _utcnow()
        await db.commit()
    return True


async def revoke_mcp_token_family(db: AsyncSession, family_id: str) -> None:
    """End a grant: every refresh token of it, and with them its access tokens."""
    await db.execute(
        update(MCPRefreshToken)
        .where(MCPRefreshToken.family_id == family_id, MCPRefreshToken.revoked_at.is_(None))
        .values(revoked_at=_utcnow())
    )
    await db.commit()


async def find_mcp_refresh_token(db: AsyncSession, token: str) -> Optional[MCPRefreshToken]:
    """The stored record of a genuine, unexpired refresh token - revoked or not."""
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    except JWTError:
        return None
    if payload.get("type") != MCP_REFRESH_TOKEN_TYPE or not payload.get("jti"):
        return None
    result = await db.execute(select(MCPRefreshToken).where(MCPRefreshToken.jti == payload["jti"]))
    record = result.scalar_one_or_none()
    if not record or record.expires_at <= _utcnow():
        return None
    return record
