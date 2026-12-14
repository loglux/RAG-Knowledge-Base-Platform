from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.mcp.tool_policy import CallLimiter
from app.services.mcp_tokens import delete_mcp_token, revoke_mcp_refresh_token, revoke_mcp_token


class FakeSession:
    def __init__(self, row):
        self.row = row
        self.deleted = []

    async def execute(self, statement):
        return SimpleNamespace(scalar_one_or_none=lambda: self.row)

    async def delete(self, row):
        self.deleted.append(row)

    async def commit(self):
        pass


@pytest.mark.asyncio
async def test_another_admins_tokens_cannot_be_revoked_or_deleted():
    row = SimpleNamespace(admin_user_id=1, revoked_at=None)
    db: Any = FakeSession(row)
    assert await revoke_mcp_token(db, uuid4(), 2) is False
    assert await delete_mcp_token(db, uuid4(), 2) is False
    assert await revoke_mcp_refresh_token(db, "jti", 2) is False
    assert row.revoked_at is None and db.deleted == []


@pytest.mark.asyncio
async def test_owner_can_revoke():
    row = SimpleNamespace(admin_user_id=1, revoked_at=None)
    db: Any = FakeSession(row)
    assert await revoke_mcp_token(db, uuid4(), 1) is True
    assert row.revoked_at is not None


def test_tool_call_limit_is_per_caller_and_slides():
    limiter = CallLimiter(limit=2, window=60)
    assert limiter.allow(1, now=0) and limiter.allow(1, now=1)
    assert not limiter.allow(1, now=2)
    assert limiter.allow(2, now=2)
    assert limiter.allow(1, now=61)
