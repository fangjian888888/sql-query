"""Model-safe metadata. Never include sample values or SQL in the profile."""
import re
import sqlglot
from sqlglot import exp

LABELS = dict(store_name='门店名称', month='月份', year='年份', region='地区', city='城市',
              product_name='商品名称', order_date='下单日期', order_id='订单编号', total_sales='销售额',
              order_count='订单数', sales='销售额', revenue='收入', customer_name='客户名称',
              category_name='品类', pay_amount='实付金额', quantity='数量', total_amount='总金额')


def _safe_sums(sql):
    # Only direct SUMs over known transaction fields in a single unjoined query.
    try:
        tree = sqlglot.parse_one(sql)
        if not isinstance(tree, exp.Select) or not tree.args.get('group'):
            return set()
        if any(tree.find(t) for t in (exp.Join, exp.Window, exp.Subquery, exp.CTE, exp.Distinct,
                                     exp.Rollup, exp.Cube, exp.GroupingSets, exp.Limit, exp.Offset)):
            return set()
        return {item.alias_or_name for item in tree.expressions if isinstance(item, exp.Alias)
                and isinstance(item.this, exp.Sum) and isinstance(item.this.this, exp.Column)
                and item.this.this.name.lower() in {'pay_amount', 'sales_amount', 'refund_amount'}}
    except Exception:
        return set()


def _kind(field, values):
    key = field.lower()
    if re.search(r'(^|_)(id|code|no|phone|zip|sku|uuid)$|编号|编码|号码|学号|邮编|电话', key):
        return 'id'
    if re.search(r'(^|_)(date|time|month|year|day|week|quarter|ym|period|dt)$|日期|时间|月份|季度|年份', key):
        return 'time'
    if values and all(isinstance(v, str) and re.fullmatch(r'\d{4}-\d{2}(-\d{2})?', v) for v in values):
        return 'time'
    if not values or not all(type(v) in (int, float) for v in values):
        return 'text'
    if re.search(r'百分比|%|_pct$|_percent$', key):
        return 'percent'
    if re.search(r'amount|revenue|price|sales$|金额|销售额|价格|单价|收入|利润|费用', key):
        return 'money'
    return 'number'


def profile_results(rows, sql, truncated=False):
    fields = dict.fromkeys(k for row in rows for k in row)
    sums = set() if truncated else _safe_sums(sql)
    columns = []
    for key in fields:
        values = [r[key] for r in rows if r.get(key) is not None]
        kind = _kind(key, values)
        columns.append(dict(name=key, label=LABELS.get(key.lower(), key), kind=kind,
                            nulls=len(rows)-len(values), distinct=len(set(map(str, values))),
                            additive=key in sums and kind in ('money', 'number')))
    return dict(columns=columns, row_count=len(rows), truncated=truncated)
