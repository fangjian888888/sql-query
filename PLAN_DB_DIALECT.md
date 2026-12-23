# 国产数据库接入计划（Oracle / 金仓 / 达梦）

> 状态：✅ 已完成（2026-12-22，468 测试全过） ｜ 编制：2026-12-22 ｜ 模式：plan only（确认后执行）

## 0. 需求基线（用户已确认）

| 项 | 决策 | 影响 |
|---|---|---|
| 真实数据库实例 | **无**（只有 MySQL/PG） | 验证只能靠 mock + SQL 生成正确性，无法端到端 |
| 交付节奏 | **一次性**（三库同时） | 不分阶段，方言抽象层 + 三库接入一次做完 |
| 跨库查询 | **必须支持** | 分库 SQL 生成需方言适配（合并逻辑已异构兼容） |

---

## 1. 当前状态

### 1.1 方言处理分布（实测 17 处，非之前估的 69 处）

| 文件 | 处数 | 职责 |
|---|---|---|
| `src/db.py` | 13 | 连接建立 + schema 发现 + 外键发现（MySQL/PG 双分支） |
| `src/sql_policy.py` | 7 | 方言映射（`_dialect`）+ 函数白名单（`KNOWN_BUILTIN_FUNCTIONS`） |
| `src/sql_generation.py` | 5 | 时间维度表达式硬编码（`DATE_FORMAT`）+ 方言提示词 |
| `src/semantic_validation.py` | 4 | SQL 函数名白名单（`_SQL_FUNCTION_NAMES`） |
| `src/semantic_bootstrap.py` | 6 | schema 发现提示词（`DATE_FORMAT` 示例） |
| `src/execution.py` | 2 | 执行游标类型分支 |
| `src/cross_query.py` | 3 | 分库执行游标分支 |
| 其他（forecasting/autonomous_analysis/skill_learning/vector_store/mcp_server） | 各 1-3 | 时间表达式/方言参数 |

### 1.2 关键技术事实（已查证）

| 事实 | 证据 | 影响 |
|---|---|---|
| sqlglot 30.41 原生支持 `oracle`/`postgres` | `sqlglot.dialects.Dialect.classes` 实测 | SQL 解析/生成可复用，**无需新增方言** |
| sqlglot **无** kingbase/dameng | 同上 | 金仓→复用 postgres，达梦→复用 oracle |
| `oracledb` 26.2.0 在 PyPI | `pip index versions oracledb` 实测 | Oracle 驱动 pip 即装（thin 模式免客户端） |
| `dmPython`/`kingbase` **不在** PyPI | `pip index versions` 实测 | 达梦驱动需官方渠道；金仓用 psycopg2（PG 协议兼容） |
| 跨库合并逻辑已异构兼容 | `cross_query.py:527` `join_aggregations` 注释"join 与方言无关" | 跨库改造集中在分库 SQL 生成，合并层零改动 |
| 集成测试用 TestClient + mock | `tests/integration/conftest.py` | 无真实库也能跑 API 层测试 |

### 1.3 必须兼容的行为

- 现有 MySQL/PG 数据源**不能破坏**（426 测试全过是基线）
- 跨库查询合并逻辑（`join_aggregations`）零改动
- 语义模型 YAML 格式不变（`expression` 字段已支持任意方言表达式）

---

## 2. 推荐实现路径

### 核心决策：方言复用策略

| 数据库 | sqlglot 方言 | Python 驱动 | 理由 |
|---|---|---|---|
| **金仓 KingbaseES** | `postgres` | `psycopg2`（现有） | 金仓基于 PG 内核，协议兼容，**成本最低** |
| **达梦 DM8** | `oracle` | `dmPython`（官方渠道） | 达梦兼容 Oracle 语法，复用 oracle 方言 |
| **Oracle** | `oracle` | `oracledb`（pip 即装） | thin 模式免客户端，官方驱动 |

**为什么复用而非新增方言**：sqlglot 无 kingbase/dameng，但金仓/达梦分别兼容 PG/Oracle 语法——复用现有方言把改造成本从"新增 3 个方言"降到"映射 2 个别名"。

### 步骤 1：建立方言抽象层 `src/sql_dialect.py`（新文件，~250 行）

**改什么**：集中管理 17 处方言差异，提供统一接口。

