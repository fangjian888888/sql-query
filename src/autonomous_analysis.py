"""Autonomous analysis 自主分析引擎（sql-query 3.0 P2，对标 L5 autonomous data scientist）。

Data Agents L5（SIGMOD 2026）："autonomous, generative data scientists... identify gaps in... and iteratively refine its own solutions over time"
—— 主动发现洞察、识别差距、自主分析（不只被动回答问题）。

L5 关键：从"被动回答"（L0-L3）到"主动分析"（L5）——系统主动发现数据中的洞察、识别差距、生成分析报告。

职责：
- 主动洞察发现（discover_insights：分析数据，发现异常/趋势/归因）
- 差距识别（identify_gaps：识别数据差距、口径差距、技能差距）
- 自主分析报告（autonomous_report：主动生成分析报告）
"""
from __future__ import annotations

import logging

from datetime import datetime, timezone

logger = logging.getLogger("sql-query.autonomous")

from src.config import load_config
from src.execution import execute_sql
from src.skill_learning import skill_stats


def discover_insights(config: dict) -> list[dict]:
    """主动洞察发现（L5 自主分析）。

    分析数据，发现异常/趋势/归因。

    Returns:
        [{"type": "anomaly|trend|attribution", "insight": "...", "evidence": {...}}]
    """
    insights = []

    # 1. 趋势发现：月度销售额趋势（环比）
    try:
        sql_trend = """
            SELECT DATE_FORMAT(order_date, '%Y-%m') AS month, SUM(pay_amount) AS sales
            FROM orders WHERE status = 2
            GROUP BY month ORDER BY month DESC LIMIT 3
        """
        rows = execute_sql(sql_trend, config)
        if len(rows) >= 2:
            latest = rows[0]
            prev = rows[1]
            if latest["sales"] and prev["sales"]:
                change = (latest["sales"] - prev["sales"]) / prev["sales"] * 100
                direction = "增长" if change > 0 else "下降"
                insights.append({
                    "type": "trend",
                    "insight": f"最近月销售额环比{direction} {abs(change):.1f}%（{latest['month']}: {latest['sales']:.0f} vs {prev['month']}: {prev['sales']:.0f}）",
                    "evidence": {"latest": latest, "prev": prev},
                })
    except Exception:  # noqa: BLE001
        pass

    # 2. 异常发现：退款率异常（退款率 > 15%）
    try:
        sql_refund = """
            SELECT (SELECT COUNT(*) FROM refunds) * 1.0 / (SELECT COUNT(*) FROM orders) AS refund_rate
        """
        rows = execute_sql(sql_refund, config)
        if rows and rows[0].get("refund_rate"):
            rate = rows[0]["refund_rate"]
            if rate > 0.15:
                insights.append({
                    "type": "anomaly",
                    "insight": f"退款率异常偏高（{rate:.1%} > 15%），建议排查商品质量/物流/描述不符",
                    "evidence": {"refund_rate": round(rate, 4)},
                })
    except Exception:  # noqa: BLE001
        pass

    # 3. 归因发现：销售额 Top 门店（头部集中效应）
    try:
        sql_top = """
            SELECT s.name AS store_name, SUM(o.pay_amount) AS sales
            FROM stores s JOIN orders o ON o.store_id = s.store_id
            WHERE o.status = 2 GROUP BY s.name ORDER BY sales DESC LIMIT 3
        """
        rows = execute_sql(sql_top, config)
        if len(rows) >= 3:
            top1_share = rows[0]["sales"] / sum(r["sales"] for r in rows) * 100 if sum(r["sales"] for r in rows) else 0
            insights.append({
                "type": "attribution",
                "insight": f"销售额头部集中：Top3 门店（{rows[0]['store_name']} 等）占 Top3 总额 {top1_share:.1f}%，头部效应显著",
                "evidence": {"top3": rows},
            })
    except Exception:  # noqa: BLE001
        pass

    return insights


def identify_gaps(config: dict) -> list[dict]:
    """差距识别（L5 自主分析）。

    识别数据差距、口径差距、技能差距。

    Returns:
        [{"type": "data|caliber|skill", "gap": "...", "suggestion": "..."}]
    """
    gaps = []

    # 1. 技能差距：技能成功率低（< 70%）
    try:
        stats = skill_stats()
        if stats["total"] > 0:
            success_rate = stats["success_count"] / stats["total"]
            if success_rate < 0.7:
                gaps.append({
                    "type": "skill",
                    "gap": f"技能成功率偏低（{success_rate:.1%} < 70%）",
                    "suggestion": "分析失败技能（点踩），改进 SQL 模式或补充样例",
                })
    except Exception:  # noqa: BLE001
        pass

    # 2. 数据差距：检测数据时间范围（是否有近期数据）
    try:
        sql_latest = "SELECT MAX(order_date) AS latest_date FROM orders"
        rows = execute_sql(sql_latest, config)
        if rows and rows[0].get("latest_date"):
            latest = str(rows[0]["latest_date"])[:10]
            # 相对当前时间判定新鲜度（90 天内有更新视为新；硬编码年份跨年会失效）
            fresh_days = 90
            try:
                latest_dt = datetime.fromisoformat(latest)
                age_days = (datetime.now() - latest_dt).days
            except ValueError:
                age_days = None
            if age_days is None or age_days > fresh_days:
                detail = f"距今天 {age_days} 天" if age_days is not None else "日期格式无法解析"
                gaps.append({
                    "type": "data",
                    "gap": f"数据可能过期（最新订单日期: {latest}，{detail}）",
                    "suggestion": "检查数据同步管道，确保数据更新",
                })
    except Exception as exc:  # noqa: BLE001 — 自主分析尽力而为，失败降级不炸报告
        logger.warning("数据新鲜度检测失败: %s", exc)

    # 3. 口径差距：检测是否有未覆盖的口径（简化：检查退款率是否异常但无对应口径）
    # （这里简化为占位，实际可扩展：检测高频问题但无口径覆盖）

    return gaps


def autonomous_report(config: dict | None = None) -> dict:
    """自主分析报告（L5 自主分析）。

    主动生成分析报告（洞察 + 差距 + 建议）。

    Returns:
        {"insights": [...], "gaps": [...], "generated_at": ...}
    """
    if config is None:
        config = load_config()

    insights = discover_insights(config)
    gaps = identify_gaps(config)

    return {
        "insights": insights,
        "gaps": gaps,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "insight_count": len(insights),
            "gap_count": len(gaps),
        },
    }


if __name__ == "__main__":
    # 独立测试
    print("=== P2 Autonomous analysis 自主分析测试 ===\n")

    config = load_config()
    report = autonomous_report(config)

    print(f"✅ 自主分析报告生成: {report['generated_at']}")
    print(f"   洞察数: {report['summary']['insight_count']}")
    print(f"   差距数: {report['summary']['gap_count']}")

    if report["insights"]:
        print(f"\n   主动洞察:")
        for ins in report["insights"]:
            print(f"     - [{ins['type']}] {ins['insight']}")

    if report["gaps"]:
        print(f"\n   识别差距:")
        for gap in report["gaps"]:
            print(f"     - [{gap['type']}] {gap['gap']} → {gap['suggestion']}")
