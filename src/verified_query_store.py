"""Verified query store 已验证查询存储（统一存储重构，方案 B）。

对称于 skill_learning.py：技能在 SQLite（RecordStore，kind="skill"），
VQR 在 SQLite（RecordStore，kind="verified_query"），两条管线完全对称。

职责：
- VQR 库管理（verified_query_store：审核过的问题-SQL 对）
- 从反馈学习（feedback=like → 沉淀 VQR 候选；feedback=dislike → 不生成 VQR 候选）
- VQR 检索（retrieve_verified_query：相似问题→复用已验证 SQL）
- VQR 审核流（candidate → approved / archived）

L5 关键：VQR 不是静态的，而是"积累可复用经验、跨任务复用、自我完善"。
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent
_VQR_YAML = _ROOT / "knowledge" / "verified_queries.yaml"  # legacy；新数据入 SQLite，首次访问自动迁移
_VQR_KIND = "verified_query"
_VQR_LOCK = __import__("threading").Lock()  # use_count RMW 保护（同 skill_learning 模式）


def _store():
    """共享 RecordStore；首次调用自动迁移旧 YAML（重命名为 .migrated）。"""
    from src.records import RecordStore

    store = RecordStore()
    store.migrate_legacy_yaml(_VQR_KIND, _VQR_YAML)
    return store


def save_vqr(
    question: str,
    sql: str,
    model_version: str,
    tags: list[str] | None = None,
    status: str = "candidate",
    reviewer: str = "",
    verification: str = "",
    confidence: float = 0.7,
) -> dict:
    """沉淀已验证查询（问题-SQL 对）。

    Args:
        question: 触发问题
        sql: 相关 SQL
        model_version: 语义模型版本
        tags: 标签（如 ["time_series", "aggregation"]）
        status: 状态（candidate/approved/retired）
        reviewer: 审核人
        verification: 验证说明
        confidence: 置信度（默认 0.7，反馈学习时可根据信号强度调整）

    Returns:
        保存的 VQR 条目
    """
    store = _store()
    # 注意：RecordStore.append 会覆盖 id 为 "{kind}-{key:04d}" 格式
    # 但我们需要保留自定义 id 格式（vqr-0001），所以用 save_all 而非 append
    entries = store.load(_VQR_KIND)
    # 用现有 id 的最大序号 +1，而非 len+1：删除条目后 len 会复用旧 id 产生重复
    _nums = []
    for e in entries:
        try:
            _nums.append(int(str(e.get("id", "")).rsplit("-", 1)[-1]))
        except ValueError:
            continue
    next_key = max(_nums, default=0) + 1
    vqr = {
        "id": f"vqr-{next_key:04d}",
        "question": question,
        "sql": sql,
        "model_version": model_version,
        "status": status,
        "tags": tags or [],
        "reviewer": reviewer,
        "reviewed_at": datetime.now(timezone.utc).isoformat() if reviewer else "",
        "verification": verification,
        "confidence": confidence,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "use_count": 0,
    }
    entries.append(vqr)
    store.save_all(_VQR_KIND, entries)
    return vqr


def _normalize_question(q: str) -> str:
    """问题规范化：去空白/标点、小写，用于精确复用匹配。"""
    import re

    return re.sub(r"[^\w\u4e00-\u9fff]+", "", (q or "").lower())


def find_vqr(question: str, model_version: str | None = None) -> dict | None:
    """按规范化问题精确匹配已审核通过的 VQR（实效修复：VQR 只存不查→approved 永不消费）。

    命中即复用（ask 主链跳过 LLM 生成），并持锁递增 use_count。未命中返回 None。
    """
    target = _normalize_question(question)
    if not target:
        return None
    store = _store()
    with _VQR_LOCK:
        entries = store.load(_VQR_KIND)
        for entry in entries:
            if entry.get("status") != "approved":
                continue
            if model_version and entry.get("model_version") != model_version:
                continue
            if _normalize_question(entry.get("question", "")) == target:
                entry["use_count"] = (entry.get("use_count") or 0) + 1
                store.save_all(_VQR_KIND, entries)
                return entry
    return None


def list_vqrs(status: str | None = None, limit: int = 1000) -> list[dict]:
    """列出已验证查询。

    Args:
        status: 状态过滤（candidate/approved/retired；None = 全部）
        limit: 返回条数上限（默认 1000，防止数据量过大时一次性返回过多）
    """
    entries = _store().load(_VQR_KIND)
    if status:
        entries = [e for e in entries if e.get("status") == status]
    return entries[-limit:]


def approve_vqr(vqr_id: str, reviewer: str, verification: str) -> dict:
    """审核转正：candidate → approved，进入线上 VQR 复用池。

    修复学习闭环断点：反馈只能产生 candidate（设计如此，防污染），但此前
    无审批入口，candidate 永远不可复用。
    """
    store = _store()
    entries = store.load(_VQR_KIND)
    for entry in entries:
        if entry.get("id") == vqr_id or entry.get("legacy_id") == vqr_id:
            entry["status"] = "approved"
            entry["reviewer"] = reviewer
            entry["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            entry["verification"] = verification
            store.save_all(_VQR_KIND, entries)
            return entry
    raise ValueError(f"verified query not found: {vqr_id}")


def reject_vqr(vqr_id: str, reviewer: str) -> dict:
    """拒绝：candidate → archived，退出候选区且不可复用（用户否决信号）。"""
    store = _store()
    entries = store.load(_VQR_KIND)
    for entry in entries:
        if entry.get("id") == vqr_id or entry.get("legacy_id") == vqr_id:
            entry["status"] = "archived"
            entry["reviewer"] = reviewer
            entry["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            store.save_all(_VQR_KIND, entries)
            return entry
    raise ValueError(f"verified query not found: {vqr_id}")


def list_candidates(limit: int = 1000) -> list[dict]:
    """列出待审批候选（审批工作队列，按置信度降序）。

    第二梯队：置信度分层审核——高置信候选进「优先审核」队列，低置信候选进「暂缓」队列。
    """
    entries = [e for e in _store().load(_VQR_KIND) if e.get("status") == "candidate"]
    # 按置信度降序排序（高置信候选优先审核）
    entries.sort(key=lambda e: e.get("confidence", 0.7), reverse=True)
    return entries[-limit:]


def batch_approve_vqrs(vqr_ids: list[str], reviewer: str, verification: str) -> dict:
    """批量审核通过（candidate → approved）。

    第二梯队：批量操作缓解审核带宽瓶颈——单管理员审核带宽瓶颈的教训。
    批量操作不取消人工闸门（每条仍需显式点击，只是点击更高效）。
    """
    store = _store()
    entries = store.load(_VQR_KIND)
    approved_count = 0
    for entry in entries:
        if entry.get("id") in vqr_ids or entry.get("legacy_id") in vqr_ids:
            entry["status"] = "approved"
            entry["reviewer"] = reviewer
            entry["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            entry["verification"] = verification
            approved_count += 1
    store.save_all(_VQR_KIND, entries)
    return {"approved_count": approved_count, "total_requested": len(vqr_ids)}


def batch_reject_vqrs(vqr_ids: list[str], reviewer: str) -> dict:
    """批量拒绝（candidate → archived）。

    第二梯队：批量操作缓解审核带宽瓶颈。
    """
    store = _store()
    entries = store.load(_VQR_KIND)
    archived_count = 0
    for entry in entries:
        if entry.get("id") in vqr_ids or entry.get("legacy_id") in vqr_ids:
            entry["status"] = "archived"
            entry["reviewer"] = reviewer
            entry["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            archived_count += 1
    store.save_all(_VQR_KIND, entries)
    return {"archived_count": archived_count, "total_requested": len(vqr_ids)}


def vqr_stats() -> dict:
    """VQR 统计。"""
    entries = _store().load(_VQR_KIND)
    total = len(entries)
    approved_count = sum(1 for e in entries if e.get("status") == "approved")
    candidate_count = sum(1 for e in entries if e.get("status") == "candidate")
    archived_count = sum(1 for e in entries if e.get("status") == "archived")
    by_tag: dict[str, int] = {}
    for entry in entries:
        for tag in entry.get("tags", []):
            by_tag[tag] = by_tag.get(tag, 0) + 1
    return {
        "total": total,
        "approved_count": approved_count,
        "candidate_count": candidate_count,
        "archived_count": archived_count,
        "by_tag": by_tag,
    }


if __name__ == "__main__":
    # 独立测试
    print("=== 统一存储重构：VQR 存储测试 ===\n")
    # 列出已验证查询
    entries = list_vqrs()
    print(f"已验证查询总数: {len(entries)}")
    for e in entries[:5]:
        print(f"  - {e['id']}: {e['question']} (status: {e.get('status', 'unknown')})")
    # 统计
    stats = vqr_stats()
    print(f"\n✅ VQR 统计: 总 {stats['total']} 条, approved {stats['approved_count']}, "
          f"candidate {stats['candidate_count']}, archived {stats['archived_count']}")