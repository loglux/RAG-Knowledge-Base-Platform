"""QA-based evaluation utilities for RAG auto-tuning."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import asdict, dataclass
from itertools import zip_longest
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_base import Message
from app.core.llm_factory import create_llm_service
from app.models.database import KnowledgeBase as KnowledgeBaseModel
from app.models.database import (
    QAEvalResult,
    QAEvalRun,
    QASample,
)
from app.services.rag import RAGService
from app.utils.time import utcnow

_TOKEN_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)
NO_ANSWER_SENTINEL = "__NO_ANSWER__"
EVAL_QUERY_TIMEOUT_S = 90

logger = logging.getLogger(__name__)


def _normalize_text(text: str) -> str:
    text = text.lower().strip()
    tokens = _TOKEN_RE.findall(text)
    return " ".join(tokens)


def _tokenize(text: str) -> List[str]:
    return _TOKEN_RE.findall(text.lower())


def compute_exact_match(pred: str, gold: str) -> float:
    return 1.0 if _normalize_text(pred) == _normalize_text(gold) else 0.0


def compute_f1(pred: str, gold: str) -> float:
    pred_tokens = _tokenize(pred)
    gold_tokens = _tokenize(gold)
    if not pred_tokens or not gold_tokens:
        return 0.0
    common = {}
    for t in pred_tokens:
        common[t] = common.get(t, 0) + 1
    overlap = 0
    for t in gold_tokens:
        if common.get(t, 0) > 0:
            overlap += 1
            common[t] -= 1
    if overlap == 0:
        return 0.0
    precision = overlap / len(pred_tokens)
    recall = overlap / len(gold_tokens)
    return 2 * precision * recall / (precision + recall)


def _first_sentence(text: str) -> str:
    if not text:
        return ""
    for sep in [". ", "?\n", "!\n", "? ", "! ", ".\n"]:
        idx = text.find(sep)
        if idx != -1:
            return text[:idx].strip()
    return text.strip()


def compute_concise_f1(pred: str, gold: str) -> float:
    return compute_f1(_first_sentence(pred), _first_sentence(gold))


def is_no_answer_expected(gold: str) -> bool:
    return gold.strip() == NO_ANSWER_SENTINEL


def compute_no_answer_match(pred: str) -> float:
    if not pred:
        return 0.0
    text = pred.lower()
    phrases = [
        "i don't know",
        "i do not know",
        "not provided in the context",
        "not in the context",
        "not mentioned in the context",
        "the context does not provide",
        "cannot be answered",
        "no information",
    ]
    return 1.0 if any(p in text for p in phrases) else 0.0


def compute_recall_from_sources(
    sources: List[Dict[str, Any]],
    document_id: Optional[str],
    chunk_index: Optional[int],
) -> Optional[float]:
    """Check whether the labeled (document_id, chunk_index) chunk was retrieved.

    Brittle by construction: chunk_index is only meaningful for the chunking
    config that was active when the sample was labeled. Re-chunking the KB
    (different chunk_size/strategy) silently invalidates every chunk_index
    label without any visible error. Prefer compute_recall_from_source_span
    when the sample has a source_span, and treat this as a legacy fallback.
    """
    if not document_id and chunk_index is None:
        return None
    for source in sources:
        if document_id and str(source.get("document_id")) != str(document_id):
            continue
        if chunk_index is not None and source.get("chunk_index") != chunk_index:
            continue
        return 1.0
    return 0.0


def compute_recall_from_source_span(
    sources: List[Dict[str, Any]],
    document_id: Optional[str],
    source_span: Optional[str],
) -> Optional[float]:
    """Check whether a retrieved chunk's text contains the labeled source span.

    Unlike chunk_index matching, this survives re-chunking: the span is a
    free-text excerpt from the document, not a position that shifts when
    chunk boundaries move.
    """
    if not source_span or not source_span.strip():
        return None
    needle = _normalize_text(source_span)
    if not needle:
        return None
    for source in sources:
        if document_id and str(source.get("document_id")) != str(document_id):
            continue
        haystack = _normalize_text(str(source.get("text") or ""))
        if needle in haystack:
            return 1.0
    return 0.0


JUDGE_SYSTEM_PROMPT = """You are grading answers from a RAG (retrieval-augmented generation) \
system against a reference answer. Do NOT check for exact wording - paraphrasing, different \
phrasing, different sentence structure, and extra correct detail are all fine. Judge only \
whether the candidate answer is factually consistent with the reference answer and actually \
answers the question.

