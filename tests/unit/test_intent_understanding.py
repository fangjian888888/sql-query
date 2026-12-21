from unittest.mock import patch

from src.intent_understanding import understand_intent


def test_intent_failure_fails_closed():
    with patch("src.intent_understanding.call_omlx", side_effect=RuntimeError("offline")):
        result = understand_intent("query", {})
    assert result["answerable"] is False
    assert result["intent_type"] == "out_of_scope"
