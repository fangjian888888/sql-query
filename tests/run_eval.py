"""评测脚本 v2（2026-12-23 审计修复）。

修复内容（Step 1.1）：
1. KeyError 修复：40/90 条无 golden_sql 的用例分流到子评测（chart/followup/clarification）
2. normalize_results 修复：保留列对应（不再行内值排序）+ 类型感知比较（数值容差/日期归一）
3. 子评测：chart_recommendation（意图映射）/ followup_understanding / clarification_trigger
4. 类别门禁：集成 evaluation.check_release_gate（参考阈值，非硬门禁）

评测集结构（tests/eval_set.json，90 条）：
- 50 条有 golden_sql → SQL 生成评测（Execution Accuracy）
- 20 条有 expected_chart → 图表推荐评测（意图映射）
- 12 条有 expected_followup + expected_intent → 追问理解评测
- 8 条有 expected_clarify → 澄清触发评测

用法：
    python3 tests/run_eval.py              # 默认：分流到各子评测
    python3 tests/run_eval.py --min-acc 0.9  # 带参考阈值（报告门禁结果，不阻断）
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

# 项目根加入 path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import load_config
from src.execution import execute_sql
from src.sql_generation import generate_sql_with_knowledge
from src.evaluation import build_report, save_report, check_release_gate
from src.semantic_model import load_semantic_model, semantic_version


# ---------------------------------------------------------------------------
# 结果归一化（类型感知 + 保留列对应）
# ---------------------------------------------------------------------------

def _normalize_value(v: Any) -> Any:
    """类型感知的值归一化。

    - 数值（int/float/Decimal）：转 float 并 round(10)，消除 DECIMAL 100.0 vs int 100 的表示差异
    - datetime/date：归一为字符串（datetime → 'YYYY-MM-DD HH:MM:SS'，date → 'YYYY-MM-DD'）
    - 字符串：strip 空白
    - None/bool：原样
    """
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float, Decimal)):
        return round(float(v), 10)
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, str):
        return v.strip()
    return v


def normalize_results(results: list[dict]) -> list[tuple]:
    """归一化结果集（保留列对应 + 忽略行序）。

    修复（审计 P0）：
    - 旧版行内值排序（sorted(str(v) for v in row.values())）摧毁列对应关系，
      列错位类错误（{a:1,b:2} vs {a:2,b:1}）漏检。
    - 新版保留列顺序（row.values() 按 SELECT 列序），仅忽略行序。
    - 类型感知：数值容差、日期归一，消除假阴性。
    """
    if not results:
        return []
    rows = []
    for row in results:
        # 保留列顺序（不排序行内值），归一化每个值
        values = tuple(_normalize_value(v) for v in row.values())
        rows.append(values)
    rows.sort()  # 忽略行序
    return rows


def compare_results(result_a: list[dict], result_b: list[dict]) -> bool:
    """比较两个结果是否一致（Execution Accuracy）。"""
    return normalize_results(result_a) == normalize_results(result_b)


# ---------------------------------------------------------------------------
# 子评测：SQL 生成（有 golden_sql）
# ---------------------------------------------------------------------------

def eval_sql_generation(item: dict, config: dict, verbose: bool = True) -> dict:
    """SQL 生成评测：生成 SQL → 执行 → 与 golden 结果比对。"""
    question = item["question"]
    golden_sql = item["golden_sql"]
    category = item.get("category", "sql_generation")

    if verbose:
        print(f"\n[{item.get('id')}] {question} ({category})")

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
        if verbose:
            status = "✅" if is_correct else "❌"
            print(f"  {status} 生成: {(generated_sql or '').replace(chr(10), ' ')[:90]}")
            if not is_correct:
                print(f"     golden: {golden_sql.replace(chr(10), ' ')[:90]}")
                print(f"     生成结果: {str(result_generated[:2])[:80]}")
                print(f"     golden结果: {str(result_golden[:2])[:80]}")

        return {
            "id": item.get("id"),
            "question": question,
            "category": category,
            "correct": is_correct,
            "generated_sql": generated_sql,
        }
    except Exception as e:  # noqa: BLE001
        if verbose:
            print(f"  ❌ 错误: {e}")
        return {
            "id": item.get("id"),
            "question": question,
            "category": category,
            "correct": False,
            "error": str(e),
        }


# ---------------------------------------------------------------------------
# 子评测：图表推荐（有 expected_chart）
# ---------------------------------------------------------------------------

def eval_chart_recommendation(item: dict, verbose: bool = True) -> dict:
    """图表推荐评测：测试意图映射（question → expected_chart）。

    注：完整评测需执行查询获取数据后调 recommend_chart（形态+意图双信号），
    此处仅测意图映射层（_map_intent_to_chart），形态驱动层需全链路模式。
    """
    from src.chart_recommendation import _map_intent_to_chart

    question = item["question"]
    expected = item.get("expected_chart")
    category = "chart_recommendation"

    if verbose:
        print(f"\n[{item.get('id')}] {question} ({category}, expected={expected})")

    try:
        actual = _map_intent_to_chart(question)
        is_correct = actual == expected
        if verbose:
            status = "✅" if is_correct else "❌"
            print(f"  {status} 意图映射: {actual}")
        return {
            "id": item.get("id"),
            "question": question,
            "category": category,
            "correct": is_correct,
            "expected_chart": expected,
            "actual_chart": actual,
        }
    except Exception as e:  # noqa: BLE001
        if verbose:
            print(f"  ❌ 错误: {e}")
        return {
            "id": item.get("id"),
            "question": question,
            "category": category,
            "correct": False,
            "error": str(e),
        }


# ---------------------------------------------------------------------------
# 子评测：追问理解（有 expected_followup + expected_intent）
# ---------------------------------------------------------------------------

def eval_followup_understanding(item: dict, verbose: bool = True) -> dict:
    """追问理解评测：detect_followup + classify_followup_intent。"""
    from src.intent_understanding import detect_followup, classify_followup_intent

    question = item["question"]
    expected_followup = item.get("expected_followup")
    expected_intent = item.get("expected_intent")
    category = "followup_understanding"

    if verbose:
        print(f"\n[{item.get('id')}] {question} ({category})")

    try:
        actual_followup = detect_followup(question)
        actual_intent = classify_followup_intent(question)

        followup_correct = actual_followup == expected_followup
        intent_correct = (expected_intent is None) or (actual_intent == expected_intent)
        is_correct = followup_correct and intent_correct

        if verbose:
            status = "✅" if is_correct else "❌"
            print(f"  {status} followup={actual_followup}(exp={expected_followup}) intent={actual_intent}(exp={expected_intent})")

        return {
            "id": item.get("id"),
            "question": question,
            "category": category,
            "correct": is_correct,
            "followup_correct": followup_correct,
            "intent_correct": intent_correct,
        }
    except Exception as e:  # noqa: BLE001
        if verbose:
            print(f"  ❌ 错误: {e}")
        return {
            "id": item.get("id"),
            "question": question,
            "category": category,
            "correct": False,
            "error": str(e),
        }


# ---------------------------------------------------------------------------
# 子评测：澄清触发（有 expected_clarify）
# ---------------------------------------------------------------------------

def eval_clarification_trigger(item: dict, verbose: bool = True) -> dict:
    """澄清触发评测：detect_clarification_trigger。

    注：Step 1.4 将变更触发规则（R8=A：比较/趋势意图+缺时间才澄清），
    届时需同步更新本评测集的 expected_clarify 标注。
    """
    from src.clarification import detect_clarification_trigger

    question = item["question"]
    expected = item.get("expected_clarify")
    category = "clarification_trigger"

    if verbose:
        print(f"\n[{item.get('id')}] {question} ({category}, expected_clarify={expected})")

    try:
        result = detect_clarification_trigger(question)
        actual = result.get("triggered", False)
        is_correct = actual == expected

        if verbose:
            status = "✅" if is_correct else "❌"
            print(f"  {status} triggered={actual}(exp={expected}) reason={result.get('reason', '')[:50]}")

        return {
            "id": item.get("id"),
            "question": question,
            "category": category,
            "correct": is_correct,
            "expected_clarify": expected,
            "actual_triggered": actual,
        }
    except Exception as e:  # noqa: BLE001
        if verbose:
            print(f"  ❌ 错误: {e}")
        return {
            "id": item.get("id"),
            "question": question,
            "category": category,
            "correct": False,
            "error": str(e),
        }


# ---------------------------------------------------------------------------
# 分层加权评分（SQL 生成 50% + 意图理解 20% + 澄清触发 15% + 治理 15%）
# ---------------------------------------------------------------------------

# track 划分（互斥，覆盖全部评测通道）
TRACK_WEIGHTS = {
    "sql_generation": 0.50,   # 普通 SQL 类题目（golden_sql 评测）
    "intent": 0.20,           # 意图理解：图表推荐 + 追问理解
    "clarification": 0.15,    # 澄清触发：clarification_trigger + negative + cross_db
    "governance": 0.15,       # 治理：口径/模糊时间/NULL 边界类 SQL 题目
}

_INTENT_CATEGORIES = {"chart_recommendation", "followup_understanding"}
_CLARIFICATION_CATEGORIES = {"clarification_trigger", "negative", "cross_db"}
_GOVERNANCE_CATEGORIES = {"complex_caliber", "ambiguous_time", "null_boundary"}


def _track_of(category: str) -> str:
    """按 category 映射到评测 track。"""
    if category in _INTENT_CATEGORIES:
        return "intent"
    if category in _CLARIFICATION_CATEGORIES:
        return "clarification"
    if category in _GOVERNANCE_CATEGORIES:
        return "governance"
    return "sql_generation"


def compute_weighted_accuracy(details: list[dict]) -> dict:
    """分层加权准确率：按 track 分组统计，加权平均。

    返回 {"weighted_accuracy": float, "tracks": {track: {total, correct, accuracy, weight}}}
    """
    tracks: dict[str, dict] = {}
    for item in details:
        track = _track_of(item.get("category", ""))
        stat = tracks.setdefault(track, {"total": 0, "correct": 0})
        stat["total"] += 1
        stat["correct"] += int(bool(item.get("correct")))
    weighted = 0.0
    for track, weight in TRACK_WEIGHTS.items():
        stat = tracks.get(track, {"total": 0, "correct": 0})
        acc = round(stat["correct"] / stat["total"], 4) if stat["total"] else 0.0
        stat["accuracy"] = acc
        stat["weight"] = weight
        weighted += weight * acc
    return {"weighted_accuracy": round(weighted, 4), "tracks": tracks}


# ---------------------------------------------------------------------------
# 主流程：分流 + 汇总 + 门禁
# ---------------------------------------------------------------------------

def _classify_item(item: dict) -> str:
    """按字段特征分类评测用例。"""
    if "golden_sql" in item:
        return "sql_generation"
    if "expected_chart" in item:
        return "chart_recommendation"
    if "expected_followup" in item or "expected_intent" in item:
        return "followup_understanding"
    if "expected_clarify" in item:
        return "clarification_trigger"
    return "unknown"


def run_eval(config: dict, eval_set_path: str, verbose: bool = True,
             min_accuracy: float | None = None) -> dict:
    """跑评测集，返回准确率报告。

    分流逻辑：按字段特征将 90 条用例分到 4 个子评测。
    """
    with open(eval_set_path, encoding="utf-8") as f:
        eval_set = json.load(f)

    # 兼容 v1（list）与 v2（{version, questions, stats}）两种格式
    items = eval_set.get("questions", []) if isinstance(eval_set, dict) else eval_set

    # 分流
    buckets: dict[str, list[dict]] = {
        "sql_generation": [],
        "chart_recommendation": [],
        "followup_understanding": [],
        "clarification_trigger": [],
        "unknown": [],
    }
    for item in items:
        cat = _classify_item(item)
        buckets[cat].append(item)

    if verbose:
        print(f"评测集分流：SQL生成={len(buckets['sql_generation'])} "
              f"图表推荐={len(buckets['chart_recommendation'])} "
              f"追问理解={len(buckets['followup_understanding'])} "
              f"澄清触发={len(buckets['clarification_trigger'])} "
              f"未知={len(buckets['unknown'])}")

    details: list[dict] = []

    # 子评测 1：SQL 生成（需执行 SQL，最慢）
    for item in buckets["sql_generation"]:
        details.append(eval_sql_generation(item, config, verbose))

    # 子评测 2：图表推荐（意图映射，无需执行）
    for item in buckets["chart_recommendation"]:
        details.append(eval_chart_recommendation(item, verbose))

    # 子评测 3：追问理解（规则引擎，无需执行）
    for item in buckets["followup_understanding"]:
        details.append(eval_followup_understanding(item, verbose))

    # 子评测 4：澄清触发（规则引擎，无需执行）
    for item in buckets["clarification_trigger"]:
        details.append(eval_clarification_trigger(item, verbose))

    # 未知类别（理论上不应出现）
    for item in buckets["unknown"]:
        details.append({
            "id": item.get("id"),
            "question": item.get("question", ""),
            "category": "unknown",
            "correct": False,
            "error": "无法分类的评测用例（缺少 golden_sql/expected_* 字段）",
        })

    # 汇总报告
    model = load_semantic_model()
    report = build_report(details, {
        "semantic_model": semantic_version(model),
        "sql_policy": "readonly-v1",
        "eval_set": Path(eval_set_path).name,
        "eval_version": "v2",
    })

    # 分层加权评分（SQL 50% + 意图 20% + 澄清 15% + 治理 15%）
    weighted = compute_weighted_accuracy(details)
    report["weighted_accuracy"] = weighted["weighted_accuracy"]
    report["tracks"] = weighted["tracks"]

    # 类别门禁（参考阈值，非硬门禁）
    if min_accuracy is not None:
        gate_passed, gate_failures = check_release_gate(
            report, min_accuracy=min_accuracy, require_safety_pass=False,
        )
        report["release_gate"] = {
            "passed": gate_passed,
            "threshold": min_accuracy,
            "failures": gate_failures,
        }
        if verbose:
            gate_status = "✅ PASS" if gate_passed else "❌ FAIL"
            print(f"\n类别门禁（参考阈值 {min_accuracy:.0%}）: {gate_status}")
            for f in gate_failures:
                print(f"  - {f}")

    accuracy = report["accuracy"]
    if verbose:
        print(f"\n{'='*60}")
        print(f"总体准确率: {report['correct']}/{report['total']} = {accuracy:.1%}")
        print(f"分层加权准确率: {report['weighted_accuracy']:.1%}")
        print(f"{'='*60}")
        for track, stat in sorted(report.get("tracks", {}).items()):
            print(f"  [{track}] 权重 {stat['weight']:.0%}: {stat['correct']}/{stat['total']} = {stat['accuracy']:.1%}")
        for cat, stat in sorted(report.get("categories", {}).items()):
            print(f"  {cat}: {stat['correct']}/{stat['total']} = {stat['accuracy']:.1%}")

    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="sql-query 评测脚本 v2")
    parser.add_argument("--min-acc", type=float, default=None,
                        help="参考准确率阈值（报告门禁结果，不阻断退出码）")
    parser.add_argument("--quiet", action="store_true", help="静默模式")
    args = parser.parse_args()

    config = load_config()
    eval_set_path = str(Path(__file__).resolve().parent / "eval_set.json")
    report = run_eval(config, eval_set_path, verbose=not args.quiet,
                      min_accuracy=args.min_acc)

    # 保存报告
    report_path = str(Path(__file__).resolve().parent / "eval_report.json")
    save_report(report, report_path)
    print(f"\n报告已保存: {report_path}")