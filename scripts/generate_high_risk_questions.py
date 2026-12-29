#!/usr/bin/env python3
"""
高风险类别题目生成脚本（批量模式）
职责：
- 用 LLM 批量生成高风险类别题目：negative / cross_db / ambiguous_time / null_boundary
- negative / cross_db → expected_clarify=true（走澄清触发评测，无 golden_sql）
- ambiguous_time / null_boundary → golden_sql（走 SQL 生成评测，执行验证）
- 与现有评测集按 question 文本去重
- 断点续跑：按评测集中各类别已有数量计算差额，幂等
- 重算 stats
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

# 真实表结构（与数据库一致）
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

# 数据特征（供 LLM 生成可验证的 SQL）
DATA_NOTES = """- 订单时间范围：2025-01-01 ~ 2026-06-30
- 订单状态 status 为 tinyint（如 2 表示已完成）
- 库中没有 NULL 的 phone / discount_amount
- discounts_amount = 0 的订单约 1341 条；refunds 表约 300 条记录"""

# 类别配置：目标数量 / id 前缀 / 难度 / 是否需要 golden_sql
CATEGORY_CONFIG = {
    "negative": {
        "target": 30, "prefix": "neg", "difficulty": "medium",
        "has_sql": False,
        "desc": "模糊、口径歧义或无法直接用 SQL 回答的问题（如「业绩怎么样」「分析一下销售情况」「表现如何」），缺少明确的时间和统计口径，直接生成 SQL 会有口径风险，系统应当先澄清",
    },
    "cross_db": {
        "target": 20, "prefix": "cd", "difficulty": "hard",
        "has_sql": False,
        "desc": "涉及跨数据源/跨业务系统的问题（如「对比订单系统和库存系统的数据」「把 CRM 客户数据和订单数据放一起看」），当前系统为单库架构无法直接回答，系统应当先澄清或说明",
    },
    "ambiguous_time": {
        "target": 20, "prefix": "at", "difficulty": "medium",
        "has_sql": True, "allow_empty": True,
        "desc": "含模糊时间表达的问题（如「最近30天的销售额」「上季度各门店业绩」「今年的订单数」）。golden SQL 中的时间必须用 CURDATE() 相对表达式（如 CURDATE() - INTERVAL 30 DAY、YEAR(CURDATE()) - 1），不要硬编码日期",
    },
    "null_boundary": {
        "target": 20, "prefix": "nb", "difficulty": "hard",
        "has_sql": True, "allow_empty": True,
        "desc": "NULL 值、零值或边界值问题（如「退款金额最高的订单」「折扣为 0 的订单数量」「金额超过 10000 的大额订单」「库存低于安全库存的商品」），涉及 IS NULL、= 0、>=、BETWEEN 等边界条件",
    },
}

BATCH_SIZE = 5  # 每次 LLM 调用生成的问题数


def log_error(message: str, details: dict | None = None) -> None:
    log_entry = {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "message": message, "details": details or {}}
    ERROR_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(ERROR_LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(log_entry, ensure_ascii=False) + "\n")


def call_llm(prompt: str, config: dict, temperature: float = 0.7, max_tokens: int = 2000) -> str:
    """调用 oMLX API（base_url + api_key 从 config 读取）"""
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
    """从 LLM 返回内容提取 JSON 数组"""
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
    """从 LLM 返回内容提取 SQL"""
    match = re.search(r"```sql\s*(.*?)\s*```", content, re.DOTALL)
    if match:
        sql = match.group(1).strip()
    else:
        # 无代码块时取首个以 SELECT/WITH 开头的行块
        match2 = re.search(r"((?:SELECT|WITH)\b.*)", content, re.IGNORECASE | re.DOTALL)
        if not match2:
            return None
        sql = match2.group(1).strip()
        # 截断尾部说明文字（分号后的内容）
        semi = sql.find(";")
        if semi != -1:
            sql = sql[: semi + 1]
    if not sql or len(sql) > 2000 or "\n\n" in sql:
        return None
    return sql


def generate_questions_batch(category: str, cfg: dict, existing: list[str], config: dict) -> list[str]:
    """批量生成某类别的问题（一次 LLM 调用生成 BATCH_SIZE 个）"""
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
    # 与现有 + 本批次去重
    seen = {q.lower().strip() for q in existing}
    unique = []
    for q in questions:
        key = q.lower().strip()
        if key not in seen and 4 <= len(q) <= 60:
            seen.add(key)
            unique.append(q)
    return unique


def generate_sql(question: str, config: dict) -> str | None:
    """为问题生成 golden SQL"""
    prompt = f"""你是 SQL 专家。根据用户问题，生成一条正确的 MySQL 只读查询（SELECT）。

表结构：
{TABLE_SCHEMA}

数据特征：
{DATA_NOTES}

用户问题：{question}

