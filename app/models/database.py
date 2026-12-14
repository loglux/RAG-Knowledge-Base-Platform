"""SQLAlchemy database models."""

import json
import uuid
from datetime import datetime
from typing import Optional

import sqlalchemy as sa
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.models.enums import ChunkingStrategy, DocumentStatus, FileType
from app.utils.time import utcnow


class Base(DeclarativeBase):
    """Base class for all database models."""

    pass


class KnowledgeBase(Base):
    """Knowledge Base model - represents a collection of documents."""

    __tablename__ = "knowledge_bases"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Qdrant collection name for this KB
    collection_name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)

    # Embedding configuration
    embedding_model: Mapped[str] = mapped_column(
        String(100),
        default="text-embedding-3-large",
        nullable=False,
        comment="Embedding model name (e.g., text-embedding-3-large, voyage-4)",
    )
    embedding_provider: Mapped[str] = mapped_column(
        String(50), default="openai", nullable=False, comment="Embedding provider (openai, voyage)"
    )
    embedding_dimension: Mapped[int] = mapped_column(
        Integer, default=3072, nullable=False, comment="Vector dimension size for embeddings"
    )

    # Chunking configuration
    chunk_size: Mapped[int] = mapped_column(Integer, default=1000, nullable=False)
    chunk_overlap: Mapped[int] = mapped_column(Integer, default=200, nullable=False)
    chunking_strategy: Mapped[ChunkingStrategy] = mapped_column(
        SQLEnum(ChunkingStrategy, values_callable=lambda x: [e.value for e in x]),
        default=ChunkingStrategy.SMART,
        nullable=False,
    )
    upsert_batch_size: Mapped[int] = mapped_column(
        Integer, default=256, nullable=False, comment="Max number of vectors to upsert per request"
    )

    # BM25 (lexical) retrieval configuration (optional overrides)
    bm25_match_mode: Mapped[Optional[str]] = mapped_column(
        String(20), nullable=True, comment="BM25 match mode: strict, balanced, loose"
    )
    bm25_min_should_match: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True, comment="BM25 minimum_should_match percentage (0-100)"
    )
    bm25_use_phrase: Mapped[Optional[bool]] = mapped_column(
        Boolean, nullable=True, comment="Include match_phrase clause in BM25 query"
    )
    bm25_analyzer: Mapped[Optional[str]] = mapped_column(
        String(20), nullable=True, comment="BM25 analyzer profile: auto, mixed, ru, en"
    )
    use_llm_chat_titles: Mapped[Optional[bool]] = mapped_column(
        Boolean,
        nullable=True,
        comment="Override for LLM-generated chat titles (True/False), None = use app default",
    )
    retrieval_settings_json: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="JSON-encoded retrieval settings overrides"
    )
    llm_model: Mapped[Optional[str]] = mapped_column(
        String(100), nullable=True, comment="KB-level LLM model override for chat"
    )
    llm_provider: Mapped[Optional[str]] = mapped_column(
        String(50), nullable=True, comment="KB-level LLM provider override for chat"
    )
    temperature: Mapped[Optional[float]] = mapped_column(
        sa.Float, nullable=True, comment="KB-level temperature override for chat"
    )
    use_self_check: Mapped[Optional[bool]] = mapped_column(
        Boolean, nullable=True, comment="KB-level self-check validation override"
    )
    contextual_description_enabled: Mapped[Optional[bool]] = mapped_column(
        Boolean,
        nullable=True,
        comment="KB-level toggle for contextual description generation during ingestion",
    )

    # PDF parsing overrides (None = inherit from app_settings, then built-in defaults)
    pdf_table_strategy: Mapped[Optional[str]] = mapped_column(
        String(10),
        nullable=True,
        comment="PyMuPDF find_tables strategy: 'lines' or 'text'",
    )
    pdf_heading_size_sensitivity: Mapped[Optional[float]] = mapped_column(
        sa.Float,
        nullable=True,
        comment="Font-size ratio above which a block becomes a heading (default 1.15)",
    )
    pdf_min_doc_length: Mapped[Optional[int]] = mapped_column(
        Integer,
        nullable=True,
        comment="Minimum chars after extraction; below this PDF is rejected as scanned",
    )

    # Statistics
    document_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_chunks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    user_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Owner admin user ID - None means accessible to everyone (legacy/pre-isolation data)",
    )

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    # Soft delete
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Relationships
    documents: Mapped[list["Document"]] = relationship(
        "Document", back_populates="knowledge_base", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<KnowledgeBase(id={self.id}, name='{self.name}')>"


class Document(Base):
    """Document model - represents a document in a knowledge base."""

    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )

    # Knowledge Base relationship
    knowledge_base_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Document metadata
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_type: Mapped[FileType] = mapped_column(
        SQLEnum(FileType, values_callable=lambda x: [e.value for e in x]), nullable=False
    )
    file_size: Mapped[int] = mapped_column(Integer, nullable=False, comment="File size in bytes")

    # Content
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, index=True, comment="SHA-256 hash of content for deduplication"
    )

    # Processing status
    status: Mapped[DocumentStatus] = mapped_column(
        SQLEnum(DocumentStatus, values_callable=lambda x: [e.value for e in x]),
        default=DocumentStatus.PENDING,
        nullable=False,
        index=True,
    )
    embeddings_status: Mapped[DocumentStatus] = mapped_column(
        SQLEnum(DocumentStatus, values_callable=lambda x: [e.value for e in x]),
        default=DocumentStatus.PENDING,
        nullable=False,
        index=True,
        comment="Embedding/Qdrant indexing status",
    )
    bm25_status: Mapped[DocumentStatus] = mapped_column(
        SQLEnum(DocumentStatus, values_callable=lambda x: [e.value for e in x]),
        default=DocumentStatus.PENDING,
        nullable=False,
        index=True,
        comment="BM25/OpenSearch indexing status",
    )
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Processing progress tracking
    processing_stage: Mapped[Optional[str]] = mapped_column(
        String(100),
        nullable=True,
        comment="Current processing stage (e.g., 'Chunking', 'Embedding 50/100')",
    )
    progress_percentage: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False, comment="Processing progress 0-100%"
    )

    # Chunking results
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Vector IDs in Qdrant (stored as JSON-like text)
    vector_ids: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="Comma-separated list of Qdrant vector IDs"
    )

    # Duplicate chunk analysis (JSON string)
    duplicate_chunks_json: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="JSON with duplicate chunk analysis summary"
    )

    # Structural metadata: heading map extracted at upload time (DOCX)
    heading_map_json: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="JSON-encoded heading map for structural metadata indexing"
    )

    # Page map for PDF: [[char_offset, page_number], ...] (1-indexed)
    page_map_json: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="JSON [[char_offset, page_number], ...] for PDF page tracking"
    )

    # Path to original uploaded file on disk (for reprocess support)
    file_path: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="Path to original uploaded file on disk"
    )

    # Auto-detected document language (ISO 639-1 code, e.g. "en", "ru")
    language: Mapped[Optional[str]] = mapped_column(
        String(10), nullable=True, comment="ISO 639-1 language code"
    )

    # Web import metadata (populated for URL-imported documents only)
    source_url: Mapped[Optional[str]] = mapped_column(
        String(2048), nullable=True, comment="Original URL for web-imported documents"
    )
    web_metadata: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        comment="JSON: author, publish_date, sitename, description, canonical_url",
    )

    user_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Owner admin user ID - None means accessible to everyone (legacy/pre-isolation data)",
    )

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )
    processed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Soft delete
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Relationships
    knowledge_base: Mapped["KnowledgeBase"] = relationship(
        "KnowledgeBase", back_populates="documents"
    )

    def __repr__(self) -> str:
        return f"<Document(id={self.id}, filename='{self.filename}', status={self.status})>"

    @property
    def duplicate_chunks(self):
        if not self.duplicate_chunks_json:
            return None
        try:
            return json.loads(self.duplicate_chunks_json)
        except Exception:
            return None

    @property
    def heading_map(self):
        if not self.heading_map_json:
            return None
        try:
            return json.loads(self.heading_map_json)
        except Exception:
            return None

    @property
    def page_map(self):
        if not self.page_map_json:
            return None
        try:
            return json.loads(self.page_map_json)
        except Exception:
            return None


