"""admin 管理面端点（改进 #5：从 web_main.py 拆出，约 45 个端点）。

鉴权由 MetricsMiddleware（/admin/* 仅 admin 角色）+ Depends(_admin_claims) 双保险。
共享依赖见 web_deps.py。
"""
from __future__ import annotations

import re
import re
from contextlib import closing
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from src.auth_routes import admin_claims as _admin_claims
from src.config import load_config
from src.web_deps import (
    valid_datasource_name,

    _audit_store,
    _canvas_conn,
    _configured_sources,
    _datasource_config,
    _datasource_registry,
    _request_id,
    _require_registry,
    _save_conversation_message,
    logger,
)

router = APIRouter()

@router.get("/admin/conversations")
def admin_list_conversations(claims: dict = Depends(_admin_claims)):
    """C2：列出所有会话（conversation_id + 消息数 + 最后时间）。"""
    with closing(_canvas_conn()) as conn:
        rows = conn.execute(
            "SELECT conversation_id, COUNT(*) as msg_count, MAX(timestamp) as last_time "
            "FROM conversations GROUP BY conversation_id ORDER BY last_time DESC"
        ).fetchall()
    return {"status": "ok", "conversations": [dict(row) for row in rows]}


@router.get("/admin/conversations/{conversation_id}/messages")
def admin_get_conversation_messages(conversation_id: str, claims: dict = Depends(_admin_claims)):
    """C2：获取指定会话的消息列表。"""
    with closing(_canvas_conn()) as conn:
        rows = conn.execute(
            "SELECT role, content, timestamp FROM conversations "
            "WHERE conversation_id = ? ORDER BY timestamp",
            (conversation_id,),
        ).fetchall()
    return {"status": "ok", "conversation_id": conversation_id, "messages": [dict(row) for row in rows]}


@router.get("/admin/canvas-dashboards")
def admin_list_canvas_dashboards(claims: dict = Depends(_admin_claims)):
    """列出所有仪表盘（名称+卡片数+更新时间）。"""
    import json
    with closing(_canvas_conn()) as conn:
        rows = conn.execute("SELECT name, config, updated_at FROM dashboards ORDER BY updated_at DESC").fetchall()
    dashboards = []
    for row in rows:
        try:
            config = json.loads(row["config"])
            card_count = len(config.get("cards", []))
        except (json.JSONDecodeError, AttributeError):
            card_count = 0
        dashboards.append({"name": row["name"], "card_count": card_count, "updated_at": row["updated_at"]})
    return {"status": "ok", "dashboards": dashboards}


@router.get("/admin/canvas-dashboards/{name}")
def admin_get_canvas_dashboard(name: str, claims: dict = Depends(_admin_claims)):
    """获取指定仪表盘配置。"""
    import json
    with closing(_canvas_conn()) as conn:
        row = conn.execute("SELECT config, updated_at FROM dashboards WHERE name = ?", (name,)).fetchone()
    if not row:
        raise HTTPException(404, f"仪表盘 {name} 不存在")
    return {"status": "ok", "name": name, "config": json.loads(row["config"]), "updated_at": row["updated_at"]}


@router.put("/admin/canvas-dashboards/{name}")
def admin_save_canvas_dashboard(name: str, payload: dict, claims: dict = Depends(_admin_claims)):
    """保存/更新仪表盘配置（最后写入 wins，updated_at 时间戳）。"""
    import json
    config = payload.get("config")
    if not isinstance(config, dict):
        raise HTTPException(400, "缺少 config 对象")
    now = datetime.now(timezone.utc).isoformat()
    with closing(_canvas_conn()) as conn:
        conn.execute(
            "INSERT INTO dashboards (name, config, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET config = excluded.config, updated_at = excluded.updated_at",
            (name, json.dumps(config, ensure_ascii=False), now),
        )
        conn.commit()
    return {"status": "ok", "name": name, "updated_at": now}


@router.delete("/admin/canvas-dashboards/{name}")
def admin_delete_canvas_dashboard(name: str, claims: dict = Depends(_admin_claims)):
    """删除仪表盘。"""
    with closing(_canvas_conn()) as conn:
        cur = conn.execute("DELETE FROM dashboards WHERE name = ?", (name,))
        conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(404, f"仪表盘 {name} 不存在")
    return {"status": "ok", "name": name}


# 挂载静态文件（参考 graphiti web_main.py）

@router.get("/admin/datasources")
def admin_list_datasources(claims: dict = Depends(_admin_claims)):
    configured = _configured_sources()
    fields = ("db_type", "host", "port", "user", "database")
    items = []
    for name, ds in configured.items():
        is_default = name == "default"
        items.append(dict(name=name, enabled=True, is_default=is_default, managed_by="config",
                          config={k: ds.get(k) for k in fields}))
    # A named alias of the default connection should appear only once.
    for item in items[1:]:
        if item["config"] == items[0]["config"]:
            item["is_default"] = True
            items.pop(0)
            break
    items.extend({**item, "managed_by": "registry"} for item in _datasource_registry.list()
                 if item["name"] not in configured)
    return {"datasources": items}


@router.post("/admin/datasources")
def admin_save_datasource(payload: dict, claims: dict = Depends(_admin_claims)):
    name = str(payload.get("name", ""))
    if not re.fullmatch(r"[一-鿿A-Za-z0-9_-]{1,64}", name) or name == "default" or name in load_config()["database"].get("datasources", {}):
        raise HTTPException(400, "数据源名称无效或已由系统配置使用")
    raw = payload.get("config")
    if not isinstance(raw, dict):
        raise HTTPException(400, "缺少连接参数")
    settings = {k: raw.get(k) for k in ("db_type", "host", "port", "user", "database")}
    if settings["db_type"] not in ("mysql", "postgres", "oracle", "kingbase", "dameng") or type(settings["port"]) is not int or not 1 <= settings["port"] <= 65535:
        raise HTTPException(400, "数据库类型或端口不正确")
    if not all(isinstance(settings[k], str) and settings[k].strip() for k in ("host", "user", "database")):
        raise HTTPException(400, "主机、用户名和数据库名不能为空")
    password, env = raw.get("password"), raw.get("password_env")
    if bool(password) == bool(env):
        raise HTTPException(400, "密码和密码环境变量必须二选一")
    if env:
        import os
        if not re.fullmatch(r"SQL_QUERY_DB_[A-Z0-9_]+", str(env)) or not os.getenv(str(env)):
            raise HTTPException(400, "请配置 SQL_QUERY_DB_ 开头的密码环境变量")
        settings["password_env"] = env
        password = os.environ[env]
    else:
        settings["password"] = password
    from src.db import get_connection
    try:
        get_connection({"database": {**settings, "password": password}}).close()
    except Exception as exc:
        raise HTTPException(400, "连接失败，未保存。请核对地址、驱动和只读账号。") from exc
    try:
        _datasource_registry.put(name, settings, enabled=False)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return _source_event(name, "save", claims)


