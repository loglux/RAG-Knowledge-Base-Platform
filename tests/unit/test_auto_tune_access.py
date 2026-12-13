from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute

from app.api.v1.auto_tune import require_kb_access, router


def fake_session(kb) -> Any:
    return FakeSession(kb)


class FakeSession:
    def __init__(self, kb):
        self.kb = kb

    async def get(self, model, key):
        return self.kb


def test_every_auto_tune_route_checks_kb_access():
    assert router.routes
    for route in router.routes:
        assert isinstance(route, APIRoute)
        calls = [dependency.call for dependency in route.dependant.dependencies]
        assert require_kb_access in calls, route.path


@pytest.mark.asyncio
async def test_another_admin_is_refused():
    kb = SimpleNamespace(user_id=1, is_deleted=False)
    with pytest.raises(HTTPException) as error:
        await require_kb_access(uuid4(), db=fake_session(kb), user_id=2)
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_owner_is_allowed():
    kb = SimpleNamespace(user_id=1, is_deleted=False)
    await require_kb_access(uuid4(), db=fake_session(kb), user_id=1)


@pytest.mark.asyncio
async def test_missing_kb_is_not_found():
    with pytest.raises(HTTPException) as error:
        await require_kb_access(uuid4(), db=fake_session(None), user_id=1)
    assert error.value.status_code == 404