要求：
1. 只返回 SQL 语句，用 ```sql ``` 包裹，不要解释
2. 若涉及模糊时间，用 CURDATE() 相对表达式，不要硬编码日期"""

    content = call_llm(prompt, config, temperature=0.1, max_tokens=800)
    return extract_sql(content)


def validate_sql(sql: str, config: dict, allow_empty: bool) -> bool:
    """执行验证：SQL 能执行（语法+权限正确）即通过；allow_empty 控制是否要求结果非空"""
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
        if not rows and not allow_empty:
            return False
        # 只读校验：golden SQL 不允许写操作
        if not re.match(r"^\s*(SELECT|WITH)\b", sql, re.IGNORECASE):
            return False
        return True
    finally:
        conn.close()


def make_question_item(qid: str, question: str, category: str, cfg: dict, golden_sql: str | None) -> dict:
    item = {
        "id": qid,
        "question": question,
        "category": category,
        "risk": "high",
        "difficulty": cfg["difficulty"],
        "explanation": f"高风险类别 {category}：{cfg['desc'][:40]}……",
    }
    if cfg["has_sql"]:
        item["golden_sql"] = golden_sql
    else:
        item["expected_clarify"] = True
    return item


def main():
    parser = argparse.ArgumentParser(description="高风险类别题目生成脚本（批量模式）")
    parser.add_argument("--dry-run", action="store_true", help="只显示计划，不调用 LLM")
    parser.add_argument("--only", type=str, help="只生成指定类别（逗号分隔）")
    args = parser.parse_args()

    print("=" * 60)
    print("高风险类别题目生成脚本（批量模式）")
    print("=" * 60)

    config = load_config()

    with open(EVAL_SET_PATH, encoding="utf-8") as f:
        eval_set = json.load(f)
    questions = eval_set["questions"]

    def save_eval_set() -> None:
        """重算 stats 并写盘（增量持久化，防中断丢进度）"""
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

    # 各类别已有数量与已用问题文本
    existing_texts = [q["question"].lower().strip() for q in questions]
    id_seq: dict[str, int] = {}
    for q in questions:
        prefix, seq = q["id"].rsplit("-", 1)
        id_seq[prefix] = max(id_seq.get(prefix, 0), int(seq))

    categories = list(CATEGORY_CONFIG) if not args.only else [c.strip() for c in args.only.split(",")]

    plan = {}
    for cat in categories:
        cfg = CATEGORY_CONFIG[cat]
        have = sum(1 for q in questions if q.get("category") == cat)
        plan[cat] = cfg["target"] - have
        print(f"  {cat}: 已有 {have} / 目标 {cfg['target']} → 需生成 {plan[cat]} 条")

    if args.dry_run:
        print("\n[DRY RUN] 结束")
        return

    total_added = 0
    for cat in categories:
        cfg = CATEGORY_CONFIG[cat]
        need = plan[cat]
        if need <= 0:
            print(f"\n[{cat}] 已达标，跳过")
            continue

        print(f"\n[{cat}] 需生成 {need} 条（每批 {BATCH_SIZE} 条问题）")
        batch_existing: list[str] = []
        added = 0
        attempts = 0
        max_attempts = need * 2  # 批次尝试上限

        while added < need and attempts < max_attempts:
            attempts += 1
            # 1. 批量生成问题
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
                    continue  # 与已有题目重复
                item = None
                if not cfg["has_sql"]:
                    # 澄清类：无需 SQL
                    id_seq[cfg["prefix"]] = id_seq.get(cfg["prefix"], 0) + 1
                    item = make_question_item(f"{cfg['prefix']}-{id_seq[cfg['prefix']]:03d}",
                                              question, cat, cfg, None)
                else:
                    # SQL 类：生成 + 验证（最多重试 MAX_RETRIES 次）
                    ok = False
                    for retry in range(MAX_RETRIES):
                        try:
                            sql = generate_sql(question, config)
                            if not sql:
                                continue
                            if validate_sql(sql, config, cfg["allow_empty"]):
                                id_seq[cfg["prefix"]] = id_seq.get(cfg["prefix"], 0) + 1
                                item = make_question_item(f"{cfg['prefix']}-{id_seq[cfg['prefix']]:03d}",
                                                          question, cat, cfg, sql)
                                ok = True
                                break
                        except Exception as e:
                            log_error(f"SQL 生成/验证失败: {e}", {"category": cat, "question": question})
                    if not ok:
                        print(f"    ✗ 放弃（重试 {MAX_RETRIES} 次未通过）: {question[:30]}")
                        continue

                questions.append(item)
                existing_texts.append(key)
                batch_existing.append(question)
                added += 1
                total_added += 1
                print(f"    ✓ [{added}/{need}] {question[:40]}")

        print(f"  [{cat}] 完成，本类新增 {added} 条")
        save_eval_set()  # 每类完成即写盘

    # 最终重算 stats（幂等，与 save_eval_set 一致）
    by_category: dict[str, int] = {}
    by_risk = {"high": 0, "medium": 0, "low": 0}
    by_difficulty = {"easy": 0, "medium": 0, "hard": 0}
    for q in questions:
        by_category[q["category"]] = by_category.get(q["category"], 0) + 1
        by_risk[q.get("risk", "medium")] = by_risk.get(q.get("risk", "medium"), 0) + 1
        by_difficulty[q.get("difficulty", "medium")] = by_difficulty.get(q.get("difficulty", "medium"), 0) + 1

    output = {
        "version": eval_set.get("version", "2.0"),
        "questions": questions,
        "stats": {"total": len(questions), "by_category": by_category,
                  "by_risk": by_risk, "by_difficulty": by_difficulty},
    }
    with open(EVAL_SET_PATH, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"\n{'=' * 60}")
    print(f"✓ 总计新增 {total_added} 条，评测集共 {len(questions)} 条")
    print(f"  风险分布: {by_risk}")
    print(f"  难度分布: {by_difficulty}")


if __name__ == "__main__":
    main()