def _source_event(name, action, claims):
    _audit_store.append("audit", dict(timestamp=datetime.now(timezone.utc).isoformat(), user=claims["sub"],
                                     datasource=name, action=action, request_id=_request_id.get()))
    return {"status": "ok", "name": name}


@router.patch("/admin/datasources/{name}")
def toggle_source(name: str, payload: dict, claims: dict = Depends(_admin_claims)):
    _require_registry(name)
    enabled = payload.get("enabled")
    if type(enabled) is not bool:
        raise HTTPException(422, "请选择启用或禁用")
    try:
        _datasource_registry.enable(name, enabled)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _source_event(name, "enable" if enabled else "disable", claims)


@router.delete("/admin/datasources/{name}")
def admin_delete_datasource(name: str, claims: dict = Depends(_admin_claims)):
    _require_registry(name)
    try:
        if not _datasource_registry.delete(name):
            raise HTTPException(status_code=404, detail="datasource not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _source_event(name, "delete", claims)


@router.post("/admin/datasources/{name}/test")
def admin_test_datasource(name: str, claims: dict = Depends(_admin_claims)):
    from src.db import get_connection
    try:
        cfg = _datasource_config(name)
        conn = get_connection({"database": cfg})
        conn.close()
        return {"status": "ok"}
    except Exception as exc:
        logger.warning("datasource connection test failed", extra={"extra_fields": {"datasource": name, "error_type": type(exc).__name__}})
        raise HTTPException(status_code=400, detail=f"connection failed ({type(exc).__name__})") from exc


@router.get("/admin/datasources/{name}/tables")
def admin_datasource_tables(name: str, claims: dict = Depends(_admin_claims)):
    from src.vector_store import get_table_structure_by_table
    try:
        cfg = _datasource_config(name)
        tables = get_table_structure_by_table({"database": cfg})
        allowed = None if name in _configured_sources() else _datasource_registry.allowed_tables(name)
        return {"tables": [{"name": table, "structure": structure, "enabled": allowed is None or table in allowed} for table, structure in tables.items()]}
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("schema inspection failed", extra={"extra_fields": {"datasource": name, "error_type": type(exc).__name__}})
        raise HTTPException(status_code=400, detail=f"schema inspection failed ({type(exc).__name__})") from exc


@router.put("/admin/datasources/{name}/tables")
def admin_set_datasource_tables(name: str, payload: dict, claims: dict = Depends(_admin_claims)):
    _require_registry(name)
    tables = payload.get("tables")
    if not isinstance(tables, list) or not all(isinstance(t, str) for t in tables):
        raise HTTPException(422, "请选择表")
    known = {x["name"] for x in admin_datasource_tables(name, claims)["tables"]}
    if set(tables) - known:
        raise HTTPException(400, "表结构已变化，请重新读取")
    _datasource_registry.set_tables(name, sorted(set(tables)))
    result = _source_event(name, "tables", claims)
    result.update(count=len(set(tables)), index_status="disabled")
    if tables:
        try:
            published = admin_refresh_datasource_index(name, claims)
            result.update(index_status="ready", version=published["version"])
        except HTTPException:
            result.update(index_status="failed")
    return result


@router.post("/admin/datasources/{name}/refresh-index")
def admin_refresh_datasource_index(name: str, claims: dict = Depends(_admin_claims)):
    _require_registry(name)
    from src.vector_store import refresh_vector_index
    cfg = _datasource_config(name)
    try:
        result = refresh_vector_index({**load_config(), "database": cfg, "datasource_name": name,
                                       "allowed_tables": _datasource_registry.allowed_tables(name)})
        _source_event(name, "refresh", claims)
        return {"status": "ok", **result}
    except Exception as exc:
        logger.warning("datasource index refresh failed", extra={"extra_fields": {"datasource": name, "error_type": type(exc).__name__}})
        raise HTTPException(status_code=400, detail=f"index refresh failed ({type(exc).__name__})") from exc



@router.get("/admin/vqr/candidates")
def admin_vqr_candidates(limit: int = 50, claims: dict = Depends(_admin_claims)):
    """VQR 待审批候选队列（学习闭环：反馈 → candidate → 审批 → 可复用）。

    第二梯队：按置信度降序排序——高置信候选进「优先审核」队列，低置信候选进「暂缓」队列。
    """
    from src.verified_query_store import list_candidates
    candidates = list_candidates(limit=limit)
    return {"total": len(candidates), "candidates": candidates}
@router.post("/admin/vqr-candidates/batch-approve")
def admin_vqr_batch_approve(payload: dict, claims: dict = Depends(_admin_claims)):
    """批量审核通过（candidate → approved）。

    第二梯队：批量操作缓解审核带宽瓶颈——单管理员审核带宽瓶颈的教训。
    批量操作不取消人工闸门（每条仍需显式点击，只是点击更高效）。
    """
    from src.verified_query_store import batch_approve_vqrs
    reviewer = str(claims.get("sub") or "unknown")
    vqr_ids = payload.get("ids", [])
    verification = str(payload.get("verification", "")).strip()
    if not verification:
        return JSONResponse({"status": "error", "message": "需要 verification（验证说明）。"}, status_code=400)
    if not vqr_ids:
        return JSONResponse({"status": "error", "message": "需要 ids（候选 ID 列表）。"}, status_code=400)
    result = batch_approve_vqrs(vqr_ids, reviewer, verification)
    # 批量操作写审计（每条候选单独记录）
    for vqr_id in vqr_ids:
        _audit_store.append("vqr_candidate_approval", {"verified_id": vqr_id, "decision": "approved", "decided_by": reviewer})
    return {"status": "ok", "result": result}
@router.post("/admin/vqr-candidates/batch-reject")
def admin_vqr_batch_reject(payload: dict, claims: dict = Depends(_admin_claims)):
    """批量拒绝（candidate → archived）。

    第二梯队：批量操作缓解审核带宽瓶颈。
    """
    from src.verified_query_store import batch_reject_vqrs
    reviewer = str(claims.get("sub") or "unknown")
    vqr_ids = payload.get("ids", [])
    if not vqr_ids:
        return JSONResponse({"status": "error", "message": "需要 ids（候选 ID 列表）。"}, status_code=400)
    result = batch_reject_vqrs(vqr_ids, reviewer)
    # 批量操作写审计（每条候选单独记录）
    for vqr_id in vqr_ids:
        _audit_store.append("vqr_candidate_approval", {"verified_id": vqr_id, "decision": "archived", "decided_by": reviewer})
    return {"status": "ok", "result": result}
@router.get("/admin/vqr")
def admin_list_vqrs(status: str | None = None, limit: int = 1000, claims: dict = Depends(_admin_claims)):
    """列出已验证查询（统一存储重构：从 SQLite 读取）。"""
    from src.verified_query_store import list_vqrs
    entries = list_vqrs(status=status, limit=limit)
    return {"total": len(entries), "verified_queries": entries}
@router.get("/admin/asset-mining/high-frequency-questions")
def admin_mining_high_frequency_questions(limit: int = 100, claims: dict = Depends(_admin_claims)):
    """挖掘高频问题（从 feedback / usage 记录）。"""
    from src.asset_mining import mine_high_frequency_questions
    questions = mine_high_frequency_questions(limit=limit)
    return {"total": len(questions), "questions": questions}
@router.get("/admin/asset-mining/llm-path-questions")
def admin_mining_llm_path_questions(limit: int = 100, claims: dict = Depends(_admin_claims)):
    """挖掘走 LLM 兜底的高频问题（喂养优先级清单）。"""
    from src.asset_mining import mine_llm_path_questions
    questions = mine_llm_path_questions(limit=limit)
    return {"total": len(questions), "questions": questions, "priority": "high" if questions else "low"}
@router.get("/admin/asset-mining/candidate-dimensions")
def admin_mining_candidate_dimensions(limit: int = 50, claims: dict = Depends(_admin_claims)):
    """挖掘候选维度（从 SQL 的 WHERE/GROUP BY 子句）。"""
    from src.asset_mining import mine_candidate_dimensions
    dimensions = mine_candidate_dimensions(limit=limit)
    return {"total": len(dimensions), "dimensions": dimensions}
@router.get("/admin/asset-mining/candidate-metrics")
def admin_mining_candidate_metrics(limit: int = 50, claims: dict = Depends(_admin_claims)):
    """挖掘候选指标（从 SQL 的聚合函数）。"""
    from src.asset_mining import mine_candidate_metrics
    metrics = mine_candidate_metrics(limit=limit)
    return {"total": len(metrics), "metrics": metrics}
@router.get("/admin/asset-mining/feeding-priority-list")
def admin_mining_feeding_priority_list(limit: int = 20, claims: dict = Depends(_admin_claims)):
    """生成喂养优先级清单（综合高频问题 + LLM 路径问题 + 候选维度/指标/口径）。"""
    from src.asset_mining import generate_feeding_priority_list
    priority_list = generate_feeding_priority_list(limit=limit)
    return {"total": len(priority_list), "priority_list": priority_list}
@router.post("/admin/verified-queries/{verified_id}/approve")
def admin_approve_verified_query(verified_id: str, payload: dict, claims: dict = Depends(_admin_claims)):
    """VQR 审核流：draft → approved（Step 1.2 审计修复：旧版无路由）。"""
    from src.verified_query_retrieval import approve_verified_query

    reviewer = str(claims.get("sub") or "unknown")
    verification = str(payload.get("verification", "")).strip()
    if not verification:
        return JSONResponse({"status": "error", "message": "需要 verification（验证说明）。"}, status_code=400)
    ok = approve_verified_query(verified_id, reviewer, verification)
    if not ok:
        return JSONResponse({"status": "error", "message": f"未找到 verified_id={verified_id}"}, status_code=404)
    _audit_store.append("vqr_approval", {"verified_id": verified_id, "decision": "approved", "decided_by": reviewer})
    return {"status": "ok", "verified_id": verified_id, "decision": "approved", "decided_by": reviewer}


@router.post("/admin/verified-queries/{verified_id}/reject")
def admin_reject_verified_query(verified_id: str, payload: dict, claims: dict = Depends(_admin_claims)):
    """VQR 审核流：candidate → archived（拒绝/下线，统一存储重构：调用 verified_query_store）。"""
    from src.verified_query_store import reject_vqr
    reviewer = str(claims.get("sub") or "unknown")
    try:
        vqr = reject_vqr(verified_id, reviewer)
    except ValueError as exc:
        return JSONResponse({"status": "error", "message": str(exc)}, status_code=404)
    _audit_store.append("vqr_approval", {"verified_id": verified_id, "decision": "archived", "decided_by": reviewer})
    return {"status": "ok", "verified_id": verified_id, "decision": "archived", "decided_by": reviewer}
@router.post("/admin/join-choices")
def admin_record_join_choice(payload: dict, claims: dict = Depends(_admin_claims)):
    """Step 2.2：多事实查询 join 类型审批（审计修复：旧版 record_join_choice 只有测试调用，生产不可达）。"""
    from src.approval_store import ApprovalStore

    datasource = str(payload.get("datasource", "")).strip()
    signature = str(payload.get("signature", "")).strip()
    join_type = str(payload.get("join_type", "")).strip()
    reason = payload.get("reason")
    if not datasource or not signature or join_type not in {"left", "inner"}:
        return JSONResponse({"status": "error",
                             "message": "需要 datasource、signature、join_type（left/inner）。"}, status_code=400)

    store = ApprovalStore()
    decided_by = str(claims.get("sub") or "unknown")
    try:
        store.record_join_choice(datasource, signature, join_type, decided_by, reason=reason)
    except ValueError as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=400)

    _audit_store.append("join_choice", {"datasource": datasource, "signature": signature,
                                          "join_type": join_type, "decided_by": decided_by, "reason": reason})
    return {"status": "ok", "datasource": datasource, "signature": signature,
            "join_type": join_type, "decided_by": decided_by}


