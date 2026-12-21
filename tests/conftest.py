"""pytest 配置（fixtures）。

sql-query 3.0 测试体系：
- unit/：单元测试（纯函数，不依赖外部服务）
- integration/：集成测试（API 端点）
- e2e/：E2E 测试（完整流程，依赖 MySQL + oMLX）
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.config import load_config


@pytest.fixture(autouse=True)
def _isolate_stores(tmp_path, monkeypatch):
    """所有测试默认隔离存储：AuditStore/RecordStore 指向 tmp，绝不读写真实 data/*.sqlite3。

    背景：曾有测试只 patch 文件路径未 patch SQLite 路径，导致 tmp fixture 数据
    迁移进真实库并覆盖 403 条真实技能数据。autouse 根治。
    需要真实库的测试显式 monkeypatch._DEFAULT_PATH 还原。
    """
    tmp_db = tmp_path / "ops.sqlite3"
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_db)
    monkeypatch.setattr("src.records._DEFAULT_PATH", tmp_db)
    yield


@pytest.fixture
def config():
    """配置 fixture。"""
    return load_config()


@pytest.fixture
def sample_question():
    """示例问题 fixture。"""
    return "总销售额是多少"


@pytest.fixture
def sample_sql():
    """示例 SQL fixture。"""
    return "SELECT SUM(pay_amount) AS total_sales FROM orders WHERE status = 2"


@pytest.fixture
def sample_results():
    """示例结果 fixture。"""
    return [{"total_sales": 1010518.17}]
