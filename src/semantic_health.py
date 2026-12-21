"""Aggregated semantic-model health report; read-only and approval-oriented.

Combines the three governance layers into one verdict:
- structural gate (catalog completeness, source boundaries, duplicates);
- physical mapping (tables/columns against a read-only schema snapshot);
- observed cardinality (snapshot evidence, never treated as a constraint).

The verdict gates entry into metric approval, not execution. `ready_for_review`
means "structurally eligible for human review", never "correct" or "approved".
"""
from __future__ import annotations

from typing import Any

from src.semantic_validation import (
    validate_relationship_cardinality,
    validate_semantic_model,
    validate_semantic_schema,
)

# Structural defects that make approval impossible regardless of data state.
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
    "unresolved_expression",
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
        per_metric.append({
            "name": metric.get("name"),
            "verification_status": metric.get("verification_status"),
            "fact_table": metric.get("fact_table"),
            "blocking_count": len(metric_blocking),
            "blocking_codes": sorted({issue["code"] for issue in metric_blocking}),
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
    }
