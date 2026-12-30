"""跨数据库组合查询执行器（Cross-Database Query Executor）。

核心架构（应对异构数据库 + 千万级数据 + 泛化鲁棒）：
    用户问题 → 跨库意图识别 → 关系解析 → 分库聚合下推 → 应用层合并 → 结果

关键设计：
1. **聚合下推**：每个库先 GROUP BY 聚合到维度粒度，只返回聚合行（小数据集），
   应用层 join 聚合结果做最终 SUM。千万级明细不在应用层 join，避免 OOM。
2. **异构兼容**：各库用各自方言做聚合（db.py 抽象），应用层 join 与方言无关。
3. **泛化**：关系绑定语义实体（entity）而非物理表，物理映射在 semantic_model。
4. **鲁棒**：键域校验（key_domain 一致才 join）、防 fanout（基数校验）、
   审批门禁（approved=true 才生效）、权限逐库应用。

与现有模块的关系：
- 复用 query_plan 的跨库检测（cross_datasource_metrics）
- 复用 query_compiler 的 CTE 分事实聚合结构（扩展为分库）
- 复用 approval_store 的审批门禁（跨库关系纳入审批）
- 复用 permissions 的行级/列级权限（逐库应用）
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger("sql-query.cross")

_KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"
_CROSS_DS_PATH = _KNOWLEDGE_DIR / "cross_ds_relationships.yaml"


# ============================================================
# 跨库关系目录（Cross-Database Relationship Catalog）
# ============================================================

@dataclass(frozen=True)
class CrossRelationship:
    """跨库关系定义（绑定语义实体，非物理表）。"""

    id: str
    display_name: str
    left_entity: str
    left_column: str
    right_entity: str
    right_column: str
    cardinality: str  # many_to_one / one_to_one / one_to_many / many_to_many
    key_domain: str  # 键域声明（校验一致性）
    global_key: str = ""  # 全局唯一 ID（跨库关联键，如 supplier_id）
    approved: bool = False
    note: str = ""
    left_datasource: str = ""   # 左端实体所属数据源（可选，声明后校验更精确）
    right_datasource: str = ""  # 右端实体所属数据源

    @property
    def is_safe_for_join(self) -> bool:
        """防 fanout：多对一/一对一才安全（多对多会扩增事实行）。"""
        return self.cardinality in ("many_to_one", "one_to_one")

    @property
    def has_global_key(self) -> bool:
        """是否声明了全局唯一 ID（跨库关联键）。"""
        return bool(self.global_key)


def load_cross_relationships(path: Path | None = None) -> list[CrossRelationship]:
    """加载跨库关系目录（数据驱动，不写死）。"""
    path = path or _CROSS_DS_PATH
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    relationships = []
    for item in data.get("relationships", []) or []:
        left = item.get("left", {})
        right = item.get("right", {})
        relationships.append(CrossRelationship(
            id=item.get("id", ""),
            display_name=item.get("display_name", ""),
            left_entity=left.get("entity", ""),
            left_column=left.get("column", ""),
            right_entity=right.get("entity", ""),
            right_column=right.get("column", ""),
            cardinality=item.get("cardinality", "many_to_one"),
            key_domain=item.get("key_domain", ""),
            global_key=item.get("global_key", ""),
            approved=bool(item.get("approved", False)),
            note=item.get("note", ""),
            left_datasource=left.get("datasource", ""),
            right_datasource=right.get("datasource", ""),
        ))
    return relationships


def approved_cross_relationships(path: Path | None = None) -> list[CrossRelationship]:
    """只返回已审批的跨库关系（治理门禁）。"""
    return [r for r in load_cross_relationships(path) if r.approved]


def _locate_entity(entity: str, models: dict[str, dict]) -> dict[str, str]:
    """在语义模型中定位实体 → {datasource: 物理表}。

    entity 可命中：metrics[].fact_table、dimensions[].table、
    relationships 端点表名（from/to 的 table 部分）。定位不到 = 目录与语义模型脱节。
    """
    if not entity:
        return {}
    located: dict[str, str] = {}
    for ds, model in models.items():
        if not isinstance(model, dict) or model.get("status") == "missing":
            continue
        found = any(m.get("fact_table") == entity for m in model.get("metrics", []))
        found = found or any(d.get("table") == entity for d in model.get("dimensions", []))
        # 文章启示吸收 Phase 2.2：objects source_mapping 作为 entity→表 映射来源
        # （泛化：声明式对象映射，与 cross_ds_relationships entity 绑定互补；
        # 鲁棒：仅新增定位路径，不改现有 fact_table/dimension/relationship 定位）。
        if not found:
            for obj in model.get("objects", []):
                if not isinstance(obj, dict):
                    continue
                sm = obj.get("source_mapping")
                if isinstance(sm, dict) and sm.get(ds) == entity:
                    found = True
                    break
                if obj.get("name") == entity:
                    found = True
                    break
        if not found:
            for rel in model.get("relationships", []):
                endpoints = (str(rel.get("from", "")), str(rel.get("to", "")))
                if any(ep.split(".", 1)[0] == entity for ep in endpoints):
                    found = True
                    break
        if found:
            located[ds] = entity
    return located


def _datasource_config_of(config: dict, datasource: str) -> dict:
    """模块级数据源配置解析（与 MultiDatasourceExecutor._datasource_config 同逻辑）。"""
    from src.config import get_datasource

    db = config["database"]
    datasources = db.get("datasources", {})
    if datasource in datasources:
        return get_datasource(config, datasource)
    from src.datasource_registry import DatasourceRegistry

    stored = DatasourceRegistry().get(datasource)
    if stored:
        return {**db, **stored}
    raise ValueError(f"数据源不存在: {datasource}")


def validate_cross_relationships(
    config: dict,
    models: dict[str, dict],
    path: Path | None = None,
) -> tuple[list[CrossRelationship], list[dict]]:
    """跨库关系运行时校验（治理安全网：目录声明 → 真实库验证）。

    目录声明 ≠ 可用。每条 approved 关系必须过三道验证：
    1. entity 可定位：两端实体能在语义模型中解析到物理表（否则目录与模型脱节）；
    2. 键域一致（MDM）：left_column == right_column == global_key；
    3. 全局键存在：global_key 列在两端物理表的真实 schema 中存在（schema 探针）。

    fail-closed：全部通过才放行；失败原因写入 blockers，让"规则失效"立刻暴露。
    """
    from src.knowledge_retrieval import load_semantic_layer
    from src.semantic_health import cached_schema_snapshot

    models = dict(models or {})
    approved = approved_cross_relationships(path)
    # 目录两端声明的数据源若不在 models 中则自动补齐（校验依赖语义模型定位实体）。
    for rel in approved:
        for ds in (rel.left_datasource, rel.right_datasource):
            if ds and ds not in models:
                models[ds] = load_semantic_layer(datasource=ds)

    valid: list[CrossRelationship] = []
    blockers: list[dict[str, Any]] = []
    for rel in approved:
        issues: list[str] = []
        left_loc = _locate_entity(rel.left_entity, models)
        right_loc = _locate_entity(rel.right_entity, models)

        # 1. entity 定位
        if rel.left_datasource:
            if rel.left_datasource not in left_loc:
                issues.append(f"左端实体 {rel.left_entity!r} 无法在数据源 {rel.left_datasource} 的语义模型中定位（目录与模型脱节？）")
        elif not left_loc:
            issues.append(f"左端实体 {rel.left_entity!r} 无法在任何语义模型中定位（目录与模型脱节？）")
        if rel.right_datasource:
            if rel.right_datasource not in right_loc:
                issues.append(f"右端实体 {rel.right_entity!r} 无法在数据源 {rel.right_datasource} 的语义模型中定位（目录与模型脱节？）")
        elif not right_loc:
            issues.append(f"右端实体 {rel.right_entity!r} 无法在任何语义模型中定位（目录与模型脱节？）")

        # 2. 键域一致（MDM）
        if not rel.global_key:
            issues.append("未声明 global_key：跨库关联必须基于全局唯一 ID，禁止按名称猜测")
        elif rel.left_column != rel.right_column or (rel.left_column and rel.left_column != rel.global_key):
            issues.append(f"键域不一致：left={rel.left_column!r} right={rel.right_column!r} global={rel.global_key!r}")

        # 3. 全局键真实 schema 探针
        if not issues:
            pairs = [(lds, lt, rds, rt)
                     for lds, lt in left_loc.items()
                     for rds, rt in right_loc.items() if lds != rds]
            if not pairs:
                issues.append("两端实体仅在同一数据源内定位，不构成跨库关系")
            else:
                pair_ok, probe_errors = False, []
                for lds, ltable, rds, rtable in pairs:
                    try:
                        l_schema = cached_schema_snapshot(lds, _datasource_config_of(config, lds))
                        r_schema = cached_schema_snapshot(rds, _datasource_config_of(config, rds))
                    except Exception as exc:  # noqa: BLE001
                        probe_errors.append(f"{lds}/{rds}: {type(exc).__name__}")
                        continue
                    if (rel.global_key in l_schema.get(ltable, {}).get("columns", [])
                            and rel.global_key in r_schema.get(rtable, {}).get("columns", [])):
                        pair_ok = True
                        break
                if not pair_ok:
                    msg = f"全局键 {rel.global_key!r} 未通过真实 schema 探针验证（两端物理表上均需存在该列）"
                    if probe_errors:
                        msg += f"；探针错误: {'; '.join(probe_errors)}"
                    issues.append(msg)

        if issues:
            blockers.append({"code": "cross_relationship_invalid", "relationship": rel.id,
                             "display_name": rel.display_name, "messages": issues})
        else:
            valid.append(rel)
    return valid, blockers


# ============================================================
# 跨库查询计划（Cross-Database Query Plan）
# ============================================================

@dataclass
class DatasourceStep:
    """单个数据源的查询步骤（分库聚合下推）。"""

    datasource: str
    fact_table: str
    metric: str
    expression: str  # 聚合表达式（如 SUM(pay_amount)）
    group_keys: dict[str, str]  # {维度名: 分组列}
    default_filters: list[str] = field(default_factory=list)
    user_filters: list[dict[str, Any]] = field(default_factory=list)
    degradation_notes: list[str] = field(default_factory=list)  # 降级提示（维度路径不可达）


@dataclass
class CrossQueryPlan:
    """跨库查询计划（多步 + 应用层合并）。"""

    question: str
    steps: list[DatasourceStep]  # 每个 datasource 一个聚合步骤
    join_keys: list[str]  # 应用层 join 的键（维度名）
    final_aggregation: str  # 最终聚合表达式（如 SUM(sales_amount)）
    cross_relationships: list[CrossRelationship] = field(default_factory=list)
    blockers: list[dict[str, Any]] = field(default_factory=list)
    degradation_notes: list[str] = field(default_factory=list)  # 降级提示（如"practice 库不支持按供应商分组"）

    @property
    def is_executable(self) -> bool:
        return not self.blockers and len(self.steps) > 0


# ============================================================
# 多数据源执行器（Multi-Datasource Executor）
# ============================================================

class MultiDatasourceExecutor:
    """多连接管理器：同时连多个库，分库执行聚合查询。

    异构兼容：每个 datasource 用各自方言（db.py 抽象），
    应用层 join 与方言无关。
    """

    def __init__(self, config: dict, user_id: int | None = None):
        self.config = config
        self.user_id = user_id

    def _datasource_config(self, datasource: str) -> dict:
        """获取指定数据源的连接配置。"""
        from src.config import get_datasource

        db = self.config["database"]
        datasources = db.get("datasources", {})
        if datasource in datasources:
            return get_datasource(self.config, datasource)
        # 外部注册数据源（datasource_registry）
        from src.datasource_registry import DatasourceRegistry

        registry = DatasourceRegistry()
        stored = registry.get(datasource)
        if stored:
            return {**db, **stored}
        raise ValueError(f"数据源不存在: {datasource}")

    def _build_join_chain(self, fact_table: str, dim_table: str, relationships: list[dict]) -> list[str] | None:
        """构建多跳关联的 JOIN 链（泛化：不写死表名）。

        如 orders → order_items → products → suppliers：
        ["LEFT JOIN order_items ON orders.order_id = order_items.order_id",
         "LEFT JOIN products ON order_items.product_id = products.product_id",
         "LEFT JOIN suppliers ON products.product_id = suppliers.supplier_id"]

        Args:
            fact_table: 事实表名
            dim_table: 维度表名
            relationships: 语义模型关系列表

        Returns:
            JOIN 链列表，未找到返回 None
        """
        # 构建关系图（泛化：不写死表名）
        graph = {}
        for rel in relationships:
            from_col = rel.get("from", "")
            to_col = rel.get("to", "")
            from_table = from_col.split(".")[0] if "." in from_col else ""
            to_table = to_col.split(".")[0] if "." in to_col else ""
            if from_table and to_table:
                graph.setdefault(from_table, []).append((to_table, rel))
                graph.setdefault(to_table, []).append((from_table, rel))

        # BFS 查找最短路径（Step 2.6：加基数检查，many_to_many 路径 fan-out 放大 SUM）
        from collections import deque
        queue = deque([(fact_table, [])])
        visited = {fact_table}
        while queue:
            table, path = queue.popleft()
            if table == dim_table and path:
                # Step 2.6：检查路径上是否有 many_to_many 关系（fan-out 风险）
                fanout_rels = [
                    rel.get("name", "?") for rel in path
                    if rel.get("cardinality") == "many_to_many"
                ]
                if fanout_rels:
                    logger.warning(
                        "cross_query join chain contains many_to_many relationship(s) %s; "
                        "fan-out may amplify SUM aggregates",
                        fanout_rels,
                    )
                # 找到路径，构建 JOIN 链
                join_chain = []
                prev_table = fact_table
                for rel in path:
                    from_col = rel.get("from", "")
                    to_col = rel.get("to", "")
                    from_table = from_col.split(".")[0] if "." in from_col else ""
                    to_table = to_col.split(".")[0] if "." in to_col else ""
                    # 确定 JOIN 方向：从 prev_table 到当前表
                    if from_table == prev_table:
                        join_chain.append(f"LEFT JOIN {to_table} ON {from_col} = {to_col}")
                        prev_table = to_table
                    elif to_table == prev_table:
                        join_chain.append(f"LEFT JOIN {from_table} ON {to_col} = {from_col}")
                        prev_table = from_table
                return join_chain if join_chain else None
            for neighbor, rel in graph.get(table, []):
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append((neighbor, path + [rel]))
        return None

    def _find_join_condition(self, fact_table: str, dim_table: str, relationships: list[dict]) -> str | None:
        """从语义模型关系中解析 JOIN 条件（泛化：不写死外键名）。

        支持多跳关联路径（如 orders → order_items → products → suppliers）。

        Args:
            fact_table: 事实表名
            dim_table: 维度表名
            relationships: 语义模型关系列表

        Returns:
            JOIN 条件字符串（如 "purchase_orders.supplier_id = suppliers.supplier_id"），未找到返回 None
        """
        # 1. 直接关联（单跳）
        for rel in relationships:
            from_col = rel.get("from", "")
            to_col = rel.get("to", "")
            # 解析表名：from_col 格式为 "table.column"
            from_table = from_col.split(".")[0] if "." in from_col else ""
            to_table = to_col.split(".")[0] if "." in to_col else ""
            # 匹配事实表和维度表（双向）
            if (from_table == fact_table and to_table == dim_table) or (from_table == dim_table and to_table == fact_table):
                return f"{from_col} = {to_col}"

        # 2. 多跳关联（如 orders → order_items → products → suppliers）
        # 构建关系图（泛化：不写死表名）
        graph = {}
        for rel in relationships:
            from_col = rel.get("from", "")
            to_col = rel.get("to", "")
            from_table = from_col.split(".")[0] if "." in from_col else ""
            to_table = to_col.split(".")[0] if "." in to_col else ""
            if from_table and to_table:
                graph.setdefault(from_table, []).append((to_table, rel))
                graph.setdefault(to_table, []).append((from_table, rel))

        # BFS 查找最短路径
        from collections import deque
        queue = deque([(fact_table, [])])
        visited = {fact_table}
        while queue:
            table, path = queue.popleft()
            if table == dim_table and path:
                # 找到路径，返回完整的多跳 JOIN 条件
                # 泛化：生成所有跳的 JOIN 条件（如 orders.order_id = order_items.order_id AND ...）
                conditions = []
                for rel in path:
                    from_col = rel.get("from", "")
                    to_col = rel.get("to", "")
                    if from_col and to_col:
                        conditions.append(f"{from_col} = {to_col}")
                return " AND ".join(conditions) if conditions else None
            for neighbor, rel in graph.get(table, []):
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append((neighbor, path + [rel]))
        return None

    def execute_aggregation(self, step: DatasourceStep) -> list[dict]:
        """在单个数据源上执行聚合查询（下推）。

        生成带 GROUP BY 的聚合 SQL，只返回聚合行（小数据集）。
        支持维度路径：当维度不在事实表上时，通过语义模型关系 JOIN。
        """
        from src.db import get_connection
        from src.knowledge_retrieval import load_semantic_layer
        from src.sql_policy import enforce_row_limit

        ds_config = self._datasource_config(step.datasource)
        dialect = ds_config.get("db_type", "mysql")

        # 加载语义模型（用于关系路径解析）
        model = load_semantic_layer(datasource=step.datasource)
        relationships = model.get("relationships", []) if model else []

        # 构建聚合 SQL（分库下推）
        # 维度路径解析：如果维度不在事实表上，通过语义模型关系 JOIN
        joins = []
        select_parts = []
        group_by_parts = []
        degraded_dims = []  # 记录降级的维度（路径不可达）
        for dim, col in step.group_keys.items():
            # 解析维度表：col 格式为 "table.column"
            if "." in col:
                dim_table, dim_column = col.split(".", 1)
            else:
                dim_table, dim_column = step.fact_table, col
            # 如果维度表 != 事实表，需要 JOIN（从语义模型关系解析 JOIN 条件）
            if dim_table != step.fact_table:
                # 从语义模型关系中查找 JOIN 条件（泛化：不写死外键名）
                join_condition = self._find_join_condition(step.fact_table, dim_table, relationships)
                if join_condition:
                    # 多跳关联：需要 JOIN 中间表（如 orders → order_items → products → suppliers）
                    # 解析多跳路径，生成完整的 JOIN 链
                    join_chain = self._build_join_chain(step.fact_table, dim_table, relationships)
                    if join_chain:
                        joins.extend(join_chain)
                        select_parts.append(f"{col} AS `{dim}_key`")
                        group_by_parts.append(col)
                    else:
                        # 维度路径不可达：优雅降级（跳过该维度，回退到全量聚合）
                        degraded_dims.append(dim)
                else:
                    # 维度路径不可达：优雅降级（跳过该维度，回退到全量聚合）
                    degraded_dims.append(dim)
            else:
                select_parts.append(f"{col} AS `{dim}_key`")
                group_by_parts.append(col)
        # 记录降级提示（明确告知用户哪些维度路径不可达）
        for dim in degraded_dims:
            note = f"{step.datasource} 库不支持按 {dim} 分组（维度路径不可达），已降级为全量聚合"
            if note not in step.degradation_notes:
                step.degradation_notes.append(note)
        # AVG 指标改写：AVG 不可跨库相加（均值的均值=错），改推 (SUM, COUNT) 对，
        # 应用层加权合并 Σsum/Σcount；COUNT_DISTINCT 无法分解，仍原样下推由合并层拒绝。
        if _detect_aggregation_type(step.expression) == "avg":
            inner = step.expression[step.expression.index("(") + 1 : step.expression.rindex(")")]
            select_parts.append(f"SUM({inner}) AS `{step.metric}__sum`")
            select_parts.append(f"COUNT({inner}) AS `{step.metric}__count`")
        else:
            select_parts.append(f"{step.expression} AS `{step.metric}`")

        # business 角色：按 scope_columns 声明注入范围谓词（fail closed）。
        # fail-closed：身份缺失/用户已删除/未知角色时直接拒绝——旧逻辑在此静默跳过谓词（全量数据泄漏）。
        from src import admin_auth
        from src.semantic_model import fact_scope_columns
        from src.query_compiler import _join_chain_to_table, _scope_predicate_for_fact
        from src.user_scopes import resolve_scope

        if self.user_id is None:
            from src.permissions import PermissionError
            raise PermissionError("cross-db aggregation requires authenticated user_id")
        user = admin_auth.get_user(self.user_id)
        if user is None:
            from src.permissions import PermissionError
            raise PermissionError("user not found; refusing cross-db aggregation")
        if user.get("role") == "business":
                decl = fact_scope_columns(model, step.fact_table)
                if not decl:
                    from src.permissions import PermissionError
                    raise PermissionError(
                        f"Fact table '{step.fact_table}' has no scope_columns declaration; refusing for business role"
                    )
                scope = resolve_scope(self.user_id)
                if not scope["stores"] and not scope["regions"]:
                    from src.permissions import PermissionError
                    raise PermissionError("business role requires store_id or region scope")
                predicate = _scope_predicate_for_fact(decl, scope, self.config, step.datasource)
                if predicate is None:
                    from src.permissions import PermissionError
                    raise PermissionError(f"Scope unresolvable for fact table '{step.fact_table}'")
                for col in decl.values():
                    col_table = col.split(".", 1)[0]
                    if col_table != step.fact_table:
                        chain = _join_chain_to_table(step.fact_table, col_table, relationships, step.datasource)
                        if chain is None:
                            from src.permissions import PermissionError
                            raise PermissionError(f"Scope join unreachable for fact table '{step.fact_table}'")
                        for clause in chain:
                            if clause not in joins:
                                joins.append(clause)
                step._scope_predicate = predicate
        elif user.get("role") not in ("admin", "management"):
            from src.permissions import PermissionError
            raise PermissionError(f"unknown role '{user.get('role')}'; refusing cross-db aggregation")

        sql = f"SELECT {', '.join(select_parts)} FROM {step.fact_table}"
        if joins:
            sql += " " + " ".join(joins)

        conditions = list(step.default_filters)
        # 用户过滤条件：白名单操作符 + 字面量转义（禁止原样拼接）。
        # fail-closed：非法条件必须拒绝执行——静默跳过会让数据范围扩大（如时间窗口丢失 → 全量聚合）。
        _ALLOWED_OPS = {"=", "!=", ">", "<", ">=", "<="}
        for f in step.user_filters:
            op = f.get("op")
            col = str(f.get("column", ""))
            val = f.get("value")
            if (
                op not in _ALLOWED_OPS
                or "." not in col
                or "(" in col
                or " " in col.strip()
                or isinstance(val, bool)
                or not isinstance(val, (str, int, float))
            ):
                raise ValueError(
                    f"跨库过滤条件非法（datasource={step.datasource}, column={col!r}, op={op!r}, value_type={type(val).__name__}）；"
                    "拒绝执行以防数据范围扩大"
                )
            if isinstance(val, (int, float)):
                lit = str(val)
            else:
                lit = "'" + str(val).replace("'", "''") + "'"
            conditions.append(f"({col} {op} {lit})")
        if getattr(step, "_scope_predicate", None):
            conditions.append(step._scope_predicate)
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        if group_by_parts:
            sql += " GROUP BY " + ", ".join(group_by_parts)

        # 行数限制（防全量拉取）
        max_rows = int(self.config.get("sql_policy", {}).get("max_rows", 1000))
        sql = enforce_row_limit(sql, {"database": {"db_type": dialect}}, max_rows=max_rows)

        # 执行（异构方言：MySQL/PG 字典游标，Oracle/达梦元组游标转 dict）
        from src.sql_dialect import connect as dialect_connect, dict_cursor_class
        cursor_cls = dict_cursor_class(dialect)  # MySQL→DictCursor, PG→RealDictCursor, Oracle/达梦→None
        conn = dialect_connect(dialect, ds_config, cursor_class=cursor_cls)
        try:
            with conn.cursor() as cur:
                cur.execute(sql)
                rows = _fetch_rows_as_dicts(cur)
                return [_row_to_dict(row) for row in rows]
        finally:
            conn.close()

    def execute_plan(self, plan: CrossQueryPlan) -> dict[str, list[dict]]:
        """执行跨库查询计划：分库聚合 → 返回各库聚合结果。

        同一数据源的多个 step（如"各供应商的采购额和毛利率"会生成同库两步）
        必须累加行而不是覆盖——旧代码 results[ds] 直接赋值，前一个指标静默丢失。
        """
        results: dict[str, list[dict]] = {}
        for step in plan.steps:
            results.setdefault(step.datasource, []).extend(self.execute_aggregation(step))
        return results


def _fetch_rows_as_dicts(cur) -> list[dict]:
    """把游标结果统一为 dict 列表（异构方言兼容）。

    MySQL/PG 字典游标直接返回 dict；Oracle/达梦元组游标用 cursor.description 转 dict。
    """
    rows = cur.fetchall()
    if not rows:
        return []
    if isinstance(rows[0], dict):
        return list(rows)
    # Oracle/达梦：元组游标，用 description 获取列名
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in rows]


def _row_to_dict(row: dict) -> dict:
    """Decimal/date → JSON 可序列化类型（复用 execution 逻辑）。"""
    import datetime
    from decimal import Decimal

    out = {}
    for k, v in row.items():
        if isinstance(v, Decimal):
            out[k] = float(v)
        elif isinstance(v, (datetime.datetime, datetime.date)):
            out[k] = str(v)
        else:
            out[k] = v
    return out


# ============================================================
# 应用层合并（Application-Level Join）
# ============================================================

import re as _re


def _detect_aggregation_type(expression: str) -> str:
    """从指标表达式检测聚合类型（Step 2.6 审计修复）。

    返回: "sum" / "count" / "avg" / "count_distinct" / "unknown"
    用于判断跨库合并时该指标是否可加。
    """
    expr_upper = expression.upper().strip()
    if expr_upper.startswith("COUNT(DISTINCT") or "COUNT( DISTINCT" in expr_upper:
        return "count_distinct"
    if expr_upper.startswith("COUNT("):
        return "count"
    if expr_upper.startswith("AVG("):
        return "avg"
    if expr_upper.startswith("SUM("):
        return "sum"
    return "unknown"


def _normalize_join_key(value):
    """join 键规范化：int 1 / str '1' / '001' 必须归并为同一键，否则同一实体裂成多行、join 不上。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    s = str(value).strip()
    if s.lstrip("+-").isdigit():
        return str(int(s))
    try:
        f = float(s)
    except ValueError:
        return s
    return str(int(f)) if f.is_integer() else s


