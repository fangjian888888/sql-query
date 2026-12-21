"""思考模式评测（对比非思考模式基线）。

跑评测集（50 用例），用 enable_thinking=True 生成 SQL，对比准确率。

用法：
    python3 tests/run_eval_thinking.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

# 项目根加入 path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import load_config
from src.execution import execute_sql
from src.sql_generation import generate_sql_with_knowledge


def normalize_results(results: list[dict]) -> list[tuple]:
    """归一化结果（忽略列名、排序，用于比较）。"""
    if not results:
        return []
    rows = []
    for row in results:
        values = tuple(sorted(str(v) for v in row.values()))
        rows.append(values)
    rows.sort()
    return rows


def compare_results(result_a: list[dict], result_b: list[dict]) -> bool:
    """比较两个结果是否一致（Execution Accuracy）。"""
    return normalize_results(result_a) == normalize_results(result_b)


def run_eval_thinking(config: dict, eval_set_path: str, enable_thinking: bool = True, verbose: bool = True) -> dict:
    """跑评测集（思考模式），返回准确率报告。"""
    with open(eval_set_path, encoding="utf-8") as f:
        eval_set = json.load(f)

    correct = 0
    total = len(eval_set)
    details = []
    total_time = 0.0

    for i, item in enumerate(eval_set, 1):
        question = item["question"]
        golden_sql = item["golden_sql"]
        category = item.get("category", "")

        if verbose:
            print(f"\n[{i}/{total}] {question} ({category})")

        try:
            start = time.perf_counter()
            # 系统生成 SQL（思考模式）
            generated_sql = generate_sql_with_knowledge(question, config, enable_thinking=enable_thinking)
            elapsed = time.perf_counter() - start
            total_time += elapsed

            # 执行两条 SQL
            result_generated = execute_sql(generated_sql, config)
            result_golden = execute_sql(golden_sql, config)

            # 比较
            is_correct = compare_results(result_generated, result_golden)
            if is_correct:
                correct += 1

            if verbose:
                status = "✅" if is_correct else "❌"
                print(f"  {status} [{elapsed:.1f}s] 生成: {generated_sql.replace(chr(10), ' ')[:90]}")
                if not is_correct:
                    print(f"     golden: {golden_sql.replace(chr(10), ' ')[:90]}")
                    print(f"     生成结果: {str(result_generated[:2])[:80]}")
                    print(f"     golden结果: {str(result_golden[:2])[:80]}")

            details.append({
                "id": item.get("id"),
                "question": question,
                "category": category,
                "correct": is_correct,
                "generated_sql": generated_sql,
                "elapsed_s": round(elapsed, 2),
            })
        except Exception as e:  # noqa: BLE001
            if verbose:
                print(f"  ❌ 错误: {e}")
            details.append({
                "id": item.get("id"),
                "question": question,
                "category": category,
                "correct": False,
                "error": str(e),
            })

    accuracy = correct / total if total else 0
    avg_time = total_time / total if total else 0

    report = {
        "mode": "thinking" if enable_thinking else "non-thinking",
        "correct": correct,
        "total": total,
        "accuracy": round(accuracy, 4),
        "avg_time_s": round(avg_time, 2),
        "total_time_s": round(total_time, 2),
        "details": details,
    }

    if verbose:
        print(f"\n{'='*60}")
        print(f"Execution Accuracy ({report['mode']}): {correct}/{total} = {accuracy:.1%}")
        print(f"平均耗时: {avg_time:.2f}s/用例，总耗时: {total_time:.1f}s")
        print(f"{'='*60}")

    return report


if __name__ == "__main__":
    config = load_config()
    eval_set_path = str(Path(__file__).resolve().parent / "eval_set.json")

    print("=== 思考模式评测（enable_thinking=True）===\n")
    report = run_eval_thinking(config, eval_set_path, enable_thinking=True, verbose=True)

    # 保存报告
    report_path = Path(__file__).resolve().parent / "eval_report_thinking.json"
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\n报告已保存: {report_path}")
