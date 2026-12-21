import sqlite3

import pytest

from src import admin_auth as auth


@pytest.fixture(autouse=True)
def isolated_auth(tmp_path, monkeypatch):
    path = tmp_path / "auth.sqlite3"
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", str(path))
    monkeypatch.delenv("SQL_QUERY_SESSION_SECRET", raising=False)
    return path


ADMIN = {"username": "admin", "password": "1234", "session_ttl_seconds": 60}
NEW = "新密码-abcdefgh"


def test_local_bootstrap_without_secret():
    token_remote, _, required_remote = auth.login(ADMIN, "admin", "1234", local=False)
    assert required_remote is auth.current_session(token_remote, ADMIN)["must_change_password"] is True
    auth.logout(token_remote)
    with pytest.raises(ValueError, match="用户名或密码"): 
        auth.login(ADMIN, "other", "1234", local=True)
    token, csrf, required = auth.login(ADMIN, "admin", "1234", local=True)
    claims = auth.current_session(token, ADMIN)
    assert required is claims["must_change_password"] is True
    assert claims["sub"] == "admin"
    assert auth.validate_csrf(claims, csrf, csrf)
    assert auth.current_session(token + "x", ADMIN) is None
    assert auth.current_session(token, {"username": "other"}) is None
    with pytest.raises(RuntimeError):
        auth.issue_session("admin")


def test_change_revokes_all_and_only_hash_survives(isolated_auth):
    first, _, _ = auth.login(ADMIN, "admin", "1234", True)
    second, _, _ = auth.login(ADMIN, "admin", "1234", True)
    claims = auth.current_session(first, ADMIN)
    with pytest.raises(ValueError, match="8"):
        auth.change_password(claims, "1234567")
    auth.change_password(claims, "12345678")
    assert auth.current_session(first, ADMIN) is None
    assert auth.current_session(second, ADMIN) is None
    with pytest.raises(ValueError, match="失效"):
        auth.change_password(claims, "another-password")
    with sqlite3.connect(isolated_auth) as db:
        stored, = db.execute("SELECT password_hash FROM admin_identity").fetchone()
    assert "12345678" not in stored and auth.verify_password("12345678", stored)
    for old in ("1234", "replacement-config-password"):
        config = dict(ADMIN, password=old)
        with pytest.raises(ValueError, match="用户名或密码"):
            auth.login(config, "admin", old, True)
    token, _, required = auth.login(ADMIN, "admin", "12345678", False)
    assert required is auth.current_session(token, ADMIN)["must_change_password"] is False


def test_logout_only_revokes_one_and_expiry_blocks_change(monkeypatch):
    monkeypatch.setenv("SQL_QUERY_SESSION_SECRET", "s" * 40)
    config = dict(ADMIN, username="owner", password="configured-password")
    first, _, required = auth.login(config, "owner", config["password"], False)
    second, _, _ = auth.login(config, "owner", config["password"], False)
    assert required is False
    auth.logout(first)
    auth.logout(first)
    assert auth.current_session(first, config) is None
    claims = auth.current_session(second, config)
    assert claims["exp"] - claims["iat"] == 60
    monkeypatch.setattr(auth.time, "time", lambda: claims["exp"])
    assert auth.current_session(second, config) is None
    with pytest.raises(ValueError, match="失效"):
        auth.change_password(claims, NEW)
