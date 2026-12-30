"""LLM 自动归纳语义层（Semantic Layer Induction）。

依据：Semantic Layer Induction from Raw Telemetry（2025）——两阶段语义抽象：
先 LLM 识别高层业务特征，再细粒度节点（数据清洗、混合检索、多阶段过滤、
语义聚类、规范命名）。语义质量 50→80+，维护成本降 80%。

本项目落地：LLM 看 schema + 每列 distinct 值采样，自动生成指标/维度/关系
的 YAML 定义，写入 knowledge/{datasource}_semantic.yaml（status: draft），
经 semantic_health 门禁 + 人工审核后生效——新库接入不用人工建模。
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import yaml

logger = logging.getLogger("sql-query.semantic_induction")

_KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"


def _sample_schema_with_values(config: dict, schema_text: str) -> str:
    """给 schema 文本注入每列的 distinct 值采样（值 grounding）。"""
    from src.value_grounding import sample_table_columns

    # 从 schema 文本解析表名（### 表名（注释）格式）
    tables = re.findall(r"^### (\S+)", schema_text, re.MULTILINE)
    enriched = schema_text
    for table in tables:
        try:
            sampled = sample_table_columns(config, table)
        except Exception:  # noqa: BLE001 — 采样失败不阻断
            continue
        if not sampled:
            continue
        # 在该表的 schema 段落追加值采样注释
        for column, values in sampled.items():
            if values:
                enriched = enriched.replace(
                    f"  `{column}`",
                    f"  `{column}` -- 示例值: {', '.join(str(v) for v in values[:10])}",
                    1,
                )
    return enriched


def _extract_yaml(response: str) -> dict | None:
    """从 LLM 返回提取 YAML 代码块并解析（容错：无结尾 ``` 时剥开头标记）。"""
    match = re.search(r"```(?:yaml)?\s*(.*?)\s*```", response, re.DOTALL | re.IGNORECASE)
    if match:
        text = match.group(1)
    else:
        # 无结尾 ```（被截断）：剥开头标记，取到最后一个完整行
        text = re.sub(r"^```(?:yaml)?\s*", "", response, flags=re.IGNORECASE).strip()
        # 截断的 YAML 可能在半行处断开：去掉最后一个不完整的行
        lines = text.splitlines()
        if lines and not lines[-1].rstrip().endswith((":", "-", "]", "}", "'", '"')):
            text = "\n".join(lines[:-1])
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if isinstance(data, dict) and "semantic_model" in data:
        return data["semantic_model"]
    if isinstance(data, dict) and any(k in data for k in ("metrics", "dimensions", "relationships")):
        return data
    return None


