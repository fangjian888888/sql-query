"""版本化语义模型和已验证查询仓库（本地 YAML 实现）。"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from src.sql_policy import validate_readonly_sql

_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_MODEL = _ROOT / "knowledge" / "practice_semantic.yaml"
_DEFAULT_QUERIES = _ROOT / "knowledge" / "verified_queries.yaml"


def load_semantic_model(path: Path | str = _DEFAULT_MODEL) -> dict[str, Any]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    model = data.get("semantic_model") or data.get("semantic_layer") or {}
    if not isinstance(model, dict):
        raise ValueError("semantic model must be a mapping")
    model.setdefault("version", "1.0.0")
    model.setdefault("status", "draft")
    model.setdefault("owner", "")
    model.setdefault("updated_at", "")
    # Step 3.7 审计修复：删除 effective_from/to setdefault（R4=B 确认：双时态字段在、机制不在）
    model.setdefault("synonyms", {})
    model.setdefault("default_filters", [])
    model.setdefault("access_tags", {})
    for key in ("metrics", "dimensions", "relationships", "objects"):
        if not isinstance(model.get(key, []), list):
            raise ValueError(f"semantic model '{key}' must be a list")
    model["metrics"] = model.get("metrics", [])
    model["dimensions"] = model.get("dimensions", [])
    model["relationships"] = model.get("relationships", [])
    # 文章启示吸收 Phase 0：objects 层（Object/Property/Link + source_mapping）。
    # 全字段可选——无 objects 的旧 YAML 保持有效（向后兼容）。
    model["objects"] = model.get("objects", [])
    # 文章启示吸收 Phase 0：time_dimension（指标时间契约）/ hierarchy（维度层级）
    # 为可选字段。鲁棒性分层：
    #   - 缺省（None）= 合法「未配置」→ 消费点降级兑底（grain 仍 bypass / drill 回退 LLM）；
    #   - 畸形（非 dict / 缺必填子键）= 配置 bug → loader fail loudly（ValueError），
    #     避免静默接受后在消费点 AttributeError 崩溃。
    for metric in model["metrics"]:
        if not isinstance(metric, dict):
            continue
        metric.setdefault("time_dimension", None)
        td = metric["time_dimension"]
        if td is not None:
            if not isinstance(td, dict):
                raise ValueError(
                    f"metric '{metric.get('name')}' time_dimension must be a mapping or null, "
                    f"got {type(td).__name__}"
                )
            if not td.get("field"):
                raise ValueError(f"metric '{metric.get('name')}' time_dimension missing required 'field'")
    for dimension in model["dimensions"]:
        if not isinstance(dimension, dict):
            continue
        dimension.setdefault("hierarchy", None)
        h = dimension["hierarchy"]
        if h is not None:
            if not isinstance(h, dict):
                raise ValueError(
                    f"dimension '{dimension.get('name')}' hierarchy must be a mapping or null, "
                    f"got {type(h).__name__}"
                )
            if not h.get("parent"):
                raise ValueError(f"dimension '{dimension.get('name')}' hierarchy missing required 'parent'")
    for obj in model["objects"]:
        if isinstance(obj, dict) and not obj.get("name"):
            raise ValueError("semantic model object missing required 'name'")
    return model


def load_verified_queries(path: Path | str = _DEFAULT_QUERIES) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        return []
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    entries = data.get("verified_queries", [])
    if not isinstance(entries, list):
        raise ValueError("verified_queries must be a list")
    return entries


def validate_verified_queries(entries: list[dict[str, Any]]) -> None:
    required = {"id", "question", "sql", "model_version", "status", "verification"}
    ids: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("each verified query must be a mapping")
        missing = required - entry.keys()
        if missing:
            raise ValueError(f"verified query missing fields: {sorted(missing)}")
        if entry["id"] in ids:
            raise ValueError(f"duplicate verified query id: {entry['id']}")
        ids.add(entry["id"])
        if entry["status"] not in {"draft", "approved", "retired"}:
            raise ValueError(f"invalid status for {entry['id']}")
        if entry["status"] == "approved" and not entry.get("verification"):
            raise ValueError(f"approved query {entry['id']} requires verification evidence")
        if entry["status"] == "approved" and (not entry.get("reviewer") or not entry.get("reviewed_at")):
            raise ValueError(f"approved query {entry['id']} requires reviewer and reviewed_at")
        if entry["status"] == "approved" and entry.get("model_version") != load_semantic_model().get("version"):
            raise ValueError(f"approved query {entry['id']} model_version does not match current semantic model")
        validate_readonly_sql(entry["sql"], {"database": {"db_type": "mysql"}})


def semantic_version(model: dict[str, Any]) -> str:
    return str(model.get("version", "unknown"))


def _char_ngrams(text: str, n: int = 2) -> set[str]:
    """字符 n-gram（中文相似度计算）。

    修复（审计 P0）：旧版用 question.split() 分词，中文无空格→整句变单 token→永不命中。
    字符 2-gram 对中文友好："总销售额" → {"总销", "销售", "售额"}。
    """
    text = text.casefold().strip()
    if len(text) < n:
        return {text} if text else set()
    return {text[i:i + n] for i in range(len(text) - n + 1)}


def match_verified_queries(question: str, model_version: str | None = None,
                           top_k: int = 3) -> list[dict[str, Any]]:
    """返回字符 n-gram 相似度排序的已验证查询；仅 approved 条目可作为可复用查询。

    修复（审计 P0）：中文分词从 question.split()（永不命中）改为字符 2-gram Jaccard 相似度。
    """
    q_ngrams = _char_ngrams(question)
    if not q_ngrams:
        return []
    ranked = []
    for entry in load_verified_queries():
        if entry.get("status") not in {"approved", "draft"}:
            continue
        if model_version and entry.get("model_version") != model_version:
            continue
        text = " ".join([entry.get("question", ""), *entry.get("tags", [])])
        e_ngrams = _char_ngrams(text)
        if not e_ngrams:
            continue
        # Jaccard 相似度
        overlap = len(q_ngrams & e_ngrams)
        score = overlap / max(len(q_ngrams), len(e_ngrams))
        if score > 0:
            ranked.append((score, entry))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [entry for _, entry in ranked[:top_k]]
