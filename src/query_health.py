"""失败查询周报（改进 #4：调度器每日聚合近 7 天 request_trace）。

输出写回 audit_store（kind=query_health_report）供 /admin/audit 查看；
失败率超阈值时走 notify_alert 推送（复用现有告警通道）。
"""
from __future__ import annotations

import json
import logging
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

FAILURE_RATE_ALERT = 0.10  # 周失败率 ≥10% 触发告警


def weekly_failure_report(days: int = 7, store=None) -> dict:
    """聚合近 N 天请求痕迹（按 created_at 列过滤）：总量/失败/错误类型/缓存命中/跨库占比。"""
    from src.audit_store import AuditStore

    store = store or AuditStore()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with closing(store._connect()) as conn:
        rows = [json.loads(r[0]) for r in conn.execute(
            "SELECT payload FROM records WHERE kind='request_trace' AND created_at >= ? ORDER BY id",
            (cutoff,)).fetchall()]
    failed = [r for r in rows if r.get("failed")]
    return {
        "window_days": days,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total": len(rows),
        "failed": len(failed),
        "failure_rate": round(len(failed) / len(rows), 4) if rows else 0.0,
        "error_types": dict(Counter(str(r.get("error_type")) for r in failed).most_common(5)),
        "cache_hit_rate": round(sum(1 for r in rows if r.get("cache_hit")) / len(rows), 4) if rows else 0.0,
        "cross_db_rate": round(sum(1 for r in rows if r.get("cross_database")) / len(rows), 4) if rows else 0.0,
    }


def run_weekly_report(config: dict | None = None) -> dict:
    """生成周报、落库，失败率超阈值时推送告警。返回报告本身。"""
    from src.audit_store import AuditStore
    from src.notify import notify_alert

    store = AuditStore()
    report = weekly_failure_report(store=store)
    store.append("query_health_report", {"timestamp": report["generated_at"], **report})
    logger.info("查询周报: 总量=%s 失败=%s (%.1f%%)",
                report["total"], report["failed"], report["failure_rate"] * 100)
    if report["total"] and report["failure_rate"] >= FAILURE_RATE_ALERT:
        try:
            notify_alert({
                "monitor_id": "query-health",
                "status": "alert",
                "message": f"近 7 天查询失败率 {report['failure_rate']:.1%}"
                           f"（{report['failed']}/{report['total']}），"
                           f"主要错误: {report['error_types']}",
            }, config or {})
        except Exception as exc:  # noqa: BLE001 — 推送失败不影响周报落库
            logger.warning("周报告警推送失败: %s", exc)
    return report
