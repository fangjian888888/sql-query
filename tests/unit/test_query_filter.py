import pytest

from src.query_filter import FilterError, build_fact_predicates, validate_user_filters


CATALOG = {
    "order_date": {"name": "order_date", "table": "orders", "column": "orders.order_date"},
    "month": {"name": "month", "table": "orders", "column": "DATE_FORMAT(order_date, '%Y-%m')"},
    "store": {"name": "store", "table": "stores", "column": "stores.name"},
}


def test_quoted_values_are_escaped_by_sqlglot():
    predicates = build_fact_predicates(
        [{"dimension": "order_date", "op": "=", "value": "O'Brien"}],
        "orders",
        CATALOG,
    )
    assert len(predicates) == 1
    # The literal must remain inside a quoted literal, never break out of it.
    assert "O" in predicates[0] and "Brien" in predicates[0]
    assert predicates[0].count("'") % 2 == 0


def test_in_and_between_render_predicates():
    predicates = build_fact_predicates(
        [
            {"dimension": "order_date", "op": "in", "value": [1, 2, 3]},
            {"dimension": "order_date", "op": "between", "value": ["2025-01-01", "2025-01-31"]},
        ],
        "orders",
        CATALOG,
    )
    assert "IN" in predicates[0].upper()
    assert "BETWEEN" in predicates[1].upper()


def test_expression_dimension_is_rejected_as_filter_key():
    with pytest.raises(FilterError):
        build_fact_predicates(
            [{"dimension": "month", "op": "=", "value": "2025-01"}],
            "orders",
            CATALOG,
        )


def test_cross_table_dimension_filter_is_rejected():
    # store lives on stores, not on orders: substituting store_id would
    # mismatch value domains (name vs numeric id), so it must be refused.
    with pytest.raises(FilterError):
        build_fact_predicates(
            [{"dimension": "store", "op": "=", "value": "旗舰店"}],
            "orders",
            CATALOG,
        )


def test_op_whitelist_and_shape_checks():
    assert validate_user_filters([{"dimension": "d", "op": "=", "value": 1}])
    with pytest.raises(FilterError):
        validate_user_filters([{"dimension": "d", "op": "LIKE", "value": "%x%"}])
    with pytest.raises(FilterError):
        validate_user_filters([{"dimension": "d", "op": "in", "value": []}])
    with pytest.raises(FilterError):
        validate_user_filters([{"dimension": "d", "op": "between", "value": [1]}])
    with pytest.raises(FilterError):
        validate_user_filters([{"dimension": "d", "op": "is_null", "value": 1}])


def test_boolean_and_none_literals_are_rejected():
    with pytest.raises(FilterError):
        validate_user_filters([{"dimension": "d", "op": "=", "value": True}])
    with pytest.raises(FilterError):
        validate_user_filters([{"dimension": "d", "op": "=", "value": None}])
