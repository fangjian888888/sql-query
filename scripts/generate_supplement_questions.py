#!/usr/bin/env python3
"""
补充题目生成脚本（中低风险类别）
职责：
- 用 LLM 批量生成中低风险类别题目（simple_aggregation / time_series /
  join_aggregation / group_distribution / time_filter）
- 生成 golden_sql + 执行验证（allow_empty=False）
- 与现有评测集按 question 文本去重，增量写盘
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from src.config import load_config

EVAL_SET_PATH = _ROOT / "tests" / "eval_set.json"
ERROR_LOG_PATH = _ROOT / "data" / "eval_errors.log"
MAX_RETRIES = 3
BATCH_SIZE = 5

TABLE_SCHEMA = """- orders (order_id, customer_id, store_id, order_date datetime, status tinyint, pay_amount decimal, discount_amount decimal)
- customers (customer_id, name, phone, city, register_date date, gender tinyint)
- stores (store_id, name, city, region, open_date date)
- products (product_id, name, category varchar, supplier_id, price decimal, status tinyint)
- order_items (item_id, order_id, product_id, quantity, unit_price decimal)
- refunds (refund_id, order_id, refund_amount decimal, refund_date datetime, reason varchar)
- payments (payment_id, order_id, payment_method tinyint, payment_amount decimal, payment_date datetime, status tinyint)
- inventory (inventory_id, store_id, product_id, stock_quantity, safety_stock, updated_at datetime)
- logistics (logistics_id, order_id, logistics_company, tracking_number, ship_date datetime, delivery_date datetime, status tinyint)
- employees (employee_id, store_id, name, position, hire_date, salary decimal, status tinyint)
- reviews (review_id, order_id, product_id, customer_id, rating tinyint, content, review_date datetime)"""

DATA_NOTES = """- 订单时间范围：2025-01-01 ~ 2026-06-30
- 订单状态 status 为 tinyint（如 2 表示已完成）
- 库中没有 NULL 的 phone / discount_amount
- discounts_amount = 0 的订单约 1341 条；refunds 表约 300 条记录"""

# 类别配置：目标新增数量 / id 前缀 / 难度 / 风险 / 描述
CATEGORY_CONFIG = {
    "simple_aggregation": {
        "target": 3, "prefix": "sa", "difficulty": "easy", "risk": "low",
        "desc": "简单聚合：单个指标的总量/计数/平均值（如总销售额、订单总数、平均订单金额），不需要 JOIN",
    },
    "time_series": {
        "target": 3, "prefix": "ts", "difficulty": "medium", "risk": "medium",
        "desc": "时间序列：按月/按季度/按年分组的趋势统计（如每月订单数、季度销售额），需要 DATE_FORMAT 或 YEAR/MONTH 提取",
    },
    "join_aggregation": {
        "target": 3, "prefix": "ja", "difficulty": "medium", "risk": "medium",
        "desc": "JOIN 聚合：按门店/客户/品类等维度分组的聚合统计，需要 JOIN 关联 orders 与 stores/customers/products",
    },
    "group_distribution": {
        "target": 2, "prefix": "gd", "difficulty": "easy", "risk": "low",
        "desc": "分组分布：按状态/类型/渠道等分类字段分组计数（如各订单状态数量、各支付方式笔数）",
    },
    "time_filter": {
        "target": 2, "prefix": "tf", "difficulty": "easy", "risk": "low",
        "desc": "时间过滤：带明确年份/时间段条件的查询（如 2025 年的销售额、2026 年上半年的订单数），时间条件必须用明确年份，不要用 CURDATE() 相对表达式",
    },
}


def log_error(message: str, details: dict | None = None) -> None:
    log_entry = {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "message": message, "details": details or {}}
    ERROR_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(ERROR_LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(log_entry, ensure_ascii=False) + "\n")


def call_llm(prompt: str, config: dict, temperature: float = 0.7, max_tokens: int = 2000) -> str:
    import requests

    omlx = config.get("omlx", {})
    base_url = omlx.get("base_url", "http://127.0.0.1:8099/v1").rstrip("/")
    api_key = omlx.get("api_key", "")

    resp = requests.post(
        f"{base_url}/chat/completions",
        json={
            "model": omlx.get("model", ""),
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "max_tokens": max_tokens,
        },
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        timeout=120,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


def extract_json_array(content: str) -> list:
    match = re.search(r"\[.*\]", content, re.DOTALL)
    if match:
        try:
            arr = json.loads(match.group(0))
            if isinstance(arr, list):
                return [str(x) for x in arr if isinstance(x, str) and x.strip()]
        except json.JSONDecodeError:
            pass
    return []


def extract_sql(content: str) -> str | None:
    match = re.search(r"```sql\s*(.*?)\s*```", content, re.DOTALL)
    if match:
        sql = match.group(1).strip()
    else:
        match2 = re.search(r"((?:SELECT|WITH)\b.*)", content, re.IGNORECASE | re.DOTALL)
        if not match2:
            return None
        sql = match2.group(1).strip()
        semi = sql.find(";")
        if semi != -1:
            sql = sql[: semi + 1]
    if not sql or len(sql) > 2000 or "\n\n" in sql:
        return None
    return sql


def generate_questions_batch(category: str, cfg: dict, existing: list[str], config: dict) -> list[str]:
    existing_hint = ""
    if existing:
        sample = "、".join(f"「{q}」" for q in existing[-8:])
        existing_hint = f"\n已生成的题目有（不要重复相似的问题）：{sample}"

    prompt = f"""你是 ChatBI 评测集标注专家。请生成 {BATCH_SIZE} 个「{category}」类别的用户问题。

类别定义：{cfg['desc']}

业务场景：电商平台（订单、客户、门店、商品、退款、库存、物流、员工、评价）。
{existing_hint}

