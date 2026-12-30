"""监控调度器（A2：Agents watch the numbers on a schedule）。

后台 daemon 线程按 tick 轮询启用的监控规则，到期（距上次检查超过 interval_minutes）
才执行检查；告警推送到已配置渠道（webhook），单条失败不阻断调度循环。

设计：
- is_due 纯函数（无历史 → 立即跑；已检查且未到期 → 跳过）
- 线程 fail-safe：tick 内任何异常被捕获记录，线程不死；daemon 不阻塞进程退出
- 开关：config monitoring.scheduler.enabled（默认开）/ tick_seconds（默认 60）
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Any, Callable

logger = logging.getLogger("sql-query.scheduler")

_SCHEDULER: "MonitorScheduler | None" = None


def is_due(last_checked_at: str | None, interval_minutes: float, now: datetime | None = None) -> bool:
    """判断监控是否到期需要检查。无历史 → True；解析失败 → True（fail-open 保守检查）。"""
    if last_checked_at is None:
        return True
    now = now or datetime.now(timezone.utc)
    try:
        last = datetime.fromisoformat(str(last_checked_at))
    except (TypeError, ValueError):
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    elapsed_minutes = (now - last).total_seconds() / 60
    return elapsed_minutes >= max(interval_minutes, 0)


def _latest_check_time(store, monitor_id: str) -> str | None:
    for event in reversed(store.list("monitor_check", limit=1000)):
        if event.get("monitor_id") == monitor_id:
            return event.get("checked_at")
    return None


def _scheduler_config(config: dict) -> dict:
    return (config.get("monitoring") or {}).get("scheduler") or {}


def run_due_monitors(config: dict, now: datetime | None = None) -> list[dict]:
    """检查所有到期（is_due）的启用监控；告警记录并推送。返回触发的告警列表。"""
    from src.audit_store import AuditStore
    from src.monitoring import check_monitor, list_monitors, record_alert
    from src.notify import notify_alert

    store = AuditStore()
    now = now or datetime.now(timezone.utc)
    alerts = []
    for monitor in list_monitors(enabled_only=True):
        try:
            if not is_due(_latest_check_time(store, monitor["id"]), monitor.get("interval_minutes", 60), now):
                continue
            result = check_monitor(monitor, config)
            if result.get("status") == "alert":
                record_alert(result)
                alerts.append(result)
                try:
                    notify_alert(result, config)
                except Exception as exc:  # noqa: BLE001 — 推送失败不影响监控记录
                    logger.warning("告警推送失败 monitor=%s: %s", monitor["id"], exc)
        except Exception as exc:  # noqa: BLE001 — 单条失败不中断其余监控
            logger.warning("监控检查失败 monitor=%s: %s", monitor.get("id"), exc)
    return alerts


class MonitorScheduler:
    """后台调度线程：每 tick_seconds 执行一次 run_due_monitors。"""

    def __init__(self, config_provider: Callable[[], dict] | None = None, tick_seconds: float = 60.0):
        self._config_provider = config_provider or _default_config
        self._tick_seconds = tick_seconds
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self):
        """启动调度（幂等：已在运行则忽略；stop 后可重启）。"""
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="monitor-scheduler", daemon=True)
        self._thread.start()
        logger.info("监控调度器已启动 tick=%ss", self._tick_seconds)

    def stop(self, timeout: float = 5.0):
        """停止调度（幂等：未运行直接返回）；清空线程引用以便后续 start 重启。"""
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None

    @property
    def running(self) -> bool:
        """供外部判断状态（不直接摸私有 _thread）。"""
        return bool(self._thread and self._thread.is_alive())

    def _loop(self):
        _last_health_report: str | None = None
        while not self._stop_event.is_set():
            try:
                run_due_monitors(self._config_provider())
                # 失败查询周报：每 24h 一次（随调度器同生共死，不另建线程）
                if is_due(_last_health_report, 24 * 60):
                    from src.query_health import run_weekly_report
                    report = run_weekly_report(self._config_provider())
                    _last_health_report = report["generated_at"]
            except Exception as exc:  # noqa: BLE001 — 调度循环永不因异常退出
                logger.warning("调度 tick 失败: %s", exc)
            self._stop_event.wait(self._tick_seconds)


def _default_config() -> dict:
    from src.config import load_config
    return load_config()


def start_scheduler(config: dict) -> "MonitorScheduler | None":
    """按配置启动全局调度器（web_main startup 调用；幂等）。未启用返回 None。"""
    global _SCHEDULER
    cfg = _scheduler_config(config)
    if not cfg.get("enabled", True):
        logger.info("监控调度器未启用（monitoring.scheduler.enabled=false）")
        return None
    if _SCHEDULER and _SCHEDULER.running:
        return _SCHEDULER
    _SCHEDULER = MonitorScheduler(tick_seconds=float(cfg.get("tick_seconds", 60)))
    _SCHEDULER.start()
    return _SCHEDULER
