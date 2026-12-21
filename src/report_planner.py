"""Conservative heuristics and metadata-only LLM report planner."""
from __future__ import annotations
import json
import re
from pydantic import BaseModel, ConfigDict, Field

LAYOUTS={'detail','pivot','rank','trend','group','multi','record','kpi'}

class ReportPlan(BaseModel):
 model_config=ConfigDict(extra='forbid')
 layout:str
 title:str=Field(default='查询结果',max_length=120)
 reason:str=Field(default='',max_length=500)
 dimensions:list[str]=Field(default_factory=list,max_length=5)
 measures:list[str]=Field(default_factory=list,max_length=5)
 labels:dict[str,str]=Field(default_factory=dict,max_length=30)
 groups:dict[str,str]=Field(default_factory=dict,max_length=30)
 direction:str='desc'

def validate_plan(plan,profile):
 p=ReportPlan.model_validate(plan).model_dump();fields={c['name'] for c in profile['columns']};nums={c['name'] for c in profile['columns'] if c['kind'] in ('money','number','percent')}
 if p['layout'] not in LAYOUTS or p['direction'] not in ('asc','desc'):raise ValueError('unsupported report plan')
 if not set(p['dimensions']+p['measures']+list(p['labels'])+list(p['groups']))<=fields:raise ValueError('unknown report field')
 if not set(p['measures'])<=nums:raise ValueError('measure must be numeric')
 if p['layout']=='pivot' and (len(p['dimensions'])!=2 or len(p['measures'])!=1):raise ValueError('pivot needs two dimensions and one measure')
 if p['layout'] in ('rank','trend','group') and (not p['dimensions'] or not p['measures']):raise ValueError('layout needs dimensions and measures')
 return p

def rule_plan(question,profile):
 cols=profile['columns'];nums=[c for c in cols if c['kind'] in ('money','number','percent')];dims=[c for c in cols if c['kind'] in ('text','time')];q=question.lower();time=next((c for c in dims if c['kind']=='time'),None);text=next((c for c in dims if c['kind']=='text'),None);metric=next((c for c in nums if c['kind']=='money'),nums[0] if nums else None)
 layout='detail';ds=[];ms=[]
 if profile['row_count']==1 and len(cols)>3 and not re.search(r'总计|总额|累计|合计|总数',q):layout='record'
 elif re.search(r'排名|最高|最低|前\s*\d+|最多|最少|排行|靠前|前十|top',q) and metric and text:layout,ds,ms='rank',[text['name']],[metric['name']]
 elif re.search(r'各|每个|分别|对比|比较',q) and time and text and metric and re.search(r'月|季度|周|年|时间',q):layout,ds,ms='pivot',[text['name'],time['name']],[metric['name']]
 elif re.search(r'趋势|变化|每月|每日|按月|按日|环比|同比|时间',q) and time and metric:layout,ds,ms='trend',[time['name']],[metric['name']]
 elif re.search(r'分组|各|每个|按.*统计|按.*汇总',q) and text and metric and len(nums)>1 and re.search(r'和|与|包括|对比|比较',q):layout,ds,ms='multi',[text['name']],[c['name'] for c in nums[:5]]
 elif re.search(r'分组|各|每个|按.*统计|按.*汇总',q) and text and metric:layout,ds,ms='group',[text['name']],[metric['name']]
 elif len(nums)>=2 and dims and re.search(r'和|与|包括|对比|比较',q) and not re.search(r'详情|明细|清单|列表',q):layout,ds,ms='multi',[dims[0]['name']],[c['name'] for c in nums[:5]]
 elif nums and re.search(r'总|累计|合计|多少|平均|收入|销售额|数量|金额',q) and not re.search(r'各|分别|排行|排名|趋势|明细|清单|列表|对比|比较',q):layout,ms='kpi',[c['name'] for c in nums[:5]]
 labels={c['name']:c['label'] for c in cols}
 return validate_plan(dict(layout=layout,title=question[:100] or '查询结果',reason='依据问题意图与结果字段推荐',dimensions=ds,measures=ms,labels=labels,groups={},direction='desc'),profile)

def llm_plan(question,profile,config):
 from src.sql_generation import call_omlx
 fields=[{k:c[k] for k in ('name','label','kind','distinct','additive')} for c in profile['columns']]
 prompt=('根据问题和列元数据选最佳表格布局。仅返回JSON；不得计算、生成或修改数据。layout限 detail,pivot,rank,trend,group,multi,record,kpi；dimensions/measures只能引用列名。\n问题：'+question+'\n元数据：'+json.dumps({'columns':fields,'row_count':profile['row_count'],'truncated':profile['truncated']},ensure_ascii=False)+'\n格式：{"layout":"detail","title":"...","reason":"...","dimensions":[],"measures":[],"labels":{},"groups":{},"direction":"desc"}')
 raw=call_omlx(prompt,config,timeout=12).strip();raw=re.sub(r'^```(?:json)?\s*|\s*```$','',raw,flags=re.S);return validate_plan(json.loads(raw),profile)
