"""C1：澄清状态机（自实现轻量状态机，不引入 LangGraph）。

设计原则（泛化性/鲁棒性）：
- **自实现而非框架**：dict 存状态 + asyncio 定时器，代码量 < 100 行，零新增依赖。
- **异步友好**：FastAPI 异步环境用 asyncio.sleep + 任务取消（非 threading.Timer）。
- **降级而非崩溃**：状态机异常时返回原问题（不阻断主流程）。
- **可配置超时**：config.yaml clarification.timeout_seconds（默认 300 秒）。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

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
        task = sm.start("conv-1", "您想查哪个门店？", ["华北店", "华东店"])
        # 用户回答
        sm.answer("conv-1", "华北店")
        # 或超时自动取消（task 内部 asyncio.sleep + 取消）
    """

    def __init__(self) -> None:
        # conversation_id → {"status": str, "question": str, "options": list, "answer": str | None, "started_at": float}
        self._states: dict[str, dict[str, Any]] = {}
        # conversation_id → asyncio.Task（超时取消任务）
        self._timeout_tasks: dict[str, asyncio.Task] = {}

    def get_state(self, conversation_id: str) -> dict[str, Any] | None:
        """获取澄清状态（None = 无澄清流程）。"""
        return self._states.get(conversation_id)

    def is_pending(self, conversation_id: str) -> bool:
        """是否处于待回答状态。"""
        state = self._states.get(conversation_id)
        return bool(state and state.get("status") == STATUS_PENDING)

    async def start(self, conversation_id: str, question: str, options: list[str] | None = None,
                    on_timeout: Callable[[str], None] | None = None) -> dict[str, Any]:
        """启动澄清流程（pending + 超时定时器）。

        Args:
            conversation_id: 会话 ID。
            question: 澄清问题（如"您想查哪个门店？"）。
            options: 澄清选项（如["华北店", "华东店"]），None = 自由输入。
            on_timeout: 超时回调（可选，用于日志/通知）。

        Returns:
            澄清状态 dict。
        """
        # 取消已有超时任务（重复启动澄清时）
        self._cancel_timeout_task(conversation_id)

        state = {
            "status": STATUS_PENDING,
            "question": question,
            "options": options or [],
            "answer": None,
            "started_at": time.time(),
        }
        self._states[conversation_id] = state

        # 启动超时任务（asyncio.sleep + 取消）
        timeout_seconds = _get_timeout_seconds()
        task = asyncio.create_task(self._timeout_after(conversation_id, timeout_seconds, on_timeout))
        self._timeout_tasks[conversation_id] = task

        return state

    async def _timeout_after(self, conversation_id: str, seconds: int,
                             on_timeout: Callable[[str], None] | None) -> None:
        """超时后自动取消（cancelled）。"""
        try:
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            return  # 任务被取消（用户已回答或新澄清启动）
        state = self._states.get(conversation_id)
        if state and state.get("status") == STATUS_PENDING:
            state["status"] = STATUS_CANCELLED
            if on_timeout:
                try:
                    on_timeout(conversation_id)
                except Exception:  # noqa: BLE001
                    pass

    def answer(self, conversation_id: str, answer: str) -> dict[str, Any] | None:
        """用户回答（answered + 取消超时任务）。

        Returns:
            更新后的状态 dict，None = 无澄清流程或已取消。
        """
        state = self._states.get(conversation_id)
        if not state:
            return None
        self._cancel_timeout_task(conversation_id)
        if state.get("status") == STATUS_PENDING:
            state["status"] = STATUS_ANSWERED
            state["answer"] = answer
        return state

    def cancel(self, conversation_id: str) -> dict[str, Any] | None:
        """取消澄清（cancelled + 取消超时任务）。"""
        state = self._states.get(conversation_id)
        if not state:
            return None
        self._cancel_timeout_task(conversation_id)
        state["status"] = STATUS_CANCELLED
        return state

    def _cancel_timeout_task(self, conversation_id: str) -> None:
        """取消超时任务（如果存在）。"""
        task = self._timeout_tasks.pop(conversation_id, None)
        if task and not task.done():
            task.cancel()

    def cleanup(self, conversation_id: str) -> None:
        """清理会话状态（answered/cancelled 后调用，防内存泄漏）。"""
        self._cancel_timeout_task(conversation_id)
        self._states.pop(conversation_id, None)

    def active_count(self) -> int:
        """当前活跃（pending）澄清数（监控用）。"""
        return sum(1 for s in self._states.values() if s.get("status") == STATUS_PENDING)


# 全局单例（FastAPI 应用级）
_clarification_sm: ClarificationStateMachine | None = None


def get_clarification_state_machine() -> ClarificationStateMachine:
    """获取全局澄清状态机单例。"""
    global _clarification_sm
    if _clarification_sm is None:
        _clarification_sm = ClarificationStateMachine()
    return _clarification_sm
