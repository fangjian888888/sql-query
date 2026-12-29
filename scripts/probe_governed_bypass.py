#!/usr/bin/env python3
"""governed 覆盖率 bypass 原因插桩统计。

复刻 try_governed_sql 的门序，统计每种 bypass 原因的题目数。
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from src.config import load_config
from src.governed_answer import _BYPASS_AMBIGUITIES
from src.query_plan import build_query_plan
from src.query_recipe import build_aggregation_recipe
from src.approval_store import ApprovalStore
from src.knowledge_retrieval import load_semantic_layer
from src.term_coverage import build_registry, find_unregistered_nouns, find_unresolved_group_anchors
from src.knowledge_retrieval import load_terms
from src.temporal_parse import has_temporal_expression, parse_temporal_range


def main():
    config = load_config()
    with open(_ROOT / "tests" / "eval_set.json", encoding="utf-8") as f:
        eval_set = json.load(f)

    model = load_semantic_layer(datasource="practice")
    store = ApprovalStore()
    approved = store.approved_metrics("practice", str(model.get("version", "unknown")))
    print(f"语义模型版本: {model.get('version')}，已审批指标: {sorted(approved)}")
    print(f"模型指标: {[m.get('name') for m in model.get('metrics', [])]}")
    print()

    reasons: Counter = Counter()
    passed = 0
    details: dict[str, list] = {}

    for q in eval_set["questions"]:
        if "golden_sql" not in q:
            continue
        question = q["question"]
        reason = None

        plan = build_query_plan(question, datasource="practice")
        if any(item.get("type") in _BYPASS_AMBIGUITIES for item in plan.get("ambiguities", [])):
            amb = [item.get("type") for item in plan.get("ambiguities", []) if item.get("type") in _BYPASS_AMBIGUITIES]
            reason = f"ambiguity:{amb[0]}"
        elif not plan.get("metrics"):
            reason = "no_metrics"
        elif plan.get("grain"):
            metric_contracts = {m.get("name"): m for m in model.get("metrics", [])}
            grain_metric_names = [r.get("name") for r in plan.get("metrics", [])]
            if not all(metric_contracts.get(n, {}).get("time_dimension") for n in grain_metric_names):
                reason = "grain_no_time_dimension"
        else:
            registry = build_registry(model, load_terms())
            if find_unregistered_nouns(question, registry):
                reason = "unregistered_noun"
            else:
                unresolved_anchors = find_unresolved_group_anchors(question, plan.get("dimensions", []))
                if plan.get("grain") and unresolved_anchors:
                    _grain_units = {"month": "月", "week": "周", "quarter": "季", "year": "年"}
                    _unit = _grain_units.get(plan["grain"], "")
                    if _unit:
                        unresolved_anchors = [u for u in unresolved_anchors if not u.startswith(_unit)]
                if unresolved_anchors:
                    reason = "unresolved_anchor"
                elif parse_temporal_range(question) is None and has_temporal_expression(question):
                    reason = "temporal_unparseable"
                else:
                    recipe = build_aggregation_recipe(plan, model)
                    if recipe.get("blockers"):
                        reason = f"recipe_blockers:{recipe['blockers']}"
                    else:
                        metric_names = [fact.get("metric") for fact in recipe.get("facts", [])]
                        if not metric_names or any(metric not in approved for metric in metric_names):
                            reason = f"metric_not_approved:{metric_names}"
                        elif len(recipe.get("facts", [])) > 1:
                            reason = "multi_fact_no_join_choice"
                        else:
                            reason = None  # 通过

        if reason:
            reasons[reason] += 1
            details.setdefault(reason, []).append((q["id"], question))
        else:
            passed += 1

    total = passed + sum(reasons.values())
    print(f"governed 放行: {passed}/{total} = {passed/total:.1%}")
    print(f"\nbypass 原因分布:")
    for reason, count in reasons.most_common():
        print(f"  {reason}: {count} 条")
        for bid, bq in details[reason][:5]:
            print(f"    [{bid}] {bq[:40]}")


if __name__ == "__main__":
    main()