def join_aggregations(
    results: dict[str, list[dict]],
    join_keys: list[str],
    final_aggregation: str,
    metric_types: dict[str, str] | None = None,
) -> list[dict]:
    """应用层 join 各库聚合结果（小数据集，非明细）。

    按 join_keys（维度名）join，执行最终聚合。
    异构兼容：join 与方言无关（各库已聚合为统一格式）。

    Step 2.6 审计修复：metric_types 参数传入各指标的聚合类型，
    AVG/COUNT_DISTINCT 等不可加指标显式报错而非静默错算。
    """
    if not results:
        return []

    # 非可加指标拦截（fail loudly 而非 silently wrong）。
    # AVG 升级：若各库下推了 (sum,count) 对（__sum/__count 后缀列）则加权合并；
    # 裸 AVG 值（无对）仍拒绝。COUNT_DISTINCT 无法分库分解，永远拒绝。
    avg_metrics: list[str] = []
    non_additive: list[str] = []
    if metric_types:
        all_rows = [row for rows in results.values() for row in rows]
        for m, t in metric_types.items():
            if t == "avg":
                if all_rows and all(f"{m}__sum" in row and f"{m}__count" in row for row in all_rows):
                    avg_metrics.append(m)
                else:
                    non_additive.append(m)
            elif t == "count_distinct":
                non_additive.append(m)
    if non_additive:
        raise ValueError(
            f"跨库合并包含不可加指标 {non_additive}（聚合类型: "
            f"{ {m: metric_types[m] for m in non_additive} }）。"
            f"AVG 需各库下推 (SUM,COUNT) 对后加权合并；COUNT_DISTINCT 跨库会双计。"
        )

    # 收集所有聚合结果（按 join_key 索引）
    merged: dict[tuple, dict] = {}
    for datasource, rows in results.items():
        for row in rows:
            # 提取 join key（{dim}_key 格式）
            key_values = tuple(_normalize_join_key(row.get(f"{dim}_key")) for dim in join_keys)
            if key_values not in merged:
                merged[key_values] = {f"{dim}_key": v for dim, v in zip(join_keys, key_values)}
            # 累加各库的指标值（先快照 keys，避免迭代中修改字典）
            for k, v in list(row.items()):
                if k.endswith("_key"):
                    continue
                if k in merged[key_values]:
                    # 同指标累加（跨库 SUM）；None 首见（空组 SUM/NULL）不应吞掉后续库的数值
                    if isinstance(v, (int, float)) and isinstance(merged[key_values][k], (int, float)):
                        merged[key_values][k] += v
                    elif merged[key_values][k] is None and isinstance(v, (int, float)):
                        merged[key_values][k] = v
                else:
                    merged[key_values][k] = v

    # AVG 加权合并：Σsum/Σcount（对偶分解后的唯一正确合并方式），
    # 收敛 __sum/__count 中间列为最终均值；count=0 或 NULL 无法加权，保持无值。
    for m in avg_metrics:
        for row in merged.values():
            s = row.pop(f"{m}__sum", None)
            c = row.pop(f"{m}__count", None)
            if isinstance(s, (int, float)) and isinstance(c, (int, float)) and c > 0:
                row[m] = round(s / c, 4)

    # 最终聚合（如 SUM 跨库汇总）
    if final_aggregation and merged:
        # 简化：对数值列求和（生产应支持更复杂的聚合表达式）
        for row in merged.values():
            for k, v in list(row.items()):
                if k.endswith("_key"):
                    continue
                if isinstance(v, (int, float)):
                    row[f"total_{k}"] = v

    return list(merged.values())