要求：
1. 问题必须是真实用户会问电商数据助手的话，口语化、简短
2. 每个问题之间话题和措辞要有明显差异（不同指标、不同维度、不同表述方式）
3. 只返回 JSON 数组，格式：["问题1", "问题2", ...]，不要解释"""

    content = call_llm(prompt, config, temperature=0.9)
    questions = extract_json_array(content)
    seen = {q.lower().strip() for q in existing}
    unique = []
    for q in questions:
        key = q.lower().strip()
        if key not in seen and 4 <= len(q) <= 60:
            seen.add(key)
            unique.append(q)
    return unique


def generate_sql(question: str, config: dict) -> str | None:
    prompt = f"""你是 SQL 专家。根据用户问题，生成一条正确的 MySQL 只读查询（SELECT）。

表结构：
{TABLE_SCHEMA}

数据特征：
{DATA_NOTES}

用户问题：{question}

要求：
1. 只返回 SQL 语句，用 ```sql ``` 包裹，不要解释
2. 若涉及模糊时间，用 CURDATE() 相对表达式，不要硬编码日期；若问题含明确年份，用该年份"""

    content = call_llm(prompt, config, temperature=0.1, max_tokens=800)
    return extract_sql(content)


def validate_sql(sql: str, config: dict) -> bool:
    """执行验证：SQL 能执行且结果非空、只读"""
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
            return False
        if not re.match(r"^\s*(SELECT|WITH)\b", sql, re.IGNORECASE):
            return False
        return True
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="补充题目生成脚本（中低风险类别）")
    parser.add_argument("--dry-run", action="store_true", help="只显示计划，不调用 LLM")
    parser.add_argument("--only", type=str, help="只生成指定类别（逗号分隔）")
    args = parser.parse_args()

    print("=" * 60)
    print("补充题目生成脚本（中低风险类别）")
    print("=" * 60)

    config = load_config()

    with open(EVAL_SET_PATH, encoding="utf-8") as f:
        eval_set = json.load(f)
    questions = eval_set["questions"]

    def save_eval_set() -> None:
        by_cat: dict[str, int] = {}
        by_r = {"high": 0, "medium": 0, "low": 0}
        by_d = {"easy": 0, "medium": 0, "hard": 0}
        for q in questions:
            by_cat[q["category"]] = by_cat.get(q["category"], 0) + 1
            by_r[q.get("risk", "medium")] = by_r.get(q.get("risk", "medium"), 0) + 1
            by_d[q.get("difficulty", "medium")] = by_d.get(q.get("difficulty", "medium"), 0) + 1
        out = {
            "version": eval_set.get("version", "2.0"),
            "questions": questions,
            "stats": {"total": len(questions), "by_category": by_cat,
                      "by_risk": by_r, "by_difficulty": by_d},
        }
        with open(EVAL_SET_PATH, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)

    existing_texts = [q["question"].lower().strip() for q in questions]
    id_seq: dict[str, int] = {}
    for q in questions:
        prefix, seq = q["id"].rsplit("-", 1)
        id_seq[prefix] = max(id_seq.get(prefix, 0), int(seq))

    print(f"当前总数: {len(questions)}")
    categories = list(CATEGORY_CONFIG) if not args.only else [c.strip() for c in args.only.split(",")]
    for cat in categories:
        print(f"  {cat}: 计划新增 {CATEGORY_CONFIG[cat]['target']} 条")

    if args.dry_run:
        print("\n[DRY RUN] 结束")
        return

    total_added = 0
    for cat in categories:
        cfg = CATEGORY_CONFIG[cat]
        need = cfg["target"]
        print(f"\n[{cat}] 需生成 {need} 条")
        batch_existing: list[str] = []
        added = 0
        attempts = 0
        max_attempts = need * 2

        while added < need and attempts < max_attempts:
            attempts += 1
            try:
                batch = generate_questions_batch(cat, cfg, batch_existing, config)
            except Exception as e:
                log_error(f"批量生成问题失败: {e}", {"category": cat, "attempt": attempts})
                print(f"    ✗ 批次问题生成失败: {e}")
                time.sleep(2)
                continue
            if not batch:
                print(f"    ✗ 批次解析为空（attempt {attempts}）")
                continue

            for question in batch:
                if added >= need:
                    break
                key = question.lower().strip()
                if key in existing_texts:
                    continue
                ok = False
                for retry in range(MAX_RETRIES):
                    try:
                        sql = generate_sql(question, config)
                        if not sql:
                            continue
                        if validate_sql(sql, config):
                            id_seq[cfg["prefix"]] = id_seq.get(cfg["prefix"], 0) + 1
                            questions.append({
                                "id": f"{cfg['prefix']}-{id_seq[cfg['prefix']]:03d}",
                                "question": question,
                                "golden_sql": sql,
                                "category": cat,
                                "risk": cfg["risk"],
                                "difficulty": cfg["difficulty"],
                                "explanation": f"中低风险类别 {cat}：{cfg['desc'][:40]}……",
                            })
                            ok = True
                            break
                    except Exception as e:
                        log_error(f"SQL 生成/验证失败: {e}", {"category": cat, "question": question})
                if not ok:
                    print(f"    ✗ 放弃（重试 {MAX_RETRIES} 次未通过）: {question[:30]}")
                    continue
                existing_texts.append(key)
                batch_existing.append(question)
                added += 1
                total_added += 1
                print(f"    ✓ [{added}/{need}] {question[:40]}")

        print(f"  [{cat}] 完成，本类新增 {added} 条")
        save_eval_set()

    print(f"\n{'=' * 60}")
    print(f"✓ 总计新增 {total_added} 条，评测集共 {len(questions)} 条")


if __name__ == "__main__":
    main()
