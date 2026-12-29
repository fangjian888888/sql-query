"""技能复用接入测试（自进化闭环最后一米）。

验证：generate_sql_with_knowledge 的 prompt 注入 approved 技能 few-shot 样例。
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from src import sql_generation


def test_skill_injection_into_prompt():
    """技能检索命中时，prompt 含「已验证技能样例」段。"""
    fake_skills = [{
        "id": "skill-0001",
        "question": "总销售额是多少",
        "sql": "SELECT SUM(pay_amount) FROM orders WHERE status = 2",
        "status": "approved",
    }]

    captured = {}

    def fake_call_omlx(prompt, config, enable_thinking=False):
        captured["prompt"] = prompt
        return "```sql\nSELECT 1\n```"

    with patch.object(sql_generation, "call_omlx", side_effect=fake_call_omlx), \
         patch("src.skill_learning.retrieve_skills", return_value=fake_skills), \
         patch("src.knowledge_retrieval.retrieve_knowledge", return_value={"tables": []}), \
         patch("src.sql_generation.get_table_structure", return_value="orders (order_id, pay_amount)"):
        sql = sql_generation.generate_sql_with_knowledge("总销售额是多少", {})

    assert sql == "SELECT 1"
    assert "已验证技能样例" in captured["prompt"]
    assert "总销售额是多少" in captured["prompt"]
    assert "SUM(pay_amount)" in captured["prompt"]


def test_skill_retrieval_failure_does_not_block():
    """技能检索抛异常时，主流程不阻断，仍生成 SQL。"""
    def fake_call_omlx(prompt, config, enable_thinking=False):
        return "```sql\nSELECT 1\n```"

    with patch.object(sql_generation, "call_omlx", side_effect=fake_call_omlx), \
         patch("src.skill_learning.retrieve_skills", side_effect=RuntimeError("技能库故障")), \
         patch("src.knowledge_retrieval.retrieve_knowledge", return_value={"tables": []}), \
         patch("src.sql_generation.get_table_structure", return_value="orders (order_id, pay_amount)"):
        sql = sql_generation.generate_sql_with_knowledge("总销售额是多少", {})

    assert sql == "SELECT 1"


def test_no_skills_no_injection():
    """技能检索无命中时，prompt 不含技能样例段。"""
    captured = {}

    def fake_call_omlx(prompt, config, enable_thinking=False):
        captured["prompt"] = prompt
        return "```sql\nSELECT 1\n```"

    with patch.object(sql_generation, "call_omlx", side_effect=fake_call_omlx), \
         patch("src.skill_learning.retrieve_skills", return_value=[]), \
         patch("src.knowledge_retrieval.retrieve_knowledge", return_value={"tables": []}), \
         patch("src.sql_generation.get_table_structure", return_value="orders (order_id, pay_amount)"):
        sql = sql_generation.generate_sql_with_knowledge("总销售额是多少", {})

    assert sql == "SELECT 1"
    assert "已验证技能样例" not in captured["prompt"]
