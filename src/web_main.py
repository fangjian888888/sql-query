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
from src.execution import execute_with_retry
from src.permissions import ROLE_ADMIN, apply_column_permission, apply_permission
from src.sql_generation import generate_sql_with_knowledge
from src.logging_config import setup_logging

# P0：结构化日志（JSON 格式，用于日志聚合）
# 单一版本源：启动日志与 /health 均引用此常量，避免两处各写一份导致漂移
APP_VERSION = "3.0.0"

logger = setup_logging(level="INFO", service_name="sql-query")
logger.info("sql-query web service starting", extra={"extra_fields": {"version": APP_VERSION}})

app = FastAPI(title="sql-query", description="智能问数：自然语言 → SQL → 结果")

_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
_report_jobs: dict[str, dict] = {}
_report_jobs_lock = threading.Lock()


def _build_report(question: str, sql: str, results: list[dict], config: dict) -> dict:
    from src.result_profiler import profile_results
    from src.report_planner import rule_plan, llm_plan
    from src.report_transform import transform
    from src.report_validator import compatible
    profile = profile_results(results, sql)
    plan = rule_plan(question, profile)
    views = compatible(results, profile, plan)
    report_id = uuid.uuid4().hex
    job = {'id': report_id, 'status': 'pending', 'source': 'rules', 'view': views.get(plan['layout'], transform(results, profile, plan)), 'layouts': list(views), 'views': views, 'question': question, 'profile': profile, 'rows': results}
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

_request_id = contextvars.ContextVar("request_id", default="")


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
            if path in {"/", "/admin", "/health", "/auth/login", "/auth/me", "/canvas", "/metrics", "/datasources"} or path.startswith("/static/"):
                response = await call_next(request)
            else:
                try:
                    request.state.admin = _admin_claims(request)
                except HTTPException as exc:
                    response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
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
        from src.vector_store import refresh_vector_index

        config = load_config()
        published = refresh_vector_index(config)
        print(f"✅ F3 向量索引已发布：{published}")
    except Exception as e:  # noqa: BLE001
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
        # 监控调度器（monitoring.scheduler.enabled=false 可关闭）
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

_audit_store = AuditStore()

from src.auth_routes import admin_claims as _admin_claims, router as auth_router
from src.datasource_registry import DatasourceRegistry
app.include_router(auth_router)
_datasource_registry = DatasourceRegistry()


def _configured_sources():
    from src.config import get_datasource
    config = load_config()
    db = config["database"]
    return {"default": db, **{name: get_datasource(config, name)
                             for name in db.get("datasources", {}) if name != "default"}}


def _require_registry(name):
    if name in _configured_sources():
        raise HTTPException(403, "此数据源由 config.yaml 管理，页面只读")


def _datasource_config(name: str) -> dict:
    configured = _configured_sources()
    if name in configured:
        return {**configured[name], "enabled": True}
    try:
        stored = _datasource_registry.get(name)
    except RuntimeError as exc:
        raise HTTPException(503, "无法读取数据源凭据，请检查部署密钥") from exc
    if not stored:
        raise HTTPException(404, "数据源不存在")
    return stored


# P0-2：语义缓存（question+role+datasource → response，减少 oMLX 调用）
_semantic_cache: dict[str, dict] = {}
# 有界化上限：dict 保序，超限逐出最旧条目，防长跑内存泄漏
_CACHE_MAX_SIZE = 256
_CONVERSATION_CONTEXT_MAX = 128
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