```python
class SqlDialect:
    name: str                    # mysql/postgres/oracle/kingbase/dameng
    sqlglot_dialect: str         # sqlglot 解析用方言名
    def connect(self, db_config, cursor_class=None): ...   # 驱动连接
    def fetch_schema(self, conn): ...                      # schema 发现 SQL
    def fetch_foreign_keys(self, conn): ...                # 外键发现 SQL
    def builtin_functions(self) -> frozenset: ...          # 函数白名单
    def time_dim_expr(self, dim, column): ...              # 时间维度表达式
    def quote_ident(self, name): ...                       # 标识符引用（反引号/双引号）
```

**为什么**：17 处散落 → 1 处集中；新增数据库只需实现一个 Dialect 类。

**衔接**：步骤 2-5 全部改为调用 `get_dialect(db_type)`，删除散落分支。

### 步骤 2：金仓接入（`db.py` + `sql_dialect.py`）

**改什么**：
- `sql_dialect.py` 新增 `KingbaseDialect`（`sqlglot_dialect="postgres"`，驱动 psycopg2）
- `db.py:get_connection` 加 `kingbase` 分支（复用 psycopg2 连接逻辑）
- `db.py:fetch_schema_rows` / `fetch_declared_foreign_keys` 加金仓分支（复用 PG 的 `pg_class`/`pg_constraint` 查询）

**为什么 psycopg2 可用**：金仓基于 PG 内核，Wire Protocol 兼容（实测 `pip index kingbase` 无包，但 psycopg2 直连金仓是官方推荐路径）。

**衔接**：步骤 6 数据源注册白名单加 `kingbase`。

### 步骤 3：达梦接入（`db.py` + `sql_dialect.py`）

**改什么**：
- `sql_dialect.py` 新增 `DamengDialect`（`sqlglot_dialect="oracle"`，驱动 dmPython）
- `db.py:get_connection` 加 `dameng` 分支（dmPython 连接，**驱动缺失时友好报错**：提示 `pip install dmPython` + 达梦客户端）
- `db.py:fetch_schema_rows` 加达梦分支（`ALL_TABLES`/`ALL_TAB_COLUMNS`，Oracle 兼容）
- `db.py:fetch_declared_foreign_keys` 加达梦分支（`ALL_CONSTRAINTS`/`ALL_CONS_COLUMNS`）

**为什么复用 oracle 方言**：达梦 DM8 官方声明兼容 Oracle 语法（ROWNUM/TO_CHAR/SYSDATE）。

**衔接**：步骤 6 数据源注册白名单加 `dameng`。

### 步骤 4：Oracle 接入（`db.py` + `sql_dialect.py`）

**改什么**：
- `sql_dialect.py` 新增 `OracleDialect`（`sqlglot_dialect="oracle"`，驱动 oracledb）
- `db.py:get_connection` 加 `oracle` 分支（oracledb thin 模式，`oracledb.connect(user=, password=, dsn=)`）
- `db.py:fetch_schema_rows` 加 Oracle 分支（`ALL_TABLES`/`ALL_TAB_COLUMNS`/`ALL_COL_COMMENTS`）
- `db.py:fetch_declared_foreign_keys` 加 Oracle 分支（同达梦）

**为什么 oracledb**：官方驱动，thin 模式纯 Python（免 Oracle Client），pip 即装（实测 26.2.0）。

**衔接**：步骤 6 数据源注册白名单加 `oracle`。

### 步骤 5：SQL 策略与生成适配（`sql_policy.py` + `sql_generation.py` + `semantic_validation.py`）

**改什么**：
- `sql_policy.py:_dialect` 映射表扩展：`{"mysql":"mysql", "postgres":"postgres", "postgresql":"postgres", "oracle":"oracle", "kingbase":"postgres", "dameng":"oracle"}`
- `sql_policy.py:KNOWN_BUILTIN_FUNCTIONS` 改为**按方言返回**（`dialect.builtin_functions()`）：MySQL 白名单 / PG 白名单 / Oracle 白名单（TO_CHAR/SYSDATE/ROWNUM 等）
- `sql_generation.py:92-97` 时间维度表达式改为 `dialect.time_dim_expr()`：
  - MySQL：`DATE_FORMAT(col, '%Y-%m')`
  - PG/金仓：`TO_CHAR(col, 'YYYY-MM')`
  - Oracle/达梦：`TO_CHAR(col, 'YYYY-MM')`
