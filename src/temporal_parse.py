"""Chinese temporal expression parsing into absolute half-open date ranges.

Returns an exclusive end so DATETIME columns never lose the final day's rows
(BETWEEN '2025-06-30' would cut off everything after midnight). Ambiguity is
refused, not guessed: multiple or partial time expressions yield None.
"""
from __future__ import annotations

import re
from calendar import monthrange
from datetime import date, timedelta
from typing import Any

_CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _month_end(year: int, month: int) -> date:
    return date(year, month, monthrange(year, month)[1])


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def _month_start_exclusive(year: int, month: int) -> date:
    ny, nm = _next_month(year, month)
    return date(ny, nm, 1)


def _shift_months(base: date, months: int) -> date:
    total = base.year * 12 + base.month - 1 - months
    return date(total // 12, total % 12 + 1, 1)


_PATTERNS = [
    # Explicit date / month with year
    ("full_date", re.compile(r"(?P<y>\d{4})年(?P<m>\d{1,2})月(?P<d>\d{1,2})日")),
    ("full_date_num", re.compile(r"(?P<y>\d{4})[-/](?P<m>\d{1,2})[-/](?P<d>\d{1,2})")),
    ("year_month", re.compile(r"(?P<y>\d{4})[年](?P<m>\d{1,2})月(?!末|底|初|度)")),
    ("year_month_num", re.compile(r"(?P<y>\d{4})[-/](?P<m>\d{1,2})(?![\d/-])")),
    # Prefixed relative month: 今年6月 / 去年12月
    ("prefixed_month", re.compile(r"(?P<p>今年|去年)(?P<m>\d{1,2})月")),
    # Bare month without year: ambiguous across years -> refused upstream
    ("bare_month", re.compile(r"(?<![年\d-])(?P<m>\d{1,2})月")),
    # Whole year
    ("explicit_year", re.compile(r"(?P<y>\d{4})年(?!(?P<m>\d{1,2})月|\d{1,2}月)")),
    # Relative windows
    ("last_months", re.compile(r"(?:近|最近)(?P<n>\d+|[一二两三四五六七八九十]+)个月")),
    ("last_days", re.compile(r"(?:近|最近)(?P<n>\d+|[一二两三四五六七八九十]+)天")),
    ("last_weeks", re.compile(r"(?:近|最近)(?P<n>\d+|[一二两三四五六七八九十]+)周")),
    ("relative_week", re.compile(r"(?P<rel>上上周|上周|本周|这个周|这周)")),
    ("relative_quarter", re.compile(r"(?P<rel>上上个季度|上上季度|上个季度|上季度|本季度|这个季度)")),
    ("explicit_quarter", re.compile(r"(?:(?P<y>\d{4})年)?\s*(?:第(?P<q>[一二三四1-4])季度|(?P<q2>[Qq][1-4]))")),
    ("relative_day", re.compile(r"(?P<rel>大前天|前天|昨天|今天|明日|明天)")),
    ("relative_month", re.compile(r"(?P<rel>上上个月|上个月|本月|这个月)")),
    ("relative_year", re.compile(r"(?P<ry>后年|明年|今年|去年|前年)")),
]

# Time-unit words the parser does NOT implement. Their presence in a question
# means a time constraint exists that we cannot safely resolve: the caller
# must bypass instead of silently dropping the constraint.
_UNSUPPORTED_TIME_PATTERNS = [
    re.compile(r"[上下本这近去今明后大]个?(个|多)?(天|日|周|星期|季度|小时|年)(?!度|份|末|底|初|中|内|龄|历)"),
    re.compile(r"第\s*[一二三四1-4]\s*季度|[Qq][1-4]"),
    re.compile(r"[上下本这]个?月|[上下本这]个?周|周末|工作日|节假日|上半月|下半月|月初|月末|月底|年底|年初|年内"),
    # 数字形态完整日期的兜底网（如 2025.6.30、2025_6_30）：确保任何解析不了的
    # 数字日期都被判为"有时间约束"而旁路，绝不静默丢弃时间条件。
    re.compile(r"\d{4}\s*[.／/_]\s*\d{1,2}\s*[.／/_]\s*\d{1,2}"),
]


def _parse_cn_int(text: str) -> int | None:
    if text.isdigit():
        return int(text)
    if text in _CN_NUM:
        return _CN_NUM[text]
    return None


def _matches(text: str) -> list[tuple[str, re.Match]]:
    found = []
    for kind, pattern in _PATTERNS:
        for match in pattern.finditer(text):
            found.append((kind, match))
    found.sort(key=lambda item: (-item[1].start(), -(item[1].end() - item[1].start())))
    # Prefer longest, drop overlaps.
    selected = []
    taken: list[tuple[int, int]] = []
    for kind, match in found:
        span = (match.start(), match.end())
        if any(not (span[1] <= s or span[0] >= e) for s, e in taken):
            continue
        taken.append(span)
        selected.append((kind, match))
    return selected


def has_temporal_expression(text: str) -> bool:
    """True when the question contains any time-like expression, even an ambiguous one.

    Combines implemented patterns with an unsupported-unit net: any hit means a
    time constraint exists. If parse_temporal_range then fails, the caller must
    bypass rather than silently dropping the constraint.
    """
    if _matches(text):
        return True
    return any(p.search(text) for p in _UNSUPPORTED_TIME_PATTERNS)


def parse_temporal_range(text: str, today: date | None = None) -> dict[str, Any] | None:
    """Parse ONE unambiguous time expression; anything else returns None."""
    today = today or date.today()
    candidates = _matches(text)
    kinds = [kind for kind, _ in candidates]
    if "bare_month" in kinds or len(candidates) > 1:
        return None
    if not candidates:
        return None
    kind, match = candidates[0]

    if kind == "full_date" or kind == "full_date_num":
        y, m, d = int(match["y"]), int(match["m"]), int(match["d"])
        try:
            start = date(y, m, d)
        except ValueError:
            return None
        return {"start": start.isoformat(), "end_exclusive": (start + timedelta(days=1)).isoformat(), "expression": match.group(0), "kind": "day"}
    if kind in ("year_month", "year_month_num"):
        y, m = int(match["y"]), int(match["m"])
        if not 1 <= m <= 12:
            return None
        return {"start": date(y, m, 1).isoformat(), "end_exclusive": _month_start_exclusive(y, m).isoformat(), "expression": match.group(0), "kind": "month"}
    if kind == "prefixed_month":
        year = today.year if match["p"] == "今年" else today.year - 1
        m = int(match["m"])
        if not 1 <= m <= 12:
            return None
        return {"start": date(year, m, 1).isoformat(), "end_exclusive": _month_start_exclusive(year, m).isoformat(), "expression": match.group(0), "kind": "month"}
    if kind == "explicit_year":
        y = int(match["y"])
        return {"start": date(y, 1, 1).isoformat(), "end_exclusive": date(y + 1, 1, 1).isoformat(), "expression": match.group(0), "kind": "year"}
    if kind == "last_months":
        n = _parse_cn_int(match["n"])
        if not n or n <= 0:
            return None
        start = _shift_months(today.replace(day=1), n)
        return {"start": start.isoformat(), "end_exclusive": today.replace(day=today.day).isoformat(), "expression": match.group(0), "kind": "rolling_months"}
    if kind == "last_days":
        n = _parse_cn_int(match["n"])
        if not n or n <= 0:
            return None
        return {"start": (today - timedelta(days=n)).isoformat(), "end_exclusive": today.isoformat(), "expression": match.group(0), "kind": "rolling_days"}
    if kind == "last_weeks":
        n = _parse_cn_int(match["n"])
        if not n or n <= 0:
            return None
        monday = today - timedelta(days=today.weekday())
        return {"start": (monday - timedelta(weeks=n)).isoformat(), "end_exclusive": monday.isoformat(), "expression": match.group(0), "kind": "rolling_weeks"}
    if kind == "relative_week":
        rel = match["rel"]
        monday = today - timedelta(days=today.weekday())
        if rel == "本周" or rel == "这个周" or rel == "这周":
            start, end_ex = monday, monday + timedelta(weeks=1)
        elif rel == "上周":
            start, end_ex = monday - timedelta(weeks=1), monday
        else:  # 上上周
            start, end_ex = monday - timedelta(weeks=2), monday - timedelta(weeks=1)
        return {"start": start.isoformat(), "end_exclusive": end_ex.isoformat(), "expression": rel, "kind": "week"}
    if kind == "relative_quarter" or kind == "explicit_quarter":
        if kind == "explicit_quarter":
            year = int(match["y"]) if match["y"] else today.year
            q_text = match["q"] or (match["q2"] or "").upper().replace("Q", "")
            q = {"一": 1, "二": 2, "三": 3, "四": 4}.get(q_text) or int(q_text)
        else:
            rel = match["rel"]
            cur_q = (today.month - 1) // 3 + 1
            q = cur_q if rel == "本季度" or rel == "这个季度" else cur_q - 1 if rel in ("上季度", "上个季度") else cur_q - 2
            year = today.year + (q - 1) // 4
            q = (q - 1) % 4 + 1
        if not 1 <= q <= 4:
            return None
        q_start_month = 3 * (q - 1) + 1
        start = date(year, q_start_month, 1)
        end_ex = _month_start_exclusive(year, q_start_month + 2)
        return {"start": start.isoformat(), "end_exclusive": end_ex.isoformat(), "expression": match.group(0), "kind": "quarter"}
    if kind == "relative_day":
        rel = match["rel"]
        offset = {"大前天": -3, "前天": -2, "昨天": -1, "今天": 0, "明日": 1, "明天": 1}.get(rel)
        if offset is None:
            return None
        start = today + timedelta(days=offset)
        return {"start": start.isoformat(), "end_exclusive": (start + timedelta(days=1)).isoformat(), "expression": rel, "kind": "day"}
    if kind == "relative_month":
        rel = match["rel"]
        if rel == "本月" or rel == "这个月":
            start = today.replace(day=1)
            end_ex = _month_start_exclusive(today.year, today.month)
        elif rel == "上个月":
            base = _shift_months(today.replace(day=1), 1)
            start = base
            end_ex = _month_start_exclusive(base.year, base.month)
        else:  # 上上个月
            base = _shift_months(today.replace(day=1), 2)
            start = base
            end_ex = _month_start_exclusive(base.year, base.month)
        return {"start": start.isoformat(), "end_exclusive": end_ex.isoformat(), "expression": rel, "kind": "month"}
    if kind == "relative_year":
        ry = match["ry"]
        offset = {"前年": -2, "去年": -1, "今年": 0, "明年": 1, "后年": 2}[ry]
        year = today.year + offset
        if offset < 0:
            end_ex = date(year + 1, 1, 1).isoformat()  # full past year
        elif offset == 0:
            end_ex = today.isoformat()  # year to date
        else:
            return None  # future full year has no data yet; let LLM path clarify
        return {"start": date(year, 1, 1).isoformat(), "end_exclusive": end_ex, "expression": ry, "kind": "year" if offset < 0 else "year_to_date"}
    return None
