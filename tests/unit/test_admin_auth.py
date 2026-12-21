import time
import pytest
from src.admin_auth import hash_password, verify_password, issue_session, verify_session, validate_csrf


def test_password_hash_and_signed_session(monkeypatch):
    encoded = hash_password("strong-password")
    assert verify_password("strong-password", encoded)
    assert not verify_password("wrong", encoded)
    monkeypatch.setenv("SQL_QUERY_SESSION_SECRET", "x" * 40)
    token, csrf = issue_session("admin", 60)
    claims = verify_session(token)
    assert claims["sub"] == "admin"
    assert validate_csrf(claims, csrf, csrf)
    assert not validate_csrf(claims, "bad", csrf)


def test_session_fails_closed_without_secret(monkeypatch):
    monkeypatch.delenv("SQL_QUERY_SESSION_SECRET", raising=False)
    with pytest.raises(RuntimeError):
        issue_session("admin")
