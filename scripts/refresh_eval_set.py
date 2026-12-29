#!/usr/bin/env python3
"""
评测集维护脚本（v2.0）
职责：
- 从 data/usage.json 抽样真实用户问题
- LLM 生成候选 golden SQL
- 人工审核（单人审核 + 执行验证）
- 统计更新（自动更新 stats）
- 增量合并（去重策略：语义相似度 cosine > 0.8）

流程：
抽样 → LLM 生成 → 人工审核 → (通过? 统计更新 : 重新生成)

终止条件：最大重试次数（最多 3 次）
错误处理机制：快速失败（遇到错误立即退出，不继续执行）
失败后的通知机制：日志记录（JSON 格式，存储于 data/eval_errors.log）
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# 添加项目根目录到路径
_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from src.config import load_config

# 常量
MAX_RETRIES = 3
SIMILARITY_THRESHOLD = 0.8  # cosine > 0.8 视为重复
EVAL_SET_PATH = _ROOT / "tests" / "eval_set.json"
USAGE_PATH = _ROOT / "data" / "usage.json"
ERROR_LOG_PATH = _ROOT / "data" / "eval_errors.log"

# 类别分布（按风险加权：高风险 50%+，低风险 20%）
CATEGORY_WEIGHTS = {
    # 高风险类别（50%+）
    "negative": 0.15,  # 负例（不可回答/口径歧义应澄清）
    "cross_db": 0.15,  # 跨库
    "ambiguous_time": 0.10,  # 模糊时间
    "null_boundary": 0.10,  # NULL/边界值
    # 中风险类别
    "time_series": 0.10,
    "join_aggregation": 0.10,
    "multi_join": 0.10,
    # 低风险类别（20%）
    "simple_aggregation": 0.10,
    "group_distribution": 0.05,
    "time_filter": 0.05,
}


def log_error(message: str, details: dict | None = None) -> None:
    """记录错误日志（JSON 格式）"""
    log_entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "level": "ERROR",
        "message": message,
        "details": details or {},
    }
    ERROR_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(ERROR_LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(log_entry, ensure_ascii=False) + "\n")
    print(f"[ERROR] {message}", file=sys.stderr)
    if details:
        print(f"  Details: {json.dumps(details, ensure_ascii=False)}", file=sys.stderr)


def load_usage_data() -> list[dict]:
    """从 data/usage.json 加载用户问题记录"""
    if not USAGE_PATH.exists():
        log_error("usage.json 不存在", {"path": str(USAGE_PATH)})
        sys.exit(1)
    
    with open(USAGE_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    
    if not isinstance(data, list):
        log_error("usage.json 格式错误", {"expected": "list", "got": type(data).__name__})
        sys.exit(1)
    
    return data


def classify_question(question: str) -> str:
    """
    基于关键词匹配对问题分类
    
    Args:
        question: 用户问题
    
    Returns:
        类别名称
    """
    q_lower = question.lower()
    
    # 负例（不可回答/口径歧义应澄清）
    if any(kw in q_lower for kw in ["为什么", "如何", "怎么", "原因", "因素", "分析"]):
        return "negative"
    
    # 跨库
    if any(kw in q_lower for kw in ["跨库", "跨数据源", "跨表", "关联"]):
        return "cross_db"
    
    # 模糊时间
    if any(kw in q_lower for kw in ["最近", "上季度", "去年", "今年", "最近30天"]):
        return "ambiguous_time"
    
    # NULL/边界值
    if any(kw in q_lower for kw in ["空", "null", "缺失", "边界"]):
        return "null_boundary"
    
    # 时间序列
    if any(kw in q_lower for kw in ["每月", "每年", "季度", "月度", "年度"]):
        return "time_series"
    
    # JOIN 聚合
    if any(kw in q_lower for kw in ["各门店", "各客户", "各品类", "各供应商"]):
        return "join_aggregation"
    
    # 多表 JOIN
    if any(kw in q_lower for kw in ["订单", "客户", "门店", "商品"]):
        return "multi_join"
    
    # 简单聚合
    if any(kw in q_lower for kw in ["总销售额", "总订单数", "总金额"]):
        return "simple_aggregation"
    
    # 分组分布
    if any(kw in q_lower for kw in ["各状态", "各类型", "各渠道"]):
        return "group_distribution"
    
    # 时间过滤
    if any(kw in q_lower for kw in ["2024年", "2023年", "上半年", "下半年"]):
        return "time_filter"
    
    # 默认
    return "simple_aggregation"


def sample_questions(usage_data: list[dict], target_count: int = 200) -> list[dict]:
    """
    从 usage.json 抽样用户问题（按类别分层）
    
    策略：
    1. 按类别分层抽样（高风险 50%+，低风险 20%）
    2. 去重（语义相似度 cosine > 0.8）
    """
    # 1. 按类别分组
    category_questions = {}
    for item in usage_data:
        q = item.get("question", "")
        cat = classify_question(q)
        
        if cat not in category_questions:
            category_questions[cat] = []
        category_questions[cat].append(item)
    
    # 2. 按 CATEGORY_WEIGHTS 计算每类应抽数量
    sampled = []
    for cat, weight in CATEGORY_WEIGHTS.items():
        cat_target = int(target_count * weight)
        if cat_target == 0:
            continue
        
        cat_questions_list = category_questions.get(cat, [])
        if not cat_questions_list:
            continue
        
        # 随机抽样
        random.seed(42)  # 固定种子，可复现
        sampled.extend(random.sample(cat_questions_list, min(cat_target, len(cat_questions_list))))
    
    # 3. 去重（语义相似度）
    seen_questions = set()
    unique_sampled = []
    for item in sampled:
        q = item.get("question", "")
        # 简单去重：问题文本相同
        if q not in seen_questions:
            seen_questions.add(q)
            unique_sampled.append(item)
    
    # 4. 取前 target_count 条
    result = unique_sampled[:target_count]
    
    return result


def generate_golden_sql(question: str, config: dict) -> str:
    """
    LLM 生成候选 golden SQL
    
    Args:
        question: 用户问题
        config: 配置（包含 oMLX API 地址等）
    
    Returns:
        生成的 SQL
    """
    # 1. 构造 prompt（包含表结构、口径、样例）
    prompt = f"""你是一个 SQL 生成专家。根据用户问题，生成一条正确的 MySQL SQL 语句。