class Conversation(Base):
    """Conversation model - represents a chat thread for a knowledge base."""

    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )

    knowledge_base_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    title: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    settings_json: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="JSON-encoded chat settings overrides"
    )

    user_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Owner admin user ID - None means accessible to everyone (legacy/pre-isolation data)",
    )

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    messages: Mapped[list["ChatMessage"]] = relationship(
        "ChatMessage", back_populates="conversation", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Conversation(id={self.id}, kb_id={self.knowledge_base_id})>"


class PromptVersion(Base):
    """Prompt version model - stores editable system prompts."""

    __tablename__ = "prompt_versions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )
    name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    system_content: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Creator admin user ID (audit only - prompts are global, not per-user scoped)",
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    def __repr__(self) -> str:
        return f"<PromptVersion(id={self.id}, name={self.name})>"


class SelfCheckPromptVersion(Base):
    """Prompt version model for self-check validation."""

    __tablename__ = "self_check_prompt_versions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )
    name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    system_content: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Creator admin user ID (audit only - prompts are global, not per-user scoped)",
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    def __repr__(self) -> str:
        return f"<SelfCheckPromptVersion(id={self.id}, name={self.name})>"


class ChatMessage(Base):
    """Chat message model - represents a single message in a conversation."""

    __tablename__ = "chat_messages"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    role: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    sources_json: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="JSON-encoded list of source chunks (assistant messages only)"
    )
    model: Mapped[Optional[str]] = mapped_column(
        String(100), nullable=True, comment="LLM model used for assistant messages"
    )
    use_self_check: Mapped[Optional[bool]] = mapped_column(
        Boolean, nullable=True, comment="Whether self-check was applied for assistant messages"
    )
    prompt_version_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("prompt_versions.id", ondelete="SET NULL"),
        nullable=True,
        comment="Prompt version used to generate this message",
    )
    message_index: Mapped[int] = mapped_column(Integer, nullable=False)

    # Feedback signal: -1 thumbs down, 0 unrated, +1 thumbs up. Optional
    # free-text comment for the rater. Closes the chat ↔ eval loop:
    # later, +1 rated assistant messages can be promoted into the
    # qa_samples gold corpus and -1 ones surfaced for review.
    rating: Mapped[int] = mapped_column(
        sa.SmallInteger,
        default=0,
        nullable=False,
        server_default="0",
        comment="-1 = thumbs down, 0 = no rating, +1 = thumbs up",
    )
    rating_comment: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        comment="Optional free-text feedback attached to the rating",
    )

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    conversation: Mapped["Conversation"] = relationship("Conversation", back_populates="messages")

    def __repr__(self) -> str:
        return (
            f"<ChatMessage(id={self.id}, role={self.role}, conversation_id={self.conversation_id})>"
        )