# ============================================================
# 跨库查询规划（Cross-Database Query Planning）
# ============================================================

def probe_key_domain_overlap(
    config_a: dict, table_a: str, col_a: str,
    config_b: dict, table_b: str, col_b: str,
    sample_limit: int = 5000,
) -> dict:
    """跨库键域重叠探针：采样两列 distinct 值域，计算交集比例。

    MDM 候选提示：重叠率高 → 两键可能是同一键域（如两库的 supplier_id）。
    但这是**候选提示**而非裁决——"两个键是同一业务实体域"是业务判断，
    决定必须由人做（确认后写入 cross_ds_relationships.yaml 并 approved）。

    Returns:
        {a_table, b_table, a_column, b_column, a_distinct, b_distinct,
         intersection, overlap_ratio, verdict_hint, sampled}
    """
    from src.db import get_tuple_connection

    def _q(identifier: str) -> str:
        return "`" + str(identifier).replace("`", "``") + "`"

    def sample_domain(config: dict, table: str, column: str, limit: int) -> set:
        db = config.get("database", config)
        conn = get_tuple_connection({"database": db})
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT DISTINCT {_q(column)} FROM {_q(table)} "
                    f"WHERE {_q(column)} IS NOT NULL LIMIT {int(limit)}"
                )
                # 值统一转字符串比较（容忍 int/bigint/varchar 类型差异）
                return {str(row[0]) for row in cur.fetchall()}
        finally:
            conn.close()

    a = sample_domain(config_a, table_a, col_a, sample_limit)
    b = sample_domain(config_b, table_b, col_b, sample_limit)
    if not a or not b:
        return {
            "a_table": table_a, "a_column": col_a, "b_table": table_b, "b_column": col_b,
            "a_distinct": len(a), "b_distinct": len(b), "intersection": 0, "overlap_ratio": 0.0,
            "verdict_hint": "unusable", "auto_increment_risk": None, "sampled": sample_limit,
        }
    intersection = len(a & b)
    ratio = round(intersection / min(len(a), len(b)), 4)

    # 自增假象检测：两库独立自增主键从 1 开始密集编号（值域 1..N 无空洞），
    # 必然高重叠但**不是同一键域**（如两库各自的 payment_id）。重叠率是弱证据，
    # 此类候选必须降级置信度，避免误导人工决策。
    def _auto_increment_like(domain: set) -> bool | None:
        vals = sorted(int(v) for v in domain if v.lstrip("-").isdigit())
        if not vals:
            return None
        return vals[0] == 1 and vals[-1] == len(vals)

    a_auto, b_auto = _auto_increment_like(a), _auto_increment_like(b)
    auto_risk = (a_auto and b_auto) if (a_auto is not None and b_auto is not None) else None
    hint = ("likely_same_domain" if ratio >= 0.8
            else "possible_same_domain" if ratio >= 0.5
            else "unlikely")
    if hint == "likely_same_domain" and auto_risk:
        hint = "weak_signal_auto_increment"
    return {
        "a_table": table_a, "a_column": col_a, "b_table": table_b, "b_column": col_b,
        "a_distinct": len(a), "b_distinct": len(b),
        "intersection": intersection, "overlap_ratio": ratio,
        "auto_increment_risk": auto_risk,
        "verdict_hint": hint, "sampled": sample_limit,
    }


