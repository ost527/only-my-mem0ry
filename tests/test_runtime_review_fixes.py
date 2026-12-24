"""Regressions found by the real-MCP runtime review."""
import math
import re
import time

import pytest


class _Scores:
    def __init__(self, value):
        self.value = value

    def predict(self, pairs, **_):
        return self.value(len(pairs)) if callable(self.value) else self.value


def _reranker(value, timeout=0.05):
    from mem0_rerank import Reranker
    reranker = Reranker(model="test", timeout=timeout)
    reranker.state = "ready"
    reranker._model = _Scores(value)
    return reranker


@pytest.mark.parametrize("value", [None, [], [0.1], [[0.1, 0.9], [0.2, 0.8]],
                                    [math.nan, 0.2], [math.inf, 0.2]])
def test_malformed_reranker_scores_fall_back(value):
    reranker = _reranker(value)
    assert reranker.score("q", ["a", "b"]) is None
    assert "invalid scores" in reranker.error


def test_timed_out_reranker_does_not_queue_more_work():
    calls = 0

    def scores(n):
        nonlocal calls
        calls += 1
        if calls == 1:
            time.sleep(0.08)
        return [0.5] * n

    reranker = _reranker(scores, timeout=0.01)
    assert reranker.score("q", ["a", "b"]) is None
    started = time.monotonic()
    assert reranker.score("q", ["a", "b"]) is None
    assert time.monotonic() - started < 0.01 and "still running" in reranker.error
    time.sleep(0.09)
    assert reranker.score("q", ["a", "b"]) == [0.5, 0.5]
    assert reranker.error == ""


def test_user_ids_are_trimmed_at_every_tool_boundary(srv):
    text = "공백 사용자 시험의 보관함 번호는 481번이다"
    saved = srv.add_memory(text, user_id="runtime-space ")
    assert "✅" in saved
    assert "481번" in srv.search_memories("보관함 번호", user_id=" runtime-space")
    recalled = srv.recall_context("보관함 번호", user_id="runtime-space ")
    assert "481번" in recalled.content[0].text


def test_a_missing_pinned_id_is_not_dropped_from_another_collection(srv, monkeypatch):
    meta = srv._load_meta()
    meta["pinned"].append("id-from-the-usual-collection")
    monkeypatch.setitem(srv.config["vector_store"]["config"], "collection_name", "other")
    srv._core_items(meta)
    assert "id-from-the-usual-collection" in meta["pinned"]


def test_lean_feedback_names_no_hidden_review_tool(srv, monkeypatch):
    monkeypatch.setattr(srv, "_TOOLSET", "lean")
    mid = re.search(r"\(id: ([0-9a-f-]{36})\)",
                    srv.add_memory("lean 피드백 시험 기억", user_id="runtime-lean")).group(1)
    out = srv.memory_feedback(mid, "wrong", user_id="runtime-lean")
    assert "full tool set" in out.content[0].text
    assert "review_consolidation" not in out.content[0].text


def test_duplicate_message_says_why_the_gate_was_bypassed(srv, monkeypatch):
    monkeypatch.setattr(srv, "_DUP_GATE", False)
    monkeypatch.setattr(srv, "_DUP_THRESHOLD", -1.0)
    uid = "runtime-gate"
    srv.add_memory("중복 안내 시험 문장", user_id=uid)
    out = srv.add_memory("중복 안내 시험 문장.", user_id=uid)
    assert "near-duplicate gate is disabled" in out and "passed force=True" not in out


def test_boolean_and_index_cache_settings_use_operator_spellings(srv, tmp_path):
    assert not srv._env_enabled("off") and not srv._env_enabled("NO")
    assert srv._env_enabled("on") and srv._env_enabled("1")
    enabled, path = srv._index_cache_setting("on", str(tmp_path))
    assert enabled and path == str(tmp_path / "cache" / "recall-index-v1.json")
    enabled, path = srv._index_cache_setting("custom.json", str(tmp_path))
    assert enabled and path.endswith("custom.json")
    assert srv._index_cache_setting("off", str(tmp_path))[0] is False
