"""结果呈现（阶段 1.3 / 2.2 / 2.3）。

职责：
- 阶段 1.3：结果表格输出（命令行）
- 阶段 2.2：图表生成——按数据特征推荐（时序→折线/对比→柱状/占比→饼图）
- 阶段 2.3：口径展示——显示"用了哪张表/哪个口径"
"""
from __future__ import annotations


def render_table(results: list[dict], max_rows: int = 20) -> str:
    """结果 → 表格（命令行输出）。"""
    if not results:
        return "（无结果）"
    columns = list(results[0].keys())
    # 计算列宽（中文按 2 宽度估算）
    def _w(s: str) -> int:
        return sum(2 if ord(ch) > 127 else 1 for ch in str(s))

    widths = {c: _w(c) for c in columns}
    for row in results[:max_rows]:
        for c in columns:
            widths[c] = max(widths[c], _w(row.get(c, "")))

    def _pad(s: str, w: int) -> str:
        s = str(s)
        return s + " " * (w - _w(s))

    lines = []
    sep = "+" + "+".join("-" * (widths[c] + 2) for c in columns) + "+"
    lines.append(sep)
    lines.append("| " + " | ".join(_pad(c, widths[c]) for c in columns) + " |")
    lines.append(sep)
    for row in results[:max_rows]:
        lines.append("| " + " | ".join(_pad(row.get(c, ""), widths[c]) for c in columns) + " |")
    lines.append(sep)
    if len(results) > max_rows:
        lines.append(f"...（省略 {len(results) - max_rows} 行）")
    return "\n".join(lines)