def induce_semantic_layer(config: dict, datasource: str | None = None,
                          output_path: str | Path | None = None) -> dict:
    """LLM 自动归纳语义层。

    Args:
        config: 配置 dict
        datasource: 数据源名（None = 默认 practice）
        output_path: 输出路径（None = knowledge/{datasource}_semantic.yaml）

    Returns:
        {"semantic_model": {...}, "path": str, "metrics": int, "dimensions": int, "relationships": int}
    """
    from src.sql_generation import call_omlx, get_table_structure

    schema_text = get_table_structure(config)
    enriched = _sample_schema_with_values(config, schema_text)

    # 分阶段生成（metrics → dimensions → relationships）：
    # 一次性生成整个 YAML 易截断、随机性大；分阶段每次 max_tokens 更小、输出更稳定。
    def _gen_section(section: str, spec: str, max_tokens: int) -> list:
        prompt = (
            f"你是数据建模专家。下面是数据库结构（含每列的示例值）。请只生成语义层的 {section} 部分，"
            f"输出 YAML 列表（顶层键为 {section}），结构如下：\n\n{spec}\n\n"
            f"{enriched}\n\n"
            "要求：只用 schema 中展示的表和列；只输出 YAML 代码块，不要解释。"
        )
        for _attempt in range(3):
            response = call_omlx(prompt, config, max_tokens=max_tokens)
            parsed = _extract_yaml(response)
            if parsed and isinstance(parsed.get(section), list):
                return parsed[section]
        return []

    metrics = _gen_section("metrics", (
        "metrics:\n"
        "  - name: <英文指标名>\n"
        "    display_name: <中文名>\n"
        "    fact_table: <事实表>\n"
        "    expression: <SQL 聚合表达式，如 SUM(orders.pay_amount)>\n"
        "    grain: <粒度，如 order>\n"
        "    time_dimension: {field: <时间字段>, default_grain: month}\n"
        "    allowed_dimensions: [<维度名>]\n"
        "    default_filters: [<SQL 过滤条件，如 orders.status = 2>]\n"
        "    definition: <口径说明>\n"
        "    unit: <单位>\n"
        "    description: <描述>\n"
        "    aliases: [<别名>]"
    ), max_tokens=3000)
    dimensions = _gen_section("dimensions", (
        "dimensions:\n"
        "  - name: <英文维度名>\n"
        "    display_name: <中文名>\n"
        "    column: <表.列>\n"
        "    aliases: [<别名>]"
    ), max_tokens=3000)
    relationships = _gen_section("relationships", (
        "relationships:\n"
        "  - name: <关系名>\n"
        "    from_table: <表>\n"
        "    to_table: <表>\n"
        "    join_sql: <JOIN 条件，如 orders.store_id = stores.store_id>\n"
        "    cardinality: <one_to_many|many_to_one|one_to_one>"
    ), max_tokens=2000)
    if not metrics:
        raise ValueError("LLM 未返回可解析的语义 YAML（metrics 为空）")
    model = {"metrics": metrics, "dimensions": dimensions, "relationships": relationships}

    model.setdefault("version", "1.0.0")
    model.setdefault("status", "draft")
    if datasource:
        model["datasource"] = datasource

    # 后处理：补齐指标/维度契约字段 + 对齐 allowed_dimensions 与维度定义
    ds = datasource or "practice"
    model["datasource"] = ds
    for dimension in model.get("dimensions", []):
        if isinstance(dimension, dict):
            dimension.setdefault("datasource", ds)
            # 从 column（表.列）解析 table 字段
            if not dimension.get("table") and isinstance(dimension.get("column"), str) and "." in dimension["column"]:
                dimension["table"] = dimension["column"].split(".", 1)[0]
    # 关系字段映射：LLM 生成 cardinality/from_table/to_table，门禁要 type/from/to
    for rel in model.get("relationships", []):
        if isinstance(rel, dict):
            rel.setdefault("datasource", ds)
            if "cardinality" in rel and "type" not in rel:
                rel["type"] = rel["cardinality"]
            if "from_table" in rel and "from" not in rel:
                rel["from"] = rel["from_table"]
            if "to_table" in rel and "to" not in rel:
                rel["to"] = rel["to_table"]
            # from/to 必须是 table.column 格式：从 join_sql 解析（orders.store_id = stores.store_id）
            join_sql = rel.get("join_sql", "")
            if "=" in join_sql:
                left, right = join_sql.split("=", 1)
                left = left.strip().split()[-1] if left.strip() else ""
                right = right.strip().split()[0] if right.strip() else ""
                if "." in left:
                    rel["from"] = left
                if "." in right:
                    rel["to"] = right
    defined_dims = {d.get("name") for d in model.get("dimensions", []) if isinstance(d, dict)}
    for metric in model.get("metrics", []):
        if not isinstance(metric, dict):
            continue
        metric["datasource"] = ds
        metric.setdefault("verification_status", "draft")
        metric.setdefault("default_filters", [])
        metric.setdefault("allowed_dimensions", [])
        # 只保留已定义的维度名（LLM 常引用未定义的 city/region 等）
        if isinstance(metric.get("allowed_dimensions"), list):
            metric["allowed_dimensions"] = [d for d in metric["allowed_dimensions"] if d in defined_dims]

    if output_path is None:
        output_path = _KNOWLEDGE_DIR / f"{datasource or 'practice'}_semantic.yaml"
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        yaml.safe_dump({"semantic_model": model}, f, allow_unicode=True, sort_keys=False)

    return {
        "semantic_model": model,
        "path": str(output_path),
        "metrics": len(model.get("metrics", [])),
        "dimensions": len(model.get("dimensions", [])),
        "relationships": len(model.get("relationships", [])),
    }


if __name__ == "__main__":
    from src.config import load_config

    config = load_config()
    result = induce_semantic_layer(config)
    print(f"✅ 语义层已归纳: {result['path']}")
    print(f"   指标 {result['metrics']} 个，维度 {result['dimensions']} 个，关系 {result['relationships']} 个")
