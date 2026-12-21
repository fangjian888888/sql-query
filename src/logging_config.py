"""Structured logging 结构化日志（P0 生产就绪）。

JSON 格式日志（用于日志聚合：ELK / Loki / CloudWatch）。

用法：
- setup_logging()：配置结构化日志（JSON 格式）
- JSONFormatter：JSON 日志格式化器

日志聚合：
- ELK：Filebeat → Logstash → Elasticsearch → Kibana
- Loki：Promtail → Loki → Grafana
- CloudWatch：CloudWatch Agent → CloudWatch Logs
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone


class JSONFormatter(logging.Formatter):
    """JSON 日志格式化器（P0 生产就绪）。

    输出 JSON 格式日志（用于日志聚合）。

    示例输出：
    {"timestamp": "2026-12-20T12:00:00+00:00", "level": "INFO", "logger": "sql-query", "message": "...", ...}
    """

    def format(self, record):
        log_data = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "function": record.funcName,
            "line": record.lineno,
        }
        # 添加异常信息（如果有）
        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)
        # 添加额外字段（如果有）
        if hasattr(record, "extra_fields"):
            log_data.update(record.extra_fields)
        return json.dumps(log_data, ensure_ascii=False)


def setup_logging(level: str = "INFO", service_name: str = "sql-query"):
    """配置结构化日志（P0 生产就绪）。

    Args:
        level: 日志级别（DEBUG/INFO/WARNING/ERROR）
        service_name: 服务名（用于日志标识）

    Returns:
        配置好的 logger
    """
    # 创建 handler（输出到 stdout，用于容器日志收集）
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JSONFormatter())

    # 配置 root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    # 清除现有 handlers（避免重复）
    root_logger.handlers.clear()
    root_logger.addHandler(handler)

    # 创建服务 logger
    logger = logging.getLogger(service_name)
    logger.info("Structured logging configured", extra={"extra_fields": {"level": level, "service": service_name}})

    return logger


def get_logger(name: str = "sql-query") -> logging.Logger:
    """获取 logger（P0 生产就绪）。

    Args:
        name: logger 名

    Returns:
        logger 实例
    """
    return logging.getLogger(name)
