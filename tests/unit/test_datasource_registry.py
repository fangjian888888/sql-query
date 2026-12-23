import os
import pytest
from cryptography.fernet import Fernet
from src.datasource_registry import DatasourceRegistry


def test_credentials_encrypted_and_masked(tmp_path, monkeypatch):
    monkeypatch.setenv("SQL_QUERY_CREDENTIAL_KEY", Fernet.generate_key().decode())
    registry = DatasourceRegistry(tmp_path / "ds.db")
    registry.put("warehouse", {"db_type":"mysql","host":"localhost","port":3306,"user":"ro","password":"secret","database":"sales"})
    listed = registry.list()[0]
    assert listed["config"]["password"] is None
    assert listed["config"]["password_configured"]
    assert "secret" not in (tmp_path / "ds.db").read_bytes().decode("latin1")
    assert registry.get("warehouse")["password"] == "secret"


def test_password_persistence_requires_key(tmp_path, monkeypatch):
    monkeypatch.delenv("SQL_QUERY_CREDENTIAL_KEY", raising=False)
    registry = DatasourceRegistry(tmp_path / "ds.db")
    with pytest.raises(RuntimeError):
        registry.put("warehouse", {"db_type":"mysql","host":"h","port":3306,"user":"u","password":"secret","database":"d"})


def test_default_datasource_cannot_be_deleted(tmp_path):
    registry = DatasourceRegistry(tmp_path / "ds.db")
    registry.put("default", {"db_type":"mysql","host":"h","port":3306,"user":"u","password_env":"DB_PW","database":"d"}, is_default=True)
    with pytest.raises(ValueError):
        registry.delete("default")


# ---------------------------------------------------------------------------
# 国产数据库 db_type 白名单（Oracle / 金仓 / 达梦）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("db_type,port", [
    ("oracle", 1521),
    ("kingbase", 54321),
    ("dameng", 5236),
])
def test_new_db_types_accepted(tmp_path, monkeypatch, db_type, port):
    """新 db_type（Oracle/金仓/达梦）通过白名单校验。"""
    monkeypatch.setenv("SQL_QUERY_CREDENTIAL_KEY", Fernet.generate_key().decode())
    registry = DatasourceRegistry(tmp_path / "ds.db")
    registry.put(f"ds_{db_type}", {
        "db_type": db_type, "host": "localhost", "port": port,
        "user": "ro", "password": "secret", "database": "sales",
    })
    listed = registry.list()[0]
    assert listed["config"]["db_type"] == db_type


def test_unknown_db_type_still_rejected(tmp_path, monkeypatch):
    """未知 db_type（如 sqlite）仍被拒绝。"""
    monkeypatch.setenv("SQL_QUERY_CREDENTIAL_KEY", Fernet.generate_key().decode())
    registry = DatasourceRegistry(tmp_path / "ds.db")
    with pytest.raises(ValueError):
        registry.put("ds_sqlite", {
            "db_type": "sqlite", "host": "localhost", "port": 3306,
            "user": "ro", "password": "secret", "database": "sales",
        })
