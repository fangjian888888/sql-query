"""sql-query Web 后端（阶段 1.3）。

参考 graphiti 的 web 方式：FastAPI + StaticFiles + FileResponse。
- POST /ask：提问 → SQL 生成 → 执行 → 结果
- GET /health：健康检查
- GET /：返回前端页面（static/index.html）

启动：
    cd /Users/fangjian/sql-query
    python3 -m uvicorn src.web_main:app --host 0.0.0.0 --port 8032

局域网访问：http://<本机IP>:8032（host 0.0.0.0 监听所有网卡）
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request, Depends, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from src.caliber_display import extract_caliber_info
from src.chart_recommendation import recommend_chart
from src.config import load_config
from src.execution import execute_with_retry, last_aggregate_clamp
from src.permission_enforcer import enforce_scope
from src.permissions import ROLE_ADMIN, apply_column_permission, apply_permission
from src.sql_generation import generate_sql_with_knowledge
from src.logging_config import setup_logging

# P0：结构化日志（JSON 格式，用于日志聚合）
# 单一版本源：启动日志与 /health 均引用此常量，避免两处各写一份导致漂移
APP_VERSION = "3.0.0"

logger = setup_logging(level="INFO", service_name="sql-query")
logger.info("sql-query web service starting", extra={"extra_fields": {"version": APP_VERSION}})

app = FastAPI(title="sql-query", description="智能问数：自然语言 → SQL → 结果")

_report_jobs: dict[str, dict] = {}
_report_jobs_lock = threading.Lock()


def _build_report(question: str, sql: str, results: list[dict], config: dict, owner_user_id: int | None = None) -> dict:
    from src.result_profiler import profile_results
    from src.report_planner import rule_plan, llm_plan
    from src.report_transform import transform
    from src.report_validator import compatible
    profile = profile_results(results, sql)
    plan = rule_plan(question, profile)
    views = compatible(results, profile, plan)
    report_id = uuid.uuid4().hex
    # owner：报表归属（admin/management 的 rows 未脱敏，business 拿到 id 也不能拉走他人数据）
    job = {'id': report_id, 'status': 'pending', 'source': 'rules', 'view': views.get(plan['layout'], transform(results, profile, plan)), 'layouts': list(views), 'views': views, 'question': question, 'profile': profile, 'rows': results, 'owner': owner_user_id}
    with _report_jobs_lock:
        _report_jobs[report_id] = job
        while len(_report_jobs) > 100: _report_jobs.pop(next(iter(_report_jobs)))
    def plan_later():
        try:
            chosen = llm_plan(question, profile, config)
            candidate = transform(results, profile, chosen)
            alternatives = compatible(results, profile, chosen)
            job.update(status='ready', source='llm', view=candidate, views=alternatives, layouts=list(alternatives))
        except Exception as exc:
            logger.info('report planning fallback', extra={'extra_fields': {'error': str(exc)[:200]}})
            job.update(status='fallback', source='rules')
    threading.Thread(target=plan_later, daemon=True, name='report-planner').start()
    return {k: job[k] for k in ('id','status','source','view','layouts')}


# ===== P0：Prometheus metrics middleware（生产就绪） =====

from starlette.middleware.base import BaseHTTPMiddleware
from src.metrics import HTTP_REQUESTS_TOTAL, HTTP_REQUEST_DURATION, HTTP_ERRORS_TOTAL, SQL_SOURCE_TOTAL
import time
import contextvars
import uuid

from src.web_deps import (
    _audit_store,
    _canvas_conn,
    _configured_sources,
    _datasource_config,
    _datasource_registry,
    _request_id,
    _require_registry,
    _save_conversation_message,
    _STATIC_DIR,
)


class MetricsMiddleware(BaseHTTPMiddleware):
    """Prometheus metrics 中间件（P0 生产就绪）。

    自动记录请求计数/延迟/错误。
    """

    async def dispatch(self, request, call_next):
        start_time = time.perf_counter()
        request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        token = _request_id.set(request_id)
        try:
            path = request.url.path.rstrip("/") or "/"
            if path in {"/", "/admin", "/users", "/login", "/health", "/metrics", "/auth/login", "/auth/me", "/canvas"} or path.startswith("/static/"):
                response = await call_next(request)
            else:
                try:
                    request.state.admin = _admin_claims(request)
                except HTTPException as exc:
                    response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
                else:
                    # /admin/* 仅系统管理员可操作（management/business 无后台管理权限）。
                    if path.startswith("/admin/") and request.state.admin.get("role") != "admin":
                        response = JSONResponse({"detail": "仅系统管理员可访问"}, status_code=403)
                    else:
                        response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Frame-Options"] = "DENY"
        finally:
            _request_id.reset(token)
        duration = time.perf_counter() - start_time
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Process-Time-Ms"] = f"{duration * 1000:.2f}"

        # 记录请求计数/延迟（SQLite 事件流，/admin/perf 可查；探活/静态资源不记防噪音）
        endpoint = request.url.path
        method = request.method
        status = response.status_code

        if endpoint not in {"/health", "/metrics"} and not endpoint.startswith("/static"):
            record_perf(endpoint, duration * 1000)

        HTTP_REQUESTS_TOTAL.labels(method=method, endpoint=endpoint, status=status).inc()
        HTTP_REQUEST_DURATION.labels(method=method, endpoint=endpoint).observe(duration)

        # 记录错误（5xx，/admin/errors 可查）
        if status >= 500:
            HTTP_ERRORS_TOTAL.labels(endpoint=endpoint).inc()
            record_error(endpoint, f"HTTP {status}")

        return response


app.add_middleware(MetricsMiddleware)


@app.on_event("startup")
def startup_event():
    """启动事件：预计算表结构向量（F3）+ 监控调度器（A2）+ webhook 通知注册。"""
    try:
        from src.vector_store import refresh_vector_index, has_active_index

        config = load_config()
        if has_active_index(config):
            print("✅ 向量索引已存在，跳过启动重建（/admin/refresh-vectors 可手动重建）")
        else:
            published = refresh_vector_index(config)
            print(f"✅ F3 向量索引已发布：{published}")
    except (Exception, SystemExit) as e:  # noqa: BLE001
        # 宿主安全钩子可能抛 SystemExit（如拦截目录删除）：不阻断服务启动
        print(f"⚠️ F3 向量预计算失败（不阻断）：{e}")

    try:
        config = load_config()
        # 行动通知：配置了 webhook 则注册（否则保持默认 log handler）
        from src import actions
        from src.notify import make_webhook_handler

        handler = make_webhook_handler(config)
        if handler:
            actions.register_notify_handler("default", handler)
            print("✅ 行动通知已接入 webhook")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ 行动通知注册失败（不阻断）：{e}")

    try:
        # 运营记录清理（默认保留 180 天，audit.retention_days 可调）；
        # 独立 try：清理失败不阻断调度器。
        retention = int(load_config().get("audit", {}).get("retention_days", 180))
        from src.audit_store import AuditStore
        pruned = AuditStore().prune(retention)
        if pruned:
            print(f"🧹 运营记录清理：删除 {pruned} 条超过 {retention} 天的旧记录")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ 运营记录清理失败（不阻断）：{e}")

    try:
        # 监控调度器（monitoring.scheduler.enabled=false 可关闭）；
        # 独立 try：通知注册失败不得连带杀死调度器。
        config = load_config()
        from src.scheduler import start_scheduler
        start_scheduler(config)
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ 调度器/通知启动失败（不阻断）：{e}")


class AskRequest(BaseModel):
    question: str
    request_id: str | None = None
    role: str = ROLE_ADMIN  # 阶段 4.3：角色（admin/business/management）
    user_context: dict | None = None  # 阶段 4.3：用户上下文（如 {"store_id": 1}）
    datasource: str | None = None  # F1：数据源名（None = 默认数据源）
    conversation_id: str | None = None  # F9：会话 ID（多轮追问）
    workspace: str | None = None  # F5：工作空间名（None = 默认工作空间）


class AskResponse(BaseModel):
    question: str
    sql: str
    results: list[dict]
    row_count: int
    retry_count: int = 0  # 阶段 2.1：自纠错重试次数
    chart: dict | None = None  # 阶段 2.2：图表推荐
    caliber: dict | None = None  # 阶段 2.3：口径展示
    # P0 商业级功能（对标 ThoughtSpot/Tableau Pulse）
    search_tokens: list[str] = []  # 搜索令牌（ThoughtSpot）：问题分解
    suggestions: list[str] = []  # 引导式追问（Tableau Pulse）：追问建议
    highlights: str = ""  # AI Highlights（ThoughtSpot SpotterViz）：解释什么动了为何
    explanation: dict | None = None
    report: dict | None = None
    # A2/A3：多轮对话增强
    resolved_question: str | None = None  # 指代消解后的问题（A2）
    reference_actions: list[str] = []  # 消解动作（pronoun/ellipsis/comparison）
    is_followup: bool = False  # 是否追问（A3）
    followup_intent: str | None = None  # 追问意图（compare/trend/attribution/detail/query）
    # C1：澄清信息（触发时返回澄清问题+选项）
    clarification: dict | None = None
    # B1：分析步骤追踪
    step_back_available: bool = False  # 是否可回退上一步
    previous_step: dict | None = None  # 上一步数据 {question, sql, summary}


class AskMultiStep(BaseModel):
    step: int
    question: str
    sql: str
    results: list[dict]
    purpose: str = ""


class AskMultiResponse(BaseModel):
    """多步推理响应（A1，对标 ThoughtSpot Spotter 3）。"""
    question: str
    is_complex: bool
    steps: list[AskMultiStep]
    final_analysis: str = ""


class FeedbackRequest(BaseModel):
    question: str
    sql: str
    feedback: str  # "like" / "dislike"
    comment: str | None = None


# ===== 阶段 4.2：反馈收集 + 使用统计 =====
from src.audit_store import AuditStore


from src.auth_routes import admin_claims as _admin_claims, router as auth_router
from src.web_admin import router as admin_router  # admin 端点拆分（改进 #5）
app.include_router(auth_router)
app.include_router(admin_router)
app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")



# P0-2：语义缓存（question+role+datasource → response，减少 oMLX 调用）
_semantic_cache: dict[str, dict] = {}
# 有界化上限：dict 保序，超限逐出最旧条目，防长跑内存泄漏
_CACHE_MAX_SIZE = 256
# A1：多轮上下文每会话最大轮数（可配置，默认 10）
_CONVERSATION_MAX_TURNS_DEFAULT = 10


def _bounded_put(cache: dict, key: str, value, max_size: int) -> None:
    """有界写入：超限时逐出最旧条目（FIFO）；覆盖已有键不触发逐出。"""
    if key not in cache:
        while len(cache) >= max_size:
            oldest = next(iter(cache))
            cache.pop(oldest, None)
    cache[key] = value


def _conversation_max_turns() -> int:
    """A1：多轮上下文每会话最大轮数（config.yaml conversation.max_turns，默认 10）。"""
    try:
        from src.config import load_config
        cfg = load_config()
        return int(cfg.get("conversation", {}).get("max_turns", _CONVERSATION_MAX_TURNS_DEFAULT))
    except Exception:  # noqa: BLE001
        return _CONVERSATION_MAX_TURNS_DEFAULT


def _extract_result_summary(results: list[dict]) -> str:
    """A1：从查询结果提炼摘要（如"总销售额 492 万"、"30 个门店"）。

    规则：单行单数值 → "字段名 值"；多行 → "N 行记录"；
    含聚合字段名（sum/count/avg/total）→ 优先展示聚合值。
    """
    if not results:
        return "无结果"
    if len(results) == 1:
        row = results[0]
        keys = list(row.keys())
        # 优先聚合字段（名称含 sum/count/avg/total/amount/sales）
        agg_keys = [k for k in keys if any(t in k.lower() for t in ("sum", "count", "avg", "total", "amount", "sales"))]
        key = agg_keys[0] if agg_keys else keys[0]
        value = row.get(key)
        if isinstance(value, (int, float)):
            return f"{key} {value:,.2f}" if isinstance(value, float) else f"{key} {value}"
        return f"{key} {value}"
    return f"{len(results)} 行记录"


def _extract_entities(question: str, sql: str) -> list[str]:
    """A1：从问题/SQL 提取实体（如"华北区"/"销售额"/"门店"）。

    泛化性设计：
    - **分词 + 词典匹配**而非纯正则枚举：用 jieba 分词（如可用）或简单分词，
      再与实体词典匹配，避免正则边界重叠问题。
    - **实体边界消歧**：重叠匹配时取最长/最具体（"华北区深圳南山店" → "华北" + "深圳南山店" 而非 "北区深圳南山店"）。
    - **通用词过滤**："品类/类别/分类"等通用词不作为实体（除非后接具体名称）。
    """
    entities = []

    # 1. 时间实体（正则可靠：数字格式固定）
    entities.extend(re.findall(r"(20\d{2}年(?:\d{1,2}月)?(?:\d{1,2}日)?)", question))

    # 2. 区域实体（词典匹配：固定区域词表）
    region_words = ("华北", "华东", "华南", "华中", "西北", "西南", "东北")
    for region in region_words:
        if region in question:
            entities.append(region + ("区" if region + "区" in question else ""))

    # 3. 门店实体（分词 + 后缀匹配：避免"北区深圳南山店"边界重叠）
    # 策略：先找所有"店"后缀位置，向前回溯 2-6 个汉字作为候选门店名；
    # 边界消歧：候选以区域词（华北/华东等）的开头或后缀开头/结尾时截断区域部分
    # （"华北区深圳南山店"中区域正则先匹配"华北"，门店正则可能从"北"开始匹配"北区深圳南山店"）
    for m in re.finditer(r"([一-龥]{2,6}(?:专卖店|体验店|门店|店))", question):
        candidate = m.group(1)
        # 边界消歧循环：截断区域词后可能以"区"开头（如"华东区杭州专卖店"→"区杭州专卖店"），
        # 需反复截断直到稳定（最多 3 轮防死循环）
        for _ in range(3):
            # 边界消歧 0：候选以"区"开头（区域词的"区"后缀被门店正则吞入），截断"区"
            if candidate.startswith("区"):
                candidate = candidate[1:]
                continue
            # 边界消歧 1：候选以区域词开头或后缀开头（如"北区深圳南山店"），截断区域部分
            truncated = False
            for region in region_words:
                # 候选以完整区域词开头（"华北区深圳南山店"）
                if candidate.startswith(region):
                    candidate = candidate[len(region):]
                    truncated = True
                    break
                # 候选以完整区域词+区开头（"华北区深圳南山店"）
                if candidate.startswith(region + "区"):
                    candidate = candidate[len(region) + 1:]
                    truncated = True
                    break
                # 候选以区域词后缀开头（"北区深圳南山店" ← "华北"的"北"）
                # 截断区域词后缀 + 可能的"区"字（"北区" = region[1:] + "区"）
                if len(region) >= 2 and candidate.startswith(region[1:]):
                    suffix = region[1:] + "区"
                    if candidate.startswith(suffix):
                        candidate = candidate[len(suffix):]
                    else:
                        candidate = candidate[len(region) - 1:]
                    truncated = True
                    break
            if not truncated:
                break
        # 边界消歧 2：候选以区域词结尾（如"深圳南山华北区店"），截断区域部分
        for region in region_words:
            if candidate.endswith(region + "区店") or candidate.endswith(region + "店"):
                idx = candidate.rfind(region)
                candidate = candidate[:idx]
                break
        if candidate and len(candidate) >= 3:  # 至少 3 字（"XX店"）
            entities.append(candidate)

    # 4. 品类实体（通用词过滤："品类/类别/分类"后接具体名称才算）
    category_match = re.search(r"([一-龥]{2,6})(品类|类别|分类)", question)
    if category_match:
        name = category_match.group(1)
        # 通用词过滤：名称本身是"各/每/该/此"等泛指词则跳过
        if name not in ("各", "每", "该", "此", "所有", "全部"):
            entities.append(name + category_match.group(2))

    # 5. SQL 中的表名（FROM/JOIN 后）
    table_matches = re.findall(r"(?:FROM|JOIN)\s+([a-zA-Z_][a-zA-Z0-9_]*)", sql, re.IGNORECASE)
    entities.extend(table_matches)

    # 去重保序
    seen = set()
    return [e for e in entities if e and not (e in seen or seen.add(e))]


def _bounded_append_turn(history: list[dict], turn: dict, max_turns: int) -> list[dict]:
    """A1：追加一轮到历史列表，超 max_turns 丢弃最旧（返回新列表）。"""
    new_history = history + [turn]
    if len(new_history) > max_turns:
        new_history = new_history[-max_turns:]
    return new_history


def _cache_key(question: str, role: str, datasource: str | None, user_context: dict | None = None, workspace: str | None = None, user_id: int | None = None) -> str:
    """缓存键包含完整权限与路由上下文，避免跨用户范围复用结果。

    user_id 必须入键：user_context 会被 _identity_scope_context 截成单值，
    授权多店/多区的用户之间会碰撞出相同键（跨用户范围泄漏）。"""
    import hashlib

    raw = json.dumps({
        "question": question,
        "role": role,
        "datasource": datasource,
        "user_context": user_context or {},
        "workspace": workspace,
        "user_id": user_id,
    }, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _server_identity(request: Request) -> dict:
    """从服务端会话取可信身份（role/user_id），不信任请求体自报的 role。"""
    claims = getattr(request.state, "admin", None) or {}
    if not claims.get("user_id"):
        raise HTTPException(401, "请先登录")
    return claims


def _identity_scope_context(user_id: int) -> dict:
    """过渡期：从授权存储取范围，构造 legacy user_context（单值）。

    阶段 B 的统一权限组件落地后，改为按 user_id 直接解析范围。
    """
    from src.user_scopes import resolve_scope
    scope = resolve_scope(user_id)
    ctx: dict = {}
    if scope["stores"]:
        ctx["store_id"] = scope["stores"][0]
    if scope["regions"]:
        ctx["region"] = scope["regions"][0]
    return ctx


def _apply_server_identity(req, request: Request) -> dict:
    """把服务端身份写入请求模型：后续代码用 req.role / req.user_context 时
    读到的都是服务端派生值，而非客户端自报值。"""
    claims = _server_identity(request)
    req.role = claims.get("role") or "business"
    req.user_context = _identity_scope_context(claims["user_id"]) if req.role == "business" else None
    return claims


def _audit_actor(request: Request | None) -> str:
    """取审计用的真实认证身份。

    role / user_context 来自请求体（单管理员架构下用于模拟角色查看效果），
    但审计必须记录**真实登录身份**，否则合规场景无法溯源到人。
    """
    if request is None:
        return "unknown"
    claims = getattr(request.state, "admin", None) or {}
    return str(claims.get("sub") or "unknown")


def record_audit(user: str, question: str, sql: str, row_count: int, role: str, datasource: str | None):
    """记录审计日志（P0-1 企业合规：每查询结构化日志）。"""
    audit_record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "user": user,
        "question": question,
        "sql": sql,
        "row_count": row_count,
        "role": role,
        "datasource": datasource,
    }
    _audit_store.append("audit", audit_record)


# ===== 生产验证：错误监控 + 性能指标 =====


def record_error(endpoint: str, error: str):
    """记录错误日志（SQLite 事件流，事务原子）。"""
    _audit_store.append("error", {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "endpoint": endpoint,
        "error": error,
    })


def record_perf(endpoint: str, duration_ms: float):
    """记录性能指标（SQLite 事件流；原 JSON 读改写全量在每请求路径上不可接受）。"""
    _audit_store.append("perf", {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "endpoint": endpoint,
        "duration_ms": round(duration_ms, 2),
    })



class ForecastRequest(BaseModel):
    question: str  # 问题（如"预测下个月销售额"）
    role: str = ROLE_ADMIN
    user_context: dict | None = None


@app.post("/forecast")
def forecast_endpoint(req: ForecastRequest, request: Request):
    """多模型预测（P4，对标 Zoho Zia）。

    从问题预测（如"预测下个月销售额"）→ 查历史数据 → 多模型预测。
    """
    from src.forecasting import forecast_from_question

    _apply_server_identity(req, request)
    config = load_config()
    if req.role not in (ROLE_ADMIN, "business", "management") or (req.role == "business" and not (req.user_context or {}).get("store_id") and not (req.user_context or {}).get("region")):
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="invalid role or missing business scope")
    result = forecast_from_question(req.question, config, role=req.role, user_context=req.user_context,
                                    user_id=_server_identity(request)["user_id"])
    return {"status": "ok", "result": result}


# ===== P5：What-if scenario analysis（对标 Zoho Zia） =====

class WhatIfRequest(BaseModel):
    baseline_value: float | None = None  # 基线值（如当前销售额 100000）；question 与本字段二选一
    question: str | None = None  # 可选：从真实查询取基线（如“总销售额是多少”），优先于 baseline_value
    scenarios: list[dict]  # 情景列表 [{"name": "乐观", "change_pct": 20}, ...]
    metric_name: str = "指标"  # 指标名
    role: str = ROLE_ADMIN  # 基线查询的角色视角（business 需 user_context，与 /ask、/forecast 同语义）
    user_context: dict | None = None


@app.post("/whatif")
def whatif_endpoint(req: WhatIfRequest, request: Request):
    """What-if 情景分析（P5，对标 Zoho Zia）。

    改变参数，探索不同未来的结果。基线来源：
    - 传 question：执行真实查询取首行首列（带权限过滤，与 /ask 同链路）
    - 否则用显式 baseline_value（用户自带假设值）
    """
    from src.whatif_analysis import scenario_report

    _apply_server_identity(req, request)
    baseline_value = req.baseline_value
    baseline_source = "manual"
    if req.role not in (ROLE_ADMIN, "business", "management") or (req.role == "business" and not (req.user_context or {}).get("store_id") and not (req.user_context or {}).get("region")):
        raise HTTPException(status_code=403, detail="invalid role or missing business scope")
    if req.question:
        from src.execution import execute_sql

        config = load_config()
        try:
            sql = generate_sql_with_knowledge(req.question, config)
            sql = enforce_scope(sql, _server_identity(request)["user_id"], config)
            results = execute_sql(sql, config)
        except Exception as exc:  # noqa: BLE001 — 查询失败返回明确错误而非静默用假基线
            raise HTTPException(400, f"基线查询失败：{exc}")
        if not results or list(results[0].values())[0] is None:
            raise HTTPException(400, "基线查询无数据，无法进行情景分析")
        try:
            baseline_value = float(list(results[0].values())[0])
        except (TypeError, ValueError):
            raise HTTPException(400, "基线查询结果不是数值，无法进行情景分析")
        baseline_source = "query"
        if req.metric_name == "指标":
            req.metric_name = req.question
    if baseline_value is None:
        raise HTTPException(400, "必须提供 question 或 baseline_value 之一")

    report = scenario_report(baseline_value, req.scenarios, req.metric_name)
    report["baseline_source"] = baseline_source
    return {"status": "ok", "report": report}


# ===== P0：Prometheus metrics（生产就绪） =====

@app.get("/metrics")
def metrics_endpoint():
    """Prometheus metrics 端点（P0 生产就绪）。

    Prometheus 抓取此端点收集指标。
    """
    from src.metrics import metrics_response
    from fastapi.responses import Response

    content, content_type = metrics_response()
    return Response(content=content, media_type=content_type)


def record_usage(question: str, sql: str, row_count: int, retry_count: int):
    """事务化记录使用统计（阶段 4.2）。"""
    _audit_store.append("usage", {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "question": question,
        "sql": sql,
        "row_count": row_count,
        "retry_count": retry_count,
    })


@app.post("/feedback")
def submit_feedback(req: FeedbackRequest):
    """提交反馈（点赞/点踩，阶段 4.2）。"""
    feedback_record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "question": req.question,
        "sql": req.sql,
        "feedback": req.feedback,
        "comment": req.comment,
    }
    _audit_store.append("feedback", feedback_record)
    # 反馈只生成候选建议，未经审核不会进入线上技能检索。
    from src.skill_learning import learn_from_feedback

    learn_result = learn_from_feedback(req.question, req.sql, req.feedback, req.comment or "")
    # 统一存储重构：feedback=like 时同时写 VQR 候选（负面信号→学"怎么答"，正面信号→沉淀"答对了"）
    vqr_result = None
    if req.feedback == "like":
        from src.verified_query_store import save_vqr
        # 获取当前语义模型版本
        from src.semantic_model import load_semantic_model, semantic_version
        model = load_semantic_model()
        model_version = semantic_version(model)
        # 生成 VQR 候选（status=candidate，需审核后才进入线上复用池）
        vqr_result = save_vqr(
            question=req.question,
            sql=req.sql,
            model_version=model_version,
            tags=["from_feedback", req.feedback],
            status="candidate",
        )

    # 学习闭环反馈层（Spotter「使用中学习」）：like 转正同题沉淀（含本次 candidate），
    # dislike reject 同题 VQR + 删样例 + 重建索引（防 few-shot 污染）。
    # 反馈闭环失败不阻断（反馈已入审计库，主返回不受影响）。
    loop_result = None
    try:
        from src.verified_query_store import list_vqrs, approve_vqr, reject_vqr, _normalize_question
        reviewer = "feedback"
        loop_result = {"vqr": "none", "sample_removed": False, "index_rebuilt": False}
        target = _normalize_question(req.question)
        same_q = [e for e in list_vqrs(limit=1000)
                  if _normalize_question(e.get("question", "")) == target]
        if req.feedback == "like":
            for entry in same_q:
                if entry.get("status") != "approved":
                    approve_vqr(entry["id"], reviewer=reviewer, verification="user like")
            loop_result["vqr"] = "approved" if same_q else "none"
        elif req.feedback == "dislike" and same_q:
            for entry in same_q:
                if entry.get("status") == "approved":
                    reject_vqr(entry["id"], reviewer=reviewer)
            loop_result["vqr"] = "rejected" if same_q else "none"
            # 删 samples.json 同题样例（防 few-shot 污染）+ 重建向量索引
            samples = json.loads(SAMPLES_PATH.read_text(encoding="utf-8"))
            kept = [s for s in samples if s.get("question") != req.question]
            if len(kept) != len(samples):
                SAMPLES_PATH.write_text(json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8")
                loop_result["sample_removed"] = True
                from src.vector_store import refresh_vector_index
                refresh_vector_index(load_config())
                loop_result["index_rebuilt"] = True
    except Exception as exc:  # noqa: BLE001 — 闭环失败不影响反馈记录
        logger.warning("feedback loop failed", extra={"extra_fields": {"error": str(exc)}})
        loop_result = {"error": str(exc)}

    return {
        "status": "ok",
        "message": "反馈已记录",
        "skill_learning": learn_result,
        "vqr_candidate": vqr_result,
        "learning_loop": loop_result,
    }


@app.get("/datasources")
def list_datasources_endpoint(claims: dict = Depends(_admin_claims)):
    config = load_config()
    configured = config.get("database", {}).get("datasources", {})
    items = [{"name": name, "enabled": True, "database": ds.get("database")} for name, ds in configured.items()]
    items.extend({"name": x["name"], "enabled": True, "database": x["config"]["database"]}
                 for x in _datasource_registry.list(include_disabled=False))
    return {"datasources": items}


@app.get("/datasets")
def get_datasets():
    """查看数据集目录（P1-5 企业治理：owner/描述/新鲜度）。"""
    config = load_config()
    datasets = config.get("datasets", {})
    return {"total": len(datasets), "datasets": datasets}


@app.get("/admin/audit")
def get_audit(limit: int = 100, claims: dict = Depends(_admin_claims)):
    """查看审计日志（P0-1 企业合规）。"""
    audit = _audit_store.list("audit", limit)
    return {"total": _audit_store.count("audit"), "logs": audit}


@app.get("/history")
def get_history(limit: int = 50):
    """查看查询历史（P0-3）。"""
    usage = _audit_store.list("usage", limit)
    return {"total": _audit_store.count("usage"), "history": usage}


@app.get("/stats")
def get_stats():
    """查看使用统计 + 反馈统计（阶段 4.2）。"""
    usage = _audit_store.list("usage", 10000)
    feedback = _audit_store.list("feedback", 10000)

    like_count = sum(1 for f in feedback if f["feedback"] == "like")
    dislike_count = sum(1 for f in feedback if f["feedback"] == "dislike")

    return {
        "total_queries": len(usage),
        "total_feedback": len(feedback),
        "like_count": like_count,
        "dislike_count": dislike_count,
        "satisfaction_rate": round(like_count / len(feedback), 4) if feedback else 0,
    }


# F9：多轮追问上下文存储在 SQLite（见 _load/_save_conversation_context），
# 旧的内存字典从未被写入，已删除。
# B1：分析步骤栈（conversation_id → [{question, sql, summary, timestamp}, ...]）
# 缺口 3 修复：持久化到 SQLite（data/canvas.sqlite3 step_stack 表），重启不丢失
_STEP_STACK_MAX_DEFAULT = 10


def _step_stack_max() -> int:
    """B1：步骤栈最大深度（config.yaml conversation.max_turns，默认 10）。"""
    try:
        from src.config import load_config
        cfg = load_config()
        return int(cfg.get("conversation", {}).get("max_turns", _STEP_STACK_MAX_DEFAULT))
    except Exception:  # noqa: BLE001
        return _STEP_STACK_MAX_DEFAULT


def _load_step_stack(conversation_id: str) -> list[dict]:
    """B1：从 SQLite 加载步骤栈（缺口 3：持久化）。"""
    import json
    try:
        with closing(_canvas_conn()) as conn:
            row = conn.execute(
                "SELECT stack FROM step_stack WHERE conversation_id = ?", (conversation_id,)
            ).fetchone()
            if row:
                return json.loads(row["stack"])
    except Exception:  # noqa: BLE001
        pass
    return []


def _save_step_stack(conversation_id: str, stack: list[dict]) -> None:
    """B1：保存步骤栈到 SQLite（缺口 3：持久化）。"""
    import json
    try:
        with closing(_canvas_conn()) as conn:
            conn.execute(
                "INSERT INTO step_stack (conversation_id, stack, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(conversation_id) DO UPDATE SET stack = excluded.stack, updated_at = excluded.updated_at",
                (conversation_id, json.dumps(stack, ensure_ascii=False), datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
    except Exception:  # noqa: BLE001
        pass


# Step 3.5：会话上下文持久化（复用 step_stack 模式，重启不丢失）
def _load_conversation_context(conversation_id: str) -> list[dict]:
    """Step 3.5：从 SQLite 加载会话上下文（多轮历史）。"""
    import json
    try:
        with closing(_canvas_conn()) as conn:
            row = conn.execute(
                "SELECT context FROM conversation_context WHERE conversation_id = ?", (conversation_id,)
            ).fetchone()
            if row:
                return json.loads(row["context"])
    except Exception:  # noqa: BLE001
        pass
    return []


def _save_conversation_context(conversation_id: str, context: list[dict]) -> None:
    """Step 3.5：保存会话上下文到 SQLite。"""
    import json
    try:
        with closing(_canvas_conn()) as conn:
            conn.execute(
                "INSERT INTO conversation_context (conversation_id, context, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(conversation_id) DO UPDATE SET context = excluded.context, updated_at = excluded.updated_at",
                (conversation_id, json.dumps(context, ensure_ascii=False), datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
    except Exception:  # noqa: BLE001
        pass


SAMPLES_PATH = Path(__file__).resolve().parent.parent / "knowledge" / "samples" / "samples.json"


def _auto_deposit_sample(question: str, sql: str, config: dict | None = None) -> None:
    """LLM 生成 SQL 执行成功后自动沉淀：samples.json 追加 + VQR approved + 重建向量索引。

    学习闭环：执行成功 ≠ 正确，先过语义校验（口径+时间）才沉淀，
    避免口径错的样例污染 few-shot；沉淀后重建向量索引，下次提问即可命中。
    沉淀失败不阻断主流程。
    """
    try:
        from src.sql_semantic_validation import validate_sql
        if validate_sql(sql, question):
            return  # 口径/时间校验未通过，不沉淀
    except Exception:  # noqa: BLE001 — 校验失败不阻断（降级为直接沉淀）
        pass
    try:
        samples_path = SAMPLES_PATH
        samples = json.loads(samples_path.read_text(encoding="utf-8"))
        if not any(s.get("question") == question for s in samples):
            samples.append({"question": question, "sql": sql, "explanation": "auto-deposited from /ask"})
            samples_path.write_text(json.dumps(samples, ensure_ascii=False, indent=2), encoding="utf-8")
            # 新样例写入后重建向量索引（指纹变化，下次提问命中新样例）
            if config is not None:
                try:
                    from src.vector_store import refresh_vector_index
                    refresh_vector_index(config)
                except Exception:  # noqa: BLE001 — 索引重建失败不阻断（启动时自动重建）
                    pass
    except Exception:  # noqa: BLE001 — 沉淀失败不阻断主流程
        pass
    try:
        from src.verified_query_store import save_vqr
        from src.semantic_model import load_semantic_model, semantic_version
        save_vqr(question=question, sql=sql, model_version=semantic_version(load_semantic_model()),
                 tags=["auto_deposit", "llm"], status="approved", confidence=0.9)
    except Exception:  # noqa: BLE001 — VQR 沉淀失败不阻断主流程
        pass


@app.post("/ask", response_model=AskResponse)
def ask(req: AskRequest, request: Request):
    """提问 → SQL 生成 → 权限过滤 → 执行 → 结果（阶段 1.2 + 1.3 + 1.4 + 2.x 串联）。"""
    _apply_server_identity(req, request)
    req.request_id = _request_id.get() or req.request_id or str(uuid.uuid4())
    actor = _audit_actor(request)
    request_started = time.perf_counter()
    config = load_config()
    datasource = req.datasource
    if req.workspace:
        ws = config.get("workspaces", {}).get(req.workspace)
        if not ws:
            raise HTTPException(404, "工作空间不存在")
        datasource = ws.get("datasource") or datasource
    req.datasource = datasource
    external = bool(datasource and datasource not in config["database"].get("datasources", {}))
    if external:
        registered = _datasource_config(datasource)
        allowed = _datasource_registry.allowed_tables(datasource)
        if not registered["enabled"] or not allowed:
            raise HTTPException(403, "数据源未启用或未授权表")
        config = {**config, "database": registered, "datasource_name": datasource, "allowed_tables": allowed}
        req.conversation_id = None
    elif datasource:
        from src.config import get_datasource
        config = {**config, "database": get_datasource(config, datasource), "datasource_name": datasource}
    cache_key = _cache_key(req.question, req.role, datasource, req.user_context, req.workspace,
                           user_id=_server_identity(request)["user_id"])
    clarification = None
    if not external and cache_key in _semantic_cache:
        cached = _semantic_cache[cache_key]
        # 治理 SQL 缓存需重新验证审批状态：指标撤销后缓存立即失效，
        # 回到重新生成路径（LLM 或重新治理）。
        if (cached.get("explanation") or {}).get("sql_source") == "governed":
            from src.governed_answer import try_governed_sql

            if try_governed_sql(req.question, datasource, config, user_id=_server_identity(request)["user_id"]) is None:
                _semantic_cache.pop(cache_key, None)
                cached = None
        # 缓存命中仍需重新检查授权上下文，避免未来缓存实现变更引入越权。
        if cached is not None:
            try:
                if req.role not in (ROLE_ADMIN, "business", "management"):
                    raise PermissionError("unknown role")
                if req.role == "business" and not (req.user_context or {}).get("store_id") and not (req.user_context or {}).get("region"):
                    raise PermissionError("business role requires store_id or region")
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            record_audit(user=actor, question=req.question, sql=cached.get("sql", ""), row_count=cached.get("row_count", 0), role=req.role, datasource=req.datasource)
            cached_response = dict(cached)
            cached_response["explanation"] = {**(cached_response.get("explanation") or {}), "request_id": req.request_id, "cache_hit": True, "timings_ms": {"total": round((time.perf_counter() - request_started) * 1000, 3)}}
            cached_response["report"] = _build_report(req.question, cached_response.get("sql", ""), cached_response.get("results", []), config, owner_user_id=_server_identity(request)["user_id"])
            _audit_store.append("request_trace", {"request_id": req.request_id, "question": req.question, "cache_hit": True, "total_ms": round((time.perf_counter() - request_started) * 1000, 3)})
            return AskResponse(**cached_response)

    try:
        # Fail closed before cache/query handling for invalid authorization context.
        if req.role not in (ROLE_ADMIN, "business", "management"):
            raise PermissionError("unknown role")
        if req.role == "business" and not (req.user_context or {}).get("store_id") and not (req.user_context or {}).get("region"):
            raise PermissionError("business role requires store_id or region")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    # 意图理解层：意图识别 + 可回答性判定（对标 nadeem4/nl2sql control-plane）
    from src.intent_understanding import understand_intent

    intent = {"answerable": True, "intent_type": "external"} if external else understand_intent(req.question, config)
    # answerable=false → 返回友好提示（换说法建议），不生成 SQL
    if not intent["answerable"]:
        suggestion = intent.get("suggestion") or "请换个说法试试，例如：'本月销售额是多少'"
        record_audit(user=actor, question=req.question, sql="", row_count=0, role=req.role, datasource=req.datasource)
        _audit_store.append("request_trace", {"request_id": req.request_id, "question": req.question, "answerable": False, "intent_ms": round((time.perf_counter() - request_started) * 1000, 3)})
        return AskResponse(
            question=req.question,
            sql="",
            results=[],
            row_count=0,
            retry_count=0,
            chart=None,
            caliber=None,
            search_tokens=[],
            suggestions=[],
            highlights=f"⚠️ 这个问题暂时无法回答（{intent['reason']}）。💡 {suggestion}",
            explanation={"request_id": req.request_id, "cache_hit": False, "timings_ms": {"intent": round((time.perf_counter() - request_started) * 1000, 3), "total": round((time.perf_counter() - request_started) * 1000, 3)}},
        )

    # C1/K2：澄清触发检测（显式模糊词 OR 缺少关键实体）→ 启动澄清状态机 + 返回澄清问题
    from src.clarification import detect_clarification_trigger
    from src.clarification_state import get_clarification_state_machine
    clarification_trigger = detect_clarification_trigger(req.question)
    clarification_info = None
    if clarification_trigger["triggered"] and req.conversation_id:
        sm = get_clarification_state_machine()
        # 中断恢复：已有 pending 澄清时不重复启动（用户回头回答）
        if not sm.is_pending(req.conversation_id):
            # Step 1.4 审计修复：状态机改同步（惰性超时），去掉 asyncio.run/create_task
            sm.start(req.conversation_id,
                     clarification_trigger["clarification_question"],
                     clarification_trigger["options"])
        state = sm.get_state(req.conversation_id) or {}
        clarification_info = {
            "triggered": True,
            "question": clarification_trigger["clarification_question"],
            "options": clarification_trigger["options"],
            "reason": clarification_trigger["reason"],
            "status": state.get("status", "pending"),
        }
        # C2：澄清问题作为系统消息嵌入对话流（结构化 JSON，前端渲染可点击选项；旧文本格式前端兼容）
        try:
            _save_conversation_message(req.conversation_id, "system", json.dumps({
                "clarify": {
                    "question": clarification_trigger["clarification_question"],
                    "options": clarification_trigger["options"],
                }
            }, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass

    # F9：多轮追问（A1：取 N 轮历史上下文）
    # Step 3.5：从 SQLite 加载会话上下文（持久化，重启不丢失）
    context = None
    if req.conversation_id:
        context = _load_conversation_context(req.conversation_id)
        if not context:
            context = None

    # A2：指代消解（代词 + 省略句 + 比较级；消解失败降级为原问题）
    resolved_question = req.question
    reference_actions = []
    if context:
        from src.coreference import resolve_reference
        resolved_question, reference_actions = resolve_reference(req.question, context)

    # A3：追问意图识别（显式 + 隐式；意图分类触发不同处理策略）
    from src.intent_understanding import detect_followup, classify_followup_intent
    is_followup = detect_followup(req.question)
    followup_intent = classify_followup_intent(req.question) if is_followup else None
    generation_started = time.perf_counter()

    # ===== 跨库查询检测与路由（Cross-Database Query Detection & Routing）=====
    # 检测问题是否涉及多个 datasource（通过语义模型匹配），是则路由到跨库执行器
    from src.cross_query import execute_cross_query, plan_cross_datasource_query

    cross_plan = plan_cross_datasource_query(req.question, config)
    if cross_plan.is_executable and len({s.datasource for s in cross_plan.steps}) > 1:
        # 跨库查询：分库聚合下推 + 应用层合并（按服务端用户身份施加范围过滤）
        try:
            cross_result = execute_cross_query(req.question, config, role=req.role, user_context=req.user_context,
                                               user_id=_server_identity(request)["user_id"])
        except Exception as exc:  # noqa: BLE001 — 权限拒绝等：返回结构化提示，不冒泡 500
            from src.permissions import PermissionError as _PermErr
            if isinstance(exc, _PermErr):
                record_audit(user=actor, question=req.question, sql="", row_count=0, role=req.role, datasource=req.datasource)
                return AskResponse(
                    question=req.question, sql="", results=[], row_count=0, retry_count=0,
                    chart=None, caliber=None, search_tokens=[], suggestions=[],
                    highlights=f"⚠️ 该查询涉及未声明范围列的数据表，无法为您的角色执行。",
                    explanation={"request_id": req.request_id, "cache_hit": False, "permission_denied": True},
                )
            raise
        if cross_result["status"] == "ok":
            # 跨库查询成功：返回合并结果（简化响应，复用 AskResponse 结构）
            merged = cross_result["merged"]
            merged = apply_column_permission(merged, role=req.role, sql=None, dialect=config["database"].get("db_type", "mysql"))
            record_audit(user=actor, question=req.question, sql="CROSS_DB", row_count=len(merged), role=req.role, datasource="cross")
            _audit_store.append("request_trace", {"request_id": req.request_id, "question": req.question, "cross_database": True, "total_ms": round((time.perf_counter() - request_started) * 1000, 3)})
            return AskResponse(
                question=req.question,
                sql="CROSS_DB_QUERY",  # 跨库查询无单一 SQL
                results=merged,
                row_count=len(merged),
                retry_count=0,
                chart=None,
                caliber=None,
                search_tokens=[],
                suggestions=[],
                highlights=f"跨库组合查询：涉及 {len(cross_result['plan']['steps'])} 个数据源",
                explanation={"request_id": req.request_id, "cache_hit": False, "cross_database": True, "plan": cross_result["plan"]},
            )
        # 跨库查询失败：回退到单库路径（不阻断）

    # VQR 精确匹配（最高优先级：已验证 SQL 直接复用，审计修复 Step 1.2）
    from src.verified_query_retrieval import retrieve_verified_query
    vqr_hit = retrieve_verified_query(resolved_question, config)

    # 分级放量：VQR 精确命中 → 治理链路 → LLM 生成
    # 运行时语义门禁：语义模型与真实库 schema 不符（blocked）时，
    # 治理链路（基于语义模型编译）不得出 SQL——自动降级为 LLM+真实 schema 路径，
    # 并在 explanation 中显式暴露 verdict，让"规则失效"立刻可见而非静默出错。
    from src.governed_answer import try_governed_sql
    from src.semantic_health import runtime_semantic_health

    semantic_verdict = "unknown"
    try:
        semantic_verdict = runtime_semantic_health(datasource, config).get("verdict", "unknown")
    except Exception:  # noqa: BLE001 — 门禁故障不阻断服务。
        pass
    semantic_blocked = semantic_verdict == "blocked"

    if vqr_hit:
        # VQR 精确命中：已验证 SQL 直接复用（confidence=1.0）
        sql = vqr_hit["sql"]
        sql_source = "verified"
    else:
        # A2：指代消解后的问题用于 SQL 生成（消解失败降级为原问题）
        governed = None if semantic_blocked else try_governed_sql(resolved_question, datasource, config, conversation_context=context, user_id=_server_identity(request)["user_id"])
        if governed:
            sql = governed["sql"]
            sql_source = "governed"
        else:
            # 语义规划链路（SMQ）：LLM 推理语义层 → recipe → 编译 SQL，
            # 比直接面对物理 schema 更稳（Semantic-Layer-Mediated Agent 依据）。
            from src.semantic_plan import try_semantic_plan_sql
            planned = None if semantic_blocked else try_semantic_plan_sql(resolved_question, datasource, config, user_id=_server_identity(request)["user_id"])
            if planned:
                sql = planned["sql"]
                sql_source = "semantic_plan"
            else:
                sql = generate_sql_with_knowledge(resolved_question, config, context=context)
                sql_source = "llm"
    # 文章启示吸收 Phase 3：语义校验（拦截「能跑但错」）——仅 LLM 路径。
    # governed/verified 是确定性生成（口径/时间已由 compiler/VQR 处理），无需再校验。
    # 高精度：只强信号（口径/时间）命中才触发；只重生成一次（R3=B，无循环）。
    # 鲁棒：校验/重生成失败不阻断主流程（try/except 兑底到原 SQL）。
    if sql_source == "llm":
        try:
            from src.sql_semantic_validation import validate_sql
            _findings = validate_sql(sql, resolved_question)
            if _findings:
                from src.sql_generation import regenerate_sql_with_error
                _feedback = "；".join(str(f.get("message", "")) for f in _findings if f.get("message"))
                if _feedback:
                    sql = regenerate_sql_with_error(sql, _feedback, resolved_question, config)
        except Exception:  # noqa: BLE001 — 校验/重生成失败不阻断主流程
            pass
    # Step 2.3：governed 覆盖率可观测
    SQL_SOURCE_TOTAL.labels(source=sql_source).inc()
    generation_ms = (time.perf_counter() - generation_started) * 1000
    execution_started = time.perf_counter()
    try:
        if sql_source == "governed":
            # 治理 SQL 已在编译时注入范围谓词，不再二次过滤（外层 WHERE 注入会破坏 CTE 语义）。
            _transform = lambda candidate: candidate
        else:
            _transform = lambda candidate: enforce_scope(candidate, _server_identity(request)["user_id"], config, datasource=datasource)
        results, final_sql, retry_count = execute_with_retry(
            sql, config, req.question,
            sql_transform=_transform,
        )
    except Exception as exc:  # noqa: BLE001
        # 执行失败不得冒泡成 500：返回结构化提示 + 留痕，让用户知道发生了什么。
        execution_ms = (time.perf_counter() - execution_started) * 1000
        error_type = type(exc).__name__
        logger.warning(
            "query execution failed",
            extra={"extra_fields": {"error_type": error_type, "sql": sql[:200], "datasource": datasource, "request_id": req.request_id}},
        )
        record_audit(user=actor, question=req.question, sql=sql, row_count=0, role=req.role, datasource=req.datasource)
        _audit_store.append("request_trace", {
            "request_id": req.request_id, "question": req.question, "failed": True,
            "error_type": error_type,
            "generation_ms": round(generation_ms, 3),
            "total_ms": round((time.perf_counter() - request_started) * 1000, 3),
        })
        try:
            from src.metrics import record_sql_execution
            record_sql_execution("error")
        except Exception:
            pass
        return AskResponse(
            question=req.question,
            sql=sql,
            results=[],
            row_count=0,
            retry_count=0,
            chart=None,
            caliber=None,
            search_tokens=[],
            suggestions=[],
            highlights=f"⚠️ 查询未能执行（{error_type}）。可能原因：问题涉及的表或字段不在当前数据源，或数据库连接/权限异常。💡 请确认数据源是否正确，或换个说法重试。",
            explanation={
                "request_id": req.request_id,
                "cache_hit": False,
                "error_type": error_type,
                "sql_source": sql_source,
                "timings_ms": {"generation": round(generation_ms, 3), "execution": round(execution_ms, 3), "total": round((time.perf_counter() - request_started) * 1000, 3)},
            },
        )
    execution_ms = (time.perf_counter() - execution_started) * 1000
    # 自动沉淀：LLM 生成 SQL 执行成功 → 沉淀为样例 + VQR candidate（外部数据源不沉淀）
    if sql_source == "llm" and not external:
        _auto_deposit_sample(req.question, final_sql, config)
    # F6：列级权限（按角色脱敏敏感字段；传 SQL 做别名溯源，SELECT phone AS contact 也会脱敏）
    results = apply_column_permission(results, role=req.role, sql=final_sql, dialect=config["database"].get("db_type", "mysql"))
    # 结构化查询轨迹：记录生成、执行与语义/策略版本元数据。
    try:
        from src.reasoning_trace import record_trace
        from src.semantic_model import load_semantic_model, semantic_version
        model = load_semantic_model()
        record_trace(req.question, [
            {"step": "intent", "result": intent, "evidence": {"question": req.question}},
            {"step": "sql_generation", "result": {"sql": final_sql, "sql_source": sql_source}, "evidence": {"role": req.role}},
            {"step": "execution", "result": {"row_count": len(results), "retry_count": retry_count}, "evidence": {"datasource": datasource}},
        ], metadata={"semantic_version": semantic_version(model), "sql_policy": "readonly-v1", "sql_source": sql_source, "role": req.role, "datasource": datasource, "request_id": req.request_id, "generation_ms": round(generation_ms, 3), "execution_ms": round(execution_ms, 3), "total_elapsed_ms": round((time.perf_counter() - request_started) * 1000, 3)})
    except Exception as exc:  # noqa: BLE001
        logger.warning("query trace recording failed", extra={"extra_fields": {"error": str(exc)}})
    # F9：更新上下文（A1：追加本轮到 N 轮历史，含摘要+实体，有界防泄漏）
    if req.conversation_id:
        max_turns = _conversation_max_turns()
        # 复用 Step 3.5 已加载的持久化历史（旧代码读从未写入的内存字典，恒为空 →
        # 每轮把 SQLite 历史覆盖成只剩当前轮，多轮记忆失效）。
        history = context or []
        turn = {
            "question": req.question,
            "sql": final_sql,
            "summary": _extract_result_summary(results),
            "entities": _extract_entities(req.question, final_sql),
            "timestamp": time.time(),
        }
        new_history = _bounded_append_turn(history, turn, max_turns)
        # Step 3.5：保存会话上下文到 SQLite（持久化，重启不丢失；去掉内存有界逐出逻辑）
        _save_conversation_context(req.conversation_id, new_history)
    # 阶段 4.2：记录使用统计
    record_usage(req.question, final_sql, len(results), retry_count)
    # P0-1：记录审计日志（企业合规）
    record_audit(user=actor, question=req.question, sql=final_sql, row_count=len(results), role=req.role, datasource=req.datasource)
    # 阶段 2.2：图表推荐（A1 改进：传入问题文本支持 H2 意图映射）
    chart = recommend_chart(results, question=req.question)
    # 阶段 2.3：口径展示
    caliber = {"tables": [], "calibers": []} if external else extract_caliber_info(final_sql)
    # P0 商业级功能：生成洞察（搜索令牌 + 引导式追问 + AI Highlights）
    from src.sql_generation import generate_insights

    insights = {} if external else generate_insights(req.question, final_sql, results, config)
    from src.clarification import build_answer_explanation, parse_query_assumptions
    from src.semantic_model import load_semantic_model, semantic_version
    semantic_model = load_semantic_model()
    explanation = {"source": datasource, "sql": final_sql, "semantic_version": "外部库（未配置业务口径）"} if external else build_answer_explanation(
        req.question, final_sql, caliber,
        parse_query_assumptions(req.question), semantic_version(semantic_model),
    )
    # B1：分析步骤追踪（push 当前步骤到栈；回退标志 = 栈非空）
    step_back_available = False
    previous_step = None
    if req.conversation_id:
        # B1 缺口 3：从 SQLite 加载步骤栈（持久化，重启不丢失）
        stack = _load_step_stack(req.conversation_id)
        if stack:
            step_back_available = True
            last = stack[-1]
            previous_step = {"question": last.get("question"), "sql": last.get("sql"), "summary": last.get("summary")}
        # push 当前步骤（超深度丢弃最旧）
        max_depth = _step_stack_max()
        new_stack = stack + [{"question": req.question, "sql": final_sql, "summary": _extract_result_summary(results), "timestamp": time.time()}]
        if len(new_stack) > max_depth:
            new_stack = new_stack[-max_depth:]
        _save_step_stack(req.conversation_id, new_stack)

    # 聚合被行数上限截断 → 明确告诉用户数字是部分合计（审计修复：不再静默）
    clamp_warning = "⚠️ 聚合结果超过行数上限，已截断：以下数字为部分合计，总和偏小。" if last_aggregate_clamp() else ""

    response = AskResponse(
        question=req.question,
        sql=final_sql,
        results=results,
        row_count=len(results),
        retry_count=retry_count,
        chart=chart,
        caliber=caliber,
        search_tokens=insights.get("search_tokens", []),
        suggestions=insights.get("suggestions", []),
        highlights=((insights.get("highlights", "") + "\n" + clamp_warning) if clamp_warning else insights.get("highlights", "")),
        report=_build_report(req.question, final_sql, results, config, owner_user_id=_server_identity(request)["user_id"]),
        # A2/A3：多轮对话增强
        resolved_question=resolved_question if resolved_question != req.question else None,
        reference_actions=reference_actions,
        is_followup=is_followup,
        followup_intent=followup_intent,
        # B1：分析步骤追踪
        step_back_available=step_back_available,
        previous_step=previous_step,
        # C1：澄清信息
        clarification=clarification_info,
        explanation={**explanation, "sql_source": sql_source, "verified_id": vqr_hit["verified_id"] if vqr_hit else None, "intent_degraded": intent.get("intent_degraded", False), "semantic_verdict": semantic_verdict, "request_id": req.request_id, "retry_count": retry_count, "timings_ms": {"generation": round(generation_ms, 3), "execution": round(execution_ms, 3), "total": round((time.perf_counter() - request_started) * 1000, 3)}},
    )
    # C2：对话历史持久化（放在 highlights 生成之后，JSON 带回答文本；旧纯文本消息由前端 fallback 兼容）
    if req.conversation_id:
        try:
            _save_conversation_message(req.conversation_id, "user", req.question)
            _save_conversation_message(req.conversation_id, "assistant", json.dumps({
                "sql": final_sql,
                "results": (results or [])[:5],
                "row_count": len(results or []),
                "highlights": response.highlights,
            }, ensure_ascii=False, default=str))
        except Exception as exc:  # noqa: BLE001
            logger.warning("conversation persistence failed", extra={"extra_fields": {"error": str(exc)}})
    # P0-2：缓存结果（语义缓存，相同问题减少 oMLX 调用）
    cache_payload = response.model_dump()
    if not external:
        _bounded_put(_semantic_cache, cache_key, cache_payload, _CACHE_MAX_SIZE)
    _audit_store.append("request_trace", {"request_id": req.request_id, "question": req.question, "cache_hit": False, "answerable": True, "generation_ms": round(generation_ms, 3), "execution_ms": round(execution_ms, 3), "total_ms": round((time.perf_counter() - request_started) * 1000, 3)})
    return response


@app.post("/ask/clarify-answer")
def ask_clarify_answer(payload: dict, claims: dict = Depends(_admin_claims)):
    """Step 1.4：澄清回答端点（审计修复：旧版 sm.answer() 零调用→状态机死链）。"""
    from src.clarification_state import get_clarification_state_machine

    conversation_id = str(payload.get("conversation_id", "")).strip()
    answer = str(payload.get("answer", "")).strip()
    if not conversation_id or not answer:
        raise HTTPException(400, "缺少 conversation_id 或 answer")

    sm = get_clarification_state_machine()
    state = sm.answer(conversation_id, answer)
    if state is None:
        return JSONResponse({"status": "error", "message": "无活跃澄清流程或已超时"}, status_code=404)

    _audit_store.append("clarification_answer", {"conversation_id": conversation_id, "answer": answer,
                                                   "clarification_status": state.get("status")})
    return {"status": "ok", "conversation_id": conversation_id, "answer": answer,
            "clarification_status": state.get("status")}


@app.post("/ask/step-back")
def ask_step_back(payload: dict, claims: dict = Depends(_admin_claims)):
    """B1：回退上一步（pop 步骤栈，返回上一步数据）。"""
    conversation_id = str(payload.get("conversation_id", "")).strip()
    if not conversation_id:
        raise HTTPException(400, "缺少 conversation_id")
    # B1 缺口 3：从 SQLite 加载步骤栈（持久化）
    stack = _load_step_stack(conversation_id)
    if not stack:
        return {"status": "ok", "step_back_available": False, "previous_step": None,
                "message": "无步骤可回退"}
    # pop 当前步骤，返回新的栈顶作为"上一步"
    stack.pop()
    if stack:
        _save_step_stack(conversation_id, stack)
        last = stack[-1]
        return {"status": "ok", "step_back_available": True,
                "previous_step": {"question": last.get("question"), "sql": last.get("sql"), "summary": last.get("summary")}}
    # 栈空：删除记录
    try:
        with closing(_canvas_conn()) as conn:
            conn.execute("DELETE FROM step_stack WHERE conversation_id = ?", (conversation_id,))
            conn.commit()
    except Exception:  # noqa: BLE001
        pass
    return {"status": "ok", "step_back_available": False, "previous_step": None,
            "message": "已回退到初始状态"}


@app.post("/ask-multi", response_model=AskMultiResponse)
def ask_multi(req: AskRequest, request: Request):
    """多步推理（A1，对标 ThoughtSpot Spotter 3）。

    复杂问题分解 → 多步查询 → 汇总。
    例："对比华北和华东的销售额" → Step1: 查华北，Step2: 查华东，Step3: 对比
    """
    _apply_server_identity(req, request)
    if req.datasource or req.workspace:
        raise HTTPException(400, "多步查询尚不支持指定数据源，请使用 /ask")
    from src.sql_generation import generate_sql_multi_step, aggregate_multi_step_results

    if req.role not in (ROLE_ADMIN, "business", "management"):
        raise HTTPException(403, "unknown role")
    if req.role == "business" and not (req.user_context or {}).get("store_id") and not (req.user_context or {}).get("region"):
        raise HTTPException(403, "business role requires store_id or region")
    actor = _audit_actor(request)
    config = load_config()
    multi_step = generate_sql_multi_step(req.question, config)
    # 执行每步
    steps_results = []
    for step in multi_step["steps"]:
        results, final_sql, retry_count = execute_with_retry(
            step["sql"], config, step["question"],
            sql_transform=lambda candidate: enforce_scope(candidate, _server_identity(request)["user_id"], config),
        )
        results = apply_column_permission(results, role=req.role, sql=final_sql, dialect=config["database"].get("db_type", "mysql"))
        steps_results.append(AskMultiStep(
            step=step["step"],
            question=step["question"],
            sql=final_sql,
            results=results,
            purpose=step.get("purpose", ""),
        ))
    # Step 3.3：确定性汇总（替代 LLM 自由文本）
    steps_results_dict = [
        {"step": s.step, "question": s.question, "results": s.results}
        for s in steps_results
    ]
    deterministic_analysis = aggregate_multi_step_results(req.question, steps_results_dict)

    # 企业合规：多步查询同样要进审计（此前完全缺失，无法溯源）
    record_audit(
        user=actor,
        question=req.question,
        sql="; ".join(s.sql for s in steps_results),
        row_count=sum(len(s.results) for s in steps_results),
        role=req.role,
        datasource=None,
    )
    return AskMultiResponse(
        question=req.question,
        is_complex=multi_step["is_complex"],
        steps=steps_results,
        final_analysis=deterministic_analysis,  # Step 3.3：确定性汇总
    )


# ===== A2：主动监控（对标 Sigma Agents） =====

class MonitorCreateRequest(BaseModel):
    name: str
    question: str
    threshold_type: str  # gt / lt / pct_change（白名单校验在 create_monitor，未知类型告警永不触发）
    threshold_value: float
    owner: str = ""
    role: str = ROLE_ADMIN
    user_context: dict | None = None
    interval_minutes: float = 60


@app.post("/monitor/create")
def monitor_create(req: MonitorCreateRequest, request: Request):
    """创建监控规则（A2 主动监控）。"""
    from src.monitoring import create_monitor

    claims = _server_identity(request)
    if claims.get("role") not in (ROLE_ADMIN, "business", "management"):
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="invalid role")
    try:
        monitor = create_monitor(
            name=req.name,
            question=req.question,
            threshold_type=req.threshold_type,
            threshold_value=req.threshold_value,
            owner=claims.get("sub", ""),
            role=claims.get("role", "admin"),
            user_context=None,
            interval_minutes=req.interval_minutes,
            creator_id=claims.get("user_id"),
        )
    except ValueError as exc:
        from fastapi import HTTPException
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"status": "ok", "monitor": monitor}


@app.get("/monitor/list")
def monitor_list():
    """列出监控规则（A2）。"""
    from src.monitoring import list_monitors

    monitors = list_monitors()
    return {"total": len(monitors), "monitors": monitors}


@app.post("/monitor/check")
def monitor_check(force: bool = False):
    """检查所有监控规则（A2，定时任务或手动触发）。

    force=True 跳过冷却立即检查（手动触发）；调度器走默认冷却，避免双触发重复告警。
    """
    from src.monitoring import check_all_monitors

    config = load_config()
    results = check_all_monitors(config, force=force)
    alert_count = sum(1 for r in results if r.get("status") == "alert")
    return {"total": len(results), "alert_count": alert_count, "results": results}


@app.get("/monitor/alerts")
def monitor_alerts(limit: int = 50):
    """列出告警（A2）。"""
    from src.monitoring import list_alerts

    alerts = list_alerts(limit=limit)
    return {"total": len(alerts), "alerts": alerts}


# ===== A4：KPI 下钻（对标 ThoughtSpot） =====

class DrillRequest(BaseModel):
    kpi_question: str  # KPI 问题（如"总销售额是多少"）
    limit: int = 20  # 明细行数
    role: str = ROLE_ADMIN
    user_context: dict | None = None

@app.post("/drill")
def drill(req: DrillRequest, request: Request):
    """KPI 下钻（A4，对标 ThoughtSpot）。

    从 KPI 下钻到行级（如"总销售额" → 订单明细）。
    文章启示吸收 Phase 2.1：声明了 hierarchy 时推导下一钻取层级（确定性，
    不再靠 LLM 猜层级）；无 hierarchy 回退「KPI → 明细」LLM 路径（兑底，不退化）。
    """
    _apply_server_identity(req, request)
    config = load_config()
    if req.role not in (ROLE_ADMIN, "business", "management") or (req.role == "business" and not (req.user_context or {}).get("store_id") and not (req.user_context or {}).get("region")):
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="invalid role or missing business scope")
    limit = max(1, min(req.limit, 1000))
    drill_question = f"{req.kpi_question} 的明细（列出前 {limit} 行）"
    drill_level = None
    # 文章启示吸收 Phase 2.1：hierarchy 推导（泛化：读自 dimension.hierarchy 声明；
    # 鲁棒：推导失败回退默认 drill 问题，不阻断主流程）。
    try:
        from src.knowledge_retrieval import load_semantic_layer
        from src.query_plan import build_query_plan, derive_drill_level
        _model = load_semantic_layer(datasource=None)
        if _model and _model.get("status") != "missing":
            _plan = build_query_plan(req.kpi_question, model=_model)
            for _dim in _plan.get("dimensions", []):
                _next = derive_drill_level(_dim.get("name", ""), _model)
                if _next:
                    _next_dim = next((d for d in _model.get("dimensions", []) if d.get("name") == _next), {})
                    _next_display = _next_dim.get("display_name") or _next
                    drill_question = f"{req.kpi_question} 按{_next_display}细分（列出前 {limit} 行）"
                    drill_level = {"from": _dim.get("name"), "to": _next}
                    break
    except Exception:  # noqa: BLE001 — 层级推导失败回退默认 drill（不阻断）
        pass
    sql = generate_sql_with_knowledge(drill_question, config)
    results, final_sql, retry_count = execute_with_retry(
        sql, config, drill_question,
        sql_transform=lambda candidate: enforce_scope(candidate, _server_identity(request)["user_id"], config),
    )
    results = apply_column_permission(results, role=req.role, sql=final_sql, dialect=config["database"].get("db_type", "mysql"))
    return {
        "kpi_question": req.kpi_question,
        "drill_question": drill_question,
        "drill_level": drill_level,  # 文章启示吸收 Phase 2.1：层级推导结果（None = 回退明细）
        "sql": final_sql,
        "results": results,
        "row_count": len(results),
    }


# ===== A5：行动触发（对标 Looker BI Agents / Sigma） =====

class ActionTriggerRequest(BaseModel):
    action_type: str  # notify / approve / writeback
    question: str
    sql: str
    results: list[dict]
    target: str = ""
    reason: str = ""


@app.post("/actions/trigger")
def actions_trigger(req: ActionTriggerRequest, request: Request):
    """触发行动（A5，从对话到行动）。"""
    from src.actions import trigger_action

    claims = _server_identity(request)
    action = trigger_action(
        action_type=req.action_type,
        question=req.question,
        sql=req.sql,
        results=req.results,
        target=req.target,
        reason=req.reason,
        user_id=claims.get("user_id"),
        username=claims.get("sub", ""),
    )
    return {"status": "ok", "action": action}


@app.get("/actions/list")
def actions_list(limit: int = 50):
    """列出行动（A5）。"""
    from src.actions import list_actions

    actions = list_actions(limit=limit)
    return {"total": len(actions), "actions": actions}


# ===== A3：仪表盘生成 agent（对标 ThoughtSpot SpotterViz） =====

class GenerateDashboardRequest(BaseModel):
    topic: str  # 仪表盘主题（如"销售分析仪表盘"）


@app.post("/generate-dashboard")
def generate_dashboard(req: GenerateDashboardRequest):
    """AI 生成仪表盘（A3，对标 ThoughtSpot SpotterViz）。

    topic → LLM 生成仪表盘配置（cards：图表 + 指标卡）。
    """
    from src.sql_generation import call_omlx, parse_llm_json

    config = load_config()
    prompt = f"""为以下主题生成一个仪表盘配置。

