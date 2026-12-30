"""Deterministic, inspectable query-intent plan extraction and safety checks.

The plan is not SQL and does not prove business correctness. It resolves only
explicit catalog terms and refuses to treat unresolved grain/join semantics as
safe execution instructions.
"""
from __future__ import annotations

import re
from collections import deque
from typing import Any

from src.knowledge_retrieval import load_semantic_layer

_TOP_N = re.compile(r"(?:前\s*(\d+)|top\s*(\d+))", re.IGNORECASE)
_MONTH = re.compile(r"(?P<year>20\d{2})年(?P<month>0?[1-9]|1[0-2])月")
_YEAR = re.compile(r"(?P<year>20\d{2})年")


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    return []


def _matches(question: str, item: dict, fields: tuple[str, ...]) -> list[str]:
    terms = {term for field in fields for term in _strings(item.get(field))}
    return [term for term in sorted(terms, key=len, reverse=True) if term.casefold() in question.casefold()]


def _table(column: str | None) -> str | None:
    return column.split(".", 1)[0] if isinstance(column, str) and "." in column else None


def _relation_path(source: str, target: str, relationships: list[dict], datasource: str | None) -> list[dict] | None:
    """Find a shortest catalog relationship path; ambiguous paths remain unresolved."""
    graph = {}
    for rel in relationships:
        if not datasource or rel.get('datasource') != datasource:
            continue
        left, right = _table(rel.get('from')), _table(rel.get('to'))
        if left and right:
            graph.setdefault(left, []).append((right, rel))
            graph.setdefault(right, []).append((left, rel))
    # Count equal-length alternatives before expanding the next BFS layer.
    queue = deque([source])
    distance, count, paths = {source: 0}, {source: 1}, {source: []}
    while queue:
        node = queue.popleft()
        if node == target:
            return paths[node] if count[node] == 1 else None
        for neighbour, rel in graph.get(node, []):
            depth = distance[node] + 1
            if neighbour not in distance:
                distance[neighbour] = depth
                count[neighbour] = count[node]
                paths[neighbour] = [*paths[node], dict(relationship=rel, traverse_from=node, traverse_to=neighbour)]
                queue.append(neighbour)
            elif depth == distance[neighbour]:
                count[neighbour] += count[node]
    return None


def _grain_findings(metric: dict, dimension: dict, path: list[dict]) -> list[dict]:
    findings = []
    metric_grain = metric.get("grain")
    dimension_table = dimension.get("table")
    fact_table = metric.get("fact_table")
    if not metric_grain or not fact_table:
        findings.append({"type": "unknown_metric_grain", "metric": metric.get("name")})
        return findings
    if dimension_table == fact_table:
        return findings
    for step in path:
        relationship = step["relationship"]
        cardinality = relationship.get("type")
        forward = step["traverse_from"] == _table(relationship.get("from"))
        safe = cardinality == "one_to_one" or (cardinality == "many_to_one" if forward else cardinality == "one_to_many")
        if not safe:
            findings.append({
                "type": "fanout_risk",
                "metric": metric.get("name"),
                "relationship": relationship.get("name"),
                "cardinality": cardinality,
                "traversal": f"{step['traverse_from']}->{step['traverse_to']}",
                "message": "该遍历方向可能扩增指标事实行；需预聚合/半连接或确认聚合语义，不能直接 SUM 原粒度指标。",
            })
    return findings


