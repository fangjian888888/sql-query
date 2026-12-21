"""知识检索（阶段 3.3）。

职责：
- 口径/术语精确匹配（keywords + effective_from/to 版本过滤）
- 样例向量相似度（Chroma few-shot）
- 表关系查 MySQL information_schema（已有，sql_generation 直接读）

检索策略（匹配知识本质）：
- 口径/术语是"规则/定义" → 精确匹配（keywords），不是模糊语义
- 样例是"Q&A 对" → 向量相似度（few-shot）
- 口径版本化 → effective_from/to 过滤（借鉴双时态思想，YAML 自管）
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import yaml

_KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"


def load_calibers() -> list[dict]:
    """加载口径规则（calibers.yaml）。"""
    with open(_KNOWLEDGE_DIR / "calibers.yaml", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data.get("calibers", []) or []


def load_terms() -> list[dict]:
    """加载业务术语（terms.yaml）。"""
    with open(_KNOWLEDGE_DIR / "terms.yaml", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data.get("terms", []) or []


def load_semantic_layer(datasource: str | None = None, path: str | Path | None = None) -> dict:
    """Load the catalog for a datasource; file selection is data-driven, not question-driven."""
    if path is None:
        if datasource:
            path = _KNOWLEDGE_DIR / f"{datasource}_semantic.yaml"
            # An explicitly named source must never inherit another source's catalog.
            if not path.exists():
                return {"version": "unavailable", "datasource": datasource, "status": "missing", "metrics": [], "dimensions": [], "relationships": []}
        else:
            path = _KNOWLEDGE_DIR / "practice_semantic.yaml"
    path = Path(path)
    if not path.exists():
        return {"version": "unavailable", "status": "missing", "metrics": [], "dimensions": [], "relationships": []}
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data.get("semantic_model", data.get("semantic_layer", {})) or {}


def match_metrics(question: str) -> list[dict]:
    """指标匹配（P2-2 MDL 治理语义层）。

    按 display_name / name 关键词匹配指标。
    """
    sl = load_semantic_layer()
    matched = []
    for m in sl.get("metrics", []):
        # 按 display_name 或 name 匹配
        if m.get("display_name") in question or m.get("name") in question:
            matched.append(m)
    return matched


def match_dimensions(question: str) -> list[dict]:
    """维度匹配（P2-2 MDL 治理语义层）。

    按 display_name 关键词匹配维度。
    """
    sl = load_semantic_layer()
    matched = []
    for d in sl.get("dimensions", []):
        if d.get("display_name") in question:
            matched.append(d)
    return matched


def match_calibers(question: str, as_of: date | str | None = None) -> list[dict]:
    """口径精确匹配（keywords + 版本过滤）。

    Args:
        question: 用户问题
        as_of: 时间点（选该时刻生效的口径版本；None = 当前生效）

    版本过滤逻辑（借鉴双时态，YAML 自管）：
        effective_from <= as_of < effective_to 才命中
        effective_to = null 表示当前生效
    """
    calibers = load_calibers()
    as_of_str = str(as_of) if as_of is not None else None
    matched = []
    for c in calibers:
        # ① keyword 精确匹配
        if not any(kw in question for kw in c.get("keywords", [])):
            continue
        # ② 版本过滤（仅当指定 as_of 时）
        if as_of_str is not None:
            eff_from = c.get("effective_from")
            eff_to = c.get("effective_to")
            if eff_from and as_of_str < str(eff_from):
                continue  # 该时刻口径还没生效
            if eff_to and as_of_str >= str(eff_to):
                continue  # 该时刻口径已失效
        matched.append(c)
    # ③ 按 priority 排序（数字小优先）
    matched.sort(key=lambda x: x.get("priority", 999))
    return matched


def match_terms(question: str) -> list[dict]:
    """术语精确匹配（keywords）。"""
    terms = load_terms()
    matched = []
    for t in terms:
        if any(kw in question for kw in t.get("keywords", [])):
            matched.append(t)
    return matched


def _vector_dir(config: dict) -> Path:
    from src.vector_store import _default_vector_dir
    return Path(_default_vector_dir(config))


def select_tables(question: str, config: dict, top_k: int = 5) -> list[dict]:
    """表选择（F2 三层语义 RAG：表选择层）。

    向量检索最相关的表（只注入选中表的结构）。
    失败时返回空列表（不阻断主流程，sql_generation 用全部表）。
    """
    try:
        from src.vector_store import get_table_vector_store

        store = get_table_vector_store(config, persist_dir=str(_vector_dir(config)))
        return store.search_tables(question, top_k=top_k)
    except Exception:  # noqa: BLE001
        # 向量库不可用时降级（不阻断主流程）
        return []


def retrieve_knowledge(
    question: str, config: dict, as_of: date | str | None = None, top_k: int = 3
) -> dict[str, Any]:
    """检索知识：口径/术语精确匹配 + 样例向量相似度。

    Returns:
        {"calibers": [...], "terms": [...], "samples": [...]}
    """
    if config.get("datasource_name"):
        matches = select_tables(question, config)
        allowed = config.get("allowed_tables")
        tables = [t for t in matches if t["table_name"] in (allowed or [])]
        return {"calibers": [], "terms": [], "samples": [], "tables": tables}
    # ① 口径/术语精确匹配
    calibers = match_calibers(question, as_of)
    terms = match_terms(question)

    # ② 样例向量相似度（Chroma few-shot）
    samples: list[dict] = []
    try:
        from src.vector_store import get_vector_store

        store = get_vector_store(config, persist_dir=str(_vector_dir(config)))
        samples = store.search(question, top_k=top_k)
    except Exception:  # noqa: BLE001
        # 向量库不可用时降级（不阻断主流程）
        samples = []

    # ③ 表选择（F2 三层语义 RAG：表选择层）
    tables = select_tables(question, config, top_k=5)

    # ④ MDL 治理语义层（P2-2：指标/维度匹配）
    metrics = match_metrics(question)
    dimensions = match_dimensions(question)
    from src.semantic_model import load_semantic_model, match_verified_queries, semantic_version
    semantic_model = load_semantic_model()
    verified_queries = match_verified_queries(question, semantic_version(semantic_model))

    return {
        "calibers": calibers,
        "terms": terms,
        "samples": samples,
        "tables": tables,
        "metrics": metrics,
        "dimensions": dimensions,
        "semantic_version": semantic_version(semantic_model),
        "verified_queries": verified_queries,
    }


def format_knowledge_for_prompt(knowledge: dict[str, Any]) -> str:
    """把检索到的知识格式化成 prompt 片段。"""
    parts = []

    if knowledge.get("calibers"):
        lines = ["## 业务口径（必须遵守）"]
        for c in knowledge["calibers"]:
            lines.append(f"- {c['name']}：{c['rule']}")
        parts.append("\n".join(lines))

    if knowledge.get("terms"):
        lines = ["## 业务术语"]
        for t in knowledge["terms"]:
            lines.append(f"- {t['name']}：{t['definition']}")
        parts.append("\n".join(lines))

    if knowledge.get("samples"):
        lines = ["## 相似样例（参考 SQL 写法）"]
        for s in knowledge["samples"]:
            lines.append(f"- 问：{s['question']}\n  SQL：{s['sql']}")
        parts.append("\n".join(lines))

    # P2-2：MDL 治理语义层（指标/维度定义）
    if knowledge.get("metrics"):
        lines = ["## 指标定义（MDL 治理语义层）"]
        for m in knowledge["metrics"]:
            lines.append(f"- {m['display_name']}（{m['name']}）：{m['definition']}（单位: {m.get('unit', '')}）")
        parts.append("\n".join(lines))

    if knowledge.get("dimensions"):
        lines = ["## 维度定义（MDL 治理语义层）"]
        for d in knowledge["dimensions"]:
            lines.append(f"- {d['display_name']}（{d['name']}）：{d['column']}（表: {d.get('table', '')}）")
        parts.append("\n".join(lines))

    return "\n\n".join(parts)


if __name__ == "__main__":
    # 独立测试
    from src.config import load_config

    config = load_config()
    test_question = "总销售额是多少"
    print(f"=== 知识检索测试：'{test_question}' ===\n")
    knowledge = retrieve_knowledge(test_question, config)
    print(f"命中口径: {[c['name'] for c in knowledge['calibers']]}")
    print(f"命中术语: {[t['name'] for t in knowledge['terms']]}")
    print(f"命中样例: {[s['question'] for s in knowledge['samples']]}")
    print(f"\n=== 格式化后的 prompt 片段 ===\n")
    print(format_knowledge_for_prompt(knowledge))
