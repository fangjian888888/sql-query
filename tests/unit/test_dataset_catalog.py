"""数据集目录防漂移测试。

背景：config.yaml 的 datasets.*.tables 曾只声明 6 张表，而练习库实际有 14 张
（categories/coupons/employees/inventory/logistics/payments/reviews/suppliers 未登记），
导致 /datasets 与 MCP list_datasets 对外展示的信息不完整。
本文件锁定「配置声明 == 库中实际表」。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.config import load_config

# 本文件校验的是**仓库配置文件**的完整性，不是运行时配置，
# 因此固定读项目默认 config.yaml，不受 SQL_QUERY_CONFIG 覆盖影响。
_PROJECT_CONFIG = Path(__file__).resolve().parent.parent.parent / "config" / "config.yaml"


@pytest.fixture
def project_config():
    return load_config(_PROJECT_CONFIG)


def _db_tables(db: dict) -> set[str] | None:
    """读取指定连接的表清单；不可达时返回 None（调用方跳过）。"""
    try:
        import pymysql

        conn = pymysql.connect(
            host=db["host"], port=int(db["port"]), user=db["user"],
            password=db["password"], database=db["database"], connect_timeout=2,
        )
    except Exception:
        return None
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW TABLES")
            return {row[0] for row in cur.fetchall()}
    finally:
        conn.close()


@pytest.mark.parametrize("datasource_name", ["practice", "supplier"])
def test_dataset_catalog_matches_database(datasource_name, project_config):
    """每个数据源的 tables 声明必须与库中实际表完全一致。"""
    from src.config import get_datasource

    cfg = project_config
    db = get_datasource(cfg, datasource_name)
    actual = _db_tables(db)
    if actual is None:
        pytest.skip(f"数据源 {datasource_name} 不可达")

    declared = set(cfg.get("datasets", {}).get(db["database"], {}).get("tables", []))
    assert declared, f"{datasource_name} 未在 datasets 中声明 tables"
    missing = actual - declared
    stale = declared - actual
    assert not missing, f"库中存在但 datasets 未登记: {sorted(missing)}"
    assert not stale, f"datasets 声明了库中不存在的表: {sorted(stale)}"


def test_dataset_catalog_covers_every_configured_database(project_config):
    """datasets 必须覆盖 config 里配置的每个数据库，避免新数据源漏登记。"""
    cfg = project_config
    databases = {cfg["database"]["database"]}
    databases |= {ds["database"] for ds in cfg["database"].get("datasources", {}).values()}

    uncovered = {name for name in databases if name not in cfg.get("datasets", {})}
    assert not uncovered, f"以下数据库缺少 datasets 目录条目: {sorted(uncovered)}"
