"""语义模型自动发现（bootstrap）：新数据源 → 真实 schema → LLM 草稿 → 人工审批。

解决"接真实库时语义模型从零手写"的上线痛点：
1. 自动读取真实 schema（表/列/注释，MySQL/PG 共用 db.fetch_schema_rows）；
2. **关系发现管线**（可信度递增，每条关系带数据证据）：
   a. 声明外键（information_schema / pg_constraint）→ 直接采信，探针确认基数；
   b. 命名约定推断（*_id → 目标表）→ 生成候选，探针裁决（基数 + 值域覆盖率）；
   c. LLM 草稿关系 → 同样必须过探针裁决（LLM 猜的 join 不直接采信）。
   未通过探针的关系剔除并记录原因——杜绝"LLM 猜 join 进生产"；
3. LLM 基于真实 schema 生成 metrics/dimensions **草稿**（status=draft）；
4. 结构校验兜底：LLM 编造的表/列一律剔除（物理引用必须真实存在）；
5. 草稿不进治理链路：必须经 /admin/semantic-health 体检 + 人工把 status 改为
   approved 后才生效（与 approval_store / semantic_validation 的门禁一致）。

规则文件的定位由此改变：不再是"调试期手写的遗产"，而是
"发现 → 校验 → 审批"闭环产出的治理产物。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

_KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"


def _schema_context(config: dict[str, Any], max_tables: int = 40, max_columns_per_table: int = 40) -> tuple[dict[str, list[tuple[str, str, str]]], list[str]]:
    """拉真实 schema，返回 ({table: [(column, type, comment), ...]}, 截断说明)。"""
    from src.db import fetch_schema_rows

    tables, columns = fetch_schema_rows(config)
    schema: dict[str, list[tuple[str, str, str]]] = {str(t): [] for t in tables}
    for table, column, col_type, comment in columns:
        schema.setdefault(str(table), []).append((str(column), str(col_type), str(comment or "")))
    truncated = []
    table_names = sorted(schema)
    if len(table_names) > max_tables:
        truncated.append(f"表数量超过 {max_tables}，已截断：仅展示前 {max_tables} 张")
        table_names = table_names[:max_tables]
    limited: dict[str, list[tuple[str, str, str]]] = {}
    for t in table_names:
        cols = schema[t][:max_columns_per_table]
        if len(schema[t]) > max_columns_per_table:
            truncated.append(f"表 {t} 列数超过 {max_columns_per_table}，已截断")
        limited[t] = cols
    return limited, truncated


def _schema_prompt_block(schema: dict[str, list[tuple[str, str, str]]]) -> str:
    lines = []
    for table, cols in schema.items():
        lines.append(f"- {table}:")
        for column, col_type, comment in cols:
            suffix = f"  -- {comment}" if comment else ""
            lines.append(f"    {column} ({col_type}){suffix}")
    return "\n".join(lines)


def _validate_draft_against_schema(
    draft: dict[str, Any],
    schema: dict[str, list[tuple[str, str, str]]],
    config: dict[str, Any] | None = None,
    excluded_keys: set[tuple] | None = None,
    sample_limit: int = 1000,
    coverage_threshold: float = 0.5,
) -> tuple[dict[str, Any], list[str]]:
    """结构兜底 + 关系探针裁决：LLM 草稿中的物理引用必须真实存在；编造的表/列剔除或标记。

    关系三重裁决：端点引用真实存在 → 未与系统发现重复 → 基数探针通过
    （值域覆盖率 >= coverage_threshold，默认 0.5）。config 为 None 时跳过探针（纯结构校验，供测试）。

    Returns:
        (清洗后的草稿, 剔除说明列表)。
    """
    removed: list[str] = []
    table_names = set(schema)
    columns_of = {t: {c for c, *_ in cols} for t, cols in schema.items()}

    def ref_exists(reference: str) -> bool:
        if "." not in str(reference):
            return False
        table, column = str(reference).split(".", 1)
        return table in columns_of and column in columns_of[table]

    metrics, dimensions, relationships = [], [], []
    for m in draft.get("metrics", []) or []:
        # fact_table 是纯表名（不含 "."），直接查表存在性；
        # 不能走 ref_exists（它要求 table.column 形式）——纯表名会恒判 False 全量误杀。
        fact_table = str(m.get("fact_table", "")) if isinstance(m, dict) else ""
        if not isinstance(m, dict) or fact_table not in columns_of:
            removed.append(f"metrics[{m.get('name') if isinstance(m, dict) else '?'}]: fact_table 不存在，剔除")
            continue
        expr = str(m.get("expression", ""))
        refs_ok = all(ref_exists(f"{t}.{c}") for t, c in
                      _qualified_refs(expr)) if expr else False
        if expr and not refs_ok:
            m = {**m, "expression": f"UNVERIFIED:{expr}"}
            removed.append(f"metrics[{m.get('name')}]: expression 引用了不存在的列，标记 UNVERIFIED")
        metrics.append(m)
    for d in draft.get("dimensions", []) or []:
        if not isinstance(d, dict):
            continue
        table = str(d.get("table", ""))
        if table not in table_names:
            removed.append(f"dimensions[{d.get('name') if isinstance(d, dict) else '?'}]: table {table!r} 不存在，剔除")
            continue
        column = str(d.get("column", ""))
        if column and "(" in column:
            # 函数表达式维度（如 DATE_FORMAT(orders.order_date,'%Y-%m)）：
            # 整体当列名会误杀（与 semantic_validation 的 SQL 函数剥离同一问题），
            # 提取内部 table.column 引用逐一验证。
            refs = _qualified_refs(column)
            if not all(ref_exists(f"{t}.{c}") for t, c in refs):
                removed.append(f"dimensions[{d.get('name')}]: 表达式内部引用了不存在的列，剔除")
                continue
        elif column and "." in column and not ref_exists(column):
            removed.append(f"dimensions[{d.get('name')}]: column {column!r} 不存在，剔除")
            continue
        dimensions.append(d)
    for r in draft.get("relationships", []) or []:
        if not isinstance(r, dict) or not (ref_exists(r.get("from", "")) and ref_exists(r.get("to", ""))):
            removed.append(f"relationships[{r.get('name') if isinstance(r, dict) else '?'}]: 端点引用不存在，剔除")
            continue
        from_t, from_c = _split_ref(r.get("from"))
        to_t, to_c = _split_ref(r.get("to"))
        key = _rel_key(from_t, from_c, to_t, to_c)
        if excluded_keys and key in excluded_keys:
            removed.append(f"relationships[{r.get('name')}]: 与系统发现的关系重复，跳过")
            continue
        if config is not None:
            # 探针裁决：LLM 猜的 join 必须有数据证据，杜绝"猜 join 进生产"。
            try:
                probe = _probe_relationship(config, from_t, from_c, to_t, to_c, sample_limit)
            except Exception as exc:  # noqa: BLE001
                removed.append(f"relationships[{r.get('name')}]: 探针执行失败（{type(exc).__name__}），剔除")
                continue
            if probe["coverage"] < coverage_threshold:
                removed.append(
                    f"relationships[{r.get('name')}]: 探针裁决未通过（值域覆盖率 {probe['coverage']:.0%} < {coverage_threshold:.0%}，疑似错配），剔除")
                continue
            r = {**r, "evidence": {"source": "llm_probe", **probe}}
        relationships.append(r)

    cleaned = {
        "metrics": metrics,
        "dimensions": dimensions,
        "relationships": relationships,
        "synonyms": draft.get("synonyms", {}) or {},
        "default_filters": draft.get("default_filters", []) or [],
    }
    return cleaned, removed


def _qualified_refs(expression: str) -> list[tuple[str, str]]:
    import re
    without_literals = re.sub(r"'[^']*'", " ", str(expression))
    return re.findall(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b", without_literals)


# ============================================================
# 关系发现管线：声明 FK 采信 → 命名推断候选 → 基数探针裁决
# ============================================================

def _quote_ident(identifier: str) -> str:
    """反引号转义标识符（探针 SQL 专用；标识符均来自 schema 快照白名单）。"""
    return "`" + str(identifier).replace("`", "``") + "`"


def _split_ref(reference: str) -> tuple[str, str]:
    table, _, column = str(reference).partition(".")
    return table, column


def _probe_relationship(
    config: dict[str, Any],
    from_table: str, from_column: str,
    to_table: str, to_column: str,
    sample_limit: int = 1000,
) -> dict[str, Any]:
    """单关系基数探针：采样验证 join 可行性、观测基数与值域覆盖率。

    裁决依据（snapshot 语义，仅描述采样窗口，不代表全表）：
    - observed: 两侧键在采样内的唯一性 → 1:1 / many_to_one / one_to_many / many_to_many；
    - coverage: 左键非空值域在右键键域中的占比 → 悬挂值（脏数据/错配）检测。
    SQL 为 MySQL/PG 兼容写法（NULL 计数用 COUNT(*)-COUNT(col)，避免布尔 SUM）。
    采样去偏：随机采样（ORDER BY RAND()/random()）而非物理顺序 LIMIT，
    避免有序数据（按时间/区域）导致 distinct 统计有偏；右表按键域 distinct 采样。
    """
    from src.db import get_tuple_connection

    db = config.get("database", config)
    conn = get_tuple_connection({"database": db})
    q = _quote_ident
    limit = max(1, int(sample_limit))
    # 方言感知随机采样：MySQL 用 RAND()，PG 用 random()
    rand_fn = "random()" if str(db.get("db_type", "mysql")).lower() in ("postgresql", "postgres", "pg") else "RAND()"
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT COUNT(*), COUNT(DISTINCT {q(from_column)}), COUNT(*) - COUNT({q(from_column)}) "
                f"FROM (SELECT * FROM {q(from_table)} ORDER BY {rand_fn} LIMIT {limit}) t"
            )
            lrow = cur.fetchone()
            cur.execute(
                f"SELECT COUNT(*), COUNT(DISTINCT {q(to_column)}), COUNT(*) - COUNT({q(to_column)}) "
                f"FROM (SELECT * FROM {q(to_table)} ORDER BY {rand_fn} LIMIT {limit}) t"
            )
            rrow = cur.fetchone()
            cur.execute(
                f"SELECT COUNT(DISTINCT l.k) FROM "
                f"(SELECT {q(from_column)} AS k FROM {q(from_table)} WHERE {q(from_column)} IS NOT NULL ORDER BY {rand_fn} LIMIT {limit}) l "
                f"JOIN (SELECT DISTINCT {q(to_column)} AS k2 FROM {q(to_table)} WHERE {q(to_column)} IS NOT NULL) r "
                f"ON l.k = r.k2"
            )
            jrow = cur.fetchone()
    finally:
        conn.close()
    val = lambda row, i: int(row[i] or 0)
    left_n, left_d, left_null = val(lrow, 0), val(lrow, 1), val(lrow, 2)
    right_n, right_d, right_null = val(rrow, 0), val(rrow, 1), val(rrow, 2)
    joined_d = val(jrow, 0)
    left_unique = left_n == left_d + left_null
    right_unique = right_n == right_d + right_null
    observed = "one_to_one" if left_unique and right_unique else \
        "many_to_one" if right_unique else "one_to_many" if left_unique else "many_to_many"
    coverage = round(joined_d / left_d, 4) if left_d else 0.0
    return {
        "observed": observed,
        "left_rows": left_n, "left_distinct": left_d, "left_nulls": left_null,
        "right_rows": right_n, "right_distinct": right_d, "right_nulls": right_null,
        "joined_distinct": joined_d,
        "coverage": coverage,
        "sample_limit": limit,
    }


def _infer_fk_candidates(schema: dict[str, list[tuple[str, str, str]]]) -> list[dict[str, str]]:
    """命名约定推断：*_id 列 → 目标表（单数/复数形式匹配）。

    只生成候选，不裁决——裁决由 _probe_relationship 完成。
    """
    table_names = set(schema)
    candidates: list[dict[str, str]] = []
    for table in sorted(schema):
        columns = [c for c, *_ in schema[table]]
        for column in columns:
            if not column.endswith("_id") or column == "id":
                continue
            base = column[:-3]
            targets = ({base, base + "s", base + "es"} & table_names) - {table}
            for target in sorted(targets):
                target_cols = {c for c, *_ in schema[target]}
                if "id" in target_cols:
                    to_column = "id"
                elif f"{base}_id" in target_cols:
                    to_column = f"{base}_id"
                else:
                    continue
                candidates.append({
                    "from_table": table, "from_column": column,
                    "to_table": target, "to_column": to_column,
                })
    return candidates


def _rel_key(from_table: str, from_column: str, to_table: str, to_column: str) -> tuple:
    """关系去重键（双向归一：a.b=c.d 与 c.d=a.b 同键）。"""
    return tuple(sorted([(from_table, from_column), (to_table, to_column)]))


def _discover_relationships(
    config: dict[str, Any],
    schema: dict[str, list[tuple[str, str, str]]],
    sample_limit: int = 1000,
    coverage_threshold: float = 0.5,
) -> tuple[list[dict[str, Any]], list[str]]:
    """系统关系发现管线：声明 FK 采信 → 命名推断候选 → 探针裁决。

    Returns:
        (relationships, notes)：语义模型 relationship 结构（带 evidence）+ 发现过程说明。
    """
    from src.db import fetch_declared_foreign_keys

    notes: list[str] = []
    accepted: dict[tuple, dict[str, Any]] = {}

    try:
        declared = fetch_declared_foreign_keys(config)
        if declared:
            notes.append(f"数据库声明外键 {len(declared)} 条（最可信来源，直接采信）")
        else:
            notes.append("数据库无声明外键（生产库常见）；回退命名推断 + 数据验证")
    except Exception as exc:  # noqa: BLE001
        declared = []
        notes.append(f"声明外键读取失败（{type(exc).__name__}），回退命名推断")

    for fk in declared:
        key = _rel_key(fk["from_table"], fk["from_column"], fk["to_table"], fk["to_column"])
        try:
            probe = _probe_relationship(config, fk["from_table"], fk["from_column"],
                                        fk["to_table"], fk["to_column"], sample_limit)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"声明 FK {fk['constraint_name']} 探针失败（{type(exc).__name__}），保留声明并标记 unverified")
            probe = {"observed": "unverified", "coverage": None, "error": type(exc).__name__}
        accepted[key] = {
            "name": f"{fk['from_table']}_to_{fk['to_table']}",
            "from": f"{fk['from_table']}.{fk['from_column']}",
            "to": f"{fk['to_table']}.{fk['to_column']}",
            "type": probe.get("observed", "many_to_one"),
            "join_sql": f"{fk['from_table']}.{fk['from_column']} = {fk['to_table']}.{fk['to_column']}",
            "evidence": {"source": "declared_fk", "constraint": fk["constraint_name"], **probe},
        }

    # 命名推断：排除已声明关系，其余全部过探针裁决（覆盖率 >= 0.5 才采信）。
    declared_keys = set(accepted)
    inferred = [c for c in _infer_fk_candidates(schema)
                if _rel_key(c["from_table"], c["from_column"], c["to_table"], c["to_column"]) not in declared_keys]
    if inferred:
        notes.append(f"命名推断候选 {len(inferred)} 条，探针裁决中……")
    passed, rejected = 0, 0
    for cand in inferred:
        try:
            probe = _probe_relationship(config, cand["from_table"], cand["from_column"],
                                        cand["to_table"], cand["to_column"], sample_limit)
        except Exception:  # noqa: BLE001
            rejected += 1
            continue
        if probe["coverage"] >= coverage_threshold:
            key = _rel_key(cand["from_table"], cand["from_column"], cand["to_table"], cand["to_column"])
            if key not in accepted:
                accepted[key] = {
                    "name": f"{cand['from_table']}_to_{cand['to_table']}",
                    "from": f"{cand['from_table']}.{cand['from_column']}",
                    "to": f"{cand['to_table']}.{cand['to_column']}",
                    "type": probe["observed"],
                    "join_sql": f"{cand['from_table']}.{cand['from_column']} = {cand['to_table']}.{cand['to_column']}",
                    "evidence": {"source": "name_inference_probe", **probe},
                }
            passed += 1
        else:
            rejected += 1
    if inferred:
        notes.append(f"探针裁决：通过 {passed}，剔除 {rejected}（值域覆盖率 < 0.5，疑似错配）")

    return list(accepted.values()), notes


def _call_llm_json(prompt: str, config: dict[str, Any], timeout: int = 120, max_tokens: int = 2048) -> dict[str, Any]:
    """调用 LLM 并解析 JSON 草稿（strip markdown 围栏）。

    oMLX 本地服务偶发 Internal server error（实测同一 prompt 时好时坏；
    多会话共用 oMLX 时，37GB MoE 模型换载窗口内的请求会报错），幂等调用
    按退避节奏重试（2s/10s/20s，累计约 30s，覆盖换载窗口）。
    """
    import json
    import re
    import time

    from src.sql_generation import call_omlx

    response: str | None = None
    for attempt, backoff in enumerate((0, 2, 10, 20)):
        if backoff:
            time.sleep(backoff)
        try:
            response = call_omlx(prompt, config, timeout=timeout, max_tokens=max_tokens).strip()
            break
        except Exception as exc:  # noqa: BLE001
            if attempt < 3 and "Internal server error" in str(exc):
                continue
            raise
    assert response is not None
    if response.startswith("```"):
        response = re.sub(r"^```(?:json)?\s*|\s*```$", "", response, flags=re.DOTALL)
    return json.loads(response)


def bootstrap_semantic_draft(datasource: str, config: dict[str, Any], force: bool = False) -> dict[str, Any]:
    """为数据源自动生成语义模型草稿（status=draft，等待人工审批）。

    Args:
        datasource: 数据源名。
        config: 该数据源的完整连接配置。
        force: True 时覆盖已有草稿。

    Returns:
        {"status": ok/already_exists/error, "path": ..., "counts": {...}, "removed": [...], "hints": [...]}
    """
    # 形状归一：db 层函数期望 {"database": <扁平连接参数>}；兼容扁平传入
    #（扁平 dict 的 database 键是库名字符串，直接传会解包失败）。
    if not isinstance(config.get("database"), dict):
        config = {"database": config}

    # 草稿写到独立文件（*_semantic_draft.yaml）：绝不覆盖生产模型。
    # 晋级流程：人工审核草稿 → 确认口径 → 复制为主模型文件 → 重载 → 体检 → 审批。
    from src.web_deps import valid_datasource_name
    if not valid_datasource_name(datasource):
        return {"status": "error", "message": f"非法数据源名：{datasource!r}（只允许字母数字下划线连字符）"}
    draft_path = _KNOWLEDGE_DIR / f"{datasource}_semantic_draft.yaml"
    target = _KNOWLEDGE_DIR / f"{datasource}_semantic.yaml"
    if draft_path.exists() and not force:
        return {"status": "already_exists", "path": str(draft_path),
                "message": "草稿已存在；人工审核后复制为 " + str(target) +
                           " 才生效；如需重新发现请携带 force=true（覆盖草稿）。"}

    schema, hints = _schema_context(config)
    if not schema:
        return {"status": "error", "message": "真实 schema 为空或拉取失败，无法生成草稿。"}

    # 关系发现管线先行：声明 FK + 命名推断 + 探针裁决（LLM 之前，系统证据优先）。
    discovered, discovery_notes = _discover_relationships(config, schema)
    discovered_keys = {_rel_key(*_split_ref(r["from"]), *_split_ref(r["to"])) for r in discovered}

    from src.sql_generation import call_omlx
    from src.config import load_config

    # call_omlx 依赖全局 omlx 段（LLM 服务与数据源无关）；
    # 数据源配置只覆盖 database 段，其余沿用主 config。
    full_config = {**load_config(), "database": config["database"]}

    prompt = f"""你是数据语义建模专家。根据以下真实数据库 schema，生成一个语义模型草稿（metrics/dimensions/relationships）。

