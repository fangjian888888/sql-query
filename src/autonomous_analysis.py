"""Autonomous analysis 自主分析引擎（sql-query 3.0 P2，对标 L5 autonomous data scientist）。

Data Agents L5（SIGMOD 2026）："autonomous, generative data scientists... identify gaps in...
and iteratively refine its own solutions over time"
—— 主动发现洞察、识别差距、自主分析（不只被动回答问题）。

设计依据（行业最佳实践）：
- ReAct 循环（Thought → Action → Observation）：LLM 先看 schema 规划分析角度，
  再执行探查/分析 SQL，基于结果生成洞察——不写死表名/口径/维度。
- Schema linking：先探查（distinct 值、时间范围、基数）再生成分析 SQL。
- Value grounding：探查低基数列的 distinct 值，辅助 LLM 理解列语义。
- Self-correction：执行失败时把错误喂回 LLM 重新生成。

职责：
- 主动洞察发现（discover_insights：LLM 规划角度 → 执行 → LLM 生成洞察）
- 差距识别（identify_gaps：数据新鲜度、技能成功率）
- 自主分析报告（autonomous_report：洞察 + 差距 + 建议）
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

logger = logging.getLogger("sql-query.autonomous")

from src.config import load_config
from src.execution import execute_sql
from src.skill_learning import skill_stats


def _plan_analysis_angles(schema_text: str, config: dict) -> list[dict]:
    """LLM 规划分析角度：看 schema，决定值得分析的维度/指标/时间粒度。

    输出格式：每条 SQL 前一行写 ANGLE: trend|anomaly|attribution，
    再跟一个 ```sql 代码块。解析代码块 + 前置 ANGLE 标记。

    Returns: [{"angle": "trend|anomaly|attribution", "sql": "...", "reason": ""}]
    """
    from src.sql_generation import call_omlx

    prompt = (
        "你是数据分析专家。下面是数据库结构。请规划 3 个值得分析的角度，"
        "覆盖趋势（时间序列）、异常（分布/比率异常）、归因（维度拆解）各一个。\n\n"
        f"{schema_text}\n\n"
        "输出格式（严格遵守）：\n"
        "ANGLE: trend\n```sql\n<一条可执行的只读 SELECT 聚合 SQL>\n```\n"
        "ANGLE: anomaly\n```sql\n<一条可执行的只读 SELECT 聚合 SQL>\n```\n"
        "ANGLE: attribution\n```sql\n<一条可执行的只读 SELECT 聚合 SQL>\n```\n"
        "要求：SQL 只用 schema 中展示的表和列，列名用反引号包裹，聚合查询带 LIMIT。"
        "不要输出其他文字。"
    )
    response = call_omlx(prompt, config, max_tokens=2000)
    # angle 由代码块前面的文字关键词判断（Trend:/Anomaly:/Attribution:），兜底按顺序
    angle_order = ["trend", "anomaly", "attribution"]
    angles = []
    for i, block in enumerate(re.finditer(r"```(?:sql)?\s*(.*?)\s*```", response, re.DOTALL | re.IGNORECASE)):
        sql = block.group(1).strip()
        if not sql.upper().startswith("SELECT"):
            continue
        prefix = response[max(0, block.start() - 200):block.start()].lower()
        angle = next((a for a in ("trend", "anomaly", "attribution") if a in prefix), angle_order[min(i, 2)])
        angles.append({"angle": angle, "sql": sql, "reason": ""})
    return angles


def _execute_with_correction(sql: str, config: dict, schema_text: str, question: str) -> list[dict] | None:
    """执行 SQL，失败时把错误喂回 LLM 重新生成（最多 2 次）。"""
    from src.sql_generation import call_omlx, extract_sql

    current = sql
    for _ in range(3):
        try:
            return execute_sql(current, config)
        except Exception as exc:
            err_msg = str(exc)
            retry_prompt = (
                "你生成的 SQL 执行失败，请修正后重新生成。\n\n"
                f"{schema_text}\n\n"
                f"## 分析角度\n{question}\n\n"
                f"## 上一版 SQL\n{current}\n\n"
                f"## 执行错误\n{err_msg}\n\n"
                "只生成一条修正后的 SQL，用 markdown 代码块包裹，不要解释。"
            )
            try:
                current = extract_sql(call_omlx(retry_prompt, config))
            except Exception:
                return None
    return None


def _generate_insight(angle: str, sql: str, rows: list[dict], config: dict) -> str | None:
    """LLM 基于执行结果生成洞察文本（不是规则式判断）。"""
    from src.sql_generation import call_omlx

    prompt = (
        f"你是一名数据分析师。以下是一条分析 SQL 的执行结果（{angle} 角度）：\n\n"
        f"SQL: {sql}\n\n"
        f"结果（前 10 行）: {json.dumps(rows[:10], ensure_ascii=False, default=str)}\n\n"
        "请用一句话总结这组数据揭示的洞察（中文，客观陈述数据事实，不要编造结果中没有的信息）。"
        "只输出洞察文本，不要解释。"
    )
    try:
        return call_omlx(prompt, config).strip()
    except Exception:
        return None


def discover_insights(config: dict) -> list[dict]:
    """主动洞察发现（L5 自主分析，ReAct 式）。

    LLM 看 schema 规划分析角度 → 执行 SQL（自纠错）→ LLM 基于结果生成洞察。
    不写死表名/口径/维度，换任何数据库都能自主分析。

    Returns:
        [{"type": "anomaly|trend|attribution", "insight": "...", "evidence": {...}}]
    """
    from src.sql_generation import get_table_structure

    try:
        schema_text = get_table_structure(config)
    except Exception as exc:  # noqa: BLE001
        logger.warning("schema 读取失败: %s", exc)
        return []

    try:
        angles = _plan_analysis_angles(schema_text, config)
    except Exception as exc:  # noqa: BLE001
        logger.warning("LLM 规划分析角度失败: %s", exc)
        return []

    insights = []
    for item in angles:
        angle = item.get("angle", "trend")
        sql = item.get("sql", "")
        if not sql:
            continue
        rows = _execute_with_correction(sql, config, schema_text, item.get("reason", ""))
        if not rows:
            continue
        insight_text = _generate_insight(angle, sql, rows, config)
        if insight_text:
            insights.append({
                "type": angle,
                "insight": insight_text,
                "evidence": {"sql": sql, "rows": rows[:10]},
            })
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
