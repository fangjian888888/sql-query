"""多用户认证：账号存储、会话、锁定、改密。

设计要点：
- users 表：多用户账号（username / password_hash / role / status /
  must_change_password / failed_attempts / locked_until）。
- sessions 表：服务端会话（sid 为 token 的 HMAC，token 本身不落库）。
- 登录失败 5 次锁定 15 分钟；初始密码首次登录强制修改；密码最短 8 位。
- 首次启动时若 users 表为空，从 config 的 admin 段播种一个 admin 账号。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

_INVALID_LOGIN = "用户名或密码错误"
_LOCK_MINUTES = 15
_MAX_FAILED_ATTEMPTS = 5
_VALID_ROLES = {"admin", "management", "business"}

_AUTH_DB = Path(__file__).resolve().parent.parent / "data" / "auth.sqlite3"
_PROCESS_SECRET = secrets.token_bytes(32)


def _secret() -> bytes:
    raw = os.environ.get("SQL_QUERY_SESSION_SECRET", "")
    if not raw:
        raise RuntimeError("SQL_QUERY_SESSION_SECRET 未配置，拒绝签发会话")
    return raw.encode()


def _b64(data: bytes) -> str:
    import base64

    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(value: str) -> bytes:
    import base64

    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, salt_hex, digest_hex = stored.split("$", 2)
    except (AttributeError, ValueError):
        return False
    if algorithm != "scrypt":
        return False
    expected = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
    return hmac.compare_digest(expected.hex(), digest_hex)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def issue_session(username: str, ttl_seconds: int = 3600) -> tuple[str, str]:
    """签发无状态签名会话（保留旧接口，供测试与兼容使用）。"""
    now = int(time.time())
    csrf = secrets.token_urlsafe(24)
    payload = f"{username}|{now}|{now + ttl_seconds}|{csrf}"
    signature = _b64(hmac.new(_secret(), payload.encode(), hashlib.sha256).digest())
    return f"{_b64(payload.encode())}.{signature}", csrf


def verify_session(token: str | None) -> dict | None:
    if not isinstance(token, str) or "." not in token:
        return None
    try:
        encoded, signature = token.rsplit(".", 1)
        payload = _unb64(encoded).decode()
        parts = payload.split("|")
        username, iat, exp = parts[0], parts[1], parts[2]
        csrf = parts[3] if len(parts) > 3 else ""
        expected = _b64(hmac.new(_secret(), payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            return None
        if int(exp) <= int(time.time()):
            return None
        return {"sub": username, "iat": int(iat), "exp": int(exp), "csrf": csrf}
    except (ValueError, UnicodeDecodeError):
        return None


@contextmanager
def _auth_db():
    try:
        path = Path(os.environ.get("SQL_QUERY_AUTH_DB", _AUTH_DB))
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute(
                "CREATE TABLE IF NOT EXISTS users ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "username TEXT UNIQUE NOT NULL, "
                "password_hash TEXT NOT NULL, "
                "role TEXT NOT NULL DEFAULT 'business', "
                "status TEXT NOT NULL DEFAULT 'active', "
                "must_change_password INTEGER NOT NULL DEFAULT 0, "
                "failed_attempts INTEGER NOT NULL DEFAULT 0, "
                "locked_until INTEGER NOT NULL DEFAULT 0, "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS sessions ("
                "sid TEXT PRIMARY KEY, user_id INTEGER NOT NULL, sub TEXT NOT NULL, "
                "csrf TEXT NOT NULL, iat INTEGER NOT NULL, exp INTEGER NOT NULL, "
                "must_change_password INTEGER NOT NULL)"
            )
            yield db
    except (OSError, sqlite3.Error) as exc:
        raise AuthUnavailableError("认证服务暂不可用，请稍后重试") from exc


class AuthUnavailableError(ValueError):
    pass


def _session_id(token: str) -> str:
    key = os.environ.get("SQL_QUERY_SESSION_SECRET", "").encode() or _PROCESS_SECRET
    return hmac.new(key, token.encode(), hashlib.sha256).hexdigest()


def _seed_admin_if_empty(db, config: dict) -> None:
    """users 表为空时，从 config 的 admin 段播种初始 admin 账号。"""
    if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
        return
    username = str(config.get("username") or "admin")
    initial = str(config.get("password", "") or "")
    if not initial:
        return
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    db.execute(
        "INSERT INTO users (username, password_hash, role, status, must_change_password, "
        "created_at, updated_at) VALUES (?, ?, 'admin', 'active', ?, ?, ?)",
        (username, hash_password(initial), 1 if initial == "1234" else 0, now, now),
    )


def login(config: dict, username: str, password: str, local: bool) -> tuple[str, str, bool]:
    if not username or not isinstance(password, str) or not password:
        raise ValueError(_INVALID_LOGIN)
    try:
        ttl = int(config.get("session_ttl_seconds", 3600))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("会话有效期配置无效") from None
    if not 0 < ttl < 2**62:
        raise ValueError("会话有效期配置无效")

    with _auth_db() as db:
        db.execute("BEGIN IMMEDIATE")
        _seed_admin_if_empty(db, config)
        row = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if row is None or row["status"] != "active":
            raise ValueError(_INVALID_LOGIN)
        now = int(time.time())
        if row["locked_until"] and row["locked_until"] > now:
            raise ValueError("账号已锁定，请稍后再试")
        if not verify_password(password, row["password_hash"]):
            attempts = row["failed_attempts"] + 1
            if attempts >= _MAX_FAILED_ATTEMPTS:
                db.execute(
                    "UPDATE users SET failed_attempts = 0, locked_until = ? WHERE id = ?",
                    (now + _LOCK_MINUTES * 60, row["id"]),
                )
            else:
                db.execute(
                    "UPDATE users SET failed_attempts = ? WHERE id = ?",
                    (attempts, row["id"]),
                )
            db.commit()  # 失败计数必须落库，不能随异常回滚
            raise ValueError(_INVALID_LOGIN)
        db.execute(
            "UPDATE users SET failed_attempts = 0, locked_until = 0 WHERE id = ?",
            (row["id"],),
        )
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        db.execute("DELETE FROM sessions WHERE exp <= ?", (now,))
        db.execute(
            "INSERT INTO sessions (sid, user_id, sub, csrf, iat, exp, must_change_password) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_session_id(token), row["id"], row["username"], csrf, now, now + ttl,
             row["must_change_password"]),
        )
        return token, csrf, bool(row["must_change_password"])


def current_session(token: str | None, config: dict) -> dict | None:
    if not isinstance(token, str) or not token:
        return None
    with _auth_db() as db:
        row = db.execute(
            "SELECT s.*, u.role AS role, u.status AS user_status "
            "FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.sid = ? AND s.exp > ?",
            (_session_id(token), int(time.time())),
        ).fetchone()
        if row is None or row["user_status"] != "active":
            return None
        return dict(row, must_change_password=bool(row["must_change_password"]))


def change_password(claims: dict, password: str) -> None:
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("新密码至少需要 8 个字符")
    if not isinstance(claims, dict):
        raise ValueError("会话已失效，请重新登录")
    with _auth_db() as db:
        db.execute("BEGIN IMMEDIATE")
        active = db.execute(
            "SELECT 1 FROM sessions WHERE sid = ? AND user_id = ? AND csrf = ? AND exp > ?",
            (claims.get("sid"), claims.get("user_id"), claims.get("csrf"), int(time.time())),
        ).fetchone()
        if not active:
            raise ValueError("会话已失效，请重新登录")
        db.execute(
            "UPDATE users SET password_hash = ?, must_change_password = 0, updated_at = ? "
            "WHERE id = ?",
            (hash_password(password), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             claims["user_id"]),
        )
        db.execute("DELETE FROM sessions WHERE user_id = ?", (claims["user_id"],))


def logout(token: str | None) -> None:
    if isinstance(token, str) and token:
        with _auth_db() as db:
            db.execute("DELETE FROM sessions WHERE sid = ?", (_session_id(token),))


def validate_csrf(claims: dict, header: str | None, cookie: str | None) -> bool:
    return bool(header and cookie and header.isascii() and cookie.isascii()
                and hmac.compare_digest(header, cookie)
                and hmac.compare_digest(header, str(claims.get("csrf", ""))))


# ---- 用户管理（admin 专用） ----

def _public_user(row) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "status": row["status"],
        "must_change_password": bool(row["must_change_password"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def create_user(username: str, password: str, role: str = "business") -> dict:
    if not username or not isinstance(password, str) or len(password) < 8:
        raise ValueError("用户名不能为空，密码至少需要 8 个字符")
    if role not in _VALID_ROLES:
        raise ValueError(f"未知角色: {role}")
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with _auth_db() as db:
        try:
            cur = db.execute(
                "INSERT INTO users (username, password_hash, role, status, "
                "must_change_password, created_at, updated_at) VALUES (?, ?, ?, 'active', 1, ?, ?)",
                (username, hash_password(password), role, now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"用户名已存在: {username}") from exc
        row = db.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _public_user(row)


def list_users() -> list[dict]:
    with _auth_db() as db:
        return [_public_user(r) for r in db.execute("SELECT * FROM users ORDER BY id")]


def get_user_by_username(username: str) -> dict | None:
    with _auth_db() as db:
        row = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return _public_user(row) if row else None


def get_user(user_id: int) -> dict | None:
    with _auth_db() as db:
        row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _public_user(row) if row else None


def set_user_status(user_id: int, status: str) -> dict:
    if status not in {"active", "disabled"}:
        raise ValueError(f"未知状态: {status}")
    with _auth_db() as db:
        db.execute("UPDATE users SET status = ?, updated_at = ? WHERE id = ?",
                   (status, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), user_id))
        if status == "disabled":
            db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise ValueError("用户不存在")
        return _public_user(row)


def set_user_role(user_id: int, role: str) -> dict:
    if role not in _VALID_ROLES:
        raise ValueError(f"未知角色: {role}")
    with _auth_db() as db:
        db.execute("UPDATE users SET role = ?, updated_at = ? WHERE id = ?",
                   (role, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), user_id))
        row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise ValueError("用户不存在")
        return _public_user(row)


def reset_user_password(user_id: int, new_password: str) -> dict:
    if not isinstance(new_password, str) or len(new_password) < 8:
        raise ValueError("新密码至少需要 8 个字符")
    with _auth_db() as db:
        db.execute(
            "UPDATE users SET password_hash = ?, must_change_password = 1, updated_at = ? "
            "WHERE id = ?",
            (hash_password(new_password),
             time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), user_id),
        )
        db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise ValueError("用户不存在")
        return _public_user(row)


def delete_user(user_id: int) -> bool:
    """硬删除用户及其会话与授权范围。"""
    with _auth_db() as db:
        row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            return False
        db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        db.execute("DELETE FROM users WHERE id = ?", (user_id,))
    try:
        from src.user_scopes import _db as _scopes_db
        with _scopes_db() as db:
            db.execute("DELETE FROM user_scopes WHERE user_id = ?", (user_id,))
    except Exception:  # noqa: BLE001 — 授权存储不可用时不阻断删除
        pass
    return True


def unlock_user(user_id: int) -> dict:
    with _auth_db() as db:
        db.execute("UPDATE users SET failed_attempts = 0, locked_until = 0 WHERE id = ?",
                   (user_id,))
        row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise ValueError("用户不存在")
        return _public_user(row)