def _cache_key(question: str, role: str, datasource: str | None, user_context: dict | None = None, workspace: str | None = None) -> str:
    """缓存键包含完整权限与路由上下文，避免跨用户范围复用结果。"""
    import hashlib

    raw = json.dumps({
        "question": question,
        "role": role,
        "datasource": datasource,
        "user_context": user_context or {},
        "workspace": workspace,
    }, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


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


@app.get("/admin/errors")
def get_errors(limit: int = 50):
    """查看错误日志（生产验证）。limit 直接下发到存储层（不再先拉 1 万条再切片）。"""
    limit = max(1, min(int(limit), 10000))
    errors = _audit_store.list("error", limit=limit)
    return {"total": _audit_store.count("error"), "errors": errors}


@app.get("/admin/perf")
def get_perf(limit: int = 100):
    """查看性能指标（生产验证）。limit 直接下发到存储层。"""
    limit = max(1, min(int(limit), 10000))
    perf = _audit_store.list("perf", limit=limit)
    return {"total": _audit_store.count("perf"), "perf": perf}


# ===== sql-query 3.0：L5 自主自迭代数据智能体 =====

@app.post("/admin/self-evolve")
def admin_self_evolve(claims: dict = Depends(_admin_claims)):
    """触发自进化（P1 Meta-Harness workflow，L5 核心）。"""
    from src.self_evolve import self_evolve

    report = self_evolve()
    return {"status": "ok", "report": report}


@app.get("/admin/skills")
def admin_skills(limit: int = 50, claims: dict = Depends(_admin_claims)):
    """查看技能库（P0 Skill learning）。"""
    from src.skill_learning import list_skills, skill_stats

    skills = list_skills(limit=limit)
    stats = skill_stats()
    success_rate = round(stats["success_count"] / stats["total"], 4) if stats["total"] else 0
    return {"total": stats["total"], "success_rate": success_rate, "skills": skills}


@app.get("/admin/skills/candidates")
def admin_skill_candidates(limit: int = 50, claims: dict = Depends(_admin_claims)):
    """待审批候选队列（学习闭环：反馈 → candidate → 审批 → 可复用）。"""
    from src.skill_learning import list_candidates

    candidates = list_candidates(limit=limit)
    return {"total": len(candidates), "candidates": candidates}


@app.post("/admin/skills/{skill_id}/approve")
def admin_skill_approve(skill_id: str, claims: dict = Depends(_admin_claims)):
    """审批转正候选技能（candidate → approved，进入线上复用池）。"""
    from fastapi import HTTPException
    from src.skill_learning import approve_skill

    try:
        skill = approve_skill(skill_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": "ok", "skill": skill}


@app.post("/admin/skills/{skill_id}/reject")
def admin_skill_reject(skill_id: str, claims: dict = Depends(_admin_claims)):
    """拒绝候选技能（candidate → archived，退出候选区）。"""
    from fastapi import HTTPException
    from src.skill_learning import reject_skill

    try:
        skill = reject_skill(skill_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": "ok", "skill": skill}


@app.get("/admin/evolve-history")
def admin_evolve_history(limit: int = 10, claims: dict = Depends(_admin_claims)):
    """查看自进化历史（P1）。"""
    from src.self_evolve import get_evolve_history

    history = get_evolve_history(limit=limit)
    return {"total": len(history), "history": history}


@app.post("/admin/autonomous-report")
def admin_autonomous_report(claims: dict = Depends(_admin_claims)):
    """触发自主分析（P2 L5 autonomous data scientist）。

    主动发现洞察 + 识别差距 + 生成分析报告。
    """
    from src.autonomous_analysis import autonomous_report

    config = load_config()
    report = autonomous_report(config)
    return {"status": "ok", "report": report}


@app.get("/admin/traces")
def admin_traces(limit: int = 50, claims: dict = Depends(_admin_claims)):
    """查看推理链（P3 Verifiable reasoning）。"""
    from src.reasoning_trace import list_traces

    traces = list_traces(limit=limit)
    return {"total": len(traces), "traces": traces}


@app.post("/admin/trace/audit")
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

class ForecastRequest(BaseModel):
    question: str  # 问题（如"预测下个月销售额"）
    role: str = ROLE_ADMIN
    user_context: dict | None = None


@app.post("/forecast")
def forecast_endpoint(req: ForecastRequest):
    """多模型预测（P4，对标 Zoho Zia）。

    从问题预测（如"预测下个月销售额"）→ 查历史数据 → 多模型预测。
    """
    from src.forecasting import forecast_from_question

    config = load_config()
    if req.role not in (ROLE_ADMIN, "business", "management") or (req.role == "business" and not (req.user_context or {}).get("store_id") and not (req.user_context or {}).get("region")):
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="invalid role or missing business scope")
    result = forecast_from_question(req.question, config, role=req.role, user_context=req.user_context)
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
def whatif_endpoint(req: WhatIfRequest):
    """What-if 情景分析（P5，对标 Zoho Zia）。

    改变参数，探索不同未来的结果。基线来源：
    - 传 question：执行真实查询取首行首列（带权限过滤，与 /ask 同链路）
    - 否则用显式 baseline_value（用户自带假设值）
    """
    from src.whatif_analysis import scenario_report

    baseline_value = req.baseline_value
    baseline_source = "manual"
    if req.role not in (ROLE_ADMIN, "business", "management") or (req.role == "business" and not (req.user_context or {}).get("store_id") and not (req.user_context or {}).get("region")):
        raise HTTPException(status_code=403, detail="invalid role or missing business scope")
    if req.question:
        from src.execution import execute_sql
        from src.permissions import apply_permission

        config = load_config()
        try:
            sql = generate_sql_with_knowledge(req.question, config)
            sql = apply_permission(sql, role=req.role, user_context=req.user_context, dialect=config["database"].get("db_type", "mysql"))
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
    
    return {
        "status": "ok",
        "message": "反馈已记录",
        "skill_learning": learn_result,
        "vqr_candidate": vqr_result,
    }


@app.post("/admin/refresh-vectors")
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


@app.get("/datasources")
def list_datasources_endpoint():
    config = load_config()
    configured = config.get("database", {}).get("datasources", {})
    items = [{"name": name, "enabled": True, "database": ds.get("database")} for name, ds in configured.items()]
    items.extend({"name": x["name"], "enabled": True, "database": x["config"]["database"]}
                 for x in _datasource_registry.list(include_disabled=False))
    return {"datasources": items}


@app.get("/admin/semantic-model")
def get_semantic_model(claims: dict = Depends(_admin_claims)):
    from src.semantic_model import load_semantic_model, semantic_version
    model = load_semantic_model()
    return {"version": semantic_version(model), "model": model}


@app.get("/admin/semantic-health")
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


@app.post("/admin/semantic-bootstrap")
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


@app.get("/admin/semantic-approvals")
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


@app.get("/admin/semantic-metrics")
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


@app.post("/admin/semantic-relationships")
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


@app.post("/admin/semantic-metrics")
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


@app.post("/admin/semantic-metrics/confirm")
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


@app.get("/admin/semantic-relationships")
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


@app.post("/admin/semantic-approvals")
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


@app.get("/admin/vqr/candidates")
def admin_vqr_candidates(limit: int = 50, claims: dict = Depends(_admin_claims)):
    """VQR 待审批候选队列（学习闭环：反馈 → candidate → 审批 → 可复用）。

    第二梯队：按置信度降序排序——高置信候选进「优先审核」队列，低置信候选进「暂缓」队列。
    """
    from src.verified_query_store import list_candidates
    candidates = list_candidates(limit=limit)
    return {"total": len(candidates), "candidates": candidates}
@app.post("/admin/vqr-candidates/batch-approve")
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
@app.post("/admin/vqr-candidates/batch-reject")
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
@app.get("/admin/vqr")
def admin_list_vqrs(status: str | None = None, limit: int = 1000, claims: dict = Depends(_admin_claims)):
    """列出已验证查询（统一存储重构：从 SQLite 读取）。"""
    from src.verified_query_store import list_vqrs
    entries = list_vqrs(status=status, limit=limit)
    return {"total": len(entries), "verified_queries": entries}
@app.get("/admin/asset-mining/high-frequency-questions")
def admin_mining_high_frequency_questions(limit: int = 100, claims: dict = Depends(_admin_claims)):
    """挖掘高频问题（从 feedback / usage 记录）。"""
    from src.asset_mining import mine_high_frequency_questions
    questions = mine_high_frequency_questions(limit=limit)
    return {"total": len(questions), "questions": questions}
@app.get("/admin/asset-mining/llm-path-questions")
def admin_mining_llm_path_questions(limit: int = 100, claims: dict = Depends(_admin_claims)):
    """挖掘走 LLM 兜底的高频问题（喂养优先级清单）。"""
    from src.asset_mining import mine_llm_path_questions
    questions = mine_llm_path_questions(limit=limit)
    return {"total": len(questions), "questions": questions, "priority": "high" if questions else "low"}
@app.get("/admin/asset-mining/candidate-dimensions")
def admin_mining_candidate_dimensions(limit: int = 50, claims: dict = Depends(_admin_claims)):
    """挖掘候选维度（从 SQL 的 WHERE/GROUP BY 子句）。"""
    from src.asset_mining import mine_candidate_dimensions
    dimensions = mine_candidate_dimensions(limit=limit)
    return {"total": len(dimensions), "dimensions": dimensions}
@app.get("/admin/asset-mining/candidate-metrics")
def admin_mining_candidate_metrics(limit: int = 50, claims: dict = Depends(_admin_claims)):
    """挖掘候选指标（从 SQL 的聚合函数）。"""
    from src.asset_mining import mine_candidate_metrics
    metrics = mine_candidate_metrics(limit=limit)
    return {"total": len(metrics), "metrics": metrics}
@app.get("/admin/asset-mining/feeding-priority-list")
def admin_mining_feeding_priority_list(limit: int = 20, claims: dict = Depends(_admin_claims)):
    """生成喂养优先级清单（综合高频问题 + LLM 路径问题 + 候选维度/指标/口径）。"""
    from src.asset_mining import generate_feeding_priority_list
    priority_list = generate_feeding_priority_list(limit=limit)
    return {"total": len(priority_list), "priority_list": priority_list}
@app.post("/admin/verified-queries/{verified_id}/approve")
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


@app.post("/admin/verified-queries/{verified_id}/reject")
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
@app.post("/admin/join-choices")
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


@app.get("/admin/cross-domain-candidates")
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


@app.get("/admin/datasources")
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


@app.post("/admin/datasources")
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


@app.patch("/admin/datasources/{name}")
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


@app.delete("/admin/datasources/{name}")
def admin_delete_datasource(name: str, claims: dict = Depends(_admin_claims)):
    _require_registry(name)
    try:
        if not _datasource_registry.delete(name):
            raise HTTPException(status_code=404, detail="datasource not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _source_event(name, "delete", claims)


@app.post("/admin/datasources/{name}/test")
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


@app.get("/admin/datasources/{name}/tables")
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


@app.put("/admin/datasources/{name}/tables")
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


@app.post("/admin/datasources/{name}/refresh-index")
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


# F9：多轮追问（上下文存储，conversation_id → {question, sql}）
_conversation_context: dict[str, dict] = {}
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


@app.post("/ask", response_model=AskResponse)
def ask(req: AskRequest, request: Request):
    """提问 → SQL 生成 → 权限过滤 → 执行 → 结果（阶段 1.2 + 1.3 + 1.4 + 2.x 串联）。"""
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
    cache_key = _cache_key(req.question, req.role, datasource, req.user_context, req.workspace)
    clarification = None
    if not external and cache_key in _semantic_cache:
        cached = _semantic_cache[cache_key]
        # 治理 SQL 缓存需重新验证审批状态：指标撤销后缓存立即失效，
        # 回到重新生成路径（LLM 或重新治理）。
        if (cached.get("explanation") or {}).get("sql_source") == "governed":
            from src.governed_answer import try_governed_sql

            if try_governed_sql(req.question, datasource, config) is None:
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
            cached_response["report"] = _build_report(req.question, cached_response.get("sql", ""), cached_response.get("results", []), config)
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
        # C2：澄清问题作为系统消息嵌入对话流
        try:
            _save_conversation_message(req.conversation_id, "system",
                                        f"❓ {clarification_trigger['clarification_question']}\n选项：{', '.join(clarification_trigger['options'])}")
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
        # 跨库查询：分库聚合下推 + 应用层合并
        cross_result = execute_cross_query(req.question, config, role=req.role, user_context=req.user_context)
        if cross_result["status"] == "ok":
            # 跨库查询成功：返回合并结果（简化响应，复用 AskResponse 结构）
            merged = cross_result["merged"]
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
        governed = None if semantic_blocked else try_governed_sql(resolved_question, datasource, config, conversation_context=context)
        sql_source = "governed" if governed else "llm"
        if governed:
            sql = governed["sql"]
        else:
            sql = generate_sql_with_knowledge(resolved_question, config, context=context)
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
        results, final_sql, retry_count = execute_with_retry(
            sql, config, req.question,
            sql_transform=lambda candidate: apply_permission(candidate, role=req.role, user_context=req.user_context, dialect=config["database"].get("db_type", "mysql")),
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
        history = _conversation_context.get(req.conversation_id, [])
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
    # C2：对话历史持久化（用户消息 + 助手消息）
    if req.conversation_id:
        try:
            _save_conversation_message(req.conversation_id, "user", req.question)
            _save_conversation_message(req.conversation_id, "assistant", f"SQL: {final_sql}\n结果: {_extract_result_summary(results)}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("conversation persistence failed", extra={"extra_fields": {"error": str(exc)}})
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
        highlights=insights.get("highlights", ""),
        report=_build_report(req.question, final_sql, results, config),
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
            sql_transform=lambda candidate: apply_permission(candidate, role=req.role, user_context=req.user_context, dialect=config["database"].get("db_type", "mysql")),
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
def monitor_create(req: MonitorCreateRequest):
    """创建监控规则（A2 主动监控）。"""
    from src.monitoring import create_monitor

    if req.role not in (ROLE_ADMIN, "business", "management") or (req.role == "business" and not (req.user_context or {}).get("store_id") and not (req.user_context or {}).get("region")):
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="invalid role or missing business scope")
    try:
        monitor = create_monitor(
            name=req.name,
            question=req.question,
            threshold_type=req.threshold_type,
            threshold_value=req.threshold_value,
            owner=req.owner,
            role=req.role,
            user_context=req.user_context,
            interval_minutes=req.interval_minutes,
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
def drill(req: DrillRequest):
    """KPI 下钻（A4，对标 ThoughtSpot）。

    从 KPI 下钻到行级（如"总销售额" → 订单明细）。
    文章启示吸收 Phase 2.1：声明了 hierarchy 时推导下一钻取层级（确定性，
    不再靠 LLM 猜层级）；无 hierarchy 回退「KPI → 明细」LLM 路径（兑底，不退化）。
    """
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
        sql_transform=lambda candidate: apply_permission(candidate, role=req.role, user_context=req.user_context, dialect=config["database"].get("db_type", "mysql")),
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
def actions_trigger(req: ActionTriggerRequest):
    """触发行动（A5，从对话到行动）。"""
    from src.actions import trigger_action

    action = trigger_action(
        action_type=req.action_type,
        question=req.question,
        sql=req.sql,
        results=req.results,
        target=req.target,
        reason=req.reason,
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
    if layout and layout not in job['views']: raise HTTPException(400, '当前结果不支持该布局')
    view = job['views'].get(layout, job['view']) if layout else job['view']
    return {'report': {k: job[k] for k in ('id','status','source','layouts')} | {'view': view}}


@app.get("/reports/{report_id}/export")
def report_export(report_id: str, layout: str | None = None, format: str = 'xlsx', claims: dict = Depends(_admin_claims)): 
    with _report_jobs_lock: job = _report_jobs.get(report_id)
    if not job: raise HTTPException(404, '报表已过期，请重新查询')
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


# ================= C1：Canvas 仪表盘服务端持久化 =================

_CANVAS_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "canvas.sqlite3"


def _canvas_conn():
    """Canvas 仪表盘 SQLite 连接（WAL 模式，与 approvals.sqlite3 同策略）。"""
    import sqlite3
    conn = sqlite3.connect(_CANVAS_DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS dashboards (
            name TEXT PRIMARY KEY,
            config TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    # C2：对话历史表（conversation_id/role/content/timestamp）
    conn.execute("""
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
            content TEXT NOT NULL,
            timestamp TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_conversations_cid ON conversations(conversation_id)")
    # B1 缺口 3：步骤栈持久化表（conversation_id → stack JSON）
    conn.execute("""
        CREATE TABLE IF NOT EXISTS step_stack (
            conversation_id TEXT PRIMARY KEY,
            stack TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    # Step 3.5：会话上下文持久化表（conversation_id → context JSON）
    conn.execute("""
        CREATE TABLE IF NOT EXISTS conversation_context (
            conversation_id TEXT PRIMARY KEY,
            context TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    return conn


# ================= C2：对话历史持久化（conversation_id → 消息列表） =================


def _save_conversation_message(conversation_id: str, role: str, content: str) -> None:
    """保存一条对话消息（user/assistant/system）。"""
    now = datetime.now(timezone.utc).isoformat()
    with closing(_canvas_conn()) as conn:
        conn.execute(
            "INSERT INTO conversations (conversation_id, role, content, timestamp) VALUES (?, ?, ?, ?)",
            (conversation_id, role, content, now),
        )
        conn.commit()


@app.get("/admin/conversations")
def admin_list_conversations(claims: dict = Depends(_admin_claims)):
    """C2：列出所有会话（conversation_id + 消息数 + 最后时间）。"""
    with closing(_canvas_conn()) as conn:
        rows = conn.execute(
            "SELECT conversation_id, COUNT(*) as msg_count, MAX(timestamp) as last_time "
            "FROM conversations GROUP BY conversation_id ORDER BY last_time DESC"
        ).fetchall()
    return {"status": "ok", "conversations": [dict(row) for row in rows]}


@app.get("/admin/conversations/{conversation_id}/messages")
def admin_get_conversation_messages(conversation_id: str, claims: dict = Depends(_admin_claims)):
    """C2：获取指定会话的消息列表。"""
    with closing(_canvas_conn()) as conn:
        rows = conn.execute(
            "SELECT role, content, timestamp FROM conversations "
            "WHERE conversation_id = ? ORDER BY timestamp",
            (conversation_id,),
        ).fetchall()
    return {"status": "ok", "conversation_id": conversation_id, "messages": [dict(row) for row in rows]}


@app.get("/admin/canvas-dashboards")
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


@app.get("/admin/canvas-dashboards/{name}")
def admin_get_canvas_dashboard(name: str, claims: dict = Depends(_admin_claims)):
    """获取指定仪表盘配置。"""
    import json
    with closing(_canvas_conn()) as conn:
        row = conn.execute("SELECT config, updated_at FROM dashboards WHERE name = ?", (name,)).fetchone()
    if not row:
        raise HTTPException(404, f"仪表盘 {name} 不存在")
    return {"status": "ok", "name": name, "config": json.loads(row["config"]), "updated_at": row["updated_at"]}


@app.put("/admin/canvas-dashboards/{name}")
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


@app.delete("/admin/canvas-dashboards/{name}")
def admin_delete_canvas_dashboard(name: str, claims: dict = Depends(_admin_claims)):
    """删除仪表盘。"""
    with closing(_canvas_conn()) as conn:
        cur = conn.execute("DELETE FROM dashboards WHERE name = ?", (name,))
        conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(404, f"仪表盘 {name} 不存在")
    return {"status": "ok", "name": name}


# 挂载静态文件（参考 graphiti web_main.py）
app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
