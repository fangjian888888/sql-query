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
