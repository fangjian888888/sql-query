"""通知投递渠道（可插拔：webhook 为默认真实渠道，log 为兜底）。

- 告警推送：check_all_monitors 产生 alert 时推送到 webhook（config 配置）
- 行动通知：actions.trigger_action(notify) 的 handler 注册（web_main startup 时按配置接入）

设计原则 fail-safe：投递失败只记录、不抛出、不阻断主流程（监控/告警不因通知失败而失败）。
"""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any, Callable

logger = logging.getLogger("sql-query.notify")


def webhook_post(url: str, payload: dict[str, Any], timeout: float = 5.0, headers: dict[str, str] | None = None) -> bool:
    """POST JSON 到 webhook。返回是否 2xx；任何异常返回 False（fail-safe）。"""
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", **(headers or {})},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:  # noqa: BLE001 — 通知失败不阻断监控主流程
        logger.warning("webhook 投递失败 url=%s: %s", url, exc)
        return False


def _notify_config(config: dict) -> dict:
    return (config.get("actions") or {}).get("notify") or {}


def notify_alert(alert: dict[str, Any], config: dict) -> bool:
    """告警推送：配置了 actions.notify.webhook_url 才投递；未配置返回 False（log 兜底）。"""
    url = _notify_config(config).get("webhook_url")
    if not url:
        return False
    timeout = float(_notify_config(config).get("timeout_seconds", 5))
    headers = _notify_config(config).get("headers") or None
    return webhook_post(url, {"type": "monitor_alert", "alert": alert}, timeout=timeout, headers=headers)


def make_webhook_handler(config: dict) -> Callable[[dict[str, Any]], bool]:
    """生成 actions.notify 的 webhook handler（注册到 actions.register_notify_handler）。

    未配置 webhook_url 时返回 None（调用方保持默认 log handler）。
    """
    url = _notify_config(config).get("webhook_url")
    if not url:
        return None
    timeout = float(_notify_config(config).get("timeout_seconds", 5))
    headers = _notify_config(config).get("headers") or None

    def handler(record: dict[str, Any]) -> bool:
        return webhook_post(url, {"type": "action_notify", "action": record}, timeout=timeout, headers=headers)

    handler.__name__ = "webhook_handler"
    return handler
