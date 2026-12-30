"""SQLite-backed append-only operational records for feedback/audit/usage."""
from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "operations.sqlite3"


class AuditStore:
    def __init__(self, path: Path | str | None = None):
        # 默认值运行时读取模块属性（避免默认参数在定义时绑定，便于测试注入）
        self.path = Path(path) if path else Path(_DEFAULT_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE IF NOT EXISTS records (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, created_at TEXT NOT NULL, payload TEXT NOT NULL)")
            conn.execute("CREATE INDEX IF NOT EXISTS records_kind_id ON records(kind, id)")

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def append(self, kind: str, record: dict[str, Any]) -> None:
        # created_at 兑底当前时间：调用方不带 timestamp 也可按时间窗口聚合（周报/prune）。
        created_at = str(record.get("timestamp") or datetime.now(timezone.utc).isoformat())
        try:
            with closing(self._connect()) as conn:
                conn.execute("INSERT INTO records(kind, created_at, payload) VALUES (?, ?, ?)",
                             (kind, created_at, json.dumps(record, ensure_ascii=False)))
                conn.commit()
        except Exception as exc:  # noqa: BLE001 — 审计写失败（锁/磁盘满）不得放大成业务请求 500
            print(f"[audit_store] append failed (kind={kind}): {exc}", file=sys.stderr)

    def list(self, kind: str, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(0, min(int(limit), 10000))
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT payload FROM records WHERE kind=? ORDER BY id DESC LIMIT ?", (kind, limit)).fetchall()
        return [json.loads(row[0]) for row in reversed(rows)]

    def list_where(self, kind: str, payload_match: dict[str, Any], limit: int = 100) -> list[dict[str, Any]]:
        """按 payload 字段精确匹配过滤（SQLite JSON1 提取），最近优先、按 id 升序返回。

        供 per-monitor 基线查询等场景：全局窗口会被其它实体的事件挤出，
        必须按实体键过滤才能保证语义正确。
        """
        if not payload_match:
            return self.list(kind, limit=limit)
        limit = max(0, min(int(limit), 10000))
        clauses, params = [], []
        for key, value in payload_match.items():
            clauses.append("json_extract(payload, ?) = ?")
            params.extend([f"$.{key}", value])
        sql = ("SELECT payload FROM records WHERE kind=? AND " + " AND ".join(clauses)
               + " ORDER BY id DESC LIMIT ?")
        with closing(self._connect()) as conn:
            rows = conn.execute(sql, [kind, *params, limit]).fetchall()
        return [json.loads(row[0]) for row in reversed(rows)]

    def count(self, kind: str) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM records WHERE kind=?", (kind,)).fetchone()[0])

    def prune(self, retention_days: int = 180) -> int:
        """删除超过保留期的运营记录，返回删除行数。

        运营库只增不删（31k 行 / 6MB），反馈/追踪/请求痕迹是可丢弃数据；
        skill/VQR 等知识库走独立存储不受影响。ISO 时间字符串可直接字典序比较。
        """
        if retention_days <= 0:
            return 0
        from datetime import datetime, timedelta, timezone
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
        try:
            with closing(self._connect()) as conn:
                cur = conn.execute("DELETE FROM records WHERE created_at < ?", (cutoff,))
                conn.commit()
                return cur.rowcount
        except Exception as exc:  # noqa: BLE001 — 清理失败不影响启动
            print(f"[audit_store] prune failed: {exc}", file=sys.stderr)
            return 0
