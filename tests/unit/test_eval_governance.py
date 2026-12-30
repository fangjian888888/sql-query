"""治理类评测用例回归（eval_set.json category=governance）。

数据驱动：评测集里的治理用例即回归测试——新增用例自动被执行。
不依赖 LLM，直接驱动治理链各层：
- mask / role_full   → apply_column_permission（列脱敏）
- row_scope(_reject) → apply_permission（行级谓词）
- deny_cross_db / allow_current_db → validate_readonly_sql（默认数据源跨库引用拦截）
- scope_inject       → enforce_scope（ask 主链真实路径）
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.permissions import (
    PermissionError,
    apply_column_permission,
    apply_permission,
    ROLE_ADMIN,
    ROLE_BUSINESS,
    ROLE_MANAGEMENT,
)
from src.sql_policy import SQLPolicyError, validate_readonly_sql

_EVAL_SET = Path(__file__).resolve().parents[1] / "eval_set.json"


def _governance_cases() -> list[dict]:
    data = json.loads(_EVAL_SET.read_text())
    return [q for q in data["questions"] if q.get("category") == "governance"]


def _default_cfg() -> dict:
    return {"database": {"db_type": "mysql", "host": "x", "user": "root",
                          "password": "x", "database": "smart_query"}}


@pytest.fixture(autouse=True)
def isolated_auth(tmp_path, monkeypatch):
    """与 test_permission_enforcer 相同的隔离方式：临时用户库/范围库。"""
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", str(tmp_path / "auth.sqlite3"))
    monkeypatch.setenv("SQL_QUERY_SCOPES_DB", str(tmp_path / "scopes.sqlite3"))
    yield


def _run_case(case: dict) -> None:
    g = case["governance"]
    kind = g["type"]
    if kind in ("mask", "role_full"):
        out = apply_column_permission(g["rows"], g["role"], sql=case["sql"])
        flat = json.dumps(out, ensure_ascii=False)
        if kind == "mask":
            assert g["must_not_contain"] not in flat, f"{case['id']}: 敏感值泄漏: {flat}"
        else:
            assert out == g["rows"], f"{case['id']}: {g['role']} 输出应原样: {out}"
    elif kind == "row_scope":
        out = apply_permission(case["sql"], g["role"], g["context"])
        for token in g.get("must_contain", []):
            assert token.upper() in out.upper(), f"{case['id']}: 期望谓词缺失 {token}: {out}"
        for token in g.get("must_not_contain", []):
            assert token.upper() not in out.upper(), f"{case['id']}: 不应出现 {token}: {out}"
    elif kind == "row_scope_reject":
        with pytest.raises(PermissionError):
            apply_permission(case["sql"], g["role"], g.get("context") or {})
    elif kind == "deny_cross_db":
        with pytest.raises(SQLPolicyError):
            validate_readonly_sql(case["sql"], _default_cfg())
    elif kind == "allow_current_db":
        validate_readonly_sql(case["sql"], g["config"])  # 不抛即通过
    elif kind == "scope_inject":
        from src import admin_auth
        from src.permission_enforcer import enforce_scope
        from src.user_scopes import set_user_scopes

        user = admin_auth.create_user("gov_eval_user", "password123", g["role"])
        set_user_scopes(user["id"], g["scopes"])
        out = enforce_scope(case["sql"], user["id"], {"database": {"db_type": "mysql"}},
                            datasource=g["datasource"])
        for token in g.get("must_contain", []):
            assert token.upper() in out.upper(), f"{case['id']}: 范围谓词缺失 {token}: {out}"
    else:  # pragma: no cover - 新类型进来即失败提醒
        raise AssertionError(f"{case['id']}: 未知治理用例类型 {kind}")


@pytest.mark.parametrize("case", _governance_cases(), ids=lambda c: c["id"])
def test_governance_case(case: dict) -> None:
    _run_case(case)
