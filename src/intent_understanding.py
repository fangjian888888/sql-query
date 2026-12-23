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

from src.sql_generation import call_omlx, parse_llm_json


def detect_followup(question: str) -> bool:
    """A3：追问检测（显式 + 隐式）。

    显式追问："那...呢？"/"...怎么样？"/"为什么..."/"...如何？"
    隐式追问："华北区呢？"（无"那"字）/"换成上月呢？"（无问号）

    泛化性：正则模式覆盖常见追问形态，而非枚举具体问句。
    """
    q = question.strip()
    # 显式追问模式
    explicit_patterns = (
        r"^那.+呢[？?]?$",           # "那华北区的呢？"
        r"^.+怎么样[？?]?$",          # "各门店的怎么样？"
        r"^.+如何[？?]?$",            # "各门店的如何？"
        r"^为什么.+",                 # "为什么销售额下降"
        r"^(?:它|这个|那个|上述|该|此).+",  # "它的销售额是多少？"
    )
    for pattern in explicit_patterns:
        if re.match(pattern, q):
            return True
    # 隐式追问模式：区域/门店/品类词 + "呢"（无"那"字）
    implicit_patterns = (
        r"^(?:华北|华东|华南|华中|西北|西南|东北)区?.+呢[？?]?$",  # "华北区呢？"
        r"^.+(?:店|门店|专卖店|体验店)呢[？?]?$",                  # "深圳南山店呢？"（店后缀直接接呢）
        r"^换成.+呢[？?]?$",                                     # "换成上月呢？"
    )
    for pattern in implicit_patterns:
        if re.match(pattern, q):
            return True
    return False


def classify_followup_intent(question: str) -> str:
    """A3：追问意图分类（对比/趋势/归因/明细）。

    分类规则：关键词匹配，**优先级：归因 > 对比 > 趋势 > 明细 > 查询**。
    泛化性：关键词覆盖常见意图词；优先级避免"为什么销售额下降"被"降"误判为趋势。
    """
    q = question.lower()
    # 归因意图（最高优先级："为什么/原因"明确指向归因）
    if any(kw in q for kw in ("为什么", "原因", "归因", "导致", "因为")):
        return "attribution"
    # 对比意图（"比"字需排除"比如/例如"等误判）
    if any(kw in q for kw in ("对比", "比较", "vs", "差异", "差距", "环比", "同比")):
        return "compare"
    if re.search(r"比(?!(?:如|方|例|赛|较))", q):  # "比"后不接如/方/例/赛/较
        return "compare"
    # 趋势意图
    if any(kw in q for kw in ("趋势", "走势", "变化", "增长", "下降", "随时间", "按月", "按日", "每月", "每日")):
        return "trend"
    # 明细意图
    if any(kw in q for kw in ("明细", "列表", "所有订单", "详细", "清单")):
        return "detail"
    # 默认查询
    return "query"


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
        data = parse_llm_json(response)
        return {
            "intent_type": data.get("intent_type", "query"),
            "answerable": bool(data.get("answerable", True)),
            "reason": data.get("reason", ""),
            "suggestion": data.get("suggestion"),
        }
    except Exception:  # noqa: BLE001
        # Step 2.5 审计修复（R3=B）：意图层改 fail-open + 降级标记。
        # 旧版 fail-closed（answerable=False）→ oMLX 一挂全站瘧痪；
        # 安全职责已交给 sqlglot AST（sql_policy.py），意图层是可用性增强而非安全闸门。
        return {
            "intent_type": "query",
            "answerable": True,
            "reason": "意图判定降级（LLM 不可用），安全由 SQL 策略层兖底",
            "suggestion": None,
            "intent_degraded": True,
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
