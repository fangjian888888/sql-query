"""A2：指代消解（代词 + 省略句 + 比较级）。

泛化性设计：
- **规则引擎而非 LLM**：确定性规则（正则+关键词），可测试、可调试、零延迟。
- **降级而非崩溃**：消解失败返回原问题（不阻断主流程）。
- **上下文感知**：消解依赖 A1 的 N 轮历史（实体/摘要），历史为空时降级。
"""
from __future__ import annotations

import re
from typing import Any

# 代词映射（指代上轮实体）
_PRONOUNS = ("它", "这个", "那个", "上述", "该", "此")

# 省略句模式（"各门店的呢？" → 补全谓语/宾语）
_ELLIPSIS_PATTERNS = (
    r"^(.+?)(?:的)?呢[？?]?$",           # "各门店的呢？" → 补全"的销售额是多少"
    r"^(.+?)(?:的)?怎么样[？?]?$",        # "各门店的怎么样？" → 补全"的销售额是多少"
    r"^(.+?)(?:的)?如何[？?]?$",          # "各门店的如何？" → 补全"的销售额是多少"
)

# 比较级模式（"比上月增长多少？" → 推断比较对象=上轮结果）
_COMPARISON_PATTERNS = (
    r"比(.+?)(?:增长|下降|变化|提升|降低)(?:多少|怎么样)?[？?]?$",  # "比上月增长多少？"
    r"(?:环比|同比)(?:增长|下降|变化)?(?:多少|怎么样)?[？?]?$",     # "环比增长多少？"
)

# 默认补全谓语（省略句缺省时）
_DEFAULT_PREDICATE = "的销售额是多少"


def resolve_pronouns(question: str, history: list[dict]) -> str:
    """代词消解：它/这个/那个/上述/该/此 → 上轮实体。

    规则：问题含代词时，用上轮实体替换代词位置。
    泛化性：优先用业务实体（非表名），表名（orders/products）作为兜底。
    降级：无上轮实体时返回原问题。
    """
    if not history:
        return question
    last_turn = history[-1]
    entities = last_turn.get("entities", [])
    if not entities:
        return question

    # 优先业务实体（非表名：不含下划线且非纯英文）
    business_entities = [e for e in entities if not re.match(r"^[a-z_]+$", e)]
    target = business_entities[-1] if business_entities else entities[-1]

    resolved = question
    for pronoun in _PRONOUNS:
        if pronoun in resolved:
            resolved = resolved.replace(pronoun, target, 1)
    return resolved


def complete_ellipsis(question: str, history: list[dict]) -> str:
    """省略句补全："各门店的呢？" → "各门店的销售额是多少？"。

    规则：问题匹配省略句模式时，补全默认谓语。
    降级：无上轮历史时返回原问题（省略句补全依赖上下文）。
    """
    if not history:
        return question
    for pattern in _ELLIPSIS_PATTERNS:
        m = re.match(pattern, question.strip())
        if m:
            prefix = m.group(1)
            # 补全默认谓语（"各门店" → "各门店的销售额是多少"）
            return f"{prefix}{_DEFAULT_PREDICATE}？"
    return question


def resolve_comparison(question: str, history: list[dict]) -> str:
    """比较级解析："比上月增长多少？" → 推断比较对象=上轮结果。

    规则：问题匹配比较级模式时，注入比较对象提示（上轮摘要）。
    降级：无上轮历史时返回原问题。
    """
    if not history:
        return question
    last_turn = history[-1]
    summary = last_turn.get("summary", "")
    if not summary:
        return question

    for pattern in _COMPARISON_PATTERNS:
        m = re.search(pattern, question.strip())
        if m:
            # 注入比较对象提示（"比上月增长多少？" → "比上月增长多少？（上轮结果：2 行记录）"）
            return f"{question.strip()}（比较对象：上轮结果 {summary}）"
    return question


def resolve_reference(question: str, history: list[dict]) -> tuple[str, list[str]]:
    """指代消解主入口：代词 + 省略句 + 比较级。

    Args:
        question: 用户问题。
        history: A1 的 N 轮历史（list[dict]，含 question/sql/summary/entities）。

    Returns:
        (消解后的问题, 消解动作列表)。消解失败时返回原问题 + 空动作列表。
    """
    actions = []
    resolved = question

    # 1. 代词消解
    before = resolved
    resolved = resolve_pronouns(resolved, history)
    if resolved != before:
        actions.append("pronoun")

    # 2. 省略句补全
    before = resolved
    resolved = complete_ellipsis(resolved, history)
    if resolved != before:
        actions.append("ellipsis")

    # 3. 比较级解析
    before = resolved
    resolved = resolve_comparison(resolved, history)
    if resolved != before:
        actions.append("comparison")

    return resolved, actions