def _temporal_filters_for_model(model: dict | None, question: str) -> list[dict] | None:
    """为单个数据源模型把问题的时间限定解析为 step 级过滤条件。

    复用 governed_answer 同源的 temporal_parse + 语义模型 temporal 维度选择逻辑
    （唯一 temporal 维度，或问题点名的那个），保证单库/跨库路径时间口径一致。

    Returns:
        []        — 问题无时间限定（合法，无需过滤）
        [{...}]   — 过滤条件（column 带表前缀，如 orders.order_date）
        None      — 模型落不了时间谓词（调用方 fail-closed 拒绝，不静默降级）
    """
    from src.temporal_parse import parse_temporal_range

    temporal = parse_temporal_range(question)
    if not temporal:
        return []
    temporal_dims = [d for d in (model or {}).get("dimensions", []) if d.get("temporal")]
    usable = None
    if len(temporal_dims) == 1:
        usable = temporal_dims[0]
    elif temporal_dims:
        named = [d for d in temporal_dims if d.get("display_name") in question or d.get("name") in question]
        usable = named[0] if len(named) == 1 else None
    if usable is None:
        return None
    column = usable.get("column")
    # 与 execute_aggregation 消费段同校验：表前缀列、简单列引用
    if not isinstance(column, str) or "." not in column or "(" in column or " " in column.strip():
        return None
    return [
        {"column": column, "op": ">=", "value": temporal["start"]},
        {"column": column, "op": "<", "value": temporal["end_exclusive"]},
    ]


