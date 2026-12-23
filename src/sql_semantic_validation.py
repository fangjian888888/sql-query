"""SQL 语义校验：拦截「能跑但错」（口径/时间不符），触发一次重生成。

文章启示吸收 Phase 3（R3=B）：
- 高精度：只校验强信号——calibers.sql_patterns 明确匹配、temporal_parse 绝对区间；
  弱信号（模糊时间、可选过滤、覆盖词）不触发，避免误杀合法查询。
- 只重生成一次：重生成后不再校验，仍失败走既有错误处理（无循环）。
- 只校验 LLM 路径：governed SQL 由 compiler 确定性编译（口径/时间已处理），无需再校验。

与 src/semantic_validation.py 的区别：后者校验「语义模型 schema」（列引用/基数/重名），
本模块校验「生成的 SQL」是否语义正确（口径合规/时间一致）。
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

_CALIBERS_PATH = Path(__file__).resolve().parent.parent / "knowledge" / "calibers.yaml"

# 覆盖词：问题明确要「全部状态/不限」时，口径校验不触发（防误杀合法查询）。
_OVERRIDE = re.compile(r"各状态|全部|所有|不限|每个状态|各订单状态|不分状态|所有状态")


@lru_cache(maxsize=1)
def _load_calibers() -> tuple[dict[str, Any], ...]:
    """加载口径定义（keywords + sql_patterns）。失败/缺失 → 空（不阻断校验）。"""
    try:
        import yaml

        if not _CALIBERS_PATH.exists():
            return ()
        data = yaml.safe_load(_CALIBERS_PATH.read_text(encoding="utf-8")) or {}
        cals = data.get("calibers") or data
        if isinstance(cals, dict):
            # {name: {...}} 映射 → values；单个 dict → 包一层
            first = next(iter(cals.values()), None) if cals else None
            cals = list(cals.values()) if isinstance(first, dict) else [cals]
        if not isinstance(cals, list):
            return ()
        return tuple(c for c in cals if isinstance(c, dict))
    except Exception:  # noqa: BLE001 — 口径加载失败不阻断
        return ()


def check_caliber(sql: str, question: str) -> list[dict[str, str]]:
    """口径校验：问题命中口径关键词但 SQL 缺失对应 sql_pattern → finding。

    高精度（防误报）：
    - 口径关键词明确命中问题才校验；
    - SQL 匹配任一 sql_pattern = 合规（不报）；
    - 问题含覆盖词（全部/各状态/不限）→ 用户明确要全量，不校验。
    """
    if not sql or not question:
        return []
    if _OVERRIDE.search(question):
        return []
    findings: list[dict[str, str]] = []
    for cal in _load_calibers():
        keywords = cal.get("keywords") or []
        patterns = cal.get("sql_patterns") or []
        if not keywords or not patterns:
            continue
        if not any(kw in question for kw in keywords):
            continue  # 问题未命中该口径
        if any(re.search(p, sql) for p in patterns):
            continue  # SQL 体现口径 → 合规
        findings.append({
            "type": "caliber_violation",
            "caliber": str(cal.get("name", "")),
            "message": f"口径可能不符：{cal.get('display', cal.get('name', ''))}（SQL 未体现 {patterns[0]}）",
        })
    return findings


def check_time(sql: str, question: str) -> list[dict[str, str]]:
    """时间校验：temporal_parse 绝对区间 vs SQL 日期字面量明显矛盾 → finding。

    高精度（防误报）：
    - 仅当 temporal_parse 解析出绝对区间才校验（模糊时间 = 弱信号，不校验）；
    - SQL 无日期字面量 → 不校验（可能是全量聚合问题）；
    - SQL 日期落在 [start, end] 闭区间内（含边界）= 合规；明显在外才报。
    """
    if not sql or not question:
        return []
    try:
        from src.temporal_parse import parse_temporal_range

        parsed = parse_temporal_range(question)
    except Exception:  # noqa: BLE001 — 时间解析故障不阻断
        return []
    if not parsed:
        return []  # 无绝对区间 → 弱信号
    start = parsed.get("start")
    end = parsed.get("end_exclusive")
    if not isinstance(start, str) or not isinstance(end, str):
        return []
    sql_dates = re.findall(r"'(\d{4}-\d{2}(?:-\d{2})?)'", sql)
    if not sql_dates:
        return []  # SQL 无时间过滤 → 不校验
    for d in sql_dates:
        d_norm = d if len(d) == 10 else f"{d}-01"  # YYYY-MM → YYYY-MM-01（月级对齐）
        if not (start <= d_norm <= end):
            # 日期字面量明显在解析区间外（错月/错年级错误）
            return [{
                "type": "time_mismatch",
                "message": f"时间范围可能不符：问题解析为 [{start}, {end})，但 SQL 含日期 {d}",
            }]
    return []


def validate_sql(sql: str, question: str) -> list[dict[str, str]]:
    """运行全部语义校验，返回 findings（空列表 = 通过）。

    只读校验，无副作用；调用方（/ask）据此决定是否重生成一次。
    """
    findings = check_caliber(sql, question)
    findings.extend(check_time(sql, question))
    return findings