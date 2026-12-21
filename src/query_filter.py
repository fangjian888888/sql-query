"""Structured user filters: whitelist ops, sqlglot-escaped values, per-fact keys.

Filters arrive as data (dimension/op/value), never as SQL strings. Values are
turned into sqlglot literal nodes so escaping is delegated to the parser, and
a filter must be applicable to every fact in the recipe so that all facts keep
the same scope (no per-fact filter splitting).
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

import sqlglot
from sqlglot import exp


class FilterError(ValueError):
    """Raised when a structured filter cannot be safely compiled."""


_ALLOWED_OPS = {"=", "!=", ">", ">=", "<", "<=", "in", "between", "is_null", "is_not_null"}


def _column_expression(reference: str) -> exp.Column:
    try:
        node = sqlglot.parse_one(reference, read="mysql", into=exp.Column)
    except Exception as exc:
        raise FilterError(f"过滤列 {reference!r} 不是合法列引用") from exc
    if not isinstance(node, exp.Column):
        raise FilterError(f"过滤列 {reference!r} 不是合法列引用")
    return node


def _literal(value: Any) -> exp.Literal:
    if isinstance(value, bool):
        raise FilterError("布尔值不允许作为过滤字面量")
    if isinstance(value, int):
        return exp.Literal.number(str(value))
    if isinstance(value, (float, Decimal)):
        return exp.Literal.number(repr(value))
    if isinstance(value, str):
        return exp.Literal.string(value)
    raise FilterError(f"不支持的过滤值类型：{type(value).__name__}")


def _predicate(column: exp.Column, op: str, value: Any) -> exp.Expression:
    if op == "=":
        return exp.EQ(this=column, expression=_literal(value))
    if op == "!=":
        return exp.NEQ(this=column, expression=_literal(value))
    if op == ">":
        return exp.GT(this=column, expression=_literal(value))
    if op == ">=":
        return exp.GTE(this=column, expression=_literal(value))
    if op == "<":
        return exp.LT(this=column, expression=_literal(value))
    if op == "<=":
        return exp.LTE(this=column, expression=_literal(value))
    if op == "in":
        if not isinstance(value, list) or not value:
            raise FilterError("in 操作需要非空列表值")
        return exp.In(this=column, expressions=[_literal(item) for item in value])
    if op == "between":
        if not isinstance(value, list) or len(value) != 2:
            raise FilterError("between 操作需要 [下界, 上界]")
        return exp.Between(this=column, low=_literal(value[0]), high=_literal(value[1]))
    if op == "is_null":
        return exp.Is(this=column, expression=exp.Null())
    if op == "is_not_null":
        return exp.Not(this=exp.Is(this=column, expression=exp.Null()))
    raise FilterError(f"不支持的操作符：{op!r}")


def validate_user_filters(user_filters: Any) -> list[dict[str, Any]]:
    """Shape-check filters without binding them to any fact."""
    if user_filters is None:
        return []
    if not isinstance(user_filters, list):
        raise FilterError("过滤器必须是列表")
    validated = []
    for item in user_filters:
        if not isinstance(item, dict) or "dimension" not in item or "op" not in item:
            raise FilterError("过滤条件必须包含 dimension 和 op")
        op = item["op"]
        if op not in _ALLOWED_OPS:
            raise FilterError(f"不支持的操作符：{op!r}；允许：{sorted(_ALLOWED_OPS)}")
        if op in {"is_null", "is_not_null"}:
            if item.get("value") is not None:
                raise FilterError(f"{op} 不接受值")
        else:
            value = item.get("value")
            if value is None:
                raise FilterError(f"{op} 需要值")
            if isinstance(value, bool):
                raise FilterError("布尔值不允许作为过滤字面量")
            if op == "in" and (not isinstance(value, list) or not value):
                raise FilterError("in 操作需要非空列表值")
            if op == "between" and (not isinstance(value, list) or len(value) != 2):
                raise FilterError("between 操作需要 [下界, 上界]")
            if op not in {"in", "between"} and isinstance(value, list):
                raise FilterError(f"{op} 只接受标量值")
        validated.append(item)
    return validated


def build_fact_predicates(
    user_filters: list[dict[str, Any]],
    fact_table: str | None,
    dimension_catalog: dict[str, dict[str, Any]],
) -> list[str]:
    """Render validated filters for ONE fact.

    Version 1 scope: only same-table dimensions (attributes the fact itself
    owns, like order_date or status). Their column IS the fact-side column, so
    the value domain always matches. Cross-table filtering (e.g. by store name
    through a join) needs an explicitly declared filter column on the model
    before it can be allowed; silently substituting keys would mismatch domains.
    """
    predicates = []
    for item in user_filters:
        dimension = item["dimension"]
        dimension_def = dimension_catalog.get(dimension)
        if dimension_def is None:
            raise FilterError(f"过滤维度 {dimension!r} 不在语义模型目录中")
        if dimension_def.get("table") != fact_table:
            raise FilterError(
                f"维度 {dimension} 不属于事实表 {fact_table}；跨表维度过滤需模型显式声明过滤列，暂不支持"
            )
        column = dimension_def.get("column")
        if not isinstance(column, str) or "(" in column or " " in column.strip():
            raise FilterError(f"维度 {dimension} 的列不是简单列引用，不能作为过滤键")
        node = _column_expression(column)
        predicates.append(_predicate(node, item["op"], item.get("value")).sql(dialect="mysql"))
    return predicates