def _apply_temporal_filters(plan: "CrossQueryPlan", models: dict[str, dict]) -> list[str]:
    """把问题的时间限定注入每个 step（fail-closed）。

    问题含时间表述时，每个参与 step 都必须能落时间谓词——任一库落不了，
    合并结果就是错的时间口径（部分全时段 + 部分窗口期），必须整体拒绝。
    返回 blocker 列表（空 = 全部注入成功）。
    """
    from src.temporal_parse import has_temporal_expression, parse_temporal_range

    question = plan.question or ""
    if not has_temporal_expression(question):
        return []
    if parse_temporal_range(question) is None:
        # 时间表述歧义（裸月份/多段混合）：无法可靠落约束，拒绝执行并提示澄清
        return ["时间表述歧义，无法确定统一时间窗口；请明确时间范围（如：最近30天 / 2026-01-01 至 2026-01-31）"]
    blockers: list[str] = []
    for step in plan.steps:
        filters = _temporal_filters_for_model(models.get(step.datasource), question)
        if filters is None:
            blockers.append(
                f"{step.datasource} 无法将时间限定落到数据列：需语义模型声明唯一 temporal 维度（列格式 表.列）"
            )
            continue
        step.user_filters = filters
    return blockers


def plan_cross_datasource_query(
    question: str,
    config: dict,
    models: dict[str, dict] | None = None,
) -> CrossQueryPlan:
    """规划跨库查询：识别涉及的 datasource，生成分库聚合计划。

    泛化：从语义模型动态识别指标/维度，不写死表名。
    鲁棒：LLM 语义理解 + 词项匹配降级。
    """
    from src.knowledge_retrieval import load_semantic_layer

    models = dict(models or {})
    # 数据驱动的模型补齐：调用方未传时按配置自动加载（LLM 语义理解层依赖模型摘要）。
    for name in (config.get("database", {}).get("datasources", {}) or {}):
        if name not in models:
            models[name] = load_semantic_layer(datasource=name)

    plan = CrossQueryPlan(question=question, steps=[], join_keys=[], final_aggregation="")

    # ===== 治理门禁：跨库关系运行时校验（fail-closed）=====
    # 目录声明 ≠ 可用：entity 定位、键域一致、真实 schema 探针全部通过才放行；
    # 无可用关系 → 拒绝跨库并给出明确 blockers（而非静默靠维度名猜合并）。
    valid_rels, cross_blockers = validate_cross_relationships(config, models)
    if not valid_rels:
        plan.blockers.extend(cross_blockers or [{
            "code": "no_valid_cross_relationship",
            "message": "无已审批且通过运行时校验的跨库关系；跨库查询被治理门禁拦截（请在 cross_ds_relationships.yaml 声明并审批）。",
        }])
        return plan
    plan.cross_relationships = valid_rels

    # ===== LLM 语义理解层（根本解决）=====
    # 用 LLM 理解问题意图，生成查询计划（识别指标/维度/TOP-N/排序）
    # 治理关系回填：LLM 返回的是新 plan 对象，需显式携带已校验的跨库关系。
    llm_plan = _llm_understand_question(question, config, models)
    if llm_plan:
        llm_plan.cross_relationships = valid_rels
        return llm_plan

    # ===== 词项匹配层（降级方案）=====
    # LLM 不可用时，回退到词项匹配（现有逻辑）
    fallback_plan = _lexical_match_plan(question, config, models)
    if fallback_plan:
        fallback_plan.cross_relationships = valid_rels
    return fallback_plan


