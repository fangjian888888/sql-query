"""LLM 语义规划（Semantic-Layer-Mediated Agent 的 SMQ 层）。

依据：Semantic-Layer-Mediated Agent（2025）——LLM 不直接写 SQL，而是推理
语义层（指标/维度），确定性引擎（query_compiler）编译成方言正确的 SQL。
Spider2-snow 94.15% EX。

本项目落地：LLM 看语义层定义（指标/维度），输出 plan（metrics/dimensions/grain），
走 build_aggregation_recipe → compile_recipe 编译——LLM 只管业务语义，
SQL 方言细节交给编译器。
"""
from __future__ import annotations

import json
import re
from typing import Any


def _semantic_catalog_text(model: dict[str, Any]) -> str:
    """语义层定义文本：指标（name/display_name/definition）+ 维度（name/display_name/column）。"""
    lines = ["## 语义层指标（只能用以下指标）"]
    for metric in model.get("metrics", []):
        lines.append(
            f"- {metric.get('name')}（{metric.get('display_name', metric.get('name'))}）："
            f"{metric.get('definition', '')}；表达式 {metric.get('expression', '')}"
        )
    lines.append("\n## 语义层维度（只能用以下维度）")
    for dim in model.get("dimensions", []):
        line = f"- {dim.get('name')}（{dim.get('display_name', dim.get('name'))}）：{dim.get('column', '')}"
        if dim.get("global_key"):
            line += f"（MDM 全局键：{dim.get('key', '')}）"
        lines.append(line)
    return "\n".join(lines)


def build_semantic_plan(question: str, model: dict[str, Any], config: dict) -> dict[str, Any] | None:
    """LLM 推理语义层：输出 plan（metrics/dimensions/grain），供 recipe 编译。

    Returns: plan dict（与 query_plan.build_query_plan 同结构）或 None（解析失败）。
    """
    from src.sql_generation import call_omlx

    prompt = (
        "你是语义层推理专家。下面是语义层定义（指标和维度）。请把用户问题推理为语义计划：\n\n"
        f"{_semantic_catalog_text(model)}\n\n"
        f"## 用户问题\n{question}\n\n"
        "输出 JSON（只输出 JSON，不要解释）：\n"
        '{"metrics": [{"name": "<指标名>"}], "dimensions": [{"name": "<维度名>"}], '
        '"grain": "month|week|quarter|year|null", "filters": []}\n'
        "要求：\n"
        "- metrics/dimensions 的 name 必须来自上面的语义层定义，不得编造\n"
        "- grain 只在问题明确要求按月/按周/按季度/按年聚合时填写，否则 null\n"
        "- 问题涉及的时间过滤（如\"上个月\"\"今年\"）不要写进 filters，编译器会处理"
    )
    response = call_omlx(prompt, config, max_tokens=1000)
    match = re.search(r"\{.*\}", response, re.DOTALL)
    if not match:
        return None
    try:
        plan = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None

    # 校验：name 必须在语义模型里
    metric_names = {m.get("name") for m in model.get("metrics", [])}
    dim_names = {d.get("name") for d in model.get("dimensions", [])}
    metrics = [{"name": m["name"]} for m in plan.get("metrics", []) if isinstance(m, dict) and m.get("name") in metric_names]
    dimensions = [{"name": d["name"]} for d in plan.get("dimensions", []) if isinstance(d, dict) and d.get("name") in dim_names]
    if not metrics:
        return None
    grain = plan.get("grain")
    if grain not in ("month", "week", "quarter", "year", None):
        grain = None
    return {
        "datasource": {"value": model.get("datasource", "practice"), "status": "resolved"},
        "metrics": metrics,
        "dimensions": dimensions,
        "grain": grain,
        "filters": [],
        "ambiguities": [],
    }


def try_semantic_plan_sql(
    question: str,
    datasource: str | None,
    config: dict,
    store: Any = None,
    user_id: int | None = None,
) -> dict[str, Any] | None:
    """LLM 语义规划链路：LLM 推理语义层 → recipe → 编译 SQL。

    Returns: {'sql', 'recipe', 'signature', 'join_type'} 或 None（兜底 LLM 直接生成）。
    """
    from src.approval_store import ApprovalStore
    from src.knowledge_retrieval import load_semantic_layer
    from src.query_compiler import compile_recipe
    from src.query_recipe import build_aggregation_recipe

    datasource = datasource or "practice"
    model = load_semantic_layer(datasource=datasource)
    if not model or model.get("status") == "missing":
        return None

    plan = build_semantic_plan(question, model, config)
    if not plan:
        return None

    recipe = build_aggregation_recipe(plan, model)
    if recipe.get("blockers"):
        return None

    store = store or ApprovalStore()
    approved = store.approved_metrics(datasource)
    compiled = compile_recipe(
        recipe, model, config=config,
        approval_check=lambda ds, name: name in approved,
    )
    if not compiled.get("sql"):
        return None
    return {"sql": compiled["sql"], "recipe": recipe, "signature": compiled.get("signature"), "join_type": compiled.get("join_type")}