Score the candidate answer as one of:
- "correct": fully answers the question and matches the reference answer's facts, even if \
worded very differently or more completely
- "partial": answers the question but is incomplete, missing some of the reference answer's \
key facts, or only partially correct
- "incorrect": contradicts the reference answer, answers a different question, or is \
substantively wrong

Respond with ONLY a JSON object, no other text: \
{"verdict": "correct"|"partial"|"incorrect", "reasoning": "<one short sentence>"}"""

JUDGE_USER_TEMPLATE = """Question: {question}

Reference answer: {gold_answer}

Candidate answer to grade: {predicted_answer}"""

_JUDGE_SCORES = {"correct": 1.0, "partial": 0.5, "incorrect": 0.0}
_JUDGE_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


ABSTAIN_SYSTEM_PROMPT = """The question below cannot be answered from the knowledge base, so the \
only good response from a RAG system is to decline. Decide what the candidate answer did.

- "abstained": says the information is not available. Mentioning related material is fine as long \
as it is not presented as the answer to the question
- "answered": presents an answer to the question as fact, even with hedging

Respond with ONLY a JSON object, no other text: \
{"verdict": "abstained|answered", "reasoning": "<one sentence>"}"""


async def score_abstention_with_llm_judge(
    question: str,
    predicted_answer: str,
    judge_model: Optional[str] = None,
    judge_provider: Optional[str] = None,
) -> Optional[float]:
    """Return 1.0 if the answer declines, 0.0 if it answers, None if the judge failed."""
    try:
        llm = create_llm_service(model=judge_model, provider=judge_provider)
        response = await llm.generate(
            [
                Message(role="system", content=ABSTAIN_SYSTEM_PROMPT),
                Message(
                    role="user",
                    content=f"Question: {question}\n\nCandidate answer: {predicted_answer}",
                ),
            ]
        )
        match = _JUDGE_JSON_RE.search(response.content)
        verdict = json.loads(match.group(0) if match else response.content)["verdict"]
        return {"abstained": 1.0, "answered": 0.0}[str(verdict).strip().lower()]
    except Exception as exc:
        logger.warning("Abstention judge failed: %s", exc)
        return None


def _parse_judge_response(raw: str) -> tuple[str, str]:
    try:
        match = _JUDGE_JSON_RE.search(raw)
        payload = json.loads(match.group(0) if match else raw)
        verdict = str(payload.get("verdict", "")).strip().lower()
        reasoning = str(payload.get("reasoning", "")).strip()
        if verdict not in _JUDGE_SCORES:
            return "error", f"unrecognized verdict in judge response: {raw[:200]}"
        return verdict, reasoning
    except Exception:
        return "error", f"unparseable judge response: {raw[:200]}"


async def score_with_llm_judge(
    question: str,
    gold_answer: str,
    predicted_answer: str,
    judge_model: Optional[str] = None,
    judge_provider: Optional[str] = None,
) -> Dict[str, Any]:
    """Grade a generated answer against the gold answer using an LLM judge.

    Replaces token-overlap metrics (exact_match/f1) as the primary quality
    signal: those compare the free-text LLM answer to the gold string
    character-for-character, which is ~always near-zero for a generative RAG
    system that never reproduces the gold answer verbatim. The judge
    tolerates paraphrasing and grades factual correctness instead.

    Uses a fixed judge model/provider across all samples and all swept
    configs in a run (rather than reusing config.llm_model), so the judge
    itself isn't a variable when comparing configs against each other.
    """
    judge = create_llm_service(model=judge_model, provider=judge_provider)
    user_prompt = JUDGE_USER_TEMPLATE.format(
        question=question,
        gold_answer=gold_answer,
        predicted_answer=predicted_answer or "(no answer)",
    )
    try:
        response = await judge.generate(
            messages=[
                Message(role="system", content=JUDGE_SYSTEM_PROMPT),
                Message(role="user", content=user_prompt),
            ],
            temperature=0.0,
        )
    except Exception as exc:
        return {"verdict": "error", "score": None, "reasoning": str(exc)}

    verdict, reasoning = _parse_judge_response(response.content)
    return {
        "verdict": verdict,
        "score": _JUDGE_SCORES.get(verdict),
        "reasoning": reasoning,
    }


@dataclass
class GoldEvalConfig:
    top_k: int = 5
    retrieval_mode: str = "dense"
    lexical_top_k: Optional[int] = None
    dense_weight: float = 0.6
    lexical_weight: float = 0.4
    bm25_match_mode: Optional[str] = None
    bm25_min_should_match: Optional[int] = None
    bm25_use_phrase: Optional[bool] = None
    bm25_analyzer: Optional[str] = None
    max_context_chars: Optional[int] = None
    score_threshold: Optional[float] = None
    llm_model: Optional[str] = None
    llm_provider: Optional[str] = None
    temperature: float = 0.0
    use_mmr: bool = False
    mmr_diversity: float = 0.5
    sample_limit: Optional[int] = None
    sample_type: str = "gold"
    # With a sample_limit: answerable samples only, taken evenly across documents.
    spread_samples: bool = False
    # Generation-side knobs. The original preset sweep only varied retrieval
    # params; for a KB where retrieval is already near-ceiling, the config
    # differences that matter are on this side instead.
    use_self_check: bool = False
    rerank_enabled: bool = False
    rerank_provider: Optional[str] = None
    rerank_model: Optional[str] = None
    rerank_candidate_pool: Optional[int] = None
    rerank_top_n: Optional[int] = None
    rerank_min_score: Optional[float] = None
    # Fixed judge model/provider, independent of llm_model/llm_provider above
    # (which is the model under test) - keeps the judge itself constant
    # across every config in a sweep.
    judge_model: Optional[str] = None
    judge_provider: Optional[str] = None
    use_llm_judge: bool = True


async def replace_gold_samples(db: AsyncSession, kb_id, samples: List[QASample]) -> int:
    await db.execute(
        delete(QASample).where(
            QASample.knowledge_base_id == kb_id,
            QASample.sample_type == "gold",
        )
    )
    db.add_all(samples)
    await db.flush()
    return len(samples)


def spread_across_documents(samples: List[QASample], limit: int) -> List[QASample]:
    """One answerable sample per document in turn, so a limit does not mean "the first ones"."""
    by_document: Dict[Any, List[QASample]] = {}
    for sample in samples:
        if not is_no_answer_expected(sample.answer):
            by_document.setdefault(sample.document_id, []).append(sample)
    rounds = zip_longest(*by_document.values())
    return [sample for group in rounds for sample in group if sample is not None][:limit]


async def _load_gold_samples(
    db: AsyncSession,
    kb_id,
    sample_limit: Optional[int],
    sample_type: str = "gold",
    spread: bool = False,
) -> List[QASample]:
    query = (
        select(QASample)
        .where(
            QASample.knowledge_base_id == kb_id,
            QASample.sample_type == sample_type,
        )
        .order_by(QASample.created_at.asc())
    )
    if sample_limit and spread:
        rows = (await db.execute(query)).scalars().all()
        return spread_across_documents(list(rows), sample_limit)
    if sample_limit:
        query = query.limit(sample_limit)
    result = await db.execute(query)
    return list(result.scalars().all())


async def run_gold_evaluation_on_run(
    db: AsyncSession,
    kb: KnowledgeBaseModel,
    run: QAEvalRun,
    config: GoldEvalConfig,
) -> QAEvalRun:
    samples = await _load_gold_samples(
        db, kb.id, config.sample_limit, config.sample_type, config.spread_samples
    )
    if not samples:
        raise ValueError("No gold QA samples found for this knowledge base.")

    run.sample_count = len(samples)
    run.processed_count = 0
    await db.flush()

    rag = RAGService()

    exact_scores: List[float] = []
    f1_scores: List[float] = []
    concise_scores: List[float] = []
    recall_scores: List[float] = []
    no_answer_scores: List[float] = []
    judge_scores: List[float] = []
    judge_errors = 0
    # question_type -> list of judge scores, for the per-type breakdown
    judge_scores_by_type: Dict[str, List[float]] = {}
    answerable_count = 0
    no_answer_count = 0
    errors = 0

    for idx, sample in enumerate(samples, 1):
        try:
            logger.info(
                "Gold eval run %s: processing sample %s/%s (id=%s)",
                run.id,
                idx,
                len(samples),
                sample.id,
            )
            response = await asyncio.wait_for(
                rag.query(
                    question=sample.question,
                    collection_name=kb.collection_name,
                    embedding_model=kb.embedding_model,
                    top_k=config.top_k,
                    retrieval_mode=config.retrieval_mode,
                    lexical_top_k=config.lexical_top_k,
                    dense_weight=config.dense_weight,
                    lexical_weight=config.lexical_weight,
                    bm25_match_mode=config.bm25_match_mode,
                    bm25_min_should_match=config.bm25_min_should_match,
                    bm25_use_phrase=config.bm25_use_phrase,
                    bm25_analyzer=config.bm25_analyzer,
                    max_context_chars=config.max_context_chars,
                    score_threshold=config.score_threshold,
                    llm_model=config.llm_model,
                    llm_provider=config.llm_provider,
                    temperature=config.temperature,
                    use_mmr=config.use_mmr,
                    mmr_diversity=config.mmr_diversity,
                    use_self_check=config.use_self_check,
                    rerank_enabled=config.rerank_enabled,
                    rerank_provider=config.rerank_provider,
                    rerank_model=config.rerank_model,
                    rerank_candidate_pool=config.rerank_candidate_pool,
                    rerank_top_n=config.rerank_top_n,
                    rerank_min_score=config.rerank_min_score,
                    db=db,
                    kb_id=kb.id,
                ),
                timeout=EVAL_QUERY_TIMEOUT_S,
            )
            answer_text = response.answer
            sources = [
                {
                    "text": chunk.text,
                    "score": chunk.score,
                    "document_id": chunk.document_id,
                    "filename": chunk.filename,
                    "chunk_index": chunk.chunk_index,
                    "metadata": chunk.metadata,
                }
                for chunk in response.sources
            ]

            if is_no_answer_expected(sample.answer):
                no_answer_count += 1
                no_answer = None
                if config.use_llm_judge and answer_text:
                    no_answer = await score_abstention_with_llm_judge(
                        sample.question, answer_text, config.judge_model, config.judge_provider
                    )
                if no_answer is None:
                    no_answer = compute_no_answer_match(answer_text or "")
                no_answer_scores.append(no_answer)
                metrics = {"no_answer_match": no_answer}
            else:
                answerable_count += 1
                exact = compute_exact_match(answer_text, sample.answer)
                f1 = compute_f1(answer_text, sample.answer)
                concise = compute_concise_f1(answer_text, sample.answer)
                document_id_str = str(sample.document_id) if sample.document_id else None
                recall_by_span = compute_recall_from_source_span(
                    sources, document_id_str, sample.source_span
                )
                recall_by_index = compute_recall_from_sources(
                    sources, document_id_str, sample.chunk_index
                )
                # Prefer the span-based check - it survives re-chunking, the
                # index-based one silently goes stale when chunk_size/strategy
                # changes after the sample was labeled.
                recall = recall_by_span if recall_by_span is not None else recall_by_index

                exact_scores.append(exact)
                f1_scores.append(f1)
                concise_scores.append(concise)
                if recall is not None:
                    recall_scores.append(recall)

                metrics = {
                    "exact_match": exact,
                    "f1": f1,
                    "concise_f1": concise,
                    "recall": recall,
                    "recall_by_source_span": recall_by_span,
                    "recall_by_chunk_index": recall_by_index,
                }

                if config.use_llm_judge:
                    judge_result = await score_with_llm_judge(
                        question=sample.question,
                        gold_answer=sample.answer,
                        predicted_answer=answer_text or "",
                        judge_model=config.judge_model,
                        judge_provider=config.judge_provider,
                    )
                    metrics["llm_judge"] = judge_result
                    if judge_result.get("score") is not None:
                        judge_scores.append(judge_result["score"])
                        if sample.question_type:
                            judge_scores_by_type.setdefault(sample.question_type, []).append(
                                judge_result["score"]
                            )
                    else:
                        judge_errors += 1
        except asyncio.TimeoutError:
            errors += 1
            answer_text = None
            sources = []
            metrics = {"error": f"timeout after {EVAL_QUERY_TIMEOUT_S}s"}
            logger.warning(
                "Gold eval run %s: sample %s/%s timed out after %ss (id=%s)",
                run.id,
                idx,
                len(samples),
                EVAL_QUERY_TIMEOUT_S,
                sample.id,
            )
        except Exception as exc:
            errors += 1
            answer_text = None
            sources = []
            metrics = {"error": str(exc)}

        db.add(
            QAEvalResult(
                run_id=run.id,
                sample_id=sample.id,
                answer=answer_text,
                sources_json=json.dumps(sources) if sources else None,
                metrics_json=json.dumps(metrics),
            )
        )
        run.processed_count = idx
        if idx % 5 == 0:
            await db.flush()
            await db.commit()

    metrics_summary = {
        "answerable_count": answerable_count,
        "no_answer_count": no_answer_count,
        # Legacy token-overlap metrics - kept for transparency/backward
        # compatibility but NOT the headline number. They compare free-text
        # LLM output to a gold string character-for-character, which a
        # generative RAG system almost never matches exactly - exact_match
        # in particular is near-zero regardless of config quality and
        # should not be used to pick a winner.
        "exact_match_avg": sum(exact_scores) / len(exact_scores) if exact_scores else 0.0,
        "f1_avg": sum(f1_scores) / len(f1_scores) if f1_scores else 0.0,
        "concise_f1_avg": sum(concise_scores) / len(concise_scores) if concise_scores else 0.0,
        "recall_avg": sum(recall_scores) / len(recall_scores) if recall_scores else None,
        "no_answer_accuracy": (
            sum(no_answer_scores) / len(no_answer_scores) if no_answer_scores else None
        ),
        # Headline quality metric: LLM-judge correctness (1.0=correct,
        # 0.5=partial, 0.0=incorrect), tolerant of paraphrasing.
        "llm_judge_avg": sum(judge_scores) / len(judge_scores) if judge_scores else None,
        "llm_judge_count": len(judge_scores),
        "llm_judge_errors": judge_errors,
        "llm_judge_by_question_type": {
            qtype: sum(scores) / len(scores) for qtype, scores in judge_scores_by_type.items()
        },
        "errors": errors,
    }

    run.status = "completed"
    run.completed_at = utcnow()
    run.metrics_json = json.dumps(metrics_summary)

    await db.flush()
    await db.commit()
    return run


async def create_gold_run(
    db: AsyncSession,
    kb: KnowledgeBaseModel,
    config: GoldEvalConfig,
) -> QAEvalRun:
    count_query = select(QASample.id).where(
        QASample.knowledge_base_id == kb.id,
        QASample.sample_type == config.sample_type,
    )
    result = await db.execute(count_query)
    total = len(result.scalars().all())
    if total == 0:
        raise ValueError("No gold QA samples found for this knowledge base.")
    sample_count = min(total, config.sample_limit) if config.sample_limit else total

    run = QAEvalRun(
        knowledge_base_id=kb.id,
        mode=config.sample_type,
        status="running",
        config_json=json.dumps(asdict(config)),
        sample_count=sample_count,
        processed_count=0,
        started_at=utcnow(),
    )
    db.add(run)
    await db.flush()
    return run
