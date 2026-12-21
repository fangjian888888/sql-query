"""Deterministic, conservative transformation of returned query rows."""
from datetime import date, datetime
from collections import defaultdict


def transform(rows, profile, plan):
    from src.report_planner import validate_plan
    plan = validate_plan(plan, profile)
    fields = {c['name']: c for c in profile['columns']}
    layout, dims, measures = plan['layout'], plan['dimensions'], plan['measures']
    labels = {k: plan['labels'].get(k, fields[k]['label']) for k in fields}
    notes = []
    def cells(data, keys, groups=True):
        return dict(layout=layout, title=plan['title'], reason=plan['reason'],
                    columns=[dict(key=k, label=labels.get(k, k), kind=fields.get(k, {}).get('kind', 'text'),
                                  **({'group': plan['groups'][k]} if groups and k in plan['groups'] else {})) for k in keys],
                    rows=data, row_types=['data'] * len(data), notes=notes)
    if not rows:
        return cells([], [])
    if layout == 'record':
        if len(rows) != 1: raise ValueError('record layout expects a single row')
        keys = list(rows[0]); flat = []
        for k in keys: flat.extend([[labels[k], rows[0].get(k)]])
        return dict(layout=layout,title=plan['title'],reason=plan['reason'],columns=[{'key':'property','label':'字段','kind':'text'},{'key':'value','label':'内容','kind':'text'}],rows=flat,row_types=['data']*len(flat),notes=notes)
    if layout == 'kpi':
        keys = measures or [k for k in rows[0] if k in fields][:5]
        if not keys: return cells([], [])
        return cells([[rows[0].get(k) for k in keys]], keys)
    if layout == 'pivot':
        if len(dims)!=2 or len(measures)!=1: raise ValueError('invalid pivot')
        a,b=dims; m=measures[0]
        values=[]
        for r in rows:
            x,y=r.get(a),r.get(b)
            if x is None or y is None: continue
            if (x,y) in {(i,j) for i,j,_ in values}: raise ValueError('pivot duplicates: aggregation would be ambiguous')
            values.append((x,y,r.get(m)))
        colvals=sorted({y for _,y,_ in values},key=str)
        rowvals=sorted({x for x,_,_ in values},key=str)
        if len(colvals)>24 or len(rowvals)>500: raise ValueError('pivot exceeds safe size; use detail')
        indexed={(x,y):v for x,y,v in values}
        view=cells([], [a]+[f'__{i}' for i in range(len(colvals))]); view['columns']=[view['columns'][0]]+[dict(key=f'__{i}',label=str(y),kind=fields[m]['kind']) for i,y in enumerate(colvals)]
        view['rows']=[[x]+[indexed.get((x,y)) for y in colvals] for x in rowvals]
        view['row_types']=['data'] * len(view['rows'])
        if profile.get('truncated'): notes.append('结果可能被截断，未计算合计。')
        elif fields[m].get('additive'):
            vals=[indexed.get((x,y)) for x in rowvals for y in colvals]
            if all(type(v) in (int,float) for v in vals if v is not None) and any(v is not None for v in vals):
                view['rows'].append(['合计']+[sum(indexed[(x,y)] for x in rowvals if (x,y) in indexed and type(indexed[x,y]) in (int,float)) for y in colvals]); view['row_types'].append('total')
        return view
    if layout in {'rank','trend','group'} and dims and measures:
        d,m=dims[0],measures[0]
        if layout=='trend':
            ordered=sorted(rows,key=lambda r:str(r.get(d) or ''))
            output=[]; previous=None
            for r in ordered:
                value=r.get(m); delta=(value-previous) if type(value) in (int,float) and type(previous) in (int,float) else None
                pct=(delta/previous*100) if delta is not None and previous else None
                output.append([r.get(d),value,delta,pct]); previous=value
            return dict(layout=layout,title=plan['title'],reason=plan['reason'],columns=[dict(key=d,label=labels[d],kind=fields[d]['kind']),dict(key=m,label=labels[m],kind=fields[m]['kind']),dict(key='__delta',label='较上期增减',kind=fields[m]['kind']),dict(key='__pct',label='较上期变化率',kind='percent')],rows=output,row_types=['data']*len(output),notes=['未检查日历期间是否完整；增减仅比较相邻返回行。'])
        ordered=sorted(rows,key=lambda r:(r.get(m) is None, r.get(m) if type(r.get(m)) in (int,float) else 0),reverse=plan['direction']=='desc')
        result=cells([[r.get(d),r.get(m)] for r in ordered],[d,m])
        if layout=='rank': result['columns'][0:0]=[dict(key='__rank',label='排名',kind='number')]; result['rows']=[[i+1]+row for i,row in enumerate(result['rows'])]; result['row_types']=['data']*len(result['rows']);result['bar_index']=2
        return result
    if layout in {'group','multi'}: notes.append('分组汇总需由 SQL 提供唯一分组行；为保真展示原查询记录。')
    keys=list(rows[0])
    if layout=='multi' and dims and measures: keys=[*dims,*measures]+[k for k in keys if k not in dims and k not in measures]
    result=cells([[r.get(k) for k in keys] for r in rows],keys)
    result['row_types']=['data']*len(rows)
    return result
