"""One-button retrieval tuning: get questions, sweep presets, apply the best."""

import json
import logging
import random
from dataclasses import replace
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.llm_base import Message
from app.core.llm_factory import create_llm_service
from app.db.session import get_db_session
from app.models.database import AppSettings, Document, KnowledgeBase, QASample
from app.models.enums import RetrievalMode
from app.models.schemas import RetrievalSettingsUpdate
from app.services.qa_eval import (
    _JUDGE_JSON_RE,
    GoldEvalConfig,
    _normalize_text,
    create_gold_run,
    run_gold_evaluation_on_run,
)
from app.services.retrieval_settings import resolve_retrieval_settings_scoped

logger = logging.getLogger(__name__)

QUESTION_COUNT = 20
PASSAGE_CHARS = 2000
# Judge noise on ~20 questions: smaller gains are not worth changing settings for.
MIN_GAIN = 0.03
CURRENT = "current settings"

GENERATE_PROMPT = """You write test questions for a document search system.
From the passage, write ONE question a real user might ask, and its answer.

Rules:
- The question must make sense without seeing the passage: name the subject, never say \
"this article", "the passage" or "the author" without naming them.
- {kind}
- The answer uses only facts from the passage.
- "quote" is one sentence copied exactly from the passage that supports the answer.
- If the passage is a table of contents, a version history, references or navigation, \
reply {{"skip": true}}.

Respond with ONLY a JSON object: {{"question": "...", "answer": "...", "quote": "..."}}"""

KINDS = {
    "factual": "Ask about a specific fact.",
    "summary": "Ask a broad question that needs several facts from the passage to answer.",
}

# kb_id -> progress; lost on restart, the eval runs themselves are persisted.
tune_status: Dict[UUID, Dict[str, Any]] = {}


async def _get_kb(db: AsyncSession, kb_id: UUID) -> KnowledgeBase:
    kb = await db.get(KnowledgeBase, kb_id)
    if kb is None:
        raise ValueError("Knowledge base not found.")
    return kb


def _passages(documents: List[Document], count: int) -> List[tuple[UUID, str]]:
    pool = [
        (doc.id, doc.content[start : start + PASSAGE_CHARS])
        for doc in documents
        for start in range(0, len(doc.content or ""), PASSAGE_CHARS)
        if len(doc.content[start : start + PASSAGE_CHARS]) > 300
    ]
    # Spare passages cover the ones the model skips or misquotes.
    return random.sample(pool, min(len(pool), count * 2))


async def _generate_questions(kb_id: UUID, state: Dict[str, Any]) -> None:
    async with get_db_session() as db:
        documents = list(
            (
                await db.execute(
                    select(Document).where(
                        Document.knowledge_base_id == kb_id, Document.is_deleted == False
                    )
                )
            )
            .scalars()
            .all()
        )
    llm = create_llm_service()
    samples: List[QASample] = []
    for document_id, passage in _passages(documents, QUESTION_COUNT):
        if len(samples) >= QUESTION_COUNT:
            break
        kind = "summary" if len(samples) % 4 == 3 else "factual"
        try:
            response = await llm.generate(
                [
                    Message(role="system", content=GENERATE_PROMPT.format(kind=KINDS[kind])),
                    Message(role="user", content=passage),
                ]
            )
            match = _JUDGE_JSON_RE.search(response.content)
            item = json.loads(match.group(0) if match else response.content)
            quote = _normalize_text(item.get("quote", ""))
            if item.get("skip") or not quote or quote not in _normalize_text(passage):
                continue
            samples.append(
                QASample(
                    knowledge_base_id=kb_id,
                    question=item["question"],
                    answer=item["answer"],
                    document_id=document_id,
                    source_span=item["quote"],
                    question_type=kind,
                    sample_type="synthetic",
                )
            )
            state.update(done=len(samples), total=QUESTION_COUNT)
        except Exception as exc:
            logger.warning("Question generation failed for %s: %s", document_id, exc)

    if len(samples) < 5:
        raise ValueError("Could not generate enough questions from these documents.")
    async with get_db_session() as db:
        await db.execute(
            delete(QASample).where(
                QASample.knowledge_base_id == kb_id, QASample.sample_type == "synthetic"
            )
        )
        db.add_all(samples)
        await db.commit()


