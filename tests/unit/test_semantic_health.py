from src.semantic_health import semantic_health_report

class _FakeCursor:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []

    def execute(self, sql, args=None):
        self.executed.append(sql)

    def fetchone(self):
        return self.rows[len(self.executed) - 1]

    def close(self):
        pass


class _FakeConnection:
    def __init__(self, rows):
        self._rows = rows

    def cursor(self):
        return _FakeCursor(self._rows)


COMPLETE_MODEL = {
    "version": "1.0.0", "status": "approved", "datasource": "d1",
    "metrics": [{"name": "m", "datasource": "d1", "expression": "SUM(f.x)", "fact_table": "f", "grain": "f", "verification_status": "approved", "allowed_dimensions": [], "default_filters": []}],
    "dimensions": [],
    "relationships": [{"name": "r", "datasource": "d1", "from": "f.parent_id", "to": "p.id", "type": "many_to_one", "join_sql": "f JOIN p"}],
}
SCHEMA = {"tables": {"f": ["x", "parent_id"], "p": ["id"]}}


def test_complete_model_with_snapshot_is_ready_for_review():
    report = semantic_health_report(COMPLETE_MODEL, schema=SCHEMA)
    assert report["verdict"] == "ready_for_review"
    assert report["blocking"] == []
    assert report["metrics"][0]["blocking_count"] == 0


def test_unverified_expression_flags_metric_without_blocking_model():
    """分层语义：UNVERIFIED 表达式 → 指标级不可用（unresolved），但不阻断整个模型。

    治理链路只选 approved 指标，未确认指标天然被排除；
    停用整个模型（verdict=blocked）专属于物理映射/结构错误。
    """
    unverified = {**COMPLETE_MODEL["metrics"][0], "expression": "UNVERIFIED: pending"}
    model = {**COMPLETE_MODEL, "metrics": [unverified]}
    report = semantic_health_report(model, schema=SCHEMA)
    assert report["verdict"] != "blocked"
    assert report["metrics"][0]["unresolved"] is True
    assert unverified["name"] in report["unresolved_metrics"]
    assert unverified["name"] not in report["usable_metrics"]


def test_missing_schema_snapshot_blocks_rather_than_passes():
    report = semantic_health_report(COMPLETE_MODEL, schema=None)
    assert report["verdict"] == "blocked"
    assert any(issue["code"] == "schema_snapshot_missing" for issue in report["blocking"])


def test_cardinality_snapshot_mismatch_requires_data_review_not_block():
    mismatch_rel = {**COMPLETE_MODEL["relationships"][0], "type": "one_to_one"}
    model = {**COMPLETE_MODEL, "relationships": [mismatch_rel]}
    conn = _FakeConnection([
        {"n": 10, "d": 10, "nulls": 0},
        {"n": 10, "d": 4, "nulls": 0},
    ])
    report = semantic_health_report(model, schema=SCHEMA, connection=conn)
    assert report["verdict"] == "needs_data_review"
    assert report["blocking"] == []
    assert report["advisory"][0]["declared"] == "one_to_one"


def test_probe_failure_counts_as_blocking():
    broken_rel = {**COMPLETE_MODEL["relationships"][0], "from": "f.missing"}
    model = {**COMPLETE_MODEL, "relationships": [broken_rel]}
    conn = _FakeConnection([])
    report = semantic_health_report(model, schema=SCHEMA, connection=conn)
    assert report["verdict"] == "blocked"
    assert any(issue["code"] == "relationship_schema_unverified" for issue in report["blocking"])
