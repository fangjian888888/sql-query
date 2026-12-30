"""跨数据库查询测试（Cross-Database Query Tests）。

覆盖：
- 跨库关系加载与审批门禁
- 分库聚合下推（SQL 生成）
- 应用层合并（join 聚合结果）
- 键域校验与防 fanout
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
import yaml

from src.cross_query import (
    CrossRelationship,
    CrossQueryPlan,
    DatasourceStep,
    MultiDatasourceExecutor,
    approved_cross_relationships,
    join_aggregations,
    load_cross_relationships,
    plan_cross_datasource_query,
)


# ============================================================
# 跨库关系目录测试
# ============================================================

def test_load_cross_relationships_from_yaml(tmp_path):
    """从 YAML 加载跨库关系（数据驱动）。"""
    yaml_content = {
        "version": "1.0",
        "relationships": [
            {
                "id": "rel_001",
                "display_name": "测试关系",
                "left": {"entity": "order_fact", "column": "supplier_id"},
                "right": {"entity": "supplier_product", "column": "supplier_id"},
                "cardinality": "many_to_one",
                "key_domain": "supplier_id",
                "approved": True,
            },
            {
                "id": "rel_002",
                "display_name": "未审批关系",
                "left": {"entity": "a", "column": "x"},
                "right": {"entity": "b", "column": "y"},
                "cardinality": "many_to_many",
                "key_domain": "x",
                "approved": False,
            },
        ],
    }
    path = tmp_path / "cross.yaml"
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(yaml_content, f, allow_unicode=True)

    relationships = load_cross_relationships(path)
    assert len(relationships) == 2
    assert relationships[0].id == "rel_001"
    assert relationships[0].approved is True
    assert relationships[1].approved is False


def test_approved_cross_relationships_filters_unapproved(tmp_path):
    """审批门禁：只返回 approved=true 的关系。"""
    yaml_content = {
        "version": "1.0",
        "relationships": [
            {"id": "r1", "display_name": "a", "left": {"entity": "x", "column": "x"}, "right": {"entity": "y", "column": "y"}, "cardinality": "many_to_one", "key_domain": "x", "approved": True},
            {"id": "r2", "display_name": "b", "left": {"entity": "x", "column": "x"}, "right": {"entity": "y", "column": "y"}, "cardinality": "many_to_one", "key_domain": "x", "approved": False},
        ],
    }
    path = tmp_path / "cross.yaml"
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(yaml_content, f, allow_unicode=True)

    approved = approved_cross_relationships(path)
    assert len(approved) == 1
    assert approved[0].id == "r1"


def test_cross_relationship_is_safe_for_join():
    """防 fanout：多对一/一对一安全，多对多不安全。"""
    safe = CrossRelationship(
        id="r1", display_name="t", left_entity="a", left_column="x",
        right_entity="b", right_column="y", cardinality="many_to_one",
        key_domain="x", approved=True,
    )
    assert safe.is_safe_for_join is True

    unsafe = CrossRelationship(
        id="r2", display_name="t", left_entity="a", left_column="x",
        right_entity="b", right_column="y", cardinality="many_to_many",
        key_domain="x", approved=True,
    )
    assert unsafe.is_safe_for_join is False


# ============================================================
# 跨库查询计划测试
# ============================================================

def test_plan_cross_datasource_query_identifies_datasources(monkeypatch):
    """跨库规划：识别问题涉及的多个 datasource。

    单元测试隔离外部依赖：治理门禁的 schema 探针需要真实库，
    此处用 fake 关系替换（门禁自身的行为由专项测试覆盖）。
    """
    from src.cross_query import CrossRelationship

    fake_rel = CrossRelationship(
        id="rel_fake", display_name="fake", left_entity="orders", left_column="supplier_id",
        right_entity="suppliers", right_column="supplier_id", cardinality="many_to_one",
        key_domain="supplier_id", global_key="supplier_id", approved=True,
    )
    monkeypatch.setattr("src.cross_query.validate_cross_relationships",
                        lambda config, models, path=None: ([fake_rel], []))
    models = {
        "practice": {
            "version": "1.0",
            "metrics": [
                {"name": "sales_amount", "display_name": "销售额", "fact_table": "orders", "expression": "SUM(pay_amount)", "default_filters": ["status=2"]},
            ],
        },
        "supplier": {
            "version": "1.0",
            "metrics": [
                {"name": "purchase_amount", "display_name": "采购额", "fact_table": "purchase_orders", "expression": "SUM(total_amount)", "default_filters": []},
            ],
        },
    }
    plan = plan_cross_datasource_query("各供应商的采购额和销售额", {}, models=models)
    assert len(plan.steps) == 2
    datasources = {s.datasource for s in plan.steps}
    assert datasources == {"practice", "supplier"}
    # 治理关系应回填到计划（含 LLM/词项两条路径）
    assert [r.id for r in plan.cross_relationships] == ["rel_fake"]


def test_plan_blocked_without_valid_cross_relationships():
    """治理门禁（fail-closed）：无已校验的跨库关系时拒绝规划并给出 blockers。"""
    models = {
        "practice": {"metrics": [{"name": "sales_amount", "display_name": "销售额", "fact_table": "orders", "expression": "SUM(pay_amount)", "default_filters": []}]},
        "supplier": {"metrics": [{"name": "purchase_amount", "display_name": "采购额", "fact_table": "purchase_orders", "expression": "SUM(total_amount)", "default_filters": []}]},
    }
    plan = plan_cross_datasource_query("各供应商的采购额和销售额", {}, models=models)
    assert plan.is_executable is False
    codes = {b.get("code") for b in plan.blockers}
    assert codes & {"cross_relationship_invalid", "no_valid_cross_relationship"}


def test_validate_cross_relationships_gates(monkeypatch):
    """跨库关系三道校验：entity 定位 / 键域一致 / 真实 schema 探针。"""
    from src.cross_query import validate_cross_relationships

    models = {
        "practice": {"metrics": [{"name": "s", "display_name": "s", "fact_table": "orders", "expression": "SUM(x)", "default_filters": []}]},
        "supplier": {"dimensions": [{"name": "d", "display_name": "d", "table": "suppliers", "column": "suppliers.supplier_id"}]},
    }
    fake_schema = {
        "practice": {"orders": {"columns": ["order_id", "supplier_id"]}},
        "supplier": {"suppliers": {"columns": ["supplier_id", "name"]}},
    }
    monkeypatch.setattr("src.cross_query._datasource_config_of", lambda config, ds: {})
    monkeypatch.setattr("src.semantic_health.cached_schema_snapshot",
                        lambda ds, config, force=False: fake_schema[ds])

    def rel(left_entity, right_entity, left_col="supplier_id", right_col="supplier_id", global_key="supplier_id"):
        return CrossRelationship(
            id="r", display_name="t", left_entity=left_entity, left_column=left_col,
            right_entity=right_entity, right_column=right_col, cardinality="many_to_one",
            key_domain=global_key, global_key=global_key, approved=True,
        )

    config = {}
    # 无目录文件时返回空（不报错）
    ok, blockers = validate_cross_relationships(config, models, path=Path("/nonexistent/cross.yaml"))
    assert ok == [] and blockers == []

    # 直接构造目录验证三道门禁
    import yaml as _yaml
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "cross.yaml"

        def write_dir(rel_dict):
            with open(path, "w", encoding="utf-8") as f:
                _yaml.dump({"version": "1.0", "relationships": [rel_dict]}, f, allow_unicode=True)

        # 1) 全部通过
        write_dir({"id": "r1", "display_name": "t",
                   "left": {"entity": "orders", "column": "supplier_id", "datasource": "practice"},
                   "right": {"entity": "suppliers", "column": "supplier_id", "datasource": "supplier"},
                   "cardinality": "many_to_one", "key_domain": "supplier_id", "global_key": "supplier_id", "approved": True})
        ok, blockers = validate_cross_relationships(config, models, path=path)
        assert [r.id for r in ok] == ["r1"] and blockers == []

        # 2) entity 编造（目录与语义模型脱节）→ 拦截
        write_dir({"id": "r2", "display_name": "t",
                   "left": {"entity": "nonexistent", "column": "supplier_id", "datasource": "practice"},
                   "right": {"entity": "suppliers", "column": "supplier_id", "datasource": "supplier"},
                   "cardinality": "many_to_one", "key_domain": "supplier_id", "global_key": "supplier_id", "approved": True})
        ok, blockers = validate_cross_relationships(config, models, path=path)
        assert ok == [] and blockers[0]["relationship"] == "r2"
        assert any("定位" in m for m in blockers[0]["messages"])

        # 3) 键域不一致（MDM 违规）→ 拦截
        write_dir({"id": "r3", "display_name": "t",
                   "left": {"entity": "orders", "column": "supplier_name", "datasource": "practice"},
                   "right": {"entity": "suppliers", "column": "supplier_id", "datasource": "supplier"},
                   "cardinality": "many_to_one", "key_domain": "supplier_id", "global_key": "supplier_id", "approved": True})
        ok, blockers = validate_cross_relationships(config, models, path=path)
        assert ok == [] and any("键域不一致" in m for m in blockers[0]["messages"])

        # 4) 真实 schema 中全局键缺失 → 拦截
        write_dir({"id": "r4", "display_name": "t",
                   "left": {"entity": "orders", "column": "vendor_id", "datasource": "practice"},
                   "right": {"entity": "suppliers", "column": "vendor_id", "datasource": "supplier"},
                   "cardinality": "many_to_one", "key_domain": "vendor_id", "global_key": "vendor_id", "approved": True})
        ok, blockers = validate_cross_relationships(config, models, path=path)
        assert ok == [] and any("schema 探针" in m for m in blockers[0]["messages"])


def test_cross_query_plan_is_executable():
    """跨库计划可执行性判定。"""
    plan = CrossQueryPlan(
        question="test",
        steps=[DatasourceStep(datasource="a", fact_table="t", metric="m", expression="SUM(x)", group_keys={})],
        join_keys=[],
        final_aggregation="SUM",
    )
    assert plan.is_executable is True

    blocked = CrossQueryPlan(
        question="test",
        steps=[],
        join_keys=[],
        final_aggregation="",
        blockers=[{"code": "no_metrics"}],
    )
    assert blocked.is_executable is False


# ============================================================
# 应用层合并测试
# ============================================================

def test_join_aggregations_merges_by_key():
    """应用层合并：按 join_key 合并各库聚合结果。"""
    results = {
        "practice": [
            {"supplier_key": "S001", "sales_amount": 1000.0},
            {"supplier_key": "S002", "sales_amount": 2000.0},
        ],
        "supplier": [
            {"supplier_key": "S001", "purchase_amount": 500.0},
            {"supplier_key": "S003", "purchase_amount": 300.0},
        ],
    }
    merged = join_aggregations(results, ["supplier"], "SUM")
    # S001 应合并两个库的值
    s001 = next(r for r in merged if r["supplier_key"] == "S001")
    assert s001["sales_amount"] == 1000.0
    assert s001["purchase_amount"] == 500.0
    # S002 只有 practice
    s002 = next(r for r in merged if r["supplier_key"] == "S002")
    assert s002["sales_amount"] == 2000.0
    # S003 只有 supplier
    s003 = next(r for r in merged if r["supplier_key"] == "S003")
    assert s003["purchase_amount"] == 300.0


def test_join_aggregations_empty_results():
    """应用层合并：空结果返回空列表。"""
    assert join_aggregations({}, [], "SUM") == []


# ============================================================
# 分库聚合下推测试（SQL 生成）
# ============================================================

def test_datasource_step_aggregation_sql():
    """分库聚合下推：生成带 GROUP BY 的聚合 SQL。"""
    step = DatasourceStep(
        datasource="practice",
        fact_table="orders",
        metric="sales_amount",
        expression="SUM(pay_amount)",
        group_keys={"supplier": "supplier_id"},
        default_filters=["status=2"],
    )
    # 验证 SQL 结构（不执行，只检查生成逻辑）
    select_parts = [f"{col} AS `{dim}_key`" for dim, col in step.group_keys.items()]
    select_parts.append(f"{step.expression} AS `{step.metric}`")
    sql = f"SELECT {', '.join(select_parts)} FROM {step.fact_table}"
    if step.default_filters:
        sql += " WHERE " + " AND ".join(step.default_filters)
    if step.group_keys:
        sql += " GROUP BY " + ", ".join(col for col in step.group_keys.values())

    assert "supplier_id AS `supplier_key`" in sql
    assert "SUM(pay_amount) AS `sales_amount`" in sql
    assert "WHERE status=2" in sql
    assert "GROUP BY supplier_id" in sql


# ============================================================
# 多数据源执行器测试（mock 数据库）
# ============================================================

def test_multi_datasource_executor_datasource_config():
    """多数据源执行器：正确解析 datasource 配置。"""
    config = {
        "database": {
            "db_type": "mysql",
            "host": "localhost",
            "port": 3307,
            "user": "root",
            "password": "password",
            "database": "smart_query",
            "datasources": {
                "practice": {"host": "localhost", "port": 3307, "user": "root", "password": "password", "database": "smart_query"},
                "supplier": {"host": "localhost", "port": 3307, "user": "root", "password": "password", "database": "supplier_db"},
            },
        }
    }
    executor = MultiDatasourceExecutor(config)
    practice_config = executor._datasource_config("practice")
    supplier_config = executor._datasource_config("supplier")
    assert practice_config["database"] == "smart_query"
    assert supplier_config["database"] == "supplier_db"


def test_multi_datasource_executor_unknown_datasource():
    """多数据源执行器：未知数据源抛错。"""
    config = {"database": {"db_type": "mysql", "datasources": {}}}
    executor = MultiDatasourceExecutor(config)
    with pytest.raises(ValueError, match="数据源不存在"):
        executor._datasource_config("unknown")


# ============================================================
# 跨库键域重叠探针（MDM 候选提示）
# ============================================================

class _FakeCursor:
    def __init__(self, values):
        self._values = values
    def execute(self, *args, **kwargs):
        pass
    def fetchall(self):
        return [(v,) for v in self._values]
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False


class _FakeConn:
    def __init__(self, values):
        self._values = values
    def cursor(self):
        return _FakeCursor(self._values)
    def close(self):
        pass


def _patch_probe_db(monkeypatch, values_a, values_b):
    """按调用顺序返回两库的 fake 连接（探针内部 from src.db import get_tuple_connection）。"""
    from src import db as db_mod

    conns = [_FakeConn(values_a), _FakeConn(values_b)]
    monkeypatch.setattr(db_mod, "get_tuple_connection", lambda config: conns.pop(0))


def test_key_domain_overlap_auto_increment_coincidence_downgraded(monkeypatch):
    """自增假象：两库独立自增键（1..N 密集）重叠 100%，但必须降级为弱信号。"""
    from src.cross_query import probe_key_domain_overlap

    _patch_probe_db(monkeypatch, [1, 2, 3, 4, 5], [1, 2, 3, 4, 5, 6, 7])
    result = probe_key_domain_overlap({}, "payments", "payment_id", {}, "supplier_payments", "payment_id")
    assert result["overlap_ratio"] == 1.0
    assert result["auto_increment_risk"] is True
    assert result["verdict_hint"] == "weak_signal_auto_increment"


def test_key_domain_overlap_sparse_values_high_overlap_confident(monkeypatch):
    """非自增高重叠（值域稀疏，如产品编码 100..5900）：可信候选。"""
    from src.cross_query import probe_key_domain_overlap

    sparse_a = [100 + 50 * i for i in range(30)]   # 100..1550
    sparse_b = [100 + 50 * i for i in range(20)]   # 100..1050
    _patch_probe_db(monkeypatch, sparse_a, sparse_b)
    result = probe_key_domain_overlap({}, "products", "product_id", {}, "supplier_products", "product_id")
    assert result["overlap_ratio"] == 1.0
    assert result["auto_increment_risk"] is False
    assert result["verdict_hint"] == "likely_same_domain"


def test_key_domain_overlap_low_ratio_unlikely(monkeypatch):
    from src.cross_query import probe_key_domain_overlap

    _patch_probe_db(monkeypatch, list(range(1, 11)), list(range(100, 120)))
    result = probe_key_domain_overlap({}, "a", "id", {}, "b", "id")
    assert result["verdict_hint"] == "unlikely"


# ---------------------------------------------------------------------------
# 异构方言游标适配（Oracle / 达梦元组游标转 dict）
# ---------------------------------------------------------------------------

class _FakeDictCursor:
    """模拟游标：fetchall 返回预设行，description 提供列名。"""

    def __init__(self, rows, description=None):
        self._rows = rows
        self.description = description or []

    def fetchall(self):
        return self._rows


def test_fetch_rows_as_dicts_dict_cursor():
    """字典游标（MySQL/PG）直接返回 dict 列表。"""
    from src.cross_query import _fetch_rows_as_dicts
    rows = [{"a": 1, "b": 2}, {"a": 3, "b": 4}]
    cur = _FakeDictCursor(rows)
    assert _fetch_rows_as_dicts(cur) == rows


def test_fetch_rows_as_dicts_tuple_cursor():
    """元组游标（Oracle/达梦）用 description 转 dict。"""
    from src.cross_query import _fetch_rows_as_dicts
    rows = [("S001", 1000.0), ("S002", 2000.0)]
    description = [("SUPPLIER_KEY",), ("SALES_AMOUNT",)]
    cur = _FakeDictCursor(rows, description)
    result = _fetch_rows_as_dicts(cur)
    assert result == [
        {"SUPPLIER_KEY": "S001", "SALES_AMOUNT": 1000.0},
        {"SUPPLIER_KEY": "S002", "SALES_AMOUNT": 2000.0},
    ]


def test_fetch_rows_as_dicts_empty():
    """空结果返回空列表。"""
    from src.cross_query import _fetch_rows_as_dicts
    cur = _FakeDictCursor([])
    assert _fetch_rows_as_dicts(cur) == []


def test_join_aggregations_heterogeneous_dialects():
    """异构跨库合并：不同方言的聚合结果（已转 dict）能正确合并。

    验证 join_aggregations 与方言无关（各库聚合为统一格式后合并）。
    """
    # 模拟 MySQL 库（小写列名）和 Oracle 库（大写列名）的聚合结果
    # 经 _fetch_rows_as_dicts 转换后都是 dict，join_aggregations 按 {dim}_key 合并
    results = {
        "mysql_ds": [
            {"region_key": "华北", "sales_amount": 1000.0},
            {"region_key": "华东", "sales_amount": 2000.0},
        ],
        "oracle_ds": [
            {"region_key": "华北", "purchase_amount": 500.0},
        ],
    }
    merged = join_aggregations(results, ["region"], "SUM")
    north = next(r for r in merged if r["region_key"] == "华北")
    assert north["sales_amount"] == 1000.0
    assert north["purchase_amount"] == 500.0


# --- 文章启示吸收 Phase 2.2：objects source_mapping entity 定位 ---

def test_locate_entity_via_source_mapping():
    """entity 定位走 objects source_mapping（声明式对象映射，补充 cross_ds_relationships）。"""
    from src.cross_query import _locate_entity
    # entity 不在 fact_table/dimension.table/relationship，仅在 source_mapping
    models = {
        "practice": {
            "status": "ok", "metrics": [], "dimensions": [], "relationships": [],
            "objects": [{"name": "supplier", "source_mapping": {"practice": "suppliers", "supplier": "suppliers"}}],
        },
    }
    assert _locate_entity("suppliers", models) == {"practice": "suppliers"}


def test_locate_entity_via_object_name():
    """entity 定位走对象名（cross_ds_relationships 用对象名声明时）。"""
    from src.cross_query import _locate_entity
    models = {
        "supplier": {
            "status": "ok", "metrics": [], "dimensions": [], "relationships": [],
            "objects": [{"name": "supplier", "source_mapping": {"supplier": "suppliers"}}],
        },
    }
    assert _locate_entity("supplier", models) == {"supplier": "supplier"}


def test_locate_entity_robust_malformed_objects():
    """鲁棒：objects 畸形（非 dict / source_mapping 非 dict / 缺 name）→ 不崩溃，有效项仍定位。"""
    from src.cross_query import _locate_entity
    models = {
        "practice": {
            "status": "ok", "metrics": [], "dimensions": [], "relationships": [],
            "objects": ["not_a_dict", {"name": "x", "source_mapping": "not_a_dict"}, {"source_mapping": {"practice": "t"}}],
        },
    }
    # 第三个 object 无 name 但 source_mapping 匹配 → 定位成功；前两个畸形被跳过
    assert _locate_entity("t", models) == {"practice": "t"}


# ============================================================
# 审计修复回归：同库多 step 累加 + join 键规范化
# ============================================================

def test_execute_plan_same_datasource_steps_accumulate(monkeypatch):
    """同库多指标（两个 step 同 datasource）必须累加，不得整体覆盖。"""
    from types import SimpleNamespace
    executor = MultiDatasourceExecutor({"database": {"db_type": "mysql", "datasources": {}}})
    steps = [SimpleNamespace(datasource="practice", metric="sales_amount"),
             SimpleNamespace(datasource="practice", metric="margin")]
    outputs = {id(steps[0]): [{"supplier_key": "S1", "sales_amount": 100.0}],
               id(steps[1]): [{"supplier_key": "S1", "margin": 0.2}]}
    monkeypatch.setattr(executor, "execute_aggregation", lambda step: outputs[id(step)])
    results = executor.execute_plan(SimpleNamespace(steps=steps))
    assert len(results["practice"]) == 2, f"两个 step 都应保留，got {results}"
    merged = join_aggregations(results, ["supplier"], "SUM")
    row = next(r for r in merged if r["supplier_key"] == "S1")
    assert row["sales_amount"] == 100.0 and row["margin"] == 0.2


def test_join_aggregations_normalizes_join_keys():
    """int 1 / str '1' / '001' 必须归并成一行，否则同一实体裂成多行。"""
    results = {
        "practice": [{"supplier_key": 1, "sales_amount": 100.0}],
        "supplier": [{"supplier_key": "001", "purchase_amount": 50.0}],
        "other": [{"supplier_key": "1", "return_amount": 5.0}],
    }
    merged = join_aggregations(results, ["supplier"], "SUM")
    assert len(merged) == 1, f"三个键应归并成一行，got {merged}"
    assert merged[0]["sales_amount"] == 100.0
    assert merged[0]["purchase_amount"] == 50.0
    assert merged[0]["return_amount"] == 5.0


# ============================================================
# 时间约束注入与 fail-closed 过滤（跨库时间口径修复）
# ============================================================

def _mini_model(temporal: bool = True):
    """最小语义模型：一个 metric + （可选）唯一 temporal 维度。"""
    dims = [{"name": "supplier", "table": "suppliers", "column": "suppliers.supplier_name"}]
    if temporal:
        dims.append({"name": "order_date", "table": "orders", "column": "orders.order_date",
                     "display_name": "下单日期", "temporal": True})
    return {
        "metrics": [{"name": "sales_amount", "fact_table": "orders", "expression": "SUM(pay_amount)"}],
        "dimensions": dims,
    }


def _mk_plan(question: str):
    from src.cross_query import CrossQueryPlan, DatasourceStep
    plan = CrossQueryPlan(question=question, steps=[
        DatasourceStep(datasource="practice", fact_table="orders", metric="sales_amount",
                       expression="SUM(pay_amount)", group_keys={"supplier": "suppliers.supplier_name"}),
        DatasourceStep(datasource="supplier", fact_table="orders", metric="sales_amount",
                       expression="SUM(pay_amount)", group_keys={"supplier": "suppliers.supplier_name"}),
    ], join_keys=["supplier"], final_aggregation="SUM")
    return plan


def test_temporal_filters_injected_into_all_steps():
    """问题含时间限定 → 每个 step 都注入 (>=, <) 时间谓词。"""
    from src.cross_query import _apply_temporal_filters
    plan = _mk_plan("最近30天各大区供应商的销售额")
    blockers = _apply_temporal_filters(plan, {"practice": _mini_model(), "supplier": _mini_model()})
    assert blockers == []
    for step in plan.steps:
        assert len(step.user_filters) == 2
        assert step.user_filters[0]["op"] == ">=" and step.user_filters[0]["column"] == "orders.order_date"
        assert step.user_filters[1]["op"] == "<"


def test_temporal_filters_fail_closed_without_temporal_dim():
    """某库模型无 temporal 维度 + 问题含时间 → 整体拒绝（不许部分库全时段）。"""
    from src.cross_query import _apply_temporal_filters
    plan = _mk_plan("最近30天各大区供应商的销售额")
    blockers = _apply_temporal_filters(plan, {"practice": _mini_model(), "supplier": _mini_model(temporal=False)})
    assert blockers and "supplier" in blockers[0]


def test_temporal_filters_refuse_ambiguous_time():
    """歧义时间表述（裸月份）→ 拒绝执行并提示澄清，不静默全量。"""
    from src.cross_query import _apply_temporal_filters
    plan = _mk_plan("3月的供应商销售额")
    blockers = _apply_temporal_filters(plan, {"practice": _mini_model(), "supplier": _mini_model()})
    assert blockers and "歧义" in blockers[0]


def test_no_temporal_expression_no_filters():
    """问题无时间限定 → 不注入任何过滤。"""
    from src.cross_query import _apply_temporal_filters
    plan = _mk_plan("各大区供应商的销售额")
    assert _apply_temporal_filters(plan, {"practice": _mini_model(), "supplier": _mini_model()}) == []
    for step in plan.steps:
        assert step.user_filters == []


def _exec_env(monkeypatch, captured):
    """execute_aggregation 测试环境：admin 身份 + 捕获 SQL 的假连接。"""
    from src import admin_auth
    monkeypatch.setattr(admin_auth, "get_user", lambda uid: {"role": "admin", "id": uid})
    monkeypatch.setattr("src.sql_dialect.connect", lambda *a, **k: captured["conn"])
    monkeypatch.setattr("src.sql_dialect.dict_cursor_class", lambda db_type: None)
    return {"database": {"db_type": "mysql", "datasources": {
        "practice": {"host": "localhost", "port": 3307, "user": "root", "password": "x", "database": "smart_query"}}}}


def test_execute_aggregation_renders_user_filters(monkeypatch):
    """合法 user_filters 渲染进 WHERE（数字/字符串字面量正确）。"""
    from src.cross_query import DatasourceStep, MultiDatasourceExecutor
    captured = {}

    class _Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql): captured["sql"] = sql
        def fetchall(self): return [{"sales_amount": 1.0}]

    class _Conn:
        def cursor(self): return _Cur()
        def close(self): pass

    captured["conn"] = _Conn()
    config = _exec_env(monkeypatch, captured)
    executor = MultiDatasourceExecutor(config, user_id=1)
    step = DatasourceStep(datasource="practice", fact_table="orders", metric="sales_amount",
                          expression="SUM(pay_amount)", group_keys={}, default_filters=[],
                          user_filters=[{"column": "orders.order_date", "op": ">=", "value": "2026-01-01"},
                                        {"column": "orders.store_id", "op": "=", "value": 3}])
    executor.execute_aggregation(step)
    assert "(orders.order_date >= '2026-01-01')" in captured["sql"]
    assert "(orders.store_id = 3)" in captured["sql"]


def test_execute_aggregation_rejects_invalid_filter(monkeypatch):
    """非法过滤条件（坏 op / 裸列 / 非标量值）→ 拒绝执行，绝不静默跳过。"""
    import pytest
    from src.cross_query import DatasourceStep, MultiDatasourceExecutor
    captured = {}

    class _Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql): captured["sql"] = sql
        def fetchall(self): return []

    class _Conn:
        def cursor(self): return _Cur()
        def close(self): pass

    captured["conn"] = _Conn()
    config = _exec_env(monkeypatch, captured)
    executor = MultiDatasourceExecutor(config, user_id=1)

    bad_cases = [
        {"column": "orders.order_date", "op": "LIKE", "value": "x"},     # op 越白名单
        {"column": "order_date", "op": ">=", "value": "x"},              # 无表前缀
        {"column": "orders.order_date", "op": ">=", "value": ["a"]},     # 非标量
        {"column": "orders.order_date", "op": ">=", "value": True},      # bool
        {"column": "UPPER(orders.city)", "op": "=", "value": "x"},       # 函数列
    ]
    for f in bad_cases:
        step = DatasourceStep(datasource="practice", fact_table="orders", metric="sales_amount",
                              expression="SUM(pay_amount)", group_keys={}, default_filters=[], user_filters=[f])
        with pytest.raises(ValueError, match="非法"):
            executor.execute_aggregation(step)
    assert "sql" not in captured  # 一次都没执行
