"""Unit tests for QA eval scoring helpers."""

from types import SimpleNamespace

from app.services.kb_tune import CURRENT, pick_winner
from app.services.qa_eval import (
    _parse_judge_response,
    compute_exact_match,
    compute_f1,
    compute_recall_from_source_span,
    compute_recall_from_sources,
    spread_across_documents,
)


class TestRecallFromSourceSpan:
    def test_match_when_span_is_substring_of_chunk_text(self):
        sources = [
            {"document_id": "doc-1", "text": "The sky is blue because of Rayleigh scattering."}
        ]
        assert compute_recall_from_source_span(sources, "doc-1", "Rayleigh scattering") == 1.0

    def test_no_match_when_span_absent(self):
        sources = [{"document_id": "doc-1", "text": "Unrelated content entirely."}]
        assert compute_recall_from_source_span(sources, "doc-1", "Rayleigh scattering") == 0.0

    def test_document_id_mismatch_excludes_chunk(self):
        sources = [{"document_id": "doc-2", "text": "Rayleigh scattering explains the sky."}]
        assert compute_recall_from_source_span(sources, "doc-1", "Rayleigh scattering") == 0.0

    def test_returns_none_when_no_span_labeled(self):
        sources = [{"document_id": "doc-1", "text": "anything"}]
        assert compute_recall_from_source_span(sources, "doc-1", None) is None
        assert compute_recall_from_source_span(sources, "doc-1", "   ") is None

    def test_survives_chunk_reindexing_unlike_index_based_recall(self):
        # The same underlying chunk, now at a different chunk_index after
        # re-chunking - index-based recall goes stale, span-based doesn't.
        sources = [
            {"document_id": "doc-1", "chunk_index": 7, "text": "Paris is the capital of France."}
        ]
        assert compute_recall_from_sources(sources, "doc-1", chunk_index=3) == 0.0
        assert compute_recall_from_source_span(sources, "doc-1", "capital of France") == 1.0


class TestExactMatchAndF1Sanity:
    def test_exact_match_requires_normalized_equality(self):
        assert compute_exact_match("Paris", "paris.") == 1.0
        assert compute_exact_match("Paris, France", "Paris") == 0.0

    def test_f1_partial_overlap(self):
        score = compute_f1("The capital of France is Paris", "Paris")
        assert 0.0 < score < 1.0


class TestParseJudgeResponse:
    def test_parses_clean_json(self):
        verdict, reasoning = _parse_judge_response(
            '{"verdict": "correct", "reasoning": "matches the facts"}'
        )
        assert verdict == "correct"
        assert reasoning == "matches the facts"

    def test_parses_json_embedded_in_extra_text(self):
        verdict, _ = _parse_judge_response(
            'Sure, here is my answer:\n{"verdict": "partial", "reasoning": "missing a detail"}'
        )
        assert verdict == "partial"

    def test_unrecognized_verdict_is_an_error(self):
        verdict, reasoning = _parse_judge_response('{"verdict": "maybe", "reasoning": "unsure"}')
        assert verdict == "error"
        assert "maybe" in reasoning or "unrecognized" in reasoning.lower()

    def test_unparseable_text_is_an_error(self):
        verdict, _ = _parse_judge_response("not json at all")
        assert verdict == "error"


class TestPickWinner:
    def test_keeps_current_settings_when_gain_is_within_noise(self):
        assert pick_winner({CURRENT: (0.60, 0.9), "other": (0.62, 1.0)}) == CURRENT

    def test_switches_on_a_clear_gain(self):
        assert pick_winner({CURRENT: (0.60, 0.9), "other": (0.70, 0.8)}) == "other"


def test_spread_takes_answerable_samples_from_every_document():
    def sample(document, answer="yes"):
        return SimpleNamespace(document_id=document, answer=answer)

    a1, a2, a3, b1, b2 = sample("a"), sample("a"), sample("a"), sample("b"), sample("b")
    unanswerable = sample("c", "__NO_ANSWER__")
    picked = spread_across_documents([a1, a2, a3, unanswerable, b1, b2], 4)
    assert picked == [a1, b1, a2, b2]
