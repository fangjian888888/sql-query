# Commit Convention

本项目遵循 [Conventional Commits](https://www.conventionalcommits.org/) 规范。

## 格式

```
type(scope): message

description
```

## 类型（type）

| 类型 | 说明 |
|---|---|
| `feat` | 新增功能 |
| `fix` | 修复 bug |
| `docs` | 文档更新 |
| `style` | 代码格式调整（不影响功能） |
| `refactor` | 重构（既不新增功能也不修复 bug） |
| `perf` | 性能优化 |
| `test` | 测试相关 |
| `chore` | 构建过程或辅助工具的变动 |

## 范围（scope）

范围表示影响的模块，建议取值：

| 范围 | 说明 |
|---|---|
| `eval` | 评测集相关 |
| `vqr` | 已验证查询（Verified Query Repository）相关 |
| `terms` | 业务术语管理 |
| `calibers` | 口径定义 |
| `permissions` | 权限管理 |
| `datasource` | 数据源配置 |
| `semantic` | 语义层（指标/维度/口径） |
| `scripts` | 脚本工具 |
| `ci` | CI 配置 |
| `docs` | 文档 |

## 示例

### 新增功能

```
feat(semantic): 添加指标口径定义支持

- 在 semantic_layer 中添加口径定义字段
- 指标口径从 config.yaml 迁至 semantic_layer
- 支持动态加载维度定义
```

### 修复 bug

```
fix(permissions): 修复管理员删除用户后权限残留问题

- 删除用户时同时清理其权限配置
- 确保删除操作触发审计日志
- 增加权限回收测试用例
```

### 文档更新

```
docs(changelog): 添加 v2.0.0 版本变更记录

- 记录语义层结构重构
- 记录权限体系调整
```

## 规则

1. **type 必须有效**：必须是上表定义的类型之一
2. **scope 必须有效**：必须是上表定义的范围之一
3. **message 使用中文**：简要描述做了什么（不超过 50 字）
4. **description 使用中文**：详细描述变更内容（可选）
5. **commit 必须使用 `feat`/`fix` 等前缀**：不允许无前缀

## 校验

CI 会校验 commit message 格式：

```bash
# 校验最近一次 commit
python3 scripts/validate_commit_message.py

# 校验所有 commit（PR 范围）
python3 scripts/validate_commit_message.py --range origin/main..HEAD
```

## 关联链接

- [Conventional Commits](https://www.conventionalcommits.org/)
- [Semantic Versioning](https://semver.org/)
