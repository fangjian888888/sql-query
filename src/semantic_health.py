"""Aggregated semantic-model health report; read-only and approval-oriented.

Combines the three governance layers into one verdict:
- structural gate (catalog completeness, source boundaries, duplicates);
- physical mapping (tables/columns against a read-only schema snapshot);
- observed cardinality (snapshot evidence, never treated as a constraint).

The verdict gates entry into metric approval, not execution. `ready_for_review`
means "structurally eligible for human review", never "correct" or "approved".

运行时入口（接线治理安全网）：
- `runtime_schema_snapshot`: 从真实数据库拉取 schema 快照，转为校验所需形状；
- `runtime_semantic_health`: 语义模型 vs 真实 schema 的运行时体检（带 TTL 缓存）。

语义模型是 per-database 的物理映射，接上新库后映射必然可能失效；
运行时体检把"静默生成错误 SQL"变成"立刻暴露 blocked verdict"。
"""
from __future__ import annotations

import time
from typing import Any

from src.semantic_validation import (
    validate_relationship_cardinality,
    validate_semantic_model,
    validate_semantic_schema,
)

# 运行时体检缓存 TTL（秒）：避免每次 /ask 都拉 schema + 跑校验。
_RUNTIME_TTL_SECONDS = 60.0
_runtime_health_cache: dict[str, tuple[float, dict[str, Any]]] = {}

# Structural defects that make approval impossible regardless of data state.
# 注意分层：物理映射/结构错误 → 停用整个模型（治理链路不可信）；
# UNVERIFIED 表达式 → 仅该指标不可用（治理链路只选 approved 指标，
# 未确认指标天然被排除），不阻断其他指标的正常治理路径。
_BLOCKING_CODES = {
    "metric_contract_missing",
    "metric_policy_missing",
    "unknown_allowed_dimension",
    "dimension_mapping_missing",
    "dimension_table_mismatch",
    "relationship_cardinality_invalid",
    "relationship_mapping_missing",
    "relationship_same_table",
    "catalog_source_mismatch",
    "duplicate_definition",
    "model_datasource_missing",
    "physical_table_missing",
    "physical_column_missing",
    "physical_reference_invalid",
    "schema_snapshot_missing",
    "invalid_sample_limit",
    "relationship_reference_invalid",
    "relationship_schema_unverified",
}


def semantic_health_report(
    model: dict[str, Any],
    schema: dict[str, Any] | None = None,
    connection: Any = None,
    sample_limit: int = 1000,
) -> dict[str, Any]:
    """Aggregate governance checks into a structured, human-reviewable report."""
    static_issues = validate_semantic_model(model)
    schema_issues = (
        validate_semantic_schema(model, schema)
        if schema is not None
        else [{"code": "schema_snapshot_missing", "path": "schema", "message": "未提供 schema 快照；物理映射未验证。"}]
    )
    issues = static_issues + schema_issues
    blocking = [issue for issue in issues if issue["code"] in _BLOCKING_CODES]
    approval_state = [issue for issue in issues if issue["code"] not in _BLOCKING_CODES]

    cardinality: list[dict[str, Any]] = []
    if connection is not None and schema is not None:
        cardinality = validate_relationship_cardinality(model, schema, connection, sample_limit)
    advisory = [item for item in cardinality if item.get("code") == "cardinality_snapshot_mismatch"]
    for probe_error in (item for item in cardinality if item.get("severity") == "error"):
        blocking.append({
            "code": probe_error["code"],
            "path": f"relationships[{probe_error.get('index')}]",
            "message": "基数探测未完成，不能视为已验证。",
        })

    if blocking:
        verdict = "blocked"
    elif advisory:
        verdict = "needs_data_review"
    else:
        verdict = "ready_for_review"

    per_metric = []
    for index, metric in enumerate(model.get("metrics", [])):
        prefix = f"metrics[{index}]."
        metric_blocking = [issue for issue in blocking if issue.get("path", "").startswith(prefix)]
        expression = metric.get("expression")
        # 指标级不可用判定只看客观可判项：UNVERIFIED 表达式（草稿占位）。
        # verification_status 是审批流程的正常状态流转（draft → 审批 → approved），
        # 不能作为 unresolved 依据，否则形成"draft 不能审批、永远 draft"死锁。
        unresolved = isinstance(expression, str) and expression.strip().upper().startswith("UNVERIFIED")
        per_metric.append({
            "name": metric.get("name"),
            "verification_status": metric.get("verification_status"),
            "fact_table": metric.get("fact_table"),
            "blocking_count": len(metric_blocking),
            "blocking_codes": sorted({issue["code"] for issue in metric_blocking}),
            # 指标级不可用：未审批/未确认表达式 → 治理链路不选该指标，但不停用整个模型。
            "unresolved": unresolved,
        })

    return {
        "datasource": model.get("datasource"),
        "model_version": model.get("version"),
        "model_status": model.get("status"),
        "verdict": verdict,
        "blocking": blocking,
        "advisory": advisory,
        "approval_state": approval_state,
        "cardinality": cardinality,
        "metrics": per_metric,
        # 指标级可用性汇总：治理链路应只使用 unresolved=False 的指标。
        "usable_metrics": [m["name"] for m in per_metric if not m["unresolved"] and m["blocking_count"] == 0],
        "unresolved_metrics": [m["name"] for m in per_metric if m["unresolved"]],
    }


