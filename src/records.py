"""状态型记录存储（UPSERT 语义），与 AuditStore（append-only 事件流）并存。

序号治理（单一序号源原则，修复"写 3 条剩 2 条"静默吞记录的 P0）：
- 存储 key 是**唯一**序号源：恒为纯数字、事务内（BEGIN IMMEDIATE）max+1 生成
- data.id 恒由 key 派生（"{kind}-{key:04d}"），调用方传入的 id 一律不信任
- save_all 整组替换时重新编号（load 按 CAST(key) 升序 → round-trip 顺序稳定）
- load 排序用 CAST(key AS INTEGER), key（TEXT 列直接 ORDER BY 会 1,10,11,2 乱序）
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "operations.sqlite3"


class RecordStore:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else Path(_DEFAULT_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS state_records ("
                "kind TEXT NOT NULL, key TEXT NOT NULL, data TEXT NOT NULL, updated_at TEXT NOT NULL, "
                "PRIMARY KEY (kind, key))"
            )

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def load(self, kind: str) -> list[dict[str, Any]]:
        """按 key 数值序返回整组记录（保持写入顺序语义，超过 10 条也不乱序）。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT data FROM state_records WHERE kind=? ORDER BY CAST(key AS INTEGER), key", (kind,)
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def save_all(self, kind: str, items: list[dict[str, Any]]) -> None:
        """整组替换（事务原子）。key 重新按 1..N 编号，id 由 key 派生——不再用 item['id'] 当 key。

        load() 返回顺序即 CAST(key) 升序，因此 save_all(load()) 的 round-trip 顺序稳定。
        """
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM state_records WHERE kind=?", (kind,))
                conn.executemany(
                    "INSERT INTO state_records(kind, key, data, updated_at) VALUES (?,?,?,?)",
                    [
                        (kind, str(i + 1), json.dumps(item, ensure_ascii=False), now)
                        for i, item in enumerate(items)
                    ],
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def append(self, kind: str, item: dict[str, Any]) -> None:
        """追加一条：key 在 BEGIN IMMEDIATE 事务内取 max+1（并发安全），id 恒由 key 派生。"""
        with closing(self._connect()) as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT MAX(CAST(key AS INTEGER)) FROM state_records WHERE kind=? AND key GLOB '[0-9]*'",
                    (kind,),
                ).fetchone()
                next_key = int(row[0]) + 1 if row and row[0] is not None else 1
                item["id"] = f"{kind}-{next_key:04d}"  # 覆盖任何外部传入 id（单一序号源）
                conn.execute(
                    "INSERT INTO state_records(kind, key, data, updated_at) VALUES (?,?,?,?)",
                    (kind, str(next_key), json.dumps(item, ensure_ascii=False),
                     datetime.now(timezone.utc).isoformat()),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def count(self, kind: str) -> int:
        with closing(self._connect()) as conn:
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

    def migrate_legacy_yaml(self, kind: str, yaml_path: Path | str, list_key: str = "verified_queries") -> int:
        """把旧 YAML 的列表键一次性灌入；成功后重命名为 .migrated（幂等：不存在则跳过）。

        与 migrate_legacy_json 对称，但 YAML 结构是 {list_key: [...]} 而非裸数组。
        迁移时为每条记录添加 legacy_id 字段（保留原 id 供引用解析）。

        Returns:
            迁移条数（0 = 无旧文件或已迁移）。
        """
        import yaml

        path = Path(yaml_path)
        if not path.exists():
            return 0
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        items = data.get(list_key, [])
        if not isinstance(items, list):
            return 0
        # 保留原 id（vqr-eval-001 格式），同时添加 legacy_id 字段供引用解析
        for item in items:
            if isinstance(item, dict) and item.get("id"):
                item["legacy_id"] = item["id"]
        self.save_all(kind, items)
        path.rename(path.with_suffix(path.suffix + ".migrated"))
        return len(items)


def get_store() -> RecordStore:
    """模块级共享入口（同库 operations.sqlite3，与 AuditStore 并存）。"""
    return RecordStore()
