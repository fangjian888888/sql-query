from src.knowledge_retrieval import load_semantic_layer
from src.semantic_validation import validate_semantic_model, validate_semantic_schema, validate_relationship_cardinality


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


def test_current_model_is_not_misrepresented_as_production_approved():
    issues = validate_semantic_model(load_semantic_layer())
    codes = {item["code"] for item in issues}
    assert "model_not_approved" in codes
    # Contract fields are now present; approval remains intentionally blocked.
    assert "metric_contract_missing" not in codes
    assert "metric_not_approved" in codes


def test_unresolved_expression_and_source_mismatch_are_blocked():
    model = {
        "status": "approved", "datasource": "d1",
        "metrics": [{"name": "m", "datasource": "d2", "expression": "UNVERIFIED: pending", "fact_table": "f", "grain": "f", "verification_status": "approved", "allowed_dimensions": [], "default_filters": []}],
        "dimensions": [], "relationships": [],
    }
    issues = validate_semantic_model(model)
    codes = {item["code"] for item in issues}
    assert "catalog_source_mismatch" in codes
    assert "unresolved_expression" in codes


def test_duplicate_names_and_dimension_table_mismatch_are_blocked():
    model = {
        "status": "approved", "datasource": "d1",
        "metrics": [],
        "dimensions": [
            {"name": "d", "datasource": "d1", "table": "a", "column": "b.id"},
            {"name": "d", "datasource": "d1", "table": "a", "column": "a.name"},
        ], "relationships": [],
    }
    codes = {item["code"] for item in validate_semantic_model(model)}
    assert "duplicate_definition" in codes
    assert "dimension_table_mismatch" in codes


def test_cardinality_mismatch_between_declared_and_observed_is_reported():
    model = {"relationships": [{"name": "orders_to_refunds", "from": "orders.order_id", "to": "refunds.order_id", "type": "one_to_one"}]}
    schema = {"tables": {"orders": ["order_id"], "refunds": ["order_id"]}}
    conn = _FakeConnection([
        {"n": 3000, "d": 3000, "nulls": 0},   # left endpoint unique
        {"n": 300, "d": 286, "nulls": 0},    # right endpoint duplicated
    ])
    findings = validate_relationship_cardinality(model, schema, conn)
    assert findings[0]["code"] == "cardinality_snapshot_mismatch"
    assert findings[0]["declared"] == "one_to_one"
    assert findings[0]["observed"] == "one_to_many"
    assert findings[0]["evidence"] == "snapshot_only"


def test_matching_cardinality_reports_snapshot_evidence_not_constraint():
    model = {"relationships": [{"name": "orders_to_stores", "from": "orders.store_id", "to": "stores.store_id", "type": "many_to_one"}]}
    schema = {"tables": {"orders": ["store_id"], "stores": ["store_id"]}}
    conn = _FakeConnection([
        {"n": 1000, "d": 30, "nulls": 0},
        {"n": 30, "d": 30, "nulls": 0},
    ])
    findings = validate_relationship_cardinality(model, schema, conn)
    assert findings[0]["code"] == "cardinality_snapshot_matches"
    assert findings[0]["observed"] == "many_to_one"


def test_relationship_endpoint_absent_from_schema_is_never_probed():
    model = {"relationships": [{"name": "bad", "from": "orders.missing", "to": "stores.store_id", "type": "many_to_one"}]}
    schema = {"tables": {"orders": ["order_id"], "stores": ["store_id"]}}
    conn = _FakeConnection([])
    findings = validate_relationship_cardinality(model, schema, conn)
    assert findings[0]["code"] == "relationship_schema_unverified"
    assert conn.cursor().executed == []


def test_expression_string_literals_are_not_mistaken_for_columns():
    model = {"metrics": [], "dimensions": [{"table": "orders", "column": "DATE_FORMAT(order_date, '%Y-%m')"}], "relationships": []}
    schema = {"tables": {"orders": ["order_date"]}}
    assert validate_semantic_schema(model, schema) == []


def test_physical_schema_references_are_checked():
    model = {
        "metrics": [{"fact_table": "orders", "expression": "SUM(orders.amount)"}],
        "dimensions": [{"table": "stores", "column": "stores.missing"}],
        "relationships": [{"from": "orders.store_id", "to": "stores.store_id"}],
    }
    schema = {"tables": {"orders": ["order_id", "store_id"], "stores": ["store_id", "name"]}}
    codes = {item["code"] for item in validate_semantic_schema(model, schema)}
    assert "physical_column_missing" in codes


def test_missing_schema_snapshot_is_not_treated_as_valid():
    issues = validate_semantic_schema({}, {})
    assert issues[0]["code"] == "schema_snapshot_missing"


def test_relationship_cardinality_is_checked():
    model = {
        "status": "approved",
        "metrics": [],
        "dimensions": [],
        "relationships": [{"name": "bad", "from": "a.id", "to": "b.id", "type": "unknown", "join_sql": "a JOIN b ON a.id=b.id"}],
    }
    issues = validate_semantic_model(model)
    assert any(item["code"] == "relationship_cardinality_invalid" for item in issues)


def test_sample_limit_bounds_probe_scan():
    """sample_limit 真正下发到探针 SQL（子查询采样），大表不再整表扫描。"""
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE orders (store_id INTEGER)")
    # 5000 行，store_id 全唯一 → 全表视角 many_to_one 不成立；采样 1000 行内同样唯一
    conn.executemany("INSERT INTO orders VALUES (?)", [(i,) for i in range(5000)])
    conn.execute("CREATE TABLE stores (store_id INTEGER)")
    conn.executemany("INSERT INTO stores VALUES (?)", [(i,) for i in range(5000)])
    conn.commit()
    model = {"relationships": [{"name": "r", "from": "orders.store_id", "to": "stores.store_id", "type": "many_to_one"}]}
    schema = {"orders": {"columns": {"store_id"}}, "stores": {"columns": {"store_id"}}}
    findings = validate_relationship_cardinality(model, schema, conn, sample_limit=1000)
    f = [x for x in findings if x["code"].startswith("cardinality")][0]
    assert f["left_rows"] == 1000  # 采样生效：不是 5000
    assert f["evidence"] == "snapshot_only"
