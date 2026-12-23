"""Encrypted-at-rest datasource registry and schema policy storage."""
from __future__ import annotations

import uuid
import json
import os
import sqlite3
from pathlib import Path
from typing import Any
from cryptography.fernet import Fernet, InvalidToken

_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "datasources.sqlite3"


def _fernet() -> Fernet:
    key = os.environ.get("SQL_QUERY_CREDENTIAL_KEY", "")
    if not key:
        raise RuntimeError("SQL_QUERY_CREDENTIAL_KEY is required to save database passwords")
    try:
        return Fernet(key.encode())
    except Exception as exc:
        raise RuntimeError("SQL_QUERY_CREDENTIAL_KEY must be a valid Fernet key") from exc


class DatasourceRegistry:
    def __init__(self, path: str | Path = _DEFAULT_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS datasources (name TEXT PRIMARY KEY, config TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, is_default INTEGER NOT NULL DEFAULT 0)")
            db.execute("CREATE TABLE IF NOT EXISTS table_policy (datasource TEXT NOT NULL, table_name TEXT NOT NULL, enabled INTEGER NOT NULL, PRIMARY KEY(datasource, table_name))")

    def put(self, name: str, config: dict[str, Any], *, enabled: bool = True, is_default: bool = False) -> None:
        if not name or len(name) > 64 or not all(c.isalnum() or c in "-_" for c in name):
            raise ValueError("datasource name must use letters, digits, '-' or '_'")
        if config.get("db_type", "mysql") not in {"mysql", "postgres", "oracle", "kingbase", "dameng"}:
            raise ValueError("unsupported db_type")
        for key in ("host", "port", "user", "database"):
            if not config.get(key):
                raise ValueError(f"missing datasource field: {key}")
        config = {**config, "revision": uuid.uuid4().hex}
        password = config.pop("password", None)
        if password is not None:
            config["password_encrypted"] = _fernet().encrypt(str(password).encode()).decode()
        elif "password_encrypted" not in config and not config.get("password_env"):
            raise ValueError("password or password_env is required")
        with sqlite3.connect(self.path) as db:
            db.execute("DELETE FROM table_policy WHERE datasource=?", (name,))
            db.execute("INSERT INTO datasources(name,config,enabled,is_default) VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET config=excluded.config,enabled=excluded.enabled,is_default=excluded.is_default", (name, json.dumps(config), int(enabled), int(is_default)))

    def list(self, *, include_disabled: bool = True) -> list[dict]:
        with sqlite3.connect(self.path) as db:
            query = "SELECT name,config,enabled,is_default FROM datasources" + ("" if include_disabled else " WHERE enabled=1") + " ORDER BY name"
            rows = db.execute(query).fetchall()
        items = []
        for name, raw, enabled, default in rows:
            config = json.loads(raw)
            public = {k: config.get(k) for k in ("db_type", "host", "port", "user", "database")}
            public.update(password=None, password_configured=bool(config.get("password_encrypted") or config.get("password_env")))
            items.append(dict(name=name, enabled=bool(enabled), is_default=bool(default), config=public))
        return items

    def enable(self, name: str, enabled: bool) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            if enabled and not db.execute("SELECT 1 FROM table_policy WHERE datasource=?", (name,)).fetchone():
                raise ValueError("请先选择允许查询的表")
            if not db.execute("UPDATE datasources SET enabled=? WHERE name=?", (int(enabled), name)).rowcount:
                raise ValueError("数据源不存在")

    def get(self, name: str) -> dict | None:
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT config,enabled FROM datasources WHERE name=?", (name,)).fetchone()
        if not row:
            return None
        config = json.loads(row[0])
        encrypted = config.pop("password_encrypted", None)
        if encrypted:
            try:
                config["password"] = _fernet().decrypt(encrypted.encode()).decode()
            except (InvalidToken, RuntimeError) as exc:
                raise RuntimeError("cannot decrypt datasource credentials") from exc
        elif config.get("password_env"):
            env_name = config.pop("password_env")
            config["password"] = os.environ.get(env_name, "")
            if not config["password"]:
                raise RuntimeError(f"datasource password environment variable {env_name} is missing")
        config["enabled"] = bool(row[1])
        return config

    def delete(self, name: str) -> bool:
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT is_default FROM datasources WHERE name=?", (name,)).fetchone()
            if not row:
                return False
            if row[0]:
                raise ValueError("default datasource cannot be deleted")
            db.execute("DELETE FROM datasources WHERE name=?", (name,))
            db.execute("DELETE FROM table_policy WHERE datasource=?", (name,))
        return True

    def set_tables(self, name: str, tables: list[str]) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("DELETE FROM table_policy WHERE datasource=?", (name,))
            if not tables:
                db.execute("UPDATE datasources SET enabled=0 WHERE name=?", (name,))
            db.executemany("INSERT INTO table_policy VALUES(?,?,1)", [(name, t) for t in tables])

    def allowed_tables(self, name: str) -> set[str]:
        with sqlite3.connect(self.path) as db:
            rows = db.execute("SELECT table_name FROM table_policy WHERE datasource=?", (name,)).fetchall()
        return {r[0] for r in rows}