class AppSettings(Base):
    """Global application settings."""

    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    llm_model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    llm_provider: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    temperature: Mapped[Optional[float]] = mapped_column(sa.Float, nullable=True)
    top_k: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    max_context_chars: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    score_threshold: Mapped[Optional[float]] = mapped_column(sa.Float, nullable=True)
    rerank_enabled: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    rerank_provider: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    rerank_model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    rerank_candidate_pool: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    rerank_top_n: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    rerank_min_score: Mapped[Optional[float]] = mapped_column(sa.Float, nullable=True)
    retrieval_mode: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    lexical_top_k: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    hybrid_dense_weight: Mapped[Optional[float]] = mapped_column(sa.Float, nullable=True)
    hybrid_lexical_weight: Mapped[Optional[float]] = mapped_column(sa.Float, nullable=True)
    bm25_match_mode: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    bm25_min_should_match: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    bm25_use_phrase: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    bm25_analyzer: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    use_self_check: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    kb_chunk_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    kb_chunk_overlap: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    kb_upsert_batch_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    use_llm_chat_titles: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    active_prompt_version_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("prompt_versions.id", ondelete="SET NULL"),
        nullable=True,
        comment="Active prompt version for RAG system prompt",
    )
    active_self_check_prompt_version_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("self_check_prompt_versions.id", ondelete="SET NULL"),
        nullable=True,
        comment="Active prompt version for self-check validation",
    )
    show_prompt_versions: Mapped[Optional[bool]] = mapped_column(
        Boolean, nullable=True, comment="Whether to display prompt version in chat responses"
    )
    contextual_description_enabled: Mapped[Optional[bool]] = mapped_column(
        Boolean,
        nullable=True,
        comment="Global default for contextual description generation during ingestion",
    )

    # PDF parsing app-wide defaults (KB-level overrides take precedence)
    pdf_table_strategy: Mapped[Optional[str]] = mapped_column(
        String(10),
        nullable=True,
        comment="App default for PyMuPDF find_tables strategy: 'lines' or 'text'",
    )
    pdf_heading_size_sensitivity: Mapped[Optional[float]] = mapped_column(
        sa.Float,
        nullable=True,
        comment="App default for heading detection font-size ratio (default 1.15)",
    )
    pdf_min_doc_length: Mapped[Optional[int]] = mapped_column(
        Integer,
        nullable=True,
        comment="App default for min extracted chars before rejecting as scanned",
    )

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    def __repr__(self) -> str:
        return f"<AppSettings(id={self.id})>"


