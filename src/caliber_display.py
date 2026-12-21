"""口径展示（阶段 2.3）。

从 SQL 提取口径信息：用了哪些表 + 命中哪些口径规则。
让用户看到"这个数怎么算的"，建立信任。
"""
from __future__ import annotations

import re

# 口径规则（与 sql_generation.BUSINESS_RULES 对应，用于匹配命中）
_CALIBER_RULES = [
    {"keyword": "status", "pattern": r"status\s*=\s*2",
     "desc": "销售额只算 status=2（已支付）"},
    {"keyword": "pay_amount", "pattern": r"pay_amount",
     "desc": "pay_amount 含运费不含优惠"},
    {"keyword": "refunds", "pattern": r"refunds",
     "desc": "净销售额 = 销售额 - 退款"},
]

# 表名（练习库的 6 张表）
_KNOWN_TABLES = ("orders", "customers", "products", "stores",
                 "order_items", "refunds")


def extract_caliber_info(sql: str) -> dict:
    """从 SQL 提取口径信息。

    Returns:
        {"tables": list[str], "calibers": list[str], "sql": str}
    """
    sql_lower = sql.lower()

    # 提取用到的表
    tables = [t for t in _KNOWN_TABLES
              if re.search(rf"\b{t}\b", sql_lower)]

    # 匹配命中的口径规则
    calibers = [rule["desc"] for rule in _CALIBER_RULES
                if re.search(rule["pattern"], sql_lower)]

    return {"tables": tables, "calibers": calibers, "sql": sql}