@router.get("/admin/cross-domain-candidates")
def admin_cross_domain_candidates(claims: dict = Depends(_admin_claims)):
    """跨库键域重叠探针：数据源两两配对 × 同名键列，返回 MDM 候选提示。

    只给证据和候选，不做决定——"两键是否同一业务实体域"是业务判断。
    确认后由人工写入 knowledge/cross_ds_relationships.yaml 并标记 approved=true，
    才会进入 plan_cross_datasource_query 的三道校验（validate_cross_relationships）。
    """
    from src.config import get_datasource
    from src.db import fetch_schema_rows
    from src.cross_query import probe_key_domain_overlap

    config = load_config()
    db = config["database"]
    sources: dict[str, dict] = {}
    for name in db.get("datasources", {}):
        sources[name] = {"database": get_datasource(config, name)}
    for item in _datasource_registry.list(include_disabled=False):
        name = item["name"]
        if name not in sources:
            stored = _datasource_registry.get(name)  # 解密后的完整连接配置
            if stored:
                sources[name] = {"database": {**db, **stored}}

    if len(sources) < 2:
        return {"status": "ok", "candidates": [],
                "message": f"可用数据源 {list(sources)}，不足两对，无需跨库键域探测。"}

    # 每库 schema → 键列清单（*_id / id）
    schemas: dict[str, dict[str, set]] = {}
    for name, ds_config in sources.items():
        try:
            _, columns = fetch_schema_rows(ds_config)
        except Exception:  # noqa: BLE001
            continue
        tables: dict[str, set] = {}
        for table, column, *_ in columns:
            col = str(column)
            if col == "id" or col.endswith("_id"):
                tables.setdefault(str(table), set()).add(col)
        schemas[name] = tables

    names = sorted(schemas)
    candidates = []
    max_pairs_per_source_pair = 24  # 成本护栏：每对数据源最多探测的组合数
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            combos: list[tuple[str, str, str, str]] = []
            for col in sorted({c for cols in schemas[a].values() for c in cols}
                              & {c for cols in schemas[b].values() for c in cols}):
                for ta in sorted(t for t, cols in schemas[a].items() if col in cols):
                    for tb in sorted(t for t, cols in schemas[b].items() if col in cols):
                        combos.append((ta, col, tb, col))
            for ta, ca, tb, cb in combos[:max_pairs_per_source_pair]:
                try:
                    probe = probe_key_domain_overlap(sources[a], ta, ca, sources[b], tb, cb)
                except Exception as exc:  # noqa: BLE001
                    probe = {"a_table": ta, "a_column": ca, "b_table": tb, "b_column": cb,
                             "verdict_hint": "probe_error", "error": f"{type(exc).__name__}: {exc}"}
                if probe.get("overlap_ratio", 0) >= 0.5 or probe.get("verdict_hint") == "probe_error":
                    probe["datasource_a"], probe["datasource_b"] = a, b
                    candidates.append(probe)
    candidates.sort(key=lambda c: (-c.get("overlap_ratio", 0), c.get("verdict_hint") == "weak_signal_auto_increment"))
    # 按键列名分组摘要：同名列的组合聚合为一条域级候选（代表 = 组内最高重叠率），
    # 自增假象组合自动降级为弱信号，避免淹没真正有价值的 MDM 候选。
    summary: dict[str, dict] = {}
    for c in candidates:
        if c.get("verdict_hint") == "probe_error":
            continue
        col = c["a_column"]
        entry = summary.setdefault(col, {
            "key_column": col, "best_overlap_ratio": 0, "verdict_hint": "unlikely",
            "combinations": 0, "weak_auto_increment": 0,
            "example": None, "representative_tables": [],
        })
        entry["combinations"] += 1
        if c.get("verdict_hint") == "weak_signal_auto_increment":
            entry["weak_auto_increment"] += 1
            continue
        if c["overlap_ratio"] > entry["best_overlap_ratio"]:
            entry.update({
                "best_overlap_ratio": c["overlap_ratio"],
                "verdict_hint": c["verdict_hint"],
                "example": f"{c['datasource_a']}.{c['a_table']}.{c['a_column']} ↔ {c['datasource_b']}.{c['b_table']}.{c['b_column']}",
            })
        entry["representative_tables"] = sorted({f"{c['datasource_a']}.{c['a_table']}", f"{c['datasource_b']}.{c['b_table']}"})
    for entry in summary.values():
        if entry["combinations"] == entry["weak_auto_increment"]:
            # 该键列的全部组合都是自增假象 → 明确标记无跨库关联价值。
            entry["verdict_hint"] = "all_weak_auto_increment"
            entry["example"] = None
    grouped = sorted(summary.values(), key=lambda e: (-(1 if e["verdict_hint"] == "likely_same_domain" else 0), -e["best_overlap_ratio"]))
    return {
        "status": "ok",
        "sources": names,
        "summary": grouped,
        "candidates": candidates,
        "next_steps": [
            "1. 人工确认候选键域是否同一业务实体（MDM 决策，机器只给证据）；",
            "2. 确认后写入 knowledge/cross_ds_relationships.yaml：两侧 entity 列 supplier_id、global_key、approved: true；",
            "3. 重启后 validate_cross_relationships 三道校验（entity/键域/真实 schema 探针）会再次把关。",
        ],
    }