class AdminUser(Base):
    """Admin user model - for system administration access."""

    __tablename__ = "admin_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="Bcrypt password hash"
    )
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    role: Mapped[str] = mapped_column(
        String(50), default="admin", nullable=False, comment="User role: admin, superadmin"
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    last_login: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    def __repr__(self) -> str:
        return f"<AdminUser(id={self.id}, username='{self.username}', role={self.role})>"


class AdminRefreshToken(Base):
    """Refresh token records for admin users."""

    __tablename__ = "admin_refresh_tokens"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )
    admin_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("admin_users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    jti: Mapped[str] = mapped_column(String(36), unique=True, nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    admin_user: Mapped["AdminUser"] = relationship("AdminUser")


class MCPToken(Base):
    """Bearer tokens for MCP endpoint access."""

    __tablename__ = "mcp_tokens"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )
    admin_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("admin_users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[Optional[str]] = mapped_column(
        String(120), nullable=True, comment="Human-friendly label for the token"
    )
    token_hash: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True, comment="SHA256 hash of the token"
    )
    token_prefix: Mapped[str] = mapped_column(
        String(16), nullable=False, index=True, comment="Token prefix for display"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    admin_user: Mapped["AdminUser"] = relationship("AdminUser")


class MCPRefreshToken(Base):
    """Refresh tokens for MCP OAuth flow."""

    __tablename__ = "mcp_refresh_tokens"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )
    admin_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("admin_users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    jti: Mapped[str] = mapped_column(String(36), unique=True, nullable=False, index=True)
    client_id: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    resource: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)
    family_id: Mapped[Optional[str]] = mapped_column(
        String(36), nullable=True, index=True, comment="Shared by all rotations of one grant"
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    admin_user: Mapped["AdminUser"] = relationship("AdminUser")


class MCPAuthCode(Base):
    """Authorization codes for MCP OAuth2 (PKCE) flow."""

    __tablename__ = "mcp_auth_codes"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )
    admin_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("admin_users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    client_id: Mapped[str] = mapped_column(String(512), nullable=False, index=True)
    resource: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)
    family_id: Mapped[Optional[str]] = mapped_column(
        String(36), nullable=True, comment="Grant created from this code, revoked if it is replayed"
    )
    redirect_uri: Mapped[str] = mapped_column(String(2048), nullable=False)
    code_hash: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        nullable=False,
        index=True,
        comment="SHA256 hash of the authorization code",
    )
    code_challenge: Mapped[str] = mapped_column(String(255), nullable=False)
    code_challenge_method: Mapped[str] = mapped_column(String(16), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    admin_user: Mapped["AdminUser"] = relationship("AdminUser")


class MCPOAuthClient(Base):
    """Clients that registered themselves (RFC 7591). Public clients: no secret."""

    __tablename__ = "mcp_oauth_clients"

    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    redirect_uris: Mapped[str] = mapped_column(Text, nullable=False, comment="JSON list")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class MCPAuthEvent(Base):
    """Audit events for MCP OAuth flows."""

    __tablename__ = "mcp_auth_events"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )
    admin_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    event_type: Mapped[str] = mapped_column(
        String(32), nullable=False, index=True, comment="authorize | token | refresh"
    )
    client_id: Mapped[Optional[str]] = mapped_column(String(512), nullable=True, index=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    admin_user: Mapped[Optional["AdminUser"]] = relationship("AdminUser")


class ConsumedUploadToken(Base):
    """Tracks single-use consumption of presigned document-upload URLs.

    The URL itself is stateless (HMAC-signed, self-describing) — this table
    exists only to reject replay of an otherwise still-valid, unexpired URL.
    See app.services.upload_signing and app.api.v1.uploads.
    """

    __tablename__ = "consumed_upload_tokens"

    upload_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    consumed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class SystemSettings(Base):
    """System configuration settings - stores API keys, database URLs, etc."""

    __tablename__ = "system_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
        index=True,
        comment="Setting key (e.g., 'openai_api_key', 'qdrant_url')",
    )
    value: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="Setting value (encrypted if is_encrypted=True)"
    )
    is_encrypted: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
        comment="Whether value is encrypted (for API keys, passwords)",
    )
    category: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
        comment="Setting category: api, database, system, limits",
    )
    description: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="Human-readable description of the setting"
    )

    # Audit fields
    updated_by: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
        comment="Admin user who last updated this setting",
    )

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    def __repr__(self) -> str:
        return f"<SystemSettings(key='{self.key}', category={self.category}, encrypted={self.is_encrypted})>"


