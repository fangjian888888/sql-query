#!/usr/bin/env python3
"""
修正 ambiguous_time / null_boundary 类题目的 golden_sql
问题：golden_sql 返回了比问题要求更多的列，而评测按列顺序严格比较。
修复：golden_sql 只返回问题明确要求的核心列。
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
    "at-004": """SELECT ROUND(AVG(TIMESTAMPDIFF(MINUTE, l.ship_date, l.delivery_date)) / 60, 2) AS avg_delivery_hours
FROM logistics l
WHERE l.delivery_date IS NOT NULL
  AND l.ship_date IS NOT NULL
  AND l.delivery_date >= DATE_SUB(CURDATE(), INTERVAL 7 DAY)""",
    "at-008": """SELECT s.store_id, s.name AS store_name, ROUND(AVG(o.pay_amount), 2) AS avg_order_value
FROM orders o
JOIN stores s ON s.store_id = o.store_id
WHERE o.status = 2
  AND o.order_date >= DATE_SUB(CURDATE(), INTERVAL 6 MONTH)
GROUP BY s.store_id, s.name
ORDER BY avg_order_value DESC""",
    "at-011": """SELECT DATE_FORMAT(order_date, '%Y-%m') AS order_month, COUNT(*) AS order_count
FROM orders
WHERE order_date >= DATE_FORMAT(CURDATE(), '%Y-01-01')
  AND order_date < DATE_ADD(DATE_FORMAT(CURDATE(), '%Y-01-01'), INTERVAL 1 YEAR)
GROUP BY DATE_FORMAT(order_date, '%Y-%m')
ORDER BY order_month""",
    "at-013": """SELECT c.city AS city, SUM(o.pay_amount) AS total_pay_amount
FROM orders o
JOIN customers c ON o.customer_id = c.customer_id
WHERE o.status = 2
  AND YEAR(o.order_date) = YEAR(CURDATE()) - 1
GROUP BY c.city
ORDER BY total_pay_amount DESC
LIMIT 1""",
    "at-016": """SELECT city, COUNT(*) AS new_store_count
FROM stores
WHERE YEAR(open_date) = YEAR(CURDATE())
GROUP BY city
ORDER BY new_store_count DESC""",
    "nb-002": """SELECT p.product_id, p.name AS product_name, i.store_id, i.stock_quantity, i.safety_stock
FROM inventory i
JOIN products p ON i.product_id = p.product_id
WHERE i.stock_quantity < i.safety_stock
ORDER BY i.stock_quantity - i.safety_stock ASC""",
    "nb-006": """SELECT s.store_id, s.name AS store_name
FROM stores s
WHERE NOT EXISTS (
    SELECT 1
    FROM orders o
    WHERE o.store_id = s.store_id
      AND o.order_date >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
)
ORDER BY s.store_id""",
    "nb-015": """SELECT p.product_id, p.name, p.category, inv.stock_quantity, inv.safety_stock
FROM products p
JOIN inventory inv ON p.product_id = inv.product_id
WHERE inv.stock_quantity < 10
ORDER BY inv.stock_quantity ASC""",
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
    print("修正 ambiguous_time / null_boundary golden_sql")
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
