# 多数据库组合查询第二档实施方案

## 目标
支持跨数据库的组合聚合查询（如"某供应商所有订单的净销售额"），要求：
- 异构数据库兼容（MySQL/PostgreSQL/其他）
- 千万级数据性能（聚合下推，不全量拉取）
- 泛化性（数据驱动，不写死表名）
- 鲁棒性（治理门禁、键域校验、防 fanout）

## 核心架构
```
用户问题 → 跨库意图识别 → 关系解析 → 分库聚合下推 → 应用层合并 → 结果
```

关键：**每个库先 GROUP BY 聚合到维度粒度，只返回聚合行（小数据集），应用层 join 聚合结果做最终 SUM**。

## 模块设计

### 1. cross_ds_relationships.yaml（新增）
跨库关系定义，绑定语义实体而非物理表（泛化）：
```yaml
version: "1.0"
relationships:
  - id: rel_001
    display_name: "订单供应商关系"
    left: {entity: order_fact, column: supplier_id}
    right: {entity: supplier_product, column: supplier_id}
    cardinality: many_to_one
    key_domain: supplier_id
    approved: true
```

### 2. cross_query.py（新增，核心）
- `MultiDatasourceExecutor`：多连接管理器
- `plan_cross_datasource_query`：跨库查询规划
- `aggregate_per_datasource`：分库聚合下推
- `join_aggregations`：应用层合并聚合结果

### 3. 扩展现有模块
- `query_plan.py`：识别跨库问题，输出多步计划（已有 cross_datasource 检测）
- `query_compiler.py`：支持带 datasource 的 CTE（分库聚合）
- `sql_policy.py`：允许受控跨库表引用
- `permissions.py`：逐库应用行级/列级权限
- `db.py`：多连接管理器

### 4. governed_answer.py
跨库治理链路（关系审批通过才走）

## 实施步骤
1. cross_ds_relationships.yaml + 加载器
2. cross_query.py 核心执行器（先不接治理，验证链路）
3. 扩展 query_compiler 支持分库聚合
4. 扩展 sql_policy 允许受控跨库
5. 扩展 permissions 逐库权限
6. 接 governed_answer 治理链路
7. 测试（unit + integration）
8. 评测（eval_set 增加跨库 case）

## 性能保障
- 聚合下推：各库 GROUP BY，只返回聚合行
- 应用层 join 聚合结果（小数据集）
- 异构方言：各库用各自方言聚合（db.py 抽象）

## 鲁棒性保障
- 键域校验：关联键同域才 join
- 防 fanout：基数校验，多对一才安全
- 审批门禁：关系未审批不生效
- 权限逐库：避免越权
