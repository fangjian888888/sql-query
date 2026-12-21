"""行动触发（A5，对标 Looker BI Agents / Sigma）。

Sigma："Write the decision back or route it for approval, in the same place you saw it"
Looker BI Agents："trigger downstream business actions grounded in the semantic layer"
—— 从对话到行动：写回 / 审批 / 通知。

职责：
- 行动触发（notify: 通知 / approve: 审批 / writeback: 写回）
- 行动记录 + 状态跟踪（pending / done）
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_ACTION_FILE = _DATA_DIR / "actions.json"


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


def trigger_action(
    action_type: str,
    question: str,
    sql: str,
    results: list[dict],
    target: str = "",
    reason: str = "",
) -> dict:
    """触发行动（A5）。

    Args:
        action_type: 行动类型（notify: 通知 / approve: 审批 / writeback: 写回）
        question: 查询问题
        sql: SQL
        results: 查询结果
        target: 行动对象（通知对象 / 审批对象）
        reason: 行动原因
    """
    actions = _load_json(_ACTION_FILE)
    action = {
        "id": f"act-{len(actions) + 1:04d}",
        "action_type": action_type,
        "question": question,
        "sql": sql,
        "result_summary": f"{len(results)} 行",
        "target": target,
        "reason": reason,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "pending",  # pending / done
    }
    actions.append(action)
    _save_json(_ACTION_FILE, actions)
    return action


def list_actions(limit: int = 50) -> list[dict]:
    """列出行动。"""
    return _load_json(_ACTION_FILE)[-limit:]


def set_action_status(action_id: str, status: str) -> dict | None:
    """更新行动状态（pending → done）。"""
    actions = _load_json(_ACTION_FILE)
    for a in actions:
        if a["id"] == action_id:
            a["status"] = status
            a["updated_at"] = datetime.now(timezone.utc).isoformat()
            _save_json(_ACTION_FILE, actions)
            return a
    return None


if __name__ == "__main__":
    # 独立测试
    print("=== A5 行动触发测试 ===\n")

    # 触发行动
    action = trigger_action(
        action_type="notify",
        question="总销售额是多少",
        sql="SELECT SUM(pay_amount) FROM orders WHERE status=2",
        results=[{"total_sales": 1010518.17}],
        target="销售团队",
        reason="日销售额监控触发告警",
    )
    print(f"✅ 触发行动: {action['id']} type={action['action_type']} target={action['target']}")

    # 列出行动
    actions = list_actions()
    print(f"✅ 行动列表: {len(actions)} 条")
