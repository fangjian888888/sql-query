"""web 层共享符号（web_main / web_admin 共用）。

从 web_main 拆出（改进 #5）：admin 管理面端点（约 45 个）移至 web_admin.py，
两侧共用此模块的依赖，避免循环 import。
"""
from __future__ import annotations

import contextvars
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException

from src.audit_store import AuditStore
from src.config import load_config
from src.datasource_registry import DatasourceRegistry

logger = logging.getLogger("sql-query")

import re as _re

_DATASOURCE_NAME_RE = _re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def valid_datasource_name(name: str) -> bool:
    """数据源名白名单校验：拦截 `../../` 路径穿越拼进语义 YAML 文件名。"""
    return bool(_DATASOURCE_NAME_RE.match(name or ""))

_request_id = contextvars.ContextVar("request_id", default="")

_audit_store = AuditStore()

_datasource_registry = DatasourceRegistry()

_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


# ---- 数据源配置（config.yaml + registry 合并视图）----

def _configured_sources():
    from src.config import get_datasource
    config = load_config()
    db = config["database"]
    return {"default": db, **{name: get_datasource(config, name)
                              for name in db.get("datasources", {}) if name != "default"}}


def _require_registry(name):
    if name in _configured_sources():
        raise HTTPException(403, "此数据源由 config.yaml 管理，页面只读")


def _datasource_config(name: str) -> dict:
    configured = _configured_sources()
    if name in configured:
        return {**configured[name], "enabled": True}
    try:
        stored = _datasource_registry.get(name)
    except RuntimeError as exc:
        raise HTTPException(503, "无法读取数据源凭据，请检查部署密钥") from exc
    if not stored:
        raise HTTPException(404, "数据源不存在")
    return stored


# ---- Canvas 仪表盘 / 会话历史持久化 ----

_CANVAS_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "canvas.sqlite3"


def _canvas_conn():
    """Canvas/会话 SQLite 连接（WAL 模式，与 approvals.sqlite3 同策略）。"""
    conn = sqlite3.connect(_CANVAS_DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS dashboards (
            name TEXT PRIMARY KEY,
            config TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    # C2：对话历史表（conversation_id/role/content/timestamp）
    conn.execute("""
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
            content TEXT NOT NULL,
            timestamp TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_conversations_cid ON conversations(conversation_id)")
    # B1 缺口 3：步骤栈持久化表（conversation_id → stack JSON）
    conn.execute("""
        CREATE TABLE IF NOT EXISTS step_stack (
            conversation_id TEXT PRIMARY KEY,
            stack TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    # Step 3.5：会话上下文持久化表（conversation_id → context JSON）
    conn.execute("""
        CREATE TABLE IF NOT EXISTS conversation_context (
            conversation_id TEXT PRIMARY KEY,
            context TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    return conn


def _save_conversation_message(conversation_id: str, role: str, content: str) -> None:
    """保存一条对话消息（user/assistant/system）。"""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat()
    with closing(_canvas_conn()) as conn:
        conn.execute(
            "INSERT INTO conversations (conversation_id, role, content, timestamp) VALUES (?, ?, ?, ?)",
            (conversation_id, role, content, now),
        )
        conn.commit()
