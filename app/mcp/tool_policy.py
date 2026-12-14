"""Rules applied to every MCP tool: which are enabled, and how often they may be called."""

import time
from collections import defaultdict, deque
from typing import Any, Deque, Dict, Optional

from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware

CALLS_PER_MINUTE = 120


class CallLimiter:
    """Sliding one-minute window per caller, in memory (one API process)."""

    def __init__(self, limit: int = CALLS_PER_MINUTE, window: float = 60.0) -> None:
        self.limit = limit
        self.window = window
        self._calls: Dict[Optional[int], Deque[float]] = defaultdict(deque)

    def allow(self, caller: Optional[int], now: Optional[float] = None) -> bool:
        now = time.monotonic() if now is None else now
        calls = self._calls[caller]
        while calls and now - calls[0] >= self.window:
            calls.popleft()
        if len(calls) >= self.limit:
            return False
        calls.append(now)
        return True


class ToolPolicy(Middleware):
    def __init__(self, enabled_tools, caller_id, limiter: Optional[CallLimiter] = None) -> None:
        self._enabled_tools = enabled_tools
        self._caller_id = caller_id
        self._limiter = limiter or CallLimiter()

    async def on_list_tools(self, context: Any, call_next: Any) -> Any:
        tools = await call_next(context)
        enabled = set(await self._enabled_tools())
        return [tool for tool in tools if tool.name in enabled]

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        name = context.message.name
        if name not in await self._enabled_tools():
            raise ToolError(f"MCP tool '{name}' is disabled.")
        if not self._limiter.allow(self._caller_id()):
            raise ToolError("Too many tool calls. Wait a minute and try again.")
        return await call_next(context)
