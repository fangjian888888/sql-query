#!/usr/bin/env python3
"""
手动补充题目脚本（不依赖 LLM）
职责：
- 手动构造 simple_aggregation(3) + time_series(3) 共 6 条题目
- 执行验证 golden_sql（结果非空 + 只读）
- 与现有评测集按 question 文本去重，增量写盘
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from src.config import load_config

EVAL_SET_PATH = _ROOT / "tests" / "eval_set.json"

# 手动构造的题目（基于真实表结构，数据范围 2025-01-01 ~ 2026-06-30）
MANUAL_QUESTIONS = [
    # simple_aggregation（easy / low）
    {
        "question": "2025年全年一共下了多少笔订单？",
        "golden_sql": "SELECT COUNT(*) AS order_count FROM orders WHERE YEAR(order_date) = 2025",
        "category": "simple_aggregation",
        "risk": "low",
        "difficulty": "easy",
        "explanation": "简单聚合：按年份过滤的订单计数",
    },
    {
        "question": "所有订单的平均金额是多少？",
        "golden_sql": "SELECT AVG(pay_amount) AS avg_amount FROM orders",
        "category": "simple_aggregation",
        "risk": "low",
        "difficulty": "easy",
        "explanation": "简单聚合：订单金额平均值",
    },
    {
        "question": "一共有多少个客户注册了？",
        "golden_sql": "SELECT COUNT(*) AS customer_count FROM customers",
        "category": "simple_aggregation",
        "risk": "low",
        "difficulty": "easy",
        "explanation": "简单聚合：客户总数计数",
    },
    # time_series（medium / medium）
    {
        "question": "2025年每个月的订单数",
        "golden_sql": "SELECT DATE_FORMAT(order_date, '%Y-%m') AS month, COUNT(*) AS order_count FROM orders WHERE YEAR(order_date) = 2025 GROUP BY month ORDER BY month",
        "category": "time_series",
        "risk": "medium",
        "difficulty": "medium",
        "explanation": "时间序列：按月分组的订单计数",
    },
    {
        "question": "2026年每个季度的销售额",
        "golden_sql": "SELECT QUARTER(order_date) AS quarter, SUM(pay_amount) AS sales_amount FROM orders WHERE YEAR(order_date) = 2026 GROUP BY quarter ORDER BY quarter",
        "category": "time_series",
        "risk": "medium",
        "difficulty": "medium",
        "explanation": "时间序列：按季度分组的销售额",
    },
    {
        "question": "按月统计各门店的订单数",
        "golden_sql": "SELECT DATE_FORMAT(o.order_date, '%Y-%m') AS month, s.name AS store_name, COUNT(*) AS order_count FROM orders o JOIN stores s ON o.store_id = s.store_id GROUP BY month, s.name ORDER BY month, s.name",
        "category": "time_series",
        "risk": "medium",
        "difficulty": "medium",
        "explanation": "时间序列：按月+门店分组的订单计数（JOIN）",
    },
]


def validate_sql(sql: str, config: dict) -> bool:
    """执行验证：SQL 能执行、结果非空、只读"""
    import pymysql

    db = config.get("database", {})
    conn = pymysql.connect(
        host=db.get("host", "localhost"), port=db.get("port", 3306),
        user=db.get("user", "root"), password=db.get("password", ""),
        database=db.get("name", "smart_query"), charset="utf8mb4",
    )
    try:
        cur = conn.cursor()
        cur.execute(sql)
        rows = cur.fetchall()
        if not rows:
            print(f"    ✗ 结果为空: {sql[:60]}")
            return False
        if not re.match(r"^\s*(SELECT|WITH)\b", sql, re.IGNORECASE):
            print(f"    ✗ 非只读 SQL: {sql[:60]}")
            return False
        print(f"    ✓ 通过（{len(rows)} 行）")
        return True
    except Exception as e:
        print(f"    ✗ 执行失败: {e}")
        return False
    finally:
        conn.close()


def main():
    print("=" * 60)
    print("手动补充题目脚本")
    print("=" * 60)

    config = load_config()

    with open(EVAL_SET_PATH, encoding="utf-8") as f:
        eval_set = json.load(f)
    questions = eval_set["questions"]

    existing_texts = {q["question"].lower().strip() for q in questions}
    id_seq: dict[str, int] = {}
    for q in questions:
        prefix, seq = q["id"].rsplit("-", 1)
        id_seq[prefix] = max(id_seq.get(prefix, 0), int(seq))

    added = 0
    for item in MANUAL_QUESTIONS:
        key = item["question"].lower().strip()
        if key in existing_texts:
            print(f"  跳过（已存在）: {item['question']}")
            continue
        print(f"  验证: {item['question']}")
        if not validate_sql(item["golden_sql"], config):
            print(f"    ✗ 验证未通过，跳过")
            continue
        prefix = {"simple_aggregation": "sa", "time_series": "ts"}[item["category"]]
        id_seq[prefix] = id_seq.get(prefix, 0) + 1
        questions.append({
            "id": f"{prefix}-{id_seq[prefix]:03d}",
            "question": item["question"],
            "golden_sql": item["golden_sql"],
            "category": item["category"],
            "risk": item["risk"],
            "difficulty": item["difficulty"],
            "explanation": item["explanation"],
        })
        existing_texts.add(key)
        added += 1
        print(f"    ✓ 已添加 {prefix}-{id_seq[prefix]:03d}")

    # 重算 stats
    by_cat: dict[str, int] = {}
    by_r = {"high": 0, "medium": 0, "low": 0}
    by_d = {"easy": 0, "medium": 0, "hard": 0}
    for q in questions:
        by_cat[q["category"]] = by_cat.get(q["category"], 0) + 1
        by_r[q.get("risk", "medium")] = by_r.get(q.get("risk", "medium"), 0) + 1
        by_d[q.get("difficulty", "medium")] = by_d.get(q.get("difficulty", "medium"), 0) + 1

    output = {
        "version": eval_set.get("version", "2.0"),
        "questions": questions,
        "stats": {"total": len(questions), "by_category": by_cat,
                  "by_risk": by_r, "by_difficulty": by_d},
    }
    with open(EVAL_SET_PATH, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"\n✓ 新增 {added} 条，评测集共 {len(questions)} 条")
    print(f"  风险分布: {by_r}")
    print(f"  难度分布: {by_d}")


if __name__ == "__main__":
    main()
