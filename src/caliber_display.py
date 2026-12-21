"""口径展示（阶段 2.3）。

从 SQL 提取口径信息：用了哪些表 + 命中哪些口径规则。
让用户看到"这个数怎么算的"，建立信任。

口径规则单一事实来源：knowledge/calibers.yaml（sql_patterns 字段），
本模块不再维护硬编码副本；新增口径只改 yaml。
表名从 SQL 的 FROM/JOIN 子句解析，不依赖白名单，任意数据源通用。
"""
from __future__ import annotations

import re
from pathlib import Path

_KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"
_CALIBERS_FILE = _KNOWLEDGE_DIR / "calibers.yaml"

# FROM/JOIN 后的表名（排除子查询括号）；FROM (SELECT ...) 不会匹配到标识符
_TABLE_REF = re.compile(r"\b(?:FROM|JOIN)\s+`?([A-Za-z_][\w]*)`?", re.IGNORECASE)
# 假阳性过滤：FROM/JOIN 后跟的是 CTE 名或关键字而非物理表
_SQL_NOISE = {"select", "with", "values", "set", "where", "lateral", "unnest"}


def _load_sql_calibers() -> list[dict]:
    """从 calibers.yaml 加载带 sql_patterns 的口径规则。

    YAML 损坏/缺失时返回空列表（口径展示是增强信息，绝不能炸 /ask 主链路）。
    """
    import yaml

    try:
        if not _CALIBERS_FILE.exists():
            return []
        with open(_CALIBERS_FILE, encoding="utf-8") as f:
            calibers = (yaml.safe_load(f) or {}).get("calibers", []) or []
    except Exception:  # noqa: BLE001（yaml.YAMLError、PermissionError 等）
        return []
    rules = []
    for c in calibers:
        patterns = c.get("sql_patterns")
        if not patterns:
            continue
        rules.append({
            "id": c.get("id"),
            "desc": c.get("display") or c.get("rule", ""),
            "patterns": [re.compile(p, re.IGNORECASE) for p in patterns],
        })
    return rules


def extract_caliber_info(sql: str) -> dict:
    """从 SQL 提取口径信息。

    Returns:
        {"tables": list[str], "calibers": list[str], "sql": str}
    """
    # 表名：从 FROM/JOIN 解析，按出现顺序去重；CTE 名/子查询不算物理表
    tables: list[str] = []
    for m in _TABLE_REF.finditer(sql):
        name = m.group(1).lower()
        if name not in _SQL_NOISE and name not in tables:
            tables.append(name)

    # 口径命中：任一 sql_pattern 命中即视为该口径参与本次查询
    calibers = [
        rule["desc"]
        for rule in _load_sql_calibers()
        if any(p.search(sql) for p in rule["patterns"])
    ]
    return {"tables": tables, "calibers": calibers, "sql": sql}
