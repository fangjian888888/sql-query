#!/usr/bin/env python3
"""BIRD dev 外部盲测：陌生数据库泛化准确率（EX）。

与练习库评测的区别：不注入任何练习库语义规则 / 口径 / 样例，
只给 schema 文本 + 问题，测纯泛化能力——验证 95.5% 是否只是练习库过拟合。

用法：
    python3 tests/external_benchmark.py [--per-db 10] [--data-dir /tmp/dev_20240627]

数据准备（首次）：
    curl -L -o /tmp/bird_dev.zip https://bird-bench.oss-cn-beijing.aliyuncs.com/dev.zip
    unzip /tmp/bird_dev.zip "dev_20240627/dev.json" "dev_20240627/dev_tables.json" "dev_20260627/dev_databases.zip"
    unzip /tmp/dev_20240627/dev_databases.zip -d /tmp/dev_20240627/
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import load_config
from src.sql_generation import call_omlx, extract_sql


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _sample_distinct_values(conn: sqlite3.Connection, table: str, column: str, max_distinct: int = 100, sample_limit: int = 20) -> list[str] | None:
    """低基数列采样 distinct 值（值 grounding）；distinct 超阈值返回 None。"""
    try:
        count = conn.execute(f"SELECT COUNT(DISTINCT {_quote_ident(column)}) FROM {_quote_ident(table)}").fetchone()[0]
        if count > max_distinct:
            return None
        rows = conn.execute(f"SELECT DISTINCT {_quote_ident(column)} FROM {_quote_ident(table)} LIMIT {sample_limit}").fetchall()
        return [str(r[0]) for r in rows if r[0] is not None]
    except Exception:
        return None


def build_schema_text(entry: dict, db_path: str | None = None) -> str:
    """从 BIRD dev_tables.json 条目拼 schema 文本（用原始表名/列名，gold SQL 即用原始名）。

    db_path 给定时，对低基数列采样 distinct 值注入（值 grounding），
    避免 LLM 猜枚举值（如 'East Bohemia'）。
    """
    tables_by_idx: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for (t_idx, col_name), orig, col_type in zip(
        entry["column_names"], entry["column_names_original"], entry["column_types"]
    ):
        if t_idx < 0:
            continue  # '*' 星号行
        tables_by_idx[t_idx].append((orig, col_type))

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) if db_path else None
    lines = []
    for t_idx, orig_table in enumerate(entry["table_names_original"]):
        lines.append(f"### {orig_table}")
        for col_name, col_type in tables_by_idx.get(t_idx, []):
            line = f"  `{col_name}` {col_type}"
            if conn is not None:
                values = _sample_distinct_values(conn, orig_table, col_name)
                if values:
                    line += " -- 示例值: " + ", ".join(values)
            lines.append(line)
    if conn is not None:
        conn.close()
    return "\n".join(lines)


def execute_sqlite(db_path: str, sql: str) -> list[tuple] | None:
    """在 SQLite 执行 SQL，返回行列表；失败返回 None。"""
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            cur = conn.execute(sql)
            return [tuple(row) for row in cur.fetchall()]
        finally:
            conn.close()
    except Exception:
        return None


def _norm_value(v):
    if isinstance(v, float):
        return round(v, 6)
    return v


def execution_match(pred_rows: list[tuple], gold_rows: list[tuple], gold_sql: str) -> bool:
    """EX 比对：gold SQL 含 ORDER BY 时按顺序比对，否则集合比对。"""
    pred = [tuple(_norm_value(v) for v in row) for row in pred_rows]
    gold = [tuple(_norm_value(v) for v in row) for row in gold_rows]
    if "order by" in gold_sql.lower():
        return pred == gold
    return set(pred) == set(gold)


def main() -> int:
    parser = argparse.ArgumentParser(description="BIRD dev 外部盲测")
    parser.add_argument("--per-db", type=int, default=10, help="每个数据库取前 N 题")
    parser.add_argument("--data-dir", default="/tmp/dev_20240627", help="BIRD dev 解压目录")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    dev = json.loads((data_dir / "dev.json").read_text(encoding="utf-8"))
    tables = {e["db_id"]: e for e in json.loads((data_dir / "dev_tables.json").read_text(encoding="utf-8"))}

    # 按 db 分组，每 db 取前 per_db 题
    by_db: dict[str, list[dict]] = defaultdict(list)
    for item in dev:
        if len(by_db[item["db_id"]]) < args.per_db:
            by_db[item["db_id"]].append(item)

    config = load_config()
    schema_cache: dict[str, str] = {}
    results_by_db: dict[str, list[bool]] = defaultdict(list)
    failures: list[dict] = []

    for db_id, items in by_db.items():
        db_path = data_dir / "dev_databases" / db_id / f"{db_id}.sqlite"
        if not db_path.exists():
            print(f"[跳过] {db_id}: 数据库文件不存在 {db_path}")
            continue
        if db_id not in schema_cache:
            schema_cache[db_id] = build_schema_text(tables[db_id], str(db_path))

        for item in items:
            prompt = (
                "你是 SQLite SQL 生成专家。根据下面的数据库结构，为用户问题生成一条 SQLite SQL。\n\n"
                f"{schema_cache[db_id]}\n\n"
            )
            if item.get("evidence"):
                prompt += f"## 外部知识提示（evidence）\n{item['evidence']}\n\n"
            prompt += (
                f"## 用户问题\n{item['question']}\n\n"
                "## 要求\n"
                "- 只生成一条 SQLite SQL 语句\n"
                "- 用 markdown 代码块包裹（```sql ... ```）\n"
                "- 不要解释，不要多余文字"
            )
            try:
                response = call_omlx(prompt, config)
                pred_sql = extract_sql(response)
            except Exception as exc:
                print(f"  [{db_id}] LLM 调用失败: {exc}")
                results_by_db[db_id].append(False)
                continue

            # 自纠错：执行失败时把错误喂回 LLM 重新生成（最多 2 次）
            for _retry in range(2):
                if execute_sqlite(str(db_path), pred_sql) is not None:
                    break
                try:
                    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                    try:
                        conn.execute(pred_sql)
                        err_msg = ""
                    except Exception as e:
                        err_msg = str(e)
                    finally:
                        conn.close()
                except Exception as e:
                    err_msg = str(e)
                retry_prompt = (
                    "你生成的 SQL 执行失败，请修正后重新生成。\n\n"
                    f"{schema_cache[db_id]}\n\n"
                    f"## 用户问题\n{item['question']}\n\n"
                    f"## 上一版 SQL\n{pred_sql}\n\n"
                    f"## 执行错误\n{err_msg}\n\n"
                    "只生成一条修正后的 SQLite SQL，用 markdown 代码块包裹，不要解释。"
                )
                try:
                    pred_sql = extract_sql(call_omlx(retry_prompt, config))
                except Exception:
                    break

            pred_rows = execute_sqlite(str(db_path), pred_sql)
            gold_rows = execute_sqlite(str(db_path), item["SQL"])
            if pred_rows is None or gold_rows is None:
                ok = pred_rows is not None and gold_rows is not None
                results_by_db[db_id].append(ok)
                if not ok:
                    failures.append({"db_id": db_id, "question": item["question"],
                                     "pred_sql": pred_sql, "gold_sql": item["SQL"],
                                     "note": "执行失败"})
                continue
            ok = execution_match(pred_rows, gold_rows, item["SQL"])
            results_by_db[db_id].append(ok)
            if not ok:
                failures.append({"db_id": db_id, "question": item["question"],
                                 "pred_sql": pred_sql, "gold_sql": item["SQL"],
                                 "note": "结果不匹配"})

    total = sum(len(v) for v in results_by_db.values())
    correct = sum(sum(v) for v in results_by_db.values())
    print(f"\n=== BIRD dev 外部盲测（每 db 前 {args.per_db} 题）===")
    print(f"总体 EX: {correct}/{total} = {correct / total:.1%}" if total else "无数据")
    for db_id, vals in sorted(results_by_db.items()):
        print(f"  {db_id}: {sum(vals)}/{len(vals)} = {sum(vals) / len(vals):.1%}")
    print(f"\n失败样例（前 10 条）:")
    for f in failures[:10]:
        print(f"  [{f['db_id']}] {f['question'][:50]}")
        print(f"    pred: {f['pred_sql'][:120]}")
        print(f"    gold: {f['gold_sql'][:120]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
