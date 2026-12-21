"""MCP server（P1-4）：把 sql-query 暴露为 MCP server，供 Claude/Cursor 调用。

2026 趋势：nlqueries/ThoughtSpot 都提供 MCP server，让 AI 助手直接调用问数能力。

工具：
- ask：提问 → SQL → 结果（核心问数能力）
- list_datasources：列出数据源
- list_datasets：列出数据集目录（owner/描述/新鲜度）

运行：
    python3 -m src.mcp_server          # stdio 模式（Claude/Cursor 连接）
    python3 -m src.mcp_server --http   # HTTP 模式（默认端口 8001）
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone

from fastmcp import FastMCP

from src.audit_store import AuditStore
from src.config import list_datasources as _list_datasources
from src.config import load_config
from src.execution import execute_with_retry
from src.permissions import apply_column_permission, apply_permission
from src.sql_generation import generate_sql_with_knowledge

mcp = FastMCP("sql-query")

# MCP 无登录会话，所有调用统一以 "mcp" 身份落审计库（operations.sqlite3 records kind=audit），
# 确保与 web 版同等的可溯源能力；审计失败不阻断主流程（与 web 版 fail-safe 语义一致）。
_audit_store = AuditStore()


def _record_mcp_audit(question: str, sql: str, row_count: int, role: str, datasource: str | None):
    try:
        _audit_store.append("audit", {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "user": "mcp",
            "question": question,
            "sql": sql,
            "row_count": row_count,
            "role": role,
            "datasource": datasource,
        })
    except Exception:  # noqa: BLE001
        pass


@mcp.tool()
def ask(question: str, role: str, datasource: str | None = None, user_context: dict | None = None) -> dict:
    """自然语言提问 → SQL → 执行 → 结果（智能问数核心能力）。

    role 必填且不可默认：MCP 无登录会话，若允许客户端省略 role，等于任何
    调用方静默拿到 admin 全权（绕过行级过滤与列级脱敏）。显式声明才能用。

    Args:
        question: 自然语言问题（如"总销售额是多少"）
        role: 角色（admin/business/management），控制行级过滤 + 列级脱敏
        datasource: 数据源名（None = 默认数据源）

    Returns:
        {"question": ..., "sql": ..., "results": [...], "row_count": ..., "retry_count": ...}
    """
    if role not in {"admin", "business", "management"}:
        raise ValueError("unknown role")
    if role == "business" and not (user_context or {}).get("store_id") and not (user_context or {}).get("region"):
        raise ValueError("business role requires store_id or region")
    config = load_config()
    if datasource:
        from src.config import get_datasource
        config = {**config, "database": get_datasource(config, datasource)}
    sql = generate_sql_with_knowledge(question, config)
    try:
        results, final_sql, retry_count = execute_with_retry(
            sql, config, question,
            sql_transform=lambda candidate: apply_permission(candidate, role=role, user_context=user_context, dialect=config["database"].get("db_type", "mysql")),
        )
    except Exception:
        _record_mcp_audit(question, sql, 0, role, datasource)
        raise
    results = apply_column_permission(results, role=role, sql=final_sql, dialect=config["database"].get("db_type", "mysql"))
    _record_mcp_audit(question, final_sql, len(results), role, datasource)
    return {
        "question": question,
        "sql": final_sql,
        "results": results,
        "row_count": len(results),
        "retry_count": retry_count,
    }


@mcp.tool()
def list_datasources() -> list[str]:
    """列出所有数据源名（config.yaml database.datasources）。"""
    config = load_config()
    return _list_datasources(config)


@mcp.tool()
def list_datasets() -> dict:
    """列出数据集目录（P1-5 企业治理：owner/描述/新鲜度/表清单）。"""
    config = load_config()
    return config.get("datasets", {})


if __name__ == "__main__":
    # --http 模式：HTTP 传输（默认端口 8001）；否则 stdio 模式（Claude/Cursor 连接）
    if "--http" in sys.argv:
        mcp.run(transport="http", port=8001)
    else:
        mcp.run()
