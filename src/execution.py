"""执行校验 + 自纠错（阶段 1.3 / 2.1）。

职责：
- 阶段 1.3：连 MySQL 执行 SQL → 返回结果（DictCursor，便于呈现层/Web 层）
- 阶段 2.1：自纠错——SQL 错误喂回 LLM 重试 1-2 次（待实现）
- 权限钩子预留（阶段 1.4）：查询时注入 WHERE 的钩子（先不启用）
"""
from __future__ import annotations

from collections.abc import Callable
import datetime
import threading
from decimal import Decimal

import pymysql

# 最近一次 execute_sql 是否把聚合查询截断在行数上限（供响应层提示「部分合计」）。
# 同线程同调用链内紧随其后读取，threading.local 足够。
_last_aggregate_clamp = threading.local()


def last_aggregate_clamp() -> bool:
    return bool(getattr(_last_aggregate_clamp, "value", False))


def execute_sql(sql: str, config: dict, max_rows: int | None = None) -> list[dict]:
    """执行 SQL → 结果（list[dict]）。

    Decimal/date 转 JSON 可序列化类型，便于呈现层和 Web 层直接使用。
    P2-1：用数据库抽象层（get_connection），支持 MySQL/PostgreSQL。
    """
    from src.db import get_connection
    from src.sql_policy import aggregate_clamped, enforce_row_limit

    try:
        effective_max = max_rows or int(config.get("sql_policy", {}).get("max_rows", 1000))
        _last_aggregate_clamp.value = aggregate_clamped(sql, config, effective_max)
        sql = enforce_row_limit(sql, config, max_rows=effective_max)
    except Exception:
        try:
            from src.metrics import record_policy_rejection
            record_policy_rejection()
        except Exception:
            pass
        raise
    db_type = config["database"].get("db_type", "mysql")
    # 游标类按方言分发：MySQL→DictCursor，PG/金仓→RealDictCursor，
    # Oracle/达梦→默认元组游标（dict_cursor_class 返回 None），结果按 description 转 dict。
    from src.sql_dialect import dict_cursor_class

    cursor_cls = dict_cursor_class(db_type)
    conn = get_connection(config, cursor_class=cursor_cls) if cursor_cls is not None else get_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            rows = cur.fetchall()
            if rows and isinstance(rows[0], dict):
                return [_row_to_dict(row) for row in rows]
            cols = [d[0] for d in cur.description] if cur.description else []
            return [_row_to_dict(dict(zip(cols, row))) for row in rows]
    finally:
        conn.close()


def _row_to_dict(row: dict) -> dict:
    """Decimal/date → JSON 可序列化类型。"""
    out = {}
    for k, v in row.items():
        if isinstance(v, Decimal):
            out[k] = float(v)
        elif isinstance(v, (datetime.datetime, datetime.date)):
            out[k] = str(v)
        else:
            out[k] = v
    return out


def _is_non_retryable(exc: BaseException) -> bool:
    """判断错误是否属于「重新生成 SQL 也修不好」的类别。

    连接中断 / 握手失败 / 驱动状态错误 / 超时属于基础设施问题，与 SQL 语义无关，
    重试只会重复消耗模型调用。SQL 语义类错误（表不存在、列名错、语法错）才是
    自纠错的目标，保持重试。
    """
    try:
        import pymysql

        if isinstance(exc, (pymysql.err.InterfaceError, pymysql.err.NotSupportedError)):
            return True
        if isinstance(exc, pymysql.err.OperationalError):
            # errno >= 2000 是客户端/连接类错误（CR_*：断连 2013、无法连接 2003、握手失败）——
            # 重生成 SQL 无用；< 2000 是服务端语义错误（如 1054 Unknown column）——正是自纠错目标。
            # 旧逻辑把整类 OperationalError 当连接问题，导致最常见的列名错从不重试。
            code = exc.args[0] if exc.args else None
            return not isinstance(code, int) or code >= 2000
    except ImportError:  # pragma: no cover - pymysql 是硬依赖，仅防御
        pass
    return isinstance(exc, (TimeoutError, ConnectionError))


def execute_with_retry(
    sql: str, config: dict, question: str, max_retries: int = 2,
    sql_transform: Callable[[str], str] | None = None,
) -> tuple[list[dict], str, int]:
    """执行 SQL + 自纠错（阶段 2.1）。

    SQL 执行错误 → 错误喂回 LLM 重新生成 SQL → 重试（最多 max_retries 次）。
    仍失败才抛错（避免死循环）。连接/超时类错误不重试（见 _is_non_retryable）。

    Returns:
        (results, final_sql, retry_count)
        retry_count = 实际重试次数（0 = 一次成功）
    """
    from src.sql_generation import regenerate_sql_with_error

    current_sql = sql
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            effective_sql = sql_transform(current_sql) if sql_transform else current_sql
            results = execute_sql(effective_sql, config)
            try:
                from src.metrics import record_query
                record_query(len(results), attempt)
            except Exception:
                pass
            # 结果合理性检查：执行成功但结果为空 → 触发一次语义复核重生成
            # （过滤条件过严是常见原因；复核后无论结果如何都返回，不无限重试）
            if not results and attempt == 0:
                try:
                    reviewed_sql = regenerate_sql_with_error(
                        current_sql,
                        "执行成功但结果为空，检查过滤条件是否过严（status/时间范围/连接条件）",
                        question, config,
                    )
                    if reviewed_sql and reviewed_sql != current_sql:
                        reviewed_effective = sql_transform(reviewed_sql) if sql_transform else reviewed_sql
                        reviewed_results = execute_sql(reviewed_effective, config)
                        return reviewed_results, reviewed_effective, attempt + 1
                except Exception:  # noqa: BLE001 — 复核失败不阻断，返回原空结果
                    pass
            return results, effective_sql, attempt
        except Exception as e:  # noqa: BLE001
            last_error = e
            # 权限拒绝是确定性结论：不重试、不重新生成 SQL（避免绕过权限）。
            from src.permissions import PermissionError as _PermErr
            if isinstance(e, _PermErr):
                break
            if attempt >= max_retries or _is_non_retryable(e):
                break
            # 错误喂回 LLM 重新生成 SQL
            current_sql = regenerate_sql_with_error(current_sql, str(e), question, config)
    raise last_error  # type: ignore[misc]
