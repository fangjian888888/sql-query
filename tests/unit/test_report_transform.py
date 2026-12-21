import pytest
from src.result_profiler import profile_results
from src.report_planner import rule_plan, validate_plan
from src.report_transform import transform
from src.report_validator import compatible

ROWS=[{'store_name':'A','month':'2026-01','total_sales':12.5},{'store_name':'A','month':'2026-02','total_sales':13.5},{'store_name':'B','month':'2026-01','total_sales':8.0}]
SQL='SELECT store_name, month, SUM(pay_amount) AS total_sales FROM orders GROUP BY store_name, month'

def test_pivot_conserves_values_and_sum():
 p=profile_results(ROWS,SQL);v=transform(ROWS,p,rule_plan('各门店每个月销售额',p));assert v['layout']=='pivot';assert v['rows']==[['A',12.5,13.5],['B',8.0,None],['合计',20.5,13.5]];assert v['row_types']==['data','data','total']

def test_pivot_duplicate_rejected():
 rows=ROWS+[dict(ROWS[0])];p=profile_results(rows,SQL)
 with pytest.raises(ValueError):transform(rows,p,rule_plan('各门店每个月销售额',p))

def test_pivot_nonadditive_does_not_total():
 rows=[{'store_name':'A','month':'2026-01','average_price':4.2}];p=profile_results(rows,'SELECT store_name, month, AVG(price) AS average_price FROM orders GROUP BY store_name,month');p['columns'][2]['kind']='number';plan=dict(layout='pivot',title='x',reason='',dimensions=['store_name','month'],measures=['average_price'],labels={},groups={},direction='asc');v=transform(rows,p,plan);assert len(v['rows'])==1

def test_rank_and_trend_are_deterministic():
 rows=[{'store_name':'A','month':'2026-02','total_sales':12.0},{'store_name':'B','month':'2026-01','total_sales':8.0}];p=profile_results(rows,SQL);base=rule_plan('前五门店销售额排名',p);base.update(layout='rank',dimensions=['store_name'],measures=['total_sales']);v=transform(rows,p,base);assert v['rows'][0]==[1,'A',12.0] and v['bar_index']==2
 base.update(layout='trend',dimensions=['month']);v=transform(rows,p,base);assert [r[0] for r in v['rows']]==['2026-01','2026-02'] and v['rows'][1][3]==50

def test_reject_unknown_field_and_untrusted_plan():
 p=profile_results(ROWS,SQL)
 with pytest.raises(ValueError):validate_plan({'layout':'detail','dimensions':['secret'],'measures':[]},p)
 with pytest.raises(Exception):validate_plan({'layout':'detail','python':'evil'},p)

def test_compatible_always_has_detail():
 p=profile_results(ROWS,SQL); assert 'detail' in compatible(ROWS,p,rule_plan('',p))

def test_empty_rows():
 p=profile_results([], 'SELECT 1');v=transform([],p,{'layout':'detail','title':'空','reason':'','dimensions':[],'measures':[],'labels':{},'groups':{},'direction':'asc'});assert v['rows']==[]