# ============================================================
# 运行时入口：真实 schema 快照 + 运行时体检（治理安全网接线）
# ============================================================

def runtime_schema_snapshot(config: dict[str, Any]) -> dict[str, dict[str, list[str]]]:
    """从真实数据库拉取 schema 快照，转为 validate_semantic_schema 所需形状。

    Returns:
        {table_name: {"columns": [column, ...]}}（复用 db.fetch_schema_rows，MySQL/PG 共用）。
    """
    from src.db import fetch_schema_rows

    # 兼容两种 config 形状：完整配置 {database: {...}} 或数据源扁平配置 {...}。
    # （get_datasource / registry 返回扁平 dict，其中的 "database" 键是库名字符串）
    db_config = config.get("database")
    if not (isinstance(db_config, dict) and ({"host", "db_type"} & set(db_config.keys()))):
        if {"host", "db_type"} & set(config.keys()):
            db_config = config
        else:
            raise ValueError("无效的数据库配置形状：既非完整配置也非扁平数据源配置")
    tables, columns = fetch_schema_rows({"database": db_config})
    snapshot = {str(table): {"columns": []} for table in tables}
    for table, column, *_ in columns:
        entry = snapshot.setdefault(str(table), {"columns": []})
        if str(column) not in entry["columns"]:
            entry["columns"].append(str(column))
    return snapshot


def runtime_semantic_health(
    datasource: str,
    config: dict[str, Any],
    with_data_probe: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """运行时语义体检：语义模型 vs 真实数据库 schema（带 TTL 缓存）。

    Args:
        datasource: 数据源名。
        config: 该数据源的完整连接配置。
        with_data_probe: True 时附带真实数据基数探针（重量级，LIMIT 采样）。
        force: True 时绕过 TTL 缓存。

    Returns:
        semantic_health_report 的结构 + verdict ∈ {blocked, needs_data_review,
        ready_for_review, no_model, schema_error}。verdict=blocked 表示语义模型
        的物理映射与真实库不符——治理链路不得信任该模型生成 SQL。
    """
    now = time.monotonic()
    if not force:
        cached = _runtime_health_cache.get(datasource)
        if cached and now - cached[0] < _RUNTIME_TTL_SECONDS:
            return cached[1]

    from src.knowledge_retrieval import load_semantic_layer

    model = load_semantic_layer(datasource=datasource)
    if model.get("status") == "missing" or not model.get("metrics"):
        report: dict[str, Any] = {
            "datasource": datasource,
            "verdict": "no_model",
            "blocking": [],
            "advisory": [{"code": "semantic_model_missing",
                          "message": f"数据源 {datasource} 无语义模型；治理链路不可用，仅 LLM+schema 路径可用。"}],
            "cardinality": [],
        }
        _runtime_health_cache[datasource] = (now, report)
        return report

    try:
        schema = runtime_schema_snapshot(config)
    except Exception as exc:  # noqa: BLE001 — schema 拉取失败不能阻断服务，但要显式暴露。
        report = {
            "datasource": datasource,
            "verdict": "schema_error",
            "blocking": [{"code": "schema_snapshot_failed", "path": "schema",
                          "message": f"真实 schema 快照拉取失败：{type(exc).__name__}: {exc}"}],
            "advisory": [],
            "cardinality": [],
        }
        _runtime_health_cache[datasource] = (now, report)
        return report

    connection = None
    if with_data_probe:
        try:
            from src.db import get_connection
            connection = get_connection(config)
        except Exception:  # noqa: BLE001 — 探针失败降级为无 connection（跳过基数探针）。
            connection = None
    try:
        report = semantic_health_report(model, schema=schema, connection=connection)
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:  # noqa: BLE001
                pass

    _runtime_health_cache[datasource] = (now, report)
    return report


def invalidate_runtime_health_cache(datasource: str | None = None) -> None:
    """语义模型更新或 schema 变更后调用，确保下次体检拿到新鲜结果。"""
    if datasource is None:
        _runtime_health_cache.clear()
    else:
        _runtime_health_cache.pop(datasource, None)


# schema 快照缓存（key = 数据源名；供跨库关系校验等调用方复用，避免每次规划都拉 schema）
_schema_snapshot_cache: dict[str, tuple[float, dict[str, dict[str, list[str]]]]] = {}
_SCHEMA_TTL_SECONDS = 60.0


def cached_schema_snapshot(datasource: str, config: dict[str, Any], force: bool = False) -> dict[str, dict[str, list[str]]]:
    """带 TTL 缓存的真实 schema 快照；拉取失败抛异常（调用方决定 fail 行为）。"""
    now = time.monotonic()
    if not force:
        cached = _schema_snapshot_cache.get(datasource)
        if cached and now - cached[0] < _SCHEMA_TTL_SECONDS:
            return cached[1]
    snapshot = runtime_schema_snapshot(config)
    _schema_snapshot_cache[datasource] = (now, snapshot)
    return snapshot