async def _presets(kb_id: UUID) -> Dict[str, GoldEvalConfig]:
    async with get_db_session() as db:
        kb = await _get_kb(db, kb_id)
        app_row = (
            await db.execute(select(AppSettings).order_by(AppSettings.id).limit(1))
        ).scalar_one_or_none()
        effective = resolve_retrieval_settings_scoped(kb=kb, app_settings=app_row)

    mode = effective.get("retrieval_mode") or "dense"
    current = GoldEvalConfig(
        top_k=effective.get("top_k") or 5,
        retrieval_mode=getattr(mode, "value", mode),
        lexical_top_k=effective.get("lexical_top_k"),
        dense_weight=effective.get("hybrid_dense_weight", 0.6),
        lexical_weight=effective.get("hybrid_lexical_weight", 0.4),
        bm25_match_mode=effective.get("bm25_match_mode"),
        bm25_min_should_match=effective.get("bm25_min_should_match"),
        bm25_use_phrase=effective.get("bm25_use_phrase"),
        bm25_analyzer=effective.get("bm25_analyzer"),
        max_context_chars=effective.get("max_context_chars") or None,
        score_threshold=effective.get("score_threshold"),
        use_mmr=effective.get("use_mmr", False),
        mmr_diversity=effective.get("mmr_diversity", 0.5),
        rerank_enabled=effective.get("rerank_enabled", False),
        rerank_provider=effective.get("rerank_provider"),
        rerank_model=effective.get("rerank_model"),
        rerank_candidate_pool=effective.get("rerank_candidate_pool"),
        rerank_top_n=effective.get("rerank_top_n"),
        rerank_min_score=effective.get("rerank_min_score"),
        # Answer with the model that chat uses for this KB.
        llm_model=kb.llm_model or (app_row.llm_model if app_row else None),
        llm_provider=kb.llm_provider or (app_row.llm_provider if app_row else None),
    )
    plain = replace(current, rerank_enabled=False, use_mmr=False)
    hybrid = replace(plain, retrieval_mode="hybrid", lexical_top_k=20)
    presets = {
        CURRENT: current,
        "dense, 10 chunks": replace(plain, retrieval_mode="dense", top_k=10),
        "hybrid, meaning first": replace(hybrid, top_k=10, dense_weight=0.6, lexical_weight=0.4),
        "hybrid, keywords first": replace(hybrid, top_k=10, dense_weight=0.3, lexical_weight=0.7),
    }
    if settings.VOYAGE_API_KEY or settings.COHERE_API_KEY:
        rerank = replace(
            hybrid,
            dense_weight=0.6,
            lexical_weight=0.4,
            top_k=30,
            rerank_enabled=True,
            rerank_provider="auto",
            rerank_model=None,
            rerank_candidate_pool=30,
            rerank_min_score=None,
        )
        presets["rerank, 8 chunks"] = replace(rerank, rerank_top_n=8)
        presets["rerank, 12 chunks"] = replace(rerank, rerank_top_n=12)
    return presets


async def _apply(kb_id: UUID, config: GoldEvalConfig) -> None:
    update = RetrievalSettingsUpdate(
        top_k=config.top_k,
        retrieval_mode=RetrievalMode(config.retrieval_mode),
        lexical_top_k=config.lexical_top_k,
        hybrid_dense_weight=config.dense_weight,
        hybrid_lexical_weight=config.lexical_weight,
        max_context_chars=config.max_context_chars,
        score_threshold=config.score_threshold,
        use_mmr=config.use_mmr,
        mmr_diversity=config.mmr_diversity,
        rerank_enabled=config.rerank_enabled,
        rerank_provider=config.rerank_provider,
        rerank_model=config.rerank_model,
        rerank_candidate_pool=config.rerank_candidate_pool,
        rerank_top_n=config.rerank_top_n,
        rerank_min_score=config.rerank_min_score,
        bm25_match_mode=config.bm25_match_mode,
        bm25_min_should_match=config.bm25_min_should_match,
        bm25_use_phrase=config.bm25_use_phrase,
        bm25_analyzer=config.bm25_analyzer,
    )
    async with get_db_session() as db:
        kb = await _get_kb(db, kb_id)
        kb.retrieval_settings_json = json.dumps(update.model_dump(mode="json", exclude_none=True))
        await db.commit()


def pick_winner(scores: Dict[str, tuple[float, float]]) -> str:
    """scores: preset -> (judge, recall). Current settings stay unless clearly beaten."""
    best = max(scores, key=lambda name: scores[name])
    if best != CURRENT and scores[best][0] - scores[CURRENT][0] < MIN_GAIN:
        return CURRENT
    return best


async def run_tune(kb_id: UUID) -> None:
    state = tune_status[kb_id]
    try:
        async with get_db_session() as db:
            gold = await db.scalar(
                select(func.count())
                .select_from(QASample)
                .where(QASample.knowledge_base_id == kb_id, QASample.sample_type == "gold")
            )
        sample_type = "gold" if gold else "synthetic"
        if not gold:
            state.update(stage="Writing test questions", done=0, total=QUESTION_COUNT)
            await _generate_questions(kb_id, state)

        presets = await _presets(kb_id)
        scores: Dict[str, tuple[float, float]] = {}
        for number, (name, preset) in enumerate(presets.items()):
            state.update(stage=f"Testing: {name}", done=number, total=len(presets))
            config = replace(
                preset,
                sample_type=sample_type,
                sample_limit=QUESTION_COUNT,
                spread_samples=True,
            )
            async with get_db_session() as db:
                kb = await _get_kb(db, kb_id)
                run = await create_gold_run(db, kb, config)
                await db.commit()
                await run_gold_evaluation_on_run(db, kb, run, config)
                await db.commit()
                metrics = json.loads(run.metrics_json or "{}")
            judge: Optional[float] = metrics.get("llm_judge_avg")
            if judge is not None and not metrics.get("errors"):
                scores[name] = (judge, metrics.get("recall_avg") or 0.0)

        if CURRENT not in scores:
            raise ValueError("Current settings could not be evaluated, nothing was changed.")
        winner = pick_winner(scores)
        if winner != CURRENT:
            await _apply(kb_id, presets[winner])
        state.update(
            status="completed",
            stage="Done",
            done=len(presets),
            total=len(presets),
            winner=winner,
            applied=winner != CURRENT,
            questions="yours" if gold else "generated",
            scores={name: round(judge, 3) for name, (judge, _) in scores.items()},
        )
    except Exception as exc:
        logger.exception("KB tune failed for %s", kb_id)
        state.update(status="failed", stage="Failed", error=str(exc))