## 真实 schema（表、列、类型、注释）
{_schema_prompt_block(schema)}

## 要求
1. metrics：识别数值度量（金额/数量/次数等），每个指标包含：
   name(英文标识), display_name(中文), fact_table, expression(如 SUM(table.column) 或 COUNT(DISTINCT table.column)),
   grain, description, unit；expression 只能引用 schema 中真实存在的 table.column；
   若事实表可按门店/大区归属（存在 store_id / region 类列，或经外键可达），
   补充 scope_columns: {"store": "table.column", "region": "table.column"}（键可缺省其一，值必须是 schema 中真实存在的 table.column）；
   无门店/大区归属的事实表不要编造 scope_columns；
2. dimensions：识别可分组维度（状态/类别/日期/地区/实体外键等），每个维度包含：
   name(英文标识), display_name(中文), table, column(格式 table.column；日期维度可用表达式如 DATE_FORMAT(table.col,'%Y-%m')),
   description；日期维度建议补充 month/quarter/week/day 粒度；
3. relationships：系统已通过声明外键与命名推断+数据探针发现物理关系，你重点补充
   系统可能遗漏的语义关联（如经中间表的间接关联）；每个关系包含：
   name, from(table.column), to(table.column), type(one_to_many/many_to_one/one_to_one/many_to_many), join_sql；
   注意：你给出的每条关系都会经过真实数据探针裁决，猜错会被自动剔除，不确定的不要编造；