class QASample(Base):
    """Evaluation sample for QA-based RAG tuning."""

    __tablename__ = "qa_samples"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )

    knowledge_base_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str] = mapped_column(Text, nullable=False)

    document_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )
    chunk_index: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source_span: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    question_type: Mapped[Optional[str]] = mapped_column(
        String(20),
        nullable=True,
        comment="factual | summary | comparison | multi_hop (optional, for per-type score breakdown)",
    )

    sample_type: Mapped[str] = mapped_column(
        String(20),
        default="gold",
        nullable=False,
        index=True,
        comment="gold | synthetic | self_consistency",
    )

    # Optional back-link to the chat message this sample was promoted from
    # (👍 rating in chat). Lets us upsert/delete the sample as the rating
    # changes. NULL for samples uploaded via the CSV/JSON path.
    source_message_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("chat_messages.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    def __repr__(self) -> str:
        return f"<QASample(id={self.id}, kb_id={self.knowledge_base_id})>"


class QAEvalRun(Base):
    """Run metadata for QA-based evaluation."""

    __tablename__ = "qa_eval_runs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )

    knowledge_base_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    mode: Mapped[str] = mapped_column(
        String(20), default="gold", nullable=False, comment="gold | synthetic | self_consistency"
    )
    status: Mapped[str] = mapped_column(
        String(20),
        default="pending",
        nullable=False,
        comment="pending | running | completed | failed",
    )
    config_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metrics_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sample_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    processed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    def __repr__(self) -> str:
        return f"<QAEvalRun(id={self.id}, kb_id={self.knowledge_base_id}, status={self.status})>"


class QAEvalResult(Base):
    """Per-sample results for a QA evaluation run."""

    __tablename__ = "qa_eval_results"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("qa_eval_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sample_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("qa_samples.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    answer: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sources_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metrics_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    def __repr__(self) -> str:
        return f"<QAEvalResult(id={self.id}, run_id={self.run_id})>"


class UrlCrawlJob(Base):
    """Background job that discovers and imports multiple pages from a seed URL."""

    __tablename__ = "url_crawl_jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )

    knowledge_base_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Owner admin user ID - None means accessible to everyone (legacy/pre-isolation data)",
    )

    seed_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    scope: Mapped[str] = mapped_column(
        String(20), default="domain", nullable=False, comment="domain | path_prefix | unrestricted"
    )
    max_depth: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    max_pages: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    detect_duplicates: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    contextual_description_enabled: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)

    status: Mapped[str] = mapped_column(
        String(20),
        default="pending",
        nullable=False,
        index=True,
        comment="pending | running | completed | failed",
    )
    pages_discovered: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pages_processed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pages_duplicate: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pages_failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pages_json: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="JSON array of {url, depth, status, document_id, error}"
    )
    error_message: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="Fatal error if the job failed before processing any page"
    )

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    def __repr__(self) -> str:
        return f"<UrlCrawlJob(id={self.id}, seed_url={self.seed_url}, status={self.status})>"


class AdminInvite(Base):
    """
    Single-use invite link for creating a new admin account.

    The raw token is only ever shown once (in the create-invite API
    response) - only its SHA256 hash is stored, same pattern as MCPToken.
    """

    __tablename__ = "admin_invites"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False
    )
    token_hash: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True, comment="SHA256 hash of the token"
    )
    label: Mapped[Optional[str]] = mapped_column(
        String(120), nullable=True, comment="Optional note, e.g. who this invite is for"
    )
    created_by: Mapped[int] = mapped_column(
        Integer, ForeignKey("admin_users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    used_by_admin_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
        comment="Admin account created when this invite was accepted",
    )

    def __repr__(self) -> str:
        return f"<AdminInvite(id={self.id}, label={self.label}, used={self.used_at is not None})>"
