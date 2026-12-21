"""Verifiable reasoning 可验证推理（sql-query 3.0 P3，对标 VeriGraph）。

VeriGraph（arxiv 2606.16603）："Verifiable Data-Analytic Agents"
—— "deterministic computations over raw data and semantic deductions over natural-language claims"
—— 推理链溯源（问题→意图→检索→SQL→执行→结果），每步可验证（不是黑盒）。

L5 关键：推理是可验证的（verifiable），每步可追溯、可审计、可复现。

职责：
- 推理链记录（record_trace：记录完整推理链）
- 推理链查询（get_trace：按问题查询推理链）
- 推理链验证（verify_trace：验证推理链的正确性）
- 推理链审计（audit_trace：审计推理链，生成可验证报告）
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_TRACE_FILE = _DATA_DIR / "reasoning_trace.json"


def _load_json(path: Path) -> list:
    """加载 JSON 文件（不存在返回空列表）。"""
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return []


def _save_json(path: Path, data: list):
    """保存 JSON 文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def record_trace(question: str, trace_steps: list[dict], metadata: dict | None = None) -> dict:
    """记录推理链（P3 Verifiable reasoning）。

    Args:
        question: 用户问题
        trace_steps: 推理链步骤，每步 {"step": "...", "result": ..., "evidence": ...}
            典型步骤：intent（意图）→ retrieval（检索）→ table_selection（表选择）→
                      sql_generation（SQL 生成）→ execution（执行）→ result（结果）

    Returns:
        {"trace_id": ..., "question": ..., "steps": [...], "recorded_at": ...}
    """
    from src.audit_store import AuditStore
    store = AuditStore()
    traces = store.list("trace", limit=10000)
    trace = {
        "trace_id": f"trace-{store.count('trace') + 1:08d}",
        "question": question,
        "steps": trace_steps,
        "metadata": metadata or {},
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    store.append("trace", trace)
    return trace


def get_trace(question: str) -> list[dict]:
    """查询推理链（按问题）。"""
    from src.audit_store import AuditStore
    return [t for t in AuditStore().list("trace", limit=10000) if t.get("question") == question]


def get_latest_trace(question: str) -> dict | None:
    """查询最新推理链（按问题）。"""
    traces = get_trace(question)
    return traces[-1] if traces else None


def verify_trace(trace: dict) -> dict:
    """验证推理链（验证推理链的正确性）。

    验证逻辑：
    - 每步是否有 evidence（证据）
    - SQL 步骤是否有执行结果
    - 推理链是否完整（intent → retrieval → sql → execution → result）

    Returns:
        {"verified": bool, "checks": [...], "score": float}
    """
    checks = []
    steps = trace.get("steps", [])

    # 检查 1：每步是否有 evidence
    for step in steps:
        has_evidence = bool(step.get("evidence"))
        checks.append({
            "check": f"step '{step.get('step', '?')}' has evidence",
            "passed": has_evidence,
        })

    # 检查 2：SQL 步骤是否有执行结果
    sql_steps = [s for s in steps if s.get("step") == "sql_generation"]
    execution_steps = [s for s in steps if s.get("step") == "execution"]
    checks.append({
        "check": "sql_generation has corresponding execution",
        "passed": len(sql_steps) > 0 and len(execution_steps) > 0,
    })

    # 检查 3：推理链完整性（至少包含 intent + sql + execution）
    step_names = {s.get("step") for s in steps}
    required_steps = {"intent", "sql_generation", "execution"}
    checks.append({
        "check": f"trace has required steps {required_steps}",
        "passed": required_steps.issubset(step_names),
    })

    # 计算得分
    passed_count = sum(1 for c in checks if c["passed"])
    score = passed_count / len(checks) if checks else 0

    return {
        "verified": score >= 0.8,  # 80% 以上认为可验证
        "checks": checks,
        "score": round(score, 4),
    }


def audit_trace(trace: dict) -> dict:
    """审计推理链（生成可验证报告）。

    Returns:
        {"trace_id": ..., "question": ..., "verification": ..., "audit_report": ...}
    """
    verification = verify_trace(trace)

    audit_report = {
        "trace_id": trace.get("trace_id"),
        "question": trace.get("question"),
        "step_count": len(trace.get("steps", [])),
        "steps": [s.get("step") for s in trace.get("steps", [])],
        "verification": verification,
        "audited_at": datetime.now(timezone.utc).isoformat(),
    }
    return audit_report


def list_traces(limit: int = 50) -> list[dict]:
    """列出推理链。"""
    from src.audit_store import AuditStore
    return AuditStore().list("trace", limit=limit)


if __name__ == "__main__":
    # 独立测试
    print("=== P3 Verifiable reasoning 可验证推理测试 ===\n")

    # 记录推理链（模拟一次完整查询）
    trace_steps = [
        {"step": "intent", "result": {"intent_type": "query", "answerable": True}, "evidence": {"question": "总销售额是多少"}},
        {"step": "retrieval", "result": {"calibers": ["销售额口径"], "samples": 3}, "evidence": {"keywords": ["销售额"]}},
        {"step": "table_selection", "result": {"tables": ["orders"]}, "evidence": {"vector_similarity": 0.85}},
        {"step": "sql_generation", "result": {"sql": "SELECT SUM(pay_amount) FROM orders WHERE status=2"}, "evidence": {"model": "主模型"}},
        {"step": "execution", "result": {"results": [{"total_sales": 1010518.17}], "row_count": 1}, "evidence": {"db": "smart_query"}},
    ]
    trace = record_trace("总销售额是多少", trace_steps)
    print(f"✅ 记录推理链: {trace['trace_id']} ({len(trace_steps)} 步)")

    # 验证推理链
    verification = verify_trace(trace)
    print(f"✅ 验证推理链: verified={verification['verified']}, score={verification['score']:.1%}")
    for check in verification["checks"]:
        status = "✅" if check["passed"] else "❌"
        print(f"   {status} {check['check']}")

    # 审计推理链
    audit = audit_trace(trace)
    print(f"✅ 审计推理链: {audit['trace_id']}, 步骤: {audit['steps']}")
