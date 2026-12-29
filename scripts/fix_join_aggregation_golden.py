#!/usr/bin/env python3
"""
修正 join_aggregation 类题目的 golden_sql
问题：golden_sql 返回了比问题要求更多的列（store_id、city、order_count 等），
而评测按列顺序严格比较，导致系统生成（只返回核心列）被判错。
修复：golden_sql 只返回问题明确要求的核心列，统一 status=2 口径。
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

# 修正后的 golden_sql（只返回问题要求的核心列）
FIXED_GOLDEN_SQL = {
    "ja-363": """SELECT s.name AS store_name, SUM(o.pay_amount) AS sales_amount
FROM stores s
JOIN orders o ON o.store_id = s.store_id
WHERE o.status = 2
GROUP BY s.store_id, s.name
ORDER BY sales_amount DESC""",
    "ja-362": """SELECT s.name AS store_name, SUM(o.pay_amount) AS sales_amount
FROM stores s
JOIN orders o ON o.store_id = s.store_id
WHERE o.status = 2
GROUP BY s.store_id, s.name
ORDER BY sales_amount DESC""",
    "ja-364": """SELECT s.city,
       ROUND(COUNT(DISTINCT o.order_id) / COUNT(DISTINCT DATE(o.order_date)) / COUNT(DISTINCT s.store_id), 2) AS avg_daily_orders_per_store
FROM stores s
JOIN orders o ON o.store_id = s.store_id
GROUP BY s.city
ORDER BY avg_daily_orders_per_store DESC""",
    "ja-365": """WITH cust_cat AS (
    SELECT p.category, o.customer_id, COUNT(DISTINCT o.order_id) AS order_cnt
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    JOIN products p ON p.product_id = oi.product_id
    WHERE o.status = 2
      AND o.order_date >= DATE_FORMAT(CURDATE(), '%Y-01-01')
      AND o.order_date < DATE_FORMAT(CURDATE() + INTERVAL 1 YEAR, '%Y-01-01')
    GROUP BY p.category, o.customer_id
)
SELECT category, COUNT(*) AS customer_count,
       SUM(CASE WHEN order_cnt >= 2 THEN 1 ELSE 0 END) AS repeat_customer_count,
       ROUND(SUM(CASE WHEN order_cnt >= 2 THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 2) AS repurchase_rate_pct
FROM cust_cat
GROUP BY category
ORDER BY repurchase_rate_pct DESC""",
    "ja-366": """SELECT s.region AS region,
       ROUND(SUM(o.pay_amount) / COUNT(DISTINCT o.order_id), 2) AS avg_order_amount,
       ROUND(COUNT(DISTINCT o.order_id) / COUNT(DISTINCT o.customer_id), 2) AS order_frequency
FROM orders o
JOIN stores s ON s.store_id = o.store_id
WHERE o.status = 2
GROUP BY s.region
ORDER BY avg_order_amount DESC""",
}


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
            print(f"    ✗ 结果为空")
            return False
        if not re.match(r"^\s*(SELECT|WITH)\b", sql, re.IGNORECASE):
            print(f"    ✗ 非只读 SQL")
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
    print("修正 join_aggregation golden_sql")
    print("=" * 60)

    config = load_config()

    with open(EVAL_SET_PATH, encoding="utf-8") as f:
        eval_set = json.load(f)

    fixed = 0
    for q in eval_set["questions"]:
        if q["id"] in FIXED_GOLDEN_SQL:
            print(f"  验证 {q['id']}: {q['question']}")
            if validate_sql(FIXED_GOLDEN_SQL[q["id"]], config):
                q["golden_sql"] = FIXED_GOLDEN_SQL[q["id"]]
                fixed += 1
                print(f"    ✓ 已修正")
            else:
                print(f"    ✗ 验证未通过，保留原 golden_sql")

    with open(EVAL_SET_PATH, "w", encoding="utf-8") as f:
        json.dump(eval_set, f, ensure_ascii=False, indent=2)

    print(f"\n✓ 修正了 {fixed} 条 golden_sql")


if __name__ == "__main__":
    main()