4. 返回紧凑 JSON（不要 markdown 代码块、不要缩进换行、不要多余文字）；
   display_name/description/grain 等文字字段尽量简短（各不超过 20 字），控制输出长度：
{{
  "metrics": [...], "dimensions": [...], "relationships": [...],
  "synonyms": {{"指标或维度名": ["别名1", "别名2"]}},
  "default_filters": []
}}"""

    # 两次 LLM 调用：本地 oMLX 上下文有限（输入+输出合计超限会 409/截断），
    # 草稿主体与关系补充分开生成，各自在配额内完成。
    prompt_core = prompt + "\n另外：本次不要输出 relationships 字段（系统已通过声明外键与数据探针发现物理关系），只需 metrics/dimensions/synonyms/default_filters。"
    prompt_rel = f"""你是数据语义建模专家。以下是数据库 schema 与系统已发现的关系。
## 真实 schema
{_schema_prompt_block(schema)}

## 系统已发现的关系（物理外键已确认）
{chr(10).join(f"- {r['from']} = {r['to']} ({r['type']})" for r in discovered)}

## 任务
只输出 relationships 数组：补充系统可能遗漏的语义关联（如经中间表的间接关联）。
每条包含 name, from(table.column), to(table.column), type(one_to_many/many_to_one/one_to_one/many_to_many), join_sql。
注意：每条关系都会经过真实数据探针裁决（值域覆盖率 >= 0.5），猜错会被自动剔除，不确定的不要编造。
返回紧凑 JSON：{{"relationships": [...]}}（不要 markdown 代码块，不要其他文字）。"""

    try:
        draft = _call_llm_json(prompt_core, full_config)
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "message": f"LLM 草稿生成失败：{type(exc).__name__}: {exc}",
                "discovery_notes": discovery_notes,
                "hint": "系统关系发现已完成（见 discovery_notes）；可重试 LLM 步骤。"}
    draft.setdefault("relationships", [])
    draft.setdefault("synonyms", {})
    draft.setdefault("default_filters", [])
    try:
        draft["relationships"].extend(_call_llm_json(prompt_rel, full_config, max_tokens=1536).get("relationships", []))
    except Exception as exc:  # noqa: BLE001
        # 关系补充失败不致命：系统管线已发现物理关系，LLM 只是增量。
        discovery_notes.append(f"LLM 关系补充调用失败（{type(exc).__name__}），仅使用系统发现的关系")

    cleaned, removed = _validate_draft_against_schema(
        draft, schema, config=config, excluded_keys=discovered_keys)
    if not cleaned["metrics"]:
        return {"status": "error", "message": "草稿中无任何通过结构校验的指标；请检查 schema 注释质量后重试。",
                "removed": removed, "discovery_notes": discovery_notes}

    # 合并：系统发现的关系（探针裁决过）在前，LLM 补充（同样探针裁决过）在后。
    cleaned["relationships"] = discovered + cleaned["relationships"]

    model = {
        "semantic_model": {
            "version": "0.1.0",
            "datasource": datasource,
            "status": "draft",
            "owner": "semantic-bootstrap(LLM 草稿，待人工审批)",
            "updated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).date().isoformat(),
            "verification_status": "draft",
            **cleaned,
        }
    }
    _KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)
    with open(draft_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(model, f, allow_unicode=True, sort_keys=False)

    # 草稿不触发健康缓存失效：runtime 只扫描主模型文件，草稿不影响生产体检结果。

    return {
        "status": "ok",
        "path": str(draft_path),
        "counts": {"metrics": len(cleaned["metrics"]), "dimensions": len(cleaned["dimensions"]),
                   "relationships": len(cleaned["relationships"])},
        "discovery_notes": discovery_notes,
        "removed": removed,
        "hints": hints,
        "next_steps": [
            "1. 人工审核草稿：确认业务口径（指标表达式、过滤条件、维度含义、关系基数）；",
            f"2. 确认后将草稿复制为主模型 {target}（草稿绝不自动覆盖生产模型）；",
            "3. 重载服务后运行 GET /admin/semantic-health，verdict 非 blocked 才可审批；",
            "4. POST /admin/semantic-approvals 审批指标，治理链路才会放行该指标。",
        ],
    }
