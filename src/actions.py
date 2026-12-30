"""行动触发（A5，对标 Looker BI Agents / Sigma）。

Sigma："Write the decision back or route it for approval, in the same place you saw it"
Looker BI Agents："trigger downstream business actions grounded in the semantic layer"
—— 从对话到行动：写回 / 审批 / 通知。

存储：SQLite（data/actions.sqlite3），WAL 模式，支持并发写；
旧版 actions.json 首次访问时自动迁移（迁移后重命名为 .migrated 备份）。

执行语义（fail-safe）：
- notify   → 记录通知，delivery 由 handler 完成（默认 log，可注册自定义 handler）
- approve  → 进入审批队列，等待人工决策
- writeback→ 仅存档生成的写回 SQL，绝不自动写库；需人工放行后另行执行
LLM 链路触发的写操作必须经人工确认，agent 侧不做自动写库。
"""
from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_DB_PATH = _DATA_DIR / "actions.sqlite3"
_LEGACY_JSON = _DATA_DIR / "actions.json"

# 合法状态白名单（防脏数据写入）
VALID_STATUSES = {"pending", "done", "cancelled", "failed"}
# 合法行动类型白名单
VALID_ACTION_TYPES = {"notify", "approve", "writeback"}

# 通知投递 handler 注册表：name -> callable(action_dict) -> bool（是否投递成功）
# 默认仅内置 log handler；接入 webhook/邮件等真实渠道时注册新 handler 即可（可插拔）。
_NOTIFY_HANDLERS: dict[str, Callable[[dict[str, Any]], bool]] = {}


# 公开名：web_main.py startup 用 actions.register_notify_handler 注册回调
# （历史上曾错用私有名导致 AttributeError 被吞、调度器静默不启动）。
def register_notify_handler(name: str, handler: Callable[[dict[str, Any]], bool]) -> None:
    """注册通知投递 handler（可插拔：webhook / 邮件 / IM …）。"""
    _NOTIFY_HANDLERS[name] = handler


# 兼容旧私有名（test_actions.py 在用）
_register_notify_handler = register_notify_handler


def _log_handler(action: dict[str, Any]) -> bool:
    """默认通知 handler：写应用日志（零外部依赖，任何部署环境可用）。"""
    logger.info("ACTION NOTIFY %s -> %s: %s", action.get("id"), action.get("target"), action.get("question"))
    return True