@router.get("/admin/semantic-model")
def get_semantic_model(claims: dict = Depends(_admin_claims)):
    from src.semantic_model import load_semantic_model, semantic_version
    model = load_semantic_model()
    return {"version": semantic_version(model), "model": model}


@router.get("/admin/semantic-health")
def admin_semantic_health(claims: dict = Depends(_admin_claims), with_data_probe: bool = False):
    """语义模型运行时体检（治理安全网）：语义模型 vs 真实数据库 schema。

    verdict 含义：
    - blocked: 物理映射与真实库不符，治理链路不得信任该模型生成 SQL；
    - no_model: 无语义模型，仅 LLM+schema 路径可用；
    - needs_data_review: 结构通过，但真实数据基数与声明不一致，需人工确认；
    - ready_for_review: 可提交人工审批；
    - schema_error: 真实库连不上/快照拉取失败。
    """
    from src.semantic_health import runtime_semantic_health

    config = load_config()
    reports = {}
    for name, ds_config in _configured_sources().items():
        if name == "default":
            name = config["database"].get("datasources", {}).get("default", "default")
            name = "default" if name == "default" else str(name)
        reports[name] = runtime_semantic_health(name, ds_config, with_data_probe=with_data_probe)
    # 注册表数据源也纳入体检
    for item in _datasource_registry.list(include_disabled=False):
        if item["name"] not in reports:
            reports[item["name"]] = runtime_semantic_health(item["name"], item["config"], with_data_probe=with_data_probe)
    overall = "blocked" if any(r.get("verdict") == "blocked" for r in reports.values()) else \
        "no_model" if all(r.get("verdict") == "no_model" for r in reports.values()) else "ok"
    return {"status": "ok", "overall": overall,
            "hint": "verdict=blocked 的数据源：治理链路已自动停用，仅 LLM+真实 schema 路径可用；请修复语义模型后重试。",
            "datasources": reports}


