"""Held-out generalization evaluation for the governed routing path.

Mechanism-level check (no LLM dependency): every question is evaluated for
whether the governed path engages or bypasses, against expectations derived
from mechanisms (temporal parsing, blockers, approvals, feature boundaries).
Governed SQL is additionally executed against the real database read-only to
prove executability. Results are deterministic via the injected `today`.

The temporary approval store simulates an approved world for evaluation only;
the production approval DB stays untouched (empty until human review).
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.approval_store import ApprovalStore, recipe_signature  # noqa: E402
from src.config import load_config  # noqa: E402
from src.db import get_connection  # noqa: E402
from src.governed_answer import try_governed_sql  # noqa: E402

PRACTICE_APPROVED = [
    "sales_amount", "order_count", "avg_order_amount",
    "review_count", "avg_rating", "stock_quantity", "payment_count",
]
SUPPLIER_APPROVED = ["purchase_amount", "payment_record_amount"]


def build_eval_store(root: Path) -> ApprovalStore:
    store = ApprovalStore(root / "heldout_eval.sqlite3")
    for metric in PRACTICE_APPROVED:
        store.record_metric_decision("practice", metric, "heldout-v1", "评测环境", "approved")
    for metric in SUPPLIER_APPROVED:
        store.record_metric_decision("supplier", metric, "heldout-v1", "评测环境", "approved")
    # Join choice for the exact multi-fact signature used by supplier questions.
    sig = recipe_signature({
        "datasource": "supplier",
        "shared_dimensions": ["supplier"],
        "facts": [{"fact_table": "purchase_orders"}, {"fact_table": "supplier_payments"}],
    })
    store.record_join_choice("supplier", sig, "left", "评测环境")
    # Same-table dual-metric questions (销售额和订单数量): two orders CTEs over
    # the same key domain still count as a join choice by design.
    sig_practice = recipe_signature({
        "datasource": "practice",
        "shared_dimensions": ["store"],
        "facts": [{"fact_table": "orders"}, {"fact_table": "orders"}],
    })
    store.record_join_choice("practice", sig_practice, "left", "评测环境")
    return store


def run(config_path: str | None = None) -> int:
    spec = json.loads((Path(__file__).resolve().parent / "heldout_questions.json").read_text())
    today = date.fromisoformat(spec["today"])
    cfg = load_config(config_path)
    failures: list[dict] = []
    stats = {"governed": 0, "bypass": 0, "known_limitation": 0}

    with tempfile.TemporaryDirectory() as td:
        store = build_eval_store(Path(td))
        for case in spec["cases"]:
            result = try_governed_sql(case["question"], case["datasource"], cfg, store=store, today=today)
            engaged = result is not None
            expect = case["expect"]
            if expect == "known_limitation":
                stats["known_limitation"] += 1
                print(f"[LIMIT] {case['id']} {case['question']!r} -> {'governed' if engaged else 'bypass'} | {case['mechanism']}")
                continue
            ok = engaged if expect == "governed" else not engaged
            stats["governed" if engaged else "bypass"] += 1
            if not ok:
                failures.append(case)
                print(f"[FAIL] {case['id']} {case['question']!r} expected={expect} got={'governed' if engaged else 'bypass'} | {case['mechanism']}")
            else:
                print(f"[PASS] {case['id']} {case['question']!r} -> {'governed' if engaged else 'bypass'}")

        # Governed SQL must at least be executable against the real DB.
        exec_errors: list[str] = []
        for case in spec["cases"]:
            if case["expect"] != "governed":
                continue
            result = try_governed_sql(case["question"], case["datasource"], cfg, store=store, today=today)
            if not result:
                continue
            ds_cfg = cfg["database"]["datasources"][case["datasource"]]
            try:
                with get_connection({"database": ds_cfg}) as conn:
                    cur = conn.cursor()
                    cur.execute(result["sql"])
                    rows = cur.fetchall()
                    cur.close()
                print(f"[EXEC-OK] {case['id']} rows={len(rows)}")
            except Exception as exc:  # noqa: BLE001
                exec_errors.append(f"{case['id']}: {exc}")
                print(f"[EXEC-FAIL] {case['id']} {exc}")

    total = sum(stats.values())
    print(f"\n== 汇总 == 判定用例 {total - stats['known_limitation']}, "
          f"通过 {total - stats['known_limitation'] - len(failures)}, "
          f"失败 {len(failures)}, 已知局限记录 {stats['known_limitation']}, "
          f"执行错误 {len(exec_errors)}")
    if failures or exec_errors:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