def build_query_plan(question: str, datasource: str | None = None, model: dict | None = None) -> dict:
    """Resolve question phrases to a conservative semantic plan (not executable SQL)."""
    # The catalog is selected by the datasource, never by hard-coded question words.
    semantic = model if model is not None else load_semantic_layer(datasource=datasource)
    metric_catalog, dimension_catalog = {}, {}
    metrics, dimensions = [], []
    for metric in semantic.get("metrics", []):
        hits = _matches(question, metric, ("display_name", "name", "synonyms", "aliases"))
        if hits:
            metric_catalog[metric.get("name")] = metric
            metrics.append({"name": metric.get("name"), "matched_terms": hits})
    for dimension in semantic.get("dimensions", []):
        hits = _matches(question, dimension, ("display_name", "name", "synonyms", "aliases"))
        if hits:
            dimension_catalog[dimension.get("name")] = dimension
            dimensions.append({"name": dimension.get("name"), "matched_terms": hits})

    # Suppress embedded terms only when they have no independent occurrence.
    # 去重只在同类型内进行（metrics 内部 / dimensions 内部）：指标 alias 包含维度
    # 词（如「各品类的销售额」含「品类」）时，维度命中不应被抑制。
    for refs in (metrics, dimensions):
        terms = {term for ref in refs for term in ref['matched_terms']}
        for ref in refs:
            kept = []
            for term in ref['matched_terms']:
                rest = question.casefold()
                for longer in sorted(terms, key=len, reverse=True):
                    if term != longer and term.casefold() in longer.casefold():
                        rest = rest.replace(longer.casefold(), ' ')
                if term.casefold() in rest:
                    kept.append(term)
            ref['matched_terms'] = kept
        refs[:] = [ref for ref in refs if ref['matched_terms']]

    month_match = _MONTH.search(question)
    year_match = _YEAR.search(question)
    time_range = ({"year": int(month_match.group("year")), "month": int(month_match.group("month"))} if month_match else
                  {"year": int(year_match.group("year"))} if year_match else None)
    top_match = _TOP_N.search(question)
    top_n = int(top_match.group(1) or top_match.group(2)) if top_match else None

    sort_direction = None
    if re.search(r"最低|最少|最小|倒数|升序", question):
        sort_direction = "asc"
    elif re.search(r"最高|最多|最大|top|降序", question, re.IGNORECASE):
        sort_direction = "desc"
    # "排名" alone does not say whether high or low values rank first.

    ambiguities: list[dict[str, Any]] = []
    if len(metrics) > 1:
        ambiguities.append({"type": "multiple_metrics", "candidates": [m["name"] for m in metrics]})
    if not metrics:
        ambiguities.append({"type": "unresolved_metric"})

    metric = metric_catalog.get(metrics[0]["name"]) if len(metrics) == 1 else None
    selected = [metric_catalog[ref['name']] for ref in metrics]
    sources = {m.get('datasource') for m in selected}
    metric_source = next(iter(sources)) if len(sources) == 1 else None
    if len(sources) > 1:
        ambiguities.append({'type': 'cross_datasource_metrics'})
    resolved_source = datasource or metric_source
    source_status = "explicit" if datasource else "catalog_inferred" if metric_source else "unresolved"
    if datasource and metric_source and datasource != metric_source:
        ambiguities.append({"type": "datasource_metric_conflict", "requested": datasource, "metric_datasource": metric_source})

    join_paths, grain_findings = [], []
    facts = {m.get('fact_table') for m in selected}
    if len(facts) > 1 and metric_source:
        grain_findings.append({'type': 'multi_fact_fanout', 'facts': sorted(filter(None, facts)),
                               'message': '按共同维度分别聚合各事实表，再连接汇总结果。'})
    for current in selected:
        allowed = current.get('allowed_dimensions')
        for dimension_ref in dimensions:
            dimension = dimension_catalog[dimension_ref["name"]]
            # 维度不在指标 allowed_dimensions 内：
            # 同词命中多个维度（歧义词，如「城市」→ city/customer_city）→ 静默跳过、用允许维度消歧；
            # 唯一命中则必须标记 incompatible_dimension——静默丢维度会把「按X分组」退化成全量总数。
            if allowed is not None and dimension_ref["name"] not in allowed:
                siblings = [d["name"] for d in dimensions
                            if d["name"] != dimension_ref["name"]
                            and set(d["matched_terms"]) & set(dimension_ref["matched_terms"])]
                if not siblings:
                    ambiguities.append({"type": "incompatible_dimension",
                                        "metric": current.get("name"), "dimension": dimension_ref["name"]})
                continue
            if current.get("datasource") and dimension.get("datasource") and current.get("datasource") != dimension["datasource"]:
                ambiguities.append({"type": "cross_datasource_dimension", "metric_datasource": current.get("datasource"), "dimension": dimension_ref["name"], "dimension_datasource": dimension["datasource"]})
            target = dimension.get("table")
            fact = current.get("fact_table")
            if fact and target and fact != target:
                path = _relation_path(fact, target, semantic.get("relationships", []), current.get("datasource"))
                if path is None:
                    ambiguities.append({"type": "missing_or_ambiguous_relationship_path", "from": fact, "to": target})
                else:
                    join_paths.append({"metric": current.get("name"), "dimension": dimension_ref["name"], "tables": [fact, *[step["traverse_to"] for step in path]], "relationships": [step["relationship"].get("name") for step in path]})
                    grain_findings.extend(_grain_findings(current, dimension, path))

    if "排名" in question and sort_direction is None:
        ambiguities.append({"type": "ranking_direction_unspecified", "message": "请明确按高到低还是低到高；若业务默认降序，需在语义契约中显式配置。"})
    # Step 2.4 审计修复：compiler 已支持 ORDER BY/LIMIT，移除 ranking_order_not_supported bypass。
    # 排序方向明确时（最高/最低/升序/降序）治理链路可编译带 ORDER BY 的 SQL。
    ambiguities.extend(grain_findings)

    return {
        "question": question,
        "datasource": {"value": resolved_source, "status": source_status},
        "metrics": metrics,
        "dimensions": dimensions,
        "time": time_range,
        "filters": [],
        "grain": (
            "month" if any(term in question for term in ("每月", "按月", "月度", "各月", "每个月", "逐月", "分月", "各个月"))
            else "week" if any(term in question for term in ("每周", "按周", "各周", "每个周", "逐周", "分周"))
            else "quarter" if any(term in question for term in ("每季度", "按季度", "各季度", "分季度", "逐季度"))
            else "year" if any(term in question for term in ("每年", "按年", "各年", "每一年", "逐年", "分年"))
            else None
        ),
        "top_n": top_n,
        "sort_direction": sort_direction,
        "join_paths": join_paths,
        "grain_findings": grain_findings,
        "ambiguities": ambiguities,
        "status": "needs_clarification" if ambiguities else "parsed",
        "metric_verification": metric.get("verification_status") if metric else None,
        # Lexical planning cannot certify filter completeness or SQL equivalence.
        "trusted_for_execution": False,
        "semantic_version": semantic.get("version", "unknown"),
    }


def derive_drill_level(dimension_name: str, model: dict[str, Any]) -> str | None:
    """文章启示吸收 Phase 2.1：从 hierarchy 声明推导 drill 下一层级（泛化，不硬编码）。

    返回 dimension_name 的子维度名（hierarchy.parent == dimension_name 的维度）。
    例：region → city → store（city.parent=region、store.parent=city）。
    无子维度（最细粒度）或未声明 hierarchy → None（drill 回退 LLM 路径兑底）。

    鲁棒：model/dimension_name 非法或 hierarchy 畸形 → None（不崩溃）。
    """
    if not dimension_name or not isinstance(model, dict):
        return None
    for dim in model.get("dimensions", []):
        if not isinstance(dim, dict):
            continue
        h = dim.get("hierarchy")
        if isinstance(h, dict) and h.get("parent") == dimension_name:
            child = dim.get("name")
            if isinstance(child, str) and child:
                return child
    return None
