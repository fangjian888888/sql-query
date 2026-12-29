# Changelog

All notable changes to the sql-query project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- 评测集 schema 校验机制（`tests/eval_set.schema.json`）
- 评测集维护脚本（`scripts/refresh_eval_set.py`）
- 日志归档脚本（`scripts/archive_logs.py`）
- CI 集成评测集校验步骤

### Changed
- 评测集结构从扁平数组升级为嵌套结构（version + questions + stats）
- 类别分布从 23 个类别扩展为按风险加权（高风险 50%+，低风险 20%）

### Deprecated
- 暂无

### Removed
- 暂无

### Fixed
- 暂无

### Security
- 暂无

---

## [2.0.0] - 2026-12-29

### Added
- 多用户生产化改造（v5.0.0）：登录/角色/范围/审计/权限
- 统一权限组件 `permission_enforcer`（包级，全数据源共享）
- 数据源配置热加载（`config.yaml` 变更无需重启）
- 表达式维度 SQL 生成（CASE_WHEN 语法）
- 跨数据源指标定义（`semantic_layer` 的 `metrics` 注册表）
- 跨数据源维度对齐（`dimensions` 全局字典）
- 事实/维度表类型区分（`fact_tables` / `dimension_tables`）
- 数据源级语义定义（`semantic_layer` 按数据源分组）
- 维度层级支持（`hierarchy` 字段）
- 维度别名（`aliases` 字段）
- 业务口径定义（`caliber` 字段）
- 业务术语管理（`terms.yaml`）

### Changed
- 语义层从单一文件升级为按数据源分组
- 维度表获取逻辑：从 `all_tables` 改为 `dimension_tables` + `fact_tables` 分离

### Fixed
- 全球供应链数据源配置修复（`good_supplier` → `supplier`）
- 京东数据源配置移除（`jd` 未注册在 `DATASOURCES` 中）
- README 数据源展示修复（`good_buyer` → `buyer`）

---

## [1.0.0] - 2026-12-21

### Added
- 初始版本发布
- 基础查询能力（`/ask`、`/ask-multi`）
- 权限管理（三角色：admin/management/business）
- 审计日志
- 监控规则（`deploy/alert_rules.yml`、`deploy/prometheus.yml`、`deploy/grafana/`）

---

## 版本命名规范

- **主版本号**（X.0.0）：重大变更，如语义层结构重构、权限体系重构
- **次版本号**（0.X.0）：新增功能，如新增数据源、新增维度类别
- **修订号**（0.0.X）：bug 修复、性能优化

---

## 标签规范

- `added`：新增功能
- `changed`：功能修改
- `deprecated`：已废弃
- `removed`：已删除
- `fixed`：bug 修复
- `security`：安全修复
