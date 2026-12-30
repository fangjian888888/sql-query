"""用户授权范围存储与解析。

授权项：(scope_type, scope_value)，scope_type ∈ {store, region}。
有效范围 = 被授权大区内的全部门店（动态展开）∪ 单独授权的门店。
"""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_PATH = _ROOT / "data" / "user_scopes.sqlite3"

_VALID_TYPES = {"store", "region"}
_EXPANSION_TTL_SECONDS = 60
_expansion_cache: dict[tuple, tuple[float, list]] = {}


@contextmanager
def _db():
    path = Path(os.environ.get("SQL_QUERY_SCOPES_DB", _DEFAULT_PATH))
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE IF NOT EXISTS user_scopes ("
            "user_id INTEGER NOT NULL, scope_type TEXT NOT NULL, "
            "scope_value TEXT NOT NULL, created_at TEXT NOT NULL, "
            "PRIMARY KEY (user_id, scope_type, scope_value))"
        )
        yield db


def set_user_scopes(user_id: int, scopes: list[dict]) -> list[dict]:
    """替换某用户的全部授权项。"""
    cleaned = []
    for item in scopes:
        stype = str(item.get("scope_type", ""))
        value = str(item.get("scope_value", ""))
        if stype not in _VALID_TYPES or not value:
            raise ValueError(f"非法授权项: {item!r}")
        cleaned.append({"scope_type": stype, "scope_value": value})
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with _db() as db:
        db.execute("DELETE FROM user_scopes WHERE user_id = ?", (user_id,))
        for item in cleaned:
            db.execute(
                "INSERT OR IGNORE INTO user_scopes (user_id, scope_type, scope_value, created_at) "
                "VALUES (?, ?, ?, ?)",
                (user_id, item["scope_type"], item["scope_value"], now),
            )
    return get_user_scopes(user_id)


def get_user_scopes(user_id: int) -> list[dict]:
    with _db() as db:
        rows = db.execute(
            "SELECT scope_type, scope_value FROM user_scopes WHERE user_id = ? ORDER BY scope_type, scope_value",
            (user_id,),
        ).fetchall()
    return [{"scope_type": r["scope_type"], "scope_value": r["scope_value"]} for r in rows]


def resolve_scope(user_id: int) -> dict[str, list[str]]:
    """返回用户的原始授权：{"stores": [...], "regions": [...]}（未展开）。"""
    items = get_user_scopes(user_id)
    return {
        "stores": sorted({i["scope_value"] for i in items if i["scope_type"] == "store"}),
        "regions": sorted({i["scope_value"] for i in items if i["scope_type"] == "region"}),
    }


def expand_regions_to_stores(regions: list[str], config: dict, datasource: str | None = None) -> list[str]:
    """把大区列表展开为门店 ID 列表（查 stores 表，带 60 秒缓存）。

    展开失败（无 stores 表 / 连接失败）返回 []，调用方降级为仅用 region 谓词。
    """
    if not regions:
        return []
    key = (datasource or "", tuple(sorted(regions)))
    cached = _expansion_cache.get(key)
    if cached and cached[0] > time.time():
        return list(cached[1])
    stores: list[str] = []
    try:
        from src.config import get_datasource
        from src.db import get_connection

        ds_config = {**config, "database": get_datasource(config, datasource)} if datasource else config
        conn = get_connection(ds_config)
        try:
            with conn.cursor() as cur:
                placeholders = ", ".join(["%s"] * len(regions))
                cur.execute(f"SELECT store_id FROM stores WHERE region IN ({placeholders})", regions)
                stores = [str(r["store_id"]) for r in cur.fetchall()]
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — 展开失败降级，不阻断权限过滤
        stores = []
    _expansion_cache[key] = (time.time() + _EXPANSION_TTL_SECONDS, list(stores))
    return stores


def clear_expansion_cache() -> None:
    _expansion_cache.clear()
