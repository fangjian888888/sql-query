#!/usr/bin/env python3
"""一次性迁移：把 SQLite 化之前遗留的 data/*.json 历史数据灌入对应 kind。

- reasoning_trace.json / usage.json / feedback.json / audit_log.json / monitors.json / alerts.json
  → AuditStore（operations.sqlite3，append-only 事件流）
- skill_store.json / evolve_log.json → RecordStore 首次访问自动迁移（无需在此处理）

幂等：对应 kind 已有数据时跳过（避免重复导入）；成功后 JSON 重命名为 .migrated。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.audit_store import AuditStore  # noqa: E402

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# legacy json -> AuditStore kind
LEGACY_MAP = {
    "reasoning_trace.json": "trace",
    "usage.json": "usage",
    "feedback.json": "feedback",
    "audit_log.json": "audit_log",
    "monitors.json": "monitor",
    "alerts.json": "alert",
}


def main() -> int:
    store = AuditStore()
    total = 0
    for filename, kind in LEGACY_MAP.items():
        path = _DATA_DIR / filename
        if not path.exists():
            continue
        if store.count(kind) > 0:
            # kind 已有数据：可能是双轨期重叠，保守起见只提示不导入
            print(f"⏭️  {filename} → kind '{kind}' 已有 {store.count(kind)} 条，跳过（防重复；文件保留）")
            continue
        items = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(items, list):
            print(f"⚠️  {filename} 不是数组，跳过")
            continue
        for item in items:
            if isinstance(item, dict) and "timestamp" not in item:
                item["timestamp"] = item.get("recorded_at") or item.get("checked_at") or ""
            store.append(kind, item)
        path.rename(path.with_suffix(path.suffix + ".migrated"))
        print(f"✅ {filename} → kind '{kind}'：迁移 {len(items)} 条")
        total += len(items)
    print(f"\n迁移完成，共 {total} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
