"""安全收尾（改进 #6）：登录边界、路径穿越、密码环境变量。"""
from __future__ import annotations

import pytest

from src.config import load_config
from src.knowledge_retrieval import load_semantic_layer
from src.web_deps import valid_datasource_name


def test_valid_datasource_name():
    assert valid_datasource_name("practice")
    assert valid_datasource_name("supplier-2")
    for bad in ("../etc", "a/b", "..", "a b", "", "x" * 65, "a.b", None):
        assert not valid_datasource_name(bad), f"应拒绝: {bad!r}"


def test_load_semantic_layer_rejects_traversal():
    """非法数据源名 fail-closed：不读任何文件，返回 missing。"""
    r = load_semantic_layer("../../.ssh/id_rsa")
    assert r["status"] == "missing"


def test_config_env_expansion(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "database:\n"
        "  db_type: mysql\n"
        "  host: localhost\n"
        "  port: 3306\n"
        "  user: root\n"
        "  password: ${TEST_DB_PW}\n"
        "  database: db1\n"
        "omlx:\n"
        "  base_url: http://127.0.0.1:8099\n"
        "  model: m\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TEST_DB_PW", "s3cret")
    assert load_config(cfg)["database"]["password"] == "s3cret"
    # 默认值语法
    monkeypatch.delenv("TEST_DB_PW")
    cfg.write_text(cfg.read_text().replace("${TEST_DB_PW}", "${TEST_DB_PW:-fallback}"), encoding="utf-8")
    assert load_config(cfg)["database"]["password"] == "fallback"
    # 缺变量且无默认 → fail-fast
    monkeypatch.delenv("TEST_DB_PW", raising=False)
    cfg.write_text(cfg.read_text().replace("${TEST_DB_PW:-fallback}", "${TEST_DB_PW}"), encoding="utf-8")
    with pytest.raises(ValueError, match="TEST_DB_PW"):
        load_config(cfg)


def test_metrics_requires_login(client_no_session=None):
    """未登录访问 /metrics → 200（Prometheus 抓取免鉴权，中间件豁免）。"""
    from fastapi.testclient import TestClient
    import src.web_main as wm

    with TestClient(wm.app, raise_server_exceptions=False) as tc:
        r = tc.get("/metrics")
        assert r.status_code == 200
        r2 = tc.get("/datasources")
        assert r2.status_code == 401
