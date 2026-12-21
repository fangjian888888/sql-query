"""pytest 配置（fixtures）。

sql-query 3.0 测试体系：
- unit/：单元测试（纯函数，不依赖外部服务）
- integration/：集成测试（API 端点）
- e2e/：E2E 测试（完整流程，依赖 MySQL + oMLX）
"""
from __future__ import annotations

import pytest

from src.config import load_config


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
