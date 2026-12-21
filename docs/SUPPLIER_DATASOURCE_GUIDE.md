# 供应商数据库数据源添加说明书

> 版本：1.0  
> 日期：2026-12-21  
> 适用：sql-query 数据源管理界面（http://localhost:8032/admin）  
> 目标：通过 Web 管理界面添加供应商数据库（supplier_db）

## 1. 前置条件

| 条件 | 说明 |
|------|------|
| **Web 服务运行** | http://localhost:8032（`python3 -m uvicorn src.web_main:app --host 0.0.0.0 --port 8032`） |
| **管理员账号** | 用户名：`admin`，密码：`660318Za`（或你设置的密码） |
| **供应商数据库已创建** | `supplier_db`（6 表：suppliers/supplier_products/purchase_orders/purchase_order_items/supplier_evaluations/supplier_payments） |
| **MySQL 运行** | localhost:3307（root/password） |

## 2. 登录管理界面

### 步骤

1. **打开管理界面**：浏览器访问 `http://localhost:8032/admin`
2. **输入凭据**：
   - 用户名：`admin`
   - 密码：`660318Za`
3. **点击登录**：提交后进入数据源管理页面

### 截图说明

```
┌─────────────────────────────────────┐
│  数据源管理 · 智能问数                │
│                                     │
│  用户名  [admin        ]            │
│  密码    [**********   ]            │
│                                     │
│  [登录]                             │
└─────────────────────────────────────┘
```

## 3. 添加数据源

### 步骤

1. **点击新增按钮**：页面右上角 `＋ 新增数据源`
2. **填写表单**（见下表）
3. **验证连接**：点击"验证连接"按钮，确认连接成功
4. **启用数据源**：验证成功后，启用数据源

### 表单填写（供应商数据库）

| 字段 | 填写值 | 说明 |
|------|--------|------|
| **数据源名称** | `supplier` | 字母、数字、下划线或短横线（pattern=`[A-Za-z0-9_\-]+`） |
| **数据库类型** | `MySQL` | 下拉选择 MySQL |
| **主机地址** | `localhost` | MySQL 主机地址（或 `127.0.0.1`） |
| **端口** | `3307` | MySQL 端口（Docker 映射端口） |
| **数据库 / Schema** | `supplier_db` | 供应商数据库名 |
| **只读用户名** | `root` | MySQL 用户名（生产建议只读账号） |
| **凭据方式** | `输入数据库密码` | 下拉选择"输入数据库密码" |
| **数据库密码** | `password` | MySQL 密码（每次保存都需重新输入） |

### 表单截图说明

```
┌─────────────────────────────────────┐
│  新增数据源                          │
│                                     │
│  数据源名称    [supplier      ]     │
│  数据库类型    [MySQL      ▼]       │
│  主机地址      [localhost   ]       │
│  端口          [3307        ]       │
│  数据库/Schema [supplier_db ]       │
│  只读用户名    [root        ]       │
│  凭据方式      [输入数据库密码 ▼]    │
│  数据库密码    [**********  ]       │
│                                     │
│  [验证连接]  [保存]                 │
└─────────────────────────────────────┘
```

## 4. 配置查询范围（表权限）

### 步骤

1. **选择数据源**：在数据源列表中点击刚添加的 `supplier`
2. **配置查询范围**：在"配置查询范围"区域，选择允许查询的表
3. **全选表**：点击"全选当前结果"（或逐个勾选）
4. **保存表权限**：点击"保存表权限"按钮
5. **刷新索引**（可选）：点击"刷新索引"按钮，重建向量索引

### 表权限清单（供应商数据库 6 表）

| 表名 | 说明 | 是否允许 |
|------|------|---------|
| `suppliers` | 供应商主表 | ✅ 允许 |
| `supplier_products` | 供应商商品关系表 | ✅ 允许 |
| `purchase_orders` | 采购订单主表 | ✅ 允许 |
| `purchase_order_items` | 采购订单明细表 | ✅ 允许 |
| `supplier_evaluations` | 供应商评估表 | ✅ 允许 |
| `supplier_payments` | 供应商付款表 | ✅ 允许 |

### 截图说明