class ActionStore:
    """行动存储（SQLite，WAL，并发安全）。"""

    def __init__(self, path: Path | str | None = None, legacy_json: Path | str | None = None):
        # 默认值运行时读取模块属性（便于测试注入，避免默认参数在定义时绑定）
        self.path = Path(path) if path else Path(_DB_PATH)
        self.legacy_json = Path(legacy_json) if legacy_json else Path(_LEGACY_JSON)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self._migrate_legacy_json()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS actions (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    public_id TEXT UNIQUE,
                    action_type TEXT NOT NULL,
                    question TEXT DEFAULT '',
                    sql TEXT DEFAULT '',
                    result_summary TEXT DEFAULT '',
                    target TEXT DEFAULT '',
                    reason TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    execution_note TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT
                )"""
            )

    def _migrate_legacy_json(self) -> None:
        """旧 actions.json 一次性迁移到 SQLite；成功后重命名为 .migrated 备份。"""
        if not self.legacy_json.exists():
            return
        try:
            with open(self.legacy_json, encoding="utf-8") as f:
                legacy = json.load(f)
            with closing(self._connect()) as conn:
                existing = {r[0] for r in conn.execute("SELECT public_id FROM actions").fetchall()}
                for item in legacy:
                    if item.get("id") in existing:
                        continue
                    conn.execute(
                        "INSERT INTO actions (public_id, action_type, question, sql, result_summary,"
                        " target, reason, status, execution_note, created_at, updated_at)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            item.get("id"),
                            item.get("action_type", "notify"),
                            item.get("question", ""),
                            item.get("sql", ""),
                            item.get("result_summary", ""),
                            item.get("target", ""),
                            item.get("reason", ""),
                            item.get("status", "pending") if item.get("status") in VALID_STATUSES else "pending",
                            "migrated from actions.json",
                            item.get("created_at", datetime.now(timezone.utc).isoformat()),
                            item.get("updated_at"),
                        ),
                    )
                conn.commit()
            self.legacy_json.rename(self.legacy_json.with_suffix(".json.migrated"))
            logger.info("actions.json 已迁移至 %s（%d 条）", self.path, len(legacy))
        except Exception:  # noqa: BLE001 — 迁移失败不阻塞主流程，旧文件保留待重试
            logger.exception("actions.json 迁移失败，保留原文件")

    def insert(self, action: dict[str, Any]) -> dict[str, Any]:
        """插入行动；public_id 由自增 seq 生成，删除后重建不会撞号。"""
        with closing(self._connect()) as conn:
            cur = conn.execute(
                "INSERT INTO actions (action_type, question, sql, result_summary, target, reason,"
                " status, execution_note, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    action["action_type"],
                    action.get("question", ""),
                    action.get("sql", ""),
                    action.get("result_summary", ""),
                    action.get("target", ""),
                    action.get("reason", ""),
                    action.get("status", "pending"),
                    action.get("execution_note", ""),
                    action.get("created_at") or datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.execute(
                "UPDATE actions SET public_id = 'act-' || printf('%04d', seq) WHERE seq = ?",
                (cur.lastrowid,),
            )
            row = conn.execute(
                "SELECT * FROM actions WHERE seq = ?", (cur.lastrowid,)
            ).fetchone()
            conn.commit()
        return dict(row)

    def update_status(self, public_id: str, status: str, note: str = "") -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            cur = conn.execute(
                "UPDATE actions SET status = ?, updated_at = ?,"
                " execution_note = CASE WHEN ? = '' THEN execution_note ELSE ? END"
                " WHERE public_id = ?",
                (status, datetime.now(timezone.utc).isoformat(), note, note, public_id),
            )
            if cur.rowcount == 0:
                conn.commit()
                return None
            row = conn.execute("SELECT * FROM actions WHERE public_id = ?", (public_id,)).fetchone()
            conn.commit()
        return dict(row)

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM actions ORDER BY seq DESC LIMIT ?", (max(1, limit),)
            ).fetchall()
        return [dict(r) for r in rows]

    def count(self) -> int:
        with closing(self._connect()) as conn:
            return conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0]


def _store() -> ActionStore:
    return ActionStore()


def trigger_action(
    action_type: str,
    question: str,
    sql: str,
    results: list[dict],
    target: str = "",
    reason: str = "",
    user_id: int | None = None,
    username: str = "",
) -> dict:
    """触发行动（A5）。

    Args:
        action_type: 行动类型（notify: 通知 / approve: 审批 / writeback: 写回）
        question: 查询问题
        sql: SQL
        results: 查询结果
        target: 行动对象（通知对象 / 审批对象）
        reason: 行动原因

    行动记录始终落库；真实执行按类型分派：
    - notify：调用已注册的投递 handler（默认 log）
    - approve：进入待审批状态
    - writeback：仅存档写回 SQL（execution_note 注明不自动执行）
    """
    if action_type not in VALID_ACTION_TYPES:
        raise ValueError(f"未知行动类型 {action_type!r}，允许：{sorted(VALID_ACTION_TYPES)}")

    record = {
        "action_type": action_type,
        "question": question,
        "sql": sql,
        "result_summary": f"{len(results)} 行",
        "target": target,
        "reason": reason,
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "user_id": user_id,
        "username": username,
    }

    # 按类型确定执行语义（fail-safe：不自动写库）
    if action_type == "notify":
        handler = _NOTIFY_HANDLERS.get("default", _log_handler)
        delivered = handler(record)
        record["execution_note"] = "notify delivered" if delivered else "notify delivery failed"
    elif action_type == "approve":
        record["execution_note"] = "待人工审批"
    else:  # writeback
        record["execution_note"] = "写回 SQL 仅存档，需人工放行后执行，agent 不自动写库"

    row = _store().insert(record)
    action = {
        "id": row["public_id"],
        "action_type": row["action_type"],
        "question": row["question"],
        "sql": row["sql"],
        "result_summary": row["result_summary"],
        "target": row["target"],
        "reason": row["reason"],
        "created_at": row["created_at"],
        "status": row["status"],
        "execution_note": row["execution_note"],
    }
    return action


def list_actions(limit: int = 50) -> list[dict]:
    """列出行动（最新在前）。"""
    actions = _store().list(limit=limit)
    return [
        {
            "id": a["public_id"],
            "action_type": a["action_type"],
            "question": a["question"],
            "sql": a["sql"],
            "result_summary": a["result_summary"],
            "target": a["target"],
            "reason": a["reason"],
            "created_at": a["created_at"],
            "status": a["status"],
            **({"updated_at": a["updated_at"]} if a["updated_at"] else {}),
            "execution_note": a["execution_note"],
        }
        for a in actions
    ]


def set_action_status(action_id: str, status: str) -> dict | None:
    """更新行动状态（白名单校验；未知 id 返回 None）。"""
    if status not in VALID_STATUSES:
        raise ValueError(f"未知状态 {status!r}，允许：{sorted(VALID_STATUSES)}")
    row = _store().update_status(action_id, status)
    if row is None:
        return None
    return {
        "id": row["public_id"],
        "status": row["status"],
        "updated_at": row["updated_at"],
        "execution_note": row["execution_note"],
    }


if __name__ == "__main__":
    # 独立测试
    print("=== A5 行动触发测试 ===\n")

    # 触发行动
    action = trigger_action(
        action_type="notify",
        question="总销售额是多少",
        sql="SELECT SUM(pay_amount) FROM orders WHERE status=2",
        results=[{"total_sales": 1010518.17}],
        target="销售团队",
        reason="日销售额监控触发告警",
    )
    print(f"✅ 触发行动: {action['id']} type={action['action_type']} note={action['execution_note']}")

    # 触发写回（应仅存档不执行）
    wb = trigger_action(
        action_type="writeback",
        question="把本月目标写入 targets",
        sql="INSERT INTO targets(month, amount) VALUES ('2026-12', 100000)",
        results=[],
        target="targets 表",
        reason="月度目标调整",
    )
    print(f"✅ 写回存档: {wb['id']} note={wb['execution_note']}")

    # 列出行动
    actions = list_actions()
    print(f"✅ 行动列表: {len(actions)} 条")
