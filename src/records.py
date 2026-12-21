"""SQLite-backed state records（状态型记录，区别于 AuditStore 的事件日志）。

- AuditStore（records 表）：append-only 事件流（usage/feedback/audit_log/alert/monitor_check/trace）
- RecordStore（state_records 表）：最新状态覆盖语义（skill/evolve_log 等需"读改写"的数据）
  UPSERT 按 (kind, key) 覆盖，整组读写保持原 JSON 数组形态，调用方迁移成本最小。

替代 data/*.json 文件存储：事务原子性（不再可能写坏半截文件）、并发安全
（WAL + busy_timeout）、自动迁移（首次访问把旧 JSON 灌入并重命名为 .migrated）。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "operations.sqlite3"


class RecordStore:
    """状态型记录存储：(kind, key) 唯一，整组 load / save_all（事务内替换）。"""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else Path(_DEFAULT_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS state_records ("
                "kind TEXT NOT NULL, key TEXT NOT NULL, data TEXT NOT NULL, "
                "updated_at TEXT NOT NULL, PRIMARY KEY (kind, key))"
            )

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def load(self, kind: str) -> list[dict[str, Any]]:
        """按 key 升序返回整组记录（保持写入顺序语义）。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT data FROM state_records WHERE kind=? ORDER BY key", (kind,)
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def save_all(self, kind: str, items: list[dict[str, Any]]) -> None:
        """整组替换（事务内先删后插；items 的 key 取各自 'id' 字段，缺失则按序号）。"""
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).isoformat()
        rows = []
        for i, item in enumerate(items):
            key = str(item.get("id", i + 1))
            rows.append((kind, key, json.dumps(item, ensure_ascii=False), now))
        with self._connect() as conn:
            conn.execute("DELETE FROM state_records WHERE kind=?", (kind,))
            conn.executemany(
                "INSERT OR REPLACE INTO state_records(kind, key, data, updated_at) VALUES (?,?,?,?)",
                rows,
            )

    def append(self, kind: str, item: dict[str, Any]) -> None:
        """追加一条；key 自动取该 kind 现有最大序号 + 1（无删除操作时连续）。

        item 无 id 字段时回填 "{kind}-{序号:04d}"（与 JSON 数组时代的 id 语义一致）。
        """
        from datetime import datetime, timezone

        with self._connect() as conn:
            rows = conn.execute("SELECT key FROM state_records WHERE kind=?", (kind,)).fetchall()
            # 只取纯数字 key 求最大序号；非数字 key（如旧格式 s1）不参与连续性推算
            numeric = [int(r[0]) for r in rows if str(r[0]).isdigit()]
            next_key = max(numeric) + 1 if numeric else 1
            item.setdefault("id", f"{kind}-{next_key:04d}")
            conn.execute(
                "INSERT OR REPLACE INTO state_records(kind, key, data, updated_at) VALUES (?,?,?,?)",
                (kind, str(next_key), json.dumps(item, ensure_ascii=False), datetime.now(timezone.utc).isoformat()),
            )

    def count(self, kind: str) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM state_records WHERE kind=?", (kind,)).fetchone()[0])

    def migrate_legacy_json(self, kind: str, json_path: Path | str) -> int:
        """把旧 JSON 数组一次性灌入；成功后重命名为 .migrated（幂等：不存在则跳过）。

        Returns:
            迁移条数（0 = 无旧文件或已迁移）。
        """
        path = Path(json_path)
        if not path.exists():
            return 0
        items = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(items, list):
            return 0
        self.save_all(kind, items)
        path.rename(path.with_suffix(path.suffix + ".migrated"))
        return len(items)


def get_store() -> RecordStore:
    """模块级共享入口（同库 operations.sqlite3，与 AuditStore 并存）。"""
    return RecordStore()
