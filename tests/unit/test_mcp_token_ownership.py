from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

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