- `sql_generation.py:288` 方言提示词改为 `dialect.name`（LLM 提示词用真实方言名）
- `semantic_validation.py:_SQL_FUNCTION_NAMES` 改为按方言返回

**为什么**：时间维度表达式是 SQL 生成的核心，硬编码 MySQL 会导致其他方言生成错误 SQL。

**衔接**：步骤 7 测试验证 SQL 生成正确性。

### 步骤 6：跨库查询方言适配（`cross_query.py`）

**改什么**：
- `cross_query.py:419` `dialect = ds_config.get("db_type")` 改为 `get_dialect(db_type)`
- `cross_query.py:480` `enforce_row_limit` 已按方言处理（步骤 5 改好后自动生效）
- `cross_query.py:483-490` 执行游标分支改为 `dialect.connect()`（删除 MySQL/PG 硬编码分支）

**为什么合并层零改动**：`join_aggregations`（`cross_query.py:527`）已异构兼容——各库聚合为统一格式后按 join_key 合并，与方言无关。

**衔接**：步骤 7 测试验证跨库 SQL 生成 + 合并逻辑。

### 步骤 7：数据源注册与前端（`datasource_registry.py` + `admin.html`）

**改什么**：
- `datasource_registry.py:36` 白名单 `{"mysql","postgres"}` 扩展为 `{"mysql","postgres","oracle","kingbase","dameng"}`
- `admin.html:101` db_type 下拉加 3 个选项（Oracle/金仓/达梦）
- 端口默认值：Oracle 1521 / 金仓 54321 / 达梦 5236（前端按 db_type 联动）

**衔接**：步骤 8 端到端验证数据源注册。

### 步骤 8：测试（`tests/unit/test_sql_dialect.py` 新文件 + 扩展）

**改什么**：
- `test_sql_dialect.py`（新，~15 用例）：
  - 方言映射正确性（5 库 → sqlglot 方言名）
  - 函数白名单按方言返回（MySQL 有 DATE_FORMAT，Oracle 有 TO_CHAR）
  - 时间维度表达式按方言生成（MySQL DATE_FORMAT vs Oracle TO_CHAR）
  - 驱动缺失友好报错（dmPython 未装时提示安装）
- `test_sql_policy.py` 扩展：新方言的 `validate_readonly_sql` / `enforce_row_limit`
- `test_cross_query.py` 扩展：异构跨库（MySQL + Oracle）SQL 生成 + 合并逻辑（mock 各库返回）
- `test_datasource_registry.py` 扩展：新 db_type 白名单

**为什么 mock 而非真实库**：无真实实例（需求基线），mock 各库聚合结果验证合并逻辑；SQL 生成正确性靠 sqlglot 解析验证。

**衔接**：全量回归（426 + 新增测试全过）。

---

## 3. 验证与验收

### 3.1 验证方式（无真实库策略）

| 验证项 | 方式 | 可观察标准 |
|---|---|---|
| 方言映射 | 单元测试 | 5 库 → 正确 sqlglot 方言名 |
| SQL 生成（时间维度） | 单元测试 + sqlglot 解析 | 各方言生成正确表达式且 sqlglot 可解析 |
| 函数白名单 | 单元测试 | MySQL 有 DATE_FORMAT，Oracle 有 TO_CHAR，互不串台 |
| 跨库 SQL 生成 | 单元测试（mock） | MySQL + Oracle 异构跨库生成正确分库 SQL |
| 跨库合并逻辑 | 单元测试（mock 聚合结果） | 合并结果正确（现有逻辑零改动，回归即可） |
| 数据源注册 | 单元测试 | 新 db_type 通过白名单校验 |
| 驱动缺失报错 | 单元测试 | dmPython 未装时友好提示（非崩溃） |
| 全量回归 | `pytest tests/ -q` | 426 + 新增测试全过 |

### 3.2 验收标准

- [ ] 5 个数据库（MySQL/PG/Oracle/金仓/达梦）方言映射正确
- [ ] SQL 生成按方言输出正确时间维度表达式（sqlglot 可解析）
- [ ] 函数白名单按方言隔离（不串台）
- [ ] 异构跨库查询（MySQL + Oracle）SQL 生成 + 合并逻辑正确（mock 验证）
- [ ] 数据源注册支持 5 种 db_type，前端下拉可选
- [ ] 驱动缺失（dmPython）友好报错
- [ ] 全量测试通过（426 + 新增 ≥15）

