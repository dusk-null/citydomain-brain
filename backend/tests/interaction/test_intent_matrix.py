"""Phase 3: semantic intent generalization matrix (context-sensitive, deterministic gate)."""

from __future__ import annotations

from tests.interaction.intent_corpus import LABELS, evaluate


def test_intent_corpus_has_all_categories_and_varied_context():
    result = evaluate()
    assert result["total"] >= 60
    expected_labels = set(LABELS)
    observed_labels = {label for label, row in result["matrix"].items() if sum(row.values())}
    assert observed_labels == expected_labels
    for label in LABELS:
        assert sum(result["matrix"][label].values()) >= 3, label
    assert result["accuracy"] >= 0.97, result["errors"]
    assert result["highRiskErrors"] == [], result["highRiskErrors"]


def test_short_confirmation_cancel_and_parameter_edits_never_cross_risk_categories():
    result = evaluate()
    matrix = result["matrix"]
    # High-risk confusion cells must remain zero in the deterministic gate.
    assert matrix["参数修改"]["任务确认"] == 0
    assert matrix["任务取消"]["任务确认"] == 0
    assert matrix["无关新请求"]["任务确认"] == 0
    assert matrix["地点补充"]["参数修改"] == 0
    assert matrix["任务确认"]["参数修改"] == 0
    assert matrix["分析请求"]["任务确认"] == 0
    assert matrix["地点修改"]["GPS定位"] == 0
