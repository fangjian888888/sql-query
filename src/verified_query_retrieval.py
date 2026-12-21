"""Verified query retrieval 已验证查询检索（P0-2，对标 Snowflake VQR）。

Verified Query Repository（VQR）：
- verified_queries.yaml（审核过的问题-SQL 对）
- 相似问题直接复用已验证 SQL（不是重新生成）
- 低置信度问题回退到生成

对标：
- Snowflake Cortex Analyst Verified Query Repository (VQR)
  "providing a collection of questions and corresponding SQL queries...
   leverages relevant SQL queries from the repository when answering similar questions"

关键设计：
- 只复用 approved 条目（draft 不复用）
- 相似度匹配（token 重叠）
- 置信度阈值（默认 0.7）
- 高置信度复用，低置信度回退生成
"""
from __future__ import annotations

from src.semantic_model import load_verified_queries


def retrieve_verified_query(question: str, config: dict, threshold: float = 0.7) -> dict | None:
    """检索已验证查询（P0-2）。

    Args:
        question: 用户问题
        config: 配置
        threshold: 置信度阈值（默认 0.7）

    Returns:
        {"sql": ..., "confidence": ..., "source": "verified", "verified_id": ...} 或 None
    """
    entries = load_verified_queries()
    if not entries:
        return None

    # 只复用 approved 条目（draft 不复用）
    approved = [e for e in entries if e.get("status") == "approved"]
    if not approved:
        return None

    # 暂不允许粗糙 token 重叠触发在线复用；相似不等于语义等价。
    # 只有逐字精确匹配且明确限定目标数据源/模型版本，才可作为最小安全路径。
    question_normalized = " ".join(question.casefold().split())
    exact_matches = [e for e in approved if " ".join(e.get("question", "").casefold().split()) == question_normalized]
    if len(exact_matches) != 1:
        return None
    best_match = exact_matches[0]
    return {"sql": best_match["sql"], "confidence": 1.0, "source": "verified", "verified_id": best_match["id"]}

    # Legacy token similarity (kept unreachable until semantic-equivalence evaluation exists).
    question_tokens = set(question.lower().split())
    best_match = None
    best_score = 0.0

    for entry in approved:
        entry_text = " ".join([entry.get("question", ""), *entry.get("tags", [])]).lower()
        entry_tokens = set(entry_text.split())
        # Token 重叠（相似度）
        overlap = len(question_tokens & entry_tokens)
        score = overlap / max(len(question_tokens), 1)
        if score > best_score:
            best_score = score
            best_match = entry

    # 置信度阈值
    if best_score >= threshold and best_match:
        return {
            "sql": best_match["sql"],
            "confidence": round(best_score, 4),
            "source": "verified",
            "verified_id": best_match["id"],
        }
    return None


def list_verified_queries(status: str | None = None) -> list[dict]:
    """列出已验证查询（P0-2）。

    Args:
        status: 状态过滤（approved/draft/retired；None = 全部）

    Returns:
        已验证查询列表
    """
    entries = load_verified_queries()
    if status:
        entries = [e for e in entries if e.get("status") == status]
    return entries


def approve_verified_query(verified_id: str, reviewer: str, verification: str) -> bool:
    """审核已验证查询（draft → approved）（P0-2）。

    Args:
        verified_id: 已验证查询 ID
        reviewer: 审核人
        verification: 验证说明

    Returns:
        是否成功
    """
    import yaml
    from pathlib import Path

    vqr_path = Path(__file__).resolve().parent.parent / "knowledge" / "verified_queries.yaml"
    if not vqr_path.exists():
        return False

    with open(vqr_path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    entries = data.get("verified_queries", [])
    for entry in entries:
        if entry.get("id") == verified_id:
            from datetime import datetime, timezone
            entry["status"] = "approved"
            entry["reviewer"] = reviewer
            entry["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            entry["verification"] = verification
            with open(vqr_path, "w", encoding="utf-8") as f:
                yaml.dump(data, f, allow_unicode=True, sort_keys=False)
            return True
    return False


if __name__ == "__main__":
    # 独立测试
    print("=== P0-2 Verified query retrieval 已验证查询检索测试 ===\n")

    # 列出已验证查询
    entries = list_verified_queries()
    print(f"已验证查询总数: {len(entries)}")
    for e in entries:
        print(f"  - {e['id']}: {e['question']} (status: {e['status']})")

    # 检索已验证查询
    print("\n--- 检索测试 ---")
    result = retrieve_verified_query("总销售额是多少", {})
    if result:
        print(f"✅ 命中已验证查询: {result['verified_id']} (confidence: {result['confidence']})")
        print(f"   SQL: {result['sql']}")
    else:
        print("❌ 未命中（无 approved 条目或置信度不足）")
