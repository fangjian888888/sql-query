"""意图理解层（显式语义判定）。

对标 nadeem4/nl2sql control-plane："The question is checked for answerability and routed"
—— 意图分类 + 可回答性判定 + 换说法建议。

职责：
- 意图分类：query/compare/trend/attribution/forecast/detail/out_of_scope
- 可回答性判定：问题能否用现有数据回答（历史电商销售数据）
- 换说法建议：answerable=false 时友好提示用户
"""
from __future__ import annotations

import json
import re

from src.sql_generation import call_omlx


def understand_intent(question: str, config: dict) -> dict:
    """意图理解层（显式语义判定）。

    Args:
        question: 用户问题
        config: 配置

    Returns:
        {
            "intent_type": "query|compare|trend|attribution|forecast|detail|out_of_scope",
            "answerable": bool,           # 可回答性判定
            "reason": str,                # 判定理由
            "suggestion": str | None,     # 换说法建议（answerable=false 时）
        }
    """
    prompt = f"""分析用户问题，判断意图和可回答性。

## 用户问题
{question}

## 数据库背景
- 这是一个电商销售数据库（customers/products/stores/orders/order_items/refunds/categories/coupons/reviews/inventory/suppliers/employees/payments/logistics）
- 数据范围：2024-2026 年的订单数据（历史数据）
- 支持的查询维度：销售额/订单数/门店/商品/品类/大区/客户/退款/城市/性别/评价数/平均评分/库存量/支付方式/物流公司/员工职位
- 支持的时间粒度：历史数据（月/日/周聚合）
- 不支持：未来数据预测、外部数据（天气/股票/新闻）、非电商销售问题

## 判断要求
1. **意图分类**（intent_type）：
   - query：简单查询（如"总销售额是多少"、"各门店的销售额"）
   - compare：对比（如"对比华北和华东的销售额"）
   - trend：趋势（如"每个月的销售额趋势"）
   - attribution：归因（如"为什么销售额下降"、"销售额下降的原因"）
   - forecast：预测（如"明年销售额是多少"、"预测下个月销售"）
   - detail：明细（如"订单明细"、"列出所有订单"）
   - out_of_scope：超范围（如"今天天气"、"股价多少"、与电商销售无关）

2. **可回答性判定**（answerable）：
   - true：能用现有数据回答（历史电商销售数据内的查询/对比/趋势/明细）
   - false：不能回答（未来数据预测、超范围问题、数据缺失）
   - 注意：归因分析（attribution）通常 answerable=true（可基于历史数据做相关性分析），但要在 reason 说明局限

3. **换说法建议**（suggestion）：
   - answerable=true 时：null
   - answerable=false 时：给一个友好的换说法建议（如"明年销售额" → "建议问历史数据，如'2025年各月销售额'"）

## 返回 JSON 格式（不要 markdown 代码块，不要多余文字）
{{
  "intent_type": "query",
  "answerable": true,
  "reason": "判断理由",
  "suggestion": null
}}"""
    try:
        response = call_omlx(prompt, config)
        response = response.strip()
        if response.startswith("```"):
            response = re.sub(r"^```(?:json)?\s*|\s*```$", "", response, flags=re.DOTALL)
        data = json.loads(response)
        return {
            "intent_type": data.get("intent_type", "query"),
            "answerable": bool(data.get("answerable", True)),
            "reason": data.get("reason", ""),
            "suggestion": data.get("suggestion"),
        }
    except Exception:  # noqa: BLE001
        # 意图判定不可用时 fail closed，避免模型故障导致无约束 SQL 生成。
        return {
            "intent_type": "out_of_scope",
            "answerable": False,
            "reason": "问题可回答性判定暂时不可用",
            "suggestion": "请稍后重试，或改用明确的历史数据指标、时间范围和维度提问。",
        }


if __name__ == "__main__":
    # 独立测试
    from src.config import load_config

    config = load_config()
    print("=== 意图理解层测试 ===\n")

    test_questions = [
        "总销售额是多少",                      # query, answerable=true
        "对比华北和华东的销售额",              # compare, answerable=true
        "明年销售额是多少",                    # forecast, answerable=false
        "今天天气怎么样",                      # out_of_scope, answerable=false
        "为什么销售额下降",                    # attribution, answerable=true（有局限）
    ]
    for q in test_questions:
        result = understand_intent(q, config)
        print(f"问题: {q}")
        print(f"  意图: {result['intent_type']}, 可回答: {result['answerable']}")
        print(f"  理由: {result['reason'][:60]}")
        if result['suggestion']:
            print(f"  建议: {result['suggestion'][:60]}")
        print()
