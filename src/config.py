"""配置加载（阶段 1.1）。

数据源可配置：练习库 ↔ 真实库一键切换（改 config.yaml 即可，代码不写死）。
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

_DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "config.yaml"


def _expand_env_secrets(value: Any) -> Any:
    """字符串值支持 ${VAR} / ${VAR:-默认} 环境变量展开（config.yaml 不再必须明文存密码）。"""
    if isinstance(value, str):
        def _sub(m: re.Match) -> str:
            var, default = m.group(1), m.group(3)
            env = os.environ.get(var)
            if env is None and default is None:
                raise ValueError(f"环境变量未设置且无默认值: {var}")
            return env if env is not None else default
        return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:-(.*?))?\}", _sub, value)
    return value


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """加载 config.yaml。

    优先级：显式传入路径 > 环境变量 SQL_QUERY_CONFIG > 默认 config/config.yaml。
    """
    path = Path(config_path or os.environ.get("SQL_QUERY_CONFIG") or _DEFAULT_CONFIG_PATH)
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在: {path}")
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    # 密码/连接串里的 ${VAR} 在加载时展开（fail-fast：缺变量直接报错，不静默用空密码）
    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: _walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_walk(v) for v in node]
        return _expand_env_secrets(node)
    cfg = _walk(cfg)
    _validate(cfg)
    return cfg


def _validate(cfg: dict[str, Any]) -> None:
    """最小校验：确保关键配置段存在。"""
    for section in ("database", "omlx"):
        if section not in cfg:
            raise KeyError(f"config.yaml 缺少必需配置段: {section}")
    db = cfg["database"]
    for key in ("host", "port", "user", "password", "database"):
        if key not in db:
            raise KeyError(f"config.yaml database 段缺少字段: {key}")


def get_datasource(config: dict, name: str | None = None) -> dict:
    """获取指定数据源配置（F1 多数据源）。

    Args:
        config: 完整配置
        name: 数据源名（None = 默认数据源）

    Returns:
        数据源配置 dict（含 host/port/user/password/database/charset）

    逻辑：
        - name 为 None 或不在 datasources 中：返回默认数据源（config["database"] 本身）
        - name 在 datasources 中：返回该数据源配置
    """
    db = config["database"]
    datasources = db.get("datasources", {})

    if name is None or name not in datasources:
        # 默认数据源（兼容原接口）
        return db

    # 指定数据源
    ds = datasources[name]
    # 继承连接类型与安全超时设置，数据源可显式覆盖。
    inherited = {key: db[key] for key in ("db_type", "charset", "connect_timeout", "read_timeout", "write_timeout", "statement_timeout_ms") if key in db and key not in ds}
    return {**inherited, **ds}


def list_datasources(config: dict) -> list[str]:
    """列出所有数据源名（F1 多数据源）。

    鲁棒性：config 缺失 database/datasources 段时返回空列表（不 KeyError），
    调用方按「无数据源」降级。
    """
    db = config.get("database") or {}
    datasources = db.get("datasources") or {}
    return list(datasources.keys())


if __name__ == "__main__":
    import json

    print(json.dumps(load_config(), ensure_ascii=False, indent=2))
