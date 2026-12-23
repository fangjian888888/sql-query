"""Prometheus metrics（P0 生产就绪）。

暴露 Prometheus 格式指标：
- 请求计数（http_requests_total）
- 请求延迟（http_request_duration_seconds）
- 错误率（http_errors_total）
- SQL 生成计数（sql_generation_total）
- SQL 执行计数（sql_execution_total）

用法：
- /metrics 端点：Prometheus 抓取
- 中间件：自动记录请求计数/延迟
"""
from __future__ import annotations

from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST

# ===== HTTP 请求指标 =====

# 请求计数（按 method/endpoint/status 维度）
HTTP_REQUESTS_TOTAL = Counter(
    "http_requests_total",
    "Total HTTP requests",
    ["method", "endpoint", "status"],
)

# 请求延迟（按 method/endpoint 维度）
HTTP_REQUEST_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "endpoint"],
    buckets=(0.01, 0.05, 0.1, 0.5, 1.0, 2.0, 5.0, 10.0),
)

# 错误计数（按 endpoint 维度）
HTTP_ERRORS_TOTAL = Counter(
    "http_errors_total",
    "Total HTTP errors (5xx)",
    ["endpoint"],
)

# ===== 业务指标 =====

# SQL 生成计数（按 status 维度：success/error）
SQL_GENERATION_TOTAL = Counter(
    "sql_generation_total",
    "Total SQL generation",
    ["status"],
)

# SQL 执行计数（按 status 维度：success/error）
SQL_EXECUTION_TOTAL = Counter(
    "sql_execution_total",
    "Total SQL execution",
    ["status"],
)

SQL_RETRIES_TOTAL = Counter("sql_retries_total", "SQL regeneration retry attempts")
SQL_POLICY_REJECTIONS_TOTAL = Counter("sql_policy_rejections_total", "SQL policy rejections")
# Step 2.3：governed 覆盖率可观测（审计修复：sql_source 写进 trace 但无聚合统计）
SQL_SOURCE_TOTAL = Counter("sql_source_total", "SQL source distribution (verified/governed/llm)", labelnames=["source"])
QUERY_ROWS = Histogram("query_result_rows", "Rows returned by analytical queries", buckets=(0, 1, 10, 50, 100, 500, 1000))

# 活跃用户数（Gauge）
from prometheus_client import Gauge

ACTIVE_USERS = Gauge(
    "sql_query_active_users",
    "Number of active users (last 5 min)",
)

# 缓存命中率（Gauge）
CACHE_HIT_RATE = Gauge(
    "sql_query_cache_hit_rate",
    "Semantic cache hit rate (0-1)",
)


def record_sql_generation(status: str = "success"):
    """记录 SQL 生成（status: success/error）。"""
    SQL_GENERATION_TOTAL.labels(status=status).inc()


def record_sql_execution(status: str = "success"):
    """记录 SQL 执行（status: success/error）。"""
    SQL_EXECUTION_TOTAL.labels(status=status).inc()


def record_query(rows: int, retries: int = 0):
    QUERY_ROWS.observe(max(0, rows))
    if retries > 0:
        SQL_RETRIES_TOTAL.inc(retries)


def record_policy_rejection():
    SQL_POLICY_REJECTIONS_TOTAL.inc()


def metrics_response():
    """Prometheus metrics 响应（/metrics 端点用）。

    Returns:
        (content, content_type) 元组
    """
    return generate_latest(), CONTENT_TYPE_LATEST
