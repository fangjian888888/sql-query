# 智能问数业务知识（历史记录；当前知识治理以 YAML 语义模型及本地向量索引为准）

> 这些知识从 sql_generation.py 的 BUSINESS_RULES 抽取扩展而来。
> 本文件保留早期知识整理内容，不再灌入 graphiti。现行实现使用 YAML 语义模型、口径/术语文件与本地 Chroma 检索。

## 口径规则

### 销售额口径
统计销售额只算 status=2（已支付）的订单。订单状态 status 枚举：1=待支付 2=已支付 3=已退款 4=已取消。问"销售额""总销售额""销售金额"时，必须加 WHERE status=2 过滤，否则会把待支付/退款/取消的订单也算进去，导致结果虚高。

### pay_amount 口径
pay_amount 是实付金额（元），含运费不含优惠，仅 status=2 时有意义。非 status=2 的订单 pay_amount 为 0。

### 净销售额口径
退款单独存在 refunds 表：净销售额 = 销售额(status=2) - 退款金额。问"净销售额""扣除退款"时，需要关联 refunds 表。

## 表关系

### orders 与 customers 的关系
orders.customer_id 关联 customers.customer_id（多对一），一个客户可以有多笔订单。

### orders 与 stores 的关系
orders.store_id 关联 stores.store_id（多对一），一个门店可以有多笔订单。stores.region 是大区（华东/华北/华南等）。

### order_items 与 orders 的关系
order_items.order_id 关联 orders.order_id（多对一），一个订单可以有多个商品明细。order_items.product_id 关联 products.product_id。

## 样例问答

### 样例：总销售额是多少
问题：总销售额是多少
SQL：SELECT SUM(pay_amount) AS total_sales FROM orders WHERE status = 2
说明：销售额只算 status=2（已支付）。

### 样例：各门店的销售额
问题：各门店的销售额
SQL：SELECT s.name AS store_name, SUM(o.pay_amount) AS sales_amount FROM stores s JOIN orders o ON o.store_id = s.store_id WHERE o.status = 2 GROUP BY s.name ORDER BY sales_amount DESC
说明：按门店分组统计销售额，只算 status=2。

### 样例：各大区的订单数
问题：各大区的订单数
SQL：SELECT s.region, COUNT(*) AS order_count FROM orders o JOIN stores s ON o.store_id = s.store_id WHERE o.status = 2 GROUP BY s.region
说明：按大区统计订单数，只算 status=2（已支付）。
