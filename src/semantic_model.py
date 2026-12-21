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
    model.setdefault("effective_from", "")
    model.setdefault("effective_to", None)
    model.setdefault("synonyms", {})
    model.setdefault("default_filters", [])
    model.setdefault("access_tags", {})
    for key in ("metrics", "dimensions", "relationships"):
        if not isinstance(model.get(key, []), list):
            raise ValueError(f"semantic model '{key}' must be a list")
    model["metrics"] = model.get("metrics", [])
    model["dimensions"] = model.get("dimensions", [])
    model["relationships"] = model.get("relationships", [])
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


def match_verified_queries(question: str, model_version: str | None = None) -> list[dict[str, Any]]:
    """返回词项重合度排序的已验证查询；仅 approved 条目可作为可复用查询。"""
    tokens = {token.casefold() for token in question.split() if token.strip()}
    ranked = []
    for entry in load_verified_queries():
        if entry.get("status") not in {"approved", "draft"}:
            continue
        if model_version and entry.get("model_version") != model_version:
            continue
        text = " ".join([entry.get("question", ""), *entry.get("tags", [])]).casefold()
        score = sum(1 for token in tokens if token in text)
        if score:
            ranked.append((score, entry))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [entry for _, entry in ranked]
