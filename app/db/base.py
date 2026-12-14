"""Import all models here for Alembic to detect them."""

# Import Base first
# Import all models so Alembic can detect them
from app.models.database import (
    AppSettings,
    Base,
    ChatMessage,
    Conversation,
    Document,
    KnowledgeBase,
    MCPAuthCode,
    MCPAuthEvent,
    MCPOAuthClient,
    MCPRefreshToken,
    MCPToken,
    PromptVersion,
    QAEvalResult,
    QAEvalRun,
    QASample,
    SelfCheckPromptVersion,
)

__all__ = [
    "Base",
    "KnowledgeBase",
    "Document",
    "Conversation",
    "ChatMessage",
    "PromptVersion",
    "SelfCheckPromptVersion",
    "AppSettings",
    "MCPToken",
    "MCPRefreshToken",
    "MCPAuthCode",
    "MCPAuthEvent",
    "MCPOAuthClient",
    "QASample",
    "QAEvalRun",
    "QAEvalResult",
]
