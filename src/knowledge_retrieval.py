"""知识检索（阶段 3.3）。

职责：
- 口径/术语精确匹配（keywords）
- 样例向量相似度（Chroma few-shot）
- 表关系查 MySQL information_schema（已有，sql_generation 直接读）

检索策略（匹配知识本质）：
- 口径/术语是"规则/定义" → 精确匹配（keywords），不是模糊语义
- 样例是"Q&A 对" → 向量相似度（few-shot）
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
            from src.web_deps import valid_datasource_name
            if not valid_datasource_name(datasource):
                # 非法名（含路径穿越字符）fail-closed：不读任何文件，视为模型缺失
                return {"version": "unavailable", "datasource": datasource, "status": "missing", "metrics": [], "dimensions": [], "relationships": []}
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
    """口径精确匹配（keywords）。

    Step 3.7 审计修复：删除 as_of 版本过滤逻辑（R4=B 确认：双时态字段在、机制不在）。
    as_of 参数保留但忽略（向后兼容调用方）。

    Args:
        question: 用户问题
        as_of: 时间点（已废弃，保留参数签名向后兼容）
    """
    calibers = load_calibers()
    matched = []
    for c in calibers:
        # keyword 精确匹配
        if not any(kw in question for kw in c.get("keywords", [])):
            continue
        matched.append(c)
    # 按 priority 排序（数字小优先）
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

    # Step 1.5：技能复用接线（审计修复：retrieve_skills 零调用→approved 技能永不复用）
    try:
        from src.skill_learning import retrieve_skills
        skills = retrieve_skills(question, top_k=2)
    except Exception:  # noqa: BLE001 — 技能库故障不阻断主流程
        skills = []

    return {
        "calibers": calibers,
        "terms": terms,
        "samples": samples,
        "tables": tables,
        "metrics": metrics,
        "dimensions": dimensions,
        "semantic_version": semantic_version(semantic_model),
        "verified_queries": verified_queries,
        "skills": skills,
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

    # VQR 已验证查询（最高优先级 few-shot，审计修复：旧版检索了但不渲染）
    if knowledge.get("verified_queries"):
        lines = ["## 已验证查询（最高优先级参考，口径已审核）"]
        for vq in knowledge["verified_queries"][:3]:
            lines.append(f"- 问：{vq['question']}\n  SQL：{vq['sql']}")
        parts.append("\n".join(lines))

    # Step 1.5：技能复用（approved 技能作为 few-shot，审计修复：旧版零调用）
    if knowledge.get("skills"):
        lines = ["## 已验证技能（历史成功模式，参考 SQL 写法）"]
        for sk in knowledge["skills"][:2]:
            lines.append(f"- 问：{sk.get('question', '')}\n  SQL：{sk.get('sql', '')}")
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