## 主题
{req.topic}

## 要求
1. 生成 4-6 个卡片（指标卡 + 图表）
2. 每个卡片：type（line/bar/pie/table/metric）+ title + question（数据查询，自然语言）
3. 返回 JSON 格式（不要 markdown 代码块，不要多余文字）：
{{
  "title": "仪表盘标题",
  "cards": [
    {{"type": "metric", "title": "总销售额", "question": "总销售额是多少"}},
    {{"type": "line", "title": "月度销售趋势", "question": "每个月的销售额"}},
    {{"type": "bar", "title": "各门店销售额", "question": "各门店的销售额"}},
    {{"type": "pie", "title": "订单状态分布", "question": "各状态的订单数"}}
  ]
}}"""
    try:
        response = call_omlx(prompt, config)
        dashboard = parse_llm_json(response)
        return {"status": "ok", "dashboard": dashboard}
    except Exception as e:  # noqa: BLE001
        # 失败降级（返回默认仪表盘配置）
        return {
            "status": "fallback",
            "dashboard": {
                "title": req.topic,
                "cards": [
                    {"type": "metric", "title": "总销售额", "question": "总销售额是多少"},
                    {"type": "line", "title": "月度销售趋势", "question": "每个月的销售额"},
                    {"type": "bar", "title": "各门店销售额", "question": "各门店的销售额"},
                    {"type": "pie", "title": "订单状态分布", "question": "各状态的订单数"},
                ],
            },
            "message": str(e),
        }


@app.get("/health")
def health():
    """健康检查（增强：version/deps 状态，生产验证）。"""
    deps = {}
    try:
        config = load_config()
        # MySQL 检查
        import pymysql
        db = config["database"]
        conn = pymysql.connect(
            host=db["host"], port=db["port"], user=db["user"],
            password=db["password"], database=db["database"],
        )
        conn.close()
        deps["mysql"] = "ok"
    except Exception:  # noqa: BLE001
        deps["mysql"] = "error"

    try:
        # oMLX 检查
        import requests
        omlx = config["omlx"]
        resp = requests.get(
            f"{omlx['base_url']}/models",
            headers={"Authorization": f"Bearer {omlx['api_key']}"},
            timeout=5,
        )
        deps["omlx"] = "ok" if resp.status_code == 200 else "error"
    except Exception:  # noqa: BLE001
        deps["omlx"] = "error"

    return {"status": "ok", "version": APP_VERSION, "deps": deps}


@app.get("/")
def index():
    """返回前端页面。"""
    return FileResponse(_STATIC_DIR / "index.html")


@app.get("/reports/{report_id}")
def report_view(report_id: str, layout: str | None = None, claims: dict = Depends(_admin_claims)):
    with _report_jobs_lock: job = _report_jobs.get(report_id)
    if not job: raise HTTPException(404, '报表已过期，请重新查询')
    _require_report_owner(job, claims)
    if layout and layout not in job['views']: raise HTTPException(400, '当前结果不支持该布局')
    view = job['views'].get(layout, job['view']) if layout else job['view']
    return {'report': {k: job[k] for k in ('id','status','source','layouts')} | {'view': view}}


def _require_report_owner(job: dict, claims: dict) -> None:
    """报表归属校验：admin/management 的 rows 未脱敏，任意登录者不得凭 id 拉走他人报表。

    owner 为 None（旧会话/无身份）时保持旧行为不拦截。用 404 不暴露报表存在性。
    """
    owner = job.get('owner')
    if owner is not None and owner != claims.get('user_id'):
        raise HTTPException(404, '报表已过期，请重新查询')


@app.get("/reports/{report_id}/export")
def report_export(report_id: str, layout: str | None = None, format: str = 'xlsx', claims: dict = Depends(_admin_claims)): 
    with _report_jobs_lock: job = _report_jobs.get(report_id)
    if not job: raise HTTPException(404, '报表已过期，请重新查询')
    _require_report_owner(job, claims)
    from fastapi.responses import Response
    from src.report_export import export_xlsx, export_csv
    if format == 'csv': data, media, filename = export_csv(job['rows']), 'text/csv; charset=utf-8', 'query-results.csv'
    elif format == 'xlsx': data, media, filename = export_xlsx(job['views'].get(layout or '', job['view'])), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'query-report.xlsx'
    else: raise HTTPException(400, 'format 仅支持 xlsx 或 csv')
    return Response(data, media_type=media, headers={'Content-Disposition': f'attachment; filename="{filename}"'})


@app.get("/admin")
def admin_page():
    return FileResponse(_STATIC_DIR / "admin.html")


@app.get("/canvas")
def canvas():
    """返回 Canvas 仪表盘页面（F7）。"""
    return FileResponse(_STATIC_DIR / "canvas.html")


@app.get("/users")
def users_page():
    """人员维护独立页面（与数据库管理页分离，仅系统管理员可操作）。"""
    return FileResponse(_STATIC_DIR / "users.html")


@app.get("/login")
def login_page():
    """登录入口：所有角色登录后进入主检索界面。"""
    return FileResponse(_STATIC_DIR / "login.html")