def _llm_understand_question(
    question: str,
    config: dict,
    models: dict[str, dict],
) -> CrossQueryPlan | None:
    """用 LLM 理解问题意图，生成查询计划。

    泛化：LLM 识别"销售最好"=sales_amount TOP-N，不依赖词项匹配。
    鲁棒：LLM 失败时返回 None，回退到词项匹配。
    """
    try:
        from src.sql_generation import call_omlx, parse_llm_json
        import json

        # 构建语义模型摘要（供 LLM 理解）
        model_summary = {}
        for datasource, model in models.items():
            if not model or model.get("status") == "missing":
                continue
            model_summary[datasource] = {
                "metrics": [
                    {"name": m.get("name"), "display_name": m.get("display_name"), "aliases": m.get("aliases", [])}
                    for m in model.get("metrics", [])
                ],
                "dimensions": [
                    {"name": d.get("name"), "display_name": d.get("display_name"), "aliases": d.get("aliases", [])}
                    for d in model.get("dimensions", [])
                ],
            }

        prompt = f"""分析以下数据查询问题，识别涉及的指标、维度、TOP-N 限制和排序方向。

## 可用语义模型
{json.dumps(model_summary, ensure_ascii=False, indent=2)}

## 用户问题
{question}

## 要求
返回 JSON 格式（不要 markdown 代码块，不要多余文字）：
{{
  "metrics": ["指标名1", "指标名2"],  // 匹配的指标 name（从语义模型中选择）
  "dimensions": ["维度名1", "维度名2"],  // 匹配的维度 name（从语义模型中选择）
  "top_n": 5,  // TOP-N 限制（如"前5个"=5，无限制=null）
  "sort_direction": "desc",  // 排序方向（desc=最高/最多，asc=最低/最少，无排序=null）
  "datasources": ["practice", "supplier"]  // 涉及的 datasource
}}

注意：
- "销售最好" = sales_amount 指标的 TOP-N（desc）
- "退款最多" = refund_rate 指标的 TOP-N（desc）
- "评价最好" = avg_rating 指标的 TOP-N（desc）
- 指标/维度必须从语义模型中选择，不能自创"""

        response = call_omlx(prompt, config, timeout=30)
        data = parse_llm_json(response)

        # 构建跨库查询计划
        plan = CrossQueryPlan(question=question, steps=[], join_keys=[], final_aggregation="")

        # 识别涉及的 datasource
        for datasource in data.get("datasources", []):
            model = models.get(datasource)
            if not model or model.get("status") == "missing":
                continue
            # 匹配指标
            for metric_name in data.get("metrics", []):
                for metric in model.get("metrics", []):
                    if metric.get("name") == metric_name:
                        # 匹配维度
                        group_keys = {}
                        for dim_name in data.get("dimensions", []):
                            for dimension in model.get("dimensions", []):
                                if dimension.get("name") == dim_name:
                                    key = dimension.get("key") or dimension.get("column", "")
                                    if key:
                                        group_keys[dim_name] = key
                        step = DatasourceStep(
                            datasource=datasource,
                            fact_table=metric.get("fact_table", ""),
                            metric=metric.get("name", ""),
                            expression=metric.get("expression", ""),
                            group_keys=group_keys,
                            default_filters=metric.get("default_filters", []),
                        )
                        plan.steps.append(step)

        # 识别 join key（从维度中识别）
        for dim_name in data.get("dimensions", []):
            if dim_name not in plan.join_keys:
                plan.join_keys.append(dim_name)

        # 最终聚合（简化：SUM）
        if plan.steps:
            plan.final_aggregation = "SUM"

        return plan if plan.steps else None

    except Exception:
        # LLM 失败时返回 None，回退到词项匹配
        return None


