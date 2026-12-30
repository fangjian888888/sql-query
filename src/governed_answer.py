"""Governed answer path: try the semantic pipeline before falling back to LLM SQL.

The governed path never bypasses execution controls: its SQL goes through the
same readonly policy, permission transform, retry and audit as LLM-generated
SQL. It only replaces the *generation* step when every gate passes:

- the datasource has a semantic catalog (by naming convention);
- the plan resolves metrics/dimensions without ambiguity or ambiguity that
  would require guessing;
- the recipe is blocker-free;
- every metric is approved in the approval store;
- multi-fact shapes have an approved join choice for their exact signature.

Any failure returns None and the caller keeps the existing LLM path — the
governed path is an upgrade, never a dependency. Approval records are the
rollout switch: with an empty store, every question is bypassed.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from src.approval_store import ApprovalStore, recipe_signature
from src.query_compiler import compile_recipe
from src.query_plan import build_query_plan
from src.query_recipe import build_aggregation_recipe

logger = logging.getLogger("sql-query.governed")

# Ambiguities that mean the plan would have to guess; any of them bypasses.
_BYPASS_AMBIGUITIES = {
    "unresolved_metric",
    "datasource_metric_conflict",
    "cross_datasource_metrics",
    "cross_datasource_dimension",
    "missing_or_ambiguous_relationship_path",
    "unknown_metric_grain",
    # The question asks for a ranking but the direction is unspecified; the
    # governed compiler does not emit ORDER BY, so a full unsorted result
    # would not answer the question.
    "ranking_direction_unspecified",
    # Step 2.4：ranking_order_not_supported 已移除（compiler 现支持 ORDER BY/LIMIT）
}

# Top-N / ranking-limit requests: the governed compiler has no LIMIT support.
# Detecting and bypassing keeps the boundary explicit instead of returning a
# full result that silently ignores the "前五/TOP N" constraint.
_TOP_N_PATTERN = re.compile(r"前\s*[0-9一二两三四五六七八九十]+名?|top\s*[0-9]+|倒数\s*[0-9一二两三四五六七八九十]+名?", re.IGNORECASE)


def try_governed_sql(
    question: str,
    datasource: str | None,
    config: dict,
    store: ApprovalStore | None = None,
    conversation_context: dict | None = None,
    today: Any = None,
    user_id: int | None = None,
) -> dict[str, Any] | None:
    """Return {'sql', 'recipe', 'signature', 'join_type'} or None to bypass.

    today: injectable clock for reproducible evaluation; None means real today.
    """
    try:
        if conversation_context:
            # Follow-up questions ("那上个月呢") need the prior turn to be
            # interpretable; the governed parser must not guess.
            return None
        datasource = datasource or "practice"
        model = None
        from src.knowledge_retrieval import load_semantic_layer

        model = load_semantic_layer(datasource=datasource)
        if not model or model.get("status") == "missing":
            return None

        plan = build_query_plan(question, datasource=datasource)
        if any(item.get("type") in _BYPASS_AMBIGUITIES for item in plan.get("ambiguities", [])):
            return None
        if not plan.get("metrics"):
            return None
        # 文章启示吸收 Phase 1：时间粒度聚合（按月/每月/各月...）——
        # 指标有 time_dimension 契约时不再 bypass，由 recipe.time_grain + compiler
        # 确定性展开（time_dim_expr 多方言）；无契约仍 bypass 兑底（LLM 路径）。
        if plan.get("grain"):
            metric_contracts = {m.get("name"): m for m in model.get("metrics", [])}
            grain_metric_names = [r.get("name") for r in plan.get("metrics", [])]
            if not all(metric_contracts.get(n, {}).get("time_dimension") for n in grain_metric_names):
                return None
        # Step 2.4 审计修复：compiler 已支持 LIMIT，移除 Top-N bypass。
        # plan.top_n 已经 query_plan 提取并经 recipe.limit 传入 compiler。

        # The governed path may only answer questions it can fully explain in
        # registered vocabulary. A leftover business noun (neither metric, nor
        # dimension, nor time expression) means the question asks something the
        # model cannot name — silently ignoring it would answer the wrong thing.
        from src.term_coverage import build_registry, find_unregistered_nouns
        from src.knowledge_retrieval import load_terms

        registry = build_registry(model, load_terms())
        if find_unregistered_nouns(question, registry):
            return None

        from src.term_coverage import find_unresolved_group_anchors

        unresolved_anchors = find_unresolved_group_anchors(question, plan.get("dimensions", []))
        # 文章启示吸收 Phase 1：grain 词（每月/各月/按周...）是时间粒度，
        # 由 recipe.time_grain + compiler 确定性处理，非维度锚点。
        # 过滤当前 grain 对应的锚点，避免误报（泛化：grain→时间单位映射）。
        if plan.get("grain") and unresolved_anchors:
            _grain_units = {"month": "月", "week": "周", "quarter": "季", "year": "年"}
            _unit = _grain_units.get(plan["grain"], "")
            if _unit:
                unresolved_anchors = [u for u in unresolved_anchors if not u.startswith(_unit)]
        if unresolved_anchors:
            # A 按/各/每 anchor that resolved to no dimension: the governed
            # path would silently drop the requested grouping.
            return None

        # Time constraints must be applied by the governed path or not at all:
        # a question that names a period can never be answered by a filter-less
        # query. Unparseable or multi-period questions bypass to the LLM path.
        from src.temporal_parse import has_temporal_expression, parse_temporal_range

        user_filters: list[dict[str, Any]] = []
        temporal = parse_temporal_range(question, today=today)
        if temporal:
            temporal_dims = [item for item in model.get("dimensions", []) if item.get("temporal")]
            usable = None
            if len(temporal_dims) == 1:
                usable = temporal_dims[0]
            elif temporal_dims:
                named = [item for item in temporal_dims if item.get("display_name") in question or item.get("name") in question]
                usable = named[0] if len(named) == 1 else None
            if usable is None or not isinstance(usable.get("column"), str) or "(" in usable["column"]:
                return None
            user_filters = [
                {"dimension": usable["name"], "op": ">=", "value": temporal["start"]},
                {"dimension": usable["name"], "op": "<", "value": temporal["end_exclusive"]},
            ]
        elif has_temporal_expression(question):
            # Time mentioned but not safely parseable (bare month, mixed spans):
            # dropping the constraint would produce a wrong answer, so bypass.
            return None

        recipe = build_aggregation_recipe(plan, model)
        if recipe.get("blockers"):
            return None

        store = store or ApprovalStore()
        # Step 2.1 审计修复：运行时校验模型版本（旧版不传版本→审批与模型脱钩）
        _current_version = str(model.get("version", "unknown"))
        approved = store.approved_metrics(datasource, _current_version)
        metric_names = [fact.get("metric") for fact in recipe.get("facts", [])]
        if not metric_names or any(metric not in approved for metric in metric_names):
            return None

        join_type = None
        signature = None
        if len(recipe.get("facts", [])) > 1:
            signature = recipe_signature(recipe)
            choice = store.latest_join_choice(datasource, signature)
            if not choice:
                return None
            join_type = choice["join_type"]

        # business 角色：编译时把范围谓词注入每个事实 CTE（scope_columns 声明驱动）。
        scope = None
        if user_id is not None:
            from src import admin_auth
            from src.user_scopes import resolve_scope

            user = admin_auth.get_user(user_id)
            if user and user.get("role") == "business":
                scope = resolve_scope(user_id)
                if not scope["stores"] and not scope["regions"]:
                    return None
        compiled = compile_recipe(
            recipe, model, join_type=join_type, config=config,
            approval_check=lambda ds, metric: metric in approved,
            user_filters=user_filters or None,
            scope=scope,
        )
        if not compiled.get("ok"):
            return None
        return {
            "sql": compiled.get("policy_sql") or compiled.get("sql"),
            "recipe": recipe,
            "signature": signature,
            "join_type": join_type,
            "strategy": recipe.get("strategy"),
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("governed path failed; falling back", extra={"extra_fields": {"error": str(exc)}})
        return None
