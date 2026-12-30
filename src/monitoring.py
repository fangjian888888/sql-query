"""主动监控（A2，对标 Sigma Agents）。

Sigma Agents："Agents watch the numbers on a schedule and send what changed to the people who own it"
—— 定时监控 + 异常检测 + 推送给负责人。

职责：
- 监控规则管理（create/list/enable/disable）
- 异常检测（阈值 gt/lt + 环比 pct_change）
- 告警记录 + 推送（日志 / webhook 预留）
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _store():
    from src.audit_store import AuditStore
    return AuditStore()


_VALID_THRESHOLD_TYPES = {"gt", "lt", "pct_change"}


def _next_id(kind: str, prefix: str) -> str:
    """扫现有最大 mon-N 生成下一个 id（count()+1 在事件流语义下会撞 id）。"""
    import re as _re
    max_n = 0
    for event in _store().list(kind, limit=10000):
        m = _re.fullmatch(rf"{prefix}-(\d+)", str(event.get("id", "")))
        if m:
            max_n = max(max_n, int(m.group(1)))
    return f"{prefix}-{max_n + 1:08d}"


def create_monitor(name: str, question: str, threshold_type: str, threshold_value: float, owner: str = "", role: str = "admin", user_context: dict | None = None, interval_minutes: float = 60, creator_id: int | None = None) -> dict:
    """创建监控规则（A2）。

    Args:
        name: 监控名称（如"日销售额监控"）
        question: 查询问题（如"总销售额是多少"）
        threshold_type: 阈值类型（gt: 大于告警 / lt: 小于告警 / pct_change: 环比变化%），白名单校验——
            未知类型会被 check_monitor 静默判 normal，告警永不触发，必须在入口拒绝
        threshold_value: 阈值（如 1000000 表示销售额 > 100万 告警）
        owner: 负责人（推送对象，如"销售团队"）
        interval_minutes: 检查间隔（分钟，调度器按此判定到期；默认 60）
    """
    if threshold_type not in _VALID_THRESHOLD_TYPES:
        raise ValueError(f"threshold_type must be one of {sorted(_VALID_THRESHOLD_TYPES)}, got: {threshold_type!r}")
    if interval_minutes <= 0:
        raise ValueError("interval_minutes must be positive")
    monitor = {
        "id": _next_id("monitor", "mon"),
        "name": name,
        "question": question,
        "threshold_type": threshold_type,
        "threshold_value": threshold_value,
        "owner": owner,
        "role": role,
        "user_context": user_context or {},
        "interval_minutes": float(interval_minutes),
        "creator_id": creator_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "enabled": True,
    }
    _store().append("monitor", monitor)
    return monitor


def list_monitors(enabled_only: bool = False) -> list[dict]:
    """列出监控规则。"""
    events = _store().list("monitor", limit=10000)
    latest = {event["id"]: event for event in events}
    monitors = list(latest.values())
    if enabled_only:
        monitors = [m for m in monitors if m.get("enabled", True)]
    return monitors


def set_monitor_enabled(monitor_id: str, enabled: bool) -> dict | None:
    """启用/禁用监控规则。"""
    monitors = list_monitors()
    for m in monitors:
        if m["id"] == monitor_id:
            m["enabled"] = enabled
            _store().append("monitor", m)
            return m
    return None


def _latest_check_value(monitor_id: str) -> float | None:
    """取同监控最近一次有效检查值（环比基线）；无历史返回 None。

    按 monitor_id 过滤（JSON1），避免全局 1000 窗口被其它监控挤出目标历史。
    """
    events = _store().list_where("monitor_check", {"monitor_id": monitor_id}, limit=100)
    for event in reversed(events):
        if event.get("value") is not None:
            return float(event["value"])
    return None


def check_monitor(monitor: dict, config: dict) -> dict:
    """检查监控规则（执行查询 + 异常检测）。

    Returns:
        {"monitor_id", "name", "status": "normal|alert|no_data", "value", "threshold", "checked_at"}
    """
    from src.execution import execute_sql
    from src.sql_generation import generate_sql_with_knowledge

    # 以创建者当前身份执行：实时取创建者的角色与授权范围（不使用创建时快照）。
    role = monitor.get("role", "admin")
    user_context = monitor.get("user_context") or {}
    creator_id = monitor.get("creator_id")
    if creator_id:
        from src import admin_auth
        creator = admin_auth.get_user(creator_id)
        if not creator or creator.get("status") != "active":
            return {
                "monitor_id": monitor["id"],
                "name": monitor["name"],
                "status": "disabled",
                "value": None,
                "threshold": f"{monitor['threshold_type']} {monitor['threshold_value']}",
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "note": "创建者已禁用，监控暂停执行",
            }
        role = creator.get("role", "admin")
        if role == "business":
            from src.user_scopes import resolve_scope
            scope = resolve_scope(creator_id)
            user_context = {}
            if scope["stores"]:
                user_context["store_id"] = scope["stores"][0]
            if scope["regions"]:
                user_context["region"] = scope["regions"][0]
        else:
            user_context = {}

    # 执行查询：有 creator_id 时用统一权限组件（按创建者当前身份过滤）。
    sql = generate_sql_with_knowledge(monitor["question"], config)
    if creator_id:
        from src.permission_enforcer import enforce_scope
        sql = enforce_scope(sql, creator_id, config)
    else:
        from src.permissions import apply_permission
        sql = apply_permission(sql, role=role, user_context=user_context, dialect=config["database"].get("db_type", "mysql"))
    results = execute_sql(sql, config)

    # 取指标值（第一行第一列）
    if not results:
        return {
            "monitor_id": monitor["id"],
            "name": monitor["name"],
            "status": "no_data",
            "value": None,
            "threshold": f"{monitor['threshold_type']} {monitor['threshold_value']}",
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    value = list(results[0].values())[0]
    # 转数值（用于比较）
    try:
        value_num = float(value)
    except (TypeError, ValueError):
        value_num = None

    # 异常检测
    threshold_type = monitor["threshold_type"]
    threshold_value = monitor["threshold_value"]
    status = "normal"
    pct_change = None
    baseline = None

    if value_num is not None:
        if threshold_type == "gt" and value_num > threshold_value:
            status = "alert"  # 超阈值（大于）
        elif threshold_type == "lt" and value_num < threshold_value:
            status = "alert"  # 低于阈值（小于）
        elif threshold_type == "pct_change":
            # 环比：与上次有效基线（同监控最近一次非空 value）比较；
            # 无基线（首次检查）只建立基线不告警；基线为 0 无法算变化率，避免除零。
            baseline = _latest_check_value(monitor["id"])
            if baseline is not None and baseline != 0:
                pct_change = round((value_num - baseline) / abs(baseline) * 100, 2)
                if abs(pct_change) > threshold_value:
                    status = "alert"

    result = {
        "monitor_id": monitor["id"],
        "name": monitor["name"],
        "status": status,
        "value": value,
        "threshold": f"{threshold_type} {threshold_value}",
        "owner": monitor.get("owner", ""),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    if threshold_type == "pct_change":
        result["pct_change"] = pct_change
        result["baseline"] = baseline

    # 记录检查历史（作为后续环比基线，也可供排查）
    _store().append("monitor_check", {
        "monitor_id": monitor["id"],
        "value": value_num,
        "status": status,
        "checked_at": result["checked_at"],
    })
    return result


def record_alert(alert: dict):
    """记录告警（推送）。"""
    _store().append("alert", alert)


def list_alerts(limit: int = 50) -> list[dict]:
    """列出告警。"""
    return _store().list("alert", limit=limit)


def _in_cooldown(monitor: dict) -> bool:
    """interval_minutes 内已有检查记录 → 冷却中（防调度器 + 手动 API 双触发重复告警/webhook）。"""
    from datetime import datetime, timedelta, timezone
    events = _store().list_where("monitor_check", {"monitor_id": monitor["id"]}, limit=1)
    if not events:
        return False
    try:
        last = datetime.fromisoformat(events[-1].get("checked_at", ""))
    except ValueError:
        return False
    interval = timedelta(minutes=float(monitor.get("interval_minutes", 60)))
    return datetime.now(timezone.utc) - last < interval


def check_all_monitors(config: dict, force: bool = False) -> list[dict]:
    """检查所有启用的监控规则（定时任务调用）。

    Args:
        config: 配置
        force: True 跳过冷却（手动立即检查）；调度器默认 False，interval_minutes 内的
            监控跳过，避免同一周期内双触发导致重复告警与重复 webhook 推送。

    Returns:
        检查结果列表（含告警）
    """
    monitors = list_monitors(enabled_only=True)
    results = []
    alerts_fired = []
    for monitor in monitors:
        if not force and _in_cooldown(monitor):
            results.append({"monitor_id": monitor["id"], "name": monitor["name"], "status": "skipped_cooldown"})
            continue
        try:
            result = check_monitor(monitor, config)
            results.append(result)
            # 告警记录（status=alert 时推送）
            if result["status"] == "alert":
                record_alert(result)
                alerts_fired.append(result)
        except Exception as e:  # noqa: BLE001
            results.append({
                "monitor_id": monitor["id"],
                "name": monitor["name"],
                "status": "error",
                "error": str(e),
            })
    # 告警推送到真实渠道（webhook）；失败不阻断（fail-safe）
    for alert in alerts_fired:
        try:
            from src.notify import notify_alert
            notify_alert(alert, config)
        except Exception as e:  # noqa: BLE001
            results.append({"name": alert.get("name"), "status": "notify_error", "error": str(e)})
    return results


if __name__ == "__main__":
    # 独立测试
    from src.config import load_config

    config = load_config()
    print("=== A2 主动监控测试 ===\n")

    # 创建监控规则
    monitor = create_monitor(
        name="日销售额监控",
        question="总销售额是多少",
        threshold_type="gt",
        threshold_value=500000,  # 销售额 > 50万 告警
        owner="销售团队",
    )
    print(f"✅ 创建监控: {monitor['id']} {monitor['name']}")

    # 检查监控
    result = check_monitor(monitor, config)
    print(f"✅ 检查结果: status={result['status']} value={result['value']} threshold={result['threshold']}")

    # 列出监控
    monitors = list_monitors()
    print(f"✅ 监控列表: {len(monitors)} 条")
