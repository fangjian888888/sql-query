"""Execution Accuracy 测量（阶段 4.1）。

测量逻辑：
1. 加载评测集（question + golden SQL）
2. 对每个问题：
   - 系统生成 SQL（generate_sql_with_knowledge）
   - 执行系统 SQL → 结果 A
   - 执行 golden SQL → 结果 B
   - 比较结果 A/B 是否一致（Execution Accuracy）
3. 输出准确率报告

Execution Accuracy 判定：执行结果一致即正确（忽略列名、忽略行序）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

# 项目根加入 path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import load_config
from src.execution import execute_sql
from src.sql_generation import generate_sql_with_knowledge
from src.evaluation import build_report, save_report
from src.semantic_model import load_semantic_model, semantic_version


def normalize_results(results: list[dict]) -> list[tuple]:
    """归一化结果（忽略列名、排序，用于比较）。

    Execution Accuracy：执行结果一致即正确。
    - 忽略列名（只比较值）
    - 排序（忽略行序、列序）
    """
    if not results:
        return []
    rows = []
    for row in results:
        # 值排序（忽略列顺序），转字符串统一类型
        values = tuple(sorted(str(v) for v in row.values()))
        rows.append(values)
    rows.sort()  # 忽略行序
    return rows


def compare_results(result_a: list[dict], result_b: list[dict]) -> bool:
    """比较两个结果是否一致（Execution Accuracy）。"""
    return normalize_results(result_a) == normalize_results(result_b)


def run_eval(config: dict, eval_set_path: str, verbose: bool = True) -> dict:
    """跑评测集，返回准确率报告。"""
    with open(eval_set_path, encoding="utf-8") as f:
        eval_set = json.load(f)

    correct = 0
    total = len(eval_set)
    details = []

    for i, item in enumerate(eval_set, 1):
        question = item["question"]
        golden_sql = item["golden_sql"]
        category = item.get("category", "")

        if verbose:
            print(f"\n[{i}/{total}] {question} ({category})")

        try:
            # 系统生成 SQL；失败（如 oMLX 偶发内存超限）重试一次，
            # 避免基础设施抖动把偶发失败计入能力评分
            try:
                generated_sql = generate_sql_with_knowledge(question, config)
            except Exception:  # noqa: BLE001
                generated_sql = generate_sql_with_knowledge(question, config)
            if not generated_sql:
                generated_sql = generate_sql_with_knowledge(question, config)

            # 执行两条 SQL
            result_generated = execute_sql(generated_sql, config)
            result_golden = execute_sql(golden_sql, config)

            # 比较
            is_correct = compare_results(result_generated, result_golden)
            if is_correct:
                correct += 1

            if verbose:
                status = "✅" if is_correct else "❌"
                print(f"  {status} 生成: {generated_sql.replace(chr(10), ' ')[:90]}")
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

    model = load_semantic_model()
    report = build_report(details, {
        "semantic_model": semantic_version(model),
        "sql_policy": "readonly-v1",
        "eval_set": Path(eval_set_path).name,
    })
    accuracy = report["accuracy"]

    if verbose:
        print(f"\n{'='*60}")
        print(f"Execution Accuracy: {correct}/{total} = {accuracy:.1%}")
        print(f"{'='*60}")

    return report


if __name__ == "__main__":
    config = load_config()
    eval_set_path = str(Path(__file__).resolve().parent / "eval_set.json")
    report = run_eval(config, eval_set_path)

    # 保存报告
    report_path = str(Path(__file__).resolve().parent / "eval_report.json")
    save_report(report, report_path)
    print(f"\n报告已保存: {report_path}")
