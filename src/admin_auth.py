"""Minimal signed-cookie admin authentication and CSRF protection."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path


class AuthUnavailableError(ValueError):
    """认证存储不可用（SQLite IO 故障等）——与"密码错误"区分，web 层应回 503 而非 401。"""


def _secret() -> bytes:
    value = os.environ.get("SQL_QUERY_SESSION_SECRET", "")
    if len(value) < 32:
        raise RuntimeError("SQL_QUERY_SESSION_SECRET must be configured with at least 32 characters")
    return value.encode()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, salt, digest = stored.split("$", 2)
        if algorithm != "scrypt":
            return False
        expected = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
        return hmac.compare_digest(expected.hex(), digest)
    except (ValueError, TypeError):
        return False


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def issue_session(username: str, ttl_seconds: int = 3600) -> tuple[str, str]:
    now = int(time.time())
    csrf = secrets.token_urlsafe(24)
    payload = _b64(json.dumps({"sub": username, "iat": now, "exp": now + ttl_seconds, "csrf": csrf}, separators=(",", ":")).encode())
    signature = _b64(hmac.new(_secret(), payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{signature}", csrf


def verify_session(token: str | None) -> dict | None:
    if not token:
        return None
    try:
        payload, signature = token.split(".", 1)
        expected = _b64(hmac.new(_secret(), payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            return None
        claims = json.loads(_unb64(payload))
        if int(claims["exp"]) <= int(time.time()) or not claims.get("sub"):
            return None
        return claims
    except (ValueError, KeyError, TypeError, json.JSONDecodeError, RuntimeError):
        return None


# Opaque tokens keep revocable sessions separate from legacy signed cookies.
_PROCESS_SECRET = secrets.token_bytes(32)
_AUTH_DB = Path(__file__).resolve().parent.parent / "data" / "auth.sqlite3"
_INVALID_LOGIN = "用户名或密码错误"


@contextmanager
def _auth_db():
    try:
        path = Path(os.environ.get("SQL_QUERY_AUTH_DB", _AUTH_DB))
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("CREATE TABLE IF NOT EXISTS admin_identity ("
                       "id INTEGER PRIMARY KEY CHECK (id = 1), password_hash TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS admin_sessions ("
                       "sid TEXT PRIMARY KEY, sub TEXT NOT NULL, csrf TEXT NOT NULL, "
                       "iat INTEGER NOT NULL, exp INTEGER NOT NULL, must_change_password INTEGER NOT NULL)")
            yield db
    except (OSError, sqlite3.Error) as exc:
        raise AuthUnavailableError("管理员认证服务暂不可用，请稍后重试") from exc


def _session_id(token: str) -> str:
    key = os.environ.get("SQL_QUERY_SESSION_SECRET", "").encode() or _PROCESS_SECRET
    return hmac.new(key, token.encode(), hashlib.sha256).hexdigest()


def login(config: dict, username: str, password: str, local: bool) -> tuple[str, str, bool]:
    if not username or username != config.get("username") or not isinstance(password, str) or not password:
        raise ValueError(_INVALID_LOGIN)
    try:
        ttl = int(config.get("session_ttl_seconds", 3600))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("管理员会话有效期配置无效") from None
    if not 0 < ttl < 2**62:
        raise ValueError("管理员会话有效期配置无效")

    with _auth_db() as db:
        # Serialize credential checks and session creation with password changes.
        db.execute("BEGIN IMMEDIATE")
        identity = db.execute("SELECT password_hash FROM admin_identity WHERE id = 1").fetchone()
        if identity is None:
            initial = str(config.get("password", "") or "")
            valid = hmac.compare_digest(password.encode(), initial.encode())
            must_change = initial == "1234"
        else:
            valid = verify_password(password, identity["password_hash"])
            must_change = False
        if not valid:
            raise ValueError(_INVALID_LOGIN)
        now = int(time.time())
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        db.execute("DELETE FROM admin_sessions WHERE exp <= ?", (now,))
        db.execute("INSERT INTO admin_sessions (sid, sub, csrf, iat, exp, must_change_password) "
                   "VALUES (?, ?, ?, ?, ?, ?)", (_session_id(token), username, csrf, now, now + ttl, must_change))
        return token, csrf, must_change


def current_session(token: str | None, config: dict) -> dict | None:
    if not isinstance(token, str) or not token:
        return None
    with _auth_db() as db:
        row = db.execute("SELECT * FROM admin_sessions WHERE sid = ? AND sub = ? AND exp > ?",
                         (_session_id(token), config.get("username", "admin"), int(time.time()))).fetchone()
        if row is None:
            return None
        return dict(row, must_change_password=bool(row["must_change_password"]))


def change_password(claims: dict, password: str) -> None:
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("新密码至少需要 8 个字符")
    if not isinstance(claims, dict):
        raise ValueError("会话已失效，请重新登录")
    with _auth_db() as db:
        db.execute("BEGIN IMMEDIATE")
        active = db.execute("SELECT 1 FROM admin_sessions WHERE sid = ? AND sub = ? AND csrf = ? AND exp > ?",
                            (claims.get("sid"), claims.get("sub"), claims.get("csrf"), int(time.time()))).fetchone()
        if not active:
            raise ValueError("会话已失效，请重新登录")
        db.execute("INSERT OR REPLACE INTO admin_identity (id, password_hash) VALUES (1, ?)",
                   (hash_password(password),))
        db.execute("DELETE FROM admin_sessions")


def logout(token: str | None) -> None:
    if isinstance(token, str) and token:
        with _auth_db() as db:
            db.execute("DELETE FROM admin_sessions WHERE sid = ?", (_session_id(token),))


def validate_csrf(claims: dict, header: str | None, cookie: str | None) -> bool:
    return bool(header and cookie and header.isascii() and cookie.isascii() and hmac.compare_digest(header, cookie) and hmac.compare_digest(header, str(claims.get("csrf", ""))))
