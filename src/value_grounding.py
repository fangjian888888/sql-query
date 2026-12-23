"""值 grounding（Step 3.1）：对低基数列采样 distinct 值，注入 prompt 辅助 LLM 理解列语义。

业界实践（Genie entity matching / ThoughtSpot indexing）：
- 用户问「华东区的销售额」，LLM 需要知道 region 列的实际值是「华东」还是「East China」
- 低基数列（distinct < 100）采样成本低、价值高
- PII/高基数列排除（避免隐私泄露 + 采样无意义）

实现策略：
1. 识别低基数列：COUNT(DISTINCT col) < 100
2. 采样 distinct 值：SELECT DISTINCT col LIMIT 20（取前 20 个代表值）
3. 缓存结果：避免重复查询（TTL 1 小时）
4. PII 排除：email/phone/name/address 等敏感列不采样
"""
from __future__ import annotations

import time
from typing import Any

from src.db import get_connection

# PII/高基数列排除规则（列名关键词匹配）
_PII_KEYWORDS = {
    "email", "phone", "mobile", "tel", "address", "name", "user",
    "password", "token", "secret", "key", "id_card", "ssn",
    "created_at", "updated_at", "timestamp", "date",  # 时间列通常高基数
}

# 采样配置
_MAX_DISTINCT_THRESHOLD = 100  # distinct < 100 才采样
_SAMPLE_LIMIT = 20  # 每列最多采样 20 个值
_CACHE_TTL_SECONDS = 3600  # 缓存 1 小时

# 内存缓存：{table_name: {"columns": {...}, "timestamp": float}}
_value_cache: dict[str, dict[str, Any]] = {}


def _is_pii_column(column_name: str) -> bool:
    """判断列名是否匹配 PII/高基数关键词。"""
    col_lower = column_name.lower()
    return any(keyword in col_lower for keyword in _PII_KEYWORDS)


def _get_cached(table_name: str) -> dict[str, Any] | None:
    """获取缓存（检查 TTL）。"""
    cached = _value_cache.get(table_name)
    if not cached:
        return None
    if time.time() - cached["timestamp"] > _CACHE_TTL_SECONDS:
        del _value_cache[table_name]
        return None
    return cached


def _set_cache(table_name: str, columns: dict[str, list[Any]]) -> None:
    """写入缓存。"""
    _value_cache[table_name] = {
        "columns": columns,
        "timestamp": time.time(),
    }


def sample_column_values(
    config: dict,
    table_name: str,
    column_name: str,
) -> list[Any]:
    """采样单列的 distinct 值（低基数列）。

    Args:
        config: 配置 dict（含 database 段）
        table_name: 表名
        column_name: 列名

    Returns:
        distinct 值列表（最多 _SAMPLE_LIMIT 个），高基数列返回空列表
    """
    if _is_pii_column(column_name):
        return []

    conn = get_connection(config)
    try:
        with conn.cursor() as cursor:
            # 先检查基数
            count_sql = f"SELECT COUNT(DISTINCT `{column_name}`) as cnt FROM `{table_name}`"
            cursor.execute(count_sql)
            row = cursor.fetchone()
            distinct_count = row["cnt"] if isinstance(row, dict) else row[0]

            if distinct_count >= _MAX_DISTINCT_THRESHOLD or distinct_count == 0:
                return []

            # 采样 distinct 值
            sample_sql = f"SELECT DISTINCT `{column_name}` as val FROM `{table_name}` WHERE `{column_name}` IS NOT NULL LIMIT {_SAMPLE_LIMIT}"
            cursor.execute(sample_sql)
            values = [r["val"] if isinstance(r, dict) else r[0] for r in cursor.fetchall()]
            return values
    finally:
        conn.close()


def sample_table_columns(
    config: dict,
    table_name: str,
    column_names: list[str],
) -> dict[str, list[Any]]:
    """采样表的多列 distinct 值（带缓存）。

    Args:
        config: 配置 dict
        table_name: 表名
        column_names: 要采样的列名列表

    Returns:
        {column_name: [value1, value2, ...]} 字典
    """
    # 检查缓存
    cached = _get_cached(table_name)
    if cached:
        # 只返回请求的列
        return {col: cached["columns"].get(col, []) for col in column_names if col in cached["columns"]}

    # 采样所有列
    columns: dict[str, list[Any]] = {}
    for col in column_names:
        if _is_pii_column(col):
            continue
        try:
            values = sample_column_values(config, table_name, col)
            if values:
                columns[col] = values
        except Exception:
            # 采样失败不阻断（可能是列不存在或权限问题）
            continue

    # 写入缓存
    _set_cache(table_name, columns)
    return columns


def get_value_hints_for_prompt(
    config: dict,
    table_name: str,
    column_names: list[str],
) -> str:
    """生成 prompt 注入用的值提示文本。

    Args:
        config: 配置 dict
        table_name: 表名
        column_names: 要提示的列名列表

    Returns:
        格式化的值提示文本（如「region 列的代表值：['华东', '华北', ...]」），
        无采样结果时返回空字符串
    """
    columns = sample_table_columns(config, table_name, column_names)
    if not columns:
        return ""

    hints = []
    for col, values in columns.items():
        # 限制显示数量（避免 prompt 膨胀）
        display_values = values[:10]
        hints.append(f"{col} 列的代表值：{display_values}")

    return "\n".join(hints)


def clear_cache() -> None:
    """清空缓存（测试/管理用）。"""
    _value_cache.clear()