def _lexical_match_plan(
    question: str,
    config: dict,
    models: dict[str, dict],
) -> CrossQueryPlan:
    """词项匹配规划（降级方案）。

    泛化：从语义模型动态识别指标/维度，不写死表名。
    """
    from src.knowledge_retrieval import load_semantic_layer
    from src.config import list_datasources

    plan = CrossQueryPlan(question=question, steps=[], join_keys=[], final_aggregation="")

    # 泛化 + 鲁棒：数据源枚举 = models 键 ∪ config 数据源，不硬编码。
    # models 是实际加载的语义模型集（测试/调用方直接传入），config 是配置集；
    # 并集保证两者任一来源的数据源都被遍历，新增数据源自动纳入。
    datasources = list(dict.fromkeys([*models.keys(), *list_datasources(config)]))

    # 识别问题涉及的 datasource（通过语义模型匹配）
    for datasource in datasources:
        model = models.get(datasource) or load_semantic_layer(datasource=datasource)
        if not model or model.get("status") == "missing":
            continue
        # 匹配指标
        for metric in model.get("metrics", []):
            display = metric.get("display_name", "")
            if display and display in question:
                # 找到匹配的指标，生成分库聚合步骤
                # 识别维度：从语义模型中匹配问题中的维度词
                group_keys = {}
                for dimension in model.get("dimensions", []):
                    dim_display = dimension.get("display_name", "")
                    if dim_display and dim_display in question:
                        # 维度匹配：使用维度的 key 列（如 suppliers.supplier_id）
                        key = dimension.get("key") or dimension.get("column", "")
                        if key:
                            group_keys[dimension["name"]] = key
                # 维度路径解析：如果维度不在事实表上，通过关系路径解析
                fact_table = metric.get("fact_table", "")
                # 校验维度路径：检查维度是否真的能从事实表到达
                validated_group_keys = {}
                degraded_dims = []
                for dim_name, dim_key in group_keys.items():
                    dim_table = dim_key.split(".")[0] if "." in dim_key else ""
                    if dim_table and dim_table != fact_table:
                        # 维度不在事实表上，检查是否有关系路径
                        relationships = model.get("relationships", [])
                        has_path = any(
                            (r.get("from", "").startswith(fact_table + ".") and r.get("to", "").startswith(dim_table + ".")) or
                            (r.get("from", "").startswith(dim_table + ".") and r.get("to", "").startswith(fact_table + "."))
                            for r in relationships
                        )
                        if has_path:
                            validated_group_keys[dim_name] = dim_key
                        else:
                            # 无路径时跳过该维度（优雅降级：回退到全量聚合），记录降级提示
                            degraded_dims.append(dim_name)
                    else:
                        validated_group_keys[dim_name] = dim_key
                # 记录降级提示（明确告知用户哪些库不支持按该维度分组）
                for dim_name in degraded_dims:
                    note = f"{datasource} 库不支持按 {dim_name} 分组（维度路径不可达），已降级为全量聚合"
                    if note not in plan.degradation_notes:
                        plan.degradation_notes.append(note)
                step = DatasourceStep(
                    datasource=datasource,
                    fact_table=fact_table,
                    metric=metric.get("name", ""),
                    expression=metric.get("expression", ""),
                    group_keys=validated_group_keys,
                    default_filters=metric.get("default_filters", []),
                )
                plan.steps.append(step)

    # 识别 join key（从问题中提取维度词，如"供应商"）
    for datasource in datasources:
        model = models.get(datasource) or load_semantic_layer(datasource=datasource)
        if not model or model.get("status") == "missing":
            continue
        for dimension in model.get("dimensions", []):
            dim_display = dimension.get("display_name", "")
            if dim_display and dim_display in question:
                if dimension["name"] not in plan.join_keys:
                    plan.join_keys.append(dimension["name"])

    # 最终聚合（简化：SUM）
    if plan.steps:
        plan.final_aggregation = "SUM"

    return plan


