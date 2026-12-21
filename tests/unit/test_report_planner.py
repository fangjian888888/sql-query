import pytest
from src.report_planner import rule_plan,validate_plan
from src.result_profiler import profile_results

@pytest.mark.parametrize('question,layout',[
 ('总销售额是多少','kpi'),('销售额前五家门店排名','rank'),('各店每月销售额对比','pivot'),('最近每月销售额变化趋势','trend'),('按地区统计销售额','group'),('各门店销售额与订单数对比','multi'),('列出所有订单','detail'),('各地区销售额','group'),('最高销售额','rank'),('每天收入趋势','trend'),('按门店汇总收入','group'),('各门店季度销售额对比','pivot'),('订单编号清单','detail'),('比较地区和月份销售额','pivot'),('商品销售额前十','rank'),('月度收入变化','trend'),('各品类收入统计','group'),('查询营业收入','kpi'),('销售额和订单数','multi'),('列出订单和客户详情','detail'),('查询本月营业收入总额','kpi'),('门店销售额排行','rank')])
def test_rule_layout(question,layout):
 rows=[{'store_name':'A','month':'2026-01','total_sales':3.0,'order_count':2},{'store_name':'B','month':'2026-02','total_sales':4.0,'order_count':3}]
 p=profile_results(rows,'SELECT store_name, month, SUM(pay_amount) AS total_sales, COUNT(*) AS order_count FROM orders GROUP BY store_name,month')
 assert rule_plan(question,p)['layout']==layout

def test_metadata_has_no_data_values():
 p=profile_results([{'customer_name':'Secret Person','phone':'123456789'}],'SELECT * FROM t')
 assert 'Secret Person' not in str(p) and '123456789' not in str(p)

def test_id_is_not_numeric():
 p=profile_results([{'order_id':12345,'sales':1.0}],'SELECT order_id, SUM(sales) AS sales FROM t GROUP BY order_id')
 assert p['columns'][0]['kind']=='id'