```
┌─────────────────────────────────────┐
│  配置查询范围                        │
│  新增或选择数据源后，在这里管理表权限与索引 │
│                                     │
│  [✓] 全选当前结果  [搜索表名...]    │
│                                     │
│  [✓] suppliers                     │
│  [✓] supplier_products             │
│  [✓] purchase_orders               │
│  [✓] purchase_order_items          │
│  [✓] supplier_evaluations          │
│  [✓] supplier_payments             │
│                                     │
│  [刷新索引]  [保存表权限]           │
└─────────────────────────────────────┘
```

## 5. 验证数据源

### 步骤

1. **返回首页**：访问 `http://localhost:8032/`
2. **选择数据源**：在数据源下拉框选择 `supplier（supplier_db）`
3. **输入问题**：例如"有多少个供应商？"
4. **点击查询**：提交问题，查看结果

### 验证问题示例

| 问题 | 预期 SQL | 预期结果 |
|------|---------|---------|
| 有多少个供应商？ | `SELECT COUNT(*) FROM suppliers` | 50 |
| 采购订单总额是多少？ | `SELECT SUM(total_amount) FROM purchase_orders` | 25,795,587.5 |
| 供应商类别分布？ | `SELECT category, COUNT(*) FROM suppliers GROUP BY category` | 各类别计数 |
| 供应商平均评分是多少？ | `SELECT AVG(rating) FROM suppliers` | 3.0-5.0 |

## 6. 常见问题（FAQ）

### Q1：验证连接失败怎么办？

**A**：检查以下项：
- MySQL 是否运行（`docker ps | grep nl2sql-mysql`）
- 主机地址/端口是否正确（localhost:3307）
- 用户名/密码是否正确（root/password）
- 数据库名是否正确（supplier_db）

### Q2：保存表权限后，问数还是失败？

**A**：检查以下项：
- 数据源是否已启用（管理界面查看数据源状态）
- 表权限是否已保存（点击"保存表权限"）
- 向量索引是否已刷新（点击"刷新索引"）
- 首页数据源下拉框是否选择了 `supplier`

### Q3：每次保存都要重新输入密码？

**A**：是的，这是安全设计（密码不持久化在表单中）。生产环境建议使用"引用服务端环境变量"方式（`password_env`），通过 `SQL_QUERY_DB_` 前缀环境变量或 `SQL_QUERY_CREDENTIAL_KEY`（Fernet）加密存储。

### Q4：如何删除数据源？

**A**：在管理界面数据源列表中，点击数据源的"删除"按钮（注意：默认数据源不能删除）。

## 7. 完整流程图

```mermaid
graph TD
    A[打开 http://localhost:8032/admin] --> B[登录 admin/660318Za]
    B --> C[点击 ＋ 新增数据源]
    C --> D[填写表单]
    D --> E[验证连接]
    E -->|成功| F[配置查询范围]
    E -->|失败| D
    F --> G[全选 6 表]
    G --> H[保存表权限]
    H --> I[刷新索引（可选）]
    I --> J[启用数据源]
    J --> K[返回首页选择 supplier 数据源]
    K --> L[输入问题验证]
```

## 8. 配置对照表（config.yaml vs 管理界面）

| 配置项 | config.yaml（方式 A） | 管理界面（方式 B） |
|--------|---------------------|-------------------|
| **数据源名称** | `datasources.supplier` | 数据源名称：`supplier` |
| **数据库类型** | `db_type: mysql` | 数据库类型：MySQL |
| **主机地址** | `host: localhost` | 主机地址：`localhost` |
| **端口** | `port: 3307` | 端口：`3307` |
| **数据库名** | `database: supplier_db` | 数据库/Schema：`supplier_db` |
| **用户名** | `user: root` | 只读用户名：`root` |
| **密码** | `password: password` | 数据库密码：`password` |
| **表权限** | `datasets.supplier_db.tables` | 配置查询范围（全选 6 表） |

**说明**：
- **方式 A（config.yaml）**：适合开发/测试（配置文件管理）
- **方式 B（管理界面）**：适合生产（Web 界面管理，密码加密存储）

## 9. 一句话总结

> **通过数据源管理界面添加供应商数据库**：登录 `http://localhost:8032/admin` → 点击"＋ 新增数据源" → 填写表单（name=supplier / db_type=MySQL / host=localhost / port=3307 / database=supplier_db / user=root / password=password）→ 验证连接 → 配置查询范围（全选 6 表）→ 保存表权限 → 启用数据源 → 返回首页选择 supplier 数据源验证。

**说明书完成！** 按照步骤操作即可通过 Web 管理界面添加供应商数据库。