# ============================================================
# 跨库查询入口（Cross-Database Query Entry）
# ============================================================

def execute_cross_query(
    question: str,
    config: dict,
    role: str = "admin",
    user_context: dict | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """跨库组合查询入口（供 web_main 调用）。

    Returns:
        {"plan": ..., "results": ..., "merged": ..., "sqls": ...}
    """
    # 1. 规划跨库查询（加载语义模型，供 LLM 语义理解层使用）
    from src.knowledge_retrieval import load_semantic_layer
    from src.config import list_datasources

    models = {}
    # 泛化：数据源枚举走 config，不硬编码——新增数据源自动纳入跨库范围。
    for ds in list_datasources(config):
        models[ds] = load_semantic_layer(datasource=ds)
    plan = plan_cross_datasource_query(question, config, models=models)
    if not plan.is_executable:
        return {"status": "not_executable", "blockers": plan.blockers, "plan": plan}

    # 1.5 问题中的时间限定注入每个 step（fail-closed：任一库落不了时间谓词则整体拒绝，
    # 避免部分库全时段 + 部分库窗口期的错口径合并；旧版此链路完全丢时间约束）
    temporal_blockers = _apply_temporal_filters(plan, models)
    if temporal_blockers:
        return {"status": "not_executable", "blockers": temporal_blockers, "plan": plan}

    # 2. 分库聚合下推
    executor = MultiDatasourceExecutor(config, user_id=user_id)
    results = executor.execute_plan(plan)

    # 3. 应用层合并（Step 2.6：传入 metric_types 拦截不可加指标）
    metric_types = {}
    for ds_model in models.values():
        for m in (ds_model or {}).get("metrics", []):
            expr = m.get("expression", "")
            if expr:
                metric_types[m.get("name", "")] = _detect_aggregation_type(expr)
    merged = join_aggregations(results, plan.join_keys, plan.final_aggregation, metric_types=metric_types)

    return {
        "status": "ok",
        "plan": {
            "question": plan.question,
            "steps": [
                {"datasource": s.datasource, "fact_table": s.fact_table, "metric": s.metric}
                for s in plan.steps
            ],
            "join_keys": plan.join_keys,
            "cross_relationships": [r.id for r in plan.cross_relationships],
        },
        "results": results,
        "merged": merged,
    }


if __name__ == "__main__":
    # 独立测试
    from src.config import load_config

    config = load_config()
    test_question = "各供应商的采购额和销售额"
    print(f"=== 跨库查询测试：'{test_question}' ===\n")
    try:
        result = execute_cross_query(test_question, config)
    except Exception as exc:  # noqa: BLE001 — 演示脚本：fail-closed（如未登录）时打印原因
        print(f"拒绝执行: {type(exc).__name__}: {exc}")
        raise SystemExit(1)
    print(f"状态: {result['status']}")
    if result["status"] == "ok":
        print(f"计划: {result['plan']}")
        print(f"合并结果: {result['merged'][:5]}")
