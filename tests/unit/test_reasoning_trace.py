"""单元测试：reasoning_trace 可验证推理（P0 测试体系）。

测试推理链记录 / 验证 / 审计。
"""
from src.reasoning_trace import record_trace, verify_trace, audit_trace, list_traces


def test_record_trace_returns_dict():
    """记录推理链：返回 trace dict（含 trace_id）。"""
    trace_steps = [
        {"step": "intent", "result": {"intent_type": "query"}, "evidence": {"question": "test"}},
        {"step": "sql_generation", "result": {"sql": "SELECT 1"}, "evidence": {"model": "test"}},
        {"step": "execution", "result": {"results": [{"x": 1}]}, "evidence": {"db": "test"}},
    ]
    trace = record_trace("test question", trace_steps)
    assert "trace_id" in trace
    assert len(trace["steps"]) == 3


def test_verify_trace_complete_passed():
    """验证推理链：完整链（intent+sql+execution，全有 evidence）通过验证。"""
    trace_steps = [
        {"step": "intent", "result": {}, "evidence": {"question": "test"}},
        {"step": "sql_generation", "result": {"sql": "SELECT 1"}, "evidence": {"model": "test"}},
        {"step": "execution", "result": {"results": []}, "evidence": {"db": "test"}},
    ]
    trace = record_trace("test question verify", trace_steps)
    verification = verify_trace(trace)
    assert verification["verified"] is True
    assert verification["score"] >= 0.8


def test_verify_trace_incomplete_lower_score():
    """验证推理链：不完整链（缺步骤）得分较低。"""
    trace_steps = [
        {"step": "intent", "result": {}, "evidence": {}},  # 无 evidence
        # 缺 sql_generation + execution
    ]
    trace = record_trace("incomplete question", trace_steps)
    verification = verify_trace(trace)
    # 不完整链：score < 1.0（有检查未通过）
    assert verification["score"] < 1.0


def test_audit_trace_returns_report():
    """审计推理链：返回审计报告。"""
    trace_steps = [
        {"step": "intent", "result": {}, "evidence": {"question": "test"}},
    ]
    trace = record_trace("audit question", trace_steps)
    audit = audit_trace(trace)
    assert "trace_id" in audit
    assert "verification" in audit
    assert "step_count" in audit


def test_list_traces_returns_list():
    """列出推理链：返回列表。"""
    traces = list_traces(limit=10)
    assert isinstance(traces, list)