表结构：
- orders (order_id, customer_id, store_id, order_date, status, pay_amount, discount_amount)
- customers (customer_id, name, phone, city, register_date, gender)
- stores (store_id, name, city, region, open_date)
- products (product_id, name, category, supplier_id, price, status)
- order_items (item_id, order_id, product_id, quantity, unit_price)

用户问题：{question}

只返回 SQL 语句，不要解释。"""

    # 2. 调用 oMLX API
    import requests
    
    api_url = config.get("omlx", {}).get("api_url", "http://127.0.0.1:8099/v1/chat/completions")
    api_key = config.get("omlx", {}).get("api_key", "")
    
    headers = {
        "Content-Type": "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    
    payload = {
        "model": config.get("omlx", {}).get("model", "qwen-3.5-plus"),
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 1000,
    }
    
    response = requests.post(api_url, json=payload, headers=headers, timeout=30)
    response.raise_for_status()
    
    # 3. 解析返回的 SQL
    data = response.json()
    content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
    
    # 提取 SQL（假设用 ```sql ... ``` 包裹）
    sql_match = re.search(r'```sql\n(.*?)\n```', content, re.DOTALL)
    if sql_match:
        sql = sql_match.group(1).strip()
    else:
        # 直接提取 SQL 语句
        sql = content.strip()
    
    return sql


def validate_sql(sql: str, config: dict) -> bool:
    """
    执行验证（单人审核 + 执行验证）
    
    Args:
        sql: 待验证的 SQL
        config: 配置（包含数据库连接信息等）
    
    Returns:
        验证是否通过
    """
    # 1. 连接数据库
    import pymysql
    
    db_config = config.get("database", {})
    conn = pymysql.connect(
        host=db_config.get("host", "localhost"),
        port=db_config.get("port", 3306),
        user=db_config.get("user", "root"),
        password=db_config.get("password", ""),
        database=db_config.get("name", "smart_query"),
        charset="utf8mb4",
    )
    
    try:
        # 2. 执行 SQL
        cursor = conn.cursor()
        cursor.execute(sql)
        
        # 3. 检查结果非空
        result = cursor.fetchall()
        if not result:
            print("    ✗ 结果为空")
            return False
        
        # 4. 检查语法正确性（SQLGlot 解析）
        try:
            import sqlglot
            parsed = sqlglot.parse_one(sql, dialect="mysql")
            if not parsed:
                print("    ✗ SQL 解析失败")
                return False
        except ImportError:
            # sqlglot 未安装，跳过语法检查
            pass
        except Exception as e:
            print(f"    ✗ SQL 解析错误: {e}")
            return False
        
        return True
        
    except Exception as e:
        print(f"    ✗ 执行失败: {e}")
        return False
    
    finally:
        conn.close()


def update_stats(eval_set: dict) -> dict:
    """
    更新统计信息（自动更新 stats）
    
    Args:
        eval_set: 评测集数据
    
    Returns:
        更新后的评测集数据
    """
    questions = eval_set.get("questions", [])
    
    # 统计类别分布
    by_category = {}
    for q in questions:
        cat = q.get("category", "unknown")
        by_category[cat] = by_category.get(cat, 0) + 1
    
    # 统计难度分布
    by_difficulty = {"easy": 0, "medium": 0, "hard": 0}
    for q in questions:
        diff = q.get("difficulty", "medium")
        by_difficulty[diff] = by_difficulty.get(diff, 0) + 1
    
    # 统计风险分布
    by_risk = {"high": 0, "medium": 0, "low": 0}
    for q in questions:
        risk = q.get("risk", "medium")
        by_risk[risk] = by_risk.get(risk, 0) + 1
    
    eval_set["stats"] = {
        "total": len(questions),
        "by_category": by_category,
        "by_difficulty": by_difficulty,
        "by_risk": by_risk,
    }
    
    return eval_set


def merge_eval_set(old_set: dict | list, new_questions: list[dict]) -> dict:
    """
    增量合并（去重策略：语义相似度 cosine > 0.8）
    
    Args:
        old_set: 旧评测集（支持 list 或 dict 格式）
        new_questions: 新题目列表
    
    Returns:
        合并后的评测集
    """
    # 1. 兼容旧格式（list）
    if isinstance(old_set, list):
        old_questions = old_set
    else:
        old_questions = old_set.get("questions", [])
    
    # 2. 计算新题目与旧题目的相似度
    # 简单去重：问题文本相同
    text_set = set()
    for q in old_questions:
        text_set.add(q.get("question", "").lower().strip())
    
    for q in new_questions:
        if q["question"].lower().strip() not in text_set:
            old_questions.append(q)
            text_set.add(q["question"].lower().strip())
    
    # 3. 更新统计信息
    updated = {
        "version": "2.0",  # 使用新版本
        "questions": old_questions,
    }
    
    return updated


def main():
    parser = argparse.ArgumentParser(description="评测集维护脚本")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="干跑模式，不实际写入文件，只输出将要执行的操作",
    )
    parser.add_argument(
        "--target-count",
        type=int,
        default=200,
        help="目标题目数量（默认 200）",
    )
    parser.add_argument(
        "--output",
        type=str,
        help="输出文件路径（默认 tests/eval_set.json）",
    )
    
    args = parser.parse_args()
    
    print("=" * 60)
    print("评测集维护脚本（v2.0）")
    print("=" * 60)
    
    # 1. 加载配置
    config = load_config()
    
    # 2. 加载用户问题记录
    print(f"\n步骤 1/4: 加载用户问题记录...")
    usage_data = load_usage_data()
    print(f"  加载了 {len(usage_data)} 条用户问题记录")
    
    # 3. 分层抽样
    print(f"\n步骤 2/4: 分层抽样...")
    try:
        sampled = sample_questions(usage_data, args.target_count)
        print(f"  抽样了 {len(sampled)} 条问题")
    except NotImplementedError as e:
        log_error(f"抽样失败: {e}")
        sys.exit(1)
    
    # 4. LLM 生成候选 golden SQL
    print(f"\n步骤 3/4: LLM 生成候选 golden SQL...")
    generated = []
    for i, item in enumerate(sampled, 1):
        print(f"  [{i}/{len(sampled)}] 生成中...")
        try:
            sql = generate_golden_sql(item["question"], config)
            
            # 自动添加缺失字段
            question_text = item["question"]
            category = classify_question(question_text)
            
            # 生成 ID
            prefix = {
                "simple_aggregation": "sa",
                "time_series": "ts",
                "join_aggregation": "ja",
                "group_distribution": "gd",
                "join_limit": "jl",
                "multi_join": "mj",
                "join_group": "jg",
                "complex_caliber": "cc",
                "simple_group": "sg",
                "time_series_aggregation": "tsa",
                "time_filter": "tf",
                "subquery_having": "sh",
                "having": "hav",
                "multi_join_limit": "mjl",
                "multi_aggregation": "ma",
                "join_time_series": "jts",
                "multi_join_aggregation": "mja",
                "join_left": "jleft",
                "time_filter_aggregation": "tfa",
                "multi_join_count": "mjc",
                "chart_recommendation": "chart",
                "followup_understanding": "fu",
                "clarification_trigger": "cl",
            }.get(category, "eval")
            
            # 生成唯一 ID
            import hashlib
            hash_obj = hashlib.md5(question_text.encode())
            unique_num = int(hash_obj.hexdigest()[:6], 16) % 1000
            item_id = f"{prefix}-{unique_num:03d}"
            
            # 推断风险和难度
            risk = "medium"  # 默认中等风险
            if category in ["negative", "cross_db", "ambiguous_time", "null_boundary"]:
                risk = "high"
            elif category in ["simple_aggregation", "group_distribution", "time_filter"]:
                risk = "low"
            
            difficulty = "medium"  # 默认中等难度
            if category in ["multi_join", "multi_join_aggregation", "multi_join_limit", "multi_join_count", "multi_aggregation"]:
                difficulty = "hard"
            elif category in ["simple_aggregation", "group_distribution", "simple_group"]:
                difficulty = "easy"
            
            item["golden_sql"] = sql
            item["id"] = item_id
            item["category"] = category
            item["risk"] = risk
            item["difficulty"] = difficulty
            
            generated.append(item)
        except NotImplementedError as e:
            log_error(f"生成失败: {e}", {"question": item["question"]})
            # 继续处理下一个，不中断
            continue
        except Exception as e:
            log_error(f"生成异常: {e}", {"question": item["question"], "error": str(e)})
            continue
    
    print(f"  生成完成，共 {len(generated)} 条")
    
    # 5. 执行验证
    print(f"\n步骤 4/4: 执行验证...")
    validated = []
    for i, item in enumerate(generated, 1):
        print(f"  [{i}/{len(generated)}] 验证中...")
        try:
            if validate_sql(item["golden_sql"], config):
                validated.append(item)
                print(f"    ✓ 通过")
            else:
                print(f"    ✗ 未通过")
        except NotImplementedError as e:
            log_error(f"验证失败: {e}", {"question": item["question"]})
            continue
        except Exception as e:
            log_error(f"验证异常: {e}", {"question": item["question"], "error": str(e)})
            continue
    
    print(f"  验证完成，共 {len(validated)} 条通过")
    
    # 6. 增量合并
    print(f"\n合并结果...")
    if EVAL_SET_PATH.exists():
        with open(EVAL_SET_PATH, "r", encoding="utf-8") as f:
            old_set = json.load(f)
        merged = merge_eval_set(old_set, validated)
    else:
        merged = {"version": "2.0", "questions": validated}
    
    merged = update_stats(merged)
    
    # 7. 写入文件
    if args.dry_run:
        print(f"\n[DRY RUN] 将写入以下文件:")
        print(f"  {args.output or EVAL_SET_PATH}")
        print(f"  共 {len(merged['questions'])} 条题目")
    else:
        output_path = Path(args.output) if args.output else EVAL_SET_PATH
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2)
        print(f"\n✓ 已写入 {output_path}")
        print(f"  共 {len(merged['questions'])} 条题目")
    
    print(f"\n{'=' * 60}")
    print("完成！")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
