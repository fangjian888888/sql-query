"""多用户认证：登录、锁定、强制改密、禁用、角色管理。"""
from __future__ import annotations

import pytest

from src import admin_auth


@pytest.fixture(autouse=True)
def isolated_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", str(tmp_path / "auth.sqlite3"))
    monkeypatch.delenv("SQL_QUERY_SESSION_SECRET", raising=False)
    yield


CFG = {"username": "admin", "password": "1234", "session_ttl_seconds": 60}


def test_seed_admin_and_forced_change():
    token, _, must_change = admin_auth.login(CFG, "admin", "1234", local=True)
    assert must_change is True
    claims = admin_auth.current_session(token, CFG)
    assert claims["role"] == "admin" and claims["user_id"] == 1
    admin_auth.change_password(claims, "new-password-1")
    assert admin_auth.current_session(token, CFG) is None
    token2, _, must_change2 = admin_auth.login(CFG, "admin", "new-password-1", local=True)
    assert must_change2 is False


def test_lockout_after_five_failures():
    victim = admin_auth.create_user("victim", "password123", "business")
    for _ in range(5):
        with pytest.raises(ValueError):
            admin_auth.login(CFG, "victim", "wrong-password", local=True)
    with pytest.raises(ValueError, match="锁定"):
        admin_auth.login(CFG, "victim", "password123", local=True)
    admin_auth.unlock_user(victim["id"])
    token, _, _ = admin_auth.login(CFG, "victim", "password123", local=True)
    assert admin_auth.current_session(token, CFG)["sub"] == "victim"


def test_disabled_user_cannot_login():
    user = admin_auth.create_user("ghost", "password123", "business")
    admin_auth.set_user_status(user["id"], "disabled")
    with pytest.raises(ValueError):
        admin_auth.login(CFG, "ghost", "password123", local=True)


def test_create_user_validates_role_and_password():
    with pytest.raises(ValueError):
        admin_auth.create_user("bad", "short", "business")
    with pytest.raises(ValueError):
        admin_auth.create_user("bad2", "password123", "superuser")
    user = admin_auth.create_user("ok1", "password123", "management")
    assert user["role"] == "management" and user["status"] == "active"
    with pytest.raises(ValueError, match="已存在"):
        admin_auth.create_user("ok1", "password123", "business")


def test_reset_password_forces_change():
    user = admin_auth.create_user("reset1", "password123", "business")
    token, _, _ = admin_auth.login(CFG, "reset1", "password123", local=True)
    admin_auth.reset_user_password(user["id"], "reset-password-1")
    assert admin_auth.current_session(token, CFG) is None
    _, _, must_change = admin_auth.login(CFG, "reset1", "reset-password-1", local=True)
    assert must_change is True
