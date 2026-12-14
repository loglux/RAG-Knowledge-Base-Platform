# Knowledge Base Platform

![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Qdrant](https://img.shields.io/badge/Qdrant-FF6B6B?logo=qdrant&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white)
![OpenSearch](https://img.shields.io/badge/OpenSearch-005EB8?logo=opensearch&logoColor=white)
![OpenAI](https://img.shields.io/badge/OpenAI-111111?logo=openai&logoColor=white)
![Anthropic](https://img.shields.io/badge/Anthropic-191919?logo=anthropic&logoColor=white)
![DeepSeek](https://img.shields.io/badge/DeepSeek-0E0E0E?logoColor=white)
![Voyage](https://img.shields.io/badge/Voyage-1B1F23?logo=voyage&logoColor=white)
![Cohere](https://img.shields.io/badge/Cohere-191919?logo=cohere&logoColor=white)
![Ollama](https://img.shields.io/badge/Ollama-000000?logo=ollama&logoColor=white)
![LangChain](https://img.shields.io/badge/🦜_LangChain-1C3C3C?logoColor=white)
![React](https://img.shields.io/badge/React-61DAFB?logo=react&logoColor=111111)
![Vite](https://img.shields.io/badge/Vite-646CFF?logo=vite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)

Knowledge Base Platform is a production-ready RAG backend with a clean API and a modern web UI. It ingests documents (TXT, MD, FB2, DOCX, PDF), builds a semantic index in Qdrant, and answers questions with grounded citations. It extracts heading structure at upload time to enable section-aware retrieval and precise "show me question X" queries, and provides a **retrieve-only** API for automation and MCP-style tools.

It can be used as a standalone service or integrated into other products via its API (plugin-style: you bring the data, it provides retrieval, citations, and answers).

![Create knowledge base UI](docs/assets/screenshots/create-kb.png)

## Why it is useful

- **High-signal retrieval**: Vector search with Qdrant and configurable chunking.
- **Structured navigation**: LLM-based TOC extraction enables section-aware search.
- **API-first**: Use the backend independently from the UI.
- **Provider-flexible**: OpenAI by default, with optional Anthropic, DeepSeek, Voyage, Cohere, or Ollama.
- **Grounded answers**: Responses are built from your documents, not guesses.
- **Retrieve-only access**: Get chunks + context without creating chat history.

## Key features

- **Document ingestion with intelligent chunking** (txt, md, fb2, docx, pdf):
  - **Simple**: Fast fixed-size chunking with overlap
  - **Smart**: Recursive chunking respecting sentence/paragraph boundaries (recommended for most cases)
  - **Semantic**: Advanced embedding-based boundary detection using cosine similarity to find natural topic changes
- Embedding-based semantic search over unstructured documents
- Qdrant-backed vector index for fast similarity search
- **MMR (Maximal Marginal Relevance)** for diversity-aware search
- Optional BM25 lexical index (OpenSearch) for hybrid retrieval
- **Optional reranking** (Voyage/Cohere) after retrieval for better relevance ordering
- **Self-Check Validation** (optional): Two-stage answer generation with validation for improved accuracy
- **Retrieve-only API** for MCP/search tools (no chat side-effects)
- **KB export/import**: portable archives for backup, migration, and QA
- **Chat export (Markdown)**: separate archive for human reading (not importable)
- **Chat history controls**: delete individual Q/A pairs from a conversation
- **BM25 phrase matching**: adds an exact `match_phrase` clause for strict wording
- **Windowed retrieval (context expansion)** for neighboring chunk context
- **Structural Metadata Indexing**: heading structure extracted at upload time (TXT/MD/FB2/DOCX/PDF), stored as `section_heading`, `section_path`, `section_level` in every Qdrant chunk payload for section-aware retrieval
- **PDF page numbers**: physical (file order) and logical (printed footer number) page numbers tracked per chunk; both are shown in source citations when available
- **Original file preservation**: uploaded files are stored on disk (`./uploads/`) so that **Reprocess** can re-extract heading and page structure with updated logic — useful when parsing improvements are deployed
- **Contextual description enrichment toggle**: configurable at global and KB levels, with per-request override on upload/reprocess
- RAG answers with citations
- FastAPI backend + React frontend
- Docker-first dev setup
- **KB-level retrieval defaults** stored per knowledge base
- JWT-based admin auth for protected endpoints

## Architecture overview

- **API**: FastAPI, async SQLAlchemy
- **Vector DB**: Qdrant
- **Lexical Search**: OpenSearch (BM25)
- **Metadata DB**: PostgreSQL
- **Embeddings**: text embeddings for unstructured data
- **RAG**: Custom retrieval (dense or hybrid) + LLM generation pipeline
- **Frontend**: Vite + React

## How it works

1) Documents are uploaded and chunked.
2) Each chunk is embedded into vectors.
3) Vectors are stored in Qdrant.
4) A query is embedded and matched by similarity.
5) The top chunks are assembled into context for the LLM.
6) The LLM returns a grounded answer with sources.
7) Optional: a TOC/structure pass enables section-aware retrieval.

## Why vectorization matters

Vectorization turns unstructured text into numeric vectors that capture meaning, not just keywords. This lets the system retrieve semantically similar chunks even when the wording differs. It is especially useful for study notes, specs, or large documents where exact keyword matches miss relevant sections.

## Retrieval and citations

The system performs **semantic retrieval**: it embeds the user query, finds the closest chunk vectors, and assembles them into a context window for the LLM. You can also enable **hybrid retrieval** (BM25 + vectors), which boosts exact keyword matches while preserving semantic recall. Because the answer is grounded in retrieved chunks, we can return **citations** (source snippets) alongside the response.

For structured documents, an optional **Structure‑Aware Retrieval** step builds a TOC and section metadata. This enables section‑targeted queries (e.g., "show Question 2"), returning full, verbatim excerpts rather than a generic summary.

![Chat answer with grounded source citations](docs/assets/screenshots/chat-sources.png)

### Retrieve-only (MCP-friendly)

If you need **retrieval without LLM generation** (for tools like MCP `search`/`retrieve`), use:

- `POST /api/v1/retrieve/`

This returns chunks + assembled context **without** creating chat conversations or messages.

`/api/v1/retrieve/` also supports optional `document_ids` filtering, so automation/MCP can limit retrieval to specific documents inside one KB.

You can also set **KB-level retrieval defaults** (e.g., `top_k`, `retrieval_mode`, BM25 settings):

- `GET /api/v1/knowledge-bases/{kb_id}/retrieval-settings`
- `PUT /api/v1/knowledge-bases/{kb_id}/retrieval-settings`
- `DELETE /api/v1/knowledge-bases/{kb_id}/retrieval-settings`

### KB Transfer

- **KB export/import**: `POST /api/v1/kb/export`, `POST /api/v1/kb/import`
- **Chats (Markdown)**: `POST /api/v1/kb/export-chats-md` (separate archive for reading)

## Chunking strategies

The platform supports three chunking strategies with different trade-offs:

### Simple (Fixed-Size)
- **How it works**: Splits text at fixed character positions with configurable overlap
- **Pros**: Fastest, predictable chunk sizes
- **Cons**: May split mid-sentence or mid-word
- **Use when**: Speed is critical, document structure doesn't matter
- **Overlap**: Required (15-20% recommended)

### Smart (Recursive) - Recommended
- **How it works**: Uses LangChain's RecursiveCharacterTextSplitter to split at natural boundaries (paragraphs → sentences → words)
- **Pros**: Respects document structure, maintains coherent chunks
- **Cons**: Slightly slower than simple
- **Use when**: General-purpose chunking for most documents
- **Overlap**: Required (15-20% recommended)

### Semantic (Embeddings-Based)
- **How it works**:
  1. Splits text into sentences (NLTK)
  2. Generates embeddings for each sentence
  3. Calculates cosine similarity between consecutive sentences
  4. Detects boundaries where similarity drops (topic changes)
  5. Groups semantically related sentences into chunks
- **Pros**: Chunks align with natural topic boundaries, better retrieval quality
- **Cons**: Slowest (requires embedding each sentence), GPU recommended
- **Use when**: Documents have clear topic changes, retrieval quality is critical
- **Overlap**: Not used (boundaries are semantic, not positional)
- **Parameters**:
  - `chunk_size`: Maximum chunk size (acts as soft limit, default 800)
  - `min_chunk_size`: Minimum size before merging (default 100)
  - `boundary_method`: "adaptive" (mean - k*std) or "fixed" (constant threshold)

**Dependencies**:
- Simple: None
- Smart: LangChain
- Semantic: NLTK, NumPy, scikit-learn

## PDF parsing (tunable)

PDFs are parsed with [PyMuPDF](https://pymupdf.readthedocs.io/) at upload time. Three parameters are exposed to admins, with app-wide defaults and per-KB overrides (resolution order: KB → app defaults → built-in):

| Parameter | Default | What it does | When to override |
|---|---|---|---|
| `pdf_table_strategy` | `lines` | How `find_tables()` detects tables — by visible borders (`lines`) or by text alignment / column gaps (`text`). | Switch to `text` when retrieval misses obviously tabular data (TOCs, schedules, borderless tables, OCRed PDFs). |
| `pdf_heading_size_sensitivity` | `1.15` | Font-size ratio above which a block becomes a heading (relative to page median). Lower → more aggressive detection. | Lower (e.g. `1.08`) for documents where headings are only slightly bigger than body text. Raise for false positives from emphasised paragraphs. |
| `pdf_min_doc_length` | `100` | Minimum extracted chars; below this the PDF is rejected as likely scanned/OCR-only. | Lower for short legitimate docs (certificates, single-page memos). Raise to be stricter about junk PDFs. |

These also coexist with auto-derived per-document parameters (running header/footer zones, repeat-threshold heading dedup) that don't need tuning.

UI:
- App defaults — **Settings → KB Defaults → PDF Parsing Defaults**
- Per-KB overrides — **KB Details → Settings → Chunking → Edit → PDF Parsing Overrides**

Changing parameters only affects new uploads and reprocessed documents; existing chunks are not auto-rebuilt.

## Quick start (Docker)

This starts the full stack (API + DB + Qdrant + OpenSearch + frontend).

1) Create env file

```bash
cp .env.example .env
# add your OPENAI_API_KEY (or other provider keys)
```

2) Read the runbook (dev ops notes, CORS, restart rules)

[RUNBOOK.md](RUNBOOK.md)

3) Start the stack

```bash
docker compose up -d --build
```

4) Open API docs

```text
http://localhost:8004/docs
```

URLs:
- UI: `http://localhost:5174`
- API: `http://localhost:8004/api/v1`

## 📚 Documentation

Comprehensive API documentation is available in multiple formats:

### 📖 GitHub Wiki (Recommended)
Complete documentation with navigation, examples, and visual diagrams:

- **[📚 Documentation Home](https://github.com/loglux/RAG-Knowledge-Base-Platform/wiki)** - Start here
- **[📖 API Documentation](https://github.com/loglux/RAG-Knowledge-Base-Platform/wiki/API-Documentation)** - Complete API reference with request/response examples, data models, and error handling
- **[⚡ Quick Reference](https://github.com/loglux/RAG-Knowledge-Base-Platform/wiki/Quick-Reference)** - Endpoint tables, common patterns, and bash snippets for rapid development
- **[🗺️ API Map](https://github.com/loglux/RAG-Knowledge-Base-Platform/wiki/API-Map)** - Visual API structure, data flow diagrams, and integration examples

### 🔧 Interactive API Docs (When Running)
Explore and test endpoints directly in your browser:

- **[Swagger UI](http://localhost:8004/docs)** - Interactive API documentation with "Try it out" functionality
- **[ReDoc](http://localhost:8004/redoc)** - Clean, responsive API documentation
- **[OpenAPI JSON](http://localhost:8004/api/v1/openapi.json)** - Machine-readable API specification

### 📁 Local Documentation
Documentation source files are available in the [`docs/`](docs/) directory:
- `API_DOCUMENTATION.md` - Full API reference
- `ENDPOINTS_QUICK_REFERENCE.md` - Quick lookup tables
- `API_MAP.md` - Architecture and diagrams
- `KB_EXPORT_IMPORT.md` - KB export/import (API + format + behavior)

## Minimal API usage

- Create a knowledge base
- Upload a document
- Ask a question
- (Optional) Retrieve-only without creating chats

API details are available in Swagger (`/docs`).

### Retrieve-only example

```bash
curl -X POST http://localhost:8004/api/v1/retrieve/ \
  -H "Content-Type: application/json" \
  -d '{
    "query": "What is this document about?",
    "knowledge_base_id": "your-kb-id",
    "top_k": 5,
    "document_ids": ["doc-uuid-1", "doc-uuid-2"]
  }'
```

MCP tools (`rag_query`, `retrieve_chunks`) support the same filter via `options.document_ids` (UUID or UUID list).

Pagination note: list endpoints accept `page` and `page_size` (default 10, max 100).

## MCP server

The API serves an MCP endpoint at `/mcp` (Streamable HTTP) with tools for querying and managing
knowledge bases. Enable it and choose the tools in **Settings → MCP**.

**Protocol revisions**, over Streamable HTTP: `2026-07-28`, `2025-11-25`, `2025-06-18`,
`2025-03-26` and `2024-11-05`. The first two are verified with the official conformance suite, which
has no requirement set for the older ones; those are covered by the project's own tests. The
deprecated HTTP+SSE transport is not offered.

**Authorization**, one of two modes:

- **Bearer**: an admin creates a token in the UI and gives it to the client.
- **OAuth 2.1**: authorization code with PKCE and resource indicators, rotating refresh tokens.
  Set the **public base URL** first; it is the issuer and the audience of the tokens. Clients can
  identify themselves with a Client ID Metadata Document or register at `/register`. Turn off
  **Let clients register themselves** to accept only the client IDs and redirect addresses listed
  in Settings.

A client only sees the knowledge bases of the admin who authorized it. Disabling an admin ends
their MCP access.

Behind your own reverse proxy, route `/mcp`, `/authorize`, `/token`, `/register` and
`/.well-known/` to the API. Add the proxy's address to `TRUSTED_PROXIES` in `.env`
(for example `TRUSTED_PROXIES=frontend,10.0.0.1`), otherwise all visitors share one rate limit.

`upload_document` with `path` reads only from the calling admin's folder,
`uploads/inbox/<username>/`.

## Windowed Retrieval (Context Expansion)

You can expand retrieval context by including neighboring chunks from the same document.
This helps recover surrounding text that was split during chunking.

API fields:
- `context_expansion: ["window"]`
- `context_window: N` (number of chunks on each side, 0–5)

## Configuration

All configuration lives in `.env`. The sample file is `.env.example`.

Key settings:
- `OPENAI_API_KEY` (or alternate provider keys)
- `QDRANT_URL`
- `OLLAMA_BASE_URL` (optional for local models)
- `MAX_CONTEXT_CHARS` (0 = unlimited)
- `STRUCTURE_ANALYSIS_REQUESTS_PER_MINUTE` (TOC analysis throttle; 0 = unlimited)
- `OPENSEARCH_URL` (optional; required for BM25/hybrid)

### Authentication (JWT)

After the Setup Wizard creates the admin account, all API routes (except `/health`, `/setup`, and `/auth`) require authentication.

- UI login: `http://<host>:5174/login`
- API login: `POST /api/v1/auth/login` (username + password)
- Access token: sent as `Authorization: Bearer <token>`
- Refresh token: stored as an httpOnly cookie; rotate via `POST /api/v1/auth/refresh`
- Logout: `POST /api/v1/auth/logout`

### Reset admin password (Docker)

Use the interactive script to reset an admin password without manual hash copying:

```bash
./scripts/reset_admin_password.sh
```

### CORS (frontend on another host)

If the frontend and API are on different origins (different host or port), CORS is required.

Common cases:
- **Vite frontend on 5174 + API on 8004** → CORS required
- **Nginx proxy** (frontend serves `/api` on same host) → CORS not required

To allow a browser origin, set `CORS_ORIGINS` in `.env` (comma-separated). For example:

```
http://localhost:5174
```

### Database password (Docker secrets)

We now use a Docker‑Compose secret for the database password. This avoids storing the password in `.env` or the database.

1) Create the secret file:
```
./scripts/setup_secrets.sh
```
2) Rebuild and restart:
```
docker compose down
docker compose up -d --build
```

If you don't know the current DB password, reset it first:
```
docker exec -u postgres -it kb-platform-db psql -U postgres -d postgres \
  -c "ALTER USER kb_user WITH PASSWORD 'NEW_PASSWORD';"
```
Then rerun `./scripts/setup_secrets.sh` with the new password.

## Global settings (UI)

Global Settings define defaults for new chats and retrieval behavior:

- **Default LLM model**
- **Top K / Max context / Score threshold / Temperature**
- **General Knowledge Base Configuration** (chunk size/overlap, batch size, chunking strategy)
- **Ingestion enrichment defaults** (`contextual_description_enabled`)
- **PDF Parsing Defaults** — table strategy, heading-size sensitivity, min doc length (see [PDF parsing](#pdf-parsing-tunable))

These defaults are applied unless a specific knowledge base overrides them.
They are saved in the backend and used to initialize new chats and KBs.

## Chat settings (UI)

The chat UI exposes retrieval controls to tune answer quality:

- **Top K**: number of chunks retrieved from the vector store. Typical range 10–50. Higher values add recall but can bring more noise.
- **Max context chars**: limit for assembled context (0 = unlimited). Lower values reduce cost/latency; higher values preserve more context.
- **Score threshold**: minimum similarity score (0–1) to filter low‑relevance chunks. 0 disables filtering; 0.2–0.4 is a good starting range.
- **Temperature**: response randomness. Use 0–0.3 for factual extraction, higher for exploratory/creative explanations.
- **Use MMR (Maximal Marginal Relevance)**: enables diversity-aware search to avoid retrieving too many similar chunks from the same section. Balances relevance and diversity.
- **MMR Diversity** (when MMR enabled): controls the relevance-diversity tradeoff (0.0–1.0). See detailed guidance below.
- **Windowed retrieval**: expands context by adding neighboring chunks (prevents truncated citations; useful for multi-part questions).
- **Retrieval mode**: dense (vectors) or hybrid (BM25 + vectors).
- **BM25 controls** (hybrid only): lexical top‑K and weight blending.
- **Reranking controls**:
  - `rerank_enabled`
  - `rerank_provider` (`auto`, `voyage`, `cohere`)
  - `rerank_model`
  - `rerank_candidate_pool` (how many retrieved chunks are sent to reranker)
  - `rerank_top_n` (how many chunks are kept after rerank)
  - `rerank_min_score` (drop low relevance rerank results)

![Chat retrieval settings](docs/assets/screenshots/chat-settings-retrieval.png)

### Reranking behavior

- Reranking is applied **after retrieval** (dense or hybrid) and **before** context assembly.
- In `auto` mode provider selection is:
  1. `voyage` (if `VOYAGE_API_KEY` exists)
  2. `cohere` (if `COHERE_API_KEY` exists)
  3. no rerank (fallback to original order)
- If provider/API call fails, the system safely falls back to original retrieval ordering.

### How to verify reranking is active

- In UI source cards (`SOURCES`) you should see:
  - `reranked: <provider> (<model>)`
  - `rerank: <score>`
  - `pre: <pre_rerank_score>`
- In API logs you should see:
  - `Rerank applied: provider=... model=... input=... output=...`

### MMR Diversity Parameter Guide

MMR (Maximal Marginal Relevance) balances relevance and diversity in search results. Higher diversity values sacrifice some relevance to retrieve chunks from more varied sources.

**Diversity parameter (0.0 - 1.0):**

| Value | Documents | Behavior | Use Case |
|-------|-----------|----------|----------|
| **0.0** | ~4 docs | Pure relevance (standard vector search) | Highest precision needed |
| **0.3** | ~5 docs | Slight diversity, high relevance | Legal docs, technical specs |
| **0.5** | ~6 docs | **Balanced (recommended default)** ⭐ | General use, Q&A |
| **0.7** | ~8 docs | High diversity, varied sources | Research, exploration |
| **1.0** | ~8 docs | Maximum diversity (lower relevance) | Broad topic overview |

**Trade-off:**
- **Higher diversity** → More different documents, but average relevance score drops (0.67 → 0.59)
- **Lower diversity** → Higher relevance, but chunks may come from same sections

**When to use:**
- `0.3-0.4` — Precision-critical tasks (legal, medical, technical specifications)
- `0.5-0.6` — Default balanced mode for most queries
- `0.7-0.8` — Exploratory research, brainstorming, broad topic surveys

**Example impact** (Top K = 8):
- Without MMR: 4 chunks from Unit 1, 2 from Unit 14, 1 from Unit 2, 1 from Unit 8
- With MMR (0.6): 3 chunks from Unit 1, 2 from Unit 5, 1 each from Units 4, 8, 12 → more diverse sources

### When NOT to use MMR (important!)

MMR is **not always better**. It can hurt answer quality when sequential information is needed:

**❌ Don't use MMR for:**

| Query Type | Why MMR Hurts | Example |
|------------|---------------|---------|
| **Sequential explanations** | Breaks logical flow by skipping intermediate steps | "Explain the rounding rules" → With MMR: gets intro + conclusion but misses rules 1-3. Without MMR: gets complete sequential explanation |
| **Step-by-step instructions** | Scatters steps across different sections | "How to install the software" → With MMR: step 1, step 5, troubleshooting. Without: steps 1-6 in order |
| **Mathematical proofs** | Misses critical intermediate steps | "Prove theorem X" → With MMR: theorem statement + conclusion, missing proof steps |
| **Technical procedures** | Jumps between prerequisites and advanced steps | "Configure authentication" → With MMR: overview + edge cases, missing basic setup |
| **Definition lookups** | Gets related concepts instead of the definition | "What is an API?" → With MMR: mentions of APIs in different contexts vs. focused definition |

**✅ Use MMR for:**

| Query Type | Why MMR Helps | Example |
|------------|---------------|---------|
| **Comparative questions** | Brings perspectives from different sections | "Compare Python vs JavaScript" → gets examples from multiple contexts |
| **Topic overviews** | Samples diverse aspects of a subject | "What is machine learning?" → gets theory, applications, examples from different chapters |
| **Exploratory research** | Discovers unexpected connections | "Applications of blockchain" → finds use cases across finance, healthcare, supply chain |
| **Multi-faceted questions** | Needs information from multiple independent sources | "Pros and cons of microservices" → gets architectural, operational, cost perspectives |
| **Brainstorming** | Maximum idea diversity from varied sources | "Innovation strategies" → collects diverse approaches from different case studies |

**Real example from production:**

Query: *"Tell me about rounding methods"*

- **With MMR (0.6)**: Retrieved chunks from 5 different sections → mentioned "preliminary rounding" but **missed the 3 main rounding rules** (most important part). Answer was incomplete.
- **Without MMR**: Retrieved chunks from 1 section sequentially → got **all 3 rules + examples + edge cases**. Complete answer.

**Rule of thumb:** If your query expects information from **one logical section** of a document (rules, procedures, definitions), **disable MMR**. If you're exploring a topic across **multiple independent sources**, **enable MMR**.

### How these settings interact

- **Top K and Max context**: higher Top K increases recall, but you may need a higher Max context to avoid truncation.
- **Hybrid mode**: BM25 improves exact‑term matches. For paraphrases, keep some weight on dense vectors.
- **MMR vs Top K**: MMR is most effective with larger Top K (20+). With small Top K (5-10), diversity impact is limited.

When you first enable hybrid search on an existing KB, use **Reindex for BM25** to populate the lexical index.

### Tuning for query patterns

The default hybrid mix (dense 0.6 / lexical 0.4) and Top K 10 are tuned for **explanatory queries** — "what is X", "how does Y work", "explain Z". For other query patterns the defaults can underperform; the table below maps observed query types to the tweaks that usually fix them.

| Query pattern | Example | Why default mix struggles | Tweak |
|---|---|---|---|
| **Find by identifier** | `"Open Question 6 from EMA"`, `"What does Activity 14 cover?"`, `"Раздел 5.3"` | Identifier tokens have **strong BM25 signal but weak semantic signal**. The chunk that contains the identifier is usually about a specific topic (e.g. autism statistics, not "questions in general"), so dense similarity ranks general front-matter higher. | Raise `hybrid_lexical_weight` to 0.6+; **or** keep weights and bump Top K to 20–25; **or** add a domain noun to the query (`"Question 6 autism 20 marks"`). |
| **Paraphrase / concept search** | `"how do I handle missing values"`, `"что значит antifragile"` | Works well already — dense embedding handles synonyms. | Keep defaults. Optionally enable MMR if results cluster on a single section. |
| **Long compositional question** | `"Compare the methods used in Question 5 and Question 6 of the EMA"` | The query mentions multiple identifiers AND asks for synthesis. Both Q5 and Q6 chunks must end up in context, but each may compete with front-matter for slots. | Increase Top K to 20+; consider Document filter scoped to the one PDF. |
| **Exact phrase / quotation lookup** | `"the antifragile gets better"` | Quotation is unambiguous lexically. | Set `hybrid_lexical_weight` 0.7+; or temporarily switch to lexical-only retrieval. |
| **"Show me all of X"** enumerations | `"List every TMA cut-off date"`, `"All Activity 6 instances"` | Single retrieval pass returns Top K, not "everything". | Raise Top K to 50; use Document filter; or split into separate questions per source. |
| **Identifier search in a homogeneous KB** | `"Question 6 from EMA"` in a KB of textbook units / exam papers that share boilerplate (covers, plagiarism warnings, GMC sections) | The target chunk has weak token overlap with the query body; *cover-style chunks across many docs* have stronger overlap and saturate BM25 top-K, so the target never even enters the candidate pool. Lifting the weight blend alone is not enough. | Scope to the specific document via the Document filter; raise `lexical_top_k` to 50+ and Top K to 20+. Until the section-heading boost ships, this is the only fully reliable manual workaround for this corpus shape. |

#### Built-in: query-type-aware weighting (shipped)

The retriever auto-detects identifier-style queries (`Question N`, `Section N.N`, `Activity N`, `page N`, etc., and Russian equivalents) and lifts `hybrid_lexical_weight` to at least 0.7 for that one query. So the first row in the table above is mostly already handled — you usually do not need to flip weights manually. The classifier only raises the weight, never lowers it; an explicit user/KB setting that is already more lexical-leaning still wins.

This helps when the right chunk is *in* the lexical candidate pool but ranked too low by the blend. It does **not** help when the chunk is missing from the pool entirely (the "homogeneous KB" row above) — for that, the workaround in the table or the planned section-heading boost is needed.

#### Symptom diagnosis recipe

If a chunk you *know* exists doesn't surface, query OpenSearch directly with `match_phrase` over `kb_chunks`. If it returns the chunk with a high BM25 score (10+), your data is fine and the chunk *is* indexed correctly. From there:

- Chunk shows up in top results when scoped to its document → ranking issue, not indexing. Raise Top K or scope your chat search to the document.
- Chunk does not appear even scoped to its own document → either query phrasing leaves it tied with cover-style chunks (try a more-specific query containing words from the chunk body), or the classifier did not pick up the identifier (check API logs for `Identifier-style query detected`).

#### Systemic improvements still on the roadmap

- **Section-heading boost** — when the query contains a phrase that exactly matches a chunk's `metadata.section_heading`, add a strong, bounded bonus to that chunk's score before the lexical top-K cutoff. This is the real fix for homogeneous-KB identifier search; the section metadata is already populated in both Qdrant and OpenSearch.
- **Identifier-query UX hint** — when classifier fires and top-1 confidence is low, return a structured hint so the chat UI can show "Scope to document" / "Raise Top K" chips next to the result.

## KB settings (UI)

KB‑level configuration (chunk size/overlap, batch size, chunking strategy, and enrichment toggles) is set per KB and affects only new or reprocessed documents.

### Metadata Processing Model

The platform uses two complementary metadata layers during ingestion:

- **Structural Metadata Indexing**: deterministic structure extraction (`section_heading`, `section_path`, `section_level`, page mapping for PDF).  
  Use this for precise section/page grounding and stable behavior without extra model cost.
- **Metadata Enrichment**: optional semantic enrichment (currently `contextual_description`) generated by an LLM during ingestion.  
  Use this when retrieval quality matters more than ingest latency/cost.

These layers are not alternatives: structural metadata tells the system **where** content lives; enrichment helps describe **what** a chunk means in document context.

### Contextual Description Controls

`contextual_description_enabled` is resolved with strict precedence:

1. Request override on operation (`upload/reprocess`)
2. KB override (`knowledge_bases.contextual_description_enabled`)
3. Global default (`app_settings.contextual_description_enabled`)
4. Fallback default (`false`)

Practical guidance:

- Enable globally only if most KBs require highest retrieval quality.
- Keep global off and enable per-KB for targeted quality-sensitive corpora.
- Use request-level force enable/disable for one-time bulk operations (quality reindex vs fast ingest).

### Reprocess behavior

**Reprocess** deletes old vectors and re-ingests the document. For DOCX and PDF files, it also re-extracts the heading map and page map from the original uploaded file, so improved parsing logic (e.g. better heading detection) takes effect without re-uploading.

Original files are stored at `./uploads/{kb_id}/{doc_id}.{ext}` (bind-mounted into the container). Include this directory in backups alongside the database and Qdrant storage.

## Repo layout (minimal)

```
app/           # Backend
frontend/      # UI
docker/        # Docker assets
```

## Status

This project is actively used and evolving. If you want to adapt it to a new domain or provider, the API layer and retrieval engine are designed to be modular.

## License

[GNU Affero General Public License v3.0](LICENSE).
