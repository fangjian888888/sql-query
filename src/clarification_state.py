"""C1：澄清状态机（自实现轻量状态机，不引入 LangGraph）。

设计原则（泛化性/鲁棒性）：
- **自实现而非框架**：dict 存状态，代码量 < 100 行，零新增依赖。
- **惰性超时**（审计修复 Step 1.4）：旧版用 asyncio.create_task 定时器，
  但 /ask 是同步端点，asyncio.run 会立即杀死任务→超时永不生效。
  新版改为惰性判断：读取状态时检查 started_at + timeout，无需后台任务。
- **降级而非崩溃**：状态机异常时返回原问题（不阻断主流程）。
- **可配置超时**：config.yaml clarification.timeout_seconds（默认 300 秒）。
"""
from __future__ import annotations

import time
from typing import Any

# 澄清状态
STATUS_PENDING = "pending"      # 等待用户回答
STATUS_ANSWERED = "answered"    # 用户已回答
STATUS_CANCELLED = "cancelled"  # 已取消（超时或用户放弃）

# 默认超时（秒）
DEFAULT_TIMEOUT_SECONDS = 300


def _get_timeout_seconds() -> int:
    """从 config.yaml 读取澄清超时（clarification.timeout_seconds，默认 300）。"""
    try:
        from src.config import load_config
        cfg = load_config()
        return int(cfg.get("clarification", {}).get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
    except Exception:  # noqa: BLE001
        return DEFAULT_TIMEOUT_SECONDS


class ClarificationStateMachine:
    """澄清状态机：管理单个会话的澄清流程（pending/answered/cancelled）。

    用法：
        sm = ClarificationStateMachine()
        sm.start("conv-1", "您想查哪个门店？", ["华北店", "华东店"])
        # 用户回答
        sm.answer("conv-1", "华北店")
        # 超时：惰性判断（is_pending/get_state 时自动检查）
    """

    def __init__(self) -> None:
        # conversation_id → {"status": str, "question": str, "options": list, "answer": str | None, "started_at": float}
        self._states: dict[str, dict[str, Any]] = {}

    def _check_timeout(self, conversation_id: str) -> None:
        """惰性超时检查：如果 pending 且已超时，自动标记为 cancelled。"""
        state = self._states.get(conversation_id)
        if not state or state.get("status") != STATUS_PENDING:
            return
        started_at = state.get("started_at", 0)
        timeout = _get_timeout_seconds()
        if time.time() - started_at > timeout:
            state["status"] = STATUS_CANCELLED

    def get_state(self, conversation_id: str) -> dict[str, Any] | None:
        """获取澄清状态（None = 无澄清流程）。含惰性超时检查。"""
        self._check_timeout(conversation_id)
        return self._states.get(conversation_id)

    def is_pending(self, conversation_id: str) -> bool:
        """是否处于待回答状态（含惰性超时检查）。"""
        self._check_timeout(conversation_id)
        state = self._states.get(conversation_id)
        return bool(state and state.get("status") == STATUS_PENDING)

    def start(self, conversation_id: str, question: str, options: list[str] | None = None) -> dict[str, Any]:
        """启动澄清流程（pending）。同步方法，无 asyncio 依赖。

        Args:
            conversation_id: 会话 ID。
            question: 澄清问题（如"您想查哪个门店？"）。
            options: 澄清选项（如["华北店", "华东店"]），None = 自由输入。

        Returns:
            澄清状态 dict。
        """
        state = {
            "status": STATUS_PENDING,
            "question": question,
            "options": options or [],
            "answer": None,
            "started_at": time.time(),
        }
        self._states[conversation_id] = state
        return state

    def answer(self, conversation_id: str, answer: str) -> dict[str, Any] | None:
        """用户回答（answered）。

        Returns:
            更新后的状态 dict，None = 无澄清流程或已取消。
        """
        self._check_timeout(conversation_id)
        state = self._states.get(conversation_id)
        if not state:
            return None
        if state.get("status") == STATUS_PENDING:
            state["status"] = STATUS_ANSWERED
            state["answer"] = answer
        return state

    def cancel(self, conversation_id: str) -> dict[str, Any] | None:
        """取消澄清（cancelled）。"""
        state = self._states.get(conversation_id)
        if not state:
            return None
        state["status"] = STATUS_CANCELLED
        return state

    def cleanup(self, conversation_id: str) -> None:
        """清理会话状态（answered/cancelled 后调用，防内存泄漏）。"""
        self._states.pop(conversation_id, None)

    def active_count(self) -> int:
        """当前活跃（pending）澄清数（监控用）。"""
        self._check_timeout_all()
        return sum(1 for s in self._states.values() if s.get("status") == STATUS_PENDING)

    def _check_timeout_all(self) -> None:
        """检查所有会话的超时状态（监控用）。"""
        for cid in list(self._states.keys()):
            self._check_timeout(cid)


# 全局单例（FastAPI 应用级）
_clarification_sm: ClarificationStateMachine | None = None


def get_clarification_state_machine() -> ClarificationStateMachine:
    """获取全局澄清状态机单例。"""
    global _clarification_sm
    if _clarification_sm is None:
        _clarification_sm = ClarificationStateMachine()
    return _clarification_sm
