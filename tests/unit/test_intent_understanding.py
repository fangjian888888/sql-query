from unittest.mock import patch

from src.intent_understanding import understand_intent


def test_intent_failure_fails_closed():
    # Step 2.5 审计修复（R3=B）：意图层改 fail-open + 降级标记
    with patch("src.intent_understanding.call_omlx", side_effect=RuntimeError("offline")):
        result = understand_intent("query", {})
    assert result["answerable"] is True  # fail-open：放行继续生成 SQL
    assert result["intent_type"] == "query"
    assert result.get("intent_degraded") is True  # 降级标记
