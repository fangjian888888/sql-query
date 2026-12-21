"""sql-query 入口（阶段 1.2/1.3 串联）。

用法：
    python -m src.main "上个月销售额最高的前10个门店"

流程：提问 → SQL 生成 → 执行 → 结果呈现。
"""
from __future__ import annotations

import sys

from src.config import load_config
from src.execution import execute_with_retry
from src.permissions import ROLE_ADMIN, apply_permission
from src.presentation import render_table
from src.sql_generation import generate_sql_with_knowledge


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python -m src.main \"<自然语言提问>\"")
        return 1
    question = sys.argv[1]
    config = load_config()

    print(f"🔍 提问: {question}")
    print()

    # SQL 生成（阶段 3.4：知识驱动，检索口径/术语/样例）
    sql = generate_sql_with_knowledge(question, config)
    print(f"📝 生成 SQL:\n{sql}")
    print()

    # 执行 + 自纠错；所有尝试均经过只读安全闸门。
    results, final_sql, retry_count = execute_with_retry(
        sql, config, question,
        sql_transform=lambda candidate: apply_permission(candidate, role=ROLE_ADMIN, dialect=config["database"].get("db_type", "mysql")),
    )
    if retry_count > 0:
        print(f"🔧 自纠错重试了 {retry_count} 次")

    # 结果呈现（阶段 1.3）
    print(f"📊 查询结果（{len(results)} 行）:")
    print(render_table(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