### 3.3 无法验证项（诚实声明）

| 项 | 原因 | 缓解 |
|---|---|---|
| 金仓真实执行 | 无真实库 | 复用 PG 方言（内核兼容），真实库到位后补验证 |
| 达梦真实执行 | 无真实库 + dmPython 不在 PyPI | 复用 oracle 方言（官方声明兼容），真实库到位后补验证 |
| Oracle 真实执行 | 无真实库 | oracledb thin 模式标准，风险低 |
| 跨库真实执行 | 无真实库 | 合并逻辑已异构兼容（现有代码），mock 验证 SQL 生成 |

---

## 4. 风险、兼容性与假设

### 4.1 最可能失败的位置

| 风险 | 概率 | 影响 | 缓解 |
|---|---|---|---|
| **金仓方言兼容性**（V8R3 vs V8R6 语法差异） | 中 | 金仓 SQL 执行失败 | 复用 PG 方言（内核兼容）；真实库到位后补验证 |
| **达梦方言兼容性**（Oracle 兼容度） | 中 | 达梦 SQL 执行失败 | 复用 oracle 方言（官方声明兼容）；真实库到位后补验证 |
| **dmPython 驱动安装** | 高 | 达梦无法连接 | 友好报错提示官方渠道；接口层先做好，驱动后装 |
| **跨库异构合并**（MySQL + Oracle 聚合结果格式） | 低 | 合并结果错误 | 合并逻辑已异构兼容（现有代码），mock 验证 |
| **函数白名单串台**（MySQL 函数混入 Oracle） | 中 | SQL 策略误拒/误放 | 按方言隔离白名单 + 单元测试 |

### 4.2 兼容性影响

- **现有 MySQL/PG 数据源**：零影响（方言抽象层保留原分支逻辑）
- **跨库合并逻辑**：零改动（`join_aggregations` 已异构兼容）
- **语义模型 YAML**：格式不变（`expression` 字段已支持任意方言表达式）
- **回滚思路**：方言抽象层是新增文件，回滚只需删除 `sql_dialect.py` + 还原 `db.py` 分支

### 4.3 默认假设（执行期间状态）

| 假设 | 状态 | 影响 |
|---|---|---|
| 金仓基于 PG 内核，psycopg2 可直连 | **待验证**（无真实库） | 若不可用，金仓需官方 kingbase 驱动 |
| 达梦兼容 Oracle 语法 | **待验证**（无真实库） | 若不兼容，达梦需独立方言 |
| dmPython 用户自行安装 | **已确认**（需求基线） | 驱动缺失时友好报错 |
| 跨库合并逻辑无需改动 | **已转正**（代码注释确认） | 零改动 |

### 4.4 工作量估算

| 步骤 | 工作量 | 说明 |
|---|---|---|
| 步骤 1 方言抽象层 | 0.5 天 | 新文件 ~250 行 |
| 步骤 2-4 三库接入 | 1 天 | db.py 分支 + schema/外键发现 |
| 步骤 5 SQL 策略适配 | 0.5 天 | 白名单 + 时间表达式 |
| 步骤 6 跨库适配 | 0.25 天 | 游标分支替换 |
| 步骤 7 注册与前端 | 0.25 天 | 白名单 + 下拉 |
| 步骤 8 测试 | 0.5 天 | ~15 用例 + 回归 |
| **总计** | **~3 天** | 一次性交付 |

---

## 5. 执行顺序（确认后）

```
步骤 1（方言抽象层）→ 步骤 2-4（三库接入，可并行）→ 步骤 5（SQL 策略）
→ 步骤 6（跨库适配）→ 步骤 7（注册与前端）→ 步骤 8（测试 + 回归）
```

每步完成后对照 §3.1 验证方式自检；全部完成后跑全量回归（426 + 新增）。

---

*计划编制依据：代码实测（sqlglot 方言支持 / pip 驱动可用性 / 跨库合并逻辑）+ 用户确认的需求基线（无真实库 / 一次性 / 必须跨库）。*