@router.post("/admin/semantic-bootstrap")
def admin_semantic_bootstrap(payload: dict, claims: dict = Depends(_admin_claims)):
    """语义模型自动发现：新数据源 → 真实 schema → LLM 草稿（status=draft，待人工审批）。

    payload: {"datasource": "name", "force": false}
    草稿不进治理链路；人工确认口径并把 status 改为 approved 后才生效。
    """
    from src.semantic_bootstrap import bootstrap_semantic_draft

    name = str(payload.get("datasource", "")).strip()
    if not name:
        return {"status": "error", "message": "缺少 datasource 参数。"}
    force = bool(payload.get("force", False))
    try:
        ds_config = _datasource_config_of_web(name)
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "message": f"数据源不可用：{exc}"}
    result = bootstrap_semantic_draft(name, ds_config, force=force)
    _audit_store.append("semantic_bootstrap", {"datasource": name, **{k: v for k, v in result.items() if k != "path"}, "operator": claims.get("sub", "")})
    return result


def _datasource_config_of_web(name: str) -> dict:
    """web 层数据源配置解析（config 优先，注册表兑底）。"""
    from src.config import get_datasource

    config = load_config()
    db = config["database"]
    if name in db.get("datasources", {}):
        return get_datasource(config, name)
    stored = _datasource_registry.get(name)
    if stored:
        return {**db, **stored}
    raise ValueError(f"数据源不存在: {name}")


@router.get("/admin/semantic-approvals")
def admin_list_semantic_approvals(claims: dict = Depends(_admin_claims)):
    """查看指标审批状态（治理闭环：发现 → 体检 → 审批 → 治理放行）。"""
    from src.approval_store import ApprovalStore

    store = ApprovalStore()
    approved = {}
    for name in _configured_sources():
        approved[name] = sorted(store.approved_metrics(name))
    return {"status": "ok", "approved_metrics": approved,
            "hint": "审批写入 POST /admin/semantic-approvals；治理链路只放行全指标已审批的查询。"}


def _suggest_metric_evidence(metric: dict) -> str:
    """审批依据自动生成：口径定义 + 表达式 + 关联口径规则。

    设计原则：口径是系统知识（definition/description/caliber 指向 calibers.yaml），
    审批是人的确认动作——依据应该自动生成供管理员核对，而不是让管理员手写。
    """
    from src.knowledge_retrieval import load_calibers

    parts = []
    definition = str(metric.get("definition") or "").strip()
    description = str(metric.get("description") or "").strip()
    expression = str(metric.get("expression") or "").strip()
    if definition:
        parts.append(f"口径定义：{definition}")
    if description and description != definition:
        parts.append(f"说明：{description}")
    if expression:
        parts.append(f"表达式：{expression}")
    # 关联口径规则（caliber id 或 keywords 匹配）
    caliber_id = str(metric.get("caliber") or "").strip()
    try:
        calibers = load_calibers()
    except Exception:  # noqa: BLE001
        calibers = []
    matched = next((c for c in calibers if c.get("id") == caliber_id), None)
    if matched:
        parts.append(f"口径规则：{matched.get('rule', '')}")
    elif caliber_id:
        parts.append(f"口径规则：{caliber_id}")
    return "；".join(parts) if parts else "（无口径定义，请人工补充）"


@router.get("/admin/semantic-metrics")
def admin_list_semantic_metrics(datasource: str, claims: dict = Depends(_admin_claims)):
    """指标治理清单：每个指标的表达式、审批状态、可用性（UI 查看与确认入口）。

    返回三类指标：
    - usable：体检可用（表达式已确认，可审批）；
    - unresolved：UNVERIFIED 占位表达式（待业务确认口径）；
    - blocked：存在物理映射问题（需先修模型）。
    每个指标带 approved 标记与审批记录（谁批的、依据什么）。
    """
    from src.approval_store import ApprovalStore
    from src.knowledge_retrieval import load_semantic_layer
    from src.semantic_health import runtime_semantic_health

    name = str(datasource).strip()
    if not name:
        raise HTTPException(400, "缺少 datasource 参数")
    model = load_semantic_layer(name)
    if model.get("status") == "missing" or not model.get("metrics"):
        return {"status": "no_model", "datasource": name,
                "message": "该数据源还没有语义模型；点「生成语义模型」自动发现草稿。"}

    health = runtime_semantic_health(name, _datasource_config_of_web(name))
    usable = set(health.get("usable_metrics", []))
    unresolved_names = set(health.get("unresolved_metrics", []))
    blocked_names = {m["name"] for m in health.get("per_metric", []) if m.get("blocking_count")}

    store = ApprovalStore()
    approved_set = set(store.approved_metrics(name))
    records = {r["metric"]: r for r in store.metric_records(name)} if hasattr(store, "metric_records") else {}

    metrics = []
    for m in model.get("metrics", []):
        metric_name = str(m.get("name", ""))
        expression = str(m.get("expression", ""))
        if metric_name in blocked_names:
            state = "blocked"
        elif metric_name in usable:
            state = "usable"
        elif metric_name in unresolved_names or expression.strip().upper().startswith("UNVERIFIED"):
            state = "unresolved"
        else:
            state = "usable"  # 体检未覆盖到的指标按可用处理（与 health 口径一致）
        record = records.get(metric_name) or {}
        metrics.append({
            "name": metric_name,
            "display_name": m.get("display_name", ""),
            "fact_table": m.get("fact_table", ""),
            "expression": expression,
            "state": state,
            "approved": metric_name in approved_set,
            "approval": {"decided_by": record.get("decided_by"), "evidence": record.get("evidence"),
                         "model_version": record.get("model_version")} if record else None,
            # 编辑弹窗需要的完整字段（治理工作台：修改而非确认）
            "grain": m.get("grain", ""),
            "definition": m.get("definition", ""),
            "description": m.get("description", ""),
            "unit": m.get("unit", ""),
            "caliber": m.get("caliber", ""),
            "default_filters": m.get("default_filters", []),
            "allowed_dimensions": m.get("allowed_dimensions", []),
            "aliases": m.get("aliases", []),
            # 审批依据自动生成：口径定义 + 表达式 + 关联口径规则（管理员只需确认，不需撰写）
            "suggested_evidence": _suggest_metric_evidence(m),
        })
    return {"status": "ok", "datasource": name, "model_version": model.get("version"),
            "verdict": health.get("verdict"), "metrics": metrics,
            "counts": {"usable": len(usable), "unresolved": len(unresolved_names),
                       "approved": len(approved_set)}}


@router.post("/admin/semantic-relationships")
def admin_update_semantic_relationship(payload: dict, claims: dict = Depends(_admin_claims)):
    """编辑关系（语义模型治理工作台：关系也可修改）。

    可编辑字段：from / to / type / description / join_sql / name。
    保存后失效健康缓存并写审计。name 可改（关系无审批记录关联）。
    """
    from src.semantic_health import invalidate_runtime_health_cache

    datasource = str(payload.get("datasource", "")).strip()
    rel_name = str(payload.get("relationship", "")).strip()
    if not datasource or not rel_name:
        return JSONResponse({"status": "error", "message": "需要 datasource、relationship。"}, status_code=400)

    from src.semantic_bootstrap import _KNOWLEDGE_DIR
    if not valid_datasource_name(datasource):
        return JSONResponse({"status": "error", "message": "非法数据源名。"}, status_code=422)
    path = _KNOWLEDGE_DIR / f"{datasource}_semantic.yaml"
    if not path.exists():
        return JSONResponse({"status": "error", "message": f"数据源 {datasource} 没有语义模型文件。"}, status_code=404)

    import yaml as _yaml
    data = _yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    model = data.get("semantic_model") or data.get("semantic_layer") or {}
    target = next((r for r in model.get("relationships", []) if r.get("name") == rel_name), None)
    if target is None:
        return JSONResponse({"status": "error", "message": f"关系 {rel_name} 不存在。"}, status_code=404)

    editable = {"name", "from", "to", "type", "description", "join_sql"}
    changes = {}
    for key, value in payload.items():
        if key in ("datasource", "relationship") or key not in editable:
            continue
        old = target.get(key)
        if old == value:
            continue
        target[key] = value
        changes[key] = {"old": old, "new": value}
    if not changes:
        return JSONResponse({"status": "ok", "message": "无变更。", "changes": {}})

    target["updated_by"] = str(claims.get("sub") or "unknown")
    model["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    data["semantic_model"] = model
    path.write_text(_yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")

    invalidate_runtime_health_cache(datasource)
    _audit_store.append("semantic_relationship_update", {"datasource": datasource, "relationship": rel_name,
                                                          "changes": changes,
                                                          "updated_by": str(claims.get("sub") or "unknown")})
    return {"status": "ok", "datasource": datasource, "relationship": rel_name,
            "changes": changes, "message": f"关系 {rel_name} 已保存。"}


@router.post("/admin/semantic-metrics")
def admin_update_semantic_metric(payload: dict, claims: dict = Depends(_admin_claims)):
    """编辑指标（语义模型治理工作台的保存动作）。

    可编辑字段：expression / definition / description / unit / caliber /
    default_filters / allowed_dimensions / aliases / display_name / fact_table / grain。
    name 不可改（审批记录按 name 关联）。保存后自动失效健康缓存并写审计。
    """
    from src.semantic_health import invalidate_runtime_health_cache

    datasource = str(payload.get("datasource", "")).strip()
    metric_name = str(payload.get("metric", "")).strip()
    if not datasource or not metric_name:
        return JSONResponse({"status": "error", "message": "需要 datasource、metric。"}, status_code=400)

    from src.semantic_bootstrap import _KNOWLEDGE_DIR
    if not valid_datasource_name(datasource):
        return JSONResponse({"status": "error", "message": "非法数据源名。"}, status_code=422)
    path = _KNOWLEDGE_DIR / f"{datasource}_semantic.yaml"
    if not path.exists():
        return JSONResponse({"status": "error", "message": f"数据源 {datasource} 没有语义模型文件。"}, status_code=404)

    import yaml as _yaml
    data = _yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    model = data.get("semantic_model") or data.get("semantic_layer") or {}
    target = next((m for m in model.get("metrics", []) if m.get("name") == metric_name), None)
    if target is None:
        return JSONResponse({"status": "error", "message": f"指标 {metric_name} 不存在。"}, status_code=404)

    editable = {"expression", "definition", "description", "unit", "caliber",
                "default_filters", "allowed_dimensions", "aliases", "display_name",
                "fact_table", "grain"}
    changes = {}
    for key, value in payload.items():
        if key in ("datasource", "metric") or key not in editable:
            continue
        old = target.get(key)
        if old == value:
            continue
        target[key] = value
        changes[key] = {"old": old, "new": value}
    if not changes:
        return JSONResponse({"status": "ok", "message": "无变更。", "changes": {}})

    target["updated_by"] = str(claims.get("sub") or "unknown")
    model["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    data["semantic_model"] = model
    path.write_text(_yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")

    invalidate_runtime_health_cache(datasource)
    _audit_store.append("semantic_metric_update", {"datasource": datasource, "metric": metric_name,
                                                    "changes": changes,
                                                    "updated_by": str(claims.get("sub") or "unknown")})

    # Step 2.1 审计修复：关键变更（expression/default_filters/grain）自动失效审批
    _CRITICAL_FIELDS = {"expression", "default_filters", "grain"}
    _changed_critical = _CRITICAL_FIELDS & set(changes.keys())
    if _changed_critical:
        from src.approval_store import ApprovalStore
        _appr_store = ApprovalStore()
        _model_ver = str(model.get("version", "unknown"))
        _appr_store.record_metric_decision(
            datasource, metric_name, _model_ver,
            str(claims.get("sub") or "unknown"), "revoked",
            evidence=f"指标关键变更自动失效：{sorted(_changed_critical)}")
        _audit_store.append("semantic_approval_auto_revoke", {
            "datasource": datasource, "metric": metric_name,
            "trigger": sorted(_changed_critical), "model_version": _model_ver})

    return {"status": "ok", "datasource": datasource, "metric": metric_name,
            "changes": changes, "message": f"指标 {metric_name} 已保存，体检缓存已失效。"
            + (f"；关键变更（{sorted(_changed_critical)}）已自动失效审批。" if _changed_critical else "")}


@router.post("/admin/semantic-metrics/confirm")
def admin_confirm_metric_expression(payload: dict, claims: dict = Depends(_admin_claims)):
    """确认 UNVERIFIED 指标口径：去掉表达式 UNVERIFIED 前缀，写回模型文件。

    这是"待业务确认 → 可用"的治理动作：业务方确认口径后，管理员把确认后的
    表达式（含 WHERE 过滤等业务规则）提交，指标从 unresolved 变 usable，
    随即可审批。只改表达式与 updated_at，不动其他字段。
    """
    from src.semantic_health import invalidate_runtime_health_cache

    datasource = str(payload.get("datasource", "")).strip()
    metric = str(payload.get("metric", "")).strip()
    expression = str(payload.get("expression", "")).strip()
    evidence = str(payload.get("evidence", "")).strip()
    if not datasource or not metric or not expression:
        return JSONResponse({"status": "error", "message": "需要 datasource、metric、expression。"}, status_code=400)
    if not evidence:
        return JSONResponse({"status": "error", "message": "必须填写口径依据（谁确认的、确认了什么）。"}, status_code=400)

    from src.semantic_bootstrap import _KNOWLEDGE_DIR
    if not valid_datasource_name(datasource):
        return JSONResponse({"status": "error", "message": "非法数据源名。"}, status_code=422)
    path = _KNOWLEDGE_DIR / f"{datasource}_semantic.yaml"
    if not path.exists():
        return JSONResponse({"status": "error", "message": f"数据源 {datasource} 没有语义模型文件。"}, status_code=404)

    import yaml as _yaml
    data = _yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    model = data.get("semantic_model") or data.get("semantic_layer") or {}
    target = next((m for m in model.get("metrics", []) if m.get("name") == metric), None)
    if target is None:
        return JSONResponse({"status": "error", "message": f"指标 {metric} 不存在。"}, status_code=404)

    old_expression = str(target.get("expression", ""))
    target["expression"] = expression
    target["caliber_confirmed_by"] = str(claims.get("sub") or "unknown")
    target["caliber_confirmed_evidence"] = evidence
    model["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    data["semantic_model"] = model
    path.write_text(_yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")

    invalidate_runtime_health_cache(datasource)
    _audit_store.append("semantic_metric_confirm", {"datasource": datasource, "metric": metric,
                                                     "old_expression": old_expression,
                                                     "new_expression": expression,
                                                     "evidence": evidence,
                                                     "confirmed_by": str(claims.get("sub") or "unknown")})
    return {"status": "ok", "datasource": datasource, "metric": metric,
            "old_expression": old_expression, "new_expression": expression,
            "message": f"指标 {metric} 口径已确认，现在可以审批了。"}


@router.get("/admin/semantic-relationships")
def admin_list_semantic_relationships(datasource: str, claims: dict = Depends(_admin_claims)):
    """关系清单（只读 + 证据）：管理员审核草稿/模型时看关系来源与基数。"""
    from src.knowledge_retrieval import load_semantic_layer

    name = str(datasource).strip()
    if not name:
        raise HTTPException(400, "缺少 datasource 参数")
    model = load_semantic_layer(name)
    rels = []
    for r in model.get("relationships", []):
        ev = r.get("evidence", {}) or {}
        rels.append({
            "name": r.get("name", ""),
            "from": r.get("from", ""),
            "to": r.get("to", ""),
            "type": r.get("type", ""),
            "source": ev.get("source", "manual"),
            "coverage": ev.get("coverage"),
            "constraint": ev.get("constraint"),
            # 编辑弹窗需要的完整字段
            "description": r.get("description", ""),
            "join_sql": r.get("join_sql", ""),
        })
    return {"status": "ok", "datasource": name, "relationships": rels,
            "counts": {"total": len(rels),
                       "declared_fk": sum(1 for r in rels if r["source"] == "declared_fk"),
                       "probe_verified": sum(1 for r in rels if r["source"] in ("name_inference_probe", "llm_probe"))}}


@router.post("/admin/semantic-approvals")
def admin_record_semantic_approval(payload: dict, claims: dict = Depends(_admin_claims)):
    """记录指标审批决定（approved/revoked）。

    审批门禁：体检 verdict 必须是 ready_for_review / needs_data_review；
    blocked（物理映射错误）/ no_model / schema_error 的数据源不得审批——
    体检不过，审批无效，这就是 semantic_health 的设计意图落地。
    """
    from src.approval_store import ApprovalStore, recipe_signature
    from src.semantic_health import runtime_semantic_health, invalidate_runtime_health_cache

    datasource = str(payload.get("datasource", "")).strip()
    metric = str(payload.get("metric", "")).strip()
    decision = str(payload.get("decision", "")).strip()
    evidence = payload.get("evidence")
    if not datasource or not metric or decision not in {"approved", "revoked"}:
        return JSONResponse({"status": "error",
                             "message": "需要 datasource、metric、decision（approved/revoked）。"}, status_code=400)

    if decision == "approved":
        try:
            health = runtime_semantic_health(datasource, _datasource_config_of_web(datasource), force=True)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"status": "error", "message": f"体检失败，拒绝审批：{exc}"}, status_code=409)
        verdict = health.get("verdict")
        if verdict not in {"ready_for_review", "needs_data_review"}:
            return JSONResponse({"status": "error", "verdict": verdict,
                                 "message": f"体检 verdict={verdict}，不允许审批。先修复语义模型（见 blocking 明细）。"}, status_code=409)
        if metric not in health.get("usable_metrics", []):
            return JSONResponse({"status": "error",
                                 "message": f"指标 {metric} 不可用（未确认或存在 blocking 问题），不允许审批。"}, status_code=409)

    from src.semantic_model import load_semantic_model, semantic_version
    # Step 2.1 审计修复：按 datasource 加载对应模型取版本（旧版永远取 practice）
    from src.semantic_bootstrap import _KNOWLEDGE_DIR
    if not valid_datasource_name(datasource):
        return JSONResponse({"status": "error", "message": "非法数据源名。"}, status_code=422)
    _model_path = _KNOWLEDGE_DIR / f"{datasource}_semantic.yaml"
    model_version = semantic_version(load_semantic_model(_model_path)) if _model_path.exists() else semantic_version(load_semantic_model())
    store = ApprovalStore()
    decided_by = str(claims.get("sub") or "unknown")
    store.record_metric_decision(datasource, metric, model_version, decided_by, decision, evidence=evidence)
    invalidate_runtime_health_cache(datasource)
    _audit_store.append("semantic_approval", {"datasource": datasource, "metric": metric,
                                              "decision": decision, "decided_by": decided_by,
                                              "model_version": model_version})
    return {"status": "ok", "datasource": datasource, "metric": metric,
            "decision": decision, "decided_by": decided_by, "model_version": model_version}



@router.post("/admin/refresh-vectors")
def refresh_vectors(claims: dict = Depends(_admin_claims)):
    """刷新向量（F3 异步更新，手动触发）。"""
    try:
        from src.vector_store import refresh_vector_index

        config = load_config()
        published = refresh_vector_index(config)
        _audit_store.append("vector_refresh", {"timestamp": datetime.now(timezone.utc).isoformat(), **published, "status": "complete"})
        return {"status": "ok", **published}
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "message": str(e)}



@router.post("/admin/self-evolve")
def admin_self_evolve(claims: dict = Depends(_admin_claims)):
    """触发自进化（P1 Meta-Harness workflow，L5 核心）。"""
    from src.self_evolve import self_evolve

    report = self_evolve()
    return {"status": "ok", "report": report}


@router.get("/admin/skills")
def admin_skills(limit: int = 50, claims: dict = Depends(_admin_claims)):
    """查看技能库（P0 Skill learning）。"""
    from src.skill_learning import list_skills, skill_stats

    skills = list_skills(limit=limit)
    stats = skill_stats()
    success_rate = round(stats["success_count"] / stats["total"], 4) if stats["total"] else 0
    return {"total": stats["total"], "success_rate": success_rate, "skills": skills}


@router.get("/admin/skills/candidates")
def admin_skill_candidates(limit: int = 50, claims: dict = Depends(_admin_claims)):
    """待审批候选队列（学习闭环：反馈 → candidate → 审批 → 可复用）。"""
    from src.skill_learning import list_candidates

    candidates = list_candidates(limit=limit)
    return {"total": len(candidates), "candidates": candidates}


@router.post("/admin/skills/{skill_id}/approve")
def admin_skill_approve(skill_id: str, claims: dict = Depends(_admin_claims)):
    """审批转正候选技能（candidate → approved，进入线上复用池）。"""
    from fastapi import HTTPException
    from src.skill_learning import approve_skill

    try:
        skill = approve_skill(skill_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": "ok", "skill": skill}


@router.post("/admin/skills/{skill_id}/reject")
def admin_skill_reject(skill_id: str, claims: dict = Depends(_admin_claims)):
    """拒绝候选技能（candidate → archived，退出候选区）。"""
    from fastapi import HTTPException
    from src.skill_learning import reject_skill

    try:
        skill = reject_skill(skill_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": "ok", "skill": skill}


@router.get("/admin/evolve-history")
def admin_evolve_history(limit: int = 10, claims: dict = Depends(_admin_claims)):
    """查看自进化历史（P1）。"""
    from src.self_evolve import get_evolve_history

    history = get_evolve_history(limit=limit)
    return {"total": len(history), "history": history}


@router.post("/admin/autonomous-report")
def admin_autonomous_report(claims: dict = Depends(_admin_claims)):
    """触发自主分析（P2 L5 autonomous data scientist）。

    主动发现洞察 + 识别差距 + 生成分析报告。
    """
    from src.autonomous_analysis import autonomous_report

    config = load_config()
    report = autonomous_report(config)
    return {"status": "ok", "report": report}


@router.get("/admin/traces")
def admin_traces(limit: int = 50, claims: dict = Depends(_admin_claims)):
    """查看推理链（P3 Verifiable reasoning）。"""
    from src.reasoning_trace import list_traces

    traces = list_traces(limit=limit)
    return {"total": len(traces), "traces": traces}


@router.post("/admin/trace/audit")
def admin_trace_audit(trace_id: str, claims: dict = Depends(_admin_claims)):
    """审计推理链（P3 Verifiable reasoning）。"""
    from src.reasoning_trace import audit_trace, list_traces

    traces = list_traces(limit=1000)
    trace = next((t for t in traces if t["trace_id"] == trace_id), None)
    if not trace:
        return {"status": "error", "message": f"trace_id {trace_id} not found"}
    audit = audit_trace(trace)
    return {"status": "ok", "audit": audit}


# ===== P4：Multi-model forecasting（对标 Zoho Zia） =====


@router.get("/admin/errors")
def get_errors(limit: int = 50):
    """查看错误日志（生产验证）。limit 直接下发到存储层（不再先拉 1 万条再切片）。"""
    limit = max(1, min(int(limit), 10000))
    errors = _audit_store.list("error", limit=limit)
    return {"total": _audit_store.count("error"), "errors": errors}


@router.get("/admin/perf")
def get_perf(limit: int = 100):
    """查看性能指标（生产验证）。limit 直接下发到存储层。"""
    limit = max(1, min(int(limit), 10000))
    perf = _audit_store.list("perf", limit=limit)
    return {"total": _audit_store.count("perf"), "perf": perf}


# ===== sql-query 3.0：L5 自主自迭代数据智能体 =====
